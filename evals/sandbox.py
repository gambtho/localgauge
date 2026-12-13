"""Construct the full-process bubblewrap boundary for a pi-local attempt."""

from __future__ import annotations

import importlib.util
import os
import shutil
from dataclasses import dataclass
from pathlib import Path


BENCH_DIR = Path(__file__).resolve().parents[1] / "bench"
EMPTY_FILE = BENCH_DIR / "empty"
SANDBOX_ID = "65534"
GO_MOD_CACHE = "/sandbox/.cache/go-mod"


@dataclass(frozen=True)
class OfflineSandboxPaths:
    bwrap: Path
    go_root: Path

    @classmethod
    def from_host(cls) -> OfflineSandboxPaths:
        """Resolve only the tools needed for Pi-free offline verification."""
        bwrap_name = shutil.which("bwrap")
        go_name = shutil.which("go")
        if not bwrap_name:
            raise RuntimeError("bwrap executable was not found on PATH")
        if not go_name:
            raise RuntimeError("go executable was not found on PATH")
        go_root = Path(go_name).resolve().parent.parent
        home = Path.home().resolve()
        if go_root == home or home.is_relative_to(go_root):
            raise RuntimeError("tool install root would expose the host home directory")
        return cls(bwrap=Path(bwrap_name).resolve(), go_root=go_root)


@dataclass(frozen=True)
class SandboxPaths:
    bwrap: Path
    profile_dir: Path
    bench_dir: Path
    pi_release: Path
    node_root: Path
    go_root: Path
    python_root: Path
    python_test_packages: tuple[Path, ...] = ()

    @classmethod
    def from_repo(cls, repo_root: Path) -> SandboxPaths:
        """Resolve the checked-in profile and host toolchain paths without exposing home."""
        repo_root = repo_root.resolve()
        bwrap_name = shutil.which("bwrap")
        node_name = shutil.which("node")
        go_name = shutil.which("go")
        python_name = shutil.which("python3")
        pytest_name = shutil.which("pytest")
        if not bwrap_name:
            raise RuntimeError("bwrap executable was not found on PATH")
        if not node_name:
            raise RuntimeError("node executable was not found on PATH")
        if not go_name:
            raise RuntimeError("go executable was not found on PATH")
        if not python_name:
            raise RuntimeError("python3 executable was not found on PATH")
        if not pytest_name:
            raise RuntimeError("pytest executable was not found on PATH")
        bwrap = Path(bwrap_name).resolve()
        node = Path(node_name).resolve()
        go = Path(go_name).resolve()
        python = Path(python_name).resolve()
        pytest = Path(pytest_name).resolve()
        python_test_packages = []
        required = ("pytest", "_pytest", "pluggy", "iniconfig", "packaging", "pygments")
        for name in (*required, "py", "exceptiongroup", "tomli"):
            spec = importlib.util.find_spec(name)
            if spec is None or spec.origin is None:
                if name in required:
                    raise RuntimeError(f"pytest package {name} was not found")
                continue
            location = Path(spec.origin).resolve()
            python_test_packages.append(location.parent if spec.submodule_search_locations is not None else location)
        if python.parent.parent != pytest.parent.parent:
            raise RuntimeError(
                f"python3 and pytest must come from the same install root: "
                f"python3 resolved to {python} and pytest resolved to {pytest}. "
                "Install pytest into that python3 with `python3 -m pip install pytest`, "
                "or put the bin directory of a Python that has pytest first on PATH. "
                "A virtual environment does not work because its python3 resolves to the base install."
            )
        pi_override = os.environ.get("PI_EVAL_PI_RELEASE")
        if pi_override:
            pi_release = Path(pi_override).resolve()
        else:
            install_root = Path.home() / ".pi" / "agent" / "install"
            version_file = install_root / "current-version"
            try:
                version = version_file.read_text().strip()
            except FileNotFoundError:
                raise RuntimeError(
                    f"Pi release was not found at {version_file}. "
                    "An `npm install -g` Pi does not create it: either install Pi with its "
                    "installer (https://pi.dev/install.sh) or set PI_EVAL_PI_RELEASE to a folder "
                    "made with `npm install --prefix DIR --ignore-scripts "
                    "@earendil-works/pi-coding-agent@1.7.0`."
                ) from None
            pi_release = (install_root / "releases" / version).resolve()
        home = Path.home().resolve()
        tool_roots = (node.parent.parent, go.parent.parent, python.parent.parent)
        if any(root == home or home.is_relative_to(root) for root in tool_roots):
            raise RuntimeError("tool install root would expose the host home directory")
        result = cls(
            bwrap=bwrap,
            profile_dir=(repo_root / "profiles" / "pi-local").resolve(),
            bench_dir=(repo_root / "bench").resolve(),
            pi_release=pi_release,
            node_root=node.parent.parent,
            go_root=go.parent.parent,
            python_root=python.parent.parent,
            python_test_packages=tuple(python_test_packages),
        )
        for name, path in result.__dict__.items():
            if isinstance(path, Path) and not path.exists():
                raise FileNotFoundError(f"required sandbox {name} path does not exist: {path}")
        return result


def _toolchain_bind(source: Path | str, target: str) -> list[str]:
    """Keep the runtime and stdlib; mask installed third-party Python packages on every alias."""
    root = Path(source)
    library_roots = ("", "lib/", "lib64/", "local/lib/", "local/lib64/")
    package_dirs = ("python*/*-packages", "python*/ensurepip/_bundled")
    patterns = [lib + packages for lib in library_roots for packages in package_dirs]
    patterns.extend(("share/python-wheels", "local/share/python-wheels"))
    # node-gyp can ship a second copy of packaging outside Python's package dirs.
    for prefix in ("", "local/"):
        for modules in ("lib/node_modules/", "lib64/node_modules/", "share/nodejs/"):
            patterns.extend(prefix + modules + layout + "node-gyp/gyp/pylib/packaging"
                            for layout in ("", "npm/node_modules/"))
    masked = sorted({str(Path(target) / child.relative_to(root))
                     for pattern in patterns for child in root.glob(pattern) if child.is_dir()})
    command = ["--ro-bind", str(root), target]
    for path in masked:
        command.extend(("--tmpfs", path, "--remount-ro", path))
    return command


def build_bwrap_command(
    paths: SandboxPaths | OfflineSandboxPaths,
    *,
    task_dir: Path,
    state_dir: Path,
    inner_command: list[str],
    extra_env: dict[str, str] | None = None,
    task_read_only: bool = False,
    network_isolated: bool = True,
    read_only_binds: tuple[tuple[Path | str, str], ...] = (),
    inference_socket: Path | None = None,
    local_profile: bool = False,
    include_pytest: bool = True,
) -> list[str]:
    """Return a bwrap command that exposes only the task, state and read-only tooling."""
    task_dir = task_dir.resolve()
    state_dir = state_dir.resolve()
    if task_dir == state_dir or not task_dir.is_dir() or not state_dir.is_dir():
        raise ValueError("task_dir and state_dir must be distinct existing directories")
    if not inner_command or any(not isinstance(argument, str) for argument in inner_command):
        raise ValueError("inner_command must be a non-empty string command")
    if inference_socket is not None:
        if not isinstance(paths, SandboxPaths):
            raise ValueError("inference requires the full solver toolchain")
        local_profile = True
        inference_socket = inference_socket.resolve()
        if not inference_socket.exists() or not inference_socket.parent.is_dir():
            raise ValueError("inference_socket must be an existing socket")
        inner_command = [
            "/usr/bin/python3",
            "/opt/model/bench/inference_bridge.py",
            "--socket",
            f"/run/model-inference/{inference_socket.name}",
            "--port",
            "8080",
            "--",
            *inner_command,
        ]

    environment = {
        "HOME": "/sandbox",
        "PATH": "/opt/go/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TMPDIR": "/tmp",
        "XDG_CACHE_HOME": "/sandbox/.cache",
        "XDG_CONFIG_HOME": "/sandbox/.config",
        "XDG_DATA_HOME": "/sandbox/.local/share",
        "XDG_RUNTIME_DIR": "/sandbox/.runtime",
        "PI_LOCAL_AGENT_DIR": "/sandbox/.pi-local/agent",
        "GOROOT": "/opt/go",
        "GOTOOLCHAIN": "local",
        "GOFLAGS": "-mod=mod",
        "GOPROXY": "off",
        "GOCACHE": "/sandbox/.cache/go-build",
        "GOMODCACHE": GO_MOD_CACHE,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTEST_ADDOPTS": "-p no:cacheprovider",
    }
    if isinstance(paths, SandboxPaths):
        environment.update({
            "PATH": "/opt/pi/node_modules/.bin:/opt/node/bin:/opt/go/bin:/opt/python/bin:/usr/bin:/bin",
            "PYTHONPATH": "/opt/python-deps",
        })
    if extra_env:
        environment.update({str(name): str(value) for name, value in extra_env.items()})

    command = [
        str(paths.bwrap),
        "--unshare-user",
        "--uid", SANDBOX_ID,
        "--gid", SANDBOX_ID,
        # A nested user namespace could otherwise mount another procfs.
        "--disable-userns",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--hostname", "sandbox",
    ]
    if network_isolated:
        command.append("--unshare-net")
    command.extend([
        "--new-session",
        "--die-with-parent",
        "--clearenv",
        "--dir",
        "/home",
        "--dir",
        "/sandbox",
        "--dir",
        "/opt",
        "--dir",
        "/run",
        "--ro-bind", str(EMPTY_FILE), "/etc/hostname",
        "--ro-bind", str(EMPTY_FILE), "/etc/machine-id",
        "--ro-bind", str(BENCH_DIR / "sandbox.passwd"), "/etc/passwd",
        "--ro-bind", str(BENCH_DIR / "sandbox.group"), "/etc/group",
    ])
    for system_root in ("/usr", "/bin", "/lib", "/lib64"):
        command.extend(_toolchain_bind(system_root, system_root))
    command.extend(_toolchain_bind(paths.go_root, "/opt/go"))
    if isinstance(paths, SandboxPaths):
        for source, target in ((paths.pi_release, "/opt/pi"), (paths.node_root, "/opt/node"),
                               (paths.python_root, "/opt/python")):
            command.extend(_toolchain_bind(source, target))
        if include_pytest:
            for package in paths.python_test_packages:
                command.extend(("--ro-bind", str(package), f"/opt/python-deps/{package.name}"))
        # Hosted Pi and its Responses preload run outside the tool sandbox.
        # Only in-sandbox consumers get individual files from bench/.
        bench_files = []
        if local_profile:
            command.extend(("--ro-bind", str(paths.profile_dir), "/opt/model/profiles/pi-local"))
            bench_files.extend(("__init__.py", "http.py", "profile.py"))  # Imported by install.py.
        if inference_socket is not None:
            bench_files.append("inference_bridge.py")
        if "--require=/opt/model/bench/pi_fetch_capture.cjs" in environment.get("NODE_OPTIONS", "").split():
            bench_files.append("pi_fetch_capture.cjs")
        for name in bench_files:
            command.extend(("--ro-bind", str(paths.bench_dir / name), f"/opt/model/bench/{name}"))
    command.extend([
        "--ro-bind" if task_read_only else "--bind",
        str(task_dir),
        "/workspace",
        "--bind",
        str(state_dir),
        "/sandbox",
    ])
    for source, destination in read_only_binds:
        source = Path(source).resolve()
        if not source.exists():
            raise FileNotFoundError(f"read-only bind source does not exist: {source}")
        destination_path = Path(destination)
        if not destination_path.is_absolute():
            raise ValueError("read-only bind destination must be absolute")
        if destination_path.is_relative_to("/sandbox"):
            mounted_path = Path("/sandbox")
            for part in destination_path.relative_to("/sandbox").parts:
                mounted_path /= part
                command.extend(("--dir", str(mounted_path)))
        command.extend(("--ro-bind", str(source), str(destination_path)))
    command.extend([
        "--tmpfs",
        "/tmp",
        # Even a fresh procfs shows host source paths in each PID's mountinfo.
        "--dir",
        "/proc",
        "--dev",
        "/dev",
        "--chdir",
        "/workspace",
    ])
    if inference_socket is not None:
        command.extend((
            "--ro-bind",
            str(inference_socket.parent),
            "/run/model-inference",
        ))
    for name, value in environment.items():
        command.extend(("--setenv", name, value))
    command.extend(("--", *inner_command))
    return command


def build_offline_bwrap_command(
    paths: OfflineSandboxPaths,
    *,
    task_dir: Path,
    state_dir: Path,
    module_cache: Path,
    inner_command: list[str],
    network_isolated: bool = True,
) -> list[str]:
    """Build a Pi/Node-independent sandbox for offline corpus verification."""
    task_dir = task_dir.resolve()
    state_dir = state_dir.resolve()
    module_cache = module_cache.resolve()
    for name, path in (("task_dir", task_dir), ("state_dir", state_dir), ("module_cache", module_cache)):
        if not path.is_dir():
            raise ValueError(f"{name} must be an existing directory")
    if task_dir == state_dir or task_dir == module_cache or state_dir == module_cache:
        raise ValueError("task, state and module cache directories must be distinct")
    if not inner_command or any(not isinstance(argument, str) for argument in inner_command):
        raise ValueError("inner_command must be a non-empty string command")
    (state_dir / ".cache").mkdir(parents=True, exist_ok=True)
    (state_dir / ".cache" / "go-mod").mkdir(parents=True, exist_ok=True)

    command = [
        str(paths.bwrap),
        "--unshare-user",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
    ]
    if network_isolated:
        command.append("--unshare-net")
    command.extend([
        "--new-session",
        "--die-with-parent",
        "--clearenv",
        "--dir", "/home",
        "--dir", "/sandbox",
        "--dir", "/opt",
        "--ro-bind", "/etc", "/etc",
    ])
    # Real-task verifier commands, like their solver feedback, use stdlib Python.
    for system_root in ("/usr", "/bin", "/lib", "/lib64"):
        command.extend(_toolchain_bind(system_root, system_root))
    command.extend(_toolchain_bind(paths.go_root, "/opt/go"))
    command.extend([
        "--ro-bind", str(task_dir), "/workspace",
        "--bind", str(state_dir), "/sandbox",
        "--ro-bind", str(module_cache), "/sandbox/.cache/go-mod",
        "--tmpfs", "/tmp",
        "--proc", "/proc",
        "--dev", "/dev",
        "--chdir", "/workspace",
        "--setenv", "HOME", "/sandbox",
        "--setenv", "PATH", "/opt/go/bin:/usr/bin:/bin",
        "--setenv", "LANG", "C.UTF-8",
        "--setenv", "LC_ALL", "C.UTF-8",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "XDG_CACHE_HOME", "/sandbox/.cache",
        "--setenv", "GOTOOLCHAIN", "local",
        "--setenv", "GOFLAGS", "-mod=mod",
        "--setenv", "GOPROXY", "off",
        "--setenv", "GOCACHE", "/sandbox/.cache/go-build",
        "--setenv", "GOMODCACHE", "/sandbox/.cache/go-mod",
        "--", *inner_command,
    ])
    return command
