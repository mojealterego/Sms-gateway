# Omega Runtime

Własny rootless odpowiednik Docker Engine/Compose dla lokalnego uruchamiania Sms-gateway.

## Warstwy

- `omega_oci.py` — content-addressed blobs, deterministyczne warstwy tar, manifest OCI, integralność SHA-256 i bezpieczne rozpakowanie;
- `omega_docker.py` — build/inspect/run lokalnych obrazów OCI;
- `omega_engine.py` — lifecycle procesów, logi, status, healthcheck, izolacja user namespace i limity cgroups;
- `omega_isolation.py` — wykrywanie user/mount/PID/network namespaces oraz cgroup v2;
- `omega_compose.py` — orkiestracja usług i zależności.

## Użycie

    python -m runtime.omega_docker build --tag sms:test --context . --command python -m http.server 8000
    python -m runtime.omega_docker inspect sms:test
    python -m runtime.omega_docker run sms:test --name demo
    python -m runtime.omega_compose -f runtime/omega-compose.json up

Runtime nie pobiera obrazów z Internetu, nie uruchamia shella i nie udaje dostępności cgroups. `userns` oraz cgroups są używane wyłącznie po pozytywnym wykryciu i jawnej konfiguracji.