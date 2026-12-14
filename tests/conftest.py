"""Session-wide test configuration.

* Tests never touch the network: every connection or DNS lookup that targets a
  non-loopback host raises immediately, locally and in CI.
* Hypothesis is derandomised, so every run explores the same examples.
"""

import ipaddress
import os
import socket
from typing import Any

import pytest
from hypothesis import settings

settings.register_profile(
    "deterministic", derandomize=True, deadline=None, database=None, print_blob=True
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "deterministic"))

NETWORK_BLOCKED_MESSAGE = "network access is disabled in tests"

_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex
_real_getaddrinfo = socket.getaddrinfo


def _is_loopback_host(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", errors="replace")
    if not isinstance(host, str):
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _is_local_address(address: object) -> bool:
    if isinstance(address, str | bytes):  # AF_UNIX socket path
        return True
    return isinstance(address, tuple) and bool(address) and _is_loopback_host(address[0])


def _refuse(target: object) -> RuntimeError:
    return RuntimeError(f"{NETWORK_BLOCKED_MESSAGE}: attempted to reach {target!r}")


def _guarded_connect(self: socket.socket, address: Any) -> None:
    if not _is_local_address(address):
        raise _refuse(address)
    _real_connect(self, address)


def _guarded_connect_ex(self: socket.socket, address: Any) -> int:
    if not _is_local_address(address):
        raise _refuse(address)
    return _real_connect_ex(self, address)


def _guarded_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
    if host is not None and not _is_loopback_host(host):
        raise _refuse(host)
    return _real_getaddrinfo(host, *args, **kwargs)


def pytest_configure(config: pytest.Config) -> None:
    socket.socket.connect = _guarded_connect  # type: ignore[method-assign]
    socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign]
    socket.getaddrinfo = _guarded_getaddrinfo


def pytest_unconfigure(config: pytest.Config) -> None:
    socket.socket.connect = _real_connect  # type: ignore[method-assign]
    socket.socket.connect_ex = _real_connect_ex  # type: ignore[method-assign]
    socket.getaddrinfo = _real_getaddrinfo


@pytest.fixture(autouse=True)
def _no_local_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a developer's .env out of the suite: the CLI would otherwise load it, and a token
    set by one test would change what later tests see."""
    import gateclosure.cli

    monkeypatch.setattr(gateclosure.cli, "load_env_file", lambda *a, **k: ())
    for name in ("ESIOS_TOKEN", "ENTSOE_TOKEN"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _same_suite_online_or_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """CI sets GATECLOSURE_OFFLINE. The downloader tests drive a mock transport, never the
    network (the socket guard above sees to that), so the switch must not change what they
    see; the test of the switch itself sets it explicitly."""
    from gateclosure.ingest.downloader import OFFLINE_ENV

    monkeypatch.delenv(OFFLINE_ENV, raising=False)
