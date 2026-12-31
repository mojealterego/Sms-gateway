# Source intake — 2026-12-31

Źródła przekazane do analizy dla integracji SMS Gateway. Archiwa są przechowywane wyłącznie jako materiały wejściowe; nie oznaczają automatycznej zgodności ani wdrożenia do runtime.

## Zasada integracji

Materiały Skype/mobile/OTP nie są kopiowane do backendu bez audytu kontraktów, licencji, bezpieczeństwa i testów. Integracja produkcyjna wymaga osobnego adaptera oraz testów tenant-scope, sekretów, rate limitów i ochrony przed nadużyciem numerów.

## Stan

- 7 archiwów zapisano bezpośrednio w tym katalogu.
- 3 duże archiwa (Skype-Clone-master.zip, skype-docs-main.zip, skypeopensource2-master.zip) pozostają w źródłowym intake i są zarejestrowane w MANIFEST.sha256; nie zostały zapisane w tym commicie z powodu limitu transferu obiektu GitHub.
- Żaden materiał nie jest oznaczony jako PASS ani jako gotowa integracja.
