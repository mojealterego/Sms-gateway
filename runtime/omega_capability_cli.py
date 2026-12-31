"""Issue short-lived OMEGA userspace capability tokens."""
from __future__ import annotations

import argparse
from pathlib import Path

try:
    from .omega_capabilities import CapabilityAuthority, OMEGA_CAP_NET_ADMIN
except ImportError:
    from omega_capabilities import CapabilityAuthority, OMEGA_CAP_NET_ADMIN


def main() -> int:
    parser = argparse.ArgumentParser(prog="omega-capability")
    parser.add_argument("--secret-file", required=True)
    parser.add_argument("--subject", required=True)
    parser.add_argument("--resource", choices=("network", "cgroup"), required=True)
    parser.add_argument("--ttl", type=int, default=300)
    args = parser.parse_args()
    secret = Path(args.secret_file).read_bytes().strip()
    scope = OMEGA_CAP_NET_ADMIN if args.resource == "network" else "omega.cgroup.admin"
    token = CapabilityAuthority(secret).issue(
        subject=args.subject,
        scopes=(scope,),
        resource=args.resource,
        ttl_seconds=args.ttl,
    )
    print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
