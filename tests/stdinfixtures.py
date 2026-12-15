"""A caller whose stdin has data and never reaches EOF, like a terminal host's socket or an agent's pipe."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator

CALLER_TEXT = "text from the caller"
# Reads stdin to EOF first, as `pi -p` does.
READ_STDIN = "import sys; sys.stderr.write('stdin=' + repr(sys.stdin.read())); sys.exit(3)"


@contextlib.contextmanager
def open_caller_stdin() -> Iterator[None]:
    """Point file descriptor 0 at a pipe whose write end stays open."""
    saved = os.dup(0)
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, CALLER_TEXT.encode())
        os.dup2(read_fd, 0)
        yield
    finally:
        os.dup2(saved, 0)
        for descriptor in (saved, read_fd, write_fd):
            os.close(descriptor)
