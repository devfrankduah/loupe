"""Every pip install in the workflows and the Dockerfile is pinned as OpenSSF Scorecard's Pinned-Dependencies check
counts it, and the locks CI and the release install from carry a hash for every package."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from .test_action import _declared, _pins, _requirements
from .test_docker import _commands, _dockerfile_stages

ROOT = Path(__file__).parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
TEST_LOCK = ROOT / ".github" / "test-requirements.txt"
RELEASE_LOCK = ROOT / ".github" / "release-requirements.txt"
SECURITY_LOCK = ROOT / ".github" / "security-requirements.txt"

# The pip install options whose next word is their value, not a package.
_TAKES_A_VALUE = {"-r", "--requirement", "-c", "--constraint", "--only-binary", "--no-binary"}
_REMOTE = re.compile(r"^(?:git|svn|hg|bzr)\+|^[a-z]+://")
_MENTIONS_PIP_INSTALL = re.compile(r"\bpip3?\b.*\binstall\b")


def _install_arguments(command: str) -> list[str] | None:
    """What follows install in a pip install command, or None for any other command."""
    words = shlex.split(command)
    if len(words) >= 2 and Path(words[0]).name in ("pip", "pip3") and words[1] == "install":
        return words[2:]
    if (
        len(words) >= 4
        and re.fullmatch(r"python[\d.]*", Path(words[0]).name)
        and words[1:4] == ["-m", "pip", "install"]
    ):
        return words[4:]
    return None


def _pinned(arguments: list[str]) -> bool:
    """Whether the install takes only what a lock pins by hash, or, without resolving dependencies, only local wheels
    or a local editable source.

    That's Scorecard 5.7's rule made stricter: Scorecard passes a package named beside --require-hashes, and a wheel
    or editable source fetched from a URL.
    """
    hashes = no_deps = False
    packages: list[str] = []
    editables: list[str] = []
    words = iter(arguments)
    for word in words:
        if word == "--require-hashes":
            hashes = True
        elif word == "--no-deps":
            no_deps = True
        elif word in ("-e", "--editable"):
            editables.append(next(words))
        elif word in _TAKES_A_VALUE:
            next(words)
        elif not word.startswith("-"):
            packages.append(word)
    if hashes:
        return not packages and not editables
    local = all(_REMOTE.search(source) is None for source in packages + editables)
    return no_deps and local and bool(packages or editables) and all(name.endswith(".whl") for name in packages)


def _scripts(text: str) -> list[str]:
    """The script of every run: step in a workflow, whether on the run: line or in a block under it."""
    scripts: list[str] = []
    lines = text.splitlines()
    for number, line in enumerate(lines):
        match = re.match(r"^(\s*)(?:- )?run: (.*)$", line)
        if match is None:
            continue
        if match.group(2).strip() not in ("|", "|-", ">", ">-"):
            scripts.append(match.group(2))
            continue
        indent = len(match.group(1))
        body: list[str] = []
        for following in lines[number + 1 :]:
            if following.strip() and len(following) - len(following.lstrip()) <= indent:
                break
            body.append(following)
        scripts.append("\n".join(body))
    return scripts


def _installs() -> list[tuple[str, str]]:
    """(file, command) for every pip install a workflow or the Dockerfile runs."""
    found: list[tuple[str, str]] = []
    for workflow in sorted(WORKFLOWS.glob("*.yml")):
        for script in _scripts(workflow.read_text(encoding="utf-8")):
            for command in re.split(r"&&|\|\||;|\||\n", script.replace("\\\n", " ")):
                # Splitting on ; and | can leave another command's quotes unbalanced, so only a command that
                # could be a pip install is parsed.
                if _MENTIONS_PIP_INSTALL.search(command) and _install_arguments(command) is not None:
                    found.append((workflow.name, command.strip()))
    for stage in _dockerfile_stages():
        found.extend(("Dockerfile", command) for command in _commands(stage) if _install_arguments(command) is not None)
    return found


@pytest.mark.parametrize(
    ("command", "pinned"),
    [
        ("pip install --require-hashes -r .github/test-requirements.txt", True),
        ("pip install --no-deps --no-build-isolation -e .", True),
        ("python -m pip install --require-hashes -r .github/release-requirements.txt", True),
        ("pip install --require-hashes --only-binary :all: -r /src/.github/action-requirements.txt", True),
        ("pip install --no-deps /tmp/loupe-wheel/*.whl", True),
        # What 0.9.0's workflows and Dockerfile ran, which Scorecard flagged.
        ('pip install -e ".[test,render,mcp]" "mypy==2.4.1" types-jsonschema "ruff==0.17.6"', False),
        ('pip install "coverage==7.18.0"', False),
        ("python -m pip install build==1.6.1 twine==7.0.0", False),
        ("pip install --no-deps --no-build-isolation /src", False),
        # Ones Scorecard passes.
        ("pip install --require-hashes -r .github/test-requirements.txt requests", False),
        ("pip install --no-deps -e git+https://example.invalid/package.git@" + "a" * 40, False),
        ("pip install --no-deps https://example.invalid/package-1.0-py3-none-any.whl", False),
        ("pip install --no-deps", False),
    ],
)
def test_the_rule_passes_only_an_install_with_nothing_unpinned(command: str, pinned: bool) -> None:
    arguments = _install_arguments(command)
    assert arguments is not None
    assert _pinned(arguments) is pinned


def test_only_pip_install_commands_are_read_as_installs() -> None:
    assert _install_arguments("pip wheel --no-deps --wheel-dir /tmp/loupe-wheel /src") is None
    assert _install_arguments('echo "pip install loupe-scan"') is None
    assert _install_arguments('"$venv/bin/python" -m pip install --require-hashes -r "$lock"') == [
        "--require-hashes",
        "-r",
        "$lock",
    ]


def test_every_pip_install_in_the_workflows_and_the_dockerfile_is_pinned() -> None:
    installs = _installs()
    assert {file for file, _ in installs} == {"tests.yml", "release.yml", "Dockerfile"}
    unpinned = [(file, command) for file, command in installs if not _pinned(_install_arguments(command) or [])]
    assert unpinned == []


def test_the_test_lock_hashes_every_package_and_holds_what_ci_installs() -> None:
    from packaging.specifiers import SpecifierSet

    pins = _pins(TEST_LOCK)
    wanted = [
        *_requirements(_declared("dependencies")),
        *_requirements(_declared("requires")),
        *_requirements(_declared("test")),
        *_requirements(_declared("render")),
        *_requirements(_declared("mcp")),
    ]
    for name, specifier in wanted:
        assert name in pins, name
        assert SpecifierSet(specifier).contains(pins[name][0]), (name, pins[name][0], specifier)
    assert {"mypy", "ruff", "types-jsonschema", "coverage"} <= set(pins)
    assert all(hashes > 0 for _, hashes in pins.values())


def test_the_release_lock_hashes_every_package_and_holds_the_backend_the_build_uses() -> None:
    from packaging.specifiers import SpecifierSet

    pins = _pins(RELEASE_LOCK)
    assert {"build", "twine", "setuptools"} <= set(pins)
    ((name, specifier),) = _requirements(_declared("requires"))
    assert SpecifierSet(specifier).contains(pins[name][0])
    assert all(hashes > 0 for _, hashes in pins.values())


def test_the_security_lock_hashes_every_package_and_holds_the_tools_ci_runs() -> None:
    pins = _pins(SECURITY_LOCK)
    assert {"zizmor", "pip-audit"} <= set(pins)
    assert all(hashes > 0 for _, hashes in pins.values())
