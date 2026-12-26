#!/usr/bin/env bash
set -Eeuo pipefail
: "\${JASMIN_HTTP_URL:=http://127.0.0.1:1401}"
: "\${JASMIN_USERNAME:?Set JASMIN_USERNAME}"
: "\${JASMIN_PASSWORD:?Set JASMIN_PASSWORD}"
: "\${SMPP_HOST:?Set SMPP_HOST from the licensed operator}"
: "\${SMPP_PORT:=2775}"
: "\${SMPP_SYSTEM_ID:?Set SMPP_SYSTEM_ID supplied by operator}"
: "\${SMPP_PASSWORD:?Set SMPP_PASSWORD supplied by operator}"
command -v curl >/dev/null || { echo "curl is required" >&2; exit 1; }
code="$(curl --silent --show-error -o /dev/null -w '%{http_code}' --connect-timeout 4 --max-time 8 "\${JASMIN_HTTP_URL}/" || true)"
case "$code" in 2??|3??|4??) ;; *) echo "Jasmin HTTP API unreachable" >&2; exit 1 ;; esac
echo "Jasmin reachable; operator fields exist; no credentials printed."
echo "Create SMPP connector and HTTP user through jCli; verify TLS, bind_transceiver, TPS and DLR callback."
