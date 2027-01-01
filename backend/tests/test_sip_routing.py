import pytest

from app.sip_routing import SipRouteRecord, SipRoutingRequest, SipRoutingUseCase


class Repo:
    def __init__(self, rows):
        self.rows = rows

    def resolve(self, identifier):
        return self.rows.get(identifier)

    def owned_cli(self, owner_id, identifier):
        row = self.rows.get(identifier)
        return row if row and row.owner_id == owner_id else None


def test_inbound_resolves_only_active_target():
    record = SipRouteRecord("vip", "+48123456789", "sip:agent@example", "tenant", verified=True)
    result = SipRoutingUseCase(Repo({"vip": record})).execute(SipRoutingRequest("+48600100200", "vip", "c1"))
    assert result.status == "ROUTED"
    assert result.destination_uri == "sip:agent@example"


def test_outbound_dno_cli_is_rejected():
    source = SipRouteRecord("source", "+48123456789", "sip:agent@example", "tenant", verified=True)
    dno = SipRouteRecord("dno", "+48987654321", "sip:dno@example", "tenant", verified=True, dno_protected=True)
    result = SipRoutingUseCase(Repo({"+48123456789": source, "+48987654321": dno})).execute(
        SipRoutingRequest("+48123456789", "+48500100200", "c2", "OUTBOUND", "+48987654321")
    )
    assert result.status == "REJECTED_CLI_FORBIDDEN"


def test_unverified_source_is_rejected_and_invalid_call_id_fails():
    source = SipRouteRecord("source", "+48123456789", "sip:agent@example", "tenant")
    use_case = SipRoutingUseCase(Repo({"+48123456789": source}))
    assert use_case.execute(SipRoutingRequest("+48123456789", "+48500100200", "c3", "OUTBOUND")).error_code == 403
    with pytest.raises(ValueError):
        use_case.execute(SipRoutingRequest("+48123456789", "+48500100200", "bad\r\n", "OUTBOUND"))
