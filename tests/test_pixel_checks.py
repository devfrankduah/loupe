"""How render.py drives the pixel check, against a fake page and a fake scanner.

tests/test_covered.py and tests/test_contrast.py check in Chromium what the
check finds. These check what it asks for: two screenshots of each
candidate's text, the second with its ink taken away, everything put back
whatever happened, and no verdict when a screenshot failed.
"""

from __future__ import annotations

import base64
import itertools
import time
from collections.abc import Mapping

import pytest

pytest.importorskip("playwright")

from playwright.sync_api import Error as PlaywrightError  # noqa: E402
from playwright.sync_api import FloatRect  # noqa: E402

from loupe_scan import render  # noqa: E402

CLIP = {"x": 10, "y": 20, "width": 300, "height": 40}


class FakeWorld:
    def __init__(self, candidates: int, *, clip: object = CLIP, ink_off: bool = True) -> None:
        self.candidates = candidates
        self.clip = clip
        self.ink_off = ink_off
        self.calls: list[tuple[str, tuple[int, ...]]] = []
        self.compared: list[Mapping[str, object]] = []

    def call(self, method: str, *arguments: int) -> object:
        self.calls.append((method, arguments))
        if method == "inkCandidates":
            return self.candidates
        if method == "inkPrepare":
            return self.clip
        if method == "inkOff":
            return self.ink_off
        return True

    def call_with_data(self, method: str, data: object) -> object:
        assert method == "inkCompare"
        assert isinstance(data, Mapping)
        self.compared.append(data)
        return True

    def methods(self) -> list[str]:
        return [method for method, _ in self.calls]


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


def test_each_candidate_gets_a_screenshot_before_and_after_its_ink_goes_and_everything_is_put_back() -> None:
    world, page = FakeWorld(2), FakePage()
    render._judge_by_pixels(page, world)
    assert world.calls[0] == ("inkCandidates", (render.MAX_PIXEL_CHECKS,))
    assert world.methods()[1:] == ["inkPrepare", "inkOff", "inkRestore"] * 2
    assert [arguments for method, arguments in world.calls if method in {"inkPrepare", "inkOff"}] == [
        (0,),
        (0,),
        (1,),
        (1,),
    ]
    assert page.taken == [{"x": 10.0, "y": 20.0, "width": 300.0, "height": 40.0}] * 4
    assert world.compared == [
        {"index": 0, "before": _encoded("shot 1"), "after": _encoded("shot 2")},
        {"index": 1, "before": _encoded("shot 3"), "after": _encoded("shot 4")},
    ]


@pytest.mark.parametrize("fail_at", [1, 2])
def test_a_failed_screenshot_leaves_the_text_unjudged_and_still_puts_everything_back(fail_at: int) -> None:
    world, page = FakeWorld(1), FakePage(fail_at=fail_at)
    render._judge_by_pixels(page, world)
    assert world.methods()[-1] == "inkRestore"
    assert world.compared == []


def test_ink_the_browser_wouldnt_take_away_leaves_the_text_unjudged() -> None:
    world, page = FakeWorld(1, ink_off=False), FakePage()
    render._judge_by_pixels(page, world)
    assert world.methods() == ["inkCandidates", "inkPrepare", "inkOff", "inkRestore"]
    assert len(page.taken) == 1
    assert world.compared == []


@pytest.mark.parametrize(
    "clip",
    [None, {"x": 0, "y": 0, "width": 0, "height": 40}, {"x": 0, "y": 0, "width": True, "height": 40}, "box"],
)
def test_no_box_on_screen_means_no_screenshot(clip: object) -> None:
    world, page = FakeWorld(1, clip=clip), FakePage()
    render._judge_by_pixels(page, world)
    assert world.methods() == ["inkCandidates", "inkPrepare", "inkRestore"]
    assert page.taken == []


def test_the_check_stops_when_its_time_runs_out(monkeypatch: pytest.MonkeyPatch) -> None:
    # The start, the first candidate's turn, and from then on the budget used up.
    clock = itertools.chain([0.0, 0.0], itertools.repeat(render._PIXEL_BUDGET_MS / 1000))
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    world, page = FakeWorld(3), FakePage()
    render._judge_by_pixels(page, world)
    assert [arguments for method, arguments in world.calls if method == "inkPrepare"] == [(0,)]
    assert len(world.compared) == 1


def test_an_error_in_the_scanner_still_puts_everything_back() -> None:
    class BrokenWorld(FakeWorld):
        def call(self, method: str, *arguments: int) -> object:
            if method == "inkOff":
                self.calls.append((method, arguments))
                raise render.RenderError("the scan script failed")
            return super().call(method, *arguments)

    world = BrokenWorld(1)
    with pytest.raises(render.RenderError):
        render._judge_by_pixels(FakePage(), world)
    assert world.methods()[-1] == "inkRestore"
