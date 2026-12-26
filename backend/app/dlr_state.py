"""Pure SMS delivery-receipt state transitions."""
from __future__ import annotations

from collections.abc import Iterable


FINAL_DLR_STATES = frozenset({"DELIVRD", "UNDELIV", "EXPIRED", "REJECTD"})


def resolve_dlr_transition(previous: str, incoming: str) -> str:
    """Do not regress a final part status because of a delayed interim receipt."""
    if previous in FINAL_DLR_STATES:
        if previous == "EXPIRED" and incoming in {"DELIVRD", "UNDELIV", "REJECTD"}:
            return incoming
        return previous
    return incoming


def aggregate_dlr_states(states: Iterable[str]) -> str:
    """Map all correlated part states to the logical SMS aggregate state."""
    values = tuple(states)
    if not values:
        raise ValueError("At least one DLR part state is required")
    if all(value == "DELIVRD" for value in values):
        return "DELIVRD"
    failures = {"UNDELIV", "REJECTD"}
    if any(value in failures for value in values):
        if len(values) == 1:
            return "FAILED" if values[0] == "REJECTD" else "UNDELIV"
        return "PARTIAL"
    if any(value == "EXPIRED" for value in values):
        if len(values) > 1 and any(value == "DELIVRD" for value in values):
            return "PARTIAL"
        return "EXPIRED"
    if any(value == "UNKNOWN" for value in values):
        return "UNKNOWN"
    return "ENROUTE"
