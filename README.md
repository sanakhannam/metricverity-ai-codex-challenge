<p align="center">
  <img src="assets/metricverity-logo.svg" alt="MetricVerity AI logo" width="96" height="96">
</p>

<h1 align="center">MetricVerity AI</h1>

<p align="center"><strong>Don't Just Analyse Data. Verify It.</strong></p>
<p align="center">An Open-Source, Evidence-Driven Data Analytics Platform</p>
<p align="center">Developed by Sana Khannam</p>

## Overview

MetricVerity AI is an open-source, evidence-driven data analytics platform designed to transform raw, imperfect data into reliable, actionable insights.

It brings the entire analytical lifecycle into a unified platform, from data ingestion, profiling, validation, cleaning, transformation, and modelling to analytical calculations, visualization, business insights, reporting, and automation.

Designed for data analysts, business analysts, and organizations, MetricVerity AI goes beyond conventional analytics by preserving original data, enabling controlled transformations, maintaining revision history, and connecting analytical results to supporting evidence.

Its goal is to make data analytics more reliable, transparent, reproducible, and trustworthy.

## Why MetricVerity AI?

Reliable decisions begin with reliable data. Missing values, duplicate records, inconsistent formats, incorrect calculations, and undocumented transformations can undermine even the most sophisticated dashboards.

Analytical workflows often span multiple tools, making it difficult to maintain consistency, trace changes, reproduce results, and verify the evidence behind business decisions.

MetricVerity AI addresses these challenges through five core principles:

- **Data Integrity:** Preserve original data and apply controlled corrections to a Working Copy.
- **Transparency:** Make data transformations, calculations, and analytical decisions traceable.
- **Verification:** Connect analytical results to supporting data, calculations, and evidence.
- **Reusability:** Design analytical capabilities to work across different domains, schemas, and dataset sizes.
- **Unified Analytics:** Bring data preparation, modelling, business intelligence, reporting, and automation into one platform.

MetricVerity AI is built around a fundamental belief: an insight is only as trustworthy as the data and evidence behind it.

## Live application

Open [MetricVerity AI on Streamlit Community Cloud](https://metricverity-ai.streamlit.app/) to use the hosted application. The [local setup](#run-locally) runs a separate instance on your machine.

## Key capabilities

- Import and profile supported files or data connections. Inspect missing values, duplicates, inferred types, and field mappings.
- Review individual or eligible bulk corrections with stable row IDs, before-and-after values, and Undo/Redo.
- Connect tables, validate relationships, and run supported Formula Studio calculations against the current revision of the active dataset role and apply captured numeric scalars to every retained row or to one row selected through the searchable Source Row ID dropdown.
- Create KPIs and charts, ask supported business questions, and inspect the calculation, contributing rows, and exclusions.
- Collect revision-pinned reports, export a checksummed Evidence Pack, and download or restore portable workspaces.
- Run supported workflows manually and compare selected DataFrame and SQLite calculations with an independent benchmark reference.

## Application workspaces

| Workspace | What you can do |
|---|---|
| Upload & Connect Data | Load synthetic samples, validate uploads or supported connections, and restore workspaces. |
| Profile & Validate Data | Check quality, confirm field mappings, and inspect the selected dataset revision. |
| Clean & Transform Data | Review findings, preview corrections, and inspect the audit trail. |
| Data Integration & Modelling | Connect tables, validate keys and cardinality, and calculate results in Formula Studio. |
| Analytics, KPIs & Dashboards | Generate revision-linked KPIs and charts, and build and save supported dashboards on DataFrame and SQLite. |
| Business Insights & Root Cause | Ask supported analytical questions and trace answers to calculations and data. |
| Reports & Export | Select captured results and export reports, tables, or evidence. |
| Automation & Workspace Management | Run configured workflows, review run history, and manage portable workspaces. |
| Settings & Benchmark Lab | Set display preferences and run supported benchmarks on DataFrame and SQLite. |

## System architecture

Streamlit provides the interface. The application separates ingestion, validation, review, calculation, and report generation. Supported small datasets use DataFrame execution. Larger staged datasets use disk-backed SQLite for full-revision queries and bounded page reads. The imported Original is immutable. A Working Copy starts from a known revision, and approved changes retain stable row IDs and an audit trail. [Architecture](docs/ARCHITECTURE.md)

## Engineering highlights

- **Reproducible reconciliation:** In Synthetic Sales, removing one reviewed duplicate changes the total from **964.00 to 844.00**. The **120.00** difference traces to source row 5.
- **Bounded large-file processing:** A recorded local Chrome run uploaded **110,520,983 bytes** in acknowledged chunks, activated **120,001 rows**, and matched an independently calculated source checksum. The timing and memory figures apply to the recorded setup.
- **Revision-linked reporting:** Saved receipts retain the captured revision and analytical evidence, so a report can still be inspected after the underlying workspace changes.

[Measurements and verification](docs/ENGINEERING_EVIDENCE.md)

## Getting started

Use standard **CPython 3.14**. Local verification used **3.14.7**. From the repository root, create an environment and install the pinned dependencies:

```sh
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

The bundled synthetic samples require no application secrets.

### Run locally

From the repository root with the environment active:

```sh
python -m streamlit run app.py --server.address=127.0.0.1
```

Once Streamlit starts, open [http://127.0.0.1:8501/](http://127.0.0.1:8501/) and select **Upload & Connect Data → Sample Dataset → Synthetic Sales**.

## Testing and reproducibility

```sh
python -m pip check
python -m pytest -q -p no:cacheprovider tests
```

The included focused suite recorded **185 passing tests** on Python 3.14.7. It covers cleaning, reconciliation, integration, calculations, selected reports, and download integrity. [Reproduction details](docs/ENGINEERING_EVIDENCE.md#reproduce-the-synthetic-sales-reconciliation)

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Workspaces and engine coverage](docs/WORKSPACES.md)
- [Engineering evidence and development timeline](docs/ENGINEERING_EVIDENCE.md)
- [Changelog](CHANGELOG.md)

## Known limitations

Supported operations, chart types, and automation steps vary by engine. Dashboard Designer supports both engines. Benchmark Lab runs SUM, AVERAGE, MEDIAN, COUNT and Processing Performance on either engine. Results can be downloaded as JSON, collected in reports and restored from an archive that includes Saved Reports & Evidence. Workflow execution is manual. Portable workspace archives are unencrypted. [Full limitations](KNOWN_LIMITATIONS.md)

## License

Licensed under the [MIT License](LICENSE). See the [third-party notices](THIRD_PARTY_NOTICES.md) for upstream attribution and licence terms.
