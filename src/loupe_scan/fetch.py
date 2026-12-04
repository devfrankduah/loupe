"""Fetch pages through Bright Data, using the same requests as brightdata-mcp.

The request shapes come from brightdata-mcp 4.3.0 (server.js and
fetch_api.js):

* scrape_as_html posts {url, zone, format: "raw"} to /request, where zone is
  the Web Unlocker zone the MCP server creates on first start (mcp_unlocker).
* scrape_as_markdown posts [{url}] to the Fetch API at /datasets/v3/scrape
  with a fixed dataset id and reads the "markdown" field of the first record.

The token is kept on the client object and never appears in its repr or in
any error message this module raises.

An answer is read as the local backend reads a page: at most 10 MB of it,
counting what a compressed answer expands to, and only gzip or deflate
compression.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Final, Protocol, Union

import requests

from loupe_scan._version import __version__
from loupe_scan.errors import PageFetchError
from loupe_scan.local_fetch import ACCEPT_ENCODING, ReadProblem, read_body
from loupe_scan.urls import url_problem

TOKEN_ENVIRONMENT_VARIABLE: Final[str] = "BRIGHTDATA_API_TOKEN"
API_BASE_URL: Final[str] = "https://api.brightdata.com"
UNLOCKER_REQUEST_URL: Final[str] = f"{API_BASE_URL}/request"
FETCH_SCRAPE_URL: Final[str] = f"{API_BASE_URL}/datasets/v3/scrape"
FETCH_DATASET_ID: Final[str] = "gd_m6gjtfmeh43we6cqc"
DEFAULT_UNLOCKER_ZONE: Final[str] = "mcp_unlocker"

# The MCP server gives the Fetch API 45 seconds. Web Unlocker requests can be
# slower on hard targets, so they get more room.
MARKDOWN_TIMEOUT_SECONDS: Final[tuple[float, float]] = (10.0, 45.0)
HTML_TIMEOUT_SECONDS: Final[tuple[float, float]] = (10.0, 90.0)
# The local backend's page limit, which loupe mcp's FetchLimits sets for both.
MAX_BODY_BYTES: Final[int] = 10_000_000
_ERROR_BODY_LIMIT: Final[int] = 200
# Enough of an error's body for _ERROR_BODY_LIMIT characters in any encoding.
_ERROR_BODY_BYTES: Final[int] = 4 * _ERROR_BODY_LIMIT
_REDACTED: Final[str] = "[redacted]"


JsonValue = Union[None, bool, int, float, str, Sequence["JsonValue"], Mapping[str, "JsonValue"]]


class HttpSession(Protocol):
    """The part of requests.Session the client uses, so tests can pass a fake."""

    def post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        json: JsonValue,
        params: dict[str, str] | None,
        timeout: tuple[float, float],
        stream: bool,
    ) -> requests.Response: ...


class BrightDataError(PageFetchError):
    """A Bright Data request failed. The message is safe to print."""


class MissingTokenError(BrightDataError):
    pass


def read_token_from_environment(environment: Mapping[str, str] = os.environ) -> str:
    token = environment.get(TOKEN_ENVIRONMENT_VARIABLE, "").strip()
    if not token:
        raise MissingTokenError(f"{TOKEN_ENVIRONMENT_VARIABLE} is not set")
    return token


def _require_http_url(url: str) -> None:
    problem = url_problem(url)
    if problem is not None:
        raise BrightDataError(problem)


def _decode_body(response: requests.Response, body: bytes) -> str:
    # requests falls back to ISO-8859-1 for text/* without a charset, which
    # garbles most modern pages. UTF-8 with replacement is the safer default.
    content_type = response.headers.get("content-type", "")
    if "charset=" in content_type.lower() and response.encoding:
        try:
            return body.decode(response.encoding, errors="replace")
        except LookupError:
            pass
    return body.decode("utf-8", errors="replace")


class BrightDataClient:
    def __init__(
        self,
        token: str,
        *,
        unlocker_zone: str = DEFAULT_UNLOCKER_ZONE,
        session: HttpSession | None = None,
        max_body_bytes: int = MAX_BODY_BYTES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not token or not token.strip():
            raise MissingTokenError("Bright Data token is empty")
        if not unlocker_zone or not unlocker_zone.strip():
            raise ValueError("unlocker_zone must not be empty")
        if max_body_bytes < 1:
            raise ValueError("max_body_bytes must be at least 1")
        self._token = token.strip()
        self._unlocker_zone = unlocker_zone.strip()
        self._session: HttpSession = session if session is not None else requests.Session()
        self._max_body_bytes = max_body_bytes
        self._clock = clock

    def __repr__(self) -> str:
        return f"BrightDataClient(unlocker_zone={self._unlocker_zone!r})"

    def _headers(self) -> dict[str, str]:
        return {
            "authorization": f"Bearer {self._token}",
            "user-agent": f"loupe/{__version__}",
            "content-type": "application/json",
            "accept-encoding": ACCEPT_ENCODING,
        }

    def _redact(self, text: str) -> str:
        return text.replace(self._token, _REDACTED)

    def _post(
        self,
        what: str,
        url: str,
        endpoint: str,
        timeout: tuple[float, float],
        *,
        json_body: JsonValue,
        params: dict[str, str] | None = None,
    ) -> tuple[requests.Response, bytes]:
        """The answer and its body, read in full. Raises BrightDataError for an answer that's an error or too big."""
        # A body sent a little at a time resets the read timeout with each piece, so the whole answer gets as long
        # as the request's two timeouts together.
        total_seconds = sum(timeout)
        deadline = self._clock() + total_seconds
        try:
            response = self._session.post(
                endpoint,
                headers=self._headers(),
                json=json_body,
                params=params,
                timeout=timeout,
                stream=True,
            )
        except requests.RequestException as error:
            message = f"{what} request for {url} failed: {type(error).__name__}: {error}"
            raise BrightDataError(self._redact(message)) from None

        with response:
            failed = response.status_code >= 400
            try:
                body = read_body(
                    response,
                    _ERROR_BODY_BYTES if failed else self._max_body_bytes,
                    deadline,
                    clock=self._clock,
                    total_seconds=total_seconds,
                    truncate=failed,
                )
            except ReadProblem as problem:
                if not failed:
                    raise BrightDataError(f"{what} request for {url} failed: {problem}") from None
                body = b""
        if failed:
            error_code = response.headers.get("x-brd-err-code", "")
            text = _decode_body(response, body)[:_ERROR_BODY_LIMIT].strip()
            message = f"{what} request for {url} failed: HTTP {response.status_code}"
            if error_code:
                message += f" ({error_code})"
            if text:
                message += f": {text}"
            raise BrightDataError(self._redact(message))
        return response, body

    def fetch_html(self, url: str) -> str:
        """Fetch raw HTML through Web Unlocker, as scrape_as_html does."""
        _require_http_url(url)
        response, body = self._post(
            "HTML",
            url,
            UNLOCKER_REQUEST_URL,
            HTML_TIMEOUT_SECONDS,
            json_body={"url": url, "zone": self._unlocker_zone, "format": "raw"},
        )
        html = _decode_body(response, body)
        if not html.strip():
            raise BrightDataError(f"HTML request for {url} returned an empty body")
        return html

    def fetch_markdown(self, url: str) -> str:
        """Fetch markdown through the Fetch API, as scrape_as_markdown does."""
        _require_http_url(url)
        response, body = self._post(
            "Markdown",
            url,
            FETCH_SCRAPE_URL,
            MARKDOWN_TIMEOUT_SECONDS,
            json_body=[{"url": url}],
            params={"dataset_id": FETCH_DATASET_ID, "format": "json", "include_errors": "true"},
        )
        # 202 means the scrape is still running after the synchronous window.
        if response.status_code == 202:
            raise BrightDataError(f"Markdown request for {url} timed out on Bright Data's side")

        try:
            records = json.loads(body)
        except ValueError:
            raise BrightDataError(f"Markdown request for {url} returned non-JSON data") from None
        if not isinstance(records, list) or not records or not isinstance(records[0], dict):
            raise BrightDataError(f"Markdown request for {url} returned no records")

        record = records[0]
        error_code = record.get("error_code")
        if error_code:
            details = str(record.get("error", ""))[:_ERROR_BODY_LIMIT]
            raise BrightDataError(self._redact(f"Markdown request for {url} failed: {error_code}: {details}"))

        markdown = record.get("markdown")
        if not isinstance(markdown, str) or not markdown.strip():
            raise BrightDataError(f"Markdown request for {url} returned no markdown")
        return markdown
