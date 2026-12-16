"""Record exactly what a solver was given and what it handed in."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

from evals.task import _git_environment

MAX_PATCH_BYTES = 10 * 1024**2
_GIT_TIMEOUT_SECONDS = 120


def prepared_tree_sha256(root: Path) -> str:
    """Hash a prepared task tree: sorted paths, contents, executable bits and symlink targets.

    The top-level ``.git`` is left out because its commit time differs on every
    preparation. Only the owner's executable bit counts, as in Git: the other
    mode bits depend on the umask.
    """
    root = Path(root).resolve()
    entries: list[list[Any]] = []
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if relative.parts[0] == ".git":
            continue
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            entries.append([relative.as_posix(), "symlink", os.readlink(path)])
        elif stat.S_ISREG(mode):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            entries.append([relative.as_posix(), "file", digest, bool(mode & stat.S_IXUSR)])
        elif not stat.S_ISDIR(mode):
            entries.append([relative.as_posix(), "special"])
    return hashlib.sha256(json.dumps(sorted(entries), separators=(",", ":")).encode()).hexdigest()


class SubmissionRecorder:
    """Diff an attempt against its prepared files, whatever the solver did to the task's own ``.git``.

    The Git folder is outside the solver's reach, so its commits, configuration
    and ignore rules don't change the patch.
    """

    def __init__(self, root: Path, git_dir: Path, *, ignored: tuple[str, ...] = ()) -> None:
        self.root = Path(root).resolve()
        self.git_dir = git_dir
        self._paths = [".", *(f":(exclude,top){path}" for path in ignored)]
        subprocess.run(["git", "init", "-q", "--bare", "--template=", str(git_dir)],
                       env=_git_environment(), check=True, capture_output=True)
        (git_dir / "info").mkdir(exist_ok=True)
        # Overrides the task's own .gitattributes, so contents are stored byte for byte.
        (git_dir / "info" / "attributes").write_text(
            "* -text !eol !ident !filter !working-tree-encoding !diff\n"
        )
        self._baseline = self._tree()

    def _git(self, *arguments: str, stdout: Any = subprocess.PIPE) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.bare=false",
             "-c", "core.autocrlf=false", f"--git-dir={self.git_dir}", f"--work-tree={self.root}", *arguments],
            cwd=self.root, env=_git_environment(), stdout=stdout, stderr=subprocess.PIPE,
            check=True, timeout=_GIT_TIMEOUT_SECONDS,
        )

    def _tree(self) -> str:
        # Start from an empty index: a same-size edit within one second can match cached stat data.
        self._git("read-tree", "--empty")
        self._git("add", "-A", "-f", "--", *self._paths)
        if any(line.startswith(b"160000 ") for line in self._git("ls-files", "-s").stdout.splitlines()):
            raise ValueError("the task folder holds another Git repository")
        return self._git("write-tree").stdout.decode().strip()

    def save(self, destination: Path) -> dict[str, Any]:
        """Write the patch and describe it. A failure is recorded, never raised: the verdict doesn't need it."""
        try:
            with destination.open("wb") as stream:
                self._git("diff", "--binary", "--no-ext-diff", "--no-textconv", "--no-renames",
                          self._baseline, self._tree(), "--", stdout=stream)
            size = destination.stat().st_size
            if size <= MAX_PATCH_BYTES:
                with destination.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                return {"file": destination.name, "bytes": size, "sha256": digest}
            reason = f"the patch is larger than {MAX_PATCH_BYTES} bytes"
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            size = None
            # A Git error's own text can hold host paths.
            reason = str(error) if isinstance(error, ValueError) else f"could not make the patch: {type(error).__name__}"
        destination.unlink(missing_ok=True)
        return {"file": None, "bytes": size, "sha256": None, "reason": reason}
