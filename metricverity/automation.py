"""Execute explicitly selected operations against one bound dataset version."""

from base64 import b64decode, b64encode
from dataclasses import asdict, dataclass
import sqlite3
import json
from hashlib import sha256
from time import monotonic
from uuid import uuid4

from reportlab.platypus import LayoutError

from metricverity.analytics import evaluate
from metricverity.automation_config import (
    ANALYTICS, CALCULATE, CLEAN, EVIDENCE, FAILURE, INSIGHTS, INTEGRATE, PROFILE, QUALITY,
    REPORT, REPORT_FAILURE, STALE, STEPS, MAX_ALERTS, MAX_RUNS, blank_state, dataset_key, require, run_status, utc_now,
)
from metricverity.automation_recipes import (
    component_spec, dashboard_spec, replay_calculation, replay_component, replay_dashboard, result_payload,
)
from metricverity.dataset_state import DiskSource, resolve_dataset
from metricverity.calculated_columns import ROW_TEMPLATES
from metricverity.cleaning_rules import BUSINESS, KEY, RELATION, RuleBook
from metricverity.executive_pdf import executive_pdf
from metricverity.exports import audit_json
from metricverity.formula_library import ENGINE_TEMPLATES
from metricverity.formulas import FormulaInputs, has_formula_result
from metricverity.insights import generate
from metricverity.objectives import schema_for
from metricverity.profiling import BUSINESS_COLUMNS, profile_columns
from metricverity.report_configuration import configuration_from
from metricverity.report_document import build_document, chosen_reports
from metricverity.report_exports import PDF, ZIP, EvidenceFile, csv_sheet, dataset_sheet, evidence_plan, evidence_zip, safe_filename
from metricverity.reports import JSON, DatasetRevision, json_bytes, profile_files

OUTPUT_LIMIT = 24 * 1024 * 1024
DEPENDENCIES = {
    CLEAN: (PROFILE,), INTEGRATE: (PROFILE, CLEAN), CALCULATE: (CLEAN, INTEGRATE),
    ANALYTICS: (CLEAN, INTEGRATE, CALCULATE), INSIGHTS: (CLEAN, INTEGRATE, CALCULATE),
    REPORT: (CLEAN, INTEGRATE, CALCULATE, ANALYTICS, INSIGHTS),
    EVIDENCE: (CLEAN, INTEGRATE, CALCULATE, ANALYTICS, INSIGHTS, REPORT),
}


@dataclass(frozen=True)
class Operation:
    step: str
    needs: str
    output: str
    unavailable: str = ""
    approval: str = ""


@dataclass(frozen=True)
class Artifact:
    name: str
    mime: str
    content: bytes

    def reference(self):
        return {"name": self.name, "sha256": sha256(self.content).hexdigest(), "size": len(self.content)}


def models(state, identity):
    workspaces = state.setdefault("automation-workspaces", {})
    if identity not in workspaces:
        prior = state.pop("automation-source-events", None)
        workspaces[identity] = prior if prior is not None else blank_state()
    return workspaces[identity]


def available_versions(state):
    versions = state.get("dataset_versions")
    return ("Original", "Cleaned") if (versions and versions.working) or "cleaning_review" in state else ("Original",)


def effective_mapping(columns, confirmed, *, full=False):
    return {key: value for key, value in confirmed.items()
            if value in columns and (full or key in BUSINESS_COLUMNS)}


DISK_STEPS = (PROFILE, CLEAN, INSIGHTS, REPORT, EVIDENCE)


def workflow(config, review, revision, reports, *, disk=False):
    report = config["report"]
    report_error = ""
    if report is None:
        report_error = "Save and select a report in Reports & Export first."
    else:
        try:
            chosen_reports(configuration_from(report, reports), reports, revision, False)
        except ValueError as error:
            report_error = str(error)
    data = config["analytics"]
    operations = (
        Operation(PROFILE, "Selected dataset version and applicable validation rules.",
                  "Column profile and findings with source row IDs."),
        Operation(CLEAN, "An explicitly approved reusable correction rule that applies to these records.",
                  "Review status.", "Reusable correction rules are unavailable in this application.",
                  "Review ambiguous findings in Clean & Transform Data. Individual past approvals stay row-specific."),
        Operation(INTEGRATE, "A Working Copy with configured local key, relationship or comparison checks.",
                  "Local relationship and rule validation results.",
                  "" if config["version"] == "Cleaned" and
                  any(review.policy.get(key) for key in ("key", "relationships", "comparisons")) else
                  "Configure local integrity rules for the Working Copy first. Cross-table joins and remote refresh are unavailable."),
        Operation(CALCULATE, "An approved calculated column or a saved calculation on this version.",
                  "Exact calculation results and source evidence.",
                  "" if config["calculation"] or (config["version"] == "Cleaned" and review.calculated_columns()) else
                  "Save an analysis in Data Integration & Modelling or approve a calculated column."),
        Operation(ANALYTICS, "Generated KPI, visualization or dashboard component recipes from this version.",
                  "Recalculated results, compatible presentation and source evidence.",
                  "" if data and (data["slots"] or (data["dashboard"] or {}).get("components")) else
                  "Generate a KPI, visualization or dashboard on this version, then update the automation."),
        Operation(INSIGHTS, "A supported saved business question with usable inputs.",
                  "Business answer, exact values, limitations and source evidence.",
                  "" if config["objective"] else "Generate Business Insights for a supported objective first."),
        Operation(REPORT, "A selected saved report with current captured evidence for this version.",
                  "PDF generated from the saved selection.", report_error),
        Operation(EVIDENCE, "At least one available selected evidence category.",
                  "ZIP with evidence and its checksummed manifest."),
    )
    if disk:
        from dataclasses import replace
        operations = tuple(
            replace(item, unavailable="This step has no SQLite workflow adapter.") if item.step not in DISK_STEPS
            else replace(item, unavailable="Select Generate Report and a saved report for a SQLite Evidence Pack.")
            if item.step == EVIDENCE and (REPORT not in config["steps"] or not config["report"]) else item
            for item in operations)
    return tuple(item for item in operations if item.step in config["steps"])


def notice(data, preferences, category, subject, issue, action, *, severity="Warning", repeat_resolved=True):
    if category not in preferences:
        return
    subject, issue = clean_text(subject, 1024), clean_text(issue)
    if any((item["category"], item["subject"], item["issue"]) == (category, subject, issue)
           and (not repeat_resolved or not item["resolved"]) for item in data["alerts"]):
        return
    if len(data["alerts"]) >= MAX_ALERTS:
        return
    data["alerts"].append({"id": uuid4().hex, "category": category, "severity": severity,
                           "when": utc_now(), "subject": subject, "issue": issue,
                           "action": action, "resolved": False})


def clean_text(value, limit=1000):
    return " ".join("".join(char if 32 <= ord(char) != 127 else " " for char in str(value)).split())[:limit]


def source_event(state, category, subject, issue, action, *, identity=None):
    identity = identity if identity is not None else state.get("active_dataset")
    if identity is not None:
        data = models(state, identity)
        notice(data, data["preferences"], category, subject, issue, action, repeat_resolved=category != STALE)
    else:
        data = state.setdefault("automation-source-events", blank_state())
        notice(data, data["preferences"], category, subject, issue, action, repeat_resolved=category != STALE)


def scan_stale(state, identity, review, confirmed):
    revision = DatasetRevision.from_state(state, review, confirmed)
    library = state.get("saved-report-configurations", {}).get(identity, ())
    reports = state.get("report_collections", {}).get(identity, {})
    stale = [config.title for config in library if any(
        key not in reports or not reports[key].is_current(revision) for key in config.entries)]
    for title in stale:
        source_event(state, STALE, title, "Saved report evidence belongs to an earlier revision or mapping.",
                     "Regenerate and collect the affected results before building a current report.")
    dashboard = state.get("analytics-dashboard")
    live = (*state.get("analytics-results", {}).values(), *(dashboard.components if dashboard else ()))
    for item in live:
        _, version, token = item.context
        current = revision.token(version, True)
        current["confirmed_mappings"] = {key: val for key, val in current["confirmed_mappings"].items()
                                         if key in BUSINESS_COLUMNS}
        if token != current:
            source_event(state, STALE, item.result.recipe.name, "Generated analytics use an earlier revision or mapping.",
                         "Refresh the affected analytical recipes.")
    saved = state.get("insights-result")
    if saved and saved[0][2] != revision.token(saved[0][1], True):
        source_event(state, STALE, "Business Insights", "The generated insight uses an earlier revision or mapping.",
                     "Regenerate the business objective on the current version.")


class NeedsReview(ValueError):
    """A selected operation needs an explicit human decision."""


class WorkflowRun:
    disk = False

    def __init__(self, state, source, raw, review, confirmed, config):
        self.state, self.source, self.raw, self.review, self.config = state, source, raw, review, config
        self.identity, self.version = source.identity, config["version"]
        self.original = raw
        versions = state.get("dataset_versions")
        if versions is None:
            self.frame = review.materialize(raw)[0] if self.version == "Cleaned" else raw
        else:
            selected = resolve_dataset(state, self.version)
            self.frame = selected.frame
            confirmed = dict(selected.mapping)
            self.raw = versions.fork_frame() if self.version == "Cleaned" else versions.raw.frame()
            if self.version == "Original":
                self.review = versions.original_review
        self.confirmed = effective_mapping(self.frame.columns, confirmed, full=True)
        self.mapping = effective_mapping(self.frame.columns, confirmed)
        self.inputs = FormulaInputs(self.frame, self.mapping)
        self.reports = state.get("report_collections", {}).get(self.identity, {})
        self.revision = DatasetRevision.from_state(state, review, self.confirmed)
        self.executed_pin = selected.data_revision if versions is not None else str(self.revision.review_number)
        self.processed_records = len(self.frame)
        self.data = models(state, self.identity)
        self.validation = None
        self.direct = {}
        self.outputs = []
        self.updates = {}

    def alert(self, category, issue, action, *, severity="Warning"):
        notice(self.data, self.config["preferences"], category, self.config["name"], issue, action, severity=severity)

    def json_file(self, name, data):
        return Artifact(name, JSON, json_bytes({"dataset": self.identity[1], "version": self.version,
                        "revision": self.revision.token(self.version, True), **data}))

    def validate_data(self):
        if self.validation is None:
            mapping = effective_mapping(self.raw.columns, self.confirmed, full=True)
            self.validation = RuleBook(self.raw, mapping, self.review.policy).inspect(
                self.review.source_view(self.raw)[0] if self.version == "Cleaned" else self.frame)
        return self.validation

    def profile(self):
        findings = self.validate_data().findings
        if findings:
            self.alert(QUALITY, f"Validation detected {len(findings)} applicable findings on {self.version}.",
                       "Review the affected source rows in Clean & Transform Data.")
        file = self.json_file("data-profile.json", {
            "records": len(self.frame), "profile": profile_columns(self.frame).to_dict("records"),
            "findings": [asdict(item) for item in findings],
        })
        self.direct["Dataset Profile"] = ((file.name, file.content),)
        return f"Profiled {len(self.frame)} records and identified {len(findings)} findings.", [file]

    def clean(self):
        if self.version == "Original":
            raise ValueError("Automated Original corrections are unavailable. Review individual findings in Clean & Transform Data.")
        findings = self.validate_data().findings
        if findings:
            self.alert(QUALITY, f"Validation detected {len(findings)} applicable findings on {self.version}.",
                       "Review the affected source rows in Clean & Transform Data.")
            raise NeedsReview(f"{len(findings)} findings require review. Reusable correction rules are unavailable.")
        raise ValueError("Reusable correction rules are unavailable. Existing approved row decisions are already applied.")

    def integrate(self):
        checks = self.validate_data()
        kinds = (RELATION, KEY, BUSINESS)
        findings = [item for item in checks.findings if item.kind in kinds]
        if findings:
            self.alert(QUALITY, f"Local integrity checks found {len(findings)} violations.",
                       "Review configured relationship, key and comparison rules against the source rows.")
            raise NeedsReview(f"{len(findings)} local integrity violations require review.")
        applicable = {kind: int(checks.scope[kind]) for kind in kinds}
        require(any(applicable.values()), "The configured integrity rules have no eligible rows to validate.")
        file = self.json_file("relationship-validation.json", {
            "relationships": self.review.policy.get("relationships", []),
            "key": self.review.policy.get("key", []), "comparisons": self.review.policy.get("comparisons", []),
            "records": len(self.frame), "applicable_checks": applicable, "violations": 0,
        })
        self.direct["Relationship Model"] = ((file.name, file.content),)
        return f"Validated local integrity rules on {len(self.frame)} records.", [file]

    def calculate(self):
        spec = self.config["calculation"]
        approved = self.review.calculated_columns() if self.version == "Cleaned" else {}
        values = []
        for name, batch in approved.items():
            values.append({"column": name, "formula": asdict(batch.calculated.formula),
                           "source_rows": [[row, value] for row, value in self.frame[name].items()]})
        report = {"approved_columns": values}
        if spec:
            result = replay_calculation(spec, self.inputs)
            require(has_formula_result(result, spec["key"], spec["key"] in ROW_TEMPLATES or spec["key"] == "custom"),
                    result.issue or "The saved calculation has no usable result.")
            report["saved_calculation"] = {
                **spec, "formula": spec["expression"] or ENGINE_TEMPLATES[spec["key"]].expression,
                "exact_result": result.summary, "groups": result.groups, "periods": result.periods, "modes": result.modes,
                "contributors": result.contributors,
                "rows": [{"source_row": row, "status": status, "calculated_value": result.values.at[row],
                          "inputs": {name: self.frame.at[row, name] for name in (
                              *spec["columns"], *((spec["group"],) if spec["group"] else ())
                          )}} for row, status in result.statuses.items()],
            }
        file = self.json_file("refreshed-calculations.json", report)
        self.direct["Calculation Evidence"] = ((file.name, file.content),)
        return f"Replayed {len(values)} approved calculated columns and {int(bool(spec))} saved calculation.", [file]

    def analytics(self):
        config = self.config["analytics"]
        revision = DatasetRevision.from_state(self.state, self.review, self.mapping)
        context = (self.identity, self.version, revision.token(self.version, True))
        slots = {slot: replay_component(saved, self.inputs, context)[0] for slot, saved in config["slots"].items()}
        dashboard = replay_dashboard(config["dashboard"], self.inputs, context, check_filtered=True) if config["dashboard"] else None

        def payload(component, filters=()):
            result = evaluate(self.inputs, component.result.recipe, filters) if filters else component.result
            return {**result_payload(component, result), "rows": result.evidence.to_dict("index")}

        file = self.json_file("refreshed-analytics.json", {
            "results": {slot: payload(component) for slot, component in slots.items()},
            "dashboard": {"name": dashboard.name, "layout": dashboard.layout, "filters": dashboard.filters,
                          "components": [payload(item, dashboard.filters) for item in dashboard.components]}
            if dashboard else None,
        })
        self.direct["Calculation Evidence"] = (*self.direct.get("Calculation Evidence", ()), (file.name, file.content))
        if self.state.get("active-version", "Original") == self.version:
            live = dict(self.state.get("analytics-results", {}))
            for slot, component in slots.items():
                current = live.get(slot)
                if current is None or json_bytes(component_spec(current)) == json_bytes(config["slots"][slot]):
                    live[slot] = component
            self.updates["analytics-results"] = live
            current = self.state.get("analytics-dashboard")
            if dashboard and (current is None or json_bytes(dashboard_spec(current)) == json_bytes(config["dashboard"])):
                self.updates["analytics-dashboard"] = dashboard
        return f"Refreshed {len(slots)} builder results and {len(dashboard.components) if dashboard else 0} dashboard components.", [file]

    def insights(self):
        question = self.config["objective"]
        inputs = FormulaInputs(self.frame, self.confirmed)
        insight = generate(question, self.raw, inputs, *schema_for(self.frame, self.confirmed))
        require(insight.metrics or insight.exact_results or insight.diagnostics,
                "The saved objective lacks usable inputs for a verified answer.")
        file = self.json_file("refreshed-insights.json", {
            "question": question, "answer": insight.answer, "exact_results": insight.exact_results,
            "metrics": insight.metrics, "impact": insight.impact, "limitations": insight.limitations,
            "rows": insight.evidence.to_dict("index"),
        })
        self.direct["Business Findings"] = ((file.name, file.content),)
        if (self.state.get("active-version", "Original") == self.version and
                self.state.get("business-question") == question):
            context = (self.identity, self.version, self.revision.token(self.version, True))
            self.updates["insights-result"] = (context, question, insight)
        return "Refreshed the supported business objective.", [file]

    def report(self):
        config = configuration_from(self.config["report"], self.reports)
        document = build_document(config, self.reports, self.revision, historical=False)
        name = safe_filename(f"{config.title}_{self.version}_{self.started[:10]}", "pdf")
        return "Generated the selected saved report.", [Artifact(name, PDF, executive_pdf(document))]

    def evidence(self):
        categories = self.config["evidence"]
        direct = dict(self.direct)
        direct.setdefault("Dataset Profile", (("dataset-profile-and-quality.json",
                                               lambda: profile_files(self.frame, self.mapping)[0].content),))
        if self.review.history:
            direct["Cleaning Audit"] = (("cleaning-audit.json", lambda: audit_json(
                self.review, self.raw, self.revision.filename, self.revision.digest, self.revision.worksheet)),)
        direct["Original Dataset"] = (("original-dataset.csv", lambda: csv_sheet(dataset_sheet(self.original))),)
        if self.version == "Cleaned":
            direct["Working Dataset"] = (("working-dataset.csv", lambda: csv_sheet(dataset_sheet(self.frame))),)
        reports = tuple(item for item in self.reports.values() if item.is_current(self.revision)
                        and item.version in (self.version, "Original and Cleaned"))
        generated = next((output for output in self.outputs if output.mime == PDF), None)
        final = EvidenceFile(generated.name, generated.content, tuple(self.config["report"]["entries"])) if generated else None
        if final:
            reports = tuple(dict.fromkeys((*[item.key for item in reports], *final.references)))
            reports = tuple(self.reports[key] for key in reports)
        files, missing = evidence_plan(categories, reports, self.revision, direct, final)
        name = safe_filename(f"{self.config['name']}_{self.version}_{self.started[:10]}_Evidence_Pack", "zip")
        archive = evidence_zip(files, self.revision, reports, categories, missing)
        detail = f"Generated {len(files)} evidence entries and a manifest."
        if missing:
            detail += " Unavailable categories: " + ", ".join(missing) + "."
        return detail, [Artifact(name, ZIP, archive)]

    def execute(self):
        methods = dict(zip(STEPS, (self.profile, self.clean, self.integrate, self.calculate, self.analytics,
                                    self.insights, self.report, self.evidence), strict=True))
        self.started, clock = utc_now(), monotonic()
        results = {}
        for item in workflow(self.config, self.review, self.revision, self.reports, disk=self.disk):
            blocked = [step for step in DEPENDENCIES.get(item.step, ()) if step in results
                       and results[step]["status"] != "Completed"]
            status, artifacts = "Completed", []
            self.updates = {}
            try:
                if blocked:
                    status, detail = "Skipped", "Requires completed steps: " + ", ".join(blocked) + "."
                elif item.unavailable and item.step != CLEAN:
                    raise ValueError(item.unavailable)
                else:
                    detail, artifacts = methods[item.step]()
                    require(sum(len(file.content) for file in (*self.outputs, *artifacts)) <= OUTPUT_LIMIT,
                            "This run exceeds the 24 MiB download limit. Select a smaller workflow or evidence scope.")
                    self.state.update(self.updates)
            except NeedsReview as error:
                status, detail = "Awaiting Review", str(error)
            except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError, ArithmeticError, LayoutError, sqlite3.Error) as error:
                status, detail, artifacts = "Failed", str(error), []
                if item.step == REPORT:
                    self.alert(REPORT_FAILURE, detail, "Review the saved report and refresh its evidence.", severity="Error")
                if "stale" in detail.lower() or "earlier revision" in detail.lower():
                    self.alert(STALE, detail, "Refresh and capture current evidence.")
                self.alert(FAILURE, f"{item.step}: {detail}", "Inspect the run and correct its required inputs.", severity="Error")
            self.outputs.extend(artifacts)
            results[item.step] = {"step": item.step, "status": status, "detail": clean_text(detail) or status,
                                  "outputs": [output.reference() for output in artifacts]}
        rows = list(results.values())
        return {"id": uuid4().hex, "automation": self.config["id"], "name": self.config["name"],
                "dataset": dataset_key(self.identity), "version": self.version,
                "revision": self.revision.review_number if self.version == "Cleaned" else None,
                "executed_pin": self.executed_pin, "selected_records": self.processed_records,
                "configuration": json.loads(json_bytes(self.config)),
                "capture_revision": json.loads(json_bytes(asdict(self.revision))),
                "started": self.started, "duration": round((monotonic() - clock) * 1000),
                "status": run_status(rows), "trigger": "Manual", "results": rows}



class DiskWorkflowRun(WorkflowRun):
    """Execute only operations backed by the selected SQLite revision reader."""

    disk = True

    def __init__(self, state, source, config):
        from metricverity.disk_business_reports import project_receipts
        from metricverity.review import Review

        self.state, self.source, self.config = state, source, config
        self.identity, self.version = source.identity, config["version"]
        versions = state["dataset_versions"]
        mappings = dict(state.get("version-mappings", {}))
        mappings[state.get("active-version", "Original")] = state.get("confirmed_mapping", {})
        self.mapping = mappings.get(self.version, {})
        self.revision, self.reports = project_receipts(source, versions, mappings)
        with source.owner.reader(self.version, include_profile=False) as reader:
            self.head = int(reader.info.revision)
            self.processed_records = reader.info.records
        selected = versions.original if self.version == "Original" else versions.working
        self.executed_pin = f"{selected.version_id}@{self.head}"
        self.data = models(state, source.identity)
        self.review = Review()
        self.outputs, self.direct, self.updates = [], {}, {}

    def profile(self):
        with self.source.owner.reader(self.version, revision=self.head) as reader:
            profile = reader.mapped_profile(self.mapping)
            data = {"records": reader.info.records, "quality": profile["quality"], "columns": profile["columns"]}
        file = self.json_file("data-profile.json", {**data, "executed_pin": self.executed_pin})
        return f"Profiled {data['records']} records at revision {self.head}.", [file]

    def clean(self):
        raise NeedsReview("Review findings on the selected SQLite revision. Automated correction rules are unavailable.")

    def insights(self):
        from metricverity.business_plan import answer_text
        from metricverity.disk_insights_ui import calculate_question

        question = self.config["objective"]
        with self.source.owner.reader(self.version, revision=self.head, include_profile=False) as reader:
            planned, results = calculate_question(question, reader, self.mapping, None, role=self.version,
                                                   expected_revision=reader.info.version_identity)
            objectives = [{"question": objective.text, "formula": plan.formula,
                           "answer": answer_text(plan, points, coverage, count),
                           "coverage": coverage, "result_count": count}
                          for objective, (plan, (points, coverage, count), _) in zip(planned.objectives, results, strict=True)]
        file = self.json_file("refreshed-insights.json", {
            "question": question, "executed_pin": self.executed_pin, "objectives": objectives,
            "limitations": ["This workflow artifact retains outcome and coverage. Collect row-level evidence in Business Insights."],
        })
        return f"Evaluated {len(objectives)} objectives across the pinned {self.processed_records}-record revision.", [file]

    def evidence(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from metricverity.selected_report_exports import write_selected

        config = configuration_from(self.config["report"], self.reports)
        with TemporaryDirectory(prefix="metricverity-workflow-pack-") as directory:
            path = Path(directory) / "selected-evidence.zip"
            write_selected(path, "Evidence Pack", config, self.reports, self.revision, False)
            require(path.stat().st_size <= OUTPUT_LIMIT,
                    "This pack exceeds the workflow download limit. Stream it directly from Reports & Export.")
            return "Packaged the selected saved report's captured evidence.", [Artifact(path.name, ZIP, path.read_bytes())]


# Inline durable evidence is bounded separately from the per-run output guard.
ARTIFACT_BUDGET = 24 * 1024**2
DISK_ARTIFACT_BUDGET = 192 * 1024


def remember_artifacts(record, outputs, prior, *, disk):
    needed = sum(len(file.content) for file in outputs)
    budget = DISK_ARTIFACT_BUDGET if disk else ARTIFACT_BUDGET
    used = sum(file["size"] for run in prior for file in run.get("artifacts", ()))
    if needed and used + needed <= budget:
        record["artifacts"] = [
            {**file.reference(), "mime": file.mime, "content": b64encode(file.content).decode("ascii")}
            for file in outputs
        ]
    elif needed:
        record["artifact_notice"] = "The portable artifact budget was reached. Download these files during this session."


def saved_artifacts(record):
    return tuple(Artifact(file["name"], file["mime"], b64decode(file["content"]))
                 for file in record.get("artifacts", ()))


def run_now(state, source, raw, review, confirmed, config):
    data = models(state, source.identity)
    require(any(item is config for item in data["configs"]), "Save the automation before execution.")
    require(config["enabled"], "Resume this automation before running it.")
    require(not state.get("automation-running"), "An automation is already running in this workspace.")
    require(len(data["runs"]) < MAX_RUNS, "The workspace run history is full. Download it before starting a new workspace.")
    state["automation-running"] = config["id"]
    try:
        disk = isinstance(source, DiskSource)
        run = DiskWorkflowRun(state, source, config) if disk else WorkflowRun(state, source, raw, review, confirmed, config)
        record = run.execute()
        remember_artifacts(record, run.outputs, data["runs"], disk=disk)
        data["runs"].append(record)
        state["automation-downloads"] = (record["id"], tuple(run.outputs))
        state["automation-report-revision"] = (source.identity, record["id"], run.revision)
        return record
    finally:
        state.pop("automation-running", None)
