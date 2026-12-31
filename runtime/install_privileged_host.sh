#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "This bootstrap must run as root on the target host." >&2
  exit 77
fi

repo_root=${1:-/opt/sms-gateway}
python_bin=${PYTHON_BIN:-/usr/bin/python3}
runtime_dir=/run/omega
secret_file=/etc/omega/sms-gateway.host.secret
capability_secret_file=/etc/omega/sms-gateway.capability.secret
unit_file=/etc/systemd/system/omega-sms-gateway-host.service
socket_file=${runtime_dir}/sms-gateway.sock

[[ -f "${repo_root}/runtime/omega_privileged_host.py" ]] || {
  echo "Missing runtime/omega_privileged_host.py in ${repo_root}" >&2
  exit 2
}
command -v systemctl >/dev/null || {
  echo "systemd is required on the privileged host" >&2
  exit 2
}

install -d -m 0755 "${runtime_dir}" /etc/omega
if [[ ! -s "${secret_file}" ]]; then
  "${python_bin}" - <<'PY' >"${secret_file}"
import secrets
print(secrets.token_urlsafe(64))
PY
  chmod 0600 "${secret_file}"
fi

if [[ ! -s "${capability_secret_file}" ]]; then
  "${python_bin}" - <<'PY' >"${capability_secret_file}"
import secrets
print(secrets.token_urlsafe(64))
PY
  chmod 0600 "${capability_secret_file}"
fi

cat >"${unit_file}" <<UNIT
[Unit]
Description=Omega SMS Gateway capability host
After=local-fs.target
Before=network.target

[Service]
Type=simple
User=root
Group=root
ExecStart=${python_bin} ${repo_root}/runtime/omega_privileged_host.py --socket ${socket_file} --secret-file ${secret_file} --capability-secret-file ${capability_secret_file}
Restart=on-failure
RestartSec=2
UMask=0077
NoNewPrivileges=false
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/run/omega /etc/omega /sys/fs/cgroup /var/run/netns
RestrictAddressFamilies=AF_UNIX AF_NETLINK
CapabilityBoundingSet=CAP_NET_ADMIN CAP_SYS_ADMIN
AmbientCapabilities=CAP_NET_ADMIN CAP_SYS_ADMIN
LockPersonality=true
MemoryDenyWriteExecute=false

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now omega-sms-gateway-host.service
chmod 0660 "${socket_file}" 2>/dev/null || true
systemctl --no-pager --full status omega-sms-gateway-host.service
