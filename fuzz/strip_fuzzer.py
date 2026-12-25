"""ClusterFuzzLite's strip target. fuzz/targets.py says what it checks."""

import sys

import atheris

# Atheris follows which of loupe's branches each input reaches, so it has to see loupe being imported.
with atheris.instrument_imports(include=["loupe_scan"]):
    from fuzz.targets import TARGETS

if __name__ == "__main__":
    atheris.Setup(sys.argv, TARGETS["strip"])
    atheris.Fuzz()
