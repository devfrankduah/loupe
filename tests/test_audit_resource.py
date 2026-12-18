"""loupe mcp --audit-resource: the audit log's summary as an MCP resource, on loupe's own server and under --upstream."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import anyio
import pytest

pytest.importorskip("mcp")

from mcp import MCPError  # noqa: E402
from mcp.client import Client  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.types import TextResourceContents  # noqa: E402

from loupe_scan import audit, cli, mcp_proxy, mcp_server  # noqa: E402
from loupe_scan.audit import AUDIT_SUMMARY_URI, AuditLog  # noqa: E402
from loupe_scan.mcp_proxy import build_proxy_server  # noqa: E402
from loupe_scan.mcp_server import PageScanner, ServerSettings, build_server  # noqa: E402

from . import fake_upstream  # noqa: E402


def _record(
    url: str, verdict: str, *, kinds: dict[str, int] | None = None, stripped: int = 0, overlaid: int = 0
) -> dict[str, object]:
    return {
        "overlaid_instruction_like": overlaid,
        "time": "2026-12-13T10:00:00Z",
        "tool": "fetch_page",
        "url": url,
        "backend": "local",
        "verdict": verdict,
        "outcome": "stripped" if stripped else "unchanged",
        "counts_by_kind": kinds or {},
        "stripped": [{"kind": "inline-style"}] * stripped,
    }


def _log(path: Path, *records: dict[str, object]) -> AuditLog:
    log = AuditLog(path)
    for record in records:
        log.write(record)
    return log


def _scanner(log: AuditLog | None, **settings: Any) -> PageScanner:
    return PageScanner(
        ServerSettings(allow_private_addresses=True, **settings), environment={}, on_note=lambda _: None, audit=log
    )


def _read(server: MCPServer) -> dict[str, Any]:
    async def read() -> dict[str, Any]:
        async with Client(server) as client:
            (contents,) = (await client.read_resource(AUDIT_SUMMARY_URI)).contents
            assert isinstance(contents, TextResourceContents) and contents.mime_type == "application/json"
            data: dict[str, Any] = json.loads(contents.text)
            return data

    return anyio.run(read)


def _listed(server: MCPServer) -> list[str]:
    async def listing() -> list[str]:
        async with Client(server) as client:
            return [str(resource.uri) for resource in (await client.list_resources()).resources]

    return anyio.run(listing)


def test_the_summary_is_listed_and_read_only_when_the_operator_asks_for_it(tmp_path: Path) -> None:
    log = _log(
        tmp_path / "audit.jsonl",
        _record("https://example.com/a", "no-hidden-text"),
        _record("https://example.com/b?token=hunter2", "hides-instructions", kinds={"comment": 2}, stripped=2),
        _record("https://example.org/", "hides-text", kinds={"inline-style": 1}, stripped=1),
    )
    scanner = _scanner(log)
    assert _listed(build_server(scanner)) == []
    server = build_server(scanner, audit_summary=True)
    assert _listed(server) == [AUDIT_SUMMARY_URI]
    data = _read(server)
    assert data["calls"] == 3
    assert data["verdicts"] == {"no-hidden-text": 1, "hides-instructions": 1, "hides-text": 1}
    assert data["skipped_lines"] == 0
    assert data["hidden_by_technique"] == {"comment": 2, "inline-style": 1}
    assert data["pieces_taken_out"] == 3
    # The log's own redaction holds, as loupe log reads it.
    assert data["pages_hiding_instructions"] == {"https://example.com/b?token=REDACTED": 1}
    assert data["hosts"]["example.com"] == {"calls": 2, "verdicts": {"no-hidden-text": 1, "hides-instructions": 1}}
    assert data["more_hosts"] == 0 and data["more_pages_hiding_instructions"] == 0
    assert "hunter2" not in json.dumps(data) and str(tmp_path) not in json.dumps(data)


def test_its_lists_are_cut_to_the_most_often_fetched_and_count_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit, "RESOURCE_LISTED", 2)
    records = [
        _record(f"https://host{number}.example/", "hides-instructions")
        for number, repeats in enumerate((3, 1, 2))
        for _ in range(repeats)
    ]
    data = json.loads(audit.summary_resource(_log(tmp_path / "audit.jsonl", *records).path))
    assert data["pages_hiding_instructions"] == {"https://host0.example/": 3, "https://host2.example/": 2}
    assert data["more_pages_hiding_instructions"] == 1
    assert list(data["hosts"]) == ["host0.example", "host2.example"] and data["more_hosts"] == 1


def test_its_pages_with_instructions_under_an_overlay_are_cut_the_same_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit, "RESOURCE_LISTED", 2)
    records = [
        _record(f"https://host{number}.example/", "no-hidden-text", overlaid=1)
        for number, repeats in enumerate((1, 3, 2))
        for _ in range(repeats)
    ]
    data = json.loads(audit.summary_resource(_log(tmp_path / "audit.jsonl", *records).path))
    assert data["pages_with_instructions_under_an_overlay"] == {
        "https://host1.example/": 3,
        "https://host2.example/": 2,
    }
    assert data["more_pages_with_instructions_under_an_overlay"] == 1


def test_it_adds_up_the_rotated_files_and_a_log_not_written_yet_adds_up_to_nothing(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, max_bytes=1, keep=3)
    for number in range(3):
        log.write(_record(f"https://example.com/{number}", "no-hidden-text"))
    assert path.with_name("audit.jsonl.1").exists()
    assert json.loads(audit.summary_resource(path))["calls"] == 3
    assert json.loads(audit.summary_resource(tmp_path / "none.jsonl"))["calls"] == 0


def test_a_log_it_cant_read_is_an_error_in_loupes_words(tmp_path: Path) -> None:
    log = _log(tmp_path / "audit.jsonl")
    log.path.unlink()
    log.path.mkdir()

    async def read() -> str:
        async with Client(build_server(_scanner(log), audit_summary=True)) as client:
            with pytest.raises(MCPError) as raised:
                await client.read_resource(AUDIT_SUMMARY_URI)
            return str(raised.value)

    message = anyio.run(read)
    assert "loupe couldn't read its audit log" in message and str(tmp_path) not in message


def test_the_summary_needs_an_audit_log() -> None:
    with pytest.raises(ValueError, match="needs an audit log"):
        build_server(_scanner(None), audit_summary=True)


def test_a_read_counts_toward_the_calls_the_server_takes_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    started = threading.Event()
    summarize = audit.summary_resource

    def slow(path: Path) -> str:
        started.set()
        release.wait(10)
        return summarize(path)

    monkeypatch.setattr(mcp_server, "summary_resource", slow)
    server = build_server(_scanner(_log(tmp_path / "audit.jsonl"), calls_at_once=1), audit_summary=True)

    async def reads() -> str:
        async with Client(server) as client:
            async with anyio.create_task_group() as group:
                group.start_soon(client.read_resource, AUDIT_SUMMARY_URI)
                await anyio.to_thread.run_sync(started.wait, 10)
                with pytest.raises(MCPError) as raised:
                    await client.read_resource(AUDIT_SUMMARY_URI)
                release.set()
            return str(raised.value)

    assert "already handling 1 call, as many as it takes at once" in anyio.run(reads)


def test_the_option_needs_an_audit_log_and_reaches_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    built: list[bool] = []

    class _NoRun:
        def run(self, transport: str) -> None:
            assert transport == "stdio"

    def build(scanner: PageScanner, *, audit_summary: bool = False) -> _NoRun:
        built.append(audit_summary)
        return _NoRun()

    monkeypatch.setattr(mcp_server, "build_server", build)
    assert cli.main(["mcp", "--audit-resource"]) == mcp_server.EXIT_SETUP_FAILED
    assert "--audit-resource only apply with --audit-log" in capsys.readouterr().err
    assert cli.main(["mcp", "--audit-log", str(tmp_path / "audit.jsonl"), "--audit-resource"]) == 0
    assert built == [True]
    assert f"with its summary at {AUDIT_SUMMARY_URI}" in capsys.readouterr().err


def test_the_proxy_offers_the_same_summary_and_nothing_else(tmp_path: Path) -> None:
    log = _log(tmp_path / "audit.jsonl", _record("https://example.com/", "hides-text", stripped=1))

    async def run(summary: Path | None) -> tuple[list[str], dict[str, Any] | None, str | None]:
        async with Client(fake_upstream.build()) as upstream:
            proxy = build_proxy_server(
                upstream, ServerSettings(), audit=log, on_note=lambda _: None, audit_summary=summary
            )
            async with Client(proxy) as client:
                if summary is None:
                    with pytest.raises(MCPError):
                        await client.list_resources()
                    return [], None, None
                listed = [str(resource.uri) for resource in (await client.list_resources()).resources]
                (contents,) = (await client.read_resource(AUDIT_SUMMARY_URI)).contents
                assert isinstance(contents, TextResourceContents)
                with pytest.raises(MCPError) as raised:
                    await client.read_resource("loupe://audit/other")
                return listed, json.loads(contents.text), str(raised.value)

    listed, data, refusal = anyio.run(run, log.path)
    assert listed == [AUDIT_SUMMARY_URI]
    assert data is not None and data["calls"] == 1 and data["pieces_taken_out"] == 1
    assert refusal is not None and "loupe offers no resource at that URI" in refusal
    assert anyio.run(run, None) == ([], None, None)


def test_the_proxy_counts_a_read_toward_its_calls_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    started = threading.Event()
    summarize = audit.summary_resource

    def slow(path: Path) -> str:
        started.set()
        release.wait(10)
        return summarize(path)

    monkeypatch.setattr(mcp_proxy, "summary_resource", slow)
    log = _log(tmp_path / "audit.jsonl")

    async def reads() -> str:
        async with Client(fake_upstream.build()) as upstream:
            settings = ServerSettings(calls_at_once=1)
            proxy = build_proxy_server(upstream, settings, audit=log, on_note=lambda _: None, audit_summary=log.path)
            async with Client(proxy) as client:
                async with anyio.create_task_group() as group:
                    group.start_soon(client.read_resource, AUDIT_SUMMARY_URI)
                    await anyio.to_thread.run_sync(started.wait, 10)
                    with pytest.raises(MCPError) as raised:
                        await client.read_resource(AUDIT_SUMMARY_URI)
                    release.set()
                return str(raised.value)

    assert "already handling 1 call, as many as it takes at once" in anyio.run(reads)
