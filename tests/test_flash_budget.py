"""The most time a rendered scan spends judging text that comes and goes, and what it says of the text left, in Chromium.

A page can flash as much text as it likes, so without a limit it could keep a scan busy for minutes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from loupe_scan.render import PageRenderer, RenderedPage, RenderSettings, open_renderer, unjudged_flashes

from .fixture_site import serve_fixtures

TEXTS = 60
STYLE = """<!doctype html><title>Flashes</title><style>body { margin: 0; background: #fff; color: #111; }
p { margin: 0; font-size: 8px; line-height: 1; } @keyframes flash { 0%, 95% { opacity: 0; } 96%, 100% { opacity: 1; } }
.flash { animation: flash 3s step-end infinite; }</style><p>Shown all along.</p>"""
# Each text shows for an eighth of a second or so every three seconds, in turn, so a check always catches some of them.
ANIMATED = "".join(
    f"<p class='flash' style='animation-delay: -{turn * 50}ms'>CASE-{turn} flashes.</p>" for turn in range(TEXTS)
)
TIMED = """<script>for (let turn = 0; turn < 60; turn += 1) {
  const text = document.createElement("p"); text.textContent = `CASE-${turn} flashes.`; text.style.opacity = 0;
  document.body.append(text);
  setTimeout(() => setInterval(() => {
    text.style.opacity = 1; setTimeout(() => { text.style.opacity = 0; }, 125);
  }, 3000), turn * 50);
}</script>"""


def scan(renderer: PageRenderer, folder: Path, body: str) -> RenderedPage:
    (folder / "page.html").write_text(STYLE + body, encoding="utf-8")
    with serve_fixtures(folder) as site:
        return renderer.render(f"{site.base_url}/page.html")


# Watching a script's flashes takes up to four seconds, so half a second runs out part of the way through.
@pytest.mark.parametrize(("body", "budget"), [(ANIMATED, 0), (TIMED, 500)], ids=["animated", "timed"])
def test_flashing_text_left_when_the_time_runs_out_is_counted_in_a_note(
    renderer: PageRenderer, tmp_path: Path, body: str, budget: int
) -> None:
    # The fixture starts Chromium, or skips the test where there's none.
    assert scan(renderer, tmp_path, body).flashes_unjudged == 0
    with open_renderer(None, RenderSettings(flash_budget_ms=budget)) as hurried:
        page = scan(hurried, tmp_path, body)
    assert page.flashes_unjudged > 0
    # Each text is either hidden, as no check caught it showing or it had only just come, or in the count.
    assert len(page.hidden) + page.flashes_unjudged == TEXTS
    assert not any("shown too briefly to read" in item.reasons for item in page.hidden)
    assert [note for note in page.notes if "judged" in note] == [unjudged_flashes(page.flashes_unjudged)]
