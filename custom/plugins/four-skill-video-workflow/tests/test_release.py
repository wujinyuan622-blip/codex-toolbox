import json
import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path

from tiktok_remix.release import (
    build_marketplace_bundle,
    build_release,
    validate_marketplace_bundle,
    validate_release,
    validate_release_zip,
)


ROOT = Path(__file__).resolve().parents[1]


class ReleaseBoundaryTests(unittest.TestCase):
    def test_v1_manifest_keeps_runtime_and_excludes_local_history(self):
        manifest = json.loads(
            (ROOT / "release/v1-manifest.json").read_text(encoding="utf-8")
        )

        self.assertEqual(manifest["schema_version"], "1.0.0")
        self.assertEqual(manifest["release_id"], "linyuan-remix-v1.0.2")
        self.assertEqual(
            set(manifest["runtime_owners"]),
            {
                "tiktok-material-standardizer",
                "tiktok-script-builder",
                "tiktok-audio-builder",
                "tiktok-smart-remixer",
            },
        )
        self.assertTrue(
            all(path.startswith("skills/") for path in manifest["runtime_owners"].values())
        )
        for required in (
            "AGENTS.md",
            ".codex-plugin/plugin.json",
            "skills/**",
            "tiktok_remix/**",
            "schemas/**",
            "docs/安装与使用.md",
            "docs/版本说明.md",
            "scripts/tiktok-remix.py",
            "examples/minimal/**",
        ):
            self.assertIn(required, manifest["include"])
        for forbidden in (
            "jobs/**",
            "isolated_tests/**",
            "docs/superpowers/**",
            "docs/历史计划与规格/**",
            ".worktrees/**",
            ".tools/**",
            ".tk-agent-docs-staging/**",
            ".learnings/**",
        ):
            self.assertIn(forbidden, manifest["exclude"])
        self.assertEqual(manifest["default_delivery_mode"], "rendered_minimal")
        self.assertEqual(manifest["native_editor_mode"], "optional")

    def test_release_builder_copies_only_whitelisted_files_and_binds_hashes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "source"
            package = Path(temporary) / "package"
            (root / "skills/demo").mkdir(parents=True)
            (root / "jobs/private").mkdir(parents=True)
            (root / "skills/demo/SKILL.md").write_text("demo", encoding="utf-8")
            (root / "jobs/private/result.json").write_text("private", encoding="utf-8")
            manifest = {
                "schema_version": "1.0.0", "release_id": "test",
                "include": ["skills/**"], "exclude": ["jobs/**"],
            }
            (root / "release").mkdir()
            (root / "release/v1-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

            receipt = build_release(root, package, root / "release/v1-manifest.json")

            self.assertTrue((package / "skills/demo/SKILL.md").is_file())
            self.assertFalse((package / "jobs").exists())
            self.assertEqual(receipt["file_count"], 1)
            self.assertEqual(validate_release(package)["status"], "passed")
            (package / "skills/demo/SKILL.md").write_text(
                "/" + "Users/private/Documents/video.mp4", encoding="utf-8",
            )
            receipt["files"][0]["sha256"] = hashlib.sha256(
                (package / "skills/demo/SKILL.md").read_bytes()
            ).hexdigest()
            (package / "release-receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "private absolute path"):
                validate_release(package)

    def test_release_builder_rejects_destination_inside_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "release").mkdir()
            manifest = {"schema_version": "1.0.0", "release_id": "test", "include": [], "exclude": []}
            path = root / "release/v1-manifest.json"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "outside source"):
                build_release(root, root / "package", path)

    def test_release_docs_and_minimal_example_exist(self):
        plugin = json.loads((ROOT / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["name"], "four-skill-video-workflow")
        self.assertEqual(plugin["version"], "1.0.2")
        self.assertEqual(plugin["skills"], "./skills/")
        self.assertEqual(plugin["interface"]["displayName"], "麟源混剪 V1.0.2")
        self.assertTrue((ROOT / "docs/安装与使用.md").is_file())
        self.assertTrue((ROOT / "docs/版本说明.md").is_file())
        self.assertTrue((ROOT / "examples/minimal/README.md").is_file())

    def test_release_validator_rejects_untracked_extra_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "source"
            package = Path(temporary) / "package"
            (root / "skills/demo").mkdir(parents=True)
            (root / "skills/demo/SKILL.md").write_text("demo", encoding="utf-8")
            (root / "release").mkdir()
            manifest = {
                "schema_version": "1.0.0", "release_id": "test",
                "include": ["skills/**"], "exclude": [],
            }
            manifest_path = root / "release/v1-manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            build_release(root, package, manifest_path)
            (package / "unexpected.txt").write_text("extra", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "untracked release file"):
                validate_release(package)

    def test_marketplace_bundle_is_installable_and_zip_is_clean(self):
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "麟源混剪V1.0.2"
            archive = Path(temporary) / "麟源混剪V1.0.2.zip"

            result = build_marketplace_bundle(ROOT, destination, archive)

            self.assertEqual(result["status"], "passed")
            marketplace = json.loads(
                (destination / ".agents/plugins/marketplace.json").read_text(encoding="utf-8")
            )
            self.assertEqual(marketplace["interface"]["displayName"], "麟源混剪 V1.0.2")
            self.assertEqual(validate_marketplace_bundle(destination)["status"], "passed")
            zip_result = validate_release_zip(archive)
            self.assertEqual(zip_result["status"], "passed")
            self.assertEqual(zip_result["unsafe_entries"], [])
            self.assertGreater(zip_result["utf8_entries"], 0)
            with zipfile.ZipFile(archive) as bundle:
                self.assertTrue(any(name.endswith("scripts/tiktok-remix.py") for name in bundle.namelist()))


if __name__ == "__main__":
    unittest.main()
