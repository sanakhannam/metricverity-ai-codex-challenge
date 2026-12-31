"""Check shared selection, captured results and six selected export formats."""

import json
from zipfile import ZipFile

from openpyxl import load_workbook

from metricverity.report_collection import composition, grouped_reports, reinclude, selection_draft
from metricverity.report_document import build_document
from metricverity.reports import DatasetRevision, ReportFile, ReportScope, json_bytes, snapshot
from metricverity.selected_report_exports import FORMATS, write_selected


def test_selected_artifacts_exclude_unchecked_receipts(tmp_path):
    dataset = DatasetRevision("Upload File", "synthetic-harbor.csv", "a" * 64, None, None, 0, (), ())
    scope = ReportScope("Verified observation")
    reports = {}
    for title, value, origin in (("Harbor traffic", "971.125", "KPI Builder"),
                                 ("Maintenance detail", "211.3125", "Data Integration & Modelling")):
        report = snapshot(title, origin, "Original", dataset, scope, (
            ReportFile("result.json", "application/json", json_bytes({
                "section_key": "KPIs & Visualizations", "captured_details": {"Measured value": value},
            })),
        ), uses_mapping=False)
        reports[report.key] = report
    selected, excluded = reports
    draft = selection_draft({"selection": [], "removed_components": [excluded]}, reports)
    assert reinclude({"report-drafts": {"harbor": draft}}, "harbor", (excluded,))
    assert not draft["removed_components"]
    assert [group[0] for group in grouped_reports(reports)] == [
        "Data Integration & Modelling", "Analytics, KPIs & Dashboards",
    ]
    config = composition("Harbor analysis", "", reports, (selected,))
    document = build_document(config, reports, dataset)
    assert any(("Measured value", "971.125") in table.rows
               for section in document.sections for table in section.tables)
    for name, (extension, _) in FORMATS.items():
        path = tmp_path / f"report.{extension}"
        write_selected(path, name, config, reports, dataset, False)
        if name == "PDF":
            assert path.read_bytes().startswith(b"%PDF-")
        elif name == "Word":
            with ZipFile(path) as archive:
                content = archive.read("word/document.xml")
                assert b"971.125" in content and b"211.3125" not in content
        elif name == "Excel":
            book = load_workbook(path, read_only=True)
            try:
                cells = [value for sheet in book for row in sheet.values for value in row]
                assert 971.125 in cells and 211.3125 not in cells
            finally:
                book.close()
        elif name == "JSON":
            receipts = json.loads(path.read_bytes())["selected_receipts"]
            assert [item["receipt"]["key"] for item in receipts] == [selected]
        else:
            with ZipFile(path) as archive:
                content = b"".join(archive.read(member) for member in archive.namelist())
                assert b"971.125" in content and b"211.3125" not in content


def test_workspace_collection_selection_persists_without_deleting_evidence():
    from pathlib import Path

    from streamlit.testing.v1 import AppTest
    from metricverity.workspace import restore_workspace, save_workspace
    from metricverity.workspace_ui import CONTENTS, capture_workspace

    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run()
    app.button(key="nav:Dataset profile").click().run()
    app.button(key="source-report:Dataset profile").click().run()
    source, raw = app.session_state["loaded-dataset"]
    identity = source.identity
    key, = app.session_state["report_collections"][identity]
    app.button(key="nav:Export & Reports").click().run()
    item = next(item for item in app.checkbox if item.label == "Dataset profile and validation")
    assert item.value
    item.uncheck().run()
    assert next(button for button in app.button if button.label == "Preview Report").disabled
    state = app.session_state._state.filtered_state
    capture = capture_workspace(state, source, raw, "Export & Reports", "Selection fixture", CONTENTS)
    restored = restore_workspace(save_workspace(capture))
    assert restored.report_draft["unchecked_components"] == [key]
    assert key in restored.reports
    app.session_state["pending_workspace"] = restored
    app.run()
    assert not next(item for item in app.checkbox if item.label == "Dataset profile and validation").value
    next(item for item in app.checkbox if item.label == "Select All").check().run()
    assert next(item for item in app.checkbox if item.label == "Dataset profile and validation").value
    app.button(key=f"report-remove:{key}").click().run()
    assert key in app.session_state["report_collections"][identity]
    assert next(button for button in app.button if button.label == "Preview Report").disabled
    app.button(key="nav:Dataset profile").click().run()
    app.button(key="source-report:Dataset profile").click().run()
    app.button(key="nav:Export & Reports").click().run()
    assert next(item for item in app.checkbox if item.label == "Dataset profile and validation").value
    assert tuple(app.session_state["report_collections"][identity]) == (key,)


def test_sqlite_kpi_projection_and_collection_archive(tmp_path):
    from contextlib import ExitStack
    from dataclasses import asdict
    from hashlib import sha256

    from metricverity.analytics import Recipe
    from metricverity.dataset_state import DatasetVersions, DiskSource
    from metricverity.disk_business_reports import project_receipts
    from metricverity.disk_workspace import read_archive, write_archive
    from metricverity.preferences import DEFAULTS
    from metricverity.staged_dataset import open_staged_dataset

    data = b"Clinic,Booked Hours\nA,3.25\nB,7\n"
    source_path = tmp_path / "source.csv"
    source_path.write_bytes(data)
    identity = (("Upload File", "clinic-fixture"), "synthetic-clinics.csv", sha256(data).hexdigest(), None)
    archive = tmp_path / "clinic.mvdisk"
    with source_path.open("rb") as file, open_staged_dataset(file, identity, scalable=True) as owner:
        owner.enable_versions()
        source = DiskSource(identity, owner, source_path, len(data), ())
        versions = DatasetVersions.initialize(source)
        key = owner.evidence.save(source, title="Booked hours", section="KPI Builder", role="Original",
                                  revision=0, version_id=versions.original.version_id,
                                  recipe=Recipe("Booked hours", "sum", "Booked Hours"), conditions=())
        dataset, items = project_receipts(source, versions, {})
        assert items[key].is_current(dataset)
        config = composition("Clinic utilization", "", items, (key,))
        report = build_document(config, items, dataset)
        assert any(("Exact result", "10.25") in table.rows
                   for section in report.sections for table in section.tables)
        settings = {"role": "Original", "display": DEFAULTS, "mappings": {}, "policies": {},
                    "business_report_configurations": [asdict(config)],
                    "report_draft": {"title": config.title, "author": "", "unchecked_components": [key]}}
        write_archive(archive, source, versions, settings, "Clinic")

    with ExitStack() as stack:
        restored, versions, settings = read_archive(archive, stack)
        assert settings["business_report_configurations"] == (config,)
        assert settings["report_draft"]["unchecked_components"] == [key]
        dataset, items = project_receipts(restored, versions, {})
        output = tmp_path / "selected.json"
        write_selected(output, "JSON", config, items, dataset, False)
        receipt, = json.loads(output.read_text())["selected_receipts"]
        rows = receipt["evidence"]["captured-evidence.jsonl"]
        assert [row["source_row_id"] for row in rows if row["type"] == "record"] == [1, 2]
        assert next(row["value"] for row in rows if row["type"] == "result") == "10.25"
