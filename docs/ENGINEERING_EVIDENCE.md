# Engineering evidence

## Development timeline

| Milestone | Decision and recorded result |
|---|---|
| Early MVP | Separate import, reviewed cleaning, deterministic calculation, and report generation. The Synthetic Sales fixture showed that one removable duplicate accounted for the entire 120.00 difference in sales. |
| Import and restore validation | A valid workspace archive exceeded the former upload transport limit. The updated transport envelope admitted it while retaining importer-specific validation. |
| Disk-backed processing | Chunked DataFrame parsing still required final materialization and produced inconsistent latency and memory gains. SQLite staging enabled full-data scans, late-row lookups, and paged reads, with a setup and temporary-storage cost. |
| Versioned data and calculations | Stable row IDs and immutable raw inputs support explicit Working Copy operations. Transaction and revision checks protect approved changes. Cross-engine modelling replays used 37-row DataFrame and 100,001-row SQLite fixtures and covered integration, aligned columns, stale-revision guards, Undo/Redo, and archive replay. The recorded modelling checkpoint passed 138 focused Python checks. |
| Analysis and reporting | Insights checks exercised synthetic retail, HR and manufacturing schemas. Selected report exports recorded 67 focused Python passes and paired Chrome checks on 23 and 100,001 rows. Saved receipts preserve each captured revision. |
| Hosted transfers | Downloads use acknowledged 1 MiB chunks and integrity checks. A local 33 MiB fixture matched its SHA-256 through a test browser writable-file handle. The browser fallback accepts complete files through 32 MiB. |

## Historical measurements

- **Large synthetic CSV:** 110,520,983 bytes and 120,001 rows. A local backend run staged and profiled it in **4.447 seconds** with **118.1 MiB process peak RSS**. A separate local Chrome run reached a validated candidate in **9.48 seconds** with **218.5 MiB whole-server-process peak RSS**. The checksum, last source row, and full-dataset filtering were verified. The two runs measure different workload boundaries.
- **Portable evidence:** In a separate Chrome run, a **118,470,988-byte** SQLite workspace restored in a fresh session. The archive retained captured KPI and formula receipts.
- **Public workspace flow:** A signed-out browser replay successfully downloaded, reset, and restored a 29-row DataFrame workspace and a 100,001-row SQLite workspace. Those results describe the deployment tested at the time.

## Reproduce the Synthetic Sales reconciliation

1. In **Upload & Connect Data**, choose **Sample Dataset → Synthetic Sales** from the [bundled fixture](../data/synthetic_sales.csv). Confirm replacement if a dataset is already active.
2. In **Profile & Validate Data**, check that Original has **12 records**, **6 columns**, **3 missing cells**, and **1 duplicate**.
3. Create a **Working Copy**. In **Clean & Transform Data**, search for **Exact duplicate** and approve removal of source row **5**, which repeats row **4**. The Working Copy retains **11 rows**.
4. In **Analytics, KPIs & Dashboards → KPI Builder**, generate **SUM** for **Sales Amount** on the Working Copy. The result is **844.00** from **10 contributing values**. On Original, the same calculation gives **964.00** from **11 contributing values**. The removed row contributes **120.00**.
5. Add the KPI result to a report and inspect its captured revision in **Reports & Export**.

## Verification

The [included test suite](../tests/) recorded **185 passing tests** on CPython **3.14.7**, covering reviewed corrections, integration, SQL presets, date formulas, selected report exports, and download isolation and integrity. The application startup and bundled Sales profile were smoke-tested using the installed pinned dependencies.

See the [README test command](../README.md#testing-and-reproducibility). Run `python -m scripts.scalable_stage_benchmark` for a fresh synthetic scale measurement on your own machine. The script generates input and uses temporary storage.
