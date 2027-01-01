# Integracja PDF „Architektura Silnika AI Komunikacji”

Źródło: `Architektura Silnika AI Komunikacji (1).PDF`.

Dokument został zmapowany na bezpieczny kontrakt OMEGA‑X w
`backend/app/omega_x_engine.py`. Integracja obejmuje cztery warstwy opisane w
PDF: akwizycję/metadata (L0), klasyfikację sygnału (L1), nawigację (L2) oraz
grafową cyberobronę (L3). Istniejące profile SMS/SMPP, Android Gateway,
SIP/RTP, XDP i runtime uprzywilejowany pozostają źródłami faktycznego stanu.

## Status wykonawczy

| Obszar | Status | Granica |
|---|---|---|
| SMS/SMPP/RabbitMQ/PostgreSQL | active | istniejący gateway |
| metadata i korelacja defensywna | active | alert-only, bez przechwytywania treści |
| klasyfikacja sygnałów i fuzja nawigacji | simulator | wymagają zatwierdzonych danych wejściowych/modelu |
| SDR/optyka/DSP/zero-copy | driver-required/catalog-only | wymagany fizyczny sprzęt i sterownik |
| eBPF/XDP/AF_XDP | privileged-host-required | wymagane Linux, CAP_NET_ADMIN i kompatybilny NIC |
| aktywna transmisja, wstrzykiwanie, keylogging, credential capture | not implemented | celowo wyłączone |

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
