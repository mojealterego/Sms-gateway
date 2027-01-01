# GOWM-X — pełna integracja dokumentu PDF

## Zakres

Dokument `Dokument bez nazwy (5).pdf` został przełożony na istniejący SMS Gateway jako spójny zakres funkcjonalny. Kod nie kopiuje wadliwych fragmentów z PDF 1:1: implementacje zostały oczyszczone, objęte testami i spięte z istniejącymi kontraktami aplikacji.

| Obszar PDF | Implementacja w repozytorium | Dowód / granica |
|---|---|---|
| Wirtualizacja tożsamości i vanity | `backend/app/virtual_phone.py`, `frontend/src/gowmX.ts`, zakładka `GOWM-X / Virtual Phone` | lokalne generowanie, walidacja własności i DNO; kandydat nie jest automatycznie numerem operatorskim |
| SIP routing i proxy | `backend/app/sip_routing.py`, `/api/v1/sip/route`, `runtime/omega_sbc.py` | polityka CLI/DNO, rootless loopback simulator; brak udawania terminacji PSTN |
| Media, RTP/SRTP, DTMF | `runtime/omega_media.py`, `runtime/omega_rtp.py`, `backend/app/dtmf.py` | RTP v2, uwierzytelniona obudowa AES-GCM, replay guard, jitter i maskowanie DTMF |
| Kernel bypass / eBPF/XDP | `runtime/omega_kernel_bypass.py` | wykrywanie możliwości i bezpieczny userspace fallback; realne XDP/CAP_NET_ADMIN pozostaje capability-gated |
| SMS/SMPP/Kannel/SMSC | `runtime/omega_kannel.py`, `runtime/omega_smsc.py`, `backend/app/smpp_codec.py` | boundary SMPP v3.4, MT/MO/DLR, idempotencja; operator SMPP jest osobnym adapterem |
| Reverse-alias e-mail | `backend/app/virtual_phone.py` i istniejące endpointy reverse-alias | alias nie ujawnia kontaktu bez kontroli właściciela; dostarczenie poczty wymaga konektora pocztowego |
| Interconnect operatorski | `runtime/omega_interconnect.py` | TLS-only endpoint policy, circuit breaker, HMAC receipt, idempotencja; brak realnego operatora w środowisku |
| PQC | `backend/app/pqc_policy.py` | ML-KEM/ML-DSA są jawnie `catalog-only`; nie ma fikcyjnej kryptografii |
| Aplikacja mobilna / Luxury UI | odpowiednik webowy w `frontend/src/gowmX.ts` i `frontend/src/App.tsx` | panel Imperial Obsidian & Gold jest zintegrowany z obecnym frontendem; natywny Kotlin/Compose wymaga osobnego modułu Android i nie jest deklarowany jako obecny |
| Infrastruktura lokalna | `runtime/omega_*`, `docker-compose.yml`, `docs/OMEGA_LOCAL_INFRASTRUCTURE.md` | rootless odpowiedniki PostgreSQL/RabbitMQ/Docker/Compose; fizyczny daemon i namespace wymagają hosta uprzywilejowanego |

## Zasady bezpieczeństwa

- Nie ma spoofingu numerów: outbound CLI przechodzi przez ownership verification i DNO policy.
- Nie ma ukrytej inwigilacji, keyloggera, podsłuchu ani exploitów.
- Profile sprzętowe i PQC bez realnego drivera lub backendu są oznaczone `catalog-only`.
- Wyniki lokalnego runtime są oznaczane jako symulacyjne; nie są dowodem połączenia z PSTN ani siecią operatora.

## Weryfikacja

Zakres obejmuje testy backendu, runtime oraz frontendowego modelu domenowego. Kryterium `PASS` stosuje się wyłącznie do komend faktycznie uruchomionych; elementy zależne od hosta/operatora pozostają `PASS-SIM` albo `BLOCKED_EXTERNAL_DEPENDENCY`.

Uwaga redakcyjna: przykład `1-800-RED-CROSS` w PDF ma błąd długości względem standardowego mapowania klawiatury; repozytorium używa walidowanego wyniku i nie utrwala błędnego przykładu.
