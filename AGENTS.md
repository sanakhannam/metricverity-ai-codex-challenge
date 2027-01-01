# AGENTS.md — Contributor Instructions

## 1. Project Identity

**Project:** MetricVerity AI  
**Core engineering principle:** Implement Once. Work Anywhere.

MetricVerity AI is an evidence-driven data analytics application designed to support reliable, traceable and reproducible analytical workflows across supported datasets and processing engines.

## 2. Session Initialization

Before making changes:

- Read `README.md`, `CHANGELOG.md` and `KNOWN_LIMITATIONS.md`.
- Review the architecture, workspace guide and engineering evidence in `docs/`.
- Inspect the current working tree and recent Git history.
- Identify the last verified milestone.
- Preserve existing functionality and unrelated working changes.

Do not rebuild working components unnecessarily.

## 3. Development Workflow

Follow the eight-stage development lifecycle:

1. Understand
2. Plan
3. Build
4. Test
5. Review
6. Document
7. Ship
8. Automate

Work through meaningful, clearly scoped milestones. Batch related implementation, verification and corrections to minimize repetitive work.

Explain significant architectural decisions before implementation. Record actual outcomes, unresolved issues and verification results.

## 4. Implement Once. Work Anywhere.

- Prefer reusable, domain-independent implementation.
- Derive analytical behavior from actual dataset schemas.
- Avoid dataset-specific patches and hardcoded business assumptions.
- Share validation, calculation and presentation contracts wherever practical.
- Use appropriate engine-specific adapters when storage and execution models differ.
- Maintain consistent owner-approved interfaces across supported processing engines.
- Verify generalization using unseen schemas, multiple dataset sizes and different business domains.
- Do not claim complete engine parity without supporting evidence.

## 5. Workspace Integrity

Preserve supported functionality across all nine workspaces:

1. Upload & Connect Data
2. Profile & Validate Data
3. Clean & Transform Data
4. Data Integration & Modelling
5. Analytics, KPIs & Dashboards
6. Business Insights & Root Cause
7. Reports & Export
8. Automation & Workspace Management
9. Settings & Benchmark Lab

Evaluate cross-workspace dependencies before changing shared components.

## 6. Data Integrity and Analytical Reliability

- Keep ingestion, validation, calculation and presentation responsibilities appropriately separated.
- Preserve immutable original data and stable source row identifiers.
- Apply supported corrections to the Working Copy.
- Require review for uncertain corrections.
- Preserve revision lineage and supported Undo/Redo behavior.
- Use deterministic calculations where applicable.
- Expose calculation inputs, formulas, assumptions and source evidence.
- Validate uploads and remote inputs.
- Use constrained formulas and read-only analytical queries where appropriate.
- Gate charts, KPIs, forecasts and business conclusions on available data and supported analytical capabilities.
- Never present unsupported causal conclusions as verified findings.

## 7. Testing and Acceptance

Use the documented project environment and dependency requirements.

For each implementation milestone:

- Run relevant automated tests.
- Verify applicable DataFrame and SQLite execution paths.
- Include cross-domain and unseen-schema checks where relevant.
- Verify original-data preservation and revision integrity.
- Check existing functionality for regressions.
- Record actual test commands, outcomes and limitations.
- Distinguish historical test results from fresh verification.

Do not fabricate passing results or claim unsupported functionality.

## 8. Documentation and Evidence

Maintain accurate documentation covering:

- Architecture and implementation decisions.
- Supported workspace functionality.
- Development milestones.
- Test results and engineering benchmarks.
- Known limitations and deferred capabilities.
- Relevant Codex capabilities and recorded development evidence.

Preserve genuine evidence and timestamps. Clearly identify retrospective documentation and unavailable metadata.

Use professional English for code, comments, application text and public documentation.

## 9. Security, Privacy and Licensing

- Use clearly labelled synthetic data or appropriately licensed public data.
- Protect credentials, API keys, personal information and confidential business records.
- Do not publish private repository contents, restricted datasets, unsanitized transcripts, local workspace archives or confidential evidence.
- Preserve licensing and third-party attribution.
- Inspect files and staged changes for sensitive information before publication.

## 10. Git and Release Management

- Preserve existing Git history.
- Stage only reviewed, authorized changes.
- Use meaningful commit messages.
- Never fabricate or backdate commits.
- Do not force-push.
- Obtain explicit owner approval before committing, configuring remotes, pushing or deploying.
- Keep private development repositories separate from public submission repositories.
- Verify the published revision and report deployment uncertainty accurately.

## 11. Completion and Handoff

At the end of each milestone, report:

- Implemented changes.
- Files affected.
- Verification performed.
- Actual test results.
- Known limitations and blockers.
- Verified commit SHA, when available.
- Recommended next action.

Stop for owner review before advancing to a new major milestone.

Prioritize correctness, reproducibility, traceability, maintainability and responsible use of development resources.
