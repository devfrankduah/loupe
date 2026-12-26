"""A URL someone gave loupe that it can't fetch is refused with the reason, before any request, wherever it came in."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from loupe_scan import FailureKind, ScanError, cli, scan, scan_html
from loupe_scan.urls import MAX_URL_CHARACTERS, DomainPolicy, hosts_in, redact_url, url_problem

from .route_site import Route, RouteSite, html_route, serve_routes

SPACE = "it has a space or a control character in it. Write a space in a path as %20, and give each URL on its own"


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/",
        "http://127.0.0.1:8080/menu?day=friday#top",
        "https://bücher.example/kuchen",
        "https://example.com/opening%20hours",
        "HTTPS://EXAMPLE.COM/",
        "http://ann:a%40b@example.com./",
        "http://[::1]:8080/",
        "http://[fe80::1%25en0]/",
        "https://my_site.example/a\\b?c=%20",
        "https://\u4f8b\u3048.example/",
    ],
)
def test_an_http_url_with_a_host_is_fine(url: str) -> None:
    assert url_problem(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://exa mple.com/",
        "https://example.com/opening hours",
        "https://bakery.example https://cafe.example/menu",
        "https://example.com/\tmenu",
        "https://example.com/menu\n",
        " https://example.com/",
        "https://example.com/ menu",
        "https://example.com/​menu",
        "https://example.com/\x7f",
    ],
    ids=["host", "path", "two-urls", "tab", "newline", "leading", "no-break-space", "zero-width-space", "delete"],
)
def test_a_space_or_a_control_character_makes_a_url_invalid(url: str) -> None:
    assert url_problem(url) == f"{url!r} isn't a valid URL: {SPACE}"


@pytest.mark.parametrize(
    ("url", "problem"),
    [
        ("ftp://example.com/", "isn't an http(s) URL with a host"),
        ("file:///etc/passwd", "isn't an http(s) URL with a host"),
        ("bakery.example/cake", "isn't an http(s) URL with a host"),
        ("https://", "isn't an http(s) URL with a host"),
        ("http://[::1", "isn't a valid URL"),
        ("https://example.com:99999/", "isn't a valid URL"),
        ("https://example.com:port/", "isn't a valid URL"),
    ],
)
def test_other_urls_it_cant_fetch_say_why(url: str, problem: str) -> None:
    assert url_problem(url) == f"{url!r} {problem}"


@pytest.mark.parametrize(
    "url",
    [
        "http://bakery.example\\@cafe.example/",
        "http://bakery.example\\menu",
        "http://b%61kery.example/",
        "http://pre\u00df.example/",
    ],
    ids=["two-hosts", "backslash", "percent", "two-standards"],
)
def test_a_host_that_clients_read_differently_is_refused(url: str) -> None:
    # requests, a browser and urllib.parse each go by their own reading, so a check of one says nothing of the others.
    assert url_problem(url) == (
        f"{redact_url(url)!r} has a host that not every client reads the same way: write it in ASCII, "
        "without a backslash or a percent sign"
    )


def test_the_host_requests_would_connect_to_is_among_a_urls_hosts() -> None:
    idna = pytest.importorskip("idna")
    source = random.Random(20261225)
    scripts = [(0xC0, 0x250), (0x370, 0x530), (0x3041, 0x30FF), (0x4E00, 0x4F00), (0x1F130, 0x1F14A), (0xFF21, 0xFF5B)]
    letters = [chr(number) for first, last in scripts for number in range(first, last)]
    compared = 0
    for _ in range(4_000):
        name = "".join(source.choice([source.choice(letters), "e", "s"]) for _ in range(source.randint(1, 6)))
        try:
            wanted = idna.encode(f"{name}.example", uts46=True).decode("ascii")
        except idna.IDNAError:
            continue
        compared += 1
        assert wanted in hosts_in(f"https://{name}.example/"), name
    # Enough of them to mean something.
    assert compared > 1_000


@given(st.text(max_size=40))
def test_reading_a_urls_hosts_never_fails(name: str) -> None:
    assert all(hosts_in(f"https://{name}/")) and all(hosts_in(name))


def test_a_host_too_long_to_be_one_is_refused_at_once() -> None:
    # Python takes 15 seconds to write this one in ASCII. The soft hyphens are ones a browser leaves out of a host.
    long = "".join(chr(0x4E00 + number) for number in range(7_900))
    started = time.monotonic()
    for host in (long, "bad.example" + "\u00ad" * 300, "a" * 300):
        for domains in (DomainPolicy(allowed=("good.example",)), DomainPolicy(denied=("bad.example",))):
            assert domains.refusal(f"https://{host}/") == "its host is longer than a host's name can be"
        url_problem(f"https://{host}/")
    assert time.monotonic() - started < 2


def test_a_url_longer_than_loupe_takes_is_refused_without_being_repeated() -> None:
    longest = "https://example.com/?q=" + "a" * (MAX_URL_CHARACTERS - len("https://example.com/?q="))
    assert url_problem(longest) is None
    # A space as well, which would otherwise be the reason given, with the URL quoted.
    too_long = longest + " b"
    problem = url_problem(too_long)
    assert problem == (
        f"That URL isn't one loupe fetches: it's {MAX_URL_CHARACTERS + 2} characters long, and loupe takes "
        f"{MAX_URL_CHARACTERS} at most"
    )
    assert "aaaa" not in problem


@pytest.fixture
def site() -> Iterator[RouteSite]:
    routes = {
        "/robots.txt": Route(body=b"User-agent: *\nAllow: /\n", headers={"content-type": "text/plain"}),
        "/menu": html_route("<p>Bread and cake.</p>"),
    }
    with serve_routes(routes) as served:
        yield served


def test_two_urls_run_together_are_refused_with_the_reason_and_nothing_is_requested(
    site: RouteSite, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    joined = f"{site.url('/menu')} {site.url('/menu')}"
    output = tmp_path / "results.json"
    assert cli.main([joined, "--skip-markdown", "--json-output", str(output)]) == cli.EXIT_ERROR
    printed = capsys.readouterr().out
    assert f"error: {joined!r} isn't a valid URL: {SPACE}" in printed
    assert "robots.txt" not in printed
    (page,) = json.loads(output.read_text(encoding="utf-8"))
    assert page["error"] == {"kind": "fetch", "message": url_problem(joined)}
    assert site.requested() == []


def test_a_space_in_the_host_is_refused_rather_than_blamed_on_robots_txt(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["https://exa mple.com/", "--skip-markdown"]) == cli.EXIT_ERROR
    printed = capsys.readouterr().out
    assert "isn't a valid URL" in printed
    assert "robots.txt" not in printed


def test_a_urls_file_line_holding_two_urls_is_refused_and_the_others_are_scanned(
    site: RouteSite, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    listed = tmp_path / "urls.txt"
    listed.write_text(f"{site.url('/menu')} {site.url('/menu')}\n{site.url('/menu')}\n", encoding="utf-8")
    assert cli.main(["--allow-private-addresses", "--urls-file", str(listed), "--skip-markdown"]) == cli.EXIT_ERROR
    assert "isn't a valid URL" in capsys.readouterr().out
    assert site.requested() == ["/robots.txt", "/menu"]


def test_the_python_api_refuses_an_invalid_url_as_a_page_it_couldnt_scan(site: RouteSite) -> None:
    joined = f"{site.url('/menu')} {site.url('/menu')}"
    with pytest.raises(ScanError) as caught:
        scan(joined)
    assert (caught.value.url, caught.value.kind) == (joined, FailureKind.FETCH)
    assert "isn't a valid URL" in str(caught.value)
    with pytest.raises(ValueError, match="isn't a valid URL"):
        scan_html("<p>Bread.</p>", "https://exa mple.com/")
    assert site.requested() == []


def test_html_file_says_why_it_cant_use_the_url(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    saved = tmp_path / "page.html"
    saved.write_text("<p>Plain.</p>", encoding="utf-8")
    assert cli.main(["--html-file", str(saved), "https://example.com/opening hours"]) == cli.EXIT_USAGE
    assert f"needs the http(s) URL its HTML came from, and {url_problem('https://example.com/opening hours')}" in (
        capsys.readouterr().err
    )
