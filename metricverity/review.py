"""Session-local review history. Rebuild each working view from the immutable source."""

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone

import pandas as pd

from metricverity.calculated_columns import ApprovedColumn, Calculation, column_name_error, exact_values
from metricverity.cleaning import DUPLICATE, MISSING, SPACE, Finding, row_text, valid_value


@dataclass(frozen=True)
class Decision:
    finding: Finding
    action: str
    column: str | None
    before: str
    after: str | None
    note: str


def approve(issue: Finding) -> Decision:
    if issue.proposed is None and issue.kind != DUPLICATE:
        raise ValueError("Enter a verified replacement for this issue.")
    return Decision(issue, "Approve", issue.column, issue.value, issue.proposed, issue.explanation)


def reject(issue: Finding) -> Decision:
    return Decision(issue, "Reject", issue.column, issue.value, issue.value,
                    "The reviewer declined this recommendation and kept the current value.")


def remove_repeat(issue, note):
    if issue.kind not in {"Potential duplicate", "Key-based duplicate"} or not note.strip():
        raise ValueError("Record how you verified that both source rows represent the same record.")
    return Decision(issue, "Remove repeat", None, issue.value, None, note.strip())


def manual(issue: Finding, frame: pd.DataFrame, rules: dict[str, str],
           column: str, value: str, note: str, *, clear=False) -> Decision:
    if issue.column is not None and column != issue.column:
        raise ValueError("Choose the flagged column.")
    before = frame.at[issue.row, column]
    if clear:
        if not note.strip() or not before or value != "":
            raise ValueError("Confirm a nonempty field and provide a reason for setting it missing.")
        return Decision(issue, "Set missing", column, before, "", note.strip())
    if not note.strip() or not value.strip() or value == before:
        raise ValueError("Supply a different, nonblank value and a verification note.")
    if issue.kind == SPACE and value != value.strip():
        raise ValueError("Remove the surrounding whitespace to resolve this issue.")
    if not valid_value(value.strip(), rules.get(column)):
        raise ValueError("The replacement must pass this column's date or decimal rule.")
    return Decision(issue, "Manual edit", column, before, value, note.strip())


def correction_method(change):
    if change.action == "Reject":
        return "No correction"
    if change.column is None:
        return "Duplicate exclusion"
    if change.action == "Set missing":
        return "Set missing"
    if change.action == "Manual edit":
        if change.finding.kind == MISSING:
            return "Verified missing-value replacement"
        if change.finding.kind == "Inconsistent category":
            return "Category selection or verified replacement"
        return "Manual correction"
    return {SPACE: "Whitespace trim", "Number formatting": "Number formatting",
            "Inconsistent category": "Category standardization"}.get(change.finding.kind, "Suggested correction")


@dataclass(frozen=True)
class Batch:
    number: int
    timestamp: str
    decisions: tuple[Decision, ...]
    undo_of: int | None = None
    bulk: bool = False
    calculated: ApprovedColumn | None = None
    redo_of: int | None = None
    replaces: tuple[int, int] | None = None
    validation: dict | None = None
    reversible: bool = True


@dataclass
class Review:
    history: list[Batch] = field(default_factory=list)
    dataset: str = ""
    policy: dict = field(default_factory=dict)

    def event_state(self):
        active, redo = {}, []
        for batch in self.history:
            if batch.undo_of is not None:
                target = active.pop(batch.undo_of)
                if batch.reversible:
                    redo.append(target.number)
                else:
                    redo.clear()
            elif batch.redo_of is not None:
                active[redo.pop()] = self.history[batch.redo_of - 1]
            else:
                active[batch.number] = batch
                redo.clear()
        return active, redo

    def active(self) -> list[Batch]:
        active, _ = self.event_state()
        return [active[number] for number in sorted(active)]

    def decision_entries(self, *, omit=None):
        slots, locations = {}, {}
        for batch in self.active():
            for index, change in enumerate(batch.decisions):
                location = batch.number, index
                slot = locations[batch.replaces] if batch.replaces else location
                locations[location] = slot
                slots[slot] = (location, change)
        return [(location, change) for location, change in slots.values() if location != omit]

    def record(self, decisions: tuple[Decision, ...], *, bulk: bool = False) -> None:
        if decisions:
            self._append(decisions, bulk=bulk)

    def record_checked(self, decisions, frame, rules, *, bulk=False):
        if not decisions:
            return
        rules.validate_changes(frame, decisions)
        self._append(decisions, bulk=bulk,
                     validation={"policy": deepcopy(rules.policy), "mapping": dict(rules.mapping)})

    def amend(self, raw, location, decision, rules):
        previous, baseline = self.edit_context(raw, location)
        if decision.finding != previous.finding:
            raise ValueError("The revised decision must refer to the same finding.")
        rules.validate_amendment(self.source_view(raw)[0], baseline, decision)
        self._append((decision,), replaces=location,
                     validation={"policy": deepcopy(rules.policy), "mapping": dict(rules.mapping)})

    def _append(self, decisions: tuple[Decision, ...], undo_of: int | None = None, bulk: bool = False,
                calculated: ApprovedColumn | None = None, *, redo_of=None, replaces=None,
                validation=None, reversible=True) -> None:
        self.history.append(Batch(len(self.history) + 1, datetime.now(timezone.utc).isoformat(),
                                  decisions, undo_of, bulk, calculated, redo_of, replaces, validation,
                                  reversible))

    def calculated_columns(self):
        return {batch.calculated.name: batch for batch in self.active() if batch.calculated}

    def applied_name(self, formula):
        return next((name for name, batch in self.calculated_columns().items()
                     if batch.calculated.formula == formula), None)

    def approve_column(self, raw, formula: Calculation, name, *, dataset, revision, approved):
        if not approved:
            raise ValueError("Confirm the calculated column before applying it.")
        if (dataset, revision) != (self.dataset, len(self.history)):
            raise ValueError("The dataset has changed. Review the current Cleaned preview and confirm again.")
        clean, _ = self.materialize(raw)
        name = name.strip()
        if error := column_name_error(name, clean):
            raise ValueError(error)
        if existing := self.applied_name(formula):
            raise ValueError(f"This calculation is already applied as {existing}.")
        result = formula.evaluate(clean)
        values = exact_values(result)
        included = values.ne("")
        if not included.any():
            raise ValueError("No source rows have a usable calculated result.")
        exclusions = result.statuses[~included].to_dict()
        exclusions.update({int(row): "Excluded by review" for row in raw.index.difference(clean.index)})
        contributors = result.statuses.eq("Included") | result.statuses.str.startswith(("Contributes to the window", "Contributed to the calculation"))
        column = ApprovedColumn(name, formula, dataset, revision, tuple(result.statuses.index[contributors]),
                                values[included].to_dict(), exclusions)
        self._append((), calculated=column)

    def dependents(self, name):
        return [column for column, batch in self.calculated_columns().items()
                if name in batch.calculated.formula.columns]

    def remove_column(self, name):
        batch = self.calculated_columns().get(name)
        if batch is None:
            raise ValueError("This calculated column is no longer active.")
        if dependents := self.dependents(name):
            raise ValueError("Remove dependent calculated columns first: " + ", ".join(dependents))
        self._append((), undo_of=batch.number, reversible=False)

    def undo(self) -> None:
        active = self.active()
        if active:
            self._append((), active[-1].number)

    def redo_target(self):
        _, redo = self.event_state()
        return redo[-1] if redo else None

    def redo(self):
        if (target := self.redo_target()) is not None:
            self._append((), redo_of=target)

    def edit_context(self, raw, location):
        """Restore this decision's input provided later decisions do not depend on it."""
        entries = dict(self.decision_entries())
        if location not in entries:
            raise ValueError("This decision is no longer effective.")
        target = entries[location]
        row, column = target.finding.row, target.column
        after_target = False
        for current, change in entries.items():
            if current == location:
                after_target = True
                continue
            if not after_target:
                continue
            same_row = change.finding.row == row
            whole_record = change.finding.column is None or target.finding.column is None
            same_cell = change.column == column or change.finding.column == target.finding.column
            peer_dependency = (change.finding.peer == row or
                               change.finding.row == target.finding.peer and change.action != "Reject")
            if (same_row and (whole_record or same_cell)) or peer_dependency:
                raise ValueError("A later decision depends on this record or field. Undo that decision first.")
        return target, self.source_view(raw, omit=location)[0]

    def materialize(self, raw: pd.DataFrame) -> tuple[pd.DataFrame, set[Finding]]:
        clean, rejected = self.source_view(raw)
        for batch in self.calculated_columns().values():
            column = batch.calculated
            clean[column.name] = exact_values(column.formula.evaluate(clean))
        return clean, rejected

    def source_view(self, raw, *, omit=None):
        clean = raw.copy()
        rejected = set()
        excluded = set()
        for _, change in self.decision_entries(omit=omit):
            issue = change.finding
            if change.action == "Reject":
                rejected.add(issue)
            elif change.column is None:
                excluded.add(issue.row)
                rejected.discard(issue)
            else:
                clean.at[issue.row, change.column] = change.after
                rejected.discard(issue)
        clean = clean.drop(index=excluded)
        return clean, rejected

    def entries(self, batch: Batch):
        """Return the decisions represented by either an original or an undo event."""
        target = batch.undo_of or batch.redo_of
        return self.history[target - 1].decisions if target else batch.decisions

    def audit_rows(self, raw: pd.DataFrame):
        for batch in self.history:
            target = batch.undo_of or batch.redo_of
            original_batch = self.history[target - 1] if target else batch
            if column := original_batch.calculated:
                yield {"event": batch.number, "timestamp_utc": batch.timestamp, "undo_of": batch.undo_of,
                       "redo_of": batch.redo_of,
                       "action": "Remove calculated column" if batch.undo_of else "Apply calculated column",
                       **column.evidence()}
            for change in self.entries(batch):
                issue = change.finding
                before, after = change.before, change.after
                if original_batch.replaces:
                    event, index = original_batch.replaces
                    previous = self.history[event - 1].decisions[index]
                    if previous.column == change.column:
                        before = previous.after
                if batch.undo_of:
                    before, after = after, before
                yield {
                    "event": batch.number, "timestamp_utc": batch.timestamp,
                    "undo_of": batch.undo_of, "redo_of": batch.redo_of,
                    "replaces": original_batch.replaces, "source_row": issue.row, "column": change.column,
                    "issue": issue.kind, "matched_source_row": issue.peer,
                    "action": ("Undo " if batch.undo_of else "Redo " if batch.redo_of else "") + change.action,
                    "correction_method": correction_method(change),
                    "bulk_review": original_batch.bulk,
                    "bulk_approval": original_batch.bulk and change.action != "Reject",
                    "proposed_value": issue.proposed, "proposal_explanation": issue.explanation,
                    "original": row_text(raw, issue.row) if change.column is None
                                else raw.at[issue.row, change.column],
                    "before": before, "after": after, "reason": issue.reason, "note": change.note,
                    "validation": original_batch.validation,
                }
