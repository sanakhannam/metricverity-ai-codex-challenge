"""Bounded, declarative settings and audit records for workspace automations."""

from base64 import b64decode
from binascii import Error as Base64Error
from dataclasses import dataclass
from datetime import datetime, time, timezone
from hashlib import sha256
import re
from zoneinfo import ZoneInfo

from metricverity.questions import QUESTION_LIMIT
from metricverity.report_exports import CATEGORIES
from metricverity.reports import json_bytes

PROFILE, CLEAN, INTEGRATE, CALCULATE, ANALYTICS, INSIGHTS, REPORT, EVIDENCE = STEPS = (
    "Profile & Validate Data", "Apply Approved Cleaning Rules", "Refresh Data Integration",
    "Refresh Calculations", "Refresh KPIs & Dashboards", "Refresh Business Insights",
    "Generate Report", "Generate Evidence Pack",
)
QUALITY, SCHEMA, FAILURE, STALE, CONNECTION, REPORT_FAILURE = ALERTS = (
    "Data Quality Issues", "Schema Changes", "Automation Failure", "Stale Analytical Results",
    "Data Source Connection Failure", "Report Generation Failure",
)
STATUSES = ("Successful", "Failed", "Partially Completed", "Awaiting Review", "Cancelled")
STEP_STATUSES = ("Completed", "Failed", "Awaiting Review", "Skipped")
FREQUENCIES = ("Manual", "Daily", "Weekly", "Monthly")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
VERSIONS = {"Original": "Original Dataset", "Cleaned": "Current Working Copy"}
MAX_AUTOMATIONS = 50
MAX_RUNS = 250
MAX_ALERTS = 250


def require(condition, message):
    if not condition:
        raise ValueError(message)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def dataset_key(identity):
    return sha256(json_bytes(identity)).hexdigest()


def token(value, length=32):
    return isinstance(value, str) and re.fullmatch(rf"[a-f0-9]{{{length}}}", value) is not None


def label(value, limit=160):
    return (isinstance(value, str) and 0 < len(value) <= limit and bool(value.strip())
            and all(ord(char) >= 32 and ord(char) != 127 for char in value))


def timestamp(value):
    return isinstance(value, str) and datetime.fromisoformat(value).utcoffset() == timezone.utc.utcoffset(None)


def ordered(value, choices):
    return isinstance(value, (list, tuple)) and list(value) == [item for item in choices if item in value]


def shape(value, keys):
    return isinstance(value, dict) and value.keys() == set(keys.split())


@dataclass(frozen=True)
class Schedule:
    frequency: str = "Manual"
    zone: str | None = None
    at: str | None = None
    day: int | None = None

    def validate(self):
        require(self.frequency in FREQUENCIES, "Select a supported run frequency.")
        if self.frequency == "Manual":
            require(self.zone is self.at is self.day is None, "Manual runs do not need schedule inputs.")
            return
        try:
            require(isinstance(self.zone, str) and 0 < len(self.zone) <= 80, "Choose a valid IANA time zone.")
            ZoneInfo(self.zone)
        except (KeyError, ValueError) as error:
            raise ValueError("Choose a valid IANA time zone.") from error
        require(isinstance(self.at, str) and re.fullmatch(r"\d{2}:\d{2}", self.at) is not None,
                "Enter a run time in HH:MM format.")
        time.fromisoformat(self.at)
        if self.frequency == "Daily":
            require(self.day is None, "Daily schedules use a time and time zone.")
        else:
            maximum = 7 if self.frequency == "Weekly" else 28
            require(type(self.day) is int and 1 <= self.day <= maximum,
                    f"Choose a schedule day from 1 to {maximum}.")


def blank_state():
    return {"configs": [], "runs": [], "alerts": [], "preferences": list(ALERTS)}


def duplicate(config, other):
    return config["id"] != other["id"] and (
        config["name"].casefold() == other["name"].casefold()
        or all(config[key] == other[key] for key in
               ("dataset", "version", "steps", "schedule", "calculation", "analytics", "objective", "report", "evidence"))
    )


def validate_config(config, identity, versions, reports, columns):
    from metricverity.automation_recipes import check_analytics, check_calculation
    from metricverity.report_configuration import configuration_from

    require(shape(config, "id name dataset version steps schedule enabled preferences calculation analytics objective report evidence"),
            "Saved automation configuration is malformed.")
    require(token(config["id"]) and label(config["name"], 120), "Enter an automation name of up to 120 characters.")
    require(config["dataset"] == dataset_key(identity) and config["version"] in versions,
            "The selected dataset version is unavailable.")
    require(ordered(config["steps"], STEPS) and config["steps"], "Select at least one workflow step.")
    require(type(config["enabled"]) is bool and ordered(config["preferences"], ALERTS), "Invalid alert preferences or status.")
    require(shape(config["schedule"], "frequency zone at day"), "Invalid schedule configuration.")
    Schedule(**config["schedule"]).validate()
    if config["calculation"] is not None:
        require(CALCULATE in config["steps"], "Unexpected saved calculation.")
        check_calculation(config["calculation"], columns[config["version"]])
        require(config["calculation"]["version"] == config["version"], "The saved calculation uses a different version.")
    if config["analytics"] is not None:
        require(ANALYTICS in config["steps"], "Unexpected saved analytics.")
        check_analytics(config["analytics"], columns[config["version"]])
    if config["objective"] is not None:
        require(INSIGHTS in config["steps"] and label(config["objective"], QUESTION_LIMIT), "Invalid saved objective.")
    if config["report"] is not None:
        require(REPORT in config["steps"], "Unexpected saved report.")
        configuration_from(config["report"], reports)
    require(ordered(config["evidence"], CATEGORIES) and (EVIDENCE in config["steps"]) == bool(config["evidence"]),
            "Select at least one valid Evidence Pack category when the step is selected.")
    return config


def run_status(results):
    states = {row["status"] for row in results}
    if "Awaiting Review" in states:
        return "Awaiting Review"
    if states == {"Completed"}:
        return "Successful"
    if "Completed" in states:
        return "Partially Completed"
    return "Failed"


def check_run(run, identity, versions):
    message = "Automation run history is malformed."
    required = set("id automation name dataset version revision started duration status trigger results".split())
    require(isinstance(run, dict) and required <= run.keys() <= required | {
        "executed_pin", "selected_records", "configuration", "capture_revision", "artifacts", "artifact_notice"}, message)
    if "executed_pin" in run:
        require(label(run["executed_pin"], 160), message)
    if "selected_records" in run:
        require(type(run["selected_records"]) is int and run["selected_records"] >= 0, message)
    if "configuration" in run:
        require(isinstance(run["configuration"], dict) and run["configuration"].get("id") == run["automation"]
                and run["configuration"].get("dataset") == run["dataset"]
                and run["configuration"].get("version") == run["version"], message)
    if "capture_revision" in run:
        from metricverity.reports import DatasetRevision

        revision = run["capture_revision"]
        require(isinstance(revision, dict) and set(revision) == set(DatasetRevision.__dataclass_fields__)
                and (revision["filename"], revision["digest"], revision["worksheet"]) == tuple(identity[1:])
                and type(revision["review_number"]) is int and revision["review_number"] >= 0
                and isinstance(revision["active_batches"], list)
                and all(type(number) is int for number in revision["active_batches"])
                and all(isinstance(revision[key], list) and all(isinstance(pair, list) and len(pair) == 2
                        and all(isinstance(value, str) for value in pair) for pair in revision[key])
                        for key in ("mappings", "inactive_mapping")), message)
    if "artifact_notice" in run:
        require(label(run["artifact_notice"], 300), message)
    require(token(run["id"]) and token(run["automation"]) and label(run["name"], 120) and
            run["dataset"] == dataset_key(identity) and run["version"] in versions and timestamp(run["started"])
            and (run["revision"] is None if run["version"] == "Original" else
                 type(run["revision"]) is int and run["revision"] >= 0)
            and type(run["duration"]) is int and run["duration"] >= 0 and run["trigger"] == "Manual"
            and isinstance(run["results"], list) and run["results"], message)
    for result in run["results"]:
        require(shape(result, "step status detail outputs") and result["step"] in STEPS
                and result["status"] in STEP_STATUSES and label(result["detail"], 1000)
                and isinstance(result["outputs"], list) and len(result["outputs"]) <= 4
                and (result["status"] == "Completed" or not result["outputs"]), message)
        for output in result["outputs"]:
            require(shape(output, "name sha256 size") and token(output["sha256"], 64)
                    and label(output["name"], 160) and not any(char in output["name"] for char in "/\\")
                    and type(output["size"]) is int and output["size"] > 0, message)
    if "artifacts" in run:
        available = {(out["name"], out["sha256"], out["size"])
                     for step in run["results"] for out in step["outputs"]}
        artifacts = run["artifacts"]
        require(isinstance(artifacts, list) and len(artifacts) <= 32, message)
        for artifact in artifacts:
            require(shape(artifact, "name sha256 size mime content") and type(artifact["size"]) is int
                    and 0 < artifact["size"] <= 24 * 1024**2
                    and (artifact["name"], artifact["sha256"], artifact["size"]) in available
                    and artifact["mime"] in ("application/json", "application/pdf", "application/zip")
                    and isinstance(artifact["content"], str)
                    and len(artifact["content"]) == 4 * ((artifact["size"] + 2) // 3), message)
            try:
                content = b64decode(artifact["content"], validate=True)
            except Base64Error as error:
                raise ValueError(message) from error
            require(len(content) == artifact["size"] and sha256(content).hexdigest() == artifact["sha256"], message)
    require(ordered([item["step"] for item in run["results"]], STEPS) and run["status"] == run_status(run["results"]),
            message)


def restore_automation(data, identity, versions, reports, columns):
    require(shape(data, "configs runs alerts preferences") and ordered(data["preferences"], ALERTS),
            "Automation workspace state is malformed.")
    for name, limit in (("configs", MAX_AUTOMATIONS), ("runs", MAX_RUNS), ("alerts", MAX_ALERTS)):
        items = data[name]
        require(isinstance(items, list) and len(items) <= limit and all(isinstance(item, dict) for item in items),
                "Automation workspace records exceed their supported limits.")
    for index, config in enumerate(data["configs"]):
        validate_config(config, identity, versions, reports, columns)
        require(not any(duplicate(config, other) for other in data["configs"][:index]),
                "Workspace contains duplicate automation configurations.")
    for run in data["runs"]:
        check_run(run, identity, versions)
    require(sum(file["size"] for run in data["runs"] for file in run.get("artifacts", ())) <= 24 * 1024**2,
            "Automation artifacts exceed the portable workspace budget.")
    for alert in data["alerts"]:
        require(shape(alert, "id category severity when subject issue action resolved")
                and alert["category"] in ALERTS and alert["severity"] in ("Warning", "Error")
                and timestamp(alert["when"]) and token(alert["id"]) and type(alert["resolved"]) is bool
                and label(alert["subject"], 1024) and label(alert["issue"], 1000) and label(alert["action"], 300),
                "Automation alert history is malformed.")
    for name in ("configs", "runs", "alerts"):
        ids = [item["id"] for item in data[name]]
        require(len(ids) == len(set(ids)), "Automation workspace contains duplicate identifiers.")
    return data
