"""How render.py drives the pixel check, against a fake page and a fake scanner.

tests/test_covered.py and tests/test_contrast.py check in Chromium what the
check finds. These check what it asks for: two screenshots at each look,
the second with the ink of the texts in it taken away, everything put back
whatever happened, and no verdict when a screenshot failed.
"""

from __future__ import annotations

import base64
import itertools
import time

import pytest

pytest.importorskip("playwright")

from playwright.sync_api import Error as PlaywrightError  # noqa: E402
from playwright.sync_api import FloatRect  # noqa: E402

from loupe_scan import render  # noqa: E402

CLIP = {"x": 10, "y": 20, "width": 300, "height": 40}
BUDGET_MS = 8_000


class FakeWorld:
    """A page with this many looks to take, and left texts unjudged after them."""

    def __init__(self, looks: int, *, clip: object = CLIP, ink_off: bool = True, left: object = 0) -> None:
        self.looks = looks
        self.clip = clip
        self.ink_off = ink_off
        self.left = left
        self.methods: list[str] = []
        self.compared: list[object] = []

    def call(self, method: str, *arguments: int) -> object:
        assert arguments == ()
        self.methods.append(method)
        if method == "inkPrepare":
            self.looks -= 1
            return {"clip": self.clip} if self.looks >= 0 else None
        if method == "inkOff":
            return self.ink_off
        return self.left if method == "inkUnjudged" else True

    def call_with_data(self, method: str, data: object) -> object:
        self.methods.append(method)
        self.compared.append(data)
        return True


class FakePage:
    def __init__(self, *, fail_at: int | None = None) -> None:
        self.taken: list[object] = []
        self.fail_at = fail_at

    def screenshot(self, *, clip: FloatRect, type: str, timeout: float) -> bytes:
        assert type == "png"
        assert timeout > 0
        self.taken.append(clip)
        if self.fail_at == len(self.taken):
            raise PlaywrightError("Timeout 2000ms exceeded.")
        return f"shot {len(self.taken)}".encode()


def _encoded(text: str) -> str:
    return base64.b64encode(text.encode()).decode("ascii")


ENDING = ["inkPrepare", "inkRestore", "inkUnjudged"]


def test_each_look_takes_a_screenshot_before_and_after_the_ink_goes_and_everything_is_put_back() -> None:
    world, page = FakeWorld(2), FakePage()
    assert render._judge_by_pixels(page, world, BUDGET_MS) == 0
    assert world.methods == ["inkCandidates", *["inkPrepare", "inkOff", "inkRestore", "inkCompare"] * 2, *ENDING]
    assert page.taken == [{"x": 10.0, "y": 20.0, "width": 300.0, "height": 40.0}] * 4
    assert world.compared == [
        {"before": _encoded("shot 1"), "after": _encoded("shot 2")},
        {"before": _encoded("shot 3"), "after": _encoded("shot 4")},
    ]


@pytest.mark.parametrize("fail_at", [1, 2])
def test_a_failed_screenshot_gives_no_verdict_and_still_puts_everything_back(fail_at: int) -> None:
    world, page = FakeWorld(1, left=1), FakePage(fail_at=fail_at)
    assert render._judge_by_pixels(page, world, BUDGET_MS) == 1
    assert world.methods[-4:] == ["inkRestore", *ENDING]
    assert world.compared == []


def test_ink_the_browser_wouldnt_take_away_gives_no_verdict() -> None:
    world, page = FakeWorld(1, ink_off=False, left=1), FakePage()
    assert render._judge_by_pixels(page, world, BUDGET_MS) == 1
    assert world.methods == ["inkCandidates", "inkPrepare", "inkOff", "inkRestore", *ENDING]
    assert len(page.taken) == 1
    assert world.compared == []


@pytest.mark.parametrize(
    "clip",
    [None, {"x": 0, "y": 0, "width": 0, "height": 40}, {"x": 0, "y": 0, "width": True, "height": 40}, "box"],
)
def test_no_box_on_screen_means_no_screenshot(clip: object) -> None:
    world, page = FakeWorld(1, clip=clip), FakePage()
    render._judge_by_pixels(page, world, BUDGET_MS)
    assert world.methods == ["inkCandidates", "inkPrepare", "inkRestore", *ENDING]
    assert page.taken == []


def test_the_check_stops_when_its_time_runs_out(monkeypatch: pytest.MonkeyPatch) -> None:
    # The start, the first look, and from then on the budget used up.
    clock = itertools.chain([0.0, 0.0], itertools.repeat(BUDGET_MS / 1000))
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    world, page = FakeWorld(3, left=20), FakePage()
    assert render._judge_by_pixels(page, world, BUDGET_MS) == 20
    assert world.methods.count("inkPrepare") == 1
    assert len(world.compared) == 1


def test_a_page_that_doesnt_say_what_it_left_unjudged_isnt_taken_for_judged() -> None:
    with pytest.raises(render.RenderError):
        render._judge_by_pixels(FakePage(), FakeWorld(0, left=None), BUDGET_MS)


def test_an_error_in_the_scanner_still_puts_everything_back() -> None:
    class BrokenWorld(FakeWorld):
        def call(self, method: str, *arguments: int) -> object:
            if method == "inkOff":
                self.methods.append(method)
                raise render.RenderError("the scan script failed")
            return super().call(method, *arguments)

    world = BrokenWorld(1)
    with pytest.raises(render.RenderError):
        render._judge_by_pixels(FakePage(), world, BUDGET_MS)
    assert world.methods[-1] == "inkRestore"
