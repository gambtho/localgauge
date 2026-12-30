import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast
from unittest import mock

from evals.real_tasks import (
    PreparedAttempt,
    RealTaskManifest,
    _neutralize_source_imports,
    _ensure_source_checkout,
    category_scope_evidence,
    evaluate_submission,
    make_offline_verification_runner,
    prepare_real_attempt,
    source_tree_snapshot,
    SOURCE_DOWNLOAD_TIMEOUT_SECONDS,
)
from evals.validate_real_tasks import (
    cached_go_modules,
    discover_real_tasks,
    main,
    _solver_feedback,
    validate_manifest,
    validate_manifests,
    validation_row,
)

VALID_MANIFEST: dict[str, Any] = {
    "schema_version": 1,
    "name": "sample-task",
    "category": "small-bugfix",
    "prompt_file": "TASK.md",
    "source": {
        "url": "https://github.com/example/public.git",
        "license": "MIT",
        "start_commit": "1" * 40,
        "reference_commit": "2" * 40,
    },
    "runtime": {
        "language": "go",
        "commands": [["go", "test", "./internal/example"]],
        "timeout_seconds": 60,
    },
    "paths": {
        "allowed": ["internal/example/behavior.go"],
        "protected": ["internal/example/behavior_test.go"],
    },
    "patches": {
        "hidden": "hidden.patch",
        "reference": "reference.patch",
    },
    "acceptance": {
        "kind": "workspace",
        "expected_start_failure": "behavioral_test_failed",
        "require_diff": True,
    },
}


def added_patch_file(patch: Path, wanted: str) -> str:
    lines = patch.read_text().splitlines()
    collecting = False
    output: list[str] = []
    for line in lines:
        if line.startswith("diff --git "):
            collecting = line.endswith(f" b/{wanted}")
        elif collecting and line.startswith("+") and not line.startswith("+++"):
            output.append(line[1:])
    if not output:
        raise AssertionError(f"{wanted} not found in {patch}")
    return "\n".join(output) + "\n"


def write_manifest(root: Path, document: dict | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "TASK.md").write_text("Fix the behavior.\n")
    (root / "hidden.patch").write_text("diff --git a/test.go b/test.go\n")
    (root / "reference.patch").write_text("diff --git a/main.go b/main.go\n")
    path = root / "task.json"
    path.write_text(json.dumps(document or VALID_MANIFEST, sort_keys=True))
    return path


class ManifestTests(unittest.TestCase):
    def test_loads_an_immutable_portable_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = write_manifest(Path(temporary))

            manifest = RealTaskManifest.load(path)

            self.assertEqual(manifest.name, "sample-task")
            self.assertEqual(manifest.category, "small-bugfix")
            self.assertEqual(manifest.runtime.commands, (("go", "test", "./internal/example"),))
            self.assertTrue(manifest.acceptance.require_diff)
            mutable_manifest = cast(Any, manifest)
            with self.assertRaises(AttributeError):
                mutable_manifest.name = "changed"

    def test_loads_source_url_from_an_environment_reference(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["source"].pop("url")
        document["source"]["url_env"] = "LOCALGAUGE_TEST_SOURCE_URL"
        with tempfile.TemporaryDirectory() as temporary, mock.patch.dict(
            os.environ,
            {"LOCALGAUGE_TEST_SOURCE_URL": "https://github.com/example/public.git"},
        ):
            manifest = RealTaskManifest.load(write_manifest(Path(temporary), document))
            resolved_url = manifest.source.resolved_url()

        self.assertIsNone(manifest.source.url)
        self.assertEqual(manifest.source.url_env, "LOCALGAUGE_TEST_SOURCE_URL")
        self.assertEqual(resolved_url, "https://github.com/example/public.git")

    def test_prefers_environment_override_when_literal_url_is_present(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["source"]["url_env"] = "LOCALGAUGE_TEST_SOURCE_URL"
        with tempfile.TemporaryDirectory() as temporary, mock.patch.dict(
            os.environ,
            {"LOCALGAUGE_TEST_SOURCE_URL": "https://github.com/example/override.git"},
        ):
            manifest = RealTaskManifest.load(write_manifest(Path(temporary), document))
            resolved_url = manifest.source.resolved_url()

        self.assertEqual(manifest.source.url, "https://github.com/example/public.git")
        self.assertEqual(resolved_url, "https://github.com/example/override.git")

    def test_uses_literal_url_when_optional_environment_override_is_unset(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["source"]["url_env"] = "LOCALGAUGE_TEST_SOURCE_URL"
        with tempfile.TemporaryDirectory() as temporary, mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LOCALGAUGE_TEST_SOURCE_URL", None)
            manifest = RealTaskManifest.load(write_manifest(Path(temporary), document))
            resolved_url = manifest.source.resolved_url()

        self.assertEqual(resolved_url, "https://github.com/example/public.git")

    def test_treats_empty_literal_url_as_inactive_when_env_is_present(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["source"]["url"] = ""
        document["source"]["url_env"] = "LOCALGAUGE_TEST_SOURCE_URL"
        with tempfile.TemporaryDirectory() as temporary, mock.patch.dict(
            os.environ,
            {"LOCALGAUGE_TEST_SOURCE_URL": "https://github.com/example/public.git"},
        ):
            manifest = RealTaskManifest.load(write_manifest(Path(temporary), document))
            resolved_url = manifest.source.resolved_url()

        self.assertIsNone(manifest.source.url)
        self.assertEqual(resolved_url, "https://github.com/example/public.git")

    def test_canonicalizes_allowed_and_protected_paths(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["paths"] = {
            "allowed": ["./internal/example/behavior.go"],
            "protected": ["internal/example/./behavior_test.go"],
        }
        with tempfile.TemporaryDirectory() as temporary:
            manifest = RealTaskManifest.load(write_manifest(Path(temporary), document))

        self.assertEqual(manifest.paths.allowed, ("internal/example/behavior.go",))
        self.assertEqual(manifest.paths.protected, ("internal/example/behavior_test.go",))

    def test_accepts_valid_review_alternative_locations(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["acceptance"]["known_findings"] = [{
            "id": "CFG-1", "path": "main.go", "line": 1,
            "alternatives": [{"path": "main.go", "line": 9}],
        }]
        with tempfile.TemporaryDirectory() as temporary:
            manifest = RealTaskManifest.load(write_manifest(Path(temporary), document))

        self.assertEqual(manifest.acceptance.options["known_findings"][0]["alternatives"][0]["line"], 9)

    def test_rejects_non_list_review_alternatives(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["acceptance"]["known_findings"] = [{
            "id": "CFG-1", "path": "main.go", "line": 1,
            "alternatives": {"path": "main.go", "line": 9},
        }]
        with tempfile.TemporaryDirectory() as temporary, self.assertRaisesRegex(TypeError, "alternatives"):
            RealTaskManifest.load(write_manifest(Path(temporary), document))

    def test_rejects_invalid_review_alternative_location(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["acceptance"]["known_findings"] = [{
            "id": "CFG-1", "path": "main.go", "line": 1,
            "alternatives": [{"path": "main.go", "line": 0}],
        }]
        with tempfile.TemporaryDirectory() as temporary, self.assertRaisesRegex(ValueError, "positive line"):
            RealTaskManifest.load(write_manifest(Path(temporary), document))

    def test_rejects_unknown_category(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["category"] = "made-up"
        with tempfile.TemporaryDirectory() as temporary, self.assertRaisesRegex(ValueError, "category"):
            RealTaskManifest.load(write_manifest(Path(temporary), document))

    def test_rejects_escaping_or_absolute_patch_paths(self):
        for bad_path in ("../outside.patch", "/tmp/outside.patch"):
            with self.subTest(path=bad_path), tempfile.TemporaryDirectory() as temporary:
                document = json.loads(json.dumps(VALID_MANIFEST))
                document["patches"]["hidden"] = bad_path
                path = write_manifest(Path(temporary), document)

                with self.assertRaisesRegex(ValueError, "patch"):
                    RealTaskManifest.load(path)

    def test_rejects_missing_prompt_or_patch_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = write_manifest(Path(temporary))
            (Path(temporary) / "hidden.patch").unlink()

            with self.assertRaisesRegex(FileNotFoundError, "hidden.patch"):
                RealTaskManifest.load(path)

    def test_rejects_limits_that_make_offline_validation_unsafe(self):
        for field, value, message in (
            ("timeout", 61, "timeout_seconds"),
            ("bytes", 200 * 1024 + 1, "200 KiB"),
        ):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temporary:
                document = json.loads(json.dumps(VALID_MANIFEST))
                if field == "timeout":
                    document["runtime"]["timeout_seconds"] = value
                path = write_manifest(Path(temporary), document)
                if field == "bytes":
                    (Path(temporary) / "reference.patch").write_bytes(b"x" * value)

                with self.assertRaisesRegex(ValueError, message):
                    RealTaskManifest.load(path)

    def test_scope_evidence_distinguishes_extra_paths_and_lines(self):
        evidence = category_scope_evidence(
            changed_paths=("main.go", "notes.md"),
            allowed_paths=("main.go",),
            changed_lines={"main.go": 12, "notes.md": 4},
            reference_lines={"main.go": 7, "notes.md": 0},
        )

        self.assertEqual(evidence["unnecessary_changes"], ("notes.md",))
        self.assertEqual(evidence["unnecessary_line_count"], 9)


class PreparationTests(unittest.TestCase):
    def test_replaces_source_checkout_account_in_import_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "go.mod").write_text(
                "module github.com/example-owner/demo\n\n"
                "require github.com/example-owner/demo-tools v1.0.0\n"
            )
            (root / "main.go").write_text(
                'package main\n\nimport (\n'
                '  "github.com/example-owner/demo/internal/value"\n'
                '  "github.com/example-owner/demo-tools/client"\n'
                ')\n'
            )

            _neutralize_source_imports(root)

            self.assertIn("module example.invalid/demo\n", (root / "go.mod").read_text())
            self.assertIn("require github.com/example-owner/demo-tools v1.0.0", (root / "go.mod").read_text())
            self.assertIn("example.invalid/demo/internal/value", (root / "main.go").read_text())
            self.assertIn("github.com/example-owner/demo-tools/client", (root / "main.go").read_text())

    def make_source(self, root: Path) -> tuple[str, str, str]:
        source = root / "public-source"
        source.mkdir()
        environment = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "init", "-q", "--template="], cwd=source, env=environment, check=True)
        subprocess.run(["git", "config", "user.email", "eval@example.invalid"], cwd=source, env=environment, check=True)
        subprocess.run(["git", "config", "user.name", "Evaluation"], cwd=source, env=environment, check=True)
        (source / "main.go").write_text("package example\n\nconst Value = 1\n")
        subprocess.run(["git", "add", "."], cwd=source, env=environment, check=True)
        subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "start"], cwd=source, env=environment, check=True)
        start = subprocess.run(["git", "rev-parse", "HEAD"], cwd=source, env=environment, text=True, capture_output=True, check=True).stdout.strip()
        (source / "main.go").write_text("package example\n\nconst Value = 2\n")
        subprocess.run(["git", "add", "."], cwd=source, env=environment, check=True)
        subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "reference"], cwd=source, env=environment, check=True)
        reference = subprocess.run(["git", "rev-parse", "HEAD"], cwd=source, env=environment, text=True, capture_output=True, check=True).stdout.strip()
        return str(source), start, reference

    def test_prepares_archive_without_upstream_history_and_applies_setup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, start, reference = self.make_source(root)
            task = root / "task"
            task.mkdir()
            setup = task / "setup.patch"
            setup.write_text(
                "diff --git a/main.go b/main.go\n"
                "--- a/main.go\n"
                "+++ b/main.go\n"
                "@@ -1,3 +1,3 @@\n"
                " package example\n"
                " \n"
                "-const Value = 1\n"
                "+const Value = 3\n"
            )
            (task / "TASK.md").write_text("Edit the value.\n")
            (task / "hidden.patch").write_text("# hidden\n")
            (task / "reference.patch").write_text("# reference\n")
            document = json.loads(json.dumps(VALID_MANIFEST))
            document["source"].update({"url": source, "start_commit": start, "reference_commit": reference})
            document["patches"]["setup"] = "setup.patch"
            (task / "task.json").write_text(json.dumps(document))
            manifest = RealTaskManifest.load(task / "task.json")

            prepared = prepare_real_attempt(manifest, root / "cache", root / "attempt")

            self.assertIsInstance(prepared, PreparedAttempt)
            self.assertIn("const Value = 3", (prepared.root / "main.go").read_text())
            self.assertNotIn("setup.patch", source_tree_snapshot(prepared.root))
            self.assertNotIn("hidden.patch", source_tree_snapshot(prepared.root))
            self.assertEqual(prepared.baseline_snapshot, source_tree_snapshot(prepared.root))
            resolved = subprocess.run(
                ["git", "cat-file", "-e", reference + "^{commit}"],
                cwd=prepared.root,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(resolved.returncode, 0)
            self.assertEqual(
                subprocess.run(["git", "log", "-1", "--format=%s"], cwd=prepared.root, text=True, capture_output=True, check=True).stdout.strip(),
                "evaluation baseline",
            )

    def test_cache_only_preparation_does_not_need_source_url_after_prefetch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, start, reference = self.make_source(root)
            task = root / "task"
            write_manifest(task, {
                **json.loads(json.dumps(VALID_MANIFEST)),
                "source": {**VALID_MANIFEST["source"], "url": source, "start_commit": start, "reference_commit": reference},
            })
            literal_manifest = RealTaskManifest.load(task / "task.json")
            cache = root / "cache"
            prepare_real_attempt(literal_manifest, cache, root / "first-attempt")

            document = json.loads((task / "task.json").read_text())
            document["source"].pop("url")
            document["source"]["url_env"] = "LOCALGAUGE_MISSING_SOURCE_URL"
            (task / "task.json").write_text(json.dumps(document))
            cached_manifest = RealTaskManifest.load(task / "task.json")

            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LOCALGAUGE_MISSING_SOURCE_URL", None)
                prepared = prepare_real_attempt(
                    cached_manifest,
                    cache,
                    root / "offline-attempt",
                    cache_only=True,
                )

            self.assertTrue(prepared.root.is_dir())

    def test_cache_only_preparation_reuses_override_cache_after_literal_url_is_added(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, start, reference = self.make_source(root)
            task = root / "task"
            document = json.loads(json.dumps(VALID_MANIFEST))
            document["source"].pop("url")
            document["source"].update({
                "url_env": "LOCALGAUGE_TEST_SOURCE_URL",
                "start_commit": start,
                "reference_commit": reference,
            })
            write_manifest(task, document)
            cache = root / "cache"
            with mock.patch.dict(os.environ, {"LOCALGAUGE_TEST_SOURCE_URL": source}):
                prepare_real_attempt(
                    RealTaskManifest.load(task / "task.json"),
                    cache,
                    root / "first-attempt",
                )

            document["source"]["url"] = "https://example.invalid/slabledger.git"
            (task / "task.json").write_text(json.dumps(document))
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LOCALGAUGE_TEST_SOURCE_URL", None)
                prepared = prepare_real_attempt(
                    RealTaskManifest.load(task / "task.json"),
                    cache,
                    root / "offline-attempt",
                    cache_only=True,
                )

            self.assertTrue(prepared.root.is_dir())
            self.assertEqual(prepared.cache_paths["source"], next((cache / "sources").iterdir()).resolve())

    def test_export_omits_unsafe_absolute_symlinks_from_public_history(self):
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, start, reference = self.make_source(root)
            source_path = Path(source)
            (source_path / "absolute-link").symlink_to("/outside/secret")
            (source_path / "relative-link").symlink_to("main.go")
            subprocess.run(["git", "add", "."], cwd=source_path, check=True)
            subprocess.run(["git", "commit", "-qm", "links"], cwd=source_path, env={"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}, check=True)
            start = subprocess.run(["git", "rev-parse", "HEAD"], cwd=source_path, text=True, capture_output=True, check=True).stdout.strip()
            reference = start
            task = root / "task"
            write_manifest(task, {
                **json.loads(json.dumps(VALID_MANIFEST)),
                "source": {**VALID_MANIFEST["source"], "url": source, "start_commit": start, "reference_commit": reference},
            })

            prepared = prepare_real_attempt(RealTaskManifest.load(task / "task.json"), root / "cache", root / "attempt")

            self.assertFalse((prepared.root / "absolute-link").exists())
            self.assertFalse((prepared.root / "absolute-link").is_symlink())
            self.assertTrue((prepared.root / "relative-link").is_symlink())
            self.assertEqual((prepared.root / "relative-link").read_text(), "package example\n\nconst Value = 2\n")

    @unittest.skipUnless(shutil.which("gofmt"), "gofmt is required")
    def test_export_rejects_relative_symlink_escape_before_neutralizing_imports(self):
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _start, _reference = self.make_source(root)
            source_path = Path(source)
            victim = root / "victim.go"
            victim.write_text('package victim\n\nimport "github.com/example-owner/demo/internal/value"\n')
            (source_path / "go.mod").write_text("module github.com/example-owner/demo\n")
            (source_path / "escape.go").symlink_to("../victim.go")
            subprocess.run(["git", "add", "."], cwd=source_path, check=True)
            subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "escape link"], cwd=source_path, check=True)
            commit = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=source_path,
                text=True, capture_output=True, check=True,
            ).stdout.strip()
            task = root / "task"
            write_manifest(task, {
                **json.loads(json.dumps(VALID_MANIFEST)),
                "source": {**VALID_MANIFEST["source"], "url": source, "start_commit": commit, "reference_commit": commit},
            })

            prepared = prepare_real_attempt(RealTaskManifest.load(task / "task.json"), root / "cache", root / "attempt")

            self.assertFalse((prepared.root / "escape.go").is_symlink())
            self.assertIn("github.com/example-owner/demo/internal/value", victim.read_text())

    @unittest.skipUnless(shutil.which("gofmt"), "gofmt is required")
    def test_go_baseline_is_gofmt_clean_after_the_module_path_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _start, _reference = self.make_source(root)
            source_path = Path(source)
            environment = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
            (source_path / "go.mod").write_text("module github.com/example-owner/demo\n\ngo 1.24\n")
            # Sorted as committed. The neutral module path sorts before github.com/alpha.
            (source_path / "main.go").write_text(
                'package example\n\nimport (\n\t_ "github.com/alpha/lib"\n'
                '\t_ "github.com/example-owner/demo/value"\n)\n'
            )
            (source_path / "broken.go").write_text("package example\n\nfunc {\n")
            subprocess.run(["git", "add", "."], cwd=source_path, env=environment, check=True)
            subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "imports"], cwd=source_path, env=environment, check=True)
            commit = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=source_path, text=True, capture_output=True, check=True,
            ).stdout.strip()
            task = root / "task"
            write_manifest(task, {
                **json.loads(json.dumps(VALID_MANIFEST)),
                "source": {**VALID_MANIFEST["source"], "url": source, "start_commit": commit, "reference_commit": commit},
            })

            prepared = prepare_real_attempt(RealTaskManifest.load(task / "task.json"), root / "cache", root / "attempt")

            self.assertEqual(
                (prepared.root / "main.go").read_text(),
                'package example\n\nimport (\n\t_ "example.invalid/demo/value"\n\t_ "github.com/alpha/lib"\n)\n',
            )
            # A file gofmt cannot parse, such as a parser fixture, stays as it is.
            self.assertEqual((prepared.root / "broken.go").read_text(), "package example\n\nfunc {\n")
            status = subprocess.run(["git", "status", "--porcelain"], cwd=prepared.root, text=True, capture_output=True, check=True)
            self.assertEqual(status.stdout, "")

    def test_does_not_copy_host_owned_patch_or_cache_directories(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, start, reference = self.make_source(root)
            task = root / "task"
            write_manifest(task, {
                **json.loads(json.dumps(VALID_MANIFEST)),
                "source": {**VALID_MANIFEST["source"], "url": source, "start_commit": start, "reference_commit": reference},
            })
            manifest = RealTaskManifest.load(task / "task.json")

            prepared = prepare_real_attempt(manifest, root / "cache", root / "attempt")

            self.assertFalse(prepared.root.is_relative_to(root / "cache"))
            self.assertFalse((prepared.root / "hidden.patch").exists())
            self.assertTrue(prepared.cache_paths["source"].is_relative_to(root / "cache"))
            self.assertNotIn(str(task), " ".join(str(path) for path in prepared.cache_paths.values()))


class EvaluationTests(unittest.TestCase):
    def prepared(self, root: Path, *, category: str = "small-bugfix", acceptance: dict | None = None) -> PreparedAttempt:
        task = root / "task"
        task.mkdir()
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["category"] = category
        document["paths"] = {"allowed": ["main.go", "review.json", "main_test.go"], "protected": ["protected.txt"]}
        document["acceptance"] = acceptance or {
            "kind": "workspace",
            "expected_start_failure": "behavioral_test_failed",
            "require_diff": True,
        }
        (task / "TASK.md").write_text("Submit the task.\n")
        (task / "hidden.patch").write_text("")
        (task / "reference.patch").write_text("")
        (task / "task.json").write_text(json.dumps(document))
        manifest = RealTaskManifest.load(task / "task.json")
        attempt = root / "attempt"
        attempt.mkdir()
        (attempt / "main.go").write_text("const Value = 1\n")
        (attempt / "protected.txt").write_text("protected\n")
        environment = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "init", "-q", "--template="], cwd=attempt, env=environment, check=True)
        subprocess.run(["git", "config", "user.email", "eval@example.invalid"], cwd=attempt, env=environment, check=True)
        subprocess.run(["git", "config", "user.name", "Evaluation"], cwd=attempt, env=environment, check=True)
        subprocess.run(["git", "add", "."], cwd=attempt, env=environment, check=True)
        subprocess.run(["git", "commit", "--no-gpg-sign", "-qm", "evaluation baseline"], cwd=attempt, env=environment, check=True)
        return PreparedAttempt(
            manifest=manifest,
            root=attempt,
            baseline_snapshot=source_tree_snapshot(attempt),
            baseline_contents={"main.go": b"const Value = 1\n", "protected.txt": b"protected\n"},
            baseline_commit=subprocess.run(["git", "rev-parse", "HEAD"], cwd=attempt, env=environment, text=True, capture_output=True, check=True).stdout.strip(),
            cache_paths={},
        )

    @staticmethod
    def passing_runner(root, command, env, timeout, network_isolated):
        return {"returncode": 0, "stdout": "", "stderr": "", "timed_out": False}

    def test_submission_git_config_cannot_execute_host_commands(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            prepared = self.prepared(root)
            marker = root / "host-marker"
            subprocess.run(
                ["git", "config", "--local", "core.fsmonitor", f"touch {marker}"],
                cwd=prepared.root,
                check=True,
            )

            evaluate_submission(prepared, prepared.root, [], self.passing_runner)

            self.assertFalse(marker.exists())

    def test_git_pointer_in_submission_is_removed_before_host_patch_application(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            prepared = self.prepared(root)
            shutil.rmtree(prepared.root / ".git")
            host_git = root / "host-git"
            host_git.mkdir()
            marker = root / "host-marker"
            (host_git / "config").write_text(f"[core]\nfsmonitor = touch {marker}\n")
            (prepared.root / ".git").symlink_to(host_git, target_is_directory=True)
            (prepared.manifest.directory / "hidden.patch").write_text("""diff --git a/main.go b/main.go
--- a/main.go
+++ b/main.go
@@ -1 +1 @@
-const Value = 1
+const Value = 2
""")

            evaluate_submission(prepared, prepared.root, [], self.passing_runner)

            self.assertFalse(marker.exists())
            self.assertTrue(host_git.is_dir())

    def test_named_pipe_is_reported_as_unsupported_without_copying(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(Path(temporary))
            os.mkfifo(prepared.root / "blocked.pipe")

            result = evaluate_submission(prepared, prepared.root, [], self.passing_runner)

        self.assertFalse(result["pass"])
        self.assertIn("unsupported_filesystem_entry", result["failing_criteria"])

    def test_scope_counts_untracked_lines_without_using_git(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(Path(temporary))
            (prepared.root / "main_test.go").write_text("one\ntwo\nthree\n")

            result = evaluate_submission(prepared, prepared.root, [], self.passing_runner)

        self.assertEqual(result["unnecessary_line_count"], 3)
        self.assertIn("main_test.go", result["changed_paths"])

    def test_hidden_patch_conflict_is_reported_without_crashing(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(Path(temporary))
            (prepared.root / "main.go").write_text("const Value = 99\n")
            (prepared.manifest.directory / "hidden.patch").write_text("""diff --git a/main.go b/main.go
--- a/main.go
+++ b/main.go
@@ -1 +1 @@
-const Value = 1
+const Value = 2
""")

            result = evaluate_submission(prepared, prepared.root, [], self.passing_runner)

        self.assertFalse(result["pass"])
        self.assertIn("hidden_patch_conflict", result["failing_criteria"])

    def test_mutant_patch_conflict_is_reported_without_crashing(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(
                Path(temporary),
                category="unit-test-generation",
                acceptance={
                    "kind": "test-generation",
                    "expected_start_failure": "test_generation_no_diff",
                    "require_diff": True,
                },
            )
            (prepared.root / "main_test.go").write_text("test Value\n")
            (prepared.root / "main.go").write_text("const Value = 99\n")
            (prepared.manifest.directory / "mutant.patch").write_text("""diff --git a/main.go b/main.go
--- a/main.go
+++ b/main.go
@@ -1 +1 @@
-const Value = 1
+const Broken = 1
""")
            cast(dict[str, Path], prepared.manifest.patches)["mutant"] = prepared.manifest.directory / "mutant.patch"

            result = evaluate_submission(prepared, prepared.root, [], self.passing_runner)

        self.assertFalse(result["pass"])
        self.assertIn("mutant_patch_conflict:mutant", result["failing_criteria"])

    def test_workspace_evaluation_reports_intended_behavioral_red_and_reference_green(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(Path(temporary))

            def content_runner(root, command, env, timeout, network_isolated):
                passed = "Value = 2" in (root / "main.go").read_text()
                return {"returncode": 0 if passed else 1, "stdout": "", "stderr": "", "timed_out": False}
            start = evaluate_submission(prepared, prepared.root, [], content_runner)
            (prepared.root / "main.go").write_text("const Value = 2\n")
            reference = evaluate_submission(prepared, prepared.root, [], content_runner)

        self.assertFalse(start["pass"])
        self.assertIn("behavioral_test_failed", start["failing_criteria"])
        self.assertIn("no_submission_diff", start["failing_criteria"])
        self.assertTrue(reference["pass"], reference)

    def test_test_generation_requires_tests_pass_correct_and_fail_mutant(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(
                Path(temporary),
                category="unit-test-generation",
                acceptance={
                    "kind": "test-generation",
                    "expected_start_failure": "test_generation_no_diff",
                    "require_diff": True,
                },
            )
            (prepared.manifest.directory / "mutant.patch").write_text("""diff --git a/main.go b/main.go
--- a/main.go
+++ b/main.go
@@ -1 +1 @@
-const Value = 1
+const Broken = 1
""")
            cast(dict[str, Path], prepared.manifest.patches)["mutant"] = prepared.manifest.directory / "mutant.patch"

            start = evaluate_submission(prepared, prepared.root, [], self.passing_runner)
            (prepared.root / "main_test.go").write_text("test Value\n")
            def mutant_runner(root, command, env, timeout, network_isolated):
                return {"returncode": 1 if "Broken" in (root / "main.go").read_text() else 0,
                        "stdout": "", "stderr": "", "timed_out": False}
            reference = evaluate_submission(prepared, prepared.root, [], mutant_runner)

        self.assertFalse(start["pass"])
        self.assertIn("test_generation_no_diff", start["failing_criteria"])
        self.assertTrue(reference["pass"], reference)

    def test_test_generation_requires_every_declared_mutant_to_fail(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(
                Path(temporary),
                category="unit-test-generation",
                acceptance={
                    "kind": "test-generation",
                    "expected_start_failure": "test_generation_no_diff",
                    "require_diff": True,
                    "required_mutants": ["mutant", "mutant-zero"],
                },
            )
            (prepared.root / "main_test.go").write_text("test Value\n")
            patches = {
                "mutant": """diff --git a/main.go b/main.go
--- a/main.go
+++ b/main.go
@@ -1 +1 @@
-const Value = 1
+const Broken = 1
""",
                "mutant-zero": """diff --git a/main.go b/main.go
--- a/main.go
+++ b/main.go
@@ -1 +1 @@
-const Value = 1
+const ZeroBroken = 1
""",
            }
            for name, content in patches.items():
                path = prepared.manifest.directory / f"{name}.patch"
                path.write_text(content)
                cast(dict[str, Path], prepared.manifest.patches)[name] = path

            def partial_runner(root, command, env, timeout, network_isolated):
                text = (root / "main.go").read_text()
                return {"returncode": 1 if text == "const Broken = 1\n" else 0, "stdout": "", "stderr": "", "timed_out": False}

            result = evaluate_submission(prepared, prepared.root, [], partial_runner)

        self.assertFalse(result["pass"])
        self.assertIn("mutant_survived:mutant-zero", result["failing_criteria"])

    def test_mutant_timeout_is_inconclusive_not_detected(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(
                Path(temporary),
                category="unit-test-generation",
                acceptance={
                    "kind": "test-generation",
                    "expected_start_failure": "test_generation_no_diff",
                    "require_diff": True,
                },
            )
            (prepared.root / "main_test.go").write_text("test Value\n")
            (prepared.manifest.directory / "mutant.patch").write_text("""diff --git a/main.go b/main.go
--- a/main.go
+++ b/main.go
@@ -1 +1 @@
-const Value = 1
+const Broken = 1
""")
            cast(dict[str, Path], prepared.manifest.patches)["mutant"] = prepared.manifest.directory / "mutant.patch"

            def timeout_runner(root, command, env, timeout, network_isolated):
                timed_out = "Broken" in (root / "main.go").read_text()
                return {"returncode": None if timed_out else 0, "stdout": "", "stderr": "", "timed_out": timed_out}

            result = evaluate_submission(prepared, prepared.root, [], timeout_runner)

        self.assertFalse(result["pass"])
        self.assertIn("mutant_inconclusive:mutant", result["failing_criteria"])

    def test_review_uses_structured_findings_without_requiring_code_diff(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(
                Path(temporary),
                category="code-review",
                acceptance={
                    "kind": "review",
                    "expected_start_failure": "review_submission_missing",
                    "require_diff": False,
                    "known_findings": [
                        {"id": "CFG-1", "path": "main.go", "line": 1},
                    ],
                    "max_extra_findings": 0,
                },
            )
            (prepared.root / "review.json").write_text(json.dumps({
                "schema_version": 1,
                "findings": [{"id": "CFG-1", "path": "main.go", "line": 1, "why": "Default is missing."}],
            }))

            review = evaluate_submission(prepared, prepared.root, [], self.passing_runner)
            review_data = json.loads((prepared.root / "review.json").read_text())
            review_data["findings"].append({"id": "NOPE", "path": "x.go", "line": 9, "why": "Invented."})
            (prepared.root / "review.json").write_text(json.dumps(review_data))
            bad = evaluate_submission(prepared, prepared.root, [], self.passing_runner)

        self.assertTrue(review["pass"], review)
        self.assertFalse(bad["pass"])
        self.assertIn("unexpected_review_finding", bad["failing_criteria"])

    def test_review_accepts_declared_equivalent_location(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(
                Path(temporary),
                category="code-review",
                acceptance={
                    "kind": "review",
                    "expected_start_failure": "review_submission_missing",
                    "require_diff": False,
                    "known_findings": [
                        {
                            "id": "CFG-2",
                            "path": "loader.go",
                            "line": 25,
                            "alternatives": [{"path": "loader.go", "line": 252}],
                        },
                    ],
                    "max_extra_findings": 0,
                },
            )
            (prepared.root / "review.json").write_text(json.dumps({
                "schema_version": 1,
                "findings": [{
                    "id": "CFG-2", "path": "loader.go", "line": 252,
                    "why": "The explicit port reaches the listener only in web mode.",
                }],
            }))

            review = evaluate_submission(prepared, prepared.root, [], self.passing_runner)

        self.assertTrue(review["pass"], review)

    def test_review_rejects_extra_finding_fields(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(
                Path(temporary),
                category="code-review",
                acceptance={
                    "kind": "review",
                    "expected_start_failure": "review_submission_missing",
                    "require_diff": False,
                    "known_findings": [
                        {"id": "CFG-1", "path": "main.go", "line": 1},
                    ],
                    "max_extra_findings": 0,
                },
            )
            (prepared.root / "review.json").write_text(json.dumps({
                "schema_version": 1,
                "findings": [{
                    "id": "CFG-1", "path": "main.go", "line": 1,
                    "why": "Default is missing.", "severity": "high",
                }],
            }))

            review = evaluate_submission(prepared, prepared.root, [], self.passing_runner)

        self.assertFalse(review["pass"])
        self.assertIn("review_submission_invalid", review["failing_criteria"])

    def test_refactor_requires_named_structural_check_as_well_as_tests(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(
                Path(temporary),
                category="behavior-preserving-refactor",
                acceptance={
                    "kind": "workspace",
                    "expected_start_failure": "structural_check_failed",
                    "require_diff": True,
                    "structural_commands": [["python3", "check_cents_fields.py"]],
                },
            )
            (prepared.root / "main.go").write_text("const Value = 2\n")
            def structural_runner(root, command, env, timeout, network_isolated):
                return {
                    "returncode": 3 if command[0] == "python3" else 0,
                    "stdout": "", "stderr": "wrong shape", "timed_out": False,
                }

            result = evaluate_submission(prepared, prepared.root, [], structural_runner)

        self.assertFalse(result["pass"])
        self.assertIn("structural_check_failed", result["failing_criteria"])

    def test_plan_following_checks_each_named_step(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(
                Path(temporary),
                category="plan-following",
                acceptance={
                    "kind": "workspace",
                    "expected_start_failure": "plan_step_failed",
                    "require_diff": True,
                    "plan_steps": [
                        {"name": "resolver shape", "command": ["go", "test", "./internal/resolver"]},
                        {"name": "client shape", "command": ["go", "test", "./internal/client"]},
                    ],
                },
            )
            (prepared.root / "main.go").write_text("const Value = 2\n")
            def plan_runner(root, command, env, timeout, network_isolated):
                return {
                    "returncode": 1 if command[-1].endswith("client") else 0,
                    "stdout": "", "stderr": "", "timed_out": False,
                }

            result = evaluate_submission(prepared, prepared.root, [], plan_runner)

        self.assertFalse(result["pass"])
        self.assertIn("plan_step_failed", result["failing_criteria"])
        self.assertEqual([step["name"] for step in result["category"]["plan_steps"]], ["resolver shape", "client shape"])

    def test_review_matches_observable_findings_without_private_ids(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(
                Path(temporary),
                category="code-review",
                acceptance={
                    "kind": "review",
                    "expected_start_failure": "review_submission_missing",
                    "require_diff": False,
                    "known_findings": [{"id": "PRIVATE-1", "path": "main.go", "line": 1}],
                    "max_extra_findings": 0,
                },
            )
            (prepared.root / "review.json").write_text(json.dumps({
                "schema_version": 1,
                "findings": [{"id": "model-chosen-name", "path": "main.go", "line": 1, "why": "Default is wrong."}],
            }))

            result = evaluate_submission(prepared, prepared.root, [], self.passing_runner)

        self.assertTrue(result["pass"], result)

    def test_recovery_requires_exact_failed_then_successful_tool_call(self):
        with tempfile.TemporaryDirectory() as temporary:
            prepared = self.prepared(
                Path(temporary),
                category="tool-call-recovery",
                acceptance={
                    "kind": "workspace",
                    "expected_start_failure": "missing_recovery_sequence",
                    "require_diff": True,
                    "recovery_command": "./tools/flaky-test.sh",
                },
            )
            (prepared.root / "main.go").write_text("const Value = 2\n")
            events = [
                {"call_id": "1", "tool": "bash", "command": "./tools/flaky-test.sh", "is_error": True},
                {"call_id": "2", "tool": "bash", "command": "./tools/flaky-test.sh", "is_error": False},
            ]

            recovered = evaluate_submission(prepared, prepared.root, events, self.passing_runner)
            incomplete = evaluate_submission(prepared, prepared.root, events[:1], self.passing_runner)

        self.assertTrue(recovered["pass"], recovered)
        self.assertFalse(incomplete["pass"])
        self.assertIn("missing_recovery_sequence", incomplete["failing_criteria"])


class ValidatorTests(unittest.TestCase):
    def test_discovers_one_selected_task_and_rejects_unknown_slug(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ("alpha", "beta"):
                task = root / "evals" / "tasks" / "real" / name
                task.mkdir(parents=True)
                (task / "task.json").write_text("{}")

            selected = discover_real_tasks(root, "beta")

            self.assertEqual([path.parent.name for path in selected], ["beta"])
            with self.assertRaisesRegex(ValueError, "unknown task"):
                discover_real_tasks(root, "missing")

    def test_validator_records_environment_override_as_effective_source_url(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["source"]["url_env"] = "LOCALGAUGE_TEST_SOURCE_URL"
        override = "https://github.com/example/override.git"
        prepared = mock.Mock(root=Path("/tmp/prepared-real-task"))
        start = {"pass": False, "failing_criteria": ["behavioral_test_failed"]}
        reference = {"pass": True, "failing_criteria": []}
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.dict(os.environ, {"LOCALGAUGE_TEST_SOURCE_URL": override}), \
             mock.patch("evals.validate_real_tasks.prepare_real_attempt", return_value=prepared), \
             mock.patch("evals.validate_real_tasks.prefetch_go_modules"), \
             mock.patch("evals.validate_real_tasks.make_offline_verification_runner", return_value=mock.Mock()), \
             mock.patch("evals.validate_real_tasks.evaluate_submission", side_effect=[start, reference]), \
             mock.patch("evals.validate_real_tasks.shutil.copytree"), \
             mock.patch("evals.validate_real_tasks._apply_patch"):
            row = validate_manifest(
                write_manifest(Path(temporary) / "task", document),
                Path(temporary) / "cache",
                cache_only=False,
            )

        self.assertEqual(row["source"]["url"], override)

    def test_validator_redacts_credentials_from_effective_source_url(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["source"]["url_env"] = "LOCALGAUGE_TEST_SOURCE_URL"
        prepared = mock.Mock(root=Path("/tmp/prepared-real-task"))
        start = {"pass": False, "failing_criteria": ["behavioral_test_failed"]}
        reference = {"pass": True, "failing_criteria": []}
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.dict(os.environ, {"LOCALGAUGE_TEST_SOURCE_URL": "https://user:password@example.test/source.git"}), \
             mock.patch("evals.validate_real_tasks.prepare_real_attempt", return_value=prepared), \
             mock.patch("evals.validate_real_tasks.prefetch_go_modules"), \
             mock.patch("evals.validate_real_tasks.make_offline_verification_runner", return_value=mock.Mock()), \
             mock.patch("evals.validate_real_tasks.evaluate_submission", side_effect=[start, reference]), \
             mock.patch("evals.validate_real_tasks.shutil.copytree"), \
             mock.patch("evals.validate_real_tasks._apply_patch"):
            row = validate_manifest(
                write_manifest(Path(temporary) / "task", document),
                Path(temporary) / "cache",
                cache_only=False,
            )

        self.assertEqual(row["source"]["url"], "https://example.test/source.git")

    def test_validator_marks_when_cache_only_uses_a_different_source_checkout(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["source"]["url_env"] = "LOCALGAUGE_TEST_SOURCE_URL"
        start = {"pass": False, "failing_criteria": ["behavioral_test_failed"]}
        reference = {"pass": True, "failing_criteria": []}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cache = root / "cache"
            (cache / "go-mod").mkdir(parents=True)
            fallback = (cache / "sources" / "override-cache").resolve()
            prepared = mock.Mock(
                root=Path("/tmp/prepared-real-task"),
                cache_paths={"source": fallback},
            )
            with mock.patch.dict(
                os.environ,
                {"LOCALGAUGE_TEST_SOURCE_URL": "https://user:password@example.test/source.git"},
            ), \
                 mock.patch("evals.validate_real_tasks.prepare_real_attempt", return_value=prepared), \
                 mock.patch("evals.validate_real_tasks.make_offline_verification_runner", return_value=mock.Mock()), \
                 mock.patch("evals.validate_real_tasks.evaluate_submission", side_effect=[start, reference]), \
                 mock.patch("evals.validate_real_tasks.shutil.copytree"), \
                 mock.patch("evals.validate_real_tasks._apply_patch"):
                row = validate_manifest(
                    write_manifest(root / "task", document),
                    cache,
                    cache_only=True,
                )

        self.assertEqual(row["source"]["url"], "<cached source checkout>")
        self.assertEqual(row["source"]["configured_url"], "https://example.test/source.git")

    def test_validator_isolates_writable_state_between_phases(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["runtime"]["solver_commands"] = [["solver-check"]]
        document["patches"].update({"equivalent-a": "reference.patch", "equivalent-b": "reference.patch"})
        document["validation_variants"] = {"equivalent-a": [], "equivalent-b": []}
        visited = []

        def new_runner(*args):
            state = set()

            def run(root, command, *args):
                self.assertFalse(state, f"{root.name} inherited writable state from {state}")
                state.add(root.name)
                visited.append(root.name)
                return {"returncode": 0}

            return run

        def evaluate(prepared, root, events, runner):
            runner(root, ["hidden-check"])
            passed = root != prepared.root
            return {"pass": passed, "failing_criteria": [] if passed else ["behavioral_test_failed"]}

        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch("evals.validate_real_tasks.prepare_real_attempt", return_value=mock.Mock(root=Path(temporary) / "start")), \
             mock.patch("evals.validate_real_tasks.prefetch_go_modules"), \
             mock.patch("evals.validate_real_tasks.make_offline_verification_runner", side_effect=new_runner), \
             mock.patch("evals.validate_real_tasks.make_solver_feedback_runner", side_effect=new_runner), \
             mock.patch("evals.validate_real_tasks.evaluate_submission", side_effect=evaluate), \
             mock.patch("evals.validate_real_tasks.shutil.copytree"), \
             mock.patch("evals.validate_real_tasks._apply_patch"):
            row = validate_manifest(
                write_manifest(Path(temporary) / "task", document), Path(temporary) / "cache", cache_only=False,
            )

        self.assertTrue(row["valid"])
        self.assertEqual(visited, [
            "start", "reference", "reference-feedback", "variant-0", "variant-0-feedback", "variant-1", "variant-1-feedback",
        ])

    def test_validator_rejects_variants_with_recovery_probe(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["acceptance"]["recovery_command"] = "./tools/fail-once.sh"
        document["patches"]["equivalent"] = "reference.patch"
        document["validation_variants"] = {"equivalent": []}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaisesRegex(ValueError, "recovery_command cannot be combined with validation_variants"):
                validate_manifest(write_manifest(root / "task", document), root / "unused-cache", cache_only=True)
            self.assertFalse((root / "unused-cache").exists())

    def test_validation_row_requires_exact_expected_red_and_reference_green(self):
        good = validation_row(
            "sample",
            "small-bugfix",
            {"pass": False, "failing_criteria": ["behavioral_test_failed", "no_submission_diff"]},
            {"pass": True, "failing_criteria": []},
            "behavioral_test_failed",
        )
        bad = validation_row(
            "sample",
            "small-bugfix",
            {"pass": False, "failing_criteria": ["no_submission_diff"]},
            {"pass": True, "failing_criteria": []},
            "behavioral_test_failed",
        )

        self.assertTrue(good["valid"])
        self.assertTrue(good["start"]["expected_red_observed"])
        self.assertFalse(bad["valid"])
        self.assertFalse(bad["start"]["expected_red_observed"])

    def run_hidden_python_checker(self, task_slug: str, checker_path: str, files: dict[str, str]) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for relative, text in files.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            patch = Path(__file__).resolve().parents[1] / "evals" / "tasks" / "real" / task_slug / "hidden.patch"
            checker = root / checker_path
            checker.parent.mkdir(parents=True, exist_ok=True)
            checker.write_text(added_patch_file(patch, checker_path))
            return subprocess.run(
                ["/usr/bin/python3", checker_path],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
            )

    def test_solver_feedback_runs_all_visible_commands_without_hidden_overlay(self):
        document = json.loads(json.dumps(VALID_MANIFEST))
        document["runtime"]["solver_commands"] = [["first"], ["second"]]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = RealTaskManifest.load(write_manifest(root / "manifest", document))
            reference = root / "reference"
            reference.mkdir()
            (reference / "test.go").write_text("solver version")
            seen = []

            def runner(workspace, command, env, timeout, isolated):
                self.assertTrue(isolated)
                self.assertNotEqual(workspace, reference)
                self.assertEqual((workspace / "test.go").read_text(), "solver version")
                seen.append(command)
                return {"returncode": 1 if command == ("second",) else 0}

            feedback = _solver_feedback(manifest, reference, runner)

        self.assertFalse(feedback["pass"])
        self.assertEqual(seen, [("first",), ("second",)])

    def test_migration_checker_rejects_reformatted_index_operations(self):
        completed = self.run_hidden_python_checker(
            "recover-migration-index",
            "checks/check_migration_index.py",
            {
                "internal/adapters/storage/postgres/migrations/000003_supabase_security_and_perf_fixes.up.sql": "CREATE INDEX\n IF NOT EXISTS idx_campaign_purchases_dh_push_status ON cards(x);\n",
                "internal/adapters/storage/postgres/migrations/000003_supabase_security_and_perf_fixes.down.sql": "DROP INDEX\n IF EXISTS public.idx_campaign_purchases_dh_push_status;\n",
            },
        )

        self.assertNotEqual(completed.returncode, 0)

    def test_migration_checker_rejects_quoted_index_operations(self):
        completed = self.run_hidden_python_checker(
            "recover-migration-index",
            "checks/check_migration_index.py",
            {
                "internal/adapters/storage/postgres/migrations/000003_supabase_security_and_perf_fixes.up.sql": 'CREATE INDEX IF NOT EXISTS "idx_campaign_purchases_dh_push_status" ON cards(x);\n',
                "internal/adapters/storage/postgres/migrations/000003_supabase_security_and_perf_fixes.down.sql": 'DROP INDEX IF EXISTS "idx_campaign_purchases_dh_push_status";\n',
            },
        )

        self.assertNotEqual(completed.returncode, 0)

    def test_cents_checker_rejects_comment_only_field_names(self):
        completed = self.run_hidden_python_checker(
            "refactor-sell-sheet-cents",
            "checks/check_cents_fields.py",
            {
                "internal/domain/inventory/analytics_types.go": """// TargetSellPriceCents MinimumAcceptPriceCents TotalCostBasisCents
// TotalExpectedRevenueCents TotalProjectedProfitCents
// json tags: targetSellPrice minimumAcceptPrice totalCostBasis totalExpectedRevenue totalProjectedProfit
type SellSheetItem struct {
    TargetSellPrice    int `json:"targetSellPrice"`
    MinimumAcceptPrice    int `json:"minimumAcceptPrice"`
}
type SellSheetTotals struct {
    TotalExpectedRevenue     int `json:"totalExpectedRevenue"`
}
""",
                "internal/domain/export/service_sell_sheet.go": "// item.TargetSellPriceCents\n",
                "web/src/types/campaigns/market.ts": "export interface X { targetSellPrice: number; minimumAcceptPrice: number; totalCostBasis: number; totalExpectedRevenue: number; totalProjectedProfit: number }\n",
            },
        )

        self.assertNotEqual(completed.returncode, 0)

    def test_shared_helper_checker_rejects_comment_only_and_obfuscated_declarations(self):
        completed = self.run_hidden_python_checker(
            "refactor-shared-helpers",
            "checks/check_shared_helpers.py",
            {
                "internal/adapters/clients/dhprice/batch_adapter.go": """// mathutil.ToCentsInt
func /* local */ dollarsToCents(x float64) int { return 0 }
""",
                "internal/adapters/httpserver/handlers/pricing_api.go": """// mathutil.ToDollarsInt
func /* local */ centsToDollars(x int) float64 { return 0 }
""",
                "internal/domain/inventory/import_parsing.go": "// cardutil.GradePattern\n",
                "internal/domain/inventory/import_types.go": "// cardutil.GradePattern\n",
                "internal/platform/cardutil/normalize.go": "// const GradePattern = `x`\n",
                "internal/domain/mathutil/mathutil.go": "// func ToDollarsInt(x int) float64 { return 0 }\n",
            },
        )

        self.assertNotEqual(completed.returncode, 0)

    def test_records_exact_cached_go_module_versions(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary)
            first = cache / "cache" / "download" / "github.com" / "example" / "lib" / "@v" / "v1.2.3.mod"
            second = cache / "cache" / "download" / "github.com" / "example" / "other" / "@v" / "v4.0.0.mod"
            first.parent.mkdir(parents=True)
            second.parent.mkdir(parents=True)
            first.write_text("module github.com/example/lib\n")
            second.write_text("module github.com/example/other\n")

            modules = cached_go_modules(cache)

        self.assertEqual(modules, ["github.com/example/lib@v1.2.3", "github.com/example/other@v4.0.0"])

    def test_inconclusive_start_does_not_satisfy_expected_red(self):
        row = validation_row(
            "sample",
            "small-bugfix",
            {"pass": False, "failing_criteria": ["behavioral_test_failed", "behavioral_test_inconclusive"]},
            {"pass": True, "failing_criteria": []},
            "behavioral_test_failed",
        )

        self.assertFalse(row["valid"])
        self.assertFalse(row["start"]["expected_red_observed"])

    def test_validator_subprocess_always_prints_a_json_summary(self):
        with tempfile.TemporaryDirectory() as temporary:
            completed = subprocess.run(
                [
                    __import__("sys").executable,
                    "-m", "evals.validate_real_tasks",
                    "--repo-root", temporary,
                    "--cache-dir", str(Path(temporary) / "cache"),
                ],
                text=True,
                capture_output=True,
                cwd=Path(__file__).resolve().parents[1],
                check=False,
            )

        self.assertEqual(completed.returncode, 2)
        summary = json.loads(completed.stdout)
        self.assertFalse(summary["pass"])
        self.assertIn("no real tasks", summary["error"])

    def test_cli_turns_type_and_key_errors_into_json_errors(self):
        args = ["validate_real_tasks", "--repo-root", "/tmp/example", "--cache-dir", "/tmp/cache"]
        for error in (TypeError("bad manifest"), KeyError("command")):
            with self.subTest(error=type(error).__name__), \
                 mock.patch("evals.validate_real_tasks.discover_real_tasks", return_value=[Path("task.json")]), \
                 mock.patch("evals.validate_real_tasks.validate_manifests", side_effect=error), \
                 mock.patch("sys.argv", args), \
                 mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                status = main()
                document = json.loads(output.getvalue())

            self.assertEqual(status, 2)
            self.assertFalse(document["pass"])
            self.assertIn(type(error).__name__, document["error"])

    def test_cli_passes_cache_only_and_selected_task_to_validator(self):
        observed = {}
        args = [
            "validate_real_tasks",
            "--repo-root", "/tmp/example",
            "--cache-dir", "/tmp/cache",
            "--task", "sample",
            "--cache-only",
            "--check-solver-feedback",
        ]

        def fake_validate(manifests, cache_dir, cache_only, *, check_solver_feedback):
            observed.update(manifests=manifests, cache_dir=cache_dir, cache_only=cache_only,
                            check_solver_feedback=check_solver_feedback)
            return {"pass": True, "tasks": [], "cache_only": cache_only}

        with mock.patch("evals.validate_real_tasks.discover_real_tasks", return_value=[Path("sample/task.json")]), \
             mock.patch("evals.validate_real_tasks.validate_manifests", side_effect=fake_validate), \
             mock.patch("sys.argv", args), \
             mock.patch("sys.stdout", new_callable=io.StringIO) as output:
            status = main()

        self.assertEqual(status, 0)
        self.assertTrue(observed["cache_only"])
        self.assertTrue(observed["check_solver_feedback"])
        self.assertEqual(observed["cache_dir"], Path("/tmp/cache"))
        self.assertTrue(json.loads(output.getvalue())["pass"])


@unittest.skipUnless(
    os.environ.get("MODEL_REAL_TASK_CACHE"),
    "set MODEL_REAL_TASK_CACHE to a prefetched real-task cache for offline corpus checks",
)
@unittest.skipUnless(shutil.which("git") and shutil.which("bwrap") and shutil.which("go"), "Git, bwrap and Go are required")
class CorpusIntegrationTests(unittest.TestCase):
    def test_all_prefetched_tasks_are_red_then_green_without_node_or_pi(self):
        repo_root = Path(__file__).resolve().parents[1]
        manifests = discover_real_tasks(repo_root)
        real_which = shutil.which

        def offline_tools_only(name: str):
            if name in {"node", "npm", "npx"}:
                return None
            return real_which(name)

        with mock.patch("evals.sandbox.shutil.which", side_effect=offline_tools_only):
            result = validate_manifests(
                manifests,
                Path(os.environ["MODEL_REAL_TASK_CACHE"]),
                cache_only=True,
                check_solver_feedback=True,
            )

        self.assertTrue(result["pass"], json.dumps(result, indent=2))
        self.assertEqual(result["task_count"], len(manifests))
        self.assertTrue(all(row["start"]["expected_red_observed"] for row in result["tasks"]))
        self.assertTrue(all(row["reference"]["pass"] for row in result["tasks"]))
        rows = {row["name"]: row for row in result["tasks"]}
        recovery = rows["recover-migration-index"]
        self.assertEqual(recovery["reference"]["solver_feedback"], {"pass": True, "commands": []})
        self.assertIn("missing_recovery_sequence", recovery["start"]["failing_criteria"])
        for slug in ("ci-paths-filter", "plan-dh-cert-resolution"):
            row = rows[slug]
            self.assertTrue(row["reference"]["solver_feedback"]["pass"])
            variants = row["variants"].values()
            self.assertTrue(all(variant["valid"] for variant in variants))
            self.assertTrue(any(variant["result"]["pass"] for variant in variants))
            self.assertTrue(any(not variant["result"]["pass"] for variant in variants))


@unittest.skipUnless(shutil.which("bwrap") and shutil.which("go"), "bwrap and Go are required")
class OfflineRunnerTests(unittest.TestCase):
    def test_runner_reuses_one_sandbox_state_for_build_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task = root / "task"
            cache = root / "cache"
            state = root / "state"
            task.mkdir(); cache.mkdir(); state.mkdir()
            go_version = subprocess.run(
                ["go", "env", "GOVERSION"], text=True, capture_output=True, check=True
            ).stdout.strip().removeprefix("go")
            (task / "go.mod").write_text(f"module example.test/offline\n\ngo {go_version}\n")
            (task / "value_test.go").write_text("package offline\n\nimport \"testing\"\n\nfunc TestValue(t *testing.T) {}\n")
            runner = make_offline_verification_runner(cache, state)

            first = runner(task, ("go", "test", "./..."), {}, 30, True)
            second = runner(task, ("go", "test", "./..."), {}, 30, True)

            self.assertEqual(first["returncode"], 0, first["stderr"])
            self.assertEqual(second["returncode"], 0, second["stderr"])
            self.assertEqual(len(list(state.glob("verification-*"))), 1)

    def test_runner_uses_offline_sandbox_without_node_or_pi(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task = root / "task"
            cache = root / "cache"
            state = root / "state"
            task.mkdir()
            cache.mkdir()
            state.mkdir()
            go_version = subprocess.run(
                ["go", "env", "GOVERSION"], text=True, capture_output=True, check=True
            ).stdout.strip().removeprefix("go")
            (task / "go.mod").write_text(f"module example.test/offline\n\ngo {go_version}\n")
            (task / "value_test.go").write_text("package offline\n\nimport \"testing\"\n\nfunc TestValue(t *testing.T) {}\n")
            runner = make_offline_verification_runner(cache, state)

            result = runner(task, ("go", "test", "./..."), {}, 30, True)

        self.assertEqual(result["returncode"], 0, result["stderr"])
        self.assertFalse(result["timed_out"])


class SourceCheckoutTests(unittest.TestCase):
    def test_clone_timeout_raises_clear_error_and_leaves_no_folder(self):
        url = "https://github.com/example/demo.git"
        with tempfile.TemporaryDirectory() as temporary:
            source_cache = Path(temporary)
            name = hashlib.sha256(url.encode()).hexdigest()[:20]
            checkout = source_cache / "sources" / name

            def fake_run(command, **kwargs):
                Path(command[-1]).mkdir(parents=True)
                raise subprocess.TimeoutExpired(command, SOURCE_DOWNLOAD_TIMEOUT_SECONDS)

            with mock.patch("evals.real_tasks.subprocess.run", side_effect=fake_run):
                with self.assertRaises(RuntimeError) as caught:
                    _ensure_source_checkout(url, source_cache)

            message = str(caught.exception)
            self.assertIn("clone", message)
            self.assertIn(str(SOURCE_DOWNLOAD_TIMEOUT_SECONDS), message)
            self.assertIn(url, message)
            self.assertIsInstance(caught.exception.__cause__, subprocess.TimeoutExpired)
            self.assertFalse(checkout.exists())

            with mock.patch("evals.real_tasks.subprocess.run", return_value=mock.Mock()) as run:
                _ensure_source_checkout(url, source_cache)

            commands = [call.args[0] for call in run.call_args_list]
            self.assertTrue(any(command[:2] == ["git", "clone"] for command in commands))

    def test_fetch_timeout_raises_clear_error_and_keeps_folder(self):
        url = "https://github.com/example/demo.git"
        with tempfile.TemporaryDirectory() as temporary:
            source_cache = Path(temporary)
            name = hashlib.sha256(url.encode()).hexdigest()[:20]
            checkout = source_cache / "sources" / name
            checkout.mkdir(parents=True)

            with mock.patch(
                "evals.real_tasks.subprocess.run",
                side_effect=subprocess.TimeoutExpired(["git"], SOURCE_DOWNLOAD_TIMEOUT_SECONDS),
            ):
                with self.assertRaises(RuntimeError) as caught:
                    _ensure_source_checkout(url, source_cache)

            message = str(caught.exception)
            self.assertIn("fetch", message)
            self.assertIn(str(SOURCE_DOWNLOAD_TIMEOUT_SECONDS), message)
            self.assertIn(url, message)
            self.assertIsInstance(caught.exception.__cause__, subprocess.TimeoutExpired)
            self.assertTrue(checkout.exists())

    def test_both_download_calls_pass_the_timeout_limit(self):
        url = "https://github.com/example/demo.git"
        with tempfile.TemporaryDirectory() as temporary:
            source_cache = Path(temporary)
            with mock.patch("evals.real_tasks.subprocess.run", return_value=mock.Mock()) as run:
                _ensure_source_checkout(url, source_cache)
            self.assertEqual(run.call_args.kwargs.get("timeout"), SOURCE_DOWNLOAD_TIMEOUT_SECONDS)

        with tempfile.TemporaryDirectory() as temporary:
            source_cache = Path(temporary)
            name = hashlib.sha256(url.encode()).hexdigest()[:20]
            checkout = source_cache / "sources" / name
            checkout.mkdir(parents=True)
            with mock.patch("evals.real_tasks.subprocess.run", return_value=mock.Mock()) as run:
                _ensure_source_checkout(url, source_cache)
            self.assertEqual(run.call_args.kwargs.get("timeout"), SOURCE_DOWNLOAD_TIMEOUT_SECONDS)


if __name__ == "__main__":
    unittest.main()
