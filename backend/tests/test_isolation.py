"""Data-leakage guard: MIRROR's code must never import targets/ or evaluation/.

Two independent checks, so that one broken tool can't silently disable the guard:
1. import-linter contracts from pyproject.toml (static import graph).
2. Our own AST scan, which also catches ``importlib.import_module("targets...")`` and
   ``__import__`` with a string literal, which import-linter does not see.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
MIRROR_SRC = REPO / "backend" / "mirror"
FORBIDDEN = ("targets", "evaluation")


def _is_forbidden(module: str) -> bool:
    return any(module == f or module.startswith(f + ".") for f in FORBIDDEN)


def find_forbidden_imports(root: Path) -> list[str]:
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.stmt | ast.expr):
                continue
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            elif isinstance(node, ast.Call):
                func = node.func
                fname = getattr(func, "attr", None) or getattr(func, "id", None)
                if fname in {"import_module", "__import__"} and node.args:
                    arg = node.args[0]
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        names = [arg.value]
            for name in names:
                if _is_forbidden(name):
                    violations.append(f"{path.relative_to(root)}:{node.lineno}: {name}")
    return violations


def test_mirror_has_no_forbidden_imports() -> None:
    assert MIRROR_SRC.is_dir()
    assert find_forbidden_imports(MIRROR_SRC) == []


@pytest.mark.parametrize(
    "source",
    [
        "import targets.calculator.rules\n",
        "from targets.pricing import rules\n",
        "from evaluation.ground_truth import ground_truth\n",
        "import importlib\nimportlib.import_module('targets.pricing.rules')\n",
        "__import__('evaluation')\n",
    ],
)
def test_scanner_catches_planted_import(tmp_path: Path, source: str) -> None:
    (tmp_path / "leak.py").write_text(source)
    assert len(find_forbidden_imports(tmp_path)) == 1


def test_scanner_allows_lookalike_names(tmp_path: Path) -> None:
    (tmp_path / "ok.py").write_text("import targets_extra\nfrom .targets import x\n")
    assert find_forbidden_imports(tmp_path) == []


def test_import_linter_contracts_pass() -> None:
    lint_imports = Path(sys.executable).parent / "lint-imports"
    env = {**os.environ, "PYTHONPATH": f"{REPO / 'backend'}{os.pathsep}{REPO}"}
    result = subprocess.run(
        [str(lint_imports)], cwd=REPO, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "BROKEN" not in result.stdout
