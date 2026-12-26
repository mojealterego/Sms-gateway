import re
from pathlib import Path
from xml.etree import ElementTree as ET


REPO_ROOT = Path(__file__).resolve().parents[2]
DIALPLAN_PATH = REPO_ROOT / "infra" / "freeswitch" / "dialplan_default.xml"


def _extensions():
    root = ET.parse(DIALPLAN_PATH).getroot()
    context = root.find("./context[@name='default']")
    assert context is not None
    return list(context.findall("extension"))


def test_dialplan_xml_is_well_formed_and_fail_closed():
    extensions = _extensions()
    assert [item.attrib["name"] for item in extensions] == [
        "reject-premium-and-restricted-polish-ranges",
        "reject-restricted-caller-id",
        "outbound-poland-verified-cli",
        "reject-unrouted-or-non-polish-destination",
    ]


def test_premium_and_restricted_prefixes_are_blocked_with_supported_normalizations():
    extension = _extensions()[0]
    expression = extension.find("condition").attrib["expression"]
    pattern = re.compile(expression)

    for number in (
        "+48701234567",
        "0048701234567",
        "48701234567",
        "701234567",
        "+48801234567",
    ):
        assert pattern.fullmatch(number), number

    assert not pattern.fullmatch("+48500100200")


def test_outbound_requires_verified_backend_marker_and_polish_cli():
    extension = _extensions()[2]
    conditions = {item.attrib["field"]: item.attrib["expression"] for item in extension.findall("condition")}

    assert re.fullmatch(conditions["destination_number"], "+48500100200")
    assert re.fullmatch(conditions["${gateway_verified_cli}"], "true")
    assert re.fullmatch(conditions["${origination_caller_id_number}"], "+48600100200")
    assert not re.fullmatch(conditions["destination_number"], "+442071838750")
    assert not re.fullmatch(conditions["${gateway_verified_cli}"], "false")
    restricted_cli = _extensions()[1].find("condition").attrib["expression"]
    assert re.fullmatch(restricted_cli, "+48701234567")
    assert re.fullmatch(restricted_cli, "+48801234567")
    assert not re.fullmatch(restricted_cli, "+48600100200")


def test_route_uses_configured_gateway_and_has_no_spoof_or_recording_shortcuts():
    root = ET.parse(DIALPLAN_PATH).getroot()
    xml_text = DIALPLAN_PATH.read_text(encoding="utf-8")

    assert "sofia/gateway/pl_carrier/" in xml_text
    assert all(
        "X-Verified-CLIP" not in (condition.attrib.get("field", "") + condition.attrib.get("expression", ""))
        for condition in root.findall(".//condition")
    )
    assert "+48730100101" not in xml_text
    assert "agent1001" not in xml_text
    assert "record_session" not in xml_text
    assert root.find(".//action[@application='bridge']") is not None
