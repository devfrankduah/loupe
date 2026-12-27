"""The release workflow: it publishes to PyPI only when a GitHub release is published, with trusted publishing."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from loupe_scan import __version__

ROOT = Path(__file__).parent.parent
RELEASE = ROOT / ".github" / "workflows" / "release.yml"


def _text() -> str:
    return RELEASE.read_text(encoding="utf-8")


def _job(name: str) -> str:
    text = _text()
    start = text.index(f"\n  {name}:\n")
    following = re.search(r"\n  [\w-]+:\n", text[start + 1 :])
    return text[start : start + 1 + following.start()] if following else text[start:]


def _run_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^(\s*)(?:- )?run: \|$", line)
        if match is None:
            continue
        indent = len(match.group(1))
        block = [following for following in lines[index + 1 :] if following.strip()]
        body: list[str] = []
        for following in block:
            if len(following) - len(following.lstrip()) <= indent:
                break
            body.append(following)
        blocks.append("\n".join(body))
    return blocks


def test_only_a_published_release_runs_it() -> None:
    text = _text()
    assert "\non:\n  release:\n    types: [published]\n\n" in text
    for trigger in ("push:", "pull_request", "workflow_dispatch", "schedule:", "workflow_run", "workflow_call"):
        assert trigger not in text, trigger


def test_only_the_publish_and_attach_jobs_can_ask_for_an_id_token_and_only_publish_runs_in_the_pypi_environment() -> (
    None
):
    text = _text()
    assert "\npermissions: {}\n" in text
    assert text.count("id-token: write") == 2
    build, publish, attach = _job("build"), _job("publish"), _job("attach")
    assert "id-token: write" in publish and "id-token: write" in attach
    assert "    environment:\n      name: pypi\n" in publish
    assert text.count("environment:") == 1
    assert "pypa/gh-action-pypi-publish@" in publish
    assert "needs: build" in publish
    assert "id-token" not in build
    # The job that attaches the files is the only one that may change the release, and runs once PyPI has them.
    assert text.count("contents: write") == 1 and "      contents: write # " in attach
    assert "needs: publish" in attach


def test_the_publish_names_its_pep_740_attestations_so_a_new_default_cant_drop_them() -> None:
    (publish_step,) = [step for step in _job("publish").split("\n      - ") if "pypa/gh-action-pypi-publish@" in step]
    assert "with:\n          attestations: true\n" in publish_step
    build = _job("build")
    assert "    permissions:\n      contents: read\n" in build
    assert "persist-credentials: false" in build
    assert "twine check --strict dist/*" in build


def test_only_a_second_try_at_publishing_passes_over_a_file_pypi_has() -> None:
    # An upload that broke off can leave one file of two. A first try that finds one there should fail and say so.
    assert _job("publish").count("skip-existing:") == 1
    assert "\n          skip-existing: ${{ github.run_attempt > 1 }}\n" in _job("publish")


def test_no_script_has_an_expression_pasted_into_it() -> None:
    blocks = _run_blocks(_text())
    assert len(blocks) == 5
    assert all("${{" not in block for block in blocks)


@pytest.mark.parametrize(
    ("tag", "passes"),
    [("v{version}", True), ("{version}", False), ("v{version}.1", False), ("v{version}; true", False)],
)
def test_the_tag_check_passes_only_the_packages_own_version(tag: str, passes: bool) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash isn't installed")
    from loupe_scan import __version__

    script = next(block for block in _run_blocks(_text()) if "TAG" in block)
    result = subprocess.run(
        [bash, "-e", "-c", script.replace("python -I", "python3 -I")],
        cwd=ROOT,
        env={"TAG": tag.format(version=__version__), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"},
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is passes, result.stdout + result.stderr


# Where the docs name a release: the Action, an image, the package or one of its files, and the tag.
_PINNED_RELEASE = re.compile(
    r"devfrankduah/loupe@v(\d+\.\d+\.\d+)|ghcr\.io/devfrankduah/loupe:(\d+\.\d+\.\d+)"
    r"|loupe-scan(?:\[[^\]\s]*\])?==(\d+\.\d+\.\d+)"
    r"|loupe_scan-(\d+\.\d+\.\d+)|refs/tags/v(\d+\.\d+\.\d+)|devfrankduah/loupe/v(\d+\.\d+\.\d+)/"
    r"|release download v(\d+\.\d+\.\d+)|--branch v(\d+\.\d+\.\d+)|rev-list -n 1 v(\d+\.\d+\.\d+)"
    r"|change v(\d+\.\d+\.\d+) to a newer tag|`(\d+\.\d+\.\d+)-slim`"
)


def test_every_release_the_docs_name_is_the_packages_own_version() -> None:
    docs = ROOT / "docs"
    pinned = [
        (path.relative_to(ROOT).as_posix(), next(version for version in match.groups() if version))
        for path in sorted([*docs.rglob("*.md"), *docs.rglob("*.yml")])
        for match in _PINNED_RELEASE.finditer(path.read_text(encoding="utf-8"))
    ]
    assert len(pinned) > 30
    assert [pin for pin in pinned if pin[1] != __version__] == []
    citation = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    assert re.findall(r"^version: (.+)$", citation, re.MULTILINE) == [__version__]


def test_the_mcp_registry_entry_names_this_version_and_starts_a_command_the_package_has() -> None:
    entry = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    assert entry["version"] == __version__ and len(entry["description"]) <= 100
    (package,) = entry["packages"]
    assert (package["registryType"], package["identifier"], package["version"]) == ("pypi", "loupe-scan", __version__)
    # uvx runs the command named after the package, then the arguments: loupe-scan mcp.
    assert package["runtimeHint"] == "uvx" and package["packageArguments"] == [{"type": "positional", "value": "mcp"}]
    assert 'loupe-scan = "loupe_scan.cli:main"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    # The registry proves a PyPI package is the server's by finding its name in the package's README.
    assert f"<!-- mcp-name: {entry['name']} -->" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_the_attach_job_signs_with_this_workflows_identity_and_attaches_the_files_itself() -> None:
    (sign,) = [step for step in _job("attach").split("\n      - ") if "sigstore/gh-action-sigstore-python@" in step]
    assert "inputs: ./dist/*.tar.gz ./dist/*.whl ./sbom/*.cdx.json\n" in sign
    assert "verify: true\n" in sign
    identity = "${{ github.server_url }}/${{ github.repository }}/.github/workflows/release.yml@${{ github.ref }}"
    assert f"verify-cert-identity: {identity}\n" in sign
    assert "verify-oidc-issuer: https://token.actions.githubusercontent.com\n" in sign
    assert sign.rstrip().endswith("release-signing-artifacts: false")


SDIST = "loupe_scan-9.9.9.tar.gz"
WHEEL = "loupe_scan-9.9.9-py3-none-any.whl"
SBOM = "loupe_scan-9.9.9.cdx.json"
SIGNED_SBOM = {SBOM: b"{}", f"{SBOM}.sigstore.json": b"{}"}


def _attach(
    tmp_path: Path, files: dict[str, bytes], sboms: dict[str, bytes] = SIGNED_SBOM
) -> tuple[subprocess.CompletedProcess[str], list[str] | None]:
    """Runs the attach step on a dist/ holding files and an sbom/ holding sboms, with a stand-in gh that records its
    arguments: the result, and the arguments, or None when gh wasn't run."""
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash isn't installed")
    (script,) = _run_blocks(_job("attach"))
    for folder, held in (("dist", files), ("sbom", sboms)):
        (tmp_path / folder).mkdir()
        for name, content in held.items():
            (tmp_path / folder / name).write_bytes(content)
    tools = tmp_path / "bin"
    tools.mkdir()
    gh = tools / "gh"
    gh.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$GH_ARGUMENTS"\n', encoding="utf-8")
    gh.chmod(0o755)
    recorded = tmp_path / "gh-arguments"
    result = subprocess.run(
        [bash, "-e", "-c", script],
        cwd=tmp_path,
        env={
            "TAG": "v9.9.9",
            "GITHUB_REPOSITORY": "devfrankduah/loupe",
            "GH_ARGUMENTS": str(recorded),
            "PATH": f"{tools}:/usr/bin:/bin",
        },
        capture_output=True,
        text=True,
    )
    return result, recorded.read_text(encoding="utf-8").splitlines() if recorded.exists() else None


def test_the_attach_step_uploads_both_files_and_their_bundles_to_the_releases_tag(tmp_path: Path) -> None:
    files = {SDIST: b"sdist", WHEEL: b"wheel", f"{SDIST}.sigstore.json": b"{}", f"{WHEEL}.sigstore.json": b"{}"}
    result, arguments = _attach(tmp_path, files)
    assert result.returncode == 0, result.stdout + result.stderr
    assert arguments == [
        "release",
        "upload",
        "v9.9.9",
        f"dist/{SDIST}",
        f"dist/{WHEEL}",
        f"sbom/{SBOM}",
        f"dist/{SDIST}.sigstore.json",
        f"dist/{WHEEL}.sigstore.json",
        f"sbom/{SBOM}.sigstore.json",
        "--repo",
        "devfrankduah/loupe",
        "--clobber",
    ]


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({SDIST: b"sdist", WHEEL: b"wheel", f"{SDIST}.sigstore.json": b"{}"}, f"dist/{WHEEL} has no Sigstore bundle."),
        (
            {SDIST: b"sdist", WHEEL: b"wheel", f"{SDIST}.sigstore.json": b"{}", f"{WHEEL}.sigstore.json": b""},
            f"dist/{WHEEL} has no Sigstore bundle.",
        ),
        (
            {SDIST: b"sdist", WHEEL: b"wheel", "loupe_scan-9.9.8-py3-none-any.whl": b"old"},
            "Expected an sdist and a wheel in dist/, found 3 files.",
        ),
        ({}, "Expected an sdist and a wheel in dist/, found 0 files."),
    ],
)
def test_the_attach_step_uploads_nothing_unless_both_files_have_a_bundle(
    tmp_path: Path, files: dict[str, bytes], message: str
) -> None:
    result, arguments = _attach(tmp_path, files)
    assert result.returncode == 1
    assert result.stdout.strip() == message
    assert arguments is None


SIGNED = {SDIST: b"sdist", WHEEL: b"wheel", f"{SDIST}.sigstore.json": b"{}", f"{WHEEL}.sigstore.json": b"{}"}


@pytest.mark.parametrize(
    ("sboms", "message"),
    [
        ({}, "Expected one SBOM in sbom/, found 0."),
        ({SBOM: b"{}"}, f"sbom/{SBOM} has no Sigstore bundle."),
        ({**SIGNED_SBOM, "loupe_scan-9.9.8.cdx.json": b"{}"}, "Expected one SBOM in sbom/, found 2."),
    ],
)
def test_the_attach_step_uploads_nothing_unless_the_one_sbom_has_a_bundle(
    tmp_path: Path, sboms: dict[str, bytes], message: str
) -> None:
    result, arguments = _attach(tmp_path, SIGNED, sboms)
    assert result.returncode == 1
    assert result.stdout.strip() == message
    assert arguments is None


BUILD_TWICE = ROOT / ".github" / "scripts" / "build_twice.sh"
TESTS = ROOT / ".github" / "workflows" / "tests.yml"


def test_the_release_and_ci_build_the_wheel_twice_and_check_both_distributions() -> None:
    build = _job("build")
    assert "bash .github/scripts/build_twice.sh dist\n          python -m twine check --strict dist/*" in build
    assert "python -m build" not in build
    text = TESTS.read_text(encoding="utf-8")
    start = text.index("\n  distributions:\n")
    job = text[start : text.index("\n\n  #", start)]
    assert "python -m pip install --require-hashes -r .github/release-requirements.txt" in job
    assert "bash .github/scripts/build_twice.sh dist\n          python -m twine check --strict dist/*" in job
    assert "if: ${{ !inputs.weekly }}" in job and "persist-credentials: false" in job


def _build_twice(tmp_path: Path, wheel_from: str) -> subprocess.CompletedProcess[str]:
    """Runs build_twice.sh in a new repository, with a stand-in python whose build writes wheel_from, a shell
    expression, into the wheel."""
    bash, git = shutil.which("bash"), shutil.which("git")
    if bash is None or git is None:
        pytest.skip("bash or git isn't installed")
    repository = tmp_path / "repository"
    repository.mkdir()
    (repository / "pyproject.toml").write_text("[project]\nname = 'pkg'\n", encoding="utf-8")
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for command in (["init", "-q"], ["add", "."], [*identity, "commit", "-q", "-m", "one", "--date", "@1700000000"]):
        subprocess.run([git, *command], cwd=repository, check=True, env={"GIT_COMMITTER_DATE": "@1700000000"})
    tools = tmp_path / "bin"
    tools.mkdir()
    python = tools / "python"
    python.write_text(f'#!/bin/sh\nmkdir -p "$5"\necho {wheel_from} > "$5/pkg-1-py3-none-any.whl"\n', encoding="utf-8")
    python.chmod(0o755)
    return subprocess.run(
        [bash, str(BUILD_TWICE), str(tmp_path / "out")],
        cwd=repository,
        env={"PATH": f"{tools}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )


def test_build_twice_builds_at_the_commits_time_and_passes_on_the_same_wheel(tmp_path: Path) -> None:
    result = _build_twice(tmp_path, '"$SOURCE_DATE_EPOCH"')
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith("Both builds made the same wheel: pkg-1-py3-none-any.whl\n")
    assert (tmp_path / "out" / "pkg-1-py3-none-any.whl").read_text(encoding="utf-8") == "1700000000\n"


def test_build_twice_fails_when_the_two_builds_make_different_wheels(tmp_path: Path) -> None:
    # Each build runs in its own copy of the checkout, so a wheel that records where it was built differs.
    result = _build_twice(tmp_path, '"$(pwd)"')
    assert result.returncode == 1
    assert "The two builds made different wheels, so the wheel isn't reproducible:" in result.stdout


SBOM_SCRIPT = ROOT / ".github" / "scripts" / "sbom.py"


def test_the_release_and_ci_write_and_check_the_sbom_outside_what_pypi_gets() -> None:
    build = _job("build")
    assert 'bash .github/scripts/make_sbom.sh dist "sbom/loupe_scan-$version.cdx.json"' in build
    assert 'python -I .github/scripts/sbom.py check "sbom/loupe_scan-$version.cdx.json"' in build
    assert "name: sbom\n          path: sbom/\n" in build
    assert "name: sbom\n          path: sbom/\n" in _job("attach")
    text = TESTS.read_text(encoding="utf-8")
    start = text.index("\n  distributions:\n")
    job = text[start : text.index("\n\n  #", start)]
    assert 'bash .github/scripts/make_sbom.sh dist "$RUNNER_TEMP/loupe-scan.cdx.json"' in job
    assert 'python -I .github/scripts/sbom.py check "$RUNNER_TEMP/loupe-scan.cdx.json"' in job


def _sbom_module() -> Any:
    spec = importlib.util.spec_from_file_location("loupe_sbom", SBOM_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LOCK = "certifi==2026.11.20 \\\n    --hash=sha256:aa\nsetuptools==84.2.1 \\\n    --hash=sha256:bb\nProtego==0.7.0 ; python_version >= '3.10'\n"


def _bom() -> dict[str, Any]:
    """An SBOM as cyclonedx-py writes it for the wheel and that lock, before finish."""
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "metadata": {"properties": [{"name": "cdx:reproducible", "value": "true"}]},
        "components": [
            {
                "bom-ref": "certifi==2026.11.20",
                "name": "certifi",
                "version": "2026.11.20",
                "purl": "pkg:pypi/certifi@2026.11.20",
            },
            {"bom-ref": "Protego==0.7.0", "name": "Protego", "version": "0.7.0", "purl": "pkg:pypi/protego@0.7.0"},
            {
                "bom-ref": "loupe-scan==9.9.9",
                "name": "loupe-scan",
                "version": "9.9.9",
                "externalReferences": [
                    {"type": "distribution", "url": "file:///tmp/build/loupe_scan-9.9.9-py3-none-any.whl", "hashes": []}
                ],
            },
        ],
        "dependencies": [{"ref": "loupe-scan==9.9.9", "dependsOn": ["Protego==0.7.0"]}],
    }


def test_the_sbom_names_loupe_as_pypi_does_once_finished_and_lists_the_lock_but_setuptools() -> None:
    sbom = _sbom_module()
    raw = _bom()
    found = sbom.problems(raw, LOCK, "9.9.9")
    assert found == [
        "loupe-scan's package URL is None",
        "loupe-scan names a file on the machine that built the SBOM",
    ]
    finished = sbom.finish(raw, "9.9.9")
    assert sbom.problems(finished, LOCK, "9.9.9") == []
    (loupe,) = [component for component in finished["components"] if component["name"] == "loupe-scan"]
    assert loupe["purl"] == "pkg:pypi/loupe-scan@9.9.9"
    assert loupe["externalReferences"][0]["url"] == "https://pypi.org/project/loupe-scan/9.9.9/"
    with pytest.raises(ValueError, match="should list loupe-scan 9.9.8 once"):
        sbom.finish(_bom(), "9.9.8")


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda bom: bom["components"].pop(0), "it lists [('loupe-scan', '9.9.9'), ('protego', '0.7.0')]"),
        (lambda bom: bom["components"][1].update(version="0.6.0", purl="pkg:pypi/protego@0.6.0"), "it lists"),
        (lambda bom: bom.update(serialNumber="urn:uuid:1"), "it holds a serial number or a time"),
        (lambda bom: bom.update(specVersion="1.4"), "it isn't a CycloneDX 1.6 SBOM"),
        (
            lambda bom: bom["components"][0].update(purl="pkg:pypi/certifi@1"),
            "certifi's package URL is pkg:pypi/certifi@1",
        ),
        (lambda bom: bom["dependencies"][0].update(dependsOn=["requests==1"]), "loupe-scan doesn't depend on packages"),
        (lambda bom: bom["dependencies"].clear(), "loupe-scan doesn't depend on packages"),
    ],
)
def test_the_sbom_check_names_what_doesnt_match(change: Any, problem: str) -> None:
    sbom = _sbom_module()
    bom = sbom.finish(_bom(), "9.9.9")
    change(bom)
    found = sbom.problems(bom, LOCK, "9.9.9")
    assert len(found) == 1 and found[0].startswith(problem), found
