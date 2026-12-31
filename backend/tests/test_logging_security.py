import logging

from app.logging_security import QuerySecretRedactionFilter, redact_query_secrets


def test_redact_query_secrets_preserves_other_parameters():
    value = "/internal/jasmin/native-mo?token=top-secret&source=connector"
    assert redact_query_secrets(value) == (
        "/internal/jasmin/native-mo?token=[REDACTED]&source=connector"
    )


def test_redact_query_secrets_handles_multiple_tokens_and_case():
    value = "/callback?foo=1&TOKEN=first&token=second"
    assert redact_query_secrets(value) == (
        "/callback?foo=1&TOKEN=[REDACTED]&token=[REDACTED]"
    )


def test_access_log_filter_redacts_token_in_tuple_arguments():
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        10,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1", "POST", "/callback?token=secret&x=1", "1.1", 200),
        None,
    )
    assert QuerySecretRedactionFilter().filter(record) is True
    assert "secret" not in record.getMessage()
    assert "token=[REDACTED]" in record.getMessage()


def test_access_log_filter_redacts_token_in_message_and_mapping_args():
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        10,
        "callback=%(url)s",
        ({"url": "/callback?token=secret"},),
        None,
    )
    QuerySecretRedactionFilter().filter(record)
    assert "secret" not in record.getMessage()
