"""Create one NEW file in <repo>/.drive-browser/ and write stdin into it (drive-browser skill).

The wrapper's name checks run before the session mint and the fetch, so on their own they could be
raced: a second run picking the same name, or a symlink swapped in for the directory or the file
after the check. This is the step that actually creates the file, and it holds the guarantees
itself, at the moment of creation, through file descriptors rather than names:

* the directory is opened relative to the repository root with ``O_NOFOLLOW | O_DIRECTORY``, so a
  symlink in its place is refused, and everything after uses that descriptor, not the path;
* the file is created relative to that descriptor with ``O_CREAT | O_EXCL | O_NOFOLLOW``, mode 0600,
  so an existing file or symlink is refused and of two runs racing for one name exactly one wins;
* bytes are written through the descriptor returned, never by reopening the name.

Used two ways: ``scripts/py write_new.py <name> < bytes`` by ``scripts/drive-browser fetch``, and
``open_new(name)`` imported by ``drive.py`` for a screenshot, opened before the browser starts.
Standard library only; runs on the host at the repository's syntax floor.
"""

from __future__ import annotations

import errno
import os
import re
import shutil
import sys

OUT_DIR = ".drive-browser"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def open_new(name: str, root: str = ".") -> int:
    """A write-only descriptor for a file just created in ``<root>/.drive-browser/``; never follows a link."""
    if not _NAME.fullmatch(name) or ".." in name:
        raise SystemExit(f"drive-browser: an output is a plain file name inside {OUT_DIR}/ (no /, no ..): {name}")
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            os.mkdir(OUT_DIR, 0o700, dir_fd=root_fd)
        except FileExistsError:
            pass
        try:
            dir_fd = os.open(OUT_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
        except OSError as exc:
            raise SystemExit(
                f"drive-browser: {OUT_DIR} is a symlink or not a directory; refusing ({exc.strerror})"
            ) from exc
    finally:
        os.close(root_fd)
    try:
        return os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno in (errno.EEXIST, errno.ELOOP):
            raise SystemExit(f"drive-browser: {OUT_DIR}/{name} exists (or is a link); pick a new name") from exc
        raise
    finally:
        os.close(dir_fd)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: write_new.py <file-name> < bytes", file=sys.stderr)
        return 2
    with os.fdopen(open_new(argv[1]), "wb") as out:
        shutil.copyfileobj(sys.stdin.buffer, out)
    print(f"drive-browser: wrote {OUT_DIR}/{argv[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
