#!/bin/bash -eu
# Builds each target in fuzz/ into one file that needs no Python of its own. The packages come from the lock CI's tests
# use, and loupe from this checkout.
pip3 install --require-hashes --only-binary :all: -r .github/test-requirements.txt
pip3 install --no-deps --no-build-isolation -e .
for target in fuzz/*_fuzzer.py; do
  compile_python_fuzzer "$target" --paths . --paths src --collect-data loupe_scan
done
