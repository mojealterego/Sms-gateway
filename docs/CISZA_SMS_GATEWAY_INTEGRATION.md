# CISZA Ω — integracja z Sms-gateway

Źródło: `simplex-chat-master.zip` (pełne drzewo SimpleX Chat, wersja źródłowa
`7.2-beta.0`). SHA-256 archiwum:
`f63cd53eac3ec36b8c69ba21a77e4ed37f1b17dface707839e546ad6a6e79044`.

## Zakres wdrożony

- manifest pochodzenia i SHA-256 pełnego źródła;
- `backend/app/cisza_bridge.py` jako granica integracji;
- transport wyłącznie opaque ciphertext envelope;
- endpointy capabilities/handoff wymagające Bearer API key;
- brak zapisu plaintextu, PIN-ów i kodów awaryjnych.

## Audyt kompletności źródła

Archiwum zawiera 6268 plików i 299021014 bajtów drzewa źródłowego, w tym:

- `apps/multiplatform` z wrapperem Gradle, Kotlin Multiplatform i Compose;
- kod rdzenia Haskell oraz bindingi JNI;
- aplikacje Android/iOS/desktop i testy;
- pakiety `simplex-chat-mcp`, `simplex-chat-nodejs`, `simplex-chat-python`
  i `simplex-chat-webrtc`.

`source_complete=true` oznacza kompletność dostarczonego drzewa źródłowego.
Submoduły Git są zapisane w `.gitmodules`, lecz nie były materializowane w ZIP-ie;
`submodules_materialized=false`. W archiwum nie ma gotowych `.apk`, `.aab`, `.so`
ani bibliotek Haskell, więc `apk_built=false` i `native_artifacts_present=false`.

To nie blokuje integracji kontraktowej z backendem, ale blokuje uczciwe oznaczenie
fizycznego buildu Androida jako PASS.

Kontrolę można powtórzyć po pobraniu źródła:

```bash
python3 scripts/verify_cisza_source.py /ścieżka/do/simplex-chat-master \
  --archive /ścieżka/do/simplex-chat-master.zip
```

Skrypt kończy się kodem `0` wyłącznie po zgodności wymaganych plików, liczby plików,
rozmiaru drzewa i SHA-256 archiwum. Obecność artefaktów natywnych jest raportowana
oddzielnie i nie jest udawana przez samą obecność kodu źródłowego.

## Bezpieczeństwo

SMS Gateway przyjmuje wyłącznie wcześniej zaszyfrowany `ciphertext_b64`, identyfikator
klucza odbiorcy i identyfikator konwersacji. Nie odszyfrowuje wiadomości i nie
realizuje automatycznego kasowania konta. Dostarczenie wymaga osobnego,
uwierzytelnionego adaptera SimpleX/CISZA.
