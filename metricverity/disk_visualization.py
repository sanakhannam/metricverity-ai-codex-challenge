"""Disk-backed presentation index for complete analytical group results."""

from contextlib import closing
from dataclasses import asdict, dataclass
from decimal import Decimal, localcontext
from functools import cached_property
from math import ceil
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from metricverity.analytics import Recipe
    from metricverity.disk_analysis import Condition


PAGE_SIZE = 25
ORDERS = {"Group name": "category,series", "Largest first": "amount COLLATE decimal_value DESC,category,series",
          "Smallest first": "amount COLLATE decimal_value,category,series"}
MODES = ("All groups", "Top N", "Bottom N")
SHARE_CHARTS = ("Pie", "Donut")
TREND_CHARTS = ("Line", "Area", "Time Series", "Multi-line", "Stacked Area")
SERIES_CHARTS = ("Grouped Bar", "Grouped Column", "Stacked Bar", "Stacked Column", "Multi-line", "Stacked Area")
CHARTS = ("Bar", "Column", *SERIES_CHARTS, "Line", "Area", "Time Series", *SHARE_CHARTS, "Data Table")


def guidance(kind, category, series, operation):
    if not category:
        return "Choose a category dimension, such as Employee ID or Status."
    if kind in SHARE_CHARTS and operation not in {"sum", "count"}:
        return "Choose SUM or COUNT to show additive shares of the full result."
    if kind in SERIES_CHARTS:
        if not series or series == category:
            return "Choose a second, distinct Series field, such as Status, and a measure, such as Monthly Salary."
        if kind.startswith("Stacked") and operation not in {"sum", "count"}:
            return "Choose SUM or COUNT for additive stacks. Use Grouped Bar for averages or distinct counts."
    elif series and kind != "Data Table":
        return "Clear Series for this chart or switch to Grouped Bar or Stacked Bar."
    return None


@dataclass(frozen=True)
class Visualization:
    source: tuple
    role: str
    revision: int
    kind: str
    recipe: "Recipe"
    conditions: tuple["Condition", ...]
    source_records: int

    @property
    def key(self):
        return self.role, self.revision, self.recipe, self.kind, self.conditions

    def portable(self):
        recipe = self.recipe
        return {"role": self.role, "revision": self.revision, "kind": self.kind,
                "recipe": {key: getattr(recipe, key) for key in ("name", "operation", "measure", "dimension", "group")},
                "conditions": [asdict(condition) for condition in self.conditions]}


def restored_visualizations(source, roles, data):
    from metricverity.analytics import Recipe, revision_scan
    from metricverity.disk_analysis import CONDITIONS, Condition
    from metricverity.formulas import STREAMING_SCALARS

    if not isinstance(data, list):
        raise ValueError("Invalid visualization reports.")
    reports = {}
    for item in data:
        role, revision, kind = (item[key] for key in ("role", "revision", "kind"))
        if role not in roles or type(revision) is not int or revision < 0 or kind not in CHARTS:
            raise ValueError("Invalid visualization revision or chart type.")
        recipe = Recipe(**{key: item["recipe"][key] for key in ("name", "operation", "measure", "dimension", "group")},
                        temporal=kind in TREND_CHARTS)
        if (not isinstance(recipe.name, str) or not 1 <= len(recipe.name) <= 200
                or recipe.operation not in STREAMING_SCALARS
                or not all(isinstance(field, str) for field in (recipe.measure, recipe.dimension, recipe.group))
                or guidance(kind, recipe.dimension, recipe.group, recipe.operation)):
            raise ValueError("Invalid visualization recipe.")
        conditions = tuple(Condition(**condition) for condition in item["conditions"])
        if len(conditions) > 2 or any(not isinstance(item.column, str) or item.operator not in CONDITIONS
                                       or not isinstance(item.value, str) or len(item.value) > 500 for item in conditions):
            raise ValueError("Invalid visualization filters.")
        with source.owner.reader(role, revision=revision, include_profile=False) as reader:
            revision_scan(reader, recipe, conditions)
            spec = Visualization(source.identity, role, revision, kind, recipe, conditions, reader.info.source_records)
        reports[spec.key] = spec
    return reports


@dataclass(frozen=True)
class GroupPage:
    points: tuple
    records: int
    page: int
    pages: int
    first: int
    last: int


class GroupIndex:
    """Own a disposable index. The SQLite revision remains the analytical source."""

    def __init__(self):
        self._directory = TemporaryDirectory(prefix="metricverity-visualization-")
        self.path = Path(self._directory.name) / "groups.sqlite3"

    def close(self):
        self._directory.cleanup()

    def _connect(self):
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA temp_store=FILE")
        db.execute("PRAGMA cache_size=-1024")
        db.create_collation("decimal_value", _decimal_compare)
        db.create_function("fold", 1, str.casefold, deterministic=True)
        return db

    def build(self, scan):
        with closing(self._connect()) as db, db:
            db.execute("CREATE TABLE groups(category TEXT, series TEXT, amount TEXT, analyzed INTEGER, "
                       "PRIMARY KEY(category,series)) WITHOUT ROWID")
            def emit(group, value, analyzed):
                db.execute("INSERT INTO groups VALUES (?,?,?,?)",
                           (group[0], group[1] if len(group) > 1 else "", str(value), analyzed))
            self.summary = scan.page(emit_group=emit)
            self.categories, = db.execute("SELECT count(DISTINCT category) FROM groups").fetchone()
            db.execute("CREATE INDEX ranked_groups ON groups(amount COLLATE decimal_value,category,series)")

    @cached_property
    def share_total(self):
        with closing(self._connect()) as db:
            return share_denominator(Decimal(amount) for (amount,) in db.execute("SELECT amount FROM groups"))

    def share_points(self, page):
        """Keep the full denominator when a page or ranking limits visible categories."""
        return share_projection(page.points, self.share_total, self.summary.groups)


    def page(self, *, mode="All groups", top_n=25, sort="Group name", search="", exact="", position=1):
        if (mode not in MODES or sort not in ORDERS or type(top_n) is not int or top_n < 1
                or position != "last" and (type(position) is not int or position < 1)):
            raise ValueError("Choose valid ranking and pagination fields.")
        args = []
        relation = "SELECT * FROM groups"
        if mode != "All groups":
            ranking = ORDERS["Largest first" if mode == "Top N" else "Smallest first"]
            relation += f" ORDER BY {ranking} LIMIT ?"
            args.append(top_n)
        conditions = []
        if search:
            conditions.append("(instr(fold(category),?)>0 OR instr(fold(series),?)>0)")
            args.extend((search.casefold(), search.casefold()))
        if exact:
            conditions.append("category=?")
            args.append(exact)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        cte = f"WITH ranked AS MATERIALIZED ({relation})" if mode != "All groups" else "WITH ranked AS (SELECT * FROM groups)"
        with closing(self._connect()) as db:
            count, = db.execute(f"{cte} SELECT count(*) FROM ranked{where}", args).fetchone()
            pages = max(1, ceil(count / PAGE_SIZE))
            page = pages if position == "last" else min(position, pages)
            offset = (page - 1) * PAGE_SIZE
            rows = db.execute(f"{cte} SELECT category,amount,series,analyzed FROM ranked{where} "
                              f"ORDER BY {ORDERS[sort]} LIMIT ? OFFSET ?", (*args, PAGE_SIZE, offset))
            points = tuple((category, Decimal(value), series, analyzed) for category, value, series, analyzed in rows)
            return GroupPage(points, count, page, pages, offset + 1 if count else 0, offset + len(points))


def _decimal_compare(left, right):
    a, b = Decimal(left), Decimal(right)
    return (a > b) - (a < b)


def _add_exact(left, right):
    lowest = min(left.as_tuple().exponent, right.as_tuple().exponent)
    highest = max(left.adjusted(), right.adjusted())
    with localcontext() as context:
        context.prec = max(1, highest - lowest + 2)
        return left + right


def share_projection(visible, total, group_count):
    remaining = total
    points = []
    for category, amount, series, _ in visible:
        points.append((category, amount, series, None))
        remaining = _add_exact(remaining, amount.copy_negate())
    hidden = group_count - len(points)
    if hidden and remaining:
        label = f"Remaining groups ({hidden:,})"
        names = {point[0] for point in points}
        while label in names:
            label += " · combined"
        points.append((label, remaining, "", None))
    return tuple(points), hidden


def share_denominator(values):
    total = Decimal(0)
    for value in values:
        if value < 0:
            raise ValueError("Share charts require non-negative group results. Choose another measure or Bar.")
        total = _add_exact(total, value)
    if not total:
        raise ValueError("Share charts need a positive full-result total. Choose another measure or Bar.")
    return total
