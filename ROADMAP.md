# OmniTelco OS — roadmap integracji

Status dokumentu: plan architektoniczny; pozycje nie są oznaczone jako wdrożone bez kodu i testów.
Repozytorium: `mojealterego/Sms-gateway`; prace wyłącznie na `main`.

## Cel

Rozwinąć obecną bramkę SMS/Android/Jasmin/FreeSWITCH do platformy OmniTelco OS z trzema współistniejącymi modelami komercyjnymi, routingiem wielokanałowym, portfelem prepaid, integracją WhatsApp Turbo Notify, warstwą MCP oraz lokalnym, deterministycznym sandboxem opartym o `vercel-labs/emulate`.

Sandbox jest wyłącznie emulatorem API i stanu. Nie może wysyłać prawdziwych SMS-ów, inicjować rzeczywistych połączeń ani obciążać prawdziwych metod płatności. Produkcyjne operacje wykonują jawnie skonfigurowane drivery transportowe.

## Zasady architektoniczne — obowiązujące

1. Zachować istniejące kontrakty i działające ścieżki: Android SIM Gateway, Jasmin HTTP/SMPP oraz FreeSWITCH ESL. Nowe kanały wprowadzać przez interfejsy driverów, nie przez rozgałęzienia w endpointach.
2. Nie tworzyć drugiej tabeli `tenants`. Repozytorium ma już `tenants(id, name, status, created_at)`; model biznesowy należy dodać jako migrację rozszerzającą tę tabelę.
3. Nie traktować tabeli z pojedynczym `amount_pln` jako księgi double-entry. Portfel wymaga niezmiennego dziennika transakcji i zbilansowanych zapisów debet/kredyt, atomowych rezerwacji oraz idempotentnego rozliczenia/zwrotu.
4. Nie wykonywać failover po wyniku niejednoznacznym (timeout, zerwane połączenie po wysłaniu, nieznana odpowiedź operatora). Stan musi przejść do `UNKNOWN` i oczekiwać na uzgodnienie; ślepy fallback może wysłać duplikat i podwójnie obciążyć klienta.
5. PRIVATE oznacza brak marży/opłaty platformy, nie gwarantuje zerowego kosztu operatora, energii, internetu, sprzętu ani taryfy SIM. BYOS oznacza własne konta/numery/klucze klienta; abonament SaaS nie może przejmować kosztów dostawcy. PREPAID_WALLET rozlicza wyłącznie rzeczywiste, dozwolone koszty.
6. Sekrety providerów i MCP przechowywać wyłącznie po stronie backendu, szyfrowane w spoczynku. Nigdy nie umieszczać ich w `VITE_*`, logach, zdarzeniach ani danych emulatora.
7. Webhooki: weryfikacja podpisu na niezmienionym raw body, ograniczenie wieku/replay, idempotency key, trwały inbox, rotacja sekretów i redakcja logów.
8. Kanały WhatsApp muszą przestrzegać opt-in, szablonów i okien komunikacji właściwych dla używanego API/providerów. Nie zakładać, że dowolny komunikat biznesowy jest darmowy lub dozwolony.
9. AI disclosure, retencja 90 dni i `/forget` muszą być politykami per tenant z audytowalnym usuwaniem/anonimizacją. Wymogi prawne oceniać dla faktycznego zastosowania i daty wdrożenia; sam przełącznik nie zapewnia zgodności.
10. Każdy sandbox test ma jawny tryb `SANDBOX`, odrębne klucze i blokadę sieciową uniemożliwiającą wyjście do produkcyjnych hostów.

## Istniejące fundamenty (nie oznacza to ukończenia całej funkcji)

- `tenants`, `sms_messages`, `sms_parts_dlr`, `sms_outbound_outbox`, `webhook_outbox`, idempotency, zgody i historia zgód.
- Android Gateway z obsługą LOCAL/PRIVATE, multi-SIM, podpisanymi webhookami, inbox fencing i ochroną przed niepewnym ponowieniem.
- Jasmin HTTP i DLR, RabbitMQ publisher/consumer oraz FreeSWITCH ESL.
- Testowe PostgreSQL/RabbitMQ Compose i testy E2E; runtime E2E pozostaje niezaliczony do czasu uruchomienia.

## Etapy i bramki akceptacyjne

### O-00 — Utrwalenie bazowej bramki RabbitMQ (bieżąca bramka)
- [ ] Uruchomić pełny zestaw `pytest -m postgres_e2e` na jednorazowym PostgreSQL i RabbitMQ.
- [ ] Potwierdzić: niepoprawna koperta trafia do DLQ; błąd przed zatwierdzeniem claimu jest ponawiany; duplikat joba powoduje jedną wysyłkę; MO → MT → DLR kończy się poprawnym stanem.
- [ ] Zapisać wersje obrazów, logi testów bez sekretów i wynik komend. Nie deklarować PASS na podstawie statycznej kontroli kodu.

### O-01 — Kontrakty domenowe i tryby biznesowe
- [ ] Dodać enumy/kontrakty `PRIVATE`, `BYOS_SAAS`, `PREPAID_WALLET` oraz subskrypcji.
- [ ] Rozszerzyć istniejące `tenants` migracją `0011_...`; nie dodawać nowej tabeli tenants.
- [ ] Ustalić właściciela kosztu, limity, dozwolone drivery i politykę fallback dla każdego trybu.
- [ ] Testy migracji na pustej i istniejącej bazie, bez utraty danych.

### O-02 — Wallet i rozliczenia prepaid
- [ ] Zbudować księgę double-entry append-only w PLN (kwoty w groszach lub precyzyjnej jednostce całkowitej; bez arytmetyki float).
- [ ] Atomowa rezerwacja środków przed płatnym wysłaniem, idempotentne SETTLE po wyniku rozliczalnym i REFUND zgodnie z polityką DLR.
- [ ] Ochrona przed saldem ujemnym przez transakcję/lock konta; unikalne referencje operacji i unikalne rozliczenie wiadomości.
- [ ] Rozdzielić TOPUP przez Stripe od przychodu SaaS/subskrypcji i kosztów operatora.
- [ ] Testy współbieżności, replay webhooka, podwójnego DLR, częściowego DLR, UNKNOWN i rollbacku.

### O-03 — TransportDriver i routing omnichannel
- [ ] Wspólny kontrakt drivera: capabilities, estimate_cost, submit, normalize_status, health, idempotency support.
- [ ] Rejestr driverów: `whatsapp_turbonotify`, `android_sim`, `jasmin_smpp`, `twilio_compat`, a dla głosu osobny kontrakt.
- [ ] Polityka kaskady zależna od billing mode, zgód, dostępności, kosztu, priorytetu i ograniczeń tenantów.
- [ ] Failover wyłącznie po jednoznacznym odrzuceniu przed przyjęciem; UNKNOWN blokuje automatyczną wysyłkę alternatywną.
- [ ] Sticky sender, correlation ID i zunifikowane stany `queued/submitted/sent/delivered/read/failed/unknown`.
- [ ] Endpoint `POST /v2/omni/send` i endpointy statusu/webhooków dopiero po stabilizacji kontraktów.

### O-04 — WhatsApp Turbo Notify + MCP
- [ ] Zweryfikować oficjalne API, autoryzację, limity, webhooki, warunki użycia i rzeczywiste możliwości Turbo Notify; MCP nie zastępuje kontraktu API.
- [ ] Driver BYOS: klucz klienta szyfrowany per tenant, test połączenia, rotacja i odłączenie.
- [ ] Obsłużyć statusy, idempotencję, opt-in, template/window policy, CTA i reakcje tylko w zakresie faktycznie wspieranym przez API.
- [ ] DLP przed wysłaniem i przed przekazaniem kontekstu agentowi; allowlist narzędzi MCP, audyt wywołań, limity i izolacja tenantów.
- [ ] AI disclosure, retencja i `/forget` jako mierzalne procesy, nie tylko flagi.

### O-05 — Twilio/Stripe sandbox na vercel-labs/emulate
- [ ] Wydzielić `sandbox/` z przypiętą wersją pakietu i lockfile.
- [ ] Zweryfikować rzeczywiste API/komendy `emulate`, format `emulate.config.ts`, porty, lifecycle i obsługę custom `defineEmulator`; nie zakładać zgodności 1:1 bez testów kontraktowych.
- [ ] Emulatory Twilio Messages, Verify i Calls oraz Stripe Checkout/PaymentIntent/Webhook implementować tylko w zakresie potwierdzonym kontraktem emulatora.
- [ ] Własne deterministyczne emulatory Android SMS Gateway i Turbo Notify.
- [ ] Weryfikacja podpisów, replay, idempotency, błędów, opóźnień, rate limits i stanu; testy kontraktowe wspólne z driverami produkcyjnymi.
- [ ] Domyślna blokada egress; żadne prawdziwe numery, konta ani klucze produkcyjne.

### O-06 — Voice BYOS / operator / lokalny LTE
- [ ] Rozdzielić voice driver od SMS drivera i modelować statusy połączeń, billing seconds, recording consent i webhooki.
- [ ] Zintegrować istniejący FreeSWITCH ESL; następnie Kamailio/RTPEngine/coturn/SIP trunk według osobnych bramek.
- [ ] Adapter Asterisk `chan_quectel` i modemów EC25/EG25 jako opcjonalny lokalny driver; wykrywanie sprzętu, health, SIM slot, limity i awarie.
- [ ] Nie deklarować obsługi głosu przez Quectel bez testu konkretnego modemu/firmware, sterowników, kodeków, audio path i sieci operatora.
- [ ] Testy symulowane w CI, następnie testy sprzętowe i połączenia kontrolne w odizolowanym środowisku.

### O-07 — Omni API, agent AI i panel
- [ ] API kanałowe, polityki tenantów, historia kaskady i kosztów.
- [ ] MCP server z jawnie ograniczonymi narzędziami, autoryzacją per tenant, audytem i limitem kosztów.
- [ ] Panel BYOS, urządzeń, WhatsApp, wallet, subskrypcji, routingu i zdarzeń.
- [ ] UI stany Idle/Loading/Success/Empty/Error i bezpieczna obsługa konfliktów/ponowień.

### O-08 — Release i CI bez kosztów providerów
- [ ] Deterministyczny zestaw emulatorów; przypięte obrazy i zależności, bez zewnętrznych płatnych API.
- [ ] Testy unit/integration/E2E, migracje, concurrency, chaos (offline/timeout/5xx), security/SSRF/secret scanning.
- [ ] Metryki p50/p95/p99, pamięć, kolejki, opóźnienia webhooków, saldo i błędy transportów.
- [ ] CI może być lokalny/self-hosted; GitHub Actions nie jest wymaganym elementem.
- [ ] Release gate wymaga raportu testów i planu rollbacku migracji/kodu.

## Wymagania wejściowe do implementacji

Użytkownik zapowiedział dosłanie pozostałego kodu. Każdy kolejny fragment należy porównać z tym roadmapem, wykryć duplikaty i konflikty z istniejącymi kontraktami, a dopiero potem przenieść do implementacji. Nie tworzyć z góry pustych modułów ani placeholderów.

## Otwarte ryzyka

- Niepotwierdzona zgodność `vercel-labs/emulate` z każdym endpointem Twilio/Stripe i niepotwierdzone API custom emulatorów.
- Koszty operatora i wymagania regulacyjne nie znikają w modelu PRIVATE/BYOS.
- WhatsApp może wymagać szablonów, opt-in i ograniczeń czasowych; statusy read/edit/reactions zależą od API.
- Portfel prepaid wymaga poprawnej księgi, rozliczeń, polityki zwrotów, obsługi chargebacków i oceny obowiązków prawnych.
- Automatyczny fallback po wyniku UNKNOWN grozi duplikatem wiadomości i podwójnym kosztem.
- Asterisk/Quectel voice wymaga rzeczywistego sprzętu i potwierdzonego audio path; emulator nie dowodzi działania telefonii.
