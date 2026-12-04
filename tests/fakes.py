"""A stand-in for requests.Session that records calls instead of making them."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass, field

import requests
import urllib3

from loupe_scan.fetch import JsonValue


def make_response(
    status_code: int,
    body: str | bytes = b"",
    *,
    content_type: str = "text/html",
    headers: dict[str, str] | None = None,
) -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    content = body.encode("utf-8") if isinstance(body, str) else body
    response._content = content
    response.headers["content-type"] = content_type
    response.headers.update(headers or {})
    response.encoding = requests.utils.get_encoding_from_headers(response.headers)
    # A streamed read takes the body from raw, decoding it as content-encoding says, as requests does.
    response.raw = urllib3.HTTPResponse(
        body=io.BytesIO(content), headers=dict(response.headers), status=status_code, preload_content=False
    )
    return response


def json_response(status_code: int, payload: object) -> requests.Response:
    return make_response(status_code, json.dumps(payload), content_type="application/json")


@dataclass
class RecordedCall:
    url: str
    headers: dict[str, str]
    json: JsonValue
    params: dict[str, str] | None
    timeout: tuple[float, float]
    stream: bool


@dataclass
class FakeSession:
    responses: list[requests.Response | Exception]
    calls: list[RecordedCall] = field(default_factory=list)

    def post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        json: JsonValue,
        params: dict[str, str] | None,
        timeout: tuple[float, float],
        stream: bool = False,
    ) -> requests.Response:
        self.calls.append(RecordedCall(url, headers, json, params, timeout, stream))
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result
