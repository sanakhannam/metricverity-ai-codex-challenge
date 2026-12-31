"""V3 display names and compatibility mappings for legacy navigation."""

NAVIGATION = (
    ("upload", "Upload & Connect Data", "upload_file"),
    ("Dataset profile", "Profile & Validate Data", "fact_check"),
    ("Cleaning and audit", "Clean & Transform Data", "cleaning_services"),
    ("modelling", "Data Integration & Modelling", "schema"),
    ("Overview", "Analytics, KPIs & Dashboards", "dashboard"),
    ("Business impact", "Business Insights & Root Cause", "insights"),
    ("Export & Reports", "Reports & Export", "summarize"),
    ("management", "Automation & Workspace Management", "workspaces"),
    ("settings", "Settings & Benchmark Lab", "settings"),
)
LABELS = {route: label for route, label, _ in NAVIGATION}
ALIASES = {label: route for route, label in LABELS.items()}
ALIASES.update(dict.fromkeys(("objectives", "Business Questions & Objectives", "Ask AI Analyst"), "Business impact"))
ALIASES.update(dict.fromkeys(("Formula Studio", "Analytics & Calculation Studio",
                              "Data Integration, Modelling & Exploration"), "modelling"))


def saved_route(page):
    """Use a supported v1 route when the current page has no v1 equivalent."""
    page = ALIASES.get(page, page)
    return {
        "upload": "Dataset profile", "objectives": "Business impact",
        "management": "Dataset profile", "settings": "Dataset profile",
    }.get(page, page)
