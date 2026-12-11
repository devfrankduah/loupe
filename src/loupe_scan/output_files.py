"""Opening the files loupe is told to write, without following a symbolic link at the path.

A link at the path someone names may point at any file they can write, and whoever can write to the folder it's in
can put one there. In a shared folder such as /tmp, another user could have loupe overwrite a file of theirs, or add
audit lines, which hold URLs a page chose, to their shell's startup file. So loupe refuses a link at the path and
writes only to the file there.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Final

SYMBOLIC_LINK_REFUSED: Final[str] = "it's a symbolic link, which loupe doesn't write through"
# Linux and macOS answer O_NOFOLLOW on a link with ELOOP, FreeBSD with EMLINK.
_LINK_ERRORS: Final[frozenset[int]] = frozenset({errno.ELOOP, errno.EMLINK})


def open_without_following(path: Path, flags: int, mode: int = 0o666) -> int:
    """os.open(path, flags, mode), refusing a symbolic link at path with an OSError that says so."""
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    # shortcut: without O_NOFOLLOW, on Windows, the link is looked for before the file is opened, which another
    # process could race. Making a link there takes a privilege most users don't have.
    if not no_follow and path.is_symlink():
        raise OSError(errno.ELOOP, SYMBOLIC_LINK_REFUSED, str(path))
    try:
        return os.open(path, flags | no_follow | getattr(os, "O_CLOEXEC", 0), mode)
    except OSError as error:
        if error.errno in _LINK_ERRORS and path.is_symlink():
            raise OSError(errno.ELOOP, SYMBOLIC_LINK_REFUSED, str(path)) from None
        raise


def write_text_file(path: Path, text: str, *, append: bool = False, errors: str = "strict") -> None:
    """Write text to path as UTF-8, in place of what it held, or after it with append. Raises OSError, and refuses a
    symbolic link at path."""
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    with open(open_without_following(path, flags), "w", encoding="utf-8", errors=errors) as file:
        file.write(text)
