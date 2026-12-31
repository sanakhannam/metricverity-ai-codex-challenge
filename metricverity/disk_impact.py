"""Bounded reconciliation of two SQLite-backed dataset revisions."""

from collections import Counter
from dataclasses import asdict, dataclass
from decimal import Decimal, localcontext
from heapq import merge
from itertools import groupby
import json

from metricverity.analytics import Recipe, revision_scan
from metricverity.impact import sum_precision
from metricverity.formulas import numeric_input


@dataclass(frozen=True)
class Reconciliation:
    original: Decimal | None
    cleaned: Decimal | None
    difference: Decimal | None
    percent_change: Decimal | None
    records: tuple[int, int]
    contributors: tuple[int, int]
    changes: dict
    preview: tuple


def reconcile(original, working, measures, identifiers, *, output=None):
    readers = original, working
    scans = tuple(revision_scan(reader, Recipe("Reconciliation", "sum", measure))
                  for reader, measure in zip(readers, measures, strict=True))
    results = tuple(scan.page() for scan in scans)
    counts = tuple(result.records for result in results)
    included = tuple(result.included for result in results)
    before_total, after_total = (result.value for result in results)
    transformations, events = original.reconciliation_history(
        int(working.info.revision), measures
    )

    def emit(kind, **values):
        if output is not None:
            output.write(json.dumps({"type": kind, **values}, ensure_ascii=False, separators=(",", ":")) + "\n")

    emit("metadata", source=original.info.identity[1], source_sha256=original.info.identity[2],
         revisions=[reader.info.revision for reader in readers], roles=["Original", "Cleaned"],
         metric_columns=measures, identifier_columns=identifiers, version_records=counts)
    for transform in transformations:
        emit("transformation", **transform)

    transform_revisions = tuple(dict.fromkeys(item["revision"] for item in transformations))

    def ordered(reader, column, identifier, side):
        fields = tuple(dict.fromkeys(filter(None, (column, identifier))))
        for row in reader.iter_records(columns=fields):
            raw = row.values[0]
            value, status = numeric_input(raw)
            yield row.source_id, side, (raw, row.values[-1] if identifier else None, value, status)

    changes = Counter()
    preview = []
    next_event = next(events, None)
    with localcontext() as context:
        context.prec = sum_precision(100, max(counts))
        difference = after_total - before_total if all(value is not None for value in (before_total, after_total)) else None
        percent = difference * 100 / before_total if difference is not None and before_total else None
        pairs = merge(*(ordered(reader, column, identifier, side) for side, (reader, column, identifier)
                        in enumerate(zip(readers, measures, identifiers, strict=True))), key=lambda row: row[0])
        for row_id, entries in groupby(pairs, key=lambda row: row[0]):
            sides = dict((side, data) for _, side, data in entries)
            before, after = (sides.get(side, (None, None, None, "Row absent")) for side in (0, 1))
            left, right = before[2], after[2]
            if left is None and right is not None:
                change = "Added contributor"
            elif right is None and left is not None:
                change = "Removed contributor"
            elif left != right:
                change = "Modified contributor"
            else:
                change = "Unchanged contribution"
            changes[change] += 1
            references = []
            while next_event is not None and next_event["source_row_id"] <= row_id:
                if next_event["source_row_id"] == row_id and left != right:
                    references.append(next_event["revision"])
                    emit("review_event", **next_event)
                next_event = next(events, None)
            delta = (right or Decimal(0)) - (left or Decimal(0))
            item = dict(source_row_id=row_id, original_identifier=before[1], working_identifier=after[1],
                        original_value=before[0], working_value=after[0], original_status=before[3],
                        working_status=after[3], contribution_change=format(delta, "f"), change=change,
                        review_revisions=references, transformation_revisions=transform_revisions if left != right else ())
            emit("contributor", **item)
            if left != right and len(preview) < 25:
                preview.append(item)
    report = Reconciliation(before_total, after_total, difference, percent, counts, included, dict(changes), tuple(preview))
    if output is not None:
        values = asdict(report)
        values.pop("preview")
        for key in ("original", "cleaned", "difference", "percent_change"):
            if values[key] is not None:
                values[key] = format(values[key], "f")
        emit("summary", **values)
    return report


def revision_history(db, headers, original, working, measures):
    """Stream relevant row events from the divergent portions of the two lineages."""
    from metricverity.disk_versions import DiskVersions
    from metricverity.disk_transform import revision_transforms

    fork = DiskVersions.fork_revision(db, "Cleaned")
    lineage = """WITH RECURSIVE
        original(id) AS (SELECT ? UNION SELECT parent FROM version_revisions JOIN original ON version_revisions.id=original.id),
        working(id) AS (SELECT ? UNION SELECT ? UNION SELECT parent FROM version_revisions JOIN working ON version_revisions.id=working.id),
        divergent(id, side) AS (
            SELECT id,0 FROM original WHERE id NOT IN working
            UNION ALL SELECT id,1 FROM working WHERE id NOT IN original
        )
    """
    params = (original, working, fork)
    definitions, dependencies = [], []
    for side, (revision, inherited, measure) in enumerate(((original, 0, measures[0]), (working, fork, measures[1]))):
        needed = {measure}
        templates = list(revision_transforms(db, revision, inherited))
        for rev, payload in reversed(templates):
            spec = json.loads(payload)
            if spec["name"] not in needed:
                continue
            args = spec["arguments"]
            needed.update(args["bindings"].values() if "bindings" in args else (args["column"],))
            action, note = db.execute("SELECT action,note FROM version_revisions WHERE id=?", (rev,)).fetchone()
            definitions.append(dict(revision=rev, side=side, definition=spec, action=action, verification_note=note))
        dependencies.append(tuple(index for index, column in enumerate(headers) if column in needed))

    def events():
        cursor = db.execute(lineage + """
            SELECT e.source_id,e.revision,d.side,r.action,r.note,e.before,e.after,e.before_excluded,e.after_excluded
            FROM version_events e JOIN divergent d ON d.id=e.revision
            JOIN version_revisions r ON r.id=e.revision ORDER BY e.source_id,e.revision
        """, params)
        for row, revision, side, action, note, before, after, removed_before, removed_after in cursor:
            left, right = json.loads(before), json.loads(after)
            inputs = {headers[index]: [left[index], right[index]] for index in dependencies[side]
                      if left[index] != right[index]}
            if inputs or removed_before != removed_after:
                yield dict(source_row_id=row, revision=revision, side=side, action=action, verification_note=note,
                           inputs=inputs, removed_before=bool(removed_before), removed_after=bool(removed_after))

    return definitions, events()
