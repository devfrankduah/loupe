"""The container images: what the Dockerfile builds them from, who they run as, and the seccomp profile that lets
Chromium's sandbox start in them. Building and running them takes Docker, so CI's docker job does that."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from loupe_scan.render import UNSANDBOXED_NOTE, RenderSetupError, open_renderer

from .test_action import _run_scripts

ROOT = Path(__file__).parent.parent
DOCKERFILE = ROOT / "Dockerfile"
DOCKERIGNORE = ROOT / ".dockerignore"
SECCOMP = ROOT / "docker" / "seccomp.json"
TESTS_WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"
PUBLISH_WORKFLOW = ROOT / ".github" / "workflows" / "docker.yml"
DOCS = ROOT / "docs" / "docker.md"
CHECK_RESULTS = ROOT / ".github" / "scripts" / "check_docker_results.py"
# SHA-256 of seccomp/default.json in moby/profiles at the tag seccomp/v0.3.0, Docker's default profile, which
# docker/seccomp.json is with one rule added. Taking a newer default means changing this and the rule's comment.
DOCKER_DEFAULT_PROFILE_SHA256 = "6416b47770785a41ac59073cdc77d9fe98517df2799dc83ef207e622de3053f6"


@dataclass
class Stage:
    name: str
    # The image or earlier stage it starts from.
    parent: str
    instructions: list[tuple[str, str]] = field(default_factory=list)

    def arguments(self, keyword: str) -> list[str]:
        return [arguments for each, arguments in self.instructions if each == keyword]


def _instructions(text: str) -> list[tuple[str, str]]:
    """Each instruction in a Dockerfile as (its keyword in capitals, its arguments on one line), as Docker reads them:
    comment and blank lines dropped, and a line ending in a backslash joined to the next."""
    instructions: list[tuple[str, str]] = []
    pending = ""
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.rstrip().endswith("\\"):
            pending += line.rstrip()[:-1] + " "
            continue
        keyword, _, arguments = (pending + line).strip().partition(" ")
        instructions.append((keyword.upper(), " ".join(arguments.split())))
        pending = ""
    assert not pending, "the Dockerfile ends in a continued line"
    return instructions


def _stages(text: str) -> list[Stage]:
    stages: list[Stage] = []
    for keyword, arguments in _instructions(text):
        if keyword == "FROM":
            match = re.fullmatch(r"(\S+)(?: AS (\S+))?", arguments, re.IGNORECASE)
            assert match is not None, arguments
            stages.append(Stage(match.group(2) or "", match.group(1)))
        else:
            assert stages, f"{keyword} comes before the first FROM"
            stages[-1].instructions.append((keyword, arguments))
    return stages


def _dockerfile_stages() -> list[Stage]:
    return _stages(DOCKERFILE.read_text(encoding="utf-8"))


def _pinned(image: str) -> bool:
    return re.fullmatch(r"[a-z0-9][a-z0-9./-]*:[\w.-]+@sha256:[0-9a-f]{64}", image) is not None


def test_every_image_the_build_pulls_is_pinned_by_digest() -> None:
    stages = _dockerfile_stages()
    names = {stage.name for stage in stages}
    pulled = [stage.parent for stage in stages if stage.parent not in names]
    # COPY --from and RUN --mount=...,from= can pull an image too.
    for stage in stages:
        for _, arguments in stage.instructions:
            pulled.extend(image for image in re.findall(r"\bfrom=([^\s,]+)", arguments) if image not in names)
    assert pulled == [
        "python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3"
    ]
    assert all(_pinned(image) for image in pulled), pulled


def test_the_pin_check_refuses_a_tag_or_a_variable_alone() -> None:
    digest = "@sha256:" + "0" * 64
    assert _pinned("python:3.13-slim-bookworm" + digest)
    for image in ("python:3.13-slim-bookworm", "python" + digest, "${BASE}", "python:3.13@sha256:abc", "python:latest"):
        assert not _pinned(image), image


def test_the_default_build_is_the_full_image_and_slim_the_only_other() -> None:
    stages = _dockerfile_stages()
    parents = {stage.parent for stage in stages}
    images = [stage.name for stage in stages if stage.name not in parents]
    assert images == ["slim", "full"]
    # docker build with no --target builds the last stage, and the publishing workflow tags that one without -slim.
    assert stages[-1].name == "full"


def test_each_image_runs_as_an_unprivileged_user() -> None:
    stages = _dockerfile_stages()
    parents = {stage.parent for stage in stages}
    for stage in stages:
        if stage.name in parents:
            continue
        users = stage.arguments("USER")
        assert users, f"the {stage.name} image doesn't name its user"
        # A number, since a name can't be checked here, nor by Kubernetes' runAsNonRoot.
        match = re.fullmatch(r"(\d+)(?::(\d+))?", users[-1])
        assert match is not None, (stage.name, users[-1])
        assert int(match.group(1)) > 0 and int(match.group(2) or 1) > 0, (stage.name, users[-1])


def test_the_user_check_reads_the_last_user_of_each_image() -> None:
    text = "FROM python@sha256:x AS base\nUSER 10001\nFROM base AS slim\nUSER 10001:10001\nRUN true\nUSER root\n"
    slim = _stages(text)[-1]
    assert slim.arguments("USER")[-1] == "root"


def _commands(stage: Stage) -> list[str]:
    """Each command the stage's RUN instructions chain with &&, without RUN's own options, such as --mount."""
    return [
        re.sub(r"^(?:--\S+\s+)+", "", command.strip()) for run in stage.arguments("RUN") for command in run.split("&&")
    ]


def _pip_installs(stage: Stage) -> list[str]:
    return [command for command in _commands(stage) if command.startswith("pip install")]


def test_the_images_install_only_what_a_lock_pins_by_hash_and_loupe_from_the_checkout() -> None:
    base, slim, full = _dockerfile_stages()
    assert _pip_installs(base) == [
        "pip install --require-hashes --only-binary :all: -r /src/.github/action-requirements.txt",
        "pip install --no-deps --no-build-isolation /src",
    ]
    assert "--mount=type=bind,source=.,target=/src,rw" in base.arguments("RUN")[-1]
    assert _pip_installs(slim) == []
    assert _pip_installs(full) == [
        "pip install --require-hashes --only-binary :all: -r /locks/action-render-requirements.txt"
    ]
    assert "--mount=type=bind,source=.github,target=/locks" in full.arguments("RUN")[-1]


def test_only_the_full_image_gets_a_browser_and_only_chromiums_headless_shell() -> None:
    base, slim, full = _dockerfile_stages()
    assert [run for run in base.arguments("RUN") + slim.arguments("RUN") if "playwright" in run] == []
    assert [command for command in _commands(full) if "playwright install" in command] == [
        "python -m playwright install --only-shell chromium"
    ]
    assert "PLAYWRIGHT_BROWSERS_PATH=/opt/playwright" in full.arguments("ENV")


def test_tini_runs_as_process_one_and_hands_loupe_its_arguments() -> None:
    base, slim, full = _dockerfile_stages()
    assert base.arguments("ENTRYPOINT") == ['["/usr/bin/tini", "--", "loupe"]']
    assert slim.arguments("ENTRYPOINT") == full.arguments("ENTRYPOINT") == []
    assert all(not stage.arguments("CMD") for stage in (base, slim, full))


def test_the_build_sees_only_what_builds_loupe() -> None:
    lines = [line for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines() if line and line[0] != "#"]
    assert lines[0] == "*"
    assert [line[1:] for line in lines if line.startswith("!")] == [
        "pyproject.toml",
        "README.md",
        "LICENSE",
        "src",
        ".github/action-requirements.txt",
        ".github/action-render-requirements.txt",
    ]


def _profile() -> dict[str, list[dict[str, object]]]:
    profile: dict[str, list[dict[str, object]]] = json.loads(SECCOMP.read_text(encoding="utf-8"))
    return profile


def test_the_seccomp_profile_is_dockers_default_with_one_rule_added() -> None:
    profile = _profile()
    profile["syscalls"].pop()
    # The file is written as moby/profiles writes it, so all but the added rule hashes to the same bytes.
    assert hashlib.sha256(json.dumps(profile, indent="\t").encode()).hexdigest() == DOCKER_DEFAULT_PROFILE_SHA256


def test_the_added_rule_allows_only_what_chromiums_sandbox_needs() -> None:
    added = _profile()["syscalls"][-1]
    assert sorted(added) == ["action", "comment", "names"]
    assert added["action"] == "SCMP_ACT_ALLOW"
    # clone and unshare make the user, PID and network namespaces, and chroot leaves the filesystem behind inside
    # them. The default profile allows chroot only to a container with CAP_SYS_CHROOT, which --cap-drop ALL removes.
    assert added["names"] == ["chroot", "clone", "unshare"]
    assert "seccomp/v0.3.0" in str(added["comment"])


# CI's docker job


def _job(workflow: Path, name: str) -> str:
    text = workflow.read_text(encoding="utf-8")
    start = text.index(f"\n  {name}:\n")
    following = re.search(r"\n  [\w-]+:\n", text[start + 1 :])
    return text[start : start + 1 + following.start()] if following else text[start:]


def test_ci_builds_both_images_from_the_checkout_and_checks_the_version_each_reports() -> None:
    job = _job(TESTS_WORKFLOW, "docker")
    assert "docker build --target slim --tag loupe:slim .\n" in job
    assert "docker build --tag loupe:full .\n" in job
    assert 'runpy.run_path("src/loupe_scan/_version.py")["__version__"]' in job
    assert 'if [ "$(docker run --rm "$image" --version)" != "loupe $version" ]; then' in job


def test_ci_scans_the_test_page_with_each_image_and_renders_it_as_the_docs_say_to() -> None:
    job = _job(TESTS_WORKFLOW, "docker")
    assert "for image in loupe:slim loupe:full; do" in job
    assert (
        'docker run --rm --network host "$image" --allow-private-addresses --fail-on never --json "$page" '
        '> "markup-${image#loupe:}.json"'
    ) in job
    assert (
        "docker run --rm --network host --security-opt seccomp=docker/seccomp.json loupe:full --render "
        '--allow-private-addresses --fail-on never --json "$page" > rendered.json'
    ) in job
    assert "python3 -I .github/scripts/check_docker_results.py markup-slim.json markup-full.json rendered.json" in job
    # Each of these would let the sandbox start, or let the scan pass without it, by giving away far more than the
    # profile does, or by changing the runner rather than the container.
    for weakening in (
        "--privileged",
        "unconfined",
        "--cap-add",
        "--no-sandbox",
        "--ipc",
        "--pid",
        "apparmor",
        "sysctl",
    ):
        assert weakening not in job, weakening


def test_ci_expects_the_slim_image_to_refuse_to_render_with_loupes_own_message(monkeypatch: pytest.MonkeyPatch) -> None:
    phrase = "Rendered scans need Playwright"
    assert f'if ! grep -qF "{phrase}" slim-render.txt; then' in _job(TESTS_WORKFLOW, "docker")
    # As in the slim image, where Playwright isn't installed.
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    with pytest.raises(RenderSetupError) as raised, open_renderer(None):
        pass
    assert str(raised.value).startswith(phrase)


def _check_results(*paths: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-I", str(CHECK_RESULTS), *map(str, paths)], capture_output=True, text=True)


def test_the_check_ci_runs_on_the_images_results_passes_on_results_made_here(tmp_path: Path) -> None:
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            playwright.chromium.launch(headless=True).close()
        except PlaywrightError as error:
            pytest.skip(f"Chromium for Playwright isn't installed: {str(error).splitlines()[0]}")

    from loupe_scan import cli

    from .fixture_site import serve_fixtures

    markup, rendered = tmp_path / "markup.json", tmp_path / "rendered.json"
    with serve_fixtures(ROOT / "docs") as site:
        page = f"{site.base_url}/test-page/"
        for path, mode in ((markup, []), (rendered, ["--render"])):
            arguments = [page, *mode, "--allow-private-addresses", "--fail-on", "never", "--json-output", str(path)]
            assert cli.main(arguments) == 0
    if UNSANDBOXED_NOTE in rendered.read_text(encoding="utf-8") and os.environ.get("LOUPE_TEST_REQUIRE_SANDBOX") != "1":
        pytest.skip("Chromium's sandbox didn't start here, and the check fails a page rendered without it")
    result = _check_results(markup, markup, rendered)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "The images' results match the test page.\n"


def _page(scan_mode: str, findings: int, instruction_like: int, notes: list[str]) -> list[dict[str, object]]:
    page: dict[str, object] = {
        "scan_mode": scan_mode,
        "findings": [{}] * findings,
        "instruction_like_count": instruction_like,
    }
    if scan_mode == "rendered":
        page["rendering"] = {"notes": notes}
    return [page]


@pytest.mark.parametrize(
    ("markup", "rendered", "passes"),
    [
        (_page("static", 10, 5, []), _page("rendered", 11, 6, []), True),
        (_page("static", 10, 5, []), _page("rendered", 11, 6, [UNSANDBOXED_NOTE]), False),
        (_page("static", 10, 4, []), _page("rendered", 11, 6, []), False),
        (_page("static", 9, 5, []), _page("rendered", 11, 6, []), False),
        (_page("static", 10, 5, []), _page("rendered", 11, 5, []), False),
        (_page("rendered", 10, 5, []), _page("rendered", 11, 6, []), False),
        (_page("static", 10, 5, []), _page("static", 11, 6, []), False),
        (_page("static", 10, 5, []) * 2, _page("rendered", 11, 6, []), False),
    ],
)
def test_the_check_ci_runs_fails_on_any_total_but_the_ground_truths_or_on_any_note(
    tmp_path: Path, markup: list[dict[str, object]], rendered: list[dict[str, object]], passes: bool
) -> None:
    markup_path, rendered_path = tmp_path / "markup.json", tmp_path / "rendered.json"
    markup_path.write_text(json.dumps(markup), encoding="utf-8")
    rendered_path.write_text(json.dumps(rendered), encoding="utf-8")
    assert (_check_results(markup_path, rendered_path).returncode == 0) is passes


# docs/docker.md

_DOCS_TAG = re.compile(r"ghcr\.io/devfrankduah/loupe:([^\s`-]+)")
_DOCS_PROFILE = re.compile(r"githubusercontent\.com/devfrankduah/loupe/v([^/]+)/docker/seccomp\.json")


def _docs_commands() -> list[str]:
    """Each command in the docs' code blocks, with continued lines joined."""
    commands: list[str] = []
    fenced = False
    pending = ""
    for line in DOCS.read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            fenced = not fenced
        elif fenced and line.endswith("\\"):
            pending += line[:-1]
        elif fenced:
            commands.append(" ".join((pending + line).split()))
            pending = ""
    return commands


def test_the_docs_name_one_release_throughout_and_none_older_than_this_one() -> None:
    from packaging.version import Version

    from loupe_scan import __version__

    text = DOCS.read_text(encoding="utf-8")
    tags, profiles = set(_DOCS_TAG.findall(text)), set(_DOCS_PROFILE.findall(text))
    assert len(tags) == 1 and profiles == tags, (tags, profiles)
    assert Version(tags.pop()) >= Version(__version__)


def test_every_rendered_scan_in_the_docs_gives_docker_the_seccomp_profile_they_fetch() -> None:
    commands = _docs_commands()
    rendered = [command for command in commands if command.startswith("docker run") and "--render" in command]
    assert len(rendered) == 2
    assert all("--security-opt seccomp=loupe-seccomp.json" in command for command in rendered), rendered
    (version,) = set(_DOCS_TAG.findall(DOCS.read_text(encoding="utf-8")))
    assert [command for command in commands if command.startswith("curl")] == [
        "curl -fsSL -o loupe-seccomp.json "
        f"https://raw.githubusercontent.com/devfrankduah/loupe/v{version}/docker/seccomp.json"
    ]


def test_the_docs_build_both_images_and_run_nothing_that_weakens_the_container() -> None:
    commands = _docs_commands()
    assert "docker build --target slim --tag loupe:slim ." in commands
    assert "docker build --tag loupe ." in commands
    # The docs name what not to do, and no command of theirs does it.
    for command in commands:
        for weakening in ("--privileged", "unconfined", "--cap-add", "--ipc", "--pid"):
            assert weakening not in command, command


# .github/workflows/docker.yml, which publishes the images


def _publish_text() -> str:
    return PUBLISH_WORKFLOW.read_text(encoding="utf-8")


def test_only_a_published_release_publishes_the_images() -> None:
    text = _publish_text()
    assert "\non:\n  release:\n    types: [published]\n\n" in text
    for trigger in (
        "push:",
        "pull_request",
        "workflow_dispatch",
        "schedule:",
        "workflow_run",
        "workflow_call",
        "_dispatch",
    ):
        assert trigger not in text, trigger


def test_the_publishing_workflow_may_read_the_repository_and_write_packages_and_nothing_else() -> None:
    text = _publish_text()
    assert "\npermissions:\n  contents: read\n  packages: write\n\n" in text
    assert text.count("permissions:") == 1
    granted = re.findall(r"^\s*([\w-]+): (?:read|write|read-all|write-all)\s*$", text, re.MULTILINE)
    assert granted == ["contents", "packages"]


def test_it_pushes_the_releases_version_and_its_slim_variant_and_no_other_tag() -> None:
    text = _publish_text()
    assert "      IMAGE: ghcr.io/devfrankduah/loupe\n" in text
    assert re.findall(r"^\s*docker build (.+)$", text, re.MULTILINE) == [
        '--target slim --tag "$IMAGE:$VERSION-slim" .',
        '--tag "$IMAGE:$VERSION" .',
    ]
    assert re.findall(r"^\s*docker push (.+)$", text, re.MULTILINE) == ['"$IMAGE:$VERSION-slim"', '"$IMAGE:$VERSION"']
    assert 'if [ "$(docker run --rm "$IMAGE:$tag" --version)" != "loupe $VERSION" ]; then' in text
    assert ":latest" not in text and "docker tag" not in text and "buildx" not in text


def test_the_registry_token_reaches_only_the_step_that_pushes_after_the_build() -> None:
    text = _publish_text()
    assert "persist-credentials: false" in text
    steps = re.split(r"\n      - ", text)
    given = [step for step in steps if "secrets." in step or "github.token" in step]
    assert len(given) == 1
    (push,) = given
    assert "docker push" in push and "docker build" not in push and "docker run" not in push
    assert steps.index(push) == len(steps) - 1
    assert 'printf \'%s\' "$REGISTRY_TOKEN" | docker login ghcr.io --username "$GITHUB_ACTOR" --password-stdin' in push


def test_no_script_in_the_publishing_workflow_has_an_expression_pasted_into_it() -> None:
    scripts = _run_scripts(_publish_text())
    assert len(scripts) == 3
    assert all("${{" not in script for script in scripts)


@pytest.mark.parametrize(
    ("tag", "passes"),
    [("v{version}", True), ("{version}", False), ("v{version}.1", False), ("v{version}; true", False)],
)
def test_the_publishing_workflows_tag_check_passes_only_the_packages_own_version(
    tmp_path: Path, tag: str, passes: bool
) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash isn't installed")
    from loupe_scan import __version__

    (script,) = [script for script in _run_scripts(_publish_text()) if "$TAG" in script]
    output = tmp_path / "output"
    result = subprocess.run(
        [bash, "-e", "-c", script],
        cwd=ROOT,
        env={
            "TAG": tag.format(version=__version__),
            "GITHUB_OUTPUT": str(output),
            "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        },
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is passes, result.stdout + result.stderr
    assert output.exists() is passes
    if passes:
        assert output.read_text(encoding="utf-8") == f"version={__version__}\n"
