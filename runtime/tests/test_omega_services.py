import sys
import time

from runtime.omega_compose import ComposeProject
from runtime.omega_postgres import OmegaPostgres
from runtime.omega_rabbitmq import OmegaRabbitMQ


def test_omega_postgres_transaction_claim_fencing_and_backup(tmp_path):
    db = OmegaPostgres(tmp_path / "postgres.db")
    db.enqueue_outbox("job-1", "sms.outbound", {"to": "+48123456789"})
    first = db.claim_outbox("job-1", "worker-a")
    assert first and first["attempts"] == 1
    assert db.claim_outbox("job-1", "worker-b") is None
    assert db.complete_outbox("job-1", "worker-b") is False
    assert db.complete_outbox("job-1", "worker-a") is True
    backup = db.backup(tmp_path / "backup.db")
    assert backup.exists()
    assert db.health()["status"] == "ok"
    db.close()


def test_omega_rabbitmq_ack_nack_and_dlq(tmp_path):
    broker = OmegaRabbitMQ(tmp_path / "rabbit.db")
    broker.publish("amq.direct", "sms.outbound", {"job_id": "job-1"})
    delivery = broker.get("sms.outbound", "worker-a", timeout=0.1)
    assert delivery and delivery["attempts"] == 1
    broker.nack(delivery["id"], "worker-a", requeue=False)
    dlq = broker.get("sms.outbound.dlq", "worker-a", timeout=0.1)
    assert dlq and b"job-1" in dlq["body"]
    broker.ack(dlq["id"], "worker-a")
    broker.close()


def test_omega_compose_starts_internal_db_broker_and_build_service(tmp_path):
    project = ComposeProject(
        {
            "omega_network": {"name": "private", "subnet": "10.240.0.0/24"},
            "services": {
                "postgres": {"x-omega-role": "postgres"},
                "rabbitmq": {"x-omega-role": "rabbitmq", "depends_on": ["postgres"]},
                "worker": {
                    "depends_on": ["postgres", "rabbitmq"],
                    "build": {"context": str(tmp_path)},
                    "command": [sys.executable, "-c", "import time; time.sleep(30)"],
                },
            },
        },
        root=tmp_path / "engine",
    )
    assert project.up() == ["postgres", "rabbitmq", "worker"]
    rows = {row["name"]: row for row in project.ps()}
    assert rows["postgres"]["running"] is True
    assert rows["rabbitmq"]["running"] is True
    assert rows["worker"]["running"] is True
    project.down()
    assert project.ps() == [] or all(row["running"] is False for row in project.ps())
