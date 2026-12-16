"""Start the read-only API locally:

    uv run --env-file .env python -m agenttrace.api            # http://127.0.0.1:8000/docs

Binds to 127.0.0.1 by default. Another address needs `--allow-non-loopback`, because the API has
no authentication (see agenttrace.api.app). Database settings come from AGENTTRACE_DB_*.
"""

import argparse
import ipaddress
import sys
from collections.abc import Sequence


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agenttrace.api")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--allow-non-loopback",
        action="store_true",
        help="bind to a non-loopback address (the API has NO authentication)",
    )
    args = parser.parse_args(argv)
    if not _is_loopback(args.host) and not args.allow_non_loopback:
        print(
            "refused: the API has no authentication; bind to 127.0.0.1, or pass "
            "--allow-non-loopback deliberately",
            file=sys.stderr,
        )
        return 2
    import uvicorn

    from agenttrace.api.app import create_app

    uvicorn.run(create_app(), host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
