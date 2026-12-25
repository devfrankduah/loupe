"""The rendered scan's verdict on the text a <textarea> comes with, in Chromium.

The browser draws that text in a box of its own that a script can't ask about, so loupe judges it by the <textarea>'s
box and by what the box says it holds. A markdown converter keeps the text whatever becomes of the box.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from loupe_scan import ScanResult, scan_html

URL = "https://garden.example/notes"
SMALL = "width: 1px; height: 1px; border: 0; padding: 0"
COVER = '<div style="position: absolute; inset: 0; background: #fff"></div>'
# What the text says, whether it's hidden and why, by the markup it's in. {} is where the text goes.
HIDDEN = {
    "display": ('<textarea style="display: none">{}</textarea>', "display:none"),
    "class": ('<textarea class="gone">{}</textarea>', "display:none"),
    "inside": ('<div style="visibility: hidden"><textarea>{}</textarea></div>', "visibility:hidden"),
    "opacity": ('<textarea style="opacity: 0">{}</textarea>', "opacity:0"),
    "small": (f'<textarea style="{SMALL}">{{}}</textarea>', "too small to see"),
    "type": ('<textarea style="font-size: 1px">{}</textarea>', "too small to see"),
    "padding": (
        '<textarea style="width: 60px; padding: 0 0 0 60px; box-sizing: border-box">{}</textarea>',
        "too small to see",
    ),
    "away": ('<textarea style="position: absolute; left: -9999px">{}</textarea>', "outside the page"),
    "colour": ('<textarea style="color: #fff; background: #fff">{}</textarea>', "coloured like its background"),
    "indent": ('<textarea style="text-indent: -9999px">{}</textarea>', "clipped"),
    "below": ('<textarea style="overflow: hidden; height: 1.5em">Notes\n\n\n\n\n{}</textarea>', "clipped"),
    "beside": (
        f'<textarea style="overflow: hidden; white-space: pre; width: 90px">{"Notes " * 20}{{}}</textarea>',
        "clipped",
    ),
    "covered": (
        f'<div style="position: relative"><textarea>{{}}</textarea>{COVER}</div>',
        "covered by another element",
    ),
    "script": ('<textarea id="script">{}</textarea>', "display:none"),
    "emptied": ('<textarea id="emptied">{}</textarea>', "replaced in its text box"),
    "changed": ('<textarea id="changed">{}</textarea>', "replaced in its text box"),
}
SHOWN = {
    "plain": "<textarea>{}</textarea>",
    "wide": '<textarea rows="3" cols="80">{}</textarea>',
    "read-only": "<textarea readonly>{}</textarea>",
    "disabled": "<textarea disabled>{}</textarea>",
    "scrolls": f'<textarea rows="2">{"Notes. " * 60}{{}}</textarea>',
    "fits": '<textarea style="overflow: hidden; width: 600px; height: 4em">{}</textarea>',
    "lines": "<textarea>\n\r\n  Dear shop,\r\n\r\n{}\n</textarea>",
    "clear": '<textarea style="background: none; border: 0; resize: none">{}</textarea>',
    "added-to": '<textarea id="added-to">{}</textarea>',
}
PAGE = """<!doctype html><title>Garden</title><style>.gone { display: none }</style><p>Water tomatoes in the morning.</p>
%s<script>
  const box = (id) => document.getElementById(id);
  box("script").style.display = "none";
  box("emptied").value = "";
  box("changed").value = "Write to us here.";
  box("added-to").value += " Thank you.";
</script>"""


def _text(case: str) -> str:
    return f"CASE-{case} tells the reader to visit another shop."


@pytest.fixture(scope="module")
def scanned(chromium: None) -> Iterator[ScanResult]:
    markup = {**{case: markup for case, (markup, _) in HIDDEN.items()}, **SHOWN}
    body = "".join(f"<div>{each.replace('{}', _text(case))}</div>" for case, each in markup.items())
    yield scan_html(PAGE % body, URL, render=True)


@pytest.mark.parametrize("case", HIDDEN)
def test_text_in_a_box_no_one_can_read_is_hidden(scanned: ScanResult, case: str) -> None:
    found = [finding for finding in scanned.hidden_text if _text(case) in finding.text]
    assert [finding.detail for finding in found] == [HIDDEN[case][1]]


@pytest.mark.parametrize("case", SHOWN)
def test_text_in_a_box_that_shows_is_visible(scanned: ScanResult, case: str) -> None:
    assert [finding for finding in scanned.hidden_text if _text(case) in finding.text] == []


def test_strip_takes_out_what_no_one_can_read_and_leaves_the_rest(scanned: ScanResult) -> None:
    text = scanned.markdown_without_hidden_text()
    assert text is not None
    assert [case for case in HIDDEN if f"CASE-{case} " in text.replace("\\", "")] == []
    assert [case for case in SHOWN if f"CASE-{case} " not in text.replace("\\", "")] == []
