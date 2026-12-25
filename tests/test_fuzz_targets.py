"""The targets ClusterFuzzLite fuzzes each week run here on bytes of the tests' own, since Atheris, which fuzzes them
there, comes for Linux only."""

from __future__ import annotations

import random
import re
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
