#!/usr/bin/env python3
"""Render the committed social-preview SVG as the site/repository PNG."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs" / "assets" / "social-preview.svg"
OUTPUT = ROOT / "docs" / "assets" / "social-preview.png"


def main() -> int:
    convert = shutil.which("magick") or shutil.which("convert")
    if convert is None:
        raise SystemExit("Install ImageMagick (magick or convert) to render the social preview.")

    command = [convert]
    if Path(convert).name == "magick":
        command.append("convert")
    command += ["-background", "none", str(SOURCE), "-resize", "1280x640!", str(OUTPUT)]
    subprocess.run(command, check=True)
    print(f"rendered {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
