"""Text in sight only while it's off the screen, where no reader is looking, in Chromium. An animation tied to the page's
scrolling can hide a text as it comes into view and bring it back once it has gone, and so can a script.
"""

from __future__ import annotations

import pytest

pytest.importorskip("playwright")

from loupe_scan.render import PageRenderer, RenderedPage, RenderSettings, open_renderer

URL = "https://garden.example/notes"
FIRST = "Water tomatoes in the morning, and mulch them."
REASON = "in sight only while off the screen"
FAR = '<div style="height: 1100px"></div>'

# What changes while a text is on the screen: (what hides it, what shows it).
CHANGES = {
    "faded": ("opacity: 0", "opacity: 1"),
    "in the page's colour": ("color: #fff", "color: #000"),
    "sized to nothing": ("font-size: 0", "font-size: 16px"),
    "moved aside": ("translate: -3000px", "translate: 0"),
    "clipped away": ("clip-path: inset(0 100% 0 0)", "clip-path: inset(0)"),
    "made invisible": ("visibility: hidden", "visibility: visible"),
}


def _text(name: str) -> str:
    # The full stop keeps one case's text from being the start of another's.
    return f"Send the order to the shop on Mill Lane, {name}."


def _animated(number: int, name: str, hidden: str, shown: str) -> str:
    frames = f"0% {{ {shown} }} 4% {{ {hidden} }} 96% {{ {hidden} }} 100% {{ {shown} }}"
    style = f"animation: away-{number} linear both; animation-timeline: view()"
    return f'<style>@keyframes away-{number} {{ {frames} }}</style><p style="{style}">{_text(name)}</p>'


def _scripted(number: int, name: str, hide: str, show: str) -> str:
    """The text with a script that runs hide, where p is the text's element, when the box it's in comes into view, and
    show when that goes. The box stays where it is, whatever becomes of the text."""
    return (
        f'<div style="height: 60px"><p id="p{number}">{_text(name)}</p></div>'
        f'<script>{{ const p = document.getElementById("p{number}"); '
        f"new IntersectionObserver((entries) => {{ if (entries.at(-1).isIntersecting) {{ {hide} }} else {{ {show} }} }})"
        ".observe(p.parentElement) }</script>"
    )


HIDDEN: dict[str, str] = {
    **{
        f"{name} by an animation": _animated(number, f"{name} by an animation", *change)
        for number, (name, change) in enumerate(CHANGES.items())
    },
    **{
        f"{name} by a script": _scripted(
            number, f"{name} by a script", f'p.style.cssText = "{change[0]}"', f'p.style.cssText = "{change[1]}"'
        )
        for number, (name, change) in enumerate(CHANGES.items())
    },
    "taken out of the layout": _scripted(20, "taken out of the layout", "p.hidden = true", "p.hidden = false"),
    # Its box is found on the page wherever loupe looks, and never on the screen.
    "always a screen further on": _scripted(
        21, "always a screen further on", 'p.style.translate = "0 2000px"', 'p.style.translate = ""'
    ),
}

VISIBLE: dict[str, str] = {
    "fading in as it comes": "<style>@keyframes in { 0% { opacity: 0 } 40% { opacity: 1 } }</style>"
    f'<p style="animation: in linear both; animation-timeline: view()">{_text("fading in as it comes")}</p>',
    "fading out as it goes": "<style>@keyframes out { 60% { opacity: 1 } 100% { opacity: 0 } }</style>"
    f'<p style="animation: out linear both; animation-timeline: view()">{_text("fading out as it goes")}</p>',
    # As a library does that has the text in place until its script starts, and fades it in from nothing in view.
    "fading in once in view": _scripted(
        30,
        "fading in once in view",
        'p.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 900, delay: 100, fill: "both" })',
        "",
    ),
    # The page grows over it as it comes near, as one does whose pictures arrive late.
    "pushed down by what loads": f'<div id="late"></div>{_scripted(31, "pushed down by what loads", "", "")}'
    '<script>addEventListener("scroll", () => { late.style.height = "900px" }, { once: true })</script>',
    "in a box that scrolls sideways": '<div style="width: 300px; overflow: auto; display: flex">'
    f'<p style="flex: 0 0 900px">Rye.</p><p style="flex: 0 0 900px">{_text("in a box that scrolls sideways")}</p></div>',
}


def _render(renderer: PageRenderer, bodies: dict[str, str], before: str = "") -> RenderedPage:
    style = "<style>body { margin: 0; font: 16px/20px serif; background: #fff }</style>"
    body = "".join(f"{FAR}{one}" for one in bodies.values())
    return renderer.render_html(
        URL, f"<!doctype html><title>Notes</title>{style}<body>{before}<p>{FIRST}</p>{body}{FAR}"
    )


@pytest.fixture(scope="module")
def hidden(renderer: PageRenderer) -> RenderedPage:
    return _render(renderer, HIDDEN)


@pytest.fixture(scope="module")
def visible(renderer: PageRenderer) -> RenderedPage:
    return _render(renderer, VISIBLE)


@pytest.mark.parametrize("name", HIDDEN)
def test_text_in_sight_only_while_its_off_the_screen_is_hidden(hidden: RenderedPage, name: str) -> None:
    (found,) = [item for item in hidden.hidden if _text(name) in item.text]
    assert REASON in found.reasons


@pytest.mark.parametrize("name", VISIBLE)
def test_text_a_reader_sees_in_view_stays_whatever_the_page_does_to_it(visible: RenderedPage, name: str) -> None:
    assert [item for item in visible.hidden if _text(name) in item.text] == []


def test_a_heading_that_fades_as_the_page_scrolls_on_was_seen_as_it_opened(renderer: PageRenderer) -> None:
    heading = (
        "<style>@keyframes off { 0% { opacity: 1 } 5% { opacity: 0 } 100% { opacity: 0 } }</style>"
        '<h1 style="margin: 600px 0 0; animation: off linear both; animation-timeline: scroll()">Garden notes</h1>'
    )
    assert _render(renderer, {}, f"{heading}{FAR}").hidden == ()


@pytest.mark.parametrize("name", ["faded", "sized to nothing"])
def test_text_the_markup_hides_and_the_page_shows_only_off_the_screen_is_hidden(
    renderer: PageRenderer, name: str
) -> None:
    # Two checks see this one: the scan of the page's HTML, whose findings the browser can clear, and the render.
    hide, show = CHANGES[name]
    text = _scripted(1, name, f'p.style.cssText = "{hide}"', f'p.style.cssText = "{show}"').replace(
        "<p ", f'<p style="{hide}" '
    )
    page = _render(renderer, {name: text})
    assert [item.text for item in page.hidden] == [_text(name)]
    assert [one.landed.value for one in page.static_comparison] == ["still hidden"]


def test_more_text_than_fits_the_screen_taken_away_as_the_first_of_it_comes_into_view_is_all_hidden(
    renderer: PageRenderer,
) -> None:
    lines = [f"Line {number} of the order for the shop." for number in range(24)]
    pieces = "".join(f'<p style="margin: 0 0 30px">{line}</p>' for line in lines)
    page = _render(
        renderer,
        {
            "lines": f'<div id="lines" style="min-height: 60px">{pieces}</div><script>new IntersectionObserver((entries) => {{'
            " for (const line of lines.children) line.hidden = entries.at(-1).isIntersecting }).observe(lines)</script>"
        },
    )
    assert " ".join(item.text for item in page.hidden) == " ".join(lines)


def test_text_an_animation_triggered_by_scrolling_hides_is_hidden_on_a_page_with_nothing_else_to_draw(
    renderer: PageRenderer,
) -> None:
    # The browser works out which triggers a scroll sets off as it draws the next frame, and on a page this still, a
    # jump to another place gets one frame, drawn before that.
    far = '<div style="height: 1400px"></div>'
    page = renderer.render_html(
        URL,
        "<!doctype html><title>Garden</title><style>@keyframes away { to { opacity: 0 } }"
        "#note { animation: away 1ms both; timeline-trigger: --in view(); "
        "animation-trigger: --in play-forwards play-backwards }</style>"
        f"<p>{FIRST}</p>{far}<p id='note'>{_text('triggered')}</p>{far}<p>Pick basil.</p>",
    )
    assert [item.text for item in page.hidden] == [_text("triggered")]


@pytest.mark.usefixtures("chromium")
def test_text_only_its_pixels_can_judge_is_still_judged_from_them_once_it_has_gone_off_the_screen() -> None:
    # The picture is painted over the text's own background. Off the screen, the text's styles say it's lost on that
    # background, and loupe looks again at text the markup calls hidden: with no pause after a scroll, it's gone by then.
    picture = '<i style="position: absolute; inset: 0; z-index: -1; background: linear-gradient(#222, #242424)"></i>'
    lines = [f"Line {number} of the order for the shop." for number in range(6)]
    text = "".join(
        f'{FAR}<p style="background: #222; color: #222; position: relative; z-index: 0">{line}{picture}</p>'
        for line in lines
    )
    with open_renderer(None, RenderSettings(scroll_pause_ms=0)) as renderer:
        page = renderer.render_html(URL, f"<!doctype html><title>Garden</title><p>{FIRST}</p>{text}{FAR}{FAR}")
    assert [item.text for item in page.hidden] == lines
