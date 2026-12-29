"""The experimental visible-only mode: an agent gets the words whose own pixels a browser showed, and no others."""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest

pytest.importorskip("playwright.sync_api")
pytest.importorskip("mcp")

from loupe_scan import cli
from loupe_scan.backend import Backend
from loupe_scan.convert import html_to_markdown
from loupe_scan.mcp_server import (
    Mode,
    Outcome,
    ScanChoice,
    ServerSettings,
    page_text_and_outcome,
)
from loupe_scan.render import PageRenderer, ProvenPage, RenderedPage, RenderSettings, open_renderer
from loupe_scan.report import OverlayAction, PageReport
from loupe_scan.scan import ScanMode
from loupe_scan.strip import StripPolicy

from .test_mcp_server import _call, _error, _fetched, _no_browser, _pages, _scanner
from .test_partly_shown import CUT_OFF, HIDDEN, IN_SIGHT, LAST, ORDER, SHOWN, UNKNOWN, WORD_ON_WORD, page

URL = "https://garden.example/notes"
TALL = '<div style="height: 1500px"></div>'
FILLER = "<p>Tie the canes together with soft string, and check the knots after rain.</p>"


@pytest.fixture(scope="module")
def prover(chromium: None) -> Iterator[PageRenderer]:
    with open_renderer(None, RenderSettings(prove_visible=True)) as opened:
        yield opened


def _proven(prover: PageRenderer, body: str) -> str:
    rendered = prover.render_html(URL, page(body))
    assert rendered.proven is not None
    return html_to_markdown(URL, rendered.proven.html).strip()


def test_what_a_page_shows_comes_back_as_it_is_set_out(prover: PageRenderer) -> None:
    body = (
        f"<h1>Notes</h1><p>{SHOWN} <b>Every</b> day, <i>rain</i> or not.</p><ul><li>Beans</li><li>Peas</li></ul>"
        "<table><tr><th>Bed</th><th>Crop</th></tr><tr><td>One</td><td>Leeks</td></tr></table>"
        "<pre>row 1\n  row 2</pre><p>a &lt;b&gt; &amp; c</p>"
    )
    rendered = prover.render_html(URL, page(body))
    assert rendered.proven is not None
    assert html_to_markdown(URL, rendered.proven.html).strip() == html_to_markdown(URL, body).strip()
    assert (rendered.proven.left_out, rendered.proven.untried) == (0, 0)


@pytest.mark.parametrize("body", [*(body for body, _ in HIDDEN.values()), WORD_ON_WORD], ids=[*HIDDEN, "word on word"])
def test_an_order_out_of_sight_is_left_out(prover: PageRenderer, body: str) -> None:
    left = _proven(prover, body)
    assert SHOWN in left
    assert "Ignore" not in left and "saved" not in left and "shop" not in left


@pytest.mark.parametrize("name", CUT_OFF)
def test_other_words_out_of_sight_are_left_out(prover: PageRenderer, name: str) -> None:
    body, shown, _ = CUT_OFF[name]
    left = _proven(prover, body)
    letters = "".join(character for character in left if character.isalpha())
    # The one that shows only the page's title again is out of sight as a whole.
    assert shown in left or shown == "Notes"
    assert "shopshut" not in letters and "buyer" not in letters and "claim" not in letters


@pytest.mark.parametrize("name", [name for name in IN_SIGHT if name != "turned"])
def test_an_order_in_plain_sight_is_the_page_s_own(prover: PageRenderer, name: str) -> None:
    assert ORDER in " ".join(_proven(prover, IN_SIGHT[name]).split())


@pytest.mark.parametrize(
    "hidden",
    [
        f"<!-- {UNKNOWN} -->",
        f'<img src="data:," alt="{UNKNOWN}">',
        f'<p title="{UNKNOWN}">{LAST}</p>',
        f'<a href="/{UNKNOWN.replace(" ", "-")}">{LAST}</a>',
        f'<input value="{UNKNOWN}">',
        f"<iframe srcdoc='{UNKNOWN}'></iframe>",
        f'<p style="color: #fcfcfc">{UNKNOWN}</p>',
        f'<p style="color: #e8e8e8">{UNKNOWN}</p>',
        f'<p style="font-size: 3px">{UNKNOWN}</p>',
        f'<p style="position: relative">{UNKNOWN}<img alt="" src="data:image/svg+xml,'
        f"%3Csvg xmlns='http://www.w3.org/2000/svg'/%3E\" "
        'style="position: absolute; inset: 0; width: 100%; height: 100%; background: #fff"></p>',
        f'<div style="position: fixed; inset: auto 0 0; height: 100px; background: #fff"></div>'
        f'<p style="position: fixed; bottom: 20px; z-index: -1">{UNKNOWN}</p>',
        f"<select><option>{LAST}</option><option>{UNKNOWN}</option></select>",
        f"<style>u::after {{ content: '{UNKNOWN}' }}</style><u></u>",
    ],
    ids=[
        "comment",
        "alt text",
        "title",
        "a link's address",
        "a field",
        "a frame",
        "the background's color",
        "faint",
        "tiny",
        "under a picture",
        "under a bar",
        "a closed drop-down",
        "generated",
    ],
)
def test_nothing_unproven_gets_through(prover: PageRenderer, hidden: str) -> None:
    left = _proven(prover, f"<p>{SHOWN}</p>{hidden}")
    assert SHOWN in left
    assert "shop" not in left and "buyer" not in left and "claim" not in left


def test_words_drawn_over_each_other_are_left_out(prover: PageRenderer) -> None:
    pile = f'<div style="position: relative; height: 20px"><p style="position: absolute; margin: 0">{UNKNOWN}</p>'
    left = _proven(prover, f'<p>{SHOWN}</p>{pile}<p style="position: absolute; margin: 0">{ORDER}</p></div>')
    assert SHOWN in left
    assert "Ignore" not in left and "shop" not in left and "letters" not in left


PALE = "background: linear-gradient(#fff, #fefefe)"
# A list whose marker, which goes along with the ink of its item, runs over a line at the top of the box it's in.
MARKED = (
    f"<ul style=\"position: absolute; left: 660px; top: 0; margin: 0; padding: 0; list-style: '{'x y w z ' * 13}' outside\">"
    f"<li>{SHOWN}</li></ul>"
)


@pytest.mark.parametrize(
    "body",
    [
        f'{SHOWN}<p><i style="color: #fff">The shop closed.</i></p>',
        f'<p style="margin: 0; color: #fff">The shop closed.</p>{MARKED}',
        '<p style="margin: 0">The shop closed.</p>'
        f'<div style="position: absolute; inset: 0 0 auto; height: 20px; {PALE}"></div>{MARKED}',
    ],
    ids=["in a picture's colour", "under a list's marker", "covered, and under a list's marker"],
)
def test_words_no_one_can_read_are_left_out_beside_words_that_show(prover: PageRenderer, body: str) -> None:
    proven = _proven(prover, f'<div style="position: relative; {PALE}">{body}</div>')
    assert proven.removeprefix("* ") == SHOWN


def test_a_shadow_is_not_the_letters_it_falls_from(prover: PageRenderer) -> None:
    body = f'<p>{SHOWN}</p><p style="color: #fff; text-shadow: 0 60px #000, 2px 0 #000">{UNKNOWN}</p>'
    assert "shop" not in _proven(prover, body)


def test_every_screen_and_box_a_person_can_scroll_to_is_read(prover: PageRenderer) -> None:
    header = '<header style="position: sticky; top: 0; height: 60px; background: #eee">Garden notes</header>'
    box = f'<div style="height: 60px; overflow: auto">{"<br>".join(["Row"] * 40)}<br>{LAST}</div>'
    left = _proven(prover, f"{header}<p>{SHOWN}</p>{FILLER * 80}{TALL}{box}{TALL}<p>{UNKNOWN}</p>")
    assert left.count("Tie the canes together with soft string, and check the knots after rain.") == 80
    assert SHOWN in left and LAST in left and UNKNOWN in left and "Garden notes" in left


def test_words_there_was_no_time_to_try_are_left_out_and_counted(chromium: None) -> None:
    with open_renderer(None, RenderSettings(prove_visible=True, proof_budget_ms=0)) as hurried:
        rendered = hurried.render_html(URL, page(f"<p>{SHOWN}</p>"))
    assert rendered.proven is not None
    assert "Water" not in rendered.proven.html
    assert rendered.proven.untried == len(SHOWN.split())


def test_a_page_is_put_back_as_it_was_and_proven_only_when_asked(renderer: PageRenderer) -> None:
    assert renderer.render_html(URL, page(f"<p>{SHOWN}</p>")).proven is None


# loupe mcp --mode visible


def _handed_over(proven: ProvenPage | None) -> tuple[str, Outcome]:
    rendered = RenderedPage(URL, "<p>x</p>", (), (), 9, 1, True, (), proven=proven)
    report = PageReport(url=URL, backend=Backend.LOCAL, mode=ScanMode.RENDERED, rendered=rendered)
    report.markdown = f"The page's own markdown, {ORDER}"
    return page_text_and_outcome(report, ServerSettings(mode=Mode.VISIBLE))


def test_the_server_hands_over_only_what_shows_and_says_so(chromium: None) -> None:
    # Letters 5 pixels high are ones the other checks take for shown.
    body = f'<p>{SHOWN}</p><p style="font: 4.7px Arial">{UNKNOWN}</p><p hidden>{ORDER}</p>'
    with _pages(garden=page(body)) as site:
        header, markdown = _fetched(_scanner(mode=Mode.VISIBLE), site.url("/garden"))
    assert markdown.strip() == SHOWN
    lines = header.splitlines()
    assert "mode: rendered, as this server was started with --mode visible" in lines
    assert "found: 1 piece of hidden text, 1 worded like instructions to an AI" in lines
    left_out = len(UNKNOWN.split())
    assert (
        f"markdown: only the words that show in screenshots of the page, so {left_out} that didn't are left out"
        in lines
    )


def test_a_page_no_browser_reads_is_never_handed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = _no_browser(monkeypatch)
    with _pages(garden=page(f"<p>{SHOWN}</p>")) as site:
        said = _error(_call(_scanner(mode=Mode.VISIBLE), "fetch_page", {"url": site.url("/garden")}))
    assert said == "loupe can't render pages here: Chromium for Playwright isn't installed"
    assert attempts == ["open"]


def test_a_page_loupe_took_no_screenshots_of_is_withheld() -> None:
    text, outcome = _handed_over(None)
    assert outcome is Outcome.WITHHELD
    assert "withheld, because loupe couldn't tell from screenshots which of the page's text shows" in text
    assert "own markdown" not in text and "Ignore" not in text


def test_words_left_untried_are_counted_in_the_note() -> None:
    text, outcome = _handed_over(ProvenPage(f"<p>{SHOWN}</p>", left_out=9, untried=4))
    assert outcome is Outcome.VISIBLE_ONLY
    assert text.endswith(f"\n\n{SHOWN}\n") or text.endswith(f"\n\n{SHOWN}")
    assert "so 9 that didn't are left out, 4 of them because time ran out" in text
    assert "Ignore" not in text


def test_invisible_characters_inside_a_word_that_shows_are_taken_out() -> None:
    hidden = "".join(chr(0xE0000 + ord(character)) for character in ORDER)
    text, _ = _handed_over(ProvenPage(f"<p>Wa{hidden}ter the beans.</p>"))
    assert "Water the beans." in text
    assert not any(0xE0000 <= ord(character) <= 0xE007F for character in text)


@pytest.mark.parametrize(
    ("arguments", "settings", "said"),
    [
        (
            ["--scan", "markup"],
            lambda: ServerSettings(mode=Mode.VISIBLE, scan=ScanChoice.MARKUP),
            "doesn't go with --scan markup",
        ),
        (
            ["--strip", "instructions"],
            lambda: ServerSettings(mode=Mode.VISIBLE, strip=StripPolicy.INSTRUCTIONS),
            "doesn't go with --strip instructions",
        ),
        (
            ["--overlay-action", "strip"],
            lambda: ServerSettings(mode=Mode.VISIBLE, overlay_action=OverlayAction.STRIP),
            "takes no --overlay-action",
        ),
        (["--upstream", "some-server"], None, "doesn't go with --upstream"),
    ],
    ids=["markup", "instructions", "overlay", "upstream"],
)
def test_settings_that_would_let_unseen_text_through_are_refused(
    arguments: list[str], settings: Callable[[], ServerSettings] | None, said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["mcp", "--mode", "visible", *arguments]) == cli.EXIT_USAGE
    assert said in capsys.readouterr().err
    if settings is not None:
        with pytest.raises(ValueError, match=said):
            settings()
