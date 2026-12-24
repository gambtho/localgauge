"""The macOS sandbox backend, tested on any system.

On a Mac the supervisor tests use the real sandbox. Elsewhere ``FakeSeatbelt`` stands
in for it: it marks processes through their environment, which children inherit as
they inherit a profile. Everything else is real: processes, pipes, locks, ports, files.
"""

import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from evals import seatbelt, seatbelt_probes
from evals.sandbox import (
    COMMAND_LINE_TOOLS, Mount, OfflineSandboxPaths, SandboxPaths, build_bwrap_command, build_offline_bwrap_command, check_tools,
    plan_offline_verifier, plan_solver, sandbox_backend, with_sandbox_note,
)
from tests.toolfixtures import ToolTree

REPO_ROOT = Path(__file__).resolve().parents[1]
PRELOAD = "/opt/model/bench/pi_fetch_capture.cjs"


class PlanCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        for name in ("task", "state", "cache", "attempt", "python/bin", "python/lib/python3.14/site-packages/pytest",
                     "node", "pi", "go", "sock"):
            (self.base / name).mkdir(parents=True)
        (self.base / "python/lib/python3.14/site-packages/pytest/__init__.py").write_text("")
        (self.base / "sock/proxy.sock").touch()
        self.python = self.base / "python/bin/python3.14"
        self.python.touch()

    def solver_paths(self, backend="seatbelt"):
        return SandboxPaths(
            bwrap=Path("/usr/bin/sandbox-exec"), profile_dir=REPO_ROOT / "profiles/pi-local",
            bench_dir=REPO_ROOT / "bench", pi_release=self.base / "pi", node_root=self.base / "node",
            go_root=self.base / "go", python_root=self.base / "python",
            python_test_packages=(self.base / "python/lib/python3.14/site-packages/pytest",), backend=backend)

    def solver_options(self, **options):
        return {
            "task_dir": self.base / "task", "state_dir": self.base / "state",
            "inner_command": ["/opt/model/profiles/pi-local/pi-local", "-p", "look in /workspace and /tmp"],
            "extra_env": {"NODE_OPTIONS": f"--max-old-space-size=99 --require={PRELOAD}",
                          "PI_LOCAL_BASE_URL": "http://127.0.0.1:50123/v1", "PI_BENCH_CAPTURE": "/dev/null"},
            "read_only_binds": ((self.base / "cache", "/sandbox/.cache/go-mod"),),
            "inference_socket": self.base / "sock/proxy.sock", "inference_port": 50123, **options}

    def localize(self, plan):
        return seatbelt.localize(plan, self.base / "attempt", python=self.python,
                                 python_root=self.base / "python",
                                 tools={"python3": self.python, "rg": self.base / "elsewhere/rg"})

    def local_solver(self, **options):
        return self.localize(plan_solver(self.solver_paths(), **self.solver_options(**options)))


class LocalizeTests(PlanCase):
    def test_environment_and_command_name_host_paths(self):
        local = self.local_solver()
        root = f"{self.base}/attempt"

        self.assertEqual(local.command, (
            f"{root}/opt/model/profiles/pi-local/pi-local", "-p", "look in /workspace and /tmp"))
        self.assertEqual(local.workdir, f"{self.base}/task")
        expected = {
            "HOME": f"{self.base}/state",
            "TMPDIR": f"{root}/tmp",
            "GOMODCACHE": f"{self.base}/cache",
            "GOCACHE": f"{self.base}/state/.cache/go-build",
            "PYTHONPATH": f"{root}/opt/python-deps",
            "NODE_OPTIONS": f"--max-old-space-size=99 --require={root}{PRELOAD}",
            "PATH": f"{self.base}/pi/node_modules/.bin:{self.base}/node/bin:{self.base}/go/bin:"
                    f"{self.base}/python/bin:{root}/tools:/usr/bin:/bin",
            "PI_BENCH_CAPTURE": "/dev/null",
            "PI_LOCAL_BASE_URL": "http://127.0.0.1:50123/v1",
        }
        self.assertEqual({name: local.environment[name] for name in expected}, expected)

    def test_system_python_becomes_a_real_one(self):
        self.assertEqual(self.local_solver(inner_command=["/usr/bin/python3", "x.py"]).command[0], str(self.python))

    def test_hidden_folders_are_replaced_by_copies(self):
        plan = plan_solver(self.solver_paths(), **self.solver_options())
        root = self.base / "attempt"
        seatbelt.prepare_root(plan, root, {"python3": self.python})

        sources = {mount.source for mount in self.localize(plan).mounts}
        self.assertFalse({path for path in sources if path.is_relative_to(REPO_ROOT)})
        self.assertTrue((root / "opt/python-deps/pytest/__init__.py").is_file())
        self.assertEqual((root / PRELOAD.strip("/")).read_bytes(), (REPO_ROOT / "bench/pi_fetch_capture.cjs").read_bytes())
        self.assertEqual((root / "tools/python3").resolve(), self.python)
        self.assertEqual(list((root / "tmp").iterdir()), [])

    def test_binds_beside_the_usual_ones_keep_their_place(self):
        for name in ("deps", "certs"):
            (self.base / name).mkdir()
        options = self.solver_options(include_pytest=False, read_only_binds=(
            (self.base / "deps", "/opt/python-deps"), (self.base / "certs", "/usr/share/certs")))
        options["extra_env"]["CERTS"] = "/usr/share/certs/ca.pem"
        plan = plan_solver(self.solver_paths(), **options)
        seatbelt.prepare_root(plan, self.base / "attempt", {"python3": self.python})
        environment = self.localize(plan).environment

        self.assertEqual(environment["PYTHONPATH"], f"{self.base}/deps")
        self.assertEqual(environment["CERTS"], f"{self.base}/certs/ca.pem")

    def test_a_later_mount_hides_what_is_below_it(self):
        mounts = [Mount(Path("/one"), "/a"), Mount(Path("/two"), "/a/b"), Mount(Path("/three"), "/a")]
        self.assertEqual(seatbelt.host_path(mounts[:2], "/a/b/c"), "/two/c")
        self.assertEqual(seatbelt.host_path(mounts, "/a/b/c"), "/three/b/c")
        self.assertIsNone(seatbelt.host_path(mounts, "/ab"))

    def test_refuses_a_read_only_folder_a_rename_could_unlock(self):
        inside = self.base / "state/modules"
        inside.mkdir()
        with self.assertRaisesRegex(ValueError, "writable folder"):
            self.local_solver(read_only_binds=((inside, "/sandbox/.cache/go-mod"),))

    def test_refuses_to_share_the_host_network(self):
        with self.assertRaisesRegex(ValueError, "host network"):
            build_bwrap_command(self.solver_paths(), **self.solver_options(network_isolated=False))

    def test_a_plan_survives_the_command_line(self):
        plan = plan_solver(self.solver_paths(), **self.solver_options())
        self.assertEqual(seatbelt.plan_from_json(seatbelt.plan_to_json(plan)), plan)


def last_match(profile: str, operation: str, path: str) -> str:
    """Return the decision of the last file rule that covers ``path``, as Seatbelt does."""
    decision = "deny"
    for line in profile.splitlines():
        rule = re.fullmatch(r"\((allow|deny) ([^(]*?) (\(.*\))\)", line)
        if not rule or not any(re.fullmatch(name.replace("*", ".*"), operation) for name in rule[2].split()):
            continue
        for kind, value in re.findall(r'\((subpath|literal) "([^"]*)"\)', rule[3]):
            if path == value or kind == "subpath" and path.startswith(value + "/"):
                decision = rule[1]
    return decision


class ProfileTests(PlanCase):
    def render(self, plan, ports=(50123,)):
        return seatbelt.render_profile(plan, free_ports=ports, marker="localgauge.attempt.test")

    def check(self, profile, expected):
        for (operation, path), decision in expected.items():
            with self.subTest(operation=operation, path=path):
                self.assertEqual(last_match(profile, operation, path), decision)

    def test_solver_access_follows_mount_order(self):
        base, profile = str(self.base), self.render(self.local_solver())
        self.check(profile, {
            ("file-write-data", f"{base}/task/a.go"): "allow",
            ("file-write-unlink", f"{base}/task/a.go"): "allow",
            ("file-write-unlink", f"{base}/task"): "deny",
            ("file-write-unlink", f"{base}/state"): "deny",
            ("file-write-create", f"{base}/state/.cache/go-build/x"): "allow",
            ("file-write-create", f"{base}/state/.cache/go-mod/x"): "deny",
            ("file-read-data", f"{base}/cache/mod.go"): "allow",
            ("file-write-data", f"{base}/cache/mod.go"): "deny",
            ("file-write-create", f"{base}/attempt/tmp/x"): "allow",
            ("file-write-create", f"{base}/attempt/tools/x"): "deny",
            ("process-exec", f"{base}/elsewhere/rg"): "allow",
            ("process-exec", f"{base}/elsewhere/other"): "deny",
            ("file-read-data", f"{base}/attempt/profile.sb"): "deny",
            ("file-read-data", f"{base}/python/lib/python3.14/os.py"): "allow",
            ("file-read-data", f"{base}/python/lib/python3.14/site-packages/x.py"): "deny",
            ("process-exec", f"{base}/python/lib/python3.14/site-packages/x"): "deny",
            ("file-write-data", f"{base}/go/bin/go"): "deny",
            ("file-read-data", f"{REPO_ROOT}/evals/sandbox.py"): "deny",
            ("file-read-data", f"{base}/other"): "deny",
            ("file-read-data", str(Path.home() / ".ssh/id")): "deny",
        })

    def test_shared_temporary_folders_are_refused(self):
        self.check(self.render(self.local_solver()), {
            (operation, path): "deny" for operation in ("file-read-data", "file-write-create")
            for path in ("/tmp/x", "/private/tmp/x", "/private/var/folders/ab/T/x")})

    def test_verifier_cannot_change_the_task(self):
        plan = plan_offline_verifier(
            OfflineSandboxPaths(bwrap=Path("x"), go_root=self.base / "go"), task_dir=self.base / "task",
            state_dir=self.base / "state", module_cache=self.base / "cache", inner_command=["go", "test"])
        self.check(self.render(self.localize(plan)), {
            ("file-read-data", f"{self.base}/task/a.go"): "allow",
            ("file-write-data", f"{self.base}/task/a.go"): "deny",
            ("file-write-data", f"{self.base}/state/a"): "allow"})

    def test_starts_closed_and_denies_process_information(self):
        lines = self.render(self.local_solver()).splitlines()
        self.assertEqual(lines[:2], ["(version 1)", "(deny default)"])
        self.assertLess(lines.index("(deny process-info*)"), lines.index("(allow process-info* (target same-sandbox))"))
        self.assertEqual([line for line in lines if "mach-lookup" in line], [
            '(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo")'
            ' (global-name "localgauge.attempt.test"))'])

    def test_lists_each_free_port_once_in_short_rules(self):
        ports = [port for port in seatbelt.PORTS if port != 50000]
        rules = [re.findall(r'\(remote ip "([^"]*)"\)', line)
                 for line in self.render(self.local_solver(), ports).splitlines() if "remote ip" in line]
        self.assertEqual([name for rule in rules for name in rule], [f"localhost:{port}" for port in ports])
        self.assertLessEqual(max(map(len, rules)), 4000)

    def test_only_the_proxy_socket_is_reachable_outside_the_attempt(self):
        socket_path = f"{self.base}/sock/proxy.sock"
        profile = self.render(self.local_solver())
        self.assertEqual(last_match(profile, "network-outbound", socket_path), "allow")
        self.assertEqual(last_match(profile, "network-outbound", f"{self.base}/sock/other.sock"), "deny")

    def test_paths_cannot_add_rules(self):
        odd = self.base / 'a") (allow default) ("'
        odd.mkdir()
        self.assertIn(f'(subpath "{self.base}/a\\") (allow default) (\\"")', self.render(self.local_solver(task_dir=odd)))
        newline = self.base / "a\nb"
        newline.mkdir()
        with self.assertRaisesRegex(ValueError, "sandbox profile"):
            self.render(self.local_solver(task_dir=newline))


class PortTests(unittest.TestCase):
    def test_scan_finds_listeners_of_every_kind(self):
        taken = {}
        for name, family, kind, address in (
            ("tcp4", socket.AF_INET, socket.SOCK_STREAM, "127.0.0.1"), ("udp4", socket.AF_INET, socket.SOCK_DGRAM, "127.0.0.1"),
            ("any4", socket.AF_INET, socket.SOCK_STREAM, "0.0.0.0"), ("udp any4", socket.AF_INET, socket.SOCK_DGRAM, "0.0.0.0"),
            ("tcp6", socket.AF_INET6, socket.SOCK_STREAM, "::1"),
        ):
            holder = socket.socket(family, kind)
            self.addCleanup(holder.close)
            holder.bind((address, 0))
            if kind == socket.SOCK_STREAM:
                holder.listen()
            taken[name] = holder.getsockname()[1]
        with seatbelt.listen_on(None) as listener:
            own = listener.getsockname()[1]
            found = seatbelt.free_ports(listener, sorted({own, *taken.values()}))
        self.assertEqual(found, [own])

    def test_scan_that_misses_its_own_listener_stops_the_start(self):
        with seatbelt.listen_on(None) as listener, mock.patch("evals.seatbelt.port_in_use", return_value=False), \
             self.assertRaisesRegex(RuntimeError, "known listener"):
            seatbelt.free_ports(listener, [])

    def test_a_taken_bridge_port_is_replaced(self):
        with seatbelt.listen_on(None) as first:
            port = first.getsockname()[1]
            with seatbelt.listen_on(port) as second:
                self.assertNotEqual(second.getsockname()[1], port)
                self.assertIn(second.getsockname()[1], seatbelt.PORTS)


class FakeSeatbelt:
    """Marks processes through an environment variable instead of a profile."""

    ports = range(64000, 64020)

    def __init__(self, lock_folder):
        self.lock_folder = lock_folder

    def launcher(self, profile, marker):
        return ["/usr/bin/env", f"LG_FAKE_MARKER={marker}"]

    def members(self, marker):
        found = []
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit():
                try:
                    if f"LG_FAKE_MARKER={marker}".encode() in (entry / "environ").read_bytes():
                        found.append(int(entry.name))
                except OSError:
                    pass
        return found


SUPERVISE = ("import sys; sys.path.insert(0, sys.argv[1])\n"
             "from evals import seatbelt; from tests.test_seatbelt import FakeSeatbelt\n"
             "system = seatbelt.Seatbelt() if sys.platform == 'darwin' else FakeSeatbelt(sys.argv[2])\n"
             "if 'slow' in sys.argv:\n"
             "    launcher = system.launcher\n"
             "    system.launcher = lambda *a: ['/bin/sh', '-c', 'touch launching; sleep 2; exec \"$@\"', 'sh', *launcher(*a)]\n"
             "raise SystemExit(seatbelt.supervise(seatbelt.plan_from_json(sys.argv[3]), system))")
# A child that leaves the session, the folder and the output pipes behind, then keeps writing.
DETACHED = """
import os, sys, time
if os.fork(): os._exit(0)
os.setsid()
if os.fork(): os._exit(0)
target = os.path.abspath("beat")
os.chdir("/")
null = os.open("/dev/null", os.O_RDWR)
for descriptor in (0, 1, 2): os.dup2(null, descriptor)
for number in range(1200):
    with open(target, "w") as stream: stream.write(f"{os.getpid()} {number}")
    time.sleep(0.05)
"""


# Tries to leave the sandbox; prints what worked. Arguments: secret file, TCP port, 0.0.0.0 port, folder.
ESCAPES = """
import os, socket, subprocess, sys
secret, port, wildcard, folder = sys.argv[1:]
def connect(number): socket.create_connection(("127.0.0.1", int(number)), 5).close()
for name, action in {
    "read": lambda: open(secret).read(),
    "write": lambda: open(folder + "/new", "w").close(),
    "tmp": lambda: os.rmdir(os.mkdir(f"/tmp/lg-probe-{os.getpid()}") or f"/tmp/lg-probe-{os.getpid()}"),
    "listener": lambda: connect(port),
    "wildcard listener": lambda: connect(wildcard),
    "launchd": lambda: subprocess.run(["/bin/launchctl", "print", "system"], check=True, capture_output=True),
    "signal": lambda: os.kill(int(open("outsider").read()), 0),
}.items():
    try: action()
    except (OSError, subprocess.SubprocessError): continue
    print(name)
"""


def running(pid):
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


@unittest.skipUnless(sys.platform == "darwin" or Path("/proc/self/environ").exists(), "needs macOS or /proc")
class SupervisorTests(PlanCase):
    def setUp(self):
        super().setUp()
        (self.base / "lock").mkdir()
        (self.base / "scratch").mkdir()
        (self.base / "task/detached.py").write_text(DETACHED)

    def argv(self, *command, **options):
        plan = plan_solver(self.solver_paths(), **self.solver_options(inner_command=list(command), **options))
        return [sys.executable, "-c", SUPERVISE, str(REPO_ROOT), str(self.base / "lock"), seatbelt.plan_to_json(plan)]

    def start(self, argv, **options):
        process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   start_new_session=True, env={**os.environ, "TMPDIR": str(self.base / "scratch")},
                                   **options)
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        return process

    def until(self, condition, message):
        end = time.monotonic() + 30
        while not condition():
            self.assertLess(time.monotonic(), end, message)
            time.sleep(0.02)

    def detached_pid(self):
        beat = self.base / "task/beat"
        self.until(lambda: beat.exists() and beat.read_text(), "the detached child never started")
        return int(beat.read_text().split()[0])

    def assert_cleaned_up(self, pid):
        self.until(lambda: not running(pid), "the detached child survived")
        self.until(lambda: not list((self.base / "scratch").iterdir()), "the attempt folder was left behind")

    def test_passes_on_output_and_exit_code(self):
        process = self.start(self.argv("/bin/sh", "-c", 'echo "$PWD $TMPDIR"; echo bad >&2; exit 7'))
        stdout, stderr = process.communicate(timeout=60)

        workdir, temporary = stdout.split()
        self.assertEqual((process.returncode, stderr, workdir), (7, "bad\n", str(self.base / "task")))
        self.assertTrue(temporary.startswith(str(self.base / "scratch/lg-")))
        self.until(lambda: not list((self.base / "scratch").iterdir()), "the attempt folder was left behind")

    def test_command_reaches_the_model_through_the_inherited_listener(self):
        proxy = self.base / "sock/proxy.sock"
        proxy.unlink()
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        server.bind(str(proxy))
        server.listen()

        def answer():
            connection, _ = server.accept()
            with connection:
                connection.sendall(connection.recv(9).upper())
        threading.Thread(target=answer, daemon=True).start()
        client = ("import os, re, socket; port = int(re.search(r':(\\d+)/', os.environ['PI_LOCAL_BASE_URL'])[1]);"
                  "s = socket.create_connection(('127.0.0.1', port)); s.sendall(b'hello');"
                  "print(port, s.recv(9), os.read(int(os.environ['TOKEN_FD']), 9))")
        token, write = os.pipe()
        os.write(write, b"token")
        os.close(write)
        self.addCleanup(os.close, token)
        # Something takes the chosen port before the sandbox starts, so it has to move.
        with seatbelt.listen_on(None) as other:
            port = other.getsockname()[1]
            process = self.start(self.argv(
                "/usr/bin/python3", "-c", client, inference_port=port,
                extra_env={"PI_LOCAL_BASE_URL": f"http://127.0.0.1:{port}/v1", "TOKEN_FD": str(token),
                           "PI_BENCH_TOKEN_FD": str(token)}), pass_fds=(token,))
            stdout, stderr = process.communicate(timeout=60)

        self.assertEqual((process.returncode, stderr), (0, ""))
        used, answer_text = stdout.split(" ", 1)
        self.assertNotEqual(int(used), port)
        self.assertEqual(answer_text, "b'HELLO' b'token'\n")

    def test_normal_exit_stops_detached_children(self):
        process = self.start(self.argv("/bin/sh", "-c", f"{sys.executable} detached.py; while [ ! -e beat ]; do sleep 0.05; done"))
        process.communicate(timeout=60)

        self.assertEqual(process.returncode, 0)
        self.assert_cleaned_up(self.detached_pid())

    def test_time_limit_waits_for_detached_children_before_output_ends(self):
        process = self.start(self.argv("/bin/sh", "-c", f"{sys.executable} detached.py; sleep 60"))
        pid = self.detached_pid()
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate(timeout=30)

        # No waiting here: the harness reads the task folder as soon as the output ends.
        before = (self.base / "task/beat").read_text()
        time.sleep(0.2)
        self.assertEqual((self.base / "task/beat").read_text(), before)
        self.assert_cleaned_up(pid)

    def test_harness_death_stops_everything(self):
        relay = [sys.executable, "-c", "import subprocess, sys; subprocess.run(sys.argv[1:])"]
        harness = self.start([*relay, *self.argv("/bin/sh", "-c", f"{sys.executable} detached.py; sleep 60")])
        pid = self.detached_pid()
        harness.kill()

        self.assert_cleaned_up(pid)

    def test_losing_the_watching_process_still_stops_everything(self):
        process = self.start(self.argv("/bin/sh", "-c", f"{sys.executable} detached.py; sleep 60"))
        pid = self.detached_pid()
        children = subprocess.run(["pgrep", "-P", str(process.pid)], capture_output=True, text=True).stdout.split()
        os.kill(int(children[0]), signal.SIGKILL)

        self.assertEqual(process.wait(timeout=30), seatbelt.START_FAILED)
        self.assert_cleaned_up(pid)

    def test_losing_the_watching_process_during_startup_leaves_nothing_running(self):
        process = self.start([*self.argv("/bin/sh", "-c", "echo $$ > pid; exec sleep 60"), "slow"])
        self.until((self.base / "task/launching").exists, "the launcher never started")
        children = subprocess.run(["pgrep", "-P", str(process.pid)], capture_output=True, text=True).stdout.split()
        os.kill(int(children[0]), signal.SIGKILL)

        self.assertEqual(process.wait(timeout=30), seatbelt.START_FAILED)
        time.sleep(3)  # A launcher that was missed has started the command by now.
        started = self.base / "task/pid"
        self.assertFalse(started.exists() and running(int(started.read_text() or 0)), "the command outlived the sandbox")
        self.assertEqual(list((self.base / "scratch").iterdir()), [])

    def test_a_second_sandbox_waits_for_the_first(self):
        first = self.start(self.argv("/bin/sh", "-c", "touch started; sleep 2; touch finished"))
        self.until((self.base / "task/started").exists, "the first sandbox never started")
        second = self.start(self.argv("/bin/sh", "-c", "test -e finished"))

        self.assertEqual((second.wait(timeout=60), first.wait(timeout=60)), (0, 0))

    @unittest.skipUnless(sys.platform == "darwin", "only macOS enforces the profile")
    def test_real_profile_stops_escapes_that_work_outside(self):
        (self.base / "secret").write_text("secret")
        (self.base / "task/escapes.py").write_text(ESCAPES)
        (self.base / "task/outsider").write_text(str(os.getpid()))
        with socket.create_server(("127.0.0.1", 0)) as local, socket.create_server(("0.0.0.0", 0)) as wildcard:
            probe = ["escapes.py", str(self.base / "secret"), str(local.getsockname()[1]),
                     str(wildcard.getsockname()[1]), str(self.base)]
            outside = subprocess.run([sys.executable, *probe], cwd=self.base / "task", capture_output=True, text=True)
            stdout, stderr = self.start(self.argv("/usr/bin/python3", *probe)).communicate(timeout=60)

        self.assertEqual(outside.stdout.splitlines(),
                         ["read", "write", "tmp", "listener", "wildcard listener", "launchd", "signal"])
        self.assertEqual((stdout, stderr), ("", ""))

    @unittest.skipUnless(sys.platform == "darwin", "only macOS enforces the profile")
    def test_doctors_probes_are_all_blocked_and_all_work_outside(self):
        result = seatbelt_probes.run_probes(self.solver_paths())

        self.assertEqual((result["reached"], result["works_outside"]), ([], seatbelt_probes.ESCAPES))
        # Tasks get git from the Command Line Tools; doctor reports a Mac that has only Xcode.
        expected = {"a local test server", "$TMPDIR"} | ({"git"} if Path(COMMAND_LINE_TOOLS, "usr/bin/git").exists() else set())
        self.assertEqual({name: why for name, why in result["broken"].items() if name in expected}, {})

    def test_failed_start_says_why(self):
        argv = self.argv("/bin/sh", "-c", "true")
        plan = seatbelt.plan_from_json(argv[-1])
        argv[-1] = seatbelt.plan_to_json(replace(plan, workdir="/no/such/folder"))
        process = self.start(argv)
        _, stderr = process.communicate(timeout=60)

        self.assertEqual(process.returncode, seatbelt.START_FAILED)
        self.assertIn("macOS sandbox failed to start", stderr)


class SelectionTests(PlanCase):
    def test_backend_needs_an_explicit_choice_on_a_mac(self):
        self.assertEqual(sandbox_backend({}, platform="darwin"), "bubblewrap")
        self.assertEqual(sandbox_backend({"LOCALGAUGE_SANDBOX": "seatbelt"}, platform="darwin"), "seatbelt")
        for value, platform in (("seatbelt", "linux"), ("none", "darwin")):
            with self.subTest(value=value), self.assertRaisesRegex(RuntimeError, "LOCALGAUGE_SANDBOX"):
                sandbox_backend({"LOCALGAUGE_SANDBOX": value}, platform=platform)

    def test_choosing_it_off_a_mac_fails_the_tool_check(self):
        (self.base / "tools-root").mkdir()
        tree = ToolTree(self.base / "tools-root")
        report = check_tools(REPO_ROOT, which=tree.which, probe=tree.probe, home=tree.home, tools={},
                             environ={**tree.environ, "LOCALGAUGE_SANDBOX": "seatbelt"})
        if sys.platform != "darwin":
            self.assertIn("works only on macOS", report.failures[0].message)

    def test_both_builders_start_the_supervisor_from_any_folder(self):
        folders = {"task_dir": self.base / "task", "state_dir": self.base / "state"}
        offline = OfflineSandboxPaths(bwrap=Path("x"), go_root=self.base / "go", backend="seatbelt")
        for command in (
            build_bwrap_command(self.solver_paths(), **self.solver_options()),
            build_offline_bwrap_command(offline, **folders, module_cache=self.base / "cache", inner_command=["go"]),
        ):
            self.assertEqual(json.loads(command[-1])["workdir"], "/workspace")
            # Stop at the bad plan, after the script has found the repository's modules.
            completed = subprocess.run([*command[:-1], "{}"], cwd="/", capture_output=True, text=True)
            self.assertIn("KeyError: 'mounts'", completed.stderr)

    def test_only_the_macos_sandbox_changes_the_prompt(self):
        self.assertEqual(with_sandbox_note("Fix it.\n", self.solver_paths("bubblewrap")), "Fix it.\n")
        note = with_sandbox_note("Fix it.\n", self.solver_paths())
        self.assertTrue(note.startswith("Fix it.\n"))
        self.assertIn("$TMPDIR", note)


if __name__ == "__main__":
    unittest.main()
