"""SQLite-backed input adapter for shared analytical recipes and scalar formulas."""

from collections import Counter
from dataclasses import asdict, dataclass
from itertools import groupby
import json
from operator import ge, gt, le, lt

from metricverity.formulas import STREAMING_SCALARS, numeric_input, other_input, reduce_scalar


NUMERIC_CONDITIONS = {">": gt, ">=": ge, "<": lt, "<=": le}
CONDITIONS = ("Equals", "Does not equal", "Is blank", "Is not blank", *NUMERIC_CONDITIONS)


@dataclass(frozen=True)
class Condition:
    column: str
    operator: str
    value: str = ""


@dataclass(frozen=True)
class AggregatePage:
    records: int
    matched: int
    included: int
    exclusions: dict
    value: object
    groups: int
    points: tuple


class AnalysisScan:
    def __init__(self, reader, recipe, conditions):
        if recipe.operation not in STREAMING_SCALARS or not recipe.measure:
            raise ValueError("Choose a supported aggregation and source measure.")
        self.groups = tuple(column for column in (recipe.dimension, recipe.group) if column)
        if len(set(self.groups)) != len(self.groups):
            raise ValueError("Choose distinct grouping columns.")
        self.filters = (*tuple(Condition(col, "Equals", value) for col, value in recipe.filters), *conditions)
        self.columns = tuple(dict.fromkeys((recipe.measure, *self.groups, *(item.column for item in self.filters))))
        if not set(self.columns) <= set(reader.info.columns):
            raise ValueError("A required field is unavailable in the selected revision.")
        self.reader = reader
        self.operation = recipe.operation
        self.date_column = recipe.dimension if recipe.temporal else None
        self.group_positions = tuple(self.columns.index(column) for column in self.groups)

    def rows(self, *, evidence=False):
        order = () if evidence else tuple(dict.fromkeys((
            *self.groups, *((self.columns[0],) if self.operation == "distinct" else ()),
        )))
        predicates = tuple((item.column, item.operator, item.value) for item in self.filters)
        date_options = {"date_column": self.date_column} if self.date_column else {}
        for row, matched, values in self.reader.analytical_rows(
            self.columns, predicates, order, evidence=evidence, **date_options
        ):
            group = tuple(values[position] for position in self.group_positions)
            if not matched:
                yield row, values, group, None, "Filtered out"
                continue
            value, status = (other_input(values[0], "Nonblank value") if self.operation in {"count", "distinct"}
                             else numeric_input(values[0]))
            if self.date_column:
                date, date_status = other_input(group[0], "Transaction date")
                group = (date or "", *group[1:])
                if status == "Included" and date is None:
                    status = date_status
            if any(not item.strip() for item in group) and status == "Included":
                status = "Missing group"
            yield row, values, group, value, status

    def page(self, *, page=1, page_size=25, emit_group=None):
        if type(page) is not int or page < 1 or page_size not in {25, 50, 100}:
            raise ValueError("Choose a valid result page and page size.")
        exclusions = Counter()
        matched = included = groups = 0
        points, scalar = [], None

        def eligible(records):
            nonlocal matched, included
            for _, _, _, value, status in records:
                matched += 1
                if status == "Included":
                    included += 1
                    yield value
                else:
                    exclusions[status] += 1

        if not self.groups:
            scalar = reduce_scalar(self.operation, eligible(self.rows()),
                                   row_count=self.reader.info.records, ordered_distinct=True)
        else:
            start, end = (page - 1) * page_size, page * page_size
            for group, records in groupby(self.rows(), key=lambda item: item[2]):
                before = included
                value = reduce_scalar(self.operation, eligible(records),
                                      row_count=self.reader.info.records, ordered_distinct=True)
                if value is not None:
                    point = (group, value, included - before)
                    if emit_group is not None:
                        emit_group(*point)
                    if start <= groups < end:
                        points.append(point)
                    groups += 1
        return AggregatePage(self.reader.info.records, matched, included, dict(exclusions), scalar, groups, tuple(points))

    def write_evidence(self, output, recipe, *, visualization=None):
        def emit(kind, **data):
            output.write(json.dumps({"type": kind, **data}, ensure_ascii=False, separators=(",", ":")) + "\n")
        info = self.reader.info
        emit("metadata", format="metricverity-aggregation-evidence", version=1, role=info.version,
             revision=info.revision, source=info.identity[1], source_sha256=info.identity[2],
             source_records=info.source_records, version_records=info.records, recipe=asdict(recipe),
             conditions=[asdict(item) for item in self.filters],
             **({"chart_type": visualization} if visualization is not None else {}))
        counts = Counter()
        pages = self.reader.source_page_column
        for row, values, group, parsed, status in self.rows(evidence=True):
            counts[status] += 1
            emit("record", source_row_id=row, inputs=dict(zip(self.columns, values, strict=True)),
                 group=group, status=status, measure=str(parsed) if parsed is not None else None,
                 **({"source_page": self.reader.source_page_for(row)} if pages else {}))
        result = self.page(emit_group=lambda group, value, count: emit(
            "group", group=group, value=str(value), analyzed=count
        ))
        emit("result", value=str(result.value) if result.value is not None else None, total_groups=result.groups)
        emit("coverage", statuses=dict(counts), analyzed=counts["Included"], filtered_out=counts["Filtered out"])


def comparison_predicate(operator, value):
    if operator == "Equals":
        return lambda candidate: candidate == value
    if operator == "Does not equal":
        return lambda candidate: candidate != value
    if operator == "Is blank":
        return lambda candidate: not candidate.strip()
    if operator == "Is not blank":
        return lambda candidate: bool(candidate.strip())
    if operator not in NUMERIC_CONDITIONS or (threshold := numeric_input(value)[0]) is None:
        raise ValueError("Numeric conditions require a valid plain decimal comparison value.")
    compare = NUMERIC_CONDITIONS[operator]
    return lambda candidate: (number := numeric_input(candidate)[0]) is not None and compare(number, threshold)
