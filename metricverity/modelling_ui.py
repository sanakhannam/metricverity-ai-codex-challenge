"""Connected tables, shared calculation workflow, and model visualization."""

from decimal import Decimal
from hashlib import sha256

import pyarrow as pa

import streamlit as st
from functools import partial

from metricverity.workspace_download import download_button
from metricverity.derived_tables import DERIVED_TABLES, active_references, change
from metricverity.derived_tables_ui import derived_table_history, reference_name
from metricverity.custom_analytics_ui import custom_analytics_control, named_operation_control, requested_catalogue, unavailable_inventory_control
from metricverity.dataset_state import resolve_dataset
from metricverity.working_copy_ui import make_working_copy
from metricverity.automation_recipes import calculation_spec
from metricverity.calculated_columns import Calculation, ROW_TEMPLATES, column_name_error
from metricverity.dataset_viewer import dataset_viewer
from metricverity.exports import cleaned_csv
from metricverity.formula_custom import GRAMMAR, parse_expression
from metricverity.formatting import number
from metricverity.formula_equivalents import downloadable_references, equivalent_for, mapped_aggregate
from metricverity.formula_library import PERIOD_KEYS, SCALAR_KEYS, TEMPLATES
from metricverity.formula_ui import (
    equivalent_snippets, exact_value, manage_calculated_columns, operation_settings,
    preview, select_inputs, show_unavailable, verification_summary,
)
from metricverity.formulas import FormulaInputs, calculate, has_formula_result
from metricverity.formula_studio_ui import ACTIONS, apply_formula_mutation, formula_source_version, formula_action_slots, formula_category, formula_heading, frame_column_history, pending_controls
from metricverity.formula_studio_ui import scalar_scope
from metricverity.result_columns_ui import scalar_payload
from metricverity.ingestion import FileInputError
from metricverity.navigation import LABELS
from metricverity.disk_relationship_ui import adopt_model_reference, column_values, connect_public_reference, legacy_references, reference_uploader
from metricverity.staged_dataset import DatasetQueryError
from metricverity.table_integration_ui import formula_integration_control
from metricverity.relationship_ui import relationship_controls, relationship_diagrams, relationship_report, sync_relationship_model
from metricverity.operation_catalog import BUSINESS_RECIPES, CATALOG, sql_selector_options
from metricverity.workspace_ui import workspace_choice


ORIGINAL = "Original Dataset"
WORKING = "Working Copy"
CLEANED = "Cleaned Dataset"
VERSIONS = (ORIGINAL, WORKING, CLEANED)
MAX_REFERENCES = 8


def table_label(source, dataset_name):
    title = dataset_name(source)
    worksheet = source.identity[3]
    return f"{title} · {worksheet}" if worksheet else title


def connect_reference(source, tables, samples, load_sample, dataset_name, scope="main"):
    panel = st.expander("Connect Another Table" if scope == "main" else "Upload / Connect Another Table",
                        on_change="rerun", key=f"connect-reference:{scope}")
    if not panel.open:
        return
    with panel:
        st.caption("Complete workspace files include connected reference tables.")
        if len(tables) >= MAX_REFERENCES:
            st.info(f"This session supports up to {MAX_REFERENCES} reference tables.")
            return
        kind = st.radio("Table source", ("Upload File", "Sample Dataset", "Public HTTPS CSV URL"), horizontal=True, key=f"{scope}:reference-kind")
        if kind == "Public HTTPS CSV URL":
            connect_public_reference(source, scope)
            return
        try:
            if kind == "Sample Dataset":
                name = st.selectbox("Reference sample", list(samples), index=None, key=f"{scope}:reference-sample")
                loaded = load_sample(name) if name else None
            else:
                upload = reference_uploader(source, scope)
                if upload.owner is None:
                    return
                if st.button("Connect Reference Table", type="primary", key=f"{scope}:connect-reference"):
                    try:
                        upload.promote(lambda _: None, adopt=lambda reference, resources, activate:
                                       adopt_model_reference(source, reference, resources, activate))
                    except DatasetQueryError as error:
                        st.error(str(error))
                    else:
                        st.rerun()
                return
        except FileInputError as error:
            st.error(str(error))
            return
        if loaded is None:
            return
        reference, _ = loaded
        identity = reference.identity[1:]
        if identity == source.identity[1:] or identity in tables:
            st.info("This source table is already connected.")
            return
        if st.button("Connect Reference Table", type="primary", key=f"{scope}:connect-reference"):
            tables[identity] = loaded
            st.session_state.setdefault("integration-new-references", set()).add(identity)
            st.session_state["integration-reference-notice"] = f"Connected {table_label(reference, dataset_name)}."
            st.rerun()


def connected_tables(source, version, references, dataset_name):
    st.text(table_label(source, dataset_name))
    st.caption(f":green[●] Active Table · {version}")
    history = st.session_state.get(DERIVED_TABLES, {})
    for identity, (reference, _) in active_references(references, history, lambda item: item[0]).items():
        label, remove = st.columns([8, 1])
        name = reference_name(reference, table_label(reference, dataset_name))
        label.text(name)
        label.caption(f"Reference Table · {ORIGINAL}")
        if remove.button("×", key=f"remove-integration-reference:{sha256(repr(identity).encode()).hexdigest()}", help=f"Remove reference {name}"):
            if entry := history.get(reference.identity[2]):
                history[reference.identity[2]] = change(entry, "remove")
                st.rerun()
            references.pop(identity)
            if st.session_state.get("legacy-reference-owner"):
                legacy_references().remove(identity)
            for key in ("integration-relationships", "integration-relationship-scans"):
                st.session_state.get(key, {}).pop(identity, None)
            st.rerun()


def code_technology():
    st.markdown("#### Generated Formula / Code")
    return workspace_choice(st.selectbox, "Code Technology", tuple(CATALOG), "integration-code",
                            key="integration:code")


def generated_code(key, columns, roles, group, grain, settings, expression):
    technology = code_technology()
    if not columns or None in columns:
        st.caption("Select compatible inputs to generate a reference formula.")
        return False
    st.text(" · ".join(f"{role} = {column}" for role, column in zip(roles, columns, strict=True)))
    syntax = downloadable_references(key, columns, roles, group, grain, settings).get(technology)
    if syntax:
        suffix, mime = ("sql", "application/sql") if technology == "SQL" else ("py", "text/x-python")
        st.download_button(f"Download {technology}", syntax, f"metricverity-calculation.{suffix}",
                           mime=mime, on_click="ignore")
    if technology == "Statistics" or (key == "custom" and technology == "Python"):
        st.code(expression, language="python" if technology == "Python" else None)
        st.caption("The expression uses the bound inputs above. MetricVerity uses its shared engine.")
        return technology == "Python"
    if key == "custom":
        st.caption(f"{technology} code is unavailable for this constrained custom expression.")
        return False
    mapped = mapped_aggregate(key, technology, columns[0]) if not group and len(columns) == 1 else None
    if mapped:
        language, snippet = mapped
        st.code(snippet, language=language)
        st.caption("Prepare eligible numeric rows using the exact mapped header. In Python, eligible is a "
                   "column mapping to Decimal values. SQL targets PostgreSQL. Excel and DAX use an Eligible "
                   "table; Tableau uses an eligible-row view. Platform precision and connector support vary.")
        return True
    equivalent = equivalent_for(key, group=group, grain=grain, **settings)
    language, snippet = equivalent_snippets(equivalent).get(technology, (None, None))
    if not snippet:
        st.caption(f"{technology} code is unavailable for this operation and configuration.")
        return False
    st.write(equivalent.setup)
    st.code(snippet, language=language)
    st.caption("Reference syntax uses the mapped and prepared inputs above. SQL targets PostgreSQL. "
               "MetricVerity uses its shared engine for the calculation.")
    return True


def custom_mapping(inputs, scope):
    st.caption("Execution mode · MetricVerity constrained decimal arithmetic.")
    st.caption(GRAMMAR)
    expression = st.text_input("Arithmetic expression", placeholder="(a - b) / a * 100",
                               max_chars=160, key=f"{scope}:expression")
    if not expression.strip():
        return None
    try:
        roles = parse_expression(expression).aliases
    except ValueError as error:
        st.error(str(error))
        return None
    fields = st.columns(len(roles))
    numeric = inputs.numeric_columns()
    columns = tuple(field.selectbox(f"Input {role}", numeric, index=None, key=f"{scope}:alias:{role}")
                    for role, field in zip(roles, fields, strict=True))
    return columns, roles, expression


def show_saved_table(working, name, scope):
    def numeric_display(rows):
        values = rows[name].map(lambda value: Decimal(value) if value else None)
        try:
            pa.array(values.tolist())
        except (pa.ArrowException, OverflowError):
            return rows
        return rows.assign(**{name: values})

    dataset_viewer(working, scope, highlight=numeric_display, compact=True)


def make_column_destination(draft):
    make_working_copy()
    draft["version"] = WORKING


def save_column(calculation, table, draft, context, source_version, *, scalar_value=None, technology=None):
    scope = context
    st.markdown("#### Add New Column")
    state = st.session_state
    versions = state["dataset_versions"]
    choices = VERSIONS if versions.working else (ORIGINAL,)
    if not versions.working:
        st.button("Make Working Copy", key=f"{scope}:create-copy", on_click=make_column_destination, args=(draft,))
    version = st.selectbox("Dataset version", choices, index=choices.index(draft["version"]),
                           key=f"{scope}:destination-version:{bool(versions.working)}:{draft.get('saved', '')}")
    draft["version"] = version
    role = "Original" if version == ORIGINAL else "Cleaned"
    working = resolve_dataset(state, role).frame
    review = versions.original_review if role == "Original" else state["cleaning_review"]
    st.text(table)
    name = st.text_input("New Column Name", value=draft["name"], max_chars=100,
                         key=f"{scope}:column-name")
    draft["name"] = name
    saved = review.calculated_columns().get(draft.get("saved"))
    if saved is not None and saved.calculated.formula == draft.get("saved-formula", calculation):
        approval = saved.calculated
        processed = len(approval.values) + sum(
            reason != "Excluded by review" for reason in approval.exclusions.values()
        )
        blanks = processed - len(approval.values)
        st.success(f"Column added successfully. {processed:,} records processed.")
        if blanks:
            st.caption(f"{blanks:,} null results. Review the calculation evidence for exclusions.")
        opened = draft.get("opened", False)
        st.button("Hide Updated Table" if opened else "View Updated Table",
                  key=f"{scope}:view", on_click=draft.__setitem__, args=("opened", not opened))
        if draft.get("opened"):
            show_saved_table(working, approval.name, f"integration-updated:{scope}")
        return

    error = column_name_error(name, working)
    if not set(calculation.columns).issubset(working.columns):
        error = "The editable destination does not contain all mapped input columns."
    if existing := review.applied_name(calculation):
        error = f"This calculation is already applied as {existing}."
    if error:
        st.warning(error)
    captured = resolve_dataset(state, source_version)
    scalar = calculation.mode == "broadcast"
    if scalar:
        approved, row = scalar_scope(captured.raw, source_version, captured.data_revision,
                                     f"{scope}:{captured.data_revision}")
        approved = approved and scalar_value is not None
    else:
        approved = True
        if calculation.mode == "group":
            st.caption(f"Match each retained row by exact key in {calculation.columns[-1]}. "
                       "Unmatched or undefined keys remain blank.")
    if st.button("Add Column to the Table", type="primary", key=f"{scope}:save-column",
                 disabled=bool(error) or not approved):
        applied_formula = calculation
        if scalar:
            try:
                payload = scalar_payload(calculation.expression, technology, scalar_value, captured.data_revision, row)
                applied_formula = Calculation("captured_sql_scalar", calculation.columns, payload, mode="broadcast")
            except ValueError as error:
                st.error(str(error))
                return

        def apply(destination, expected):
            versions = state["dataset_versions"]
            approved_review = versions.original_review if destination == "Original" else state["cleaning_review"]
            destination_raw = versions.raw.frame() if destination == "Original" else versions.fork_frame()
            approved_review.approve_column(destination_raw, applied_formula, name, dataset=approved_review.dataset,
                                           revision=len(approved_review.history), approved=approved)
            draft["saved"] = name.strip()
            draft["saved-formula"] = applied_formula
            draft["version"] = ORIGINAL if destination == "Original" else WORKING
            st.session_state["integration-stage"] = (context, resolve_dataset(state, source_version).audit_sequence, "column")

        apply_formula_mutation(source_version, captured.data_revision, apply, destination=role,
                               cancel=lambda: state.pop("integration-stage", None))


def operations(source, raw, working, mapping, review, tables, active_table, version, connect, heading):
    state = st.session_state
    scope = f"integration:{sha256(repr(source.identity).encode()).hexdigest()}"
    with st.expander("Calculation source version"):
        versions = ("Original", "Cleaned") if "cleaning_review" in state else ("Original",)
        version = formula_source_version(versions, scope)
    preferences = state.setdefault("workspace_preferences", {})
    previous_category = preferences.get("formula:library:category")
    previous_template = preferences.get(f"formula:{previous_category}:template")
    if preferences.get("formula-mode") == "Custom calculated column":
        previous_template = "custom"
    technology = workspace_choice(st.selectbox, "Technology", tuple(CATALOG), "integration-technology",
                                  key=f"{scope}:technology")
    requested_catalogue(technology, scope)
    categories = CATALOG[technology]
    category = formula_category(technology, categories, scope=scope, remember=workspace_choice)
    choices = categories[category]
    selected = resolve_dataset(state, version)
    frame_column_history(selected.review or state["dataset_versions"].original_review, heading)
    integration_scope = f"{scope}:{technology}:{category}"
    operation = None
    if technology == "SQL" and category != "Custom Analytics":
        options = sql_selector_options(category)
        operation = workspace_choice(st.selectbox, "Select Operation", tuple(options),
                                     f"formula:{technology}:{category}:template", format_func=options.get,
                                     key=f"{integration_scope}:operation") if category == BUSINESS_RECIPES else st.selectbox(
                                         "Select Operation", tuple(options), format_func=options.get,
                                         key=f"{integration_scope}:operation")
    recipe = technology == "SQL" and operation in categories[category]
    connected = active_references(state.get("integration-references", {}), state.get(DERIVED_TABLES, {}),
                                  lambda item: item[0])
    if not recipe:
        if formula_integration_control(
            technology, category, {**tables, active_table: selected.frame},
            pin=(source.identity, selected.version.version_id, selected.data_revision,
                 tuple(connected)),
            scope=integration_scope, report_role=version, report_revision=selected.data_revision,
            connect_reference=partial(connect, scope="formula"), selected=operation,
        ):
            state.pop("integration-stage", None)
            return
        if named_operation_control(
            technology, category, selected.frame, pin=(source.identity, selected.version.version_id, selected.data_revision),
            role=version, revision=selected.data_revision, record_count=len(selected.frame), scope=integration_scope, operation=operation,
        ):
            state.pop("integration-stage", None)
            return
        if not categories[category] and unavailable_inventory_control(technology, category, integration_scope):
            state.pop("integration-stage", None)
            return
    mapping = dict(selected.mapping)
    inputs = FormulaInputs(selected.frame, mapping)
    if category == "Custom Analytics":
        mode = st.radio("Custom execution", (f"{technology} syntax", "Mapped arithmetic"),
                        horizontal=True, key=f"{scope}:custom-mode:{technology}")
        if mode != "Mapped arithmetic":
            reference_tables = {name: (identity, tables[name]) for name, identity in zip(
                (name for name in tables if name != active_table), connected, strict=True)}
            custom_analytics_control(technology, selected.frame,
                                     pin=(source.identity, selected.version.version_id, selected.data_revision),
                                     role=version, revision=selected.data_revision,
                                     record_count=len(selected.frame), scope=f"{scope}:{technology}:custom",
                                     references=reference_tables, connect_reference=partial(connect, scope="formula"))
            return
    if not choices:
        choices = ("Additional operations",)
    key = operation if recipe else workspace_choice(
        st.selectbox, "Select Operation", choices, f"formula:{technology}:{category}:template",
        format_func=lambda item: TEMPLATES[item].name if item in TEMPLATES else
        "Custom arithmetic" if item == "custom" else f"{item} (planned)",
        index=choices.index(previous_template) if previous_template in choices else 0,
        key=f"{scope}:operation:{technology}:{category}",
    )
    st.markdown("#### Formula Column Mapping")
    if key not in TEMPLATES and key != "custom":
        state.pop("integration-stage", None)
        st.info("This operation is catalogue-only. Execution is planned.")
        code_technology()
        st.caption("Code generation is unavailable for this planned operation.")
        pending_controls()
        return

    scoped = f"{scope}:{version}:{key}"
    group, grain, settings = None, "month", {}
    if key == "custom":
        mapped = custom_mapping(inputs, scoped)
        columns, roles, expression = mapped or ((), (), "")
        label = "Calculated value"
        percent = False
        methodology = "Constrained arithmetic on mapped decimal values. Unusable inputs and zero divisors produce nulls."
    else:
        template = TEMPLATES[key]
        label, roles, expression, percent = template.name, template.roles, template.expression, template.percent
        methodology = template.explanation
        if not inputs.selection_options(key, first_only=True) and not (
            key == "period" and inputs.selection_options(key, grain="year", first_only=True)
        ):
            state.pop("integration-stage", None)
            st.info("This source version has no compatible inputs for " + ", ".join(roles) + ".")
            show_unavailable(inputs, (), {key})
            generated_code(key, (), (), None, "month", {}, expression)
            pending_controls()
            return
        columns, group, grain = select_inputs(inputs, key, scoped, column_labels=True)
        if None not in columns:
            settings = operation_settings(inputs, key, columns, scoped)

    if group:
        columns += (group,)
        roles += ("Category",)
        if key == "margin":
            expression = "100 × Σ(Revenue − Cost) ÷ Σ(Revenue) for each category"
    with st.expander("Function Help & Learning Mode"):
        st.write(methodology)
        st.text("Required inputs · " + " · ".join(roles))
        if expression:
            st.code(expression, language=None)
    has_code = generated_code(key, columns, roles, group, grain, settings, expression)
    if not columns or None in columns:
        state.pop("integration-stage", None)
        pending_controls()
        return

    row_result = key == "custom" or (key in ROW_TEMPLATES and group is None)
    mode = "group" if group else "broadcast" if key in SCALAR_KEYS else "row"
    calculation = (Calculation(key, columns, expression if key == "custom" else "",
                               window=settings.get("window", 3), mode=mode,
                               percentile=settings.get("percentile", 50))
                   if row_result or group or key in SCALAR_KEYS else None)
    context = sha256(repr((source.identity, key, version, columns, group, grain, settings, expression,
                           sorted(mapping.items()))).encode()).hexdigest()
    revision = selected.audit_sequence
    stage = state.get("integration-stage")
    if stage and stage[:2] != (context, revision):
        state.pop("integration-stage")
        stage = None
    view = stage[2] if stage else None
    validate, analyse, add, report = formula_action_slots()
    for slot, action, target in (
        (validate, ACTIONS[0], "preview"),
        (analyse, ACTIONS[1], "analysis"),
    ):
        slot.button(action, type="primary" if view == target else "secondary",
                    width="stretch", disabled=target == "analysis" and view is None,
                    key=f"integration:{target}", on_click=state.__setitem__,
                    args=("integration-stage", (context, revision, target)))
    if view is None:
        add.button(ACTIONS[2], disabled=True, width="stretch")
        report.button(ACTIONS[3], disabled=True, width="stretch")
        return

    try:
        cached = state.get("integration-result")
        if cached and cached[:2] == (context, revision):
            result = cached[2]
        else:
            result = (calculation.evaluate(inputs.frame) if key == "custom" else
                      calculate(key, inputs, columns[:-1] if group else columns,
                                group=group, grain=grain, **settings))
            state["integration-result"] = (context, revision, result)
    except ValueError as error:
        add.button(ACTIONS[2], disabled=True, width="stretch")
        report.button(ACTIONS[3], disabled=True, width="stretch")
        st.error(str(error))
        return
    usable = has_formula_result(result, key, row_result)
    column_ready = usable and calculation is not None
    add.button(ACTIONS[2], type="primary" if view == "column" else "secondary",
               width="stretch", disabled=not column_ready, key="integration:add",
               on_click=state.__setitem__, args=("integration-stage", (context, revision, "column")))
    defined = [(category, value) for category, value in result.groups if value is not None]
    findings = ""
    if len(defined) > 1:
        lower = min(value for _, value in defined)
        upper = max(value for _, value in defined)
        findings = f"{len(defined)} categories have defined results, from {number(lower)} to {number(upper)}."
    elif key == "correlation" and result.summary is not None:
        findings = ("The eligible pairs have positive linear association." if result.summary > 0 else
                    "The eligible pairs have negative linear association." if result.summary < 0 else
                    "The eligible pairs have zero Pearson correlation.")
    analysis = {
        "methodology": methodology,
        "prepared_references": downloadable_references(key, columns, roles, group, grain, settings) if usable else {},
        "formula": expression,
        "findings": findings,
        "verification": verification_summary(key, inputs, columns, result, grouped=bool(group),
                                             snippet_available=has_code),
        "reference": ("Generated code is a reference for the selected Code Technology. "
                      "Any independent execution is identified above." if has_code else ""),
    }
    evidence_base = state["dataset_versions"].fork_frame() if version == "Cleaned" else state["dataset_versions"].raw.frame()
    saved = preview(evidence_base, inputs, columns, roles, result, review if version == "Cleaned" else None,
            label=label, version=version, widget_key=f"{scoped}:{context}", percent=percent, key=key,
            grouped=bool(group), expression=expression, settings={**settings, **(
                {"calendar_grain": grain} if key in PERIOD_KEYS else {}
            )}, origin=LABELS["modelling"], report_slot=report, show_content=view != "column",
            analysis=analysis, analysis_visible=view == "analysis")
    if saved is not None:
        state.setdefault("saved-calculation-recipes", {})[version] = calculation_spec(
            key, version, columns[:-1] if group else columns, group, grain, settings, expression)
    if view == "column" and column_ready:
        drafts = state.setdefault("integration-drafts", {})
        draft = drafts.setdefault(context, {"version": WORKING if version == "Cleaned" else ORIGINAL, "name": label})
        save_column(calculation, active_table, draft, context, version,
                    scalar_value=result.summary, technology=technology)
    elif usable and calculation is None:
        st.caption("Create New Table is unavailable for standalone results.")
    if view == "preview" and key == "custom" and usable:
        with st.expander("Export calculated data"):
            used = {name.strip().casefold() for name in inputs.frame.columns}
            export_name = label
            sequence = 2
            while export_name.casefold() in used:
                export_name = f"{label} {sequence}"
                sequence += 1
            output = inputs.frame.assign(**{export_name: result.values.map(exact_value)})
            download_button("Download CSV with calculated column", lambda: cleaned_csv(output),
                            "metricverity-calculated.csv", "text/csv", frame=output)


def validated_local_links(frame, policy):
    keys = tuple(policy.get("key", ()))
    primary = keys if keys and all(key in frame for key in keys) and len(frame) and (
        all(frame[key].str.strip().ne("").all() for key in keys)
        and not frame.duplicated(subset=list(keys)).any()
    ) else ()
    foreign, links = set(), []
    for rule in policy.get("relationships", ()):
        field, target = rule["column"], rule["references"]
        if field not in frame or target not in frame:
            continue
        values = frame[field][frame[field].str.strip().ne("")]
        matches = frame[target][frame[target].isin(values)]
        if len(values) and values.isin(matches).all():
            if frame[target].is_unique and frame[target].str.strip().ne("").all():
                foreign.add(field)
            links.append((field, target, "1" if values.is_unique else "*", "1" if matches.is_unique else "*"))
    return primary, foreign, links


def modelling_workspace(source, raw, mapping, review, *, dataset_name, samples, load_sample):
    state = st.session_state
    references = state.setdefault("integration-references", {})
    live_references = active_references(references, state.get(DERIVED_TABLES, {}), lambda item: item[0])
    working = resolve_dataset(state, "Cleaned").frame if "cleaning_review" in state else raw
    version = state.get("active-version", "Original")
    active_table = table_label(source, dataset_name)
    tables = {active_table: raw}
    for index, (reference, frame) in enumerate(live_references.values(), 1):
        tables[f"{reference_name(reference, table_label(reference, dataset_name))} (reference {index})"] = frame
    connect = partial(connect_reference, source, references, samples, load_sample, dataset_name)
    studio = st.container(border=True, key="workspace-card-integration")
    with st.container(border=True, key="workspace-card-connected"):
        st.subheader("Connected Tables", anchor=False)
        if notice := state.pop("integration-reference-notice", None):
            st.success(notice)
        connected_tables(source, WORKING if version == "Cleaned" else ORIGINAL, references, dataset_name)
        connect()
        derived_table_history()
    with studio:
        heading = formula_heading()
        manage_calculated_columns(state["dataset_versions"].original_review if version == "Original" else review)
        operations(source, raw, working, mapping, review, tables, active_table, version, connect, heading)
    with st.container(border=True, key="workspace-card-model"):
        heading, actions = st.columns([3, 1], vertical_alignment="center")
        heading.subheader("Relationship Database", anchor=False)
        report_requested = actions.button("Add to Report", width="stretch", key="relationship-database:report")
        resolved = resolve_dataset(state, version)
        pin = (resolved.version.version_id, resolved.data_revision)
        active_review = resolved.review or state["dataset_versions"].original_review
        primary, foreign, local_links = validated_local_links(resolved.frame, active_review.policy)
        sync_relationship_model(pin, resolved.frame, live_references, values=column_values, retained=references)
        diagram = relationship_diagrams(active_table, resolved.frame.columns, live_references, pin,
                              lambda reference: reference_name(reference, table_label(reference, dataset_name)),
                              primary=primary, foreign=foreign, local_links=local_links)
        relationship_report(report_requested, resolved.frame, active_table, live_references, pin, version,
                            resolved.data_revision, lambda ref: reference_name(ref, table_label(ref, dataset_name)),
                            diagram, values=column_values)
        relationship_controls(source.identity, pin, resolved.frame, live_references,
                              lambda reference: reference_name(reference, table_label(reference, dataset_name)), values=column_values, source_name=active_table)
