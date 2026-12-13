#!/usr/bin/env bash
# Write the CycloneDX SBOM of loupe's Python package to OUTFILE: the wheel in DISTDIR, installed with the dependencies
# .github/action-requirements.txt pins and checks by hash into an environment of its own, and nothing else, so the
# SBOM lists exactly what that install holds, each package with its version and package URL, and what each depends
# on. The release attaches it, signed, beside the wheel and the sdist. It holds no time or random serial number, so
# the same wheel and lock always give the same SBOM. sbom.py finishes it, naming loupe-scan as PyPI
# does, and checks it.
#
# Usage, from the checkout's root with the release lock's tools installed: make_sbom.sh DISTDIR OUTFILE
set -euo pipefail
dist="$1"
out="$2"
environment="$(mktemp -d)"
trap 'rm -rf "$environment"' EXIT
# Without pip, which loupe doesn't need, so the SBOM doesn't list it: the pip running here installs into it.
python -m venv --without-pip "$environment"
python -m pip --python "$environment/bin/python" install --quiet --require-hashes --only-binary :all: \
  -r .github/action-requirements.txt
shopt -s nullglob
wheels=("$dist"/*.whl)
if [ "${#wheels[@]}" -ne 1 ]; then
  echo "Expected one wheel in $dist, found ${#wheels[@]}."
  exit 1
fi
python -m pip --python "$environment/bin/python" install --quiet --no-deps "${wheels[0]}"
# The lock pins setuptools for the Action to build loupe with. It isn't one of loupe's dependencies.
python -m pip --python "$environment/bin/python" uninstall --quiet --yes setuptools
cyclonedx-py environment "$environment/bin/python" --output-reproducible --output-format JSON --output-file "$out"
python -I .github/scripts/sbom.py finish "$out"
