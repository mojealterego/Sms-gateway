# PL Telco Gateway

## CISZA Ω bridge

`backend/app/cisza_bridge.py` provides an opaque ciphertext handoff boundary for
the supplied complete SimpleX source archive. The source manifest is integrated,
but the SMS service does not embed the Android/native build and does not claim an
APK until a real build produces it. Plaintext is never stored; delivery requires
an authenticated CISZA/SimpleX runtime adapter.

## AI Control Plane

Panel `AI / GGUF / Routing` pozwala zarejestrować klucze providerów, katalogować
pliki GGUF z Hugging Face, pobrać je z kontrolą SHA-256 oraz wybrać model przez
tenant-scoped dynamiczny routing. Klucze są szyfrowane po stronie backendu.
Szczegóły: [docs/AI_CONTROL_PLANE.md](docs/AI_CONTROL_PLANE.md).

Własna aplikacja SMS 2-way + DLR + pula numerów +48 (Sticky Sender) oraz baza pod telefonię SIP/WebRTC. Projekt odwzorowuje Model A2 z dokumentacji i jest obecnie szkieletem MVP / środowiskiem symulacyjnym, a nie gotową produkcyjną centralą telekomunikacyjną.

## Stan implementacji

| Obszar | Stan |
|---|---|
| REST API FastAPI i panel React | podstawowe ekrany i endpointy |
| PostgreSQL: pula numerów, sticky routes, SMS, DLR, CDR, zgody | schemat i podstawowe operacje |
| Kalkulator GSM-7/UCS-2 | zaimplementowany |
| Idempotency-Key, HMAC callback, rate limit i budżet | podstawowa implementacja |
| STOP / opt-out | STOP, STOP ALL, UNSUBSCRIBE |
| Jasmin | adapter HTTP i symulator; asynchroniczna kolejka SMS + DLR; bez potwierdzonego połączenia SMPP operatora |
| Kamailio / coturn / FreeSWITCH | pliki konfiguracyjne wymagające dopasowania |
| RTPEngine i pełna terminacja WebRTC | nie są jeszcze wdrożone w Compose |
| Webhook outbox | trwały outbox, podpis HMAC, HTTPS, ponowienia z limitem i redakcja logów |
| Administracja pulą numerów i kontami SIP | kolejny etap |
| Multi-tenant auth | pojedynczy klucz API przypięty do tenant ID z konfiguracji |
| Dual-Carrier HA, Prometheus/Grafana, failover | etap planowany, nieukończony |

**Ważne:** JASMIN_MODE=simulator i FREESWITCH_MODE=simulator są wartościami domyślnymi. Symulator nie wysyła SMS do sieci komórkowej i nie zestawia prawdziwych połączeń telefonicznych.

## Uruchomienie lokalnego środowiska

Wymagane: Docker Engine z Compose v2.

1. Skopiuj plik .env.example do .env.
2. W pliku .env ustaw silne, unikalne wartości dla PostgreSQL, Redis, RabbitMQ, API, callback HMAC, SIP JWT, TURN i FreeSWITCH. Nie używaj wartości przykładowych.
3. Upewnij się, że REDIS_URL zawiera to samo hasło co REDIS_PASSWORD, a DATABASE_URL używa sterownika postgresql+asyncpg.
5. Uruchom polecenie:

    docker compose up --build

Panel: http://localhost:8080  
API: http://localhost:8000  
Dokumentacja API: http://localhost:8000/docs

Usługi PostgreSQL, Redis, RabbitMQ oraz porty administracyjne Jasmin są przeznaczone do lokalnego środowiska. Nie wystawiaj portów administracyjnych do publicznego Internetu.

## Pula numerów

Baza startuje bez numerów operatora. To zamierzone: aplikacja nie może wymyślać numerów ani oznaczać ich jako należących do operatora. Przed wysyłką trzeba dodać do tabeli number_pool rzeczywisty numer dzierżawiony lub własny, potwierdzony dokumentem operatora, dla właściwego tenanta; należy nadać tylko te capability, które operator faktycznie aktywował.

Wysyłka bez aktywnego numeru SMS MT zakończy się odpowiedzią 503. Połączenia wychodzące wymagają dodatkowo verified_at oraz voice_out=true.

Limit `daily_sms_cap` jest liczony w segmentach SMS, a nie w samych żądaniach. Rezerwacja jest atomowa w PostgreSQL: licznik `daily_sms_sent` oraz `last_reset_date` aktualizują się w tej samej transakcji co przypisanie numeru i utworzenie rekordu wiadomości. Licznik zeruje się leniwie przy pierwszej rezerwacji numeru w nowym dniu według `CURRENT_DATE` bazy. Próby zakończone później błędem dostawcy lub bezpiecznikiem antyfraudowym pozostają policzone jako wykorzystana próba/segment; nie są automatycznie zwracane do puli.

Dla istniejącej bazy wykonaj po backupie migrację `0003_number_pool_counters.sql`:

    docker compose exec -T postgres sh -lc 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/migrations/0003_number_pool_counters.sql

Migracja odtwarza bieżące zużycie z `SUM(sms_messages.parts_count) dla direction='MT'`, zamiast zerować już wykorzystany limit. Nowe instalacje otrzymują wymagane kolumny bezpośrednio z `db/init.sql`.


## Asynchroniczna wysyłka SMS

\`POST /v1/sms/send\` zapisuje wiadomość, rezerwację numeru, klucz idempotencji i rekord \`sms_outbound_outbox\` w PostgreSQL. Po przejściu limitów antyfraudowych rekord zmienia stan z \`BLOCKED\` na \`PENDING\`. Osobny publisher publikuje wyłącznie identyfikator wiadomości do trwałej kolejki RabbitMQ \`sms.outbound\`; wiadomość AMQP ma delivery mode \`PERSISTENT\`, a publisher confirms są włączone. Błędne koperty z kolejki trafiają do \`sms.outbound.dlq\`.

API zwraca \`status=QUEUED\`. Aktualny stan należy odczytywać przez \`GET /v1/sms/{message_id}\` i zdarzenia WebSocket \`sms.status\`. Worker odczytuje treść i numer źródłowy z PostgreSQL, a nie z wiadomości AMQP. Nie inkrementuje ponownie \`daily_sms_sent\`: rezerwacja segmentów została już wykonana atomowo przez \`select_sender()\` w transakcji przyjęcia żądania.

Worker zapisuje stan \`PROCESSING\` przed wywołaniem Jasmin. To świadomy wybór bezpieczeństwa: po niejednoznacznym timeout/awarii nie ponawia automatycznie wysyłki, bo API Jasmin nie zapewnia tu potwierdzonej idempotencji dostawcy. Wynik może zostać oznaczony jako \`UNKNOWN\` i wymagać sprawdzenia po stronie operatora. Awaria po przyjęciu SMS przez Jasmin, ale przed zatwierdzeniem identyfikatora DLR w PostgreSQL, również jest traktowana jako niejednoznaczna — bez automatycznego duplikowania SMS.

Dla istniejącej bazy wykonaj backup i sprawdź, czy migracje 0002, 0003 i 0004 zostały już zastosowane. Brakujące migracje uruchom w kolejności numerów; następnie zastosuj 0005 (outbox), 0006 (dowody wycofania zgód) i 0007 (backfill dotychczasowych zgód i niezmienna historia) oraz 0008 (stan inicjacji połączeń Voice):

    docker compose exec -T postgres sh -lc 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/migrations/0005_sms_outbound_outbox.sql

    docker compose exec -T postgres sh -lc 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/migrations/0006_consent_withdrawal_evidence.sql

    docker compose exec -T postgres sh -lc 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/migrations/0007_consent_event_history.sql

    docker compose exec -T postgres sh -lc 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/migrations/0008_voice_origination_status.sql

Nowa instalacja otrzymuje tabelę z \`db/init.sql\`. Backend wymaga \`RABBITMQ_URL\` i oczekuje na healthcheck RabbitMQ przed startem.




## Frontend — skrzynka SMS, pula numerów i softphone

Panel React udostępnia trzy sekcje: **Skrzynka SMS 2-Way**, **Pula numerów** oraz **Softphone & CDR**. Klucz API operatora wpisuje się w UI i jest przechowywany w \`sessionStorage\` bieżącej karty; nie jest częścią Vite bundle ani zmienną \`VITE_API_KEY\`.

- Skrzynka obsługuje wątki Sticky Sender, wysyłkę SMS z wyborem strategii nadawcy, podgląd kodowania i segmentów oraz odświeżanie statusów przez WebSocket.
- Symulacja MO działa tylko w \`jasmin_mode=simulator\` i wymaga aktywnego, zweryfikowanego numeru z capability \`sms_mo\`.
- Nowy numer jest dodawany w \`QUARANTINE\`. Formularz może zapisać identyfikatory konektorów SMPP/SIP i żądane capabilities; backend wymaga konektora, gdy dana capability jest zaznaczona. UI nie pozwala aktywować numeru, dopóki backend nie zapisze \`verified_at\`; samo dodanie wpisu ani wpisanie connector ID nie jest dowodem własności DID.
- Niepewny wynik wysyłki SMS zachowuje Idempotency-Key oraz SHA-256 payloadu w \`sessionStorage\` (bez treści wiadomości). Po odświeżeniu trzeba odtworzyć identyczne dane, aby frontend pozwolił ponowić żądanie z tym samym kluczem; backend chroni przed utworzeniem drugiej wiadomości.
- Rotacja numeru używa tenant-scoped endpointu backendu. Nie jest wykonywana lokalnie w przeglądarce.
- Softphone pobiera token SIP/TURN przez API, rejestruje SIP.js, a click-to-call wykonuje przez backend. Lista prezentowanych CLI pochodzi wyłącznie z \`allowed_clips\`; nie ma bezpośredniego SIP INVITE do dowolnego celu ani nagłówka \`X-Verified-CLIP\` wprowadzającego CLI.
- W trybie \`freeswitch_mode=simulator\` panel może wykonać Click-to-Call przez API i zapisać symulowany CDR; nie rejestruje SIP ani nie wykonuje połączenia operatorskiego. W trybie \`freeswitch_mode=esl\` wymagane są działający Kamailio WSS, FreeSWITCH ESL, TURN i aktywny zweryfikowany numer Voice-out; click-to-call wymaga zarejestrowanego agenta SIP.
- Zdarzenia WebSocket używają koperty z polem \`type\` (np. \`sms.dlr\`, \`sms.received\`, \`number.quarantined\`, \`call.incoming\`, \`call.status\`). Po zerwaniu transportu frontend ponawia połączenie z ograniczonym backoffem.
- Nagrywanie rozmów pozostaje wyłączone. Czas oczekiwania na INVITE agenta po click-to-call wynosi 45 sekund; timeout nie odblokowuje automatycznie kolejnego originate. Operator musi rozstrzygnąć wynik przez CDR.


## Android SIM Gateway — prywatny transport SMS

Backend obsługuje drugi transport SMS obok Jasmin/SMPP: capcom6/android-sms-gateway. Telefony działają jako zewnętrzne urządzenia w LAN/VPN; nie uruchamiamy aplikacji Android w Dockerze. Oba transporty korzystają z tej samej kolejki RabbitMQ, sms_outbound_outbox, message_id, limitów numeru i webhooków klienta.

### Konfiguracja sieci i TLS

- **Local API:** api_mode=LOCAL, adres bazowy musi być literalnym prywatnym IP telefonu, np. https://192.168.1.25:8080. Producent wymaga HTTPS dla adresów LAN; niezabezpieczony HTTP jest dopuszczony wyłącznie dla 127.0.0.1 w development. Zainstaluj certyfikat zaufany przez telefon i backend; dodaj CA do ./secrets/android-gateway/ i ustaw ANDROID_GATEWAY_CA_BUNDLE=/run/secrets/android-gateway/ca.crt.
- **Private API:** api_mode=PRIVATE, baza np. https://api.sms-gate.app/3rdparty/v1. Host musi występować w ANDROID_GATEWAY_PRIVATE_ALLOWED_HOSTS, a identyfikator urządzenia z API producenta podaje się w provider_device_id.
- Dla Local API dozwolone są wyłącznie adresy w ANDROID_GATEWAY_ALLOWED_CIDRS; DNS i publiczne IP są odrzucane. Private API używa HTTPS i jawnej allowlisty hostów. Redirecty HTTP są wyłączone, a trust_env=False uniemożliwia przejęcie routingu przez zmienne proxy.
- ANDROID_GATEWAY_WEBHOOK_BASE_URL jest osobnym adresem HTTPS osiągalnym z telefonu. Wystaw tylko endpoint webhooka przez reverse proxy lub prywatny VPN; port backendu w domyślnym Compose jest związany z loopback hosta, więc sam localhost:8000 nie będzie osiągalny z Androida.
- W Androidzie ustaw dokładnie ten sam signing key, który podajesz w webhook_signing_key podczas rejestracji urządzenia (Settings → Webhooks → Signing Key). Backend weryfikuje HMAC-SHA256 nad surowym body + X-Timestamp, okno ±ANDROID_GATEWAY_WEBHOOK_MAX_AGE_SECONDS oraz deduplikuje id zdarzenia.
- ANDROID_GATEWAY_CREDENTIALS_ENCRYPTION_KEY musi być 32-bajtowym kluczem zakodowanym URL-safe Base64. Klucz szyfruje Basic Auth i HMAC signing keys AES-256-GCM. Zmiana klucza wymaga ponownego zaszyfrowania wszystkich rekordów urządzeń; bez starego klucza nie odzyskasz zapisanych poświadczeń.

Generowanie klucza:

~~~bash
python -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
~~~

### Pierwsza konfiguracja urządzenia

1. Zainstaluj SMS Gateway for Android, uruchom Local Server albo skonfiguruj Private Server i nadaj wymagane uprawnienia SMS/telefonu.
2. Ustaw signing key webhooka w aplikacji Android i skopiuj ten sam sekret do żądania rejestracji API. Nie zapisuj go w repozytorium.
3. Ustaw ANDROID_GATEWAY_WEBHOOK_BASE_URL, ANDROID_GATEWAY_CREDENTIALS_ENCRYPTION_KEY, allowlistę CIDR/hostów oraz ewentualny ANDROID_GATEWAY_CA_BUNDLE; zrestartuj backend.
4. Zarejestruj urządzenie przez POST /v1/gateways/devices:

~~~json
{
  "display_name": "Android SMS 01",
  "api_mode": "LOCAL",
  "api_base_url": "https://192.168.1.25:8080",
  "auth_username": "local-api-user",
  "auth_password": "secret-from-android-app",
  "webhook_signing_key": "the-same-32-character-or-longer-key-configured-in-android"
}
~~~

Dla Private API dodaj provider_device_id uzyskany z GET /devices i użyj hosta/ścieżki z /api/3rdparty/v1. Hasła Basic Auth i webhook HMAC są szyfrowane w bazie; API nigdy nie zwraca ich ponownie.

5. Uruchom aplikację Android lub zrestartuj jej usługę. Zdarzenie app:started zsynchronizuje sloty SIM; system:ping i cykliczny health monitor uaktualnią status urządzenia. Rejestr sprawdzisz przez GET /v1/gateways/devices i GET /v1/gateways/sims.
6. Dodaj wydzierżawiony numer przez POST /v1/numbers, ustaw sms_transport="ANDROID" i gateway_sim_id zwrócone w SIM inventory. Ustaw sms_mt/sms_mo zgodnie z rzeczywistymi uprawnieniami i umową operatora. Numer pozostaje w QUARANTINE i bez verified_at do czasu niezależnego potwierdzenia prawa do numeru; nie aktywuj go wyłącznie dlatego, że telefon zwrócił MSISDN.
7. Dopiero po weryfikacji własności ustaw numer ACTIVE. Wybór nadawcy odrzuca SIM offline, wyłączony, objęty kwarantanną lub z wyczerpanym limitem. Rezerwacja dziennego limitu SIM jest atomowa w workerze.

Przykład numeru Android:

~~~json
{
  "e164_number": "+48500100200",
  "carrier_id": "android-sim",
  "sms_transport": "ANDROID",
  "gateway_sim_id": "00000000-0000-4000-8000-000000000001",
  "daily_sms_cap": 500,
  "sms_mt": true,
  "sms_mo": true
}
~~~

### Kolejka, idempotencja i DLR

- Worker odczytuje sms_transport z numeru nadawczego: SMPP idzie do Jasmin, ANDROID do Local/Private Android Gateway.
- Identyczny UUID sms_messages.id jest przekazywany jako Android id i korelowany z payload.messageId webhooka.
- Timeout/utrata połączenia/5xx po POST oznaczają UNKNOWN, a nie automatyczną próbę przez SMPP. Android mógł już przyjąć SMS do kolejki — ślepy failover wysłałby duplikat.
- sms:sent tworzy rekordy segmentów w sms_parts_dlr; każde sms:delivered potwierdza jedną oczekującą część. Agregat DELIVRD pojawia się dopiero po doręczeniu wszystkich części. sms:failed i sms:cancelled oznaczają pozostałe niepotwierdzone części jako UNDELIV.
- sms:received przechodzi przez istniejący tenant-scoped MO ingestion, sprawdzenie aktywnego/zweryfikowanego numeru, wątek Sticky Sender i automatyczne wycofanie zgody po STOP.
- Każde zdarzenie webhook jest weryfikowane przed JSON parsing, ma limit 256 KiB, świeży timestamp, stałoczasowe porównanie HMAC i trwały dedupe key (gateway_device_id, event.id). Zdarzenia PROCESSING mają pięciominutową dzierżawę; FAILED mogą zostać ponowione przez producenta.

### Koszty i rozliczenia

Wszystkie kwoty zapisujemy jako całkowite mikro-PLN: **1 PLN = 1 000 000 microPLN**.

- gateway_sims.monthly_cost_micropln — miesięczny koszt subskrypcji SIM.
- gateway_sims.sms_cost_micropln — szacowany/rozliczeniowy koszt segmentu SMS.
- gateway_tenant_pricing.sms_charge_micropln — cena segmentu naliczana tenantowi po zdarzeniu sms:sent.
- gateway_cost_ledger — append-only koszty i należności; każda pozycja ma unikalny external_reference. Korekty robi się nowym wpisem ADJUSTMENT, nigdy edycją historii.
- Koszty abonamentu, zakupu telefonu, doładowania i korekty dodasz przez POST /v1/gateways/costs; cennik tenantów przez PUT /v1/gateways/pricing; zestawienie przez GET /v1/gateways/costs.
- Ledger jedynie ewidencjonuje należności. Nie pobiera płatności, nie ma integracji z bankiem ani PSP i nie zastępuje fakturowania.

### Migracja bazy danych

- **Nowa instalacja:** schema Android SIM Gateway jest dołączona do `db/init.sql` i zostanie utworzona automatycznie przy pierwszym uruchomieniu PostgreSQL na pustym wolumenie.
- **Istniejący wolumen:** init scripts nie uruchamiają się ponownie. Wykonaj backup i uruchom migrację `0010` ręcznie:

~~~bash
docker compose exec -T postgres sh -lc 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
  < db/migrations/0010_android_sim_gateway.sql
~~~

Po migracji zrestartuj backend, aby uruchomił health monitor. Nie usuwaj wolumenu PostgreSQL.

### Ograniczenia operacyjne i prawne

Android Gateway wykorzystuje zwykłą sieć komórkową i plan taryfowy karty SIM. „Nielimitowane SMS” w ofercie konsumenckiej nie jest gwarancją zezwolenia na automatyczną wysyłkę komercyjną ani masową. Wdrożenie wymaga sprawdzenia regulaminu operatora, limitów antyspamowych, prawa do numerów i obowiązków wobec odbiorców. Nie omijaj limitów operatora przez rotację SIM. Stosuj opt-out/STOP, zgody marketingowe, limity per SIM/tenant/odbiorca i kontrolę nadużyć.

## WebRTC softphone

\`frontend/src/webrtcPhone.ts\` rejestruje agenta przez SIP.js 0.21.2 i odbiera sesje SIP/WebRTC. Konstruktor wymaga elementu audio, callbacków UI oraz instancji \`ApiClient\`:

\`\`\`ts
const api = new ApiClient(apiKey);
const phone = new WebRtcPhone(
  remoteAudioElement,
  {
    onStateChange: (state, info) => updatePhoneUi(state, info),
    onIncomingCall: (caller) => showIncomingCall(caller),
  },
  api,
);

const token = await api.getWebRtcToken("agent1001");
await phone.connect(token);
\`\`\`

Połączenie wychodzące jest zlecane przez \`POST /v1/voice/calls\`, a nie przez bezpośredni SIP INVITE z przeglądarki:

\`\`\`ts
await phone.call("+48600100200", token.allowed_clips[0].e164_number);
// Po INVITE od FreeSWITCH użytkownik odbiera sesję:
await phone.answer();
\`\`\`

Drugi argument \`call\` musi dokładnie odpowiadać numerowi z backendowego \`allowed_clips\`. Frontend przekazuje do API identyfikator tego DID; backend ponownie sprawdza jego własność i capability. Nie używamy nagłówka \`X-Verified-CLIP\` ani żadnego nagłówka SIP jako dowodu własności numeru. DTMF jest przesyłany przez RFC 4733, a wyciszenie dezaktywuje wyłącznie lokalne audio tracki.

Softphone wymaga \`freeswitch_mode=esl\`, aktywnego SIP WebSocket przez WSS (wyjątek dla loopback w development) oraz nieprzeterminowanych poświadczeń SIP/TURN. W trybie symulatora połączenia SIP nie są zestawiane. Tokeny mają ograniczony TTL; po wygaśnięciu należy pobrać nowy token i ponownie zarejestrować agenta. Nagrywanie rozmów pozostaje wyłączone.

Gdy backend przyjmie originate, ale SIP INVITE nie dotrze do agenta, klient czeka maksymalnie 45 sekund. Po timeout pozostawia stan \`CALLING\` i blokuje kolejne originate — samo wygaśnięcie lokalnego timera nie dowodzi, że PBX nie zestawi połączenia. Najpierw sprawdź CDR. Dopiero po ręcznym rozstrzygnięciu operator może jawnie wywołać \`disconnect()\` i ponownie zarejestrować softphone. Backend nie udostępnia jeszcze anulowania oczekującego originate, dlatego \`hangup()\` nie udaje, że potrafi anulować polecenie przed utworzeniem dialogu SIP. Ponowne \`connect()\` podczas aktywnej sesji lub nierozstrzygniętego originate jest odrzucane.

Testy softphone są w \`frontend/src/webrtcPhone.test.ts\`; \`npm test\` uruchamia je przez Vitest. Produkcyjny \`npm run build\` wymaga PASS typecheck i całego zestawu testów przed zbudowaniem statycznego bundla.

**Ryzyko zależności:** projekt przypina SIP.js 0.21.2. Oficjalna lista wydań nadal wskazuje tę wersję jako najnowszą, ale maintainer w issue #1103 poinformował, że API SIP.js nie jest już aktywnie utrzymywane ani wspierane. Przed wdrożeniem produkcyjnym zaplanuj migrację do utrzymywanego stosu SIP/WebRTC albo kontrolowany fork i własne aktualizacje bezpieczeństwa.

## Voice CDR i wynik inicjacji

Przed wywołaniem FreeSWITCH API zapisuje CDR ze stabilnym UUID oraz stanem \`ORIGINATING\`. Ten sam UUID jest przekazywany do ESL; po przyjęciu polecenia CDR przechodzi do \`ACCEPTED\`. To oznacza wyłącznie akceptację originate przez FreeSWITCH, nie odebranie połączenia. Definitywna odmowa jest oznaczana jako \`FAILED\`; timeout lub niejednoznaczny wynik pozostawia \`UNKNOWN\`, bez automatycznego ponowienia. Worker oznacza rekordy pozostawione w \`ORIGINATING\` dłużej niż pięć minut jako \`UNKNOWN\`. Pole \`sip_hangup_code\` pozostaje zarezerwowane dla faktycznego wyniku SIP, a nie błędów API.

## DLR, kondycja numerów i webhooki

Worker DLR oznacza nieotrzymane raporty po \`DLR_EXPIRY_HOURS\` (domyślnie 48 h), aktualizuje agregat wiadomości i liczy kondycję numerów w ruchu MT z ostatnich 24 godzin. Do oceny potrzeba minimum 20 zakończonych wiadomości. Numer aktywny poniżej \`DLR_QUARANTINE_THRESHOLD_PCT\` jest przenoszony do \`QUARANTINE\`; statusu \`DISABLED\` ani już zdegradowanych numerów worker nie reaktywuje.

Webhooki nie są wysyłane bezpośrednio w ścieżce SMS. Zdarzenia \`sms.accepted\`, \`sms.failed\`, \`sms.unknown\` i \`sms.dlr\` są zapisywane w \`webhook_outbox\`, podpisywane HMAC-SHA256 i wysyłane przez osobnego workera z timeoutem, bez przekierowań i maksymalnie 10 prób z ograniczonym backoffem. Każda próba dla tego samego rekordu używa stabilnego nagłówka \`X-Telco-Webhook-ID\`; odbiorca powinien deduplikować zdarzenia po tej wartości, ponieważ po awarii po stronie dostawcy webhook może zostać dostarczony ponownie. Adres HTTPS jest ponownie sprawdzany pod kątem DNS/public IP przed dostarczeniem. Odrzucenie przez politykę SSRF jest traktowane jako błąd trwały i parkowane do ręcznego przeglądu. Walidacja DNS i późniejsze połączenie HTTP nadal nie są przypięte do tego samego adresu IP; dla środowiska produkcyjnego wymagane jest dodatkowe ograniczenie egressu sieciowego do publicznych adresów i blokada dostępu do sieci prywatnych.


## Wątki, MO i administracja numerami

\`GET /v1/threads\` zwraca ostatnią wiadomość każdego wątku tenant-scoped, a \`GET /v1/threads/{remote_e164}/messages\` zwraca historię rozmowy wraz z numerem puli użytym przy każdej wiadomości. Wątki są deterministycznie grupowane według tenanta i numeru rozmówcy.

\`POST /internal/jasmin/mo\` przyjmuje JSON podpisany HMAC-SHA256. MO jest zapisywane z rzeczywistym kodowaniem i liczbą segmentów; słowa STOP/WYPISZ/ANULUJ tworzą wpis \`opt_outs\` i wycofują zgodę marketingową. Sticky Sender jest aktualizowany tylko wtedy, gdy odebrany DID ma również capability \`sms_mt\`. Nie wystawiamy natywnego, niepodpisanego callbacku formularzowego Jasmin — dla takiego formatu potrzebny jest zaufany adapter.

\`POST /v1/dev/simulate-mo\` używa tego samego procesu ingestu, ale jest dostępny wyłącznie w trybie \`JASMIN_MODE=simulator\` i tylko dla DID należącego do uwierzytelnionego tenanta.

Nowe numery dodaje \`POST /v1/numbers\`; lista jest dostępna przez \`GET /v1/numbers\`, a status zmienia \`PATCH /v1/numbers/{number_id}/status\`. Nowy wpis zawsze zaczyna w \`QUARANTINE\`, ma wyłączone domyślnie wszystkie capability i nie otrzymuje \`verified_at\`. Aktywacja wymaga wcześniejszego potwierdzenia własności numeru w rzeczywistym procesie provisioningu operatora. API nie pozwala zastąpić tego potwierdzenia samym żądaniem klienta. Parametry \`carrier_id\`, \`smpp_cid\` i \`sip_trunk_id\` muszą odpowiadać rzeczywistej konfiguracji operatora.

\`GET /v1/voice/cdrs\` zwraca do 100 ostatnich CDR wyłącznie danego tenanta. Endpoint \`POST /v1/voice/webrtc-token\` przyjmuje opcjonalny \`agent_id\`, sprawdza allowlistę rozszerzeń SIP, wydaje krótkotrwałe poświadczenia SIP/TURN i zwraca tylko zweryfikowane numery z capability \`voice_out\`.

Wewnętrzne \`POST /internal/voice/inbound-route\` wymaga HMAC-SHA256 z \`INTERNAL_CALLBACK_SECRET\` w nagłówku \`X-Internal-Signature\`, liczonego nad dokładnymi bajtami JSON. Callback wymaga aktywnego, zweryfikowanego DID z capability \`voice_in\` i jawnego \`assigned_agent\` w sticky route. Identyfikator agenta w bazie jest UUID; nie ma fikcyjnego fallbacku \`agent1001\`. Zewnętrzny PBX musi mapować ten identyfikator na własną konfigurację SIP.


Zgoda jest zapisywana per cel (\`MARKETING\`, \`SERVICE\`, \`VOICE_RECORDING\`). \`POST /v1/consents\` zapisuje lub odnawia zgodę wraz ze źródłem i dowodem. \`POST /v1/consents/withdraw\` wycofuje konkretny cel, zachowując osobno źródło i dowód wycofania. Wycofanie marketingu nie jest utożsamiane z globalnym SMS STOP; wiadomość STOP tworzy dodatkowo rekord \`opt_outs\` i blokuje dalszą wysyłkę SMS. Nowa, udokumentowana zgoda marketingowa usuwa wcześniejszy rekord \`opt_outs\`, jeśli klient ponownie wyraził zgodę.

## Frontend Docker

Domyślny target `runtime` buduje aplikację przez Node 26 i publikuje wyłącznie statyczny bundle w nieuprzywilejowanym Nginx na porcie 8080. `VITE_API_BASE_URL` jest wstrzykiwany podczas budowania — musi być osiągalnym adresem API z przeglądarki użytkownika, a nie nazwą usługi Compose typu `http://backend:8000`. Opcjonalny `VITE_WS_BASE_URL` pozwala wskazać osobny adres `ws://`/`wss://`; pozostawienie go pustego wyprowadza adres WebSocket z API. W publicznym wdrożeniu użyj adresu HTTPS, aby uniknąć blokady mixed content; zmiana tej wartości wymaga ponownego zbudowania obrazu. Obraz runtime nie zawiera Node ani npm, działa jako UID/GID 101, ma read-only root filesystem oraz tymczasowy zapis wyłącznie w `/tmp`. Healthcheck jest dostępny pod `/healthz`.

Target developerski zachowuje Vite na porcie 5173:

```bash
docker build --target development -t pl-telco-frontend:dev ./frontend
docker run --rm -p 5173:5173 pl-telco-frontend:dev
```

Produkcyjny target jest wybierany przez Compose automatycznie i nie uruchamia serwera developerskiego:

```bash
docker compose build frontend
docker compose up -d frontend
```

Manifest `frontend/package.json` przypina bez zakresów semver React/React DOM 19.3.1, Vite 8.4.6, `@vitejs/plugin-react` 6.4.0, TypeScript 7.1.2 oraz odpowiadające typy React. `frontend/tsconfig.json` ustawia bazę ES2020, `moduleResolution: bundler`, `moduleDetection: force`, `vite/client` i ścisłą kontrolę typów, w tym wykrywanie nieużywanych zmiennych/parametrów oraz niespójnej wielkości liter w ścieżkach. Wymagany jest Node >=22.12; Docker używa Node 26. Skrypt `typecheck` uruchamia `tsc --noEmit`, `test` uruchamia Vitest, a `build` wykonuje typecheck, wszystkie testy jednostkowe i dopiero potem `vite build`. `preview` używa portu 4173; nie zastępuje produkcyjnego Nginx. Klient `frontend/src/api.ts` wysyła klucz podany przez użytkownika jako `Authorization: Bearer ...`; nie używa `VITE_API_KEY`, `X-API-Key` ani klientowego `TENANT_ID`. Tenant jest ustalany przez backend z konfiguracji API. Klucz nie jest częścią bundle; obecny panel przechowuje go w `sessionStorage` bieżącej karty. WebSocket łączy się z `/v1/ws?token=...`, zgodnie z kontraktem FastAPI; parametr `token` musi być redagowany także przez zewnętrzne reverse proxy i logi dostępu. Typ `GET /v1/sms/{message_id}` odzwierciedla kopertę `{message, parts}`. `frontend/package-lock.json` nadal nie występuje w repozytorium, więc obraz wykonuje `npm install`. Wersje bezpośrednich zależności są przypięte, ale zależności przechodnie nie są jeszcze w pełni powtarzalne. Lockfile musi zostać wygenerowany przez `npm install --package-lock-only` w środowisku z dostępem do npm registry, zweryfikowany, a następnie build powinien przejść na `npm ci`.

## Kontrakty

- POST /v1/sms/send — wymaga Authorization: Bearer ... i Idempotency-Key.
- GET /v1/sms/{message_id} — status, numer źródłowy, segmenty i raporty.
- GET /v1/threads i GET /v1/threads/{remote_e164}/messages — tenant-scoped wątki oraz historia wiadomości.
- GET /v1/numbers, POST /v1/numbers i PATCH /v1/numbers/{number_id}/status — administracja pulą z fail-closed provisioningiem.
- POST /v1/dev/simulate-mo — symulacja MO wyłącznie w trybie Jasmin simulator.
- POST /internal/voice/inbound-route — podpisany HMAC lookup DID i przypisanego agenta.
- GET /v1/voice/cdrs — tenant-scoped CDR.
- POST /internal/jasmin/dlr — wewnętrzny callback DLR JSON z X-Jasmin-Signature: sha256=<HMAC-SHA256>.
- POST /internal/jasmin/native-dlr — natywny callback Jasmin form-urlencoded, uwierzytelniany osobnym JASMIN_DLR_TOKEN; zwraca ACK/Jasmin po zatwierdzeniu transakcji.
- POST /internal/jasmin/mo — callback MO JSON z podpisem HMAC-SHA256.
- POST /internal/jasmin/native-mo — natywny callback MO form-urlencoded z osobnym `JASMIN_MO_TOKEN`; odpowiedź `ACK/Jasmin` następuje po zatwierdzeniu ingestu.
- POST /v1/numbers/{number_id}/rotate — rotacja Sticky Sender.
- POST /v1/consents — zapis lub odnowienie dowodu zgody.
- POST /v1/consents/withdraw — wycofanie zgody dla konkretnego celu z zachowaniem dowodu.
- GET /v1/consents/{recipient_e164}/history — niezmienna historia zdarzeń udzielenia i wycofania zgody.
- POST /v1/voice/webrtc-token — krótkotrwałe tokeny SIP/TURN.
- POST /v1/voice/calls — inicjacja połączenia przez adapter FreeSWITCH.

Kod API używa obecnie jednego DEFAULT_TENANT_ID i jednego klucza API. Przed wdrożeniem usług dla wielu klientów potrzebny jest moduł tożsamości, mapowanie kluczy do tenantów, role i audyt administratora.

## Integracja operatorska

Wymagane dane od licencjonowanego dostawcy:
- SMPP v3.4 bind_transceiver, adres/port, TLS, system_id/password, source TON/NPI, dozwolony source address i limity TPS;
- mapowanie identyfikatorów SMSC do identyfikatorów segmentów i format callbacków DLR/MO;
- identyfikatory `jasmin_msg_id` i `(carrier_id, smsc_msg_id)` muszą jednoznacznie wskazywać jeden rekord; callback z niejednoznaczną korelacją jest odrzucany zamiast aktualizować wiele wiadomości;
- potwierdzenie, że konkretny numer obsługuje jednocześnie 2-way SMS i Voice;
- SIP trunk, zakresy IP, dozwolone nagłówki identity, kodeki, kanały i zasady CLI;
- dowody przydziału numerów oraz procedura weryfikacji KYC.

infra/jasmin/bootstrap.sh konfiguruje grupę i użytkownika HTTP API, konektor(y) SMPP, filtr routingu, trasę MT oraz — wyłącznie po podaniu JASMIN_MO_CALLBACK_URL — konektor i trasę MO. Uruchom go ręcznie po starcie usług: docker compose exec jasmin bash /usr/local/bin/bootstrap-jasmin.sh. Wymaga JASMIN_JCLI_PASS zgodnego z admin_password w /etc/jasmin/jasmin.cfg oraz danych operatora SMPP. Skrypt nie drukuje haseł, sprawdza konflikty tras i zapisuje konfigurację przez persist. Failover jest konfigurowany tylko po podaniu kompletu danych łącza zapasowego. Po ustawieniu `JASMIN_MO_CALLBACK_URL=http://backend:8000/internal/jasmin/native-mo` bootstrap konfiguruje natywny callback MO. Pobiera `JASMIN_MO_TOKEN` z osobnego sekretu, sam dopisuje parametr `token` do zapisanej w Jasminie URL i odrzuca URL zawierający już taki parametr. DLR używa analogicznego `JASMIN_DLR_TOKEN` w `/internal/jasmin/native-dlr`; nie jest potrzebny adapter JSON/HMAC. Oba tokeny trafiają do query string. Backend ma filtr `uvicorn.access`, który maskuje wartość parametru `token`; konfiguracja reverse proxy i logowania Jasmin również musi redagować ten parametr. Callbacki powinny pozostać w prywatnej sieci Compose; nie wystawiaj portu backendu publicznie. Pełne testy DLR per segment nadal wymagają trasy operatorskiej.

Konfiguracja FreeSWITCH ma wartości konfiguracyjne wymagające zastąpienia danymi operatora. Compose nie uruchamia jeszcze serwera FreeSWITCH ani RTPEngine, dlatego obecna konfiguracja SIP/WebRTC nie jest pełnym, działającym torem głosowym.

Konfiguracja Coturn udostępnia TURN/STUN UDP/TCP na 3478, TLS/DTLS na 5349 oraz UDP relay 49160–49200. Włączono TURN REST auth przez `use-auth-secret`, nonce 600 s i limity 200 alokacji globalnie / 10 na użytkownika. Nie włączamy jednocześnie `lt-cred-mech`: Coturn traktuje `use-auth-secret` jako alternatywny tryb, który sam korzysta z mechanizmu long-term credentials. Compose przekazuje `TURN_SHARED_SECRET` oraz `TURN_REALM`.

Przed uruchomieniem profilu `voice` utwórz lokalny katalog `secrets/coturn/` i umieść w nim `fullchain.pem` oraz `privkey.pem` dla nazwy DNS używanej przez klientów WebRTC. Klucz prywatny jest ignorowany przez Git. Bez certyfikatu i klucza TLS Coturn ma nie wystartować — nie wyłączaj listenera TLS po cichu. Ustaw rzeczywiste `PUBLIC_IP`; wartość `127.0.0.1` z przykładu nie nadaje się do publicznego relay. Porty 3478 i 5349 oraz UDP 49160–49200 muszą być dopuszczone w firewallu/NAT i kierowane na host Coturn. Lista `denied-peer-ip` blokuje loopback, RFC1918, CGNAT, link-local, ULA, multicast i wybrane zakresy specjalne, aby ograniczyć nadużycia TURN jako proxy do usług wewnętrznych.

Konfiguracja `infra/freeswitch/dialplan_default.xml` jest fail-closed i nie jest obecnie ładowana przez Compose. Blokuje zakresy 70x oraz projektowo wyłączone 80x, a połączenia wychodzące w kontekście `default` dopuszcza wyłącznie dla numeru `+48`, gdy backend ustawił `gateway_verified_cli=true` i przekazał numer dzwoniący z rekordem zweryfikowanym w `number_pool`. Dialplan nie ufa nagłówkowi `X-Verified-CLIP`. Adapter ESL używa nazwy gateway `pl_carrier` i sam waliduje oba numery przed zbudowaniem komendy. Port ESL musi być dostępny wyłącznie z backendu.
Endpoint `POST /v1/voice/calls` sprawdza w bazie tenant, aktywność numeru, `verified_at` i `voice_out=true`, a następnie ESL wykonuje `originate` bezpośrednio na gateway. Ten tor omija XML dialplan, dlatego kontrola puli numerów i walidacja w adapterze ESL są obowiązkowe niezależnie od załadowania dialplanu.

Routing przychodzących DID do użytkowników nie jest jeszcze aktywny: nie ma tenantowego mapowania DID → agent/konto SIP, dlatego dialplan odrzuca nierozpoznane połączenia zamiast kierować je do stałego `agent1001`. Nagrywanie rozmów jest wyłączone do czasu wdrożenia weryfikacji zgody `VOICE_RECORDING`, komunikatu dla uczestników, kontroli dostępu i retencji. Konfiguracja dialplanu nie zastępuje walidacji numeru w backendzie ani zabezpieczenia profilu SIP/ACL.


#
## WebSocket — zdarzenia tenant-scoped

Endpoint `/v1/ws` utrzymuje połączenie dla uwierzytelnionego tenanta. Serwer publikuje zdarzenia o istniejącym kontrakcie `{"type": "...", ...}`, m.in. `sms.status`, `sms.dlr` i `sms.received`. Manager udostępnia też pomocnicze `broadcast(tenant_id, event_type, data)`, które emituje kopertę `{"event": "...", "data": {...}}`; nie zmienia to formatu używanego przez istniejące publikacje SMS.

Wysyłanie do klientów jest równoległe między gniazdami, ale serializowane osobno dla każdego połączenia. Limit czasu wysyłania wynosi 5 sekund. Klient, który nie odpowiada lub zgłasza błąd transportu, jest usuwany z rejestru; awaria jednego klienta nie blokuje pozostałych. Blokada rejestru nie jest utrzymywana podczas operacji sieciowych.

Token WebSocket jest obecnie przekazywany przez parametr zapytania `token`. Reverse proxy i serwer dostępowy muszą redagować ten parametr z logów URL. Docelowo należy zastąpić długowieczny API key krótkotrwałym tokenem WebSocket o ograniczonym zakresie i tenant ID.

## Click-to-call przez FreeSWITCH ESL

Endpoint `POST /v1/voice/calls` wykonuje połączenie w modelu click-to-call: najpierw wybiera lokalnego agenta `user/{agent_ext}@{SIP_DOMAIN}`, a następnie łączy jego kanał z numerem odbiorcy przez trunk przypisany do zweryfikowanego numeru CLI w `number_pool.sip_trunk_id`. Klient API nie może sam wskazać trunku. `SIP_ALLOWED_AGENT_EXTENSIONS` ogranicza rozszerzenia, a `SIP_ALLOWED_TRUNKS` ogranicza trunk IDs. Obie listy przyjmują identyfikatory rozdzielone przecinkami.

Przykładowa konfiguracja:
- `SIP_DOMAIN=pbx.example.com`
- `SIP_ALLOWED_AGENT_EXTENSIONS=agent1001,agent1002`
- `SIP_ALLOWED_TRUNKS=pl_carrier`

Wymagany numer CLI musi należeć do tenanta, mieć status `ACTIVE`, `verified_at` oraz capability `voice_out=true`. Trunk jest pobierany z tego rekordu i musi występować na allowliście. ESL pozostaje dostępny wyłącznie w prywatnej sieci backendu.

Nagrywanie jest wyłączone. Żądanie `record=true` zostaje odrzucone, dopóki nie będzie wdrożona weryfikacja zgody `VOICE_RECORDING`, komunikat dla wszystkich uczestników, kontrola dostępu do plików i polityka retencji. Odpowiedź `+OK` z ESL oznacza przyjęcie polecenia originate, a nie potwierdzenie odebrania ani zakończenia połączenia. Pełne statusy rozmowy wymagają osobnego odbiornika zdarzeń ESL i synchronizacji CDR.

## Bezpieczeństwo i prywatność

- Używaj wyłącznie numerów, do których tenant ma udokumentowane uprawnienie.
- Nie ustawiaj dowolnych wartości CLI ani P-Asserted-Identity.
- Lista STOP blokuje kolejne wysyłki do odbiorcy.
- Ruch marketingowy wymaga aktywnego wpisu zgody.
- Webhooki są ograniczone do HTTPS i odrzucają adresy rozwiązujące się do IP prywatnych.
- Callbacki wymagają HMAC; konfiguracja nagłówka musi być zgodna z rzeczywistym sposobem wywołania webhooków przez wdrożony Jasmin/adapter.
- Domyślne hasła i sekrety z .env.example są wyłącznie lokalne.
- Nie przechowuj treści SMS ani nagłówków autoryzacji w logach.

## Testy

Zależności runtime kontenera są w `backend/requirements.txt`. Narzędzia testowe są oddzielone w `backend/requirements-dev.txt`.

    cd backend
    python -m pip install -r requirements-dev.txt
    PYTHONPATH=. pytest -q

Obraz produkcyjny instaluje wyłącznie `requirements.txt`; pytest i pytest-asyncio nie trafiają do obrazu runtime.

Testy jednostkowe nie zastępują testów integracyjnych z czterema sieciami MNO. Kryterium produkcyjnego odbioru to: wysłanie i odpowiedź MO na rzeczywistych numerach Orange, Play, Plus, T-Mobile; DLR końcowe dla każdego segmentu; oraz rzeczywiste połączenia SIP z audytem nagłówków i audio RTP/WebRTC.


## Zmienne środowiskowe — uwagi integracyjne

Plik .env.example jest zgodny z nazwami odczytywanymi obecnie przez backend i Compose. Nazwy z wcześniejszej konfiguracji, takie jak WEBHOOK_HMAC_SECRET, RABBITMQ_PASS, JASMIN_MOCK_MODE i VITE_API_BASE, zostały ujednolicone odpowiednio do INTERNAL_CALLBACK_SECRET, RABBITMQ_PASSWORD, JASMIN_MODE=simulator/http i VITE_API_BASE_URL.

Parametry SMPP_PRIMARY_*, SMPP_BACKUP_*, PL_SIP_*, PUBLIC_IP, SIP_DOMAIN, TURN_REALM oraz dodatkowe limity MAX_SMS_PER_RECIPIENT_HOUR, MAX_SMS_PER_IP_MINUTE i DAILY_SPEND_CAP_PLN są obecnie referencyjne. Backend nie egzekwuje jeszcze wszystkich tych ustawień i nie należy zakładać, że ich obecność aktywuje funkcję. Aktualnie aktywny bezpiecznik kosztowy używa SMS_MONTHLY_BUDGET i SMS_COST_MICROPLN; limiter używa SMS_RATE_LIMIT i SMS_RATE_WINDOW_SECONDS.

Nie umieszczaj API_KEY, VITE_API_KEY ani haseł operatora w zmiennych VITE_*. Zmienne VITE_* są kompilowane do kodu dostępnego każdemu użytkownikowi przeglądarki.

### Jasmin HTTP submission and DLR correlation

Jasmin HTTP `/send` returns one internal message UUID for one logical SMS request, including long/concatenated content. The gateway therefore stores one Jasmin correlation record for the logical message; `parts_count` remains the calculated GSM7/UCS2 segment count and is not fabricated into multiple provider IDs. If a deployment requires independent per-segment DLRs, it must submit independently segmented payloads and persist each returned provider ID.

The HTTP client sends the calculated SMPP `coding` value (0 for GSM7, 8 for UCS2), requests DLR level 3, and attaches the gateway message UUID as a Jasmin `tags` value. Jasmin documents `tags` as routing/interceptor metadata, not as the callback's correlation ID.

**Native Jasmin DLR is handled by a separate form endpoint.** Jasmin posts `id`, optional `id_smsc`, `message_status`, `level`, `connector` and optional `err` as `application/x-www-form-urlencoded`. `/internal/jasmin/native-dlr` validates a dedicated high-entropy `JASMIN_DLR_TOKEN`, correlates by Jasmin `id`, stores the SMSC ID only when received, commits the update, then returns the exact body `ACK/Jasmin`. The existing `/internal/jasmin/dlr` JSON+HMAC endpoint remains separate. The callback URL contains a bearer token in its query string: restrict access to the private Docker network or an allowlisted reverse proxy, redact query strings in access logs, rotate the token after suspected exposure, and use HTTPS outside the private network. On existing databases, back up PostgreSQL and apply `0004_native_jasmin_dlr.sql` before enabling HTTP mode. Example: `docker compose exec -T postgres sh -lc 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/migrations/0004_native_jasmin_dlr.sql`.nature validation.


### PostgreSQL E2E: concurrency i pełny cykl SMS

Testy wymagają **oddzielnej, jednorazowej bazy PostgreSQL**. Przed startem infrastruktury runner uruchamia jednostkowe testy parsera raportu pytest; ten preflight nie zastępuje testów integracyjnych. Nie uruchamiaj ich na bazie produkcyjnej ani na bazie zawierającej dane użytkowników. Kontenery testowe używają db/init.sql, PostgreSQL na porcie loopback 55432 i RabbitMQ na porcie loopback 5673; dane usług są przechowywane w pamięci tymczasowej. Domyślna sieć Compose ma `internal: true`, więc kontenery nie mają wyjścia do Internetu; host nadal łączy się z opublikowanymi portami loopback.

Uruchom z katalogu głównego repozytorium:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r backend/requirements-dev.txt
bash scripts/run_postgres_e2e.sh
```

Runner automatycznie używa `.venv/bin/python`, jeśli środowisko istnieje; można wskazać inny interpreter przez `PYTHON_BIN=/ścieżka/do/python`.

Runner sprawdza Docker Engine, Docker Compose, obecność i dokładne wersje przypiętych bibliotek Python (`pytest`, `pytest-asyncio`, SQLAlchemy, `asyncpg`, `aio-pika`) oraz konfigurację Compose; czeka na healthchecki, zapisuje wersje klienta/serwera, identyfikatory i digesty obrazów, pełny wynik pytest oraz logi kontenerów. Każde uruchomienie dostaje unikalną nazwę projektu Compose, więc sprzątanie `down -v` nie usuwa stosu innego uruchomienia. Runner odrzuca wynik inny niż dokładnie 4 passed, 0 skipped/deselected i 0 failed/error/xfail/xpass. Obrazy pobiera tylko wtedy, gdy brakuje ich lokalnie; `PULL_TEST_IMAGES=1` wymusza ich aktualizację. Domyślnie po teście usuwa wyłącznie własny projekt integracyjny. Artefakty trafiają do `.e2e-results/`; można zmienić katalog przez `E2E_ARTIFACT_DIR`. Ustaw `KEEP_TEST_INFRA=1` wyłącznie wtedy, gdy chcesz pozostawić izolowane kontenery do diagnostyki. Test nie może być uruchamiany na bazie produkcyjnej.

Zakres:
- test_postgres_concurrent_webhook_claim_and_attempt_fencing: dwa równoległe claimy tego samego eventu na PostgreSQL, blokada wiersza, lease reclaim i odrzucenie finalizacji przez starego workera.
- test_postgres_android_mo_to_mt_submission_and_final_dlr: podpisany webhook MO przez AndroidWebhookReceiver (HMAC, inbox claim i finalizacja), zapis MO, utworzenie MT/outbox, rzeczywisty publisher RabbitMQ, trwała kolejka sms.outbound, rzeczywisty consumer i produkcyjny worker z symulowanym transportem telefonu, podpisane webhooki sms:sent oraz sms:delivered i kontrola DELIVRD.
- test_postgres_duplicate_rabbitmq_delivery_submits_android_sms_once: dwa rzeczywiste dostarczenia tego samego trwałego joba przez RabbitMQ, produkcyjny consumer i atomowy claim PostgreSQL; sprawdza dwa odebrane delivery, dokładnie jedno wywołanie transportu, attempts=1 oraz końcowy SUBMITTED.
- test_postgres_rabbitmq_dead_letter_and_preclaim_retry: błędna koperta odrzucona bez requeue trafia do trwałej kolejki sms.outbound.dlq; przejściowy błąd przed zatwierdzeniem claimu PostgreSQL skutkuje nack/requeue, a następna dostawa wykonuje pojedynczy claim i pojedynczą wysyłkę.

Testy tworzą rekordy z losowymi UUID. Nie traktuj wyniku z pominiętymi testami (skip), zerową liczbą zebranych testów ani samej kontroli statycznej jako zaliczenia O-00.


## Integracja z katalogiem komunikacji

Backend udostępnia:

- `GET /v1/communication/profiles` — stabilny rejestr standardów z dokumentu komunikacyjnego;
- `GET /v1/communication/profiles/{profile_key}` — szczegóły profilu;
- `POST /v1/communication/validate` — walidację jawnej intencji transportowej;
- `GET /v1/security/threat-classes` i `POST /v1/security/classify-signals` — defensywną klasyfikację zagrożeń;
- `GET /v1/runtime/privileged` — status opcjonalnego, podpisanego brokera hosta.

Profile `active` są rzeczywiście obsługiwane przez backend (SMS/SMPP, Android SIM,
webhooki i komunikacja usługowa). Profile sprzętowe bez drivera są oznaczone
`catalog-only`; aplikacja nie raportuje ich jako działających. Opisy
stalkerware, przechwytywania, exploitów i ataków SS7 zostały użyte wyłącznie do
reguł ochronnych — nie są funkcjami ofensywnymi systemu.


### Rootless odpowiedniki driverów i infrastruktury

Dla profili bez fizycznego sprzętu działa userspace'owy emulator
`backend/app/communication_emulators.py`. Obsługuje profile Bluetooth, NFC,
UWB, Wi‑Fi, IoT, mesh, optyczne, przewodowe, satelitarne, SDR, RSS i legacy
IrDA przez podpisane koperty zdarzeń, deterministyczne identyfikatory i audyt.
Nie otwiera radia, mikrofonu, kamery, modemu ani sieci operatora.

- `POST /v1/communication/emulate` — jawna emisja zdarzenia w trybie simulator;
- `backend/app/local_infra.py` — in-process odpowiednik atomowego claimu PostgreSQL oraz ack/nack/requeue/DLQ RabbitMQ;
- `scripts/run_rootless_verification.py` — rootless test kontraktów bez Docker Engine.

Uruchomienie bez Dockera:

```bash
python3 scripts/run_rootless_verification.py
```

Pełny pytest pozostaje osobną bramką:

```bash
python3 scripts/run_rootless_verification.py --full
```

Tryb `--full` wymaga przypiętych zależności z
`backend/requirements-dev.txt`; testy oznaczone `postgres_e2e` nadal wymagają
rzeczywistego PostgreSQL/RabbitMQ lub równoważnego środowiska HIL.


## All Virtual Phone / GOWM-X

Integracja dokumentu „Projekt Aplikacji All Virtual Phone” znajduje się w
[docs/ALL_VIRTUAL_PHONE_INTEGRATION.md](docs/ALL_VIRTUAL_PHONE_INTEGRATION.md).
Obejmuje legalny routing zweryfikowanych DID, antyspoofing CLI/DNO, vanity
candidates, DNI callback proxy, reverse-alias e-mail, CDR i maszynę stanów
połączeń. Klient frontendowy ma typowane metody dla tych endpointów.

Generator numerów nie tworzy numerów operatorskich: wynik ma status
CANDIDATE_UNVERIFIED i wymaga późniejszego potwierdzenia własności/dzierżawy.
