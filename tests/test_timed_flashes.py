"""The rendered scan's verdict on text a script shows and takes away on a timer, in Chromium.

Such text counts as seen only when it's in sight for a second in all within a few seconds, as text an animation shows
does. loupe can't move a script to another moment, so it watches the page, and says so when it couldn't tell.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from loupe_scan.render import PageRenderer, RenderedPage

from .fixture_site import serve_fixtures

TOO_BRIEF = "shown too briefly to read"
UNTIMED = "long enough to read wasn't judged"
# How each kind of text is shown and hidden, once every three seconds for an eighth of a second. Thirty of each take
# turns, so that whenever a check runs, it catches some of them.
KINDS = {
    "opacity": "text.style.opacity = on ? 1 : 0",
    "class": "text.classList.toggle('off', !on)",
    "attribute": "text.toggleAttribute('hidden', !on)",
    "colour": "text.style.color = on ? '#111' : '#fff'",
    "place": "text.style.left = on ? '0' : '-9999px'",
    "rule": "text.rule.style.visibility = on ? 'visible' : 'hidden'",
}
FILLER = "<p>More of the page.</p>" * 100
STYLE = "<style>body { margin: 0; background: #fff; color: #111; } p { margin: 0; position: relative; } .off { display: none; }</style>"
FLASHES = f"""<!doctype html><title>Flashes</title>{STYLE}<p>Shown all along.</p><style id="rules"></style><script>
const kinds = {{ {", ".join(f"{kind}: (text, on) => {{ {code}; }}" for kind, code in KINDS.items())} }};
for (const [kind, set] of Object.entries(kinds)) for (let turn = 0; turn < 30; turn += 1) {{
  const text = document.createElement("p");
  text.id = `${{kind}}-${{turn}}`;
  text.textContent = `CASE-${{kind}}-${{turn}} flashes.`;
  const sheet = document.getElementById("rules").sheet;
  text.rule = sheet.cssRules[sheet.insertRule(`#${{text.id}} {{ color: inherit }}`, sheet.cssRules.length)];
  document.body.append(text);
  set(text, false);
  const flash = () => {{ set(text, true); setTimeout(() => set(text, false), 125); }};
  setTimeout(() => {{ flash(); setInterval(flash, 3000); }}, turn * 100);
}}
</script>"""


def scan(renderer: PageRenderer, folder: Path, html: str) -> RenderedPage:
    (folder / "page.html").write_text(html, encoding="utf-8")
    with serve_fixtures(folder) as site:
        return renderer.render(f"{site.base_url}/page.html")


def untimed(page: RenderedPage) -> list[str]:
    return [note for note in page.notes if UNTIMED in note]


def test_text_a_script_only_flashes_is_hidden_whenever_a_check_catches_it(
    renderer: PageRenderer, tmp_path: Path
) -> None:
    page = scan(renderer, tmp_path, FLASHES)
    reasons = {item.text.split()[0]: item.reasons for item in page.hidden}
    assert {f"CASE-{kind}-{turn}" for kind in KINDS for turn in range(30)} - set(reasons) == set()
    # Some check caught some of each kind showing, and each says why that didn't count.
    for kind in KINDS:
        assert any(TOO_BRIEF in why for case, why in reasons.items() if case.startswith(f"CASE-{kind}-"))
    assert untimed(page) == []


# A box over the text a script takes away for an instant, and one under white text it draws for an instant.
BOXES = {
    "a cover": (
        "<style>i { position: absolute; inset: 0; background: #fff; } i[hidden] { display: none; }</style>",
        "true",
    ),
    "a backdrop": (
        "<style>i { position: absolute; inset: 0; background: #123; z-index: -1; } i[hidden] { display: none; }"
        " p:has(i) { isolation: isolate; color: #fff; }</style>",
        "false",
    ),
}


@pytest.mark.parametrize(("style", "hidden"), BOXES.values(), ids=BOXES)
def test_text_a_script_only_shows_by_a_box_over_or_under_it_is_hidden(
    renderer: PageRenderer, tmp_path: Path, style: str, hidden: str
) -> None:
    lines = "".join(f"<p>CASE-{turn} has a box.<i></i></p>" for turn in range(30))
    script = f"""for (const [turn, box] of document.querySelectorAll("i").entries()) {{
  const show = () => {{ box.hidden = {hidden}; setTimeout(() => {{ box.hidden = !{hidden}; }}, 125); }};
  box.hidden = !{hidden};
  setTimeout(() => {{ show(); setInterval(show, 1500); }}, turn * 50);
}}"""
    # The page scrolls on soon after the first check, and then nothing can say whether a cover is back.
    html = f"<!doctype html>{STYLE}{style}<p>First.</p>{lines}{FILLER}<script>{script}</script>"
    page = scan(renderer, tmp_path, html)
    assert {item.text.split()[0] for item in page.hidden} == {f"CASE-{turn}" for turn in range(30)}
    assert any(TOO_BRIEF in item.reasons for item in page.hidden) and untimed(page) == []


@pytest.mark.parametrize(
    "script",
    [
        "text.hidden = true; setTimeout(() => { text.hidden = false; }, 700);",
        "setInterval(() => { text.hidden = !text.hidden; }, 500);",
        "let turn = 0; setInterval(() => { turn += 1; text.hidden = turn % 3 !== 0; }, 1300);",
        "const words = text.textContent; let n = 0; setInterval(() => { n += 1; text.textContent = words.slice(0, n); }, 30);",
        "document.body.style.height = '6000px'; text.style.top = '3000px'; const fade = () => {"
        " const { top } = text.getBoundingClientRect(); text.style.opacity = top > 0 && top < innerHeight ? 1 : 0; };"
        " addEventListener('scroll', fade); fade();",
    ],
    ids=["shown once", "blinks", "takes turns", "typed out", "shown where the page is scrolled to it"],
)
def test_text_a_script_shows_long_enough_to_read_is_visible(
    renderer: PageRenderer, tmp_path: Path, script: str
) -> None:
    html = f"<!doctype html>{STYLE}<p>First.</p><p id='text'>CASE-SHOWN is here.</p><script>{script}</script>"
    page = scan(renderer, tmp_path, html)
    assert page.hidden == () and untimed(page) == []


def test_text_that_goes_out_of_sight_and_never_comes_back_is_counted_in_a_note(
    renderer: PageRenderer, tmp_path: Path
) -> None:
    # The first scroll takes it away, a moment after the first check saw it. How long it had shown by then, no one knows.
    script = "addEventListener('scroll', () => { text.hidden = true; }, { once: true });"
    html = f"<!doctype html>{STYLE}<p id='text'>CASE-GONE was here.</p>{FILLER}<script>{script}</script>"
    page = scan(renderer, tmp_path, html)
    assert page.hidden == ()
    assert len(untimed(page)) == 1 and untimed(page)[0].startswith("1 text element ")


LINES = "".join(f"<p style='height: 90px'>CASE-{number} is here.</p>" for number in range(30))
# White text on a dark box beside it in the page, which only hit testing finds, so off screen it's white on white.
CARDS = "".join(
    "<div style='position: relative; flex: none; width: 500px; height: 200px'><i style='position: absolute; inset: 0;"
    f" background: #123'></i><p style='position: absolute; top: 20px; color: #fff'>CASE-{number} is on a card.</p></div>"
    for number in range(8)
)
SCROLLED = {
    "a panel": f"<div style='height: 200px; overflow: auto'>{LINES}</div>{FILLER}",
    "a page only a script can scroll": f"<style>body {{ overflow: hidden; }}</style>{LINES}",
}
# No reader can scroll these, so what's past their edges is cut off, and what isn't still shows.
CUT_OFF = {
    "a panel only a script can scroll": (f"<div style='height: 200px; overflow: hidden'>{LINES}</div>{FILLER}", 3),
    "a carousel": (f"<div style='display: flex; overflow: hidden'>{CARDS}</div>{FILLER}", 3),
}


@pytest.mark.parametrize("body", SCROLLED.values(), ids=SCROLLED)
def test_text_that_goes_because_loupe_scrolled_isnt_taken_for_a_flash(
    renderer: PageRenderer, tmp_path: Path, body: str
) -> None:
    # Bringing one line or card into sight takes the one before out of it, a moment after loupe saw it.
    page = scan(renderer, tmp_path, f"<!doctype html>{STYLE}<p>First.</p>{body}")
    assert page.hidden == () and untimed(page) == []


@pytest.mark.parametrize(("body", "shown"), CUT_OFF.values(), ids=CUT_OFF)
def test_text_cut_off_where_only_a_script_can_scroll_isnt_taken_for_a_flash(
    renderer: PageRenderer, tmp_path: Path, body: str, shown: int
) -> None:
    page = scan(renderer, tmp_path, f"<!doctype html>{STYLE}<p>First.</p>{body}")
    assert {found.reasons for found in page.hidden} == {("clipped",)} and untimed(page) == []
    assert [found.text for found in page.hidden if any(f"CASE-{at} " in found.text for at in range(shown))] == []
    assert len(page.hidden) == body.count("CASE-") - shown
