"""A fake tool install on disk, with stubbed PATH lookup and package probe.

The checks in ``evals.sandbox.check_tools`` look at real paths (a tool must
resolve into a ``bin`` folder of its install), so tests build a small tree
instead of pointing at the host's tools.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from evals.sandbox import OPTIONAL_PYTEST_PACKAGES, PYTEST_PACKAGES


class ToolTree:
    """``root/install/bin`` holds bwrap, node, go, python3 and pytest; ``root/pi`` a Pi release."""

    def __init__(self, root: Path, *, pi_version: str = "1.10.0") -> None:
        self.root = Path(root)
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin = self.root / "install" / "bin"
        self.bin.mkdir(parents=True)
        for name in ("bwrap", "node", "go", "python3.14", "pytest"):
            (self.bin / name).write_text("")
            (self.bin / name).chmod(0o755)
        (self.bin / "python3").symlink_to("python3.14")
        self.pi = self.root / "pi"
        (self.pi / "node_modules" / ".bin").mkdir(parents=True)
        (self.pi / "node_modules" / ".bin" / "pi").write_text("")
        package = self.pi / "node_modules" / "@earendil-works" / "pi-coding-agent"
        package.mkdir(parents=True)
        (package / "package.json").write_text(json.dumps({"version": pi_version}))
        self.site = self.root / "site"
        self.tools: dict[str, str | None] = {name: str(self.bin / name)
                                             for name in ("bwrap", "node", "go", "python3", "pytest")}
        self.missing_packages: set[str] = set()
        self.probe_calls: list[Path] = []
        self.probe_error: Exception | None = None

    @property
    def environ(self) -> dict[str, str]:
        return {"PI_EVAL_PI_RELEASE": str(self.pi), "HOME": str(self.home),
                "XDG_CONFIG_HOME": str(self.root / "xdg")}

    def which(self, name: str) -> str | None:
        return self.tools.get(name)

    def probe(self, python: Path, names: tuple[str, ...]) -> dict[str, Any]:
        self.probe_calls.append(python)
        if self.probe_error is not None:
            raise self.probe_error
        packages = {}
        for name in names:
            if name in self.missing_packages or name in OPTIONAL_PYTEST_PACKAGES:
                packages[name] = None
            else:
                packages[name] = {"origin": str(self.site / name / "__init__.py"), "package": True}
        return {"version": "3.14.3", "packages": packages}

    def check_kwargs(self) -> dict[str, Any]:
        return {"which": self.which, "probe": self.probe, "environ": self.environ, "home": self.home}


__all__ = ["ToolTree", "PYTEST_PACKAGES"]
