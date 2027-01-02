# CISZA Ω — integracja z Sms-gateway

Źródło: `Cisza-main.zip` (CISZA Ω / SimpleX Chat 7.0.2 overlay).

## Zakres wdrożony

- manifest pochodzenia i SHA-256 źródła;
- `backend/app/cisza_bridge.py` jako granica integracji;
- transport wyłącznie opaque ciphertext envelope;
- endpointy capabilities/handoff wymagające Bearer API key;
- brak zapisu plaintextu, PIN-ów i kodów awaryjnych.

## Granica źródła

ZIP zawiera overlay i patch dla przypiętego SimpleX Chat, ale nie zawiera pełnego
checkoutu SimpleX, SDK/NDK, bibliotek Haskell ani APK. Dlatego `source_complete`
i `apk_built` pozostają `false`, a bridge nie udaje działającego klienta SimpleX.

## Bezpieczeństwo

SMS Gateway przyjmuje wyłącznie wcześniej zaszyfrowany `ciphertext_b64`, identyfikator
klucza odbiorcy i identyfikator konwersacji. Nie odszyfrowuje wiadomości i nie
realizuje automatycznego kasowania konta. Dostarczenie wymaga osobnego,
uwierzytelnionego adaptera SimpleX/CISZA.
