from __future__ import annotations

import gzip
import io
import itertools

import pytest
import requests
import urllib3

from loupe_scan.fetch import (
    FETCH_DATASET_ID,
    FETCH_SCRAPE_URL,
    MAX_BODY_BYTES,
    UNLOCKER_REQUEST_URL,
    BrightDataClient,
    BrightDataError,
    JsonValue,
    MissingTokenError,
    read_token_from_environment,
)
from loupe_scan.local_fetch import FetchLimits
from tests.fakes import FakeSession, json_response, make_response
from tests.route_site import Route, serve_routes

TOKEN = "test-token-1234567890"


def _client(session: FakeSession, unlocker_zone: str = "mcp_unlocker") -> BrightDataClient:
    return BrightDataClient(TOKEN, unlocker_zone=unlocker_zone, session=session)


def test_html_request_matches_scrape_as_html() -> None:
    session = FakeSession([make_response(200, "<html>ok</html>", content_type="text/html; charset=utf-8")])
    html = _client(session).fetch_html("https://example.com/")

    assert html == "<html>ok</html>"
    (call,) = session.calls
    assert call.url == UNLOCKER_REQUEST_URL
    assert call.json == {"url": "https://example.com/", "zone": "mcp_unlocker", "format": "raw"}
    assert call.params is None
    assert call.headers["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    "url", ["http://169.254.169.254/latest/meta-data/", "http://[::1]:8080/admin", "http://10.0.0.5/"]
)
def test_a_page_on_a_private_address_goes_to_bright_data_by_name_and_nowhere_else(url: str) -> None:
    # Bright Data's network fetches the page, so loupe never connects to it: its one request goes to the fixed API
    # endpoint, with the URL inside the body.
    session = FakeSession([make_response(200, "<p>x</p>")])
    _client(session).fetch_html(url)
    assert [call.url for call in session.calls] == [UNLOCKER_REQUEST_URL]
    assert session.calls[0].json == {"url": url, "zone": "mcp_unlocker", "format": "raw"}


def test_a_web_url_in_any_case_is_fetched_as_every_other_check_allows() -> None:
    session = FakeSession([make_response(200, "<p>x</p>")])
    assert _client(session).fetch_html("HTTPS://EXAMPLE.COM/") == "<p>x</p>"
    assert session.calls[0].json == {"url": "HTTPS://EXAMPLE.COM/", "zone": "mcp_unlocker", "format": "raw"}


def test_html_request_uses_configured_zone() -> None:
    session = FakeSession([make_response(200, "<p>x</p>")])
    _client(session, unlocker_zone="my_zone").fetch_html("https://example.com/")
    assert session.calls[0].json == {"url": "https://example.com/", "zone": "my_zone", "format": "raw"}


def test_html_without_charset_is_decoded_as_utf8() -> None:
    session = FakeSession([make_response(200, "café".encode("utf-8"), content_type="text/html")])
    assert _client(session).fetch_html("https://example.com/") == "café"


def test_markdown_request_matches_scrape_as_markdown() -> None:
    session = FakeSession([json_response(200, [{"url": "https://example.com/", "markdown": "# Hi"}])])
    markdown = _client(session).fetch_markdown("https://example.com/")

    assert markdown == "# Hi"
    (call,) = session.calls
    assert call.url == FETCH_SCRAPE_URL
    assert call.json == [{"url": "https://example.com/"}]
    assert call.params == {"dataset_id": FETCH_DATASET_ID, "format": "json", "include_errors": "true"}


def test_markdown_record_error_is_reported() -> None:
    session = FakeSession([json_response(200, [{"error_code": "dead_page", "error": "404"}])])
    with pytest.raises(BrightDataError, match="dead_page: 404"):
        _client(session).fetch_markdown("https://example.com/missing")


def test_markdown_still_running_is_a_timeout() -> None:
    session = FakeSession([json_response(202, {"snapshot_id": "s_1"})])
    with pytest.raises(BrightDataError, match="timed out"):
        _client(session).fetch_markdown("https://example.com/")


@pytest.mark.parametrize("payload", [[], {}, [{"markdown": ""}], [{"markdown": None}], ["text"]])
def test_markdown_without_content_is_an_error(payload: object) -> None:
    session = FakeSession([json_response(200, payload)])
    with pytest.raises(BrightDataError):
        _client(session).fetch_markdown("https://example.com/")


def test_markdown_non_json_body_is_an_error() -> None:
    session = FakeSession([make_response(200, "<html>", content_type="text/html")])
    with pytest.raises(BrightDataError, match="non-JSON"):
        _client(session).fetch_markdown("https://example.com/")


def test_http_error_message_includes_status_and_code_but_never_the_token() -> None:
    body = f"invalid token {TOKEN}"
    session = FakeSession([make_response(401, body, headers={"x-brd-err-code": "client_10000"})])
    with pytest.raises(BrightDataError) as caught:
        _client(session).fetch_html("https://example.com/")

    message = str(caught.value)
    assert "HTTP 401 (client_10000)" in message
    assert TOKEN not in message
    assert "[redacted]" in message


def test_network_error_message_never_contains_the_token() -> None:
    session = FakeSession([requests.ConnectionError(f"connection reset while sending {TOKEN}")])
    with pytest.raises(BrightDataError) as caught:
        _client(session).fetch_markdown("https://example.com/")
    assert TOKEN not in str(caught.value)
    assert caught.value.__cause__ is None


def test_client_repr_does_not_contain_the_token() -> None:
    assert TOKEN not in repr(_client(FakeSession([])))


def test_non_http_urls_are_rejected_before_any_request() -> None:
    session = FakeSession([])
    with pytest.raises(BrightDataError, match=r"isn't an http\(s\) URL with a host"):
        _client(session).fetch_html("file:///etc/passwd")
    assert session.calls == []


def test_empty_token_is_rejected() -> None:
    with pytest.raises(MissingTokenError):
        BrightDataClient("   ")


def test_token_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRIGHTDATA_API_TOKEN", f"  {TOKEN}\n")
    assert read_token_from_environment() == TOKEN


def test_missing_token_raises() -> None:
    with pytest.raises(MissingTokenError):
        read_token_from_environment()


# An answer is read as the local backend reads a page.


def test_an_answer_is_streamed_and_asked_for_in_gzip_or_deflate_only() -> None:
    session = FakeSession([make_response(200, "<p>x</p>")])
    _client(session).fetch_html("https://example.com/")
    (call,) = session.calls
    assert call.stream is True
    assert call.headers["accept-encoding"] == "gzip, deflate"


def test_the_limit_is_the_local_backends() -> None:
    assert MAX_BODY_BYTES == FetchLimits().max_page_bytes
    answer = make_response(200, "<p>x</p>", headers={"content-length": str(MAX_BODY_BYTES + 1)})
    with pytest.raises(BrightDataError, match="it's larger than 10 MB"):
        _client(FakeSession([answer])).fetch_html("https://example.com/")


@pytest.mark.parametrize("declare_length", [True, False])
def test_a_page_over_the_limit_is_refused(declare_length: bool) -> None:
    headers = {"content-length": "1001"} if declare_length else {}
    session = FakeSession([make_response(200, "<p>" + "x" * 994 + "</p>", headers=headers)])
    client = BrightDataClient(TOKEN, session=session, max_body_bytes=1_000)
    with pytest.raises(BrightDataError) as caught:
        client.fetch_html("https://example.com/")
    assert str(caught.value) == "HTML request for https://example.com/ failed: it's larger than 0.001 MB"


def test_a_page_at_the_limit_is_read() -> None:
    page = "<p>" + "x" * 993 + "</p>"
    session = FakeSession([make_response(200, page)])
    assert BrightDataClient(TOKEN, session=session, max_body_bytes=1_000).fetch_html("https://example.com/") == page


def test_markdown_over_the_limit_is_refused() -> None:
    session = FakeSession([json_response(200, [{"markdown": "x" * 2_000}])])
    with pytest.raises(BrightDataError, match="Markdown request .* failed: it's larger than 0.001 MB"):
        BrightDataClient(TOKEN, session=session, max_body_bytes=1_000).fetch_markdown("https://example.com/")


@pytest.mark.parametrize("coding", ["br", "zstd", "gzip, gzip", "compress"])
def test_an_answer_compressed_other_than_once_with_gzip_or_deflate_is_refused(coding: str) -> None:
    session = FakeSession([make_response(200, b"\x1f\x8b...", headers={"content-encoding": coding})])
    with pytest.raises(BrightDataError, match="failed: it's compressed in a way loupe doesn't read"):
        _client(session).fetch_html("https://example.com/")


def test_an_answer_still_arriving_when_the_request_is_out_of_time_is_refused() -> None:
    # The deadline is set at 0 s; every later look at the clock is past it.
    clock = itertools.chain([0.0], itertools.repeat(101.0)).__next__
    session = FakeSession([make_response(200, "<p>x</p>")])
    with pytest.raises(BrightDataError, match=r"HTML request .* failed: it took more than 100 s$"):
        BrightDataClient(TOKEN, session=session, clock=clock).fetch_html("https://example.com/")


def test_an_error_whose_body_cant_be_read_still_gives_its_status() -> None:
    answer = make_response(502, b"\x00garbled", headers={"content-encoding": "br", "x-brd-err-code": "proxy_error"})
    with pytest.raises(BrightDataError) as caught:
        _client(FakeSession([answer])).fetch_html("https://example.com/")
    assert str(caught.value) == "HTML request for https://example.com/ failed: HTTP 502 (proxy_error)"


class _RememberingBody(io.BytesIO):
    """A body that remembers how far it had been read when it was closed."""

    read_to = -1

    def close(self) -> None:
        if not self.closed:
            self.read_to = self.tell()
        super().close()


def test_only_the_start_of_a_long_error_is_read() -> None:
    text = "Bad gateway. " * 100_000
    answer = make_response(500, text)
    body = _RememberingBody(text.encode("utf-8"))
    answer.raw = urllib3.HTTPResponse(body=body, headers=dict(answer.headers), status=500, preload_content=False)
    with pytest.raises(BrightDataError) as caught:
        _client(FakeSession([answer])).fetch_html("https://example.com/")
    assert str(caught.value) == f"HTML request for https://example.com/ failed: HTTP 500: {text[:200].strip()}"
    assert 0 < body.read_to < 100_000


def test_a_charset_python_doesnt_know_is_read_as_utf8() -> None:
    session = FakeSession([make_response(200, "café".encode("utf-8"), content_type="text/html; charset=x-unheard-of")])
    assert _client(session).fetch_html("https://example.com/") == "café"


def test_the_limit_must_be_at_least_one_byte() -> None:
    with pytest.raises(ValueError, match="max_body_bytes"):
        BrightDataClient(TOKEN, max_body_bytes=0)


class _LocalSession(requests.Session):
    """Sends the client's requests to a local server, as a GET, so the answer comes over a real socket."""

    def __init__(self, target: str) -> None:
        super().__init__()
        self.target = target

    def post(  # type: ignore[override]
        self,
        url: str,
        *,
        headers: dict[str, str],
        json: JsonValue,
        params: dict[str, str] | None,
        timeout: tuple[float, float],
        stream: bool,
    ) -> requests.Response:
        return self.get(self.target, headers=headers, timeout=timeout, stream=stream)


def test_a_compressed_answer_counts_what_it_expands_to_over_a_real_connection() -> None:
    expanded = "<p>" + "x" * 5_000 + "</p>"
    headers = {"content-type": "text/html; charset=utf-8", "content-encoding": "gzip"}
    page = Route(body=gzip.compress(expanded.encode("utf-8")), headers=headers)
    undeclared = Route(body=("<p>" + "x" * 5_000 + "</p>").encode("utf-8"), declare_length=False)
    with serve_routes({"/page": page, "/undeclared": undeclared}) as site:
        assert len(page.body) < 1_000
        client = BrightDataClient(TOKEN, session=_LocalSession(site.url("/page")))
        assert client.fetch_html("https://example.com/") == expanded
        for path in ("/page", "/undeclared"):
            small = BrightDataClient(TOKEN, session=_LocalSession(site.url(path)), max_body_bytes=1_000)
            with pytest.raises(BrightDataError, match="larger than 0.001 MB"):
                small.fetch_html("https://example.com/")
