"""The markup checks on a rendered page resolve links where the HTML came from."""

from __future__ import annotations


from dataclasses import replace

import pytest

from loupe_scan.page_headers import NOTHING_SENT, Sent
from loupe_scan.backend import Backend
from loupe_scan.local_fetch import LocalFetcher
from loupe_scan.render import BrowserSource, RenderedPage
from loupe_scan.scan import Kind
from loupe_scan.session import scan_html_once, scan_rendered_page

from .conftest import FIXTURES

URL = "https://original.example/"
SERVED = "https://bakery.example/menu/index.html"
HTML = (FIXTURES / "generated-linked.html").read_text(encoding="utf-8")


class _Renderer:
    source = BrowserSource.LOCAL

    def render(self, url: str) -> RenderedPage:
        return replace(self.render_html(url, HTML), final_url="https://other.example/", served_url=SERVED)

    def render_html(self, url: str, html: str, sent: Sent = NOTHING_SENT) -> RenderedPage:
        return RenderedPage(url, html, (), (), 1, 1, True, ())

    def redact(self, text: str) -> str:
        return text


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    requested: list[str] = []

    def fetch_stylesheet(self: LocalFetcher, url: str) -> str:
        requested.append(url)
        return (FIXTURES / "generated-linked.css").read_text(encoding="utf-8")

    monkeypatch.setattr(LocalFetcher, "fetch_stylesheet", fetch_stylesheet)
    return requested


def test_a_script_moving_the_page_to_another_host_doesnt_move_where_stylesheets_come_from(requests: list[str]) -> None:
    report = scan_rendered_page(
        _Renderer(), None, URL, backend=Backend.LOCAL, fetcher=LocalFetcher(respect_robots=False)
    )
    assert requests == ["https://bakery.example/menu/generated-linked.css"]
    assert [item.finding.kind for item in report.findings] == [Kind.GENERATED_CONTENT]


def test_rendered_html_reads_linked_stylesheets_from_where_its_redirects_ended(requests: list[str]) -> None:
    report = scan_html_once(
        HTML,
        URL,
        backend=Backend.LOCAL,
        markdown=False,
        supplied=False,
        renderer=_Renderer(),
        address=SERVED,
        stylesheets=LocalFetcher(),
    )
    assert requests == ["https://bakery.example/menu/generated-linked.css"]
    assert [item.finding.kind for item in report.findings] == [Kind.GENERATED_CONTENT]


def test_rendered_html_given_without_a_stylesheet_source_fetches_no_stylesheet(requests: list[str]) -> None:
    report = scan_html_once(HTML, URL, backend=Backend.LOCAL, markdown=False, supplied=True, renderer=_Renderer())
    assert not report.html_error and not report.findings
    assert not requests


def test_a_page_whose_served_address_isnt_known_fetches_no_stylesheet_from_where_the_browser_ended(
    requests: list[str],
) -> None:
    class UnknownAddress(_Renderer):
        def render(self, url: str) -> RenderedPage:
            return self.render_html("https://other.example/", HTML)

    report = scan_rendered_page(
        UnknownAddress(), None, URL, backend=Backend.LOCAL, fetcher=LocalFetcher(respect_robots=False)
    )
    assert not report.html_error and not report.findings
    assert not requests
