"""The workflows' own security: what each job may do, what a fork's pull request gets, and where actions come from.

zizmor checks these too, in CI. These keep each rule in place where zizmor's version or persona might change.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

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
    assert len(WORKFLOWS) == 6
    for path in WORKFLOWS:
        text = path.read_text(encoding="utf-8")
        assert re.search(r"^permissions: \{\}$", text, re.MULTILINE), path.name
        for job, lines in _jobs(text).items():
            assert "    permissions:" in lines or "    permissions: {}" in lines, (path.name, job)


def test_every_permission_to_write_says_why_on_its_line() -> None:
    for path in WORKFLOWS:
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.match(r"^\s+[a-z-]+: write\b", line):
                assert re.search(r": write # \S", line), (path.name, line)


def test_no_workflow_runs_on_a_trigger_that_hands_a_fork_secrets_or_a_token_that_can_write() -> None:
    # A workflow that calls one runs it in its own context, with its own token and secrets, never this repository's.
    allowed = {"push", "pull_request", "workflow_dispatch", "schedule", "release", "workflow_call"}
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


# The job in each release workflow that checks out and builds; every other job runs after it.
BUILDING_JOBS = {"release.yml": "build", "docker.yml": "publish"}


def _on_main_check(name: str) -> str:
    text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    match = re.search(r"- name: Check the tagged commit is on main\n        run: \|\n((?:          .*\n)+)", text)
    assert match is not None, name
    return textwrap.dedent(match.group(1))


def test_the_release_workflows_build_only_a_commit_on_main() -> None:
    for name, building in BUILDING_JOBS.items():
        jobs = _jobs((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
        steps = "\n".join(jobs[building]).split("\n      - ")
        assert "actions/checkout@" in steps[1] and "fetch-depth: 0" in steps[1], name
        assert "name: Check the tagged commit is on main" in steps[2], name
        # Every other job waits for the building job, so nothing is published or signed when the check fails.
        for job, lines in jobs.items():
            while job != building:
                needs = [line.split(":", 1)[1].strip() for line in lines if line.startswith("    needs:")]
                assert len(needs) == 1, (name, job)
                job, lines = needs[0], jobs[needs[0]]
    assert _on_main_check("release.yml") == _on_main_check("docker.yml")


@pytest.mark.parametrize(("commit", "passes"), [("tip", True), ("older", True), ("side", False)])
def test_the_on_main_check_refuses_a_commit_that_isnt_on_main(tmp_path: Path, commit: str, passes: bool) -> None:
    bash, git = shutil.which("bash"), shutil.which("git")
    if bash is None or git is None:
        pytest.skip("bash or git isn't installed")
    environment = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(tmp_path)}

    def run(*arguments: str) -> str:
        settings = ["-c", "user.name=loupe", "-c", "user.email=loupe@bakery.example", "-c", "commit.gpgsign=false"]
        done = subprocess.run(
            [git, *settings, *arguments], cwd=tmp_path, env=environment, capture_output=True, text=True, check=True
        )
        return done.stdout.strip()

    run("init", "-q", "-b", "main")
    run("commit", "-q", "--allow-empty", "-m", "older")
    run("commit", "-q", "--allow-empty", "-m", "tip")
    run("update-ref", "refs/remotes/origin/main", "HEAD")
    run("checkout", "-q", "-b", "side", "HEAD~1")
    run("commit", "-q", "--allow-empty", "-m", "side")
    commits = {"tip": run("rev-parse", "main"), "older": run("rev-parse", "main~1"), "side": run("rev-parse", "side")}
    result = subprocess.run(
        [bash, "-e", "-c", _on_main_check("release.yml")],
        cwd=tmp_path,
        env={**environment, "GITHUB_SHA": commits[commit]},
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is passes, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("runs", "passes"),
    [
        ([("2 passed in 0.1s", 0)], True),
        ([("1 failed, 1 passed in 0.1s", 1), ("1 failed, 1 passed in 0.2s", 1)], False),
        ([("1 failed, 1 passed in 0.1s", 1), ("2 passed in 0.2s", 0)], True),
        ([("SKIPPED [1] no browser", 0)], False),
    ],
    ids=["all pass", "one fails", "one fails until it runs alone", "one is skipped"],
)
@pytest.mark.parametrize("coverage", ["true", "false"])
def test_ci_runs_every_test_file_and_fails_when_one_fails_or_skips(
    tmp_path: Path, coverage: str, runs: list[tuple[str, int]], passes: bool
) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash isn't installed")
    lines = _jobs((ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8"))["pytest"]
    step = "\n".join(lines).split("- name: Run the tests, failing if any are skipped\n", 1)[1].split("\n      - ", 1)[0]
    script = textwrap.dedent(step.split("        run: |\n", 1)[1])
    (tmp_path / "tests").mkdir()
    files = [f"tests/test_{number}.py" for number in range(7)]
    for file in files:
        (tmp_path / file).write_text("#", encoding="utf-8")
    # Stands in for python and for coverage: notes what it was asked to run, and only the fourth file isn't fine.
    for number, (printed, exit_code) in enumerate(runs):
        (tmp_path / f"run-{number}").write_text(f'echo "{printed}"; exit {exit_code}', encoding="utf-8")
    stub = f"""#!{bash}
for last; do :; done
again=$(grep -c "$last$" "{tmp_path}/ran")
echo "$0 $*" >> "{tmp_path}/ran"
if [ "$last" = tests/test_3.py ]; then . "{tmp_path}/run-$again"; fi
echo "1 passed in 0.1s"
"""
    (tmp_path / "ran").touch()
    (tmp_path / "bin").mkdir()
    for name in ("python", "coverage"):
        (tmp_path / "bin" / name).write_text(stub, encoding="utf-8")
        (tmp_path / "bin" / name).chmod(0o755)
    environment = {"PATH": f"{tmp_path}/bin:/usr/bin:/bin", "MEASURE_COVERAGE": coverage}
    ran = subprocess.run(
        [bash, "-eo", "pipefail", "-c", script], cwd=tmp_path, env=environment, capture_output=True, text=True
    )
    assert (ran.returncode == 0) is passes, ran.stdout + ran.stderr
    calls = (tmp_path / "ran").read_text(encoding="utf-8").splitlines()
    first, again = calls[: len(files)], calls[len(files) :]
    assert sorted(call.split()[-1] for call in first) == files
    assert all(("/coverage run --parallel-mode -m pytest" in call) is (coverage == "true") for call in first)
    # A file that failed runs once more after all the others, alone and with nothing slowing it.
    assert [call.split()[-1] for call in again] == ["tests/test_3.py"] * (len(runs) - 1)
    assert all("/python -m pytest" in call for call in again)
    assert ("::warning" in ran.stdout) is bool(again)
    # Every file's own summary is there for check_test_run.py to add up.
    assert len(list(tmp_path.glob("pytest-output-*.txt"))) == len(files)
    assert (tmp_path / "pytest-output-test_3.txt").read_text(encoding="utf-8").strip() == runs[-1][0]
    assert all(printed in ran.stdout for printed, _ in runs)


def test_no_workflow_uses_a_secret_but_the_runs_own_token() -> None:
    # Publishing goes through OpenID Connect and this token, which expires with the run, so no lasting credential is
    # stored where a workflow could leak it.
    for path in [*WORKFLOWS, ACTION]:
        named = set(re.findall(r"\$\{\{\s*secrets\.(\w+)", path.read_text(encoding="utf-8")))
        assert named <= {"GITHUB_TOKEN"}, (path.name, named)
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "password:" not in release and "api-token" not in release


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


def test_pip_audit_checks_every_lock_by_hash_and_ci_compiles_each_again() -> None:
    job = "\n".join(_jobs(TESTS.read_text(encoding="utf-8"))["pip-audit"])
    assert "for lock in .github/*-requirements.txt; do" in job
    assert 'pip-audit --requirement "$lock" --require-hashes --disable-pip' in job
    # uv comes from the security tools' lock, installed by hash in the step before.
    assert "run: python -m pip install --require-hashes -r .github/security-requirements.txt" in job
    assert job.index("security-requirements.txt") < job.index(
        "run: python -I .github/scripts/check_locks.py .github/*-requirements.txt"
    )


def test_osv_scanner_checks_every_lock_from_an_image_pinned_by_its_digest() -> None:
    job = "\n".join(_jobs(TESTS.read_text(encoding="utf-8"))["pip-audit"])
    assert re.search(r"uses: docker://ghcr\.io/google/osv-scanner@sha256:[0-9a-f]{64} # v\d", job)
    named = re.findall(r"^            --lockfile=requirements\.txt:(\S+)$", job, re.MULTILINE)
    locks = sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / ".github").glob("*-requirements.txt"))
    assert sorted(named) == locks
    # Before the locks are compiled again, so an advisory fails the job whatever that step finds.
    assert job.index("osv-scanner@") < job.index("check_locks.py")


def test_osv_scanner_passes_over_only_the_advisories_loupe_guards_against_in_python_310s_soupsieve() -> None:
    job = "\n".join(_jobs(TESTS.read_text(encoding="utf-8"))["pip-audit"])
    assert re.search(r"^            --config=\.github/osv-scanner\.toml$", job, re.MULTILINE)
    # shortcut: reads the settings with regular expressions, not a TOML parser, since tomllib arrived in Python 3.11
    # and loupe supports 3.10; use tomllib once 3.10 is dropped.
    settings = (ROOT / ".github" / "osv-scanner.toml").read_text(encoding="utf-8")
    assert re.findall(r"^\[.*$", settings, re.MULTILINE) == ["[[IgnoredVulns]]"] * 3
    ignored = re.findall(r'^\[\[IgnoredVulns\]\]\nid = "([^"]+)"\nreason = "([^"]+)"\n', settings, re.MULTILINE)
    assert sorted(advisory for advisory, _ in ignored) == [
        "GHSA-6655-6qjp-jx7x",
        "GHSA-7g44-g9rc-x53w",
        "GHSA-mmhr-3c5m-f64f",
    ]
    assert all(reason.startswith("soupsieve 2.10 on Python 3.10 only: ") for _, reason in ignored)
    # They're passed over in every lock, so none may pin a soupsieve before 4.0, which they reach, past Python 3.10.
    pins = [
        (lock.name, version, marker)
        for lock in sorted((ROOT / ".github").glob("*-requirements.txt"))
        for version, marker in re.findall(
            r"^soupsieve==(\S+?)(?: ; (.+?))? \\$", lock.read_text(encoding="utf-8"), re.MULTILINE
        )
    ]
    assert pins
    for name, version, marker in pins:
        if tuple(int(part) for part in version.split(".")[:2]) < (4, 0):
            assert marker == "python_full_version < '3.11.5'", (name, version, marker)


def test_dependency_review_runs_on_each_pull_request_and_may_only_read() -> None:
    lines = _jobs(TESTS.read_text(encoding="utf-8"))["dependency-review"]
    assert "    if: github.event_name == 'pull_request'" in lines
    assert "\n".join(lines).count("permissions:\n      contents: read\n    steps:") == 1
    steps = [line for line in lines if "uses:" in line]
    assert len(steps) == 1
    assert re.fullmatch(r"      - uses: actions/dependency-review-action@[0-9a-f]{40} # v\d+\.\d+\.\d+", steps[0])


def test_ci_scans_both_images_it_builds_and_fails_on_a_fixable_high_or_a_secret() -> None:
    job = "\n".join(_jobs(TESTS.read_text(encoding="utf-8"))["docker"])
    for image in ("slim", "full"):
        assert f"docker save loupe:{image} --output loupe-{image}.tar" in job
        assert f"args: image --input loupe-{image}.tar {TRIVY_GATE}" in job
    # Before the images scan anything.
    assert job.index("--input loupe-full.tar") < job.index("Serve the test page from this job")


SECURITY = ROOT / ".github" / "workflows" / "security.yml"


def test_the_weekly_run_audits_the_release_and_skips_the_tests() -> None:
    text = TESTS.read_text(encoding="utf-8")
    jobs = _jobs(text)
    assert "schedule" not in _triggers(text) and "workflow_call" in _triggers(text)
    call = text[text.index("  workflow_call:\n") : text.index("\npermissions:")]
    for name in ("audit", "weekly"):
        assert re.search(
            rf"^      {name}:\n        description: .+\n        type: boolean\n        default: false$", call, re.M
        )
    for job in ("pytest", "action", "docker"):
        assert "    if: ${{ !inputs.weekly }}" in jobs[job], job
    for job in ("secrets", "pip-audit", "zizmor"):
        assert not [line for line in jobs[job] if line.startswith("    if:")], job
    audit = "\n".join(jobs["release-audit"])
    assert "    if: inputs.audit" in audit
    assert "args: dir --redact --no-banner --exit-code 1 unpacked" in audit
    for image in ("slim", "full"):
        assert f"args: image --input loupe-{image}.tar {TRIVY_GATE}" in audit


@pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("jq") is None,
    reason="the summary reads the results with jq, as runners do",
)
def test_every_weekly_check_runs_from_one_workflow_whose_summary_fails_unless_all_passed(tmp_path: Path) -> None:
    text = SECURITY.read_text(encoding="utf-8")
    assert _triggers(text) == {"schedule", "workflow_dispatch"}
    assert re.search(r'^  schedule:\n    - cron: "\d+ \d+ \* \* \d"$', text, re.MULTILINE)
    jobs = {job: "\n".join(lines) for job, lines in _jobs(text).items()}
    assert set(jobs) == {"checks", "codeql", "fuzz", "summary"}
    assert "    uses: $/.github/workflows/tests.yml\n    with:\n      audit: true\n      weekly: true" in jobs["checks"]
    assert "    uses: $/.github/workflows/codeql.yml" in jobs["codeql"]
    assert "    if: always()\n    needs: [checks, codeql, fuzz]" in jobs["summary"]
    assert "          mode: batch\n          fuzz-seconds: 600\n" in jobs["fuzz"]
    # The summary's script, run on each result it can get: it passes only when all of them passed.
    script = jobs["summary"].split("        run: |\n", 1)[1]
    script = "\n".join(line.removeprefix("          ") for line in script.splitlines())
    for checks, codeql, fuzz, passes in (
        ("success", "success", "success", True),
        ("failure", "success", "success", False),
        ("success", "cancelled", "success", False),
        ("skipped", "success", "success", False),
        ("success", "success", "failure", False),
    ):
        summary = tmp_path / "summary.md"
        results = json.dumps({"checks": {"result": checks}, "codeql": {"result": codeql}, "fuzz": {"result": fuzz}})
        environment = {"PATH": os.environ["PATH"], "RESULTS": results, "GITHUB_STEP_SUMMARY": str(summary)}
        ran = subprocess.run(["bash", "-eo", "pipefail", "-c", script], env=environment, capture_output=True, text=True)
        assert (ran.returncode == 0) is passes, (checks, codeql, fuzz, ran.stderr)
        assert f"| checks | {checks} |" in summary.read_text(encoding="utf-8")
        if not passes:
            assert "::error title=Weekly security checks failed::Not passed: " in ran.stdout
        summary.unlink()
