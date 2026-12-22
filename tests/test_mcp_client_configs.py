"""The MCP client configurations the docs show: each reads as its client reads it, and loupe's server takes its
arguments, as far as the moment it would start serving."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path, PureWindowsPath

import pytest

pytest.importorskip("mcp")

from loupe_scan import mcp_proxy, mcp_server  # noqa: E402
from loupe_scan.mcp_server import PageScanner, ServerSettings  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
GUIDES = ("docs/mcp.md", "docs/integrations/mcp-clients.md", "docs/getting-started.md")
FENCE = re.compile(r"^```(\w*)\n(.*?)^```$", re.MULTILINE | re.DOTALL)
INLINE = re.compile(r"`([^`\n]+)`")
# claude mcp add's options that take a value, as Claude Code's MCP documentation gives them.
ADD_OPTIONS = frozenset({"--transport", "--scope", "--env"})
SCOPES = frozenset({"local", "project", "user"})
# How the docs write the path to loupe, which a reader replaces with their own.
LOUPE_COMMANDS = ("/path/to/loupe-env/bin/loupe", "~/loupe-env/bin/loupe", "$(command -v loupe)")


def _fenced(*languages: str) -> list[tuple[str, str]]:
    return [
        (guide, match.group(2))
        for guide in GUIDES
        for match in FENCE.finditer((ROOT / guide).read_text(encoding="utf-8"))
        if match.group(1) in languages
    ]


JSON_CONFIGS = [(guide, block) for guide, block in _fenced("json") if '"mcpServers"' in block]
ADD_COMMANDS = [
    (guide, line)
    for guide, block in _fenced("", "bash", "sh")
    for line in block.splitlines()
    if line.startswith("claude mcp add ")
]
# The pieces of a configuration docs/mcp.md writes in its text: a JSON member or two, or array items.
JSON_PIECES = [piece for piece in INLINE.findall((ROOT / "docs/mcp.md").read_text(encoding="utf-8")) if piece[0] == '"']


class _Started:
    """Stands in for the server loupe mcp builds, and returns at once instead of serving."""

    def run(self, transport: str) -> None:
        pass


def _starts(arguments: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ServerSettings:
    """The settings loupe mcp starts with on arguments, a path the docs write standing for one in tmp_path."""
    started: list[ServerSettings] = []

    def build(scanner: PageScanner, *, audit_summary: bool = False) -> _Started:
        started.append(scanner.settings)
        return _Started()

    def proxy(command: str, settings: ServerSettings, **options: object) -> int:
        started.append(settings)
        return 0

    monkeypatch.setattr(mcp_server, "build_server", build)
    monkeypatch.setattr(mcp_proxy, "run_proxy", proxy)
    monkeypatch.delenv("BRIGHTDATA_API_TOKEN", raising=False)
    monkeypatch.delenv("BRIGHTDATA_BROWSER_WSS", raising=False)
    given = [str(tmp_path / Path(argument).name) if argument[0] in "/~" else argument for argument in arguments]
    assert mcp_server.main(given) == 0
    (settings,) = started
    return settings


def _is_loupe(command: str) -> bool:
    return command in LOUPE_COMMANDS or PureWindowsPath(command).name == "loupe.exe"


def test_the_docs_show_the_configurations_this_file_reads() -> None:
    assert [guide for guide, _ in JSON_CONFIGS] == ["docs/mcp.md", "docs/mcp.md"]
    assert sorted(guide for guide, _ in ADD_COMMANDS) == [
        "docs/getting-started.md",
        "docs/getting-started.md",
        "docs/getting-started.md",
        "docs/getting-started.md",
        "docs/integrations/mcp-clients.md",
        "docs/mcp.md",
    ]
    assert len(JSON_PIECES) == 4


@pytest.mark.parametrize(
    ("guide", "block"), JSON_CONFIGS, ids=[f"{guide} {n}" for n, (guide, _) in enumerate(JSON_CONFIGS)]
)
def test_an_mcp_servers_entry_reads_as_json_and_starts_loupe(
    guide: str, block: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = json.loads(block)
    assert list(config) == ["mcpServers"]
    for entry in config["mcpServers"].values():
        assert set(entry) <= {"command", "args", "env"}
        assert _is_loupe(entry["command"])
        assert isinstance(entry["args"], list) and all(isinstance(argument, str) for argument in entry["args"])
        assert entry["args"][0] == "mcp"
        environment = entry.get("env", {})
        assert all(isinstance(name, str) and isinstance(value, str) for name, value in environment.items())
        _starts(entry["args"][1:], tmp_path, monkeypatch)


@pytest.mark.parametrize(
    ("guide", "command"),
    ADD_COMMANDS,
    ids=[f"{guide} {n}" for n, (guide, _) in enumerate(ADD_COMMANDS)],
)
def test_an_mcp_add_command_reads_as_its_client_reads_it_and_starts_loupe(
    guide: str, command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    words = shlex.split(command)
    # Claude Code's options come before the server's name, and everything after -- starts the server.
    split = words.index("--")
    options, name, server = words[3 : split - 1], words[split - 1], words[split + 1 :]
    assert name == "loupe"
    pairs = dict(zip(options[::2], options[1::2], strict=True))
    assert set(pairs) <= ADD_OPTIONS
    assert pairs["--transport"] == "stdio"
    assert pairs.get("--scope", "local") in SCOPES
    # A name straight after --env is read as another variable.
    assert options[-2] != "--env"
    assert _is_loupe(server[0]) and server[1] == "mcp"
    _starts(server[2:], tmp_path, monkeypatch)


@pytest.mark.parametrize("piece", JSON_PIECES)
def test_a_piece_of_a_configuration_in_the_text_reads_as_json(
    piece: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    try:
        members = json.loads("{" + piece + "}")
    except json.JSONDecodeError:
        items = json.loads("[" + piece + "]")
        assert all(isinstance(item, str) for item in items)
        _starts(items, tmp_path, monkeypatch)
        return
    for name, value in members.items():
        if name == "command":
            assert _is_loupe(value)
        else:
            assert name == "env"
            assert all(isinstance(variable, str) and isinstance(setting, str) for variable, setting in value.items())
