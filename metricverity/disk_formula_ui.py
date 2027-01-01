"""Formula Studio controls over pinned, read-only dataset revisions."""

from dataclasses import asdict, dataclass
from functools import partial
from hashlib import sha256
from itertools import islice
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import streamlit as st

from metricverity.derived_tables import DERIVED_TABLES, active_references
from metricverity.derived_tables_ui import reference_name
from metricverity.analytics import Recipe, revision_scan
from metricverity.calculated_columns import column_name_error_for
from metricverity.disk_analysis import CONDITIONS, Condition, comparison_predicate
from metricverity.disk_workspace_ui import download_lease
from metricverity.custom_analytics_ui import custom_analytics_control, named_operation_control, requested_catalogue, unavailable_inventory_control
from metricverity.disk_relationship_ui import ColumnSource, connect_disk_reference, disk_relationship_workspace
from metricverity.disk_evidence_ui import add_report
from metricverity.disk_transform_ui import transformation_controls, updated_table
from metricverity.formula_library import TEMPLATES
from metricverity.formulas import STREAMING_SCALARS
from metricverity.formula_studio_ui import ACTIONS, apply_formula_mutation, formula_source_version, disk_column_history, formula_action_slots, formula_category, formula_heading, pending_controls
from metricverity.formula_studio_ui import scalar_scope
from metricverity.modelling_ui import generated_code
from metricverity.operation_catalog import BUSINESS_RECIPES, CATALOG, sql_selector_options
from metricverity.table_integration_ui import formula_integration_control
from metricverity.profile_ui import VERSIONS
from metricverity.report_exports import safe_filename
from metricverity.workspace_download import issue


@dataclass(frozen=True)
class FormulaSelection:
    source: tuple
    role: str
    revision: int
    recipe: Recipe
    filters: tuple

    @property
    def filter_label(self):
        return " · ".join(f"{item.column} {item.operator} {item.value!r}" for item in self.filters)

    @property
    def label(self):
        return (f"{self.recipe.name} · {self.recipe.measure} · {VERSIONS[self.role]} "
                f"· Revision {self.revision}")


def disk_formula_workspace(source, versions):
    render_disk_formula_studio(source, versions)
    disk_relationship_workspace(source, versions)


def render_disk_formula_studio(source, versions):
    state = st.session_state
    roles = tuple(VERSIONS) if versions.working else ("Original",)
    with st.container(border=True, key="workspace-card-integration"):
        heading = formula_heading()
        with st.expander("Calculation source version"):
            role = formula_source_version(roles, "disk-formula")
            mode = st.radio("Calculation revision", ("Current revision", "Specific revision"), horizontal=True)
            revision = st.number_input("Calculation revision number", min_value=0, step=1) if mode == "Specific revision" else None
        try:
            with source.owner.reader(role, revision=revision, include_profile=False) as reader:
                columns = reader.info.columns
                pinned = int(reader.info.revision)
                source_count = reader.info.source_records
                record_count = reader.info.records
        except (ValueError, sqlite3.Error) as error:
            st.warning(str(error) if isinstance(error, ValueError) else "The selected revision could not be opened.")
            return
        if notice := state.pop("disk-transform-notice", None):
            st.success(notice)
        disk_column_history(source.owner.versions, role, pinned, heading, writable=revision is None)
        updated_table(source, role, pinned)
        technology = st.selectbox("Technology", tuple(CATALOG), key="disk-custom-technology")
        requested_catalogue(technology, "disk-formula")
        categories = CATALOG[technology]
        category = formula_category(technology, categories, scope="disk-formula")
        live_references = active_references(source.owner.references, state.get(DERIVED_TABLES, {}), lambda ref: ref)
        references = {
            f"{reference_name(reference, reference.identity[1])} (reference {index})":
            (reference.identity, ColumnSource(reference, "Original", 0, tuple(item[0] for item in reference.schema)))
            for index, reference in enumerate(live_references.values(), 1)
        }
        active_table = ColumnSource(source, role, pinned, columns)
        scope = f"disk-formula:{technology}:{category}"
        operation = None
        if technology == "SQL" and category != "Custom Analytics":
            options = sql_selector_options(category)
            operation = st.selectbox("Select Operation", tuple(options), format_func=options.get,
                                     key=f"{scope}:operation")
        recipe = technology == "SQL" and operation in categories[category]
        if not recipe:
            if formula_integration_control(
                technology, category, {source.identity[1]: active_table, **{name: table for name, (_, table) in references.items()}},
                pin=(source.identity, role, pinned, tuple(source.owner.references)),
                scope=scope, report_role=role, report_revision=pinned,
                connect_reference=partial(connect_disk_reference, source, "formula"), selected=operation,
            ):
                return
            if named_operation_control(technology, category, active_table, pin=(source.identity, role, pinned),
                                       role=role, revision=pinned, record_count=record_count, scope=scope, operation=operation):
                return
            if category != BUSINESS_RECIPES and unavailable_inventory_control(technology, category, scope):
                return
        if category == "Custom Analytics":
            mode = st.radio("Custom execution", (f"{technology} syntax", "Mapped arithmetic"),
                            horizontal=True, key=f"disk-custom-mode:{technology}")
            if mode != "Mapped arithmetic":
                custom_analytics_control(technology, ColumnSource(source, role, pinned, columns),
                                         pin=(source.identity, role, pinned), role=role, revision=pinned, record_count=record_count,
                                         scope=f"disk-custom:{technology}", references=references,
                                         connect_reference=partial(connect_disk_reference, source, "formula"))
            elif revision is not None:
                st.caption("Select Current revision to preview and apply a custom calculation.")
                pending_controls()
            else:
                transformation_controls(source, role, pinned, columns, custom=True)
            return
        if revision is None:
            transformation_controls(source, role, pinned, columns)
        operations = categories[category]
        key = operation if recipe else st.selectbox("Select Operation", tuple(operations),
                           format_func=lambda item: TEMPLATES[item].name if item in TEMPLATES else "Custom arithmetic")
        if key not in STREAMING_SCALARS:
            if key in TEMPLATES:
                st.code(TEMPLATES[key].expression, language=None)
            st.info("This recipe is in the Formula Studio catalogue. Disk-backed execution for this recipe is pending. "
                    "Select another Business Calculation Recipe for this workspace.")
            pending_controls()
            return

        template = TEMPLATES[key]
        st.markdown("#### Formula Column Mapping")
        measure = st.selectbox(template.roles[0], columns, index=None, key=f"disk-formula-input:{key}")
        st.code(template.expression, language=None)
        st.caption(template.explanation)
        filters = []
        with st.expander("Calculation filters"):
            for index in (1, 2):
                field, operator, value = st.columns(3)
                column = field.selectbox(f"Formula filter {index} column", ("", *columns),
                                         format_func=lambda name: name or "None")
                term = operator.selectbox(f"Formula filter {index} condition", CONDITIONS)
                operand = value.text_input(f"Formula filter {index} value", max_chars=500)
                if column:
                    filters.append(Condition(column, term, operand))
        try:
            for condition in filters:
                comparison_predicate(condition.operator, condition.value)
        except ValueError as error:
            st.warning(str(error))
            pending_controls()
            return

        spec = FormulaSelection(source.identity, role, pinned, Recipe(template.name, key, measure), tuple(filters))
        generated_code(key, (measure,), template.roles, None, "month", {}, template.expression)
        validate, analyze, add, report = formula_action_slots()
        preview = validate.button(ACTIONS[0], disabled=not measure, type="primary", width="stretch")
        previous = state.get("disk-formula-result")
        analysis = analyze.button(ACTIONS[1], disabled=not measure or not previous or previous[0] != spec, width="stretch")
        if preview or analysis:
            try:
                saved = state.get("disk-formula-result")
                if not saved or saved[0] != spec:
                    with st.spinner("Calculating the complete selected revision…"):
                        with source.owner.reader(role, revision=pinned, include_profile=False) as reader:
                            scan = revision_scan(reader, spec.recipe, spec.filters)
                            result = scan.page()
                            rows = tuple(islice(scan.rows(evidence=True), 25))
                else:
                    _, result, rows, _ = saved
                state["disk-formula-result"] = spec, result, rows, analysis
                if preview and (not previous or previous[0] != spec):
                    st.rerun()
            except (ValueError, OSError, sqlite3.Error) as error:
                state.pop("disk-formula-result", None)
                st.error(str(error) if isinstance(error, ValueError) else "The complete calculation could not be prepared.")

        saved = state.get("disk-formula-result")
        if not saved or saved[0] != spec:
            add.button(ACTIONS[2], disabled=True, width="stretch")
            report.button(ACTIONS[3], disabled=True, width="stretch")
            return
        _, result, rows, analysis = saved
        if add.button(ACTIONS[2], disabled=revision is not None or result.value is None, width="stretch"):
            state["disk-formula-column"] = spec
        if revision is None and state.get("disk-formula-column") == spec and result.value is not None:
            broadcast_controls(source, spec, result.value, columns)
        if report.button(ACTIONS[3], disabled=result.value is None, width="stretch"):
            add_report(source, title=spec.label, section="Formula Studio", role=spec.role,
                       revision=spec.revision, recipe=spec.recipe, conditions=spec.filters)
        st.subheader("Calculation Analysis" if analysis else "Calculation preview")
        st.text(spec.label)
        if spec.filters:
            st.text("Filters · " + spec.filter_label)
        st.metric(template.name, format(result.value, "f") if result.value is not None else "No usable inputs")
        if not analysis:
            st.caption(f"{result.included:,} of {result.records:,} version records contribute. "
                       f"Source records {source_count:,} · Filtered out {result.records - result.matched:,} · "
                       f"Excluded inputs {result.matched - result.included:,} · Removed by review {source_count - result.records:,}.")
            if result.exclusions:
                st.caption("Input exclusions · " + " · ".join(f"{status}: {count:,}" for status, count in result.exclusions.items()))
            with st.expander("Calculation evidence"):
                st.caption(f"Preview of {len(rows):,} source rows in this revision. The download includes all version records.")
                st.dataframe([{"Source Row ID": row, "Inputs": dict(zip(
                    dict.fromkeys((measure, *(item.column for item in spec.filters))), values, strict=True)),
                    "Input status": status, "Eligible value": str(parsed) if parsed is not None else ""}
                    for row, values, _, parsed, status in rows], hide_index=True)
            _evidence(source, spec, "formula-studio")


def broadcast_controls(source, spec, value, columns):
    state = st.session_state
    name = st.text_input("New Column Name", max_chars=100, key="disk-scalar-name")
    pin = sha256(repr(spec).encode()).hexdigest()[:24]
    approved, row = scalar_scope(source, spec.role, spec.revision, f"disk-formula:{pin}")
    error = column_name_error_for(name, (*columns, "Source Row ID"))
    if name and error:
        st.warning(error)
    if not st.button("Add Column to the Table", disabled=not approved or bool(error), key="disk-scalar-write"):
        return

    def apply(destination, expected):
        store = source.owner.versions
        definition = {
            "name": name.strip(), "operation": "Broadcast verified scalar",
            "arguments": {"value": format(value, "f"), "measure": spec.recipe.measure,
                          "recipe": spec.recipe.operation, "conditions": [asdict(item) for item in spec.filters],
                          **({"source_row_id": row} if row is not None else {})},
        }
        note = f"Apply verified scalar to source row {row}." if row is not None else "Apply verified scalar to every retained row."
        applied = store.transform(destination, int(expected), definition, note)
        state.pop("disk-formula-column", None)
        state["disk-transform-notice"] = f"Added {definition['name']} in {VERSIONS[destination]} revision {applied}."
        state["disk-transform-saved-table"] = source.identity, destination, applied

    apply_formula_mutation(spec.role, spec.revision, apply, cancel=lambda: state.pop("disk-formula-column", None))


def _evidence(source, spec, scope):
    link_key = f"{scope}:evidence"
    if st.button("Prepare complete calculation evidence", key=f"{scope}:prepare"):
        st.session_state.pop(link_key, None)
        try:
            lease = download_lease("calculation")
            lease.close()
            with TemporaryDirectory(prefix="metricverity-formula-evidence-") as temporary:
                path = Path(temporary) / "evidence"
                with source.owner.reader(spec.role, revision=spec.revision, include_profile=False) as reader:
                    with path.open("x", encoding="utf-8") as output:
                        revision_scan(reader, spec.recipe, spec.filters).write_evidence(output, spec.recipe)
                title = f"{spec.recipe.name}-{spec.recipe.measure}-revision-{spec.revision}"
                link, revoke = issue(path, safe_filename(title, "jsonl"))
                if link:
                    lease.callback(revoke)
                st.session_state[link_key] = spec, link
        except (ValueError, OSError, sqlite3.Error):
            st.error("The complete calculation evidence could not be prepared.")
    prepared = st.session_state.get(link_key)
    if prepared and prepared[0] == spec:
        if prepared[1]:
            st.markdown(f"[Download complete calculation evidence]({prepared[1]})")


def saved_formulas(source):
    reports = st.session_state.get("disk-formula-reports", {}).get(source.identity, {})
    if reports:
        def label(spec):
            return f"{spec.label} · {spec.filter_label}" if spec.filters else spec.label

        with st.container(border=True):
            st.subheader("Saved Formula Calculations")
            spec = st.selectbox("Formula report", tuple(reports), format_func=label)
            st.text(TEMPLATES[spec.recipe.operation].expression)
            _evidence(source, spec, "report-formula")
