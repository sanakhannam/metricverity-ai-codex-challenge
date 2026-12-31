# Architecture

`app.py` routes the Streamlit UI. Application modules live in `metricverity/`. Component JavaScript and styles live in `assets/components/`.

| Boundary | Implementation |
|---|---|
| Ingestion | Browser components acknowledge bounded chunks for supported uploads. Importers validate and stage input before activation. Remote inputs are validated separately. A failed candidate leaves the active dataset in place. See [browser upload](../metricverity/browser_upload.py) and [staged dataset](../metricverity/staged_dataset.py). |
| Execution | Supported small data uses DataFrame execution. Disk-backed SQLite readers support full-revision scans and bounded page reads for larger staged data. The UI does not depend on turning a disk-backed Original into a DataFrame. |
| Identity and review | Imported raw values and stable source IDs remain immutable. An Original view can have a reviewed revision. The app asks for an explicit destination when applicable, and a Working Copy forks an exact parent revision. Transactions, revision pins, and stale-result guards protect reviewed state. Undo/Redo uses the existing decision and revision ledgers. See [dataset state](../metricverity/dataset_state.py), [review ledger](../metricverity/review.py), and [disk revisions](../metricverity/disk_versions.py). |
| Calculation and evidence | Supported operations bind actual schema fields and capture inputs, exclusions, and provenance. Compatible paths reuse deterministic reducers. Constrained custom SQL reads isolated staged tables. Report selections preserve captured revisions. See [formulas](../metricverity/formulas.py), [Business Insights dispatch](../metricverity/business_dispatch.py), and [report collection](../metricverity/report_collection.py). |
| Portability and hosting | `.mvworkspace` and `.mvdisk` preserve supported workspace state and verify integrity on restore. The hosted entry point delivers selected files through the originating Streamlit session. The local loopback route remains guarded. See [workspace archive](../metricverity/workspace.py), [disk archive](../metricverity/disk_workspace.py), and [hosted transfer](../metricverity/hosted_download.py). |

[Workspace details](WORKSPACES.md) · [Known limitations](../KNOWN_LIMITATIONS.md)
