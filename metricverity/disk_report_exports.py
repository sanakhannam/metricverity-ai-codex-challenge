"""Stream the evidence for a selected disk-backed dataset revision."""

import json

from metricverity.disk_versions import DiskVersions, REVISION_LINEAGE


def write_audit(db, info, output, provenance):
    """Write JSON Lines with revision, row, decision and navigation evidence."""
    fork = DiskVersions.fork_revision(db, info.version)
    revision = int(info.revision)

    def emit(kind, **fields):
        output.write(json.dumps({"type": kind, **fields}, ensure_ascii=False, separators=(",", ":")) + "\n")

    emit("metadata", format="metricverity-disk-audit", version=1, source=info.identity[1],
         source_sha256=info.identity[2], source_records=info.source_records, exported_records=info.records,
         columns=info.columns, role=info.version, revision=revision, **provenance)
    def source_page(row):
        if info.identity[1].lower().endswith(".pdf"):
            page, = db.execute("SELECT page FROM source_pages WHERE source_id=?", (row,)).fetchone()
            return {"source_page": page}
        return {}

    # Selected role history includes inactive branches. Original ancestry at the fork is
    # included for a Working Copy, without unrelated edits made later to the Original.
    history = REVISION_LINEAGE + """,
        inherited(id) AS (
            SELECT ? UNION SELECT r.parent FROM version_revisions r JOIN inherited ON r.id=inherited.id
        ), included AS (
            SELECT r.*, EXISTS(SELECT 1 FROM lineage l WHERE l.id=r.id) AS on_selected_lineage
            FROM version_revisions r WHERE role=? OR id IN inherited
        )
    """
    params = (revision, fork, fork, info.version)
    for row in db.execute(history + "SELECT * FROM included ORDER BY id", params):
        rev, role, parent, action, note, created, active = row
        emit("revision", revision=rev, role=role, parent=parent, action=action, note=note,
             created=created, on_selected_lineage=bool(active))
    for rev, definition, role, active in db.execute(history + """
            SELECT t.revision,t.definition,i.role,i.on_selected_lineage FROM version_transforms t
            JOIN included i ON i.id=t.revision ORDER BY t.revision""", params):
        emit("transformation", revision=rev, role=role, definition=json.loads(definition),
             on_selected_lineage=bool(active))
    for event in db.execute(history + """
            SELECT e.*,i.role,i.on_selected_lineage FROM version_events e
            JOIN included i ON i.id=e.revision ORDER BY e.revision,e.source_id""", params):
        rev, row, before, after, before_removed, after_removed, role, active = event
        emit("row_change", revision=rev, role=role, source_row_id=row, before=json.loads(before),
             after=json.loads(after), before_removed=bool(before_removed), after_removed=bool(after_removed),
             on_selected_lineage=bool(active), **source_page(row))
    for decision in db.execute(history + """,
            decisions AS (
                SELECT d.*,i.note,i.role,i.on_selected_lineage,
                       row_number() OVER(PARTITION BY d.row,d.col,d.kind
                                         ORDER BY i.on_selected_lineage DESC,d.revision DESC) AS priority
                FROM review_decisions d JOIN included i ON i.id=d.revision
            )
            SELECT * FROM decisions ORDER BY revision,row,col,kind""", params):
        rev, row, col, kind, issue, status, result, note, role, active, priority = decision
        emit("decision", revision=rev, role=role, source_row_id=row, column=col or None, finding=kind,
             issue=json.loads(issue), status=status, result=result, note=note, on_selected_lineage=bool(active),
             effective=bool(active and priority == 1), **source_page(row))
    for previous, current, action, created in db.execute(
        "SELECT previous,current,action,created FROM version_navigation WHERE role=? ORDER BY id", (info.version,)
    ):
        emit("navigation", role=info.version, previous=previous, current=current, action=action, created=created)
