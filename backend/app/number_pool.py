from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from .schemas import PoolStrategy

async def select_sender(session:AsyncSession,tenant:str,recipient:str,strategy:PoolStrategy,
                        pinned_id:str|None=None,exclude_id:str|None=None)->dict:
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k,0))"),
                          {"k":tenant+":"+recipient})
    if strategy==PoolStrategy.sticky and not exclude_id:
        sticky=(await session.execute(text("""
          SELECT n.id,n.e164_number,n.carrier_id FROM sticky_sender_routes r
          JOIN number_pool n ON n.id=r.number_id
          WHERE r.tenant_id=:t AND r.recipient_e164=:r
            AND (r.expires_at IS NULL OR r.expires_at>now())
            AND n.tenant_id=:t AND n.status='ACTIVE' AND n.verified_at IS NOT NULL AND n.dlr_health_pct>=80
            AND n.capabilities->>'sms_mt'='true'
            AND (SELECT count(*) FROM sms_messages s WHERE s.number_id=n.id
                 AND s.created_at>=date_trunc('day',now()))<n.daily_sms_cap
          FOR UPDATE OF r, n
        """),{"t":tenant,"r":recipient})).mappings().first()
        if sticky:
            await session.execute(text("""
              UPDATE sticky_sender_routes SET last_activity=now()
              WHERE tenant_id=:t AND recipient_e164=:r
            """),{"t":tenant,"r":recipient})
            return dict(sticky)
    if strategy==PoolStrategy.pinned_number_id:
        if not pinned_id:
            raise ValueError("pinned_number_id required")
        row=(await session.execute(text("""
          SELECT id,e164_number,carrier_id FROM number_pool WHERE id=:id AND tenant_id=:t
            AND status='ACTIVE' AND verified_at IS NOT NULL AND dlr_health_pct>=80
            AND capabilities->>'sms_mt'='true'
            AND (SELECT count(*) FROM sms_messages s WHERE s.number_id=number_pool.id
                 AND s.created_at>=date_trunc('day',now()))<daily_sms_cap FOR UPDATE
        """),{"id":pinned_id,"t":tenant})).mappings().first()
    else:
        row=(await session.execute(text("""
          SELECT n.id,n.e164_number,n.carrier_id FROM number_pool n
          WHERE n.tenant_id=:t AND n.status='ACTIVE' AND n.verified_at IS NOT NULL AND n.dlr_health_pct>=80
            AND n.capabilities->>'sms_mt'='true'
            AND (:ex IS NULL OR n.id<>CAST(:ex AS uuid))
            AND (SELECT count(*) FROM sms_messages s WHERE s.number_id=n.id
                 AND s.created_at>=date_trunc('day',now()))<n.daily_sms_cap
          ORDER BY (SELECT count(*) FROM sms_messages s WHERE s.number_id=n.id
                    AND s.created_at>=date_trunc('day',now())),n.last_assigned_at NULLS FIRST,n.created_at
          LIMIT 1 FOR UPDATE SKIP LOCKED
        """),{"t":tenant,"ex":exclude_id})).mappings().first()
    if not row:
        raise LookupError("No active verified SMS-capable number available")
    await session.execute(text("""
      INSERT INTO sticky_sender_routes(tenant_id,recipient_e164,number_id) VALUES(:t,:r,:n)
      ON CONFLICT(tenant_id,recipient_e164) DO UPDATE
      SET number_id=EXCLUDED.number_id,last_activity=now(),expires_at=NULL
    """),{"t":tenant,"r":recipient,"n":row["id"]})
    await session.execute(text("UPDATE number_pool SET last_assigned_at=now() WHERE id=:id"),{"id":row["id"]})
    return dict(row)

async def rotate_sender(session:AsyncSession,tenant:str,recipient:str,new_id:str|None,quarantine:bool)->dict:
    old=(await session.execute(text("""
      SELECT number_id FROM sticky_sender_routes WHERE tenant_id=:t AND recipient_e164=:r FOR UPDATE
    """),{"t":tenant,"r":recipient})).scalar_one_or_none()
    result=await select_sender(session,tenant,recipient,
        PoolStrategy.pinned_number_id if new_id else PoolStrategy.round_robin,new_id,str(old) if old else None)
    if quarantine and old:
        await session.execute(text("UPDATE number_pool SET status='QUARANTINE' WHERE id=:id AND tenant_id=:t"),
                              {"id":old,"t":tenant})
    return result
