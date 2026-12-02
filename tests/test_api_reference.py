"""docs/api.md is the reference scripts/build_api_reference.py makes from the public names' docstrings."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import loupe_scan

ROOT = Path(__file__).parent.parent
REFERENCE = ROOT / "docs" / "api.md"


def _builder() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_api_reference", ROOT / "scripts" / "build_api_reference.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_api_reference_matches_the_docstrings() -> None:
    made: str = _builder().reference()
    assert REFERENCE.read_text(encoding="utf-8") == made, "run: python scripts/build_api_reference.py"


def test_every_public_name_has_a_section() -> None:
    text = REFERENCE.read_text(encoding="utf-8")
    assert all(f"### `{name}" in text or f"## `{name}`" in text for name in loupe_scan.__all__)
