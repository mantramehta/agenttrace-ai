"""The test-wide guards in tests/conftest.py really remove the key and block the network."""

import os
import subprocess
import sys
from pathlib import Path

PROBE = Path(__file__).with_name("guard_probe.py")
ROOT = Path(__file__).resolve().parents[2]


def test_a_real_key_in_the_parent_environment_is_invisible_and_the_network_is_blocked() -> None:
    env = {**os.environ, "ANTHROPIC_API_KEY": "sk-ant-api03-parent-env-canary-0000000000"}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", str(PROBE), "-q", "-p", "no:cacheprovider"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout[-1500:]
    assert "2 passed" in done.stdout
