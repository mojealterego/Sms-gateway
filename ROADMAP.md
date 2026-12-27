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


## Analiza dostarczonego zakresu 3.2–4.1 (2026-12-27)

Status: materiał przeanalizowany; nie jest jeszcze wdrożeniem ani podstawą do oznaczenia etapów O-01–O-06 jako PASS.

### Mapa integracji

| Dostarczony element | Docelowe miejsce | Decyzja integracyjna |
|---|---|---|
| 3.2 `billing.py` | `backend/app/billing/` lub istniejący serwis rozliczeń | Przepisać pod SQLAlchemy AsyncSession; najpierw kontrakt portfela i księgi double-entry. Nie kopiować modelu `wallet_ledger(amount_pln)`. |
| 3.3 `transports/base.py` | `backend/app/transports/` | Rozszerzyć kontrakt o capabilities, estimate_cost, submit, normalize_status, health, idempotency i rozróżnienie REJECTED/UNKNOWN. |
| 3.4 Android Dual-SIM | adapter istniejącego Android Gateway | Ponownie wykorzystać `gateway_devices`, `gateway_sims`, `number_pool`, podpisany webhook receiver i inbox. Nie dodawać równoległego `tenant_devices`. |
| 3.5 WhatsApp Turbo Notify | `backend/app/transports/whatsapp_turbonotify.py` | Nowy driver za wspólnym interfejsem; przed aktywacją potwierdzić API, webhooki, opt-in, szablony/okna, statusy i warunki dostawcy. DLP musi być testowane i nie może udawać kompletnego wykrywania danych wrażliwych regexem. |
| 3.6 Twilio / Emulate | `backend/app/transports/twilio_compat.py` + sandbox | Adapter warunkowy po testach kontraktowych. Nie deklarować zgodności 1:1 ani obsługi Verify/Calls, dopóki emulator i produkcyjne API nie przejdą wspólnego zestawu kontraktów. |
| 3.7 Omnichannel router | `backend/app/transports/router.py` | Nie przenosić obecnej kaskady wprost. Orkiestracja musi utworzyć trwały rekord/outbox przed dispatch, rezerwować koszt idempotentnie i blokować failover po UNKNOWN. |
| 3.8 Quectel/Asterisk | `backend/app/transports/voice_quectel.py`, `infra/asterisk-quectel/` | Opcjonalny driver głosowy; osobny kontrakt i billing CDR. Konfiguracja nie dowodzi działania sprzętu ani ścieżki audio. |
| 3.9 Omni routes | istniejący `backend/app/main.py` i routery | Dodać endpointy dopiero po stabilizacji serwisów. Zachować istniejące Depends, tenant scope, walidację URL, webhook security i wzorce transakcyjne. |
| 4.1 `.mcp.json` | konfiguracja developerska, nie sekret produkcyjny | Nie commitować rzeczywistych tokenów. Zdalny MCP Turbo Notify jest opcjonalny; dostęp ograniczyć per użytkownik/tenant i zakres narzędzi. Lokalny Emulate MCP uruchamiać w izolowanym sandboxie. |

### Potwierdzone kontrakty istniejącego repo

- Backend korzysta z SQLAlchemy `AsyncSession` i `text()`; przekazany `billing.py` używa interfejsu asyncpg Pool/Connection. Wymaga to adaptacji całej warstwy persystencji, a nie tylko zmiany importu.
- Istnieją `tenants`, `sms_messages`, `sms_parts_dlr`, `sms_outbound_outbox`, `api_idempotency`, `gateway_devices`, `gateway_sims`, `gateway_webhook_events`, `gateway_tenant_pricing` i `gateway_cost_ledger`.
- `gateway_cost_ledger` jest append-only, ma kwoty w mikro-PLN, referencję zewnętrzną UNIQUE i wpisy kosztu/obciążenia. Jest dziennikiem kosztowym, ale nie jest automatycznie pełną księgą sald prepaid ani księgą double-entry.
- Android Gateway już szyfruje poświadczenia urządzeń, weryfikuje podpis i timestamp webhooka, utrwala inbox i stosuje fencing prób. Nowy kod nie może omijać tych zabezpieczeń.
- Outbox ma stany `BLOCKED/PENDING/PUBLISHED/PROCESSING/SUBMITTED/FAILED/UNKNOWN`; worker już rozróżnia niejednoznaczny wynik. Nowy router musi używać tego przepływu, nie wysyłać bezpośrednio z endpointu.
- Repozytorium ma `voice_cdrs` i FreeSWITCH ESL. Quectel powinien być alternatywnym adapterem do istniejącej domeny voice, nie osobnym systemem CDR.

### Wymagane korekty przed implementacją

1. **Portfel i idempotencja:** blokada konta/wiersza i unikalny klucz operacji muszą być sprawdzone przed zmianą salda/rezerwacji. Cała rezerwacja, wpisy księgowe i stan wiadomości muszą zatwierdzać się w jednej transakcji. Retry nie może zwiększać rezerwacji.
2. **Księga:** osobny model kont i zbilansowanych zapisów debet/kredyt, append-only, kwoty całkowite w groszach/mikro-PLN, korekty przez odwrócenie/adjustment. Nie mieszać kosztu operatora, obciążenia klienta, doładowania i przychodu subskrypcyjnego.
3. **Stripe:** używać niezmienionego raw body; parsować wszystkie `v1` podpisy; egzekwować timestamp tolerance; obsłużyć rotację sekretów; utrwalać `event.id` w webhook inbox z UNIQUE i transakcyjnie przetwarzać zdarzenie. Walidować `livemode`, walutę, kwotę, status płatności i powiązanie tenant/customer/session. Kwota z webhooka nie może sama w sobie dowodzić opłacenia, jeśli obiekt nie jest właściwym zakończonym checkoutem.
4. **Sekrety:** brak domyślnego `whsec_emulate_dev_secret` w środowisku produkcyjnym. Brak fallbacku do znanych haseł/kluczy. Start produkcji ma kończyć się błędem przy braku sekretu.
5. **Rozliczenie DLR:** nie rozliczać UNKNOWN jako sukcesu ani zwrotu. DLR musi być monotoniczny i deduplikowany; statusy częściowe wymagają jawnej polityki proporcjonalnej. Rozliczenie/refund ma być dokładnie jednokrotne.
6. **Kaskada:** fallback tylko po jednoznacznym odrzuceniu przed przyjęciem przez dostawcę. Timeout, zerwane połączenie po submit i brak potwierdzenia oznaczają UNKNOWN; operator reconciliation może później rozstrzygnąć wynik.
7. **Android:** `Processed` jest stanem niejednoznacznym, nie błędem retry. Timeout po żądaniu nie może być automatycznie retryable. Slot wybierać stabilnym hashem, nie wbudowanym `hash()`; SIM i numer muszą pochodzić z tenant-scoped rejestru.
8. **SSRF i urządzenia:** rejestracja urządzenia wymaga walidacji endpointu (schemat, host/IP, DNS rebinding, prywatne zakresy, porty, redirecty), szyfrowania sekretu, limitów rozmiaru i audytu. Nie kopiować endpointów dostarczonych przez użytkownika bez polityki egress.
9. **Webhooki dostawców:** Stripe, Twilio, Android i Turbo Notify wymagają odrębnych weryfikatorów podpisów, timestamp/replay, trwałego inboxa, deduplikacji, tenant scoping, monotonicznych przejść statusu i redakcji danych w logach.
10. **AI/DLP:** regex jest tylko jedną warstwą detekcji. Dodać testy false-positive/false-negative, kontrolę prompt injection i danych wejściowych, allowlist narzędzi MCP oraz ręczny handoff jako stan procesu, nie tylko dopasowanie słowa.
11. **Voice:** nie używać SMS routera do połączeń. Osobne stany połączeń, CDR, rozliczanie czasu, zgody na nagrywanie i webhooki. Parametry ARI muszą być walidowane; sekrety nie mogą mieć wartości domyślnych produkcyjnych.
12. **MCP:** `.mcp.json` może zawierać tylko odwołania do zmiennych środowiskowych; tokeny nie trafiają do repo. Konfiguracja serwera MCP nie zastępuje backendowej autoryzacji i tenant isolation.

### Testy akceptacyjne do dodania

- Dwa równoległe reserve z tym samym reference: tylko jedna rezerwacja i jeden zestaw zapisów.
- Dwa równoległe reserve różnych wiadomości przy niewystarczającym saldzie: brak salda ujemnego i brak nadmiernej rezerwacji.
- Duplikat Stripe event, zły podpis, stary timestamp, wiele `v1`, niezgodna waluta, kwota, tenant/customer, `livemode` i event out-of-order.
- Stripe checkout: top-up księgowany dokładnie raz; subskrypcja nie może zostać aktywowana przez obcy lub nieopłacony event.
- DLR delivered/failed powtórzony i w odwrotnej kolejności; brak podwójnego settle/refund.
- Android: `Processed`, timeout po submit, utrata odpowiedzi, powtórny webhook i stabilny wybór SIM.
- Kaskada: failover po jednoznacznym reject; brak failover po UNKNOWN.
- SSRF: localhost, link-local, prywatne IPv4/IPv6, DNS rebinding, redirect do sieci prywatnej i nietypowe porty.
- Transporty: kontrakt wspólny dla Android, Jasmin, Twilio i Turbo Notify; deterministyczne emulatory offline/timeout/5xx.
- Voice: testy symulowane ARI oraz osobna bramka sprzętowa dla EC25/EG25.

### Status dostarczonych pozycji

- [x] Materiał 3.2–4.1 odebrany i przeanalizowany.
- [x] Zidentyfikowane konflikty z aktualną persystencją, ledgerem, Android Gateway i outbox.
- [ ] O-01: kontrakty i migracja modeli biznesowych — niezaimplementowane.
- [ ] O-02: prepaid double-entry i Stripe inbox — niezaimplementowane.
- [ ] O-03: wspólny transport driver i router — niezaimplementowane.
- [ ] O-04: Turbo Notify — niezaimplementowane.
- [ ] O-05: Twilio/Stripe emulator — niezaimplementowane.
- [ ] O-06: Quectel/Asterisk — niezaimplementowane.
- [ ] Testy runtime nowych funkcji — nieuruchomione.
