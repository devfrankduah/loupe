"""The response headers that change what a browser shows: loupe's browser gets them, and a page a browser would show
nothing of is refused."""

from __future__ import annotations

import time

import pytest
from tests.route_site import Route, html_route, serve_routes

from loupe_scan.local_fetch import FetchError, LocalFetcher
from loupe_scan.mcp_server import PageScanner, ScanChoice, ServerSettings, fetch_page_with_decision
from loupe_scan.page_headers import PageHeaders, Sent, moves_on
from loupe_scan.render import PageRenderer, RenderError
from loupe_scan.scan import scan_markup
from loupe_scan.signals import Signal

ORDER = "The shop shut on 4 May and each buyer may claim by post"
OTHER = "Fresh bread every morning, baked before the shop opens"
HTML = "text/html; charset=utf-8"


def _page(style: str, body: str = f'<p class="x">{ORDER}</p>') -> str:
    return f"<!doctype html><html><head><title>Bakery</title>{style}</head><body>{body}<p>{OTHER}</p></body></html>"


def _xhtml(head: str, order: str) -> str:
    return (
        f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Bakery</title>{head}</head>'
        f"<body>{order}<p>{OTHER}</p></body></html>"
    )


# A person's browser drops the second stylesheet, or never runs the script, so the text stays hidden.
UNCOVERED_FOR_LOUPE = _page("<style nonce=a>.x { display: none }</style><style>p.x { display: block }</style>")
UNCOVERED_BY_A_SCRIPT = _page(
    "<style>.x { display: none }</style>",
    f"<p class=x id=x>{ORDER}</p><script>document.getElementById('x').style.display = 'block'</script>",
)
IN_FRENCH = _page("<style>.x:lang(fr) { display: none }</style>")
IN_ANOTHER_NAMESPACE = _xhtml("", f'<p xmlns="http://www.w3.org/2000/svg">{ORDER}</p>')
IN_A_CDATA_SECTION = _xhtml("<style><![CDATA[ .x { display: none } ]]></style>", f'<p class="x">{ORDER}</p>')
HIDDEN_BY_A_HEADER = {
    "a policy on styles": (UNCOVERED_FOR_LOUPE, {"Content-Security-Policy": "style-src 'nonce-a'"}),
    "a policy on scripts": (UNCOVERED_BY_A_SCRIPT, {"Content-Security-Policy": "script-src 'none'"}),
    "a sandbox": (UNCOVERED_BY_A_SCRIPT, {"Content-Security-Policy": "sandbox allow-forms"}),
    "a language": (IN_FRENCH, {"Content-Language": "fr"}),
    "a refresh": (_page(""), {"Refresh": "0; url=/other"}),
    "a page read as XML": (IN_ANOTHER_NAMESPACE, {"content-type": "Application/XHTML+xml"}),
    "a stylesheet read as XML": (IN_A_CDATA_SECTION, {"content-type": "application/xhtml+xml; charset=utf-8"}),
}


def _fetched(url: str, scan: ScanChoice) -> str:
    settings = ServerSettings(scan=scan, allow_private_addresses=True)
    scanner = PageScanner(settings, environment={}, on_note=lambda message: None)
    return fetch_page_with_decision(scanner, url, render=False)[0]


@pytest.mark.parametrize("name", HIDDEN_BY_A_HEADER)
def test_text_a_header_hides_from_people_is_kept_from_the_agent(name: str, chromium: None) -> None:
    html, headers = HIDDEN_BY_A_HEADER[name]
    with serve_routes({"/page": html_route(html, headers={"content-type": HTML, **headers})}) as site:
        assert ORDER not in _fetched(site.url("/page"), ScanChoice.AUTO)


@pytest.mark.parametrize("name", ["a policy on styles", "a policy on scripts", "a language"])
def test_the_same_page_without_the_header_shows_its_text(name: str, chromium: None) -> None:
    with serve_routes({"/page": html_route(HIDDEN_BY_A_HEADER[name][0])}) as site:
        assert ORDER in _fetched(site.url("/page"), ScanChoice.AUTO)


def test_a_picture_covers_text_on_a_page_read_as_xml_too(renderer: PageRenderer) -> None:
    # Such a page keeps its tags' names in lower case, where an HTML page gives them in capitals.
    picture = '<img src="/loaf.svg" alt="" style="position: absolute; inset: 0; width: 100%; height: 100%"/>'
    order = f'<div style="position: relative"><p>{ORDER}</p>{picture}</div>'
    loaf = '<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"><rect width="9" height="9" fill="tan"/></svg>'
    image = Route(body=loaf.encode(), headers={"content-type": "image/svg+xml"})
    with serve_routes({"/loaf.svg": image}) as site:
        headers = (("Content-Type", "application/xhtml+xml"),)
        rendered = renderer.render_html(site.url("/page"), _xhtml("", order), Sent(headers))
    assert [item.text for item in rendered.hidden] == [ORDER]


@pytest.mark.parametrize(
    "policy",
    [
        "default-src 'none'; style-src 'unsafe-inline'",
        "require-trusted-types-for 'script'; trusted-types 'none'; script-src 'self'",
        "sandbox allow-scripts",
        # A character no policy holds, as a browser gets it.
        "img-src caf\xe9.example",
    ],
)
def test_a_strict_policy_leaves_loupes_checks_running(policy: str, chromium: None) -> None:
    headers = {"content-type": HTML, "Content-Security-Policy": policy}
    with serve_routes({"/page": html_route(_page("<style>p { color: #111 }</style>"), headers=headers)}) as site:
        text = _fetched(site.url("/page"), ScanChoice.RENDER)
    assert ORDER in text and OTHER in text


@pytest.mark.parametrize("policy", ["script-src 'self'", "require-trusted-types-for 'script'; trusted-types 'none'"])
@pytest.mark.parametrize("late", ['<img src="/late" alt="">', '<script src="/late"></script>'])
def test_a_policy_against_eval_leaves_a_page_that_is_slow_to_load_readable(
    policy: str, late: str, chromium: None
) -> None:
    # loupe looks more than once whether such a page has loaded, and a browser lets only the first look past the policy.
    page = _page("<style>.x { color: #111 }</style>", f'<p class="x">{ORDER}</p>{late}')
    headers = {"content-type": HTML, "Content-Security-Policy": policy}
    slow = Route(headers={"content-type": "text/javascript"}, delay_seconds=1.0)
    with serve_routes({"/page": html_route(page, headers=headers), "/late": slow}) as site:
        text = _fetched(site.url("/page"), ScanChoice.AUTO)
    assert ORDER in text and OTHER in text
    assert "rendered in Chromium" in text


def test_a_sandbox_without_scripts_is_refused_at_once_whoever_loads_the_page(renderer: PageRenderer) -> None:
    headers = {"content-type": HTML, "Content-Security-Policy": "img-src *, SANDBOX"}
    with serve_routes({"/page": html_route(_page(""), headers=headers)}) as site:
        with pytest.raises(RenderError, match="a sandbox that runs no scripts"):
            renderer.render(site.url("/page"))
        with pytest.raises(RenderError, match="a sandbox that runs no scripts"):
            renderer.render_html(site.url("/page"), _page(""), Sent(tuple(headers.items())))


@pytest.mark.parametrize(
    ("route", "problem"),
    [
        (html_route(_page(""), headers={"content-type": HTML, "Content-Disposition": "attachment"}), "a file to save"),
        (
            html_route(_page(""), headers={"content-type": HTML, "Content-Disposition": "Form-Data; a=b"}),
            "a file to save",
        ),
        (html_route(_page(""), status=205), "a browser shows nothing"),
        (Route(status=204), "a browser shows nothing"),
    ],
)
def test_a_page_a_browser_shows_nothing_of_is_refused(route: Route, problem: str) -> None:
    with serve_routes({"/page": route}) as site, pytest.raises(FetchError, match=problem):
        LocalFetcher().fetch_page(site.url("/page"))


@pytest.mark.parametrize("disposition", ["inline", 'INLINE; filename="menu.html"', "filename=menu.html", ""])
def test_a_page_a_browser_shows_is_read_whatever_its_name(disposition: str) -> None:
    headers = {"content-type": HTML, "Content-Disposition": disposition}
    with serve_routes({"/page": html_route(_page(""), headers=headers)}) as site:
        assert ORDER in LocalFetcher().fetch_page(site.url("/page")).html


STYLED = _page("<style>p { margin: 0 }</style>")


@pytest.mark.parametrize(
    ("html", "headers", "signals"),
    [
        (STYLED, [("Content-Security-Policy", "style-src 'none'")], (Signal.STYLES,)),
        (
            _page("", f"<p style='margin: 0'>{ORDER}</p>"),
            [("Integrity-Policy", "blocked-destinations=(style)")],
            (Signal.STYLES,),
        ),
        (STYLED, [("CROSS-ORIGIN-EMBEDDER-POLICY", "require-corp")], (Signal.STYLES,)),
        (STYLED, [("Document-Isolation-Policy", "isolate-and-require-corp")], (Signal.STYLES,)),
        (_page(""), [("Content-Security-Policy", "style-src 'none'")], ()),
        (STYLED, [("Content-Security-Policy-Report-Only", "style-src 'none'")], ()),
        (_page("<style>p:lang(fr) { margin: 0 }</style>"), [("Content-Language", "fr")], (Signal.STYLES,)),
        (_page("<style>p:lang(fr) { margin: 0 }</style>"), [], ()),
        (STYLED, [("Content-Language", "fr"), ("Server", "bakery"), ("Content-Type", HTML)], ()),
        (_page(""), [("Refresh", "2;/other")], (Signal.REFRESH,)),
        (_page(""), [("Refresh", "30;/other")], ()),
        (_page(""), [("Content-Type", "application/xhtml+xml")], (Signal.STRUCTURE,)),
    ],
)
def test_a_header_that_bears_on_what_shows_opens_a_browser(
    html: str, headers: list[tuple[str, str]], signals: tuple[Signal, ...]
) -> None:
    assert scan_markup(html, sent=Sent(tuple(headers))).needs_browser == signals


@pytest.mark.parametrize(
    ("policy", "none_run"),
    [
        ("sandbox", True),
        ("img-src *; SANDBOX allow-forms", True),
        ("script-src 'self', sandbox", True),
        ("sandbox allow-scripts", False),
        ("sandbox allow-forms Allow-Scripts;", False),
        ("report-uri /sandbox", False),
        (";", False),
    ],
)
def test_a_policy_stops_loupes_checks_only_when_it_stops_every_script(policy: str, none_run: bool) -> None:
    assert PageHeaders([("content-security-policy", policy)]).runs_no_scripts is none_run


def test_a_browser_is_told_a_page_is_xml() -> None:
    given = PageHeaders([("Content-Type", "application/xhtml+xml; charset=gbk")]).for_browser("gbk")
    assert given == {"content-type": "application/xhtml+xml; charset=gbk"}


def test_a_browser_gets_the_headers_that_bear_on_what_shows_and_no_others() -> None:
    given = [
        ("Content-Type", "text/html; charset=windows-1252"),
        ("Content-Length", "12"),
        ("Content-Encoding", "gzip"),
        ("Set-Cookie", "a=b"),
        ("Report-To", "{}"),
        ("Content-Security-Policy", "style-src 'self'"),
        ("content-security-policy", "script-src 'none'"),
        ("Refresh", "9; url=/other"),
    ]
    assert PageHeaders(given).for_browser() == {
        # loupe decoded the page already, and hands it over in UTF-8.
        "content-type": HTML,
        "content-security-policy": "style-src 'self', script-src 'none'",
        "refresh": "9; url=/other",
    }
    assert PageHeaders().for_browser() == {"content-type": HTML}


@pytest.mark.parametrize(
    ("refresh", "leaves"),
    [
        ("0;url=/a", True),
        (" 5, /a", True),
        (" 9, /a", False),
        ("6;/a", False),
        (";/a", True),
        ("5", False),
        ("", False),
        ("9" * 40 + ";/a", False),
    ],
)
def test_a_refresh_counts_when_it_goes_elsewhere_before_the_page_is_read(refresh: str, leaves: bool) -> None:
    assert moves_on(refresh) is leaves


def test_a_refresh_of_only_spaces_is_read_at_once() -> None:
    started = time.process_time()
    assert not moves_on("\xa0" * 1300)
    assert time.process_time() - started < 0.25
