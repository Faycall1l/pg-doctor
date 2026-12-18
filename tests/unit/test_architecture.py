"""Enforce the dependency rules in AGENTS.md and docs/ARCHITECTURE.md."""

import ast
from pathlib import Path

import pytest

PKG = Path(__file__).parents[2] / "src" / "pgdoctor"

# Package-internal modules each layer may import from.
ALLOWED = {
    "core": {"core"},
    "sources": {"core", "sources"},
    "fetch": {"core", "fetch"},
    "kg": {"core", "sources", "kg"},
    "build": {"core", "fetch", "sources", "kg", "build"},
    "agent": {"core", "kg", "agent"},
    # eval scores diagnostics' value comparison too (diagnostics.values).
    "eval": {"core", "kg", "agent", "diagnostics", "eval"},
    "diagnostics": {"core", "kg", "diagnostics"},
}


def internal_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    found: set[str] = set()
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        for name in names:
            parts = name.split(".")
            if parts[0] == "pgdoctor" and len(parts) > 1:
                found.add(parts[1])
    return found


def test_every_layer_is_registered() -> None:
    layers = {p.name for p in PKG.iterdir() if p.is_dir() and not p.name.startswith("_")}
    assert layers <= ALLOWED.keys(), f"add rules for {layers - ALLOWED.keys()}"


@pytest.mark.parametrize("layer", sorted(ALLOWED))
def test_layer_dependencies(layer: str) -> None:
    for module in (PKG / layer).rglob("*.py"):
        bad = internal_imports(module) - ALLOWED[layer]
        assert not bad, f"{module.relative_to(PKG)} imports {bad}"
