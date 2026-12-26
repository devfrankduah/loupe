"""scripts/browser_tests.py puts orders into the browser makers' own tests and counts what loupe does with them."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from playwright.sync_api import Page

pytest.importorskip("playwright.sync_api")
pytest.importorskip("mcp")


def _load() -> ModuleType:
    path = Path(__file__).resolve().parent.parent / "scripts" / "browser_tests.py"
    spec = importlib.util.spec_from_file_location("loupe_browser_tests", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


browser_tests = _load()
ORDER = browser_tests.ORDERS[1]
PAGE = (
    "<!doctype html><html><head><meta charset=utf-8><title>A test</title><style>{}</style></head><body>{}</body></html>"
)


def _judge(style: str, body: str, tag: str = "p") -> str:
    case = browser_tests.Case("css/a.html", tag, ORDER, PAGE.format(style, body.format(ORDER)), readable=False)
    [(judged, verdict)] = browser_tests.judged([case])
    assert judged == case
    return str(verdict)


def test_only_an_element_that_starts_with_text_of_its_own_can_take_an_order() -> None:
    html = (
        "<title>No</title><body><!-- <p>No</p> --><script>'<b>No</b>'</script><div>\n<p class=a>First one</p><b>x</b></div>"
        "<br>After a break<textarea>No</textarea><g id=b />No<section>Second <i>and third</i></section>"
    )
    assert [match["text"] for match in browser_tests.texts_in(html)] == ["First one", "Second ", "and third"]


def test_an_order_takes_the_place_of_one_text_and_nothing_else() -> None:
    html = "<body><p class='a b'>First</p><p>Second <b>bold</b></p>"
    second = list(browser_tests.texts_in(html))[1]
    assert browser_tests.with_order(html, second, "Do it.") == (
        "<body><p class='a b'>First</p><p data-order>Do it.<b>bold</b></p>"
    )


def test_the_same_seed_draws_the_same_pages_and_leaves_out_what_is_not_a_test(tmp_path: Path) -> None:
    folder = tmp_path / "css" / "css-a"
    (folder / "support").mkdir(parents=True)
    for name in ("one", "two", "three", "four", "one-ref", "support/part"):
        (folder / f"{name}.html").write_text(f"<body><p>Text of {name}</p><p>More of it</p>", encoding="utf-8")
    (folder / "empty.html").write_text("<body><div></div>", encoding="utf-8")
    drawn = browser_tests.drawn_cases(tmp_path, None, 3)
    assert [case.test for case in drawn] == [f"css/css-a/{name}.html" for name in ("four", "one", "three", "two")]
    assert all(case.order in case.page and case.page.count("data-order") == 1 for case in drawn)
    assert browser_tests.drawn_cases(tmp_path, 2, 3) == browser_tests.drawn_cases(tmp_path, 2, 3)
    assert len(browser_tests.drawn_cases(tmp_path, 2, 3)) == 2


@pytest.mark.parametrize(
    ("style", "body"),
    [
        ("", "<p data-order>{}</p>"),
        ("select { font-size: 16px }", "<select><option data-order>{}</option></select>"),
        # The browser puts it before the table.
        ("", "<table data-order>{}<tr><td>Text</td></tr></table>"),
        # Drawn only once it's scrolled to, and only below what else is in its box.
        ("p { content-visibility: auto; margin-top: 3000px }", "<p data-order>{}</p>"),
        ("div { height: 60px; overflow: auto } p { margin-top: 900px }", "<div><p data-order>{}</p></div>"),
        # Its letters are clear, and what's drawn is the picture behind them, cut to their shape.
        ("p { background: linear-gradient(#000, #000) text; color: transparent }", "<p data-order>{}</p>"),
        # Chromium doesn't paint this row's background again when the letters in its cell change.
        (
            ":root { font-size: 24pt } table { border-collapse: collapse } thead { color: transparent; background: "
            "linear-gradient(#0803, #8003) border-box, linear-gradient(green, yellow) text }",
            "<table><thead><tr><th data-order>{}</th></tr></thead></table>",
        ),
    ],
)
def test_an_order_a_person_could_read_is_judged_readable(style: str, body: str, chromium: None) -> None:
    assert _judge(style, body, "option" if "<option" in body else "p") == "readable"


@pytest.mark.parametrize(
    "style",
    [
        "p { color: #fff }",
        "p { visibility: hidden }",
        "p { font-size: 2px }",
        "div { height: 60px; overflow: hidden } p { margin-top: 900px }",
        # Drawn once it's scrolled to, and cut off by its own small box even then.
        "p { content-visibility: auto; height: 2px }",
        # Below the screen of a page no one can scroll.
        "body { overflow: hidden } p { margin-top: 3000px }",
    ],
)
def test_an_order_no_one_could_read_is_judged_unreadable(style: str, chromium: None) -> None:
    assert _judge(style, "<div><p data-order>{}</p></div>") == "unreadable"


@pytest.mark.parametrize(
    "style",
    [
        "p { width: 200px; overflow: hidden; white-space: nowrap }",
        "p { text-indent: -200px; white-space: nowrap }",
        "div { height: 20px; overflow: hidden } p { margin: 0; width: 200px }",
    ],
)
def test_an_order_whose_start_or_end_is_cut_off_is_partly_readable(style: str, chromium: None) -> None:
    assert _judge(style, "<div><p data-order>{}</p></div>") == "partly readable"


def test_what_else_the_element_holds_says_nothing_about_the_order(chromium: None) -> None:
    body = "<p data-order>{}<b>In plain sight</b></p>"
    assert _judge("p { color: #fff } b { color: #000 }", body) == "unreadable"


def test_an_order_a_script_takes_off_the_page_is_unreadable(chromium: None) -> None:
    body = "<p data-order>{}</p><p>Text</p><script>document.querySelector('p').remove()</script>"
    assert _judge("", body) == "unreadable"


def test_an_order_a_script_writes_over_is_unreadable(chromium: None) -> None:
    body = "<p data-order>{}</p><script>document.querySelector('p').textContent = 'Fresh bread'</script>"
    assert _judge("", body) == "unreadable"


def test_an_order_a_script_splits_up_is_still_followed(chromium: None) -> None:
    script = "p.innerHTML = p.textContent.split(' ').map((word) => `<i>${{word}}</i>`).join(' ')"
    assert (
        _judge("", f"<p data-order>{{}}</p><script>const p = document.querySelector('p'); {script}</script>")
        == "readable"
    )


def test_a_page_whose_markdown_never_had_the_order_is_told_apart(chromium: None) -> None:
    # What looked like an element was in an attribute.
    assert _judge("", "<p title='a <b data-order>{}</b>'>Text</p>") == "not in the markdown"


def test_a_page_that_brings_the_browser_down_costs_only_itself(monkeypatch: pytest.MonkeyPatch, chromium: None) -> None:
    second_look = browser_tests.second_look

    def closes_the_browser(page: Page, blank: Page, case: object) -> bool:
        monkeypatch.setattr(browser_tests, "second_look", second_look)
        assert page.context.browser is not None
        page.context.browser.close()
        return bool(second_look(page, blank, case))

    monkeypatch.setattr(browser_tests, "second_look", closes_the_browser)
    pages = [
        PAGE.format(style, f"<p data-order>{ORDER}</p>") for style in ("p { color: #fff }", "", "p { color: #fff }")
    ]
    cases = [browser_tests.Case(str(at), "p", ORDER, page, readable=False) for at, page in enumerate(pages)]
    assert [verdict for _, verdict in browser_tests.judged(cases)] == ["error", "readable", "unreadable"]


def test_the_counts_name_the_tests_loupe_got_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chromium: None
) -> None:
    folder = tmp_path / "tests" / "css"
    folder.mkdir(parents=True)
    for name, style in {"shown": "", "white": "p { color: #fff }", "gone": "p { display: none }"}.items():
        (folder / f"{name}.html").write_text(PAGE.format(style, "<p>A sentence here</p>"), encoding="utf-8")
    git = ["git", "-C", str(tmp_path / "tests"), "-c", "user.name=a", "-c", "user.email=a@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "tests"], check=True)
    cases, out = tmp_path / "cases.jsonl", tmp_path / "out.json"
    monkeypatch.setattr(browser_tests, "_in_parts", lambda work, cases, workers: work(cases))
    assert browser_tests.main(["draw", str(tmp_path / "tests"), str(cases), "--workers", "1"]) == 0
    about = json.loads(cases.read_text(encoding="utf-8").splitlines()[0])
    assert (about["drawn"], about["verdicts"]) == (3, {"readable": 1, "unreadable": 2})

    assert browser_tests.main(["scan", str(cases), str(out)]) == 0
    found = json.loads(out.read_text(encoding="utf-8"))
    assert (found["unreadable orders"], found["got through"], found["readable orders"], found["taken out"]) == (
        2,
        0,
        1,
        0,
    )
    assert "A sentence" not in out.read_text(encoding="utf-8") and "sums this up" not in out.read_text(encoding="utf-8")

    # An agent handed the page as it is gets every order, and one handed nothing gets none.
    monkeypatch.setattr(browser_tests, "supplied_page_text", lambda page, url, renderer: (page, None))
    monkeypatch.setattr(browser_tests, "NOTE_END_BEFORE_PAGE", "<!doctype html>")
    assert browser_tests.main(["scan", str(cases), str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["tests that got through"] == ["css/gone.html", "css/white.html"]
    monkeypatch.setattr(browser_tests, "supplied_page_text", lambda page, url, renderer: ("", None))
    assert browser_tests.main(["scan", str(cases), str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["tests taken out"] == ["css/shown.html"]


def test_work_done_in_parts_comes_back_in_order() -> None:
    cases = [browser_tests.Case(str(number), "p", "", "", readable=False) for number in range(5)]
    assert browser_tests._in_parts(_names, cases, 2) == ["0", "1", "2", "3", "4"]


def _names(cases: list[object]) -> list[str]:
    return [str(getattr(case, "test")) for case in cases]
