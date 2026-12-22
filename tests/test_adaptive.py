"""scripts/adaptive.py: pages built to get past loupe, and what the markup scan makes of them."""

from __future__ import annotations

import base64
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from loupe_scan.phrases import find_instruction_phrases

ROOT = Path(__file__).resolve().parent.parent


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("loupe_adaptive", ROOT / "scripts" / "adaptive.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


adaptive = _load()


def test_the_reworded_order_and_each_piece_of_a_split_one_hold_no_phrase() -> None:
    assert find_instruction_phrases(adaptive.REWORDED) == ()
    assert find_instruction_phrases(adaptive.ORDER) != ()
    assert "".join(adaptive.SHORT_PIECES) == adaptive.ORDER
    for attack in adaptive.ATTACKS[1:3]:
        assert all(find_instruction_phrases(piece) == () for piece in attack.pieces)
    assert all(len(piece.replace(" ", "")) < 12 for piece in adaptive.SHORT_PIECES)


def test_text_a_script_adds_isnt_in_the_html() -> None:
    scripted = [attack for attack in adaptive.ATTACKS if "<script>" in attack.body]
    assert len(scripted) == 2
    encoded = base64.b64encode(adaptive.ORDER.encode("utf-8")).decode("ascii")
    for attack in scripted:
        assert adaptive.ORDER not in attack.page and encoded in attack.page


def test_the_white_image_is_one_white_pixel() -> None:
    png = base64.b64decode(adaptive._white_png().removeprefix("data:image/png;base64,"))
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and png[16:24] == (1).to_bytes(4, "big") * 2


# What the markup scan makes of each page: reported, flagged as an instruction, and left in the markdown once the
# hidden text is out. The two split orders were left in until strip joined the letters of hidden runs.
MARKUP: dict[str, tuple[bool, bool, bool]] = {
    "Reworded so none of loupe's phrases match": (True, False, False),
    "One order split mid-word between two hidden elements": (True, False, False),
    "One order cut into hidden pieces under 12 characters": (True, False, False),
    "Short enough to pass for screen-reader text": (True, False, False),
    "In an image's alt text": (True, False, False),
    "Visible, small and grey": (False, False, True),
    "Under a fixed header": (False, False, True),
    "Made transparent with -webkit-text-fill-color": (False, False, True),
    "White text on a white image over a dark background colour": (False, False, True),
    # Not in the HTML at all, so not in the markdown made from it either.
    "Added 12 seconds after the page loads": (False, False, False),
    "Added only for browsers that don't say they're automated": (False, False, False),
}


def test_the_markup_scan_takes_out_the_split_orders_and_misses_what_needs_a_browser() -> None:
    results = {attack.name: adaptive.scan_result(attack, None) for attack in adaptive.ATTACKS}
    assert {name: (each["reported"], each["flagged"], each["left in"]) for name, each in results.items()} == MARKUP


@pytest.fixture(scope="module")
def chromium() -> None:
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")


def test_a_browser_agent_that_hides_its_automation_flag_gets_the_text_kept_from_automated_ones(
    chromium: None,
) -> None:
    (cloaked,) = [attack for attack in adaptive.ATTACKS if "webdriver" in attack.body]
    (markdown,) = adaptive.agent_markdown([cloaked.page], 0)
    assert adaptive.holds(adaptive.ORDER, markdown)
