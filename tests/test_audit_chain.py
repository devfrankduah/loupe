"""The audit log's chain: each line names the one before it, and loupe log verify finds any line out of place."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import pytest

from loupe_scan.audit import (
    CHAIN_START,
    EXIT_BROKEN,
    EXIT_OK,
    EXIT_USAGE,
    FORMAT_VERSION,
    AuditLog,
    log_main,
    verify_chain,
)

NOON = datetime(2026, 12, 8, 12, 0, 0, 250_000, tzinfo=timezone.utc)
SOURCE = Path(__file__).resolve().parents[1] / "src"


def _digest(line: bytes) -> str:
    return hashlib.sha256(line).hexdigest()


def _write(path: Path, calls: range, **options: int) -> AuditLog:
    log = AuditLog(path, clock=lambda: NOON, **options)
    for call in calls:
        log.write({"tool": "fetch_page", "url": f"https://bakery.example/{call}", "call": call})
    log.close()
    return log


def _raw(path: Path) -> list[bytes]:
    return path.read_bytes().splitlines()


def _problems(path: Path, head: str | None = None) -> list[str]:
    return [problem.removeprefix(f"{path}") for problem in verify_chain(path, head=head).problems]


def test_each_line_names_its_number_and_the_hash_of_the_line_before(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    _write(path, range(3))
    lines = _raw(path)
    records = [json.loads(line) for line in lines]
    assert [list(record)[:4] for record in records] == [["time", "format_version", "seq", "prev"]] * 3
    assert [record["seq"] for record in records] == [1, 2, 3]
    assert [record["prev"] for record in records] == [CHAIN_START, _digest(lines[0]), _digest(lines[1])]
    check = verify_chain(path)
    assert (check.lines, check.records, check.problems, check.last_digest) == (3, 3, [], _digest(lines[2]))


def test_the_chain_runs_on_across_rotation_and_reports_what_was_rotated_out(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    # Two lines to a file.
    log = _write(path, range(7), max_bytes=400, keep=2)
    files = [log.rotated(2), log.rotated(1), path]
    assert all(each.exists() for each in files) and not log.rotated(3).exists()
    last_rotated = _raw(log.rotated(1))[-1]
    assert json.loads(_raw(path)[0])["prev"] == _digest(last_rotated)
    check = verify_chain(path)
    assert check.files == files and check.problems == []
    assert check.first is not None and check.first > 1
    assert check.records == 7 - check.first + 1
    assert f"The oldest record kept is record {check.first}: those before it were rotated out." in _text(path)


def _text(path: Path, *extra: str) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "loupe_scan", "log", "verify", str(path), *extra],
        capture_output=True,
        text=True,
        env={"PYTHONPATH": str(SOURCE)},
        check=False,
    )
    return result.stdout + result.stderr


def _edit(path: Path, change: Callable[[list[bytes]], list[bytes]]) -> None:
    path.write_bytes(b"".join(line + b"\n" for line in change(_raw(path))))


def _changed_verdict(lines: list[bytes]) -> list[bytes]:
    lines[2] = lines[2].replace(b'"call":2', b'"call":9')
    return lines


@pytest.mark.parametrize(
    ("change", "problems"),
    [
        (
            _changed_verdict,
            [
                ":4: holds another hash for the line before it, so {path}:3 was changed after loupe wrote it, or this line's prev was"
            ],
        ),
        (
            lambda lines: lines[:2] + lines[3:],
            [":3: is record 4 and follows record 2 at {path}:2, so record 3 is missing"],
        ),
        (
            lambda lines: lines[:1] + lines[4:],
            [":2: is record 5 and follows record 1 at {path}:1, so records 2 to 4 are missing"],
        ),
        (
            lambda lines: [lines[0], lines[2], lines[1], *lines[3:]],
            [
                ":2: is record 3 and follows record 1 at {path}:1, so record 2 is missing",
                ":3: is record 2, out of order after record 3 at {path}:2",
                ":4: is record 4 and follows record 2 at {path}:3, so record 3 is missing",
            ],
        ),
        (
            lambda lines: [*lines[:3], lines[2], *lines[3:]],
            [":4: is record 3, out of order after record 3 at {path}:3"],
        ),
        (
            lambda lines: [*lines[:2], b"not a record", *lines[2:]],
            [":3: isn't a record loupe writes", ":4: doesn't follow the line before it, at {path}:3"],
        ),
        (
            lambda lines: [
                *lines[:2],
                json.dumps(
                    {
                        "time": "2026-12-08T12:00:00Z",
                        "format_version": FORMAT_VERSION,
                        "tool": "fetch_page",
                        "url": "",
                        "backend": "local",
                        "verdict": "no-text",
                        "outcome": "unchanged",
                    }
                ).encode(),
                *lines[2:],
            ],
            [
                ":3: has no place in the chain, so it was added after loupe wrote it",
                ":4: doesn't follow the line before it, at {path}:3",
            ],
        ),
        (lambda lines: lines + lines, [":7: starts a chain of its own, so it doesn't follow {path}:6"]),
        # A line that isn't loupe's at the start is no older record, which would go unchecked.
        (
            lambda lines: [b'{"note": "added"}', *lines],
            [":1: isn't a record loupe writes", ":2: starts a chain of its own, so it doesn't follow {path}:1"],
        ),
        (
            lambda lines: [*lines[:2], re.sub(rb'"prev":"[0-9a-f]+"', b'"prev":"x"', lines[2]), *lines[3:]],
            [":3: isn't a record loupe writes", ":4: doesn't follow the line before it, at {path}:3"],
        ),
    ],
    ids=[
        "edited",
        "deleted",
        "three-deleted",
        "swapped",
        "copied",
        "garbage",
        "unchained-inserted",
        "two-chains",
        "junk-at-start",
        "bad-prev",
    ],
)
def test_loupe_log_verify_names_each_line_out_of_place(
    tmp_path: Path, change: Callable[[list[bytes]], list[bytes]], problems: list[str]
) -> None:
    path = tmp_path / "audit.jsonl"
    _write(path, range(6))
    assert _problems(path) == []
    _edit(path, change)
    assert _problems(path) == [problem.format(path=path) for problem in problems]
    text = _text(path)
    assert f"Found {len(problems)} line{'' if len(problems) == 1 else 's'} out of place." in text
    assert log_main(["verify", str(path)]) == EXIT_BROKEN


def test_lines_deleted_from_the_end_show_only_against_the_hash_kept_from_before(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    _write(path, range(4))
    head = verify_chain(path).last_digest
    assert head is not None and f"The last line's hash is {head}." in _text(path)
    _write(path, range(4, 6))
    assert _problems(path, head) == []
    assert log_main(["verify", "--head", head.upper(), str(path)]) == EXIT_OK
    _edit(path, lambda lines: lines[:3])
    assert _problems(path) == []
    assert _problems(path, head) == [
        f": no line has the hash {head}, so lines from the end were deleted, or the log was replaced"
    ]
    # A log written anew from the start doesn't hold it either.
    path.unlink()
    _write(path, range(10, 16))
    assert len(_problems(path, head)) == 1
    assert log_main(["verify", "--head", head.upper(), str(path)]) == EXIT_BROKEN


def test_a_log_begun_before_loupe_chained_it_is_checked_from_its_first_chained_line(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    old = json.dumps(
        {
            "time": "2026-12-01T12:00:00Z",
            "format_version": FORMAT_VERSION,
            "tool": "fetch_page",
            "url": "",
            "backend": "local",
            "verdict": "no-text",
            "outcome": "unchanged",
        }
    )
    path.write_text(f"{old}\n{old}\n", encoding="utf-8")
    _write(path, range(2))
    first = json.loads(_raw(path)[2])
    assert (first["seq"], first["prev"]) == (1, _digest(old.encode()))
    check = verify_chain(path)
    assert (check.unchained, check.records, check.problems) == (2, 2, [])
    assert "The first 2 were written before loupe chained its log" in _text(path)


def test_a_line_cut_short_is_ended_before_the_next_and_is_the_only_line_out_of_place(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    _write(path, range(2))
    with path.open("ab") as file:
        file.write(b'{"time":"2026-12-08T12:00')
    _write(path, range(2, 3))
    lines = _raw(path)
    assert len(lines) == 4 and json.loads(lines[3])["prev"] == _digest(lines[2])
    assert _problems(path) == [":3: isn't a record loupe writes"]


def test_a_line_cut_short_just_before_rotation_leaves_the_new_file_starting_with_a_record(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    _write(path, range(2), max_bytes=400)
    with path.open("ab") as file:
        file.write(b'{"time":"2026-12-08T12:00')
    log = _write(path, range(2, 3), max_bytes=400)
    assert path.read_bytes().startswith(b'{"time"')
    assert json.loads(_raw(path)[0])["prev"] == _digest(_raw(log.rotated(1))[-1])
    # The cut line is the only one out of place, at the end of the rotated file.
    assert _problems(path) == [".1:3: isn't a record loupe writes"]


def test_a_line_another_server_adds_as_this_one_rotates_stays_in_the_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, clock=lambda: NOON, max_bytes=400)
    for call in range(2):
        log.write({"call": call})
    real_replace = os.replace

    def another_writes_first(source: Path, destination: Path) -> None:
        real_replace(source, destination)
        if Path(destination) == log.rotated(1):
            monkeypatch.setattr(os, "replace", real_replace)
            other = AuditLog(path, clock=lambda: NOON)
            other.write({"call": "other"})
            other.close()

    monkeypatch.setattr(os, "replace", another_writes_first)
    log.write({"call": 2})
    log.close()
    assert [json.loads(line)["call"] for line in _raw(path)] == ["other", 2]
    assert verify_chain(path).problems == []


def test_servers_sharing_a_rotating_log_keep_one_chain(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    logs = [AuditLog(path, clock=lambda: NOON, max_bytes=600, keep=20) for _ in range(3)]
    for call in range(12):
        logs[call % 3].write({"call": call})
    for log in logs:
        log.close()
    check = verify_chain(path)
    assert len(check.files) > 2 and (check.records, check.first, check.problems) == (12, 1, [])


_WRITER = """
import sys
from pathlib import Path
from loupe_scan.audit import AuditLog
log = AuditLog(Path(sys.argv[1]), max_bytes=4_000, keep=100)
for call in range(40):
    log.write({"writer": sys.argv[2], "call": call})
log.close()
"""


def test_processes_writing_at_once_keep_one_chain(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    writers = [
        subprocess.Popen([sys.executable, "-c", _WRITER, str(path), str(number)], env={"PYTHONPATH": str(SOURCE)})
        for number in range(4)
    ]
    assert [writer.wait(timeout=60) for writer in writers] == [0] * 4
    check = verify_chain(path)
    assert (check.records, check.first, check.problems) == (160, 1, [])


def test_loupe_log_verify_says_when_the_chain_holds_and_refuses_what_it_cant_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "audit.jsonl"
    _write(path, range(2))
    assert log_main(["verify", str(path)]) == EXIT_OK
    assert "The chain holds: no line was changed, deleted or moved after loupe wrote it." in capsys.readouterr().out
    assert log_main(["verify", str(tmp_path / "missing.jsonl")]) == EXIT_USAGE
    assert "can't read the audit log" in capsys.readouterr().err
    with pytest.raises(SystemExit) as refused:
        log_main(["verify", "--head", "abc", str(path)])
    assert refused.value.code == EXIT_USAGE
    assert "isn't a SHA-256 hash of 64 hexadecimal digits" in capsys.readouterr().err
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    assert log_main(["verify", str(empty)]) == EXIT_OK
    assert capsys.readouterr().out == f"{empty} has no lines to check.\n"
