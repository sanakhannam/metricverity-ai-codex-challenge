"""Conservative lineage proof for identifier projections and simple joins."""

import re


_IDENTIFIER = r'(?:"(?:[^"]|"")+"|[A-Za-z_][A-Za-z_0-9]*)'
_FIELD = rf'(?:{_IDENTIFIER}\s*\.\s*)?{_IDENTIFIER}'
_LITERAL = r"(?:\?|NULL|[+-]?[0-9]+(?:\.[0-9]+)?|'(?:[^']|'')*')"
# Allow only existing row-local scalar functions with direct fields and literal arguments.
_SCALAR = rf'(?:TRIM|LTRIM|RTRIM|UPPER|LOWER|LENGTH|SUBSTR|SUBSTRING|REPLACE|ABS|ROUND|CEIL|CEILING|FLOOR|MOD|POWER|SQRT)\s*\(\s*{_FIELD}(?:\s*,\s*{_LITERAL})*\s*\)'
_PROJECTION = rf'(?:{_SCALAR}|{_FIELD})(?:\s+AS\s+{_IDENTIFIER})?'
_COMPARISON = rf'{_FIELD}\s*(?:(?:<=|>=|<>|!=|=|<|>)\s*(?:{_LITERAL}|{_FIELD})|IS\s+(?:NOT\s+)?NULL)'
_ALIAS = rf'(?:\s+AS\s+(?P<{{name}}>{_IDENTIFIER}))?'
_SOURCE = 'dataset' + _ALIAS.replace('{name}', 'source')
_REFERENCE = r'(?P<table>reference(?:_[2-8])?)' + _ALIAS.replace('{name}', 'reference')
_QUERY = re.compile(
    rf'SELECT\s+(?P<projection>{_PROJECTION}(?:\s*,\s*{_PROJECTION})*)\s+FROM\s+{_SOURCE}'
    rf'(?:\s+(?:INNER\s+|LEFT\s+(?:OUTER\s+)?)?JOIN\s+{_REFERENCE}\s+ON\s+{_FIELD}\s*=\s*{_FIELD})?'
    rf'(?:\s+WHERE\s+{_COMPARISON}(?:\s+AND\s+{_COMPARISON})*)?'
    rf'(?:\s+ORDER\s+BY\s+{_FIELD}(?:\s+(?:ASC|DESC))?'
    rf'(?:\s*,\s*{_FIELD}(?:\s+(?:ASC|DESC))?)*)?'
    rf'(?:\s+LIMIT\s+(?:[0-9]+|\?)(?:\s+OFFSET\s+(?:[0-9]+|\?))?)?\s*;?',
    re.IGNORECASE,
)


def lineage_projection(query, schemas):
    """Append private source-ID projections only when row cardinality is unchanged."""
    match = _QUERY.fullmatch(query)
    if not match:
        return query, {}, ()
    table = match["table"]
    tables = ("dataset", table.lower()) if table else ("dataset",)
    if any(name not in schemas for name in tables):
        return query, {}, ()
    # Avoid accepting a previously unresolved identifier after adding a private column.
    hidden = "__metricverity_parent_id"
    occupied = query.casefold() + " " + " ".join(
        col.casefold() for name in tables for col in schemas[name]
    )
    while hidden in occupied:
        hidden += "_"
    qualifiers = (match["source"] or "dataset", match["reference"] or table)
    projection = "".join(f', {qualifier}."{hidden}"' for qualifier in qualifiers[:len(tables)])
    end = match.end("projection")
    return query[:end] + projection + query[end:], dict.fromkeys(tables, hidden), tables
