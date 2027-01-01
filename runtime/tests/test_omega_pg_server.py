import asyncio
import socket
import threading

import pytest

from runtime.omega_pg_server import OmegaPgServer
from runtime.omega_postgres import OmegaPostgres
from runtime.omega_psql import query


@pytest.mark.asyncio
async def test_postgres_wire_server_round_trip(tmp_path):
    database = OmegaPostgres(tmp_path / "gateway.db")
    server = OmegaPgServer(database, "127.0.0.1", 0)
    await server.start()
    port = server._server.sockets[0].getsockname()[1]

    task = asyncio.create_task(server.serve_forever())
    try:
        await asyncio.to_thread(query, "127.0.0.1", port, "omega", "gateway", "CREATE TABLE demo (id INTEGER, value TEXT);")
        await asyncio.to_thread(query, "127.0.0.1", port, "omega", "gateway", "INSERT INTO demo VALUES (1, 'ok');")
        result = await asyncio.to_thread(query, "127.0.0.1", port, "omega", "gateway", "SELECT id, value FROM demo;")
        assert "id\tvalue" in result
        assert "1\tok" in result
    finally:
        await server.close()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        database.close()


def test_postgres_server_binds_loopback_only(tmp_path):
    database = OmegaPostgres(tmp_path / "gateway.db")
    server = OmegaPgServer(database)
    assert server.host == "127.0.0.1"
    database.close()
