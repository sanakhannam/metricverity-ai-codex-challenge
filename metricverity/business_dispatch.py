"""Dispatch validated Business Insights objectives to existing revision adapters."""


def dispatch(plan, *, streaming, legacy=None):
    handlers = {"business": streaming}
    if legacy is not None:
        handlers["legacy"] = legacy
    if not plan.executable:
        raise ValueError(plan.explanation())
    unavailable = [item.identifier for item in plan.objectives if item.handler not in handlers]
    if unavailable:
        identifiers = ", ".join(map(str, unavailable))
        raise ValueError(f"No compatible calculation handler for objective(s) {identifiers} on this route.")
    return tuple(handlers[item.handler](item) for item in plan.objectives)
