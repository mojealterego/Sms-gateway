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
    """Aggregate one provider receipt per logical message across all SMS segments."""
    values = tuple(states)
    if not values:
        raise ValueError("At least one DLR part state is required")

    if all(value == "DELIVRD" for value in values):
        return "DELIVRD"

    # An outstanding or unknown segment means the logical message is not
    # terminal yet. A delivered segment plus a still-enroute segment is not
    # reported as PARTIAL until the remaining segment reaches a final state.
    if any(value == "UNKNOWN" for value in values):
        return "UNKNOWN"
    if any(value not in FINAL_DLR_STATES for value in values):
        return "ENROUTE"

    if any(value == "DELIVRD" for value in values):
        return "PARTIAL"
    if any(value == "REJECTD" for value in values):
        return "FAILED"
    if any(value == "UNDELIV" for value in values):
        return "UNDELIV"
    return "EXPIRED"
