from contextlib import ExitStack
from hashlib import sha256
from zipfile import ZipFile

import pytest

from metricverity.derived_tables import active_references, change, name_at
from metricverity.dataset_state import DatasetVersions, DiskSource
from metricverity.disk_relationship_ui import ColumnSource, column_values
from metricverity.disk_workspace import read_archive, write_archive
from metricverity.preferences import DEFAULTS
from metricverity.relationship_analysis import validate_relationship
from metricverity.staged_dataset import open_staged_dataset
from metricverity.workspace import WorkspaceError


def stage(stack, path, payload):
    path.write_bytes(payload)
    identity = (("Upload File", path.stem), path.name, sha256(payload).hexdigest(), None)
    with path.open("rb") as stream:
        owner = stack.enter_context(open_staged_dataset(stream, identity, scalable=True))
    owner.enable_versions()
    with owner.reader(include_profile=False) as reader:
        columns = reader.info.columns
    return DiskSource(identity, owner, path, len(payload), tuple((col, "str", "") for col in columns))


def test_disk_reference_portable_pinned_relationship_and_integrity(tmp_path):
    main = b"Key,Amount\n001,10\n001,20\n002,25\n,30\n"
    secondary = b"Key,Label,Amount\n001,One,10\n002,Two,25\n003,Three,99\n"
    archive = tmp_path / "workspace.mvdisk"
    with ExitStack() as stack, ExitStack() as ref_stack:
        source = stage(stack, tmp_path / "main.csv", main)
        ref = stage(ref_stack, tmp_path / "reference.csv", secondary)
        source.owner.adopt_reference(ref, ref_stack, lambda _: None)
        versions = DatasetVersions.initialize(source)
        evidence = validate_relationship(
            column_values(ColumnSource(source, "Original", 0, ("Key", "Amount")), "Key"),
            column_values(ColumnSource(ref, "Original", 0, ("Key", "Label")), "Key"),
        )
        assert (evidence.cardinality, evidence.source.blanks, evidence.reference.matched_rows) == ("*:1", 1, 2)
        pin = (versions.original.version_id, "0")
        settings = {"role": "Original", "display": DEFAULTS, "mappings": {}, "policies": {},
                    "dismissed_relationships": {ref.identity[2]: [("Key", "Label")]},
                    "relationships": {ref.identity[2]: (("Key", "Key", "*:1", pin),
                                                        ("Amount", "Amount", "1:1", pin))}}
        created = {"revisions": ["reference.csv"], "cursor": 0,
                   "parent": {"identity": list(source.identity[1:]), "revision": "0"}}
        renamed = change(created, "rename", "Confirmed lookup output")
        removed = change(renamed, "remove")
        settings["derived_tables"] = {ref.identity[2]: removed}
        settings["relationship_layout"] = {"primary": [180, 92], ref.identity[2]: [610, 240]}
        write_archive(archive, source, versions, settings, "Relationship fixture")
    with ExitStack() as stack:
        restored, _, settings = read_archive(archive, stack)
        assert settings["relationships"][ref.identity[2]] == (("Key", "Key", "*:1", pin),
                                                                 ("Amount", "Amount", "1:1", pin))
        assert settings["dismissed_relationships"] == {ref.identity[2]: [["Key", "Label"]]}
        assert restored.owner.references[ref.identity[2]].source_path.read_bytes() == secondary
        assert settings["relationship_layout"] == {"primary": [180, 92], ref.identity[2]: [610, 240]}
        history = settings["derived_tables"]
        assert not active_references(restored.owner.references, history, lambda item: item)
        history[ref.identity[2]] = change(history[ref.identity[2]], "undo")
        assert name_at(history[ref.identity[2]]) == "Confirmed lookup output"
        assert active_references(restored.owner.references, history, lambda item: item)[ref.identity[2]].identity[1:] == ref.identity[1:]
        assert name_at(change(history[ref.identity[2]], "redo")) is None
        restored.owner.remove_reference(ref.identity[2])
        with restored.owner.reader() as reader:
            assert reader.info.records == 4
    assert (tmp_path / "main.csv").read_bytes() == main
    invalid = tmp_path / "bad.mvdisk"
    with ZipFile(archive) as original, ZipFile(invalid, "w") as target:
        for name in original.namelist():
            target.writestr(name, b"Key,Label\n999,Other\n" if name == "reference-0" else original.read(name))
    with ExitStack() as stack, pytest.raises(WorkspaceError, match="reference failed"):
        read_archive(invalid, stack)


def test_fixed_width_identifiers_can_cross_the_leading_zero_boundary():
    evidence = validate_relationship(iter(["099999", "100000"]), iter(["099999"]))
    assert evidence.cardinality == "1:1"
    assert evidence.source.matched_rows == 1


@pytest.mark.parametrize(("operation", "expected"), [
    ("Inner join", 6), ("Left join", 8), ("Right join", 7), ("Full outer join", 9),
    ("Cross join", 30), ("Lookup", None),
])
def test_table_integration_matches_independent_expected_counts(tmp_path, operation, expected):
    import pandas as pd

    from metricverity.table_integration import preview_integration
    from metricverity.table_integration_ui import _records

    left = b"Badge,Shift,Depth\nA,N,8\nA,N,9\nA,S,10\nB,N,12\nC,N,14\n,N,16\n"
    right = b"Bucket,Code,Mark\nN,A,R\nN,A,Q\nS,A,S\nN,B,T\nN,D,U\n"
    source_keys, reference_keys = ("Badge", "Shift"), ("Code", "Bucket")
    with ExitStack() as stack:
        primary = stage(stack, tmp_path / "depth.csv", left)
        secondary = stage(stack, tmp_path / "routing.csv", right)
        frames = tuple(pd.read_csv(path, dtype=str, keep_default_na=False).set_axis(
            range(1, count + 1)) for path, count in ((primary.source_path, 6), (secondary.source_path, 5)))
        disks = tuple(ColumnSource(source, "Original", 0, tuple(frame.columns))
                      for source, frame in zip((primary, secondary), frames, strict=True))

        def preview(tables):
            source, reference = tables
            return preview_integration(operation, tuple(source.columns), tuple(reference.columns),
                                       _records(source), _records(reference), source_keys, reference_keys)

        if expected is None:
            for tables in (frames, disks):
                with pytest.raises(ValueError, match="unique nonblank keys"):
                    preview(tables)
        else:
            frame_result, disk_result = preview(frames), preview(disks)
            assert frame_result == disk_result
            assert frame_result.result_rows == expected
            if operation != "Cross join":
                assert (frame_result.matched_source, frame_result.matched_reference,
                        frame_result.blank_source, frame_result.repeated_reference) == (4, 4, 1, 1)


@pytest.mark.parametrize(("operation", "expected"), [("Append", 5), ("Union", 3), ("Self join", 5)])
def test_integration_reordered_schema_and_self_matching(tmp_path, operation, expected):
    import pandas as pd

    from metricverity.table_integration import preview_integration
    from metricverity.table_integration_ui import _records

    with ExitStack() as stack:
        primary = stage(stack, tmp_path / "vessels.csv", b"Mooring,Payload\nA,5\nA,5\nB,8\n")
        secondary = stage(stack, tmp_path / "manifest.csv", b"Payload,Mooring\n5,A\n9,C\n")
        frames = tuple(pd.read_csv(source.source_path, dtype=str, keep_default_na=False)
                       for source in (primary, secondary))
        frames = tuple(frame.set_axis(range(1, len(frame) + 1)) for frame in frames)
        disks = tuple(ColumnSource(source, "Original", 0, tuple(frame.columns))
                      for source, frame in zip((primary, secondary), frames, strict=True))

        def preview(tables):
            source, reference = tables
            if operation == "Self join":
                reference = source
            return preview_integration(operation, tuple(source.columns), tuple(reference.columns),
                                       _records(source), _records(reference), ("Mooring",), ("Mooring",))

        frame_result, disk_result = preview(frames), preview(disks)
        assert frame_result == disk_result
        assert frame_result.result_rows == expected
        if operation == "Union":
            assert set(frame_result.rows) == {("A", "5"), ("B", "8"), ("C", "9")}


@pytest.mark.parametrize(("operation", "expected"), [
    ("Append", [("A",), ("A",), ("B",), ("A",), ("C",)]),
    ("Union", [("A",), ("B",), ("C",)]),
    ("Intersect", [("A",)]),
    ("Except", [("B",)]),
])
def test_sql_sets_align_different_headers_by_position(operation, expected):
    from metricverity.table_integration import preview_integration

    result = preview_integration(operation, ("Left field",), ("Right field",),
                                 enumerate([("A",), ("A",), ("B",)], 1),
                                 enumerate([("A",), ("C",)], 1), set_by_position=True)
    assert result.result_rows == len(expected)
    assert sorted(result.rows) == sorted(expected)
    assert result.columns == ("Left field",)


def test_lookup_returns_selected_field_and_keeps_unmatched_source_rows():
    from metricverity.table_integration import preview_integration

    result = preview_integration(
        "Lookup", ("Tube",), ("Barcode", "Location", "Comment"),
        [(1, ("T1",)), (2, ("T2",))], [(20, ("T1", "North", "ignore"))],
        ("Tube",), ("Barcode",), reference_output=("Location",),
    )
    assert result.columns == ("Source row ID", "Reference row ID", "Source · Tube", "Reference · Location")
    assert result.rows == (("1", "20", "T1", "North"), ("2", None, "T2", None))


@pytest.mark.parametrize(("operation", "expected"), [
    ("Append", [("A", "1", "", "1", "0"), ("A", "2", "", "1", "0"),
                ("A", "", "8", "0", "1"), ("B", "", "9", "0", "1")]),
    ("Union", [("A", "1", "8", "2", "1"), ("B", "", "9", "0", "1")]),
])
def test_saved_set_result_retains_parent_ids_and_multiplicity(tmp_path, operation, expected):
    import csv

    from metricverity.table_integration import preview_integration

    path = tmp_path / "set-result.csv"
    result = preview_integration(operation, ("Code",), ("Code",),
                                 [(1, ("A",)), (2, ("A",))], [(8, ("A",)), (9, ("B",))],
                                 csv_path=path, lineage='{"operation":"test"}')
    with path.open(encoding="utf-8-sig", newline="") as stream:
        headers, *rows = list(csv.reader(stream))
    assert result.result_rows == len(expected)
    assert headers == ["Code", "Source row ID", "Reference row ID", "Source occurrence count",
                       "Reference occurrence count", "Integration lineage"]
    assert [tuple(row[:-1]) for row in rows] == expected


def test_remote_reference_reuses_validated_public_csv_staging(tmp_path, monkeypatch):
    from metricverity import disk_relationship_ui

    payload = b"Tag,Value\nA-1,7\nA-2,12\n"

    def download(url, output, *, max_bytes):
        assert url == "https://example.invalid/reference.csv"
        assert max_bytes >= len(payload)
        output.write(payload)
        return "reference.csv"

    monkeypatch.setattr(disk_relationship_ui, "download_csv", download)
    with ExitStack() as stack:
        reference = disk_relationship_ui.stage_public_reference("https://example.invalid/reference.csv", stack)
        assert reference.identity[1] == "reference.csv"
        assert reference.identity[2] == sha256(payload).hexdigest()
        assert reference.identity[0][1].startswith("public-url:")
        assert reference.source_path.read_bytes() == payload
        with reference.owner.reader(include_profile=False) as reader:
            assert [record.values for record in reader.iter_records()] == [("A-1", "7"), ("A-2", "12")]
    assert not reference.source_path.exists()


def test_integration_evidence_streams_every_union_contributor():
    from metricverity.table_integration import preview_integration

    evidence = []
    result = preview_integration("Union", ("Code",), ("Code",),
                                 [(1, ("A",)), (2, ("A",))], [(8, ("A",)), (9, ("B",))],
                                 evidence_sink=evidence.append)
    assert result.result_rows == 2
    assert [row["values"] for row in evidence if row["kind"] == "result_row"] == [("A",), ("B",)]
    assert [(row["side"], row["parent_row_id"], row["values"]) for row in evidence[2:]] == [
        ("source", "1", ["A"]), ("source", "2", ["A"]),
        ("reference", "8", ["A"]), ("reference", "9", ["B"]),
    ]


def test_derived_local_resume_and_saved_state_are_revision_sensitive(tmp_path):
    from dataclasses import replace

    from metricverity.derived_tables import active_references, change, name_at
    from metricverity.review import Review
    from metricverity.workspace import Workspace, WorkspaceSource
    from metricverity.workspace_changes import has_unsaved_changes, mark_saved
    from metricverity.workspace_store import WorkspaceStore

    def load(filename, content):
        source = WorkspaceSource((("Upload File", filename), filename, sha256(content).hexdigest(), None), content)
        return source, source.read()

    source, frame = load("synthetic routes.csv", b"Route,Cargo\n10,Machinery\n")
    reference, rows = load("derived port.csv", b"Route,Hub\n10,west\n")
    digest = reference.identity[2]
    history = {"revisions": ["derived port.csv"], "cursor": 0,
               "parent": {"dataset": source.identity[2], "revision": "raw"}}
    original = Workspace(source, frame, Review(dataset=repr(source.identity)), {}, {},
                         "modelling", {}, None, references=((reference, rows),), derived_tables={digest: history})
    state = {}
    mark_saved(state, original)
    arranged = replace(original, relationship_layout={"primary": [90, 150], digest: [400, 80]})
    assert has_unsaved_changes(state, arranged)
    with pytest.raises(ValueError, match="valid derived"):
        change(history, "rename", "")
    assert not has_unsaved_changes(state, original)
    renamed = replace(arranged, derived_tables={digest: change(history, "rename", "Port assignment")})
    assert has_unsaved_changes(state, renamed)
    removed = replace(renamed, derived_tables={digest: change(renamed.derived_tables[digest], "remove")})
    assert has_unsaved_changes(state, removed)
    store = WorkspaceStore(tmp_path / "local-archive")
    saved = store.save_new(removed, "Port assignment workspace")
    reopened = store.resume(saved.workspace_id)
    assert reopened.derived_tables == removed.derived_tables
    assert reopened.relationship_layout == arranged.relationship_layout
    assert reopened.references[0][0].identity[1:] == reference.identity[1:]
    mark_saved(state, reopened)
    assert not has_unsaved_changes(state, reopened)
    undo = change(reopened.derived_tables[digest], "undo")
    assert name_at(undo) == "Port assignment"
    assert has_unsaved_changes(state, replace(reopened, derived_tables={digest: undo}))
    assert not active_references({digest: reopened.references[0][0]}, reopened.derived_tables, lambda item: item)


def test_relationship_receipt_distinguishes_current_confirmations_and_suggestions(monkeypatch):
    from types import SimpleNamespace

    import pandas as pd

    import metricverity.relationship_ui as model

    source = pd.DataFrame({"Path": ["001", "002"]})
    reference = pd.DataFrame({"Station": ["001", "002"]})
    identity = ("ref.csv", "fixture", None)
    pin = ("version", 3)
    link = ("Path", "Station", "1:1", pin)
    monkeypatch.setattr(model, "st", SimpleNamespace(session_state={
        "integration-relationships": {identity: (link,)},
        "integration-visible-suggestions": {identity: (link,)},
    }))
    captured = {}

    def collect(title, role, revision, formula, columns, result, context, **kwargs):
        captured.update({"title": title, "revision": revision, "context": context})

    monkeypatch.setattr(model, "collect_model_result", collect)
    model.relationship_report(True, source, "Routes", {identity: (SimpleNamespace(identity=identity), reference)},
                              pin, "Original", 3, lambda _: "Stations", "<div>diagram</div>")
    assert captured["title"] == "Relationship Database"
    context = captured["context"]
    assert context["diagram_html"] == "<div>diagram</div>"
    assert context["revision"] == pin
    links = context["connected_tables"][0]["relationships"]
    assert [link["status"] for link in links] == ["Confirmed", "Suggested"]
    assert links[0]["validation"]["matching_keys"] == 2
