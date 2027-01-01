# Autorskie warstwy infrastruktury GOWM-X

## Wdrożone moduły

| Obszar | Moduł | Status |
|---|---|---|
| PSTN | `runtime/omega_pstn.py` | PASS-SIM: E.164, ownership/DNO, idempotencja, UNCERTAIN i przejścia połączenia |
| CAP_NET_ADMIN | `runtime/omega_net_admin.py` | PASS: odczyt rzeczywistego bitu Linux capability 12; token nie tworzy uprawnień samodzielnie |
| bridge/veth/netns | `runtime/omega_kernel_network.py` + `omega_net_admin.py` | capability-gated; apply tylko przez uprzywilejowany host |
| XDP / AF_XDP | `runtime/omega_xdp.py` | PASS-SIM: probe hosta i bounded userspace fallback; brak fikcyjnego ładowania programu BPF |
| native Android | `android-native/core/src/main/kotlin/.../VirtualPhoneCore.kt` | źródłowy Kotlin core: vanity generator i typed call state; APK/SDK nie są dostępne w tym środowisku |
| Android SDK | `runtime/omega_android_sdk.py`, `android-native/sdk.lock.json` | własny manifest API 37/build-tools, exact SHA-256 i bezpieczny lokalny ZIP/TAR provisioner |
| Gradle toolchain | `runtime/omega_gradle.py`, `android-native/gradle-toolchain.json` | exact Gradle/AGP/Kotlin/Java spec, allow-list zadań i reproducible source fingerprint |
| SMPP v3.4 | `runtime/omega_smpp.py`, `scripts/omega-smpp` | PASS: PDU header, bind transceiver, submit_sm, command bounds i password limit |

## Granice produkcyjne

PSTN wymaga zakontraktowanego operatora i trunku SIP/SS7. `OmegaPstnGateway` nie generuje fałszywej terminacji; deleguje ją przez `PstnCarrier` i obsługuje wynik niepewny bez ślepego retry.

`CAP_NET_ADMIN` jest bitem jądra Linux. Repozytorium zapewnia bezpieczny broker capability-tokenów oraz wąski plan bridge/veth/netns, ale nie może nadać procesu uprawnień, których nie otrzymał od hosta.

XDP/AF_XDP wymaga interfejsu, BPF/AF_XDP oraz uprawnień hosta. Brak tych warunków wybiera kontrolowany userspace path, a nie deklaruje fałszywego kernel bypass.

Kotlin core jest przygotowany do połączenia z `CallsManager`, FCM i Jetpack Compose. Ponieważ checkout nie zawiera Android SDK/Gradle toolchain, nie oznaczam APK jako zbudowanego.

Manifesty SDK i Gradle zawierają rzeczywiste SHA-256 pobranych artefaktów: Gradle 8.13, command-line tools, Platform 37.2, Build Tools 35.0.0, AGP 8.13.2 i Kotlin Gradle Plugin 2.2.21. Bootstrap odrzuca każdy lokalny pakiet bez zgodnego digestu.

## Dowód

Po integracji pełna regresja repozytorium: `435 passed, 4 skipped`. Nowy zakres: `15 passed`. Kompilacja Pythona i `git diff --check` przechodzą. Weryfikacja natywnego Androida pozostaje warunkowana dostępnością SDK.
