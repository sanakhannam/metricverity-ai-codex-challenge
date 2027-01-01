"""Bounded analytical projections for revision-pinned dashboards."""

from dataclasses import dataclass
import sqlite3

from metricverity.analytics import Recipe, revision_scan
from metricverity.disk_analysis import Condition
from metricverity.disk_visualization import SHARE_CHARTS, GroupIndex


@dataclass(frozen=True)
class DiskComponent:
    recipe: Recipe
    conditions: tuple


@dataclass(frozen=True)
class Projection:
    recipe: Recipe
    points: tuple
    value: object
    records: int
    included: int
    groups: int
    exclusions: dict


def scan_component(reader, component, filters):
    conditions = tuple(Condition(column, "Equals", value) for column, value in filters)
    return revision_scan(reader, component.recipe, (*component.conditions, *conditions))


def evaluate_projection(source, role, revision, spec, kind, filters):
    try:
        with source.owner.reader(role, revision=revision, include_profile=False) as reader:
            scan = scan_component(reader, spec, filters)
            if kind in SHARE_CHARTS:
                index = GroupIndex()
                try:
                    index.build(scan)
                    page = index.summary
                    points, _ = index.share_points(index.page())
                finally:
                    index.close()
            else:
                page = scan.page()
                points = tuple((group[0], value, group[1] if len(group) == 2 else "", None)
                               for group, value, _ in page.points)
    except (OSError, sqlite3.Error) as error:
        raise ValueError("The pinned dashboard calculation could not be opened.") from error
    if (kind == "KPI" and page.value is None) or (kind != "KPI" and not points):
        raise ValueError("No eligible values for the selected dashboard filter.")
    return Projection(spec.recipe, points, page.value, page.records, page.included, page.groups, page.exclusions)
