import pytest

from app.android_webhook_payload import (
    DEFAULT_ANDROID_FAILURE_REASON,
    MAX_ANDROID_FAILURE_REASON_LENGTH,
    normalize_android_failure_reason,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("NETWORK_ERROR", "NETWORK_ERROR"),
        ("  NETWORK_ERROR  ", "NETWORK_ERROR"),
        ("", DEFAULT_ANDROID_FAILURE_REASON),
        ("   ", DEFAULT_ANDROID_FAILURE_REASON),
        (None, DEFAULT_ANDROID_FAILURE_REASON),
        (123, DEFAULT_ANDROID_FAILURE_REASON),
        ({"reason": "bad"}, DEFAULT_ANDROID_FAILURE_REASON),
        ("A\x00B", "AB"),
        ("\x00\x00", DEFAULT_ANDROID_FAILURE_REASON),
        ("X" * 100, "X" * MAX_ANDROID_FAILURE_REASON_LENGTH),
    ],
)
def test_normalize_android_failure_reason_is_safe_and_bounded(value, expected):
    actual = normalize_android_failure_reason(value)

    assert actual == expected
    assert "\x00" not in actual
    assert 1 <= len(actual) <= MAX_ANDROID_FAILURE_REASON_LENGTH
