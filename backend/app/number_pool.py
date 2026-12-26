"""Tenant-scoped sender selection, sticky routing and verified CLI ownership.

All database access uses SQLAlchemy AsyncSession. Daily usage is derived from
sms_messages, the canonical persisted send-attempt ledger; no shadow counter
columns or second asyncpg pool are required.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .schemas import PoolStrategy


_ELIGIBLE_SMS_SELECT = """
    SELECT n.id, n.e164_number, n.carrier_id, n.dlr_health_pct,
           n.daily_sms_cap, n.verified_at, n.capabilities, n.status
    FROM number_pool AS n
    WHERE n.tenant_id = CAST(:tenant AS uuid)
      AND n.status = 'ACTIVE'
      AND n.verified_at IS NOT NULL
      AND n.dlr_health_pct >= :minimum_health
      AND n.capabilities @> CAST('{"sms_mt": true}' AS jsonb)
      AND (:exclude_id IS NULL OR n.id <> CAST(:exclude_id AS uuid))
      AND (
          SELECT count(*)
          FROM sms_messages AS s
          WHERE s.number_id = n.id
            AND s.created_at >= date_trunc('day', now())
      ) < n.daily_sms_cap
"""


async def _lock_pool_shared(session: AsyncSession, tenant_id: str) -> None:
    """Allow concurrent sender resolution while excluding a pool-wide rotation."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:key, 0))"),
        {"key": f"sms-pool:{tenant_id}"},
    )


async def _lock_pool_exclusive(session: AsyncSession, tenant_id: str) -> None:
    """Pause sender resolution while a DID rotation changes pool routes."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"sms-pool:{tenant_id}"},
    )


async def _lock_recipient(
    session: AsyncSession,
    tenant_id: str,
    recipient_e164: str,
) -> None:
    """Serialize sender resolution for a tenant/recipient pair."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"{tenant_id}:{recipient_e164}"},
    )


async def _candidate(
    session: AsyncSession,
    tenant_id: str,
    *,
    exclude_id: UUID | str | None = None,
    pinned_id: UUID | str | None = None,
    minimum_health: float = 80.0,
) -> dict[str, Any] | None:
    if pinned_id is not None:
        statement = text(
            _ELIGIBLE_SMS_SELECT
            + """
              AND n.id = CAST(:pinned_id AS uuid)
              FOR UPDATE OF n
            """
        )
        params = {
            "tenant": str(tenant_id),
            "minimum_health": minimum_health,
            "exclude_id": str(exclude_id) if exclude_id is not None else None,
            "pinned_id": str(pinned_id),
        }
    else:
        statement = text(
            _ELIGIBLE_SMS_SELECT
            + """
              ORDER BY n.dlr_health_pct DESC,
                       (
                           SELECT count(*)
                           FROM sms_messages AS s
                           WHERE s.number_id = n.id
                             AND s.created_at >= date_trunc('day', now())
                       ) ASC,
                       n.last_assigned_at NULLS FIRST,
                       n.created_at ASC,
                       n.id ASC
              LIMIT 1
              FOR UPDATE OF n SKIP LOCKED
            """
        )
        params = {
            "tenant": str(tenant_id),
            "minimum_health": minimum_health,
            "exclude_id": str(exclude_id) if exclude_id is not None else None,
        }

    result = await session.execute(statement, params)
    row = result.mappings().first()
    return dict(row) if row else None


async def select_sender(
    session: AsyncSession,
    tenant: str,
    recipient: str,
    strategy: PoolStrategy | str,
    pinned_id: UUID | str | None = None,
    exclude_id: UUID | str | None = None,
    minimum_health: float = 80.0,
) -> dict[str, Any]:
    """Resolve a verified, active sender with daily capacity.

    Sticky mappings are reused only while their DID remains eligible.
    Pinned selection never silently falls back to another DID. The new
    selection and route update must be committed by the caller's transaction.
    """
    try:
        normalized_strategy = PoolStrategy(strategy)
    except ValueError as exc:
        raise ValueError("Unsupported sender selection strategy") from exc

    if not tenant or not recipient:
        raise ValueError("Tenant and recipient are required")
    if not 0 <= minimum_health <= 100:
        raise ValueError("minimum_health must be between 0 and 100")

    await _lock_pool_shared(session, tenant)
    await _lock_recipient(session, tenant, recipient)

    if normalized_strategy is PoolStrategy.sticky and exclude_id is None:
        sticky_result = await session.execute(
            text("""
                SELECT n.id, n.e164_number, n.carrier_id, n.dlr_health_pct,
                       n.daily_sms_cap, n.verified_at, n.capabilities, n.status
                FROM sticky_sender_routes AS r
                JOIN number_pool AS n
                  ON n.id = r.number_id
                 AND n.tenant_id = r.tenant_id
                WHERE r.tenant_id = CAST(:tenant AS uuid)
                  AND r.recipient_e164 = :recipient
                  AND (r.expires_at IS NULL OR r.expires_at > now())
                  AND n.status = 'ACTIVE'
                  AND n.verified_at IS NOT NULL
                  AND n.dlr_health_pct >= :minimum_health
                  AND n.capabilities @> CAST('{"sms_mt": true}' AS jsonb)
                  AND (
                      SELECT count(*)
                      FROM sms_messages AS s
                      WHERE s.number_id = n.id
                        AND s.created_at >= date_trunc('day', now())
                  ) < n.daily_sms_cap
                FOR UPDATE OF r, n
            """),
            {
                "tenant": tenant,
                "recipient": recipient,
                "minimum_health": minimum_health,
            },
        )
        sticky = sticky_result.mappings().first()
        if sticky:
            await session.execute(
                text("""
                    UPDATE sticky_sender_routes
                    SET last_activity = now()
                    WHERE tenant_id = CAST(:tenant AS uuid)
                      AND recipient_e164 = :recipient
                """),
                {"tenant": tenant, "recipient": recipient},
            )
            return dict(sticky)

    if normalized_strategy is PoolStrategy.pinned_number_id:
        if pinned_id is None:
            raise ValueError("pinned_number_id is required")
        row = await _candidate(
            session,
            tenant,
            pinned_id=pinned_id,
            minimum_health=minimum_health,
        )
    else:
        row = await _candidate(
            session,
            tenant,
            exclude_id=exclude_id,
            minimum_health=minimum_health,
        )

    if row is None:
        raise LookupError("No active verified SMS-capable number with daily capacity")

    await session.execute(
        text("""
            INSERT INTO sticky_sender_routes
                (tenant_id, recipient_e164, number_id, last_activity, expires_at)
            VALUES
                (CAST(:tenant AS uuid), :recipient, :number_id, now(), NULL)
            ON CONFLICT (tenant_id, recipient_e164)
            DO UPDATE SET
                number_id = EXCLUDED.number_id,
                last_activity = now(),
                expires_at = NULL
        """),
        {"tenant": tenant, "recipient": recipient, "number_id": row["id"]},
    )
    await session.execute(
        text("UPDATE number_pool SET last_assigned_at = now() WHERE id = :id"),
        {"id": row["id"]},
    )
    return row


async def resolve_sender_number(
    tenant_id: str,
    recipient_e164: str,
    strategy: str = "sticky",
    pinned_number_id: UUID | None = None,
    *,
    session: AsyncSession,
) -> dict[str, Any]:
    """Publicly named adapter preserving the supplied service's intent."""
    return await select_sender(
        session,
        tenant_id,
        recipient_e164,
        strategy,
        pinned_number_id,
    )


async def verify_clip_ownership(
    session: AsyncSession,
    tenant_id: str,
    number_id: UUID | str,
) -> dict[str, Any]:
    """Return only an active, verified voice-out DID owned by the tenant."""
    result = await session.execute(
        text("""
            SELECT id, e164_number, carrier_id, sip_trunk_id, verified_at,
                   capabilities, status
            FROM number_pool
            WHERE id = CAST(:number_id AS uuid)
              AND tenant_id = CAST(:tenant AS uuid)
              AND status = 'ACTIVE'
              AND verified_at IS NOT NULL
              AND capabilities @> CAST('{"voice_out": true}' AS jsonb)
            FOR UPDATE
        """),
        {"number_id": str(number_id), "tenant": tenant_id},
    )
    row = result.mappings().first()
    if not row:
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CLI is not an active, verified voice number assigned to this tenant.",
        )
    return dict(row)


async def rotate_pool_number(
    session: AsyncSession,
    tenant_id: str,
    old_number_id: UUID | str,
    recipient_e164: str | None = None,
    quarantine_current: bool = False,
    new_number_id: UUID | str | None = None,
) -> dict[str, Any]:
    """Atomically move one sticky route or all routes off an old DID.

    The caller owns the SQL transaction. If no replacement or no matching
    route exists, the operation raises and the caller must roll back.
    """
    await _lock_pool_exclusive(session, tenant_id)
    old_result = await session.execute(
        text("""
            SELECT id, status
            FROM number_pool
            WHERE id = CAST(:old_id AS uuid)
              AND tenant_id = CAST(:tenant AS uuid)
            FOR UPDATE
        """),
        {"old_id": str(old_number_id), "tenant": tenant_id},
    )
    old_row = old_result.mappings().first()
    if not old_row:
        raise LookupError("Current number does not belong to this tenant")

    if recipient_e164:
        await _lock_recipient(session, tenant_id, recipient_e164)
        route_result = await session.execute(
            text("""
                SELECT recipient_e164
                FROM sticky_sender_routes
                WHERE tenant_id = CAST(:tenant AS uuid)
                  AND recipient_e164 = :recipient
                  AND number_id = CAST(:old_id AS uuid)
                FOR UPDATE
            """),
            {
                "tenant": tenant_id,
                "recipient": recipient_e164,
                "old_id": str(old_number_id),
            },
        )
        routes = route_result.mappings().all()
    else:
        route_result = await session.execute(
            text("""
                SELECT recipient_e164
                FROM sticky_sender_routes
                WHERE tenant_id = CAST(:tenant AS uuid)
                  AND number_id = CAST(:old_id AS uuid)
                ORDER BY recipient_e164
                FOR UPDATE
            """),
            {"tenant": tenant_id, "old_id": str(old_number_id)},
        )
        routes = route_result.mappings().all()

    if not routes:
        raise LookupError("No sticky sender route uses the current number")

    replacement = await _candidate(
        session,
        tenant_id,
        exclude_id=old_number_id,
        pinned_id=new_number_id,
    )
    if replacement is None:
        raise LookupError("No other active verified SMS-capable number has daily capacity")

    if recipient_e164:
        update_result = await session.execute(
            text("""
                UPDATE sticky_sender_routes
                SET number_id = :replacement, last_activity = now(), expires_at = NULL
                WHERE tenant_id = CAST(:tenant AS uuid)
                  AND recipient_e164 = :recipient
                  AND number_id = CAST(:old_id AS uuid)
                RETURNING recipient_e164
            """),
            {
                "replacement": replacement["id"],
                "tenant": tenant_id,
                "recipient": recipient_e164,
                "old_id": str(old_number_id),
            },
        )
    else:
        update_result = await session.execute(
            text("""
                UPDATE sticky_sender_routes
                SET number_id = :replacement, last_activity = now(), expires_at = NULL
                WHERE tenant_id = CAST(:tenant AS uuid)
                  AND number_id = CAST(:old_id AS uuid)
                RETURNING recipient_e164
            """),
            {
                "replacement": replacement["id"],
                "tenant": tenant_id,
                "old_id": str(old_number_id),
            },
        )
    moved_routes = update_result.fetchall()
    if not moved_routes:
        raise LookupError("Sticky sender routes changed during rotation")

    await session.execute(
        text("UPDATE number_pool SET last_assigned_at = now() WHERE id = :id"),
        {"id": replacement["id"]},
    )
    if quarantine_current:
        await session.execute(
            text("""
                UPDATE number_pool
                SET status = 'QUARANTINE'
                WHERE id = CAST(:old_id AS uuid)
                  AND tenant_id = CAST(:tenant AS uuid)
            """),
            {"old_id": str(old_number_id), "tenant": tenant_id},
        )

    return {
        "rotated_from_id": str(old_number_id),
        "rotated_to_id": str(replacement["id"]),
        "rotated_to_e164": replacement["e164_number"],
        "quarantined_old": bool(quarantine_current),
        "routes_moved": len(moved_routes),
        "recipient_e164": recipient_e164,
    }


async def rotate_sender(
    session: AsyncSession,
    tenant: str,
    recipient: str,
    new_id: str | None,
    quarantine: bool,
) -> dict[str, Any]:
    """Backward-compatible single-recipient rotation adapter."""
    await _lock_pool_exclusive(session, tenant)
    old_result = await session.execute(
        text("""
            SELECT number_id
            FROM sticky_sender_routes
            WHERE tenant_id = CAST(:tenant AS uuid)
              AND recipient_e164 = :recipient
            FOR UPDATE
        """),
        {"tenant": tenant, "recipient": recipient},
    )
    old_id = old_result.scalar_one_or_none()
    if old_id is None:
        raise LookupError("No sticky sender route exists for this recipient")

    return await rotate_pool_number(
        session,
        tenant,
        old_id,
        recipient_e164=recipient,
        quarantine_current=quarantine,
        new_number_id=new_id,
    )
