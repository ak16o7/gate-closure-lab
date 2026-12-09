"""The test session must not be able to reach the network."""

import socket

import pytest

BLOCKED = "network access is disabled in tests"


def test_connection_to_a_public_host_is_refused_before_dns() -> None:
    with pytest.raises(RuntimeError, match=BLOCKED):
        socket.create_connection(("www.omie.es", 443), timeout=1)


def test_raw_connect_to_a_public_address_is_refused() -> None:
    with socket.socket() as sock, pytest.raises(RuntimeError, match=BLOCKED):
        sock.connect(("192.0.2.1", 80))  # TEST-NET-1, never routable


def test_connect_ex_to_a_public_address_is_refused() -> None:
    with socket.socket() as sock, pytest.raises(RuntimeError, match=BLOCKED):
        sock.connect_ex(("192.0.2.1", 80))


def test_loopback_connections_still_work() -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        with socket.create_connection(server.getsockname(), timeout=5):
            conn, _ = server.accept()
            conn.close()
