# Integracja Virtual Phone / VoIP

Źródła:

- `All_Virtual_Phone_VoIP_Architecture.pdf`;
- `All_Virtual_Phone_VoIP_Advanced_Architecture.pdf`;
- `all_virtual_phone_android_project.zip`.

## Wdrożone elementy

| Obszar | Implementacja |
|---|---|
| Vanity / Gold / Platinum / Silver | `backend/app/virtual_phone_advanced.py` |
| SIP routing i verified CLI | `backend/app/sip_routing.py` + istniejący endpoint `/api/v1/sip/route` |
| lokalny ENUM→SIP | `/v1/voice/enum/resolve` |
| RTP quality / CDR payload | `RtpStats` i `session_log_payload` |
| SMS/MMS Android model | `android-native/.../VirtualPhoneAddons.kt` |
| native call/number core | `android-native/.../VirtualPhoneCore.kt` |
| frontend API | `frontend/src/api.ts` |

## Granice produkcyjne

Kandydat vanity ma status `CANDIDATE_UNVERIFIED` i nie aktywuje numeru. CLI
wychodzi wyłącznie przez istniejącą kontrolę własności, weryfikacji i DNO.
Resolver ENUM działa lokalnie i nie wykonuje publicznego DNS lookup. Media MMS
muszą używać HTTPS. Fragment PDF zawierający hasło do PostgreSQL nie został
skopiowany — połączenia korzystają z konfiguracji środowiska repozytorium.

## Dowody

- backend/runtime: `465 passed, 4 skipped`;
- frontend: TypeScript, 35 testów Vitest i produkcyjny Vite build: PASS;
- Kotlin: źródła dodane do native boundary; fizyczna kompilacja Androida wymaga
  przypiętego SDK/Gradle toolchain, którego obecna sesja nie uruchamia.
