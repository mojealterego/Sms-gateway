"""Run repository SQL migrations through the Omega local SQL endpoint."""

from __future__ import annotations

import argparse
from pathlib import Path

from runtime.omega_pg_server import _split_statements
from runtime.omega_psql import query


def main() -> int:
    parser = argparse.ArgumentParser(prog="omega-migrate")
    parser.add_argument("--directory", default="db/migrations")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--database", default="gateway")
    parser.add_argument("--username", default="omega")
    args = parser.parse_args()
    migrations = sorted(Path(args.directory).glob("*.sql"))
    if not migrations:
        raise SystemExit(f"No SQL migrations found in {args.directory}")
    for path in migrations:
        for statement in _split_statements(path.read_text(encoding="utf-8")):
            query(args.host, args.port, args.username, args.database, statement)
        print(f"APPLIED {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
