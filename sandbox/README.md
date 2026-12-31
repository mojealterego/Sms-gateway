# SMS Gateway sandbox

Deterministyczny emulator offline dla kontraktu Android SIM/LTE.

Emulator:

- nie łączy się z Internetem ani prawdziwymi operatorami;
- obsługuje sloty SIM 1–3;
- tworzy idempotentne identyfikatory `LAB-<message_id>`;
- generuje podpisane webhooki `sms:sent`, `sms:delivered`, `sms:failed` i `sms:received`;
- pozwala testować replay, duplikaty, kolejność zdarzeń oraz timeout przed i po przyjęciu;
- jest testowym profilem `LTE_5G_LAB`, a nie produkcyjnym providerem SMS.

Uruchomienie testów:

    PYTHONPATH=. pytest -q sandbox/tests

Wymagany jest jawny tryb laboratoryjny. Worker produkcyjny nie kieruje wiadomości do tego emulatora.