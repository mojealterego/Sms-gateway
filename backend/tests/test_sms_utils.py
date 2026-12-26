from app.sms_utils import calculate_segments, normalize_diacritics, normalize_smsc_id

def test_gsm7_single_segment_boundary():
    result=calculate_segments("A"*160)
    assert result["encoding"]=="GSM7"
    assert result["parts_count"]==1
    assert result["units"]==160

def test_gsm7_concatenated_segment_boundary():
    result=calculate_segments("A"*161)
    assert result["encoding"]=="GSM7"
    assert result["parts_count"]==2
    assert result["concat_limit"]==153

def test_gsm7_extension_characters_consume_two_septets():
    result=calculate_segments("^"*81)
    assert result["encoding"]=="GSM7"
    assert result["units"]==162
    assert result["parts_count"]==2

def test_polish_diacritics_switch_to_ucs2():
    result=calculate_segments("Zażółć gęślą jaźń")
    assert result["encoding"]=="UCS2"
    assert result["parts_count"]==1

def test_diacritic_normalization_is_explicit_opt_in():
    original="Zażółć gęślą jaźń"
    assert calculate_segments(original)["encoding"]=="UCS2"
    normalized=calculate_segments(original,strip_diacritics=True)
    assert normalized["encoding"]=="GSM7"
    assert normalized["text"]=="Zazolc gesla jazn"

def test_utf16_surrogate_pair_counting():
    result=calculate_segments("😀"*36)
    assert result["encoding"]=="UCS2"
    assert result["units"]==72
    assert result["parts_count"]==2

def test_normalize_smsc_id_is_case_and_space_stable():
    assert normalize_smsc_id("  AbC-123  ")=="abc-123"

def test_normalize_smsc_id_rejects_empty_and_oversize():
    import pytest
    with pytest.raises(ValueError):
        normalize_smsc_id(" ")
    with pytest.raises(ValueError):
        normalize_smsc_id("x"*129)

def test_polish_diacritic_transliteration():
    assert normalize_diacritics("Łódź")=="Lodz"


import pytest
from fastapi import HTTPException

from app.sms_utils import (
    analyze_sms_encoding,
    is_opt_out_message,
    map_jasmin_dlr_status,
    normalize_e164_pl,
    strip_polish_diacritics,
    validate_polish_sms_content,
)


@pytest.mark.parametrize(
    ("body", "encoding", "parts", "coding"),
    [
        ("A" * 160, "GSM7", 1, 0),
        ("A" * 161, "GSM7", 2, 0),
        ("^" * 80, "GSM7", 2, 0),
        ("ÆæßÉ" * 40, "GSM7", 1, 0),
        ("😀" * 35, "UCS2", 1, 8),
        ("😀" * 36, "UCS2", 2, 8),
    ],
)
def test_encoding_analysis_boundaries(body, encoding, parts, coding):
    assert analyze_sms_encoding(body) == (encoding, parts, coding)


def test_extension_table_form_feed_is_two_septets():
    assert analyze_sms_encoding("\\f") == ("GSM7", 1, 0)
    assert calculate_segments("\\f")["units"] == 2


def test_polish_diacritics_map_is_explicit_and_preserves_other_scripts():
    assert strip_polish_diacritics("Zażółć gęślą jaźń ŁÓDŹ") == "Zazolc gesla jazn LODZ"
    assert strip_polish_diacritics("東京 😀") == "東京 😀"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("500 100 200", "+48500100200"),
        ("48 500 100 200", "+48500100200"),
        ("0048 500 100 200", "+48500100200"),
        ("+44 20 7183 8750", "+442071838750"),
    ],
)
def test_phone_normalization(raw, expected):
    assert normalize_e164_pl(raw) == expected


@pytest.mark.parametrize("raw", ["", "123", "+48701234567", "+48801234567", "+49000100200"])
def test_phone_normalization_rejects_invalid_and_restricted(raw):
    with pytest.raises(HTTPException):
        normalize_e164_pl(raw)


@pytest.mark.parametrize(
    "url",
    [
        "bit.ly/offer",
        "https://bit.ly/offer",
        "http://tinyurl.com/a",
        "t.co/abc123",
        "https://rb.gy/a",
        "ow.ly/x",
    ],
)
def test_sms_rejects_public_url_shorteners(url):
    with pytest.raises(HTTPException) as error:
        validate_polish_sms_content("Sprawdź ofertę: " + url)
    assert error.value.status_code == 422


def test_sms_url_policy_allows_full_urls_and_non_url_mentions():
    validate_polish_sms_content("Sprawdź https://example.com/oferta")
    validate_polish_sms_content("Wiadomość o bit.ly bez ścieżki")


@pytest.mark.parametrize("message", ["STOP", "STOP ALL", " stop ", "WYPISZ", "Anuluj", "UNSUBSCRIBE"])
def test_opt_out_recognizes_supported_first_keyword(message):
    assert is_opt_out_message(message)


def test_opt_out_does_not_match_keyword_inside_sentence():
    assert not is_opt_out_message("Proszę wpisać STOP na stronie")
    assert not is_opt_out_message("")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("DELIVERED", "DELIVRD"),
        ("DELIVRD", "DELIVRD"),
        ("ESME_ROK", "ENROUTE"),
        ("ACCEPTD", "ENROUTE"),
        ("EXPIRED", "EXPIRED"),
        ("DELETED", "DELETED"),
        ("REJECTD", "UNDELIV"),
        ("ESME_RINVDSTADR", "UNDELIV"),
        ("SOMETHING_NEW", "UNKNOWN"),
    ],
)
def test_jasmin_dlr_status_mapping(raw, expected):
    assert map_jasmin_dlr_status(raw) == expected
