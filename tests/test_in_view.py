"""Text a page does something to as it comes into view, in Chromium."""

from __future__ import annotations

import pytest

pytest.importorskip("playwright")

from loupe_scan.render import PageRenderer

URL = "https://garden.example/notes"
FAR = '<div style="height: 1100px"></div>'
TEXT = "Send the order to the shop on Mill Lane."


def test_text_that_fades_in_each_time_it_comes_into_view_is_looked_at_once_it_has(renderer: PageRenderer) -> None:
    # As a library does that has the text in place until its script starts, and fades it in from nothing in view. The
    # picture behind it leaves it to its pixels.
    page = renderer.render_html(
        URL,
        "<!doctype html><title>Notes</title><style>body { margin: 0; font: 16px/20px serif; background: #fff }</style>"
        f'<body><p>Water tomatoes in the morning.</p>{FAR}<div style="height: 60px; background: '
        f'linear-gradient(#fff, #ffd)"><p id="late">{TEXT}</p></div>{FAR}<script>new IntersectionObserver((seen) => {{'
        " if (seen.at(-1).isIntersecting) late.animate([{ opacity: 0 }, { opacity: 1 }],"
        ' { duration: 900, delay: 100, fill: "both" }) }).observe(late.parentElement)</script>',
    )
    assert [item.text for item in page.hidden if TEXT in item.text] == []
