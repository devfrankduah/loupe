"""Check, from inside one of loupe's containers, that it runs as docs/docker.md says to harden it.

Usage, with the script mounted read-only into the container: python3 -I /check_container_hardening.py

It reads its own process's status from /proc: no capability at all, effective, permitted or bounding, no way to gain
privileges, and a seccomp filter in force. It runs as the image's user, uid 10001, can't write to the image's file
system, and can write to /tmp, which the container mounts as a tmpfs. It prints "hardened" and exits 0, or says what's
missing and exits 1.
"""

from __future__ import annotations

import errno
import os
import sys
from collections.abc import Callable

USER_ID = 10001
SECCOMP_FILTER = "2"


def status_fields(text: str) -> dict[str, str]:
    """/proc/self/status as its fields, each value without the white space around it."""
    fields = {}
    for line in text.splitlines():
        name, separator, value = line.partition(":")
        if separator:
            fields[name] = value.strip()
    return fields


def writable(path: str) -> bool | None:
    """Whether a file can be made at path: None when the file system is read-only, which is what's asked, and False
    for any other refusal."""
    try:
        with open(path, "w", encoding="utf-8") as file:
            file.write("probe")
    except OSError as error:
        return None if error.errno == errno.EROFS else False
    os.remove(path)
    return True


def problems(status: dict[str, str], user_id: int, can_write: Callable[[str], bool | None]) -> list[str]:
    found = []
    for field in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
        if int(status.get(field, "ffffffffffffffff"), 16) != 0:
            found.append(f"{field} is {status.get(field)}, where --cap-drop ALL leaves none")
    if status.get("NoNewPrivs") != "1":
        found.append("NoNewPrivs isn't 1, so --security-opt no-new-privileges isn't in force")
    if status.get("Seccomp") != SECCOMP_FILTER:
        found.append(f"Seccomp is {status.get('Seccomp')}, not 2, so no seccomp filter is in force")
    if user_id != USER_ID:
        found.append(f"it runs as uid {user_id}, not the image's user, {USER_ID}")
    if can_write("/home/loupe/probe") is not None:
        found.append("the image's file system can be written to, or refuses for some reason but --read-only")
    if can_write("/tmp/probe") is not True:
        found.append("/tmp can't be written to, which a rendered scan needs: mount it with --tmpfs /tmp")
    return found


def main() -> int:
    with open("/proc/self/status", encoding="utf-8") as file:
        status = status_fields(file.read())
    found = problems(status, os.getuid(), writable)
    for problem in found:
        print(problem, file=sys.stderr)
    if found:
        return 1
    print("hardened")
    return 0


if __name__ == "__main__":
    sys.exit(main())
