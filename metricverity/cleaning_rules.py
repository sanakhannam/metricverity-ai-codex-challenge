"""Applicable cleaning checks and constrained, dataset-local business rules."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import operator
import unicodedata

from metricverity.cleaning import (
    CATEGORIES, DATE, DUPLICATE, MISSING, NUMBER, SPACE, Finding, inspect, row_text, valid_value, validation_rules,
)
from metricverity.ingestion import MAX_COLUMNS
from metricverity.schema import compatible, header_type, infer_schema, label_key, value_kind

POTENTIAL = "Potential duplicate"
KEY = "Key-based duplicate"
TYPE = "Mixed value types"
INVALID = "Incompatible value"
FORMAT = "Number formatting"
CATEGORY = "Inconsistent category"
OUTLIER = "Potential outlier"
RANGE = "Range violation"
STRUCTURE = "Structural issue"
RELATION = "Relationship integrity"
BUSINESS = "Business rule violation"
KINDS = (DUPLICATE, POTENTIAL, KEY, MISSING, NUMBER, DATE, INVALID, TYPE, SPACE,
         FORMAT, CATEGORY, OUTLIER, RANGE, STRUCTURE, RELATION, BUSINESS)
COLUMN_TYPES = {"Text", "Identifier", "Boolean", "Integer", "Decimal", "Date",
                "DateTime", "Time", "Percentage", "Category", "Currency / monetary measure"}
NUMERIC_TYPES = {"Integer", "Decimal", "Currency / monetary measure"}
OPS = {"eq": operator.eq, "ne": operator.ne, "lt": operator.lt, "le": operator.le,
       "gt": operator.gt, "ge": operator.ge}


def numeric(value):
    if value_kind(value) not in {"Integer", "Decimal", "Scientific notation", "Grouped number", "Zero-padded digits"}:
        return None
    try:
        result = Decimal(value.replace(",", ""))
        return result if abs(result.adjusted()) <= 1000 else None
    except InvalidOperation:
        return None


def normal(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def forbidden_controls(value):
    return any(unicodedata.category(char) == "Cc" and char not in "\t\n\r" for char in value)


def validate_policy(policy, columns):
    """Validate a bounded declarative object before use or workspace restoration."""
    def require(condition, message):
        if not condition:
            raise ValueError(message)

    def valid_label(value):
        return isinstance(value, str) and 0 < len(value) <= 1000 and bool(value.strip())

    def column(name):
        return isinstance(name, str) and name in columns

    require(isinstance(policy, dict) and policy.keys() <= {"columns", "key", "relationships", "comparisons"},
            "Use a rule object with columns, key, relationships and comparisons.")
    fields = policy.get("columns", {})
    require(isinstance(fields, dict), "Column rules must be an object keyed by dataset column.")
    for name, rules in fields.items():
        require(column(name) and isinstance(rules, dict) and
                rules.keys() <= {"type", "required", "categories", "min", "max", "max_length"},
                "Column rules must name a source column and supported checks.")
        if "type" in rules:
            require(isinstance(rules["type"], str) and rules["type"] in COLUMN_TYPES, "Unknown column type.")
        if "required" in rules:
            require(type(rules["required"]) is bool, "Required must be true or false.")
        if "categories" in rules:
            labels = rules["categories"]
            require(isinstance(labels, list) and 0 < len(labels) <= 100 and
                    all(map(valid_label, labels)) and len({normal(label) for label in labels}) == len(labels),
                    "Supply distinct, nonblank category labels with distinct normalized spellings.")
        for bound in ("min", "max"):
            if bound in rules:
                require(valid_label(rules[bound]) and numeric(rules[bound]) is not None,
                        "Range bounds must be numeric strings.")
        if {"min", "max"} <= rules.keys():
            require(numeric(rules["min"]) <= numeric(rules["max"]), "The minimum must be at most the maximum.")
        if "max_length" in rules:
            require(type(rules["max_length"]) is int and 1 <= rules["max_length"] <= 32767,
                    "Maximum length must be an integer from 1 to 32767.")
    key = policy.get("key", [])
    require(isinstance(key, list) and len(key) <= MAX_COLUMNS and all(map(column, key)) and
            len(set(key)) == len(key), "A unique key must list distinct source columns.")
    for group, keys in (("relationships", {"column", "references"}),
                        ("comparisons", {"column", "other", "op", "mode"})):
        rules = policy.get(group, [])
        require(isinstance(rules, list) and len(rules) <= 20, "Use at most 20 rules per rule group.")
        for rule in rules:
            require(isinstance(rule, dict) and rule.keys() == keys, f"Invalid {group} rule.")
            other = rule.get("references", rule.get("other"))
            require(column(rule["column"]) and column(other) and other != rule["column"],
                    "Each relationship or comparison must name two distinct source columns.")
            if group == "comparisons":
                require(isinstance(rule["op"], str) and rule["op"] in OPS and rule["mode"] in ("number", "date", "text"),
                        "Use eq, ne, lt, le, gt or ge with number, date or text.")
    return policy


@dataclass(frozen=True)
class Evaluation:
    findings: list
    scope: dict


class RuleBook:
    def __init__(self, raw, mapping, policy):
        legacy = validation_rules(raw, mapping)
        self._configure(raw.columns, mapping, policy, legacy, infer_schema(raw, legacy),
                        raw.attrs.get("source_types", {}))

    @classmethod
    def from_profile(cls, columns, mapping, policy, legacy, schema):
        """Use a complete source profile in place of a materialized frame."""
        rules = {column: rule for column, rule in legacy.items() if column not in mapping.values()}
        for role, rule in (("Cost", NUMBER), ("Revenue", NUMBER), ("Transaction date", DATE)):
            if mapping.get(role) in columns:
                rules[mapping[role]] = rule
        book = cls.__new__(cls)
        book._configure(columns, mapping, policy, rules, schema, {})
        return book

    def _configure(self, columns, mapping, policy, legacy, expected, declarations):
        self.policy = validate_policy(policy, columns)
        self.fields = policy.get("columns", {})
        self.key = policy.get("key", [])
        self.relationships = policy.get("relationships", [])
        self.comparisons = policy.get("comparisons", [])
        self.legacy = legacy
        self.types = {}
        self.untyped = set()
        for column, field in expected.items():
            name = header_type(label_key(column))
            declared = declarations.get(column)
            chosen = self.fields.get(column, {}).get("type")
            default = {NUMBER: "Decimal", DATE: "Date"}.get(self.legacy.get(column), field.expected)
            if default == "Integer" and not (name or declared):
                default = "Decimal"
            if not (chosen or column in self.legacy or name or declared):
                self.untyped.add(column)
            self.types[column] = chosen or default
        self.legacy = {column: rule for column, rule in self.legacy.items()
                       if "type" not in self.fields.get(column, {})}
        self.mapping = mapping

    def type_error(self, column, value):
        legacy = self.legacy.get(column)
        expected = self.types[column]
        if legacy:
            return legacy if not valid_value(value, legacy) else None
        if expected in {"Not confirmed", "Text", "Category", "Identifier"}:
            return None
        kind = value_kind(value)
        if expected == "Boolean" and value in {"0", "1"}:
            return None
        if expected == "Integer" and kind == "Zero-padded digits":
            return None
        if (kind in {"Zero-padded digits", "Grouped number"} and expected in NUMERIC_TYPES and
                (expected != "Integer" or "." not in value)):
            return None
        if not compatible(kind, expected):
            return DATE if expected == "Date" else NUMBER if expected in NUMERIC_TYPES else INVALID
        return None

    def local_checks(self, column, value):
        rule = self.fields.get(column, {})
        if forbidden_controls(value):
            yield STRUCTURE, "The field contains a control character.", None
        if "max_length" in rule and len(value) > rule["max_length"]:
            yield STRUCTURE, f"The field exceeds the configured length limit of {rule['max_length']}.", None
        stripped = value.strip()
        if not stripped:
            if rule.get("required"):
                yield MISSING, "The configured rule requires a value in this column.", None
            return
        if kind := self.type_error(column, stripped):
            expected = self.legacy.get(column) or self.types[column]
            yield kind, f"The value is incompatible with this column's {expected} rule.", None
        if labels := rule.get("categories"):
            if value not in labels:
                suggestion = next((label for label in labels if normal(label) == normal(value)), None)
                yield CATEGORY, "The label is outside the configured category list.", suggestion
        lower, upper = rule.get("min"), rule.get("max")
        if lower is not None or upper is not None:
            number = numeric(stripped)
            if number is not None and ((lower is not None and number < numeric(lower)) or
                                       (upper is not None and number > numeric(upper))):
                yield RANGE, f"The configured inclusive bounds are {lower or 'unbounded'} to {upper or 'unbounded'}.", None
            elif number is None and not self.type_error(column, stripped):
                yield NUMBER, "The configured numeric range requires a parseable number.", None

    def context_checks(self, column, values, contains, *, primary_only=False):
        for rule in self.relationships:
            if rule["column"] == column:
                value = values(column)
                target = rule["references"]
                if value.strip() and not contains(target, value):
                    yield RELATION, f"The exact value must exist in {target!r}.", None
        for rule in self.comparisons:
            left, right = rule["column"], rule["other"]
            if column != left and (primary_only or column != right):
                continue
            a, b = values(left).strip(), values(right).strip()
            if not a or not b:
                continue
            if rule["mode"] == "number":
                a, b = numeric(a), numeric(b)
            elif rule["mode"] == "date":
                a, b = (a, b) if valid_value(a, DATE) and valid_value(b, DATE) else (None, None)
            if a is None or b is None or not OPS[rule["op"]](a, b):
                yield BUSINESS, f"{left!r} must satisfy {rule['op']} against {right!r} in {rule['mode']} mode.", None

    def inspect(self, frame):
        base = inspect(frame, self.legacy, self.mapping)
        findings = {(i.row, i.column, i.kind): i for i in base.issues}
        scope = dict.fromkeys(KINDS, 0)

        def add(row, column, kind, value, detail, proposed=None, peer=None):
            previous = findings.get((row, column, kind))
            if previous and previous.detail and previous.detail != detail:
                detail = f"{previous.detail} {detail}"
            findings[row, column, kind] = Finding(row, column, kind, value, proposed, peer, detail=detail)

        scope.update({DUPLICATE: len(frame), SPACE: frame.size, STRUCTURE: frame.size})
        scope[RELATION] = sum(frame[rule["column"]].str.strip().ne("").sum() for rule in self.relationships)
        scope[BUSINESS] = sum((frame[rule["column"]].str.strip().ne("") &
                              frame[rule["other"]].str.strip().ne("")).sum() for rule in self.comparisons)
        exact = {i.row for i in base.issues if i.kind == DUPLICATE}
        normalized, keys = {}, {}
        records = frame.itertuples(index=False, name=None)
        key_positions = [frame.columns.get_loc(name) for name in self.key]
        for row, record in zip(frame.index, records, strict=True):
            normalized_row = tuple(map(normal, record))
            if any(normalized_row):
                scope[POTENTIAL] += 1
                if normalized_row in normalized and row not in exact:
                    peer = normalized[normalized_row]
                    add(row, None, POTENTIAL, row_text(frame, row),
                        f"Normalization matches source row {peer}. Verify whether both rows represent the same record.", peer=peer)
                normalized.setdefault(normalized_row, row)
            key = tuple(record[position] for position in key_positions)
            if key and all(value.strip() for value in key):
                scope[KEY] += 1
                if key in keys:
                    peer = keys[key]
                    add(row, None, KEY, row_text(frame, row),
                        f"The configured unique key {self.key!r} matches source row {peer}.", peer=peer)
                keys.setdefault(key, row)
        referenced = {rule["references"]: set(frame[rule["references"]]) for rule in self.relationships}
        comparison_columns = {rule["column"] for rule in self.comparisons}
        relationship_columns = {rule["column"] for rule in self.relationships}
        for column, series in frame.items():
            expected = self.types[column]
            rule = self.fields.get(column, {})
            if rule.get("required") is not False:
                scope[MISSING] += len(series)
            labels = Counter(series)
            families = {}
            common_family = None
            if column in self.untyped:
                family_counts = Counter()
                for value, count in labels.items():
                    if value.strip():
                        kind = value_kind(value.strip())
                        families[value] = "Number" if kind in {
                            "Integer", "Decimal", "Grouped number", "Scientific notation"
                        } else kind.removeprefix("Invalid ")
                        family_counts[families[value]] += count
                scope[TYPE] += sum(family_counts.values())
                if len(family_counts) > 1:
                    majority, count = family_counts.most_common(1)[0]
                    common_family = majority if 2 * count > sum(family_counts.values()) else ""
            labels_rule = rule.get("categories")
            category = (expected == "Category" or labels_rule or column == self.mapping.get("Chart category") or
                        column.strip().casefold() in CATEGORIES and column not in self.mapping.values())
            canonical = defaultdict(list)
            if category and not labels_rule:
                for label in labels:
                    if label.strip():
                        canonical[normal(label)].append(label)
            if category:
                scope[CATEGORY] += sum(count for label, count in labels.items() if label.strip())
            measured = []
            for row, value in series.items():
                stripped = value.strip()
                if labels_rule and value in labels_rule:
                    findings.pop((row, column, SPACE), None)
                if not stripped:
                    if rule.get("required") is False:
                        findings.pop((row, column, MISSING), None)
                else:
                    legacy = self.legacy.get(column)
                    if legacy == NUMBER or expected in NUMERIC_TYPES or {"min", "max"} & rule.keys():
                        scope[NUMBER] += 1
                    if {"min", "max"} & rule.keys() and numeric(stripped) is not None:
                        scope[RANGE] += 1
                    if legacy == DATE or expected == "Date":
                        scope[DATE] += 1
                    if expected not in NUMERIC_TYPES | {"Date", "Text", "Category", "Identifier", "Not confirmed"}:
                        scope[INVALID] += 1
                    if common_family is not None and families[value] != common_family:
                        add(row, column, TYPE, value, "This column mixes incompatible value formats. Confirm its intended type.")
                    if expected in NUMERIC_TYPES and not self.type_error(column, stripped):
                        number = numeric(stripped)
                        if number is not None:
                            measured.append((number, row, value))
                    if expected in NUMERIC_TYPES:
                        scope[FORMAT] += 1
                        if (value_kind(stripped) == "Grouped number" and
                                (legacy == NUMBER or expected == "Integer" and "." not in stripped)):
                            add(row, column, FORMAT, value, "Remove grouping separators for plain numeric input.",
                                stripped.replace(",", ""))
                    forms = canonical.get(normal(value), ())
                    # Ordinary category padding already has its own finding.
                    if len({label.strip() for label in forms}) > 1:
                        highest = max(labels[label] for label in forms)
                        common = [label for label in forms if labels[label] == highest and label == label.strip()]
                        if len(common) != 1 or value != common[0]:
                            add(row, column, CATEGORY, value, "Multiple spellings share the same normalized label.",
                                common[0] if len(common) == 1 else None)
                for kind, detail, proposed in self.local_checks(column, value):
                    add(row, column, kind, value, detail, proposed)
                if column in comparison_columns | relationship_columns:
                    for kind, detail, proposed in self.context_checks(
                        column, lambda name: frame.at[row, name], lambda name, x: x in referenced[name],
                        primary_only=True,
                    ):
                        add(row, column, kind, value, detail, proposed)
            if len(measured) >= 8:
                measured.sort()
                # Nearest-rank quartiles, with no inference when the IQR is zero.
                q1, q3 = (measured[(len(measured) * rank + 3) // 4 - 1][0] for rank in (1, 3))
                if q3 > q1:
                    scope[OUTLIER] += len(measured)
                    margin = (q3 - q1) * Decimal("1.5")
                    for number, row, value in measured:
                        if number < q1 - margin or number > q3 + margin:
                            add(row, column, OUTLIER, value, "Outside the 1.5 × IQR fences. Review the source and context.")
        return Evaluation(list(findings.values()), scope)

    def validate_changes(self, frame, changes):
        """Validate the final proposed batch together, including inbound references."""
        edited = {(d.finding.row, d.column): d.after for d in changes
                  if d.action != "Reject" and d.column is not None}
        removed = {d.finding.row for d in changes if d.action != "Reject" and d.column is None}
        if not edited and not removed:
            return
        by_column = defaultdict(dict)
        for (row, column), value in edited.items():
            by_column[column][row] = value

        def current(row, column):
            key = row, column
            return edited[key] if key in edited else frame.at[key]

        for change in changes:
            issue = change.finding
            if change.column is None and change.action != "Reject":
                if issue.peer not in frame.index or issue.peer in removed:
                    raise ValueError("The matching source row must remain in the working copy.")
                if issue.kind == KEY:
                    matching = bool(self.key) and all(
                        frame.at[issue.row, name].strip() and
                        frame.at[issue.row, name] == frame.at[issue.peer, name] for name in self.key
                    )
                elif issue.kind == POTENTIAL:
                    matching = all(normal(frame.at[issue.row, name]) == normal(frame.at[issue.peer, name])
                                   for name in frame)
                else:
                    matching = frame.loc[issue.row].equals(frame.loc[issue.peer])
                if not matching:
                    raise ValueError("These records no longer match under the applicable duplicate rule.")

        keys = {}
        if self.key and any(name in by_column for name in self.key):
            keys = {row: tuple(current(row, name) for name in self.key)
                    for row in frame.index if row not in removed}
        key_counts = Counter(keys.values())
        refs = {rule["references"] for rule in self.relationships}
        counts = {column: Counter(frame[column]) for column in refs}
        final_counts = {column: values.copy() for column, values in counts.items()}
        for column in refs:
            for row in removed | by_column[column].keys():
                final_counts[column][frame.at[row, column]] -= 1
                if row not in removed:
                    final_counts[column][current(row, column)] += 1
        for (row, column), value in edited.items():
            for _, detail, _ in self.local_checks(column, value):
                raise ValueError(f"Source row {row}, {column}: {detail}")
            if self.relationships or self.comparisons:
                for _, detail, _ in self.context_checks(
                    column, lambda name: current(row, name), lambda name, x: final_counts[name][x] > 0
                ):
                    raise ValueError(f"Source row {row}, {column}: {detail}")
            if column in self.key:
                key = keys[row]
                if all(item.strip() for item in key) and key_counts[key] > 1:
                    raise ValueError(f"Source row {row}: the replacement duplicates the configured unique key.")
        for rule in self.relationships:
            child, parent = rule["column"], rule["references"]
            lost = {value for value in counts[parent] if counts[parent][value] and not final_counts[parent][value]}
            if lost and any(row not in removed and current(row, child) in lost and current(row, child).strip()
                            for row in frame.index):
                raise ValueError(f"The change would leave a {child!r} value without a match in {parent!r}.")

    def validate_amendment(self, previous, baseline, decision):
        self.validate_changes(baseline, (decision,))
        if not self.relationships:
            return
        final = baseline.copy()
        row = decision.finding.row
        if decision.action != "Reject":
            if decision.column is None:
                final = final.drop(index=row)
            else:
                final.at[row, decision.column] = decision.after
        for rule in self.relationships:
            child, parent = rule["column"], rule["references"]
            lost = set(previous[parent]).difference(final[parent])
            if any(value.strip() and value in lost for value in final[child]):
                raise ValueError(f"The revised decision would leave a {child!r} value without a match in {parent!r}.")
