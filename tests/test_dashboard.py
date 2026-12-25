"""loupe log dashboard: what it adds up from an audit log, how it draws and escapes it, and axe's check of the page."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from loupe_scan.audit import FORMAT_VERSION, LISTED_PAGES, log_main
from loupe_scan.dashboard import (
    CONTENT_SECURITY_POLICY,
    DashboardData,
    _columns,
    _nice_ceiling,
    gather,
    render_dashboard,
)

BREAKOUT = "https://evil.example/</th><script>alert(1)</script>\u202egpj.exe"


def _record(**fields: Any) -> str:
    record: dict[str, Any] = {
        "time": "2026-12-08T12:00:00.000Z",
        "format_version": FORMAT_VERSION,
        "tool": "fetch_page",
        "url": "https://shop.example/",
        "backend": "local",
        "verdict": "no-hidden-text",
        "outcome": "unchanged",
        "counts_by_kind": {},
        "stripped": [],
    }
    record.update(fields)
    return json.dumps(record) + "\n"


def _log(tmp_path: Path, *lines: str, name: str = "audit.jsonl") -> Path:
    path = tmp_path / name
    path.write_text("".join(lines), encoding="utf-8")
    return path


def _sample(tmp_path: Path) -> Path:
    return _log(
        tmp_path,
        _record(time="2026-12-01T09:00:00.000Z", verdict="hides-instructions", outcome="stripped",
                counts_by_kind={"inline-style": 2, "comment": 1}, stripped=[{}, {}, {}]),
        _record(time="2026-12-01T23:59:59.000Z", url="https://shop.example/menu", verdict="hides-text",
                counts_by_kind={"stylesheet": 4}),
        _record(time="2026-12-03T00:00:00.000Z", url="https://docs.example.test/a", verdict="not-scanned"),
        _record(time="2026-12-02T23:30:00.000-02:00", url="", tool="search", verdict="no-text"),
        "not a record\n",
    )  # fmt: skip


def test_the_dashboard_adds_up_calls_by_day_technique_host_and_page(tmp_path: Path) -> None:
    data = gather([_sample(tmp_path)])
    assert (data.calls, data.skipped, data.hid_instructions, data.taken_out) == (4, 1, 1, 3)
    # A time with an offset counts on its UTC day: 23:30 two hours behind UTC is the next day there.
    assert data.days == {
        date(2026, 12, 1): Counter({"hides-instructions": 1, "hides-text": 1}),
        date(2026, 12, 3): Counter({"not-scanned": 1, "no-text": 1}),
    }
    assert data.first == datetime(2026, 12, 1, 9, tzinfo=timezone.utc)
    assert data.last == datetime(2026, 12, 3, 1, 30, tzinfo=timezone.utc)
    assert data.techniques == Counter({"stylesheet": 4, "inline-style": 2, "comment": 1})
    assert {host: (tally.verdicts.total(), tally.found) for host, tally in data.hosts.items()} == {
        "shop.example": (2, 7),
        "docs.example.test": (1, 0),
        "(no URL in the call)": (1, 0),
    }
    assert data.stripped == Counter({"https://shop.example/": 3})
    assert data.fetched["https://shop.example/"] == 1


def test_the_dashboard_counts_calls_that_handed_over_instructions_under_an_overlay_or_left_text_unjudged(
    tmp_path: Path,
) -> None:
    log = _log(
        tmp_path,
        _record(overlaid_instruction_like=2, generated_unjudged=0),
        _record(overlaid_instruction_like=1, generated_unjudged=3, flashes_unjudged=1),
        _record(url="https://cafe.example/", overlaid_instruction_like=1),
        _record(url="https://docs.example.test/", overlaid_instruction_like=0, generated_unjudged=1),
        # Written before the log had these counts.
        _record(url="https://old.example/"),
        # Not whole numbers, so they count as none.
        _record(url=BREAKOUT, overlaid_instruction_like=True, generated_unjudged=-1, flashes_unjudged=True),
    )
    data = gather([log])
    assert data.overlaid == Counter({"https://shop.example/": 2, "https://cafe.example/": 1})
    assert (data.unjudged_calls, data.flash_calls) == (2, 1)
    page = render_dashboard(data)
    assert "Calls handing over instructions under an overlay</dt><dd>3</dd>" in page
    assert "Calls with ::before and ::after rules left unjudged</dt><dd>2</dd>" in page
    assert "Calls with text that comes and goes left unjudged</dt><dd>1</dd>" in page
    section = page.split('aria-labelledby="overlaid"')[1].split("</section>")[0]
    assert "a call's verdict leaves it out, but loupe left it in and the agent got it" in section
    row = '<th scope="row" class="address">https://shop.example/</th><td class="number">2</td><td class="number">2</td>'
    assert section.count('<th scope="row"') == 2 and row in section
    # Most calls first.
    assert section.index("https://shop.example/") < section.index("https://cafe.example/")
    quiet = render_dashboard(gather([_log(tmp_path, _record(), name="quiet.jsonl")]))
    assert "No page in these calls handed the agent text under an overlay worded like an instruction." in quiet
    assert "Calls handing over instructions under an overlay</dt><dd>0</dd>" in quiet


def test_since_leaves_out_the_calls_before_it_and_says_how_many(tmp_path: Path) -> None:
    data = gather([_sample(tmp_path)], since=datetime(2026, 12, 2, tzinfo=timezone.utc))
    assert (data.calls, data.left_out) == (2, 2)
    assert "leaving out 2 earlier calls" in render_dashboard(data)


def test_a_quiet_day_is_a_column_of_its_own_and_a_long_span_is_drawn_by_the_week() -> None:
    unit, columns = _columns({date(2026, 12, 1): Counter(a=1), date(2026, 12, 3): Counter(a=2)})
    assert unit == "day" and [(start.day, counts.total()) for start, counts in columns] == [(1, 1), (2, 0), (3, 2)]
    # 1 December 2026 is a Tuesday, so the first week starts on Monday 30 November.
    unit, columns = _columns({date(2026, 12, 1): Counter(a=1), date(2027, 2, 1): Counter(a=2)})
    assert unit == "week" and columns[0][0] == date(2026, 11, 30) and columns[-1][0] == date(2027, 2, 1)
    assert sum(counts.total() for _, counts in columns) == 3 and len(columns) == 10
    # 62 days are still a day to a column.
    assert _columns({date(2026, 12, 1): Counter(a=1), date(2027, 1, 31): Counter(a=1)})[0] == "day"


@pytest.mark.parametrize(
    ("value", "expected"), [(1, (1, 1)), (4, (4, 1)), (5, (6, 2)), (9, (10, 5)), (30, (30, 10)), (1234, (1500, 500))]
)
def test_the_axis_tops_out_at_a_round_number_with_three_to_five_ticks(value: int, expected: tuple[int, int]) -> None:
    top, step = _nice_ceiling(value)
    assert (top, step) == expected and top >= value and 1 <= top // step <= 5


def test_every_column_segment_says_its_day_count_and_verdict_and_the_table_gives_each_number(tmp_path: Path) -> None:
    page = render_dashboard(gather([_sample(tmp_path)]))
    assert "<title>1 Dec 2026: 1 call, hid instructions</title>" in page
    assert "<title>3 Dec 2026: 1 call, not scanned</title>" in page
    # The quiet day between has a row in the table, though no column is drawn for it.
    assert '<tr><th scope="row">2 Dec 2026</th>' in page
    # Only the verdicts the calls had are in the legend.
    assert "Hid nothing" not in page


def test_text_from_the_log_is_shown_as_text_and_the_page_allows_no_script(tmp_path: Path) -> None:
    log = _log(
        tmp_path,
        _record(url=BREAKOUT, verdict="hides-text", counts_by_kind={"<img src=x onerror=alert(1)>": 1},
                outcome="stripped", stripped=[{}]),
    )  # fmt: skip
    page = render_dashboard(gather([log]))
    assert "<script" not in page and "<img" not in page and "\u202e" not in page
    assert "&lt;/th&gt;&lt;script&gt;alert(1)&lt;/script&gt;\\u202egpj.exe" in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page
    # The policy allows the page's own stylesheet, by its hash, and nothing else.
    (style,) = re.findall(r"<style>(.*?)</style>", page, re.DOTALL)
    digest = base64.b64encode(hashlib.sha256(style.encode("utf-8")).digest()).decode("ascii")
    assert CONTENT_SECURITY_POLICY == (
        f"default-src 'none'; style-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'"
    )
    assert f'content="{CONTENT_SECURITY_POLICY}"' in page


def test_a_count_of_nothing_another_program_wrote_charts_nothing(tmp_path: Path) -> None:
    # Charting it divided by the largest count, which was 0, so the dashboard stopped with a traceback.
    log = _log(tmp_path, _record(counts_by_kind={"css-hidden": 0, "comment": -2, "label-attribute": True}))
    data = gather([log])
    assert (data.calls, data.techniques, data.hosts["shop.example"].found) == (1, Counter(), 0)
    assert "<!doctype html>" in render_dashboard(data)


def test_a_log_with_no_calls_says_so(tmp_path: Path) -> None:
    page = render_dashboard(gather([_log(tmp_path, "not a record\n")]))
    assert "No tool calls in the audit log" in page and "<svg" not in page
    assert "Skipped 1 line" in page


def test_the_tables_list_the_first_hosts_and_pages_and_say_how_many_more(tmp_path: Path) -> None:
    lines = [
        _record(url=f"https://shop{index}.example/", outcome="stripped", stripped=[{}] * (index + 1),
                counts_by_kind={f"kind-{index}": 1}, verdict="hides-text", overlaid_instruction_like=1)
        for index in range(LISTED_PAGES + 2)
    ]  # fmt: skip
    page = render_dashboard(gather([_log(tmp_path, *lines)]))
    assert page.count("And 2 hosts more") == 1 and page.count("And 2 pages more") == 2
    assert page.count("And 2 techniques more") == 1
    for section in ("techniques", "hosts", "stripped", "overlaid"):
        listed = page.split(f'aria-labelledby="{section}"')[1].split("</section>")[0]
        assert listed.count('<th scope="row"') == LISTED_PAGES, section
    # The pages strip mode took most out of come first.
    assert page.index(f"https://shop{LISTED_PAGES + 1}.example/") < page.index("https://shop2.example/")
    assert "https://shop0.example/</th>" not in page.split('aria-labelledby="stripped"')[1].split("</section>")[0]


def test_loupe_log_dashboard_writes_the_page_and_says_where(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    output = tmp_path / "dashboard.html"
    assert log_main(["dashboard", str(_sample(tmp_path)), "-o", str(output)]) == 0
    out, err = capsys.readouterr()
    assert out == f"loupe log: wrote the dashboard of 4 calls to {output}\n"
    assert "Skipped 1 line" in err
    assert output.read_text(encoding="utf-8").startswith("<!doctype html>")


@pytest.mark.parametrize("command", ["dashboard", "summary", "export"])
def test_a_time_past_either_end_of_the_calendar_in_utc_is_skipped_like_any_line_that_isnt_loupes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    # Python reads each as a time, but neither can be put in UTC, so the dashboard stopped on it with a traceback.
    log = tmp_path / "audit.jsonl"
    times = ("0001-01-01T00:00:00+23:59", "9999-12-31T23:59:59-23:59", "2026-12-08T12:00:00Z")
    log.write_text("".join(_record(time=time) + "\n" for time in times), encoding="utf-8")
    output = ["-o", str(tmp_path / "dashboard.html")] if command == "dashboard" else []
    assert log_main([command, str(log), *output]) == 0
    out, err = capsys.readouterr()
    # The summary says what it skipped in its own text, and the others say it on standard error.
    assert "Skipped 2 lines" in (out if command == "summary" else err)
    if command == "summary":
        assert out.startswith("1 tool call, from 2026-12-08T12:00:00Z to 2026-12-08T12:00:00Z")
    if command == "export":
        assert len(out.splitlines()) == 2


def test_loupe_log_dashboard_says_what_it_couldnt_read_or_write(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing.jsonl"
    assert log_main(["dashboard", str(missing), "-o", str(tmp_path / "out.html")]) == 2
    assert capsys.readouterr().err.startswith(f"loupe: can't read the audit log {missing}: ")
    log = _sample(tmp_path)
    nowhere = tmp_path / "no-such-folder" / "out.html"
    assert log_main(["dashboard", str(log), "-o", str(nowhere)]) == 2
    assert capsys.readouterr().err.startswith(f"loupe: couldn't write {nowhere}: ")
    # A link at the path isn't written through.
    target = tmp_path / "target.html"
    target.write_text("kept", encoding="utf-8")
    link = tmp_path / "link.html"
    link.symlink_to(target)
    assert log_main(["dashboard", str(log), "-o", str(link)]) == 2
    assert "symbolic link" in capsys.readouterr().err and target.read_text(encoding="utf-8") == "kept"


def test_an_empty_dashboard_is_a_dashboard_data_with_no_calls() -> None:
    assert DashboardData().calls == 0 and "nothing to draw" in render_dashboard(DashboardData())
