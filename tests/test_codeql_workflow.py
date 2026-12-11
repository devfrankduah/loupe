"""The CodeQL workflow: it runs when security.yml calls it each week and by hand only, to keep Actions minutes down,
analyzes the Python, the JavaScript and the workflows, and may write only code scanning alerts."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
CODEQL = ROOT / ".github" / "workflows" / "codeql.yml"


def _text() -> str:
    return CODEQL.read_text(encoding="utf-8")


def test_it_runs_when_the_weekly_security_workflow_calls_it_and_by_hand_and_on_nothing_else() -> None:
    text = _text()
    triggers = text[text.index("\non:\n") : text.index("\npermissions:")]
    assert re.findall(r"^  ([\w-]+):", triggers, re.MULTILINE) == ["workflow_call", "workflow_dispatch"]
    for trigger in ("push:", "pull_request", "workflow_run", "schedule:", "release:"):
        assert trigger not in text, trigger
    security = (ROOT / ".github" / "workflows" / "security.yml").read_text(encoding="utf-8")
    assert "    uses: $/.github/workflows/codeql.yml\n" in security


def test_it_can_read_the_code_and_write_only_code_scanning_alerts() -> None:
    text = _text()
    assert "\npermissions: {}\n" in text
    granted = re.findall(r"^\s*([\w-]+): (?:read|write|read-all|write-all)(?:\s+#.*)?$", text, re.MULTILINE)
    assert granted == ["contents", "security-events"]
    assert "      contents: read\n" in text and "      security-events: write # " in text
    assert "persist-credentials: false" in text
    assert "run:" not in text and "secrets." not in text


def test_one_job_analyzes_all_three_languages_with_one_pinned_release_of_codeql() -> None:
    text = _text()
    assert len(re.findall(r"^  [\w-]+:\n", text[text.index("\njobs:\n") :], re.MULTILINE)) == 1
    assert "          languages: python, javascript-typescript, actions\n" in text
    pins = re.findall(r"uses: github/codeql-action/(\w+)@([0-9a-f]{40})", text)
    assert [step for step, _ in pins] == ["init", "analyze"]
    assert len({commit for _, commit in pins}) == 1
    # The same release as the Scorecard workflow's upload, so Dependabot moves them together.
    scorecard = (ROOT / ".github" / "workflows" / "scorecard.yml").read_text(encoding="utf-8")
    assert f"github/codeql-action/upload-sarif@{pins[0][1]}" in scorecard
