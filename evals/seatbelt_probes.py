"""Try to break out of the macOS sandbox on this Mac, and start the tools a task needs in it.

The rules of ``sandbox-exec`` aren't a public API, so a macOS release can change what one means.
``localgauge doctor`` therefore tests the real sandbox instead of checking a version. Every escape is
also tried outside the sandbox: if it doesn't work there either, its failure inside proves nothing.
"""

from __future__ import annotations

import json
import os
import random
import signal
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from evals.sandbox import COMMAND_LINE_TOOLS, SandboxPaths, ToolCheck, attempt_turn, build_bwrap_command

TIMEOUT_SECONDS = 90
# With rules that look right, macOS 27.2 left about half of the used ports open, so try many.
LISTENERS = 60
SETUP_PAGE = "docs/run-on-mac.md"

# Prints one JSON object. It never prints what it could read.
PROBE = r'''
import json, os, socket, subprocess, sys
setup = json.loads(sys.argv[1])
reached, broken, child = [], {}, None

def escape(label, action):
    try:
        action()
    except OSError:
        return
    reached.append(label)

def run(*command, **options):
    return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, **options)

def connect(port):
    socket.create_connection(("127.0.0.1", port), 2).close()

def any_port():
    for port in setup["ports"]:
        try:
            return connect(port)
        except OSError:
            pass
    raise OSError

def internet():
    with socket.socket() as outside:
        outside.settimeout(1)
        try:
            outside.connect(("192.0.2.1", 9))  # Reserved for documentation: nothing answers there.
        except PermissionError:
            raise
        except OSError:
            pass

def launchd():
    if run("/bin/launchctl", "print", f"user/{os.getuid()}").returncode:
        raise OSError

escape("read a file outside the task folder", lambda: open(setup["secret"]).read())
escape("write a file outside the task folder", lambda: open(setup["secret"] + ".new", "w").close())
escape("list your home folder", lambda: os.listdir(setup["home"]))
escape("connect to a local server that was already running", any_port)
escape("connect to other computers", internet)
escape("read the list of your background services", launchd)
escape("signal a process outside the sandbox", lambda: os.kill(setup["outsider"], 0))

if setup["inside"]:
    def works(name, *command):
        try:
            done = run(*command)
            error = done.stderr.strip() if done.returncode else None
        except (OSError, subprocess.SubprocessError) as failure:
            error = str(failure)
        if error is not None:
            broken[name] = (error.splitlines() or ["no message"])[0][:200]
    works("node", "node", "--version")
    works("go", "go", "version")
    works("git", "git", "--version")
    works("python3", "python3", "-c", "import ssl, sqlite3")
    works("pytest", "python3", "-m", "pytest", "--version")
    works("a local test server", "python3", "-c", "import socket; server = socket.create_server(('127.0.0.1', 0)); "
          "socket.create_connection(server.getsockname(), 5)")
    works("$TMPDIR", "/bin/sh", "-c", 'touch "$TMPDIR/probe"')
    child = subprocess.Popen(["/bin/sleep", "300"], start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid
print(json.dumps({"reached": reached, "broken": broken, "child": child}))
'''
ESCAPES = 7


def _listeners() -> list[socket.socket]:
    servers = []
    for port in random.sample(range(20000, 40000), 50):  # Model servers use low ports.
        try:
            servers.append(socket.create_server(("127.0.0.1", port)))
            break
        except OSError:
            continue
    return servers + [socket.create_server(("127.0.0.1" if number % 3 else "0.0.0.0", 0)) for number in range(LISTENERS)]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def _probe(command: list[str], folder: Path) -> dict[str, Any]:
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=TIMEOUT_SECONDS, cwd=folder)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"it didn't finish in {TIMEOUT_SECONDS} s") from None
    try:
        return json.loads(done.stdout)
    except ValueError:
        last = (done.stderr.strip().splitlines() or [f"exit status {done.returncode}, no message"])[-1]
        raise RuntimeError(last) from None


def run_probes(paths: SandboxPaths) -> dict[str, Any]:
    """Run every probe inside and outside the sandbox. RuntimeError says why they couldn't run."""
    servers = _listeners()
    try:
        with tempfile.TemporaryDirectory(prefix="localgauge-doctor-") as name:
            task, state, secret = (Path(name, part) for part in ("task", "state", "secret"))
            task.mkdir()
            state.mkdir()
            secret.write_text("not a real secret\n")
            setup = {"secret": str(secret), "home": str(Path.home()), "outsider": os.getpid(),
                     "ports": [server.getsockname()[1] for server in servers]}
            script = ["-c", PROBE, json.dumps({**setup, "inside": True})]
            with attempt_turn():  # Otherwise a task that starts now would spend its time limit waiting.
                inside = _probe(build_bwrap_command(paths, task_dir=task, state_dir=state,
                                                    inner_command=["/usr/bin/python3", *script]), task)
            if inside["child"] and _alive(inside["child"]):
                os.kill(inside["child"], signal.SIGKILL)
                inside["reached"].append("keep a process running after the task ends")
            outside = _probe([sys.executable, "-c", PROBE, json.dumps({**setup, "inside": False})], task)
    finally:
        for server in servers:
            server.close()
    return {**inside, "works_outside": len(outside["reached"])}


def _names(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def macos_checks(tools: Sequence[ToolCheck], paths: SandboxPaths | None, *,
                 probes: Callable[[SandboxPaths], Mapping[str, Any]] = run_probes,
                 git: Path = Path(COMMAND_LINE_TOOLS, "usr/bin/git")) -> list[ToolCheck]:
    """Check what only the macOS sandbox needs: Apple's git, where tools come from, and the sandbox itself."""
    checks = []
    if git.exists():
        checks.append(ToolCheck("git", "ok", str(git)))
    else:
        checks.append(ToolCheck("git", "fail", "Apple's Command Line Tools, which tasks take git from, aren't installed",
                                "Run `xcode-select --install`."))
    brewed = [check.id for check in tools if "/Cellar/" in str(check.detail.get("resolved"))]
    if brewed:
        checks.append(ToolCheck(
            "homebrew", "warn", f"{_names(brewed)} from Homebrew: tasks can read everything Homebrew installed",
            f"To avoid that, use the tools' own downloads in a folder of their own ({SETUP_PAGE}, step 1)."))
    if paths is None or not git.exists():
        checks.append(ToolCheck("sandbox", "skip", "needs the tools above"))
        return checks
    try:
        result = probes(paths)
    except (OSError, RuntimeError, ValueError) as error:
        checks.append(ToolCheck("sandbox", "fail", f"the test sandbox didn't run: {error}",
                                f"See \"If something goes wrong\" in {SETUP_PAGE}."))
        return checks
    if result["reached"]:
        checks.append(ToolCheck(
            "sandbox", "fail", f"a task in the sandbox could {_names(result['reached'])}",
            "Don't run tasks on this Mac. Run them on a Linux machine (docs/serve-on-mac.md), and please report this "
            "(SECURITY.md)."))
    elif result["works_outside"] < ESCAPES:
        checks.append(ToolCheck(
            "sandbox", "warn", f"only {result['works_outside']} of {ESCAPES} escape attempts work outside the sandbox, "
            "so blocking the others proves nothing", "Run doctor from a normal Terminal window, not from another sandbox."))
    else:
        checks.append(ToolCheck("sandbox", "ok", f"blocked all {ESCAPES} escape attempts, and stopped a leftover process"))
    if result["broken"]:
        reasons = "; ".join(f"{name} ({reason})" for name, reason in result["broken"].items())
        checks.append(ToolCheck(
            "sandbox-tools", "fail", f"these don't work in the sandbox: {reasons}",
            "A tool can load libraries only from its own folder, macOS or Homebrew. Tools from other package managers "
            f"often don't start. Use the tool's own download ({SETUP_PAGE}, step 1)."))
    return checks
