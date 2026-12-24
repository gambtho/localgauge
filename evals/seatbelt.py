"""Run a sandbox plan on macOS with Seatbelt (``sandbox-exec``). Experimental and off by default.

This is weaker than the Bubblewrap sandbox. A task still sees the real user name,
host name and paths. It can tell which local ports are in use, and can reach a local
service that starts on a high port after the task does. Other programs on this Mac can
connect to a server the task starts. The profile is the only wall: code that breaks
out of it runs as you. Use it for the public tasks in this
repository, not for hostile code or private repositories, one attempt at a time.

``sandbox-exec`` is deprecated and its profile language is not a public API, so a
macOS release can change what a rule means. The comments below say which rules
exist because the obvious one failed on macOS 27.2.
"""

from __future__ import annotations

import contextlib
import ctypes
import dataclasses
import fcntl
import json
import os
import random
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path

if __name__ == "__main__":  # Started with -I, which leaves the repository off the path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evals.sandbox import (
    COMMAND_LINE_TOOLS, SANDBOX_EXEC, Mount, ModelBridge, SandboxPlan, toolchain_mount,
)

# Where servers that ask for any free port land. Every lower port stays closed.
PORTS = range(49152, 65536)
PORTS_PER_RULE = 1000  # A rule with 8,000 ports doesn't compile.
START_FAILED = 125
LOCK_NOTICE_SECONDS = 10

HOST_TOOLS = "/opt/host-tools"
HOST_PYTHON = "/opt/host-python"
# Mounts under these are single files or packages whose real folder must stay hidden.
COPIED_PARENTS = ("/opt/model", "/opt/python-deps")
# The plan names Linux system folders; SYSTEM_FOLDERS and SYSTEM_FILES are the macOS ones.
LINUX_SYSTEM = ("/usr", "/bin", "/lib", "/lib64", "/etc",
                "/etc/hostname", "/etc/machine-id", "/etc/passwd", "/etc/group")
SYSTEM_FOLDERS = (
    "/usr/bin", "/usr/lib", "/usr/libexec", "/usr/sbin", "/usr/share", "/bin", "/sbin",
    "/System/Library", "/System/Cryptexes", "/System/Volumes/Preboot/Cryptexes", COMMAND_LINE_TOOLS,
    "/private/var/db/timezone", "/private/var/db/dyld", "/private/var/select", "/private/etc/ssl",
)
SYSTEM_FILES = (
    "/", "/etc", "/var", "/tmp",  # The last three are links; their targets are not readable.
    "/private/etc/hosts", "/private/etc/localtime", "/private/etc/passwd", "/private/etc/group",
    "/private/etc/protocols", "/private/etc/services", "/private/var/db/xcode_select_link",
    "/dev/null", "/dev/zero", "/dev/random", "/dev/urandom",
    # Apple's git stops if it isn't allowed to look for this file.
    "/Applications/Xcode.app/Contents/Developer/usr/share/git-core/gitconfig",
)
# User lookup, which also resolves "localhost". Every other system service is refused.
SERVICES = ("com.apple.system.opendirectoryd.libinfo",)
SYSCTLS = """
hw.activecpu hw.byteorder hw.cacheconfig hw.cachelinesize hw.cachelinesize_compat hw.cpufamily hw.cpusubfamily
hw.cpusubtype hw.cputype hw.l1dcachesize_compat hw.l1icachesize_compat hw.l2cachesize_compat hw.l3cachesize_compat
hw.logicalcpu hw.logicalcpu_max hw.machine hw.memsize hw.ncpu hw.nperflevels hw.packages hw.pagesize
hw.pagesize_compat hw.physicalcpu hw.physicalcpu_max hw.vectorunit kern.argmax kern.bootargs kern.hostname
kern.iossupportversion kern.ipc.somaxconn kern.maxfilesperproc kern.maxproc kern.ngroups kern.osproductversion
kern.osrelease kern.ostype kern.osvariant_status kern.osversion kern.secure_kernel kern.somaxconn
kern.sysv.semmns kern.usrstack64 kern.version machdep.cpu.brand_string sysctl.proc_cputype vm.loadavg
""".split()
SYSCTL_PREFIXES = ("hw.optional.", "hw.perflevel", "net.routetable.")


# ---- the plan, moved onto host paths ----------------------------------------------------

def plan_to_json(plan: SandboxPlan) -> str:
    return json.dumps(dataclasses.asdict(plan), default=str)


def plan_from_json(text: str) -> SandboxPlan:
    fields = json.loads(text)
    fields["mounts"] = tuple(
        Mount(**{**mount, "source": Path(mount["source"]), "masked": tuple(mount["masked"])})
        for mount in fields["mounts"])
    if fields["bridge"] is not None:
        fields["bridge"] = ModelBridge(Path(fields["bridge"]["socket"]), fields["bridge"]["port"])
    fields["command"] = tuple(fields["command"])
    return SandboxPlan(**fields)


def supervisor_command(plan: SandboxPlan) -> list[str]:
    """Return the command that runs ``plan``. Ports and profile are worked out when it starts."""
    if not plan.network_isolated:
        raise ValueError("the macOS sandbox can't share the host network")
    return [sys.executable, "-IB", str(Path(__file__).resolve()), plan_to_json(plan)]


def _below(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _is_copied(mount: Mount) -> bool:
    return any(mount.target.startswith(parent + "/") for parent in COPIED_PARENTS)


def host_path(mounts: Sequence[Mount], path: str) -> str | None:
    """Return the host path behind a sandbox path, or None if no mount shows it."""
    mount = next((mount for mount in reversed(mounts) if _below(path, mount.target)), None)
    if mount is None:
        return None
    rest = path[len(mount.target):].strip("/")
    return str(mount.source / rest) if rest else str(mount.source)


def _homebrew_mounts(paths: Iterable[Path]) -> list[Mount]:
    """Homebrew tools load libraries from other formulas, so show them all, as Linux shows /usr."""
    prefixes = sorted({str(path).split("/Cellar/")[0] for path in paths if "/Cellar/" in str(path)})
    return [Mount(Path(prefix) / name, f"{prefix}/{name}") for prefix in prefixes for name in ("Cellar", "opt")]


def localize(plan: SandboxPlan, root: Path, *, python: Path, python_root: Path,
             tools: dict[str, Path]) -> SandboxPlan:
    """Return ``plan`` with every sandbox path replaced by a host path.

    ``root`` is the attempt's own folder. ``prepare_root`` fills the parts named here.
    """
    home = Path.home().resolve()
    if home.is_relative_to(python_root.resolve()):
        raise ValueError("the Python install root would expose the home directory")
    kept = [mount for mount in plan.mounts
            if mount.target not in LINUX_SYSTEM and not _is_copied(mount)]
    host_tools = [toolchain_mount(python_root, HOST_PYTHON), Mount(root / "tools", HOST_TOOLS),
                  # The links' targets, which can be anywhere.
                  *(Mount(path, f"{HOST_TOOLS}-files/{name}") for name, path in tools.items())]
    mounts = [
        *_homebrew_mounts([python_root, *tools.values(), *(mount.source for mount in kept)]),
        *host_tools,
        *(Mount(root / parent.strip("/"), parent) for parent in COPIED_PARENTS),
        *kept,
        Mount(root / "tmp", plan.temp_dir, writable=True),
    ]
    # Seatbelt compares resolved paths, and /tmp and /var are links on macOS.
    mounts = [dataclasses.replace(mount, source=Path(os.path.realpath(mount.source))) for mount in mounts]
    for mount in mounts:
        for other in mounts:
            if not mount.writable and other.writable and mount.source != other.source \
                    and mount.source.is_relative_to(other.source):
                # A rule names a path, so renaming the folder above would lift it.
                raise ValueError(f"read-only {mount.target} can't sit inside a writable folder on the host")

    def translate(path: str) -> str:
        if path == "/usr/bin/python3":  # A stub that asks for Apple's developer tools.
            return str(python)
        return host_path(mounts, path) or path

    environment = {}
    for name, value in plan.environment.items():
        if value.startswith("/"):
            value = ":".join(translate(part) for part in value.split(":"))
        elif name == "NODE_OPTIONS":
            value = " ".join("--require=" + translate(part.removeprefix("--require="))
                             if part.startswith("--require=/") else part for part in value.split(" "))
        environment[name] = value
    path = environment.get("PATH", "/usr/bin:/bin").split(":")
    at = path.index("/usr/bin") if "/usr/bin" in path else len(path)
    environment["PATH"] = ":".join([*path[:at], translate(HOST_TOOLS), *path[at:]])
    workdir = translate(plan.workdir)
    environment.update({
        "PWD": workdir,
        # Apple's git also reads a config inside Xcode.app, and stops because it may not open that file.
        "GIT_CONFIG_NOSYSTEM": "1",
        # Cleanup kills detached processes, so git must not tidy up in the background.
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "gc.auto", "GIT_CONFIG_VALUE_0": "0",
        "GIT_CONFIG_KEY_1": "maintenance.auto", "GIT_CONFIG_VALUE_1": "false",
    })
    if Path(COMMAND_LINE_TOOLS).is_dir():
        environment["DEVELOPER_DIR"] = COMMAND_LINE_TOOLS
    return dataclasses.replace(
        plan,
        mounts=tuple(dataclasses.replace(mount, masked=tuple(
            os.path.realpath(host_path([mount], path) or path) for path in mount.masked)) for mount in mounts),
        environment=environment,
        command=(translate(plan.command[0]), *plan.command[1:]),
        workdir=workdir,
        temp_dir=translate(plan.temp_dir),
        bridge=plan.bridge and dataclasses.replace(plan.bridge, socket=Path(os.path.realpath(plan.bridge.socket))),
    )


def prepare_root(plan: SandboxPlan, root: Path, tools: dict[str, Path]) -> None:
    """Fill the attempt's folder: temp folder, tool links and the copied files."""
    for name in ("tmp", "tools", *(parent.strip("/") for parent in COPIED_PARENTS)):
        (root / name).mkdir(parents=True)
    for name, target in tools.items():
        (root / "tools" / name).symlink_to(target)
    for mount in plan.mounts:
        if _is_copied(mount):
            place = root / mount.target.strip("/")
            place.parent.mkdir(parents=True, exist_ok=True)
            if mount.source.is_dir():
                shutil.copytree(mount.source, place)
            else:
                shutil.copy2(mount.source, place)


def find_tools(python: Path) -> dict[str, Path]:
    """Find what Linux tasks get from /usr/bin and macOS lacks, or has only as an old version or a stub."""
    tools = {"python3": python}
    git = Path(COMMAND_LINE_TOOLS, "usr/bin/git")
    if git.exists():
        tools["git"] = git
    for name in ("bash", "rg"):
        found = shutil.which(name)
        if found and not found.startswith(("/bin/", "/usr/bin/")):
            tools[name] = Path(found).resolve()
    return tools


# ---- the profile ------------------------------------------------------------------------

def _quote(path: Path | str) -> str:
    text = str(path)
    if any(ord(character) < 32 for character in text):
        raise ValueError(f"can't put {text!r} in a sandbox profile")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _rule(head: str, kind: str, values: Iterable[Path | str]) -> str:
    return f"({head} " + " ".join(f"({kind} {_quote(value)})" for value in values) + ")"


def _ancestors(paths: Iterable[Path | str]) -> list[str]:
    return sorted({str(parent) for path in paths for parent in Path(path).parents})


def _mount_rules(mounts: Sequence[Mount]) -> Iterator[str]:
    """Give each mount's rules in plan order. The last rule that matches wins, as the last mount does."""
    for index, mount in enumerate(mounts):
        source = [mount.source]
        covered = host_path(mounts[:index], mount.target)
        if covered is not None and covered != str(mount.source):
            yield _rule("deny file-read* file-write* process-exec*", "subpath", [covered])
        yield _rule("allow file-read* process-exec* file-map-executable", "subpath", source)
        yield _rule(f"{'allow' if mount.writable else 'deny'} file-write*", "subpath", source)
        if mount.writable:
            yield _rule("allow network-bind network-inbound network-outbound", "subpath", source)
            # On Linux this is a mount point. Here a task could swap the folder for a
            # link, and the harness would then follow it outside the sandbox.
            yield _rule("deny file-write-unlink", "literal", source)
        if mount.masked:
            yield _rule("deny file-read* file-write* process-exec* file-map-executable", "subpath", mount.masked)
        yield _rule("allow file-read-metadata", "literal", _ancestors(source))


def render_profile(plan: SandboxPlan, *, free_ports: Sequence[int], marker: str) -> str:
    """Write a localized plan as a Seatbelt profile. ``marker`` is a service name only this attempt may use."""
    system = (*SYSTEM_FOLDERS, *SYSTEM_FILES)
    lines = [
        "(version 1)",
        "(deny default)",
        "(allow process-fork)",
        "(allow signal (target same-sandbox))",
        # (deny default) doesn't cover this: other processes' arguments and launchd's state stay readable.
        "(deny process-info*)",
        "(allow process-info* (target same-sandbox))",
        _rule("allow file-read* process-exec* file-map-executable", "subpath", SYSTEM_FOLDERS),
        _rule("allow file-read*", "literal", SYSTEM_FILES),
        _rule("allow file-read-metadata", "literal", _ancestors(system)),
        *_mount_rules(plan.mounts),
        "(deny file-write-setugid)",
        _rule("allow file-write-data file-ioctl", "literal", ("/dev/null", "/dev/zero")),
        '(allow file-read* file-write* (regex #"^/dev/fd/"))',
        "(allow pseudo-tty)",
        # The attempt runs in its own session, so /dev/tty is never the user's terminal.
        _rule("allow file-read* file-write* file-ioctl", "literal", ("/dev/ptmx", "/dev/tty")),
        '(allow file-read* file-write* file-ioctl (require-all (regex #"^/dev/ttys[0-9]+")'
        ' (extension "com.apple.sandbox.pty")))',
        _rule("allow sysctl-read", "sysctl-name", SYSCTLS),
        _rule("allow sysctl-read", "sysctl-name-prefix", SYSCTL_PREFIXES),
        _rule("allow mach-lookup", "global-name", (*SERVICES, marker)),
        "(allow ipc-posix-sem)",
        '(allow network-bind network-inbound (local ip "localhost:*"))',
    ]
    # List the free ports. Allowing "localhost:*" and then denying the used ones
    # leaves about half of the denied ports open.
    for start in range(0, len(free_ports), PORTS_PER_RULE):
        lines.append(_rule("allow network-outbound", "remote ip",
                           (f"localhost:{port}" for port in free_ports[start:start + PORTS_PER_RULE])))
    if plan.bridge is not None:
        lines.append(_rule("allow network-outbound", "literal", [plan.bridge.socket]))
        lines.append(_rule("allow file-read-metadata", "literal", [plan.bridge.socket, *plan.bridge.socket.parents]))
    return "\n".join(lines) + "\n"


# ---- ports ------------------------------------------------------------------------------

def port_in_use(port: int) -> bool:
    """Try to take the port on every local address, for TCP and UDP.

    ``netstat`` prints nothing when a Python that Apple didn't sign starts it, and
    ``lsof`` lists only this user's processes. macOS lets a socket for both families
    share a port with a listener on 0.0.0.0, so IPv4 needs its own try.
    """
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        for family, address in ((socket.AF_INET6, "::"), (socket.AF_INET, "0.0.0.0")):
            with socket.socket(family, kind) as probe:
                if family == socket.AF_INET6:
                    probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                try:
                    probe.bind((address, port))
                except OSError:
                    return True
    return False


def listen_on(port: int | None, ports: Sequence[int] = PORTS) -> socket.socket:
    """Listen on ``port``, or on another free one if something took it since it was chosen."""
    others = random.sample(ports, len(ports))
    for candidate in others if port is None else [port, *others]:
        if port_in_use(candidate):
            continue
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.bind(("127.0.0.1", candidate))
            listener.listen(128)
            return listener
        except OSError:
            listener.close()
    raise RuntimeError("no free port for the model bridge")


def free_ports(listener: socket.socket, ports: Sequence[int] = PORTS) -> list[int]:
    """Return the ports nothing holds, plus our own listener's, which also proves that the scan works."""
    own = listener.getsockname()[1]
    used = {port for port in {own, *ports} if port_in_use(port)}
    if own not in used:
        raise RuntimeError("the port scan missed a known listener")
    return [own, *(port for port in ports if port not in used)]


# ---- the supervisor ---------------------------------------------------------------------

class Seatbelt:
    """The macOS calls the supervisor needs. Tests replace this class to run on any system."""

    ports: Sequence[int] = PORTS

    def __init__(self) -> None:
        self._sandbox = ctypes.CDLL("/usr/lib/libsandbox.1.dylib")
        self._proc = ctypes.CDLL("/usr/lib/libproc.dylib")
        # Private, and variadic: only the fixed arguments may be declared on arm64.
        self._sandbox.sandbox_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        # One folder per user, whatever TMPDIR says (_CS_DARWIN_USER_TEMP_DIR).
        self.lock_folder = os.confstr(65537)

    def launcher(self, profile: Path, marker: str) -> list[str]:
        return [SANDBOX_EXEC, "-f", str(profile)]

    def _may_look_up(self, pid: int, name: str) -> bool:
        by_name, quiet = 2, 0x40000000
        return self._sandbox.sandbox_check(
            pid, b"mach-lookup", by_name | quiet, ctypes.c_char_p(name.encode())) == 0

    def members(self, marker: str) -> list[int]:
        """Return the processes whose profile allows ``marker``. Detaching or forking doesn't change that."""
        pids = (ctypes.c_int * (self._proc.proc_listallpids(None, 0) + 256))()
        count = self._proc.proc_listallpids(pids, ctypes.sizeof(pids))
        if count <= 0:
            raise RuntimeError("can't list processes")
        # An unsandboxed process may use any name, so a second made-up one must be refused.
        return [pid for pid in pids[:count] if pid > 1 and self._may_look_up(pid, marker)
                and not self._may_look_up(pid, marker + ".other")]


def kill_members(members: Callable[[], list[int]]) -> None:
    """Kill until three looks in a row find nothing: one look can miss a process that is forking.

    There is no time limit. Giving up would release the lock and let grading start
    beside a process that can still change the files.
    """
    quiet = 0
    while quiet < 3:
        found = members()
        for pid in found:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        quiet = 0 if found else quiet + 1
        time.sleep(0.005)


def _remove(root: Path) -> None:
    for folder, names, _files in os.walk(root):
        for name in names:
            path = os.path.join(folder, name)
            if not os.path.islink(path):  # Go makes its module folders read-only.
                os.chmod(path, 0o700)
    shutil.rmtree(root, ignore_errors=True)


def _closed(pipe: int, wait: float = 0) -> bool:
    return bool(select.select([pipe], [], [], wait)[0])


def _take_lock(folder: str, harness: int) -> bool:
    """Hold this user's lock until cleanup ends, so attempts can't meet on the shared localhost
    and a grading sandbox can't start beside a stopped attempt's leftovers. False if the harness is gone."""
    descriptor = os.open(folder, os.O_RDONLY)  # Left open: the lock ends with the last process that has it.
    notice = time.monotonic() + LOCK_NOTICE_SECONDS
    while os.getppid() == harness:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            time.sleep(0.05)
        if notice and time.monotonic() > notice:
            print("waiting for another macOS sandbox to finish", file=sys.stderr, flush=True)
            notice = 0
    return False


def _start(plan: SandboxPlan, system: Seatbelt, marker: str, root: Path) -> subprocess.Popen:
    """Prepare the attempt's folder and profile, and start the plan's command."""
    python = Path(sys.executable).resolve()
    tools = find_tools(python)
    local = localize(plan, root, python=python, python_root=Path(sys.base_prefix), tools=tools)
    prepare_root(plan, root, tools)
    command, environment = local.command, dict(local.environment)
    with listen_on(plan.bridge and plan.bridge.port, system.ports) as listener:
        ports = free_ports(listener, system.ports)
        if local.bridge is not None:
            port = listener.getsockname()[1]
            environment = {name: value.replace(f"127.0.0.1:{local.bridge.port}", f"127.0.0.1:{port}")
                           for name, value in environment.items()}
            # Hand over the open listener, so nothing can take the port while the profile compiles.
            listener.set_inheritable(True)
            command = (
                str(python), str(root / "opt/model/bench/inference_bridge.py"),
                "--socket", str(local.bridge.socket), "--port", str(port),
                "--listen-fd", str(listener.fileno()), "--", *command,
            )
        profile = root / "profile.sb"
        profile.write_text(render_profile(local, free_ports=ports, marker=marker))
        # close_fds=False passes on the harness's token pipe. The lock and our pipes aren't inheritable.
        return subprocess.Popen([*system.launcher(profile, marker), *command], env=environment,
                                cwd=local.workdir, close_fds=False, start_new_session=True)


def _attend(plan: SandboxPlan, system: Seatbelt, marker: str, root: Path, starter: int, result: int) -> None:
    """Run the plan, stop everything it started, then report its exit code.

    ``starter`` reads as closed when the starter is gone. This process keeps the
    harness's output pipes open until nothing is left running. A harness that kills
    the sandbox and reads its output to the end therefore waits for that too, before
    it looks at the task folder.
    """
    code, child = START_FAILED, None
    try:
        child = _start(plan, system, marker, root)
        while child.poll() is None and not _closed(starter, 0.05):
            pass
        if child.returncode is not None:
            code = child.returncode if child.returncode >= 0 else 128 - child.returncode
    except Exception as error:  # noqa: BLE001 - the harness reads stderr.
        print(f"macOS sandbox failed to start: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
    finally:
        if child is not None:
            child.kill()  # It has no marker until sandbox-exec has compiled the profile.
            child.wait()
            kill_members(lambda: system.members(marker))
        with contextlib.suppress(OSError):
            os.write(result, bytes([code]))
        null = os.open(os.devnull, os.O_RDWR)
        for descriptor in (0, 1, 2):
            os.dup2(null, descriptor)
        _remove(root)


def supervise(plan: SandboxPlan, system: Seatbelt) -> int:
    """Run ``plan`` from a second process that outlives the harness killing this one at a time limit."""
    harness = os.getppid()
    if not _take_lock(system.lock_folder, harness):
        return START_FAILED
    marker = "localgauge.attempt." + os.urandom(12).hex()
    root = Path(tempfile.mkdtemp(prefix="lg-")).resolve()
    result_read, result_write = os.pipe()
    starter_read, starter_write = os.pipe()
    alive_read, alive_write = os.pipe()
    if os.fork() == 0:
        try:
            os.close(starter_write)
            os.setsid()
            os.set_inheritable(alive_write, True)
            _attend(plan, system, marker, root, starter_read, result_write)
        finally:
            os._exit(0)
    for descriptor in (result_write, starter_read, alive_write):
        os.close(descriptor)
    while os.getppid() == harness:
        if _closed(result_read, 0.25):
            if answer := os.read(result_read, 1):
                return answer[0]
            # The other process died without cleaning up. sandbox-exec has no marker while it
            # compiles the profile, but it does hold this pipe open, so go on until that closes.
            closed = False
            while not closed:
                closed = _closed(alive_read, 0.05) and not os.read(alive_read, 4096)
                kill_members(lambda: system.members(marker))
            _remove(root)
            return START_FAILED
    return START_FAILED  # The harness is gone. Exiting closes the pipe that the other process watches.


if __name__ == "__main__":
    raise SystemExit(supervise(plan_from_json(sys.argv[1]), Seatbelt()))
