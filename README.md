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

## Core Capabilities & Application Workspaces

MetricVerity AI organizes the analytical lifecycle into nine interconnected workspaces, enabling users to move from raw data to evidence-backed business insights within a unified platform.

| No. | Workspace | Core Capabilities |
|---|---|---|
| 01 | **Upload & Connect Data** | Import supported CSV, TSV, Excel, JSON, JSONL, and PDF tables. Connect supported databases and APIs, import from URLs, manage connected tables, process large files through chunked uploads, and restore portable workspaces. |
| 02 | **Profile & Validate Data** | Automatically profile datasets, identify missing values and duplicates, inspect schemas and data types, validate semantic mappings, browse dataset records, and manage Original Dataset and Working Copy revisions. |
| 03 | **Clean & Transform Data** | Review data quality findings, approve or reject individual and eligible bulk corrections, handle duplicates and missing values, review outliers, perform manual corrections, compare reviewed records, and manage changes through revision history and Undo/Redo. |
| 04 | **Data Integration & Modelling** | Perform supported calculations through Formula Studio, validate and preview results, add supported outputs to columns or reports, connect tables, inspect relationships and cardinality, and perform supported joins, lookups, append, and union operations. |
| 05 | **Analytics, KPIs & Dashboards** | Build KPIs, perform aggregations and grouped analysis, create supported visualizations, design interactive dashboards, apply filters and slicers, and collect analytical outputs for reporting. |
| 06 | **Business Insights & Root Cause** | Ask natural-language analytical questions, explore schema-aware suggestions, investigate business patterns, perform supported diagnostic analysis, and inspect evidence-backed explanations and supporting calculations. |
| 07 | **Reports & Export** | Collect revision-linked analytical results, build and preview reports, preserve supporting evidence, and export supported reports, datasets, and evidence packages in multiple formats. |
| 08 | **Automation & Workspace Management** | Configure reusable workflows, execute supported automation steps manually, inspect run history, generate supported reports, and download or restore portable workspaces. |
| 09 | **Settings & Benchmark Lab** | Customize application preferences, run supported calculation accuracy and processing performance benchmarks, compare expected and actual results, inspect benchmark history, and export verification evidence. |

### Cross-Workspace Capabilities

- **Dual-Engine Execution:** In-memory DataFrame and disk-backed SQLite processing for supported workflows.
- **Multi-Technology Formula Studio:** Supported analytical operations across Excel, SQL, Python, Power Query M, Power BI/DAX, Tableau, Statistics, and PySpark.
- **Data Preservation:** Immutable Original Dataset and controlled Working Copy transformations.
- **Revision Management:** Stable source row identities, revision history, and supported Undo/Redo operations.
- **Evidence-Driven Analytics:** Analytical results linked to supporting calculations, dataset revisions, contributing records, and exclusions.
- **Flexible Reporting:** Supported PDF, DOCX, CSV, Excel, JSON, and evidence ZIP exports.
- **Workspace Portability:** Download and restore supported workspace data, configurations, reports, and analytical evidence.

Operation availability, visualization coverage, and execution capabilities vary by technology and processing engine.

For detailed functionality and engine coverage, see [Workspace Documentation](docs/WORKSPACES.md).

## End-to-End Workflow

MetricVerity AI connects data preparation, analytical execution, business intelligence, and verification into a unified analytical lifecycle.

```mermaid
flowchart TD
    A["01. Upload & Connect Data"] --> B["02. Profile & Validate Data"]
    B --> C["03. Clean & Transform Data"]
    C --> D["04. Data Integration & Modelling"]
    D --> E["05. Analytics, KPIs & Dashboards"]
    E --> F["06. Business Insights & Root Cause"]
    F --> G["07. Reports & Export"]
    G --> H["08. Automation & Workspace Management"]
    H --> I["09. Settings & Benchmark Lab"]
```

### From Raw Data to Verified Insights

1. **Ingest:** Import a dataset or establish a supported data connection.
2. **Understand:** Inspect the dataset structure, quality, and potential issues.
3. **Prepare:** Preserve the Original Dataset and apply reviewed corrections to a Working Copy.
4. **Model:** Integrate related data and perform supported analytical calculations.
5. **Analyze:** Explore KPIs, visualizations, and interactive dashboards.
6. **Investigate:** Ask business questions and examine supporting analytical evidence.
7. **Deliver:** Generate reports and export selected results with supporting evidence.
8. **Reuse:** Configure reusable workflows and preserve portable workspace states.
9. **Verify:** Compare supported calculations against independent benchmark references.

This workflow is flexible rather than strictly sequential. Users can revisit relevant workspaces, refine their analysis, and work with supported dataset revisions as their analytical objectives evolve.

Throughout the lifecycle, MetricVerity AI emphasizes original data preservation, controlled transformations, traceability, and evidence-driven analytical results.

## Architecture & Technology Stack

MetricVerity AI follows the engineering principle **"Implement Once, Work Anywhere."** Its modular, dual-engine architecture is designed to support reusable analytical capabilities across different domains, dataset schemas, and data sizes.

### Dual-Engine Execution

| Processing Engine | Purpose |
|---|---|
| **DataFrame Engine** | In-memory data processing and analytical execution. |
| **SQLite Engine** | Disk-backed data processing for larger datasets and bounded-memory workflows. |

The architecture combines shared application functionality with engine-specific execution, supporting consistent analytical workflows where implemented.

### Technology Stack

| Technology | Role |
|---|---|
| Python | Core application development and analytical logic |
| Streamlit | Interactive application interface |
| Pandas | DataFrame-based processing |
| SQLite | Disk-backed data storage and analytical execution |
| OpenAI Codex | AI-assisted software development |

For further information, see the [Architecture Documentation](docs/ARCHITECTURE.md).

## Codex-Assisted Development

MetricVerity AI was developed by Sana Khannam as an individual project for the Build with Codex — One-Month Build Challenge.

Development commenced on December 6, 2026, following workshop attendance on December 5, 2026.

OpenAI Codex supported the software development lifecycle through structured implementation, iterative verification and owner-guided review.

| Lifecycle Stage | Development Contribution |
|---|---|
| Understand | Requirements discovery, problem definition and analytical objectives |
| Plan | Architecture, implementation milestones and acceptance criteria |
| Build | Application development, integration and iterative refinement |
| Test | Automated testing, browser verification and independent calculation comparisons |
| Review | Defect investigation, owner acceptance and regression verification |
| Document | Contributor instructions, architecture and engineering evidence |
| Ship | Reviewed release preparation and public repository publication |
| Automate | Repeatable verification scripts, benchmarks and supported workflows |

The development process emphasizes reusable architecture, data integrity, traceability, reproducibility and responsible AI-assisted engineering.

### Development Evidence

The historical development evidence collection indexed 135 Codex sessions and 368 source artifacts, covering implementation decisions, testing, corrections, model usage and engineering verification. This inventory is not a claim that all original transcripts are public.

For the original development chronology and evidence methodology, see [Development History](docs/DEVELOPMENT_HISTORY.md).

For contributor requirements and engineering standards, see [AGENTS.md](AGENTS.md).

## Engineering Verification & Performance Evidence

MetricVerity AI has been evaluated through functional testing, independent calculation comparisons, cross-domain datasets, and large-file processing workflows.

| Verification Area | Recorded Evidence |
|---|---|
| **Large-File Processing** | Successfully processed a 110,520,983-byte CSV (approximately 105.4 MiB) containing 120,001 records using chunked upload and disk-backed processing. |
| **Cross-Domain Analytics** | Tested analytical workflows on Retail, Human Resources, and Manufacturing datasets containing up to 100,000 records. |
| **Calculation Accuracy** | Supported analytical calculations and formula operations evaluated through functional testing and independent reference comparisons for selected benchmarks. |
| **Dual-Engine Verification** | Supported analytical workflows evaluated across DataFrame and SQLite execution. |
| **Data Reconciliation** | Verified analytical differences following controlled data corrections against independently calculated expected results. |
| **Automated Testing** | A previous focused verification recorded 185 passing tests covering selected application functionality. This is historical evidence, not a fresh test result for the Codex Challenge release. |

These results represent recorded engineering verification under specific test conditions and do not imply unlimited scalability, complete engine parity, or guaranteed hosted performance.

For detailed measurements and reproducibility information, see [Engineering Evidence](docs/ENGINEERING_EVIDENCE.md).

## Getting Started & Testing

### Prerequisites

- Python 3.14 (locally verified with Python 3.14.7)
- Git

### Installation

Clone the repository:

```sh
git clone https://github.com/sanakhannam/metricverity-ai-codex-challenge.git
cd metricverity-ai-codex-challenge
```

Create a virtual environment and install the required dependencies using the instructions for your operating system.

#### macOS & Linux

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

#### Windows — PowerShell

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

#### Windows — Command Prompt (CMD)

```bat
py -3.14 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
```

### Run Locally

With the virtual environment active, run the following command on macOS, Linux, or Windows:

```sh
python -m streamlit run app.py --server.address=127.0.0.1
```

Open [http://127.0.0.1:8501/](http://127.0.0.1:8501/) in your browser.

Upload your dataset or explore the application using the bundled sample datasets, which require no application secrets.

### Testing and Reproducibility

Run the following commands from the repository root with the virtual environment active:

```sh
python -m pip check
python -m pytest -q -p no:cacheprovider tests
```

For recorded verification results, refer to [Engineering Verification & Performance Evidence](#engineering-verification--performance-evidence).

## Documentation

- [Contributor Instructions and Engineering Standards](AGENTS.md)
- [System Architecture](docs/ARCHITECTURE.md)
- [Application Workspaces & Engine Coverage](docs/WORKSPACES.md)
- [Engineering Evidence & Verification](docs/ENGINEERING_EVIDENCE.md)
- [Development History & Codex Lifecycle](docs/DEVELOPMENT_HISTORY.md)
- [Changelog](CHANGELOG.md)
- [Known Limitations](KNOWN_LIMITATIONS.md)

## Known Limitations

MetricVerity AI continues to evolve, with ongoing improvements to analytical coverage, scalability, and cross-engine consistency.

- Supported operations and features may vary across processing engines and analytical technologies.
- Processing capacity and performance depend on dataset characteristics, system resources, and hosting environments.
- Workflow automation currently requires manual execution.
- Portable workspace archives are not encrypted and should be stored and shared securely.

For detailed information, see [Known Limitations](KNOWN_LIMITATIONS.md).

## License

MetricVerity AI is released under the [MIT License](LICENSE).

Third-party dependencies and their respective licensing terms are documented in [Third-Party Notices](THIRD_PARTY_NOTICES.md).
