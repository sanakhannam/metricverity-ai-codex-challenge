"""Present compatible templates, calculated columns and reproducible source evidence."""

from collections import Counter, defaultdict
from contextlib import nullcontext
from hashlib import sha256
from decimal import Decimal
from statistics import StatisticsError, correlation, linear_regression, mean, median, pstdev, pvariance

import pandas as pd
import streamlit as st

from metricverity.working_copy_ui import offer_working_copy
from metricverity.calculated_columns import column_name_error
from metricverity.formatting import money, number, percentage
from metricverity.formula_charts import build_chart, chart_options
from metricverity.formula_library import DISTRIBUTIONS, ENGINE_TEMPLATES, GROUP_KEYS, PERIOD_KEYS, SCALAR_KEYS, TEMPLATES
from metricverity.formulas import has_formula_result
from metricverity.reports import ReportScope
from metricverity.reports_ui import add_analysis_report
from metricverity.workspace_ui import workspace_choice




def exact_value(value):
    if value is None:
        return ""
    return format(value, "f")


def trace_rows(raw, frame, columns, roles, statuses, review):
    evidence = pd.DataFrame(index=raw.index)
    for role, column in zip(roles, columns, strict=True):
        evidence[f"{role} · Original"] = raw[column] if column in raw else ""
        evidence[f"{role} · Selected"] = frame[column].reindex(raw.index, fill_value="")
    evidence["Input status"] = statuses.reindex(raw.index, fill_value="Excluded by review")
    references = defaultdict(list)
    if review is not None:
        for (event, _), change in review.decision_entries():
            if change.action != "Reject" and (change.column is None or change.column in columns):
                references[change.finding.row].append(f"#{event} · {change.action}")
    evidence["Review decisions"] = [" / ".join(references[row]) for row in raw.index]
    return evidence


def period_preview(result, key, formatter):
    revenue = key == "growth"
    records = []
    for period, amount, baseline, prior, change in result.periods:
        status = "Included"
        if prior is None:
            status = ("No previous observed date" if revenue else
                      "No observed comparison baseline" if baseline is None else "Missing comparison period")
        elif change is None:
            status = "Zero previous revenue" if revenue else "Zero baseline"
        amount_format = money if revenue else number
        records.append({
            "Date" if revenue else "Period": period,
            "Daily revenue" if revenue else "Period total": amount_format(amount),
            "Previous observed date" if revenue else "Baseline period": baseline,
            "Previous revenue" if revenue else "Baseline total": amount_format(prior),
            "Growth" if key != "period" else "Absolute change": formatter(change),
            "Status": status,
        })
    if records:
        st.dataframe(pd.DataFrame(records), hide_index=True, width="stretch", alt="Period totals and comparisons")


def preview(raw, inputs, columns, roles, result, review, *, label, version, widget_key,
            percent=False, key="", grouped=False, calculation=None, name_key=None,
            question="", expression="", settings=None, origin="Formula Studio", report_slot=None, show_content=True,
            analysis=None, analysis_visible=False):
    frame = inputs.frame
    row_result = key not in SCALAR_KEYS | PERIOD_KEYS | {"mode"} and not grouped
    formatter = percentage if percent else number
    if key in {"profit", "loss", "aov", "inventory_value", "inventory_item"} or (key in {"sum", "mean", "median"} and
                                          columns[0] in (inputs.mapping.get("Revenue"), inputs.mapping.get("Cost"))):
        formatter = money
    heading = (lambda title: st.markdown(f"#### {title}")) if report_slot is not None else st.subheader
    excluded = len(frame) - result.contributors
    valid_count = (int(result.values.notna().sum()) if row_result else
                   sum(value is not None for _, value in result.groups) if grouped else
                   sum((total if key == "monthly" else change) is not None
                       for _, total, _, _, change in result.periods) if key in PERIOD_KEYS else
                   len(result.modes) if key == "mode" else int(result.summary is not None))
    if show_content:
        heading("Calculation Analysis" if analysis_visible else "Calculation preview")
        st.text(f"{version} dataset · " + " · ".join(columns))
        valid_note = f"Valid results · {valid_count:,}. " if report_slot is not None else ""
        coverage = f"{result.contributors:,} of {len(frame):,} records in this version contribute."
        if analysis_visible:
            st.caption(coverage)
        else:
            st.caption(f"{coverage} {valid_note}Removed by review · {len(raw) - len(frame):,}. "
                       "Exact repeats count until reviewed.")
        if not analysis_visible and result.contributors and excluded and not (calculation and version == "Cleaned"):
            st.warning(f"Partial coverage. Excluded records in this version · {excluded:,}. "
                       "See the calculation evidence for each reason.")
        if result.issue:
            st.info(result.issue)
        if row_result and not analysis_visible:
            st.caption(f"Showing the first {min(len(frame), 25):,} rows with their source IDs.")
            status_label = "Input status" if label.strip().casefold() == "status" else "Status"
            st.dataframe(pd.DataFrame({label: result.values.map(formatter), status_label: result.statuses}).head(25),
                         width="stretch", alt="Calculated values and input status")
        elif key in PERIOD_KEYS:
            period_preview(result, key, formatter)
        elif grouped:
            table = pd.DataFrame({"Category": [category for category, _ in result.groups],
                                  label: [formatter(value) for _, value in result.groups]})
            st.dataframe(table, hide_index=True, width="stretch", alt="Calculated category results")
        elif key == "mode":
            if result.modes:
                st.dataframe(pd.DataFrame({"Mode": [number(value) for value, _ in result.modes],
                                           "Frequency": [count for _, count in result.modes]}),
                             hide_index=True, width="stretch", alt="Modes and their frequencies")
        elif not row_result:
            st.metric(label, formatter(result.summary))

        if calculation and report_slot is None:
            application_controls(inputs, raw, result, review, calculation, label, version, widget_key, name_key)
        elif report_slot is None:
            st.caption("This summary has no individual result per source row. Use its preview and visualization.")

    if analysis_visible:
        heading("Interpretation and methodology")
        st.write(analysis["methodology"])
        st.text(f"Formula · {analysis['formula']}")
        if findings := analysis.get("findings"):
            st.text(findings)
        st.markdown("**Cross-technology result verification**")
        st.write(analysis["verification"])
        if analysis.get("reference"):
            st.caption(analysis["reference"])
        if result.issue:
            st.caption(f"Limitation · {result.issue}")
    if show_content:
        heading("Visualization")
    figure = None
    if key in SCALAR_KEYS and key not in DISTRIBUTIONS | {"correlation", "slope"} and not grouped:
        if show_content and key in GROUP_KEYS:
            st.caption("Select a compatible category for a breakdown. The metric above shows the overall result.")
        elif show_content:
            st.caption("The calculation produces one value, shown in the metric card above.")
    else:
        options = chart_options(key, result, inputs, columns, percent=percent, grouped=grouped)
        if options.types:
            chart_key = f"{widget_key}:chart"
            if report_slot is not None:
                kind = st.session_state.get("integration-chart", (None, None))
                kind = kind[1] if kind[0] == chart_key and kind[1] in options.types else options.types[0]
            else:
                kind = options.types[0]
            if show_content and len(options.types) > 1:
                kind = st.selectbox("Chart type", options.types, index=options.types.index(kind), key=chart_key)
                if report_slot is not None:
                    st.session_state["integration-chart"] = (chart_key, kind)
            figure = build_chart(options, kind, label, formatter)
            if show_content and figure is None:
                st.info("These values exceed chart display precision. The calculation evidence retains the exact results.")
            elif show_content:
                st.plotly_chart(figure, width="stretch", config={"displayModeBar": False})
        elif show_content:
            st.info(options.note)

    if show_content and not analysis_visible:
        evidence_panel = st.expander("Contributing source rows and exclusions")
        with evidence_panel:
            st.caption("Source IDs refer to the original records or worksheet rows. Review numbers match the audit trail.")
            if result.summary is not None:
                st.text(f"Exact result · {exact_value(result.summary)}")
            if result.groups:
                st.text("Exact category results")
                for category, value in result.groups:
                    st.text(f"{category} · {exact_value(value) or 'Undefined'}")
            if result.periods:
                exact = [{"Period": period, "Total": exact_value(total),
                          "Baseline period": baseline, "Baseline total": exact_value(prior),
                          "Result": exact_value(change)} for period, total, baseline, prior, change in result.periods]
                st.dataframe(pd.DataFrame(exact), hide_index=True, width="stretch", alt="Exact period results")
            if result.modes:
                st.text("Exact modes · " + ", ".join(exact_value(value) for value, _ in result.modes))
    evidence = trace_rows(raw, frame, columns, roles, result.statuses, review)
    if row_result:
        evidence["Calculated value"] = result.values.map(exact_value).reindex(raw.index, fill_value="")
    if result.row_groups is not None:
        evidence["Calculation group"] = pd.Series(result.row_groups, dtype=object).reindex(raw.index, fill_value="")
    if show_content and not analysis_visible:
        with evidence_panel:
            st.dataframe(evidence, width="stretch", alt="Calculation inputs, exclusions and review decisions")

    if has_formula_result(result, key, row_result):
        scope = ReportScope(
            label, tuple(columns), tuple(zip(roles, columns, strict=True)),
            expression or (calculation.expression if calculation else ENGINE_TEMPLATES[key].expression),
            question, "Each retained record counts once. Approved exclusions affect Cleaned.",
            filters=settings, limitations=tuple(filter(None, (
                "Source-row evidence identifies unusable inputs and review exclusions.",
                result.issue,
            ))),
        )
        payload = {
            "exact_result": result.summary, "groups": result.groups, "modes": result.modes, "template_key": key,
            "result_unit": "%" if percent else "", "has_visualization": figure is not None,
            "period_totals_only": key == "monthly",
            "periods": [{"period": period, "total": total, "baseline_period": baseline,
                         "baseline_total": prior, "result": change}
                        for period, total, baseline, prior, change in result.periods],
            "contributing_rows": result.contributors,
            "excluded_in_version": excluded, "removed_by_review": len(raw) - len(frame),
        }
        if analysis is not None:
            payload["valid_results"] = valid_count
            payload["analysis"] = analysis
            if figure is not None:
                payload["visualization"] = figure.to_json()
        with report_slot if report_slot is not None else nullcontext():
            add_analysis_report(label, "Ask AI Analyst" if question else origin, version, review,
                                inputs.mapping, scope, payload, evidence, key=widget_key, stretch=report_slot is not None)
        if analysis_visible:
            return add_analysis_report(label, origin, version, review, inputs.mapping, scope, payload, evidence,
                                key=f"{widget_key}:save-analysis", action="Save Analysis")
    elif report_slot is not None:
        report_slot.button("Add to Report", disabled=True, width="stretch")


def verification_summary(key, inputs, columns, result, *, grouped, snippet_available):
    if result.summary is not None and not grouped:
        checks = {
            "mean": mean, "median": median, "std": pstdev, "variance": pvariance,
            "correlation": correlation, "slope": lambda x, y: linear_regression(x, y).slope,
            "min": min, "max": max,
        }
        if key in checks:
            rows = result.statuses.index[result.statuses.eq("Included")]
            sources = [inputs.parsed(column, "Decimal") for column in columns]
            series = [[source[row][0] for row in rows] for source in sources]
            try:
                paired = key in {"correlation", "slope"}
                operands = [list(map(float, values)) for values in series] if paired else series
                observed = checks[key](*operands)
                if paired:
                    match = abs(Decimal(str(observed)) - result.summary) <= Decimal("1e-12") * max(
                        Decimal(1), abs(result.summary))
                    tolerance = "within 1e-12 absolute or relative tolerance"
                else:
                    match = observed == result.summary
                    tolerance = "exact at reported precision"
                verdict = f"matches {tolerance}" if match else "differs at the available precision"
                return f"Independent Python statistics check ran on the eligible rows: {observed} ({verdict})."
            except (StatisticsError, ArithmeticError):
                return "Independent Python statistics could not represent this input with its numerical limits."
    if snippet_available:
        return "The generated reference expression is an expected equivalent for prepared inputs. External execution was not performed."
    return "Independent execution and a reference equivalent for the selected configuration are unavailable."


def application_controls(inputs, raw, result, review, calculation, label, version, widget_key, name_key):
    if "cleaning_review" not in st.session_state:
        offer_working_copy(f"{widget_key}:create-copy", guidance="Make a Working Copy before applying this calculation.")
        return
    if version != "Cleaned":
        st.info("To apply this calculation, select Cleaned under Data version. Review the recalculated "
                "values on the current Cleaned dataset and give fresh confirmation.")
        return
    revision = len(review.history)
    name = st.text_input("Calculated column name", value=label if name_key is None else "Calculated value",
                         max_chars=100, key=name_key or f"{widget_key}:name").strip()
    st.caption("Inputs · " + " · ".join(f"{role} = {col}" for role, col in calculation.bindings.items()))
    st.code(calculation.expression, language=None)
    eligible = result.values.notna()
    st.text(f"{eligible.sum():,} eligible records · {(~eligible).sum():,} excluded in Cleaned")
    if not eligible.all():
        reasons = Counter(result.statuses[~eligible])
        st.warning("Blank results · " + " · ".join(f"{reason} ({n:,})" for reason, n in reasons.items()))
    if existing := review.applied_name(calculation):
        st.caption(f"This calculation is already applied as {existing}.")
        return
    if error := column_name_error(name, inputs.frame):
        st.error(error)
        return
    token = sha256(repr((widget_key, review.dataset, revision, name, calculation)).encode()).hexdigest()
    confirm_key = f"confirm:{token}"
    confirmed = st.checkbox("I approve adding this column to the current Cleaned dataset.", key=confirm_key,
                            disabled=not eligible.any())
    apply, cancel = st.columns(2)
    if apply.button("Apply to Cleaned Dataset", key=f"apply:{token}", type="primary",
                    disabled=not confirmed or not eligible.any()):
        try:
            review.approve_column(raw, calculation, name, dataset=review.dataset, revision=revision, approved=confirmed)
        except ValueError as error:
            st.error(str(error))
        else:
            st.session_state["column_notice"] = f"Added {name} to Cleaned. Use Manage calculated columns in Data Integration & Modelling to remove it."
            st.rerun()
    def preview_only():
        st.session_state[confirm_key] = False
        st.session_state["column_notice"] = "Preview only. The dataset was unchanged."
    cancel.button("Preview Only", key=f"cancel:{token}", on_click=preview_only)


def show_unavailable(inputs, choices, family=TEMPLATES):
    unavailable = [key for key in family if key not in choices]
    if not unavailable:
        return
    with st.expander("Formulas requiring additional inputs"):
        key = st.selectbox("Explore unavailable formulas", unavailable, format_func=lambda item: TEMPLATES[item].name,
                           index=None, placeholder="Choose a formula to see its requirements")
        if key is None:
            return
        template = TEMPLATES[key]
        st.write(template.explanation)
        st.code(template.expression, language=None)
        roles = template.roles + (("Category",) if key == "contribution" else ())
        st.text("Required inputs · " + " · ".join(roles))
        st.text("Available columns · " + (", ".join(inputs.frame.columns) or "None"))
        for role in roles:
            if template.business:
                mapped = inputs.mapping.get(role)
                if mapped not in inputs.frame:
                    st.text(f"{role} · Confirm a source column in Profile & Validate Data.")
                    continue
                usable = any(value is not None for value, _ in inputs.parsed(mapped, role).values())
                compatible = [mapped] if usable else []
            elif role == "Transaction date":
                compatible = inputs.date_columns()
            elif role == "Source column":
                compatible = inputs.text_columns()
            elif role == "Category":
                compatible = inputs.category_columns()
            elif key == "inventory_value":
                compatible = inputs.inventory_columns(role)
            else:
                compatible = inputs.numeric_columns()
            st.text(f"{role} · " + (", ".join(compatible) or "No usable source columns"))
        guidance = {
            "contribution": "Provide a category with 2–20 labels, at least two with usable amounts, and a nonzero signed total.",
            "mode": "Provide two or more matching numeric observations in the same column.",
            "moving": "Provide at least two usable observations in source order.",
            "cumulative": "Provide a nonnegative numeric column with a positive total.",
            "weighted": "Provide a separate positive weight on the same row as a usable value.",
            "inventory_value": "Provide a recognizable quantity column and a unit cost column with usable pairs. "
                               "For example, use Units On Hand and Cost Per Unit as headers.",
            "change": "Provide separate comparable values on the same row and a nonzero prior value.",
            "margin": "Provide usable paired amounts and a nonzero revenue denominator.",
            "roi": "Provide usable paired amounts and a nonzero cost denominator.",
        }.get(key, "Supply usable values in the required columns on the same source row.")
        if key in PERIOD_KEYS:
            guidance = ("Provide paired numeric amounts and valid YYYY-MM-DD dates covering the required comparison "
                        "periods. Percentage comparisons also require a nonzero baseline.")
        if key in {"monthly", "mom", "yoy", "period"}:
            guidance += " " + {
                "monthly": "Include at least two observed months.",
                "mom": "Include two consecutive calendar months.",
                "yoy": "Include the same calendar month in two consecutive years.",
                "period": "Include consecutive calendar months or consecutive calendar years.",
            }[key]
        st.info(guidance)
        if key in {"profit", "loss", "margin", "roi"}:
            example = {"profit": "20", "loss": "0", "margin": "20%", "roi": "25%"}[key]
            st.caption(f"Hypothetical example · Revenue 100 and cost 80 yield {template.name.lower()} of {example}.")


def select_inputs(inputs, key, widget_key, *, remember=True, column_labels=False):
    def choose(widget, label, options, preference, **kwargs):
        if remember:
            return workspace_choice(widget, label, options, preference, **kwargs)
        return widget(label, options, **kwargs)

    template = TEMPLATES[key]
    labels = (tuple(f"Column for {role.lower()}" for role in template.roles)
              if column_labels and key == "change" else template.roles)
    grain = "month"
    if key == "period":
        grains = [grain for grain in ("month", "year") if inputs.selection_options(key, grain=grain)]
        grain = choose(st.selectbox, "Calendar periods", grains, f"formula:{key}:grain",
                                 format_func=str.title, key=f"{widget_key}:grain")
    options = inputs.selection_options(key, grain=grain)
    if template.business:
        columns = tuple(inputs.mapping[role] for role in template.roles)
        st.caption("Change confirmed business mappings in Profile & Validate Data.")
    else:
        first = choose(st.selectbox, labels[0], list(options), f"formula:{key}:first",
                                 index=None if key == "change" else 0,
                             key=f"{widget_key}:first")
        columns = (first,)
        if len(template.roles) > 1:
            second = choose(st.selectbox, labels[1], options.get(first, []),
                                      f"formula:{key}:second", index=None if key == "change" else 0,
                                  key=f"{widget_key}:second:{first}", disabled=first is None)
            columns += (second,)
    group = None
    if None not in columns and key in GROUP_KEYS:
        categories = (options[columns[0]] if key == "contribution" else
                      inputs.grouping_options(key, columns))
        if categories:
            group_required = key == "contribution"
            if key == "margin":
                # A grouped margin can be defined when the standalone row presentation is unavailable.
                group_required = not any(status == "Included" for _, _, status in
                                         inputs.eligible_rows(template, columns))
            group = choose(st.selectbox, "Category", categories, f"formula:{key}:group",
                                     index=0 if group_required else None,
                                 placeholder="Optional grouping", key=f"{widget_key}:category")
        elif key in {"sum", "mean", "profit", "loss", "margin"}:
            st.caption("A breakdown needs a usable category column with 2–20 labels.")
    return columns, group, grain


def operation_settings(inputs, key, columns, scoped):
    settings = {}
    if key == "percentile":
        settings["percentile"] = st.number_input("Percentile (0–100)", 0, 100, 50, key=f"{scoped}:percentile")
    if key == "moving":
        usable = len(inputs.usable(columns[0]))
        settings["window"] = st.number_input("Trailing observations", 2, usable, min(usable, 3), key=f"{scoped}:window")
    return settings


def equivalent_snippets(equivalent):
    return {
        "Excel": (None, equivalent.excel), "SQL": ("sql", equivalent.sql),
        "Python": ("python", equivalent.python), "Power BI": (None, equivalent.dax),
        "Power BI / DAX": (None, equivalent.dax),
    }


def manage_calculated_columns(review):
    if notice := st.session_state.pop("column_notice", None):
        st.success(notice)
    if columns := review.calculated_columns():
        with st.expander("Manage calculated columns"):
            name = st.selectbox("Approved column", list(columns))
            st.code(columns[name].calculated.formula.expression, language=None)
            dependencies = review.dependents(name)
            if dependencies:
                st.warning("Remove dependent calculated columns first: " + ", ".join(dependencies))
            if st.button("Remove calculated column", disabled=bool(dependencies)):
                review.remove_column(name)
                st.rerun()
