import sys
import time

from runtime.omega_docker import DockerEquivalent


def test_build_inspect_and_run_local_oci_image(tmp_path):
    context = tmp_path / "context"
    context.mkdir()
    (context / "payload.txt").write_text("layer-data", encoding="utf-8")

    facade = DockerEquivalent(tmp_path / "runtime")
    image = facade.build(
        "sms:test",
        context,
        command=[sys.executable, "-c", "print('image-ready', flush=True); import time; time.sleep(20)"],
        environment={"IMAGE_MODE": "local"},
    )
    assert image.digest.startswith("sha256:")
    assert facade.store.get("sms:test").manifest["layers"]

    record = facade.run("sms:test", "image-service")
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and "image-ready" not in facade.engine.logs("image-service"):
        time.sleep(0.02)
    assert "image-ready" in facade.engine.logs("image-service")
    facade.engine.stop("image-service")
    assert facade.engine.is_running(record.pid) is False
