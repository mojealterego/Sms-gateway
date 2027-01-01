# Integracja PDF „Architektura Silnika AI Komunikacji”

Źródło: `Architektura Silnika AI Komunikacji (1).PDF`.

Dokument został zmapowany na bezpieczny kontrakt OMEGA‑X w
`backend/app/omega_x_engine.py` oraz wykonywalny pipeline w
`runtime/omega_x_engine/`. Integracja obejmuje warstwy opisane w PDF:
akwizycję/metadata (L0), klasyfikację sygnału (L1), nawigację (L2), grafową
cyberobronę (L3) i samoaudyt właścicielskich zasobów (L4). Istniejące profile
SMS/SMPP, Android Gateway, SIP/RTP, XDP i runtime uprzywilejowany pozostają
źródłami faktycznego stanu.

## Zbudowana struktura silnika

- `runtime/omega_x_engine/contracts.py` — kanoniczne kontrakty zdarzeń, warstw i digestów;
- `runtime/omega_x_engine/pipeline.py` — wykonywalny pipeline L0→L4;
- `runtime/omega_x_engine/self_audit.py` — owner-only planner bez zewnętrznego targetingu;
- `runtime/omega_x_engine/manifest.json` — manifest implementacji i wymagań fizycznych;
- `runtime/omega_x_engine/addons.py` — dodatki zero-copy, PHY, GEO, graph, overlay, PQC i BTS;
- `runtime/omega_sdr.py` — receive-only SDR/SIL;
- `runtime/omega_kernel_driver.py` — probe sterownika Linux i plan XDP;
- `runtime/omega_xdp.py` — capability-gated XDP/userspace path.

## Status wykonawczy

| Obszar | Status | Granica |
|---|---|---|
| SMS/SMPP/RabbitMQ/PostgreSQL | active | istniejący gateway |
| metadata i korelacja defensywna | active | alert-only, bez przechwytywania treści |
| klasyfikacja sygnałów i fuzja nawigacji | simulator | pipeline SIL działa deterministycznie; modele/urządzenia fizyczne wymagają provisioningu |
| SDR/optyka/DSP/zero-copy | driver-required/catalog-only | wymagany fizyczny sprzęt i sterownik |
| eBPF/XDP/AF_XDP | privileged-host-required | wymagane Linux, CAP_NET_ADMIN i kompatybilny NIC |
| aktywna transmisja, wstrzykiwanie, keylogging, credential capture, automatyczny pentest | not implemented | celowo wyłączone; L4 działa wyłącznie jako owner-only self-audit planner |

## Kontrolowany tryb laboratoryjny

`PURPLE_TEAM_LAB` jest dostępny przez `runtime/omega_x_engine/lab_mode.py`.
Wymaga jawnego włączenia, listy zasobów właściciela i identyfikatora cyfrowego
bliźniaka. Obsługuje syntetyczne input fixtures, fikcyjne canary tokens oraz
symulowane injection w pamięci. Nie podłącza hooka klawiatury, nie czyta realnych
poświadczeń, nie wysyła pakietów/radia i nie przyjmuje celu spoza allowlisty.

## API

- `GET /v1/omega-x/capabilities` — jawna macierz możliwości;
- `POST /v1/omega-x/observations` — przyjęcie jednego zdarzenia metadata-only;
- `POST /v1/omega-x/correlate` — pasywna korelacja zdarzeń i alerty.

Wymagana jest autoryzacja istniejącym Bearer API key. Moduł odrzuca pola
związane z poświadczeniami, keyloggingiem, surowym I/Q, powłoką i aktywnym
wstrzykiwaniem. Nie uruchamia poleceń, nie otwiera kanałów radiowych i nie
rejestruje treści komunikacji.

Wyniki sprzętowe i wydajnościowe podane w PDF są traktowane jako cele
projektowe, a nie jako potwierdzone pomiary tego repozytorium.
