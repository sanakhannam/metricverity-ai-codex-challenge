# Public walkthrough plan

Target an edited cut below three minutes. Use the real UI, show visible results briefly, and remove load and upload waits. Public video link: **Pending owner recording and publication**.

## Owner-selected Retail recording fixture

The following separately downloaded synthetic files are outside this source snapshot:

- `metricverity_retail_10000.csv` — 10,000 records and 30 columns, as supplied by the owner.
- `metricverity_product_master.csv` — reference table.
- `metricverity_demo_issue_key.csv` — intended issues.
- `metricverity_demo_expected_results.txt` — independent expectations.

The owner will rehearse these files separately. This edition makes no claim that the new fixture has passed app verification. Before recording, confirm the actual headers, valid reference key, supported questions and formulas, expected values, and export behavior against the supplied materials. Establish one reviewed Working Copy and keep the same revision through charts, answers, and reports. If the main file activates on the disk-backed route, use a clearly labelled separate DataFrame clip for Benchmark Lab. SQLite Benchmark Lab execution is unavailable.

| Cut | Workspace | Screen beat |
|---|---|---|
| 0:00–0:13 | Upload & Connect Data | Explain the finance or operations reporting problem. Upload the Retail CSV and show the validated candidate. |
| 0:13–0:26 | Profile & Validate Data | Show source size, quality counts, and relevant field mappings. |
| 0:26–0:47 | Clean & Transform Data | Make a Working Copy. Use one issue from the key. Show the original value, human review, and final decision. |
| 0:47–1:14 | Data Integration & Modelling | Attach the Product Master, validate the rehearsed key and cardinality, and show one supported revision-pinned calculation. Show SQL and Excel-compatible paths only when both match the independent expectation. |
| 1:14–1:36 | Analytics, KPIs & Dashboards | Generate a KPI and a compatible comparison chart using the reviewed revision. |
| 1:36–1:56 | Business Insights & Root Cause | Ask a rehearsed, schema-specific question; show the answer, calculation, and contributing evidence. Explain the difference between a measured result and a possible cause. |
| 1:56–2:15 | Reports & Export | Select captured receipts, preview the report, and prepare one format for download. |
| 2:15–2:32 | Automation & Workspace Management | Show a manual profiling run and its receipt, plus portable workspace download/restore guidance. |
| 2:32–2:50 | Settings & Benchmark Lab | Show a supported DataFrame accuracy benchmark, identify any separate synthetic fixture on screen, and close with the live, repository, and video references in the final submission package. |

## Verified reproducible example: Synthetic Sales

Use **Upload & Connect Data → Sample Dataset → Synthetic Sales** (`synthetic_sales.csv`) to reproduce the existing engineering example. View **Profile & Validate Data**, then explicitly make a Working Copy. In **Clean & Transform Data**, select **Exact duplicate**, run **Search Findings**, and approve the removal of source row **5**, which repeats row **4**. The Original retains 12 records and the Working Copy retains 11.

For the approved Working Copy, use **Analytics, KPIs & Dashboards → KPI Builder → Aggregation: SUM → Measure Column: Sales Amount → Generate KPI**. Expected reviewed total: **844.00** from **10** contributing values. Original total: **964.00** from **11** contributing values. In Reports & Export, use the collected KPI receipt to show the revision and evidence. This historical Sales result provides a reproducible fallback if the Retail recording fixture needs additional rehearsal.

[Engineering evidence](ENGINEERING_EVIDENCE.md) · [Live application](https://metricverity-ai.streamlit.app/)
