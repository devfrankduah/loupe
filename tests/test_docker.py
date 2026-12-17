"""The container images: what the Dockerfile builds them from, who they run as, and the seccomp profile that lets
Chromium's sandbox start in them. Building and running them takes Docker, so CI's docker job does that."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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
RETRY = ROOT / ".github" / "scripts" / "retry.sh"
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
        "pip install --no-deps /tmp/loupe-wheel/*.whl",
    ]
    assert "pip wheel --no-deps --no-build-isolation --wheel-dir /tmp/loupe-wheel /src" in _commands(base)
    assert "--mount=type=bind,source=.,target=/src,rw" in base.arguments("RUN")[-1]
    assert _pip_installs(slim) == []
    assert _pip_installs(full) == [
        "pip install --require-hashes --only-binary :all: -r /locks/action-render-requirements.txt"
    ]
    assert "--mount=type=bind,source=.github,target=/locks" in full.arguments("RUN")[-1]


def test_the_base_takes_debians_security_fixes_before_it_installs_anything() -> None:
    base, _, _ = _dockerfile_stages()
    commands = _commands(base)
    # The base image has Debian's fixes only as of its last rebuild, and a scanner flags the ones it lacks.
    assert commands[:3] == [
        "apt-get update",
        "apt-get upgrade --yes",
        "apt-get install --yes --no-install-recommends tini",
    ]


def test_neither_image_keeps_pip_once_its_last_install_is_done() -> None:
    # pip carries its own old copies of urllib3, msgpack and setuptools, and loupe never runs it.
    _, slim, full = _dockerfile_stages()
    for stage in (slim, full):
        commands = _commands(stage)
        assert commands[-1] == "python -m pip uninstall --yes pip", stage.name
        assert not [command for command in commands[:-1] if "uninstall" in command], stage.name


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
    assert "          bash .github/scripts/retry.sh docker build --target slim --tag loupe:slim .\n" in job
    assert "          bash .github/scripts/retry.sh docker build --tag loupe:full .\n" in job
    assert re.search(r"^\s*docker build ", job, re.MULTILINE) is None
    assert 'runpy.run_path("src/loupe_scan/_version.py")["__version__"]' in job
    assert 'if [ "$(docker run --rm "${hardened[@]}" "$image" --version)" != "loupe $version" ]; then' in job


def test_ci_scans_the_test_page_with_each_image_and_renders_it_as_the_docs_say_to() -> None:
    job = _job(TESTS_WORKFLOW, "docker")
    assert "for image in loupe:slim loupe:full; do" in job
    assert (
        'docker run --rm --network host "${hardened[@]}" "$image" --allow-private-addresses --fail-on never '
        '--json "$page" > "markup-${image#loupe:}.json"'
    ) in job
    assert (
        'docker run --rm --network host "${hardened[@]}" --security-opt seccomp=docker/seccomp.json loupe:full '
        '--render --allow-private-addresses --fail-on never --json "$page" > rendered.json'
    ) in job
    assert (
        'docker run --rm --network host "${hardened[@]}" loupe:full --render --allow-private-addresses '
        '--fail-on never --json "$page" > rendered-default.json'
    ) in job
    assert "python3 -I .github/scripts/check_docker_results.py markup-slim.json markup-full.json rendered.json" in job
    assert "python3 -I .github/scripts/check_docker_results.py --unsandboxed rendered-default.json" in job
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


HARDENED = "hardened=(--read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges)"
CHECK_HARDENING = ROOT / ".github" / "scripts" / "check_container_hardening.py"


def test_ci_runs_every_container_hardened_and_checks_it_from_inside() -> None:
    job = _job(TESTS_WORKFLOW, "docker")
    assert HARDENED in job
    runs = [line.strip() for line in job.splitlines() if "docker run" in line]
    # Its version, the check inside each image, a markup scan with each, two renders and the slim image's refusal.
    assert len(runs) == 7 and all('"${hardened[@]}"' in run for run in runs), runs
    assert (
        'check=(--volume "$PWD/.github/scripts/check_container_hardening.py:/check.py:ro" --entrypoint python3)'
    ) in job
    assert 'docker run --rm "${hardened[@]}" "${check[@]}" "$image" -I /check.py' in job
    assert (
        'docker run --rm "${hardened[@]}" --security-opt seccomp=docker/seccomp.json "${check[@]}" loupe:full '
        "-I /check.py"
    ) in job


def _hardening() -> Any:
    spec = importlib.util.spec_from_file_location("check_container_hardening", CHECK_HARDENING)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HARDENED_STATUS = """Name:\tpython3
Uid:\t10001\t10001\t10001\t10001
CapInh:\t0000000000000000
CapPrm:\t0000000000000000
CapEff:\t0000000000000000
CapBnd:\t0000000000000000
CapAmb:\t0000000000000000
NoNewPrivs:\t1
Seccomp:\t2
Seccomp_filters:\t1
"""


def _writes(read_only_root: bool = True, tmp: bool | None = True) -> Any:
    return lambda path: (None if read_only_root else True) if path.startswith("/home/") else tmp


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (("CapBnd:\t0000000000000000", "CapBnd:\t00000000a80425fb"), "CapBnd is 00000000a80425fb"),
        (("CapEff:\t0000000000000000", "CapEff:\t0000000000000400"), "CapEff is 0000000000000400"),
        (("NoNewPrivs:\t1", "NoNewPrivs:\t0"), "NoNewPrivs isn't 1"),
        (("Seccomp:\t2", "Seccomp:\t0"), "Seccomp is 0, not 2"),
        (("CapAmb:\t0000000000000000\n", ""), "CapAmb is None"),
    ],
)
def test_the_hardening_check_names_each_protection_a_container_lacks(change: tuple[str, str], problem: str) -> None:
    check = _hardening()
    assert check.problems(check.status_fields(HARDENED_STATUS), 10001, _writes()) == []
    found = check.problems(check.status_fields(HARDENED_STATUS.replace(*change)), 10001, _writes())
    assert len(found) == 1 and found[0].startswith(problem), found


def test_the_hardening_check_wants_a_read_only_image_a_writable_tmp_and_the_images_user() -> None:
    check = _hardening()
    status = check.status_fields(HARDENED_STATUS)
    assert check.problems(status, 0, _writes()) == ["it runs as uid 0, not the image's user, 10001"]
    assert len(check.problems(status, 10001, _writes(read_only_root=False))) == 1
    assert check.problems(status, 10001, _writes(tmp=None)) == [
        "/tmp can't be written to, which a rendered scan needs: mount it with --tmpfs /tmp"
    ]


def test_the_hardening_check_tells_a_read_only_file_system_from_other_refusals(tmp_path: Path) -> None:
    check = _hardening()
    assert check.writable(str(tmp_path / "probe")) is True and not (tmp_path / "probe").exists()
    assert check.writable(str(tmp_path / "missing" / "probe")) is False


def test_the_results_check_holds_a_render_under_dockers_default_profile_to_the_one_note(tmp_path: Path) -> None:
    rendered = tmp_path / "rendered.json"
    for notes, passes in (([UNSANDBOXED_NOTE], True), ([], False), ([UNSANDBOXED_NOTE, "another"], False)):
        rendered.write_text(json.dumps(_page("rendered", 11, 6, notes)), encoding="utf-8")
        assert (_check_results("--unsandboxed", rendered).returncode == 0) is passes, notes
    # The script runs outside the package, so it has its own copy of the note, held here to the package's.
    (copy,) = [
        ast.literal_eval(node.value)
        for node in ast.parse(CHECK_RESULTS.read_text(encoding="utf-8")).body
        if isinstance(node, ast.Assign) and [ast.unparse(target) for target in node.targets] == ["UNSANDBOXED_NOTE"]
    ]
    assert copy == UNSANDBOXED_NOTE


def test_ci_expects_the_slim_image_to_refuse_to_render_with_loupes_own_message(monkeypatch: pytest.MonkeyPatch) -> None:
    phrase = "Rendered scans need Playwright"
    assert f'if ! grep -qF "{phrase}" slim-render.txt; then' in _job(TESTS_WORKFLOW, "docker")
    # As in the slim image, where Playwright isn't installed.
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    with pytest.raises(RenderSetupError) as raised, open_renderer(None):
        pass
    assert str(raised.value).startswith(phrase)


def _check_results(*arguments: Path | str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(CHECK_RESULTS), *map(str, arguments)], capture_output=True, text=True
    )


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


def _publish_job(name: str) -> str:
    return _job(PUBLISH_WORKFLOW, name)


def _steps(job: str) -> list[str]:
    return re.split(r"\n      - ", job)[1:]


def test_the_build_can_read_the_repository_and_write_packages_and_only_signing_can_ask_for_an_id_token() -> None:
    text = _publish_text()
    assert "\npermissions: {}\n" in text
    granted = re.findall(r"^\s*([\w-]+): (?:read|write|read-all|write-all)(?:\s+#.*)?$", text, re.MULTILINE)
    assert granted == ["contents", "packages", "packages", "id-token"]
    publish = _publish_job("publish")
    assert "    permissions:\n      contents: read\n      packages: write # push the two images to ghcr.io\n" in publish
    assert "id-token" not in publish
    sign = _publish_job("sign")
    assert "    needs: publish\n" in sign
    assert re.search(r"    permissions:\n      packages: write # .+\n(?:\s*#.*\n)*      id-token: write # .+\n", sign)


def test_it_checks_each_image_without_attestations_then_pushes_it_with_an_sbom_and_max_provenance() -> None:
    text = _publish_text()
    assert "      IMAGE: ghcr.io/devfrankduah/loupe\n" in text
    # Each build pulls from Docker Hub, so each runs through retry.sh, and none runs without it.
    assert re.search(r"^\s*docker buildx build ", text, re.MULTILINE) is None
    assert re.findall(r"^\s*bash \.github/scripts/retry\.sh docker buildx build (.+)$", text, re.MULTILINE) == [
        '--target slim --tag "$IMAGE:$VERSION-slim" --provenance=false --sbom=false --load .',
        '--tag "$IMAGE:$VERSION" --provenance=false --sbom=false --load .',
        '--target slim --tag "$IMAGE:$VERSION-slim" --attest "$SBOM" --provenance=mode=max'
        ' --metadata-file "$RUNNER_TEMP/slim.json" --push .',
        '--tag "$IMAGE:$VERSION" --attest "$SBOM" --provenance=mode=max --metadata-file "$RUNNER_TEMP/full.json" --push .',
    ]
    assert 'if [ "$(docker run --rm "$IMAGE:$tag" --version)" != "loupe $VERSION" ]; then' in text
    assert re.search(r"^\s*docker (?:build|push|tag) ", text, re.MULTILINE) is None
    assert ":latest" not in text and "build-arg" not in text


def test_the_builder_and_the_sbom_scanner_are_pinned_by_digest() -> None:
    text = _publish_text()
    (builder,) = re.findall(r"--driver-opt image=(\S+)", text)
    assert builder.startswith("moby/buildkit:v") and _pinned(builder), builder
    assert "docker buildx create --name loupe --driver docker-container --use" in text
    # Starting the builder pulls BuildKit's image, so it starts here, through retry.sh, not in the first build.
    assert "\n          bash .github/scripts/retry.sh docker buildx inspect --bootstrap loupe\n" in text
    (generator,) = re.findall(r"SBOM: type=sbom,generator=(\S+)", text)
    assert generator.startswith("docker/buildkit-syft-scanner:") and _pinned(generator), generator


def test_the_registry_token_reaches_only_the_step_that_pushes_after_the_build_and_the_step_that_signs() -> None:
    text = _publish_text()
    assert "persist-credentials: false" in text
    assert text.count("secrets.GITHUB_TOKEN") == 2 and "github.token" not in text
    publish = _steps(_publish_job("publish"))
    given = [step for step in publish if "secrets." in step]
    assert len(given) == 1
    (push,) = given
    assert publish.index(push) == len(publish) - 1
    assert "--push ." in push and "--load" not in push and "docker run" not in push and "cosign" not in push
    sign = _steps(_publish_job("sign"))
    assert [step for step in sign if "secrets." in step] == [sign[-1]]
    for step in (push, sign[-1]):
        assert (
            'printf \'%s\' "$REGISTRY_TOKEN" | docker login ghcr.io --username "$GITHUB_ACTOR" --password-stdin' in step
        )
        assert step.rstrip().endswith("docker logout ghcr.io") or "docker logout ghcr.io\n" in step


def test_the_sign_job_signs_by_digest_only_what_the_publish_job_pushed() -> None:
    publish = _publish_job("publish")
    assert "      slim: ${{ steps.push.outputs.slim }}\n      full: ${{ steps.push.outputs.full }}\n" in publish
    assert "        id: push\n" in publish
    sign = _publish_job("sign")
    assert "SLIM_DIGEST: ${{ needs.publish.outputs.slim }}" in sign
    assert "FULL_DIGEST: ${{ needs.publish.outputs.full }}" in sign
    assert re.findall(r"^\s*cosign (.+)$", sign, re.MULTILINE) == [
        'sign --yes "$IMAGE@$SLIM_DIGEST"',
        'sign --yes "$IMAGE@$FULL_DIGEST"',
    ]
    assert "--key" not in sign and "sigstore/cosign-installer@" in sign


def _stubs(directory: Path, log: Path, metadata: dict[str, str]) -> dict[str, str]:
    """A docker and a cosign that log their arguments, and a docker build that writes the metadata file it's given."""
    directory.mkdir()
    for name in ("docker", "cosign"):
        stub = directory / name
        stub.write_text(
            "#!/bin/bash\n"
            f'echo "{name} $*" >> "{log}"\n'
            'previous=""\n'
            'for argument in "$@"; do\n'
            '  if [ "$previous" = "--metadata-file" ]; then\n'
            '    case "$argument" in\n'
            + "".join(
                f"      */{variant}.json) printf '%s' '{content}' > \"$argument\" ;;\n"
                for variant, content in metadata.items()
            )
            + "    esac\n"
            "  fi\n"
            '  previous="$argument"\n'
            "done\n"
            # docker login reads the token from its input.
            'if [ "$1" = login ]; then cat > /dev/null; fi\n',
            encoding="utf-8",
        )
        stub.chmod(0o755)
    return {"PATH": f"{directory}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}


DIGEST = "sha256:" + "ab" * 32


def _push(
    tmp_path: Path, slim: str, full: str, refusals: int = 0
) -> tuple[subprocess.CompletedProcess[str], str, Path]:
    """Runs the push step with stand-ins for docker and sleep, docker's first `refusals` builds failing as a registry
    that refuses a pull would. Gives the result, what docker and sleep were asked to do, and the step's outputs."""
    bash, jq = shutil.which("bash"), shutil.which("jq", path="/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin")
    if bash is None or jq is None:
        pytest.skip("bash or jq isn't installed")
    (script,) = [script for script in _run_scripts(_publish_text()) if "--push" in script]
    log, output, refused = tmp_path / "log", tmp_path / "output", tmp_path / "refused"
    stubs = _stubs(tmp_path / "bin", log, {"slim": slim, "full": full})
    (tmp_path / "bin" / "docker").rename(tmp_path / "bin" / "docker-stand-in")
    for name, body in (
        (
            "docker",
            f'if [ "$1 $2" = "buildx build" ] && [ "$(wc -l < "{refused}")" -lt {refusals} ]; then\n'
            f'  echo refused >> "{refused}"\n  echo "docker $* (refused)" >> "{log}"\n  exit 1\nfi\n'
            f'exec "{tmp_path}/bin/docker-stand-in" "$@"\n',
        ),
        ("sleep", f'echo "sleep $*" >> "{log}"\n'),
    ):
        (tmp_path / "bin" / name).write_text("#!/bin/bash\n" + body, encoding="utf-8")
        (tmp_path / "bin" / name).chmod(0o755)
    refused.touch()
    result = subprocess.run(
        [bash, "-e", "-o", "pipefail", "-c", script],
        # The step runs retry.sh from the checkout, as the workflow does.
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        env={
            **stubs,
            "IMAGE": "ghcr.io/devfrankduah/loupe",
            "VERSION": "1.2.3",
            "SBOM": "type=sbom",
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_OUTPUT": str(output),
            "GITHUB_ACTOR": "someone",
            "REGISTRY_TOKEN": "not-a-real-token",
        },
        capture_output=True,
        text=True,
    )
    return result, log.read_text(encoding="utf-8"), output


@pytest.mark.parametrize(
    ("slim", "full", "passes"),
    [
        (
            json.dumps({"containerimage.digest": DIGEST}),
            json.dumps({"containerimage.digest": "sha256:" + "cd" * 32}),
            True,
        ),
        (json.dumps({}), json.dumps({"containerimage.digest": DIGEST}), False),
        (json.dumps({"containerimage.digest": DIGEST}), json.dumps({"containerimage.digest": "sha256:abc"}), False),
        (json.dumps({"containerimage.digest": DIGEST + "\nfull=sha256:" + "0" * 64}), json.dumps({}), False),
    ],
)
def test_the_push_passes_on_each_images_digest_and_fails_without_one(
    tmp_path: Path, slim: str, full: str, passes: bool
) -> None:
    result, log, output = _push(tmp_path, slim, full)
    assert (result.returncode == 0) is passes, result.stdout + result.stderr
    if passes:
        assert output.read_text(encoding="utf-8") == f"slim={DIGEST}\nfull=sha256:{'cd' * 32}\n"
    else:
        assert "didn't report a digest" in result.stdout
        assert not output.exists() or "full=" not in output.read_text(encoding="utf-8")
    assert "not-a-real-token" not in log


@pytest.mark.parametrize(
    ("refusals", "passes", "waits"),
    [(1, True, ["15"]), (3, True, ["15", "45", "135"]), (4, False, ["15", "45", "135"])],
)
def test_the_push_tries_a_refused_build_again_and_passes_on_what_the_last_try_pushed(
    tmp_path: Path, refusals: int, passes: bool, waits: list[str]
) -> None:
    full = "sha256:" + "cd" * 32
    result, log, output = _push(
        tmp_path,
        json.dumps({"containerimage.digest": DIGEST}),
        json.dumps({"containerimage.digest": full}),
        refusals,
    )
    assert (result.returncode == 0) is passes, result.stdout + result.stderr
    assert [line.split()[1] for line in log.splitlines() if line.startswith("sleep ")] == waits
    builds = [line for line in log.splitlines() if line.startswith("docker buildx build")]
    assert sum(line.endswith("(refused)") for line in builds) == refusals
    if passes:
        assert output.read_text(encoding="utf-8") == f"slim={DIGEST}\nfull={full}\n"
        assert [line for line in builds if not line.endswith("(refused)")] == [
            "docker buildx build --target slim --tag ghcr.io/devfrankduah/loupe:1.2.3-slim --attest type=sbom"
            f" --provenance=mode=max --metadata-file {tmp_path}/slim.json --push .",
            "docker buildx build --tag ghcr.io/devfrankduah/loupe:1.2.3 --attest type=sbom"
            f" --provenance=mode=max --metadata-file {tmp_path}/full.json --push .",
        ]
    else:
        assert not output.exists() and "All 4 tries failed." in result.stderr
        assert "docker logout ghcr.io" not in log


def _retry(
    tmp_path: Path, failures: int, *arguments: str
) -> tuple[subprocess.CompletedProcess[str], list[str], list[str]]:
    """Runs retry.sh on a stand-in command that fails with exit code 7 its first `failures` times, with a stand-in
    sleep. Gives the result, the arguments the command got on each run, and each wait sleep was asked for."""
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash isn't installed")
    stand_ins = tmp_path / "bin"
    stand_ins.mkdir()
    runs, waits = tmp_path / "runs", tmp_path / "waits"
    runs.touch()
    waits.touch()
    (stand_ins / "flaky").write_text(
        "#!/bin/bash\n"
        f'printf \'[%s]\' "$@" >> "{runs}"\n'
        f'echo >> "{runs}"\n'
        f'if [ "$(wc -l < "{runs}")" -le {failures} ]; then exit 7; fi\n',
        encoding="utf-8",
    )
    (stand_ins / "sleep").write_text(f'#!/bin/bash\necho "$*" >> "{waits}"\n', encoding="utf-8")
    for stand_in in stand_ins.iterdir():
        stand_in.chmod(0o755)
    result = subprocess.run(
        [bash, str(RETRY), *arguments],
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        env={"PATH": f"{stand_ins}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    return result, runs.read_text(encoding="utf-8").splitlines(), waits.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(
    ("failures", "exit_code", "waits"),
    [(0, 0, []), (1, 0, ["15"]), (3, 0, ["15", "45", "135"]), (4, 7, ["15", "45", "135"]), (9, 7, ["15", "45", "135"])],
)
def test_retry_tries_up_to_four_times_waiting_longer_each_time_and_exits_as_the_last_try_did(
    tmp_path: Path, failures: int, exit_code: int, waits: list[str]
) -> None:
    result, runs, waited = _retry(tmp_path, failures, "flaky", "--push", ".")
    assert result.returncode == exit_code, result.stderr
    assert runs == ["[--push][.]"] * min(failures + 1, 4)
    assert waited == waits
    assert result.stderr.count("failed with exit code 7. Trying again in") == len(waits)
    assert ("All 4 tries failed." in result.stderr) is (exit_code != 0)


def test_retry_hands_the_command_its_arguments_as_they_are_and_prints_none_of_them(tmp_path: Path) -> None:
    arguments = ("flaky", "two words", "$(touch injected)", "--password=not-a-real-token", "")
    result, runs, _ = _retry(tmp_path, 1, *arguments)
    assert result.returncode == 0
    assert runs == ["[two words][$(touch injected)][--password=not-a-real-token][]"] * 2
    assert not (tmp_path / "injected").exists()
    assert "not-a-real-token" not in result.stdout + result.stderr and "two words" not in result.stderr


def test_retry_without_a_command_runs_nothing_and_fails(tmp_path: Path) -> None:
    result, runs, waits = _retry(tmp_path, 0)
    assert result.returncode == 2 and "Usage" in result.stderr
    assert runs == [] and waits == []


@pytest.mark.parametrize(
    ("slim", "full", "passes"),
    [
        (DIGEST, "sha256:" + "cd" * 32, True),
        ("", DIGEST, False),
        (DIGEST, "sha256:" + "CD" * 32, False),
        (DIGEST, DIGEST + " --key=evil", False),
        ("latest", DIGEST, False),
    ],
)
def test_signing_refuses_anything_but_two_digests_and_signs_nothing_then(
    tmp_path: Path, slim: str, full: str, passes: bool
) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash isn't installed")
    (script,) = [script for script in _run_scripts(_publish_text()) if "cosign sign" in script]
    log = tmp_path / "log"
    log.touch()
    result = subprocess.run(
        [bash, "-e", "-o", "pipefail", "-c", script],
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        env={
            **_stubs(tmp_path / "bin", log, {}),
            "IMAGE": "ghcr.io/devfrankduah/loupe",
            "SLIM_DIGEST": slim,
            "FULL_DIGEST": full,
            "GITHUB_ACTOR": "someone",
            "REGISTRY_TOKEN": "not-a-real-token",
        },
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is passes, result.stdout + result.stderr
    signed = [line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("cosign ")]
    if passes:
        assert signed == [
            f"cosign sign --yes ghcr.io/devfrankduah/loupe@{slim}",
            f"cosign sign --yes ghcr.io/devfrankduah/loupe@{full}",
        ]
    else:
        assert signed == [] and "docker login" not in log.read_text(encoding="utf-8")


def test_no_script_in_the_publishing_workflow_has_an_expression_pasted_into_it() -> None:
    scripts = _run_scripts(_publish_text())
    assert len(scripts) == 6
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
