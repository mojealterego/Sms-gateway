import asyncio

import pytest

from app.local_infra import LocalSmsIntegrationHarness


@pytest.mark.asyncio
async def test_local_duplicate_delivery_submits_once():
    harness = LocalSmsIntegrationHarness()
    await harness.db.insert_job("job-1", {"to": "+48123456789"})
    await harness.broker.publish({"job_id": "job-1"})
    await harness.broker.publish({"job_id": "job-1"})

    first, second = await asyncio.gather(
        harness.submit_once("job-1", "worker-a"),
        harness.submit_once("job-1", "worker-b"),
    )

    assert sorted((first, second)) == [False, True]
    assert harness.submissions == ["job-1"]
    assert harness.db.jobs["job-1"].attempts == 1


@pytest.mark.asyncio
async def test_local_bad_envelope_goes_to_dlq():
    harness = LocalSmsIntegrationHarness()
    await harness.db.insert_job("job-1", {})
    await harness.broker.publish({"job_id": "unknown"})
    assert await harness.submit_once("job-1", "worker-a") is False
    assert len(harness.broker.dlq) == 1
