"""Interpret a limited set of business questions without executing analysis."""

from dataclasses import dataclass
import re

from metricverity.profiling import BUSINESS_COLUMNS, mapping_candidates, profile_columns, suggest_mappings


@dataclass(frozen=True)
class Roadmap:
    operation: str = ""
    columns: tuple[str, ...] = ()
    issue: str = ""


OPERATIONS = {
    "total": "Sum numeric values",
    "average": "Calculate the arithmetic mean",
    "distribution": "Summarize the numeric distribution",
    "count": "Count distinct nonblank values",
    "monthly": "Sum numeric values by calendar month",
}

SEMANTIC_COLUMNS = {
    "salary": ("salary", "annual salary", "base salary"),
    "production": ("production", "production quantity", "units produced", "output quantity"),
    "downtime": ("downtime", "downtime minutes", "downtime hours"),
    "employees": ("employee id", "employee number"),
}


ROLES = {
    "revenue": ("revenue", "sales amount", "sales revenue"),
    "cost": ("cost", "total cost", "cost amount"),
    "transaction type": ("type", "transaction type"),
    "transaction id": ("transaction id", "order id"),
    "employee": ("employee", "employee id", "employee name", "staff id", "staff name", "employee number"),
    "weekly working hours": ("weekly working hours", "weekly hours", "hours per week", "weekly work hours"),
    "employee status": ("employee status", "employment status", "status", "active"),
    "department": ("department", "department name", "team"),
    "downtime": ("downtime", "downtime hours", "downtime minutes", "downtime duration"),
    "downtime category": ("downtime category", "interruption category", "failure category", "category"),
    "product category": ("product category", "category", "product group"),
}


def normalized(text):
    return re.sub(r"[\s_-]+", " ", text.casefold()).strip()


def quote_column(column):
    return '"' + column.replace('"', '""') + '"'


def field_phrase(reference):
    """Normalize a complete noun phrase while retaining its measurement qualifier."""
    term = reference.strip()
    qualifier = re.fullmatch(r"(.+?)\s*(?:\(([^()]+)\)|\[([^\[\]]+)\]|\s+in\s+(.+))",
                             term, re.IGNORECASE)
    context = ""
    if qualifier:
        term = qualifier[1].strip()
        context = " ".join(next(value for value in qualifier.groups()[1:] if value).split())
    term = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", term)
    parts = normalized(term).split(" of ")
    if len(parts) > 2:
        return (), ""
    words = []
    for part in reversed(parts):
        part = re.sub(r"^(?:the|an|a) ", "", part)
        if not re.fullmatch(r"[^\W_]+(?: [^\W_]+)*", part):
            return (), ""
        for word in part.split():
            if len(word) > 4 and word.endswith("ies"):
                word = word[:-3] + "y"
            elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
                word = word[:-1]
            words.append(word)
    return tuple(words), context


def reference_key(term):
    words, qualifier = field_phrase(term)
    return normalized(term) if not qualifier else f"{' '.join(words)} ({qualifier})"


@dataclass(frozen=True)
class FieldClarification:
    term: str
    choices: tuple[str, ...]


class FieldResolutionError(ValueError):
    def __init__(self, issue, clarification):
        super().__init__(issue)
        self.clarification = clarification


class ColumnResolver:
    """Bind references against one revision, keeping confirmation above inference."""

    def __init__(self, columns, confirmed, numeric_columns=None, date_columns=None, *, alternates=None, temporary=None):
        self.columns = tuple(columns)
        self.mapping = dict(confirmed)
        self.alternates = alternates or {}
        self.temporary = temporary or {}
        self.confirmed = {}
        self.numeric_columns = numeric_columns
        self.numeric_status = {}
        self.resolutions = []
        self.date_columns = date_columns
        for role, column in confirmed.items():
            self.confirmed.setdefault(normalized(role), set()).add(column)
        self.phrases = {}
        for reference, column in (*zip(self.columns, self.columns), *confirmed.items()):
            words, context = field_phrase(reference)
            if words:
                self.phrases.setdefault(words, {}).setdefault(context, set()).add(column)
        self.inferred = {}
        self.alias_roles = {}
        for vocabulary in (BUSINESS_COLUMNS, SEMANTIC_COLUMNS, ROLES):
            for role, names in vocabulary.items():
                key = normalized(role)
                names = set(map(normalized, names))
                self.inferred.setdefault(key, set()).update(
                    column for column in self.columns if normalized(column) in names
                )
                for name in names - {key}:
                    self.alias_roles.setdefault(name, set()).add(key)

    def bindings(self, fields):
        return tuple((role, column) for role, column in self.mapping.items() if column in fields)

    def candidates(self, term):
        return self.candidate_source(term)[0]

    def candidate_source(self, term):
        name = normalized(term)
        words, context = field_phrase(term)
        confirmed = {column for role, column in self.mapping.items()
                     if normalized(role) == name and (not context or field_phrase(role)[1] == context)}
        if confirmed:
            return confirmed, "confirmed_role"
        actual = {column for column in self.columns
                  if normalized(column) == name and (not context or field_phrase(column)[1] == context)}
        if actual:
            return actual, "physical_header"
        key = reference_key(term)
        if key in self.temporary:
            return {self.temporary[key]}, "confirmed_for_request"
        if key in self.alternates:
            return set(self.alternates[key]), "remembered_alternate"
        inferred = set(self.inferred.get(name, ()))
        for role in self.alias_roles.get(name, ()):
            inferred.update(column for column in self.confirmed.get(role, self.inferred.get(role, ()))
                            if column in self.columns)
        if inferred:
            return inferred, "automatic"
        equivalents = self.phrases.get(words, {})
        if context:
            return equivalents.get(context, set()), "automatic"
        alternatives = set().union(*equivalents.values())
        if len(alternatives) > 1:
            return alternatives, "automatic"
        if "" in equivalents:
            return equivalents[""], "automatic"
        if re.fullmatch(r"[a-z]+", name):
            return {column for column in self.columns if normalized(column).endswith(f" {name}")}, "automatic"
        return set(), "automatic"

    def _numeric(self, columns):
        unchecked = tuple(column for column in columns if column not in self.numeric_status)
        if unchecked:
            matches = self.numeric_columns(unchecked)
            self.numeric_status.update((column, column in matches) for column in unchecked)
        return tuple(column for column in columns if self.numeric_status[column])

    def resolve(self, term, *, numeric=False):
        term = term.strip()
        quoted = term.startswith('"') and term.endswith('"')
        if quoted:
            source = "quoted_header"
            column = term[1:-1].replace('""', '"')
            if column not in self.columns:
                issue = f"Missing column in the selected version: {term}."
                return None, issue + self.alternatives(numeric)
        else:
            matches, source = self.candidate_source(term)
            if len(matches) > 1:
                choices = ", ".join(quote_column(name) for name in sorted(matches) if name in self.columns)
                detail = f" Use an exact quoted column from: {choices}." if choices else ""
                return None, f"Ambiguous field or role {term}.{detail}" + self.alternatives(numeric)
            if not matches:
                return None, f"No column or supported mapping found for {term}." + self.alternatives(numeric)
            column = next(iter(matches))
            if column not in self.columns:
                issue = f"Confirmed role referenced by {term} points to missing column {quote_column(column)} in the selected version."
                return None, issue + self.alternatives(numeric)
        if numeric and self.numeric_columns and not self._numeric((column,)):
            label = quote_column(column) if quoted else f"{quote_column(column)} (reference: {term})"
            return None, f"Column {label} has no usable numeric values." + self.alternatives(True)
        self.resolutions.append((term, column, source))
        return column, ""

    def alternatives(self, numeric=False):
        columns = self._numeric(self.columns) if numeric and self.numeric_columns else self.columns
        if not columns:
            return " No compatible numeric columns are available." if numeric else ""
        label = "Numeric columns" if numeric and self.numeric_columns else "Available fields"
        return f" {label}: {', '.join(map(quote_column, columns[:8]))}."

    def require(self, term, *, numeric=False):
        column, issue = self.resolve(term, numeric=numeric)
        if issue:
            pinned_name = normalized(term) in self.confirmed or any(
                normalized(column) == normalized(term) for column in self.columns
            )
            if not term.strip().startswith('"') and not pinned_name:
                matches = self.candidates(term)
                choices = self._numeric(self.columns) if numeric and self.numeric_columns else self.columns
                # For an ambiguity, show the compatible competing fields.
                if len(matches) > 1:
                    choices = tuple(column for column in choices if column in matches)
                if not matches or len(matches) > 1 or not matches.intersection(self.columns) or numeric:
                    raise FieldResolutionError(issue, FieldClarification(term.strip(), choices))
            raise ValueError(issue)
        return column


def usable_columns(columns, rows, *, dates=False):
    """Identify fields with an eligible value without retaining source rows."""
    from metricverity.formulas import numeric_input, other_input

    parse = (lambda value: other_input(value, "Transaction date")) if dates else numeric_input
    pending = dict(enumerate(columns))
    for values in rows:
        for index in tuple(pending):
            if parse(values[index])[0] is not None:
                pending.pop(index)
        if not pending:
            break
    return set(columns) - set(pending.values())


def schema_for(frame, confirmed, *, resolver=None):
    profile = profile_columns(frame)
    formats = dict(zip(profile["Column"], profile["Observed format"]))
    if resolver is not None:
        roles = (*mapping_candidates(list(formats)), *SEMANTIC_COLUMNS, *confirmed)
        aliases = {}
        for role in roles:
            matches = resolver.candidates(role)
            if len(matches) == 1 and (column := next(iter(matches))) in formats:
                aliases[role] = column
        return formats, aliases
    aliases = {role: column for role, column in suggest_mappings(list(formats)).items() if column}
    aliases.update({role: column for role, column in confirmed.items() if column in formats})
    for role, names in SEMANTIC_COLUMNS.items():
        matches = [column for column in formats if normalized(column) in names]
        if len(matches) == 1:
            aliases[role] = matches[0]
    return formats, aliases


def resolve_column(term, formats, aliases):
    literal = term.strip()
    if literal.startswith('"') and literal.endswith('"'):
        literal = literal[1:-1].replace('""', '"')
        if literal in formats:
            return literal, ""
        return None, f"Missing column in the selected version: {literal}."
    name = normalized(literal)
    matches = {column for column in formats if normalized(column) == name}
    matches.update(column for role, column in aliases.items() if normalized(role) == name)
    if len(matches) == 1:
        return matches.pop(), ""
    if matches:
        return None, f"Ambiguous field {literal}. Use the exact column name in double quotes."
    return None, f"No column or supported mapping found for {literal}."


def analyse_question(question, formats, aliases, *, resolver=None):
    text = " ".join(question.strip().rstrip("?").split()) if '"' not in question else question.strip().rstrip("?")
    if re.fullmatch(r"(?:how many (?:rows|records)(?: are there)?|count (?:rows|records))", text, re.I):
        return Roadmap("Count dataset records")
    if re.fullmatch(r"how many employees(?: are there)?", text, re.I):
        text = "Count distinct employees"
    match = re.fullmatch(
        r'(?:what is (?:the )?)?(total|sum|average|mean|distribution of|count distinct|monthly total(?: of)?) '
        r'(?:of )?("(?:[^"]|"")*"|[^"]+?)(?:\s+by\s+("(?:[^"]|"")*"|[^"]+))?', text, re.I
    )
    if not match:
        return Roadmap(issue="The operation or scope is unclear or unsupported. Try a suggested question, or specify a count, total, average, distribution or monthly total with its column.")
    operation, measure, group = match.groups()
    operation = {"sum": "total", "mean": "average"}.get(operation.lower(), operation.lower().split()[0])
    label = OPERATIONS[operation]
    resolve = resolver.resolve if resolver else lambda term, **kwargs: resolve_column(term, formats, aliases)
    column, issue = resolve(measure, numeric=operation != "count")
    if issue:
        return Roadmap(label, issue=issue)
    if operation != "count" and formats[column] != "Numeric":
        return Roadmap(label, (column,), f"{column} requires verified numeric values. Observed format: {formats[column]}."
                       + (resolver.alternatives(True) if resolver else ""))
    if operation == "monthly":
        if group:
            date_column, issue = resolve(group)
        else:
            dates = [name for name, kind in formats.items() if kind == "ISO date"]
            mapped_date, issue = resolve("Transaction date") if resolver else (None, "")
            if resolver and resolver.candidates("Transaction date") and issue:
                return Roadmap(label, (column,), issue)
            date_column = mapped_date or (dates[0] if len(dates) == 1 else None)
            issue = "" if date_column else ("Specify the date column after ‘by’." if dates else "A valid ISO date column is required.")
        if issue:
            return Roadmap(label, (column,), issue)
        if formats[date_column] != "ISO date":
            return Roadmap(label, (column, date_column), f"{date_column} requires valid ISO dates.")
        return Roadmap(label, (column, date_column))
    if group:
        group_column, issue = resolve(group)
        if issue:
            return Roadmap(label, (column,), issue)
        if group_column == column or formats[group_column] == "Empty":
            return Roadmap(label, (column,), "Choose a separate, populated grouping column.")
        return Roadmap(f"{label} by group", (column, group_column))
    return Roadmap(label, (column,))


def suggested_questions(formats, aliases):
    def quote(column):
        return '"' + column.replace('"', '""') + '"'

    suggestions = ["How many records are there?"]
    if employee_id := aliases.get("employees"):
        if formats[employee_id] != "Empty":
            suggestions.append(f"Count distinct {quote(employee_id)}")
    measures = [column for column, kind in formats.items() if kind == "Numeric"
                and not re.search(r"(?:^| )(?:id|identifier|sku|code)(?: |$)", normalized(column))]
    measure = next((aliases[role] for role in ("Revenue", "salary", "production", "downtime", "Cost")
                    if aliases.get(role) in measures), measures[0] if measures else None)
    if measure is None:
        return suggestions
    field = quote(measure)
    additive = any(measure == aliases.get(role) for role in ("Revenue", "Cost", "production", "downtime"))
    if additive:
        suggestions.append(f"Total {field}")
    suggestions.extend([f"Average {field}", f"Distribution of {field}"])
    categories = [column for column, kind in formats.items() if kind == "Text or mixed"]
    for category in ("department", "region", "product", "equipment", "category", "warehouse"):
        match = next((column for column in categories if normalized(column) == category), None)
        if match:
            suggestions.append(f"Average {field} by {quote(match)}")
            break
    dates = [column for column, kind in formats.items() if kind == "ISO date"]
    if dates and additive:
        suggestions.append(f"Monthly total {field} by {quote(dates[0])}")
    return suggestions
