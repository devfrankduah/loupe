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
