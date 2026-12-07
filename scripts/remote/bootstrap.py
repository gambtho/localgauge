#!/usr/bin/env python3
"""Bootstrap pinned llama.cpp or MLX runtimes and public model files."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen


LLAMA_REVISION = "04a0341f21138bd25e19bc04ecfd4df38dd0866f"
LLAMA_BUILD = "b13034"
LLAMA_BASE = "https://github.com/ggml-org/llama.cpp/releases/download/b13034/"
LLAMA_ASSETS: dict[str, dict[str, dict[str, Any]]] = {
    "linux": {
        "cuda": {
            "x86_64": {
                "filename": "llama-b13034-bin-ubuntu-cuda-12.8-x64.tar.gz",
                "sha256": "572e68fff0b18ab136dc9d6b2f2862a9598bc24fc4a0af247e256a4d172d79b9",
                "size_bytes": 230258169,
            },
        },
        "rocm": {
            "x86_64": {
                "filename": "llama-b13034-bin-ubuntu-rocm-10.0-x64.tar.gz",
                "sha256": "fecc5213ce6b5d1652dc5f06f5549972bbe315f0c778f38f4b677ffd87328616",
                "size_bytes": 306400141,
            },
        },
        "vulkan": {
            "x86_64": {
                "filename": "llama-b13034-bin-ubuntu-vulkan-x64.tar.gz",
                "sha256": "731606b4b6f69a09ee698ce810d52245e53e49f7c1973bec5a33b12682dae0e5",
                "size_bytes": 36598286,
            },
            "arm64": {
                "filename": "llama-b13034-bin-ubuntu-vulkan-arm64.tar.gz",
                "sha256": "5866161c397502228d8a2d75f4b05220284f6ed7e567a03ce5539d55389bfaad",
                "size_bytes": 29388519,
            },
        },
    },
    "darwin": {
        "metal": {
            "arm64": {
                "filename": "llama-b13034-bin-macos-arm64.tar.gz",
                "sha256": "495d4fc50cd3f0c7e55f87edd4e42cc456f593355f7364f8d3869224b3322f45",
                "size_bytes": 17195486,
            },
            "x86_64": {
                "filename": "llama-b13034-bin-macos-x64.tar.gz",
                "sha256": "fce51a8d1b396cde52a710d061c163fb81c8d61f182e31879265ced17ed49076",
                "size_bytes": 12803071,
            },
        },
    },
}
MLX_PIN = {
    "engine": "mlx-lm",
    "version": "0.32.2",
    "revision": "93e6d4a6447b3080861985947f0820e76fcb957d",
    "sha256": "5c0991248cfff5872503d74f466d2532dd8cb7fb3670cb9be7a06d7305dadc04",
    "filename": "mlx_lm-0.32.2-py3-none-any.whl",
    "url": "https://files.pythonhosted.org/packages/d1/4f/000eefdeb41388782b47e7f39904cf2d9e7e49a60df5e172097c358dba8e/mlx_lm-0.32.2-py3-none-any.whl",
    "source": "prebuilt",
    "size_bytes": 546040,
}


class BootstrapError(RuntimeError):
    """A runtime or model bootstrap check failed closed."""


def select_runtime_pin(backend: str, architecture: str) -> dict[str, Any]:
    """Select one immutable runtime asset for the backend and host architecture."""
    architecture = "arm64" if architecture in {"arm64", "aarch64"} else "x86_64" if architecture == "x86_64" else architecture
    if backend == "mlx":
        if architecture != "arm64":
            raise BootstrapError("MLX is supported only on Apple arm64 hosts")
        return dict(MLX_PIN)
    os_name = "darwin" if backend == "metal" else "linux"
    try:
        asset = LLAMA_ASSETS[os_name][backend][architecture]
    except KeyError as error:
        raise BootstrapError(f"no pinned prebuilt for backend {backend} on {architecture}") from error
    return {
        "engine": "llama.cpp",
        "build": LLAMA_BUILD,
        "revision": LLAMA_REVISION,
        "source": "prebuilt",
        "filename": asset["filename"],
        "sha256": asset["sha256"],
        "size_bytes": asset["size_bytes"],
        "url": LLAMA_BASE + asset["filename"],
    }


def validate_plan_pin(plan: dict[str, Any], pin: dict[str, Any]) -> None:
    """Require the public plan and selected official asset to agree exactly."""
    runtime = plan.get("runtime") or {}
    expected = {
        "engine": pin.get("engine"),
        "revision": pin.get("revision"),
        "sha256": pin.get("sha256"),
        "source": pin.get("source"),
    }
    build = pin.get("build") or pin.get("version")
    if runtime.get("build") != build:
        raise BootstrapError("runtime.build does not match the pinned asset")
    for field, value in expected.items():
        if runtime.get(field) != value:
            raise BootstrapError(f"runtime.{field} does not match the pinned asset")


def model_downloads(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Produce deterministic public model URLs without credentials or query tokens."""
    model = plan.get("model") or {}
    repository = str(model.get("repository") or "")
    revision = str(model.get("revision") or "")
    if not repository or not revision:
        raise BootstrapError("model repository and revision are required")
    files = model.get("files")
    if not isinstance(files, list) or not files:
        raise BootstrapError("model.files must be nonempty")
    downloads = []
    for record in files:
        path = str((record or {}).get("path") or "")
        if Path(path).is_absolute() or ".." in Path(path).parts or not path:
            raise BootstrapError("model file path must be public and relative")
        downloads.append({
            "path": path,
            "url": "https://huggingface.co/" + urllib.parse.quote(repository, safe="/-_.")
            + "/resolve/" + urllib.parse.quote(revision, safe="")
            + "/" + urllib.parse.quote(path, safe="/-_."),
            "sha256": str(record.get("sha256") or ""),
            "size_bytes": int(record.get("size_bytes") or 0),
        })
    return downloads


def _portable_path(path: str | Path) -> str:
    return "<private-root>/" + Path(path).name if Path(path).name else "<private-root>"


def build_bootstrap_receipt(
    plan: dict[str, Any],
    pin: dict[str, Any],
    *,
    model_root: str | Path,
    runtime_root: str | Path,
) -> dict[str, Any]:
    """Build a publishable receipt containing pins and no operator paths."""
    return {
        "schema_version": 1,
        "record_type": "remote_bootstrap",
        "plan_id": plan.get("id"),
        "runtime": {
            "engine": pin["engine"],
            "build": pin.get("build") or pin.get("version"),
            "version": pin.get("version"),
            "revision": pin["revision"],
            "source": pin["source"],
            "filename": pin["filename"],
            "sha256": pin["sha256"],
            "size_bytes": pin["size_bytes"],
            "url": pin["url"],
            "destination": _portable_path(runtime_root),
        },
        "model": model_downloads(plan),
        "model_destination": _portable_path(model_root),
        "resume": True,
    }


def verify_file(path: Path, expected_sha256: str, expected_size: int) -> str:
    """Verify a complete staged file before it becomes usable."""
    try:
        actual_size = path.stat().st_size
    except OSError as error:
        raise BootstrapError(f"cannot inspect staged file: {path.name}") from error
    if actual_size != expected_size:
        raise BootstrapError(f"staged file size mismatch for {path.name}: {actual_size} != {expected_size}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    actual = digest.hexdigest()
    if actual != expected_sha256:
        raise BootstrapError(f"staged file SHA-256 mismatch for {path.name}")
    return actual


def download_file(url: str, destination: Path, expected_sha256: str, expected_size: int) -> str:
    """Resume a public file with Range and atomically verify the completed bytes."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    existing = destination.stat().st_size if destination.exists() else 0
    if existing > expected_size:
        destination.unlink()
        existing = 0
    if existing == expected_size:
        return verify_file(destination, expected_sha256, expected_size)
    headers = {"User-Agent": "Localgauge/1"}
    if existing:
        headers["Range"] = f"bytes={existing}-"
    request = Request(url, headers=headers, method="GET")
    with urlopen(request, timeout=60) as response:
        status = getattr(response, "status", None)
        append = status == 206 and existing > 0
        mode = "ab" if append else "wb"
        with destination.open(mode) as stream:
            while chunk := response.read(1024 * 1024):
                stream.write(chunk)
    return verify_file(destination, expected_sha256, expected_size)


def safe_extract_tar(archive: Path, destination: Path) -> None:
    """Extract a verified tar archive while refusing traversal and links."""
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    with tarfile.open(archive, mode="r:gz") as stream:
        for member in stream.getmembers():
            target = (destination / member.name).resolve()
            if not target.is_relative_to(root) or member.islnk() or member.issym():
                raise BootstrapError(f"unsafe archive member: {member.name}")
        stream.extractall(destination, filter="fully_trusted")


def _install_llama(pin: dict[str, Any], runtime_root: Path, downloads: Path) -> Path:
    archive = downloads / pin["filename"]
    download_file(pin["url"], archive, pin["sha256"], pin["size_bytes"])
    # Release archive size is not fixed in the plan, so verify only the official digest here.
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    if actual != pin["sha256"]:
        raise BootstrapError("runtime archive SHA-256 mismatch")
    version_root = runtime_root / pin["build"]
    existing = next(version_root.rglob("llama-server"), None) if version_root.is_dir() else None
    if existing is not None:
        version = subprocess.run([str(existing), "--version"], text=True, capture_output=True, timeout=30, check=False)
        if f"build {pin['build'][1:]}" in (version.stdout + version.stderr):
            return existing
    staging = Path(tempfile.mkdtemp(prefix=".llama-", dir=runtime_root))
    try:
        safe_extract_tar(archive, staging)
        binary = next((path for path in staging.rglob("llama-server") if path.is_file()), None)
        if binary is None:
            raise BootstrapError("runtime archive did not contain llama-server")
        binary.chmod(0o700)
        completed = subprocess.run([str(binary), "--version"], text=True, capture_output=True, timeout=30, check=False)
        if completed.returncode != 0 or f"build {pin['build'][1:]}" not in (completed.stdout + completed.stderr):
            raise BootstrapError("installed llama.cpp build verification failed")
        if version_root.exists():
            shutil.rmtree(version_root)
        version_root.mkdir(parents=True, exist_ok=True)
        for item in staging.iterdir():
            shutil.move(str(item), version_root / item.name)
        return next(version_root.rglob("llama-server"))
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _install_mlx(pin: dict[str, Any], runtime_root: Path, downloads: Path) -> Path:
    wheel = downloads / pin["filename"]
    download_file(pin["url"], wheel, pin["sha256"], pin["size_bytes"])
    venv = runtime_root / "mlx-venv"
    if not (venv / "bin" / "python3").is_file():
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    pip = venv / "bin" / "pip"
    python = venv / "bin" / "python3"
    installed = subprocess.run(
        [str(python), "-c", "import importlib.metadata as m; print(m.version('mlx-lm'))"],
        text=True, capture_output=True, timeout=30, check=False,
    )
    if installed.returncode != 0 or installed.stdout.strip() != pin["version"]:
        subprocess.run([str(pip), "install", str(wheel)], check=True)
    verified = subprocess.run(
        [str(python), "-c", "import importlib.metadata as m; print(m.version('mlx-lm'))"],
        text=True, capture_output=True, timeout=30, check=True,
    ).stdout.strip()
    if verified != pin["version"]:
        raise BootstrapError("installed mlx-lm version mismatch")
    return python


def bootstrap(
    plan_path: Path,
    root: Path,
    *,
    dry_run: bool = False,
    runtime_root_override: Path | None = None,
    model_root_override: Path | None = None,
) -> dict[str, Any]:
    """Prepare or verify runtime/model files and emit a public-safe receipt."""
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise BootstrapError("cannot read bootstrap plan") from error
    backend = str((plan.get("machine") or {}).get("backend") or "")
    pin = select_runtime_pin(backend, platform.machine())
    validate_plan_pin(plan, pin)
    root = root.resolve()
    runtime_root = (runtime_root_override or (root / "runtime")).resolve()
    model_base = (model_root_override or (root / "models")).resolve()
    model_root = model_base / "" if model_root_override is not None else model_base / str((plan.get("machine") or {}).get("id") or "model")
    downloads = root / "downloads"
    receipt = build_bootstrap_receipt(plan, pin, model_root=model_root, runtime_root=runtime_root)
    if dry_run:
        return receipt
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    runtime_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    downloads.mkdir(parents=True, exist_ok=True, mode=0o700)
    model_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if pin["engine"] == "llama.cpp":
        receipt["runtime_binary"] = _portable_path(_install_llama(pin, runtime_root, downloads))
    else:
        receipt["runtime_binary"] = _portable_path(_install_mlx(pin, runtime_root, downloads))
    for item in model_downloads(plan):
        target = model_root / item["path"]
        download_file(item["url"], target, item["sha256"], item["size_bytes"])
    return receipt


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--plan", type=Path, required=True)
    result.add_argument("--root", type=Path, required=True)
    result.add_argument("--dry-run", action="store_true")
    result.add_argument("--runtime-root", type=Path)
    result.add_argument("--model-root", type=Path)
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        receipt = bootstrap(
            args.plan,
            args.root,
            dry_run=args.dry_run,
            runtime_root_override=args.runtime_root,
            model_root_override=args.model_root,
        )
    except (BootstrapError, OSError, subprocess.SubprocessError) as error:
        print(f"bootstrap stopped: {error}", file=sys.stderr)
        return 2
    print(json.dumps(receipt, indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
