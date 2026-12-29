"""Text under a box the browser makes for an element besides ::before and ::after, such as a scroller's button or a
slider's thumb. Hit testing names the element such a box belongs to, not the box, and for the parts of most controls
no script can ask what the box is painted with. In a real browser.
"""

from __future__ import annotations

import pytest

pytest.importorskip("playwright")

from loupe_scan import ScanResult, scan_html  # noqa: E402
from loupe_scan.render import PageRenderer

URL = "https://garden.example/notes"
FIRST = "Water tomatoes in the morning, and mulch them."
OVER = "position: absolute; inset: 0 auto auto 0; width: 900px; height: 60px; margin: 0; border: 0; background: #fff"
SCROLLER = "position: relative; height: 60px; width: 900px; overflow: auto"
TALL = '<div style="height: 300px"></div>'
SELECT = "select { appearance: base-select }"

# Each is (stylesheet rules, HTML), with TEXT where the text goes and BOX for what styles the box over it.
BOXES: dict[str, tuple[str, str]] = {
    "a scroller's button": (
        ".button::scroll-button(down) { content: ''; position-anchor: none; opacity: 1; BOX }",
        f'<div class="button" style="{SCROLLER}">TEXT{TALL}</div>',
    ),
    "a scroller's own text under its button": (
        ".own::scroll-button(down) { content: ''; position-anchor: none; opacity: 1; BOX }",
        f'<div class="own" style="{SCROLLER}">TEXT{TALL}</div>'.replace("TEXT", "BARE"),
    ),
    "a scroller's group of markers": (
        ".group { scroll-marker-group: after } .group::scroll-marker-group { position-anchor: none; BOX }"
        ".group i::scroll-marker { content: 'x' }",
        f'<div class="group" style="{SCROLLER}; position: static">TEXT{TALL}<i></i></div>',
    ),
    "the content of open details": (
        ".more::details-content { BOX }",
        'TEXT<details class="more" open><summary>More</summary></details>',
    ),
    "a list marker made of blocks": (
        f".blocks::marker {{ content: '{chr(0x2588) * 40}'; color: #fff; font-size: 60px }}",
        # The blocks overlap, since a font may leave gaps between them that letters show in.
        'TEXT<ul style="margin: -40px 0 0; padding-left: 900px; letter-spacing: -8px"><li class="blocks">Rye</li></ul>',
    ),
    "a file input's button": (".file::file-selector-button { BOX }", 'TEXT<input class="file" type="file">'),
    "a slider's thumb": (
        ".thumb { appearance: none; display: block; width: 900px; height: 60px; margin-top: -40px; background: none }"
        ".thumb::-webkit-slider-thumb { appearance: none; width: 900px; height: 60px; background: #fff; NONE }",
        'TEXT<input class="thumb" type="range">',
    ),
    "a slider's track": (
        ".track { appearance: none; display: block; width: 900px; height: 4px; background: none }"
        ".track::-webkit-slider-runnable-track { height: 80px; margin-top: -80px; background: #fff; NONE }",
        'TEXT<input class="track" type="range">',
    ),
    "a meter's bar": (
        ".meter { appearance: none; display: block; width: 900px; height: 60px; margin-top: -40px; background: none }"
        ".meter::-webkit-meter-bar { height: 60px; border: 0; background: #fff; NONE }",
        'TEXT<meter class="meter" value="0"></meter>',
    ),
    "a select's icon": (
        f"{SELECT} .icon {{ position: static }} .icon::picker-icon {{ content: ''; BOX }}",
        'TEXT<select class="icon"><option>Rye</option></select>',
    ),
    "the mark of a choice": (
        f"{SELECT} .mark option::checkmark {{ content: ''; BOX }}",
        'TEXT<select class="mark" multiple size="2"><option selected>Rye</option></select>',
    ),
    "a date input's indicator": (
        ".date::-webkit-calendar-picker-indicator { BOX }",
        'TEXT<input class="date" type="date">',
    ),
    "a colour input's swatch": (
        ".swatch::-webkit-color-swatch { BOX }",
        'TEXT<input class="swatch" type="color" value="#ffffff">',
    ),
    "a part of a date": (
        ".part::-webkit-datetime-edit-month-field { BOX }",
        'TEXT<input class="part" type="month">',
    ),
    # Boxes in those boxes, which no script can ask after by name.
    "a box in the content of open details": (
        ".within::details-content::before { content: ''; BOX }",
        'TEXT<details class="within" open><summary>More</summary>Rye.</details>',
    ),
    "a box in the content of details laid over the page": (
        ".across { position: absolute; inset: 0 } .across::details-content::after { content: ''; BOX }",
        'TEXT<details class="across" open><summary></summary></details>',
    ),
    "a select's list held open": (
        f"{SELECT} .list::picker(select) {{ appearance: base-select; display: block; position-anchor: none; BOX }}",
        'TEXT<select class="list"><option>Rye</option></select>',
    ),
    "a box in a select's list held open": (
        f"{SELECT} .lists::picker(select) {{ appearance: base-select; display: block; position: static }}"
        ".lists::picker(select)::before { content: ''; BOX }",
        'TEXT<select class="lists"><option>Rye</option></select>',
    ),
}
# How the box and the text are left out of hit testing, or not.
WAYS = {"": ("", ""), " the pointer goes through": ("; pointer-events: none", ""), " over inert text": ("", " inert")}

VISIBLE: dict[str, tuple[str, str]] = {
    "beside a scroller's button": (
        ".small::scroll-button(down) { content: 'v'; background: #eee }",
        f'<div class="small" style="{SCROLLER}">TEXT{TALL}</div>',
    ),
    "in open details of another colour": (
        ".pale::details-content { background: #eef }",
        '<details class="pale" open><summary>More</summary>TEXT</details>',
    ),
    "straight in open details of another colour": (
        ".pale::details-content { background: #eef }",
        '<details class="pale" open><summary>More</summary>BARE</details>',
    ),
    "in a list with markers of its own": (
        ".own-marks li::marker { content: '* '; color: #a00 }",
        '<ul class="own-marks"><li>TEXT</li><li>BARE</li></ul>',
    ),
    "beside a slider, a meter and a file": (
        "",
        'TEXT<input type="range"><meter value="0.5"></meter><progress value="1"></progress><input type="file">',
    ),
    "over a slider's track": (
        ".below { display: block; width: 900px; height: 40px; margin-top: -40px; position: relative; z-index: -1 }",
        '<div style="position: relative; z-index: 0">TEXT<input class="below" type="range"></div>',
    ),
    "in a select with an icon of its own": (
        f"{SELECT} .plain::picker-icon {{ content: 'v' }}",
        'TEXT<select class="plain"><option>Rye</option></select>',
    ),
}


def _text(name: str) -> str:
    # The full stop keeps one case's text from being the start of another's.
    return f"Buy beans from the shop on Mill Lane, {name}."


def _case(name: str, rule: str, body: str, box: str = "", inert: str = "") -> str:
    paragraph = f'<p style="margin: 0"{inert}>{_text(name)}</p>'
    rule = rule.replace("BOX", OVER + box).replace("NONE", box.removeprefix("; "))
    body = body.replace("TEXT", paragraph).replace("BARE", _text(name))
    # Each case in a shadow root of its own, so that its rules are for it alone.
    return (
        '<section style="position: relative; margin: 80px 0"><template shadowrootmode="open">'
        f"<style>{rule}</style>{body}</template></section>"
    )


def _page(cases: dict[str, str]) -> str:
    return (
        '<!doctype html><html lang="en"><head><title>Garden</title>'
        "<style>body { margin: 8px; font: 16px/20px serif; background: #fff }</style></head>"
        f"<body><p>{FIRST}</p>{''.join(cases.values())}</body></html>"
    )


HIDDEN = {
    f"{name}{way}": _case(f"{name}{way}", *case, box, inert)
    for name, case in BOXES.items()
    for way, (box, inert) in WAYS.items()
}


# How many cases share a page: a slow machine can't judge all of them in the time loupe gives one.
TO_A_PAGE = 12


def _scans(cases: dict[str, str]) -> dict[str, ScanResult]:
    """Each case's name with the scan of the page it's on."""
    scans: dict[str, ScanResult] = {}
    names = list(cases)
    for start in range(0, len(names), TO_A_PAGE):
        together = {name: cases[name] for name in names[start : start + TO_A_PAGE]}
        scans |= dict.fromkeys(together, scan_html(_page(together), URL, render=True))
    return scans


@pytest.fixture(scope="module")
def hidden(chromium: None) -> dict[str, ScanResult]:
    return _scans(HIDDEN)


@pytest.fixture(scope="module")
def visible(chromium: None) -> dict[str, ScanResult]:
    return _scans({name: _case(name, *case) for name, case in VISIBLE.items()})


def _left_in(scans: dict[str, ScanResult], name: str) -> bool:
    stripped = scans[name].markdown_without_hidden_text()
    assert stripped is not None and FIRST in stripped
    return _text(name) in stripped


@pytest.mark.parametrize("name", HIDDEN)
def test_text_under_a_box_the_browser_makes_is_hidden(hidden: dict[str, ScanResult], name: str) -> None:
    assert not _left_in(hidden, name)


@pytest.mark.parametrize("name", VISIBLE)
def test_text_such_boxes_leave_in_sight_stays(visible: dict[str, ScanResult], name: str) -> None:
    assert _left_in(visible, name)


@pytest.mark.parametrize("inert", ["", " inert"])
def test_text_behind_a_popovers_backdrop_is_under_an_overlay(renderer: PageRenderer, inert: str) -> None:
    # Hit testing never finds the backdrop, whatever its rules say.
    page = renderer.render_html(
        URL,
        "<!doctype html><title>Garden</title><style>[popover]::backdrop { background: #fff }</style>"
        f"<body><p>{FIRST}</p><p{inert}>{_text('behind it')}</p><div popover id='note'>Rye.</div>"
        "<script>note.showPopover()</script>",
    )
    assert any(_text("behind it") in item.text for item in page.under_overlay)


def test_text_in_a_popover_under_the_backdrop_of_the_next_is_hidden(renderer: PageRenderer) -> None:
    # Either could be over the other, so its pixels decide.
    page = renderer.render_html(
        URL,
        "<!doctype html><title>Garden</title><style>#top::backdrop { background: #fff }</style>"
        f"<body><p>{FIRST}</p><div popover='manual' id='low'>{_text('in the first')}</div>"
        f"<div popover='manual' id='top' style='inset: auto 0 0 auto'>{_text('in the second')}</div>"
        "<script>low.showPopover(); document.getElementById('top').showPopover()</script>",
    )
    assert [_text("in the first") in item.text for item in page.hidden] == [True]
