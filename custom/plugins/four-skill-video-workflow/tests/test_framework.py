import json
import hashlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tiktok_remix.framework import (
    init_job, inspect_job, job_format, job_layout, validate_job,
)
from tiktok_remix.workflow import status as workflow_status


class FrameworkTests(unittest.TestCase):
    def _legacy_job(self, root: Path) -> Path:
        job = root / "legacy_job"
        job.mkdir()
        for name in ("materials", "scripts", "audio", "templates", "render"):
            (job / name).mkdir()
        (job / "job.json").write_text('{"job_id":"legacy_job"}\n', encoding="utf-8")
        (job / "product.md").write_text("# legacy\n", encoding="utf-8")
        (job / "materials" / "materials.json").write_text('{"clips": []}\n', encoding="utf-8")
        (job / "scripts" / "script.json").write_text('{"approved": true}\n', encoding="utf-8")
        (job / "audio" / "timings.json").write_text('{"segments": []}\n', encoding="utf-8")
        (job / "render" / "timeline.roughcut.json").write_text('{"version": "roughcut"}\n', encoding="utf-8")
        (job / "render" / "timeline.packaged.json").write_text('{"version": "packaged"}\n', encoding="utf-8")
        return job

    @staticmethod
    def _file_hashes(root: Path) -> dict[str, str]:
        return {
            path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(root.rglob("*")) if path.is_file()
        }

    def test_legacy_inspect_and_status_are_read_only_and_report_unavailable_fields(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            legacy = self._legacy_job(Path(temp_dir))
            before = self._file_hashes(legacy)

            self.assertEqual(validate_job(legacy), [])
            inspected = inspect_job(legacy)
            status = workflow_status(legacy)
            cli = subprocess.run(
                [sys.executable, "-m", "tiktok_remix", "workflow", "inspect", str(legacy)],
                check=False, capture_output=True, text=True,
            )

            self.assertEqual(inspected["format"], "legacy")
            self.assertEqual(inspected["status"], "needs_migration")
            self.assertEqual(inspected["current_stage"], "unavailable")
            self.assertEqual(inspected["checkpoint"], "unavailable")
            self.assertEqual(inspected["approval"], "unavailable")
            self.assertEqual(inspected["blocker"], "legacy_job_requires_migration")
            self.assertEqual(inspected["evidence_paths"], [
                "materials/materials.json", "scripts/script.json", "audio/timings.json",
                "render/timeline.roughcut.json", "render/timeline.packaged.json",
            ])
            self.assertEqual(status, inspected)
            self.assertEqual(cli.returncode, 0, cli.stderr)
            self.assertEqual(json.loads(cli.stdout), inspected)
            self.assertEqual(self._file_hashes(legacy), before)

    def test_workflow_production_commands_reject_legacy_job_without_writing_state(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            legacy = self._legacy_job(Path(temp_dir))
            before = self._file_hashes(legacy)

            for command in (
                ("start", str(legacy)),
                ("resume", str(legacy)),
                ("approve", str(legacy), "--gate", "gate_01", "--decision", "approved"),
            ):
                result = subprocess.run(
                    [sys.executable, "-m", "tiktok_remix", "workflow", *command],
                    check=False, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn("workflow requires a V2 job", result.stderr)

            self.assertFalse((legacy / "state").exists())
            self.assertEqual(self._file_hashes(legacy), before)
    def test_skill_validator_accepts_each_project_skill(self):
        root = Path(__file__).parents[1]
        validator = root / "skills" / "tiktok-smart-remixer" / "scripts" / "quick_validate.py"

        for skill_dir in sorted((root / "skills").iterdir()):
            if not skill_dir.is_dir():
                continue
            with self.subTest(skill=skill_dir.name):
                result = subprocess.run(
                    [sys.executable, validator, skill_dir],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_skill_validator_rejects_missing_frontmatter_agent_and_broken_link(self):
        root = Path(__file__).parents[1]
        validator = root / "skills" / "tiktok-smart-remixer" / "scripts" / "quick_validate.py"
        source = root / "skills" / "tiktok-script-builder"

        with tempfile.TemporaryDirectory(dir=root / "skills") as temp_dir:
            skill_dir = Path(temp_dir) / "tiktok-script-builder"
            shutil.copytree(source, skill_dir)
            cases = (
                (skill_dir / "SKILL.md", "not a skill", "frontmatter"),
                (
                    skill_dir / "SKILL.md",
                    "---\n"
                    "name: tiktok-script-builder\n"
                    "name: tiktok-script-builder\n"
                    "description: Use when testing duplicate metadata.\n"
                    "---\n",
                    "duplicate frontmatter key",
                ),
                (skill_dir / "agents" / "openai.yaml", "", "openai.yaml"),
                (
                    skill_dir / "agents" / "openai.yaml",
                    "interface: false\ndisplay_name: Bad\nshort_description: Bad\ndefault_prompt: Bad\n",
                    "invalid agents/openai.yaml",
                ),
                (
                    skill_dir / "agents" / "openai.yaml",
                    "interface:\ndisplay_name: Bad\nshort_description: Bad\ndefault_prompt: Bad\n",
                    "invalid agents/openai.yaml",
                ),
                (
                    skill_dir / "agents" / "openai.yaml",
                    "interface:\n  display_name: Bad\n  display_name: Again\n  short_description: Bad\n  default_prompt: Bad\n",
                    "invalid agents/openai.yaml",
                ),
                (
                    skill_dir / "agents" / "openai.yaml",
                    'interface:\n  display_name: null\n  short_description: "Bad"\n  default_prompt: "Bad"\n',
                    "invalid agents/openai.yaml",
                ),
                (
                    skill_dir / "agents" / "openai.yaml",
                    'interface:\n  display_name: false\n  short_description: "Bad"\n  default_prompt: "Bad"\n',
                    "invalid agents/openai.yaml",
                ),
                (
                    skill_dir / "agents" / "openai.yaml",
                    'interface:\n  display_name: # comment\n  short_description: "Bad"\n  default_prompt: "Bad"\n',
                    "invalid agents/openai.yaml",
                ),
                (
                    skill_dir / "agents" / "openai.yaml",
                    'interface:\n  display_name: ""\n  short_description: "Bad"\n  default_prompt: "Bad"\n',
                    "invalid agents/openai.yaml",
                ),
                (
                    skill_dir / "agents" / "openai.yaml",
                    'interface:\n  display_name: "Bad\n  short_description: "Bad"\n  default_prompt: "Bad"\n',
                    "invalid agents/openai.yaml",
                ),
                (
                    skill_dir / "agents" / "openai.yaml",
                    'interface:\n  display_name: "Bad\\q"\n  short_description: "Bad"\n  default_prompt: "Bad"\n',
                    "invalid agents/openai.yaml",
                ),
                (
                    skill_dir / "SKILL.md",
                    (skill_dir / "SKILL.md").read_text()
                    + "\n[missing](references/missing.md)\n",
                    "missing.md",
                ),
            )
            for path, content, message in cases:
                original = path.read_text()
                try:
                    path.write_text(content)
                    result = subprocess.run(
                        [sys.executable, validator, skill_dir],
                        check=False,
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(message, result.stderr)
                finally:
                    path.write_text(original)

            agent = skill_dir / "agents" / "openai.yaml"
            original = agent.read_bytes()
            try:
                agent.write_bytes(b"\xff")
                result = subprocess.run(
                    [sys.executable, validator, skill_dir],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("invalid UTF-8", result.stderr)
            finally:
                agent.write_bytes(original)

            empty = skill_dir / "references" / "empty.bin"
            try:
                empty.write_bytes(b"")
                result = subprocess.run(
                    [sys.executable, validator, skill_dir],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("empty file", result.stderr)
            finally:
                empty.unlink(missing_ok=True)

            outside = Path(temp_dir) / "outside.md"
            escape = skill_dir / "references" / "escape.md"
            outside.write_text("outside")
            try:
                escape.symlink_to(outside)
                result = subprocess.run(
                    [sys.executable, validator, skill_dir],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("symlink escapes skill root", result.stderr)
            finally:
                escape.unlink(missing_ok=True)

    def test_data_contracts_define_required_fields(self):
        expected = {
            "materials": {"version", "clips"},
            "script": {
                "schema_version",
                "artifact_id",
                "job_id",
                "revision",
                "generated_at",
                "produced_by",
                "input_refs",
                "extensions",
                "version",
                "script_id",
                "template",
                "template_reason",
                "language",
                "target_duration_us",
                "approved",
                "segments",
            },
            "timings": {"version", "duration", "segments"},
            "timeline": {
                "version",
                "video_id",
                "seed",
                "template_id",
                "input_fingerprint",
                "canvas",
                "duration_us",
                "tracks",
                "selection_signature",
                "similarity",
            },
            "music-plan": {"version", "script_id", "brief", "variants"},
        }

        for name, required in expected.items():
            schema = json.loads(
                (
                    Path(__file__).parents[1]
                    / "schemas"
                    / f"{name}.schema.json"
                ).read_text()
            )
            self.assertEqual(set(schema["required"]), required)

    def test_init_job_creates_v2_structure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = init_job(Path(temp_dir), "product_001")

            self.assertEqual(
                {path.name for path in job_dir.iterdir()},
                {
                    "artifacts",
                    "assets",
                    "inputs",
                    "job.json",
                    "product.md",
                    "renders",
                    "reviews",
                    "state",
                    "templates",
                },
            )
            self.assertEqual(
                job_layout(job_dir),
                {
                    "inputs": job_dir / "inputs",
                    "artifacts": job_dir / "artifacts",
                    "assets": job_dir / "assets",
                    "reviews": job_dir / "reviews",
                    "state": job_dir / "state",
                    "renders": job_dir / "renders",
                },
            )
            self.assertNotIn("status", json.loads((job_dir / "job.json").read_text()))
            self.assertEqual(job_format(job_dir), "v2")
            self.assertEqual(validate_job(job_dir), [])
            for relative_path in (
                "artifacts/01_research",
                "artifacts/02_proposal",
                "artifacts/03_script",
                "artifacts/04_scene_plan",
                "artifacts/05_assets",
                "artifacts/06_edit",
                "artifacts/07_compose",
                "artifacts/08_capcut",
                "assets/materials",
                "assets/voice",
                "assets/music",
                "assets/sfx",
                "assets/captions",
                "assets/graphics",
                "reviews/gate_01",
                "reviews/gate_02",
                "reviews/gate_03",
                "reviews/gate_04",
                "reviews/gate_05",
                "reviews/gate_06",
                "state/checkpoints",
                "state/approvals",
                "state/errors",
                "state/history",
                "renders/previews",
                "renders/variants",
                "renders/final",
            ):
                self.assertTrue((job_dir / relative_path).is_dir(), relative_path)
            self.assertEqual(
                set(json.loads((job_dir / "job.json").read_text())),
                {
                    "schema_version",
                    "job_id",
                    "workflow_version",
                    "created_at",
                    "product_ref",
                    "platform",
                    "language",
                    "canvas",
                    "fps",
                    "target_duration_us",
                    "variant_count",
                    "test_mode",
                    "runtimes",
                    "templates",
                    "extensions",
                },
            )

    def test_v2_schemas_define_approved_common_contracts(self):
        root = Path(__file__).parents[1] / "schemas"
        job = json.loads((root / "job.schema.json").read_text())
        self.assertTrue(
            {
                "schema_version", "job_id", "workflow_version", "created_at",
                "product_ref", "platform", "language", "canvas", "fps",
                "target_duration_us", "variant_count", "runtimes", "templates",
                "extensions",
            }.issubset(job["required"])
        )
        self.assertEqual(
            job["$defs"]["template_references"]["required"],
            ["audio", "packaging", "capcut"],
        )

        inputs = json.loads((root / "input-manifest.schema.json").read_text())
        self.assertTrue(
            {"schema_version", "manifest_id", "job_id", "revision", "sources", "extensions"}
            .issubset(inputs["required"])
        )
        self.assertTrue(
            {
                "source_id", "kind", "original_path", "source_relative_path",
                "sha256", "size_bytes", "media_type",
            }.issubset(inputs["properties"]["sources"]["items"]["required"])
        )

        references = json.loads((root / "reference-manifest.schema.json").read_text())
        reference = references["properties"]["references"]["items"]
        self.assertEqual(reference["properties"]["production_eligible"], {"const": False})

        artifact = json.loads((root / "artifact-base.schema.json").read_text())
        self.assertNotIn("additionalProperties", artifact)
        self.assertTrue(
            {
                "schema_version", "artifact_id", "job_id", "revision", "generated_at",
                "produced_by", "input_refs", "extensions",
            }.issubset(artifact["required"])
        )

    def test_invalid_job_is_not_validated_as_v2(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            invalid = Path(temp_dir) / "invalid"
            invalid.mkdir()

            self.assertEqual(job_format(invalid), "invalid")
            self.assertEqual(validate_job(invalid), ["invalid job format"])

    def test_legacy_job_is_read_only_compatible(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            legacy = Path(temp_dir) / "legacy"
            legacy.mkdir()
            for name in ("materials", "scripts", "audio", "templates", "render"):
                (legacy / name).mkdir()
            (legacy / "job.json").write_text('{"job_id":"legacy"}')
            (legacy / "product.md").write_text("# legacy\n")

            self.assertEqual(job_format(legacy), "legacy")
            self.assertEqual(validate_job(legacy), [])

    def test_validate_job_reports_missing_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = init_job(Path(temp_dir), "product_001")
            shutil.rmtree(job_dir / "assets")

            self.assertEqual(
                validate_job(job_dir),
                [
                    "missing directory: assets",
                    "missing directory: assets/materials",
                    "missing directory: assets/voice",
                    "missing directory: assets/music",
                    "missing directory: assets/sfx",
                    "missing directory: assets/captions",
                    "missing directory: assets/graphics",
                ],
            )

    def test_validate_job_reports_missing_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = init_job(Path(temp_dir), "product_001")
            (job_dir / "product.md").unlink()

            self.assertEqual(validate_job(job_dir), ["missing file: product.md"])

    def test_cli_initializes_and_validates_job(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tiktok_remix",
                    "init",
                    temp_dir,
                    "product_001",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tiktok_remix",
                    "validate",
                    str(Path(temp_dir) / "product_001"),
                ],
                check=False,
                capture_output=True,
                text=True,
            )

            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout.strip(), "valid")


if __name__ == "__main__":
    unittest.main()
