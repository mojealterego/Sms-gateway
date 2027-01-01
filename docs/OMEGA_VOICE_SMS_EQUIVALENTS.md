# Omega equivalents: Kamailio, FreeSWITCH, Kannel

## Kamailio → `omega-sbc`

`runtime/omega_sbc.py` is a rootless SIP edge with strict parsing, per-source
rate limiting, verified-CLI policy, DNO rejection and deterministic response
codes. It binds to loopback by default:

```bash
scripts/omega-sbc --host 127.0.0.1 --port 5060 --owned-cli +48123456789
```

It does not forward arbitrary SIP traffic or create authority for a number that
is not owned by the tenant.

## FreeSWITCH → `omega-media`

`runtime/omega_media.py` implements the media-session domain boundary:

- codec negotiation: Opus, PCMA and PCMU;
- explicit `NEW → NEGOTIATING → ACTIVE → ENDED` lifecycle;
- RTP packet/loss/jitter accounting;
- no implicit recording or media exfiltration.

Physical RTP, SRTP, transcoding and carrier interconnect remain adapters for a
host with the required media devices and privileges.

## Kannel → `omega-kannel`

`runtime/omega_kannel.py` provides a local SMPP transceiver boundary with bind,
submit, enquire-link and unbind handling. It stores an auditable submission
record and uses the existing SMPP v3.4 codec policy, including the 8-octet wire
password limit:

```bash
scripts/omega-kannel --host 127.0.0.1 --port 2775
```

It is a local gateway and does not claim delivery to an external SMSC without a
configured operator adapter.

## Verification

```text
runtime voice/SMS tests: 8 passed
existing runtime regression: unchanged and covered by the same test suite
```

The replacements are deliberately policy-first: unsupported kernel, carrier
or hardware capabilities fail closed and are never represented as successful
production delivery.
