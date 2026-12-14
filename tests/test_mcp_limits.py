"""What whoever runs loupe mcp can hold its callers to: how many calls it takes at once, and which domains it fetches."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
import pytest

pytest.importorskip("mcp")

from mcp.client import Client  # noqa: E402
from mcp.types import CallToolResult, ListToolsResult, TextContent  # noqa: E402

from loupe_scan import mcp_proxy, mcp_server  # noqa: E402
from loupe_scan.audit import AuditLog  # noqa: E402
from loupe_scan.mcp_proxy import build_proxy_server  # noqa: E402
from loupe_scan.mcp_server import PageScanner, ServerSettings, build_server  # noqa: E402
from loupe_scan.urls import DomainPolicy, domain_name  # noqa: E402

from . import fake_upstream  # noqa: E402

from .route_site import Route, html_route, serve_routes  # noqa: E402

PAGE = "<html><body><p>Fresh bread every morning.</p></body></html>"
ALLOWED = "its host isn't under a domain this server was told to fetch (--allow-domain)"
DENIED = "its host is under a domain this server was told not to fetch (--deny-domain)"


def _text(result: CallToolResult) -> str:
    return " ".join(block.text for block in result.content if isinstance(block, TextContent))


def _logged(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="ascii").splitlines()]


def _scanner(audit: AuditLog | None = None, **settings: Any) -> PageScanner:
    return PageScanner(
        ServerSettings(allow_private_addresses=True, **settings), environment={}, on_note=lambda note: None, audit=audit
    )


async def _call(scanner: PageScanner, url: str) -> CallToolResult:
    async with Client(build_server(scanner)) as client:
        return await client.call_tool("fetch_page", {"url": url})


def test_the_server_takes_as_many_calls_at_once_as_it_was_told_and_refuses_the_rest(tmp_path: Path) -> None:
    slow = Route(body=PAGE.encode("utf-8"), drip_bytes=10, drip_seconds=0.05)
    audit = AuditLog(tmp_path / "audit.jsonl")
    scanner = _scanner(audit, calls_at_once=2)
    with serve_routes({f"/slow/{number}": slow for number in range(4)} | {"/menu": html_route(PAGE)}) as site:
        results: list[CallToolResult] = []

        async def together() -> None:
            async with Client(build_server(scanner)) as client:

                async def one(number: int) -> None:
                    results.append(await client.call_tool("fetch_page", {"url": site.url(f"/slow/{number}")}))

                async with anyio.create_task_group() as group:
                    for number in range(4):
                        group.start_soon(one, number)
                # Once they're done, the server takes calls again.
                results.append(await client.call_tool("fetch_page", {"url": site.url("/menu")}))

        anyio.run(together)
    audit.close()
    refused = [_text(result) for result in results if result.is_error]
    assert len(refused) == 2 and not results[-1].is_error
    assert all(
        text.endswith(
            "loupe didn't answer this call: it's already handling 2 calls, as many as it takes at once. "
            "Call again once one has finished"
        )
        for text in refused
    )
    lines = _logged(tmp_path / "audit.jsonl")
    assert sorted(line["outcome"] for line in lines) == ["failed", "failed", "unchanged", "unchanged", "unchanged"]
    assert sum("as many as it takes at once" in (line["error"] or "") for line in lines) == 2


class _HeldUpstream:
    """An upstream that holds every call until released, counting the calls it gets."""

    def __init__(self) -> None:
        self.calls = 0
        self.release = anyio.Event()

    async def list_tools(self, *, cursor: str | None = None) -> ListToolsResult:
        return ListToolsResult(tools=[])

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> CallToolResult:
        self.calls += 1
        await self.release.wait()
        return CallToolResult(content=[TextContent(type="text", text="All systems normal.")])


def test_the_proxy_takes_as_many_calls_at_once_as_it_was_told_and_refuses_the_rest(tmp_path: Path) -> None:
    upstream = _HeldUpstream()
    audit = AuditLog(tmp_path / "audit.jsonl")
    settings = ServerSettings(calls_at_once=2)
    held: list[CallToolResult] = []

    async def run() -> tuple[CallToolResult, CallToolResult]:
        proxy = build_proxy_server(upstream, settings, audit=audit, on_note=lambda note: None)
        async with Client(proxy) as client:

            async def one() -> None:
                held.append(await client.call_tool("status", {}))

            async with anyio.create_task_group() as group:
                group.start_soon(one)
                group.start_soon(one)
                while upstream.calls < 2:
                    await anyio.sleep(0.01)
                # Bounded, so a third call let through to the held upstream fails the test instead of waiting forever.
                with anyio.fail_after(10):
                    third = await client.call_tool("status", {})
                upstream.release.set()
            # Once they're done, the proxy takes calls again.
            with anyio.fail_after(10):
                return third, await client.call_tool("status", {})

    third, later = anyio.run(run)
    audit.close()
    assert third.is_error and _text(third) == (
        "loupe didn't call status: it's already handling 2 calls, as many as it takes at once"
    )
    assert upstream.calls == 3 and [result.is_error for result in (*held, later)] == [False, False, False]
    (line,) = [line for line in _logged(tmp_path / "audit.jsonl") if line["outcome"] == "failed"]
    assert line["error"] == "it's already handling 2 calls, as many as it takes at once"


def test_loupe_mcp_reads_the_calls_at_once(capsys: pytest.CaptureFixture[str]) -> None:
    parser = mcp_server._build_parser()
    assert parser.parse_args([]).calls_at_once == mcp_server.DEFAULT_CALLS_AT_ONCE == ServerSettings().calls_at_once
    assert parser.parse_args(["--calls-at-once", "3"]).calls_at_once == 3
    with pytest.raises(SystemExit) as refused:
        parser.parse_args(["--calls-at-once", "0"])
    assert refused.value.code == 2
    with pytest.raises(ValueError, match="calls_at_once must be at least 1"):
        ServerSettings(calls_at_once=0)


class _Started:
    """Stands in for the server main builds, and returns at once instead of serving."""

    def run(self, transport: str) -> None:
        pass


def test_loupe_mcp_hands_the_calls_at_once_to_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[ServerSettings] = []

    def build(scanner: PageScanner, *, audit_summary: bool = False) -> _Started:
        built.append(scanner.settings)
        return _Started()

    monkeypatch.setattr(mcp_server, "build_server", build)
    assert mcp_server.main(["--backend", "local", "--calls-at-once", "3"]) == 0
    assert [settings.calls_at_once for settings in built] == [3]


@pytest.mark.parametrize(
    ("value", "name"),
    [("Example.COM.", "example.com"), ("bücher.example", "xn--bcher-kva.example"), ("203.0.113.9", "203.0.113.9")],
)
def test_a_domain_is_read_in_lower_case_ascii(value: str, name: str) -> None:
    assert domain_name(value) == name


@pytest.mark.parametrize(
    "value", ["https://example.com", "example.com/menu", "*.example.com", "example.com:443", "", "a..b", "-a.example"]
)
def test_anything_but_a_domain_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match="isn't a domain such as example.com"):
        domain_name(value)


@pytest.mark.parametrize(
    ("url", "refusal"),
    [
        ("https://example.com/", None),
        ("https://www.Example.com./menu", None),
        ("http://bücher.example/", None),
        ("https://badexample.com/", ALLOWED),
        ("https://example.com.evil.example/", ALLOWED),
        ("https://bad.example.com/", DENIED),
        ("https://x.bad.example.com/", DENIED),
        ("https://[::1]/", ALLOWED),
        ("not a url", ALLOWED),
    ],
)
def test_a_host_is_fetched_under_an_allowed_domain_and_never_under_a_denied_one(url: str, refusal: str | None) -> None:
    policy = DomainPolicy(
        allowed=(domain_name("example.com"), domain_name("bücher.example")), denied=(domain_name("bad.example.com"),)
    )
    assert policy.refusal(url) == refusal
    assert DomainPolicy().refusal(url) is None
    assert DomainPolicy(denied=("bad.example.com",)).refusal(url) == (DENIED if refusal == DENIED else None)


@pytest.mark.parametrize(
    ("domains", "refusal"),
    [(DomainPolicy(allowed=("bakery.example",)), ALLOWED), (DomainPolicy(denied=("127.0.0.1",)), DENIED)],
)
def test_the_server_refuses_a_page_outside_its_domains_without_a_request(
    tmp_path: Path, domains: DomainPolicy, refusal: str
) -> None:
    audit = AuditLog(tmp_path / "audit.jsonl")
    with serve_routes({"/menu": html_route(PAGE)}) as site:
        results = [
            anyio.run(lambda: _call(_scanner(audit, domains=domains), site.url("/menu"))),
            anyio.run(
                lambda: _call(_scanner(audit, domains=domains, scan=mcp_server.ScanChoice.RENDER), site.url("/menu"))
            ),
        ]
    audit.close()
    assert site.requested() == []
    for result in results:
        assert result.is_error and _text(result).endswith(f"loupe didn't fetch {site.url('/menu')}: {refusal}")
    assert [(line["outcome"], line["error"].endswith(refusal)) for line in _logged(tmp_path / "audit.jsonl")] == [
        ("failed", True)
    ] * 2


def test_a_redirect_to_a_host_outside_the_domains_isnt_followed() -> None:
    with serve_routes({}) as site:
        elsewhere = site.url("/elsewhere").replace("127.0.0.1", "localhost")
        site.routes["/go"] = Route(status=302, headers={"location": elsewhere})
        site.routes["/elsewhere"] = html_route(PAGE)
        result = anyio.run(lambda: _call(_scanner(domains=DomainPolicy(allowed=("127.0.0.1",))), site.url("/go")))
    assert result.is_error and _text(result).endswith(
        f"loupe couldn't scan {site.url('/go')}: it redirects to a host this server wasn't told to fetch, or was told "
        "not to (--allow-domain, --deny-domain)"
    )
    assert site.requested() == ["/robots.txt", "/go"]


def test_the_proxy_refuses_a_call_naming_a_page_outside_its_domains_and_lets_one_naming_none_through(
    tmp_path: Path,
) -> None:
    audit = AuditLog(tmp_path / "audit.jsonl")
    settings = ServerSettings(domains=DomainPolicy(allowed=("bakery.example",)))

    async def run() -> list[CallToolResult]:
        async with Client(fake_upstream.build()) as upstream:
            proxy = build_proxy_server(upstream, settings, audit=audit, on_note=lambda note: None)
            async with Client(proxy) as client:
                return [
                    await client.call_tool("page_html", {"url": "https://cafe.example/"}),
                    await client.call_tool("page_html", {"url": "https://www.bakery.example/"}),
                    await client.call_tool("status", {}),
                ]

    elsewhere, allowed, status = anyio.run(run)
    audit.close()
    assert elsewhere.is_error and _text(elsewhere) == f"loupe didn't call page_html: {ALLOWED}"
    assert not allowed.is_error and not status.is_error
    lines = _logged(tmp_path / "audit.jsonl")
    assert [(line["url"], line["outcome"]) for line in lines][0] == ("https://cafe.example/", "failed")
    assert len(lines) == 3


def test_loupe_mcp_reads_the_domains(capsys: pytest.CaptureFixture[str]) -> None:
    parser = mcp_server._build_parser()
    arguments = parser.parse_args(
        ["--allow-domain", "Bakery.Example", "--allow-domain", "cafe.example", "--deny-domain", "x.bakery.example"]
    )
    assert (arguments.allow_domain, arguments.deny_domain) == (["bakery.example", "cafe.example"], ["x.bakery.example"])
    assert (parser.parse_args([]).allow_domain, parser.parse_args([]).deny_domain) == ([], [])
    with pytest.raises(SystemExit) as refused:
        parser.parse_args(["--deny-domain", "https://bakery.example/"])
    assert refused.value.code == 2
    assert "isn't a domain such as example.com" in capsys.readouterr().err


def test_loupe_mcp_hands_the_domains_to_the_server_and_the_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[ServerSettings] = []

    def build(scanner: PageScanner, *, audit_summary: bool = False) -> _Started:
        built.append(scanner.settings)
        return _Started()

    def proxy(command: str, settings: ServerSettings, **options: object) -> int:
        built.append(settings)
        return 0

    monkeypatch.setattr(mcp_server, "build_server", build)
    monkeypatch.setattr(mcp_proxy, "run_proxy", proxy)
    domains = ["--allow-domain", "bakery.example", "--deny-domain", "x.bakery.example"]
    assert mcp_server.main(["--backend", "local", *domains]) == 0
    assert mcp_server.main(["--upstream", "true", *domains]) == 0
    assert [settings.domains for settings in built] == [DomainPolicy(("bakery.example",), ("x.bakery.example",))] * 2
