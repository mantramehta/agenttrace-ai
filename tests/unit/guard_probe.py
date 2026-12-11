"""Run in a subprocess by test_test_guards.py (not collected by default: no test_ prefix)."""

import os
import socket

import pytest


def test_probe_key_is_absent() -> None:
    assert "ANTHROPIC_API_KEY" not in os.environ


def test_probe_external_connection_is_blocked() -> None:
    with pytest.raises(AssertionError, match="network"):
        socket.socket().connect(("93.184.216.34", 80))
    with pytest.raises(AssertionError, match="network"):
        socket.socket().connect_ex(("93.184.216.34", 80))
