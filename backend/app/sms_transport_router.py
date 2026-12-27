"""Deterministic SMS transport selection for SMPP and Android SIM devices."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .android_gateway import AndroidGatewayError, AndroidGatewayProvider
from .db import SessionLocal
from .gateway_device_registry import gateway_device_registry
from .sim_number_pool import sim_number_pool


@dataclass(frozen=True)
class AndroidSubmission:
    provider_message_id: str
    transport: str
    device_id: str
    sim_number: int
    gateway_sim_id: str


class SmsTransportRouter:
    """Routes an already-claimed outbox message without blind failover or retries."""

    async def submit_android_sms(self, job: dict[str, Any], *, message_id: str) -> AndroidSubmission:
        gateway_sim_id = job.get("gateway_sim_id")
        if not gateway_sim_id:
            raise AndroidGatewayError(
                "Android transport has no SIM mapping",
                error_code="ANDROID_SIM_MAPPING_MISSING",
                uncertain=False,
            )

        async with SessionLocal() as db:
            sim = await gateway_device_registry.resolve_sim(
                db,
                device_id=str(job["gateway_device_id"]),
                sim_number=int(job["sim_number"]),
            )
            if sim is None:
                raise AndroidGatewayError(
                    "Android SIM was not found",
                    error_code="ANDROID_SIM_NOT_FOUND",
                    uncertain=False,
                )
            if str(sim["gateway_sim_id"]) != str(gateway_sim_id):
                raise AndroidGatewayError(
                    "Android SIM mapping changed after SMS was queued",
                    error_code="ANDROID_SIM_MAPPING_CHANGED",
                    uncertain=False,
                )
            if (
                str(sim["tenant_id"]) != str(job["tenant_id"])
                or str(sim["number_id"]) != str(job["number_id"])
                or sim["number_status"] != "ACTIVE"
                or sim["verified_at"] is None
                or sim["sim_status"] != "ACTIVE"
                or sim["device_status"] != "ONLINE"
                or not (sim["capabilities"] or {}).get("sms_mt", False)
                or sim["e164_number"] != job["source_e164"]
                or (
                    sim["phone_number"] is not None
                    and sim["phone_number"] != job["source_e164"]
                )
            ):
                raise AndroidGatewayError(
                    "Android SIM or verified number is no longer eligible",
                    error_code="ANDROID_SIM_NOT_ELIGIBLE",
                    uncertain=False,
                )

            device_credentials = await gateway_device_registry.get_credentials(
                db,
                tenant_id=str(job["tenant_id"]),
                device_id=str(job["gateway_device_id"]),
            )
            await db.rollback()
            async with db.begin():
                reservation = await sim_number_pool.reserve_capacity(
                    db,
                    tenant_id=str(job["tenant_id"]),
                    gateway_sim_id=str(gateway_sim_id),
                    number_id=str(job["number_id"]),
                    source_e164=str(job["source_e164"]),
                    parts_count=int(job["parts_count"]),
                )

        provider = AndroidGatewayProvider(device_credentials)
        try:
            provider_message_id = await provider.send_sms(
                message_id=message_id,
                recipient_e164=str(job["remote_e164"]),
                body=str(job["body"]),
                sim_number=int(reservation["sim_number"]),
            )
        except AndroidGatewayError as exc:
            # Only a definitive 4xx rejection is known not to have been queued.
            # Timeout, connection loss, malformed 2xx and 5xx keep the quota
            # reserved because the handset may already have accepted the SMS.
            if not exc.uncertain:
                async with SessionLocal() as db:
                    async with db.begin():
                        await sim_number_pool.release_capacity(
                            db,
                            tenant_id=str(job["tenant_id"]),
                            gateway_sim_id=str(gateway_sim_id),
                            parts_count=int(job["parts_count"]),
                        )
            raise
        return AndroidSubmission(
            provider_message_id=provider_message_id,
            transport="ANDROID",
            device_id=str(job["gateway_device_id"]),
            sim_number=int(reservation["sim_number"]),
            gateway_sim_id=str(gateway_sim_id),
        )


sms_transport_router = SmsTransportRouter()
