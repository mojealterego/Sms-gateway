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
