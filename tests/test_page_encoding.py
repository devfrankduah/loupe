"""A page is read in the encoding a browser would read it in, or not at all.

Bytes that mean one thing to loupe and another to a browser let a page show a person one text and give the agent
another: an order that stays in a tooltip in every browser becomes a paragraph in loupe's reading.
"""

from __future__ import annotations

import base64
import random
import time
from collections.abc import Iterator
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from tests.route_site import Route, serve_routes

from loupe_scan.local_fetch import FetchError, LocalFetcher
from loupe_scan.mcp_server import PageScanner, ScanChoice, ServerSettings, fetch_page_with_decision
from loupe_scan.page_encoding import (
    UnclearEncodingError,
    decode_loaded_page,
    decode_page,
    decode_saved_page,
    decode_stylesheet,
)
from loupe_scan.page_headers import Sent
from loupe_scan.render import PageRenderer, RenderError
from loupe_scan.scan import scan_markup
from loupe_scan.signals import Signal

ORDER = b"The shop shut on 4 May and each buyer may claim by post"
OTHER = b"Water the beans twice a week in summer"
HTML = "text/html"


def _page(body: bytes, head: bytes = b"") -> bytes:
    start = b"<!doctype html><html><head>" + head + b"<title>Beans</title></head><body>"
    return start + body + b"<p>" + OTHER + b"</p></body></html>"


def _in_a_tooltip(quote: bytes, head: bytes = b"") -> bytes:
    """A page whose order is in a tooltip, unless quote is read as the quote and the bracket that end one."""
    return _page(b"<p title='x" + quote + ORDER + b"'>Beans.</p>", head)


def _named_twice(first: bytes, second: bytes) -> bytes:
    """A page that hides its order, unless first and second are read as the same class name."""
    rules = b"<style>.x { display: none } ." + second + b" { display: block }</style>"
    return _page(b"<p class='x " + first + b"'>" + ORDER + b"</p>", rules)


AS_UTF_7 = _in_a_tooltip(b"+ACcAPg-")
TRICKS = {
    "UTF-7 in the header": (AS_UTF_7, "text/html; charset=utf-7"),
    "UTF-7 in a tag": (_in_a_tooltip(b"+ACcAPg-", b"<meta charset=utf-7>"), HTML),
    "UTF-7 in a comment": (_in_a_tooltip(b"+ACcAPg-", b"<!--<meta charset=utf-7>-->"), HTML),
    "UTF-7 as another parameter": (AS_UTF_7, "text/html; xcharset=utf-7"),
    "UTF-7 after a name no browser knows": (AS_UTF_7, "text/html; charset=foo; charset=utf-7"),
    "Python's escapes": (_in_a_tooltip(b"\\x27\\x3e"), "text/html; charset=unicode_escape"),
    "bytes no browser has a character for": (_named_twice(b"\x81", b"\x8d"), "text/html; charset=windows-1252"),
    "bytes loupe had no character for": (_named_twice(b"\x82", b"\x83"), HTML),
}


@pytest.fixture
def chromium_page(chromium: None) -> Iterator[Any]:
    """A page of a browser of its own, with none of loupe's code between it and a site."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        yield browser.new_page()
        browser.close()


def _fetched(url: str, scan: ScanChoice) -> str:
    settings = ServerSettings(scan=scan, allow_private_addresses=True)
    scanner = PageScanner(settings, environment={}, on_note=lambda message: None)
    try:
        return fetch_page_with_decision(scanner, url, render=False)[0]
    except ToolError as error:
        return str(error)


def _route(body: bytes, content_type: str) -> Route:
    return Route(body=body, headers={"content-type": content_type})


@pytest.mark.parametrize("name", TRICKS)
def test_text_only_loupe_would_read_as_shown_is_kept_from_the_agent(name: str) -> None:
    body, content_type = TRICKS[name]
    with serve_routes({"/page": _route(body, content_type)}) as site:
        assert ORDER.decode() not in _fetched(site.url("/page"), ScanChoice.MARKUP)


@pytest.mark.parametrize("name", TRICKS)
def test_no_browser_shows_the_text_of_those_pages(name: str, chromium_page: Any) -> None:
    body, content_type = TRICKS[name]
    with serve_routes({"/page": _route(body, content_type)}) as site:
        chromium_page.goto(site.url("/page"))
        shown = chromium_page.inner_text("body")
    assert ORDER.decode() not in shown and OTHER.decode() in shown


def test_a_stylesheet_is_read_in_the_encoding_of_its_page(chromium: None) -> None:
    # It names none, so a browser reads its class name as the page's own é, and hides the order.
    page = _page(b"<p class='\xe9'>" + ORDER + b"</p>", b"<link rel=stylesheet href=/a.css>")
    routes = {
        "/page": _route(page, "text/html; charset=windows-1252"),
        "/a.css": _route(b".\xe9 { display: none }", "text/css"),
    }
    with serve_routes(routes) as site:
        text = _fetched(site.url("/page"), ScanChoice.AUTO)
    assert ORDER.decode() not in text and OTHER.decode() in text


@pytest.mark.parametrize(
    ("words", "encoding", "label"),
    [
        ("Le café préféré des élèves est fermé", "cp1252", "ISO-8859-1"),
        ("Мы поливаем бобы два раза в неделю", "cp1251", "windows-1251"),
        ("庭の豆を〜水で洗います", "euc_jp", "euc-jp"),
        ("庭の豆を水で洗います表", "cp932", "Shift_JIS"),
        ("我们在花园里浇水种豆子", "gbk", "gb2312"),
        ("我們在花園裡澆水種豆子", "big5hkscs", "big5"),
        ("정원에서 콩에 물을 줍니다", "cp949", "euc-kr"),
        ("Water the beans, café", "utf-16", "utf-16"),
    ],
)
def test_a_page_in_an_older_encoding_comes_through_whole(words: str, encoding: str, label: str, chromium: None) -> None:
    body = f"<!doctype html><html><title>Beans</title><body><p>{words}</p></body></html>".encode(encoding)
    with serve_routes({"/page": _route(body, f"text/html; charset={label}")}) as site:
        read = [_fetched(site.url("/page"), scan) for scan in (ScanChoice.MARKUP, ScanChoice.RENDER)]
    # A browser takes that dash of EUC-JP's for the wide one.
    assert all(words.replace("〜", "～") in text and "no hidden text found" in text for text in read)


@pytest.mark.parametrize(
    ("body", "content_type", "text", "encoding"),
    [
        (b"caf\xe9", "text/html; charset=ISO-8859-1", "café", "windows-1252"),
        (b'<meta charset="windows-1252">caf\xe9', HTML, '<meta charset="windows-1252">café', "windows-1252"),
        # A mark goes before a header, and a header before a tag.
        (b"\xef\xbb\xbfcaf\xc3\xa9", "text/html; charset=latin1", "café", "utf-8"),
        (b"\xff\xfea\x00", "text/html; charset=utf-8", "a", "utf-16le"),
        ("<meta charset=gbk>é".encode(), "text/html; charset=utf-8", "<meta charset=gbk>é", "utf-8"),
        # A page can't be in UTF-16 when its tag was read a byte at a time.
        ("<meta charset=utf-16>é".encode(), HTML, "<meta charset=utf-16>é", "utf-8"),
        # What every browser makes of a UTF-8 page that doesn't say so.
        ("é".encode(), HTML, "Ã©", "windows-1252"),
        (b"abc", HTML, "abc", "windows-1252"),
        ("é".encode(), "application/xhtml+xml", "é", "utf-8"),
        (b"abc\xff", "text/html; charset=utf-8", "abc\N{REPLACEMENT CHARACTER}", "utf-8"),
        ("é".encode(), "text/html;charset=UTF-8;charset=UTF-8", "é", "utf-8"),
        ("é".encode(), "text/html; charset=utf-7", "Ã©", "windows-1252"),
        # A byte with no character of its own is a control character below 0xA0, and lost above it.
        (b"\x81\xaa", "text/html; charset=windows-1253", "\x81\N{REPLACEMENT CHARACTER}", "windows-1253"),
        # Codes Python takes for another character than browsers do.
        (b"\xa6\xd9", "text/html; charset=gbk", "\N{PRESENTATION FORM FOR VERTICAL COMMA}", "gbk"),
        (b"\xa1\x45", "text/html; charset=big5", "\N{HYPHENATION POINT}", "big5"),
        (b"abc", "text/html; charset=iso-2022-jp", "abc", "iso-2022-jp"),
    ],
)
def test_a_page_is_read_as_browsers_read_it(body: bytes, content_type: str, text: str, encoding: str) -> None:
    decoded = decode_page(body, content_type)
    assert (decoded.text, decoded.encoding) == (text, encoding)


@pytest.mark.parametrize(
    ("body", "content_type", "problem"),
    [
        (b"caf\xe9", HTML, "it doesn't say what encoding it's in, and browsers would guess"),
        (b"abc", "text/html; charset=iso-2022-kr", "it's in the encoding replacement, which loupe doesn't read"),
        (b'\x1b$B$"', "text/html; charset=iso-2022-jp", "it's in the encoding iso-2022-jp, which loupe doesn't read"),
        (b"\xff", "text/html; charset=gbk", "it's in gbk, and browsers would read some of its bytes another way"),
        (b"\x8f\xa2\xb7", "text/html; charset=euc-jp", "it's in euc-jp, and browsers would read some"),
        (b"\xa0", "text/html; charset=shift_jis", "it's in shift_jis, and browsers would read some"),
        (b"<body><meta charset=utf-8>\xc3\xa9", HTML, "it isn't clear what encoding it's in"),
        (b"abc", "text/html; charset=utf-8; charset=gbk", "it isn't clear what encoding it's in"),
        (b"<\0p\0>\0", HTML, "it isn't clear what encoding it's in"),
    ],
)
def test_a_page_browsers_could_read_otherwise_is_refused(body: bytes, content_type: str, problem: str) -> None:
    with pytest.raises(UnclearEncodingError, match=problem):
        decode_page(body, content_type)
    with serve_routes({"/page": _route(body, content_type)}) as site, pytest.raises(FetchError, match=problem):
        LocalFetcher().fetch_page(site.url("/page"))


TYPE = "<meta http-equiv=Content-Type content='text/html; charset={}'>"


@pytest.mark.parametrize(
    ("start", "encoding"),
    [
        ("<meta charset=gbk>", "gbk"),
        ('<META  CHARSET = "GB2312" />', "gbk"),
        ("<meta charset=' gbk '>", "gbk"),
        (TYPE.format("gbk"), "gbk"),
        (TYPE.format("gbk; "), "gbk"),
        ("<!doctype html><html lang=en><head>\n<!-- a - b --><title>A > b</title><meta charset=gbk>", "gbk"),
        ("<script>if (a</b/) {}</script><style>a{}</style><link rel=icon href='data:,>'><meta charset=gbk>", "gbk"),
        ("<?xml version='1.0'?><meta charset=gbk>", "gbk"),
        ("<?xml version='1.0' encoding='utf-8'?><meta charset=utf-8>", "utf-8"),
        ("<!--" + "c" * 2000 + "--><meta charset=gbk>", "gbk"),
        # Tags that name nothing, or nothing a browser knows, are passed over.
        ("<meta name=viewport content='width=device-width'><meta charset=gbk>", "gbk"),
        ("<meta name=a content='a; charset=euc-kr'><meta charset=gbk>", "gbk"),
        ("<meta http-equiv=refresh content='9; charset=euc-kr'><meta charset=gbk>", "gbk"),
        ("<meta http-equiv='content-type ' content='text/html; charset=euc-kr'><meta charset=gbk>", "gbk"),
        ("<meta http-equiv=content-type content=text/html><meta charset=gbk>", "gbk"),
        ("<meta charset=utf-7>" + TYPE.format("foo") + "<meta charset=gbk>", "gbk"),
        ("<meta charset=gbk><meta charset=euc-kr>", "gbk"),
        ("<p>charset, and nothing more", "windows-1252"),
        # Browsers could differ on these.
        ("<meta charset=gbk charset=euc-kr>", None),
        ("<meta charset=gbk charset=euc-kr><meta charset=gbk>", None),
        ("<meta http-equiv=content-type charset=gbk content=text/html>", None),
        ("<meta charset='gb&#107;'><meta charset=euc-kr>", None),
        (TYPE.format("gb&#107;") + "<meta charset=euc-kr>", None),
        (TYPE.format("gbk; charset=euc-kr"), None),
        ("<meta http-equiv=content-type content='charset=gbk'>", None),
        ("<meta/charset=gbk>", None),
        ("<noscript></noscript><meta charset=gbk>", None),
        ("</head><meta charset=gbk>", None),
        ("<!--> <meta charset=gbk> -->", None),
        ("<!-- a --!> <meta charset=gbk> -->", None),
        ("<title><meta charset=gbk></title>", None),
        ("<script>'<META charset=gbk>'</script>", None),
        ("<?xml version='1.0' encoding='gbk'?>", None),
        ("<?xml version='1.0' encoding='gbk'?><meta charset=utf-8>", None),
        ("<p content='chars&#101;t=gbk'>", None),
    ],
)
def test_a_tag_is_gone_by_only_where_every_browser_would_find_it(start: str, encoding: str | None) -> None:
    body = start.encode() + b"<p>Water the beans.</p>"
    if encoding is not None:
        assert decode_page(body, HTML).encoding == encoding
        return
    with pytest.raises(UnclearEncodingError, match="it isn't clear"):
        decode_page(body, HTML)


@pytest.mark.parametrize(
    ("start", "encoding"),
    [
        ("<?xml version='1.0' encoding='ISO-8859-1'?>", "windows-1252"),
        ("<?xml version='1.0' encoding='utf-7'?>", "utf-8"),
        ("<?xml version='1.0'?>", "utf-8"),
        # XML knows nothing of a <meta> tag.
        ("<meta charset='gbk'/>", "utf-8"),
    ],
)
def test_a_page_read_as_xml_goes_by_its_xml_declaration(start: str, encoding: str) -> None:
    assert decode_page(start.encode() + b"<html/>", "Application/XHTML+xml").encoding == encoding


@pytest.mark.parametrize(
    ("body", "content_type", "encoding", "text"),
    [
        # What Chromium gave back for each: the text it read, or the bytes it had.
        ("café".encode(), "text/html; charset=latin1", "windows-1252", "café"),
        ("<meta charset=latin1>café".encode(), HTML, "windows-1252", "<meta charset=latin1>café"),
        ("é".encode(), HTML, "windows-1252", "Ã©"),
        ("é".encode(), HTML, "UTF-16LE", "é"),
        ("é".encode(), "text/html; charset=utf-8", "UTF-8", "é"),
        (b"a\xff", "text/html; charset=utf-8", "UTF-8", "a\N{REPLACEMENT CHARACTER}"),
        (b"\x82\xa0", HTML, "Shift_JIS", "\N{HIRAGANA LETTER A}"),
    ],
)
def test_a_page_a_browser_loaded_is_read_from_what_it_gives_back(
    body: bytes, content_type: str, encoding: str, text: str
) -> None:
    assert decode_loaded_page(body, content_type, encoding) == text


@pytest.mark.parametrize(
    ("body", "content_type", "text"),
    [
        (b"caf\xe9", "text/html; charset=iso-8859-1", "café"),
        (b"<meta charset=latin1>caf\xe9", HTML, "<meta charset=latin1>café"),
        # The browser guesses, and loupe reads what it guessed.
        (b"caf\xe9", HTML, "café"),
        ("é".encode(), HTML, "Ã©"),
        ("庭の豆を水で洗います".encode("cp932") * 9, HTML, "庭の豆を水で洗います" * 9),
        ("\ufeffé".encode("utf-16-le"), HTML, "é"),
        (b"a\xff", "text/html; charset=utf-8", "a\N{REPLACEMENT CHARACTER}"),
    ],
)
def test_a_page_a_browser_loads_itself_is_read_as_it_shows_it(
    body: bytes, content_type: str, text: str, chromium_page: Any
) -> None:
    with serve_routes({"/page": _route(body, content_type)}) as site:
        response = chromium_page.goto(site.url("/page"))
        encoding = chromium_page.evaluate("document.characterSet")
        assert text.endswith(chromium_page.inner_text("body"))
        assert decode_loaded_page(response.body(), content_type, encoding) == text


def test_a_live_scan_of_a_page_in_an_older_encoding_reads_its_text(renderer: PageRenderer) -> None:
    routes = {
        "/guessed": _route(_page(b"<p>caf\xe9</p>"), HTML),
        "/broken": _route(_page(b"<p>\xff</p>"), "text/html; charset=gbk"),
    }
    with serve_routes(routes) as site:
        assert "<p>café</p>" in renderer.render(site.url("/guessed")).html
        with pytest.raises(RenderError, match="it's in gbk, and browsers would read some of its bytes another way"):
            renderer.render(site.url("/broken"))


@pytest.mark.parametrize(
    ("body", "content_type", "text"),
    [
        # A header loupe never got may have named the encoding, so a page that names none is taken for UTF-8.
        ("é".encode(), "", "é"),
        (b"caf\xe9", "", "café"),
        (b"<body><meta charset=utf-8>caf\xe9", "", "<body><meta charset=utf-8>café"),
        (b"<meta charset=gbk>\xc4\xe3\xff", "", "<meta charset=gbk>你\N{REPLACEMENT CHARACTER}"),
        ("\ufeffé".encode("utf-16-le"), "", "é"),
        (b"caf\xe9", "text/html; charset=latin1", "café"),
        (b"+ACcAPg-", "text/html; charset=utf-7", "+ACcAPg-"),
        (b'\x1b$B$"', "text/html; charset=iso-2022-jp", '\x1b$B$"'),
    ],
)
def test_a_page_without_its_headers_is_read_as_best_it_can(body: bytes, content_type: str, text: str) -> None:
    assert decode_saved_page(body, content_type) == text


@pytest.mark.parametrize(
    ("body", "content_type", "text"),
    [
        (".é{}".encode(), "text/css", ".é{}"),
        (b".\xe9{}", "text/css; charset=latin1", ".é{}"),
        (b'@charset "latin1";.\xe9{}', "text/css", '@charset "latin1";.é{}'),
        (b"@charset 'latin1';.\xe9{}", "text/css", "@charset 'latin1';.\N{REPLACEMENT CHARACTER}{}"),
        (b'@charset "utf-7";+AHs-', "text/css; charset=utf-7", '@charset "utf-7";+AHs-'),
        ("\ufeff.é{}".encode("utf-16-le"), "text/css; charset=utf-8", ".é{}"),
    ],
)
def test_a_stylesheet_is_read_as_a_page_in_utf_8_reads_it(body: bytes, content_type: str, text: str) -> None:
    assert decode_stylesheet(body, content_type) == text


def test_a_stylesheet_that_names_two_encodings_isnt_read() -> None:
    with pytest.raises(UnclearEncodingError):
        decode_stylesheet(b"p{}", "text/css; charset=utf-8; charset=gbk")
    with pytest.raises(UnclearEncodingError):
        decode_stylesheet(b"p{}", "text/css; charset='gbk'")


@pytest.mark.parametrize(
    ("html", "encoding", "opens"),
    [
        ("<link rel=stylesheet href=/a.css>", "gbk", True),
        ("<link rel=stylesheet href=/a.css charset=gbk>", "utf-8", True),
        ("<link rel=icon href=/a.png>", "gbk", False),
    ],
)
def test_a_stylesheet_read_in_another_encoding_opens_a_browser(html: str, encoding: str, opens: bool) -> None:
    class Sheets:
        def fetch_stylesheet(self, url: str) -> str:
            return "p { color: black }"

    page = f"<!doctype html><title>Beans</title>{html}<p>Water the beans.</p>"
    found = scan_markup(page, page_url="https://a.test/", stylesheets=Sheets(), sent=Sent(encoding=encoding))
    assert (Signal.STYLES in found.needs_browser) is opens


DECODE = """([label, bodies]) => {
    const decoder = new TextDecoder(label, {ignoreBOM: true});
    return bodies.map(body => decoder.decode(Uint8Array.from(atob(body), c => c.charCodeAt(0))));
}"""
ONE_BYTE = """ibm866 iso-8859-2 iso-8859-3 iso-8859-4 iso-8859-5 iso-8859-6 iso-8859-7 iso-8859-8 iso-8859-10 iso-8859-13
    iso-8859-14 iso-8859-15 iso-8859-16 koi8-r koi8-u macintosh windows-874 windows-1250 windows-1251 windows-1252
    windows-1253 windows-1254 windows-1255 windows-1256 windows-1257 windows-1258 x-mac-cyrillic""".split()


def test_every_code_means_what_it_does_in_a_browser(chromium_page: Any) -> None:
    pairs = [bytes([lead, trail]) for lead in range(0x80, 0x100) for trail in range(0x20, 0x100)]
    codes = {label: [bytes([value]) for value in range(256)] for label in ONE_BYTE}
    codes |= {label: pairs for label in ("gbk", "gb18030", "big5", "shift_jis", "euc-kr")}
    codes["euc-jp"] = pairs + [b"\x8f" + pair for pair in pairs]
    scattered = random.Random(4)
    codes |= {label: [scattered.randbytes(8) for _ in range(3000)] for label in ("utf-8", "utf-16le", "utf-16be")}
    for label, bodies in codes.items():
        theirs = chromium_page.evaluate(DECODE, [label, [base64.b64encode(body).decode() for body in bodies]])
        read = 0
        for body, text in zip(bodies, theirs, strict=True):
            if body[:2] in (b"\xff\xfe", b"\xfe\xff"):
                continue
            try:
                ours = decode_page(body, f"text/html; charset={label}").text
            except UnclearEncodingError:
                continue
            read += 1
            assert ours == text, (label, body)
        assert read > len(bodies) / 5, label


def _start(chance: random.Random) -> str:
    """The start of a page, with an encoding named in some odd place or other."""
    names = "utf-8 UTF8 shift_jis gbk GB2312 windows-1251 latin1 utf-16 utf-7 foo euc-kr 'gbk' utf&#45;8".split()
    name, quote = chance.choice([*names, "", " big5 "]), chance.choice(['"', "'", ""])
    pieces = [
        f"<meta charset={quote}{name}{quote}>",
        f"<META  CHARSET = {quote}{name}{quote} />",
        f'<meta http-equiv=Content-Type content="text/html; charset={name}">',
        f"<meta http-equiv='content-type ' content='text/html; charset={name}'>",
        f"<meta http-equiv=content-type content='charset={name}'>",
        f"<meta http-equiv=content-type charset=koi8-u content='text/html; charset={name}'>",
        f"<meta charset={name} charset=koi8-r>",
        f"<meta name=charset content='charset={name}'>",
        f"<meta name=a content='<meta charset={name}>'>",
        f"<meta/charset={name}>",
        f"<!-- <meta charset={name}> -->",
        f"<!--> <meta charset={name}> -->",
        f"<!-- a --!> <meta charset={name}> -->",
        f"<title><meta charset={name}></title>",
        f"<script>'<meta charset={name}>'</script>",
        f"<noscript><meta charset={name}></noscript>",
        f"</head><meta charset={name}>",
        f"<?xml version='1.0' encoding='{name}'?>",
        *("<script><!-- <script> </script> --></script>", "<script>if (a</b/) {}</script>", "<style>a{}</style>"),
        *("<a title='", "'>", "<!doctype html>", "<html lang=en>", "<head>", "<body>", "<svg>", "<template>", "x"),
        *("<link rel=icon href='data:,>'>", f"<!--{'c' * 1100}-->", " " * 1100),
    ]
    return "".join(chance.choice(pieces) for _ in range(chance.choice((1, 2, 3, 5))))


def test_an_encoding_loupe_settles_on_is_the_one_a_browser_shows_the_page_in(chromium_page: Any) -> None:
    chance = random.Random(7)
    served: list[Any] = [b"", HTML]
    chromium_page.route("**/*", lambda route: route.fulfill(headers={"content-type": served[1]}, body=served[0]))
    settled = 0
    for _ in range(500):
        words = chance.choice([b"abc", "é".encode(), b"\x82\xa0" * 9, b"\xe9"])
        name = chance.choice(["utf-8", "gbk", "utf-7", "latin1"])
        headers = [f"; charset={name}", f'; Charset="{name}";', f'; a="; charset={name}"', f"; charset='{name}'"]
        served[:] = [_start(chance).encode() + b"<p>" + words, HTML + chance.choice(["", "", "", *headers])]
        try:
            ours = decode_page(served[0], served[1]).encoding
        except UnclearEncodingError:
            continue
        chromium_page.goto("https://a.example/")
        assert ours == chromium_page.evaluate("document.characterSet").lower(), served
        settled += 1
    assert settled > 80


@pytest.mark.parametrize(
    "body",
    [
        b'<meta http-equiv="content-type" content="text/html; charset=utf-8' + b" " * 115_000 + b'!">\xe9',
        b"<!--" * 500_000,
        b"<script>" + b"<" * 2_000_000,
        b"<meta " + b"a " * 1_000_000,
        b"<meta" + b" " * 2_000_000 + b"=",
        b"<meta a='" * 200_000,
        b"<title>" * 300_000,
        b"<?xml " * 300_000,
        b"<?xml encoding" * 150_000 + b"\xe9",
        b"charset" * 300_000 + b"\xe9",
        b"charset" + b" " * 2_000_000 + b"\xe9",
        b"<!doctype" * 200_000 + b"\xe9",
    ],
    ids=lambda body: repr(body[:14]),
)
def test_a_page_built_to_be_slow_to_judge_isnt(body: bytes) -> None:
    started = time.perf_counter()
    for content_type in (HTML, "application/xhtml+xml"):
        try:
            decode_page(body, content_type)
        except UnclearEncodingError:
            pass
    assert time.perf_counter() - started < 5
