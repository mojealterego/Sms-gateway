# Audyt materiału source-intake — 2026-12-31

## Zakres

Audyt obejmuje dziesięć archiwów przekazanych do integracji z `Sms-gateway`. Materiał został oceniony pod kątem: bezpośredniej przydatności dla bramy SMS, bezpieczeństwa, zgodności z istniejącymi kontraktami, ryzyka prawnego i kosztowego oraz możliwości wdrożenia bez pozornego adaptera.

## Decyzje

| Materiał | Klasyfikacja | Decyzja dla Sms-gateway | Uzasadnienie |
|---|---|---|---|
| `mini-mobile-7-main.zip` | infrastruktura laboratoryjna LTE/5G | KNOWLEDGE_ONLY | Open5GS/Kamailio/UE/RAN mogą wspierać przyszły lab operatorski, ale nie są adapterem SMS i wymagają uprzywilejowanej sieci, sprzętu/RAN oraz osobnych testów. |
| `mobile-mcp-main.zip` | MCP/mobile automation | DEFERRED_ADAPTER | Potencjalnie przydatne tylko dla osobnego agenta mobilnego. Nie może otrzymać sekretów SMS, numerów ani dostępu do produkcyjnego backendu bez allowlisty narzędzi i tenant-scope. |
| `Skype4Py-master.zip` | stary klient Skype Python | REJECT_RUNTIME | Nie jest transportem SMS, opiera się na historycznym Skype Desktop API i nie stanowi bezpiecznej podstawy dla współczesnego backendu. |
| `sevabot-master.zip` | historyczny bot Skype | REJECT_RUNTIME | Projekt z 2014 r.; brak zgodności z obecnym API, brak związku z kontraktem SMS Gateway i brak podstaw do wdrożenia produkcyjnego. |
| `Skype-Clone-master.zip` | aplikacja Flutter | REJECT_RUNTIME | Aplikacja kliencka, nie backendowy transport SMS. Nie należy kopiować kodu UI do FastAPI ani traktować go jako implementacji komunikatora. |
| `skypeopensource2-master.zip` | historyczna aplikacja C# | REJECT_RUNTIME | Kod desktopowy z 2016 r., bez kontraktu dla PostgreSQL/RabbitMQ i bez przydatnego adaptera operatorskiego. |
| `skype-docs-main.zip` | dokumentacja Skype | KNOWLEDGE_ONLY | Dokumentacja nie jest kodem wykonawczym i nie dostarcza legalnego/technicznego transportu do Sms-gateway. |
| `OfficeDocs-SkypeForBusiness-live.zip` | archiwalna dokumentacja Microsoft | KNOWLEDGE_ONLY | Materiał dokumentacyjny z 2017 r.; nie może być źródłem aktualnych założeń API ani poświadczeń. |
| `VirtualPhoneNumber-main.zip` | lista publicznych numerów SMS | REJECT_SECURITY | Publiczne serwisy odbioru OTP grożą przejęciem kodów, naruszeniem prywatności, fraudem i brakiem kontroli nad numerem. Nie wolno ich integrować. |
| `High-Delivery-Non-VoIP-Numbers-for-Telegram-WhatsApp-Google-OTP-main.zip` | oferta komercyjna numerów/eSIM | EXTERNAL_PROVIDER_REVIEW | README zawiera twierdzenia marketingowe i płatne odnośniki, ale nie dostarcza API, SLA, dowodu własności numerów, procedury KYC ani kontraktu operatorskiego. Nie wolno automatyzować zakupu ani używać numerów bez weryfikacji dostawcy. |

## Wniosek architektoniczny

Żaden z dziesięciu materiałów nie może zostać bezpośrednio podłączony do aktualnego runtime SMS Gateway. Najbliżej domeny jest `mini-mobile-7`, ale jest to laboratorium sieci mobilnej, a nie provider SMS. Można je rozważyć dopiero jako osobny, odizolowany profil laboratoryjny z własnymi fixture’ami i testami, bez dostępu do produkcyjnych sekretów.

`mobile-mcp` może być analizowany w projekcie agenta mobilnego, nie w ścieżce wysyłki SMS. Pozostałe materiały pozostają referencją lub kwarantanną.

## Kontrole bezpieczeństwa

- Publiczne serwisy OTP nie są źródłem numerów dla tenantów.
- Nie zapisano żadnych kluczy, haseł, tokenów ani numerów produkcyjnych.
- Nie dodano żadnego providera ani fallbacku do kodu backendu.
- Nie zmieniono kontraktów PostgreSQL/RabbitMQ, outboxa, Android Gateway ani Jasmin.
- Status żadnego materiału nie jest PASS.

## Dowody

Pełne archiwa i ich sumy są rejestrowane w:
`vendor/source-intake/2026-12-31-skype/MANIFEST.sha256`

Status plików zapisanych w repozytorium pozostaje jawnie oddzielony od plików pozostawionych poza repozytorium z powodu limitu transferu GitHub.
