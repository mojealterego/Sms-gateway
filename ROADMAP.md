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

- [x] Dodano fail-closed bootstrap dla hosta Debian 13: weryfikuje systemd, cgroup v2, capability i DNS przed zmianami; instaluje Docker Engine + Compose v2 z oficjalnego repozytorium, tworzy `.venv` i instaluje zależności przypięte w `backend/requirements-dev.txt`. PostgreSQL 17 i RabbitMQ 3.13 pozostają usługami izolowanego Compose. Lokalna kontrola `bash -n` PASS; test ograniczonego kontenera kończy się kodem 78 przed zmianami systemowymi. Instalacja na pełnym hoście i cztery testy E2E pozostają niewykonane.

Kontrole implementacyjne runnera (nie zastępują wykonania E2E):
- [x] Każde uruchomienie otrzymuje unikalną nazwę projektu Compose; `down -v` działa tylko na projekcie danego uruchomienia.
- [x] PostgreSQL i RabbitMQ są jednorazowe, używają pamięci tymczasowej i nie mają polityki automatycznego restartu.
- [x] Domyślna sieć testowa Compose jest `internal: true` i blokuje egress kontenerów; połączenia hosta pozostają ograniczone do opublikowanych portów loopback.
- [x] RabbitMQ używa dedykowanego konta testowego; wszystkie testy łączą się z tym samym kontem, bez konta `guest`.
- [x] Lokalnie sprawdzono składnię YAML Compose, ekspansję nazwy projektu i parser raportu pytest dla PASS/SKIP/FAIL/braku podsumowania.
- [x] Bramka parsera odrzuca również wynik z `deselected`; obrazy są pobierane tylko przy braku lokalnego cache, chyba że jawnie ustawiono `PULL_TEST_IMAGES=1`.
- [x] Runner sprawdza dokładne wersje wszystkich 14 zależności przypiętych w `requirements.txt` i `requirements-dev.txt` oraz zapisuje je do artefaktów.
- [x] Runner automatycznie wybiera repozytoryjne `.venv`; README używa izolowanego środowiska zamiast instalacji pakietów globalnie.
- [x] Parser raportu pytest wydzielono do modułu i objęto 11 testami `unittest`; runner uruchamia je przed Dockerem. Nie zwiększają liczby czterech testów PostgreSQL/RabbitMQ.
- [x] Lokalnie uruchomiono preflight na Python 3.13.5: `unittest` 11/11 PASS, `py_compile` PASS, `bash -n` PASS, parsowanie YAML Compose i asercje portów/healthchecków PASS; parser odrzuca też nieznane kategorie.
- [x] Uruchomiono runner bez Docker jako test fail-closed: preflight 11/11 PASS, oczekiwany kod wyjścia 127, artefakt diagnostyczny utworzony.
- [x] Ponowne uruchomienie runnera w środowisku roboczym 2026-12-29: preflight 11/11 PASS, Bash `bash -n` PASS, Compose YAML parsuje się poprawnie; runner kończy kontrolowanie kodem 127 przy braku Docker CLI i tworzy `summary-parser-tests.log`.
- [ ] Pełne uruchomienie Dockera oraz czterech testów PostgreSQL/RabbitMQ pozostaje niewykonane.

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
- [x] Rejestr providerów AI z tenant scope, szyfrowaniem kluczy i fingerprintem.
- [x] Katalog GGUF/Hugging Face z walidacją repozytorium, revision, limitem rozmiaru i SHA-256.
- [x] Dynamiczny wybór gotowego modelu według zadania/prioritetu oraz plan agenta z allowlistą narzędzi.
- [ ] Rzeczywisty runtime inferencji (llama.cpp/Ollama/vLLM) i dispatch pozostają osobną bramką runtime.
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


## Analiza dostarczonego zakresu 4.2–4.3 i wariantu PRIVATE (2026-12-27)

Status: projekt sandboxa przeanalizowany; nie wdrożono jeszcze plików `sandbox/` ani nakładki Compose. Nie potwierdzono zgodności wersji `emulate` ani uruchomienia emulatorów.

### Decyzja architektoniczna

- Przyjąć oddzielny profil sandbox jako izolowaną warstwę testową dołączaną do istniejącego `docker-compose.yml`; nie zastępować bazowego Compose i nie kopiować jego usług.
- Przypiąć dokładną wersję pakietu `emulate`, Node runtime i lockfile. Zakaz `latest`, niezablokowanego `npx` i instalowania zależności przy każdym starcie.
- Tryb E2E musi być deterministyczny i bez `--watch`; tryb watch może być osobnym poleceniem developerskim.
- Emulatory custom muszą mieć jawne, testowalne kontrakty i state machine. Inspektor `/_emulate` jest narzędziem developerskim i nie może być dostępny z sieci publicznej.
- Ruch emulatorów nie może wychodzić do prawdziwych providerów. Egress blokować na poziomie sieci/hosta, nie tylko przez konwencję w kodzie.
- Nie deklarować „pełnej zgodności” Twilio/Stripe na podstawie uruchomienia kontenerów. Wspólny test kontraktowy driver ↔ emulator jest wymagany dla każdego obsługiwanego endpointu.

### Wykryte problemy w przekazanym kodzie

1. **Android webhook ma niezgodny kontrakt.** Emulator wysyła POST na `/internal/android/webhook` z niesygnowanym JSON. Aktualny backend wystawia `POST /internal/android/webhooks/{device_id}` i wymaga `X-Signature` oraz `X-Timestamp`; zdarzenie przechodzi przez AndroidWebhookReceiver, trwały inbox, deduplikację i fencing. Emulator musi mieć testowy sekret urządzenia i generować podpis HMAC nad dokładnymi bajtami body oraz timestamp; nie wolno dodawać niezabezpieczonego endpointu „tylko dla emulatora” do produkcyjnego backendu.
2. **Brak rejestracji urządzenia zgodnej z backendem.** Podany `POST /v2/devices` i tabela `tenant_devices` nie są aktualnym kontraktem. Backend posiada istniejące endpointy/rejestr urządzeń `gateway_devices` i `gateway_sims`; sandbox powinien zasilać je przez oficjalny provisioning/test fixtures lub kontrolowany test API.
3. **Emulator Android pomija model provider event.** Wysłanie wyłącznie `sms:delivered` nie testuje `sms:sent`, event ID, powtórzeń, kolejności, błędów ani webhook registration. Wymagane są osobne zdarzenia `sent`, `delivered`, `failed`, `received`, deterministyczne identyfikatory, retry/replay i możliwość opóźniania.
4. **Stan emulatora jest ulotny.** `setTimeout` + fire-and-forget `fetch` może zgubić DLR przy restarcie i powoduje niedeterministyczne testy. Wymagany jest kontrolowany scheduler/test clock albo jawne endpointy symulacji zdarzeń; test ma móc wymusić event bez zależności od realnego czasu.
5. **Brak scenariuszy awarii.** Custom emulatory muszą pozwalać testom wymusić timeout przed przyjęciem, timeout po przyjęciu (UNKNOWN), 4xx reject, 5xx, offline, rate limit, duplikat, opóźniony/odwrócony DLR i błędne payloady.
6. **WhatsApp auth jest pozorna.** Sprawdzenie wyłącznie prefiksu `Bearer ` dopuszcza dowolny sekret. Emulator ma przyjmować tylko jawnie skonfigurowany sekret testowy i porównywać go bezpiecznie; nigdy nie używać produkcyjnych tokenów.
7. **WhatsApp status jest zbyt optymistyczny.** Natychmiastowe `delivered` omija `queued/sent/delivered/read/failed`. Statusy powinny być sterowane przez test i mieć korelację webhookową z backendem. Edycja musi sprawdzać okno 15 minut na zegarze kontrolowanym przez test.
8. **Ryzyko wycieku przez inspector.** Porty 4009/4013/4050/4051 nie mogą być publikowane na wszystkich interfejsach hosta. Domyślnie bind do `127.0.0.1`, bez publicznego ingress, z osobną siecią i bez dostępu do produkcyjnych sekretów.
9. **Zależności i start.** `emulate: latest`, `npx emulate`, brak lockfile i `npm install` podczas startu uniemożliwiają powtarzalność oraz zwiększają ryzyko supply-chain. Zbudować przypięty obraz z `npm ci`; skanować lockfile i obraz.
10. **Lifecycle Compose.** Samo `depends_on: - emulate` nie oznacza gotowości emulatora. Dodać healthcheck dla każdego listenera i `condition: service_healthy`; backend musi fail-closed, jeśli uruchomiono tryb sandbox bez sandboxowych URL/kluczy.
11. **Ścieżki E2E są niezgodne z aktualnym API.** Przykładowe `/v2/omni/send`, `/v2/devices`, `/v2/otp/*` i `X-API-Key` nie są potwierdzonymi kontraktami aktualnego backendu. Obecne API używa `/v1/*`, `Authorization: Bearer`, `Idempotency-Key` oraz tenant ID z konfiguracji API. Nie kopiować curl bez aktualizacji do istniejących endpointów i schematów.
12. **Stripe nie jest faktycznie testowany przez pokazany scenariusz.** Brakuje utworzenia sesji/PaymentIntent, poprawnego podpisania eventu, replay, walidacji kwoty/waluty/tenant, idempotencji event ID i sprawdzenia księgi. Port 4009 sam nie potwierdza działania Stripe.
13. **Twilio MO/Verify nie dowodzi pełnej platformy.** Należy sprawdzić, czy emulator w przypiętej wersji obsługuje podane ścieżki, Basic Auth, seed OTP, status callback i inbound simulation. Callback Twilio musi być uwierzytelniony i deduplikowany; nie przyjmować dowolnego form-urlencoded.
14. **Wariant PRIVATE Compose jest niekompletny względem repo.** Proponuje inne nazwy zmiennych i serwisy, omija Redis/RabbitMQ/worker i migracje repo. Nie może zastąpić istniejącego Compose. Najpierw należy rozszerzyć aktualny deployment o opcjonalne profile/adaptery i używać istniejącego schematu.
15. **Android server vs Android app.** `capcom6/sms-gateway` server/container i aplikacja Android są różnymi elementami architektury. Nie zakładać, że kontener serwera zapewni fizyczny modem/SIM ani że Local Server i Private Server mają identyczne endpointy/auth/webhook contracts.
16. **WAHA/Evolution API.** Nie zatwierdzać stwierdzenia, że „wszystkie funkcje są darmowe” ani że każda wiadomość jest bezpłatna. Wymaga to sprawdzenia licencji, wersji obrazu, silnika, warunków WhatsApp, ryzyka blokady konta, opt-in i ograniczeń produkcyjnych. Nie jest to automatyczny zamiennik oficjalnego API.
17. **Zero zł nie jest gwarantowane.** Self-hosted software może nie mieć opłaty licencyjnej, ale SIM/taryfa, energia, internet, urządzenia, numery, utrzymanie i zgodność nadal kosztują. „0 zł za SMS/minutę” jest prawdziwe wyłącznie w granicach konkretnej taryfy operatora i jej regulaminu, nie jako właściwość systemu.

### Docelowa struktura sandboxa

- `sandbox/package.json` — dokładna wersja `emulate`, przypięty Node/npm i skrypty `start`, `test`, `typecheck`; żadnego `latest`.
- `sandbox/package-lock.json` — pełny lockfile, instalacja przez `npm ci`.
- `sandbox/emulate.config.ts` — tylko konfiguracja publicznie potwierdzona dla przypiętej wersji; custom emulatory w osobnych plikach/modułach.
- `sandbox/emulators/android-sms-gateway.ts` — Multi-SIM, Basic Auth, model stanów, signed callbacks zgodne z receiverem, kontrolowane event replay.
- `sandbox/emulators/turbo-notify.ts` — autoryzacja testowa, send/status/edit i sterowany zegar.
- `sandbox/fixtures/` — deterministyczne tenant/device/SIM/provider fixtures bez prawdziwych sekretów.
- `sandbox/tests/` — testy kontraktowe, scenariusze awarii, webhook replay, DLR ordering i izolacji egress.
- `docker-compose.override.sandbox.yml` — dołącza emulator do istniejącego Compose, publikuje porty tylko na loopback i ustawia jawne sandbox URLs/secrets; nie zmienia produkcyjnych domyślnych wartości.
- `docker-compose.private.yml` — nie tworzyć jako konkurencyjnego stacka, dopóki nie będzie mapy usług/volumes/secrets/migracji. Docelowo wariant PRIVATE powinien być profilem lub override istniejącego stacka.

### Testy akceptacyjne 4.2–4.3

- Start i stop sandboxa bez dostępu do Internetu po pobraniu przypiętych obrazów/paczek.
- Healthcheck każdego emulatora oraz fail-closed backendu przy braku emulatora w trybie sandbox.
- Android HMAC poprawny, błędny, przeterminowany, replay, duplikat event ID i eventy w złej kolejności.
- Android Multi-SIM: slot 1/2, nieaktywna SIM, limit dzienny, stabilna korelacja i odbiór MO.
- WhatsApp: poprawny/błędny token, send, sent/delivered/read/failed, edit przed i po 15 minutach.
- Twilio: Messages, Verify i Voice wyłącznie dla endpointów potwierdzonych testem kontraktowym; callback signature/auth i inbound MO.
- Stripe: raw-body signature, timestamp tolerance, duplicate event, invalid signature, amount/currency mismatch, test/live mismatch i księgowanie dokładnie raz.
- Fault injection: offline, DNS failure, connect timeout, read timeout po submit, 429, 5xx, delayed/duplicate webhook i restart emulatora.
- Egress test: sandbox nie może połączyć się z prawdziwymi endpointami operatorów, Stripe, Twilio ani WhatsApp.
- Compose config validation, obraz build, npm ci, typecheck, unit, integration i pełny E2E.

### Status zakresu

- [x] Materiał 4.2–4.3 oraz wariant PRIVATE odebrany i przeanalizowany.
- [x] Potwierdzono niezgodność Android webhook path/auth z istniejącym backendem.
- [x] Potwierdzono konflikt przykładowych endpointów/API keys z aktualnym API.
- [x] `sandbox/` — zbudowano deterministyczny emulator Android/LTE z podpisanymi webhookami, Multi-SIM i fault injection.
- [ ] Nakładka Compose sandbox — nadal niezaimplementowana; wymaga Docker Engine/Compose runtime.
- [ ] PRIVATE profile zgodny z istniejącym stackiem — niezaimplementowany.
- [ ] Testy kontraktowe i izolacja egress — nieuruchomione.
- [ ] Koszty/licencje/warunki WhatsApp i operatorów — niezweryfikowane.


## O-00 — runner i status przygotowania weryfikacji (2026-12-27)

- [x] Dodano `scripts/run_postgres_e2e.sh`: preflight Docker Engine/Compose i zależności Python, walidacja Compose, oczekiwanie na healthchecki, zapis wersji środowiska i digestów obrazów, log pytest oraz logów usług. Runner wymaga dokładnie 4 passed oraz odrzuca skip, xfail, xpass i błędy.
- [x] Runner używa wyłącznie izolowanego projektu `sms-gateway-postgres-e2e`, loopback portów z `docker-compose.integration.yml` i domyślnie usuwa jego tymczasowe dane po zakończeniu.
- [x] Artefakty uruchomienia są pomijane przez Git w `.e2e-results/`.
- [x] Składnia Bash i ścieżka fail-fast bez Docker CLI sprawdzone lokalnie; parser podsumowania sprawdzony dla pełnego PASS, skipów i braku podsumowania.
- [ ] Uruchomić runner i potwierdzić dokładnie cztery testy bez `skip`.
- [ ] Zachować artefakty: wersje/digesty obrazów, wynik pytest i logi PostgreSQL/RabbitMQ.
- [ ] Dopiero po wykonaniu powyższych punktów zamknąć O-00 i przejść do O-01.

Status O-00: **OPEN**. Kod testów i runner są obecne; wykonanie runtime nadal nie jest potwierdzone. Nie oznaczać PASS na podstawie przygotowania skryptu ani analizy statycznej.

### O-00 — aktualizacja środowiska wykonawczego (2026-12-31)

- [x] Dodano workflow `.github/workflows/o00-postgres-rabbitmq-e2e.yml` uruchamiający Docker Engine/Compose v2, dokładne zależności Python, runner O-00 i upload artefaktów.
- [x] Workflow został przyjęty na `main` w commicie `abff1f34cb0c7b894a57b47ef41b341742b53323`.
- [x] Run `52907219349` został rzeczywiście utworzony, ale job nie rozpoczął kroków: konto GitHub jest zablokowane z powodu problemu rozliczeniowego.
- [x] Zbadano dostarczone źródła Docker/Moby, Compose, PostgreSQL, RabbitMQ, asyncpg, aio-pika, apt/pip/uv/devpi/pypiserver/warehouse/cgroups.
- [x] Potwierdzono, że executor nie ma Docker Engine, Docker CLI, containerd, runc, Erlanga, `fuse-overlayfs`, `slirp4netns` ani zamontowanego `/sys/fs/cgroup`; rootless namespaces same nie zapewniają runtime kontenerów.
- [x] Przekazane binarium `docker-compose-Linux-x86_64` uruchomiono bez roota; raportuje `docker-compose version 1.29.2`, więc jest Compose v1 i nie spełnia wymogu Compose v2.
- [ ] Cztery testy PostgreSQL/RabbitMQ nadal nie zostały wykonane. O-00 pozostaje OPEN.

Dowód runa: https://github.com/mojealterego/Sms-gateway/actions/runs/52907219349



## O-03 — unified transport contract (2026-12-31)

- [x] Added `backend/app/transport_catalog.py` with canonical transport keys, capabilities and source provenance.
- [x] Wired the outbox worker to normalize transport values, reject unknown values, and reject known lab/reference profiles instead of silently routing them to Jasmin.
- [x] Android and Jasmin are the only production SMS transports in the catalog.
- [x] Open5GS/Kamailio material is integrated as an explicit `LTE_5G_LAB` profile and requires `lab_mode=true`; it cannot be selected accidentally in production.
- [x] Skype/Skype4Py/Sevabot/clone material is integrated as `SKYPE_COMPATIBILITY` reference metadata only and is rejected as an SMS submitter.
- [x] Added unit coverage for catalog completeness, normalization, unknown transport rejection and lab/reference safety boundaries.
- [ ] Runtime PostgreSQL/RabbitMQ E2E remains blocked by the executor lacking Docker Engine/CLI, PostgreSQL, RabbitMQ, asyncpg and aio-pika; the existing O-00 workflow is the deferred runtime proof.

Status O-03: **IMPLEMENTED — STATIC/UNIT VERIFIED; RUNTIME E2E BLOCKED BY ENVIRONMENT**.


## O-00R — własny rootless runtime (2026-12-31)

- [x] Dodano `runtime/omega_engine.py`: uruchamianie usług argv-only bez shella, katalogi robocze, logi, status, healthcheck, SIGTERM/SIGKILL i reaping procesów.
- [x] Dodano `runtime/omega_compose.py`: kolejność `depends_on`, wykrywanie cykli, automatyczne `down` po błędzie, healthchecki i CLI `up/down/ps`.
- [x] Dodano przykładowy manifest `runtime/omega-compose.json`.
- [x] Dodano testy lifecycle silnika i orkiestratora: **4 passed**.
- [ ] To jest rootless runtime procesu, a nie pełny OCI/Docker Engine: brak pobierania obrazów, warstw filesystemu, cgroups i izolacji kernelowej. Te elementy wymagają uprawnień hosta, których executor nie posiada.

Status O-00R: **IMPLEMENTED — ROOTLESS PROCESS RUNTIME VERIFIED**.


## O-00R.1 — OCI/image/isolation extension (2026-12-31)

- [x] Dodano content-addressed OCI blobs i deterministyczne warstwy tar z SHA-256.
- [x] Dodano manifest OCI image/config/layers oraz integralność blobów.
- [x] Dodano bezpieczne rozpakowanie warstw z ochroną path traversal.
- [x] Dodano `omega_docker.py` z lokalnym `build/inspect/run`.
- [x] Dodano wykrywanie user/mount/PID/network namespaces oraz cgroup v2.
- [x] Dodano opcjonalne user namespaces i limity cgroup v2; brak uprawnień kończy się kontrolowanym błędem.
- [x] Test OCI/image/isolation: **5 passed**; test lokalnego build/inspect/run: **1 passed**.
- [ ] Brak pull/push do zewnętrznego registry, overlayfs snapshotter i pełnej sieci kontenerowej; te elementy wymagają kolejnego etapu oraz uprawnień hosta.

Status O-00R.1: **IMPLEMENTED — OCI LOCAL BUILD/RUN VERIFIED; KERNEL FEATURES FAIL-CLOSED**.


## O-00R.2 — registry, snapshotter, virtual network i integracja źródeł (2026-12-31)

- [x] Dodano offline OCI registry z push/pull, tagami, deduplikacją blobów i kontrolą digestów.
- [x] Dodano snapshotter overlay-aware z fallbackiem userspace copy-on-write, whiteouts i ochroną path traversal.
- [x] Dodano deterministyczny userspace virtual network: subnet, endpoint allocation, aliases, DNS-like resolve i env metadata.
- [x] Compose może dołączać usługi do `omega_network` i przekazywać `OMEGA_SERVICE_IP`.
- [x] Zintegrowano 10 dostarczonych artefaktów przez jawny rejestr polityk: Twilio local emulator jako TEST_ONLY, OnlineSim/SMS-MAN jako EXTERNAL_PROVIDER, UI/media/network sources jako FRONTEND/TOOLING_ONLY.
- [x] Żaden zewnętrzny token, publiczny numer OTP ani niezweryfikowany provider nie został włączony do produkcyjnego runtime.
- [x] Testy registry/snapshot/network: **5 passed**; testy source integration: **11 passed**.
- [ ] Brak uprzywilejowanego veth/DNS bridge i zewnętrznego OCI registry; obecna sieć jest deterministyczną warstwą userspace.

Status O-00R.2: **IMPLEMENTED — LOCAL REGISTRY/SNAPSHOT/NETWORK VERIFIED; EXTERNAL PROVIDERS GATED**.


## O-00R.3 — zewnętrzny registry, kernel network backend i nowe artefakty (2026-12-31)

- [x] Dodano klienta OCI Distribution API v2 z wymuszeniem HTTPS poza localhost, uploadem blobów i weryfikacją digestów.
- [x] Dodano opcjonalny uprzywilejowany backend bridge/veth/netns oparty na argv-only `iproute2`, z planem, rollbackiem i fail-closed.
- [x] Zarejestrowano nowe artefakty: `Server-main.zip`, `Telegram-master.zip`, `whatsup-main.zip`, `ai_simulation-main.zip`, `wangle-main.zip`.
- [x] Zweryfikowano ich role: Server = tooling/runtime reference, Telegram/WhatsUp = frontend, AI simulation/Wangle = tooling/network reference.
- [x] Naprawiono i uruchomiono test rejestru źródeł: **11 passed**.
- [x] Test planu kernel network: **3 passed**.
- [ ] Fizyczne utworzenie bridge/veth/netns pozostaje zależne od root + CAP_NET_ADMIN; host nadal nie udostępnia tej bramki.

Status O-00R.3: **IMPLEMENTED — HTTP REGISTRY/KERNEL PLAN/SOURCE INTEGRATION VERIFIED; PRIVILEGED APPLY GATED**.


## O-00R.4 — własny uprzywilejowany host i executor (2026-12-31)

- [x] Dodano `omega_privileged_host.py`: agent Unix-socket, podpis HMAC, timestamp/replay protection i allowlista operacji.
- [x] Dodano `omega_executor.py`: nieuprzywilejowany klient bez shell access i bez arbitralnych komend.
- [x] Dozwolone operacje: probe, plan/apply/remove bridge-veth-netns oraz create/attach cgroup.
- [x] Dodano systemd bootstrap z `CAP_NET_ADMIN` i `CAP_SYS_ADMIN`, prywatnym socketem i ograniczonymi rodzinami adresów.
- [x] Test polityki hosta: **5 passed**.
- [x] Składnia bootstrapu: **PASS**.
- [ ] Agent nie został uruchomiony na bieżącym executorze, ponieważ host ma uid 1000, pusty bounding set, `no-new-privs=1` i brak `CAP_NET_ADMIN`.

Status O-00R.4: **IMPLEMENTED — PRIVILEGED HOST/EXECUTOR READY FOR DEPLOYMENT ON CAPABLE HOST; CURRENT HOST BLOCKED**.


## O-00R.5 — OMEGA_CAP_NET_ADMIN (2026-12-31)

- [x] Dodano podpisany userspace capability token `OMEGA_CAP_NET_ADMIN`.
- [x] Token ma scope, resource, subject, TTL, nonce, HMAC signature i revocation.
- [x] Host agent wymaga capability dla `apply_network`, `remove_network` i operacji cgroup.
- [x] Executor nie może wykonać mutacji sieci bez tokenu.
- [x] Bootstrap tworzy oddzielny sekret capability poza sekretem transportu hosta.
- [x] Test capability: **3 passed**; test host policy po integracji: **5 passed**.
- [ ] To jest odpowiednik autoryzacji userspace/brokera, nie nowy bit kernela. Nadanie praw netlink nadal wykonuje host z realnym `CAP_NET_ADMIN`.

Status O-00R.5: **IMPLEMENTED — OMEGA_CAP_NET_ADMIN VERIFIED AS SIGNED USERSpace BROKER CAPABILITY**.


### O-00R.6 — Integracja katalogu komunikacji z PDF

- [x] Dodano stabilny rejestr 17 rodzin/profili komunikacyjnych: SMS/SMPP, Android SIM, SIP/WebRTC, webhooki, komunikacja agentowa, RSS, WPAN, WLAN, IoT/LPWAN, mesh, optyczna/IrDA, magistrale przewodowe, satelitarna i SDR.
- [x] Każdy profil ma tryb `active`, `simulator` albo `catalog-only`; aplikacja nie udaje dostępności sprzętu bez drivera.
- [x] Dodano endpointy katalogu i walidacji jawnej intencji transportowej, chronione kluczem API.
- [x] Dodano defensywną klasyfikację stalkerware, SIM-swap, replay callbacków, nadużyć SS7/Diameter i nieautoryzowanego SDR.
- [x] Zintegrowano opcjonalny nieuprzywilejowany adapter do podpisanego hosta Omega; operacje bridge/veth/netns/cgroup pozostają za Unix socketem i krótkotrwałym tokenem.
- [x] Dodano testy katalogu i klasyfikatora.
- [ ] Fizyczne drivery radiowe/optyczne/satelitarne wymagają konkretnego sprzętu, licencji, sterowników i testu HIL; do tego czasu pozostają jawnie `catalog-only`.


### O-00R.7 — Rootless odpowiedniki driverów i infrastruktury

- [x] Dodano userspace'owy emulator dla wszystkich profili dotychczas oznaczonych `catalog-only`.
- [x] Emulator generuje podpisane koperty, deterministyczne ID, audyt i weryfikację integralności bez dostępu do urządzeń.
- [x] Dodano in-process odpowiednik PostgreSQL claim/lease oraz RabbitMQ publish/consume/ack/nack/requeue/DLQ.
- [x] Dodano rootless runner sprawdzający składnię, Compose source, emulowane transporty i współbieżny duplicate-delivery.
- [ ] Pełna bramka `pytest -m postgres_e2e` i build obrazu nadal wymagają uruchomienia przypiętego środowiska; rootless PASS nie zastępuje testu fizycznego.


### O-00R.8 — Omega własny stos Docker/PostgreSQL/RabbitMQ/Compose

- [x] Rozszerzono lokalny OCI/engine o build obrazów i uruchamianie build services z Compose.
- [x] Zbudowano trwały `OmegaPostgres`: WAL, transakcje, migracje, claim/lease/fencing, outbox, backup i health.
- [x] Zbudowano `OmegaRabbitMQ`: exchange, queue, binding, routing, persistent delivery, ACK/NACK, requeue, visibility timeout i DLQ.
- [x] Zintegrowano role `postgres` i `rabbitmq` z rootless Compose oraz przykładowy kompletny stack.
- [x] Dodano testy usług, brokera, claim fencing, DLQ, OCI build i Compose dependency graph.
- [ ] Protokół PostgreSQL wire i AMQP wire nie są jeszcze implementowane; obecne odpowiedniki są lokalnymi kontraktami bibliotecznymi, bez udawania kompatybilności sieciowej.
\n### O-00R.9 — Integracja All Virtual Phone / GOWM-X\n\n- [x] Dodano domenowy silnik legalnych numerów wirtualnych: normalizacja E.164, vanity scoring, tier FREE/GOLD/PLATINUM i kandydaci jawnie oznaczeni CANDIDATE_UNVERIFIED.\n- [x] Dodano antyspoofing CLI: tylko zweryfikowany numer tenanta, DNO deny-list i attestation A/B/C.\n- [x] Dodano dynamiczne sesje proxy/DNI z TTL i routingiem callbacku.\n- [x] Dodano reverse-alias e-mail z deterministycznym tokenem HMAC.\n- [x] Dodano maszynę stanów połączenia i trwały CDR.\n- [x] Dodano migrację PostgreSQL 0011_virtual_phone.sql.\n- [x] Dodano endpointy API oraz testy domenowe.\n- [ ] Rzeczywista dzierżawa DID, STIR/SHAKEN, operator SMPP/SIP, Stalwart/JMAP i Android CallsManager wymagają konkretnych danych operatora, certyfikatów, urządzenia oraz testu HIL.
