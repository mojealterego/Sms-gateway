# Omega local infrastructure

Repozytorium zawiera bezrootowe odpowiedniki infrastruktury wymaganej do
lokalnej pracy nad SMS Gateway:

| Komponent | Polecenie | Zakres |
|---|---|---|
| PostgreSQL-wire server | `scripts/omega-postgres --port 5432` | PostgreSQL v3 startup + simple query, SQLite WAL, jawny podzbiór SQL |
| `psql` | `scripts/omega-psql -c 'SELECT ...'` | Połączenie TCP, zapytania proste, tabela wyników |
| Docker Engine | `scripts/omega-docker` | OCI layers, manifesty, rootless procesy, izolacja dostępna w środowisku |
| Compose | `scripts/omega-compose` | zależności, sieć wirtualna, role PostgreSQL/RabbitMQ, healthcheck |
| Migrator | `scripts/omega-migrate.py` | kolejność plików SQL i raport `APPLIED`; odrzuca składnię wymagającą natywnego PostgreSQL |

## Granica zgodności

`omega-postgres` nie udaje pełnego PostgreSQL: nie implementuje rozszerzeń,
PL/pgSQL, pełnego planera, replikacji ani wszystkich typów i operatorów. Serwer
odrzuca nieobsługiwane konstrukcje zamiast potajemnie zmieniać ich znaczenie.
Podobnie `omega-docker` nie uzyskuje uprawnień kernela i nie tworzy fałszywego
CAP_NET_ADMIN; działa rootless w zakresie faktycznie dostępnych capability.

## Uruchomienie

```bash
scripts/omega-postgres --host 127.0.0.1 --port 5432 --database .omega-engine/postgres/gateway.db
scripts/omega-psql -h 127.0.0.1 -p 5432 -U omega -d gateway -c 'SELECT 1;'
```

Migracje aplikacyjne wymagające natywnego PostgreSQL muszą nadal przejść na
rzeczywistym serwerze. Wynik emulatora jest oznaczany jako `PASS-SIM`, nigdy
`PASS-PRODUCTION`.
