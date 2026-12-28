#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "$0")/.." && pwd)"
COMPOSE_FILE="$ROOT_DIR/docker-compose.integration.yml"
if [[ -z "${PYTHON_BIN:-}" ]]; then
    if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
        PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
    else
        PYTHON_BIN="python3"
    fi
fi
ARTIFACT_ROOT="${E2E_ARTIFACT_DIR:-$ROOT_DIR/.e2e-results}"
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"
RUN_DIR="$ARTIFACT_ROOT/postgres-e2e-$RUN_ID"
mkdir -p "$RUN_DIR"

PROJECT_NAME="sms-gateway-e2e-$(date -u +%Y%m%d%H%M%S)-$$-${RANDOM}${RANDOM}"
COMPOSE=(docker compose --project-name "$PROJECT_NAME" -f "$COMPOSE_FILE")
STACK_ATTEMPTED=0

log() {
    printf '[postgres-e2e] %s\n' "$*"
}

cleanup() {
    local exit_code=$?
    trap - EXIT

    if (( STACK_ATTEMPTED )); then
        "${COMPOSE[@]}" ps -a > "$RUN_DIR/compose-ps.txt" 2>&1 || true
        "${COMPOSE[@]}" logs --no-color --timestamps > "$RUN_DIR/compose.log" 2>&1 || true

        if [[ "${KEEP_TEST_INFRA:-0}" == "1" ]]; then
            log "KEEP_TEST_INFRA=1: pozostawiam izolowane kontenery do diagnostyki."
        else
            if ! "${COMPOSE[@]}" down -v --remove-orphans > "$RUN_DIR/compose-down.log" 2>&1; then
                log "UWAGA: sprzątanie Compose nie powiodło się; sprawdź $RUN_DIR/compose-down.log"
                if (( exit_code == 0 )); then
                    exit_code=1
                fi
            fi
        fi
    fi

    log "Artefakty uruchomienia: $RUN_DIR"
    exit "$exit_code"
}

trap cleanup EXIT

log "Unikalny projekt Compose: $PROJECT_NAME"

if [[ ! -f "$COMPOSE_FILE" ]]; then
    log "Brak pliku docker-compose.integration.yml."
    exit 2
fi

if ! "$PYTHON_BIN" "$ROOT_DIR/scripts/tests/test_validate_pytest_summary.py" > "$RUN_DIR/summary-parser-tests.log" 2>&1; then
    cat "$RUN_DIR/summary-parser-tests.log"
    log "Testy jednostkowe parsera pytest nie przeszły."
    exit 70
fi
cat "$RUN_DIR/summary-parser-tests.log"

if ! command -v docker >/dev/null 2>&1; then
    log "Brak Docker CLI. O-00 wymaga Docker Engine oraz Docker Compose v2."
    exit 127
fi

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    log "Nie znaleziono interpretera: $PYTHON_BIN"
    exit 127
fi

if ! docker info > "$RUN_DIR/docker-info.txt" 2>&1; then
    log "Docker Engine nie odpowiada. Szczegóły: $RUN_DIR/docker-info.txt"
    exit 69
fi

{
    printf 'timestamp_utc='
    date -u +%Y-%m-%dT%H:%M:%SZ
    printf 'python='
    "$PYTHON_BIN" --version
    printf 'docker='
    docker version --format '{{.Client.Version}} / {{.Server.Version}}'
    printf 'compose='
    docker compose version
} > "$RUN_DIR/environment.txt" 2>&1

if ! "$PYTHON_BIN" - <<'PY' > "$RUN_DIR/python-dependencies.txt" 2>&1
from importlib import metadata, util
import sys

required = {
    "fastapi": ("fastapi", "0.115.6"),
    "uvicorn": ("uvicorn", "0.32.1"),
    "asyncpg": ("asyncpg", "0.30.0"),
    "redis": ("redis", "5.2.1"),
    "aio-pika": ("aio_pika", "9.5.4"),
    "httpx": ("httpx", "0.28.1"),
    "pydantic": ("pydantic", "2.10.3"),
    "pydantic-settings": ("pydantic_settings", "2.7.0"),
    "python-multipart": ("multipart", "0.0.20"),
    "SQLAlchemy": ("sqlalchemy", "2.0.40"),
    "PyJWT": ("jwt", "2.10.1"),
    "cryptography": ("cryptography", "44.0.2"),
    "pytest": ("pytest", "8.3.5"),
    "pytest-asyncio": ("pytest_asyncio", "0.26.0"),
}
missing = []
mismatched = []
for distribution, (module, expected_version) in required.items():
    if util.find_spec(module) is None:
        missing.append(distribution)
        continue
    try:
        actual_version = metadata.version(distribution)
    except metadata.PackageNotFoundError:
        missing.append(f"{distribution} (metadata unavailable)")
        continue
    print(f"{distribution}={actual_version}")
    if actual_version != expected_version:
        mismatched.append(
            f"{distribution}: expected {expected_version}, found {actual_version}"
        )

if missing or mismatched:
    if missing:
        print("Missing Python dependencies: " + ", ".join(missing))
    if mismatched:
        print("Python dependency version mismatch: " + "; ".join(mismatched))
    print("Install with: python -m pip install -r backend/requirements-dev.txt")
    sys.exit(1)
print("All PostgreSQL/RabbitMQ E2E Python dependency versions match the lock-pinned requirements.")
PY
then
    cat "$RUN_DIR/python-dependencies.txt"
    exit 69
fi

if ! docker compose -f "$COMPOSE_FILE" config --quiet; then
    log "docker-compose.integration.yml nie przechodzi walidacji."
    exit 65
fi

STACK_ATTEMPTED=1
"${COMPOSE[@]}" down -v --remove-orphans > "$RUN_DIR/compose-preclean.log" 2>&1 || true
if [[ "${PULL_TEST_IMAGES:-0}" == "1" ]]; then
    log "PULL_TEST_IMAGES=1: pobieram aktualne obrazy testowe."
    "${COMPOSE[@]}" pull
fi
"${COMPOSE[@]}" up -d --wait --pull missing

{
    printf 'compose_services:\n'
    "${COMPOSE[@]}" ps -a
    printf '\nimage_digests:\n'
    for image in postgres:17-alpine rabbitmq:3.13-alpine; do
        docker image inspect --format '{{.RepoTags}} | {{.Id}} | {{json .RepoDigests}}' "$image"
    done
} > "$RUN_DIR/infrastructure.txt" 2>&1

log "Uruchamiam pełny zestaw pytest -m postgres_e2e."
set +e
(
    cd "$ROOT_DIR/backend"
    export TEST_DATABASE_URL='postgresql+asyncpg://sms_gateway_test:sms_gateway_test_only@127.0.0.1:55432/sms_gateway_test'
    export PYTHONPATH=.
    "$PYTHON_BIN" -m pytest -m postgres_e2e -q --color=no
) 2>&1 | tee "$RUN_DIR/pytest.log"
pipeline_status=$?
set -e

if (( pipeline_status != 0 )); then
    log "O-00 NIEZALICZONE. Kod potoku testów: $pipeline_status"
    exit "$pipeline_status"
fi

if ! "$PYTHON_BIN" "$ROOT_DIR/scripts/validate_pytest_summary.py" "$RUN_DIR/pytest.log"; then
    log "O-00 NIEZALICZONE: oczekiwano dokładnie 4 passed i 0 błędów/pominięć."
    exit 1
fi

log "Potwierdzono: wszystkie cztery testy PostgreSQL/RabbitMQ przeszły bez skip."
