"""Workspace 8 interface for manual workflows, monitoring and portable transfers."""

from dataclasses import asdict
from datetime import time
import json
from uuid import uuid4

import streamlit as st

from metricverity.workspace_download import download_button
from metricverity.dataset_state import DiskSource, resolve_dataset
from metricverity.analytics_builder_ui import builder_heading, compact_action_row, compact_action_styles, clear_draft
from metricverity.preferences import DISPLAY, timestamp_label
from metricverity.automation import DISK_STEPS, available_versions, effective_mapping, models, run_now, saved_artifacts, scan_stale, workflow
from metricverity.automation_config import (
    ALERTS, ANALYTICS, CALCULATE, DAYS, EVIDENCE, FREQUENCIES, INSIGHTS, MAX_ALERTS, MAX_AUTOMATIONS,
    MAX_RUNS, REPORT, STATUSES, STEPS, VERSIONS, Schedule, blank_state, dataset_key, duplicate, validate_config,
)
from metricverity.automation_recipes import analytics_spec
from metricverity.report_exports import CATEGORIES
from metricverity.report_workspace_ui import membership_controls
from metricverity.reports import DatasetRevision, json_bytes
from metricverity.workspace_ui import workspace_management

SECTIONS = ("Workspace Management", "Automation & Workflows", "Run History")
DEFAULT_EVIDENCE = ("Dataset Profile", "Methodology & Limitations")
SCHEDULER = "Scheduler unavailable"


def schedule_fields(key, schedule):
    frequency = st.selectbox("Run Frequency", FREQUENCIES, index=FREQUENCIES.index(schedule["frequency"]),
                             key=f"{key}:frequency")
    if frequency == "Manual":
        return Schedule()
    left, right = st.columns(2)
    at = left.time_input("Run Time", value=time.fromisoformat(schedule["at"] or "09:00"),
                         key=f"{key}:at")
    zone = right.text_input("Time Zone", value=schedule["zone"] or DISPLAY.get()["zone"],
                            max_chars=80, help="Use an IANA time zone such as Asia/Kolkata or Europe/London.",
                            key=f"{key}:zone").strip()
    day = None
    if frequency == "Weekly":
        day = 1 + st.selectbox("Day of Week", range(7), format_func=DAYS.__getitem__,
                               index=schedule["day"] - 1 if schedule["frequency"] == "Weekly" else 0,
                               key=f"{key}:week")
    if frequency == "Monthly":
        day = st.selectbox("Day of Month", range(1, 29),
                           index=schedule["day"] - 1 if schedule["frequency"] == "Monthly" else 0,
                           key=f"{key}:month")
        st.caption("Days 1–28 are available so each month includes the selected day.")
    st.caption("The schedule is saved with the configuration. Run Now is available while the automation is enabled.")
    return Schedule(frequency, zone, at.strftime("%H:%M") if at else None, day)


def schedule_label(schedule):
    frequency, day = schedule["frequency"], schedule["day"]
    if frequency == "Manual":
        return frequency
    day_label = DAYS[day - 1] if frequency == "Weekly" else (f"day {day}" if frequency == "Monthly" else "")
    return " · ".join(part for part in (frequency, day_label, schedule["at"], schedule["zone"]) if part)


def current_objective(state, version):
    cached = state.get("insights-result")
    if cached and cached[0][1] == version and (cached[2].metrics or cached[2].exact_results or cached[2].diagnostics):
        return cached[1]
    pending = state.get("insights-replay")
    if pending and pending[0][1] == version:
        return pending[1]
    return None


def preview_panel(config, source, review, revision, reports):
    with st.container(border=True, key="automation-plan-preview"):
        st.markdown("**Workflow Preview**")
        st.text(config["name"])
        st.text(f"{source.identity[1]} · {VERSIONS[config['version']]}" +
                (f" · Revision {revision.review_number}" if config["version"] == "Cleaned" else ""))
        st.text(schedule_label(config["schedule"]))
        st.caption("Manual execution available." if config["schedule"]["frequency"] == "Manual" else
                   "Scheduler unavailable. No next scheduled execution.")
        if config["objective"]:
            st.text(f"Business objective · {config['objective']}")
        if config["report"]:
            st.text(f"Saved report · {config['report']['title']}")
        for index, item in enumerate(workflow(config, review, revision, reports, disk=isinstance(source, DiskSource)), 1):
            if index > 1:
                st.caption("↓")
            st.text(f"{index}. {item.step}")
            st.caption(f"Required inputs · {item.needs}")
            st.caption(f"Expected output · {item.output}")
            if item.unavailable:
                st.warning(item.unavailable)
            if item.approval:
                st.caption(item.approval)



def clear_workflow(storage):
    state = st.session_state
    generation = state.get(storage + ":generation", 0)
    clear_draft(state, (storage + ":",), (storage,))
    state[storage + ":generation"] = generation + 1


def workflow_steps(prefix, default, disk):
    state = st.session_state
    key = f"{prefix}:selected-steps"
    current = state.setdefault(key, list(default))
    supported = DISK_STEPS if disk else STEPS
    choices = tuple(step for step in supported if step not in current)
    if choices:
        step = st.selectbox("Workflow operation", choices, key=f"{prefix}:new-step")
        if st.button("Add Workflow Step", key=f"{prefix}:append-step"):
            current.append(step)
            st.rerun()
    for step in STEPS:
        if step in current:
            with compact_action_row(f"workflow-step-{key}-{STEPS.index(step)}"):
                st.text(step, width="content")
                st.button(f"Remove {step}", key=f"{prefix}:remove-step:{step}", width="content",
                          on_click=current.remove, args=(step,))
    if disk:
        st.caption("SQLite supports profiling, review-required cleaning, Business Insights and saved-report PDF and evidence exports. Other steps are unavailable.")
    return tuple(step for step in STEPS if step in current)


def _reuse_workflow(identity, data, columns, versions, reports):
    state = st.session_state
    candidates = [(other, config) for other, group in state.get("automation-workspaces", {}).items()
                  if other != identity for config in group["configs"]]
    if not candidates:
        return
    with st.expander("Reuse a workflow from another dataset"):
        index = st.selectbox("Source workflow", range(len(candidates)),
                             format_func=lambda i: f"{candidates[i][1]['name']} · {candidates[i][0][1]}")
        version = st.selectbox("Target dataset version", versions, format_func=VERSIONS.__getitem__)
        if st.button("Validate & Copy Workflow"):
            try:
                original = candidates[index][1]
                if any(step not in STEPS[:2] for step in original["steps"]):
                    raise ValueError("This workflow needs analytical or report dependencies rebound on the target dataset.")
                config = {**original, "id": uuid4().hex, "dataset": dataset_key(identity), "version": version}
                validate_config(config, identity, versions, reports, columns)
                if len(data["configs"]) >= MAX_AUTOMATIONS or any(duplicate(config, item) for item in data["configs"]):
                    raise ValueError("A matching workflow already exists or this workspace has reached its workflow limit.")
            except ValueError as error:
                st.error(str(error))
            else:
                data["configs"].append(config)
                state.pop("portable-download", None)
                st.success("Workflow copied to the selected dataset version.")


def edit_builder(source, raw, review, confirmed, data):
    state = st.session_state
    identity = source.identity
    storage = f"automation-edit:{dataset_key(identity)}"
    current = next((item for item in data["configs"] if item["id"] == state.get(storage)), None)
    prefix = f"{storage}:{current['id'] if current else state.get(storage + ':generation', 0)}"
    versions = available_versions(state)
    reports = state.get("report_collections", {}).get(identity, {})
    library = state.get("saved-report-configurations", {}).get(identity, ())
    disk = isinstance(source, DiskSource)
    if disk:
        from metricverity.disk_business_reports import project_receipts
        from metricverity.review import Review

        review = Review()
        revision, reports = project_receipts(source, state["dataset_versions"], state.get("version-mappings", {}))
        columns = {role: tuple(column[0] for column in source.schema) for role in versions}
    else:
        columns = {role: resolve_dataset(state, role).frame.columns for role in versions}

    builder_heading("Workflow Configuration", f"workflow-configuration-{dataset_key(identity)}",
                    lambda: clear_workflow(storage))
    _reuse_workflow(identity, data, columns, versions, reports)

    if current:
        st.caption(f"Editing {current['name']}")
        st.button("Cancel Edit", on_click=state.pop, args=(storage, None))
    name_field, source_field = st.columns(2)
    name = name_field.text_input("Workflow Name", value=current["name"] if current else "",
                                 max_chars=120, key=f"{prefix}:name").strip()
    default = current["version"] if current else state.get("active-version", "Original")
    version = source_field.selectbox("Data Source", versions, index=versions.index(default) if default in versions else 0,
                                     format_func=VERSIONS.__getitem__, key=f"{prefix}:version")
    st.caption("Runs target the selected dataset version’s current revision. The actual revision is recorded.")
    steps = workflow_steps(prefix, current["steps"] if current else (), disk)
    st.markdown("**Execution Schedule**")
    schedule = schedule_fields(prefix, current["schedule"] if current else asdict(Schedule()))

    refresh = not current or version != current["version"]
    if current and not refresh:
        refresh = st.checkbox("Use the latest analytical configurations when saving", key=f"{prefix}:refresh")
    calculation = None if disk else state.get("saved-calculation-recipes", {}).get(version) if refresh else current["calculation"]
    analytics = None if disk else analytics_spec(state, version) if refresh else current["analytics"]
    objective = current_objective(state, version) if not disk and refresh else current["objective"] if current else None
    if disk and INSIGHTS in steps:
        from metricverity.questions import QUESTION_LIMIT
        objective = st.text_area("Business question for this workflow", value=objective or "",
                                 max_chars=QUESTION_LIMIT, key=f"{prefix}:objective").strip() or None
    report = None
    if REPORT in steps:
        options = [json.loads(json_bytes(asdict(item))) for item in library]
        if current and current["report"] and current["report"] not in options:
            options.append(current["report"])
        prior = current["report"] if current else None
        pick = st.selectbox("Saved Report", [None, *range(len(options))],
                            index=options.index(prior) + 1 if prior in options else len(options),
                            format_func=lambda index: f"{options[index]['title']} · {index + 1}" if index is not None else
                            "Select a saved report", key=f"{prefix}:report")
        report = options[pick] if pick is not None else None
    evidence = ()
    if EVIDENCE in steps:
        if disk:
            st.caption("The SQLite Evidence Pack uses the saved report selection and its captured evidence.")
            evidence = DEFAULT_EVIDENCE
        else:
            selected = st.multiselect("Evidence Pack Categories", CATEGORIES, key=f"{prefix}:evidence",
                                      default=current["evidence"] if current and current["evidence"] else DEFAULT_EVIDENCE)
            evidence = tuple(category for category in CATEGORIES if category in selected)
    # Normalize the declarative configuration so equality is identical before and after JSON restoration.
    if f"{prefix}:id" not in state:
        state[f"{prefix}:id"] = uuid4().hex
    config = json.loads(json_bytes({
        "id": current["id"] if current else state[f"{prefix}:id"],
        "name": name, "dataset": dataset_key(identity), "version": version, "steps": steps,
        "schedule": asdict(schedule), "enabled": current["enabled"] if current else True,
        "preferences": data["preferences"], "calculation": calculation if CALCULATE in steps else None,
        "analytics": analytics if ANALYTICS in steps else None, "objective": objective if INSIGHTS in steps else None,
        "report": report, "evidence": evidence,
    }))
    if not disk:
        effective = dict(resolve_dataset(state, version).mapping)
        revision = DatasetRevision.from_state(state, review, effective)
    for item in workflow(config, review, revision, reports, disk=disk):
        if item.unavailable:
            st.caption(f"{item.step} · {item.unavailable}")
    preview, save = st.columns(2)
    show = preview.button("Validate", width="stretch")
    submit = save.button("Save Workflow", type="primary", width="stretch")
    if show or submit:
        try:
            validate_config(config, identity, versions, reports, columns)
            if submit and any(duplicate(config, other) for other in data["configs"]):
                raise ValueError("An automation already uses this name or has the same configuration.")
            if submit and not current and len(data["configs"]) >= MAX_AUTOMATIONS:
                raise ValueError("This workspace is at its automation limit. Remove an unused configuration first.")
        except (ValueError, TypeError, KeyError) as error:
            st.error(str(error))
        else:
            if show:
                preview_panel(config, source, review, revision, reports)
            else:
                if current:
                    data["configs"][data["configs"].index(current)] = config
                    state.pop(storage, None)
                else:
                    data["configs"].append(config)
                    state.pop(f"{prefix}:id", None)
                    state[f"{storage}:generation"] = state.get(f"{storage}:generation", 0) + 1
                state.pop("portable-download", None)
                state["automation-notice"] = "Automation saved in this workspace."
                st.rerun()
    if notice := state.pop("automation-notice", None):
        st.success(notice)

    st.markdown("**Saved Workflows**")
    if not data["configs"]:
        st.caption("No saved automations for this dataset.")
    for item in data["configs"]:
        saved_card(item, data, storage, source, raw, review, confirmed)


def saved_card(item, data, storage, source, raw, review, confirmed):
    state = st.session_state
    key = f"automation-card:{item['id']}"
    running = state.get("automation-running") == item["id"]
    with st.container(border=True, key=key):
        st.text(item["name"])
        status = "Running" if running else "Manual execution available" if item["enabled"] else "Paused"
        st.caption(f"{schedule_label(item['schedule'])} · {len(item['steps'])} steps · {status}")
        if item["schedule"]["frequency"] != "Manual":
            st.caption("Scheduler unavailable · No next scheduled execution")
        left, middle, edit, remove = st.columns(4)
        if left.button("Run", type="primary", disabled=not item["enabled"] or bool(state.get("automation-running"))
                       or len(data["runs"]) >= MAX_RUNS, key=f"{key}:run", width="stretch"):
            try:
                with st.spinner("Running selected operations…"):
                    record = run_now(state, source, raw, review, confirmed, item)
            except ValueError as error:
                st.error(str(error))
            else:
                state.pop("portable-download", None)
                state["automation-notice"] = f"Run finished · {record['status']}. See Run History for details."
                st.rerun()
        middle.button("Pause" if item["enabled"] else "Resume", key=f"{key}:toggle",
                      on_click=set_enabled, args=(item, not item["enabled"]), width="stretch")
        edit.button("Edit", key=f"{key}:edit", on_click=state.__setitem__, args=(storage, item["id"]), width="stretch")
        with remove.container(key=f"analytics-heading-workflow-remove-{item['id']}"):
            if st.button(f"Remove workflow {item['name']}", key=f"{key}:remove", width="content"):
                state["automation-remove"] = item["id"]
        if state.get("automation-remove") == item["id"]:
            st.warning("Remove this configuration? Its run history, datasets and reports will be retained.")
            confirm, cancel = st.columns(2)
            if confirm.button("Confirm Remove", key=f"{key}:confirm"):
                data["configs"].remove(item)
                state.pop("portable-download", None)
                state.pop("automation-remove", None)
                if state.get(storage) == item["id"]:
                    state.pop(storage)
                st.rerun()
            cancel.button("Cancel", key=f"{key}:cancel", on_click=state.pop, args=("automation-remove", None))


def set_enabled(item, enabled):
    item["enabled"] = enabled
    st.session_state.pop("portable-download", None)


def resolve_alert(alert):
    alert["resolved"] = True
    st.session_state.pop("portable-download", None)


def monitoring(data, key):
    state = st.session_state
    counts = (("Saved Automations", len(data["configs"])),
              ("Enabled Automations", sum(item["enabled"] for item in data["configs"])),
              ("Automation Runs", len(data["runs"])))
    for column, (label, value) in zip(st.columns(3), counts):
        column.metric(label, value)
    st.text(SCHEDULER)
    st.caption("Alerts are recorded during in-app activity. Manual runs are available. Next scheduled execution: none.")
    st.markdown("**Alert Preferences**")
    with st.form(f"{key}:alerts"):
        preferred = []
        for index in range(0, len(ALERTS), 2):
            for column, name in zip(st.columns(2), ALERTS[index:index + 2]):
                if column.checkbox(name, value=name in data["preferences"], key=f"{key}:alert:{name}"):
                    preferred.append(name)
        save = st.form_submit_button("Save Alert Preferences")
    if save:
        state.pop("portable-download", None)
        data["preferences"] = preferred
        for config in data["configs"]:
            config["preferences"] = list(preferred)
        st.success("Alert preferences saved in this workspace.")
    st.markdown("**Recent Alerts**")
    if not data["alerts"]:
        st.caption("No alerts have been recorded.")
    if len(data["alerts"]) >= MAX_ALERTS:
        st.warning("Alert history is full. Its recorded alerts remain available in the workspace file.")
    for alert in reversed(data["alerts"]):
        status = "Resolved" if alert["resolved"] else "Open"
        with st.expander(f"{alert['category']} · {alert['severity']} · {status}"):
            st.text(f"{timestamp_label(alert['when'])} · {alert['subject']}")
            st.text(alert["issue"])
            st.text(alert["action"])
            if not alert["resolved"]:
                st.button("Mark Resolved", key=f"{key}:resolve:{alert['id']}",
                          on_click=resolve_alert, args=(alert,))


def remove_run(data, run_id):
    state = st.session_state
    data["runs"][:] = [run for run in data["runs"] if run["id"] != run_id]
    if state.get("automation-downloads", (None,))[0] == run_id:
        state.pop("automation-downloads", None)
        state.pop("automation-report-revision", None)
    state.pop("portable-download", None)


def history(data, filename):
    counts = st.columns(3)
    counts[0].metric("Total Runs", len(data["runs"]))
    counts[1].metric("Completed Runs", sum(run["status"] == "Successful" for run in data["runs"]))
    counts[2].metric("Failed Runs", sum(run["status"] == "Failed" for run in data["runs"]))
    status = st.selectbox("Filter Runs", ("All Runs", *STATUSES), key="automation-history-filter")
    runs = [item for item in reversed(data["runs"]) if status in ("All Runs", item["status"])]
    if not runs:
        st.caption("No recorded runs match this filter." if data["runs"] else "No automations have been run.")
    if len(data["runs"]) >= MAX_RUNS:
        st.warning("Run history is full. Download the workspace to preserve its records before starting a new workspace.")
    latest_id, latest_artifacts = st.session_state.get("automation-downloads", (None, ()))
    for record in runs:
        run_id = record["id"]
        artifacts = saved_artifacts(record) or (latest_artifacts if run_id == latest_id else ())
        with compact_action_row(f"workflow-history-{run_id}"):
            st.text(record["name"], width="content")
            st.button(f"Remove run {record['name']}", key=f"workflow-remove-run:{run_id}", width="content",
                      on_click=remove_run, args=(data, run_id))
        with st.expander(f"View Results · {record['status']} · {timestamp_label(record['started'])}"):
            version = VERSIONS[record["version"]]
            if record["revision"] is not None:
                version += f" · Revision {record['revision']}"
            st.text(f"{filename} · {version}")
            if pin := record.get("executed_pin"):
                st.caption(f"Executed revision · {pin} · {record['selected_records']:,} selected records")
            if notice := record.get("artifact_notice"):
                st.caption(notice)
            st.caption(f"{record['trigger']} run · {record['duration']} ms · Run ID {record['id']}")
            for result in record["results"]:
                st.text(f"{result['step']} · {result['status']}")
                st.caption(result["detail"])
                for reference in result["outputs"]:
                    st.caption(f"{reference['name']} · {reference['size']:,} bytes · SHA-256 {reference['sha256']}")
            if artifacts:
                can_collect = bool(record.get("capture_revision"))
                if st.button("Add to Report", key=f"automation-report:{run_id}", disabled=not can_collect):
                    collect_run_report(record, artifacts)
                for file in artifacts:
                    download_button(f"Download {file.name}", lambda: file.content, file.name, file.mime,
                                       key=f"{run_id}:{file.name}", on_click="ignore")



def collect_run_report(record, artifacts):
    from base64 import b64encode
    from metricverity.reports import ReportFile, ReportScope, snapshot
    from metricverity.reports_ui import collect_report, save_with_feedback

    state = st.session_state
    source = state["loaded-dataset"][0]
    payload = {"section_key": "Calculations & Methodology",
               "captured_details": {"Run status": record["status"], "Duration (ms)": record["duration"],
                                    "Executed revision": record["executed_pin"]},
               "preview_records": record["results"]}
    if isinstance(source, DiskSource):
        version_id, _, revision = record["executed_pin"].rpartition("@")
        role = record["version"]
        store = source.owner.evidence

        def save():
            with source.owner.reader(role, revision=int(revision), include_profile=False):
                before = len(store.receipts)

                def generate(output):
                    output.write(json_bytes({"type": "metadata", "format": "report-artifact",
                                             "payload": payload}).decode().replace("\n", "") + "\n")
                    for file in artifacts:
                        output.write(json.dumps({**file.reference(), "mime": file.mime,
                                                 "content_base64": b64encode(file.content).decode("ascii")}) + "\n")
                store.save_stream(generate, title=record["name"], section="Automation & Workspace Management",
                                  role=role, revision=int(revision), version_id=version_id,
                                  calculation={}, scope={"automation_run": record["id"]})
                return len(store.receipts) > before

        save_with_feedback(save)
        return

    stored = dict(record["capture_revision"])
    for key in ("mappings", "inactive_mapping"):
        stored[key] = tuple(map(tuple, stored[key]))
    stored["active_batches"] = tuple(stored["active_batches"])
    revision = DatasetRevision(**stored)
    files = [ReportFile("result.json", "application/json", json_bytes(payload))]
    for index, file in enumerate(artifacts, 1):
        files.append(ReportFile(f"artifact-{index:02}.{file.name.rsplit('.', 1)[-1]}", file.mime, file.content))
    collect_report(snapshot(record["name"], "Automation & Workspace Management", record["version"], revision,
                            ReportScope("Captured automation run", filters={"automation_run": record["id"]}), files))

def management_workspace(source, raw, review, confirmed, page):
    state = st.session_state
    identity = source.identity if source else None
    data = models(state, identity) if identity else state.setdefault("automation-source-events", blank_state())
    key = dataset_key(identity) if identity else "no-dataset"
    st.html("""<style>
      :is(.st-key-workspace-card-automation-builder, .st-key-workspace-card-automation-history,
          .st-key-workspace-card-automation-monitoring) [data-testid="stText"] {
        white-space: pre-wrap; overflow-wrap: anywhere;
      }
      .st-key-workspace-card-automation-history [data-testid="stCaptionContainer"] {overflow-wrap: anywhere;}
    </style>""")
    from metricverity.disk_workspace_ui import disk_workspace_management

    disk = isinstance(source, DiskSource)
    workspace_tab, workflow_tab, history_tab = st.tabs(SECTIONS)
    with workspace_tab:
        st.subheader("Current Workspace")
        if source:
            role = state.get("active-version", "Original")
            if disk:
                with source.owner.reader(role, include_profile=False) as reader:
                    records = reader.info.records
                references = len(source.owner.references)
                reports = len(source.owner.evidence.receipts)
            else:
                records = len(resolve_dataset(state, role).frame)
                references = len(state.get("integration-references", {}))
                reports = len(state.get("report_collections", {}).get(identity, {}))
            st.text(f"{identity[1]} · {VERSIONS[role]}")
            for column, label, value in zip(st.columns(4), ("Records", "Connected tables", "Collected reports", "Saved workflows"),
                                           (records, references, reports, len(data["configs"])), strict=True):
                column.metric(label, value)
        if not disk:
            workspace_management(source, raw, page)
        disk_workspace_management(source if disk else None)
    compact_action_styles()
    st.html("""<style>
    :is([class*="st-key-analytics-heading-workflow-step-"],
        [class*="st-key-analytics-heading-workflow-history-"],
        [class*="st-key-analytics-heading-workflow-remove-"]) button p {
        position:absolute; width:1px; height:1px; overflow:hidden; clip-path:inset(50%);
    }
    </style>""")
    with workflow_tab:
        if source:
            if not disk:
                scan_stale(state, identity, review, confirmed)
            edit_builder(source, raw, review, confirmed, data)
        else:
            st.info("Load a dataset in Upload & Connect Data to build a workflow.")
        with st.expander("Monitoring & Alerts"):
            monitoring(data, key)
    with history_tab:
        history(data, identity[1] if identity else "")
