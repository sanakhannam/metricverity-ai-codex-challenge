# Development timeline and engineering evidence

The commit IDs below identify private development milestones. They are provenance references. The source edition carries the reviewed runtime without the private repository history.

| Milestone | Engineering decision and recorded evidence |
|---|---|
| 6 Dec 2026 · Problem definition and MVP · `1f4cdd5`, `2714add`, `9c43726`, `5818dd4` | Start with an analyst's reconciliation problem. Separate data ingestion, reviewed cleaning, and evidence-backed calculation. Bundled Sales has 12 source rows and one exact duplicate. Removing source row 5 leaves 11 rows and explains the drop from 964.00 to 844.00. |
| 8–12 Dec · Deployment and review UX · `32de4b8`, `1d1e359` | A valid larger workspace restore failed at the old upload transport limit. The revised transport envelope admitted the archive while importer-specific checks still applied. Findings and effective decisions became explicit review surfaces. |
| 21–27 Dec · Scalability, source protection, and revision integrity · `f4ef0e5`, `a3cd83c`, `c2a34c3`, `247d2c6`, `2eab00f` | Chunked DataFrame parsing gave inconsistent memory and latency benefits while retaining final materialization. Bounded SQLite staging enabled complete scans, late-row queries, and paged reads, at a setup and disk cost. An immutable imported source, explicit Working Copy, transaction checks, and revision pins guarded edits and calculations. |
| Later verified working-tree batches based on `2eab00f` | These additions were verified locally before snapshot packaging. Paired 37-row DataFrame and 100,001-row SQLite modelling and formula replays covered cross-table execution, aligned columns, stale-revision guards, Undo/Redo and archive replay. The Workspace 4 checkpoint recorded 138 focused Python passes. Insights checks exercised unseen Retail, HR and manufacturing schemas. Reports Stage 2 recorded 67 focused Python passes and paired Chrome checks on 23 and 100,001 rows. Automation and benchmark flows were separately checked, including the safe SQLite benchmark gate. |
| 31 Dec · Private runtime snapshots · `74603c1`, `d6b5482`, `2d85d70` | The isolated release carried 180 reviewed runtime files. Hosted downloads use acknowledged 1 MiB chunks and verify transfer integrity. A 33 MiB local fixture matched its SHA-256 through a browser writable-file test handle. The bounded browser fallback rejects files above 32 MiB when direct-to-disk support is unavailable. The local loopback route remains gated. |

## Historical measurements

- **Large synthetic CSV:** 110,520,983 bytes and 120,001 rows. Backend stage and profile took 4.447 s, with 118.1 MiB process peak RSS. A separate local Chrome run took 9.48 s to a validated candidate and recorded 218.5 MiB whole-server-process peak RSS. The checksum, last source row, and full-dataset filtering were verified. The recorded browser and backend measurement boundaries differ.
- **Detailed evidence:** A separate Chrome run restored a 118,470,988-byte SQLite workspace in a fresh session. Selected report receipts preserve source-row identity and captured revision independently of later edits.
- **Sales accuracy:** The Original sum of 964.00 uses 11 contributing rows. The Working Copy sum of 844.00 uses 10 contributing rows. Removed source row 5 repeats source row 4 and contributes 120.00. A retained missing amount is still excluded.

After installing the pinned dependencies, the [selected tests](../tests/) cover review, reconciliation, cross-table integration, named SQL, date formulas, selected reports and session download guards. Run the [README verification command](../README.md#reproduce-the-evidence). The reproducible local scale experiment is available with `python -m scripts.scalable_stage_benchmark`. It generates synthetic input and uses temporary storage.

## Competition snapshot verification

The isolated source snapshot passed **185 selected tests** on CPython **3.14.7** using the existing project environment. Dependency consistency passed. The root application startup and bundled Sales profile were smoke-checked from the isolated directory: **12 rows, 6 columns, 3 missing cells, 1 duplicate**. This check reused the installed dependencies. A fresh dependency install and verification of the owner's separately supplied Retail files were outside this check.

## Hosted evidence boundary

The [live URL](https://metricverity-ai.streamlit.app/) is an existing deployment. The last recorded signed-out browser replay verified DataFrame and SQLite workspace download, reset, and restore for 29 and 100,001 records respectively, while the site still showed the earlier public control layout. The exact deployed commit for this competition edition remains unverified. Confirm the visible build and signed-out demo before recording.
