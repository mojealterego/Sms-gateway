"""Operator interconnect equivalent with idempotency and signed receipts."""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class InterconnectError(RuntimeError):
    pass


class CircuitState(StrEnum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


@dataclass(frozen=True)
class OperatorEndpoint:
    operator_id: str
    protocol: str
    host: str
    port: int
    tls_required: bool = True


@dataclass(frozen=True)
class InterconnectRequest:
    idempotency_key: str
    caller_e164: str
    callee_e164: str
    verified_cli: bool
    dno: bool = False
    payload: bytes = b""


@dataclass(frozen=True)
class InterconnectReceipt:
    request_id: str
    operator_id: str
    status: str
    side_effect: bool
    occurred_at: int
    signature: str


class OperatorTransport(Protocol):
    async def submit(self, endpoint: OperatorEndpoint, request: InterconnectRequest) -> tuple[str, bool]: ...


class SimulatedOperatorTransport:
    async def submit(self, endpoint: OperatorEndpoint, request: InterconnectRequest) -> tuple[str, bool]:
        if endpoint.protocol not in {"SIP", "SMPP", "HTTP"} or not endpoint.tls_required:
            return "REJECTED_ENDPOINT_POLICY", False
        return "ACCEPTED_SIMULATION", True


class OmegaInterconnect:
    def __init__(self, *, signing_key: bytes, transport: OperatorTransport | None = None, failure_threshold: int = 3) -> None:
        if len(signing_key) < 32:
            raise ValueError("interconnect signing key must contain at least 32 bytes")
        self.signing_key = signing_key
        self.transport = transport or SimulatedOperatorTransport()
        self.failure_threshold = max(1, failure_threshold)
        self.endpoints: dict[str, OperatorEndpoint] = {}
        self.failures: dict[str, int] = {}
        self.circuits: dict[str, CircuitState] = {}
        self.receipts: dict[str, InterconnectReceipt] = {}

    def register(self, endpoint: OperatorEndpoint) -> None:
        if not endpoint.operator_id or endpoint.port not in range(1, 65536):
            raise ValueError("invalid operator endpoint")
        if endpoint.protocol not in {"SIP", "SMPP", "HTTP"}:
            raise ValueError("unsupported operator interconnect protocol")
        if not endpoint.tls_required:
            raise ValueError("operator interconnect must require TLS")
        self.endpoints[endpoint.operator_id] = endpoint
        self.circuits.setdefault(endpoint.operator_id, CircuitState.CLOSED)

    async def submit(self, operator_id: str, request: InterconnectRequest) -> InterconnectReceipt:
        if request.idempotency_key in self.receipts:
            return self.receipts[request.idempotency_key]
        endpoint = self.endpoints.get(operator_id)
        if endpoint is None:
            raise InterconnectError("operator endpoint is not registered")
        if not request.verified_cli or request.dno:
            return self._receipt(request.idempotency_key, operator_id, "REJECTED_IDENTITY_POLICY", False)
        if self.circuits.get(operator_id) is CircuitState.OPEN:
            return self._receipt(request.idempotency_key, operator_id, "CIRCUIT_OPEN", False)
        try:
            status, side_effect = await self.transport.submit(endpoint, request)
        except Exception as exc:
            self.failures[operator_id] = self.failures.get(operator_id, 0) + 1
            if self.failures[operator_id] >= self.failure_threshold:
                self.circuits[operator_id] = CircuitState.OPEN
            raise InterconnectError("operator transport failed") from exc
        self.failures[operator_id] = 0
        self.circuits[operator_id] = CircuitState.CLOSED
        return self._receipt(request.idempotency_key, operator_id, status, side_effect)

    def _receipt(self, request_id: str, operator_id: str, status: str, side_effect: bool) -> InterconnectReceipt:
        occurred_at = int(time.time())
        body = f"{request_id}|{operator_id}|{status}|{int(side_effect)}|{occurred_at}".encode()
        signature = hmac.new(self.signing_key, body, hashlib.sha256).hexdigest()
        receipt = InterconnectReceipt(request_id, operator_id, status, side_effect, occurred_at, signature)
        self.receipts[request_id] = receipt
        return receipt

    def verify_receipt(self, receipt: InterconnectReceipt) -> bool:
        body = f"{receipt.request_id}|{receipt.operator_id}|{receipt.status}|{int(receipt.side_effect)}|{receipt.occurred_at}".encode()
        expected = hmac.new(self.signing_key, body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, receipt.signature)
