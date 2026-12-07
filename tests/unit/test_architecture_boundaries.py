"""Enforces the dependency rule (AGENTS.md section 2, D): imports point inward only.

domain/       -> stdlib + domain
application/  -> stdlib + domain + application
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "perichain"
STDLIB = set(sys.stdlib_module_names)

# layer -> perichain sub-packages it may import
ALLOWED = {"domain": {"domain"}, "application": {"domain", "application"}}

# Known violations that predate this test. Each entry is debt: remove it when fixed.
# Keep the list short and never add to it without an ADR.
BASELINE: set[str] = set()


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append(node.module)
    return found


def _violations(layer: str) -> list[str]:
    bad: list[str] = []
    for path in sorted((SRC / layer).rglob("*.py")):
        for module in _imports(path):
            top, _, rest = module.partition(".")
            if top in STDLIB or top == "__future__":
                continue
            sub = rest.partition(".")[0]
            if top == "perichain" and sub in ALLOWED[layer]:
                continue
            bad.append(f"{path.relative_to(SRC.parent.parent)}: imports {module}")
    return bad


@pytest.mark.parametrize("layer", sorted(ALLOWED))
def test_layer_imports_only_inward(layer: str) -> None:
    new = [v for v in _violations(layer) if v not in BASELINE]
    assert not new, f"{layer}/ breaks the dependency rule:\n" + "\n".join(new)
