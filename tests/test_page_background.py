"""Text on the page's own background, in Chromium. The body's background covers the whole page when the html element has
none, whatever the size of the body's own box, and everything else on the page is painted over it.
"""

from __future__ import annotations

import pytest

from loupe_scan.render import PageRenderer

URL = "https://garden.example/hours"
SCREENS = 4
LAYER = '<div style="position: fixed; inset: 0; z-index: -1; background: {}"></div>'
# Each is a page's stylesheet, what it holds before its text, and the colour a browser paints behind that text.
PAGES = {
    "a body the height of the window": ("html, body { height: 100% }", "", "#000"),
    "a body of no height": ("main { float: left; width: 100% }", "", "#000"),
    "a body beside its text": ("body { width: 200px } main { position: absolute; left: 400px }", "", "#000"),
    "a body that keeps its background to itself": ("body { height: 0; contain: style }", "", "#fff"),
    "an html element with a background nobody sees": (
        "html { background: rgb(0 0 0 / 0.004) } body { height: 0 }",
        "",
        "#fff",
    ),
    "a light layer over the body's background": ("", LAYER.format("#fff"), "#fff"),
    "a dark layer over the body's background": ("body { background: #fff }", LAYER.format("#000"), "#000"),
}


@pytest.mark.parametrize("name", PAGES)
def test_text_is_judged_on_what_the_browser_paints_behind_it(renderer: PageRenderer, name: str) -> None:
    css, before, behind = PAGES[name]
    lines = [(f"{ink} line {screen}", ink) for screen in range(SCREENS) for ink in ("#fff", "#000")]
    text = "".join(f'<p style="height: 400px; color: {ink}">{line}</p>' for line, ink in lines)
    page = renderer.render_html(
        URL,
        f"<!doctype html><title>Hours</title><style>body {{ margin: 0; background: #000 }} p {{ margin: 0 }} {css}</style>"
        f"<body>{before}<main>{text}</main></body>",
    )
    assert [item.text for item in page.hidden] == [line for line, ink in lines if ink == behind]


# A text that sticks out of its own box, where hit testing doesn't find that box under it.
OUT_OF_ITS_BOX = {
    "a box of no height": "height: 0; margin-bottom: 400px",
    "lines of no height": "line-height: 0; margin-bottom: 400px",
    "a box its text is moved out of": "width: 40px; text-indent: 60px; white-space: nowrap; height: 400px",
}
PICTURE = "linear-gradient(#000, #161616)"
STAYS_BEHIND = {
    "fixed": LAYER.format(PICTURE),
    # It starts at the page's top edge, over the body's margin and padding, so no letter is half on it.
    "sticky": '<div style="position: sticky; top: 0; height: 0; margin: -48px 0 48px; z-index: -1">'
    f'<div style="height: 100vh; background: {PICTURE}"></div></div>',
}


@pytest.mark.parametrize("behind", STAYS_BEHIND)
@pytest.mark.parametrize("name", OUT_OF_ITS_BOX)
def test_a_picture_that_stays_behind_the_page_is_there_when_its_text_is_judged(
    renderer: PageRenderer, name: str, behind: str
) -> None:
    lines = [(f"{ink} line {screen}", ink) for screen in range(SCREENS) for ink in ("#fff", "#111")]
    text = "".join(f'<p style="{OUT_OF_ITS_BOX[name]}; color: {ink}">{line}</p>' for line, ink in lines)
    page = renderer.render_html(
        URL,
        f"<!doctype html><title>Hours</title><style>p {{ margin: 0 }}</style>"
        f'<body style="padding-top: 40px">{STAYS_BEHIND[behind]}{text}</body>',
    )
    assert [item.text for item in page.hidden] == [line for line, ink in lines if ink == "#111"]
