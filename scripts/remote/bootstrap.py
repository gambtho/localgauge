#!/usr/bin/env python3
"""Bootstrap pinned llama.cpp or MLX runtimes and public model files."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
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
                "executable_sha256": "ac0a9125316f23a52e4bf115ec17411f7248f9548c937f2c31ee149eba2e2205",
            },
        },
        "rocm": {
            "x86_64": {
                "filename": "llama-b13034-bin-ubuntu-rocm-10.0-x64.tar.gz",
                "sha256": "fecc5213ce6b5d1652dc5f06f5549972bbe315f0c778f38f4b677ffd87328616",
                "size_bytes": 306400141,
                "executable_sha256": "ac0a9125316f23a52e4bf115ec17411f7248f9548c937f2c31ee149eba2e2205",
            },
        },
        "vulkan": {
            "x86_64": {
                "filename": "llama-b13034-bin-ubuntu-vulkan-x64.tar.gz",
                "sha256": "731606b4b6f69a09ee698ce810d52245e53e49f7c1973bec5a33b12682dae0e5",
                "size_bytes": 36598286,
                "executable_sha256": "0474798e5d2c0c2b4873747eaac347e8a4a059d40a826f0313fe40b16ccebfa9",
            },
            "arm64": {
                "filename": "llama-b13034-bin-ubuntu-vulkan-arm64.tar.gz",
                "sha256": "5866161c397502228d8a2d75f4b05220284f6ed7e567a03ce5539d55389bfaad",
                "size_bytes": 29388519,
                "executable_sha256": "aeeff2afcd4977d3cd8ee4e350175e0ad46b3390a3f5b897bb70bfd6266c1904",
            },
        },
    },
    "darwin": {
        "metal": {
            "arm64": {
                "filename": "llama-b13034-bin-macos-arm64.tar.gz",
                "sha256": "495d4fc50cd3f0c7e55f87edd4e42cc456f593355f7364f8d3869224b3322f45",
                "size_bytes": 17195486,
                "executable_sha256": "4f93ed7028b726f0df2db407d81621d939c7afff92625abd48ae1bba8f74bed6",
            },
            "x86_64": {
                "filename": "llama-b13034-bin-macos-x64.tar.gz",
                "sha256": "fce51a8d1b396cde52a710d061c163fb81c8d61f182e31879265ced17ed49076",
                "size_bytes": 12803071,
                "executable_sha256": "83e211eeb61dc75f459b0e0f1b95af286ecf7eca054471201a71f341a6fd618c",
            },
        },
    },
}
OMLX_PIN = {
    "engine": "omlx",
    "version": "0.8.5",
    "revision": "318f6c65e1ba74772233e67b0c0e1b094f5ba96c",
    "sha256": "31e217f4b90f3902066298c1f9e03b3f7213b31051259c25a3061a5ed0477698",
    "filename": "omlx-0.8.5-cp311-cp311-macosx_15_0_universal2.whl",
    "url": "https://github.com/jundot/omlx/releases/download/v0.8.5/omlx-0.8.5-cp311-cp311-macosx_15_0_universal2.whl",
    "source": "prebuilt",
    "size_bytes": 41769123,
    "dependency_lock": "omlx-0.8.5-requirements.txt",
    "dependency_lock_sha256": "3e1a9775a2106fbd702a5a24ec53d1441b9fcaefb90cce5350c01d3918b86bb5",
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
    "dependency_lock": "mlx-0.32.2-requirements.txt",
    "dependency_lock_sha256": "abd741a49ee47f5282fa3bb3d20228c91860374d0561d53068a103651e01a77e",
}


class BootstrapError(RuntimeError):
    """A runtime or model bootstrap check failed closed."""


def select_runtime_pin(
    backend: str,
    architecture: str,
    *,
    engine: str | None = None,
) -> dict[str, Any]:
    """Select one immutable runtime asset for the backend and host architecture."""
    architecture = "arm64" if architecture in {"arm64", "aarch64"} else "x86_64" if architecture == "x86_64" else architecture
    if backend == "mlx":
        if architecture != "arm64":
            raise BootstrapError("MLX is supported only on Apple arm64 hosts")
        if engine == "omlx":
            return dict(OMLX_PIN)
        if engine in {None, "mlx-lm"}:
            return dict(MLX_PIN)
        raise BootstrapError(f"unknown MLX serving engine: {engine}")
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
        **({"executable_sha256": asset["executable_sha256"]} if asset.get("executable_sha256") else {}),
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
    executable = runtime.get("executable_sha256")
    if pin.get("executable_sha256") is not None and executable != pin.get("executable_sha256"):
        raise BootstrapError("runtime.executable_sha256 must match the pinned llama.cpp executable")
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


def parse_omlx_lock(path: Path) -> dict[str, str]:
    """Read the exact package versions pinned by the oMLX uv lock."""
    packages: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as error:
        raise BootstrapError("cannot read oMLX dependency lock") from error
    for line in lines:
        value = line.split("#", 1)[0].strip()
        if not value:
            continue
        if " @ git+" in value:
            name, source = value.split(" @ git+", 1)
            revision = source.rsplit("@", 1)[-1].rstrip("\\")
            packages[re.sub(r"[-_.]+", "-", name.lower())] = revision
            continue
        requirement = value.removesuffix("\\").split(" ", 1)[0]
        name, equal, version = requirement.partition("==")
        if equal and name and version:
            packages[re.sub(r"[-_.]+", "-", name.lower())] = version
    required = {
        "omlx": OMLX_PIN["version"],
        "mlx": "0.32.5",
        "mlx-metal": "0.32.5",
        "mlx-lm": "0d4d3d04f8ab7ce4a51e7209e8615755a48ba94d",
    }
    for name, expected in required.items():
        if packages.get(name) != expected:
            if name == "omlx" and "omlx @ https://github.com/jundot/omlx/releases/download/v0.8.5/" in path.read_text(encoding="utf-8"):
                continue
            raise BootstrapError(f"oMLX lock is missing required pin: {name}")
    return packages


def parse_mlx_lock(path: Path) -> dict[str, str]:
    """Read an exact package==version plus SHA-256 dependency lock."""
    packages: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as error:
        raise BootstrapError("cannot read MLX dependency lock") from error
    for line in lines:
        value = line.split("#", 1)[0].strip()
        if not value:
            continue
        requirement, separator, hash_text = value.partition(" --hash=")
        name, equal, version = requirement.partition("==")
        if not separator or not equal or not name or not version or not hash_text.startswith("sha256=") or len(hash_text.removeprefix("sha256=")) != 64:
            raise BootstrapError("MLX lock entries must pin version and SHA-256")
        normalized = name.lower().replace("_", "-")
        if normalized in packages and packages[normalized] != version:
            raise BootstrapError("MLX lock contains conflicting package versions")
        packages[normalized] = version
    required = {"mlx-lm", "mlx", "mlx-metal", "transformers"}
    if not required.issubset(packages):
        raise BootstrapError("MLX lock is missing a required runtime package")
    return packages


def verify_mlx_environment(python: Path, lock_path: Path) -> bool:
    """Compare the complete locked package set against the installed venv."""
    locked = parse_mlx_lock(lock_path)
    script = "import importlib.metadata as m; print('\\n'.join(f'{d.metadata[\"Name\"].lower().replace(\"_\",\"-\")}=={d.version}' for d in m.distributions()))"
    completed = subprocess.run([str(python), "-c", script], text=True, capture_output=True, timeout=30, check=False)
    if completed.returncode != 0:
        return False
    installed = dict(line.split("==", 1) for line in completed.stdout.splitlines() if "==" in line)
    return all(installed.get(name) == version for name, version in locked.items())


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
            **({"dependency_lock": pin["dependency_lock"], "dependency_lock_sha256": pin["dependency_lock_sha256"]} if pin.get("dependency_lock") else {}),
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
            link_escapes = member.issym() and not (target.parent / member.linkname).resolve().is_relative_to(root)
            if not target.is_relative_to(root) or member.islnk() or link_escapes:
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
        expected_executable = pin.get("executable_sha256")
        if expected_executable and hashlib.sha256(existing.read_bytes()).hexdigest() == expected_executable:
            return existing
        version = subprocess.run([str(existing), "--version"], text=True, capture_output=True, timeout=30, check=False)
        if not expected_executable and f"build {pin['build'][1:]}" in (version.stdout + version.stderr):
            return existing
    staging = Path(tempfile.mkdtemp(prefix=".llama-", dir=runtime_root))
    try:
        safe_extract_tar(archive, staging)
        binary = next((path for path in staging.rglob("llama-server") if path.is_file()), None)
        if binary is None:
            raise BootstrapError("runtime archive did not contain llama-server")
        binary.chmod(0o700)
        if pin.get("executable_sha256") and hashlib.sha256(binary.read_bytes()).hexdigest() != pin["executable_sha256"]:
            raise BootstrapError("extracted llama-server SHA-256 mismatch")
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


def verify_omlx_environment(python: Path, lock_path: Path, pin: dict[str, Any] | None = None) -> bool:
    """Compare installed distributions, VCS revisions and install receipt with the lock."""
    locked = parse_omlx_lock(lock_path)
    if pin is not None:
        receipt_path = python.parent.parent / "omlx-install.json"
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if receipt != {
            "wheel_sha256": pin["sha256"],
            "wheel_url": pin["url"],
            "lock_sha256": hashlib.sha256(lock_path.read_bytes()).hexdigest(),
        }:
            return False
    script = r'''import importlib.metadata as m, json
for d in m.distributions():
    name = __import__("re").sub(r"[-_.]+", "-", (d.metadata["Name"] or "").lower())
    source = ""
    artifact_sha256 = ""
    for file in d.files or ():
        if str(file).endswith("direct_url.json"):
            try:
                document = json.loads(file.locate().read_text())
                source = str(((document.get("vcs_info") or {}).get("commit_id") or ""))
                artifact_sha256 = str(((document.get("archive_info") or {}).get("hashes") or {}).get("sha256") or "")
            except Exception:
                pass
            break
    print(f"{name}=={d.version}=={source}=={artifact_sha256}")
'''
    completed = subprocess.run([str(python), "-c", script], text=True, capture_output=True, timeout=30, check=False)
    if completed.returncode != 0:
        return False
    installed: dict[str, tuple[str, str, str]] = {}
    for line in completed.stdout.splitlines():
        parts = line.split("==", 3)
        if len(parts) == 4:
            installed[parts[0]] = (parts[1], parts[2], parts[3])
    for name, expected in locked.items():
        current = installed.get(name)
        if current is None:
            return False
        if expected != current[0] and not (current[1] and current[1].startswith(expected)):
            return False
    current_omlx = installed.get("omlx")
    return bool(current_omlx and current_omlx[0] == OMLX_PIN["version"])


def _python_version(python: Path) -> tuple[int, int] | None:
    completed = subprocess.run(
        [str(python), "-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"],
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if completed.returncode != 0:
        return None
    try:
        major, minor = completed.stdout.strip().split(".", 1)
        return int(major), int(minor)
    except ValueError:
        return None


def _python311() -> Path:
    current = Path(sys.executable)
    if _python_version(current) == (3, 11):
        return current
    candidate = shutil.which("python3.11")
    if candidate and _python_version(Path(candidate)) == (3, 11):
        return Path(candidate)
    raise BootstrapError("oMLX 0.8.5 requires an existing Python 3.11 interpreter")


def _install_omlx(pin: dict[str, Any], runtime_root: Path, downloads: Path, lock_path: Path) -> Path:
    wheel = downloads / pin["filename"]
    download_file(pin["url"], wheel, pin["sha256"], pin["size_bytes"])
    lock_digest = hashlib.sha256(lock_path.read_bytes()).hexdigest()
    if lock_digest != pin["dependency_lock_sha256"]:
        raise BootstrapError("oMLX dependency lock SHA-256 mismatch")
    uv = shutil.which("uv")
    if uv is None:
        raise BootstrapError("uv is required to install the hash-locked oMLX environment")
    venv = runtime_root / "omlx-venv"
    python = venv / "bin" / "python"
    cache = downloads.parent / "cache" / "uv"
    temporary = downloads.parent / "tmp"
    cache.mkdir(parents=True, exist_ok=True)
    temporary.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment.update({
        "UV_CACHE_DIR": str(cache),
        "TMPDIR": str(temporary),
    })
    if python.is_file() and _python_version(python) != (3, 11):
        raise BootstrapError("existing oMLX venv is not Python 3.11; use a separate runtime root")
    if not python.is_file():
        subprocess.run(
            [uv, "venv", "--python", str(_python311()), str(venv)],
            env=environment,
            check=True,
        )
    if not verify_omlx_environment(python, lock_path, pin):
        subprocess.run([
            uv, "pip", "sync", "--python", str(python), "--strict", str(lock_path),
        ], env=environment, check=True)
    if not verify_omlx_environment(python, lock_path):
        raise BootstrapError("installed oMLX environment does not match the pinned lock")
    receipt = python.parent.parent / "omlx-install.json"
    receipt.write_text(json.dumps({
        "wheel_sha256": pin["sha256"],
        "wheel_url": pin["url"],
        "lock_sha256": hashlib.sha256(lock_path.read_bytes()).hexdigest(),
    }, sort_keys=True) + "\n", encoding="utf-8")
    receipt.chmod(0o600)
    if not verify_omlx_environment(python, lock_path, pin):
        raise BootstrapError("installed oMLX receipt does not match the pinned assets")
    return python


def _install_mlx(pin: dict[str, Any], runtime_root: Path, downloads: Path, lock_path: Path) -> Path:
    wheel = downloads / pin["filename"]
    download_file(pin["url"], wheel, pin["sha256"], pin["size_bytes"])
    venv = runtime_root / "mlx-venv"
    if not (venv / "bin" / "python3").is_file():
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    pip = venv / "bin" / "pip"
    python = venv / "bin" / "python3"
    lock_digest = hashlib.sha256(lock_path.read_bytes()).hexdigest()
    if lock_digest != pin["dependency_lock_sha256"]:
        raise BootstrapError("MLX dependency lock SHA-256 mismatch")
    if not verify_mlx_environment(python, lock_path):
        subprocess.run([
            str(pip), "install", "--only-binary=:all:", "--require-hashes", "-r", str(lock_path)
        ], check=True)
    if not verify_mlx_environment(python, lock_path):
        raise BootstrapError("installed MLX environment does not match the locked dependency set")
    return python


def bootstrap(
    plan_path: Path,
    root: Path,
    *,
    dry_run: bool = False,
    runtime_root_override: Path | None = None,
    model_root_override: Path | None = None,
    mlx_lock: Path | None = None,
) -> dict[str, Any]:
    """Prepare or verify runtime/model files and emit a public-safe receipt."""
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise BootstrapError("cannot read bootstrap plan") from error
    backend = str((plan.get("machine") or {}).get("backend") or "")
    pin = select_runtime_pin(backend, platform.machine(), engine=str((plan.get("runtime") or {}).get("engine") or ""))
    validate_plan_pin(plan, pin)
    root = root.resolve()
    runtime_root = (runtime_root_override or (root / "runtime")).resolve()
    model_base = (model_root_override or (root / "models")).resolve()
    runtime_engine = str((plan.get("runtime") or {}).get("engine") or "")
    default_model_name = (
        str((plan.get("server") or {}).get("model_alias") or "")
        if runtime_engine == "omlx"
        else str((plan.get("machine") or {}).get("id") or "model")
    )
    if runtime_engine == "omlx" and (not default_model_name or Path(default_model_name).name != default_model_name):
        raise BootstrapError("oMLX model alias must be a single directory name")
    model_root = model_base / "" if model_root_override is not None else model_base / default_model_name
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
    elif pin["engine"] == "omlx":
        lock_path = (mlx_lock or Path(__file__).with_name(pin["dependency_lock"])).resolve()
        receipt["runtime_binary"] = _portable_path(_install_omlx(pin, runtime_root, downloads, lock_path))
    else:
        lock_path = (mlx_lock or Path(__file__).with_name(pin["dependency_lock"])).resolve()
        receipt["runtime_binary"] = _portable_path(_install_mlx(pin, runtime_root, downloads, lock_path))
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
    result.add_argument("--mlx-lock", type=Path)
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
            mlx_lock=args.mlx_lock,
        )
    except (BootstrapError, OSError, subprocess.SubprocessError) as error:
        print(f"bootstrap stopped: {error}", file=sys.stderr)
        return 2
    print(json.dumps(receipt, indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
