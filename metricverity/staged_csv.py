"""Transactional staging for delimited datasets."""

from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from fractions import Fraction
import io
from itertools import islice
import json
import os
from pathlib import Path
import re
from shutil import disk_usage
import sqlite3
from sys import getsizeof
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from metricverity.cleaning import DATE, DUPLICATE, ISO_PATTERN, MISSING, NUMBER, valid_value
from metricverity.chunked_csv import stream_delimited
from metricverity.formulas import divide, numeric_input
from metricverity.impact import sum_precision
from metricverity.ingestion import MAX_BYTES, MAX_RECORDS, CsvInputError, FileInputError, _delimited_records, _frame
from metricverity.schema import field_from_formats, value_kind

MAX_BATCH_ROWS = 500
MAX_GROUPS = 256
MAX_STORE_BYTES = 64 * 1024 * 1024
PAGE_BYTES = 4096
JOURNAL_RESERVE = 16 * PAGE_BYTES
PROFILE_NUMBER = re.compile(r"[+-]?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")


class StagingError(ValueError):
    """The prototype could not safely stage or analyze the data."""


class BoundedInput(io.RawIOBase):
    """Read a caller-owned binary stream with one byte of overflow detection."""

    def __init__(self, source):
        super().__init__()
        self.source = source
        self.remaining = MAX_BYTES

    def readable(self):
        return True

    def readinto(self, buffer):
        data = self.source.read(min(len(buffer), self.remaining + 1))
        if len(data) > self.remaining:
            raise CsvInputError("The file exceeds the 2 MiB limit.")
        buffer[:len(data)] = data
        self.remaining -= len(data)
        return len(data)


def _checked_lines(stream):
    for line in stream:
        if "\x00" in line:
            raise CsvInputError("The file contains a null byte. Choose a UTF-8 text CSV.")
        yield line


@dataclass
class ColumnProfile:
    formats: Counter = field(default_factory=Counter)
    missing: int = 0
    present: int = 0
    binary_digits: int = 0
    numeric: int = 0
    date_shapes: int = 0
    valid_dates: int = 0
    decimal_errors: int = 0

    def observe(self, raw):
        value = raw.strip()
        if not value:
            self.missing += 1
            return False
        self.present += 1
        self.formats[value_kind(value)] += 1
        self.binary_digits += value in {"0", "1"}
        self.numeric += bool(PROFILE_NUMBER.fullmatch(value))
        self.date_shapes += bool(ISO_PATTERN.fullmatch(value))
        self.valid_dates += valid_value(value, DATE)
        self.decimal_errors += not valid_value(value, NUMBER)
        return True

    def rule(self, name, mapping):
        if name in (mapping.get("Cost"), mapping.get("Revenue")):
            return NUMBER
        if name == mapping.get("Transaction date"):
            return DATE
        if name not in mapping.values() and self.present and self.date_shapes == self.present:
            return DATE
        return None

    def description(self):
        if not self.present:
            return "Empty"
        if self.numeric == self.present:
            return "Numeric"
        if self.date_shapes == self.present:
            return "ISO date" if self.valid_dates == self.present else "Date-like with invalid dates"
        return "Text or mixed"


@dataclass
class Cents:
    total: int = 0
    count: int = 0
    minimum: int | None = None
    maximum: int | None = None

    def add(self, value):
        self.total += value
        self.count += 1
        self.minimum = value if self.minimum is None else min(self.minimum, value)
        self.maximum = value if self.maximum is None else max(self.maximum, value)


def _decimal(cents):
    return Decimal(cents).scaleb(-2) if cents is not None else None


class StagedCSV:
    """A read-only handle valid inside the stage_csv context."""

    def __init__(self, db, headers, records, excluded, profile, schema, rules, quality, timings, disk):
        self._db = db
        self.headers = headers
        self.records = records
        self.excluded = excluded
        self.profile = profile
        self.schema = schema
        self.rules = rules
        self.quality = quality
        self.timings = timings
        self.disk = disk

    def rows(self, *, working=False):
        query = "SELECT source_id, payload FROM records WHERE excluded = 0 ORDER BY source_id" if working else (
            "SELECT source_id, payload FROM records ORDER BY source_id")
        for row_id, payload in self._db.execute(query):
            yield row_id, tuple(json.loads(payload))

    def duplicate_peers(self):
        yield from self._db.execute(
            "SELECT source_id, first_id FROM records WHERE first_id IS NOT NULL ORDER BY source_id"
        )

    def findings(self):
        """Stream baseline missing, invalid and duplicate finding locations."""
        for row_id, first, payload in self._db.execute(
            "SELECT source_id, first_id, payload FROM records ORDER BY source_id"
        ):
            if first is not None:
                yield row_id, None, DUPLICATE, first
            for name, value in zip(self.headers, json.loads(payload), strict=True):
                trimmed = value.strip()
                if not trimmed:
                    yield row_id, name, MISSING, None
                elif not valid_value(trimmed, self.rules.get(name)):
                    yield row_id, name, self.rules[name], None

    def summarize(self, amount, group, *, working=False):
        """Compute whole-cent scalar and grouped results from a streaming scan."""
        amount_index = self.headers.index(amount)
        group_index = self.headers.index(group)
        return summarize_cents((values[amount_index], values[group_index]) for _, values in self.rows(working=working))


def summarize_cents(values):
    """Accumulate exact scalar and optional grouped summaries from a row stream."""
    scalar, groups, nonblank = Cents(), {}, 0
    for raw, category in values:
        nonblank += bool(raw.strip())
        numeric, _ = numeric_input(raw)
        if numeric is None:
            continue
        cents = Fraction(numeric) * 100
        if cents.denominator != 1:
            raise StagingError("Staged financial summaries require whole-cent amounts.")
        value = cents.numerator
        scalar.add(value)
        if category and category.strip():
            if category not in groups:
                if len(groups) == MAX_GROUPS:
                    raise StagingError(f"Staged summaries support at most {MAX_GROUPS} groups.")
                groups[category] = Cents()
            groups[category].add(value)
    with localcontext() as context:
        context.prec = sum_precision(100, MAX_RECORDS)
        return {
            "sum": _decimal(scalar.total) if scalar.count else None,
            "count": Decimal(nonblank) if nonblank else None,
            "mean": divide(_decimal(scalar.total), Decimal(scalar.count)) if scalar.count else None,
            "min": _decimal(scalar.minimum),
            "max": _decimal(scalar.maximum),
            "group_sum": {name: _decimal(values.total) for name, values in groups.items()},
            "group_mean": {name: divide(_decimal(values.total), Decimal(values.count))
                           for name, values in groups.items()},
        }


def _insert_batch(db, batch, first, *, page_refs=False):
    duplicates = 0
    for row_id, values in enumerate(batch, first):
        if page_refs:
            page, values = values
            db.execute("INSERT INTO source_pages VALUES (?, ?)", (row_id, page))
        payload = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
        peer = db.execute(
            "SELECT source_id FROM records WHERE payload = ? ORDER BY source_id LIMIT 1", (payload,)
        ).fetchone()
        duplicates += peer is not None
        db.execute("INSERT INTO records VALUES (?, ?, ?, 0)", (row_id, payload, peer[0] if peer else None))
    return duplicates


def _profile(db, headers, mapping, duplicates, *, source_rules=None):
    columns = [ColumnProfile() for _ in headers]
    query = "SELECT payload FROM records ORDER BY source_id"
    if source_rules is not None:
        query = "SELECT payload FROM records WHERE excluded = 0 ORDER BY source_id"
    for (payload,) in db.execute(query):
        for index, (column, value) in enumerate(zip(columns, json.loads(payload), strict=True)):
            if column.observe(value):
                db.execute("INSERT OR IGNORE INTO distinct_cells VALUES (?, ?)", (index, value))
    distinct = dict(db.execute("SELECT column_id, COUNT(*) FROM distinct_cells GROUP BY column_id"))
    summaries, schema, rules = [], {}, {}
    missing = invalid = evaluated = 0
    for index, (name, column) in enumerate(zip(headers, columns, strict=True)):
        rule = column.rule(name, mapping) if source_rules is None else source_rules.get(name)
        if rule:
            rules[name] = rule
            evaluated += column.present
            invalid += column.decimal_errors if rule == NUMBER else column.present - column.valid_dates
        missing += column.missing
        schema[name] = field_from_formats(name, column.formats, column.binary_digits, rule=rule)
        summaries.append({
            "Column": name, "Observed format": column.description(), "Missing cells": column.missing,
            "Distinct nonblank values": distinct.get(index, 0),
        })
    return summaries, schema, rules, {
        "missing": missing, "duplicates": duplicates, "invalid": invalid, "validated_cells": evaluated,
    }


def _approve_exclusions(db, approved_duplicates, *, max_row):
    excluded = 0
    for row_id in approved_duplicates:
        if type(row_id) is not int or not 1 <= row_id <= max_row:
            raise StagingError("Each exclusion needs a valid source row ID.")
        changed = db.execute(
            "UPDATE records SET excluded = 1 WHERE source_id = ? AND first_id IS NOT NULL AND excluded = 0",
            (row_id,),
        ).rowcount
        if changed != 1:
            raise StagingError("Approve each duplicate source row once, and retain its first matching record.")
        excluded += 1
    return excluded


def _file_bytes(directory):
    return sum(path.stat().st_size for path in directory.iterdir() if path.is_file())


@contextmanager
def stage_csv(source, *, batch_rows=250, mapping=None, approved_duplicates=(), max_store_bytes=MAX_STORE_BYTES):
    """Validate a binary CSV stream in a private store, then expose committed reads."""
    with TemporaryDirectory(prefix="metricverity-stage-") as temp:
        with _stage_in(Path(temp), source, batch_rows=batch_rows, mapping=mapping,
                       approved_duplicates=approved_duplicates, max_store_bytes=max_store_bytes) as handle:
            yield handle


@contextmanager
def _stage_in(directory, source, *, batch_rows=250, mapping=None, approved_duplicates=(),
              max_store_bytes=MAX_STORE_BYTES, with_working_profile=False, upload=None, batches=None, page_refs=False):
    """Build within an already-owned temporary directory."""
    if type(batch_rows) is not int or not 1 <= batch_rows <= MAX_BATCH_ROWS:
        raise StagingError(f"Choose a batch size from 1 to {MAX_BATCH_ROWS}.")
    if (type(max_store_bytes) is not int or max_store_bytes < JOURNAL_RESERVE + PAGE_BYTES
            or upload is None and batches is None and max_store_bytes > MAX_STORE_BYTES):
        raise StagingError("Choose a supported staging file budget of at most 64 MiB.")
    mapping = mapping or {}
    path = directory / "records.sqlite3"
    try:
        path.touch(mode=0o600, exist_ok=False)
        db = sqlite3.connect(path)
    except (OSError, sqlite3.Error) as error:
        raise StagingError("Could not open the private dataset staging store.") from error
    with closing(db):
        try:
            handle = _build_stage(db, directory, source, batch_rows, mapping, approved_duplicates,
                                  max_store_bytes, with_working_profile, upload, batches, page_refs)
        except UnicodeDecodeError as error:
            raise CsvInputError("Save the CSV with UTF-8 encoding and try again.") from error
        except FileInputError as error:
            raise CsvInputError(str(error)) from error
        except (OSError, sqlite3.Error) as error:
            raise StagingError("Dataset staging could not complete. Free temporary disk space and try again.") from error
        yield handle


def _upload_batches(source, extension, memory_budget, progress, batch_rows):
    # The session keeps original bytes and the canonical DataFrame. Reserve for
    # Python records, frame construction and downstream working arrays.
    estimated = 0
    if memory_budget is not None:
        estimated = source.seek(0, io.SEEK_END) * 2
        source.seek(0)

    def check_dimensions(records, columns):
        if memory_budget is not None and estimated + (records * columns * 32) > memory_budget:
            raise FileInputError("The dataset exceeds this session's available processing memory budget.")

    with closing(stream_delimited(source, extension, batch_rows=batch_rows, check_dimensions=check_dimensions)) as frames:
        for frame in frames:
            rows = list(frame.itertuples(index=False, name=None))
            if memory_budget is not None:
                estimated += sum(getsizeof(row) + sum(getsizeof(cell) for cell in row) for row in rows)
                check_dimensions(frame.index[-1], len(frame.columns))
            yield tuple(frame.columns), rows
            if progress:
                progress(frame.index[-1])


def read_staged_upload(source, extension, *, memory_budget, progress=None):
    """Materialize only a verified complete upload for the existing workspace."""
    try:
        with TemporaryDirectory(prefix="metricverity-upload-") as temp:
            directory = Path(temp)
            # Leave space for rollback and concurrent application writes.
            disk_budget = disk_usage(directory).free // 2
            if disk_budget < JOURNAL_RESERVE + PAGE_BYTES:
                raise FileInputError("There is insufficient temporary storage to stage the dataset.")
            with _stage_in(directory, source, max_store_bytes=disk_budget,
                           upload=(extension, memory_budget, progress, 4096)) as stage:
                return _frame(list(stage.headers), [values for _, values in stage.rows()])
    except (OSError, StagingError, sqlite3.Error, MemoryError) as error:
        raise FileInputError("The dataset could not be staged within the available processing resources.") from error


def upload_memory_budget():
    """Use a fraction of host memory or an explicit deployment budget."""
    configured = os.environ.get("METRICVERITY_UPLOAD_MEMORY_MIB")
    try:
        if configured is not None:
            budget = int(configured) * 1024**2
            if budget > 0:
                return budget
        else:
            physical = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
            if physical > 0:
                return physical // 8
    except (AttributeError, OSError, ValueError):
        pass
    raise FileInputError("Set METRICVERITY_UPLOAD_MEMORY_MIB to a positive deployment memory budget.")


def _build_stage(db, directory, source, batch_rows, mapping, approved_duplicates, max_store_bytes,
                 with_working_profile, upload, batches=None, page_refs=False):
    start = perf_counter_ns()
    db.execute(f"PRAGMA page_size = {PAGE_BYTES}")
    db.execute(f"PRAGMA max_page_count = {(max_store_bytes - JOURNAL_RESERVE) // PAGE_BYTES}")
    db.execute("PRAGMA cache_size = -512")
    db.execute("PRAGMA journal_mode = DELETE")
    db.execute("PRAGMA temp_store = FILE")
    db.execute("BEGIN IMMEDIATE")
    db.execute("CREATE TABLE records (source_id INTEGER PRIMARY KEY, payload TEXT NOT NULL, "
               "first_id INTEGER, excluded INTEGER NOT NULL)")
    db.execute("CREATE INDEX exact_records ON records(payload)")
    if page_refs:
        db.execute("CREATE TABLE source_pages(source_id INTEGER PRIMARY KEY, page INTEGER NOT NULL)")
    db.execute("CREATE TABLE distinct_cells (column_id INTEGER, value TEXT, PRIMARY KEY(column_id, value)) WITHOUT ROWID")
    staging_ns = perf_counter_ns() - start

    first, duplicates, parse_ns = 1, 0, 0
    if upload is not None or batches is not None:
        for headers, batch in batches if batches is not None else _upload_batches(source, *upload):
            duplicates += _insert_batch(db, batch, first, page_refs=page_refs)
            first += len(batch)
    else:
        with io.TextIOWrapper(io.BufferedReader(BoundedInput(source)), encoding="utf-8-sig", newline="") as stream:
            rows = _delimited_records(_checked_lines(stream), "csv")
            start = perf_counter_ns()
            headers = tuple(next(rows))
            parse_ns += perf_counter_ns() - start
            while True:
                start = perf_counter_ns()
                batch = list(islice(rows, batch_rows))
                parse_ns += perf_counter_ns() - start
                if not batch:
                    break
                start = perf_counter_ns()
                duplicates += _insert_batch(db, batch, first)
                first += len(batch)
                staging_ns += perf_counter_ns() - start
                del batch
    if first == 1:
        raise CsvInputError("Add at least one data record below the header.")

    start = perf_counter_ns()
    profile, schema, rules, quality = _profile(db, headers, mapping, duplicates)
    profile_ns = perf_counter_ns() - start

    start = perf_counter_ns()
    excluded = _approve_exclusions(db, approved_duplicates, max_row=max(MAX_RECORDS, first - 1))
    staging_ns += perf_counter_ns() - start
    working_profile = (profile, schema, rules, quality)
    if with_working_profile and excluded:
        start = perf_counter_ns()
        db.execute("DELETE FROM distinct_cells")
        retained_duplicates, = db.execute(
            "SELECT COUNT(*) FROM records WHERE first_id IS NOT NULL AND excluded = 0"
        ).fetchone()
        working_profile = _profile(db, headers, mapping, retained_duplicates, source_rules=rules)
        profile_ns += perf_counter_ns() - start

    start = perf_counter_ns()
    precommit_bytes = _file_bytes(directory)
    if precommit_bytes > max_store_bytes:
        raise StagingError("The dataset staging store exceeds its disk budget.")
    db.commit()
    db.execute("PRAGMA query_only = ON")
    published_bytes = _file_bytes(directory)
    staging_ns += perf_counter_ns() - start
    handle = StagedCSV(db, headers, first - 1, excluded, profile, schema, rules, quality, {
        "parse_ns": parse_ns, "staging_ns": staging_ns, "profile_ns": profile_ns,
    }, {"precommit_bytes": precommit_bytes, "published_bytes": published_bytes, "budget_bytes": max_store_bytes})
    handle.working_profile = working_profile
    return handle
