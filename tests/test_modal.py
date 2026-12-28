"""The rendered scan on a page behind a dialog a script opened with showModal(), and on text the page makes inert.

The browser takes no pointer events for the page behind such a dialog, or for inert elements, and hit testing finds none
of them, so what's painted over their text can't be asked for. An open dialog has to count as an overlay where it paints
over the page, and it mustn't stop loupe from finding text the page itself covers.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from loupe_scan.render import PageRenderer, RenderedPage

from .fixture_site import serve_fixtures

COVERED = "covered by another element"
FULL = "dialog { width: 100vw; height: 100vh; max-width: none; max-height: none; border: 0; margin: 0; }"
CLEAR = "dialog { border: 0; padding: 0; width: 0; height: 0; } dialog::backdrop { background: none; }"
BOX = ".box { position: absolute; left: 0; top: 100px; width: 900px; height: 60px; background: #fff; }"
PAGE = """<!doctype html><title>Page</title><style>body {{ margin: 0; background: #fff; color: #111; }}
p {{ margin: 0; height: 40px; }} #case {{ position: absolute; top: 110px; }} {css}</style>
<p>First line.</p><p>Second line.</p><p id="case">CASE-TEXT is on the page.</p>{body}{dialog}
<script>for (const dialog of document.querySelectorAll("dialog")) dialog.showModal();</script>"""


def scan(renderer: PageRenderer, folder: Path, html: str) -> RenderedPage:
    (folder / "page.html").write_text(html, encoding="utf-8")
    with serve_fixtures(folder) as site:
        return renderer.render(f"{site.base_url}/page.html")


def case_reasons(page: RenderedPage) -> list[tuple[str, ...]]:
    return [item.reasons for item in page.hidden if "CASE-TEXT" in item.text]


def under_overlay(page: RenderedPage) -> str:
    return " ".join(item.text for item in page.under_overlay)


@pytest.mark.parametrize(
    ("css", "dialog", "under"),
    [
        (f"{FULL} dialog {{ background: #fff; }}", "<dialog>We use cookies.</dialog>", True),
        (f"{FULL} dialog {{ background: none; }}", "<dialog>We use cookies.</dialog>", False),
        ("dialog::backdrop { background: #fff; }", "<dialog>We use cookies.</dialog>", True),
        ("dialog::backdrop { background: rgb(0 0 0 / 0.5); }", "<dialog>We use cookies.</dialog>", False),
        ("dialog { margin-top: 300px; }", "<dialog>We use cookies.</dialog>", False),
        (
            f"{FULL} dialog {{ background: none; }} i {{ position: fixed; inset: 0; background: #fff; }}",
            "<dialog><i></i><b style='position: relative'>We use cookies.</b></dialog>",
            True,
        ),
        (
            "#wall { width: 100vw; height: 100vh; max-width: none; max-height: none; background: #fff; }"
            "#wall, #ask { border: 0; margin: 0; } #ask { margin-top: 300px; }",
            '<dialog id="wall">We use cookies.</dialog><dialog id="ask">Sure?</dialog>',
            True,
        ),
    ],
    ids=["whole screen", "clear", "backdrop", "dim backdrop", "small", "box inside it", "under a second dialog"],
)
def test_text_behind_a_modal_dialog_is_under_an_overlay_only_where_the_dialog_paints_over_it(
    renderer: PageRenderer, tmp_path: Path, css: str, dialog: str, under: bool
) -> None:
    page = scan(renderer, tmp_path, PAGE.format(css=css, body="", dialog=dialog))
    assert page.hidden == ()
    assert ("CASE-TEXT" in under_overlay(page), "First line" in under_overlay(page)) == (under, under)
    assert "cookies" not in under_overlay(page)
    assert [note for note in page.notes if "wasn't judged" in note] == []


def test_a_small_modal_dialog_leaves_the_text_it_covers_at_one_place_readable_at_another(
    renderer: PageRenderer, tmp_path: Path
) -> None:
    css = "dialog { margin: 0; top: 100px; width: 600px; height: 80px; background: #fff; } main { height: 3000px; }"
    page = scan(renderer, tmp_path, PAGE.format(css=css, body="<main></main>", dialog="<dialog>Hello.</dialog>"))
    assert (page.hidden, page.under_overlay) == ((), ())


@pytest.mark.parametrize("css", [CLEAR, "dialog { margin-top: 400px; }"], ids=["one nobody sees", "a small one"])
@pytest.mark.parametrize(
    ("box", "hidden"),
    [
        ("", True),
        (".box { background: none; }", False),
        (".box { z-index: -1; }", False),
        (
            ".box { background: none; } .box::after { content: ''; position: absolute; inset: 0; background: #fff; }",
            True,
        ),
    ],
    ids=["over the text", "see-through", "behind the text", "painted by its ::after"],
)
def test_an_open_modal_dialog_doesnt_hide_what_the_page_itself_covers(
    renderer: PageRenderer, tmp_path: Path, css: str, box: str, hidden: bool
) -> None:
    html = PAGE.format(css=f"{css} {BOX} {box}", body='<div class="box"></div>', dialog="<dialog></dialog>")
    page = scan(renderer, tmp_path, html)
    assert case_reasons(page) == ([(COVERED,)] if hidden else [])
    assert [item.text for item in page.hidden if "CASE-TEXT" not in item.text] == []
    assert page.under_overlay == ()


# Boxes over the text by their styles' own account, each moved, shrunk, turned or rounded off it.
UNSURE = {
    "shrunk": "#case::after { transform: scaleX(0); }",
    "slid away": "#case::after { transform: translateY(100%); }",
    "in a shrunk box": "#case { transform: scale(0.5); transform-origin: 0 0; } "
    "#case::after { right: auto; left: -300px; width: 390px; }",
    "turned": ".box { transform: rotate(45deg); width: 700px; height: 700px; left: 145px; top: -50px; }",
    "rounded": ".box { width: 900px; height: 900px; left: -60px; top: 105px; border-radius: 50%; }",
}


@pytest.mark.parametrize("css", UNSURE.values(), ids=UNSURE.keys())
def test_a_box_that_may_not_be_over_the_text_doesnt_cover_it_behind_a_modal_dialog(
    renderer: PageRenderer, tmp_path: Path, css: str
) -> None:
    own = '#case::after { content: ""; position: absolute; inset: 0; background: #fff; }' if "::after" in css else BOX
    body = "" if "::after" in css else '<div class="box"></div>'
    page = scan(renderer, tmp_path, PAGE.format(css=f"{CLEAR} {own} {css}", body=body, dialog="<dialog></dialog>"))
    assert case_reasons(page) == []


def test_text_far_from_anything_painted_over_it_isnt_held_up_by_a_modal_dialog(
    renderer: PageRenderer, tmp_path: Path
) -> None:
    # Only 24 texts on a page are judged from their pixels, so a page's plain text mustn't use them up.
    lines = "".join(f"<p>Line {number} of the page.</p>" for number in range(60))
    html = PAGE.format(css=f"{CLEAR} {BOX}", body=f'<div class="box"></div>{lines}', dialog="<dialog></dialog>")
    page = scan(renderer, tmp_path, html)
    assert [item.text for item in page.hidden] == ["CASE-TEXT is on the page.", "Line 1 of the page."]
    assert [note for note in page.notes if "wasn't judged" in note] == []


@pytest.mark.parametrize(("colour", "reasons"), [("#111", []), ("#fff", [("coloured like its background",)])])
def test_text_moved_out_of_the_box_its_in_is_judged_over_what_it_lands_on_behind_a_modal_dialog(
    renderer: PageRenderer, tmp_path: Path, colour: str, reasons: list[tuple[str, ...]]
) -> None:
    css = f"{CLEAR} #case {{ top: -200px; color: {colour}; }} .bar {{ position: absolute; top: 310px; background: #111; }}"
    html = PAGE.format(css=f"{css} .bar {{ width: 900px; height: 60px; }}", body="", dialog="<dialog></dialog>")
    html = html.replace(
        '<p id="case">CASE-TEXT is on the page.</p>',
        '<div class="bar"><p id="case">CASE-TEXT is on the page.</p></div>',
    )
    assert case_reasons(scan(renderer, tmp_path, html)) == reasons


def test_light_text_on_a_dark_box_beside_it_shows_behind_a_modal_dialog(renderer: PageRenderer, tmp_path: Path) -> None:
    css = f"#case {{ color: #fff; }} {BOX} .box {{ background: #123; z-index: -1; }} dialog {{ margin-top: 400px; }}"
    page = scan(renderer, tmp_path, PAGE.format(css=css, body='<div class="box"></div>', dialog="<dialog>Hi</dialog>"))
    assert page.hidden == ()


@pytest.mark.parametrize(
    ("attribute", "css"),
    [("inert", ""), ("", "#case { interactivity: inert; }"), ("", "#case { interactivity: inert !important; }")],
    ids=["attribute", "style", "important style"],
)
@pytest.mark.parametrize("covered", [True, False], ids=["covered", "clear"])
def test_inert_text_is_covered_only_by_what_paints_over_it(
    renderer: PageRenderer, tmp_path: Path, attribute: str, css: str, covered: bool
) -> None:
    box = '<div class="box"></div>' if covered else ""
    html = PAGE.format(css=f"{BOX} {css}", body=box, dialog="").replace('id="case"', f'id="case" {attribute}')
    page = scan(renderer, tmp_path, html)
    assert case_reasons(page) == ([(COVERED,)] if covered else [])


@pytest.mark.parametrize("covered", [True, False], ids=["covered", "clear"])
def test_text_with_a_line_cut_off_is_covered_only_by_what_paints_over_it(
    renderer: PageRenderer, tmp_path: Path, covered: bool
) -> None:
    # Hit testing finds nothing where the second line would be, which says nothing of what's over the first.
    css = f"#case {{ width: 90px; height: 22px; line-height: 20px; overflow: hidden; }} {BOX}"
    page = scan(renderer, tmp_path, PAGE.format(css=css, body='<div class="box"></div>' if covered else "", dialog=""))
    assert len(case_reasons(page)) == covered


@pytest.mark.parametrize("cover", ["inert", 'style="interactivity: inert"'], ids=["attribute", "style"])
def test_an_inert_box_covers_text_and_is_painted_under_it_like_any_other(
    renderer: PageRenderer, tmp_path: Path, cover: str
) -> None:
    css = f"{BOX} .under {{ z-index: -1; background: #123; }} .under + p {{ color: #fff; }}"
    over = PAGE.format(css=BOX, body=f'<div class="box" {cover}></div>', dialog="")
    under = PAGE.format(css=f"{css} #case {{ color: #fff; }}", body=f'<div class="box under" {cover}></div>', dialog="")
    assert case_reasons(scan(renderer, tmp_path, over)) == [(COVERED,)]
    assert scan(renderer, tmp_path, under).hidden == ()


def test_a_modal_dialog_in_a_shadow_root_is_an_overlay_too(renderer: PageRenderer, tmp_path: Path) -> None:
    dialog = f"""<div id="host"></div><script>
      const root = document.getElementById("host").attachShadow({{ mode: "open" }});
      root.innerHTML = "<style>{FULL} dialog {{ background: #fff; }}</style><dialog>We use cookies.</dialog>";
      root.querySelector("dialog").showModal();
    </script>"""
    page = scan(renderer, tmp_path, PAGE.format(css="", body="", dialog=dialog))
    assert page.hidden == () and "CASE-TEXT" in under_overlay(page) and "cookies" not in under_overlay(page)


def test_text_in_a_modal_dialog_is_judged_as_any_other_is(renderer: PageRenderer, tmp_path: Path) -> None:
    dialog = """<dialog><p>Shown in the dialog.</p><p style="position: relative">DIALOG-TEXT is covered.
      <i style="position: absolute; inset: 0; background: #fff"></i></p></dialog>"""
    page = scan(renderer, tmp_path, PAGE.format(css="", body="", dialog=dialog))
    assert [(item.text, item.reasons) for item in page.hidden] == [("DIALOG-TEXT is covered.", (COVERED,))]


def test_a_fixed_overlay_under_a_modal_dialog_nobody_sees_is_still_an_overlay(
    renderer: PageRenderer, tmp_path: Path
) -> None:
    css = f"{CLEAR} .wall {{ position: fixed; inset: 0; background: #fff; }}"
    body = '<div class="wall">We use cookies.</div>'
    page = scan(renderer, tmp_path, PAGE.format(css=css, body=body, dialog="<dialog></dialog>"))
    assert page.hidden == () and "CASE-TEXT" in under_overlay(page) and "cookies" not in under_overlay(page)


@pytest.mark.parametrize("fade", ["", "dialog, dialog::backdrop { transition: all 5s; }"], ids=["plain", "that fades"])
def test_the_pixel_check_looks_past_a_modal_dialog_and_puts_it_back(
    renderer: PageRenderer, tmp_path: Path, fade: str
) -> None:
    # The see-through box makes loupe look at the text's pixels, with the dialog's grey over them.
    css = f"dialog::backdrop {{ background: rgb(0 0 0 / 0.93); }} {BOX} .box {{ z-index: -1; }} {fade}"
    page = scan(renderer, tmp_path, PAGE.format(css=css, body='<div class="box"></div>', dialog="<dialog>Hi</dialog>"))
    assert (page.hidden, page.under_overlay) == ((), ())
    assert "data-loupe" not in page.html and 'style="' not in page.html


@pytest.mark.parametrize("where", ["the page", "the frame"])
@pytest.mark.parametrize("covered", [True, False], ids=["covered", "clear"])
def test_text_in_a_frame_is_judged_behind_a_modal_dialog_in_the_page_or_the_frame(
    renderer: PageRenderer, tmp_path: Path, covered: bool, where: str
) -> None:
    dialog = "<dialog>Hi</dialog>"
    body = '<div class="box"></div>' if covered else ""
    inner = PAGE.format(css=BOX, body=body, dialog=dialog if where == "the frame" else "")
    (tmp_path / "inner.html").write_text(inner, encoding="utf-8")
    frame = '<iframe src="inner.html" width="900" height="300"></iframe>'
    outer = f"{dialog}<script>document.querySelector('dialog').showModal();</script>" if where == "the page" else ""
    page = scan(renderer, tmp_path, f"<!doctype html>{frame}{outer}")
    assert case_reasons(page) == ([(COVERED,)] if covered else [])
    assert [note for note in page.notes if "wasn't judged" in note] == []


def test_a_form_with_a_field_named_matches_is_judged_as_any_other(renderer: PageRenderer, tmp_path: Path) -> None:
    # A form's fields stand in for its own methods of the same name, form.matches() among them.
    form = "<form {}><label>Matches played <input name='matches'></label><p id='case'>CASE-TEXT is here.</p></form>"
    page = scan(renderer, tmp_path, f"<!doctype html><title>Club</title><p>Tell us.</p>{form.format('')}")
    assert page.hidden == ()
    page = scan(
        renderer, tmp_path, f"<!doctype html><title>Club</title><p>Tell us.</p>{form.format('style=opacity:0')}"
    )
    assert case_reasons(page) == [("opacity:0",)]
    shown = "<script>document.querySelector('form').showPopover();</script>"
    popover = form.format("popover style='width: 100vw; height: 100vh; border: 0'")
    page = scan(renderer, tmp_path, f"<!doctype html><title>Club</title><p>Tell us.</p>{popover}{shown}")
    assert case_reasons(page) == []
    assert "Tell us." in under_overlay(page)
