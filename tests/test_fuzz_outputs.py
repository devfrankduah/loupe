"""Property-based tests, with Hypothesis, of what loupe reads from files and what it writes for people and tools.

What it reads: settings files and audit logs, which a project or another program may have written. What it writes:
the HTML report, SARIF, the Markdown job summary, the terminal's text and the audit log export, each of which carries
text a page chose. As in test_fuzz.py, the CI profile runs a fixed set of examples; for a longer search, run:
pytest tests/test_fuzz_outputs.py --hypothesis-profile=fuzz
"""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup, Tag
from hypothesis import example, given
from hypothesis import strategies as st
from jsonschema import Draft4Validator

from loupe_scan.audit import FORMAT_VERSION, VERDICTS, Tally, export, read_records, summarize, summary_text
from loupe_scan.backend import Backend
from loupe_scan.config import ConfigError, load_config
from loupe_scan.dashboard import gather, render_dashboard
from loupe_scan.html_report import render_html_report
from loupe_scan.report import CheckedFinding, PageReport, render_text, summary_markdown, summary_table
from loupe_scan.sarif import sarif_log
from loupe_scan.scan import Kind, make_finding

# Text a page might choose to break out of wherever loupe writes it.
PAYLOADS = [
    '<i data-loupe-payload="1">x</i>',
    "<script>alert(1)</script>",
    '"><img src=x data-loupe-payload="1">',
    "</style><i data-loupe-payload='1'>",
    "</title>",
    "<!--",
    "]]>",
    "=1+1",
    "+1",
    "-1",
    "@SUM(A1)",
    "\t=1",
    "\r=1",
    "|",
    "\\|",
    "\\",
    "`",
    "\x1b[31m",
    "\u202e",
    "\u2066",
    "\n",
    "\r\n",
    "\x00",
    "[link](javascript:alert(1))",
    "![image](https://tracker.test/pixel)",
]
texts = st.lists(st.sampled_from(PAYLOADS) | st.text(max_size=12), max_size=6).map("".join)
findings = st.builds(
    lambda kind, detail, tag, text, reached: CheckedFinding(make_finding(kind, detail, tag, text), reached),
    st.sampled_from(Kind),
    texts,
    texts,
    texts,
    st.none() | st.booleans(),
)
pages = st.builds(
    lambda url, items, markdown: PageReport(url, backend=Backend.LOCAL, findings=items, markdown_characters=markdown),
    texts,
    st.lists(findings, max_size=4),
    st.none() | st.integers(min_value=0, max_value=10**9),
) | st.builds(
    lambda url, error: PageReport(url, backend=Backend.LOCAL, html_error=error),
    texts,
    texts,
)
SARIF_SCHEMA = json.loads((Path(__file__).parent / "fixtures" / "sarif-schema-2.1.0.json").read_text(encoding="utf-8"))
# What loupe's own terminal text may hold: no control character but a newline, and no direction override.
UNPRINTABLE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")


# Reading settings files


@given(st.binary(max_size=200) | texts.map(str.encode) | st.just(b"[tool.loupe]\n"))
@example(b'[tool.loupe]\nscan = "\xff"\n')
@example(b"x = " + b"[" * 5_000 + b"]" * 5_000)
@example(b"x = " + b"{a = " * 5_000 + b"1" + b"}" * 5_000)
def test_any_settings_file_is_read_or_refused_with_loupes_message(
    tmp_path_factory: pytest.TempPathFactory, content: bytes
) -> None:
    # A settings file can come with a project loupe is asked to check, so its bytes are anyone's.
    path = tmp_path_factory.getbasetemp() / "loupe.toml"
    path.write_bytes(content)
    try:
        load_config(path, path.parent)
    except ConfigError as error:
        assert str(error)


# Reading audit logs


records = st.fixed_dictionaries(
    {
        "format_version": st.just(FORMAT_VERSION) | st.integers(),
        "time": st.sampled_from(["2026-12-01T09:30:00Z", "2026-12-01", "0001-01-01T00:00:00+23:59"]) | texts,
        "tool": texts,
        "url": texts | st.just("https://bakery.test/[::1"),
        "backend": texts,
        "verdict": st.sampled_from(list(VERDICTS)) | texts,
        "outcome": texts,
    },
    optional={
        "counts_by_kind": st.dictionaries(texts, st.integers() | texts, max_size=3),
        "stripped": st.lists(st.none(), max_size=3) | texts,
        "hidden": st.integers() | st.booleans() | texts,
        "cached": st.booleans() | texts,
        "error": texts,
        "mode": texts,
        # The counts a call records of instructions under an overlay and of rules and text left unjudged.
        "overlaid_instruction_like": st.integers() | st.booleans() | texts | st.none(),
        "generated_unjudged": st.integers() | st.booleans() | texts | st.none(),
        "flashes_unjudged": st.integers() | st.booleans() | texts | st.none(),
    },
)
lines = st.lists(records.map(json.dumps) | texts, max_size=8)
COUNTED = ("overlaid_instruction_like", "generated_unjudged", "flashes_unjudged")


@given(lines)
@example(["[" * 200_000 + "]" * 200_000])
# Python 3.10's csv wrote a carriage return unquoted, which a spreadsheet reads as a new row, and couldn't write a NUL.
@example(
    [
        '{"format_version": 1, "time": "2026-12-01T09:30:00Z", "tool": "", "url": "", "backend": "", '
        '"verdict": "hides-instructions", "outcome": "\\r=1", "error": "a\\u0000b"}'
    ]
)
@example(['{"a": ' * 100_000 + "1" + "}" * 100_000])
def test_any_audit_log_is_summed_up_and_exported_without_an_error(
    tmp_path_factory: pytest.TempPathFactory, log: list[str]
) -> None:
    # Another program, or a person, may have written to the log, so a line that isn't loupe's is passed over.
    path = tmp_path_factory.getbasetemp() / "audit.jsonl"
    path.write_text("\n".join(log) + "\n", encoding="utf-8", errors="surrogatepass")
    summary = summarize([path])
    summary_text(summary)
    json.dumps(summary.to_dict(), ensure_ascii=True)
    as_json = io.StringIO()
    count = export(read_records([path], Tally()), as_json, as_json=True)
    rows = json.loads(as_json.getvalue())
    assert len(rows) == count == summary.calls
    # Only a whole number above 0 counts, never a flag, a word or a negative number a hand-edited line holds.
    assert all(type(row[name]) is int and row[name] >= 0 for row in rows for name in COUNTED)
    assert sum(summary.overlay_pages.values()) == sum(row["overlaid_instruction_like"] > 0 for row in rows)
    assert summary.unjudged_calls == sum(row["generated_unjudged"] > 0 for row in rows)
    assert summary.flash_calls == sum(row["flashes_unjudged"] > 0 for row in rows)
    dashboard = gather([path])
    assert (dashboard.overlaid.total(), dashboard.unjudged_calls) <= (summary.calls, summary.calls)
    page = BeautifulSoup(render_dashboard(dashboard), "html.parser")
    assert page.find("script") is None
    as_csv = io.StringIO()
    export(read_records([path], Tally()), as_csv, as_json=False)
    for row in list(csv.reader(io.StringIO(as_csv.getvalue())))[1:]:
        # A spreadsheet reads a cell starting with one of these as a formula.
        assert not any(cell.startswith(("=", "+", "-", "@", "\t", "\r")) for cell in row), row


# Writing reports


@given(st.lists(pages, max_size=3), st.sampled_from([0, 160]))
def test_nothing_a_page_says_becomes_markup_in_the_html_report(reports: list[PageReport], quote_limit: int) -> None:
    soup = BeautifulSoup(render_html_report(reports, quote_limit=quote_limit, scrub=lambda text: text), "html.parser")
    assert soup.find(None, {"data-loupe-payload": True}) is None
    assert soup.find(["script", "img", "iframe", "object", "embed", "base", "form"]) is None
    policy = soup.find("meta", attrs={"http-equiv": "Content-Security-Policy"})
    assert isinstance(policy, Tag) and "default-src 'none'" in str(policy.get("content"))


@given(st.lists(pages, max_size=3), st.booleans())
def test_sarif_is_valid_whatever_a_page_says(reports: list[PageReport], baseline_used: bool) -> None:
    log = json.loads(json.dumps(sarif_log(reports, baseline_used=baseline_used), ensure_ascii=True))
    Draft4Validator(SARIF_SCHEMA).validate(log)


@given(st.lists(pages, min_size=1, max_size=3).filter(lambda reports: all(page.url for page in reports)))
@example([PageReport("https://bakery.test/<i/data-loupe-payload=1>x</i>\\|", backend=Backend.LOCAL)])
def test_the_markdown_summary_is_one_row_a_page_with_the_url_as_code(reports: list[PageReport]) -> None:
    markdown_it = pytest.importorskip("markdown_it")
    summary = summary_markdown(reports, "Exit 0: clean.")
    # GitHub's table reader, unlike markdown-it-py's, takes a backslash before the one that escapes a pipe as escaping
    # that backslash, so the pipe ends the cell. No backslash is ever written before another.
    assert "\\\\" not in summary
    rendered = markdown_it.MarkdownIt("commonmark").enable("table").render(summary)
    soup = BeautifulSoup(rendered, "html.parser")
    assert soup.find(None, {"data-loupe-payload": True}) is None
    assert soup.find(["script", "img", "a"]) is None
    body = soup.find("tbody")
    assert isinstance(body, Tag)
    rows = body.find_all("tr")
    assert len(rows) == len(reports)
    for row in rows:
        cells = row.find_all("td")
        assert len(cells) == 5
        assert [child.name for child in cells[-1].children if isinstance(child, Tag)] == ["code"]


@given(pages, st.sampled_from([0, 160]))
def test_the_terminal_text_holds_no_control_character_a_page_chose(page: PageReport, quote_limit: int) -> None:
    for text in (render_text(page, quote_limit), summary_table([page])):
        assert UNPRINTABLE.search(text) is None, repr(text)
