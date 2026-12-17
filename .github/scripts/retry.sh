#!/usr/bin/env bash
# Run a command, and if it fails, run it again up to three more times, 15, 45 and then 135 seconds apart, then exit
# with the last try's status. The Docker builds run through it because Docker Hub, which they pull from without
# signing in, refuses now and then for a minute or two: on 0.15.0's release it answered a request for the SBOM
# scanner's token with "incorrect username or password", and the same request worked minutes later. Every image a
# build pulls is pinned by its digest, so a try that pulls again pulls the same bytes. It prints nothing of the
# command but its exit code.
#
# Usage: retry.sh COMMAND [ARGUMENT ...]
set -uo pipefail
if [ "$#" -eq 0 ]; then
  echo "Usage: retry.sh COMMAND [ARGUMENT ...]" >&2
  exit 2
fi
tries=4
delay=15
for try in $(seq "$tries"); do
  "$@"
  status=$?
  if [ "$status" -eq 0 ]; then
    exit 0
  fi
  if [ "$try" -eq "$tries" ]; then
    break
  fi
  echo "Try $try of $tries failed with exit code $status. Trying again in $delay seconds." >&2
  sleep "$delay"
  delay=$((delay * 3))
done
echo "All $tries tries failed." >&2
exit "$status"
