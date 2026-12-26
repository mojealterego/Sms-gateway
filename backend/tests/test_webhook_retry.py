import pytest

from app.workers import WEBHOOK_MAX_ATTEMPTS, webhook_retry_delay


@pytest.mark.parametrize(
    ("attempt", "expected"),
    [
        (1, 5),
        (2, 10),
        (3, 20),
        (4, 40),
        (5, 80),
        (10, 365 * 24 * 60 * 60),
    ],
)
def test_webhook_retry_delay_is_bounded(attempt, expected):
    assert webhook_retry_delay(attempt) == expected


def test_webhook_retry_delay_uses_one_year_park_for_permanent_policy_failure():
    assert webhook_retry_delay(1, permanent=True) == 365 * 24 * 60 * 60


def test_webhook_retry_delay_rejects_invalid_attempts():
    for value in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            webhook_retry_delay(value)


def test_webhook_max_attempts_matches_terminal_attempt():
    assert webhook_retry_delay(WEBHOOK_MAX_ATTEMPTS) == 365 * 24 * 60 * 60
