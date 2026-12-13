#!/usr/bin/env bash
# Build the sdist and wheel into OUTDIR as the release does, then build them again from a copy of the checkout at
# another path, with every file's time changed, and fail unless the two wheels are the same, byte for byte.
#
# SOURCE_DATE_EPOCH is the commit's time, so every file in the wheel carries that time, whoever builds it and whenever:
# anyone can build the tagged commit and get the wheel PyPI serves. The sdist's tar keeps each file's own time, so the
# two sdists differ and aren't compared.
#
# Usage, from the checkout's root with the release lock's tools installed: build_twice.sh OUTDIR
set -euo pipefail
out="$1"
SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)"
export SOURCE_DATE_EPOCH
again="$(mktemp -d)"
trap 'rm -rf "$again"' EXIT
git archive --format=tar HEAD | tar -x -C "$again"
find "$again" -type f -exec touch {} +
python -m build --no-isolation --outdir "$out"
(cd "$again" && python -m build --no-isolation --outdir "$again/dist")
shopt -s nullglob
first=("$out"/*.whl)
second=("$again"/dist/*.whl)
if [ "${#first[@]}" -ne 1 ] || [ "${#second[@]}" -ne 1 ]; then
  echo "Expected one wheel from each build, found ${#first[@]} and ${#second[@]}."
  exit 1
fi
if ! cmp -s "${first[0]}" "${second[0]}"; then
  echo "The two builds made different wheels, so the wheel isn't reproducible:"
  sha256sum "${first[0]}" "${second[0]}" 2> /dev/null || shasum -a 256 "${first[0]}" "${second[0]}"
  exit 1
fi
echo "Both builds made the same wheel: $(basename "${first[0]}")"
