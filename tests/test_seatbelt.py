"""The macOS sandbox profile, tested as text on any system. What Seatbelt enforces needs a Mac."""

import re
import tempfile
import unittest
from pathlib import Path

from evals import seatbelt
from evals.sandbox import Mount, OfflineSandboxPaths, SandboxPaths, plan_offline_verifier, plan_solver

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

    def solver_paths(self):
        return SandboxPaths(
            bwrap=Path("/usr/bin/sandbox-exec"), profile_dir=REPO_ROOT / "profiles/pi-local",
            bench_dir=REPO_ROOT / "bench", pi_release=self.base / "pi", node_root=self.base / "node",
            go_root=self.base / "go", python_root=self.base / "python",
            python_test_packages=(self.base / "python/lib/python3.14/site-packages/pytest",))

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
        ports = [port for port in range(49152, 65536) if port != 50000]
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


if __name__ == "__main__":
    unittest.main()
