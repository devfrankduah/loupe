"""Every pip install in the workflows and the Dockerfile is pinned as OpenSSF Scorecard's Pinned-Dependencies check
counts it, the locks CI and the release install from carry a hash for every package and hold nothing else, and CI
compiles each lock again to check it pins what its command does."""

from __future__ import annotations

import importlib.util
import json
import re
import shlex
import sys
from pathlib import Path
from typing import Any

import pytest
from packaging.markers import InvalidMarker, Marker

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
    assert {"zizmor", "pip-audit", "uv"} <= set(pins)
    assert all(hashes > 0 for _, hashes in pins.values())


# What a lock holds, and the check that compiles it again

LOCK_FILES = sorted((ROOT / ".github").glob("*-requirements.txt"))
CHECK_LOCKS = ROOT / ".github" / "scripts" / "check_locks.py"
_UV_HEADER = "# This file was autogenerated by uv via the following command:"
_PIN_LINE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9.+!]+(?: ; (?P<marker>[^\\]+))? \\")
_HASH_LINE = re.compile(r"    --hash=sha256:[0-9a-f]{64}(?: \\)?")


def _lock_problems(text: str) -> list[str]:
    """What, in a lock, isn't uv's header, a comment, or a pin of one version followed by its SHA-256 hashes.

    pip reads an option on a line of its own, such as an index URL, a link or another file, and a requirement given
    by URL or as an editable source, so a lock holding only these can install nothing but the versions it pins, from
    PyPI, as files with the hashes it lists.
    """
    lines = text.splitlines()
    problems = [] if lines[:1] == [_UV_HEADER] else ["it doesn't start with uv's header"]
    hashing = False
    for number, line in enumerate(lines, 1):
        if hashing:
            hashing = line.endswith(" \\")
            if _HASH_LINE.fullmatch(line) is None:
                problems.append(f"line {number} should be a hash: {line}")
                hashing = False
        elif pin := _PIN_LINE.fullmatch(line):
            hashing = True
            try:
                Marker(pin.group("marker") or "python_version >= '0'")
            except InvalidMarker:
                problems.append(f"line {number} has a marker pip can't read: {line}")
        elif not line.lstrip().startswith("#"):
            problems.append(f"line {number} isn't a pin, a hash or a comment: {line}")
    if hashing:
        problems.append("it ends in the middle of a pin's hashes")
    return problems


def test_every_lock_holds_only_uvs_header_comments_and_pins_with_their_hashes() -> None:
    assert [lock.name for lock in LOCK_FILES] == [
        "action-render-requirements.txt",
        "action-requirements.txt",
        "release-requirements.txt",
        "security-requirements.txt",
        "test-requirements.txt",
    ]
    assert {lock.name: _lock_problems(lock.read_text(encoding="utf-8")) for lock in LOCK_FILES} == {
        lock.name: [] for lock in LOCK_FILES
    }


HASH = "    --hash=sha256:" + "a" * 64


@pytest.mark.parametrize(
    ("lines", "problem"),
    [
        (["--extra-index-url https://example.invalid/simple"], "line 3 isn't a pin, a hash or a comment"),
        (["--index-url https://example.invalid/simple"], "line 3 isn't a pin, a hash or a comment"),
        (["-i https://example.invalid/simple"], "line 3 isn't a pin, a hash or a comment"),
        (["--find-links https://example.invalid/wheels"], "line 3 isn't a pin, a hash or a comment"),
        (["--trusted-host example.invalid"], "line 3 isn't a pin, a hash or a comment"),
        (["-r other-requirements.txt"], "line 3 isn't a pin, a hash or a comment"),
        (["-e git+https://example.invalid/package.git#egg=package"], "line 3 isn't a pin, a hash or a comment"),
        (["package @ https://example.invalid/package-1.0-py3-none-any.whl \\", HASH], "line 3 isn't a pin"),
        (["https://example.invalid/package-1.0-py3-none-any.whl"], "line 3 isn't a pin, a hash or a comment"),
        (["package>=1.0 \\", HASH], "line 3 isn't a pin, a hash or a comment"),
        (["package==1.* \\", HASH], "line 3 isn't a pin, a hash or a comment"),
        (["package==1.0"], "line 3 isn't a pin, a hash or a comment"),
        (["package==1.0 \\", "    # via nothing"], "line 4 should be a hash"),
        (["package==1.0 \\", "    --hash=md5:" + "a" * 32], "line 4 should be a hash"),
        (["package==1.0 \\", "    --hash=sha256:" + "a" * 63], "line 4 should be a hash"),
        (["package==1.0 \\", HASH + " \\", "--extra-index-url https://example.invalid/simple"], "line 5 should be"),
        (["package==1.0 ; python_version >>= '3' \\", HASH], "line 3 has a marker pip can't read"),
        ([HASH], "line 3 isn't a pin, a hash or a comment"),
        ([""], "line 3 isn't a pin, a hash or a comment"),
    ],
)
def test_a_lock_holding_anything_else_is_refused(lines: list[str], problem: str) -> None:
    header = [_UV_HEADER, "#    uv pip compile x.in --generate-hashes -o x.txt"]
    good = ["good==1.0 ; python_full_version < '3.11' \\", HASH + " \\", HASH, "    # via -r x.in"]
    assert _lock_problems("\n".join(header + good)) == []
    found = _lock_problems("\n".join(header + lines + good))
    assert found and found[0].startswith(problem), found


def test_a_lock_without_uvs_header_or_ending_inside_a_pins_hashes_is_refused() -> None:
    assert _lock_problems("good==1.0 \\\n" + HASH) == ["it doesn't start with uv's header"]
    unfinished = [_UV_HEADER, "#    uv pip compile x.in --generate-hashes -o x.txt", "package==1.0 \\", HASH + " \\"]
    assert _lock_problems("\n".join(unfinished)) == ["it ends in the middle of a pin's hashes"]


def _check_locks() -> Any:
    spec = importlib.util.spec_from_file_location("check_locks", CHECK_LOCKS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_each_lock_names_the_command_contributing_gives_for_it_and_that_command_writes_it() -> None:
    contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    documented = sorted(line for line in contributing.splitlines() if line.startswith("uv pip compile "))
    check_locks = _check_locks()
    headers: list[str] = []
    for lock in LOCK_FILES:
        text = lock.read_text(encoding="utf-8")
        headers.append(shlex.join(check_locks.compile_command(lock, text)))
    assert sorted(headers) == documented


def _lock(tmp_path: Path, pins: list[str], name: str = "x-requirements.txt") -> Path:
    """A lock in tmp_path whose header's command writes it, pinning each of pins with one hash."""
    lock = tmp_path / name
    body = "".join(f"{pin} \\\n{HASH}\n    # via -r x.in\n" for pin in pins)
    lock.write_text(f"{_UV_HEADER}\n#    uv pip compile x.in --generate-hashes -o {lock}\n{body}", encoding="utf-8")
    return lock


def _stand_in_uv(tmp_path: Path, change: str = "") -> tuple[Path, Path]:
    """A uv that records its arguments and where it ran, a line each time, then runs change on the text of the file
    it writes.

    Returns the stand-in and the file it records to.
    """
    record, script, uv = tmp_path / "uv-ran.json", tmp_path / "uv.py", tmp_path / "uv"
    script.write_text(
        f"""import json, os, sys
from pathlib import Path
arguments = sys.argv[1:]
with open({str(record)!r}, "a") as runs:
    runs.write(json.dumps({{"arguments": arguments, "cwd": os.getcwd()}}) + "\\n")
output = Path(arguments[arguments.index("-o") + 1])
text = output.read_text()
{change}
output.write_text(text)
""",
        encoding="utf-8",
    )
    # A shell script runs it, since a #! line can't name a Python whose path has a space in it.
    uv.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
    uv.chmod(0o755)
    return uv, record


def test_the_lock_check_passes_a_lock_whose_command_pins_the_same_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lock = _lock(tmp_path, ["Foo_Bar==1.0", "baz==2.0"])
    before = lock.read_text(encoding="utf-8")
    # The header's paths are from the repository's root, wherever the check runs from.
    monkeypatch.chdir(tmp_path)
    # The names as PyPI compares them, new hashes and new comments change nothing.
    uv, record = _stand_in_uv(
        tmp_path,
        'text = text.replace("Foo_Bar==", "foo-bar==").replace("a" * 64, "b" * 64).replace("x.in", "y.in")',
    )
    assert _check_locks().main(["--uv", str(uv), str(lock)]) == 0
    assert capsys.readouterr().out == f"{lock}: its command pins the same 2 packages\n"
    assert lock.read_text(encoding="utf-8") == before
    (ran,) = [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]
    assert ran["cwd"] == str(ROOT.resolve())
    copy = ran["arguments"][5]
    assert ran["arguments"] == ["pip", "compile", "x.in", "--generate-hashes", "-o", copy, "--no-config", "--quiet"]
    assert Path(copy).name == lock.name and Path(copy).parent != lock.parent


def test_the_lock_check_names_each_pin_the_lock_and_its_command_dont_share(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lock = _lock(tmp_path, ["kept==1.0", "moved==1.0", "dropped==3.0"])
    uv, _ = _stand_in_uv(
        tmp_path,
        'text = text.replace("moved==1.0", "moved==1.1").replace("dropped==3.0", "added==4.0")',
    )
    assert _check_locks().main(["--uv", str(uv), str(lock)]) == 1
    assert capsys.readouterr().out.splitlines() == [
        f"{lock}: its command pins other packages than it does",
        "  the lock pins dropped==3.0, its command doesn't",
        "  the lock pins moved==1.0, its command doesn't",
        "  its command pins added==4.0, the lock doesn't",
        "  its command pins moved==1.1, the lock doesn't",
    ]


@pytest.mark.parametrize(
    ("header", "problem"),
    [
        ([], "it doesn't start with the header uv pip compile writes"),
        (
            ["# This file was autogenerated by pip-compile", "#    uv pip compile x.in -o {lock}"],
            "it doesn't start with the header uv pip compile writes",
        ),
        ([_UV_HEADER, "#    pip-compile x.in -o {lock}"], "its header names a command other than uv pip compile"),
        ([_UV_HEADER, "#    uv pip compile 'x.in -o {lock}"], "its header's command can't be read: No closing"),
        ([_UV_HEADER, "#    uv pip compile x.in -o .github/test-requirements.txt"], "its header's command doesn't"),
        ([_UV_HEADER, "#    uv pip compile x.in -o {lock} --output-file {lock}"], "its header's command doesn't"),
        ([_UV_HEADER, "#    uv pip compile x.in {lock}"], "its header's command doesn't write this lock"),
        ([_UV_HEADER, "#    uv pip compile x.in {lock} -o"], "its header's command doesn't write this lock"),
    ],
)
def test_the_lock_check_compiles_no_lock_whose_header_doesnt_say_uv_writes_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], header: list[str], problem: str
) -> None:
    lock = tmp_path / "bad-requirements.txt"
    lines = [line.format(lock=lock) for line in header] + ["package==1.0 \\", HASH]
    lock.write_text("\n".join(lines) + "\n", encoding="utf-8")
    good = _lock(tmp_path, ["package==1.0"])
    uv, record = _stand_in_uv(tmp_path)
    assert _check_locks().main(["--uv", str(uv), str(lock), str(good)]) == 1
    bad, after = capsys.readouterr().out.splitlines()
    assert bad.startswith(f"{lock}: {problem}"), bad
    # It goes on to the next lock, and compiled only that one.
    assert after == f"{good}: its command pins the same 1 packages"
    (ran,) = [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]
    assert ran["arguments"][5] != str(lock)


def test_the_lock_check_fails_with_what_uv_said_when_uv_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lock = _lock(tmp_path, ["package==1.0"])
    uv, _ = _stand_in_uv(tmp_path, 'sys.exit("error: no network")')
    assert _check_locks().main(["--uv", str(uv), str(lock)]) == 1
    assert capsys.readouterr().out == f"{lock}: uv pip compile failed: error: no network\n"


def test_the_lock_check_says_where_to_get_uv_when_there_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(SystemExit) as exited:
        _check_locks().main([str(_lock(tmp_path, ["package==1.0"]))])
    assert exited.value.code == 2
    assert "no uv on PATH: install .github/security-requirements.txt, or pass --uv" in capsys.readouterr().err
