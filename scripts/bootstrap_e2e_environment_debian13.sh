#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "\${BASH_SOURCE[0]}")/.." && pwd)"
RUN_E2E=1

case "\${1:-}" in
  "") ;;
  --install-only) RUN_E2E=0 ;;
  *) printf 'Użycie: %s [--install-only]\n' "$0" >&2; exit 64 ;;
esac

log() { printf '[e2e-bootstrap] %s\n' "$*"; }
die() { local code="$1"; shift; printf '[e2e-bootstrap] BLOKADA: %s\n' "$*" >&2; exit "$code"; }

if (( EUID != 0 )); then
  command -v sudo >/dev/null 2>&1 || die 77 'Wymagany root lub sudo.'
  exec sudo --preserve-env=E2E_ARTIFACT_DIR bash "$0" "$@"
fi

[[ -r /etc/os-release ]] || die 78 'Nie można odczytać /etc/os-release.'
# shellcheck disable=SC1091
. /etc/os-release
[[ "\${ID:-}" == debian && "\${VERSION_ID:-}" == 13 ]] || die 78 'Skrypt obsługuje wyłącznie Debian 13 (Trixie).'

# Docker Engine needs a real host init/cgroup environment. Never try to install
# Docker into a restricted application container where the daemon cannot start.
[[ -d /run/systemd/system ]] || die 78 'Brak aktywnego systemd; uruchom skrypt na hoście Debian 13, nie w kontenerze aplikacyjnym.'
[[ -f /sys/fs/cgroup/cgroup.controllers ]] || die 78 'Wymagany jest cgroup v2 dostępny dla hosta.'

python3 - <<'PY' || exit 78
from pathlib import Path
status = Path('/proc/self/status').read_text(encoding='ascii')
line = next((item for item in status.splitlines() if item.startswith('CapEff:')), None)
if line is None:
    raise SystemExit('Brak CapEff w /proc/self/status; nie można zweryfikować uprawnień.')
capabilities = int(line.split()[1], 16)
required = {'CAP_SYS_ADMIN': 21, 'CAP_NET_ADMIN': 12}
missing = [name for name, bit in required.items() if not capabilities & (1 << bit)]
if missing:
    raise SystemExit('Brak wymaganych uprawnień hosta: ' + ', '.join(missing))
PY

command -v getent >/dev/null 2>&1 || die 78 'Brak getent; nie można sprawdzić DNS.'
getent ahosts deb.debian.org >/dev/null 2>&1 || die 78 'Brak DNS do deb.debian.org; instalacja pakietów jest niemożliwa.'
getent ahosts download.docker.com >/dev/null 2>&1 || die 78 'Brak DNS do download.docker.com; nie można zweryfikować repozytorium Docker.'

log 'Instaluję narzędzia systemowe i repozytorium Docker dla Debian 13.'
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl gnupg python3-full python3-venv

install -m 0755 -d /etc/apt/keyrings
curl --fail --silent --show-error --location \
  https://download.docker.com/linux/debian/gpg \
  --output /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc

ARCH="$(dpkg --print-architecture)"
cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: trixie
Components: stable
Architectures: \${ARCH}
Signed-By: /etc/apt/keyrings/docker.asc
EOF

apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker

ready=0
for _ in $(seq 1 30); do
  if docker info >/dev/null 2>&1; then ready=1; break; fi
  sleep 1
done
(( ready == 1 )) || die 69 'Docker Engine nie uruchomił się poprawnie; sprawdź systemctl status docker.'
docker compose version >/dev/null 2>&1 || die 69 'Docker Compose v2 nie jest dostępny.'

VENV_DIR="$ROOT_DIR/.venv"
if [[ ! -x "$VENV_DIR/bin/python" ]]; then
  python3 -m venv "$VENV_DIR"
fi
"$VENV_DIR/bin/python" -m pip install --disable-pip-version-check -r "$ROOT_DIR/backend/requirements-dev.txt"
"$VENV_DIR/bin/python" -m pip check
"$VENV_DIR/bin/python" "$ROOT_DIR/scripts/tests/test_validate_pytest_summary.py"

docker compose -f "$ROOT_DIR/docker-compose.integration.yml" config --quiet
log 'Gotowe: Docker Engine, Compose v2 i przypięte zależności Python są dostępne.'
log 'PostgreSQL 17 i RabbitMQ 3.13 są dostarczane przez docker-compose.integration.yml; nie instaluję ich jako usług hosta.'

if (( RUN_E2E )); then
  log 'Uruchamiam izolowaną bramkę O-00.'
  PYTHON_BIN="$VENV_DIR/bin/python" bash "$ROOT_DIR/scripts/run_postgres_e2e.sh"
else
  log 'Pominięto E2E (--install-only).'
fi
