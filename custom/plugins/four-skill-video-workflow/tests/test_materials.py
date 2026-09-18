import json
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tiktok_remix.materials import (
    _replacement_pools,
    approve_skill1_subgate,
    build_materials,
    build_ffmpeg_command,
    candidate_issues,
    check_materials,
    commit_research_transaction,
    create_classified_library,
    build_skill1_gate_reviews,
    normalize_segments,
    parse_probe,
    parse_scene_times,
    prepare_materials,
    package_skill1_handoff,
    render_still_contact_sheet,
    scan_materials,
    sha256_file,
    suggest_category,
    run_research_stage,
)
from tiktok_remix.framework import (
    init_job, load_job, load_skill2_inputs, validate_skill1_handoff,
)
from tiktok_remix import material_standardizer_v2 as material_standardizer
from tiktok_remix.material_standardizer_v2 import classify_asset
from tiktok_remix.state import read_checkpoint
from tiktok_remix.review import build_review
from tiktok_remix.workflow import approve as approve_workflow, start
ROOT = Path(__file__).parents[1]
CATEGORIES = {
    "Hook",
    "Problem",
    "Product",
    "Demo",
    "Result",
    "Proof",
    "Offer",
    "CTA",
}
CLIP_FIELDS = {
    "clip_id",
    "candidate_id",
    "file",
    "source_file",
    "source_start",
    "source_end",
    "category",
    "suggested_category",
    "category_confidence",
    "tags",
    "quality_score",
    "quality_issues",
    "crop_mode",
    "crop_confidence",
    "review_status",
    "duration",
    "width",
    "height",
    "fps",
    "has_audio",
    "sha256",
    "licensed",
    "status",
    "issues",
    "usage_count",
}


def make_legacy_job(root: Path, job_id: str) -> Path:
    job_dir = root / job_id
    job_dir.mkdir(parents=True)
    for name in ("materials", "scripts", "audio", "templates", "render"):
        (job_dir / name).mkdir()
    (job_dir / "job.json").write_text(json.dumps({"job_id": job_id}))
    (job_dir / "product.md").write_text(f"# {job_id}\n")
    return job_dir


class MaterialContractTests(unittest.TestCase):
    def test_runtime_lives_in_material_standardizer_skill_code_directory(self):
        runtime_path = (
            ROOT
            / "skills"
            / "tiktok-material-standardizer"
            / "code"
            / "materials.py"
        )

        self.assertTrue(runtime_path.exists())
        spec = importlib.util.spec_from_file_location(
            "material_standardizer_runtime_contract",
            runtime_path,
        )
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        self.assertEqual(module.suggest_category("洗发水-洗头/a.mov"), "Demo")
        self.assertEqual(
            module.normalize_segments(7.0, [3.0]),
            [{"start": 0.0, "end": 3.0}, {"start": 3.0, "end": 7.0}],
        )

    def test_schema_defines_required_clip_fields_and_categories(self):
        schema = json.loads(
            (ROOT / "schemas" / "materials.schema.json").read_text()
        )
        clip = schema["properties"]["clips"]["items"]

        self.assertEqual(set(clip["required"]), CLIP_FIELDS)
        self.assertEqual(set(clip["properties"]["category"]["enum"]), CATEGORIES)

    def test_v2_research_schemas_are_closed_and_include_artifact_metadata(self):
        common = {
            "schema_version",
            "artifact_id",
            "job_id",
            "revision",
            "generated_at",
            "produced_by",
            "input_refs",
            "extensions",
        }
        for name in ("preflight", "product-facts", "materials-v2"):
            schema = json.loads(
                (ROOT / "schemas" / f"{name}.schema.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertFalse(schema["additionalProperties"])
            self.assertTrue(common.issubset(schema["required"]))
        materials = json.loads(
            (ROOT / "schemas/materials-v2.schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertFalse(materials["$defs"]["candidate"]["additionalProperties"])
        candidate = materials["$defs"]["candidate"]["properties"]
        self.assertTrue({"adopted", "eligible_for_downstream", "preview_alignment"}.issubset(candidate))
        self.assertIn("adopted", candidate["selection_status"]["enum"])


class MaterialScanTests(unittest.TestCase):
    def test_category_suggestions_use_known_folder_keywords(self):
        expected = {
            "洗发水-掉发实拍/a.mov": "Problem",
            "洗发水-洗头/a.mov": "Demo",
            "洗发水-泡泡/a.mov": "Demo",
            "洗发水-好头发/a.mov": "Result",
            "洗发水-赞扬/a.mov": "Proof",
            "洗发水-医生推荐/a.mov": "Proof",
            "洗发水-存货/a.mov": "Product",
            "洗发水空瓶/a.mov": "Product",
            "洗发水-原材料/a.mov": "Product",
            "其他/a.mov": None,
        }

        for path, category in expected.items():
            with self.subTest(path=path):
                self.assertEqual(suggest_category(path), category)

    def test_scan_sorts_media_and_marks_exact_duplicates(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job_dir = root / "job"
            source_dir = root / "source"
            (job_dir / "materials").mkdir(parents=True)
            (source_dir / "B").mkdir(parents=True)
            (source_dir / "A").mkdir()
            (source_dir / "B" / "second.MP4").write_bytes(b"duplicate")
            (source_dir / "A" / "first.mov").write_bytes(b"duplicate")
            (source_dir / "A" / "third.m4v").write_bytes(b"unique")
            (source_dir / "ignored.txt").write_text("ignore")

            result = scan_materials(
                job_dir,
                source_dir,
                probe=lambda _: {
                    "duration": 3.0,
                    "width": 1080,
                    "height": 1920,
                    "fps": 30.0,
                    "has_audio": True,
                },
            )

            self.assertEqual(
                [item["source_file"] for item in result["files"]],
                ["A/first.mov", "A/third.m4v", "B/second.MP4"],
            )
            self.assertIsNone(result["files"][0]["duplicate_of"])
            self.assertEqual(
                result["files"][2]["duplicate_of"],
                "A/first.mov",
            )

    def test_scan_resets_unprepared_selection(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job_dir = root / "job"
            source_dir = root / "source"
            (job_dir / "materials").mkdir(parents=True)
            (source_dir / "洗发水-洗头").mkdir(parents=True)
            (source_dir / "其他").mkdir()
            (source_dir / "洗发水-洗头" / "short.mov").write_bytes(b"short")
            (source_dir / "其他" / "long.mov").write_bytes(b"long")

            scan_materials(
                job_dir,
                source_dir,
                probe=lambda path: {
                    "duration": 3.0 if path.name == "short.mov" else 8.0,
                    "width": 1080,
                    "height": 1920,
                    "fps": 30.0,
                    "has_audio": False,
                },
            )
            selection = json.loads(
                (job_dir / "materials" / "selection.json").read_text()
            )

            self.assertEqual(
                selection,
                {"version": "2.0", "candidates": [], "rejected": []},
            )

    def test_parse_probe_handles_rotation_and_audio(self):
        result = parse_probe(
            {
                "streams": [
                    {
                        "codec_type": "video",
                        "width": 1920,
                        "height": 1080,
                        "avg_frame_rate": "30000/1001",
                        "tags": {"rotate": "90"},
                    },
                    {"codec_type": "audio"},
                ],
                "format": {"duration": "4.25"},
            }
        )

        self.assertEqual(result["duration"], 4.25)
        self.assertEqual((result["width"], result["height"]), (1080, 1920))
        self.assertAlmostEqual(result["fps"], 29.970, places=3)
        self.assertTrue(result["has_audio"])


class MaterialResearchStageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.job = init_job(self.root, "product_001")
        self.production = self.job / "inputs" / "source_001.mov"
        self.reference = self.job / "inputs" / "reference_001.mov"
        self.production.write_bytes(b"production")
        self.reference.write_bytes(b"reference")

    def tearDown(self):
        self.temporary.cleanup()

    def write_manifest(self, video="source_001", reference="reference_001"):
        def entry(path):
            return {
                "kind": "video",
                "original_path": str(path),
                "source_relative_path": path.name,
                "sha256": sha256_file(path),
                "size_bytes": path.stat().st_size,
                "media_type": "video/quicktime",
            }

        (self.job / "inputs" / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0.0",
                    "manifest_id": "manifest_001",
                    "job_id": "product_001",
                    "revision": 1,
                    "sources": [
                        {"source_id": video, **entry(self.production)}
                    ],
                    "extensions": {},
                }
            ),
            encoding="utf-8",
        )
        (self.job / "inputs" / "references.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0.0",
                    "manifest_id": "reference_manifest_001",
                    "job_id": "product_001",
                    "revision": 1,
                    "references": [
                        {
                            "reference_id": reference,
                            **entry(self.reference),
                            "production_eligible": False,
                        }
                    ],
                    "extensions": {},
                }
            ),
            encoding="utf-8",
        )
        (self.job / "inputs" / "brief.json").write_text(
            json.dumps({
                "job_id": "product_001",
                "language": "en-US",
                "target_duration_us": 3_000_000,
                "cta": "Learn more about the product.",
                "facts": [{
                    "fact_id": "fact_001", "statement": "Pump-bottle shampoo.",
                    "source_ids": [video], "status": "verified",
                }],
                "claim_authorizations": [{
                    "claim_id": "claim_001", "claim": "Show the visible packaging.",
                    "authorized": True, "source_fact_ids": ["fact_001"],
                    "risk_labels": [],
                }],
            }), encoding="utf-8"
        )

    @staticmethod
    def fake_probe(_):
        return {
            "duration": 3.0,
            "width": 1080,
            "height": 1920,
            "fps": 30.0,
            "has_audio": True,
        }

    @staticmethod
    def fake_render(_, output, __, ___):
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"P6\n2 2\n255\n" + b"\xff\x00\x00" * 4)

    @staticmethod
    def fake_preview(_, output_dir, __, ___, ____):
        output_dir.mkdir(parents=True, exist_ok=True)
        for name in ("first.jpg", "middle.jpg", "last.jpg", "preview.mp4"):
            (output_dir / name).write_bytes(b"preview")

    @staticmethod
    def shot_observation(*, micro_use="standing_difficulty", body_part="knee"):
        return {
            "product_identity": {
                "status": "none", "confidence": 0.99,
                "evidence": ["No product is visible."],
                "visibility": "none", "brand_readable": False,
                "product_name_readable": False,
            },
            "purpose": {
                "primary": "Problem", "secondary": ["Hook"],
                "micro_use": micro_use, "script_slots": ["Hook", "Problem"],
                "confidence": 0.96,
            },
            "visual": {
                "actions": ["standing up slowly"], "body_parts": [body_part],
                "person_state": "movement limited", "expression": "discomfort",
                "action_stage": "process", "shot_scale": "medium",
                "angle": "front", "subject_position": "center",
                "composition": "single person beside chair",
                "subject_variant": "adult in home setting",
                "crop_9_16": {
                    "suitable": True, "focal_x": 0.5, "confidence": 0.95,
                    "review_required": False,
                },
                "continuity": {"entry": "seated", "exit": "half standing"},
            },
            "text_overlays": {
                "original_subtitles": True, "promotion": False,
                "watermark": False, "wrong_brand": False, "other": [],
            },
            "risk": {
                "level": "restricted_wording", "reasons": ["pain visual"],
                "treatment_suggestions": ["repackage"],
            },
            "quality": {
                "clarity": 22, "subject_visibility": 23, "vertical_crop": 18,
                "lighting_color": 13, "cleanliness": 12, "total": 88,
                "issues": ["original subtitle"],
            },
            "boundary": {
                "start_clean": True, "end_clean": True,
                "black_frames": False, "transition_frames": False,
                "accurate": True,
            },
            "tags": ["pain", body_part],
            "visible_evidence": ["Person visibly braces on a chair while standing."],
            "manual_required": False,
        }

    def enable_skill1_contract(self):
        schema_dir = self.job / "schemas"
        schema_dir.mkdir(exist_ok=True)
        schema_names = (
            "product-intake.schema.json", "product-facts-intake.schema.json",
            "claim-policy.schema.json", "skill1-input.schema.json",
            "skill1-handoff.schema.json", "input-manifest.schema.json",
            "reference-manifest.schema.json",
        )
        for name in schema_names:
            (schema_dir / name).write_bytes((ROOT / "schemas" / name).read_bytes())
        product_image = self.root / "product.jpg"
        product_image.write_bytes(b"product")
        gate_0 = self.job / "reviews/gate_00/index.html"
        gate_0.parent.mkdir(exist_ok=True)
        gate_0.write_text("approved\n", encoding="utf-8")

        def ref(path, schema_name):
            payload = json.loads((self.job / path).read_text(encoding="utf-8"))
            return {
                "path": path, "revision": payload["revision"],
                "sha256": sha256_file(self.job / path),
                "schema_path": f"schemas/{schema_name}",
                "schema_sha256": sha256_file(schema_dir / schema_name),
            }

        facts = {
            "schema_version": "1.0.0", "artifact_id": "product_facts",
            "job_id": "product_001", "revision": 1, "generated_at": "2026-08-12T00:00:00Z",
            "facts": [{
                "fact_id": "fact_001", "category": "product_attribute",
                "statement": "Massage gel", "evidence_image_ids": ["image_001"],
                "evidence_level": "visible", "status": "approved",
                "allowed_wording": ["massage gel"],
            }], "extensions": {},
        }
        policy = {
            "schema_version": "1.0.0", "artifact_id": "claim_policy",
            "job_id": "product_001", "revision": 1, "generated_at": "2026-08-12T00:00:00Z",
            "claims": [{
                "claim_id": "claim_001", "claim": "Massage gel", "status": "allowed",
                "source_fact_ids": ["fact_001"], "allowed_wording": ["massage gel"],
                "risk_labels": [],
            }], "extensions": {},
        }
        (self.job / "inputs/product_facts.json").write_text(json.dumps(facts), encoding="utf-8")
        (self.job / "inputs/claim_policy.json").write_text(json.dumps(policy), encoding="utf-8")
        intake = {
            "schema_version": "1.0.0", "artifact_id": "product_intake",
            "job_id": "product_001", "revision": 1, "generated_at": "2026-08-12T00:00:00Z",
            "product": {"product_id": "product_001", "category": "massage_gel", "target_markets": ["US"], "language": "en-US", "platform": "tiktok"},
            "product_images": [{
                "image_id": "image_001", "kind": "product_reference_image",
                "original_path": str(product_image), "source_relative_path": "product.jpg",
                "sha256": sha256_file(product_image), "size_bytes": product_image.stat().st_size,
                "media_type": "image/jpeg", "evidence_level": "visible",
            }],
            "product_facts_ref": ref("inputs/product_facts.json", "product-facts-intake.schema.json"),
            "claim_policy_ref": ref("inputs/claim_policy.json", "claim-policy.schema.json"),
            "rights": {"commercial_use": "approved", "notes": ""},
            "approval": {
                "decision": "approved", "decided_by": {"type": "human", "name": "operator"},
                "decided_at": "2026-08-12T00:00:00Z", "review_path": "reviews/gate_00/index.html",
                "review_sha256": sha256_file(gate_0),
            }, "extensions": {},
        }
        (self.job / "inputs/product_intake.json").write_text(json.dumps(intake), encoding="utf-8")
        contract = {
            "schema_version": "1.0.0", "contract_version": "3.0",
            "job_id": "product_001", "revision": 1, "generated_at": "2026-08-12T00:00:00Z",
            "product_intake": ref("inputs/product_intake.json", "product-intake.schema.json"),
            "production_manifest": ref("inputs/manifest.json", "input-manifest.schema.json"),
            "reference_manifest": ref("inputs/references.json", "reference-manifest.schema.json"),
            "extensions": {},
        }
        (self.job / "inputs/skill1-input.json").write_text(json.dumps(contract), encoding="utf-8")
        (self.job / "inputs/brief.json").write_text(json.dumps({"job_id": "product_001"}), encoding="utf-8")

    def run_reviewable_research(self, *, contract=False):
        self.write_manifest()
        manifest_path = self.job / "inputs/manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["extensions"] = {
            "asset_observations": {
                "source_001": {
                    "summary": "Person has difficulty standing from a chair.",
                    "primary_category": "pain_problem", "secondary_categories": [],
                    "subjects": ["person"],
                    "product_identity": {
                        "status": "none", "confidence": 0.99,
                        "evidence": ["No product is visible."],
                    },
                    "body_parts": ["knee"], "actions": ["standing"], "risks": [],
                    "multiple_semantic_stages": False,
                    "text_overlays": {
                        "original_subtitles": True, "promotion": False,
                        "watermark": False, "other": [],
                    },
                    "category_confidence": 0.96, "continue_to_shots": True,
                    "visible_evidence": ["Standing action is visible."],
                }
            },
            "shot_observations": {
                "source_001:0:3000000": self.shot_observation(),
            },
        }
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        if contract:
            self.enable_skill1_contract()
        result = run_research_stage(
            self.job, probe=self.fake_probe, render=self.fake_render,
            preview=self.fake_preview,
        )
        build_skill1_gate_reviews(self.job)
        return result

    @staticmethod
    def gate_1a_decisions(result):
        return {"assets": [{
            "source_id": asset["source_id"], "approved_for_shots": True,
            "reason": "Visual classification reviewed.", "correction": None,
        } for asset in result["asset_classification"]["assets"]]}

    @staticmethod
    def gate_1b_decisions(result):
        return {"shots": [{
            "shot_id": shot["shot_id"], "adopted": True,
            "reason": "Shot facts and risk reviewed.", "correction": None,
        } for shot in result["shot_manifest"]["shots"]]}

    def configure_workflow(self):
        job_path = self.job / "job.json"
        job = json.loads(job_path.read_text(encoding="utf-8"))
        job["runtimes"] = {
            "ffmpeg": "test",
            "hyperframes": "test",
            "capcut": "test",
        }
        for name in ("audio", "packaging", "capcut"):
            (self.job / "templates" / name).write_text(name, encoding="utf-8")
        job["templates"] = {
            name: f"templates/{name}"
            for name in ("audio", "packaging", "capcut")
        }
        job_path.write_text(json.dumps(job) + "\n", encoding="utf-8")

    def test_research_runner_reaches_gate_one_with_strict_evidence(self):
        self.write_manifest()
        self.configure_workflow()

        result = start(
            self.job,
            stage_runners={
                "01_research": lambda job: run_research_stage(
                    job, probe=self.fake_probe, render=self.fake_render
                )
            },
        )

        self.assertEqual(result["status"], "awaiting_approval")
        checkpoint = read_checkpoint(self.job, "01_research")
        self.assertEqual(checkpoint["status"], "awaiting_approval")
        self.assertGreaterEqual(len(checkpoint["outputs"]), 4)
        evidence = json.loads(
            (self.job / checkpoint["validation"]["report_path"]).read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(evidence["stage_id"], "01_research")
        self.assertEqual(
            {item["path"] for item in evidence["outputs"]},
            {item["path"] for item in checkpoint["outputs"]},
        )
        for name in ("preflight", "product_facts", "materials"):
            payload = json.loads(
                (self.job / f"artifacts/01_research/{name}.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(payload["schema_version"], "1.0.0")
            self.assertEqual(payload["artifact_id"], name)
            self.assertEqual(payload["job_id"], "product_001")
            self.assertEqual(payload["produced_by"]["stage"], "01_research")

    def test_research_copies_structured_product_facts_from_brief(self):
        self.write_manifest()

        result = run_research_stage(
            self.job, probe=self.fake_probe, render=self.fake_render
        )

        self.assertEqual(result["product_facts"]["facts"], [{
            "fact_id": "fact_001", "statement": "Pump-bottle shampoo.",
            "source_ids": ["source_001"], "status": "verified",
        }])
        self.assertEqual(result["product_facts"]["claim_authorizations"], [{
            "claim_id": "claim_001", "claim": "Show the visible packaging.",
            "authorized": True, "source_fact_ids": ["fact_001"],
            "risk_labels": [],
        }])

    def test_research_rejects_missing_unknown_or_duplicate_product_fact_inputs(self):
        mutations = {
            "missing_facts": lambda brief: brief.pop("facts"),
            "empty_claims": lambda brief: brief.update(claim_authorizations=[]),
            "unknown_source": lambda brief: brief["facts"][0].update(source_ids=["unknown"]),
            "duplicate_fact": lambda brief: brief["facts"].append(dict(brief["facts"][0])),
            "duplicate_claim": lambda brief: brief["claim_authorizations"].append(dict(brief["claim_authorizations"][0])),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                self.write_manifest()
                path = self.job / "inputs/brief.json"
                brief = json.loads(path.read_text(encoding="utf-8"))
                mutate(brief)
                path.write_text(json.dumps(brief), encoding="utf-8")

                with self.assertRaisesRegex(ValueError, "facts|claim_authorizations|source_id|duplicate"):
                    run_research_stage(
                        self.job,
                        probe=lambda _: self.fail("probe must not run"),
                        render=lambda *_: self.fail("render must not run"),
                    )

    def test_workflow_rejects_an_undecodable_contact_sheet(self):
        self.write_manifest()
        self.configure_workflow()

        def invalid_render(_, output, __, ___):
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"not-an-image")

        with self.assertRaises(ValueError):
            start(
                self.job,
                stage_runners={
                    "01_research": lambda job: run_research_stage(
                        job, probe=self.fake_probe, render=invalid_render
                    )
                },
            )

        self.assertEqual(read_checkpoint(self.job, "01_research")["status"], "failed")

    def test_render_reads_verified_job_local_snapshot(self):
        self.write_manifest()
        self.configure_workflow()
        original = self.production.read_bytes()
        original_stat = self.production.stat()
        observed = []

        def swap_external_during_render(source, output, start, end):
            self.production.write_bytes(b"tampered!!")
            try:
                observed.append(Path(source).read_bytes())
                self.fake_render(source, output, start, end)
            finally:
                self.production.write_bytes(original)
                os.utime(
                    self.production,
                    ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns),
                )

        result = start(
            self.job,
            stage_runners={
                "01_research": lambda job: run_research_stage(
                    job, probe=self.fake_probe, render=swap_external_during_render
                )
            },
        )

        self.assertEqual(result["status"], "awaiting_approval")
        self.assertEqual(observed, [original])

    def test_research_rejects_symlinked_output_before_render(self):
        self.write_manifest()
        outside = self.root / "outside"
        outside.mkdir()
        (self.job / "reviews/gate_01/materials").symlink_to(
            outside, target_is_directory=True
        )

        with self.assertRaisesRegex(ValueError, "escapes job directory"):
            run_research_stage(
                self.job,
                probe=self.fake_probe,
                render=lambda *_: self.fail("render must not run"),
            )

        self.assertEqual(list(outside.iterdir()), [])

    def test_source_change_after_probe_discards_staging_and_formal_outputs(self):
        self.write_manifest()
        old = self.job / "artifacts/01_research/old.txt"
        old.write_text("old", encoding="utf-8")

        def mutate_source(_):
            self.production.write_bytes(b"Production")
            return self.fake_probe(None)

        with self.assertRaisesRegex(ValueError, "source hash mismatch"):
            run_research_stage(
                self.job, probe=mutate_source, render=self.fake_render
            )

        self.assertEqual(old.read_text(encoding="utf-8"), "old")
        self.assertFalse((self.job / "state/staging/01_research").exists())

    def test_research_rejects_foreign_unsafe_and_changed_inputs(self):
        cases = {
            "foreign job": lambda manifest, references: manifest.update(job_id="foreign"),
            "empty sources": lambda manifest, references: manifest.update(sources=[]),
            "relative source path": lambda manifest, references: manifest["sources"][0].update(original_path="relative.mov"),
            "unsafe relative path": lambda manifest, references: manifest["sources"][0].update(source_relative_path="../source.mov"),
            "reference hash mismatch": lambda manifest, references: references["references"][0].update(sha256="0" * 64),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                self.write_manifest()
                manifest_path = self.job / "inputs/manifest.json"
                references_path = self.job / "inputs/references.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                references = json.loads(references_path.read_text(encoding="utf-8"))
                mutate(manifest, references)
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                references_path.write_text(json.dumps(references), encoding="utf-8")

                with self.assertRaises(ValueError):
                    run_research_stage(
                        self.job,
                        probe=lambda _: self.fail("probe must not run"),
                        render=lambda *_: self.fail("render must not run"),
                    )

    def test_group_publish_restores_all_old_outputs_on_failure(self):
        self.write_manifest()
        old_paths = (
            self.job / "artifacts/01_research/old.txt",
            self.job / "reviews/gate_01/old.txt",
            self.job / "assets/materials/old.txt",
        )
        for path in old_paths:
            path.write_text("old", encoding="utf-8")
        real_replace = os.replace

        def fail_review(source, destination):
            if Path(source).name == "reviews" and Path(source).parent.name == "01_research":
                raise OSError("simulated group publish failure")
            return real_replace(source, destination)

        with mock.patch("tiktok_remix.materials.os.replace", side_effect=fail_review):
            with self.assertRaisesRegex(OSError, "simulated group"):
                run_research_stage(
                    self.job, probe=self.fake_probe, render=self.fake_render
                )

        self.assertEqual([path.read_text(encoding="utf-8") for path in old_paths], ["old"] * 3)
        self.assertFalse((self.job / "state/staging/01_research").exists())

    def test_research_uses_only_production_manifest_sources(self):
        self.write_manifest(video="source_001", reference="reference_001")
        result = run_research_stage(
            self.job, probe=self.fake_probe, render=self.fake_render
        )

        ids = {item["source_id"] for item in result["materials"]["candidates"]}
        self.assertEqual(ids, {"source_001"})
        self.assertNotIn("reference_001", json.dumps(result))
        self.assertTrue(
            (self.job / "artifacts/01_research/preflight.json").is_file()
        )
        self.assertTrue(
            (self.job / "artifacts/01_research/product_facts.json").is_file()
        )
        self.assertTrue(
            (self.job / "artifacts/01_research/materials.json").is_file()
        )

    def test_source_hash_mismatch_stops_before_media_work(self):
        self.write_manifest()
        manifest_path = self.job / "inputs" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["sources"][0]["sha256"] = "0" * 64
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "source hash mismatch"):
            run_research_stage(
                self.job,
                probe=lambda _: self.fail("probe must not run"),
                render=lambda *_: self.fail("render must not run"),
            )

    def test_product_mismatch_and_low_quality_stay_candidates(self):
        self.write_manifest()
        manifest_path = self.job / "inputs" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["extensions"] = {
            "material_decisions": {
                "source_001:0:3000000": {
                    "product_mismatch": True,
                    "quality_score": 20,
                    "primary_use": "Problem",
                    "tags": ["shedding"],
                    "visible_reasons": ["visible loose hair"],
                }
            }
        }
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        result = run_research_stage(
            self.job, probe=self.fake_probe, render=self.fake_render
        )
        candidate = result["materials"]["candidates"][0]

        self.assertEqual(candidate["quality_score"], 20)
        self.assertEqual(candidate["decision_key"], "source_001:0:3000000")
        self.assertEqual(
            (candidate["start_us"], candidate["end_us"], candidate["duration_us"]),
            (0, 3_000_000, 3_000_000),
        )
        self.assertEqual(candidate["selection_status"], "ineligible")
        self.assertIn("product_mismatch", candidate["risk_labels"])
        self.assertEqual(result["materials"]["clips"], [])

    def test_material_decisions_are_validated_once_and_fail_closed(self):
        invalid = (
            ([], "material_decisions must be an object"),
            ({"stale:0:1": {}}, "unknown material decision key"),
            (
                {"source_001:0:3000000": {"product_mismatch": "yes"}},
                "product_mismatch must be a boolean",
            ),
            (
                {"source_001:0:3000000": {"unexpected": True}},
                "unknown material decision field",
            ),
        )
        for decisions, message in invalid:
            with self.subTest(decisions=decisions):
                self.write_manifest()
                manifest_path = self.job / "inputs/manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["extensions"] = {"material_decisions": decisions}
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

                with self.assertRaisesRegex(ValueError, message):
                    run_research_stage(
                        self.job, probe=self.fake_probe, render=self.fake_render
                    )

    def test_candidate_id_is_stable_when_an_earlier_source_is_added(self):
        self.write_manifest()
        first = run_research_stage(
            self.job, probe=self.fake_probe, render=self.fake_render
        )["materials"]["candidates"][0]
        extra = self.job / "inputs" / "source_000.mov"
        extra.write_bytes(b"extra")
        manifest_path = self.job / "inputs" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["sources"].insert(
            0,
            {
                "source_id": "source_000",
                "kind": "video",
                "original_path": str(extra),
                "source_relative_path": extra.name,
                "sha256": sha256_file(extra),
                "size_bytes": extra.stat().st_size,
                "media_type": "video/quicktime",
            },
        )
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        second = run_research_stage(
            self.job, probe=self.fake_probe, render=self.fake_render
        )["materials"]["candidates"]
        same = next(item for item in second if item["source_id"] == "source_001")

        self.assertEqual(same["candidate_id"], first["candidate_id"])

    def test_invalid_segment_quality_is_rejected_before_publish(self):
        self.write_manifest()
        manifest_path = self.job / "inputs" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["extensions"] = {
            "material_decisions": {
                "source_001:0:3000000": {"quality_score": 101}
            }
        }
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "invalid quality score"):
            run_research_stage(
                self.job, probe=self.fake_probe, render=self.fake_render
            )

    def test_research_keeps_production_images_as_candidates(self):
        image = self.job / "inputs" / "source_001.jpg"
        image.write_bytes(b"image")
        self.write_manifest()
        manifest_path = self.job / "inputs" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        source = manifest["sources"][0]
        source.update(
            {
                "kind": "image",
                "original_path": str(image),
                "source_relative_path": image.name,
                "sha256": sha256_file(image),
                "size_bytes": image.stat().st_size,
                "media_type": "image/jpeg",
            }
        )
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "workers must be in 1..8"):
            run_research_stage(self.job, workers=0)
        result = run_research_stage(
            self.job,
            workers=1,
            probe=lambda _: {**self.fake_probe(None), "duration": 0.04},
            render=self.fake_render,
        )

        self.assertEqual(
            [item["source_id"] for item in result["materials"]["candidates"]],
            ["source_001"],
        )
        self.assertEqual(
            [
                (item["start_us"], item["end_us"])
                for item in result["materials"]["candidates"]
            ],
            [(0, 1_000_000)],
        )

    def test_manifest_image_semantics_do_not_depend_on_filename_suffix(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("FFmpeg tools not available")
        image = self.job / "inputs/source.blob"
        image.write_bytes(b"P6\n2 2\n255\n" + b"\xff\x00\x00" * 4)
        self.write_manifest()
        manifest_path = self.job / "inputs/manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["sources"][0].update(
            {
                "kind": "image",
                "original_path": str(image),
                "source_relative_path": image.name,
                "sha256": sha256_file(image),
                "size_bytes": image.stat().st_size,
                "media_type": "image/x-portable-pixmap",
            }
        )
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        result = run_research_stage(self.job)

        self.assertEqual(len(result["materials"]["candidates"]), 1)

    def test_outer_review_failure_restores_the_previous_formal_group(self):
        self.write_manifest()
        self.configure_workflow()
        old_paths = (
            self.job / "artifacts/01_research/old.txt",
            self.job / "reviews/gate_01/old.txt",
            self.job / "assets/materials/old.txt",
        )
        for path in old_paths:
            path.write_text("old", encoding="utf-8")

        with mock.patch(
            "tiktok_remix.review._build_review", side_effect=OSError("review disk full")
        ):
            with self.assertRaisesRegex(OSError, "review disk full"):
                start(
                    self.job,
                    stage_runners={
                        "01_research": lambda job: run_research_stage(
                            job, probe=self.fake_probe, render=self.fake_render
                        )
                    },
                )

        self.assertEqual([path.read_text(encoding="utf-8") for path in old_paths], ["old"] * 3)
        self.assertFalse((self.job / "state/staging/01_research").exists())

    def test_final_checkpoint_failure_restores_the_previous_formal_group(self):
        self.write_manifest()
        self.configure_workflow()
        old_paths = (
            self.job / "artifacts/01_research/old.txt",
            self.job / "reviews/gate_01/old.txt",
            self.job / "assets/materials/old.txt",
        )
        for path in old_paths:
            path.write_text("old", encoding="utf-8")
        from tiktok_remix.state import write_checkpoint as real_write_checkpoint

        def fail_final_checkpoint(job_dir, checkpoint):
            if checkpoint.get("status") == "awaiting_approval":
                raise OSError("checkpoint disk full")
            return real_write_checkpoint(job_dir, checkpoint)

        with mock.patch(
            "tiktok_remix.workflow.write_checkpoint",
            side_effect=fail_final_checkpoint,
        ):
            with self.assertRaisesRegex(OSError, "checkpoint disk full"):
                start(
                    self.job,
                    stage_runners={
                        "01_research": lambda job: run_research_stage(
                            job, probe=self.fake_probe, render=self.fake_render
                        )
                    },
                )

        self.assertEqual([path.read_text(encoding="utf-8") for path in old_paths], ["old"] * 3)
        self.assertFalse((self.job / "state/staging/01_research").exists())

    def test_rollback_failure_preserves_backup_and_reports_its_path(self):
        self.write_manifest()
        self.configure_workflow()
        for relative in (
            "artifacts/01_research/old.txt",
            "reviews/gate_01/old.txt",
            "assets/materials/old.txt",
        ):
            (self.job / relative).write_text("old", encoding="utf-8")
        real_replace = os.replace

        def fail_one_backup_restore(source, destination):
            source = Path(source)
            if source.parent.name == ".backup" and source.name == "1":
                raise OSError("restore disk full")
            return real_replace(source, destination)

        with mock.patch(
            "tiktok_remix.review._build_review", side_effect=OSError("review disk full")
        ), mock.patch(
            "tiktok_remix.materials.os.replace", side_effect=fail_one_backup_restore
        ):
            with self.assertRaisesRegex(RuntimeError, "backup preserved at"):
                start(
                    self.job,
                    stage_runners={
                        "01_research": lambda job: run_research_stage(
                            job, probe=self.fake_probe, render=self.fake_render
                        )
                    },
                )

        staging = self.job / "state/staging/01_research"
        self.assertTrue((staging / ".backup/1").is_dir())
        checkpoint = read_checkpoint(self.job, "01_research")
        error_id = checkpoint["error_ref"]
        stderr = (self.job / f"state/errors/{error_id}.stderr.log").read_text(
            encoding="utf-8"
        )
        self.assertIn("backup preserved at", stderr)
        self.assertIn(str(staging / ".backup"), stderr)

    def test_crash_staging_is_isolated_and_retry_can_complete(self):
        self.write_manifest()
        self.configure_workflow()
        crash = self.job / "state/staging/01_research"
        crash.mkdir(parents=True)
        (crash / "partial.txt").write_text("interrupted", encoding="utf-8")

        result = start(
            self.job,
            stage_runners={
                "01_research": lambda job: run_research_stage(
                    job, probe=self.fake_probe, render=self.fake_render
                )
            },
        )

        self.assertEqual(result["status"], "awaiting_approval")
        self.assertFalse(crash.exists())
        self.assertTrue(list((self.job / "state/staging").glob("01_research.crash.*")))

    def test_crash_transaction_restores_old_group_before_retry(self):
        self.write_manifest()
        self.configure_workflow()
        old_paths = (
            self.job / "artifacts/01_research/old.txt",
            self.job / "reviews/gate_01/old.txt",
            self.job / "assets/materials/old.txt",
        )
        for path in old_paths:
            path.write_text("old", encoding="utf-8")
        run_research_stage(
            self.job, probe=self.fake_probe, render=self.fake_render
        )
        self.assertTrue(
            (self.job / "state/staging/01_research/transaction.json").is_file()
        )
        observed = []

        def render_after_recovery(source, output, start, end):
            observed.append(all(path.is_file() for path in old_paths))
            self.fake_render(source, output, start, end)

        result = start(
            self.job,
            stage_runners={
                "01_research": lambda job: run_research_stage(
                    job, probe=self.fake_probe, render=render_after_recovery
                )
            },
        )

        self.assertEqual(result["status"], "awaiting_approval")
        self.assertEqual(observed, [True])
        self.assertFalse((self.job / "state/staging/01_research").exists())

    def test_crash_after_old_group_move_restores_old_group_before_retry(self):
        self.write_manifest()
        self.configure_workflow()
        old_paths = (
            self.job / "artifacts/01_research/old.txt",
            self.job / "reviews/gate_01/old.txt",
            self.job / "assets/materials/old.txt",
        )
        for path in old_paths:
            path.write_text("old", encoding="utf-8")
        real_replace = os.replace
        old_artifacts = (self.job / "artifacts/01_research").resolve()
        backup_artifacts = (
            self.job / "state/staging/01_research/.backup/0"
        ).resolve()

        def crash_after_move(source, destination):
            result = real_replace(source, destination)
            if Path(source).resolve() == old_artifacts and Path(destination).resolve() == backup_artifacts:
                raise SystemExit("simulated crash after old move")
            return result

        with mock.patch("tiktok_remix.materials.os.replace", side_effect=crash_after_move):
            with self.assertRaisesRegex(SystemExit, "after old move"):
                run_research_stage(
                    self.job, probe=self.fake_probe, render=self.fake_render
                )

        observed = []

        def render_after_recovery(source, output, start, end):
            observed.append(all(path.is_file() for path in old_paths))
            self.fake_render(source, output, start, end)

        result = run_research_stage(
            self.job, probe=self.fake_probe, render=render_after_recovery
        )
        commit_research_transaction(self.job, result["transaction"])

        self.assertEqual(result["status"], "completed")
        self.assertEqual(observed, [True])
        self.assertFalse((self.job / "state/staging/01_research").exists())

    def test_crash_after_new_group_move_restores_old_group_before_retry(self):
        self.write_manifest()
        self.configure_workflow()
        old_paths = (
            self.job / "artifacts/01_research/old.txt",
            self.job / "reviews/gate_01/old.txt",
            self.job / "assets/materials/old.txt",
        )
        for path in old_paths:
            path.write_text("old", encoding="utf-8")
        real_replace = os.replace
        staged_artifacts = (
            self.job / "state/staging/01_research/artifacts"
        ).resolve()
        formal_artifacts = (self.job / "artifacts/01_research").resolve()

        def crash_after_move(source, destination):
            result = real_replace(source, destination)
            if Path(source).resolve() == staged_artifacts and Path(destination).resolve() == formal_artifacts:
                raise SystemExit("simulated crash after new move")
            return result

        with mock.patch("tiktok_remix.materials.os.replace", side_effect=crash_after_move):
            with self.assertRaisesRegex(SystemExit, "after new move"):
                run_research_stage(
                    self.job, probe=self.fake_probe, render=self.fake_render
                )

        observed = []

        def render_after_recovery(source, output, start, end):
            observed.append(all(path.is_file() for path in old_paths))
            self.fake_render(source, output, start, end)

        result = run_research_stage(
            self.job, probe=self.fake_probe, render=render_after_recovery
        )
        commit_research_transaction(self.job, result["transaction"])

        self.assertEqual(result["status"], "completed")
        self.assertEqual(observed, [True])
        self.assertFalse((self.job / "state/staging/01_research").exists())

    def test_research_records_probe_failure_without_building_a_candidate(self):
        self.write_manifest()

        result = run_research_stage(
            self.job,
            probe=lambda _: (_ for _ in ()).throw(RuntimeError("bad media")),
            render=lambda *_: self.fail("render must not run"),
        )

        self.assertEqual(result["materials"]["candidates"], [])
        self.assertEqual(
            result["materials"]["rejected"],
            [{"source_id": "source_001", "issues": ["probe failed: bad media"]}],
        )

    def test_research_preserves_exact_video_end_microseconds(self):
        self.write_manifest()

        result = run_research_stage(
            self.job,
            probe=lambda _: {**self.fake_probe(None), "duration": 3.000123},
            render=self.fake_render,
        )

        self.assertEqual(
            [
                (item["start_us"], item["end_us"])
                for item in result["materials"]["candidates"]
            ],
            [(0, 3_000_123)],
        )

    def test_research_publishes_whole_asset_classification_and_read_only_view(self):
        self.write_manifest()
        manifest_path = self.job / "inputs/manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["extensions"]["asset_observations"] = {
            "source_001": {
                "summary": "Person rubbing a painful knee in a home setting.",
                "primary_category": "pain_problem",
                "secondary_categories": ["lifestyle"],
                "subjects": ["person", "knee"],
                "product_identity": {
                    "status": "none", "confidence": 0.99,
                    "evidence": ["No product is visible."],
                },
                "body_parts": ["knee"],
                "actions": ["rubbing"],
                "risks": [],
                "multiple_semantic_stages": False,
                "text_overlays": {
                    "original_subtitles": True, "promotion": False,
                    "watermark": False, "other": [],
                },
                "category_confidence": 0.94,
                "continue_to_shots": True,
                "visible_evidence": ["Knee and rubbing action are visible."],
            }
        }
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        before = sha256_file(self.production)

        result = run_research_stage(
            self.job, probe=self.fake_probe, render=self.fake_render
        )

        asset = result["asset_classification"]["assets"][0]
        self.assertEqual(asset["categories"], ["pain_problem", "lifestyle"])
        self.assertEqual(asset["primary_category"], "pain_problem")
        self.assertEqual(asset["secondary_categories"], ["lifestyle"])
        self.assertEqual(asset["evidence_basis"], "visual_review")
        self.assertEqual(asset["review_status"], "pending_review")
        self.assertFalse(asset["multiple_semantic_stages"])
        self.assertTrue(asset["text_overlays"]["original_subtitles"])
        classification = self.job / "artifacts/01_research/asset_classification.json"
        index = self.job / "artifacts/01_research/classified_library/index.json"
        pain_link = self.job / "artifacts/01_research/classified_library/pain_problem/source_001__source_001.mov"
        lifestyle_link = self.job / "artifacts/01_research/classified_library/lifestyle/source_001__source_001.mov"
        self.assertTrue(classification.is_file())
        self.assertTrue(index.is_file())
        self.assertTrue(pain_link.is_symlink())
        self.assertTrue(lifestyle_link.is_symlink())
        self.assertEqual((pain_link.resolve(), lifestyle_link.resolve()), (self.production.resolve(), self.production.resolve()))
        self.assertEqual(sha256_file(self.production), before)

    def test_research_publishes_precise_shot_index_replacement_and_coverage(self):
        self.write_manifest()
        manifest_path = self.job / "inputs/manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["extensions"] = {
            "asset_observations": {
                "source_001": {
                    "summary": "Person has difficulty standing from a chair.",
                    "primary_category": "pain_problem", "secondary_categories": [],
                    "subjects": ["person"],
                    "product_identity": {
                        "status": "none", "confidence": 0.99,
                        "evidence": ["No product is visible."],
                    },
                    "body_parts": ["knee"], "actions": ["standing"], "risks": [],
                    "multiple_semantic_stages": False,
                    "text_overlays": {
                        "original_subtitles": True, "promotion": False,
                        "watermark": False, "other": [],
                    },
                    "category_confidence": 0.96, "continue_to_shots": True,
                    "visible_evidence": ["Standing action is visible."],
                }
            },
            "shot_observations": {
                "source_001:0:3000000": self.shot_observation(),
            },
        }
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        result = run_research_stage(
            self.job, probe=self.fake_probe, render=self.fake_render,
            preview=self.fake_preview,
        )

        shot = result["shot_manifest"]["shots"][0]
        self.assertEqual((shot["start_us"], shot["end_us"]), (0, 3_000_000))
        self.assertRegex(shot["shot_id"], r"^shot_[0-9a-f]{16}$")
        self.assertEqual(shot["product_identity"]["status"], "none")
        self.assertEqual(shot["purpose"]["micro_use"], "standing_difficulty")
        self.assertEqual(shot["visual"]["body_parts"], ["knee"])
        self.assertEqual(shot["adoption"]["status"], "eligible_with_risk")
        self.assertFalse(shot["eligible_for_downstream"])
        self.assertEqual(shot["adjacent_shots"], {"previous": None, "next": None})
        self.assertEqual(
            set(shot["previews"]),
            {"contact_sheet", "first_frame", "middle_frame", "last_frame", "short_preview"},
        )
        entry = result["purpose_match_index"]["entries"][0]
        self.assertEqual(entry["facets"]["micro_use"], "standing_difficulty")
        self.assertTrue(entry["visually_qualified"])
        self.assertEqual(result["replacement_pools"]["pools"][0]["capacity"], 1)
        self.assertEqual(
            result["replacement_pools"]["pools"][0]["candidates"][0]["composition"],
            "single person beside chair",
        )
        knee = next(
            item for item in result["material_coverage"]["dimensions"]
            if item["dimension"] == "body_part:knee"
        )
        self.assertEqual((knee["tag_candidate_count"], knee["visually_qualified_count"]), (1, 1))
        self.assertEqual(knee["unique_subject_variant_count"], 1)
        self.assertTrue(result["material_gap_report"]["gaps"])
        for name in (
            "shot_manifest.json", "purpose_match_index.json", "replacement_pools.json",
            "material_coverage.json", "material_gap_report.json",
        ):
            self.assertTrue((self.job / "artifacts/01_research" / name).is_file())

    def test_missing_shot_observation_fails_closed_and_is_not_replacement_material(self):
        self.write_manifest()

        result = run_research_stage(
            self.job, probe=self.fake_probe, render=self.fake_render
        )

        shot = result["shot_manifest"]["shots"][0]
        self.assertEqual(shot["adoption"]["status"], "manual_only")
        self.assertEqual(shot["evidence_basis"], "missing_visual_review")
        self.assertFalse(result["purpose_match_index"]["entries"][0]["visually_qualified"])
        self.assertEqual(result["replacement_pools"]["pools"], [])

    def test_explicit_shot_boundaries_create_adjacent_stable_ranges(self):
        self.write_manifest()
        manifest_path = self.job / "inputs/manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["extensions"]["shot_boundaries_us"] = {"source_001": [1_000_000]}
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        shots = run_research_stage(
            self.job, probe=self.fake_probe, render=self.fake_render
        )["shot_manifest"]["shots"]

        self.assertEqual(
            [(shot["start_us"], shot["end_us"]) for shot in shots],
            [(0, 1_000_000), (1_000_000, 3_000_000)],
        )
        self.assertEqual(shots[0]["adjacent_shots"]["next"], shots[1]["shot_id"])
        self.assertEqual(shots[1]["adjacent_shots"]["previous"], shots[0]["shot_id"])

    def test_skill1_gate_pages_show_asset_and_precise_shot_review_evidence(self):
        result = self.run_reviewable_research(contract=True)

        gate_1a = (self.job / "reviews/gate_01/gate_1a.html").read_text(encoding="utf-8")
        gate_1b = (self.job / "reviews/gate_01/gate_1b.html").read_text(encoding="utf-8")

        self.assertIn(result["asset_classification"]["assets"][0]["source_id"], gate_1a)
        self.assertIn("人工修正", gate_1a)
        self.assertIn('data-filter="target"', gate_1a)
        self.assertIn("addEventListener", gate_1a)
        self.assertIn(result["shot_manifest"]["shots"][0]["shot_id"], gate_1b)
        self.assertIn("first.jpg", gate_1b)
        self.assertIn("preview.mp4", gate_1b)
        self.assertIn("其他商品", gate_1b)
        self.assertIn('data-filter="brand_unreadable"', gate_1b)
        self.assertIn("addEventListener", gate_1b)
        self.assertIn("替换池", gate_1b)
        self.assertIn("素材缺口", gate_1b)

    def test_formal_gate_one_page_links_both_internal_reviews(self):
        self.run_reviewable_research()

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        self.assertIn('href="gate_1a.html"', html)
        self.assertIn('href="gate_1b.html"', html)
        self.assertIn("正式素材包尚未封装", html)

    def test_gate_1b_cannot_be_approved_before_current_gate_1a(self):
        result = self.run_reviewable_research(contract=True)

        with self.assertRaisesRegex(ValueError, "Gate 1-A approval required"):
            approve_skill1_subgate(
                self.job, "gate_1b", self.gate_1b_decisions(result), "reviewed"
            )

        with self.assertRaisesRegex(ValueError, "asset decision coverage mismatch"):
            approve_skill1_subgate(self.job, "gate_1a", {"assets": []}, "reviewed")

    def test_simulated_subgate_approval_requires_test_mode(self):
        result = self.run_reviewable_research(contract=True)
        actor_args = ("simulated_test_controller", "codex_e2e_test")

        with self.assertRaisesRegex(ValueError, "test_mode=true"):
            approve_skill1_subgate(
                self.job, "gate_1a", self.gate_1a_decisions(result),
                "NON_PRODUCTION_SIMULATION", *actor_args,
            )
        self.assertFalse((self.job / "state/skill1_reviews/gate_1a.json").exists())

        job_path = self.job / "job.json"
        job = json.loads(job_path.read_text(encoding="utf-8"))
        job["test_mode"] = True
        job_path.write_text(json.dumps(job), encoding="utf-8")
        approval = approve_skill1_subgate(
            self.job, "gate_1a", self.gate_1a_decisions(result),
            "NON_PRODUCTION_SIMULATION", *actor_args,
        )

        self.assertEqual(approval["decided_by"], {
            "type": "simulated_test_controller", "name": "codex_e2e_test",
        })

    def test_subgate_approval_becomes_stale_when_bound_artifact_changes(self):
        result = self.run_reviewable_research()
        approve_skill1_subgate(
            self.job, "gate_1a", self.gate_1a_decisions(result), "reviewed"
        )
        classification = self.job / "artifacts/01_research/asset_classification.json"
        classification.write_text(classification.read_text(encoding="utf-8") + " ", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "Gate 1-A approval is stale"):
            approve_skill1_subgate(
                self.job, "gate_1b", self.gate_1b_decisions(result), "reviewed"
            )

    def test_gate_1a_correction_rebuilds_classified_library_view(self):
        result = self.run_reviewable_research()
        decision = self.gate_1a_decisions(result)["assets"][0]
        asset = result["asset_classification"]["assets"][0]
        decision["correction"] = {
            "summary": "Target product package is clearly visible.",
            "primary_category": "product_showcase", "secondary_categories": [],
            "subjects": ["product package"],
            "product_identity": {
                "status": "target", "confidence": 0.99,
                "evidence": ["Approved package is visible."],
            },
            "body_parts": [], "actions": ["holding package"], "risks": [],
            "multiple_semantic_stages": False,
            "text_overlays": {
                "original_subtitles": False, "promotion": False,
                "watermark": False, "other": [],
            },
            "category_confidence": 0.98, "continue_to_shots": True,
            "visible_evidence": ["Package and brand face the camera."],
        }

        approve_skill1_subgate(
            self.job, "gate_1a", {"assets": [decision]}, "corrected"
        )

        corrected = json.loads(
            (self.job / "artifacts/01_research/asset_classification.json").read_text(encoding="utf-8")
        )["assets"][0]
        self.assertEqual(corrected["categories"], ["product_showcase"])
        filename = f'{asset["source_id"]}__{Path(asset["source_file"]).name}'
        self.assertTrue((self.job / "artifacts/01_research/classified_library/product_showcase" / filename).is_symlink())
        self.assertFalse((self.job / "artifacts/01_research/classified_library/pain_problem" / filename).exists())

    def test_two_current_subgates_publish_hash_bound_formal_handoff(self):
        result = self.run_reviewable_research(contract=True)
        approve_skill1_subgate(
            self.job, "gate_1a", self.gate_1a_decisions(result), "reviewed"
        )
        approve_skill1_subgate(
            self.job, "gate_1b", self.gate_1b_decisions(result), "reviewed"
        )

        handoff = package_skill1_handoff(self.job)

        self.assertEqual(
            set(item["artifact_id"] for item in handoff["artifacts"]),
            {
                "product_facts_ref", "source_manifest", "asset_classification",
                "shot_manifest", "selection", "materials", "purpose_match_index",
                "replacement_pools", "material_coverage", "material_gap_report",
                "source_integrity",
            },
        )
        formal_shot = json.loads(
            (self.job / "artifacts/01_research/shot_manifest.json").read_text(encoding="utf-8")
        )["shots"][0]
        self.assertEqual(formal_shot["review_status"], "approved")
        self.assertTrue(formal_shot["eligible_for_downstream"])
        integrity = json.loads(
            (self.job / "artifacts/01_research/evidence/source_integrity.json").read_text(encoding="utf-8")
        )
        self.assertEqual(integrity["status"], "passed")
        self.assertEqual(validate_skill1_handoff(self.job, load_job(self.job)), handoff)

    def test_skill2_loader_accepts_only_the_current_hash_bound_skill1_package(self):
        result = self.run_reviewable_research(contract=True)
        approve_skill1_subgate(
            self.job, "gate_1a", self.gate_1a_decisions(result), "reviewed"
        )
        approve_skill1_subgate(
            self.job, "gate_1b", self.gate_1b_decisions(result), "reviewed"
        )
        package_skill1_handoff(self.job)

        loaded = load_skill2_inputs(self.job, load_job(self.job))

        self.assertEqual(loaded["product_facts"]["facts"][0]["fact_id"], "fact_001")
        self.assertEqual(
            set(loaded["artifacts"]),
            {
                "product_facts_ref", "source_manifest", "asset_classification",
                "shot_manifest", "selection", "materials", "purpose_match_index",
                "replacement_pools", "material_coverage", "material_gap_report",
                "source_integrity",
            },
        )

        index = self.job / "artifacts/01_research/purpose_match_index.json"
        index.write_text(index.read_text(encoding="utf-8") + " ", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "purpose match index hash mismatch"):
            load_skill2_inputs(self.job, load_job(self.job))

    def test_skill2_route_builder_publishes_schema_bound_summary_and_all_evaluations(self):
        result = self.run_reviewable_research(contract=True)
        approve_skill1_subgate(
            self.job, "gate_1a", self.gate_1a_decisions(result), "reviewed"
        )
        approve_skill1_subgate(
            self.job, "gate_1b", self.gate_1b_decisions(result), "reviewed"
        )
        package_skill1_handoff(self.job)
        job = json.loads((self.job / "job.json").read_text(encoding="utf-8"))
        job["target_duration_us"] = 30_000_000
        job["variant_count"] = 10
        (self.job / "job.json").write_text(json.dumps(job), encoding="utf-8")

        completed = subprocess.run(
            [sys.executable, "-m", "tiktok_remix", "scripts", "routes", str(self.job)],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        output = {
            "material_capability_summary": json.loads((self.job / "artifacts/02_proposal/material_capability_summary.json").read_text(encoding="utf-8")),
            "structure_routes": json.loads((self.job / "artifacts/02_proposal/structure_routes.json").read_text(encoding="utf-8")),
        }

        self.assertEqual(len(output["structure_routes"]["evaluations"]), 8)
        self.assertEqual(output["material_capability_summary"]["variant_count"], 10)
        self.assertTrue((self.job / "artifacts/02_proposal/material_capability_summary.json").is_file())
        self.assertTrue((self.job / "artifacts/02_proposal/structure_routes.json").is_file())
        self.assertTrue((self.job / "reviews/gate_02/structure_routes.html").is_file())
        self.assertTrue((self.job / "artifacts/02_proposal/schemas/material-capability-summary.schema.json").is_file())
        self.assertTrue((self.job / "artifacts/02_proposal/schemas/structure-routes.schema.json").is_file())

    def test_formal_gate_one_approval_requires_current_skill1_handoff(self):
        result = self.run_reviewable_research(contract=True)
        commit_research_transaction(self.job, result["transaction"])
        self.configure_workflow()
        start(
            self.job,
            stage_runners={"01_research": lambda job: run_research_stage(
                job, probe=self.fake_probe, render=self.fake_render,
            )},
        )
        result = {
            "asset_classification": json.loads((self.job / "artifacts/01_research/asset_classification.json").read_text(encoding="utf-8")),
            "shot_manifest": json.loads((self.job / "artifacts/01_research/shot_manifest.json").read_text(encoding="utf-8")),
        }

        with self.assertRaisesRegex(ValueError, "formal Skill 1 handoff required"):
            approve_workflow(self.job, "gate_01", "approved", "reviewed")

        approve_skill1_subgate(
            self.job, "gate_1a", self.gate_1a_decisions(result), "reviewed"
        )
        approve_skill1_subgate(
            self.job, "gate_1b", self.gate_1b_decisions(result), "reviewed"
        )
        package_skill1_handoff(self.job)

        approval = approve_workflow(self.job, "gate_01", "approved", "reviewed")
        self.assertEqual(approval["status"], "approved")


class WholeAssetClassificationTests(unittest.TestCase):
    def test_replacement_pool_interleaves_sources_before_reusing_one_source(self):
        def entry(shot_id, source_id):
            return {
                "shot_id": shot_id, "candidate_id": "candidate_" + shot_id[-1] * 16,
                "source_id": source_id, "start_us": 0, "end_us": 1_000_000,
                "visually_qualified": True,
                "facets": {
                    "primary_use": "Problem", "micro_use": "standing_difficulty",
                    "body_parts": ["knee"], "actions": ["standing"],
                    "action_stage": "process", "identity_status": "none",
                    "shot_scale": "medium", "angle": "front",
                },
            }

        entries = [entry("shot_a1", "source_a"), entry("shot_a2", "source_a"), entry("shot_b1", "source_b")]
        shots = [{
            "shot_id": item["shot_id"],
            "visual": {
                "subject_variant": item["shot_id"],
                "composition": "single subject",
            },
        } for item in entries]

        pool = _replacement_pools(entries, shots)[0]

        self.assertEqual(
            [item["source_id"] for item in pool["candidates"]],
            ["source_a", "source_b", "source_a"],
        )

    def test_purpose_index_query_applies_must_prefer_and_exclude_facets(self):
        index = {"entries": [
            {
                "shot_id": "shot_close", "visually_qualified": True,
                "facets": {"body_parts": ["knee"], "shot_scale": "close", "risk_level": "normal"},
            },
            {
                "shot_id": "shot_medium", "visually_qualified": True,
                "facets": {"body_parts": ["knee"], "shot_scale": "medium", "risk_level": "normal"},
            },
            {
                "shot_id": "shot_high_risk", "visually_qualified": True,
                "facets": {"body_parts": ["knee"], "shot_scale": "close", "risk_level": "high"},
            },
        ]}

        matches = material_standardizer.query_purpose_index(
            index,
            must={"body_parts": "knee"},
            prefer={"shot_scale": "close"},
            exclude={"risk_level": "high"},
        )

        self.assertEqual([item["shot_id"] for item in matches], ["shot_close", "shot_medium"])

    def test_visual_asset_without_observation_fails_closed_instead_of_using_filename(self):
        source = {
            "source_id": "source_001", "kind": "video",
            "source_relative_path": "product_showcase_demo.mov",
            "sha256": "a" * 64, "size_bytes": 10, "source_mtime_ns": 1,
            "media_type": "video/quicktime",
        }

        result = classify_asset(source, None)

        self.assertEqual(result["categories"], ["manual_review"])
        self.assertEqual(result["primary_category"], "manual_review")
        self.assertEqual(result["secondary_categories"], [])
        self.assertEqual(result["category_confidence"], 0)
        self.assertFalse(result["continue_to_shots"])
        self.assertEqual(result["evidence_basis"], "missing_visual_review")

    def test_classified_library_uses_multiple_symlinks_without_copying_source(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source.mov"
            source.write_bytes(b"source-bytes")
            view = root / "classified_library"
            asset = {
                "source_id": "source_001", "source_file": "source.mov",
                "source_sha256": sha256_file(source),
                "size_bytes": source.stat().st_size,
                "source_mtime_ns": source.stat().st_mtime_ns,
                "categories": ["pain_problem", "lifestyle"],
            }

            index = create_classified_library(
                view, [asset], {"source_001": source}
            )

            pain = view / "pain_problem/source_001__source.mov"
            lifestyle = view / "lifestyle/source_001__source.mov"
            self.assertTrue(pain.is_symlink())
            self.assertTrue(lifestyle.is_symlink())
            self.assertEqual(pain.resolve(), source.resolve())
            self.assertEqual(lifestyle.resolve(), source.resolve())
            self.assertEqual(index["categories"]["pain_problem"][0]["target_sha256"], sha256_file(source))
            self.assertEqual(source.read_bytes(), b"source-bytes")

    def test_classified_library_rejects_path_traversal_source_id(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source.mov"
            source.write_bytes(b"source-bytes")
            asset = {
                "source_id": "../../escape", "source_file": "source.mov",
                "source_sha256": sha256_file(source),
                "size_bytes": source.stat().st_size,
                "source_mtime_ns": source.stat().st_mtime_ns,
                "categories": ["pain_problem"],
            }

            with self.assertRaisesRegex(ValueError, "invalid classified source id"):
                create_classified_library(
                    root / "classified_library", [asset], {"../../escape": source}
                )

            self.assertFalse((root.parent / "escape__source.mov").exists())


class MaterialPrepareTests(unittest.TestCase):
    def test_still_image_contact_sheet_uses_a_single_image_frame(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("FFmpeg tools not available")
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "source.ppm"
            output = Path(temp_dir) / "sheet.jpg"
            source.write_bytes(b"P6\n2 2\n255\n" + b"\xff\x00\x00" * 4)

            render_still_contact_sheet(source, output)
            checked = subprocess.run(
                ["ffprobe", "-v", "error", "-show_format", str(output)],
                check=False,
                capture_output=True,
            )

            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertGreater(output.stat().st_size, 0)

    def test_scene_times_and_segments_are_normalized(self):
        stderr = (
            "[Parsed_showinfo_1] n:0 pts:200 pts_time:0.2\n"
            "[Parsed_showinfo_1] n:1 pts:5000 pts_time:5\n"
            "[Parsed_showinfo_1] n:2 pts:12600 pts_time:12.6\n"
        )

        self.assertEqual(parse_scene_times(stderr), [0.2, 5.0, 12.6])
        self.assertEqual(
            normalize_segments(13.0, [0.2, 5.0, 12.6]),
            [
                {"start": 0.0, "end": 5.0},
                {"start": 5.0, "end": 9.0},
                {"start": 9.0, "end": 13.0},
            ],
        )

    def test_prepare_writes_scene_candidates_and_contact_sheets(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job_dir = root / "job"
            source_dir = root / "source"
            materials_dir = job_dir / "materials"
            materials_dir.mkdir(parents=True)
            source_dir.mkdir()
            (source_dir / "demo.mov").write_bytes(b"source")
            (materials_dir / "scan.json").write_text(
                json.dumps(
                    {
                        "version": "2.0",
                        "source_dir": str(source_dir),
                        "files": [
                            {
                                "source_file": "demo.mov",
                                "sha256": "a" * 64,
                                "duplicate_of": None,
                                "issues": [],
                                "duration": 8.0,
                                "width": 1920,
                                "height": 1080,
                                "fps": 30.0,
                                "has_audio": True,
                            }
                        ],
                    }
                )
            )

            def render(_, output, __, ___):
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(b"jpg")

            result = prepare_materials(
                job_dir,
                detect=lambda *_: [3.0],
                render=render,
            )

            self.assertEqual(result["version"], "2.0")
            self.assertEqual(
                [(item["start"], item["end"]) for item in result["candidates"]],
                [(0.0, 3.0), (3.0, 8.0)],
            )
            candidate = result["candidates"][0]
            self.assertEqual(candidate["candidate_id"], "candidate_001")
            self.assertEqual(candidate["suggested_category"], None)
            self.assertIsNone(candidate["category"])
            self.assertIsNone(candidate["quality_score"])
            self.assertTrue(candidate["crop"]["review_required"])
            self.assertTrue((job_dir / candidate["contact_sheet"]).is_file())


class MaterialBuildTests(unittest.TestCase):
    def test_build_rejects_source_path_outside_scanned_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job_dir = root / "job"
            materials_dir = job_dir / "materials"
            source_dir = root / "source"
            materials_dir.mkdir(parents=True)
            source_dir.mkdir()
            (root / "outside.mov").write_bytes(b"outside")
            scan = {
                "version": "2.0",
                "source_dir": str(source_dir),
                "files": [
                    {
                        "source_file": "../outside.mov",
                        "sha256": "a" * 64,
                        "duplicate_of": None,
                        "issues": [],
                        "duration": 3.0,
                        "width": 1080,
                        "height": 1920,
                        "fps": 30.0,
                        "has_audio": False,
                    }
                ],
            }
            selection = {
                "version": "2.0",
                "scene_threshold": 0.28,
                "rejected": [],
                "candidates": [
                    {
                        "candidate_id": "candidate_001",
                        "source_file": "../outside.mov",
                        "start": 0.0,
                        "end": 3.0,
                        "contact_sheet": "materials/analysis/candidate_001.jpg",
                        "suggested_category": "Demo",
                        "category_confidence": 0.9,
                        "category": "Demo",
                        "tags": ["product"],
                        "quality_score": 80,
                        "quality_issues": [],
                        "quality_approved": False,
                        "crop": {
                            "mode": "center",
                            "focal_x": None,
                            "confidence": None,
                            "review_required": False,
                            "approved": False,
                        },
                        "licensed": True,
                    }
                ],
            }
            (materials_dir / "scan.json").write_text(json.dumps(scan))
            (materials_dir / "selection.json").write_text(
                json.dumps(selection)
            )

            result = build_materials(
                job_dir,
                run=lambda _: self.fail("ffmpeg must not run"),
            )

            self.assertEqual(result["clips"], [])
            self.assertIn(
                "source path outside source directory",
                result["rejected"][0]["issues"],
            )

    def test_candidate_issues_rejects_incomplete_visual_review(self):
        scan = {
            "source_file": "demo.mov",
            "duration": 5.0,
            "width": 1920,
            "height": 1080,
            "duplicate_of": None,
            "issues": [],
        }
        candidate = {
            "source_file": "demo.mov",
            "start": 0.0,
            "end": 5.0,
            "category": "Demo",
            "licensed": True,
            "category_confidence": 0.9,
            "tags": ["wash"],
            "quality_score": 80,
            "quality_issues": [],
            "crop": {
                "mode": "subject",
                "focal_x": None,
                "confidence": 0.9,
                "review_required": False,
                "approved": False,
            },
        }

        self.assertIn(
            "landscape focal_x is invalid",
            candidate_issues(scan, candidate),
        )

    def test_candidate_issues_allows_millisecond_probe_rounding(self):
        scan = {
            "duration": 4.650833,
            "width": 1080,
            "height": 1920,
            "duplicate_of": None,
            "issues": [],
        }
        candidate = {
            "start": 0.0,
            "end": 4.651,
            "category": "Product",
            "licensed": True,
            "category_confidence": 0.9,
            "tags": ["bottle"],
            "quality_score": 80,
            "quality_issues": [],
        }

        self.assertNotIn(
            "invalid segment: 0.0-4.651",
            candidate_issues(scan, candidate),
        )

    def test_check_reports_missing_material_inventory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_legacy_job(Path(temp_dir), "product_001")

            self.assertEqual(
                check_materials(job_dir),
                ["materials.json not found"],
            )

    def test_check_rejects_non_object_material_inventory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_legacy_job(Path(temp_dir), "product_001")
            (job_dir / "materials" / "materials.json").write_text("[]")

            self.assertEqual(
                check_materials(job_dir),
                ["materials.json must be an object"],
            )

    def test_check_rejects_non_list_clips(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_legacy_job(Path(temp_dir), "product_001")
            (job_dir / "materials" / "materials.json").write_text(
                '{"clips": {}}'
            )

            self.assertEqual(check_materials(job_dir), ["clips must be a list"])

    def test_check_rejects_non_object_clip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = make_legacy_job(Path(temp_dir), "product_001")
            (job_dir / "materials" / "materials.json").write_text(
                '{"clips": [null]}'
            )

            self.assertEqual(
                check_materials(job_dir),
                ["clip 0 must be an object"],
            )

    def test_scan_cli_names_missing_ffprobe(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job_dir = make_legacy_job(root / "jobs", "product_001")
            source_dir = root / "source"
            source_dir.mkdir()

            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tiktok_remix",
                    "materials",
                    "scan",
                    str(job_dir),
                    str(source_dir),
                ],
                cwd=ROOT,
                env={**os.environ, "PATH": ""},
                check=False,
                capture_output=True,
                text=True,
            )

            self.assertEqual(result.returncode, 1)
            self.assertEqual(
                result.stderr.strip(),
                "error: ffprobe not found on PATH",
            )

    def test_material_cli_runs_scan_build_and_check(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            bin_dir = root / "bin"
            source_dir = root / "source"
            job_dir = make_legacy_job(root / "jobs", "product_001")
            bin_dir.mkdir()
            source_dir.mkdir()
            (source_dir / "clip.mov").write_bytes(b"source")
            (bin_dir / "ffprobe").write_text(
                "#!/bin/sh\n"
                "cat <<'JSON'\n"
                '{"streams":[{"codec_type":"video","width":1080,'
                '"height":1920,"avg_frame_rate":"30/1"},'
                '{"codec_type":"audio"}],"format":{"duration":"3.0"}}\n'
                "JSON\n"
            )
            (bin_dir / "ffmpeg").write_text(
                "#!/bin/sh\n"
                "for last; do :; done\n"
                "if [ \"$last\" = \"-\" ]; then\n"
                "  echo '[showinfo] pts_time:0.2' >&2\n"
                "  exit 0\n"
                "fi\n"
                ": > \"$last\"\n"
            )
            (bin_dir / "ffprobe").chmod(0o755)
            (bin_dir / "ffmpeg").chmod(0o755)
            environment = {
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
            }

            scan_result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tiktok_remix",
                    "materials",
                    "scan",
                    str(job_dir),
                    str(source_dir),
                ],
                cwd=ROOT,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
            )
            selection_path = job_dir / "materials" / "selection.json"
            prepare_result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tiktok_remix",
                    "materials",
                    "prepare",
                    str(job_dir),
                ],
                cwd=ROOT,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
            )
            selection = json.loads(selection_path.read_text())
            selection["candidates"][0].update(
                {
                    "suggested_category": "Demo",
                    "category_confidence": 0.9,
                    "category": "Demo",
                    "tags": ["wash"],
                    "quality_score": 85,
                    "licensed": True,
                }
            )
            selection_path.write_text(json.dumps(selection))
            build_result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tiktok_remix",
                    "materials",
                    "build",
                    str(job_dir),
                ],
                cwd=ROOT,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
            )
            check_result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tiktok_remix",
                    "materials",
                    "check",
                    str(job_dir),
                ],
                cwd=ROOT,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
            )

            self.assertEqual((scan_result.returncode, scan_result.stdout.strip()), (0, "scanned 1"))
            self.assertEqual((prepare_result.returncode, prepare_result.stdout.strip()), (0, "prepared 1"))
            self.assertEqual((build_result.returncode, build_result.stdout.strip()), (0, "built 1"))
            self.assertEqual((check_result.returncode, check_result.stdout.strip()), (0, "valid"))
            self.assertIn(
                "Candidates: 1",
                (job_dir / "materials" / "material_report.md").read_text(),
            )

    def test_build_materials_writes_ai_reviewed_landscape_clip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job_dir = root / "job"
            materials_dir = job_dir / "materials"
            source_dir = root / "source"
            materials_dir.mkdir(parents=True)
            source_dir.mkdir()
            (source_dir / "a.mov").write_bytes(b"source")
            scan = {
                "version": "2.0",
                "source_dir": str(source_dir),
                "files": [
                    {
                        "source_file": "a.mov",
                        "sha256": "a" * 64,
                        "duplicate_of": None,
                        "issues": [],
                        "duration": 3.0,
                        "width": 1920,
                        "height": 1080,
                        "fps": 30.0,
                        "has_audio": True,
                    }
                ],
            }
            selection = {
                "version": "2.0",
                "scene_threshold": 0.28,
                "rejected": [],
                "candidates": [
                    {
                        "candidate_id": "candidate_001",
                        "source_file": "a.mov",
                        "start": 0.0,
                        "end": 3.0,
                        "contact_sheet": "materials/analysis/candidate_001.jpg",
                        "suggested_category": "Demo",
                        "category_confidence": 0.92,
                        "category": "Demo",
                        "tags": ["wash", "foam"],
                        "quality_score": 86,
                        "quality_issues": [],
                        "quality_approved": False,
                        "crop": {
                            "mode": "subject",
                            "focal_x": 0.75,
                            "confidence": 0.9,
                            "review_required": False,
                            "approved": False,
                        },
                        "licensed": True,
                    }
                ],
            }
            (materials_dir / "scan.json").write_text(json.dumps(scan))
            (materials_dir / "selection.json").write_text(json.dumps(selection))
            commands = []

            def fake_run(command):
                commands.append(command)
                Path(command[-1]).write_bytes(b"video")

            result = build_materials(job_dir, run=fake_run)
            clip = result["clips"][0]
            output = job_dir / clip["file"]

            self.assertEqual(clip["candidate_id"], "candidate_001")
            self.assertEqual((clip["source_start"], clip["source_end"]), (0.0, 3.0))
            self.assertEqual(clip["quality_score"], 86)
            self.assertEqual(clip["crop_mode"], "subject")
            self.assertEqual(clip["review_status"], "approved")
            self.assertTrue(output.is_file())
            self.assertFalse(output.with_name("clip_001.part.mp4").exists())
            self.assertEqual(
                json.loads((materials_dir / "materials.json").read_text()),
                result,
            )
            self.assertIn(
                "crop=608:1080:1136:0,scale=1080:1920,fps=30",
                commands[0],
            )

    def test_candidate_issues_rejects_unsafe_inputs(self):
        scan = {
            "source_file": "Demo/a.mov",
            "duration": 5.0,
            "width": 1080,
            "height": 1920,
            "duplicate_of": None,
            "issues": [],
        }
        candidate = {
            "source_file": "Demo/a.mov",
            "start": 0.0,
            "end": 5.0,
            "suggested_category": "Demo",
            "category_confidence": 0.9,
            "category": "Demo",
            "tags": ["wash"],
            "quality_score": 80,
            "quality_issues": [],
            "quality_approved": False,
            "crop": {
                "mode": "center",
                "focal_x": None,
                "confidence": 1.0,
                "review_required": False,
                "approved": False,
            },
            "licensed": True,
        }
        cases = [
            ({"licensed": None}, "license not confirmed"),
            ({"category": None}, "category not confirmed"),
            ({"category": "Unknown"}, "invalid category: Unknown"),
            ({"quality_score": None}, "quality score not provided"),
            ({"quality_score": 101}, "quality score outside 0-100"),
        ]

        for update, expected in cases:
            with self.subTest(update=update):
                self.assertIn(
                    expected,
                    candidate_issues(scan, {**candidate, **update}),
                )

        self.assertIn(
            "landscape crop requires approval",
            candidate_issues(
                {**scan, "width": 1920, "height": 1080},
                {
                    **candidate,
                    "crop": {
                        "mode": "subject",
                        "focal_x": 0.5,
                        "confidence": 0.5,
                        "review_required": True,
                        "approved": False,
                    },
                },
            ),
        )
        self.assertIn(
            "duplicate source",
            candidate_issues({**scan, "duplicate_of": "other.mov"}, candidate),
        )
        self.assertIn(
            "invalid segment: 0.0-7.0",
            candidate_issues(
                scan,
                {**candidate, "end": 7.0},
            ),
        )

    def test_build_ffmpeg_command_normalizes_portrait_segment(self):
        command = build_ffmpeg_command(
            Path("/source/input.mov"),
            Path("/output/clip_001.part.mp4"),
            1.25,
            5.75,
        )

        self.assertEqual(
            command,
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                "/source/input.mov",
                "-ss",
                "1.25",
                "-t",
                "4.5",
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
                "-vf",
                "scale=1080:1920:force_original_aspect_ratio=increase,"
                "crop=1080:1920,fps=30",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                "/output/clip_001.part.mp4",
            ],
        )

    def test_build_ffmpeg_command_focal_crops_landscape_segment(self):
        command = build_ffmpeg_command(
            Path("/source/input.mov"),
            Path("/output/clip_001.part.mp4"),
            0.0,
            3.0,
            width=1920,
            height=1080,
            focal_x=0.75,
        )

        self.assertIn(
            "crop=608:1080:1136:0,scale=1080:1920,fps=30",
            command,
        )


if __name__ == "__main__":
    unittest.main()
