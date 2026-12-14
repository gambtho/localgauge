"""`localgauge doctor --write`: save the checked settings, atomically, and only when nothing failed."""

import json
import os
import stat
from pathlib import Path
from unittest import mock
from urllib.error import URLError

from evals import doctor, settings
from tests.test_doctor import MODEL, DoctorTestCase, runner


class DoctorWriteTestCase(DoctorTestCase):
    def setUp(self):
        super().setUp()
        self.config = self.tree.root / "conf" / "config.json"
        self.environ = {**self.environ, "LOCALGAUGE_CONFIG": str(self.config)}

    def saved(self):
        return json.loads(self.config.read_text())


class WriteTests(DoctorWriteTestCase):
    def test_write_saves_the_checked_settings_and_tool_paths(self):
        code, stdout, stderr = self.main("--write")

        self.assertEqual(code, 0, stdout)
        self.assertEqual(stderr, "")
        self.assertIn(f"Saved {self.config}", stdout)
        saved = self.saved()
        self.assertEqual(saved["schema_version"], 1)
        self.assertEqual(saved["endpoint"]["base_url"], "http://127.0.0.1:8080/v1")
        self.assertIsNone(saved["endpoint"].get("model"))  # one served model: detected on each run
        self.assertEqual(saved["machine_id"], "rtx-4060-ti-16gb")
        for name in ("bwrap", "node", "go", "python3"):
            self.assertEqual(saved["tools"][name], str(self.tree.bin / name))
            self.assertTrue(Path(saved["tools"][name]).is_absolute())
        self.assertEqual(saved["tools"]["pi_release"], str(self.tree.pi.resolve()))
        self.assertEqual(saved["written_by"], "localgauge doctor")
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o644)
        # The saved file is one the settings loader accepts.
        self.assertEqual(settings.load_config(self.config)["machine_id"], "rtx-4060-ti-16gb")

    def test_the_file_is_written_atomically_from_the_same_directory(self):
        moves = []
        real_replace = os.replace

        def replace(source, destination):
            moves.append((Path(source), Path(destination), Path(source).read_text()))
            return real_replace(source, destination)

        with mock.patch("evals.settings.os.replace", side_effect=replace):
            code, stdout, _stderr = self.main("--write")

        self.assertEqual(code, 0, stdout)
        self.assertEqual(len(moves), 1)
        source, destination, text = moves[0]
        self.assertEqual(destination, self.config)
        self.assertEqual(source.parent, self.config.parent)
        self.assertNotEqual(source, self.config)
        self.assertEqual(json.loads(text), self.saved())
        self.assertEqual(sorted(path.name for path in self.config.parent.iterdir()), ["config.json"])

    def test_mode_is_0644_even_under_a_strict_umask(self):
        old = os.umask(0o077)
        try:
            self.main("--write")
        finally:
            os.umask(old)

        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o644)

    def test_a_failed_write_leaves_no_temp_file_and_the_old_file_intact(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({"schema_version": 1, "machine_id": "old-box"}))

        with mock.patch("evals.settings.os.replace", side_effect=OSError(28, "No space left on device")):
            code, stdout, _stderr = self.main("--write")

        self.assertEqual(code, 1)
        self.assertIn("No space left on device", stdout)
        self.assertEqual(self.saved(), {"schema_version": 1, "machine_id": "old-box"})
        self.assertEqual([path.name for path in self.config.parent.iterdir()], ["config.json"])

    def test_nothing_is_written_when_a_check_fails(self):
        self.server.models_answer = URLError("Connection refused")

        code, stdout, _stderr = self.main("--write")

        self.assertEqual(code, 1)
        self.assertFalse(self.config.exists())
        self.assertFalse(self.config.parent.exists())
        self.assertIn("Nothing was saved", stdout)

    def test_nothing_is_written_when_a_tool_check_fails(self):
        self.tree.tools["go"] = None

        document, _checks = self.doctor("--write")

        self.assertFalse(document["written"])
        self.assertFalse(self.config.exists())

    def test_without_write_a_missing_localgauge_config_file_still_fails(self):
        code, stdout, _stderr = self.main()

        self.assertEqual(code, 1)
        self.assertIn("does not exist", stdout)

    def test_without_write_nothing_is_saved_and_the_last_line_says_how(self):
        self.environ = {name: value for name, value in self.environ.items() if name != "LOCALGAUGE_CONFIG"}
        self.config = self.tree.root / "xdg" / "localgauge" / "config.json"

        code, stdout, _stderr = self.main()

        self.assertEqual(code, 0)
        self.assertFalse(self.config.exists())
        self.assertIn("./localgauge doctor --write", stdout.strip().splitlines()[-1])

    def test_the_save_hint_repeats_the_checked_options(self):
        self.environ = {name: value for name, value in self.environ.items() if name != "LOCALGAUGE_CONFIG"}

        code, stdout, _stderr = self.main("--model", MODEL, "--machine-id", "lab-gpu-1")

        self.assertEqual(code, 0, stdout)
        self.assertTrue(stdout.strip().splitlines()[-1].endswith(
            f"./localgauge doctor --model={MODEL} --machine-id=lab-gpu-1 --write"), stdout)

    def test_the_save_hint_keeps_a_model_id_that_looks_like_an_option(self):
        args = doctor.parser().parse_args(["--model=--odd id"])

        command = doctor.write_command(args)

        self.assertEqual(command, "./localgauge doctor '--model=--odd id' --write")
        import shlex
        self.assertEqual(doctor.parser().parse_args(shlex.split(command)[2:]).model, "--odd id")

    def test_a_failed_write_run_repeats_the_checked_options(self):
        self.server.models_answer = URLError("Connection refused")

        _code, stdout, _stderr = self.main("--write", "--base-url", "http://127.0.0.1:9000/v1")

        self.assertIn("run ./localgauge doctor --base-url=http://127.0.0.1:9000/v1 --write again", stdout)

    def test_json_reports_whether_the_file_was_written(self):
        code, stdout, _stderr = self.main("--write", "--json")

        self.assertEqual(code, 0)
        document = json.loads(stdout)
        self.assertTrue(document["written"])
        self.assertEqual(document["config_path"], str(self.config))

    def test_a_second_run_reports_that_the_settings_match(self):
        self.main("--write")
        before = self.config.read_text()

        code, stdout, _stderr = self.main()
        self.assertEqual(code, 0, stdout)

        self.assertEqual(code, 0)
        self.assertIn(f"Settings match {self.config}", stdout)
        self.assertEqual(self.config.read_text(), before)


class MergeTests(DoctorWriteTestCase):
    def test_unknown_fields_and_unrelated_values_are_kept(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({
            "schema_version": 1,
            "endpoint": {"base_url": "http://127.0.0.1:8080/v1", "model": MODEL, "note": "keep me"},
            "machine_id": "my-box",
            "tools": {"go": str(self.tree.bin / "go"), "extra_tool": "/opt/x/bin/x"},
            "future_section": {"a": [1, 2]},
        }))

        code, stdout, _stderr = self.main("--write")

        self.assertEqual(code, 0, stdout)
        saved = self.saved()
        self.assertEqual(saved["future_section"], {"a": [1, 2]})
        self.assertEqual(saved["endpoint"]["note"], "keep me")
        self.assertEqual(saved["endpoint"]["model"], MODEL)  # from the file and still served: kept
        self.assertEqual(saved["machine_id"], "my-box")  # configured label wins over the suggestion
        self.assertEqual(saved["tools"]["extra_tool"], "/opt/x/bin/x")
        self.assertEqual(saved["tools"]["node"], str(self.tree.bin / "node"))

    def test_given_values_are_saved(self):
        code, stdout, _stderr = self.main("--write", "--model", MODEL, "--context-window", "65536",
                                          "--machine-id", "lab-gpu-1")

        self.assertEqual(code, 0, stdout)
        saved = self.saved()
        self.assertEqual(saved["endpoint"]["model"], MODEL)
        self.assertEqual(saved["endpoint"]["context_window"], 65536)
        self.assertEqual(saved["machine_id"], "lab-gpu-1")

    def test_only_the_key_variable_name_is_saved_never_the_key(self):
        secret = "sk-test-0123456789abcdef"
        self.environ = {**self.environ, "MY_ENDPOINT_KEY": secret}

        code, stdout, _stderr = self.main("--write", "--api-key-env", "MY_ENDPOINT_KEY")

        self.assertEqual(code, 0, stdout)
        text = self.config.read_text()
        self.assertNotIn(secret, text)
        self.assertNotIn(secret, stdout)
        self.assertEqual(self.saved()["endpoint"]["api_key_env"], "MY_ENDPOINT_KEY")
        self.assertIn(("http://127.0.0.1:8080/v1/models", secret), self.server.calls)

    def test_a_pi_release_from_the_installer_folder_is_not_pinned(self):
        install = self.tree.home / ".pi" / "agent" / "install"
        (install / "releases").mkdir(parents=True)
        self.tree.pi.rename(install / "releases" / "1.8.0")
        (install / "current-version").write_text("1.8.0\n")
        self.environ = {name: value for name, value in self.environ.items() if name != "PI_EVAL_PI_RELEASE"}

        code, stdout, _stderr = self.main("--write")

        self.assertEqual(code, 0, stdout)
        self.assertNotIn("pi_release", self.saved()["tools"])


class KeyBindingTests(DoctorWriteTestCase):
    """A saved key variable belongs to the saved endpoint's origin; --write never moves it to another."""

    A = "http://127.0.0.1:8080/v1"
    B = "http://127.0.0.1:18931/v1"
    SECRET = "sk-test-dummy-0123456789abcdef"

    def save(self, endpoint):
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({
            "schema_version": 1,
            "endpoint": {**endpoint, "note": "keep me"},
            "future_section": {"a": [1, 2]},
        }))
        self.environ = {**self.environ, "OLD_KEY": self.SECRET, "NEW_KEY": self.SECRET + "-new"}

    def assert_no_key_value(self, stdout):
        for value in (self.SECRET, self.SECRET + "-new"):
            self.assertNotIn(value, self.config.read_text())
            self.assertNotIn(value, stdout)

    def test_a_new_origin_clears_the_saved_key_variable(self):
        for name, endpoint in (("saved endpoint", {"base_url": self.A, "api_key_env": "OLD_KEY"}),
                               ("built-in endpoint", {"api_key_env": "OLD_KEY"})):
            with self.subTest(name):
                if self.config.exists():
                    self.config.unlink()
                    self.config.parent.rmdir()
                self.save(endpoint)

                code, stdout, _stderr = self.main("--write", "--base-url", self.B)

                self.assertEqual(code, 0, stdout)
                saved = self.saved()
                self.assertEqual(saved["endpoint"]["base_url"], self.B)
                self.assertIsNone(saved["endpoint"]["api_key_env"])
                self.assertIsNone(settings.resolve(environ=self.environ, detect=False).api_key_env)
                self.assertEqual(saved["endpoint"]["note"], "keep me")
                self.assertEqual(saved["future_section"], {"a": [1, 2]})
                self.assertIn("Cleared endpoint.api_key_env: the variable it names holds the key for "
                              "http://127.0.0.1:8080, not http://127.0.0.1:18931.", stdout)
                self.assertIn(f"--base-url={self.B} --api-key-env=NAME --write", stdout)
                self.assert_no_key_value(stdout)

    def test_json_names_the_origin_the_cleared_variable_belonged_to(self):
        self.save({"base_url": self.A, "api_key_env": "OLD_KEY"})

        code, stdout, _stderr = self.main("--write", "--json", "--base-url", self.B)

        self.assertEqual(code, 0, stdout)
        self.assertEqual(json.loads(stdout)["cleared_binding_origin"], "http://127.0.0.1:8080")

    def test_without_write_the_save_hint_says_the_variable_will_be_cleared(self):
        self.save({"base_url": self.A, "api_key_env": "OLD_KEY"})
        before = self.config.read_text()

        code, stdout, _stderr = self.main("--base-url", self.B)

        self.assertEqual(code, 0, stdout)
        self.assertEqual(self.config.read_text(), before)
        self.assertIn("Saving clears endpoint.api_key_env: the variable it names holds the key for "
                      "http://127.0.0.1:8080, not http://127.0.0.1:18931.", stdout)

    def test_the_same_origin_keeps_the_saved_key_variable(self):
        self.save({"base_url": self.A, "api_key_env": "OLD_KEY"})

        code, stdout, _stderr = self.main("--write", "--base-url", "http://127.0.0.1:8080/other/v1")

        self.assertEqual(code, 0, stdout)
        self.assertEqual(self.saved()["endpoint"]["api_key_env"], "OLD_KEY")
        self.assertNotIn("api_key_env", stdout)
        self.assert_no_key_value(stdout)
        self.assertIsNone(json.loads(self.main("--json")[1])["cleared_binding_origin"])

    def test_a_given_key_variable_is_saved_with_the_new_origin(self):
        self.save({"base_url": self.A, "api_key_env": "OLD_KEY"})

        code, stdout, _stderr = self.main("--write", "--base-url", self.B, "--api-key-env", "NEW_KEY")

        self.assertEqual(code, 0, stdout)
        saved = self.saved()
        self.assertEqual(saved["endpoint"]["base_url"], self.B)
        self.assertEqual(saved["endpoint"]["api_key_env"], "NEW_KEY")
        self.assertEqual(saved["endpoint"]["note"], "keep me")
        self.assertNotIn("Cleared", stdout)
        self.assert_no_key_value(stdout)


class MachineLabelTests(DoctorWriteTestCase):
    def test_an_invalid_machine_id_is_a_usage_error(self):
        for bad in ("RTX 4090", "ab", "-box", "x" * 65, "box/1"):
            with self.subTest(bad=bad):
                code, _stdout, stderr = self.main("--write", "--machine-id", bad)
                self.assertEqual(code, 2)
                self.assertIn("--machine-id", stderr)
                self.assertFalse(self.config.exists())

    def test_valid_machine_ids_match_the_probe_pattern(self):
        for good in ("abc", "rtx-4090-24gb", "box_1.lab", "9" * 64):
            with self.subTest(good=good):
                self.assertTrue(doctor.MACHINE_ID_PATTERN.fullmatch(good))

    def test_the_suggestion_reads_nvidia_smi_from_the_wsl_folder_when_it_is_not_on_path(self):
        calls = []

        def run(command):
            calls.append(command[0])
            if command[0] == "/usr/lib/wsl/lib/nvidia-smi":
                return runner(gpu="NVIDIA GeForce RTX 4060 Ti, 16380\n")(["nvidia-smi"])
            if command[0] == "nvidia-smi":
                raise FileNotFoundError(2, "No such file or directory", "nvidia-smi")
            return runner()(command)

        self.assertEqual(doctor.suggest_machine_id(run), "rtx-4060-ti-16gb")
        self.assertEqual(calls, ["nvidia-smi", "/usr/lib/wsl/lib/nvidia-smi"])

    def test_the_suggestion_falls_back_to_the_cpu(self):
        def run(command):
            raise FileNotFoundError(2, "No such file or directory", command[0])

        cpuinfo = "processor\t: 0\nmodel name\t: AMD Ryzen 9 5900X 12-Core Processor\n"
        with mock.patch.object(doctor.Path, "read_text", return_value=cpuinfo):
            self.assertEqual(doctor.suggest_machine_id(run), "amd-ryzen-9-5900x")

    def test_a_suggestion_is_saved_and_the_machine_check_passes(self):
        document, checks = self.doctor("--write")

        self.assertTrue(document["written"])
        self.assertEqual(checks["machine"]["status"], "ok")
        self.assertIn("rtx-4060-ti-16gb", checks["machine"]["summary"])

    def test_the_machine_check_points_at_doctor_write(self):
        _document, checks = self.doctor()

        self.assertEqual(checks["machine"]["status"], "warn")
        self.assertIn("./localgauge doctor --write", checks["machine"]["fix"])


if __name__ == "__main__":
    import unittest

    unittest.main()
