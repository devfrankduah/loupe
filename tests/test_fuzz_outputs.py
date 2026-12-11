"""Property-based tests, with Hypothesis, of what loupe reads from files and what it writes for people and tools.

What it reads: settings files, which a project may have written. What it writes: the HTML report, SARIF and the
terminal's text, each of which carries text a page chose. As in test_fuzz.py, the CI profile runs a fixed set of
examples; for a longer search, run: pytest tests/test_fuzz_outputs.py --hypothesis-profile=fuzz
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup, Tag
from hypothesis import example, given
from hypothesis import strategies as st
from jsonschema import Draft4Validator

from loupe_scan.backend import Backend
from loupe_scan.config import ConfigError, load_config
from loupe_scan.html_report import render_html_report
from loupe_scan.report import CheckedFinding, PageReport, render_text, summary_table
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


@given(pages, st.sampled_from([0, 160]))
def test_the_terminal_text_holds_no_control_character_a_page_chose(page: PageReport, quote_limit: int) -> None:
    for text in (render_text(page, quote_limit), summary_table([page])):
        assert UNPRINTABLE.search(text) is None, repr(text)
