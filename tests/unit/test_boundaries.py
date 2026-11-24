"""Architecture boundary: the generic engine must never depend on the demo agent.

If `agenttrace` imported `shopdesk`, the engine would only work with our own demo
agent, which defeats the goal of evaluating external agents. We parse the source
with `ast` (rather than regex) so comments and strings don't cause false positives.
"""

import ast
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parents[2] / "src" / "agenttrace"
FORBIDDEN = "shopdesk"


def find_forbidden_imports(source: str, forbidden: str = FORBIDDEN) -> list[int]:
    """Return line numbers of imports of `forbidden` (or its submodules)."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        else:
            continue
        if any(n == forbidden or n.startswith(forbidden + ".") for n in names):
            lines.append(node.lineno)
    return lines


def test_detector_catches_violations() -> None:
    """Self-check: the detector must actually flag forbidden imports."""
    bad = "import shopdesk\nfrom shopdesk.agent import x\nimport os, shopdesk.tools\n"
    assert find_forbidden_imports(bad) == [1, 2, 3]


def test_detector_ignores_lookalikes() -> None:
    ok = (
        "import shopdesk_utils\n"
        "from . import shopdesk\n"  # relative import within agenttrace, not the package
        "# import shopdesk\n"
        "x = 'from shopdesk import y'\n"
    )
    assert find_forbidden_imports(ok) == []


def test_agenttrace_never_imports_shopdesk() -> None:
    files = sorted(ENGINE_DIR.rglob("*.py"))
    assert files, f"no engine sources found under {ENGINE_DIR}"
    violations = {
        str(path.relative_to(ENGINE_DIR)): lines
        for path in files
        # utf-8-sig strips a BOM if present (common for files saved by Windows tools).
        if (lines := find_forbidden_imports(path.read_text(encoding="utf-8-sig")))
    }
    assert not violations, f"agenttrace must not import shopdesk: {violations}"
