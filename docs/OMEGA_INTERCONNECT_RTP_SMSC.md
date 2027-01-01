# Omega interconnect, RTP/SRTP i SMSC

## Wdrożone odpowiedniki

| Obszar | Implementacja | Status |
|---|---|---|
| interconnect operatorski | `runtime/omega_interconnect.py` | PASS-SIM: TLS-only endpoint policy, idempotency, circuit breaker, HMAC receipts |
| RTP | `runtime/omega_rtp.py` | PASS-SIM: RTP v2 encode/decode, sequence, timestamp, SSRC, jitter/loss |
| SRTP | `SrtpContext` | PASS-SIM: AES-GCM authenticated media envelope, replay rejection |
| RTP kernel bypass | `runtime/omega_kernel_bypass.py` | PASS-SIM: capability-gated userspace fast path; AF_XDP/DPDK tylko po wykryciu host capability |
| SMSC | `runtime/omega_smsc.py` | PASS-SIM: MT, MO, idempotency, ENROUTE, DELIVRD/UNDELIV/EXPIRED, podpis MO |

## Granice fizyczne

Interconnect operatora wymaga rzeczywistych danych operatora, certyfikatów,
SIP/SMPP credentials i zgody na ruch. RTP/SRTP wymaga socketów medialnych,
firewalla i konfiguracji NAT/TURN. AF_XDP/DPDK wymaga dostępu do NIC, map BPF
i capability kernela. Żaden z tych warunków nie jest tworzony fikcyjnie przez
repozytorium. W środowisku bez tych uprawnień działają bezpieczne odpowiedniki
userspace i emulatory deterministyczne.

## Wyniki testów

```text
runtime: 49 passed
backend: 374 passed, 4 skipped
```
