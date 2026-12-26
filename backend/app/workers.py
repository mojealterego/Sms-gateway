import asyncio
import logging
from sqlalchemy import text
from .db import SessionLocal

logger=logging.getLogger("gateway.workers")

async def expire_stale_messages()->int:
    async with SessionLocal() as db:
        async with db.begin():
            result=await db.execute(text("""
              UPDATE sms_messages SET agg_status=CASE
                WHEN created_at<now()-interval '72 hours' THEN 'EXPIRED' ELSE 'UNKNOWN' END,
                finalized_at=now()
              WHERE agg_status IN('QUEUED','SENT','ENROUTE')
                AND created_at<now()-interval '24 hours'
            """))
            return result.rowcount or 0

async def expiry_loop(stop:asyncio.Event)->None:
    while not stop.is_set():
        try:
            count=await expire_stale_messages()
            if count:
                logger.warning("stale_sms_finalized count=%s",count)
        except Exception:
            logger.exception("stale_sms_worker_failed")
        try:
            await asyncio.wait_for(stop.wait(),timeout=300)
        except asyncio.TimeoutError:
            continue
