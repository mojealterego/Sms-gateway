"""SMS normalization, GSM 03.38/UCS-2 accounting and provider status helpers."""
import re
import unicodedata

from fastapi import HTTPException


# GSM 03.38 default alphabet. Characters in this table cost one septet.
GSM7_BASIC = frozenset(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
# Extension-table characters are encoded as ESC + character (two septets).
GSM7_EXT = frozenset("\f^{}\\[~]|€")

PL_DIACRITICS_MAP = str.maketrans({
    "ą": "a", "ć": "c", "ę": "e", "ł": "l", "ń": "n", "ó": "o",
    "ś": "s", "ź": "z", "ż": "z",
    "Ą": "A", "Ć": "C", "Ę": "E", "Ł": "L", "Ń": "N", "Ó": "O",
    "Ś": "S", "Ź": "Z", "Ż": "Z",
})

FORBIDDEN_SHORTENERS_RE = re.compile(
    r"(?i)(?<![\w.-])(?:https?://)?(?:"
    r"bit\.ly|tinyurl\.com|tiny\.url|t\.co|goo\.gl|ow\.ly|"
    r"cutt\.ly|rb\.gy|is\.gd|buff\.ly|rebrand\.ly"
    r")/[^\s<>()]+"
)

STOP_KEYWORDS = frozenset({
    "STOP", "WYPISZ", "ANULUJ", "REZYGNUJE", "REZYGNUJĘ", "UNSUBSCRIBE",
})


def normalize_e164_pl(raw_number: str) -> str:
    """Normalize Polish national, 48-prefixed or international numbers to E.164."""
    if not isinstance(raw_number, str):
        raise HTTPException(status_code=422, detail="Numer telefonu musi być tekstem.")
    cleaned = re.sub(r"[\s\-().]", "", raw_number.strip())
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    elif re.fullmatch(r"\d{9}", cleaned):
        cleaned = "+48" + cleaned
    elif re.fullmatch(r"48\d{9}", cleaned):
        cleaned = "+" + cleaned
    if not re.fullmatch(r"\+[1-9]\d{7,14}", cleaned):
        raise HTTPException(
            status_code=422,
            detail=f"Niepoprawny format numeru E.164: {raw_number}",
        )
    if cleaned.startswith("+49000"):
        raise HTTPException(status_code=422, detail="Niepoprawny zakres numeracji.")
    if cleaned.startswith(("+4870", "+4880")):
        raise HTTPException(status_code=403, detail="Numer należy do zablokowanego zakresu.")
    return cleaned


def strip_polish_diacritics(value: str) -> str:
    """Remove Polish diacritics without altering unrelated Unicode characters."""
    return value.translate(PL_DIACRITICS_MAP)


def normalize_diacritics(value: str) -> str:
    """Backward-compatible transliteration used by the existing SMS API."""
    replacements = {"ł": "l", "Ł": "L", "đ": "d", "Đ": "D"}
    value = "".join(replacements.get(char, char) for char in value)
    return "".join(
        char for char in unicodedata.normalize("NFKD", value)
        if not unicodedata.combining(char)
    )


def validate_polish_sms_content(body: str) -> None:
    """Reject URL shorteners commonly blocked or abused in SMS campaigns."""
    if not isinstance(body, str):
        raise HTTPException(status_code=422, detail="Treść SMS musi być tekstem.")
    if FORBIDDEN_SHORTENERS_RE.search(body):
        raise HTTPException(
            status_code=422,
            detail=(
                "Publiczne skracacze URL (np. bit.ly, tinyurl) są zakazane "
                "przez politykę bramki SMS. Użyj pełnego adresu URL."
            ),
        )


def gsm7_septets(value: str) -> int | None:
    """Return GSM-7 septet count, or None when UCS-2/UTF-16 is required."""
    total = 0
    for char in value:
        if char in GSM7_BASIC:
            total += 1
        elif char in GSM7_EXT:
            total += 2
        else:
            return None
    return total


def analyze_sms_encoding(body: str) -> tuple[str, int, int]:
    """Return encoding, concatenated part count and SMPP data_coding."""
    if not isinstance(body, str):
        raise TypeError("SMS body must be a string")
    septets = gsm7_septets(body)
    if septets is not None:
        has_extension = any(char in GSM7_EXT for char in body)
        parts = 1 if septets <= (153 if has_extension else 160) else (septets + 152) // 153
        return "GSM7", parts, 0
    # UTF-16 code units correctly count non-BMP characters as surrogate pairs.
    utf16_units = len(body.encode("utf-16-be")) // 2
    parts = 1 if utf16_units <= 70 else (utf16_units + 66) // 67
    return "UCS2", parts, 8


def calculate_segments(value: str, strip_diacritics: bool = False) -> dict:
    """Preserve the backend's established response shape for SMS segmentation."""
    content = normalize_diacritics(value) if strip_diacritics else value
    encoding, parts_count, data_coding = analyze_sms_encoding(content)
    units = gsm7_septets(content) if encoding == "GSM7" else len(content.encode("utf-16-be")) // 2
    return {
        "text": content,
        "encoding": encoding,
        "units": units,
        "parts_count": parts_count,
        "single_limit": 160 if encoding == "GSM7" else 70,
        "concat_limit": 153 if encoding == "GSM7" else 67,
        "data_coding": data_coding,
    }


def normalize_smsc_id(value: str) -> str:
    """Normalize provider identifiers consistently for DLR correlation."""
    normalized = value.strip().lower()
    if not normalized or len(normalized) > 128:
        raise ValueError("Invalid SMSC message identifier")
    return normalized


def normalize_smsc_msg_id(raw_id: str | None) -> str | None:
    """Compatibility helper for numeric identifiers returned by older adapters."""
    if not raw_id:
        return None
    value = raw_id.strip().upper()
    if value.isdigit():
        return str(int(value))
    return value


def is_opt_out_message(content: str) -> bool:
    """Recognize STOP commands at the beginning of an inbound message."""
    if not isinstance(content, str):
        return False
    first_token = content.strip().split(maxsplit=1)[0].upper() if content.strip() else ""
    return first_token in STOP_KEYWORDS


def map_jasmin_dlr_status(raw_status: str) -> str:
    """Map Jasmin/SMPP delivery states to the gateway's canonical DLR states."""
    status = raw_status.strip().upper()
    if status in {"DELIVRD", "DELIVERED"}:
        return "DELIVRD"
    if status in {"ESME_ROK", "ACCEPTD", "ACCEPTED", "ENROUTE"}:
        return "ENROUTE"
    if status == "EXPIRED":
        return "EXPIRED"
    if status == "DELETED":
        return "UNDELIV"
    if (
        status in {"UNDELIV", "UNDELIVERABLE", "REJECTD", "REJECTED"}
        or status.startswith("ESME_R")
    ):
        return "UNDELIV"
    return "UNKNOWN"
