"""What's painted over what, worked out from styles where hit testing can't be asked.

Behind a dialog opened with showModal() the browser finds none of the page at any point, so visibility.js works out from
the CSS painting order whether a box is painted over a text or under it. Each case below is a text and a solid box at
the same place, named for what a reader sees. The page is scanned twice, with an open dialog nobody sees and without
one, where hit testing answers, and both have to say the same.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from loupe_scan.render import PageRenderer

from .fixture_site import serve_fixtures

# The box is .b, 300 by 40 pixels of white, over a text 40 pixels high. UP moves a box in the flow back over the text.
UP = "margin-top:-40px"
# A line wide enough to cover any of the names, and what puts a text over the line before it and under the one after.
WIDE = '<span style="display:inline-block;width:400px"></span>'
ONE_LINE_UP = "height:auto;line-height:18px;margin:-18px 0"
CASES = {
    "SHOWN static box after it": f'<p>{{}}</p><div class="b" style="{UP}"></div>',
    "COVERED positioned box after it": f'<p>{{}}</p><div class="b" style="{UP};position:relative"></div>',
    "SHOWN positioned box before positioned text": (
        f'<div class="b" style="position:relative"></div><p style="{UP};position:relative">{{}}</p>'
    ),
    "COVERED positioned box before static text": (
        f'<div class="b" style="position:relative"></div><p style="{UP}">{{}}</p>'
    ),
    "SHOWN box behind": '<div class="b" style="position:absolute;z-index:-1"></div><p>{}</p>',
    "COVERED higher box before it": (
        f'<div class="b" style="position:relative;z-index:2"></div><p style="{UP};position:relative;z-index:1">{{}}</p>'
    ),
    "SHOWN higher box in a lower context": (
        '<div style="position:relative;z-index:0"><div class="b" style="position:absolute;z-index:9"></div></div>'
        '<p style="position:relative;z-index:1">{}</p>'
    ),
    "COVERED higher box in no context": (
        '<div style="position:relative"><div class="b" style="position:absolute;z-index:9"></div></div>'
        '<p style="position:relative;z-index:1">{}</p>'
    ),
    "SHOWN higher box in a faded context": (
        '<div style="opacity:0.99"><div class="b" style="position:absolute;z-index:9"></div></div>'
        '<p style="position:relative;z-index:1">{}</p>'
    ),
    "SHOWN higher box in a transformed context": (
        '<div style="transform:translate(0)"><div class="b" style="position:absolute;z-index:9"></div></div>'
        '<p style="position:relative;z-index:1">{}</p>'
    ),
    "COVERED higher box in a size container": (
        '<div style="container-type:inline-size"><div class="b" style="position:absolute;z-index:9"></div></div>'
        '<p style="position:relative;z-index:1">{}</p>'
    ),
    "SHOWN float under a line": '<div class="b" style="float:left;margin-right:-300px"></div><p>{}</p>',
    "COVERED inline block after it": (
        f'<p>{{}}</p><div style="{UP};line-height:0"><span class="b" style="display:inline-block"></span></div>'
    ),
    "SHOWN inline block before it": (
        f'<div style="line-height:0"><span class="b" style="display:inline-block"></span></div><p style="{UP}">{{}}</p>'
    ),
    "COVERED flex item after it": (
        '<div style="display:flex"><p style="flex:none;width:300px">{}</p>'
        '<div class="b" style="flex:none;margin-left:-300px"></div></div>'
    ),
    "COVERED flex item with a z-index before it": (
        '<div style="display:flex"><div class="b" style="flex:none;z-index:1"></div>'
        '<p style="flex:none;margin-left:-300px">{}</p></div>'
    ),
    "COVERED flex item ordered after it": (
        '<div style="display:flex"><div class="b" style="flex:none;order:2;margin-left:-300px"></div>'
        '<p style="flex:none;width:300px;order:1">{}</p></div>'
    ),
    "COVERED box in it": '<p style="position:relative">{}<span class="b" style="position:absolute;left:0;top:0"></span></p>',
    "SHOWN box behind in it": (
        '<p style="position:relative;z-index:0">{}<span class="b" style="position:absolute;left:0;top:0;z-index:-1">'
        "</span></p>"
    ),
    "SHOWN light text on a dark box behind in it": (
        '<p style="position:relative;z-index:0;color:#fff">{}<span class="b" style="position:absolute;left:0;top:0;'
        'z-index:-1;background:#123"></span></p>'
    ),
    "COVERED after box": '<p class="after">{}</p>',
    "COVERED moved after box": '<p class="after moved">{}</p>',
    "SHOWN after box behind": '<p class="after behind">{}</p>',
    "SHOWN after box beside it": '<p class="after beside">{}</p>',
    "SHOWN box cut off": (
        f'<p>{{}}</p><div style="{UP};position:relative;height:40px;width:0;overflow:hidden"><div class="b"></div></div>'
    ),
    "SHOWN box scrolled away": (
        f'<p>{{}}</p><div style="{UP};position:relative;height:40px;overflow:auto"><div style="height:200px"></div>'
        '<div class="b"></div></div>'
    ),
    "SHOWN box that's nearly clear": f'<p>{{}}</p><div class="b" style="{UP};position:relative;opacity:0.3"></div>',
    "SHOWN box in nearly clear one": (
        f'<p>{{}}</p><div style="{UP};position:relative;opacity:0.3"><div class="b"></div></div>'
    ),
    "SHOWN box not shown": f'<p>{{}}</p><div class="b" style="{UP};position:relative;visibility:hidden"></div>',
    # An inline box in several pieces: each line's background is painted over what's on the lines before.
    "COVERED block before a line of its box": f'<div><b class="lines">Rye<p style="{ONE_LINE_UP}">{{}}</p>{WIDE}</b></div>',
    "COVERED line before a line of its box": f'<div class="tight"><b class="lines"><i>{{}}</i><br>{WIDE}</b></div>',
    "COVERED line before another of its own": f'<div class="tight"><b class="lines">{{}}<br>{WIDE}</b></div>',
    "COVERED most of a line before a line of its box": (
        f'<div class="tight" style="line-height:4px"><b class="lines"><i>{{}}</i><br>{WIDE}</b></div>'
    ),
    "SHOWN block after a line of its box": (
        f'<div class="dark"><b class="lines">{WIDE}<p style="{ONE_LINE_UP}">{{}}</p></b></div>'
    ),
    "SHOWN line after a line of its box": f'<div class="tight dark"><b class="lines">{WIDE}<br><i>{{}}</i></b></div>',
}
STYLE = """body { margin: 0; background: #fff; color: #111; } section { height: 48px; }
p { margin: 0; height: 40px; line-height: 40px; width: 300px; font-size: 13px; }
.b { display: block; width: 300px; height: 40px; background: #fff; }
.after { position: relative; }
.after::after { content: ""; position: absolute; left: 0; top: 0; width: 300px; height: 40px; background: #fff; }
.moved::after { left: 50%; transform: translateX(-50%); }
.behind { z-index: 0; } .behind::after { z-index: -1; }
.beside::after { left: 310px; }
.lines { background: #fff; font-size: 13px; } .tight { line-height: 1px; padding: 16px 0; } .dark { background: #234; }"""
DIALOG = """<style>dialog { border: 0; padding: 0; width: 0; height: 0; } dialog::backdrop { background: none; }</style>
<dialog></dialog><script>document.querySelector("dialog").showModal();</script>"""


@pytest.mark.parametrize("dialog", ["", DIALOG], ids=["found by hit testing", "behind a dialog"])
def test_a_box_covers_a_text_only_when_its_painted_over_it(renderer: PageRenderer, tmp_path: Path, dialog: str) -> None:
    sections = "".join(f"<section>{case.format(name)}</section>" for name, case in CASES.items())
    page = f"<!doctype html><title>Order</title><style>{STYLE}</style>{sections}{dialog}"
    (tmp_path / "page.html").write_text(page, encoding="utf-8")
    with serve_fixtures(tmp_path) as site:
        result = renderer.render(f"{site.base_url}/page.html")
    hidden = " ".join(item.text for item in result.hidden)
    names = re.findall("|".join(sorted(map(re.escape, CASES), key=len, reverse=True)), hidden)
    assert sorted(names) == sorted(name for name in CASES if name.startswith("COVERED"))
    assert result.under_overlay == ()
    assert [note for note in result.notes if "wasn't judged" in note] == []
