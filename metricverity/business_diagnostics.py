"""Interpret measured plan results for both Business Insights workspaces."""

from decimal import Decimal

from metricverity.business_plan import grouped_comparison
from metricverity.formatting import number, percentage


def describe(plan, points, coverage, count):
    findings = []
    actions = []
    if plan.classified_entities:
        total = coverage["Classified IDs"]
        matched = coverage["Matched IDs"]
        if distribution := coverage.get("Diagnostic: Status distribution"):
            findings.append("Distinct IDs by recorded status: " +
                            ", ".join(f"{status} {size:,}" for status, size in distribution.items()) + ".")
        else:
            findings.append(f"{matched:,} matching IDs and {coverage['Other classified IDs']:,} other classified IDs.")
        if total:
            findings.append(f"Matching IDs account for {percentage(Decimal(matched) * 100 / total)} of classified IDs.")
        if conflicts := coverage["Conflicting IDs"]:
            actions.append(f"Reconcile the {conflicts:,} IDs with conflicting {plan.columns[0]} values against the source history before publishing the count.")
        return findings, "A status snapshot does not establish why an entity changed status. That requires dated status history and recorded reasons.", "", actions

    if stats := [f"{label.lower()} {number(Decimal(coverage[key]))}"
                 for label in ("Mean", "Minimum", "Median", "Maximum")
                 if (key := f"Diagnostic: {label}") in coverage]:
        findings.append(f'{plan.terms[0][1]} across eligible records: {", ".join(stats)}.')
    comparison = grouped_comparison(plan, points, count)
    group_fields = ", ".join(plan.groups)
    if coverage.get("Diagnostic: Groups"):
        low = Decimal(coverage["Diagnostic: Low value"])
        high = Decimal(coverage["Diagnostic: High value"])
        low_group, high_group = (coverage[f"Diagnostic: {label} group"] for label in ("Low", "High"))
        comparison = (f"Across {coverage['Diagnostic: Groups']:,} {group_fields} groups, the measured values span "
                      f"{number(low)} ({low_group}) to {number(high)} ({high_group}), a gap of {number(high - low)}.")
        if share := coverage.get("Diagnostic: Leading contribution"):
            findings.append(f"{high_group} represents {percentage(Decimal(share))} of the eligible grouped total.")
        if high != low:
            actions.append(f"Review the source records for {high_group} and {low_group} and compare their {group_fields} definitions and input coverage.")
    if comparison:
        findings.append(comparison)
    if plan.conditions and coverage["No eligible inputs"]:
        actions.append(f"Review the {coverage['No eligible inputs']:,} records that passed the filters but lack a usable calculation input.")
    measure = plan.terms[0][1] if plan.terms else plan.label
    root = (f"The descriptive {measure} differences by {group_fields} identify where to investigate. "
            "A causal explanation needs comparable groups and relevant explanatory fields."
            if comparison else f"The {measure} result is descriptive. No causal assessment was requested.")
    return findings, root, comparison, actions
