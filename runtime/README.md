# Omega Runtime

Własny rootless odpowiednik Docker Engine/Compose dla lokalnego uruchamiania Sms-gateway.

## Warstwy

- `omega_oci.py` — content-addressed blobs, deterministyczne warstwy tar, manifest OCI, integralność SHA-256 i bezpieczne rozpakowanie;
- `omega_docker.py` — build/inspect/run lokalnych obrazów OCI;
- `omega_engine.py` — lifecycle procesów, logi, status, healthcheck, izolacja user namespace i limity cgroups;
- `omega_isolation.py` — wykrywanie user/mount/PID/network namespaces oraz cgroup v2;
- `omega_compose.py` — orkiestracja usług i zależności.
- `omega_sdr.py` — receive-only kontrakt SDR z deterministycznym backendem SIL i wykrywaniem węzłów urządzeń bez transmisji;
- `omega_kernel_driver.py` — read-only probe sterownika Linux oraz capability-gated plan XDP; nie ładuje modułów i nie wykonuje shella.
- `omega_x_engine/` — wykonywalny pipeline OMEGA-X L0→L4: kontrakty, fuzja, grafowa detekcja i owner-only self-audit.
- `omega_x_engine/addons.py` — dodatki PDF: bounded metadata ring, PHY features, robust GEO, temporal graph, overlay triage, PQC readiness i BTS digital twin.

## Użycie

    python -m runtime.omega_docker build --tag sms:test --context . --command python -m http.server 8000
    python -m runtime.omega_docker inspect sms:test
    python -m runtime.omega_docker run sms:test --name demo
    python -m runtime.omega_compose -f runtime/omega-compose.json up

Runtime nie pobiera obrazów z Internetu, nie uruchamia shella i nie udaje dostępności cgroups. `userns` oraz cgroups są używane wyłącznie po pozytywnym wykryciu i jawnej konfiguracji.
## Privileged host/executor

- `omega_privileged_host.py` runs as a narrowly scoped root host agent over Unix socket.
- `omega_executor.py` remains unprivileged and signs requests with the shared host secret.
- Allowed operations are limited to capability probe, network plan/apply/remove and cgroup create/attach.
- No shell execution, arbitrary argv, TCP listener or unrestricted filesystem operation is exposed.
- `install_privileged_host.sh` installs a systemd unit with `CAP_NET_ADMIN` and `CAP_SYS_ADMIN` only.

Installation must be performed on the target Linux host as root:

    sudo bash runtime/install_privileged_host.sh /opt/sms-gateway

The current hosted executor cannot install or start this unit because it has no capability bounding set and `no-new-privs=1`.
## OMEGA_CAP_NET_ADMIN

`OMEGA_CAP_NET_ADMIN` is a userspace signed capability, not a Linux kernel capability bit. It authorizes only the host-agent network operations `plan/apply/remove` for resource `network`.

Issue a short-lived token on the privileged host:

    python -m runtime.omega_capability_cli --secret-file /etc/omega/sms-gateway.capability.secret --subject executor-1 --resource network --ttl 300 > /tmp/omega-net.cap

Pass the token to `PrivilegedExecutor(capability_token=...)`. Direct netlink access remains blocked for unprivileged processes; the Unix-socket host agent is the only mutation path.

## SDR i sterownik kernela

`SyntheticSdr` daje deterministyczne obserwacje do SIL/HIL bez sprzętu. `probe_sdr()`
wyłącznie wykrywa nazwane węzły `/dev` i zawsze raportuje `transmit_enabled=false`.
`probe_kernel_driver()` sprawdza widoczność interfejsu, nazwę sterownika, `bpftool`,
`iproute2` i rzeczywisty bit `CAP_NET_ADMIN`. `KernelDriverContract.plan_xdp()`
tworzy tylko audytowalny plan receive-only; jego wykonanie nadal należy do
uprzywilejowanego hosta po autoryzacji.

Pipeline uruchamia się bez sprzętu w SIL:

```python
from runtime.omega_x_engine import OmegaXEngine

cycle = OmegaXEngine().process([
    {"source": "sdr", "event_type": "rf_activity", "frequency_hz": 433920000},
])
```

Warstwa L4 przyjmuje wyłącznie zasoby zarejestrowane przez właściciela i generuje
plany obserwacji/walidacji. Nie skanuje celów zewnętrznych, nie wykonuje exploitów
i nie stosuje automatycznej remediacji sieciowej.

Pakiet dodatków działa jako metadata-only: `hidden_traffic` nie deszyfruje ani nie
identyfikuje użytkowników, `pqc` raportuje gotowość bez udawania dostawcy PQC,
a `bts` tworzy wyłącznie plan testu w cyfrowym bliźniaku.

### PURPLE_TEAM_LAB

Kontrolowany tryb laboratoryjny włącza się jawnie przez `LabModeConfig(enabled=True)`
z listą `owner_asset_ids`. Udostępnia wyłącznie syntetyczne canary tokens,
syntetyczne sekwencje wejściowe oraz symulowane injection do pamięci cyfrowego
bliźniaka. Każdy plan ma `external_targeting=false`, a wykonanie potwierdza brak
dostępu do prawdziwej klawiatury, prawdziwych poświadczeń, sieci i radia.

## Własne odpowiedniki usług

- `omega_postgres.py` — trwała baza transakcyjna SQLite-WAL z migracjami, `BEGIN IMMEDIATE`, foreign keys, busy timeout, claim/lease/fencing, outbox i backupem. To kompatybilny kontrakt lokalny, nie implementacja protokołu PostgreSQL wire.
- `omega_rabbitmq.py` — trwały broker z exchange/queue/binding, routing direct/#, persistent messages, visibility timeout, ACK/NACK, requeue i DLQ.
- `omega_compose.py` — rootless Compose z dependency graph, healthcheckami, virtual network, lokalnym OCI build/run oraz rolami `x-omega-role: postgres` i `x-omega-role: rabbitmq`.
- `omega-compose.json` — kompletny lokalny stos SMS: database, broker i worker.

Uruchomienie własnego stosu:

```bash
python -m runtime.omega_compose -f runtime/omega-compose.json --root .omega-engine up
python -m runtime.omega_compose -f runtime/omega-compose.json --root .omega-engine ps
python -m runtime.omega_compose -f runtime/omega-compose.json --root .omega-engine down
```

Testy:

```bash
PYTHONPATH=. pytest -q runtime/tests
```

To jest samodzielny, rootless stos lokalny. Nie podszywa się pod PostgreSQL/RabbitMQ w sensie protokołu sieciowego; adaptery aplikacyjne muszą korzystać z kontraktów Omega albo z prawdziwych usług.
