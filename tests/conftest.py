"""Test-wide guards: no test may reach the network or pick up a real API key by accident.

Applied to every test not marked `live`. Loopback connections stay allowed because asyncio's
self-pipe uses them on Windows; every other connection attempt fails the test loudly.
`httpx2.MockTransport` uses no sockets, so the offline provider tests are unaffected.
"""

import socket
from collections.abc import Callable
from typing import Any

import pytest

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _host(address: object) -> object:
    return address[0] if isinstance(address, tuple) and address else address


def _guard(real: Callable[..., Any]) -> Callable[..., Any]:
    def guarded(self: socket.socket, address: Any, *args: Any, **kwargs: Any) -> Any:
        if _host(address) not in _LOOPBACK:
            raise AssertionError("tests must not open network connections")
        return real(self, address, *args, **kwargs)

    return guarded


@pytest.fixture(autouse=True)
def _no_network_and_no_real_key(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    if request.node.get_closest_marker("live") is not None:
        yield
        return
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)  # M2.7: the embedding key, too
    monkeypatch.setattr(socket.socket, "connect", _guard(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", _guard(socket.socket.connect_ex))
    yield
