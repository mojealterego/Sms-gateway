#!/usr/bin/env bash
set -Eeuo pipefail

# Run manually after Jasmin is healthy:
# docker compose exec jasmin bash /usr/local/bin/bootstrap-jasmin.sh
#
# This script is idempotent for resources it owns. It refuses to overwrite
# conflicting route orders or HTTP connectors and never prints credentials.

require_env() {
  local name="$1"
  if [[ -z "${!name:-}" ]]; then
    printf 'Missing required environment variable: %s\n' "$name" >&2
    exit 2
  fi
}

require_env JASMIN_JCLI_PASS
require_env JASMIN_API_PASS
require_env SMPP_PRIMARY_HOST
require_env SMPP_PRIMARY_USER
require_env SMPP_PRIMARY_PASS

: "${JCLI_HOST:=127.0.0.1}"
: "${JCLI_PORT:=8990}"
: "${JCLI_USER:=jcliadmin}"
: "${JASMIN_API_USER:=japi_user}"
: "${SMPP_PRIMARY_CID:=pl_primary_smpp}"
: "${SMPP_PRIMARY_PORT:=3550}"
: "${SMPP_PRIMARY_SSL:=no}"
: "${SMPP_PRIMARY_TPS:=5}"
: "${SMPP_BACKUP_CID:=pl_backup_smpp}"
: "${SMPP_BACKUP_PORT:=3550}"
: "${SMPP_BACKUP_SSL:=no}"
: "${SMPP_BACKUP_TPS:=5}"
: "${JASMIN_MO_CALLBACK_URL:=}"
: "${JASMIN_MO_TOKEN:=}"
: "${JASMIN_MO_HTTP_METHOD:=POST}"
: "${JASMIN_GROUP_ID:=app_group}"
: "${JASMIN_FILTER_ID:=gateway_all}"
: "${JASMIN_MO_CONNECTOR_ID:=backend_mo_hook}"
: "${JASMIN_MO_ROUTE_ORDER:=0}"
: "${JASMIN_FAILOVER_ROUTE_ORDER:=10}"

export JCLI_HOST JCLI_PORT JCLI_USER JASMIN_JCLI_PASS
export JASMIN_API_USER JASMIN_API_PASS
export SMPP_PRIMARY_CID SMPP_PRIMARY_HOST SMPP_PRIMARY_PORT
export SMPP_PRIMARY_USER SMPP_PRIMARY_PASS SMPP_PRIMARY_SSL SMPP_PRIMARY_TPS
export SMPP_BACKUP_CID SMPP_BACKUP_HOST SMPP_BACKUP_PORT
export SMPP_BACKUP_USER SMPP_BACKUP_PASS SMPP_BACKUP_SSL SMPP_BACKUP_TPS
export JASMIN_MO_CALLBACK_URL JASMIN_MO_TOKEN JASMIN_MO_HTTP_METHOD JASMIN_GROUP_ID
export JASMIN_FILTER_ID JASMIN_MO_CONNECTOR_ID JASMIN_MO_ROUTE_ORDER
export JASMIN_FAILOVER_ROUTE_ORDER

python3 <<'PY'
import os
import re
import select
import socket
import sys
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

def env(name, default=""):
    return os.environ.get(name, default)

def required(name):
    value = env(name).strip()
    if not value:
        raise RuntimeError(f"Missing required setting: {name}")
    if "\r" in value or "\n" in value:
        raise RuntimeError(f"Invalid newline in setting: {name}")
    return value

def safe_id(name, value):
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value):
        raise RuntimeError(f"Invalid identifier format: {name}")

class JCli:
    def __init__(self):
        self.sock = socket.create_connection(
            (env("JCLI_HOST", "127.0.0.1"), int(env("JCLI_PORT", "8990"))),
            timeout=8,
        )
        self.sock.setblocking(False)
        self.buffer = b""

    def read_until(self, markers, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            text = self.buffer.decode("utf-8", "replace")
            for marker in markers:
                if marker in text:
                    index = text.rfind(marker) + len(marker)
                    result = text[:index]
                    self.buffer = self.buffer[index:].encode()
                    return result
            ready, _, _ = select.select([self.sock], [], [], max(0, deadline-time.monotonic()))
            if not ready:
                continue
            chunk = self.sock.recv(8192)
            if not chunk:
                raise RuntimeError("Jasmin jCli closed the connection")
            self.buffer += chunk
        raise TimeoutError("Timed out waiting for Jasmin jCli prompt")

    def send(self, line):
        if "\r" in line or "\n" in line:
            raise RuntimeError("Refusing multiline jCli command")
        self.sock.sendall((line + "\r\n").encode())

    def authenticate(self):
        greeting = self.read_until([b"Username:", b"jcli : "], timeout=10)
        if "Username:" in greeting:
            self.send(required("JCLI_USER"))
            self.read_until([b"Password:"], timeout=5)
            self.send(required("JASMIN_JCLI_PASS"))
            welcome = self.read_until([b"jcli : "], timeout=8)
            if "Welcome to Jasmin console" not in welcome:
                raise RuntimeError("jCli authentication was not confirmed")
        elif "jcli : " not in greeting:
            raise RuntimeError("Unexpected jCli greeting")

    def command(self, command):
        self.send(command)
        response = self.read_until([b"jcli : "], timeout=12)
        self.check_response(response, command)
        return response

    def interactive(self, command, fields):
        self.send(command)
        response = self.read_until([b"> "], timeout=8)
        combined = response
        for line in fields:
            self.send(line)
            response = self.read_until([b"> "], timeout=8)
            combined += response
        self.send("ok")
        response = self.read_until([b"jcli : "], timeout=12)
        combined += response
        self.check_response(combined, command)
        return combined

    @staticmethod
    def check_response(response, command):
        lowered = response.lower()
        failures = (
            "authentication failed", "unknown command", "unknown connector",
            "error:", "traceback", "you must set these options",
            "already exists", "not found",
        )
        if any(item in lowered for item in failures):
            raise RuntimeError(f"jCli rejected operation {command!r}; response redacted to protect credentials.")

    def close(self):
        try:
            self.send("quit")
        except OSError:
            pass
        self.sock.close()

def contains_id(listing, identifier):
    return re.search(r"(?m)^\s*#" + re.escape(identifier) + r"(?:\s|$)", listing) is not None

def ensure_group(cli, gid):
    listing = cli.command("group -l")
    if not contains_id(listing, gid):
        cli.interactive("group -a", [f"gid {gid}"])
        print("Created Jasmin application group.")

def ensure_user(cli, uid, username, password, gid):
    listing = cli.command("user -l")
    exists = contains_id(listing, uid)
    mode = f"user -u {uid}" if exists else "user -a"
    fields = [
        f"username {username}", f"password {password}", f"gid {gid}",
        "mt_messaging_cred authorization http_send yes",
        "mt_messaging_cred authorization http_dlr_method yes",
        "mt_messaging_cred authorization dlr_level yes",
        "mt_messaging_cred authorization http_long_content yes",
        "mt_messaging_cred valuefilter priority ^[0-3]$",
    ]
    if not exists:
        fields.append(f"uid {uid}")
    cli.interactive(mode, fields)
    print("Jasmin HTTP API user configured.")

def ensure_smpp(cli, cid, host, port, username, password, ssl, tps):
    for name, value in (("SMPP connector id", cid), ("SMPP host", host), ("SMPP username", username)):
        if not value or "\r" in value or "\n" in value:
            raise RuntimeError(f"Invalid {name}")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", cid):
        raise RuntimeError("Invalid SMPP connector identifier")
    if not port.isdigit() or not (1 <= int(port) <= 65535):
        raise RuntimeError(f"Invalid SMPP port for {cid}")
    if ssl.lower() not in ("yes", "no", "true", "false"):
        raise RuntimeError(f"Invalid SSL flag for {cid}")
    if not tps.isdigit() or not (1 <= int(tps) <= 1000):
        raise RuntimeError(f"Invalid TPS limit for {cid}")

    listing = cli.command("smppccm -l")
    exists = contains_id(listing, cid)
    mode = f"smppccm -u {cid}" if exists else "smppccm -a"
    if exists:
        cli.command(f"smppccm -0 {cid}")
    fields = [
        f"host {host}", f"port {port}",
        f"username {username}", f"password {password}",
        "bind transceiver", f"ssl {ssl.lower()}",
        f"submit_throughput {tps}", "dlr_msgid 0", "logprivacy yes",
    ]
    if not exists:
        fields.insert(0, f"cid {cid}")
    cli.interactive(mode, fields)
    cli.command(f"smppccm -1 {cid}")
    print(f"SMPP connector configured and start requested: {cid}")

def ensure_filter(cli, fid):
    listing = cli.command("filter -l")
    if not contains_id(listing, fid):
        cli.interactive("filter -a", ["type TransparentFilter", f"fid {fid}"])
        print("Created transparent routing filter.")

def ensure_mt_route(cli, order, expected_type, expected_connectors, fid, rate="0.0"):
    listing = cli.command("mtrouter -l")
    if re.search(r"(?m)^\s*#" + re.escape(str(order)) + r"\s", listing):
        details = cli.command(f"mtrouter -s {order}")
        if expected_type.lower() not in details.lower() or any(c not in details for c in expected_connectors):
            raise RuntimeError(
                f"MT route order {order} is already occupied by a different route; "
                "refusing to overwrite existing routing."
            )
        return
    if expected_type == "DefaultRoute":
        fields = ["type DefaultRoute", f"connector smppc({expected_connectors[0]})", f"rate {rate}"]
    else:
        fields = [
            f"order {order}", f"type {expected_type}", f"filters {fid}",
            "connectors " + ";".join(f"smppc({item})" for item in expected_connectors),
            f"rate {rate}",
        ]
    cli.interactive("mtrouter -a", fields)

def ensure_mo_route(cli, order, connector_id):
    if str(order) != "0":
        raise RuntimeError("Jasmin DefaultRoute is fixed at order 0; set JASMIN_MO_ROUTE_ORDER=0")
    listing = cli.command("morouter -l")
    if re.search(r"(?m)^\s*#" + re.escape(str(order)) + r"\s", listing):
        details = cli.command(f"morouter -s {order}")
        if f"http({connector_id})" not in details:
            raise RuntimeError(
                f"MO route order {order} is occupied by a different route; refusing overwrite."
            )
        return
    cli.interactive("morouter -a", [
        "type DefaultRoute", f"connector http({connector_id})",
    ])

def ensure_mo_connector(cli, cid, url, method):
    listing = cli.command("httpccm -l")
    if contains_id(listing, cid):
        details = cli.command(f"httpccm -s {cid}")
        if url not in details or method.upper() not in details:
            raise RuntimeError(
                f"HTTP connector {cid} exists with different settings; "
                "remove/update it deliberately before retrying."
            )
        return
    cli.interactive("httpccm -a", [f"cid {cid}", f"url {url}", f"method {method.upper()}"])

def main():
    primary = (
        required("SMPP_PRIMARY_CID"), required("SMPP_PRIMARY_HOST"),
        required("SMPP_PRIMARY_PORT"), required("SMPP_PRIMARY_USER"),
        required("SMPP_PRIMARY_PASS"), env("SMPP_PRIMARY_SSL", "no"),
        env("SMPP_PRIMARY_TPS", "5"),
    )
    backup_host = env("SMPP_BACKUP_HOST").strip()
    backup = None
    if backup_host:
        backup = (
            required("SMPP_BACKUP_CID"), backup_host,
            required("SMPP_BACKUP_PORT"), required("SMPP_BACKUP_USER"),
            required("SMPP_BACKUP_PASS"), env("SMPP_BACKUP_SSL", "no"),
            env("SMPP_BACKUP_TPS", "5"),
        )
    elif any(env(k).strip() for k in ("SMPP_BACKUP_USER", "SMPP_BACKUP_PASS")):
        raise RuntimeError("Backup SMPP credentials were supplied without SMPP_BACKUP_HOST")

    api_user = env("JASMIN_API_USER", "japi_user")
    api_pass = required("JASMIN_API_PASS")
    group_id = env("JASMIN_GROUP_ID", "app_group")
    filter_id = env("JASMIN_FILTER_ID", "gateway_all")
    for name, value in (("API user", api_user), ("group id", group_id), ("filter id", filter_id)):
        safe_id(name, value)

    cli = JCli()
    try:
        cli.authenticate()
        ensure_group(cli, group_id)
        ensure_user(cli, api_user, api_user, api_pass, group_id)
        ensure_smpp(cli, *primary)
        if backup:
            ensure_smpp(cli, *backup)
        ensure_filter(cli, filter_id)

        if backup:
            ensure_mt_route(
                cli, env("JASMIN_FAILOVER_ROUTE_ORDER", "10"),
                "FailoverMTRoute", [primary[0], backup[0]], filter_id,
            )
            ensure_mt_route(cli, "0", "DefaultRoute", [primary[0]], filter_id)
        else:
            ensure_mt_route(cli, "0", "DefaultRoute", [primary[0]], filter_id)

        callback = env("JASMIN_MO_CALLBACK_URL").strip()
        if callback:
            token = required("JASMIN_MO_TOKEN")
            if len(token) < 32:
                raise RuntimeError("JASMIN_MO_TOKEN must contain at least 32 characters")
            parts = urlsplit(callback)
            private_backend = (
                parts.scheme == "http"
                and parts.hostname == "backend"
                and parts.port == 8000
            )
            if not (parts.scheme == "https" or private_backend) or not parts.hostname or parts.username or parts.password or parts.fragment:
                raise RuntimeError("JASMIN_MO_CALLBACK_URL must use HTTPS or http://backend:8000 without credentials/fragments")
            query = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=False)
            if any(key == "token" for key, _ in query):
                raise RuntimeError("Do not include token in JASMIN_MO_CALLBACK_URL; bootstrap adds it securely")
            query.append(("token", token))
            callback = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))
            method = env("JASMIN_MO_HTTP_METHOD", "POST").upper()
            if method not in ("GET", "POST"):
                raise RuntimeError("JASMIN_MO_HTTP_METHOD must be GET or POST")
            connector_id = env("JASMIN_MO_CONNECTOR_ID", "backend_mo_hook")
            safe_id("MO connector id", connector_id)
            ensure_mo_connector(cli, connector_id, callback, method)
            ensure_mo_route(cli, env("JASMIN_MO_ROUTE_ORDER", "0"), connector_id)
            print("Authenticated native MO route configured; callback URL token is not printed.")
        else:
            print("MO route skipped: JASMIN_MO_CALLBACK_URL is not configured.")

        result = cli.command("persist")
        if "persisted" not in result.lower():
            raise RuntimeError("Jasmin did not confirm configuration persistence")
        print("Jasmin provisioning persisted. Credentials were not printed.")
    finally:
        cli.close()

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Jasmin provisioning failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
PY
