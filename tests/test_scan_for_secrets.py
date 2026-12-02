"""scripts/scan_for_secrets.py: a planted credential or private detail is caught, said where it is, and never printed."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
# Made up for these tests, and shaped like the real ones.
TOKEN = "planted-token-5f1e9c0a7b3d"
ENDPOINT = "wss://brd-customer-hl_planted01-zone-zq7:planted-password-77@brd.planted.example:9222"
PRIVATE = "planted.person@example.com"
HOME = "/home/planted-user"
PLANTED = (
    TOKEN,
    ENDPOINT,
    "brd-customer-hl_planted01-zone-zq7",
    "planted-password-77",
    "brd.planted.example",
    "hl_planted01",
    "zq7",
    PRIVATE,
    HOME,
)
CSRF = "a8f3k2m9q7x1"


def _scanner() -> ModuleType:
    spec = importlib.util.spec_from_file_location("scan_for_secrets", ROOT / "scripts" / "scan_for_secrets.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Its dataclass looks its module up by name.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def scanner(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.setenv("BRIGHTDATA_API_TOKEN", TOKEN)
    monkeypatch.setenv("BRIGHTDATA_BROWSER_WSS", ENDPOINT)
    monkeypatch.setenv("LOUPE_PRIVATE_STRINGS", f"\n{PRIVATE}\n\n")
    monkeypatch.setenv("HOME", HOME)
    return _scanner()


def _scan(
    scanner: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str], diff: str, *results: list[dict[str, Any]]
) -> tuple[int, str]:
    """Run the scanner on a diff and results files, and check it printed none of the planted values and wrote nothing."""
    (tmp_path / "outgoing.diff").write_text(diff, encoding="utf-8")
    names = []
    for number, pages in enumerate(results):
        (tmp_path / f"results-{number}.json").write_text(json.dumps(pages), encoding="utf-8")
        names.append(str(tmp_path / f"results-{number}.json"))
    before = sorted(tmp_path.iterdir())
    code = scanner.main([str(tmp_path / "outgoing.diff"), *names])
    printed = capsys.readouterr()
    for value in PLANTED:
        assert value not in printed.out + printed.err, value
    assert sorted(tmp_path.iterdir()) == before
    return code, printed.out


def _meta(value: str) -> list[dict[str, Any]]:
    return [
        {"url": "https://bakery.example/", "findings": [{"kind": "meta", "detail": "name=csrf-token", "text": value}]}
    ]


@pytest.mark.parametrize(
    ("line", "where"),
    [
        (f"+API_TOKEN = '{TOKEN}'", "BRIGHTDATA_API_TOKEN"),
        (f"+endpoint: {ENDPOINT}", "a piece of BRIGHTDATA_BROWSER_WSS"),
        ("+password planted-password-77", "a piece of BRIGHTDATA_BROWSER_WSS"),
        ("+host brd.planted.example", "a piece of BRIGHTDATA_BROWSER_WSS"),
        ("+customer hl_planted01", "a piece of BRIGHTDATA_BROWSER_WSS"),
        ("+zone zq7", "a piece of BRIGHTDATA_BROWSER_WSS"),
        (f"+mail {PRIVATE}", "a value from LOUPE_PRIVATE_STRINGS"),
        (f"+source {HOME}/loupe/.env", "the home directory's path"),
    ],
    ids=["token", "endpoint", "password", "host", "customer-id", "zone", "private-string", "home"],
)
def test_a_planted_value_is_caught_by_its_line_and_never_printed(
    scanner: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str], line: str, where: str
) -> None:
    code, out = _scan(scanner, tmp_path, capsys, f"+Fresh bread every morning.\n{line}\n")
    assert code == 1
    assert f"hit: {where} on line 2 of {tmp_path / 'outgoing.diff'}" in out.splitlines()


def test_a_clean_diff_passes(scanner: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out = _scan(scanner, tmp_path, capsys, "+Fresh bread every morning, planted in the zone.\n")
    assert code == 0
    assert "hits: 0" in out.splitlines()
    assert "values checked: 9; diff bytes: 49; results files: 0" in out.splitlines()


def test_a_short_piece_counts_only_as_a_whole_word(
    scanner: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _scan(scanner, tmp_path, capsys, "+zq7x and xzq7 and zq7_1\n")[0] == 0
    assert _scan(scanner, tmp_path, capsys, "+zone (zq7) here\n")[0] == 1


def test_a_results_file_is_checked_for_planted_values_and_per_request_meta(
    scanner: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    removed = _meta("[per-request value removed]")
    code, out = _scan(scanner, tmp_path, capsys, "+ok\n", removed)
    assert code == 0
    assert "meta findings checked: 1, per-request values already removed: 1" in out.splitlines()

    code, out = _scan(scanner, tmp_path, capsys, "+ok\n", _meta(CSRF))
    assert code == 1
    assert (
        f"hit: a per-request meta value (csrf-token) on https://bakery.example/ in {tmp_path / 'results-0.json'}" in out
    )
    assert CSRF not in out

    code, out = _scan(scanner, tmp_path, capsys, "+ok\n", _meta(f"contact {PRIVATE}"))
    assert code == 1
    assert f"hit: a value from LOUPE_PRIVATE_STRINGS on line 1 of {tmp_path / 'results-0.json'}" in out


def test_with_nothing_set_it_still_checks_the_home_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("LOUPE_PRIVATE_STRINGS", raising=False)
    monkeypatch.setenv("HOME", HOME)
    code, out = _scan(_scanner(), tmp_path, capsys, f"+{HOME}/notes\n")
    assert code == 1
    assert out.splitlines()[0].startswith("values checked: 1;")


@pytest.mark.parametrize("home", ["/", "/root"])
def test_a_home_that_names_no_one_isnt_looked_for(home: str) -> None:
    assert _scanner().secrets_from({}, home) == []


def test_it_needs_a_diff(scanner: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    assert scanner.main([]) == 2
    assert "usage: scan_for_secrets.py DIFF [RESULTS_JSON ...]" in capsys.readouterr().err
