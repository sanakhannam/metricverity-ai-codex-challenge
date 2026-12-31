# MetricVerity AI

**Don't Just Analyse Data. Verify It.**

MetricVerity AI helps analysts explain why a business number changed after data review. It connects a reported value to its dataset revision, calculation, contributing rows, and review decisions. A finance analyst can reconcile a revenue adjustment, an operations analyst can investigate a downtime question, and a reporting team can share the supporting evidence with a reviewer.

**IRYS Challenge 02 competition edition** · Developed by **Sana Khannam**

- [Live application](https://metricverity-ai.streamlit.app/)
- **Public walkthrough video:** Pending owner recording and upload.
- [Known limitations](KNOWN_LIMITATIONS.md) · [MIT License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)

## Why it matters

| Judging criterion | What this project demonstrates |
|---|---|
| Product Sense | A single review-to-report workflow for analysts who need defensible numbers. On the bundled Synthetic Sales example, removing one reviewed duplicate changes the sales total from 964.00 to 844.00. The 120.00 difference traces to a specific source row. |
| Engineering Quality | DataFrame execution for supported small datasets, disk-backed SQLite for staged datasets, stable row IDs, immutable imported data, explicit Working Copy operations, controlled corrections, Undo/Redo, deterministic calculations, and revision-pinned exports. |
| Go-to-Market | An initial adoption hypothesis is that data and business analysts, finance teams, and operations teams could adopt the tool for recurring spreadsheet checks and evidence-backed reports. A pilot would test time to reconcile a discrepancy and whether a second reviewer can reproduce the published result. No commercial traction is claimed. |

## Workspaces

1. **Upload & Connect Data** — choose a synthetic sample, validate an upload or approved connection, or restore a portable workspace.
2. **Profile & Validate Data** — inspect completeness, repeats, field types, mappings, and selected revisions.
3. **Clean & Transform Data** — review findings, preview eligible bulk actions, apply verified changes, and inspect revision history and evidence.
4. **Data Integration & Modelling** — connect tables, validate relationships, run supported integrations, and use Formula Studio for controlled calculations.
5. **Analytics, KPIs & Dashboards** — calculate revision-bound KPIs, generate compatible charts, and compose supported DataFrame dashboards.
6. **Business Insights & Root Cause** — ask supported questions, clarify ambiguous fields, and inspect calculations, coverage, and evidence.
7. **Reports & Export** — select captured results and export shareable documents, tables, or a checksummed Evidence Pack.
8. **Automation & Workspace Management** — run supported workflows manually, inspect run history, and manage workspace downloads.
9. **Settings & Benchmark Lab** — set display preferences and run supported DataFrame accuracy and performance benchmarks.

See [workspace details](docs/WORKSPACES.md) and the [architecture](docs/ARCHITECTURE.md).

## Run locally

Use standard **CPython 3.14**, tested locally with **3.14.7**. From the repository root:

```sh
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip check
python -m streamlit run app.py --server.address=127.0.0.1
```

Open [http://127.0.0.1:8501/](http://127.0.0.1:8501/) and choose **Upload & Connect Data → Sample Dataset → Synthetic Sales**. No application secrets are needed for the bundled demo. The source release includes the Cloud-style entry point. Portable download and restore are available without a trusted-local launcher. For Streamlit Community Cloud, use the repository root and `app.py`, select Python 3.14, and leave Secrets empty for the synthetic demo.

## Reproduce the evidence

```sh
python -m pytest -q -p no:cacheprovider tests
```

This directory includes a selected test set and four bundled synthetic CSVs. A historical local Chrome run uploaded **110,520,983 bytes** in acknowledged chunks and activated **120,001 rows**, with an independently matched source checksum. Treat that measurement as evidence for the recorded setup. See [engineering evidence](docs/ENGINEERING_EVIDENCE.md) for measurement boundaries, the reproducible benchmark command, and release verification status.

The video plan uses the owner's separately supplied 10,000-row Retail dataset. [Demo preparation](docs/DEMO.md)
