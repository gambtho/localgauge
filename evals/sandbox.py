"""Plan the full-process sandbox for a task command and render it for Bubblewrap or macOS."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any
from pathlib import Path


BENCH_DIR = Path(__file__).resolve().parents[1] / "bench"
EMPTY_FILE = BENCH_DIR / "empty"
SANDBOX_ID = "65534"
WORKSPACE = "/workspace"
STATE_HOME = "/sandbox"
TEMP_DIR = "/tmp"
GO_MOD_CACHE = "/sandbox/.cache/go-mod"
HOST_ROOT = Path("/")
BACKEND_ENV = "LOCALGAUGE_SANDBOX"
BUBBLEWRAP = "bubblewrap"
SEATBELT = "seatbelt"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
COMMAND_LINE_TOOLS = "/Library/Developer/CommandLineTools"  # Where macOS tasks get git.
# Kept out of the task files: editing one would change the task's version.
UNGRADABLE_PATH = Path(__file__).resolve().parent / "tasks" / "ungradable.json"


def sandbox_backend(environ: Mapping[str, str], *, platform: str = sys.platform) -> str:
    """Return the chosen backend. The experimental macOS one runs only when LOCALGAUGE_SANDBOX=seatbelt."""
    backend = environ.get(BACKEND_ENV) or BUBBLEWRAP
    if backend not in (BUBBLEWRAP, SEATBELT):
        raise RuntimeError(f"{BACKEND_ENV} must be {BUBBLEWRAP} or {SEATBELT}, not {backend!r}")
    if backend == SEATBELT and platform != "darwin":
        raise RuntimeError(f"{BACKEND_ENV}={SEATBELT} works only on macOS")
    return backend


def sandbox_record() -> dict[str, str]:
    """Return what a result says about where its tasks ran."""
    return {"os": "macos" if sys.platform == "darwin" else sys.platform, "backend": sandbox_backend(os.environ)}


def ungradable_reason(task: str) -> str | None:
    """Say why this system can't grade the task whatever the model does, or None."""
    return json.loads(UNGRADABLE_PATH.read_text()).get(sandbox_record()["os"], {}).get(task)


@contextlib.contextmanager
def attempt_turn(folder: str | None = None) -> Iterator[None]:
    """On macOS, wait for this user's other attempts, so that none waits while its time limit runs."""
    if sandbox_backend(os.environ) != SEATBELT:
        yield
        return
    folder = folder or os.confstr(65537)  # _CS_DARWIN_USER_TEMP_DIR: one per user, whatever TMPDIR says.
    with open(Path(folder, "localgauge-attempt.lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("waiting for another Localgauge attempt on this Mac to finish", file=sys.stderr, flush=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@dataclass(frozen=True)
class OfflineSandboxPaths:
    bwrap: Path  # The sandbox program; sandbox-exec with the macOS backend.
    go_root: Path
    backend: str = BUBBLEWRAP

    @classmethod
    def from_host(cls) -> OfflineSandboxPaths:
        """Resolve only the tools needed for Pi-free offline verification."""
        tools, config = configured_tools()
        backend = sandbox_backend(os.environ)
        bwrap_name = SANDBOX_EXEC if backend == SEATBELT else _offline_tool("bwrap", tools, config)
        go_name = _offline_tool("go", tools, config)
        go_root = Path(go_name).resolve().parent.parent
        home = Path.home().resolve()
        if go_root == home or home.is_relative_to(go_root):
            raise RuntimeError("tool install root would expose the host home directory")
        return cls(bwrap=Path(bwrap_name).resolve(), go_root=go_root, backend=backend)


def configured_tools(environ: Mapping[str, str] | None = None) -> tuple[dict[str, Any], str]:
    """Return the settings file's ``tools`` object and the file's path.

    A broken file reads as no tools here: the run commands stop on it in the
    settings loader, and ``localgauge doctor`` reports it as its own check.
    """
    from evals import settings  # settings imports bench, which this module must not need at import time

    environ = os.environ if environ is None else environ
    path = settings.config_path(environ)
    try:
        document = settings.load_config(path)
    except settings.SettingsError:
        return {}, str(path)
    tools = document.get("tools")
    return (dict(tools) if isinstance(tools, Mapping) else {}), str(path)


def _configured_problem(name: str, value: Any, config: str) -> str | None:
    if not isinstance(value, str) or not os.path.isabs(value):
        return f"tools.{name} in {config} must be an absolute path, not {value!r}"
    if not Path(value).exists():
        return f"{name} at {value} (tools.{name} in {config}) does not exist"
    if name != "pi_release" and not (os.path.isfile(value) and os.access(value, os.X_OK)):
        return f"{name} at {value} (tools.{name} in {config}) is not an executable file"
    return None


def _configured_fix(name: str, config: str) -> str:
    return (f'Fix tools.{name} in {config}, or remove "{name}" from "tools" there and run '
            "./localgauge doctor --write to save the one on PATH.")


def _offline_tool(name: str, tools: Mapping[str, Any], config: str) -> str:
    if name in tools and tools[name] is not None:
        problem = _configured_problem(name, tools[name], config)
        if problem:
            raise RuntimeError(f"{problem}. {_configured_fix(name, config)}")
        return tools[name]
    located = shutil.which(name)
    if not located:
        raise RuntimeError(f"{name} executable was not found on PATH")
    return located


PYTEST_PACKAGES = ("pytest", "_pytest", "pluggy", "iniconfig", "packaging", "pygments")
OPTIONAL_PYTEST_PACKAGES = ("py", "exceptiongroup", "tomli")
PI_VERSION = "1.10.0"
_PI_INSTALL_HINT = (
    "`npm install --prefix DIR --ignore-scripts "
    f"@earendil-works/pi-coding-agent@{PI_VERSION}` and set PI_EVAL_PI_RELEASE to that DIR; "
    "`./localgauge doctor --write` then saves it."
)
PI_INSTALL_FIX = (
    "An `npm install -g` Pi does not create it: either install Pi with its "
    "installer (https://pi.dev/install.sh), or run " + _PI_INSTALL_HINT
)
PI_VERSION_FIX = "It may work. For comparable results, run " + _PI_INSTALL_HINT
# The sandbox mounts each tool's install root and runs <root>/bin/<name>, so the
# file PATH finds must resolve to a real binary of that tool inside a bin folder.
_TOOL_BINARY_PREFIX = {"node": "node", "go": "go", "python3": "python"}
_INSTALL_FIX = {
    "bwrap": "Install Bubblewrap (Debian/Ubuntu: `sudo apt install bubblewrap`).",
    "node": "Install Node.js (Debian/Ubuntu: `sudo apt install nodejs`), or put the bin directory of a Node install first on PATH.",
    "go": "Install Go (Debian/Ubuntu: `sudo apt install golang-go`), or put the bin directory of a Go install first on PATH.",
    "python3": "Install Python 3 (Debian/Ubuntu: `sudo apt install python3`), or put the bin directory of a Python install first on PATH.",
}
if sys.platform == "darwin":
    _INSTALL_FIX = {name: f"Install {name} and put its bin folder first on PATH (docs/run-on-mac.md, step 1)."
                    for name in _INSTALL_FIX}
    _INSTALL_FIX["bwrap"] = ("macOS has no Bubblewrap. Use the experimental macOS sandbox (docs/run-on-mac.md), "
                             "or run tasks on a Linux machine (docs/serve-on-mac.md).")
_PROBE_SCRIPT = """
import importlib.util, json, sys
packages = {}
for name in sys.argv[1:]:
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError):
        spec = None
    if spec is None or spec.origin is None:
        packages[name] = None
    else:
        packages[name] = {"origin": spec.origin, "package": spec.submodule_search_locations is not None}
print(json.dumps({"version": sys.version.split()[0], "packages": packages}))
"""


@dataclass(frozen=True)
class ToolCheck:
    """One setup check: ``status`` is ok, warn, fail or skip; every fail has a fix."""

    id: str
    status: str
    summary: str
    fix: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    error: type[Exception] = field(default=RuntimeError, repr=False, compare=False)

    @property
    def message(self) -> str:
        return f"{self.summary}. {self.fix}" if self.fix else self.summary

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "status": self.status, "summary": self.summary,
                "fix": self.fix, "detail": dict(self.detail)}


def probe_python(python: Path, names: tuple[str, ...], *, timeout: float = 10) -> dict[str, Any]:
    """Ask ``python`` itself where it finds each package, so the probe matches what the sandbox mounts."""
    completed = subprocess.run(
        [str(python), "-c", _PROBE_SCRIPT, *names],
        capture_output=True, text=True, timeout=timeout, cwd="/", check=False,
    )
    if completed.returncode != 0:
        last = (completed.stderr.strip().splitlines() or ["no output"])[-1]
        raise RuntimeError(f"exit status {completed.returncode}: {last}")
    document = json.loads(completed.stdout)
    if not isinstance(document, dict) or not isinstance(document.get("packages"), dict):
        raise ValueError("unexpected probe output")
    return document


def pi_version(release: Path) -> str | None:
    package = release / "node_modules" / "@earendil-works" / "pi-coding-agent" / "package.json"
    try:
        version = json.loads(package.read_text()).get("version")
    except (OSError, ValueError, AttributeError):
        return None
    return version if isinstance(version, str) else None


@dataclass(frozen=True)
class ToolReport:
    checks: tuple[ToolCheck, ...]
    paths: SandboxPaths | None
    python_version: str | None = None

    @property
    def failures(self) -> tuple[ToolCheck, ...]:
        return tuple(check for check in self.checks if check.status == "fail")

    def raise_first_failure(self) -> None:
        if self.failures:
            failure = self.failures[0]
            raise failure.error(failure.message)


def check_tools(
    repo_root: Path,
    *,
    which: Callable[[str], str | None] | None = None,
    probe: Callable[[Path, tuple[str, ...]], Mapping[str, Any]] | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    tools: Mapping[str, Any] | None = None,
) -> ToolReport:
    """Run every sandbox tool check and return all results, not just the first failure.

    ``SandboxPaths.from_repo``, Bench's pre-queue check and ``localgauge doctor``
    all call this, so they cannot disagree about a setup. A tool path in the
    settings file's ``tools`` object comes before PATH; ``PI_EVAL_PI_RELEASE``
    comes before ``tools.pi_release``. ``tools`` defaults to the file's object.
    """
    which = which or shutil.which
    probe = probe or probe_python
    environ = os.environ if environ is None else environ
    if tools is None:
        tools, config = configured_tools(environ)
    else:
        config = "the settings file"
    repo_root = Path(repo_root).resolve()
    checks: list[ToolCheck] = []
    found: dict[str, Path] = {}

    def add(check_id: str, status: str, summary: str, fix: str | None = None,
            error: type[Exception] = RuntimeError, **detail: Any) -> None:
        checks.append(ToolCheck(check_id, status, summary, fix, detail, error))

    backend = BUBBLEWRAP
    try:
        backend = sandbox_backend(environ)
    except RuntimeError as error:
        add("backend", "fail", str(error), f"Unset {BACKEND_ENV} to use Bubblewrap.")
    if backend == SEATBELT:
        found["bwrap"] = Path(SANDBOX_EXEC)
        add("sandbox-exec", "warn", f"{SANDBOX_EXEC}: the experimental macOS sandbox",
            "It is weaker than Bubblewrap. Don't run hostile code or private repositories in it.")

    for name in ("node", "go", "python3") if backend == SEATBELT else ("bwrap", "node", "go", "python3"):
        if tools.get(name) is not None:
            problem = _configured_problem(name, tools[name], config)
            if problem:
                add(name, "fail", problem, _configured_fix(name, config), source="config")
                continue
            located, source = tools[name], "config"
        else:
            located, source = which(name), "PATH"
        if not located:
            add(name, "fail", f"{name} executable was not found on PATH", _INSTALL_FIX[name])
            continue
        resolved = Path(located).resolve()
        prefix = _TOOL_BINARY_PREFIX.get(name)
        if prefix and not (
            resolved.name.startswith(prefix)
            and resolved.parent.name == "bin"
            and (resolved.parent.parent / "bin" / name).exists()
        ):
            add(name, "fail",
                f"{name} {'in ' + config if source == 'config' else 'on PATH'} ({located}) resolves to {resolved}, "
                f"which is not a {name} install's bin folder; this is usually a version-manager shim",
                f"Put the real install's bin directory first on PATH, not the shim (for example "
                f"`export PATH=\"$(mise where {name.removesuffix('3')})/bin:$PATH\"` with mise), "
                "or install a system package.",
                path=located, resolved=str(resolved), source=source)
            continue
        found[name] = resolved
        add(name, "ok", str(resolved), path=located, resolved=str(resolved), source=source)

    python = found.get("python3")
    python_version = None
    test_packages: list[Path] = []
    if python is None:
        add("pytest", "skip", "needs python3")
    else:
        try:
            probed = probe(python, PYTEST_PACKAGES + OPTIONAL_PYTEST_PACKAGES)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            probed = None
            add("pytest", "fail", f"couldn't run {python} to look for pytest ({error})",
                f"Check that `{python} --version` works.")
        if probed is not None:
            python_version = probed.get("version") if isinstance(probed.get("version"), str) else None
            packages = probed.get("packages") or {}
            missing = []
            for name in PYTEST_PACKAGES + OPTIONAL_PYTEST_PACKAGES:
                entry = packages.get(name)
                if not isinstance(entry, Mapping) or not isinstance(entry.get("origin"), str):
                    if name in PYTEST_PACKAGES:
                        missing.append(name)
                    continue
                location = Path(entry["origin"]).resolve()
                test_packages.append(location.parent if entry.get("package") else location)
            pytest_script = python.parent / "pytest"
            if pytest_script.exists():
                pytest_script = pytest_script.resolve()
            else:
                on_path = which("pytest")
                pytest_script = Path(on_path).resolve() if on_path else None
            if missing:
                add("pytest", "fail",
                    f"pytest package {missing[0]} was not found for {python}"
                    + (f" (also missing: {', '.join(missing[1:])})" if missing[1:] else ""),
                    f"Install pytest into that python3 with `{python} -m pip install pytest`, "
                    "or with your distribution's package (Debian/Ubuntu: `sudo apt install python3-pytest`).",
                    python=str(python), missing=missing)
            elif pytest_script is None:
                add("pytest", "fail", f"pytest executable was not found next to {python} or on PATH",
                    f"Install pytest into that python3 with `{python} -m pip install pytest`.",
                    python=str(python))
            elif python.parent.parent != pytest_script.parent.parent:
                add("pytest", "fail",
                    f"python3 and pytest must come from the same install root: "
                    f"python3 resolved to {python} and pytest resolved to {pytest_script}",
                    "Install pytest into that python3 with `python3 -m pip install pytest`, "
                    "or put the bin directory of a Python that has pytest first on PATH. "
                    "A virtual environment does not work because its python3 resolves to the base install.",
                    python=str(python), pytest=str(pytest_script))
            else:
                add("pytest", "ok", f"pytest packages found by {python}",
                    python=str(python), pytest=str(pytest_script), python_version=python_version)

    pi_release = None
    pi_override = environ.get("PI_EVAL_PI_RELEASE")
    pi_configured = tools.get("pi_release")
    if pi_override:
        pi_release = Path(pi_override).resolve()
        source = "PI_EVAL_PI_RELEASE"
    elif pi_configured is not None:
        source = "config"
        if not isinstance(pi_configured, str) or not os.path.isabs(pi_configured):
            add("pi", "fail", f"tools.pi_release in {config} must be an absolute path, not {pi_configured!r}",
                _configured_fix("pi_release", config), source=source)
        else:
            pi_release = Path(pi_configured).resolve()
    else:
        install_root = (home or Path.home()) / ".pi" / "agent" / "install"
        version_file = install_root / "current-version"
        source = str(version_file)
        try:
            version = version_file.read_text().strip()
        except FileNotFoundError:
            add("pi", "fail", f"Pi release was not found at {version_file}", PI_INSTALL_FIX)
        except OSError as error:
            add("pi", "fail", f"can't read {version_file} ({error.strerror or error})", PI_INSTALL_FIX)
        else:
            pi_release = (install_root / "releases" / version).resolve()
    if pi_release is not None:
        if not pi_release.is_dir():
            add("pi", "fail", f"required sandbox pi_release path does not exist: {pi_release}",
                PI_INSTALL_FIX, error=FileNotFoundError, path=str(pi_release), source=source)
            pi_release = None
        elif not (pi_release / "node_modules" / ".bin" / "pi").exists():
            add("pi", "fail", f"the Pi release {pi_release} has no node_modules/.bin/pi", PI_INSTALL_FIX,
                path=str(pi_release), source=source)
            pi_release = None
        else:
            version = pi_version(pi_release)
            label = f"{version} {pi_release}" if version else str(pi_release)
            if version and version != PI_VERSION:
                add("pi", "warn", f"{label}; current project checks use Pi {PI_VERSION}", PI_VERSION_FIX,
                    path=str(pi_release), source=source, version=version)
            else:
                add("pi", "ok", label, path=str(pi_release), source=source, version=version)

    home_dir = (home or Path.home()).resolve()
    exposed = [name for name in ("node", "go", "python3")
               if name in found and (found[name].parent.parent == home_dir
                                     or home_dir.is_relative_to(found[name].parent.parent))]
    if exposed:
        add("home", "fail",
            f"tool install root would expose the host home directory ({', '.join(exposed)})",
            "Install those tools outside your home directory, or use system packages.")

    profile_dir = (repo_root / "profiles" / "pi-local").resolve()
    bench_dir = (repo_root / "bench").resolve()
    for name, path in (("profile_dir", profile_dir), ("bench_dir", bench_dir)):
        if not path.exists():
            add("repo", "fail", f"required sandbox {name} path does not exist: {path}",
                "Run Localgauge from a complete clone of the repository.", error=FileNotFoundError)

    paths = None
    if not any(check.status == "fail" for check in checks) and python is not None and pi_release is not None:
        paths = SandboxPaths(
            bwrap=found["bwrap"],
            profile_dir=profile_dir,
            bench_dir=bench_dir,
            pi_release=pi_release,
            node_root=found["node"].parent.parent,
            go_root=found["go"].parent.parent,
            python_root=python.parent.parent,
            python_test_packages=tuple(test_packages),
            backend=backend,
        )
    return ToolReport(tuple(checks), paths, python_version)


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
    backend: str = BUBBLEWRAP

    @classmethod
    def from_repo(cls, repo_root: Path, *, show_warnings: bool = False) -> SandboxPaths:
        """Resolve the checked-in profile and host toolchain paths without exposing home.

        Raises the first failed check from ``check_tools``. Only the start of a run sets
        ``show_warnings``: the hosted profile's tool sandbox returns its stderr to the model.
        """
        report = check_tools(repo_root)
        report.raise_first_failure()
        if show_warnings:
            for check in report.checks:
                if check.status == "warn":
                    print(f"warning: {check.id}: {check.message}", file=sys.stderr)
        assert report.paths is not None
        return report.paths


@dataclass(frozen=True)
class Mount:
    """One host path a task can see; read-only unless ``writable``."""

    source: Path
    target: str
    writable: bool = False
    masked: tuple[str, ...] = ()  # Folders at or below target that must look empty.
    make_target: bool = False  # Create target's folders inside /sandbox first.


@dataclass(frozen=True)
class ModelBridge:
    """The only way out of an isolated network: the capture proxy's socket, served on a local port."""

    socket: Path
    port: int


@dataclass(frozen=True)
class SandboxPlan:
    """What one sandboxed command may see and do, without saying how an OS enforces it.

    ``Mount.source`` and ``ModelBridge.socket`` are host paths; every other path is
    the name used inside the sandbox. Those names appear only in mounts,
    ``temp_dir``, ``workdir``, ``command[0]`` and environment values. Other command
    arguments are opaque: they can hold a prompt or shell text. A command that
    passes sandbox paths there, as ``check_real_task_names`` does, needs a
    renderer that keeps those names, such as Bubblewrap. The renderer supplies
    ``/dev`` and ``/proc``, so an environment value can name ``/dev/null``.

    Some rules have no field because no plan turns them off. A renderer must
    clear the inherited environment, start the command in its own session, and
    kill everything it started, detached processes included, when the command
    or the harness ends.
    """

    # In order: a later mount covers what an earlier one shows at its target, and
    # its own access applies there, even below a writable folder.
    mounts: tuple[Mount, ...]
    environment: Mapping[str, str]
    command: tuple[str, ...]  # Without the bridge, which the renderer puts in front.
    network_isolated: bool
    hide_host: bool  # Neutral user and host name, no nested user namespaces, empty /proc.
    bridge: ModelBridge | None = None
    workdir: str = WORKSPACE
    temp_dir: str = TEMP_DIR  # Private to the attempt and empty at the start.


def toolchain_mount(source: Path | str, target: str) -> Mount:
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
    return Mount(root, target, masked=tuple(masked))


def _system_toolchain_mounts() -> list[Mount]:
    """Mount the host runtime roots, skipping ``lib64`` where the host has none."""
    return [toolchain_mount(HOST_ROOT / name, f"/{name}") for name in ("usr", "bin", "lib", "lib64")
            if name != "lib64" or (HOST_ROOT / name).exists()]


def plan_solver(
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
    inference_port: int | None = None,
    local_profile: bool = False,
    include_pytest: bool = True,
) -> SandboxPlan:
    """Expose only the task, state and read-only tooling."""
    task_dir = task_dir.resolve()
    state_dir = state_dir.resolve()
    if task_dir == state_dir or not task_dir.is_dir() or not state_dir.is_dir():
        raise ValueError("task_dir and state_dir must be distinct existing directories")
    if not inner_command or any(not isinstance(argument, str) for argument in inner_command):
        raise ValueError("inner_command must be a non-empty string command")
    bridge = None
    if inference_socket is not None:
        if inference_port is None:
            raise ValueError("inference_socket needs an inference_port for the bridge")
        if not isinstance(paths, SandboxPaths):
            raise ValueError("inference requires the full solver toolchain")
        local_profile = True
        inference_socket = inference_socket.resolve()
        if not inference_socket.exists() or not inference_socket.parent.is_dir():
            raise ValueError("inference_socket must be an existing socket")
        bridge = ModelBridge(inference_socket, inference_port)

    environment = {
        "HOME": STATE_HOME,
        "PATH": "/opt/go/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TMPDIR": TEMP_DIR,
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
    mounts = [
        Mount(EMPTY_FILE, "/etc/hostname"),
        Mount(EMPTY_FILE, "/etc/machine-id"),
        Mount(BENCH_DIR / "sandbox.passwd", "/etc/passwd"),
        Mount(BENCH_DIR / "sandbox.group", "/etc/group"),
        *_system_toolchain_mounts(),
        toolchain_mount(paths.go_root, "/opt/go"),
    ]
    if isinstance(paths, SandboxPaths):
        for source, target in ((paths.pi_release, "/opt/pi"), (paths.node_root, "/opt/node"),
                               (paths.python_root, "/opt/python")):
            mounts.append(toolchain_mount(source, target))
        if include_pytest:
            for package in paths.python_test_packages:
                mounts.append(Mount(package, f"/opt/python-deps/{package.name}"))
        # Hosted Pi and its Responses preload run outside the tool sandbox.
        # Only in-sandbox consumers get individual files from bench/.
        bench_files = []
        if local_profile:
            mounts.append(Mount(paths.profile_dir, "/opt/model/profiles/pi-local"))
            bench_files.extend(("__init__.py", "http.py", "profile.py"))  # Imported by install.py.
        if bridge is not None:
            bench_files.append("inference_bridge.py")
        if "--require=/opt/model/bench/pi_fetch_capture.cjs" in environment.get("NODE_OPTIONS", "").split():
            bench_files.append("pi_fetch_capture.cjs")
        for name in bench_files:
            mounts.append(Mount(paths.bench_dir / name, f"/opt/model/bench/{name}"))
    mounts.append(Mount(task_dir, WORKSPACE, writable=not task_read_only))
    mounts.append(Mount(state_dir, STATE_HOME, writable=True))
    for source, destination in read_only_binds:
        source = Path(source).resolve()
        if not source.exists():
            raise FileNotFoundError(f"read-only bind source does not exist: {source}")
        destination_path = Path(destination)
        if not destination_path.is_absolute():
            raise ValueError("read-only bind destination must be absolute")
        mounts.append(Mount(source, str(destination_path), make_target=destination_path.is_relative_to(STATE_HOME)))
    return SandboxPlan(
        mounts=tuple(mounts),
        environment=environment,
        command=tuple(inner_command),
        network_isolated=network_isolated,
        hide_host=True,
        bridge=bridge,
    )


def plan_offline_verifier(
    paths: OfflineSandboxPaths,
    *,
    task_dir: Path,
    state_dir: Path,
    module_cache: Path,
    inner_command: list[str],
    network_isolated: bool = True,
) -> SandboxPlan:
    """Expose what offline corpus verification needs, without Pi or Node."""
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

    return SandboxPlan(
        mounts=(
            Mount(Path("/etc"), "/etc"),
            # Real-task verifier commands, like their solver feedback, use stdlib Python.
            *_system_toolchain_mounts(),
            toolchain_mount(paths.go_root, "/opt/go"),
            Mount(task_dir, WORKSPACE),
            Mount(state_dir, STATE_HOME, writable=True),
            Mount(module_cache, GO_MOD_CACHE),
        ),
        environment={
            "HOME": STATE_HOME,
            "PATH": "/opt/go/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TMPDIR": TEMP_DIR,
            "XDG_CACHE_HOME": "/sandbox/.cache",
            "GOTOOLCHAIN": "local",
            "GOFLAGS": "-mod=mod",
            "GOPROXY": "off",
            "GOCACHE": "/sandbox/.cache/go-build",
            "GOMODCACHE": GO_MOD_CACHE,
        },
        command=tuple(inner_command),
        network_isolated=network_isolated,
        hide_host=False,
    )


def _bwrap_mount(mount: Mount) -> list[str]:
    command: list[str] = []
    if mount.make_target:
        folder = Path(STATE_HOME)
        for part in Path(mount.target).relative_to(STATE_HOME).parts:
            folder /= part
            command.extend(("--dir", str(folder)))
    command.extend(("--bind" if mount.writable else "--ro-bind", str(mount.source), mount.target))
    for path in mount.masked:
        command.extend(("--tmpfs", path, "--remount-ro", path))
    return command


def render_bwrap(bwrap: Path, plan: SandboxPlan) -> list[str]:
    """Write a plan as one Bubblewrap command."""
    command = [str(bwrap), "--unshare-user"]
    if plan.hide_host:
        # A nested user namespace could otherwise mount another procfs.
        command.extend(("--uid", SANDBOX_ID, "--gid", SANDBOX_ID, "--disable-userns"))
    command.extend(("--unshare-pid", "--unshare-ipc", "--unshare-uts"))
    if plan.hide_host:
        command.extend(("--hostname", "sandbox"))
    if plan.network_isolated:
        command.append("--unshare-net")
    command.extend(("--new-session", "--die-with-parent", "--clearenv"))
    for folder in ("/home", STATE_HOME, "/opt", *(("/run",) if plan.hide_host else ())):
        command.extend(("--dir", folder))
    for mount in plan.mounts:
        command.extend(_bwrap_mount(mount))
    command.extend(("--tmpfs", plan.temp_dir))
    # Even a fresh procfs shows host source paths in each PID's mountinfo.
    command.extend(("--dir" if plan.hide_host else "--proc", "/proc", "--dev", "/dev", "--chdir", plan.workdir))
    inner_command = plan.command
    if plan.bridge is not None:
        command.extend(("--ro-bind", str(plan.bridge.socket.parent), "/run/model-inference"))
        inner_command = (
            "/usr/bin/python3", "/opt/model/bench/inference_bridge.py",
            "--socket", f"/run/model-inference/{plan.bridge.socket.name}",
            "--port", str(plan.bridge.port),
            "--", *inner_command,
        )
    for name, value in plan.environment.items():
        command.extend(("--setenv", name, value))
    command.extend(("--", *inner_command))
    return command


def _render(paths: SandboxPaths | OfflineSandboxPaths, plan: SandboxPlan) -> list[str]:
    if paths.backend == SEATBELT:
        from evals.seatbelt import supervisor_command  # It imports this module.

        return supervisor_command(plan)
    return render_bwrap(paths.bwrap, plan)


def build_bwrap_command(paths: SandboxPaths | OfflineSandboxPaths, **options: Any) -> list[str]:
    """Return the sandbox command for ``plan_solver``, which documents the options."""
    return _render(paths, plan_solver(paths, **options))


def build_offline_bwrap_command(paths: OfflineSandboxPaths, **options: Any) -> list[str]:
    """Return the sandbox command for ``plan_offline_verifier``, which documents the options."""
    return _render(paths, plan_offline_verifier(paths, **options))


def with_sandbox_note(prompt: str, paths: SandboxPaths) -> str:
    """Tell the model what differs in the macOS sandbox. Bubblewrap prompts stay as they are."""
    if paths.backend != SEATBELT:
        return prompt
    return f"{prompt.rstrip()}\n\nIn this environment /tmp is not writable. Put temporary files in $TMPDIR.\n"
