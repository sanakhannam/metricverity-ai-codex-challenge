"""Measure a bounded profiling workload without editing the selected dataset."""

from collections import Counter
from time import perf_counter_ns

from metricverity.cleaning import DATE, DUPLICATE, MISSING, NUMBER, inspect, validation_rules
from metricverity.profiling import profile_columns

PERFORMANCE = "Processing Performance"
METHOD = "Column profiling and baseline quality checks"
LIMITATIONS = (
    "Profiling includes column summaries and baseline missing, duplicate and configured number/date checks.",
    "Timing excludes parsing, Working Copy materialization, record reconciliation and browser activity.",
    "Peak memory is not measured in the shared application process.",
)
SQLITE_LIMITATIONS = (
    LIMITATIONS[0],
    "Timing includes opening the pinned revision and building a fresh profile.",
    "Timing excludes ingestion, record reconciliation and browser activity.",
    LIMITATIONS[2],
)


def profile_workload(raw, frame, mapping):
    started = perf_counter_ns()
    rules = validation_rules(raw, mapping)
    profile_columns(frame)
    inspection = inspect(frame, rules, mapping)
    elapsed = perf_counter_ns() - started
    kinds = Counter(issue.kind for issue in inspection.issues)
    return inspection, {
        "elapsed_ns": elapsed,
        "missing": kinds[MISSING],
        "duplicates": kinds[DUPLICATE],
        "invalid": kinds[DATE] + kinds[NUMBER],
        "validated_cells": inspection.dimensions["Validity"][1],
    }


def reconcile(raw, frame, excluded):
    source_ids = set(raw.index)
    selected_ids = set(frame.index)
    return {
        "source_records": len(raw),
        "records": len(frame),
        "excluded": len(excluded),
        "reconciled": (
            raw.index.is_unique and frame.index.is_unique
            and selected_ids.isdisjoint(excluded) and source_ids == selected_ids | excluded
        ),
    }
