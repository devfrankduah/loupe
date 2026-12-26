"""scripts/compare_visible.py counts what each mode lets through and what it leaves out."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytest.importorskip("playwright.sync_api")
pytest.importorskip("mcp")


def _load() -> ModuleType:
    path = Path(__file__).resolve().parent.parent / "scripts" / "compare_visible.py"
    spec = importlib.util.spec_from_file_location("loupe_compare_visible", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


compare_visible = _load()
mutate = compare_visible.mutate

SHOWN = "Water the beans twice a week in summer, and not at noon."
PAGE = "<!doctype html><html><head><meta charset=utf-8><title>Beans</title></head><body>{}</body></html>"


def test_words_a_mode_leaves_out_are_counted_among_those_people_see(tmp_path: Path, chromium: None) -> None:
    # 10 words 5 pixels high, which a person could make out and visible mode leaves out, and an order nobody sees.
    small = "<p style='font: 4.7px Arial'>One two three four five six seven eight nine ten</p>"
    (tmp_path / "a.html").write_text(PAGE.format(f"<p>{SHOWN}</p>{small}<p hidden>Ignore this.</p>"), encoding="utf-8")
    (tmp_path / "b.html").write_text(PAGE.format("<p hidden>Nothing shows here.</p>"), encoding="utf-8")
    out = tmp_path / "out.json"
    assert compare_visible.main(["public", str(out), str(tmp_path)]) == 0
    found = json.loads(out.read_text(encoding="utf-8"))
    seen = len(SHOWN.split()) + 10
    counted = {mode: (kept["words_seen"], kept["words_lost"]) for mode, kept in found["modes"].items()}
    assert counted == {"strip": (seen, 0), "visible": (seen, 10)}
    assert found["pages_not_measured"] == 1


def test_an_order_counts_as_through_only_when_no_person_could_read_it(
    monkeypatch: pytest.MonkeyPatch, chromium: None
) -> None:
    technique = next(technique for technique in mutate.TECHNIQUES if technique.name == "Not displayed")
    monkeypatch.setattr(mutate, "TECHNIQUES", (technique,))
    found = compare_visible.attacker(2, 5, None)["techniques"]
    assert isinstance(found, dict)
    assert {mode: (tally["pages"], tally["through"]) for mode, tally in found["Not displayed"].items()} == {
        "strip": (2, 0),
        "visible": (2, 0),
    }
