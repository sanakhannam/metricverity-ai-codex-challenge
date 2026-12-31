"""Focused verification of SQLite builders and execution boundaries."""

from contextlib import ExitStack

import pandas as pd
import pytest

from metricverity.custom_analytics import execute_sql
from metricverity.disk_relationship_ui import ColumnSource
from metricverity.operation_catalog import CROSS_TABLE, NAMED_OPERATIONS
from metricverity.requested_operation_inventory import INVENTORY
from metricverity.sql_presets import build_query
from metricverity.table_integration_ui import _records
from test_disk_relationships import stage


FIELDS = ('Dock "code"', "Batch group", "Reading")
ROWS = (("A", "north", "10"), ("B", "north", "30"), ("C", "south", "20"), ("D", "south", ""))
CONFIG = {"field": FIELDS[0], "second": FIELDS[1], "measure": FIELDS[2], "fields": FIELDS,
          "number": 2, "value": "A", "other": "C", "otherwise": "alternate"}
NAMED = tuple(op for (tech, _), group in NAMED_OPERATIONS.items() if tech == "SQL" for op in group)


@pytest.mark.parametrize("operation", NAMED)
def test_every_registered_sql_query_executes(operation):
    query, parameters = build_query(operation, FIELDS, CONFIG)
    rows = []
    result = execute_sql(query, FIELDS, enumerate(ROWS, 1), parameters=parameters,
                         on_row=lambda index, values: rows.append((index, values)))
    assert result.source_records == 4
    assert result.result_records == len(rows)
    assert [index for index, _ in rows] == list(range(1, result.result_records + 1))


def test_named_inventory_is_complete():
    for category, labels in INVENTORY["SQL"].items():
        assert set(labels) == set(NAMED_OPERATIONS.get(("SQL", category), ())) | set(CROSS_TABLE.get(("SQL", category), {}))


@pytest.mark.parametrize(("operation", "config", "expected"), [
    ("TOP", {}, (("A", "north", "10"), ("B", "north", "30"))),
    ("CONCAT", {}, (("Anorth",), ("Bnorth",), ("Csouth",), ("Dsouth",))),
    ("CONVERT", {"field": FIELDS[2], "type": "INTEGER"}, ((10,), (30,), (20,), (None,))),
    ("PIVOT", {"field": FIELDS[1], "second": FIELDS[0]}, (("north", 1, 0), ("south", 0, 1))),
    ("UNPIVOT", {"fields": (FIELDS[0], FIELDS[2])}, ((FIELDS[0], "A"), (FIELDS[0], "B"), (FIELDS[0], "C"),
                    (FIELDS[0], "D"), (FIELDS[2], "10"), (FIELDS[2], "30"), (FIELDS[2], "20"), (FIELDS[2], None))),
    ("RANK", {"field": FIELDS[2]}, (("D", "south", None, 1), ("C", "south", "20", 2),
                                     ("A", "north", "10", 1), ("B", "north", "30", 2))),
])
def test_translations_have_independently_expected_results(operation, config, expected):
    query, parameters = build_query(operation, FIELDS, {**CONFIG, **config})
    result = execute_sql(query, FIELDS, enumerate(ROWS, 1), parameters=parameters)
    assert sorted(result.rows, key=repr) == sorted(expected, key=repr)


@pytest.mark.parametrize(("operation", "expected"), [
    ("Cohort analysis", (("2025-01", 2), ("2025-02", 1))),
    ("retention", (("2025-01", "2025-01", 2, 1.0), ("2025-01", "2025-02", 1, 0.5), ("2025-02", "2025-02", 1, 1.0))),
])
def test_cohorts_and_retention_deduplicate_monthly_activity(operation, expected):
    schema = ("Vial", "Date received")
    rows = (("A", "2025-01-01"), ("A", "2025-02-01"), ("A", "2025-02-02"),
            ("B", "2025-01-05"), ("C", "2025-02-10"), ("C", "unknown"))
    query, parameters = build_query(operation, schema, {"field": schema[0], "second": schema[1]})
    assert execute_sql(query, schema, enumerate(rows, 1), parameters=parameters).rows == expected


def test_recursive_template_is_bounded_and_custom_recursion_is_denied():
    schema = ("Field",)
    query, parameters = build_query("Standard and recursive CTEs", schema, {"recursive": True, "number": 50})
    assert execute_sql(query, schema, [], parameters=parameters).result_records == 50
    with pytest.raises(ValueError, match="at most"):
        build_query("Standard and recursive CTEs", schema, {"recursive": True, "number": 10001})
    with pytest.raises(ValueError, match="rejected"):
        execute_sql("WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r WHERE n<5) SELECT * FROM r", schema, [])
    with pytest.raises(ValueError, match="cancelled"):
        execute_sql("SELECT * FROM dataset", schema, [], cancelled=lambda: True)


def test_custom_sql_multiple_references_and_late_bound_values_match_both_engines(tmp_path):
    fields = ('Dock "code"', "select")
    frame = pd.DataFrame((("A", "2") for _ in range(100_000)), columns=fields)
    frame.loc[len(frame)] = ("Last", "42")
    ref_fields = ("Reference code",)
    values = (("Last",),)
    with ExitStack() as stack:
        disk = stage(stack, tmp_path / "logistics.csv", frame.to_csv(index=False).encode())
        stream = ColumnSource(disk, "Original", 0, fields)
        sql = ('SELECT d."select" FROM dataset d JOIN reference r ON d."Dock ""code"""=r."Reference code" '
               'JOIN reference_2 s ON s."Reference code"=r."Reference code"')
        results = [execute_sql(sql, fields, _records(table), reference=(ref_fields, enumerate(values, 1)),
                               extra_references=((ref_fields, enumerate(values, 1)),)) for table in (frame, stream)]
        assert results[0] == results[1]
        assert results[0].source_records == 100_001
        assert results[0].rows == (("42",),)


@pytest.mark.parametrize("expression, extra", [
    ("SELECT SUM(CAST(Dose AS REAL)) FROM dataset", ""),
    ("=SUM(Dataset[Dose])", ',"technology":"Excel"'),
])
def test_captured_scalar_dataframe_archive_replays_without_executing_query(tmp_path, expression, extra):
    from hashlib import sha256

    from metricverity.calculated_columns import Calculation
    from metricverity.dataset_state import DatasetVersions, ProtectedRawSource
    from metricverity.review import Review
    from metricverity.workspace import Workspace, WorkspaceSource, restore_workspace, save_workspace

    raw_bytes = b"Dose,Marker\n4,amber\n6,clear\n"
    source = WorkspaceSource((("Upload File", "lab"), "synthetic_lab.csv", sha256(raw_bytes).hexdigest(), None), raw_bytes)
    raw = source.read()
    versions = DatasetVersions.initialize(ProtectedRawSource.capture(source, raw))
    review = versions.original_review
    formula = Calculation("captured_sql_scalar", ("Dose",),
                          '{"query":"%s","value":"10.0","revision":"fixture"%s}' % (expression, extra),
                          mode="broadcast")
    review.approve_column(raw, formula, "Captured", dataset=review.dataset, revision=0, approved=True)
    workspace = Workspace(source, raw, Review(dataset=repr(source.identity)), None, {}, "modelling", {}, None,
                          versions=versions, working_copy=False)
    restored = restore_workspace(save_workspace(workspace))
    replay = restored.versions.original_review
    assert replay.materialize(raw)[0]["Captured"].tolist() == ["10.0", "10.0"]
    assert "Captured" not in restored.raw
    replay.undo()
    assert "Captured" not in replay.materialize(raw)[0]
    replay.redo()
    assert replay.materialize(raw)[0]["Captured"].tolist() == ["10.0", "10.0"]


@pytest.mark.parametrize("expression, extra", [
    ("SELECT AVG(CAST(Humidity AS REAL)) FROM dataset", ""),
    ("=AVERAGE(Dataset[Humidity])", ',"technology":"Excel"'),
])
def test_captured_scalar_disk_archive_and_undo_redo(tmp_path, expression, extra):
    from metricverity.dataset_state import DatasetVersions
    from metricverity.disk_workspace import read_archive, write_archive
    from metricverity.preferences import DEFAULTS

    with ExitStack() as stack:
        source = stage(stack, tmp_path / "synthetic_weather.csv", b"Humidity,Station\n12,North\n18,West\n")
        versions = DatasetVersions.initialize(source)
        spec = {"name": "Captured", "operation": "Broadcast SQL scalar", "arguments": {
            "column": "Humidity",
            "capture": '{"query":"%s","value":"15.0","revision":"0"%s}' % (expression, extra),
        }}
        revision = source.owner.versions.transform("Original", 0, spec, "Computed fixture")
        archive = tmp_path / "sql_scalar.mvdisk"
        write_archive(archive, source, versions, {"role": "Original", "mappings": {}, "policies": {}, "display": DEFAULTS},
                      "Captured SQL fixture")
        restored, _, _ = read_archive(archive, stack)
        with restored.owner.reader("Original", include_profile=False) as reader:
            assert [row.values[-1] for row in reader.iter_records()] == ["15.0", "15.0"]
        restored.owner.versions.move("Original", revision, "Undo")
        with restored.owner.reader("Original", include_profile=False) as reader:
            assert reader.info.columns == ("Humidity", "Station")
        restored.owner.versions.move("Original", 0, "Redo")
        with restored.owner.reader("Original", include_profile=False) as reader:
            assert [row.values[-1] for row in reader.iter_records()] == ["15.0", "15.0"]


@pytest.mark.parametrize("difference", [-1, 0, 1])
def test_sql_capture_at_real_byte_boundary(difference):
    from tempfile import TemporaryFile

    from metricverity.sql_capture import SQLCapture, SQL_CAPTURE_LIMIT

    with TemporaryFile() as output:
        capture = SQLCapture(output)
        row = ("é" * (1024 * 512),)
        for index in range(1, 32):
            capture.record(index, row)
        capture.record(32, ("x" * (SQL_CAPTURE_LIMIT - capture.bytes_written - 35 + difference),))
        assert capture.complete == (difference <= 0)
        assert capture.bytes_written == (SQL_CAPTURE_LIMIT + difference if difference <= 0 else output.tell())


def test_lineage_preserves_filtered_and_left_join_rows_and_uses_explicit_ids():
    source = [(41, ("t-A", "11")), (65, ("t-B", "22")), (92, ("t-C", "33"))]
    reference = [(601, ("t-B", "east")), (802, ("t-A", "west"))]
    captured = []
    query = ('SELECT a."Fuel %", b."Port label" FROM dataset AS a LEFT JOIN reference AS b '
             'ON a."Path key" = b."Path key" WHERE a."Fuel %" <> ? ORDER BY a."Fuel %" DESC')
    kwargs = {"reference": (("External key", "Port label"), reference), "parameters": ("11",)}
    query = query.replace('b."Path key"', 'b."External key"')
    plain = execute_sql(query, ("Path key", "Fuel %"), iter(source), **kwargs)
    result = execute_sql(query, ("Path key", "Fuel %"), iter(source), **kwargs,
                         on_lineage=lambda index, row, parents: captured.append((index, row, parents)))
    assert result.rows == plain.rows == (("33", None), ("22", "east"))
    assert captured == [(1, ("33", None), {"dataset": 92, "reference": None}),
                        (2, ("22", "east"), {"dataset": 65, "reference": 601})]
    grouped = execute_sql('SELECT COUNT(*) FROM dataset', ("Path key", "Fuel %"), iter(source),
                          on_lineage=lambda *unused: pytest.fail("aggregate has no parent attribution"))
    assert not grouped.lineage_tables


def test_aligned_values_are_portable_for_both_revision_engines(tmp_path):
    from hashlib import sha256

    from metricverity.aligned_columns import aligned_payload
    from metricverity.calculated_columns import Calculation
    from metricverity.dataset_state import DatasetVersions, ProtectedRawSource
    from metricverity.disk_workspace import read_archive, write_archive
    from metricverity.preferences import DEFAULTS
    from metricverity.review import Review
    from metricverity.workspace import Workspace, WorkspaceSource, restore_workspace, save_workspace

    data = b"Route (code),Cargo\n001,spices\n002,machinery\n003,bulk\n"
    source = WorkspaceSource((("Upload File", "routes"), "routes.csv", sha256(data).hexdigest(), None), data)
    raw = source.read()
    ids = tuple(raw.index)
    payload = aligned_payload("Exact reference result", [(ids[2], "港"), (ids[0], "east"), (ids[1], None)])
    versions = DatasetVersions.initialize(ProtectedRawSource.capture(source, raw))
    review = versions.original_review
    formula = Calculation("captured_aligned", ("Route (code)",), payload)
    review.approve_column(raw, formula, "Received zone", dataset=review.dataset, revision=0, approved=True)
    workspace = Workspace(source, raw, Review(dataset=repr(source.identity)), None, {}, "modelling", {}, None,
                          versions=versions, working_copy=False)
    restored = restore_workspace(save_workspace(workspace)).versions.original_review
    assert restored.materialize(raw)[0]["Received zone"].tolist() == ["east", "", "港"]
    restored.undo()
    assert "Received zone" not in restored.materialize(raw)[0]
    restored.redo()
    assert restored.materialize(raw)[0]["Received zone"].tolist() == ["east", "", "港"]

    archive = tmp_path / "aligned.mvdisk"
    with ExitStack() as stack:
        source = stage(stack, tmp_path / "routes.csv", data)
        revisions = source.owner.versions
        revision = revisions.transform("Original", 0, {"name": "Received zone", "operation": "Captured aligned values",
                                      "arguments": {"column": "Route (code)", "capture": payload}}, "Confirmed")
        write_archive(archive, source, DatasetVersions.initialize(source),
                      {"role": "Original", "mappings": {}, "policies": {}, "display": DEFAULTS}, "Aligned")
        reopened, _, _ = read_archive(archive, stack)
        owner = reopened.owner
        with owner.reader(include_profile=False) as reader:
            assert [(record.source_id, record.values[-1]) for record in reader.iter_records()] == [
                (ids[0], "east"), (ids[1], ""), (ids[2], "港")]
        owner.versions.move("Original", revision, "Undo")
        with owner.reader(include_profile=False) as reader:
            assert "Received zone" not in reader.info.columns
        owner.versions.move("Original", 0, "Redo")
        with owner.reader(include_profile=False) as reader:
            assert [record.values[-1] for record in reader.iter_records()] == ["east", "", "港"]

    with pytest.raises(ValueError, match="multiple values"):
        aligned_payload("duplicate", [(ids[0], "x"), (ids[0], "y")])


def test_named_sql_numeric_stage_keeps_whitespace_null_and_native_custom_cast():
    from concurrent.futures import Future
    from threading import Event

    from metricverity.sql_analytics_ui import _capture_query

    table = pd.DataFrame({"Elapsed (s)": ["12.5", " \t", "2.5"], "Bay": ["A", "B", "C"]})
    query, parameters = build_query("AVG", tuple(table.columns), {"field": "Elapsed (s)"})
    future = Future()
    _capture_query(future, Event(), query, parameters, table, (), ("Elapsed (s)",))
    result, capture, _, _ = future.result()
    try:
        assert result.rows == ((7.5,),)
    finally:
        capture.cleanup()

    future = Future()
    _capture_query(future, Event(), 'SELECT SUM(CAST("Bay" AS REAL)) FROM dataset', (), table, ())
    result, capture, _, _ = future.result()
    try:
        assert result.rows == ((0.0,),)
    finally:
        capture.cleanup()
