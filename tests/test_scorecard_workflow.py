"""The OpenSSF Scorecard workflow: it checks the default branch and publishes its results to the Scorecard API, with
an OIDC token for that and nothing else that can write but code scanning alerts."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
SCORECARD = ROOT / ".github" / "workflows" / "scorecard.yml"


def _text() -> str:
    return SCORECARD.read_text(encoding="utf-8")


def test_it_runs_weekly_on_a_push_to_main_and_by_hand_and_never_for_a_pull_request() -> None:
    text = _text()
    triggers = text[text.index("\non:\n") : text.index("\npermissions:")]
    assert re.findall(r"^  ([\w-]+):", triggers, re.MULTILINE) == ["schedule", "push", "workflow_dispatch"]
    assert "    branches: [main]\n" in triggers
    assert re.search(r'- cron: "\d+ \d+ \* \* \d"', triggers)
    assert "pull_request" not in text and "workflow_run" not in text


def test_it_publishes_its_results_with_a_token_that_proves_where_they_came_from() -> None:
    text = _text()
    assert "publish_results: true" in text and "publish_results: false" not in text
    assert "\npermissions: {}\n" in text
    granted = re.findall(r"^\s*([\w-]+): (?:read|write|read-all|write-all)(?:\s+#.*)?$", text, re.MULTILINE)
    assert granted == ["contents", "security-events", "id-token"]
    assert "      security-events: write # " in text and "      contents: read\n" in text
    assert "      id-token: write # " in text


def test_it_checks_only_the_default_branch_and_uploads_the_results_even_when_a_check_fails() -> None:
    text = _text()
    assert "if: github.event.repository.default_branch == github.ref_name" in text
    assert "results_format: sarif" in text and "results_file: results.sarif" in text
    steps = text.split("\n      - ")[1:]
    uploads = [step for step in steps if "upload-artifact@" in step or "upload-sarif@" in step]
    assert len(uploads) == 2
    assert all("if: always()" in step and "results.sarif" in step for step in uploads)


def test_its_job_runs_only_the_actions_scorecard_accepts_so_publishing_needs_no_other_change() -> None:
    # Scorecard's API refuses published results from a job with a run step or an action not on its list.
    text = _text()
    assert "run:" not in text and "\nenv:" not in text and "\ndefaults:" not in text
    actions = re.findall(r"uses: ([\w./-]+)@", text)
    assert actions == [
        "actions/checkout",
        "ossf/scorecard-action",
        "actions/upload-artifact",
        "github/codeql-action/upload-sarif",
    ]
    assert "persist-credentials: false" in text
