# GOWM-X — integracja dokumentu PDF

## Wdrożone

| Obszar dokumentu | Implementacja |
|---|---|
| legalny routing SIP i CLI | `backend/app/sip_routing.py`, `POST /api/v1/sip/route`; tylko aktywny i zweryfikowany numer właściciela, DNO odrzucane |
| Vanity / Platinum / Gold / Silver | `translate_alpha_vanity()` i `vanity_evaluation()` w `backend/app/virtual_phone.py` |
| SMPP v3.4 boundary | `backend/app/smpp_codec.py`; limit hasła wire 8 oktetów, walidacja nagłówka PDU |
| DTMF / Goertzel / masking | `backend/app/dtmf.py`; czysta detekcja i maskowanie nieautoryzowanych tonów |
| Reverse-Alias | istniejący `virtual_phone.py` i endpointy reverse-alias; mapowanie pozostaje tenant-scoped |
| telemetry | `backend/app/telemetry.py`; bounded ring z licznikiem overwrite i deterministycznym drain |
| PQC | `backend/app/pqc_policy.py`; ML-KEM/ML-DSA są jawnie `catalog-only`, bez fałszywej kryptografii |
| trwałość | `db/migrations/0012_gowm_x_core.sql` dla polityk SIP i telemetrycznych zdarzeń |

## Świadomie nieudawane elementy

PDF wymienia Kamailio, FreeSWITCH, Kannel, Stalwart, Rust/io_uring, eBPF/XDP,
DPDK, ML-KEM i ML-DSA. Repozytorium zawiera kontrakty, polityki i emulatory,
ale nie twierdzi, że posiada fizyczny operator interconnect, kartę NIC z XDP,
sterownik kernela, natywny provider PQC ani certyfikowane podpisy
STIR/SHAKEN. Profile bez rzeczywistego drivera są oznaczone `catalog-only`.

Wartości typu „5 milionów EPS”, „120 ns” i „100% skuteczności” z dokumentu są
celami projektowymi, a nie wynikami pomiaru. Nie są oznaczane jako PASS bez
benchmarku na docelowym sprzęcie.

## Weryfikacja

```text
backend pytest: 374 passed, 4 skipped
runtime pytest: 42 passed
compileall backend/runtime: PASS
```

Przykład z PDF `1-800-RED-CROSS` zawiera błąd długości. Poprawna translacja
klawiatury telefonicznej to `180073327677`; test i implementacja używają tej
wartości.
