import pytest

from app.dlr_state import aggregate_dlr_states, resolve_dlr_transition


@pytest.mark.parametrize(
    ("previous", "incoming", "expected"),
    [
        ("ENROUTE", "DELIVRD", "DELIVRD"),
        ("ENROUTE", "UNDELIV", "UNDELIV"),
        ("ENROUTE", "EXPIRED", "EXPIRED"),
        ("ENROUTE", "REJECTD", "REJECTD"),
        ("ENROUTE", "ENROUTE", "ENROUTE"),
        ("DELIVRD", "ENROUTE", "DELIVRD"),
        ("DELIVRD", "UNDELIV", "DELIVRD"),
        ("UNDELIV", "DELIVRD", "UNDELIV"),
        ("EXPIRED", "ENROUTE", "EXPIRED"),
        ("EXPIRED", "DELIVRD", "DELIVRD"),
        ("EXPIRED", "UNDELIV", "UNDELIV"),
        ("REJECTD", "DELIVRD", "REJECTD"),
    ],
)
def test_final_dlr_state_is_never_regressed(previous, incoming, expected):
    assert resolve_dlr_transition(previous, incoming) == expected


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        (["DELIVRD"], "DELIVRD"),
        (["UNDELIV"], "UNDELIV"),
        (["REJECTD"], "FAILED"),
        (["EXPIRED"], "EXPIRED"),
        (["ENROUTE"], "ENROUTE"),
        (["UNKNOWN"], "UNKNOWN"),
        (["DELIVRD", "DELIVRD"], "DELIVRD"),
        (["DELIVRD", "ENROUTE"], "ENROUTE"),
        (["DELIVRD", "UNDELIV"], "PARTIAL"),
        (["DELIVRD", "EXPIRED"], "PARTIAL"),
        (["DELIVRD", "REJECTD"], "PARTIAL"),
        (["UNDELIV", "UNDELIV"], "UNDELIV"),
        (["REJECTD", "REJECTD"], "FAILED"),
        (["UNDELIV", "REJECTD"], "FAILED"),
        (["EXPIRED", "EXPIRED"], "EXPIRED"),
        (["DELIVRD", "ENROUTE"], "ENROUTE"),
        (["UNDELIV", "ENROUTE"], "ENROUTE"),
        (["ENROUTE", "UNKNOWN"], "UNKNOWN"),
    ],
)
def test_aggregate_dlr_states(states, expected):
    assert aggregate_dlr_states(states) == expected


def test_aggregate_dlr_states_rejects_empty_input():
    with pytest.raises(ValueError, match="At least one"):
        aggregate_dlr_states([])


from itertools import permutations


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        (("DELIVRD", "UNDELIV", "ENROUTE"), "ENROUTE"),
        (("DELIVRD", "UNDELIV", "EXPIRED"), "PARTIAL"),
        (("REJECTD", "UNDELIV", "EXPIRED"), "FAILED"),
        (("DELIVRD", "DELIVRD", "DELIVRD"), "DELIVRD"),
        (("UNKNOWN", "DELIVRD", "UNDELIV"), "UNKNOWN"),
    ],
)
def test_aggregate_dlr_states_is_order_independent(states, expected):
    results = {
        aggregate_dlr_states(ordering)
        for ordering in permutations(states)
    }

    assert results == {expected}
