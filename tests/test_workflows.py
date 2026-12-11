"""The workflows' own security: what each job may do, what a fork's pull request gets, and where actions come from.

zizmor checks these too, in CI. These keep each rule in place where zizmor's version or persona might change.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
ACTION = ROOT / "action.yml"


def _jobs(text: str) -> dict[str, list[str]]:
    """Each job's lines, by its id, from a workflow's top-level jobs: block."""
    jobs: dict[str, list[str]] = {}
    inside = False
    current: list[str] = []
    for line in text.splitlines():
        if re.match(r"^\S", line):
            inside = line.startswith("jobs:")
            continue
        if not inside:
            continue
        if match := re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line):
            current = jobs.setdefault(match.group(1), [])
        else:
            current.append(line)
    return jobs


def _triggers(text: str) -> set[str]:
    """The events in a workflow's on: block."""
    lines = text.splitlines()
    start = lines.index("on:")
    events: set[str] = set()
    for line in lines[start + 1 :]:
        if re.match(r"^\S", line):
            break
        if match := re.match(r"^  ([a-z_]+):", line):
            events.add(match.group(1))
    return events


def test_every_workflow_grants_nothing_by_default_and_each_job_states_what_it_needs() -> None:
    assert len(WORKFLOWS) == 5
    for path in WORKFLOWS:
        text = path.read_text(encoding="utf-8")
        assert re.search(r"^permissions: \{\}$", text, re.MULTILINE), path.name
        for job, lines in _jobs(text).items():
            assert "    permissions:" in lines, (path.name, job)


def test_every_permission_to_write_says_why_on_its_line() -> None:
    for path in WORKFLOWS:
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.match(r"^\s+[a-z-]+: write\b", line):
                assert re.search(r": write # \S", line), (path.name, line)


def test_no_workflow_runs_on_a_trigger_that_hands_a_fork_secrets_or_a_token_that_can_write() -> None:
    allowed = {"push", "pull_request", "workflow_dispatch", "schedule", "release"}
    for path in WORKFLOWS:
        text = path.read_text(encoding="utf-8")
        assert _triggers(text) <= allowed, (path.name, _triggers(text))
        assert "pull_request_target" not in text and "workflow_run" not in text, path.name
        if "pull_request" in _triggers(text):
            # A fork's pull request runs this workflow, so it reads no secret and no job may write.
            assert not re.search(r"\$\{\{[^}]*\bsecrets\.", text), path.name
            assert not re.search(r"^\s+[a-z-]+: write\b", text, re.MULTILINE), path.name


def test_the_release_workflows_run_only_when_a_release_is_published() -> None:
    for name in ("release.yml", "docker.yml"):
        text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        assert _triggers(text) == {"release"}, name
        assert "  release:\n    types: [published]\n" in text, name


def test_every_checkout_leaves_no_credential_on_disk() -> None:
    for path in [ACTION, *WORKFLOWS]:
        lines = path.read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines):
            if "uses: actions/checkout@" in line:
                following = lines[number + 1 : number + 3]
                assert following == ["        with:", "          persist-credentials: false"], (path.name, number + 1)


def test_no_step_runs_an_action_from_the_workspace() -> None:
    # ./ loads whatever an earlier step left in the workspace; $/ is this repository at the commit that's running.
    for path in [ACTION, *WORKFLOWS]:
        for line in path.read_text(encoding="utf-8").splitlines():
            assert not re.match(r"^\s*(?:- )?uses: \./", line), (path.name, line)


def test_every_workflow_limits_its_concurrent_runs_and_never_cancels_a_release() -> None:
    for path in WORKFLOWS:
        text = path.read_text(encoding="utf-8")
        assert re.search(r"^concurrency:", text, re.MULTILINE), path.name
        cancels = re.search(r"^  cancel-in-progress: (true|false)$", text, re.MULTILINE)
        assert cancels is not None, path.name
        assert cancels.group(1) == ("false" if path.name in ("release.yml", "docker.yml") else "true"), path.name


TESTS = ROOT / ".github" / "workflows" / "tests.yml"
TRIVY_GATE = (
    "--scanners vuln,secret --image-config-scanners secret --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1"
)


def test_pip_audit_checks_every_lock_by_hash() -> None:
    job = "\n".join(_jobs(TESTS.read_text(encoding="utf-8"))["pip-audit"])
    assert "for lock in .github/*-requirements.txt; do" in job
    assert 'pip-audit --requirement "$lock" --require-hashes --disable-pip' in job


def test_ci_scans_both_images_it_builds_and_fails_on_a_fixable_high_or_a_secret() -> None:
    job = "\n".join(_jobs(TESTS.read_text(encoding="utf-8"))["docker"])
    for image in ("slim", "full"):
        assert f"docker save loupe:{image} --output loupe-{image}.tar" in job
        assert f"args: image --input loupe-{image}.tar {TRIVY_GATE}" in job
    # Before the images scan anything.
    assert job.index("--input loupe-full.tar") < job.index("Serve the test page from this job")


def test_the_weekly_run_audits_the_release_and_skips_the_tests() -> None:
    text = TESTS.read_text(encoding="utf-8")
    jobs = _jobs(text)
    assert re.search(r"^  schedule:\n    - cron: \"[^\"]+\"$", text, re.MULTILINE)
    for job in ("pytest", "action", "docker"):
        assert "    if: github.event_name != 'schedule'" in jobs[job], job
    for job in ("secrets", "pip-audit", "zizmor"):
        assert not [line for line in jobs[job] if line.startswith("    if:")], job
    audit = "\n".join(jobs["release-audit"])
    assert "    if: github.event_name == 'schedule' || inputs.audit" in audit
    assert "args: dir --redact --no-banner --exit-code 1 unpacked" in audit
    for image in ("slim", "full"):
        assert f"args: image --input loupe-{image}.tar {TRIVY_GATE}" in audit
