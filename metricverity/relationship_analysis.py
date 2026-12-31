"""Full-column relationship checks without joining or expanding source rows."""

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from metricverity.schema import NUMERIC, value_kind


@dataclass(frozen=True)
class KeyProfile:
    rows: int
    blanks: int
    distinct: int
    matched_rows: int
    families: frozenset[str]

    @property
    def unique(self):
        return self.rows - self.blanks == self.distinct


@dataclass(frozen=True)
class RelationshipEvidence:
    source: KeyProfile
    reference: KeyProfile
    matching_keys: int

    @property
    def compatible(self):
        return bool(self.source.families) and self.source.families == self.reference.families

    @property
    def cardinality(self):
        if not self.compatible or not self.matching_keys:
            return "No Relationship"
        return f"{'1' if self.source.unique else '*'}:{'1' if self.reference.unique else '*'}"

    @property
    def preserves_source_grain(self):
        return self.cardinality in {"1:1", "*:1"}


def key_family(value):
    kind = value_kind(value)
    if kind in NUMERIC and kind != "Integer":
        return "Number"
    return kind


def write_keys(connection, table, values):
    rows = blanks = 0
    families = set()

    def bound_values():
        nonlocal rows, blanks
        for value in values:
            rows += 1
            if value is None or not value.strip():
                blanks += 1
                continue
            families.add(key_family(value))
            yield (value,)

    connection.executemany(
        f"INSERT INTO {table} VALUES (?, 1) ON CONFLICT(value) DO UPDATE SET frequency=frequency+1",
        bound_values(),
    )
    if "Zero-padded digits" in families:
        families.difference_update({"Integer", "Zero-padded digits"})
        families.add("Text")
    elif "Integer" in families:
        families.remove("Integer")
        families.add("Number")
    return rows, blanks, frozenset(families)


def validate_relationship(source_values, reference_values):
    """Count literal key overlap, blanks and duplicates using two disk-backed key indexes."""
    with TemporaryDirectory(prefix="metricverity-relationship-") as directory:
        with closing(sqlite3.connect(Path(directory) / "keys.sqlite3")) as connection:
            connection.executescript("""
                CREATE TABLE source_keys(value TEXT PRIMARY KEY, frequency INTEGER NOT NULL) WITHOUT ROWID;
                CREATE TABLE reference_keys(value TEXT PRIMARY KEY, frequency INTEGER NOT NULL) WITHOUT ROWID;
            """)
            source = write_keys(connection, "source_keys", source_values)
            reference = write_keys(connection, "reference_keys", reference_values)
            source_distinct, = connection.execute("SELECT COUNT(*) FROM source_keys").fetchone()
            reference_distinct, = connection.execute("SELECT COUNT(*) FROM reference_keys").fetchone()
            keys, source_matched, reference_matched = connection.execute("""
                SELECT COUNT(*), COALESCE(SUM(s.frequency), 0), COALESCE(SUM(r.frequency), 0)
                FROM source_keys s JOIN reference_keys r USING(value)
            """).fetchone()
    return RelationshipEvidence(
        KeyProfile(source[0], source[1], source_distinct, source_matched, source[2]),
        KeyProfile(reference[0], reference[1], reference_distinct, reference_matched, reference[2]),
        keys,
    )


def matching_columns(source_columns, reference_columns):
    """Suggest unambiguous name pairs for subsequent full-column validation."""
    from metricverity.schema import label_key

    source, reference = {}, {}
    for names, index in ((source_columns, source), (reference_columns, reference)):
        for column in names:
            index.setdefault(label_key(column), []).append(column)
    return tuple((fields[0], reference[key][0]) for key, fields in source.items()
                 if key and len(fields) == 1 and len(reference.get(key, ())) == 1)


KEY_DESCRIPTORS = frozenset({"id", "identifier", "code", "key", "ref", "reference", "number", "no"})


def suggest_columns(source_columns, reference_columns):
    """Use exact names and one-to-one key-name stems to bound full-data scans."""
    from metricverity.schema import label_key

    exact = matching_columns(source_columns, reference_columns)
    source_used, reference_used = map(set, zip(*exact)) if exact else (set(), set())

    def stems(columns):
        index = {}
        for column in columns:
            tokens = label_key(column).split()
            if len(tokens) > 1 and tokens[-1] in KEY_DESCRIPTORS:
                index.setdefault(tuple(tokens[:-1]), []).append(column)
        return index

    left, right = stems(source_columns), stems(reference_columns)
    compatible_names = tuple(
        (fields[0], right[stem][0], "Unambiguous key-name stem")
        for stem, fields in left.items()
        if len(fields) == 1 and len(right.get(stem, ())) == 1
        and fields[0] not in source_used and right[stem][0] not in reference_used
    )
    return (*((first, second, "Matching normalized names") for first, second in exact), *compatible_names[:12])


def key_named(field):
    from metricverity.schema import label_key

    return bool(set(label_key(field).split()) & KEY_DESCRIPTORS)


def high_confidence_relationship(candidates):
    """Activate only a sole validated key-shaped candidate with strong coverage."""
    plausible = [(left, right, evidence) for left, right, _, evidence in candidates
                 if key_named(left) and key_named(right) and evidence.cardinality != "No Relationship"]
    if len(plausible) != 1:
        return None
    left, right, evidence = plausible[0]
    if (evidence.preserves_source_grain or evidence.cardinality == "1:*") and (
        evidence.matching_keys >= 2 and not evidence.source.blanks and not evidence.reference.blanks
        and evidence.matching_keys == min(evidence.source.distinct, evidence.reference.distinct)
    ):
        return left, right, evidence.cardinality
    return None


CARDINALITY_LABELS = {
    "1:1": "1:1 (One-to-One)",
    "1:*": "1:* (One-to-Many)",
    "*:1": "*:1 (Many-to-One)",
    "*:*": "*:* (Many-to-Many)",
}


def cardinality_label(value):
    return CARDINALITY_LABELS.get(value, value)


def relationship_links(value):
    """Read both legacy single bindings and the current sequence of bindings."""
    if not value:
        return ()
    if isinstance(value[0], str):
        return (value,)
    return tuple(value)
