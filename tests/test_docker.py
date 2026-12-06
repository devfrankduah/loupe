"""The container images: what the Dockerfile builds them from, who they run as, and the seccomp profile that lets
Chromium's sandbox start in them. Building and running them takes Docker, so CI's docker job does that."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).parent.parent
DOCKERFILE = ROOT / "Dockerfile"
DOCKERIGNORE = ROOT / ".dockerignore"
SECCOMP = ROOT / "docker" / "seccomp.json"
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
