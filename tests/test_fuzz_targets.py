"""The targets ClusterFuzzLite fuzzes each week run here on bytes of the tests' own, since Atheris, which fuzzes them
there, comes for Linux only."""

from __future__ import annotations

import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fuzz.targets import TARGETS, one_of

ROOT = Path(__file__).parent.parent


@pytest.mark.parametrize("name", sorted(TARGETS))
def test_a_target_takes_any_bytes(name: str) -> None:
    source = random.Random(name)
    # Hypothesis gives back the bytes it used when they made a whole example, and None when they ran out.
    made = [TARGETS[name](source.randbytes(source.randrange(400))) for _ in range(150)]
    assert sum(example is not None for example in made) > 20
    TARGETS[name](b"")


def test_a_target_raises_when_its_property_fails() -> None:
    @given(st.binary(min_size=1))
    def holds(data: bytes) -> None:
        pass

    @given(st.binary(min_size=1))
    def fails(data: bytes) -> None:
        raise AssertionError("found one")

    target = one_of(holds, fails)
    target(b"\x00" + b"\x01" * 50)
    with pytest.raises(AssertionError, match="found one"):
        target(b"\x01" + b"\x01" * 50)


def test_each_target_has_a_file_the_build_finds() -> None:
    files = {path.name.removesuffix("_fuzzer.py"): path for path in (ROOT / "fuzz").glob("*_fuzzer.py")}
    assert set(files) == set(TARGETS)
    for name, path in files.items():
        assert f'TARGETS["{name}"]' in path.read_text(encoding="utf-8")


def test_the_image_the_targets_build_in_is_pinned_by_digest() -> None:
    dockerfile = (ROOT / ".clusterfuzzlite" / "Dockerfile").read_text(encoding="utf-8")
    images = re.findall(r"^FROM (\S+)", dockerfile, re.MULTILINE)
    assert len(images) == 1 and re.fullmatch(r"gcr\.io/[a-z/-]+:v1@sha256:[0-9a-f]{64}", images[0])


def test_the_image_gets_every_file_the_targets_need(tmp_path: Path) -> None:
    ignore = (ROOT / ".clusterfuzzlite" / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines()
    assert "*" in ignore
    for path in [line[1:] for line in ignore if line.startswith("!")]:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        if (ROOT / path).is_dir():
            shutil.copytree(ROOT / path, tmp_path / path)
        else:
            shutil.copyfile(ROOT / path, tmp_path / path)
    dockerfile = (ROOT / ".clusterfuzzlite" / "Dockerfile").read_text(encoding="utf-8")
    copied = [source for source in re.findall(r"^COPY (\S+) ", dockerfile, re.MULTILINE) if source != "."]
    build = (tmp_path / ".clusterfuzzlite" / "build.sh").read_text(encoding="utf-8")
    locks = re.findall(r"-r (\S+)", build)
    assert copied and locks and all((tmp_path / path).is_file() for path in copied + locks)
    run = (
        f"import sys; sys.path[:0] = [{str(tmp_path)!r}, {str(tmp_path / 'src')!r}]; "
        "from fuzz.targets import TARGETS; import loupe_scan; "
        "[target(bytes(range(200))) for target in TARGETS.values()]; print(loupe_scan.__file__)"
    )
    finished = subprocess.run([sys.executable, "-I", "-c", run], capture_output=True, text=True, timeout=120)
    assert finished.returncode == 0, finished.stderr
    assert finished.stdout.startswith(str(tmp_path))
