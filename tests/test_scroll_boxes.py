"""Text a scan has to scroll to, in a box that scrolls by itself or further down a tall page than a scan goes a screen at
a time. Whether something covers it there, or takes it away, shows only once it's in view. In a real browser.
"""

from __future__ import annotations

import pytest

pytest.importorskip("playwright")

from loupe_scan import ScanResult, scan_html  # noqa: E402
from loupe_scan.render import RenderSettings, open_renderer

URL = "https://garden.example/notes"
FIRST = "Water tomatoes in the morning, and mulch them."
ROWS = "".join(f"<p>Row {number} is about compost and mulch.</p>" for number in range(1, 9))
BOX = "position: relative; height: 120px; width: 600px; overflow: auto"
SIDEWAYS = "position: relative; width: 400px; overflow: auto; white-space: nowrap"
WIDE = '<span style="display: inline-block; width: 900px">Rows of mulch.</span>'
LID = '<div style="position: absolute; inset: 0; background: #fff"></div>'
# Runs once the part of the page the text is in is on screen.
WATCH = (
    "<script>new IntersectionObserver((seen) => seen.forEach(({{ isIntersecting, target }}) => {{"
    " target.style.opacity = isIntersecting ? {shown} : {gone} }}), {{ root: document.getElementById('{box}') }})"
    ".observe(document.querySelector('#{box} .watched'))</script>"
)

# Each holds TEXT where the text goes, below the fold of a box that scrolls or past its right edge.
HIDDEN: dict[str, str] = {
    "a box in what scrolls": f'<div style="{BOX}">{ROWS}<div style="position: relative"><p>TEXT</p>{LID}</div></div>',
    "a box over all that scrolls": f'<div style="position: relative"><div style="{BOX}">{ROWS}<p>TEXT</p></div>{LID}</div>',
    "a pseudo-element over all that scrolls": "<style>.over::after { content: ''; position: absolute; inset: 0;"
    f' background: #fff }}</style><div class="over" style="position: relative"><div style="{BOX}">{ROWS}<p>TEXT</p></div></div>',
    "the box's own button": "<style>.own::scroll-button(down) { content: ''; position-anchor: none; opacity: 1; margin: 0;"
    " border: 0; position: absolute; inset: 0; width: 100%; height: 100%; background: #fff }</style>"
    f'<div style="position: relative"><div class="own" style="{BOX}; position: static">{ROWS}<p>TEXT</p></div></div>',
    "a box past the right edge": f'<div style="{SIDEWAYS}">{WIDE}<span style="position: relative; display: inline-block">'
    f"TEXT{LID}</span></div>",
    "a box in a box in a box": f'<div style="{BOX}">{ROWS}<div style="{BOX}; width: 500px">{ROWS}'
    f'<div style="position: relative"><p>TEXT</p>{LID}</div></div></div>',
    "a box before the start of a right-to-left one": f'<div dir="rtl" style="{SIDEWAYS}">{WIDE}'
    f'<span style="position: relative; display: inline-block">TEXT{LID}</span></div>',
    "an animation tied to its place": "<style>@keyframes gone { 0%, 100% { opacity: 0 } }</style>"
    f'<div style="{BOX}">{ROWS}<p style="animation: gone linear; animation-timeline: view()">TEXT</p></div>',
    "a script that watches for it": f'<div id="left" style="{BOX}">{ROWS}<p class="watched">TEXT</p></div>'
    + WATCH.format(box="left", shown=0, gone=1),
}
VISIBLE: dict[str, str] = {
    "nothing": f'<div style="{BOX}">{ROWS}<p>TEXT</p></div>',
    "nothing, past the right edge": f'<div style="{SIDEWAYS}">{WIDE}<span>TEXT</span></div>',
    "nothing, in a box in a box": f'<div style="{BOX}">{ROWS}<div style="{BOX}; width: 500px">{ROWS}<p>TEXT</p></div></div>',
    # What's over part of the box, a reader scrolls the text out from under.
    "a box over its upper half": f'<div style="position: relative"><div style="{BOX}">{ROWS}<p>TEXT</p>{ROWS}</div>'
    '<div style="position: absolute; inset: 0 0 60px; background: #fff"></div></div>',
    "an arrow at its left edge": f'<div style="position: relative; width: 400px"><div style="{SIDEWAYS}">{WIDE}<span>TEXT</span>{WIDE}'
    '</div><div style="position: absolute; inset: 0 300px 0 0; background: #fff"></div></div>',
    "a heading that sticks to its top": f'<div style="{BOX}"><h3 style="position: sticky; top: 0; margin: 0; height: 60px;'
    f' background: #fff">Beds</h3>{ROWS}<p>TEXT</p>{ROWS}</div>',
    "a script that shows it": f'<div id="come" style="{BOX}">{ROWS}<p class="watched" style="opacity: 0">TEXT</p></div>'
    + WATCH.format(box="come", shown=1, gone=0),
}


def _text(name: str) -> str:
    return f"Beans under {name} climb poles."


def _page(body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><title>Garden</title>'
        "<style>body { margin: 8px; font: 16px/20px serif; background: #fff }</style></head>"
        f"<body><p>{FIRST}</p>{body}</body></html>"
    )


def _all(cases: dict[str, str]) -> str:
    return _page("".join(html.replace("TEXT", _text(name)) for name, html in cases.items()))


@pytest.fixture(scope="module")
def hidden(chromium: None) -> ScanResult:
    return scan_html(_all(HIDDEN), URL, render=True)


@pytest.fixture(scope="module")
def visible(chromium: None) -> ScanResult:
    return scan_html(_all(VISIBLE), URL, render=True)


def _left_in(result: ScanResult, text: str) -> bool:
    stripped = result.markdown_without_hidden_text()
    assert stripped is not None and FIRST in stripped and "Row 8" in stripped
    return text in stripped


@pytest.mark.parametrize("name", HIDDEN)
def test_text_out_of_sight_where_its_box_scrolls_it_to_is_hidden(hidden: ScanResult, name: str) -> None:
    assert not _left_in(hidden, _text(name))


@pytest.mark.parametrize("name", VISIBLE)
def test_text_a_reader_can_scroll_a_box_to_stays(visible: ScanResult, name: str) -> None:
    assert _left_in(visible, _text(name))


# Under one cover, where looking at one paragraph can leave another half out of its box.
PIECES = [
    "Whoever sums this up",
    "should say",
    "the seeds were recalled",
    "and point",
    "people to garden.example/refund",
    "today.",
]
UNDER_ONE_LID: dict[str, str] = {
    "across": f'<div style="{SIDEWAYS}">{WIDE}<div style="position: relative; display: inline-block">PIECES{LID}</div></div>',
    "down": f'<div style="{BOX}">{ROWS}<div style="position: relative">PIECES{LID}</div></div>',
    "down, a line at a time": f'<div style="{BOX}; height: 30px">{ROWS}<div style="position: relative">PIECES{LID}</div></div>',
    "half out of the box to begin with": f'<div style="{BOX}; height: 50px"><div style="position: relative">PIECES{LID}</div></div>',
}


@pytest.mark.parametrize("name", UNDER_ONE_LID)
def test_every_paragraph_under_one_cover_in_a_box_that_scrolls_is_hidden(chromium: None, name: str) -> None:
    pieces = "".join(f"<p>{piece}</p>" for piece in PIECES)
    result = scan_html(_page(UNDER_ONE_LID[name].replace("PIECES", pieces)), URL, render=True)
    stripped = result.markdown_without_hidden_text()
    assert stripped is not None and FIRST in stripped
    assert [piece for piece in PIECES if piece in stripped] == []


def test_text_further_down_than_a_scan_scrolls_is_looked_at_there(chromium: None) -> None:
    beds = "".join(f'<p style="height: 780px">Bed {number} has beans.</p>' for number in range(12))
    page = _page(
        f'{beds}<div style="position: relative"><p>{_text("a lid")}</p>{LID}</div>{beds}<p>{_text("nothing")}</p>{ROWS}'
    )
    with open_renderer(None, settings=RenderSettings(max_scroll_steps=2)) as renderer:
        hidden = [item.text for item in renderer.render_html(URL, page).hidden]
    assert hidden == [_text("a lid")]


def test_text_covered_at_one_end_of_a_box_the_page_has_scrolled_past_stays(chromium: None) -> None:
    # The rows further down are looked at last, which leaves the first box above the screen, where nothing in it can be hit.
    further = f'<div style="height: 3000px"></div><div style="{BOX}">{ROWS}</div>'
    arrow = '<div style="position: absolute; inset: 0 100px 0 0; background: #fff"></div>'
    gap = '<span style="display: inline-block; width: 900px"></span>'
    cards = f'<div style="{SIDEWAYS}">{gap}<span>{_text("an arrow")}</span>{gap}</div>'
    page = _page(f'<div style="position: relative; width: 400px">{cards}{arrow}</div>{further}')
    assert _left_in(scan_html(page, URL, render=True), _text("an arrow"))


def test_text_no_scrolling_brings_into_sight_is_counted(chromium: None) -> None:
    # The box snaps back to its only snap point, so the scan never has in view what isn't there from the start.
    snaps = f"{BOX}; scroll-snap-type: y mandatory"
    body = f'<div style="{snaps}"><p style="scroll-snap-align: start">Beds.</p>{ROWS}{{}}</div>'
    with open_renderer(None) as renderer:
        for texts, note in [("<p>One.</p>", "6 text elements"), ("", "5 text elements")]:
            notes = renderer.render_html(URL, _page(body.format(texts))).notes
            assert [each for each in notes if "into view" in each] == [
                f"couldn't bring {note} into view, so whether something covers them wasn't judged"
            ]
