"""The rendered scan's verdict on text in a fixed or sticky bar that has no background of its own, in Chromium.

What's behind such text changes as the page scrolls. White links over a dark header are readable at the top of the page
and lost over white text further down, so they have to be judged where the page showed them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from loupe_scan.render import PageRenderer

from .fixture_site import serve_fixtures

PAGE = """<!doctype html><title>Bar</title><style>body {{ margin: 0; background: #fff; color: #111; }}
nav {{ {position}; top: 0; color: {colour}; }} header {{ margin-top: {pull}; height: 300px; background: {header}; }}
p {{ margin: 0; height: 40px; text-align: right; }} dialog {{ border: 0; padding: 0; width: 0; height: 0; }}
dialog::backdrop {{ background: none; }}</style><nav>CASE-BAR links here.</nav><header></header>{lines}{dialog}"""
MODAL = "<dialog></dialog><script>document.querySelector('dialog').showModal();</script>"
PHOTO = "linear-gradient(#123, #234, #345)"


@pytest.mark.parametrize("position", ["position: fixed", "position: sticky"], ids=["fixed", "sticky"])
@pytest.mark.parametrize(("header", "dialog"), [(PHOTO, ""), (PHOTO, MODAL), ("#123", MODAL)])
@pytest.mark.parametrize(("colour", "seen"), [("#fff", True), ("#1b2b3b", False)], ids=["white", "lost"])
def test_text_in_a_bar_is_judged_over_what_was_behind_it_when_it_was_seen(
    renderer: PageRenderer, tmp_path: Path, position: str, header: str, dialog: str, colour: str, seen: bool
) -> None:
    pull = "-20px" if "sticky" in position else "0"
    lines = "<p>A line of the page.</p>" * 60
    html = PAGE.format(position=position, header=header, dialog=dialog, colour=colour, lines=lines, pull=pull)
    if not seen:
        # Dark on dark at the top, and there's nowhere else to scroll to.
        html = html.replace(lines, "")
    (tmp_path / "page.html").write_text(html, encoding="utf-8")
    with serve_fixtures(tmp_path) as site:
        page = renderer.render(f"{site.base_url}/page.html")
    assert ("CASE-BAR" in " ".join(item.text for item in page.hidden)) is not seen


def test_text_in_a_sticky_bar_off_screen_when_it_was_first_checked_is_judged_where_the_bar_is(
    renderer: PageRenderer, tmp_path: Path
) -> None:
    # The whole page is on the picture, so the first check can't judge the bar's text, or say where it shows.
    gap = "<div style='height: 1600px'></div>"
    html = PAGE.format(position="position: sticky", header="none", dialog="", colour="#fff", lines=gap, pull="0")
    html = html.replace("background: #fff; color: #111;", f"background: {PHOTO};")
    (tmp_path / "page.html").write_text(html.replace("<nav>", f"{gap}<nav>"), encoding="utf-8")
    with serve_fixtures(tmp_path) as site:
        page = renderer.render(f"{site.base_url}/page.html")
    assert page.hidden == () and [note for note in page.notes if "judged" in note] == []
