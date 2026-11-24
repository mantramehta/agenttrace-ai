"""Smoke tests: both packages are installed and importable."""

import agenttrace
import shopdesk


def test_agenttrace_importable_with_version() -> None:
    assert isinstance(agenttrace.__version__, str)
    assert agenttrace.__version__


def test_shopdesk_importable() -> None:
    assert shopdesk.__name__ == "shopdesk"
