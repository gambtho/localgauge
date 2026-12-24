"""Write a sandbox plan as a macOS Seatbelt (``sandbox-exec``) profile. Experimental; nothing uses it yet.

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

import dataclasses
import os
import shutil
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path

from evals.sandbox import Mount, SandboxPlan, toolchain_mount

PORTS_PER_RULE = 1000  # A rule with 8,000 ports doesn't compile.

HOST_TOOLS = "/opt/host-tools"
HOST_PYTHON = "/opt/host-python"
# Mounts under these are single files or packages whose real folder must stay hidden.
COPIED_PARENTS = ("/opt/model", "/opt/python-deps")
# The plan names Linux system folders; SYSTEM_FOLDERS and SYSTEM_FILES are the macOS ones.
LINUX_SYSTEM = ("/usr", "/bin", "/lib", "/lib64", "/etc",
                "/etc/hostname", "/etc/machine-id", "/etc/passwd", "/etc/group")
COMMAND_LINE_TOOLS = "/Library/Developer/CommandLineTools"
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
