"""Portable visual coordinates for the relationship diagram."""

RELATIONSHIP_LAYOUT = "relationship-layout"
MAX_COORDINATE = 100_000


def validate_layout(layout, reference_digests):
    allowed = {"primary", *reference_digests}
    if (not isinstance(layout, dict) or not layout.keys() <= allowed
            or any(not isinstance(point, list) or len(point) != 2
                   or any(type(value) is not int or not 0 <= value <= MAX_COORDINATE for value in point)
                   for point in layout.values())):
        raise ValueError("Invalid relationship diagram layout.")
    return layout


def capture_layout(state, reference_digests):
    layout = state.get(RELATIONSHIP_LAYOUT, {})
    return {key: list(layout[key]) for key in ("primary", *reference_digests) if key in layout}
