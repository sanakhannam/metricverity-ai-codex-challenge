"""Constrained derived columns projected from existing revision rows."""

from collections import Counter
from decimal import Decimal, InvalidOperation
import json

from metricverity.aligned_columns import decode_aligned
from metricverity.calculated_columns import column_name_error_for
from metricverity.disk_analysis import comparison_predicate
from metricverity.formula_custom import evaluate_row, parse_expression
from metricverity.formulas import STREAMING_SCALARS, numeric_input
from metricverity.sql_scalar import scalar_definition, validate_scalar_row

OPERATIONS = ("Custom arithmetic", "Conditional value", "Trim text", "Convert to decimal")
SCALAR_OPERATIONS = ("Broadcast SQL scalar", "Broadcast verified scalar")


def scalar_row(spec):
    args = spec["arguments"]
    if spec["operation"] == "Broadcast SQL scalar":
        return scalar_definition(args["capture"])[2]
    if spec["operation"] == "Broadcast verified scalar":
        return validate_scalar_row(args.get("source_row_id"))
    return None


def scalar_projection(value, row, status):
    def project(values, source_id=None):
        return (value, status) if row is None or source_id == row else ("", "Outside selected scalar row")

    return project


def compile_transform(columns, spec):
    """Validate a portable definition and bind it to positions in its parent schema."""
    if not isinstance(spec, dict) or set(spec) != {"name", "operation", "arguments"}:
        raise ValueError("Invalid transformation definition.")
    name, operation, args = spec["name"], spec["operation"], spec["arguments"]
    if (not isinstance(name, str) or name != name.strip() or operation not in (*OPERATIONS, "Broadcast verified scalar", "Broadcast SQL scalar", "Captured aligned values")
            or not isinstance(args, dict)):
        raise ValueError("Invalid transformation operation or column name.")
    if error := column_name_error_for(name, (*columns, "Source Row ID")):
        raise ValueError(error)

    def index(column):
        if not isinstance(column, str) or column not in columns:
            raise ValueError("Map each input to a column in the selected revision.")
        return columns.index(column)

    if operation == "Captured aligned values" and set(args) == {"column", "capture"}:
        index(args["column"])
        _, cells = decode_aligned(args["capture"])

        def apply(values, source_id):
            value = cells.get(str(source_id))
            return (value, "Included") if value not in (None, "") else ("", "No result for source row")

        return apply

    if operation == "Broadcast SQL scalar" and set(args) == {"column", "capture"}:
        index(args["column"])
        _, amount, row = scalar_definition(args["capture"])
        return scalar_projection(format(amount, "f"), row, "Included" if row is not None else "Broadcast from captured SQL scalar")

    if operation == "Broadcast verified scalar" and set(args) - {"source_row_id"} == {"value", "measure", "recipe", "conditions"}:
        index(args["measure"])
        if (not isinstance(args["recipe"], str) or args["recipe"] not in STREAMING_SCALARS
                or not isinstance(args["value"], str) or len(args["value"]) > 200
                or not isinstance(args["conditions"], list) or len(args["conditions"]) > 2):
            raise ValueError("Invalid verified scalar definition.")
        for condition in args["conditions"]:
            if (not isinstance(condition, dict) or set(condition) != {"column", "operator", "value"}
                    or any(not isinstance(value, str) for value in condition.values())):
                raise ValueError("Invalid verified scalar condition.")
            index(condition["column"])
            comparison_predicate(condition["operator"], condition["value"])
        try:
            amount = Decimal(args["value"])
        except InvalidOperation:
            raise ValueError("Invalid verified scalar value.") from None
        if not amount.is_finite():
            raise ValueError("Invalid verified scalar value.")
        return scalar_projection(args["value"], validate_scalar_row(args.get("source_row_id")), "Included")

    if operation == "Custom arithmetic" and set(args) == {"expression", "bindings"}:
        if not isinstance(args["expression"], str) or not isinstance(args["bindings"], dict):
            raise ValueError("Enter an arithmetic expression and its input mapping.")
        expression = parse_expression(args["expression"])
        if set(args["bindings"]) != set(expression.aliases):
            raise ValueError("Map every referenced alias.")
        bindings = {alias: index(args["bindings"][alias]) for alias in expression.aliases}

        def apply(values):
            amount, status = evaluate_row(expression, {alias: numeric_input(values[pos]) for alias, pos in bindings.items()})
            return (format(amount, "f") if amount is not None else ""), status

        return apply

    if operation == "Conditional value" and set(args) == {"column", "condition", "value", "yes", "no"}:
        if any(not isinstance(item, str) or len(item) > 500 or "\x00" in item for item in args.values()):
            raise ValueError("Enter valid condition and result text up to 500 characters.")
        pos = index(args["column"])
        predicate = comparison_predicate(args["condition"], args["value"])
        return lambda values: (args["yes"], "Condition met") if predicate(values[pos]) else (args["no"], "Condition not met")

    if operation in {"Trim text", "Convert to decimal"} and set(args) == {"column"}:
        pos = index(args["column"])
        if operation == "Trim text":
            return lambda values: (values[pos].strip(), "Included" if values[pos].strip() else "Missing")

        def convert(values):
            amount, status = numeric_input(values[pos])
            return (format(amount, "f") if amount is not None else ""), status

        return convert

    raise ValueError("Invalid arguments for the selected transformation.")


def preview_transform(reader, spec, *, evidence=None):
    apply = compile_transform(reader.info.columns, spec)
    if spec["operation"] not in ("Captured aligned values", *SCALAR_OPERATIONS):
        apply = _ignore_source_id(apply)
    counts, preview = Counter(), []
    for record in reader.iter_records():
        value, status = apply(record.values, record.source_id)
        counts[status] += 1
        row = {"Source Row ID": record.source_id, "Result": value, "Input status": status}
        if len(preview) < 25:
            preview.append(row)
        if evidence is not None:
            evidence(row)
    return dict(counts), preview


def revision_transforms(db, revision, fork):
    from metricverity.disk_versions import REVISION_LINEAGE

    return db.execute(REVISION_LINEAGE + """
        SELECT revision, definition FROM version_transforms JOIN lineage ON revision=id ORDER BY revision
    """, (revision, fork))


def bound_transforms(db, base_columns, revision, fork):
    columns, operations = tuple(base_columns), []
    for _, definition in revision_transforms(db, revision, fork):
        spec = json.loads(definition)
        apply = compile_transform(columns, spec)
        if spec["operation"] not in ("Captured aligned values", *SCALAR_OPERATIONS):
            apply = _ignore_source_id(apply)
        operations.append(apply)
        columns += (spec["name"],)
    return columns, operations


def _ignore_source_id(apply):
    return lambda values, source_id: apply(values)


def project_revision(db, operations):
    """Install one row-local projection for the selected immutable recipe lineage."""
    if not operations:
        db.execute("CREATE TEMP VIEW records AS SELECT * FROM revision_base")
        return

    def project(payload, source_id):
        values = json.loads(payload)
        for operation in operations:
            value, _ = operation(values, source_id)
            values.append(value)
        return json.dumps(values, ensure_ascii=False, separators=(",", ":"))

    db.create_function("project_revision", 2, project, deterministic=True)
    db.execute("CREATE TEMP VIEW records AS SELECT source_id, project_revision(payload, source_id) AS payload, "
               "first_id, excluded FROM revision_base")
