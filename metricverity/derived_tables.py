"""Portable navigation history for derived tables with immutable source identities."""

import json


DERIVED_TABLES = "derived-table-history"
MAX_DERIVED_REVISIONS = 128


def valid_name(name):
    return (isinstance(name, str) and name == name.strip() and 1 <= len(name) <= 100
            and all(char.isprintable() and char not in "/\\" for char in name))


def validate_history(history, digests):
    if not isinstance(history, dict) or not history.keys() <= set(digests):
        raise ValueError("Derived table history refers to a missing reference.")
    for entry in history.values():
        if not isinstance(entry, dict) or set(entry) != {"revisions", "cursor", "parent"}:
            raise ValueError("Invalid derived table history.")
        revisions, cursor, parent = entry["revisions"], entry["cursor"], entry["parent"]
        if (not isinstance(revisions, list) or not 1 <= len(revisions) <= MAX_DERIVED_REVISIONS
                or not valid_name(revisions[0])
                or any(name is not None and not valid_name(name) for name in revisions)
                or type(cursor) is not int or not 0 <= cursor < len(revisions)
                or not isinstance(parent, dict) or len(json.dumps(parent, ensure_ascii=False)) > 20_000):
            raise ValueError("Invalid derived table revision history.")
    return history


def name_at(entry):
    return entry["revisions"][entry["cursor"]]


def change(entry, operation, name=None):
    revisions, cursor = entry["revisions"], entry["cursor"]
    if operation in {"undo", "redo"}:
        target = cursor + (-1 if operation == "undo" else 1)
        if not 0 <= target < len(revisions):
            raise ValueError("No derived table revision is available in that direction.")
        return {**entry, "cursor": target}
    if operation not in {"rename", "remove"} or (operation == "rename" and not valid_name(name)):
        raise ValueError("Enter a valid derived table name.")
    if name == revisions[cursor]:
        return entry
    if revisions[cursor] is None or cursor + 1 >= MAX_DERIVED_REVISIONS:
        raise ValueError("This derived table cannot accept another revision at its current position.")
    return {**entry, "revisions": [*revisions[:cursor + 1], name], "cursor": cursor + 1}


def active_references(references, history, source_of):
    return {key: value for key, value in references.items()
            if (entry := history.get(source_of(value).identity[2])) is None or name_at(entry) is not None}
