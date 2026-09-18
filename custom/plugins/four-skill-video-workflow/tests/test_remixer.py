import json
import hashlib
import importlib.util
import os
import platform
import subprocess
import sys
from collections import Counter
from itertools import combinations
import shutil
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

from tiktok_remix.audio import write_audio_metadata
from tiktok_remix import editor_handoff
from tiktok_remix import remixer as remixer_module
from tiktok_remix import jianying_ui
from tiktok_remix import __main__ as remix_cli
from tiktok_remix.remixer import (
    batch_report,
    fingerprint_inputs,
    load_version_state,
    load_audio_variants,
    plan_edit,
    plan_batch,
    render_versions,
    run_batch,
    resume_stage,
    sequence_similarity,
    write_version_state,
)
from tiktok_remix.render import inspect_output, render_timeline
from tiktok_remix.framework import init_job
from tiktok_remix.editor_handoff import (
    build_jianying_package,
    capcut_compile_spec,
    handoff_capcut,
)
from tiktok_remix.jianying_ui import (
    STEPS,
    check_jianying_environment,
    run_jianying_queue,
)
from tiktok_remix.packaging_contract import PORTABLE_CAPABILITIES

ROOT = Path(__file__).parents[1]
VALID_MUSIC_BRIEF = {
    "moods": ["energetic"],
    "energy": 4,
    "bpm_range": [100, 120],
    "instrumental_required": True,
}


def capability_registry_fixture():
    def target(name, version, capabilities, template_sha256):
        return {
            "profile_id": {
                "hyperframes": "hyperframes-0.1.2",
                "capcut": "macos-capcut-9.1",
                "jianying": "windows-jianying-runtime-profile",
            }[name],
            "app": {"name": name, "version": version},
            "adapter": {"name": f"{name}-adapter", "version": "1.0"},
            "template_sha256": template_sha256,
            "environment": {"os": "test"},
            "capabilities": capabilities,
            "native_mappings": {},
            "evidence_hashes": {"evidence": "c" * 64},
            "verified_at": "2026-07-29T00:00:00Z",
        }

    return {
        "version": "1.0",
        "targets": {
            "hyperframes": target(
                "hyperframes", "0.1.2",
                {item: "preview_supported" for item in PORTABLE_CAPABILITIES}, "a" * 64,
            ),
            "capcut": target(
                "capcut", "9.1",
                {item: "verified_native" for item in PORTABLE_CAPABILITIES}, "a" * 64,
            ),
            "jianying": target(
                "jianying", "10.7",
                {item: "verified_native" for item in PORTABLE_CAPABILITIES}, "b" * 64,
            ),
        },
    }


class RemixerRuntimeContractTests(unittest.TestCase):
    def test_core_runtime_lives_in_smart_remixer_skill_code_directory(self):
        code_dir = ROOT / "skills" / "tiktok-smart-remixer" / "code"
        remixer_path = code_dir / "remixer.py"
        render_path = code_dir / "render.py"

        self.assertTrue(remixer_path.exists())
        self.assertTrue(render_path.exists())
        spec = importlib.util.spec_from_file_location(
            "smart_remixer_runtime_contract",
            remixer_path,
        )
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        self.assertEqual(
            module.sequence_similarity(("Hook", "Demo", "CTA"), ("Hook", "Proof")),
            1 / 3,
        )

    def test_handoff_runtime_lives_in_smart_remixer_skill_code_directory(self):
        code_dir = ROOT / "skills" / "tiktok-smart-remixer" / "code"
        editor_path = code_dir / "editor_handoff.py"
        jianying_path = code_dir / "jianying_ui.py"

        self.assertTrue(editor_path.exists())
        self.assertTrue(jianying_path.exists())
        editor_spec = importlib.util.spec_from_file_location(
            "smart_remixer_editor_handoff_runtime_contract",
            editor_path,
        )
        self.assertIsNotNone(editor_spec)
        self.assertIsNotNone(editor_spec.loader)
        editor_module = importlib.util.module_from_spec(editor_spec)
        editor_spec.loader.exec_module(editor_module)

        jianying_spec = importlib.util.spec_from_file_location(
            "smart_remixer_jianying_ui_runtime_contract",
            jianying_path,
        )
        self.assertIsNotNone(jianying_spec)
        self.assertIsNotNone(jianying_spec.loader)
        jianying_module = importlib.util.module_from_spec(jianying_spec)
        jianying_spec.loader.exec_module(jianying_module)

        self.assertTrue(editor_module._safe_component("version_001"))
        self.assertFalse(editor_module._safe_component("../version_001"))
        self.assertIn("verify_tracks", jianying_module.STEPS)


def ready_jianying_probes():
    return {
        "os_name": "Windows",
        "process_verified": True,
        "version": "10.7",
        "expected_version": "10.7",
        "draft_format": "encrypted",
        "input_unlocked": True,
        "window_rect": (0, 0, 1920, 1080),
        "expected_window_rect": (0, 0, 1920, 1080),
        "display_scale": 1.0,
        "expected_display_scale": 1.0,
        "evidence_verified": True,
    }


def verified_jianying_step(step, manifest=None):
    evidence = {"step": step, "verified": True}
    if manifest is None:
        return evidence
    segments = sorted(
        (
            segment["timeline_start_us"], track_index, segment_index,
            track["type"], segment,
        )
        for track_index, track in enumerate(manifest["tracks"])
        for segment_index, segment in enumerate(track["segments"])
    )
    tracks = {kind: [] for kind in ("video", "overlay", "voice", "music")}
    for start, _, _, track_type, segment in segments:
        tracks[track_type].append({
            "media_name": Path(segment["path"]).name,
            "start_us": start,
            "duration_us": segment["duration_us"],
            "editable": True,
        })
    snapshot = {
        "tracks": tracks,
        "subtitle": [{"text": "subtitles.srt", "editable": True}],
    }
    if step == "create_blank_draft":
        evidence["blank_draft_id"] = manifest["draft_name"]
    elif step == "import_media_srt":
        evidence.update(
            media_count=len({
                segment["path"] for track in manifest["tracks"]
                for segment in track["segments"]
            }),
            srt_imported=True,
        )
    elif step == "assemble_order":
        evidence["native_snapshot"] = snapshot
    elif step == "save":
        evidence["save_marker"] = "Saved"
    elif step == "reopen":
        evidence.update(
            reopened=True,
            native_draft_id=manifest["draft_name"],
            persisted=True,
            native_snapshot=snapshot,
        )
    elif step == "verify_tracks":
        counts = {kind: len(items) for kind, items in tracks.items()}
        counts["subtitle"] = 1
        evidence.update(
            track_counts=counts,
            editable={
                "video": True, "overlay": True, "voice": True,
                "music": True, "subtitle": True,
            },
            reopened=True,
            native_draft_id=manifest["draft_name"],
            native_snapshot=snapshot,
        )
    return evidence


def load_schema(name: str) -> dict:
    return json.loads((ROOT / "schemas" / f"{name}.schema.json").read_text())


class RemixerSchemaTests(unittest.TestCase):
    def test_timeline_contract_is_editor_neutral(self):
        schema = load_schema("timeline")
        self.assertEqual(
            set(schema["required"]),
            {
                "version", "video_id", "seed", "template_id",
                "input_fingerprint", "canvas", "duration_us", "tracks",
                "selection_signature", "similarity",
            },
        )
        self.assertNotIn("capcut", json.dumps(schema).lower())
        self.assertNotIn("jianying", json.dumps(schema).lower())

    def test_batch_count_is_limited_to_five_through_one_hundred(self):
        schema = load_schema("remix-batch")
        count = schema["properties"]["requested_count"]
        self.assertEqual((count["minimum"], count["maximum"]), (5, 100))

    def test_timeline_nested_contract_rejects_incomplete_segments(self):
        schema = load_schema("timeline")
        canvas = schema["properties"]["canvas"]
        track = schema["properties"]["tracks"]["items"]
        segment = track["properties"]["segments"]["items"]
        time_range = schema["$defs"]["time_range"]
        transform = segment["properties"]["transform"]
        provenance = segment["properties"]["provenance"]

        self.assertFalse(schema["additionalProperties"])
        self.assertFalse(canvas["additionalProperties"])
        self.assertFalse(track["additionalProperties"])
        self.assertFalse(segment["additionalProperties"])
        self.assertFalse(time_range["additionalProperties"])
        self.assertFalse(transform["additionalProperties"])
        self.assertFalse(provenance["additionalProperties"])
        self.assertEqual(set(canvas["required"]), {"width", "height"})
        self.assertEqual(
            track["properties"]["type"]["enum"],
            ["video", "voice", "music", "caption", "text", "overlay"],
        )
        self.assertEqual(
            set(segment["required"]),
            {"segment_id", "source_range", "timeline_range", "volume", "transform", "provenance"},
        )
        self.assertEqual(set(time_range["required"]), {"start_us", "end_us"})
        self.assertEqual(time_range["properties"]["start_us"]["type"], "integer")
        self.assertEqual(time_range["properties"]["end_us"]["type"], "integer")
        self.assertEqual(time_range["properties"]["start_us"]["minimum"], 0)
        self.assertEqual(time_range["properties"]["end_us"]["minimum"], 0)
        self.assertTrue({"x", "y", "scale_x", "scale_y", "rotation_deg"} <= set(transform["required"]))
        self.assertTrue({"source_id", "source_fingerprint"} <= set(provenance["required"]))
        self.assertEqual(provenance["properties"]["source_id"]["minLength"], 1)
        self.assertEqual(provenance["properties"]["source_fingerprint"]["minLength"], 1)


def write_valid_remix_inputs(job_dir: Path, clip_count: int = 40) -> None:
    categories = ("Hook", "Problem", "Product", "Demo", "Result", "CTA")
    music_bytes = b"m"
    clips = []
    for index in range(clip_count):
        clip_id = f"clip_{index + 1:03d}"
        relative_file = f"materials/clips/{clip_id}.mp4"
        media_path = job_dir / relative_file
        media_path.parent.mkdir(parents=True, exist_ok=True)
        media_path.write_bytes(b"x")
        digest = hashlib.sha256(media_path.read_bytes()).hexdigest()
        clips.append(
            {
                "clip_id": clip_id,
                "file": relative_file,
                "category": categories[index % len(categories)],
                "duration": 3.0,
                "width": 1080,
                "height": 1920,
                "quality_score": 80,
                "licensed": True,
                "status": "ready",
                "review_status": "approved",
                "sha256": digest,
            }
        )
    inputs = {
        "materials/materials.json": {"version": "2.0", "clips": clips},
        "scripts/script.json": {
            "version": "1.0",
            "script_id": "script_001",
            "template": "remix",
            "approved": True,
            "segments": [
                {
                    "segment_id": f"seg_{index + 1:03d}",
                    "role": category,
                    "material_category": category,
                    "target_duration": 1.0,
                    "text": f"Line {index + 1}.",
                }
                for index, category in enumerate(categories)
            ],
        },
        "audio/timings.json": {
            "version": "1.0",
            "duration": 6.0,
            "segments": [
                {
                    "segment_id": f"seg_{index + 1:03d}",
                    "start": float(index),
                    "end": float(index + 1),
                    "text": f"Line {index + 1}.",
                }
                for index in range(len(categories))
            ],
        },
        "audio/music_plan.json": {
            "version": "1.0",
            "script_id": "script_001",
            "brief": VALID_MUSIC_BRIEF,
            "variants": [
                {
                    "variant_id": "version_001",
                    "music_id": "music_001",
                    "file": "audio/music.wav",
                    "license": "internal-test",
                    "sha256": hashlib.sha256(music_bytes).hexdigest(),
                    "source_start": 0.0,
                    "duration": 6.0,
                    "match_score": 88,
                    "match_reason": "clean test pulse",
                }
            ],
        },
        "templates/remix.json": {
            "template_id": "remix_001",
            "canvas": {"width": 1080, "height": 1920},
        },
    }
    for relative_path, payload in inputs.items():
        (job_dir / relative_path).write_text(json.dumps(payload), encoding="utf-8")
    (job_dir / "audio" / "voice.wav").write_bytes(b"v")
    (job_dir / "audio" / "music.wav").write_bytes(music_bytes)
    (job_dir / "audio" / "captions.srt").write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nCaption\n",
        encoding="utf-8",
    )


def make_plannable_job(root: Path, clip_count: int = 40) -> Path:
    job_dir = root / "remix_test"
    job_dir.mkdir()
    for name in ("materials", "scripts", "audio", "templates", "render"):
        (job_dir / name).mkdir()
    (job_dir / "job.json").write_text('{"job_id":"remix_test"}')
    (job_dir / "product.md").write_text("# remix_test\n")
    write_valid_remix_inputs(job_dir, clip_count=clip_count)
    return job_dir


def make_v2_edit_job(root: Path, candidates_per_category: int = 6) -> Path:
    job_dir = init_job(root, "edit_test")
    (job_dir / "artifacts/05_assets_audio/assets").mkdir(parents=True)
    (job_dir / "job.json").write_text(json.dumps({
        "schema_version": "1.0.0", "job_id": "edit_test",
        "workflow_version": "2.0.0", "created_at": "2026-08-03T00:00:00Z",
        "product_ref": {"product_id": "edit_test"}, "platform": "tiktok",
        "language": "en-US", "canvas": {"width": 1080, "height": 1920},
        "fps": 30, "target_duration_us": 6_000_000, "variant_count": 5,
        "runtimes": {"ffmpeg": "ffmpeg", "hyperframes": None, "capcut": None},
        "templates": {"audio": None, "packaging": None, "capcut": None},
        "extensions": {},
    }), encoding="utf-8")
    categories = ("Hook", "Problem", "Product", "Demo", "Result", "CTA")
    candidates, sources = [], []
    for category_index, category in enumerate(categories):
        for candidate_index in range(candidates_per_category):
            number = category_index * candidates_per_category + candidate_index + 1
            source_id = f"video_{number:03d}"
            candidate_id = f"candidate_{number:016x}"
            candidates.append({
                "candidate_id": candidate_id, "decision_key": f"{source_id}:0:2000000",
                "source_id": source_id, "source_file": f"{source_id}.mp4",
                "start_us": 0, "end_us": 2_000_000, "duration_us": 2_000_000,
                "contact_sheet": f"reviews/gate_01/materials/{candidate_id}.jpg",
                "primary_use": category, "tags": [], "visible_reasons": [category],
                "quality_score": 80, "priority": "normal", "risk_labels": [],
                "selection_status": "pending_review", "claim_authorized": False,
                "width": 1080, "height": 1920, "fps": 30.0, "has_audio": False,
            })
            source_path = job_dir / "source" / f"{source_id}.mp4"
            source_path.parent.mkdir(exist_ok=True)
            source_path.write_bytes(number.to_bytes(2, "big"))
            sources.append({
                "source_id": source_id, "kind": "video",
                "original_path": str(source_path),
                "source_relative_path": f"{source_id}.mp4",
                "sha256": hashlib.sha256(source_path.read_bytes()).hexdigest(),
                "size_bytes": source_path.stat().st_size, "media_type": "video/mp4",
            })
    materials = {
        "schema_version": "1.0.0", "artifact_id": "materials", "job_id": "edit_test",
        "revision": 1, "generated_at": "2026-08-03T00:00:00Z",
        "produced_by": {"stage": "01_research", "module": "tiktok-material-standardizer", "version": "2.0.0"},
        "input_refs": [{"ref_type": "source", "ref_id": item["source_id"]} for item in sources],
        "extensions": {}, "version": "2.0", "clips": [], "candidates": candidates,
        "rejected": [],
    }
    scenes = []
    for index, category in enumerate(categories, 1):
        candidate = candidates[(index - 1) * candidates_per_category]
        scenes.append({
            "scene_id": f"scene_{index:03d}", "segment_id": f"seg_{index:03d}",
            "fact_refs": [], "candidate_id": candidate["candidate_id"], "source_id": candidate["source_id"],
            "source_range": {"start_us": 0, "end_us": 1_000_000},
            "timeline_range": {"start_us": (index - 1) * 1_000_000, "end_us": index * 1_000_000},
            "visible_action": category, "sound_anchor": {"kind": "VOICE", "cue": category, "at_us": (index - 1) * 1_000_000},
            "transition": {"in": "cut", "out": "cut"}, "keyframes": [], "effects": [], "stickers": [],
            "voice_delivery": {"pace": "fast", "emotion": "clear", "emphasis": category},
            "compliance_risks": [], "emotional_rhythm": "steady",
        })
    scene_plan = {
        "schema_version": "1.0.0", "artifact_id": "scene_plan", "job_id": "edit_test",
        "revision": 1, "generated_at": "2026-08-03T00:00:00Z",
        "produced_by": {"stage": "04_scene_plan", "module": "tiktok-script-builder", "version": "2.0.0"},
        "input_refs": [{"ref_type": "artifact", "ref_id": "materials", "revision": 1}, {"ref_type": "artifact", "ref_id": "script", "revision": 1}],
        "extensions": {}, "version": "1.0", "scene_plan_id": "scene_plan_001",
        "script_id": "script_001", "script_revision": 1, "target_duration_us": 6_000_000,
        "scenes": scenes,
    }
    timings = {"version": "2.0", "duration_us": 6_000_000, "segments": [
        {"segment_id": f"seg_{index:03d}", "start_us": (index - 1) * 1_000_000,
         "end_us": index * 1_000_000, "duration_us": 1_000_000, "text": category}
        for index, category in enumerate(categories, 1)
    ]}
    asset_specs = (("voice_001", "voice", b"voice"), ("caption_001", "caption", b"caption"), ("music_001", "music", b"music"))
    assets = []
    for asset_id, kind, content in asset_specs:
        suffix = ".srt" if kind == "caption" else ".wav"
        relative = f"artifacts/05_assets_audio/assets/{asset_id}{suffix}"
        (job_dir / relative).write_bytes(content)
        assets.append({
            "asset_id": asset_id, "kind": kind, "file": relative,
            "sha256": hashlib.sha256(content).hexdigest(), "size_bytes": len(content),
            "duration_us": 6_000_000,
            **({"licensed": True, "instrumental": True, "license": "test", "source": "test"} if kind == "music" else {}),
        })
    asset_manifest = {
        "schema_version": "1.0.0", "artifact_id": "asset_manifest", "job_id": "edit_test",
        "revision": 1, "generated_at": "2026-08-03T00:00:00Z",
        "produced_by": {"stage": "05_assets_audio", "module": "tiktok-audio-builder", "version": "2.0.0"},
        "input_refs": [{"ref_type": "artifact", "ref_id": "audio_plan", "revision": 1}],
        "extensions": {}, "version": "1.0", "assets": assets,
    }
    manifest = {"schema_version": "1.0.0", "manifest_id": "manifest_edit_test", "job_id": "edit_test", "revision": 1, "sources": sources, "extensions": {}}
    for relative, payload in (
        ("inputs/manifest.json", manifest),
        ("artifacts/01_research/materials.json", materials),
        ("artifacts/04_scene_plan/scene_plan.json", scene_plan),
        ("artifacts/05_assets_audio/timings.json", timings),
        ("artifacts/05_assets_audio/asset_manifest.json", asset_manifest),
    ):
        (job_dir / relative).write_text(json.dumps(payload), encoding="utf-8")
    return job_dir


class RemixerPlanningTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temporary_directory.name)

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_single_voice_never_reads_multi_voice_handoff(self):
        job_dir = make_v2_edit_job(self.temp_path)
        handoff = job_dir / "audio/audio_handoff.json"
        handoff.parent.mkdir(exist_ok=True)
        handoff.write_text("{", encoding="utf-8")

        self.assertEqual(load_audio_variants(job_dir), [])
        self.assertEqual(load_audio_variants(job_dir, mode="material_swap"), [])

    def test_explicit_voice_variant_reuses_shared_fail_closed_validator(self):
        job_dir = make_v2_edit_job(self.temp_path)
        assets = [{"slot_id": "slot_001", "voice_id": "af_bella"}]
        with mock.patch(
            "tiktok_remix.multi_voice.load_validated_audio_handoff",
            return_value={"assets": assets},
        ) as validate:
            self.assertEqual(load_audio_variants(job_dir, mode="voice_variant"), assets)
            validate.assert_called_once_with(job_dir)
        with mock.patch(
            "tiktok_remix.multi_voice.load_validated_audio_handoff",
            side_effect=ValueError("hash mismatch"),
        ):
            with self.assertRaisesRegex(ValueError, "multi-voice handoff"):
                load_audio_variants(job_dir, mode="voice_variant")

        handoff = job_dir / "audio/audio_handoff.json"
        handoff.parent.mkdir(exist_ok=True)
        handoff.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "multi-voice handoff"):
            load_audio_variants(job_dir, mode="voice_variant")

    def test_plan_edit_writes_single_truth_and_variant_timelines(self):
        job_dir = make_v2_edit_job(self.temp_path)

        result = plan_edit(job_dir, count=5, mode="material_swap")

        self.assertTrue((job_dir / "artifacts/06_edit/edit_decisions.json").is_file())
        self.assertTrue((job_dir / "artifacts/06_edit/batch_manifest.json").is_file())
        for variant_id in result["variants"]:
            self.assertTrue((job_dir / f"renders/variants/{variant_id}/timeline.json").is_file())
        self.assertFalse((job_dir / "render").exists())

    def test_plan_edit_is_deterministic_and_excludes_product_mismatch(self):
        job_dir = make_v2_edit_job(self.temp_path)
        materials_path = job_dir / "artifacts/01_research/materials.json"
        materials = json.loads(materials_path.read_text())
        mismatched = next(item for item in materials["candidates"] if item["primary_use"] == "Product")
        mismatched["risk_labels"] = ["product_mismatch"]
        materials_path.write_text(json.dumps(materials), encoding="utf-8")

        first = plan_edit(job_dir, count=5, mode="material_swap")
        first_decisions = json.loads((job_dir / "artifacts/06_edit/edit_decisions.json").read_text())["decisions"]
        signatures = [item["selection_signature"] for item in first_decisions]
        selected = {
            scene["candidate_id"] for item in first_decisions for scene in item["scenes"]
        }
        shutil.rmtree(job_dir / "artifacts/06_edit")
        (job_dir / "artifacts/06_edit").mkdir()
        shutil.rmtree(job_dir / "renders/variants")
        (job_dir / "renders/variants").mkdir()
        second = plan_edit(job_dir, count=5, mode="material_swap")

        second_decisions = json.loads((job_dir / "artifacts/06_edit/edit_decisions.json").read_text())["decisions"]
        self.assertEqual(signatures, [item["selection_signature"] for item in second_decisions])
        self.assertEqual(len(signatures), len(set(signatures)))
        self.assertNotIn(mismatched["candidate_id"], selected)

    def test_plan_edit_shortage_leaves_no_partial_batch(self):
        job_dir = make_v2_edit_job(self.temp_path)
        materials_path = job_dir / "artifacts/01_research/materials.json"
        materials = json.loads(materials_path.read_text())
        for item in materials["candidates"]:
            if item["primary_use"] == "CTA":
                item["selection_status"] = "ineligible"
        materials_path.write_text(json.dumps(materials), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "found 0 valid variants"):
            plan_edit(job_dir, count=5, mode="material_swap")

        self.assertFalse((job_dir / "artifacts/06_edit/edit_decisions.json").exists())
        self.assertFalse(any((job_dir / "renders/variants").iterdir()))

    def test_plan_edit_rejects_unapproved_explicit_variant_mode(self):
        job_dir = make_v2_edit_job(self.temp_path)

        for mode in ("voice_variant", "music_variant", "package_variant", "random_filter"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "variant mode is not approved"):
                plan_edit(job_dir, count=5, mode=mode)

    def test_plan_edit_rejects_approved_mode_without_real_variant_executor(self):
        job_dir = make_v2_edit_job(self.temp_path)
        job_path = job_dir / "job.json"
        job = json.loads(job_path.read_text())
        job["extensions"] = {"variant_modes": {"voice_variant": {"approved": True}}}
        job_path.write_text(json.dumps(job), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "variant mode is not implemented"):
            plan_edit(job_dir, count=5, mode="voice_variant")

    def test_plan_edit_rejects_mutated_formal_source_before_writing(self):
        job_dir = make_v2_edit_job(self.temp_path)
        manifest = json.loads((job_dir / "inputs/manifest.json").read_text())
        Path(manifest["sources"][0]["original_path"]).write_bytes(b"mutated")

        with self.assertRaisesRegex(ValueError, "source .* mismatch"):
            plan_edit(job_dir, count=5, mode="material_swap")

        self.assertFalse((job_dir / "artifacts/06_edit/edit_decisions.json").exists())

    def test_plan_edit_cache_revalidates_timeline_hash_and_binding(self):
        job_dir = make_v2_edit_job(self.temp_path)
        first = plan_edit(job_dir, count=5, mode="material_swap")
        timeline_path = job_dir / "renders/variants/version_001/timeline.json"
        original = timeline_path.read_bytes()
        timeline = json.loads(original)
        timeline["input_fingerprint"] = "0" * 64
        timeline_path.write_text(json.dumps(timeline), encoding="utf-8")

        second = plan_edit(job_dir, count=5, mode="material_swap")

        self.assertEqual(
            {key: first[key] for key in ("run_id", "input_fingerprint", "variants")},
            {key: second[key] for key in ("run_id", "input_fingerprint", "variants")},
        )
        self.assertEqual(timeline_path.read_bytes(), original)

    def test_plan_edit_cache_rejects_coherent_ineligible_candidate_forgery(self):
        cases = {
            "product_mismatch": {"risk_labels": ["product_mismatch"]},
            "ineligible": {"selection_status": "ineligible"},
            "low_quality": {"quality_score": 69},
            "wrong_category": {"primary_use": "CTA"},
            "too_short": {"duration_us": 999_999, "end_us": 999_999},
            "not_portrait": {"width": 1920, "height": 1080},
            "unknown_source": {"source_id": "missing_source"},
        }
        for case_number, (name, mutation) in enumerate(cases.items(), 1):
            with self.subTest(name=name):
                root = self.temp_path / f"coherent-forgery-{case_number}"
                root.mkdir()
                job_dir = make_v2_edit_job(root)
                materials_path = job_dir / "artifacts/01_research/materials.json"
                materials = json.loads(materials_path.read_text())
                forged = dict(materials["candidates"][0])
                forged.update(mutation)
                forged["candidate_id"] = f"candidate_{0xdead000000000000 + case_number:016x}"
                forged["decision_key"] = f"forged:{case_number}"
                materials["candidates"].append(forged)
                materials_path.write_text(json.dumps(materials), encoding="utf-8")
                plan_edit(job_dir, count=5, mode="material_swap")

                edit_path = job_dir / "artifacts/06_edit/edit_decisions.json"
                batch_path = job_dir / "artifacts/06_edit/batch_manifest.json"
                timeline_path = job_dir / "renders/variants/version_001/timeline.json"
                edit = json.loads(edit_path.read_text())
                timeline = json.loads(timeline_path.read_text())
                scene = edit["decisions"][0]["scenes"][0]
                segment = next(
                    track for track in timeline["tracks"] if track["type"] == "video"
                )["segments"][0]
                duration_us = scene["timeline_range"]["end_us"] - scene["timeline_range"]["start_us"]
                source_range = {
                    "start_us": forged["start_us"],
                    "end_us": forged["start_us"] + duration_us,
                }
                scene.update({
                    "candidate_id": forged["candidate_id"],
                    "source_id": forged["source_id"],
                    "source_range": source_range,
                })
                segment["source_range"] = source_range
                segment["provenance"].update({
                    "candidate_id": forged["candidate_id"],
                    "source_id": forged["source_id"],
                })
                signature = json.loads(edit["decisions"][0]["selection_signature"])
                signature[0] = forged["candidate_id"]
                signature = json.dumps(signature, separators=(",", ":"))
                edit["decisions"][0]["selection_signature"] = signature
                timeline["selection_signature"] = signature
                edit_path.write_text(json.dumps(edit), encoding="utf-8")
                timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
                batch = json.loads(batch_path.read_text())
                batch["edit_decisions"]["sha256"] = hashlib.sha256(edit_path.read_bytes()).hexdigest()
                batch["decisions"][0]["timeline_sha256"] = hashlib.sha256(timeline_path.read_bytes()).hexdigest()
                batch_path.write_text(json.dumps(batch), encoding="utf-8")

                plan_edit(job_dir, count=5, mode="material_swap")

                rebuilt = json.loads(edit_path.read_text())
                self.assertNotEqual(
                    rebuilt["decisions"][0]["scenes"][0]["candidate_id"],
                    forged["candidate_id"],
                )

    def test_plan_edit_cache_rejects_coherent_video_fingerprint_forgery(self):
        job_dir = make_v2_edit_job(self.temp_path)
        plan_edit(job_dir, count=5, mode="material_swap")
        timeline_path = job_dir / "renders/variants/version_001/timeline.json"
        original = timeline_path.read_bytes()
        timeline = json.loads(original)
        video = next(track for track in timeline["tracks"] if track["type"] == "video")
        video["segments"][0]["provenance"]["source_fingerprint"] = "0" * 64
        timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
        batch_path = job_dir / "artifacts/06_edit/batch_manifest.json"
        batch = json.loads(batch_path.read_text())
        batch["decisions"][0]["timeline_sha256"] = hashlib.sha256(timeline_path.read_bytes()).hexdigest()
        batch_path.write_text(json.dumps(batch), encoding="utf-8")

        plan_edit(job_dir, count=5, mode="material_swap")

        self.assertEqual(timeline_path.read_bytes(), original)

    def test_plan_edit_cache_requires_unique_manifest_source_binding(self):
        job_dir = make_v2_edit_job(self.temp_path)
        manifest_path = job_dir / "inputs/manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["sources"].append(dict(manifest["sources"][0]))
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        plan_edit(job_dir, count=5, mode="material_swap")
        edit_path = job_dir / "artifacts/06_edit/edit_decisions.json"
        self.assertEqual(json.loads(edit_path.read_text())["revision"], 1)

        plan_edit(job_dir, count=5, mode="material_swap")

        self.assertEqual(json.loads(edit_path.read_text())["revision"], 2)

    def test_plan_edit_cache_rejects_coherent_duplicate_variant_forgery(self):
        job_dir = make_v2_edit_job(self.temp_path)
        plan_edit(job_dir, count=5, mode="material_swap")
        edit_path = job_dir / "artifacts/06_edit/edit_decisions.json"
        batch_path = job_dir / "artifacts/06_edit/batch_manifest.json"
        timeline_path = job_dir / "renders/variants/version_002/timeline.json"
        edit = json.loads(edit_path.read_text())
        timeline = json.loads(timeline_path.read_text())
        edit["decisions"][1]["scenes"] = json.loads(json.dumps(edit["decisions"][0]["scenes"]))
        edit["decisions"][1]["selection_signature"] = edit["decisions"][0]["selection_signature"]
        edit["decisions"][1]["similarity"] = 1.0
        first_timeline = json.loads(
            (job_dir / "renders/variants/version_001/timeline.json").read_text()
        )
        replacement_video = json.loads(json.dumps(
            next(track for track in first_timeline["tracks"] if track["type"] == "video")
        ))
        for index, track in enumerate(timeline["tracks"]):
            if track["type"] == "video":
                timeline["tracks"][index] = replacement_video
                break
        timeline["selection_signature"] = edit["decisions"][0]["selection_signature"]
        timeline["similarity"] = 1.0
        edit_path.write_text(json.dumps(edit), encoding="utf-8")
        timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
        batch = json.loads(batch_path.read_text())
        batch["edit_decisions"]["sha256"] = hashlib.sha256(edit_path.read_bytes()).hexdigest()
        batch["decisions"][1]["timeline_sha256"] = hashlib.sha256(timeline_path.read_bytes()).hexdigest()
        batch_path.write_text(json.dumps(batch), encoding="utf-8")

        plan_edit(job_dir, count=5, mode="material_swap")

        rebuilt = json.loads(edit_path.read_text())
        self.assertNotEqual(
            rebuilt["decisions"][0]["selection_signature"],
            rebuilt["decisions"][1]["selection_signature"],
        )

    def test_plan_edit_publish_failure_rolls_back_whole_existing_group(self):
        job_dir = make_v2_edit_job(self.temp_path)
        plan_edit(job_dir, count=5, mode="material_swap")
        tracked = [
            job_dir / "artifacts/06_edit/edit_decisions.json",
            job_dir / "artifacts/06_edit/batch_manifest.json",
            *(job_dir / f"renders/variants/version_{index:03d}/timeline.json" for index in range(1, 6)),
        ]
        before = {path: path.read_bytes() for path in tracked}
        materials_path = job_dir / "artifacts/01_research/materials.json"
        materials = json.loads(materials_path.read_text())
        materials["revision"] += 1
        materials_path.write_text(json.dumps(materials), encoding="utf-8")
        real_replace = os.replace
        calls = 0

        def fail_third(source, destination):
            nonlocal calls
            calls += 1
            if calls == 3:
                raise OSError("injected third publish failure")
            return real_replace(source, destination)

        with mock.patch("tiktok_remix.remixer.os.replace", side_effect=fail_third):
            with self.assertRaisesRegex(OSError, "third publish failure"):
                plan_edit(job_dir, count=5, mode="material_swap")

        self.assertEqual({path: path.read_bytes() for path in tracked}, before)

    def test_v2_timeline_and_batch_require_stage_six_bindings(self):
        job_dir = make_v2_edit_job(self.temp_path)
        batch = plan_edit(job_dir, count=5, mode="material_swap")
        timeline = json.loads((job_dir / "renders/variants/version_001/timeline.json").read_text())
        timeline_schema = load_schema("timeline")
        batch_schema = load_schema("remix-batch")

        for field in ("mode", "edit_decision_id", "locks"):
            invalid = dict(timeline)
            invalid.pop(field)
            self.assertFalse(remixer_module.schema_matches(invalid, timeline_schema), field)
        for field in ("variants", "mode", "decisions"):
            invalid = dict(batch)
            invalid.pop(field, None)
            self.assertFalse(remixer_module.schema_matches(invalid, batch_schema), field)

    def test_run_edit_stage_returns_schema_bound_outputs(self):
        job_dir = make_v2_edit_job(self.temp_path)

        result = remixer_module.run_edit_stage(job_dir)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(result["outputs"]), 7)
        self.assertEqual(result["validation"]["report_path"], "reviews/gate_05/06_edit.validation.json")

    def test_audio_builder_pauses_have_continuous_real_video_coverage(self):
        job_dir = make_plannable_job(self.temp_path)
        script = json.loads((job_dir / "scripts" / "script.json").read_text())
        result = write_audio_metadata(
            job_dir,
            script,
            [1.0] * len(script["segments"]),
            120,
            VALID_MUSIC_BRIEF,
            [],
            [],
            0,
        )
        input_fingerprint = fingerprint_inputs(job_dir)

        timeline = plan_batch(job_dir, 5)["versions"][0]
        video = next(track for track in timeline["tracks"] if track["type"] == "video")
        ranges = [segment["timeline_range"] for segment in video["segments"]]

        self.assertEqual(result["duration"], 6.6)
        self.assertEqual(
            ranges,
            [
                {"start_us": 0, "end_us": 1_120_000},
                {"start_us": 1_120_000, "end_us": 2_240_000},
                {"start_us": 2_240_000, "end_us": 3_360_000},
                {"start_us": 3_360_000, "end_us": 4_480_000},
                {"start_us": 4_480_000, "end_us": 5_600_000},
                {"start_us": 5_600_000, "end_us": 6_600_000},
            ],
        )
        self.assertEqual(timeline["duration_us"], 6_600_000)
        self.assertEqual(fingerprint_inputs(job_dir), input_fingerprint)
        self.assertEqual(
            [segment["source_range"] for segment in video["segments"]],
            [
                {"start_us": 0, "end_us": end - start}
                for start, end in (
                    (0, 1_120_000),
                    (1_120_000, 2_240_000),
                    (2_240_000, 3_360_000),
                    (3_360_000, 4_480_000),
                    (4_480_000, 5_600_000),
                    (5_600_000, 6_600_000),
                )
            ],
        )

    def test_pause_coverage_is_included_in_clip_duration_eligibility(self):
        job_dir = make_plannable_job(self.temp_path)
        script = json.loads((job_dir / "scripts" / "script.json").read_text())
        write_audio_metadata(
            job_dir,
            script,
            [1.0] * len(script["segments"]),
            120,
            VALID_MUSIC_BRIEF,
            [],
            [],
            0,
        )
        materials_path = job_dir / "materials" / "materials.json"
        materials = json.loads(materials_path.read_text())
        for clip in materials["clips"]:
            if clip["category"] == "Hook":
                clip["duration"] = 1.0
        materials_path.write_text(json.dumps(materials), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "found 0 valid variants"):
            plan_batch(job_dir, 5)

    def test_approved_storyboard_controls_shot_windows_and_baseline_sources(self):
        job_dir = make_plannable_job(self.temp_path)
        (job_dir / "scripts" / "storyboard_plan.json").write_text(
            json.dumps(
                {
                    "status": "approved_gate_c",
                    "shots": [
                        {
                            "shot_id": "shot_001",
                            "category": "Hook",
                            "clip_id": "clip_001",
                            "timeline_in": 0.0,
                            "timeline_out": 0.5,
                        },
                        {
                            "shot_id": "shot_002",
                            "category": "Hook",
                            "clip_id": "clip_007",
                            "timeline_in": 0.5,
                            "timeline_out": 1.0,
                        },
                        *[
                            {
                                "shot_id": f"shot_{index + 2:03d}",
                                "category": category,
                                "clip_id": f"clip_{index + 1:03d}",
                                "timeline_in": float(index),
                                "timeline_out": float(index + 1),
                            }
                            for index, category in enumerate(
                                ("Problem", "Product", "Demo", "Result", "CTA"),
                                1,
                            )
                        ],
                    ],
                }
            ),
            encoding="utf-8",
        )

        timeline = plan_batch(job_dir, 5)["versions"][0]
        video = next(track for track in timeline["tracks"] if track["type"] == "video")

        self.assertEqual(len(video["segments"]), 7)
        self.assertEqual(
            [segment["timeline_range"] for segment in video["segments"][:2]],
            [
                {"start_us": 0, "end_us": 500_000},
                {"start_us": 500_000, "end_us": 1_000_000},
            ],
        )
        self.assertEqual(
            [
                segment["provenance"]["source_id"]
                for segment in video["segments"][:2]
            ],
            ["clip_001", "clip_007"],
        )

    def test_fingerprint_hashes_formal_inputs_and_referenced_music(self):
        job_dir = make_plannable_job(self.temp_path)
        paths = (
            "audio/captions.srt",
            "audio/music_plan.json",
            "audio/timings.json",
            "audio/voice.wav",
            "materials/materials.json",
            "scripts/script.json",
            "templates/remix.json",
        )
        expected = hashlib.sha256(
            b"".join((job_dir / path).read_bytes() for path in paths)
            + (job_dir / "audio" / "music.wav").read_bytes()
        ).hexdigest()

        self.assertEqual(fingerprint_inputs(job_dir), expected)

    def test_music_mutation_changes_fingerprint_and_resume_eligibility(self):
        job_dir = make_plannable_job(self.temp_path)
        before = fingerprint_inputs(job_dir)
        version_dir = job_dir / "render" / "version_001"
        write_version_state(
            version_dir,
            {"status": "planned", "input_fingerprint": before},
        )

        (job_dir / "audio" / "music.wav").write_bytes(b"changed")
        after = fingerprint_inputs(job_dir)

        self.assertNotEqual(after, before)
        self.assertEqual(resume_stage(version_dir, after), "plan")

    def test_plan_includes_selected_music_track(self):
        job_dir = make_plannable_job(self.temp_path)

        timeline = plan_batch(job_dir, 5)["versions"][0]

        music = next(track for track in timeline["tracks"] if track["type"] == "music")
        segment = music["segments"][0]
        self.assertEqual(segment["provenance"]["source_id"], "audio/music.wav")
        self.assertEqual(
            segment["provenance"]["source_fingerprint"],
            hashlib.sha256(b"m").hexdigest(),
        )
        self.assertEqual(segment["source_range"], {"start_us": 0, "end_us": 6_000_000})
        self.assertEqual(segment["timeline_range"], {"start_us": 0, "end_us": 6_000_000})
        self.assertEqual(segment["volume"], 0.18)

    def test_plan_supports_voice_only_when_music_variants_are_empty(self):
        job_dir = make_plannable_job(self.temp_path)
        music_plan = job_dir / "audio" / "music_plan.json"
        payload = json.loads(music_plan.read_text())
        payload["variants"] = []
        music_plan.write_text(json.dumps(payload), encoding="utf-8")

        timeline = plan_batch(job_dir, 5)["versions"][0]

        self.assertFalse(any(track["type"] == "music" for track in timeline["tracks"]))
        self.assertTrue(any(track["type"] == "voice" for track in timeline["tracks"]))

    def test_plan_rejects_malformed_music_variant_shapes(self):
        for index, variants in enumerate((None, {}, "version_001", [None])):
            with self.subTest(variants=variants):
                root = self.temp_path / f"variants-shape-{index}"
                root.mkdir()
                job_dir = make_plannable_job(root)
                music_plan = job_dir / "audio" / "music_plan.json"
                payload = json.loads(music_plan.read_text())
                payload["variants"] = variants
                music_plan.write_text(json.dumps(payload), encoding="utf-8")

                with self.assertRaisesRegex(
                    ValueError, "music_plan.variants must be a list of objects"
                ):
                    plan_batch(job_dir, 5)

    def test_plan_rejects_non_object_music_plan(self):
        job_dir = make_plannable_job(self.temp_path)
        (job_dir / "audio" / "music_plan.json").write_text(
            "[]", encoding="utf-8"
        )

        with self.assertRaisesRegex(ValueError, "music_plan must be an object"):
            plan_batch(job_dir, 5)

    def test_plan_enforces_audio_builder_music_variant_contract(self):
        cases = (
            ("variant_id", None, "missing required field: variant_id"),
            ("music_id", None, "missing required field: music_id"),
            ("file", None, "missing required field: file"),
            ("license", None, "missing required field: license"),
            ("sha256", None, "missing required field: sha256"),
            ("source_start", None, "missing required field: source_start"),
            ("duration", None, "missing required field: duration"),
            ("match_score", None, "missing required field: match_score"),
            ("match_reason", None, "missing required field: match_reason"),
            ("variant_id", "audio_variant_001", "invalid music variant id"),
            ("variant_id", "version_002", "invalid music variant id"),
            ("sha256", "not-a-sha", "music variant SHA-256 is invalid"),
        )
        for index, (field, value, message) in enumerate(cases):
            with self.subTest(field=field, value=value):
                root = self.temp_path / f"variant-contract-{index}"
                root.mkdir()
                job_dir = make_plannable_job(root)
                music_plan = job_dir / "audio" / "music_plan.json"
                payload = json.loads(music_plan.read_text())
                if value is None:
                    del payload["variants"][0][field]
                else:
                    payload["variants"][0][field] = value
                music_plan.write_text(json.dumps(payload), encoding="utf-8")

                with self.assertRaisesRegex(ValueError, message):
                    plan_batch(job_dir, 5)

    def test_plan_rejects_music_variant_ids_outside_schema_boundaries(self):
        for index, variant_id in enumerate(("version_000", "version_1000")):
            with self.subTest(variant_id=variant_id):
                root = self.temp_path / f"variant-id-boundary-{index}"
                root.mkdir()
                job_dir = make_plannable_job(root)
                music_plan = job_dir / "audio" / "music_plan.json"
                payload = json.loads(music_plan.read_text())
                payload["variants"][0]["variant_id"] = variant_id
                music_plan.write_text(json.dumps(payload), encoding="utf-8")

                with self.assertRaisesRegex(ValueError, "invalid music variant id"):
                    plan_batch(job_dir, 5)

    def test_plan_rejects_malformed_music_variant_field_values(self):
        cases = (
            ("variant_id", 1, "invalid music variant id"),
            ("music_id", "", "music_id is invalid"),
            ("music_id", 1, "music_id is invalid"),
            ("file", 1, "path is invalid"),
            ("license", "", "license is invalid"),
            ("license", 1, "license is invalid"),
            ("match_score", True, "match_score is invalid"),
            ("match_score", -0.1, "match_score is invalid"),
            ("match_score", 100.1, "match_score is invalid"),
            ("match_score", float("inf"), "match_score is invalid"),
            ("match_reason", None, "match_reason is invalid"),
            ("match_reason", 1, "match_reason is invalid"),
        )
        for index, (field, value, message) in enumerate(cases):
            with self.subTest(field=field, value=value):
                root = self.temp_path / f"variant-value-{index}"
                root.mkdir()
                job_dir = make_plannable_job(root)
                music_plan = job_dir / "audio" / "music_plan.json"
                payload = json.loads(music_plan.read_text())
                payload["variants"][0][field] = value
                music_plan.write_text(json.dumps(payload), encoding="utf-8")

                with self.assertRaisesRegex(ValueError, message):
                    plan_batch(job_dir, 5)

    def test_plan_cycles_valid_music_variants_deterministically(self):
        job_dir = make_plannable_job(self.temp_path)
        second_music = job_dir / "audio" / "music-2.wav"
        second_music.write_bytes(b"music-2")
        music_plan = job_dir / "audio" / "music_plan.json"
        payload = json.loads(music_plan.read_text())
        second = dict(
            payload["variants"][0],
            variant_id="version_002",
            music_id="music_002",
            file="audio/music-2.wav",
            sha256=hashlib.sha256(b"music-2").hexdigest(),
        )
        payload["variants"].append(second)
        music_plan.write_text(json.dumps(payload), encoding="utf-8")

        versions = plan_batch(job_dir, 5)["versions"]
        selected = [
            next(track for track in version["tracks"] if track["type"] == "music")[
                "segments"
            ][0]["provenance"]["source_id"]
            for version in versions
        ]

        self.assertEqual(
            selected,
            [
                "audio/music.wav",
                "audio/music-2.wav",
                "audio/music.wav",
                "audio/music-2.wav",
                "audio/music.wav",
            ],
        )

    def test_plan_accepts_verified_absolute_music_from_formal_plan(self):
        job_dir = make_plannable_job(self.temp_path)
        outside = self.temp_path / "outside.wav"
        outside.write_bytes(b"outside")
        music_plan = job_dir / "audio" / "music_plan.json"
        payload = json.loads(music_plan.read_text())
        payload["variants"][0]["file"] = str(outside)
        payload["variants"][0]["sha256"] = hashlib.sha256(b"outside").hexdigest()
        music_plan.write_text(json.dumps(payload), encoding="utf-8")

        timeline = plan_batch(job_dir, 5)["versions"][0]

        music = next(track for track in timeline["tracks"] if track["type"] == "music")
        self.assertEqual(
            music["segments"][0]["provenance"]["source_id"],
            str(outside.resolve()),
        )

    def test_plan_rejects_relative_music_path_that_escapes_job(self):
        job_dir = make_plannable_job(self.temp_path)
        outside = self.temp_path / "outside.wav"
        outside.write_bytes(b"outside")
        music_plan = job_dir / "audio" / "music_plan.json"
        payload = json.loads(music_plan.read_text())
        payload["variants"][0]["file"] = "../outside.wav"
        payload["variants"][0]["sha256"] = hashlib.sha256(b"outside").hexdigest()
        music_plan.write_text(json.dumps(payload), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "outside job inputs"):
            plan_batch(job_dir, 5)

    def test_plan_rejects_missing_changed_or_short_selected_music(self):
        cases = (
            ("invalid path", "path is invalid"),
            ("directory", "does not exist"),
            ("missing", "does not exist"),
            ("changed", "SHA-256 mismatch"),
            ("short", "shorter than the timeline"),
        )
        for name, message in cases:
            with self.subTest(name=name):
                root = self.temp_path / name
                root.mkdir()
                job_dir = make_plannable_job(root)
                music_plan = job_dir / "audio" / "music_plan.json"
                payload = json.loads(music_plan.read_text())
                if name == "invalid path":
                    payload["variants"][0]["file"] = ""
                    music_plan.write_text(json.dumps(payload), encoding="utf-8")
                elif name == "directory":
                    payload["variants"][0]["file"] = "audio"
                    music_plan.write_text(json.dumps(payload), encoding="utf-8")
                elif name == "missing":
                    (job_dir / "audio" / "music.wav").unlink()
                elif name == "changed":
                    (job_dir / "audio" / "music.wav").write_bytes(b"changed")
                else:
                    payload["variants"][0]["duration"] = 5.9
                    music_plan.write_text(json.dumps(payload), encoding="utf-8")

                with self.assertRaisesRegex(ValueError, message):
                    plan_batch(job_dir, 5)
                self.assertFalse(any((job_dir / "render").iterdir()))

    def test_plan_rejects_invalid_music_source_start(self):
        for index, value in enumerate((True, -0.1, "0", None, float("nan"))):
            with self.subTest(value=value):
                root = self.temp_path / f"source-start-{index}"
                root.mkdir()
                job_dir = make_plannable_job(root)
                music_plan = job_dir / "audio" / "music_plan.json"
                payload = json.loads(music_plan.read_text())
                payload["variants"][0]["source_start"] = value
                music_plan.write_text(json.dumps(payload), encoding="utf-8")

                with self.assertRaisesRegex(ValueError, "source_start"):
                    plan_batch(job_dir, 5)

    def test_plan_rejects_invalid_music_duration(self):
        for index, value in enumerate((True, 0, -1, "6", None, float("inf"))):
            with self.subTest(value=value):
                root = self.temp_path / f"duration-{index}"
                root.mkdir()
                job_dir = make_plannable_job(root)
                music_plan = job_dir / "audio" / "music_plan.json"
                payload = json.loads(music_plan.read_text())
                payload["variants"][0]["duration"] = value
                music_plan.write_text(json.dumps(payload), encoding="utf-8")

                with self.assertRaisesRegex(ValueError, "duration"):
                    plan_batch(job_dir, 5)

    def test_plan_uses_declared_music_interval_that_covers_timeline(self):
        job_dir = make_plannable_job(self.temp_path)
        music_plan = job_dir / "audio" / "music_plan.json"
        payload = json.loads(music_plan.read_text())
        payload["variants"][0]["source_start"] = 1.25
        music_plan.write_text(json.dumps(payload), encoding="utf-8")

        timeline = plan_batch(job_dir, 5)["versions"][0]

        music = next(track for track in timeline["tracks"] if track["type"] == "music")
        self.assertEqual(
            music["segments"][0]["source_range"],
            {"start_us": 1_250_000, "end_us": 7_250_000},
        )

    def test_plan_rejects_counts_outside_supported_range(self):
        job_dir = make_plannable_job(self.temp_path)
        for count in (0, 4, 101, False, True, 5.0, 5.5, "5"):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "5..100"):
                plan_batch(job_dir, count)

    def test_plan_builds_exactly_five_distinct_timelines(self):
        job_dir = make_plannable_job(self.temp_path)

        batch = plan_batch(job_dir, 5)

        self.assertEqual(batch["requested_count"], 5)
        self.assertEqual(len(batch["versions"]), 5)
        self.assertEqual(
            len({version["selection_signature"] for version in batch["versions"]}),
            5,
        )

    def test_same_inputs_and_count_produce_same_timelines(self):
        job_dir = make_plannable_job(self.temp_path)

        first = plan_batch(job_dir, 10)
        shutil.rmtree(job_dir / "render")
        (job_dir / "render").mkdir()
        second = plan_batch(job_dir, 10)

        self.assertEqual(first["versions"], second["versions"])
        self.assertEqual(first["run_id"], second["run_id"])
        self.assertNotEqual(first["run_id"], plan_batch(job_dir, 11)["run_id"])

    def test_sequence_similarity_counts_matching_positions(self):
        self.assertEqual(
            sequence_similarity(
                ("clip_001", "clip_002", "clip_003"),
                ("clip_001", "clip_004", "clip_003"),
            ),
            2 / 3,
        )
        self.assertEqual(
            sequence_similarity(
                ("clip_001", "clip_002", "clip_003", "clip_004", "clip_005"),
                ("clip_001", "clip_002", "clip_003", "clip_004", "clip_006"),
            ),
            0.80,
        )

    def test_planner_accepts_similarity_of_exactly_point_eight(self):
        job_dir = make_plannable_job(self.temp_path, clip_count=60)
        materials_path = job_dir / "materials" / "materials.json"
        script_path = job_dir / "scripts" / "script.json"
        materials = json.loads(materials_path.read_text())
        script = json.loads(script_path.read_text())
        keep = {"Hook": 1, "Problem": 1, "Product": 1, "Demo": 1, "CTA": 10}
        clips = []
        for clip in materials["clips"]:
            if keep.get(clip["category"], 0):
                clips.append(clip)
                keep[clip["category"]] -= 1
        materials["clips"] = clips
        script["segments"] = [
            segment for segment in script["segments"] if segment["material_category"] != "Result"
        ]
        materials_path.write_text(json.dumps(materials), encoding="utf-8")
        script_path.write_text(json.dumps(script), encoding="utf-8")

        batch = plan_batch(job_dir, 10)
        sequences = [
            tuple(segment["provenance"]["source_id"] for segment in timeline["tracks"][0]["segments"])
            for timeline in batch["versions"]
        ]

        self.assertEqual(max(sequence_similarity(left, right) for left, right in combinations(sequences, 2)), 0.80)

    def test_plan_writes_a_manifest_and_each_timeline(self):
        job_dir = make_plannable_job(self.temp_path)

        batch = plan_batch(job_dir, 10)
        run_dir = job_dir / "render" / batch["run_id"]
        manifest = json.loads((run_dir / "batch_manifest.json").read_text())
        timeline = json.loads(
            (run_dir / "versions" / "version_001" / "timeline.roughcut.json").read_text()
        )

        self.assertEqual(manifest, batch)
        self.assertEqual(timeline, batch["versions"][0])

    def test_one_hundred_plans_have_unique_signatures(self):
        job_dir = make_plannable_job(self.temp_path, clip_count=60)

        batch = plan_batch(job_dir, 100)
        signatures = [item["selection_signature"] for item in batch["versions"]]
        sequences = [
            tuple(
                segment["provenance"]["source_id"]
                for segment in item["tracks"][0]["segments"]
            )
            for item in batch["versions"]
        ]
        usage = Counter(clip_id for sequence in sequences for clip_id in sequence)

        self.assertEqual(len(signatures), len(set(signatures)))
        self.assertTrue(
            all(sequence_similarity(left, right) <= 0.80 for left, right in combinations(sequences, 2))
        )
        self.assertTrue(all(len(sequence) == len(set(sequence)) for sequence in sequences))
        self.assertLessEqual(max(usage.values()) - min(usage.values()), 1)
        self.assertFalse(any((job_dir / "render").rglob("*.mp4")))

    def test_hard_eligibility_filters_exclude_invalid_clips(self):
        job_dir = make_plannable_job(self.temp_path, clip_count=120)
        materials_path = job_dir / "materials" / "materials.json"
        materials = json.loads(materials_path.read_text())
        invalid = materials["clips"][:6]
        (job_dir / invalid[0]["file"]).unlink()
        invalid[1]["licensed"] = False
        invalid[2]["status"] = "pending"
        invalid[3]["duration"] = 0.5
        invalid[4]["width"] = 1920
        invalid[5]["quality_score"] = 69
        materials_path.write_text(json.dumps(materials), encoding="utf-8")

        batch = plan_batch(job_dir, 100)
        selected = {
            segment["provenance"]["source_id"]
            for timeline in batch["versions"]
            for segment in timeline["tracks"][0]["segments"]
        }

        self.assertTrue(selected.isdisjoint({clip["clip_id"] for clip in invalid}))

    def test_plans_do_not_reuse_clips_for_repeated_categories(self):
        job_dir = make_plannable_job(self.temp_path, clip_count=12)
        script_path = job_dir / "scripts" / "script.json"
        script = json.loads(script_path.read_text())
        script["segments"][-1]["role"] = "Demo"
        script["segments"][-1]["material_category"] = "Demo"
        script_path.write_text(json.dumps(script), encoding="utf-8")

        batch = plan_batch(job_dir, 10)

        for timeline in batch["versions"]:
            source_ids = [
                segment["provenance"]["source_id"]
                for segment in timeline["tracks"][0]["segments"]
            ]
            self.assertEqual(len(source_ids), len(set(source_ids)))

    def test_small_pool_finds_twenty_three_valid_variants(self):
        job_dir = make_plannable_job(self.temp_path, clip_count=12)

        batch = plan_batch(job_dir, 23)
        categories = {
            clip["clip_id"]: clip["category"]
            for clip in json.loads((job_dir / "materials" / "materials.json").read_text())["clips"]
        }
        sequences = [
            tuple(segment["provenance"]["source_id"] for segment in timeline["tracks"][0]["segments"])
            for timeline in batch["versions"]
        ]

        self.assertEqual(len(sequences), 23)
        self.assertTrue(all(sequence_similarity(left, right) <= 0.80 for left, right in combinations(sequences, 2)))
        self.assertTrue(
            all(
                categories[clip_id] == ("Hook", "Problem", "Product", "Demo", "Result", "CTA")[index]
                for sequence in sequences
                for index, clip_id in enumerate(sequence)
            )
        )

    def test_small_pool_fallback_balances_clip_usage(self):
        job_dir = make_plannable_job(self.temp_path, clip_count=12)

        batch = plan_batch(job_dir, 10)
        usage = Counter(
            segment["provenance"]["source_id"]
            for timeline in batch["versions"]
            for segment in timeline["tracks"][0]["segments"]
        )

        self.assertLessEqual(max(usage.values()) - min(usage.values()), 1)

    def test_uneven_large_pool_finds_balanced_deterministic_variants(self):
        job_dir = make_plannable_job(self.temp_path, clip_count=60)
        materials_path = job_dir / "materials" / "materials.json"
        materials = json.loads(materials_path.read_text())
        keep = {"Hook": 2, "Problem": 10, "Product": 10, "Demo": 10, "Result": 10, "CTA": 10}
        clips = []
        for clip in materials["clips"]:
            if keep[clip["category"]]:
                clips.append(clip)
                keep[clip["category"]] -= 1
        materials["clips"] = clips
        materials_path.write_text(json.dumps(materials), encoding="utf-8")

        first = plan_batch(job_dir, 10)
        sequences = [
            tuple(segment["provenance"]["source_id"] for segment in timeline["tracks"][0]["segments"])
            for timeline in first["versions"]
        ]
        categories = {clip["clip_id"]: clip["category"] for clip in clips}
        shutil.rmtree(job_dir / "render")
        (job_dir / "render").mkdir()
        second = plan_batch(job_dir, 10)

        self.assertEqual(first, second)
        self.assertEqual(len(sequences), len(set(sequences)))
        self.assertTrue(all(sequence_similarity(left, right) <= 0.80 for left, right in combinations(sequences, 2)))
        self.assertTrue(all(len(sequence) == len(set(sequence)) for sequence in sequences))
        for category in ("Hook", "Problem", "Product", "Demo", "Result", "CTA"):
            counts = Counter(clip_id for sequence in sequences for clip_id in sequence if categories[clip_id] == category)
            self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)

    def test_planning_stops_before_render_when_variants_are_insufficient(self):
        job_dir = make_plannable_job(self.temp_path, clip_count=5)

        with self.assertRaisesRegex(ValueError, "requested 10; planner found 0"):
            plan_batch(job_dir, 10)

        self.assertFalse(any((job_dir / "render").rglob("*.mp4")))
        self.assertFalse(any((job_dir / "render").iterdir()))
        self.assertFalse(any((job_dir / "render").rglob("batch_manifest.json")))
        self.assertFalse(any((job_dir / "render").rglob("timeline.json")))

    def test_search_exhaustion_does_not_write_partial_plan_artifacts(self):
        job_dir = make_plannable_job(self.temp_path, clip_count=54)
        script_path = job_dir / "scripts" / "script.json"
        timings_path = job_dir / "audio" / "timings.json"
        script = json.loads(script_path.read_text())
        timings = json.loads(timings_path.read_text())
        script["segments"] = script["segments"][:1]
        timings["segments"] = timings["segments"][:1]
        timings["duration"] = 1.0
        script_path.write_text(json.dumps(script), encoding="utf-8")
        timings_path.write_text(json.dumps(timings), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "requested 10; planner found 9"):
            plan_batch(job_dir, 10)

        self.assertFalse(any((job_dir / "render").iterdir()))
        self.assertFalse(any((job_dir / "render").rglob("batch_manifest.json")))
        self.assertFalse(any((job_dir / "render").rglob("timeline.json")))
        self.assertFalse(any((job_dir / "render").rglob("*.mp4")))


class RemixerStateTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.version_dir = Path(self.temporary_directory.name) / "version_001"

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_missing_state_restarts_at_plan(self):
        self.assertEqual(load_version_state(self.version_dir), {})
        self.assertEqual(resume_stage(self.version_dir, "same"), "plan")

    def test_write_state_replaces_status_without_leaving_temp_file(self):
        write_version_state(self.version_dir, {"status": "planned", "input_fingerprint": "same"})

        self.assertEqual(
            json.loads((self.version_dir / "status.json").read_text()),
            {"status": "planned", "input_fingerprint": "same"},
        )
        self.assertFalse((self.version_dir / "status.json.tmp").exists())

    def test_failed_atomic_replace_keeps_previous_state_and_removes_temp(self):
        write_version_state(self.version_dir, {"status": "planned", "input_fingerprint": "same"})

        with mock.patch("tiktok_remix.io.os.replace", side_effect=OSError("full")):
            with self.assertRaisesRegex(OSError, "full"):
                write_version_state(self.version_dir, {"status": "rendering", "input_fingerprint": "same"})

        self.assertEqual(load_version_state(self.version_dir)["status"], "planned")
        self.assertFalse((self.version_dir / "status.json.tmp").exists())

    def test_failed_fsync_keeps_previous_state_and_removes_temp(self):
        write_version_state(self.version_dir, {"status": "planned", "input_fingerprint": "same"})

        with mock.patch("tiktok_remix.remixer.os.fsync", side_effect=OSError("full")):
            with self.assertRaisesRegex(OSError, "full"):
                write_version_state(self.version_dir, {"status": "rendering", "input_fingerprint": "same"})

        self.assertEqual(load_version_state(self.version_dir)["status"], "planned")
        self.assertFalse((self.version_dir / "status.json.tmp").exists())

    def test_resume_requeues_stale_rendering_version(self):
        write_version_state(self.version_dir, {"status": "rendering", "input_fingerprint": "same"})

        self.assertEqual(resume_stage(self.version_dir, "same"), "render")

    def test_resume_does_not_skip_missing_roughcut(self):
        write_version_state(self.version_dir, {"status": "rendered", "input_fingerprint": "same"})

        self.assertEqual(resume_stage(self.version_dir, "same"), "render")

    def test_changed_fingerprint_restarts_at_plan(self):
        write_version_state(self.version_dir, {"status": "qc_passed", "input_fingerprint": "old"})

        self.assertEqual(resume_stage(self.version_dir, "new"), "plan")

    def test_qc_state_requires_an_accepted_qc_report_before_skip(self):
        write_version_state(self.version_dir, {"status": "qc_passed", "input_fingerprint": "same"})

        self.assertEqual(resume_stage(self.version_dir, "same"), "render")
        (self.version_dir / "roughcut.mp4").write_bytes(b"video")
        self.assertEqual(resume_stage(self.version_dir, "same"), "qc")
        (self.version_dir / "qc.json").write_text("{}")
        self.assertEqual(resume_stage(self.version_dir, "same"), "qc")
        (self.version_dir / "qc.json").write_text(json.dumps({
            "status": "accepted",
            "sha256": hashlib.sha256(b"video").hexdigest(),
        }))
        self.assertEqual(resume_stage(self.version_dir, "same"), "packaging_plan")

    def test_completed_state_requires_roughcut_and_qc_before_skip(self):
        write_version_state(self.version_dir, {"status": "completed", "input_fingerprint": "same"})

        self.assertEqual(resume_stage(self.version_dir, "same"), "render")
        (self.version_dir / "roughcut.mp4").write_bytes(b"video")
        self.assertEqual(resume_stage(self.version_dir, "same"), "qc")
        (self.version_dir / "qc.json").write_text(json.dumps({
            "status": "accepted",
            "sha256": hashlib.sha256(b"video").hexdigest(),
        }))
        self.assertEqual(resume_stage(self.version_dir, "same"), "packaging_plan")

    def test_renderer_failure_marks_only_that_version_and_returns_attention(self):
        version_dirs = [
            self.version_dir.parent / f"version_{index:03d}"
            for index in range(1, 11)
        ]
        for version_dir in version_dirs:
            write_version_state(version_dir, {"status": "planned", "input_fingerprint": "same"})

        def renderer(version_dir):
            if version_dir.name == "version_004":
                raise RuntimeError("renderer failed")
            (version_dir / "roughcut.mp4").write_bytes(b"video")

        batch = render_versions(version_dirs, "same", renderer)

        self.assertEqual(batch["status"], "needs_attention")
        self.assertEqual(batch["failed"], ["version_004"])
        self.assertTrue(
            all(
                load_version_state(version_dir)["status"] == "rendered"
                for version_dir in version_dirs
                if version_dir.name != "version_004"
            )
        )
        self.assertEqual(load_version_state(version_dirs[3])["status"], "failed")


class RemixerRenderTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temporary_directory.name)

    def tearDown(self):
        self.temporary_directory.cleanup()

    def _register_input(self, path: Path):
        if not path.is_file():
            return str(path), "video"
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        source_id = f"test_source_{digest[:16]}"
        manifest_path = self.temp_path / "inputs" / "manifest.json"
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {"sources": []}
        manifest["sources"] = [item for item in manifest["sources"] if item.get("source_id") != source_id]
        manifest["sources"].append({
            "source_id": source_id, "original_path": str(path),
            "size_bytes": path.stat().st_size, "sha256": digest,
        })
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        return source_id, digest

    def _register_asset(self, path: Path):
        if not path.is_file():
            return str(path), "audio"
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        relative = path.relative_to(self.temp_path).as_posix()
        manifest_path = self.temp_path / "artifacts" / "05_assets_audio" / "asset_manifest.json"
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {"assets": []}
        manifest["assets"] = [item for item in manifest["assets"] if item.get("file") != relative]
        manifest["assets"].append({
            "asset_id": f"test_asset_{digest[:16]}", "kind": "voice", "file": relative,
            "size_bytes": path.stat().st_size, "sha256": digest,
        })
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        return relative, digest

    def _timeline(self, video_path: Path, audio_path: Path, width=320, height=568, duration_us=2_000_000):
        video_source_id, video_fingerprint = self._register_input(video_path)
        audio_source_id, audio_fingerprint = self._register_asset(audio_path)
        return {
            "canvas": {"width": width, "height": height},
            "duration_us": duration_us,
            "tracks": [
                {
                    "track_id": "video_001",
                    "type": "video",
                    "segments": [
                        {
                            "segment_id": "video_001",
                            "source_range": {"start_us": 0, "end_us": 1_000_000},
                            "timeline_range": {"start_us": 0, "end_us": 1_000_000},
                            "volume": 1.0,
                            "transform": {"x": 0, "y": 0, "scale_x": 1, "scale_y": 1, "rotation_deg": 0},
                            "provenance": {"source_id": video_source_id, "source_fingerprint": video_fingerprint},
                        },
                        {
                            "segment_id": "video_002",
                            "source_range": {"start_us": 0, "end_us": 1_000_000},
                            "timeline_range": {"start_us": 1_000_000, "end_us": 2_000_000},
                            "volume": 1.0,
                            "transform": {"x": 0, "y": 0, "scale_x": 1, "scale_y": 1, "rotation_deg": 0},
                            "provenance": {"source_id": video_source_id, "source_fingerprint": video_fingerprint},
                        },
                    ],
                },
                {
                    "track_id": "voice_001",
                    "type": "voice",
                    "segments": [
                        {
                            "segment_id": "voice_001",
                            "source_range": {"start_us": 0, "end_us": 2_000_000},
                            "timeline_range": {"start_us": 0, "end_us": 2_000_000},
                            "volume": 0.8,
                            "transform": {"x": 0, "y": 0, "scale_x": 1, "scale_y": 1, "rotation_deg": 0},
                            "provenance": {"source_id": audio_source_id, "source_fingerprint": audio_fingerprint},
                        }
                    ],
                },
            ],
        }

    def _probe_result(self, streams, duration="2.0"):
        streams = [dict(stream, **({"duration": duration} if stream.get("codec_type") in {"video", "audio"} else {})) for stream in streams]
        return subprocess.CompletedProcess(
            ["ffprobe"], 0, json.dumps({"format": {"duration": duration}, "streams": streams}), ""
        )

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe required")
    def test_rendered_two_clip_roughcut_is_decodable_portrait_and_synced(self):
        first = self.temp_path / "first.mp4"
        second = self.temp_path / "second.mp4"
        tone = self.temp_path / "tone.wav"
        for color, path in (("red", first), ("blue", second)):
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=320x568:d=1", "-c:v", "libx264", str(path)],
                check=True,
            )
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(tone)],
            check=True,
        )
        timeline = self._timeline(first, tone)
        source_id, fingerprint = self._register_input(second)
        timeline["tracks"][0]["segments"][1]["provenance"].update(
            {"source_id": source_id, "source_fingerprint": fingerprint}
        )
        timeline_path = self.temp_path / "timeline.json"
        output_path = self.temp_path / "roughcut.mp4"
        timeline_path.write_text(json.dumps(timeline), encoding="utf-8")

        render_timeline(timeline_path, output_path)

        report = inspect_output(timeline, output_path)
        self.assertEqual((report["width"], report["height"]), (320, 568))
        self.assertLessEqual(report["duration_drift_ms"], 250)
        self.assertTrue(report["has_audio"])
        self.assertTrue(report["has_video"])
        self.assertTrue((self.temp_path / "qc.json").is_file())

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe required")
    def test_two_audio_tracks_keep_their_declared_gain_when_mixed(self):
        video = self.temp_path / "video.mp4"
        tone = self.temp_path / "tone.wav"
        output = self.temp_path / "roughcut.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=320x568:d=2", "-c:v", "libx264", str(video)],
            check=True,
        )
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(tone)],
            check=True,
        )
        timeline = self._timeline(video, tone)
        music = json.loads(json.dumps(timeline["tracks"][1]))
        music.update({"track_id": "music_001", "type": "music"})
        music["segments"][0]["segment_id"] = "music_001"
        timeline["tracks"].append(music)
        timeline_path = self.temp_path / "timeline.json"
        timeline_path.write_text(json.dumps(timeline), encoding="utf-8")

        render_timeline(timeline_path, output)

        def mean_volume(path):
            result = subprocess.run(
                ["ffmpeg", "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
                capture_output=True,
                text=True,
                check=True,
            )
            line = next(item for item in result.stderr.splitlines() if "mean_volume:" in item)
            return float(line.split("mean_volume:", 1)[1].split("dB", 1)[0])

        self.assertGreater(mean_volume(output), mean_volume(tone) + 4.0)

    def test_render_rejects_invalid_video_coverage_before_ffmpeg(self):
        video = self.temp_path / "video.mp4"
        tone = self.temp_path / "tone.wav"
        video.write_bytes(b"video")
        tone.write_bytes(b"audio")
        timeline_path = self.temp_path / "timeline.json"
        cases = (
            ("zero length", 0, {"start_us": 0, "end_us": 0}, 2_000_000, "positive"),
            ("negative length", 0, {"start_us": 0, "end_us": -1}, 2_000_000, "positive"),
            ("nonzero start", 0, {"start_us": 100_000, "end_us": 1_100_000}, 2_000_000, "gap"),
            ("gap", 1, {"start_us": 1_400_000, "end_us": 2_400_000}, 2_400_000, "gap"),
            ("overlap", 1, {"start_us": 800_000, "end_us": 1_800_000}, 1_800_000, "overlap"),
            ("early end", None, None, 2_400_000, "duration_us"),
        )
        for name, index, time_range, duration_us, message in cases:
            with self.subTest(name=name):
                timeline = self._timeline(video, tone, duration_us=duration_us)
                if index is not None:
                    timeline["tracks"][0]["segments"][index]["timeline_range"] = time_range
                timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
                with (
                    mock.patch("tiktok_remix.render.require_binary"),
                    mock.patch("tiktok_remix.render._run") as run,
                    self.assertRaisesRegex(RuntimeError, message),
                ):
                    render_timeline(timeline_path, self.temp_path / "roughcut.mp4")
                run.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe required")
    def test_audio_builder_pause_payload_plans_and_renders_real_media(self):
        job_dir = make_plannable_job(self.temp_path, clip_count=12)
        materials = json.loads((job_dir / "materials" / "materials.json").read_text())
        for index, clip in enumerate(materials["clips"]):
            subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"color=c={'red' if index % 2 else 'blue'}:s=320x568:d=1.2",
                    "-c:v", "libx264", str(job_dir / clip["file"]),
                ],
                check=True,
            )
            clip["duration"] = 1.2
            clip["sha256"] = hashlib.sha256((job_dir / clip["file"]).read_bytes()).hexdigest()
        (job_dir / "materials" / "materials.json").write_text(
            json.dumps(materials), encoding="utf-8"
        )
        (job_dir / "inputs").mkdir()
        (job_dir / "inputs" / "manifest.json").write_text(json.dumps({
            "sources": [{
                "source_id": clip["clip_id"], "original_path": str(job_dir / clip["file"]),
                "size_bytes": (job_dir / clip["file"]).stat().st_size, "sha256": clip["sha256"],
            } for clip in materials["clips"]],
        }), encoding="utf-8")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=6.6", str(job_dir / "audio" / "voice.wav")],
            check=True,
        )
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=7", str(job_dir / "audio" / "music.wav")],
            check=True,
        )
        asset_manifest_path = job_dir / "artifacts" / "05_assets_audio" / "asset_manifest.json"
        asset_manifest_path.parent.mkdir(parents=True)
        asset_manifest_path.write_text(json.dumps({"assets": [
            {
                "asset_id": "voice_001", "kind": "voice", "file": "audio/voice.wav",
                "sha256": hashlib.sha256((job_dir / "audio" / "voice.wav").read_bytes()).hexdigest(),
                "size_bytes": (job_dir / "audio" / "voice.wav").stat().st_size,
            },
            {
                "asset_id": "music_001", "kind": "music", "file": "audio/music.wav",
                "sha256": hashlib.sha256((job_dir / "audio" / "music.wav").read_bytes()).hexdigest(),
                "size_bytes": (job_dir / "audio" / "music.wav").stat().st_size,
            },
        ]}), encoding="utf-8")
        script = json.loads((job_dir / "scripts" / "script.json").read_text())
        write_audio_metadata(
            job_dir,
            script,
            [1.0] * len(script["segments"]),
            120,
            VALID_MUSIC_BRIEF,
            [
                {
                    "music_id": "music_001",
                    "file": "audio/music.wav",
                    "duration": 7.0,
                    "license": "internal-test",
                    "sha256": hashlib.sha256(
                        (job_dir / "audio" / "music.wav").read_bytes()
                    ).hexdigest(),
                }
            ],
            [{"music_id": "music_001", "score": 88, "reason": "test pulse"}],
            1,
        )
        template_path = job_dir / "templates" / "remix.json"
        template = json.loads(template_path.read_text())
        template["canvas"] = {"width": 320, "height": 568}
        template_path.write_text(json.dumps(template), encoding="utf-8")

        batch = plan_batch(job_dir, 10)
        version_dir = job_dir / "render" / batch["run_id"] / "versions" / "version_001"
        render_timeline(version_dir / "timeline.roughcut.json", version_dir / "roughcut.mp4")

        timeline = batch["versions"][0]
        report = inspect_output(timeline, version_dir / "roughcut.mp4")
        video_segments = next(
            track for track in timeline["tracks"] if track["type"] == "video"
        )["segments"]
        self.assertEqual(timeline["duration_us"], 6_600_000)
        self.assertEqual(video_segments[0]["timeline_range"]["start_us"], 0)
        self.assertEqual(video_segments[-1]["timeline_range"]["end_us"], 6_600_000)
        self.assertTrue(
            all(
                left["timeline_range"]["end_us"]
                == right["timeline_range"]["start_us"]
                for left, right in zip(video_segments, video_segments[1:])
            )
        )
        self.assertAlmostEqual(report["duration_seconds"], 6.6, delta=0.25)
        self.assertTrue(report["has_audio"])
        self.assertTrue(report["has_video"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe required")
    def test_rendered_landscape_and_portrait_segments_concatenate(self):
        landscape = self.temp_path / "landscape.mp4"
        portrait = self.temp_path / "portrait.mp4"
        tone = self.temp_path / "tone.wav"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=568x320:d=1", "-c:v", "libx264", str(landscape)],
            check=True,
        )
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x568:d=1", "-c:v", "libx264", str(portrait)],
            check=True,
        )
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(tone)],
            check=True,
        )
        timeline = self._timeline(landscape, tone)
        source_id, fingerprint = self._register_input(portrait)
        timeline["tracks"][0]["segments"][1]["provenance"].update(
            {"source_id": source_id, "source_fingerprint": fingerprint}
        )
        timeline_path = self.temp_path / "timeline.json"
        output_path = self.temp_path / "roughcut.mp4"
        timeline_path.write_text(json.dumps(timeline), encoding="utf-8")

        render_timeline(timeline_path, output_path)

        report = inspect_output(timeline, output_path)
        self.assertEqual((report["width"], report["height"]), (320, 568))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe required")
    def test_inspect_rejects_video_stream_shorter_than_timeline(self):
        video = self.temp_path / "short-video.mp4"
        tone = self.temp_path / "tone.wav"
        output = self.temp_path / "truncated.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=320x568:d=1", "-c:v", "libx264", str(video)],
            check=True,
        )
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(tone)],
            check=True,
        )
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(video), "-i", str(tone), "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", str(output)],
            check=True,
        )

        with self.assertRaisesRegex(RuntimeError, "video duration drift"):
            inspect_output(self._timeline(video, tone), output)

    def test_inspect_rejects_missing_media_before_binary_lookup(self):
        timeline = self._timeline(self.temp_path / "video.mp4", self.temp_path / "audio.wav")

        with self.assertRaisesRegex(RuntimeError, "missing media"):
            inspect_output(timeline, self.temp_path / "missing.mp4")

    def test_inspect_rejects_missing_audio_stream(self):
        output = self.temp_path / "roughcut.mp4"
        output.write_bytes(b"media")
        timeline = self._timeline(self.temp_path / "video.mp4", self.temp_path / "audio.wav")
        result = self._probe_result([{"codec_type": "video", "width": 320, "height": 568}])

        with mock.patch("tiktok_remix.render.require_binary"), mock.patch(
            "tiktok_remix.render.subprocess.run", return_value=result
        ):
            with self.assertRaisesRegex(RuntimeError, "audio stream"):
                inspect_output(timeline, output)

    def test_inspect_rejects_missing_video_and_undecodable_media(self):
        output = self.temp_path / "roughcut.mp4"
        output.write_bytes(b"media")
        timeline = self._timeline(self.temp_path / "video.mp4", self.temp_path / "audio.wav")

        with mock.patch("tiktok_remix.render.require_binary"), mock.patch(
            "tiktok_remix.render.subprocess.run",
            return_value=self._probe_result([{"codec_type": "audio"}]),
        ):
            with self.assertRaisesRegex(RuntimeError, "video stream"):
                inspect_output(timeline, output)
        with mock.patch("tiktok_remix.render.require_binary"), mock.patch(
            "tiktok_remix.render.subprocess.run",
            side_effect=subprocess.CalledProcessError(1, ["ffprobe"]),
        ):
            with self.assertRaisesRegex(RuntimeError, "undecodable media"):
                inspect_output(timeline, output)

    def test_inspect_rejects_wrong_canvas_and_duration_drift(self):
        output = self.temp_path / "roughcut.mp4"
        output.write_bytes(b"media")
        timeline = self._timeline(self.temp_path / "video.mp4", self.temp_path / "audio.wav")
        streams = [
            {"codec_type": "video", "width": 1080, "height": 1920},
            {"codec_type": "audio"},
        ]

        with mock.patch("tiktok_remix.render.require_binary"), mock.patch(
            "tiktok_remix.render.subprocess.run", return_value=self._probe_result(streams)
        ):
            with self.assertRaisesRegex(RuntimeError, "wrong canvas"):
                inspect_output(timeline, output)
        streams[0] = {"codec_type": "video", "width": 320, "height": 568}
        with mock.patch("tiktok_remix.render.require_binary"), mock.patch(
            "tiktok_remix.render.subprocess.run", return_value=self._probe_result(streams, "2.251")
        ):
            with self.assertRaisesRegex(RuntimeError, "duration drift"):
                inspect_output(timeline, output)

    def test_inspect_rejects_hash_of_another_accepted_version(self):
        versions = self.temp_path / "versions"
        first = versions / "version_001"
        second = versions / "version_002"
        first.mkdir(parents=True)
        second.mkdir()
        output = second / "roughcut.mp4"
        output.write_bytes(b"same media")
        first.joinpath("qc.json").write_text(
            json.dumps({"status": "accepted", "sha256": hashlib.sha256(b"same media").hexdigest()}),
            encoding="utf-8",
        )
        timeline = self._timeline(self.temp_path / "video.mp4", self.temp_path / "audio.wav")
        streams = [
            {"codec_type": "video", "width": 320, "height": 568},
            {"codec_type": "audio"},
        ]

        with mock.patch("tiktok_remix.render.require_binary"), mock.patch(
            "tiktok_remix.render.subprocess.run", return_value=self._probe_result(streams)
        ):
            with self.assertRaisesRegex(RuntimeError, "duplicate accepted output hash"):
                inspect_output(timeline, output)

    def test_failed_render_preserves_existing_output_and_removes_temp(self):
        video = self.temp_path / "video.mp4"
        audio = self.temp_path / "audio.wav"
        video.write_bytes(b"video")
        audio.write_bytes(b"audio")
        timeline_path = self.temp_path / "timeline.json"
        timeline_path.write_text(json.dumps(self._timeline(video, audio)), encoding="utf-8")
        output = self.temp_path / "roughcut.mp4"
        output.write_bytes(b"old")

        with mock.patch("tiktok_remix.render.require_binary"), mock.patch(
            "tiktok_remix.render.subprocess.run", side_effect=subprocess.CalledProcessError(1, ["ffmpeg"], stderr="bad render")
        ):
            with self.assertRaisesRegex(RuntimeError, "bad render"):
                render_timeline(timeline_path, output)

        self.assertEqual(output.read_bytes(), b"old")
        self.assertFalse((self.temp_path / "roughcut.tmp.mp4").exists())

    def test_failed_final_replace_preserves_existing_qc(self):
        video = self.temp_path / "video.mp4"
        audio = self.temp_path / "audio.wav"
        video.write_bytes(b"video")
        audio.write_bytes(b"audio")
        timeline_path = self.temp_path / "timeline.json"
        timeline_path.write_text(json.dumps(self._timeline(video, audio)), encoding="utf-8")
        output = self.temp_path / "roughcut.mp4"
        output.write_bytes(b"old")
        qc_path = self.temp_path / "qc.json"
        qc_path.write_text(json.dumps({"status": "accepted", "sha256": "old"}), encoding="utf-8")
        probe = self._probe_result(
            [{"codec_type": "video", "width": 320, "height": 568}, {"codec_type": "audio"}]
        )
        original_replace = Path.replace

        def run(command, **_):
            if command[0] == "ffmpeg":
                Path(command[-1]).write_bytes(b"new")
            return probe

        def fail_media_replace(path, target):
            if path.name == "roughcut.tmp.mp4":
                raise OSError("replace failed")
            return original_replace(path, target)

        with mock.patch("tiktok_remix.render.require_binary"), mock.patch(
            "tiktok_remix.render.subprocess.run", side_effect=run
        ), mock.patch.object(Path, "replace", new=fail_media_replace):
            with self.assertRaisesRegex(OSError, "replace failed"):
                render_timeline(timeline_path, output)

        self.assertEqual(output.read_bytes(), b"old")
        self.assertEqual(json.loads(qc_path.read_text()), {"status": "accepted", "sha256": "old"})

    def test_failed_qc_publish_removes_stale_qc_after_media_replacement(self):
        video = self.temp_path / "video.mp4"
        audio = self.temp_path / "audio.wav"
        video.write_bytes(b"video")
        audio.write_bytes(b"audio")
        timeline_path = self.temp_path / "timeline.json"
        timeline_path.write_text(json.dumps(self._timeline(video, audio)), encoding="utf-8")
        output = self.temp_path / "roughcut.mp4"
        output.write_bytes(b"old")
        qc_path = self.temp_path / "qc.json"
        qc_path.write_text(json.dumps({"status": "accepted", "sha256": "old"}), encoding="utf-8")
        probe = self._probe_result(
            [{"codec_type": "video", "width": 320, "height": 568}, {"codec_type": "audio"}]
        )
        original_replace = Path.replace

        def run(command, **_):
            if command[0] == "ffmpeg":
                Path(command[-1]).write_bytes(b"new")
            return probe

        def fail_qc_replace(path, target):
            if path.name == "qc.json.tmp":
                raise OSError("qc replace failed")
            return original_replace(path, target)

        with mock.patch("tiktok_remix.render.require_binary"), mock.patch(
            "tiktok_remix.render.subprocess.run", side_effect=run
        ), mock.patch.object(Path, "replace", new=fail_qc_replace):
            with self.assertRaisesRegex(OSError, "qc replace failed"):
                render_timeline(timeline_path, output)

        self.assertEqual(output.read_bytes(), b"new")
        self.assertFalse(qc_path.exists())
        self.assertFalse((self.temp_path / "qc.json.tmp").exists())


class RemixerRunTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temporary_directory.name)
        self.run_dir = self.temp_path / "run"
        self.fingerprint = "same"

    def tearDown(self):
        self.temporary_directory.cleanup()

    def _versions(self, count=10):
        (self.run_dir / "versions").mkdir(parents=True, exist_ok=True)
        (self.run_dir / "batch_manifest.json").write_text(
            json.dumps({
                "requested_count": count,
                "input_fingerprint": self.fingerprint,
                "versions": [{"video_id": f"version_{index:03d}"} for index in range(1, count + 1)],
            }),
            encoding="utf-8",
        )
        return [
            self.run_dir / "versions" / f"version_{index:03d}"
            for index in range(1, count + 1)
        ]

    def _accept(self, version_dir):
        version_dir.mkdir(parents=True, exist_ok=True)
        roughcut = version_dir / "roughcut.mp4"
        roughcut.write_bytes(version_dir.name.encode())
        (version_dir / "qc.json").write_text(
            json.dumps({
                "status": "accepted",
                "sha256": hashlib.sha256(roughcut.read_bytes()).hexdigest(),
            }),
            encoding="utf-8",
        )
        write_version_state(
            version_dir,
            {"status": "qc_passed", "input_fingerprint": self.fingerprint},
        )

    def test_missing_version_directory_keeps_batch_needing_attention(self):
        versions = self._versions()
        for version_dir in versions[:-1]:
            self._accept(version_dir)

        report = batch_report(self.run_dir, self.fingerprint)

        self.assertEqual(report["status"], "needs_attention")
        self.assertEqual(report["pending"], ["version_010"])

    def test_manifest_video_ids_not_synthesized_names_define_expected_directories(self):
        versions = self._versions()
        for version_dir in versions:
            self._accept(version_dir)
        manifest_path = self.run_dir / "batch_manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["versions"] = [{"video_id": f"custom_{index:03d}"} for index in range(1, 11)]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        report = batch_report(self.run_dir, self.fingerprint)

        self.assertEqual(report["status"], "needs_attention")
        self.assertEqual(report["pending"], [f"custom_{index:03d}" for index in range(1, 11)])

    def test_malformed_manifest_versions_never_completes_or_crashes(self):
        self._versions()
        manifest_path = self.run_dir / "batch_manifest.json"
        for versions in (
            [],
            [{"video_id": "version_001"}] * 10,
            [{"video_id": "version_001"}] * 9,
            [{"missing": "version_001"}] * 10,
        ):
            with self.subTest(versions=versions):
                manifest = json.loads(manifest_path.read_text())
                manifest["versions"] = versions
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

                report = batch_report(self.run_dir, self.fingerprint)

                self.assertEqual(report["status"], "needs_attention")
                self.assertEqual(report["inconsistent"], ["manifest"])

    def test_manifest_rejects_unsafe_video_ids_without_dispatching_work(self):
        self._versions()
        manifest_path = self.run_dir / "batch_manifest.json"
        for unsafe_id in ("..", ".", "bad\x00id", "bad/id", "bad\\id", "/absolute", "C:\\drive"):
            with self.subTest(video_id=repr(unsafe_id)):
                manifest = json.loads(manifest_path.read_text())
                manifest["versions"] = [{"video_id": unsafe_id}] + [
                    {"video_id": f"custom_{index:03d}"} for index in range(2, 11)
                ]
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

                with mock.patch(
                    "tiktok_remix.remixer.ProcessPoolExecutor",
                    side_effect=AssertionError("unsafe manifest dispatched work"),
                ) as executor:
                    report = run_batch(self.run_dir, self.fingerprint, 2)

                self.assertEqual(report["status"], "needs_attention")
                self.assertEqual(report["inconsistent"], ["manifest"])
                executor.assert_not_called()

    def test_manifest_accepts_portable_custom_video_id(self):
        self._versions(1)
        manifest_path = self.run_dir / "batch_manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["versions"] = [{"video_id": "custom-A_01.2"}]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        self._accept(self.run_dir / "versions" / "custom-A_01.2")

        self.assertEqual(batch_report(self.run_dir, self.fingerprint)["status"], "completed")

    def test_resume_rejects_malformed_or_mismatched_qc(self):
        version_dir = self._versions(1)[0]
        self._accept(version_dir)
        qc_path = version_dir / "qc.json"
        qc_path.write_text("not json", encoding="utf-8")
        self.assertEqual(resume_stage(version_dir, self.fingerprint), "qc")
        qc_path.write_text(json.dumps({"status": "accepted", "sha256": "wrong"}), encoding="utf-8")
        self.assertEqual(resume_stage(version_dir, self.fingerprint), "qc")
        (version_dir / "roughcut.mp4").unlink()
        self.assertEqual(resume_stage(version_dir, self.fingerprint), "render")

    def test_corrupt_status_is_inconsistent_not_a_batch_abort(self):
        version_dir = self._versions(1)[0]
        version_dir.mkdir(parents=True)
        (version_dir / "status.json").write_text("not json", encoding="utf-8")

        self.assertEqual(resume_stage(version_dir, self.fingerprint), "plan")
        self.assertEqual(batch_report(self.run_dir, self.fingerprint)["pending"], ["version_001"])

    def test_qc_stage_preserves_roughcut_hash(self):
        version_dir = self._versions(1)[0]
        version_dir.mkdir(parents=True)
        roughcut = version_dir / "roughcut.mp4"
        roughcut.write_bytes(b"roughcut")
        (version_dir / "timeline.json").write_text("{}", encoding="utf-8")
        write_version_state(version_dir, {"status": "rendered", "input_fingerprint": self.fingerprint})
        expected = hashlib.sha256(roughcut.read_bytes()).hexdigest()
        qc = {"status": "accepted", "sha256": expected}

        with mock.patch("tiktok_remix.remixer.inspect_output", return_value=qc), mock.patch(
            "tiktok_remix.remixer.render_timeline"
        ) as render:
            from tiktok_remix.remixer import _render_version
            result = _render_version(version_dir, self.fingerprint)

        self.assertEqual(result["status"], "roughcut_qc_passed")
        self.assertEqual(hashlib.sha256(roughcut.read_bytes()).hexdigest(), expected)
        render.assert_not_called()

    def test_workers_progress_and_failure_are_isolated(self):
        versions = self._versions(11)
        for version_dir in versions:
            version_dir.mkdir(parents=True)
            write_version_state(version_dir, {"status": "planned", "input_fingerprint": self.fingerprint})
        progress = []

        class Future:
            def __init__(self, callback):
                self.callback = callback

            def result(self):
                return self.callback()

        class Executor:
            received_workers = None

            def __init__(self, max_workers):
                type(self).received_workers = max_workers

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def submit(self, callback, version_dir, fingerprint):
                return Future(lambda: callback(version_dir, fingerprint))

        def worker(version_dir, fingerprint):
            if version_dir.name == "version_004":
                raise RuntimeError("boom")
            self._accept(version_dir)
            return {"status": "qc_passed"}

        with mock.patch("tiktok_remix.remixer.ProcessPoolExecutor", Executor), mock.patch(
            "tiktok_remix.remixer.as_completed", side_effect=lambda futures: list(futures)
        ), mock.patch("tiktok_remix.remixer._render_version", side_effect=worker):
            report = run_batch(self.run_dir, self.fingerprint, 2, progress.append)

        self.assertEqual(Executor.received_workers, 2)
        self.assertEqual(report["failed"], ["version_004"])
        self.assertEqual([event["terminal"] for event in progress], [10, 11])

    def test_pool_construction_permission_error_uses_serial_once(self):
        version_dir = self._versions(1)[0]
        version_dir.mkdir(parents=True)
        write_version_state(version_dir, {"status": "planned", "input_fingerprint": self.fingerprint})

        def worker(path, _):
            self._accept(path)
            return {"status": "qc_passed"}

        with mock.patch(
            "tiktok_remix.remixer.ProcessPoolExecutor", side_effect=PermissionError("semaphore")
        ), mock.patch("tiktok_remix.remixer._render_version", side_effect=worker) as render:
            report = run_batch(self.run_dir, self.fingerprint, 2)

        self.assertEqual(report["status"], "completed")
        render.assert_called_once_with(version_dir.resolve(), self.fingerprint)

    def test_submit_permission_error_isolated_without_serial_retry(self):
        version_dir = self._versions(1)[0]
        version_dir.mkdir(parents=True)
        write_version_state(version_dir, {"status": "planned", "input_fingerprint": self.fingerprint})

        class Executor:
            def __init__(self, max_workers):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def submit(self, *_):
                raise PermissionError("late")

        with mock.patch("tiktok_remix.remixer.ProcessPoolExecutor", Executor), mock.patch(
            "tiktok_remix.remixer._render_version"
        ) as render:
            report = run_batch(self.run_dir, self.fingerprint, 2)

        self.assertEqual(report["failed"], ["version_001"])
        render.assert_not_called()


class CapCutHandoffTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temporary_directory.name)
        self.job_dir = make_plannable_job(self.temp_path, clip_count=12)
        self.run_dir = self.job_dir / "render" / "remix_test"
        self.versions_dir = self.run_dir / "versions"
        self.versions_dir.mkdir(parents=True)
        self.drafts_root = self.temp_path / "capcut_drafts"
        self.drafts_root.mkdir()

    def tearDown(self):
        self.temporary_directory.cleanup()

    def _timeline(self, video_id="version_001"):
        return {
            "video_id": video_id,
            "canvas": {"width": 1080, "height": 1920, "fps": 30},
            "tracks": [
                {
                    "track_id": "video_001",
                    "type": "video",
                    "segments": [{
                        "segment_id": "clip",
                        "source_range": {"start_us": 1234567, "end_us": 2234567},
                        "timeline_range": {"start_us": 234567, "end_us": 1234567},
                        "volume": 0.8,
                        "transform": {"x": 1.5, "y": -2.5, "scale_x": 1.25, "scale_y": 1.25, "rotation_deg": 5},
                        "provenance": {"source_id": "materials/clips/clip_001.mp4", "source_fingerprint": "clip"},
                    }],
                },
                {
                    "track_id": "voice_001",
                    "type": "voice",
                    "segments": [{
                        "segment_id": "voice",
                        "source_range": {"start_us": 0, "end_us": 1234567},
                        "timeline_range": {"start_us": 0, "end_us": 1234567},
                        "volume": 0.7,
                        "transform": {"x": 0, "y": 0, "scale_x": 1, "scale_y": 1, "rotation_deg": 0},
                        "provenance": {"source_id": "audio/voice.wav", "source_fingerprint": "voice"},
                    }],
                },
                {
                    "track_id": "music_001",
                    "type": "music",
                    "segments": [{
                        "segment_id": "music",
                        "source_range": {"start_us": 0, "end_us": 1000000},
                        "timeline_range": {"start_us": 234567, "end_us": 1234567},
                        "volume": 0.2,
                        "transform": {"x": 0, "y": 0, "scale_x": 1, "scale_y": 1, "rotation_deg": 0},
                        "provenance": {
                            "source_id": "audio/music.wav",
                            "source_fingerprint": hashlib.sha256(b"m").hexdigest(),
                        },
                    }],
                },
                {
                    "track_id": "text_001",
                    "type": "text",
                    "segments": [{
                        "segment_id": "text",
                        "text": "New product",
                        "source_range": {"start_us": 0, "end_us": 1000000},
                        "timeline_range": {"start_us": 234567, "end_us": 1234567},
                        "volume": 1,
                        "transform": {"x": 10, "y": 20, "scale_x": 1.1, "scale_y": 1.1, "rotation_deg": 0},
                        "provenance": {"source_id": "text", "source_fingerprint": "text"},
                    }],
                },
            ],
        }

    def _prepare_media(self):
        (self.job_dir / "audio" / "music.wav").write_bytes(b"m")

    def _accept(self, version_id, timeline=None):
        self._prepare_media()
        version_dir = self.versions_dir / version_id
        version_dir.mkdir()
        timeline = timeline or self._timeline(version_id)
        (version_dir / "timeline.json").write_text(json.dumps(timeline), encoding="utf-8")
        roughcut = version_dir / "roughcut.mp4"
        roughcut.write_bytes(version_id.encode())
        (version_dir / "qc.json").write_text(json.dumps({
            "status": "accepted",
            "sha256": hashlib.sha256(roughcut.read_bytes()).hexdigest(),
        }), encoding="utf-8")
        return version_dir

    def _manifest(self, version_ids):
        (self.run_dir / "batch_manifest.json").write_text(json.dumps({
            "requested_count": len(version_ids),
            "versions": [{"video_id": version_id} for version_id in version_ids],
        }), encoding="utf-8")

    def _fake_capcut(self, bad_stage=None, bad_payload=None, compile_failure=True, doctor_payload=None, call_log=None, register_payload=None, forced_failure_stage=None, create_target_stage=None, modern=False, projects_payload=None):
        script = self.temp_path / "fake_capcut.py"
        script.write_text(
            "import json, pathlib, sys\n"
            "args = sys.argv[1:]\n"
            f"bad_stage = {bad_stage!r}\n"
            f"bad_payload = {bad_payload!r}\n"
            f"compile_failure = {compile_failure!r}\n"
            f"doctor_payload = {doctor_payload!r}\n"
            f"call_log = {str(call_log) if call_log else None!r}\n"
            f"register_payload = {register_payload!r}\n"
            f"forced_failure_stage = {forced_failure_stage!r}\n"
            f"create_target_stage = {create_target_stage!r}\n"
            f"modern = {modern!r}\n"
            f"projects_payload = {projects_payload!r}\n"
            "if call_log: open(call_log, 'a').write(' '.join(args) + '\\n')\n"
            "if args == ['doctor']:\n"
            f" stage = 'doctor'; payload = doctor_payload or {{'ok': True, 'checks': [{{'name': 'CapCut draft directory', 'status': 'ok', 'detail': 'CapCut: found ({self.drafts_root})'}}, {{'name': 'Node.js', 'status': 'ok'}}, {{'name': 'ffmpeg', 'status': 'warn'}}]}}\n"
            "elif args[0] == 'compile' and '--check' in args:\n"
            " stage = 'compile_check'; payload = {'ok': True}\n"
            "elif args[0] == 'compile' and compile_failure and any(arg.endswith('version_002.json') for arg in args):\n"
            " stage = 'compile'; payload = {'ok': False, 'error': 'compile failed'}\n"
            "elif args[0] == 'diagnose':\n"
            " stage = 'diagnose'; payload = {'ok': True, 'write_guard': 'ok', 'supported': True, 'modern_storage': modern, 'version': '9.1' if modern else '6.5', 'diverged': False, 'candidates': [{'file': 'draft_info.json', 'exists': True, 'parseable_timeline': True, 'timeline_hash': 'matching'}] if modern else []}\n"
            "elif args[0] == 'projects':\n"
            " stage = 'projects'; root = pathlib.Path(args[args.index('--drafts') + 1]); payload = projects_payload or {'ok': True, 'projects': [{'folder': item.name, 'path': str(item / 'draft_info.json'), 'name': item.name} for item in root.iterdir() if (item / 'draft_info.json').is_file()]}\n"
            "elif args[0] == 'register':\n"
            f" stage = 'register'; payload = register_payload or {{'ok': True, 'store_root': {str(self.drafts_root)!r}}}\n"
            "else:\n"
            " stage = args[0]; payload = {'ok': True}\n"
            "if stage == bad_stage and any('version_002' in arg for arg in args): payload = bad_payload\n"
            "if stage == forced_failure_stage: payload = {'ok': False, 'error': 'forced failure'}\n"
            "if stage == 'compile' and '--out' in args:\n"
            " output = pathlib.Path(args[args.index('--out') + 1]); output.mkdir(parents=True, exist_ok=True); (output / 'draft_info.json').write_text(json.dumps({'name': output.name}))\n"
            "if stage == create_target_stage and stage != 'compile' and '--out' in args: pathlib.Path(args[args.index('--out') + 1]).mkdir(parents=True)\n"
            "print(json.dumps(payload))\n"
            "if payload == {'ok': False, 'error': 'compile failed'}: sys.exit(7)\n",
            encoding="utf-8",
        )
        return (sys.executable, str(script))

    def test_compile_spec_preserves_microseconds_tracks_and_relative_media(self):
        self._prepare_media()

        spec = capcut_compile_spec(self._timeline(), self.job_dir)

        self.assertEqual((spec["width"], spec["height"], spec["fps"], spec["ratio"]), (1080, 1920, 30, "9:16"))
        video = spec["tracks"][0]["items"][0]
        self.assertEqual(video["path"], "materials/clips/clip_001.mp4")
        self.assertEqual((video["start"], video["duration"], video["sourceStart"]), (0.234567, 1.0, 1.234567))
        self.assertEqual((video["volume"], video["scale"], video["rotation"], video["x"], video["y"]), (0.8, 1.25, 5.0, 1.5, -2.5))
        self.assertEqual([track["type"] for track in spec["tracks"]], ["video", "audio", "audio", "text"])
        self.assertEqual(spec["operations"], [{"op": "captions", "path": "audio/captions.srt"}])
        self.assertNotIn("force", json.dumps(spec).lower())

    def test_compile_spec_rejects_missing_relative_media(self):
        self._prepare_media()
        timeline = self._timeline()
        timeline["tracks"][1]["segments"][0]["provenance"]["source_id"] = "audio/missing.wav"

        with self.assertRaisesRegex(ValueError, "missing media"):
            capcut_compile_spec(timeline, self.job_dir)

    def test_compile_spec_accepts_only_plan_declared_absolute_music(self):
        outside = self.temp_path / "library-music.wav"
        outside.write_bytes(b"library")
        digest = hashlib.sha256(outside.read_bytes()).hexdigest()
        music_plan_path = self.job_dir / "audio" / "music_plan.json"
        music_plan = json.loads(music_plan_path.read_text())
        music_plan["variants"][0]["file"] = str(outside)
        music_plan["variants"][0]["sha256"] = digest
        music_plan_path.write_text(json.dumps(music_plan), encoding="utf-8")
        timeline = self._timeline()
        timeline["tracks"][2]["segments"][0]["provenance"] = {
            "source_id": str(outside),
            "source_fingerprint": digest,
        }

        spec = capcut_compile_spec(timeline, self.job_dir)

        self.assertEqual(spec["tracks"][2]["items"][0]["path"], str(outside.resolve()))
        outside.write_bytes(b"changed")
        music_plan["variants"][0]["sha256"] = hashlib.sha256(
            outside.read_bytes()
        ).hexdigest()
        music_plan_path.write_text(json.dumps(music_plan), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "outside media root"):
            capcut_compile_spec(timeline, self.job_dir)
        unlisted = self.temp_path / "unlisted.wav"
        unlisted.write_bytes(b"unlisted")
        timeline["tracks"][2]["segments"][0]["provenance"]["source_id"] = str(unlisted)
        with self.assertRaisesRegex(ValueError, "outside media root"):
            capcut_compile_spec(timeline, self.job_dir)

    def test_compile_spec_rejects_plan_declared_absolute_path_on_video_track(self):
        self._prepare_media()
        outside = self.temp_path / "library-music.wav"
        outside.write_bytes(b"library")
        digest = hashlib.sha256(outside.read_bytes()).hexdigest()
        music_plan_path = self.job_dir / "audio" / "music_plan.json"
        music_plan = json.loads(music_plan_path.read_text())
        music_plan["variants"][0]["file"] = str(outside)
        music_plan["variants"][0]["sha256"] = digest
        music_plan_path.write_text(json.dumps(music_plan), encoding="utf-8")
        timeline = self._timeline()
        timeline["tracks"][0]["segments"][0]["provenance"] = {
            "source_id": str(outside),
            "source_fingerprint": digest,
        }

        with self.assertRaisesRegex(ValueError, "outside media root"):
            capcut_compile_spec(timeline, self.job_dir)

    def test_compile_spec_rejects_nonuniform_transform_and_outside_media(self):
        self._prepare_media()
        timeline = self._timeline()
        timeline["tracks"][0]["segments"][0]["transform"]["scale_y"] = 2
        with self.assertRaisesRegex(ValueError, "non-uniform"):
            capcut_compile_spec(timeline, self.job_dir)
        timeline = self._timeline()
        timeline["tracks"][0]["segments"][0]["provenance"]["source_id"] = "../escape.mp4"
        with self.assertRaisesRegex(ValueError, "outside media root"):
            capcut_compile_spec(timeline, self.job_dir)

    def test_handoff_rejects_force_write_command_variants_before_running_capcut(self):
        with self.assertRaisesRegex(ValueError, "unsafe CapCut command"):
            handoff_capcut(self.run_dir, ("capcut", "--force-write=true"))

    def test_handoff_blocks_a_capcut_draft_directory_warning(self):
        self._manifest([])
        report = handoff_capcut(self.run_dir, self._fake_capcut(doctor_payload={
            "ok": True,
            "checks": [{"name": "draft-dir", "status": "warn", "detail": "CapCut (macOS): not found"}],
        }))

        self.assertEqual(report["status"], "blocked")

    def test_handoff_blocks_missing_or_unsuccessful_required_doctor_checks(self):
        self._manifest([])
        payloads = (
            {"ok": True, "checks": []},
            {"ok": True, "checks": [{"name": "draft-dir", "status": "ok", "detail": "CapCut"}]},
            {"ok": True, "checks": [{"name": "node", "status": "ok"}]},
            {"ok": True, "checks": [{"name": "node"}, {"name": "draft-dir", "status": "ok", "detail": "CapCut"}]},
            {"ok": True, "checks": [{"name": "node", "status": "ok"}, {"name": "draft-dir", "status": "error", "detail": "CapCut"}]},
        )

        for payload in payloads:
            with self.subTest(payload=payload):
                report = handoff_capcut(self.run_dir, self._fake_capcut(doctor_payload=payload))
                self.assertEqual(report["status"], "blocked")

    def test_handoff_rejects_symlinked_run_dir_before_running_capcut(self):
        outside = self.temp_path / "outside"
        outside.mkdir()
        escaped = self.job_dir / "render" / "escaped"
        escaped.symlink_to(outside, target_is_directory=True)
        call_log = self.temp_path / "called.log"

        with self.assertRaisesRegex(ValueError, "invalid run directory"):
            handoff_capcut(escaped, self._fake_capcut(call_log=call_log))

        self.assertFalse(call_log.exists())

    def test_handoff_rejects_untrusted_version_and_staging_path_components_before_compile(self):
        for component in ("version", "editor", "capcut", "staging"):
            with self.subTest(component=component):
                existing = self.versions_dir / "version_001"
                if existing.is_symlink():
                    existing.unlink()
                else:
                    shutil.rmtree(existing, ignore_errors=True)
                self._accept("version_001")
                self._manifest(["version_001"])
                outside = self.temp_path / f"outside_{component}"
                outside.mkdir()
                sentinel = outside / "sentinel.txt"
                sentinel.write_text("keep", encoding="utf-8")
                version = self.versions_dir / "version_001"
                if component == "version":
                    version.unlink() if version.is_symlink() else shutil.rmtree(version)
                    version.symlink_to(outside, target_is_directory=True)
                elif component == "editor":
                    (version / "editor").symlink_to(outside, target_is_directory=True)
                elif component == "capcut":
                    (version / "editor").mkdir()
                    (version / "editor" / "capcut").symlink_to(outside, target_is_directory=True)
                else:
                    (version / "editor" / "capcut").mkdir(parents=True)
                    (version / "editor" / "capcut" / "staging").symlink_to(
                        self.drafts_root, target_is_directory=True
                    )
                    sentinel = self.drafts_root / "sentinel.txt"
                    sentinel.write_text("keep", encoding="utf-8")
                calls = self.temp_path / f"{component}.calls"

                report = handoff_capcut(self.run_dir, self._fake_capcut(
                    compile_failure=False, call_log=calls
                ))

                entry = report["versions"][0]
                self.assertEqual(entry["status"], "failed")
                self.assertIn(entry["failed_stage"], {"spec", "staging_target"})
                self.assertEqual(calls.read_text(encoding="utf-8"), "doctor\n")
                self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
                self.assertFalse((outside / "capcut").exists())
                self.assertFalse((outside / "staging").exists())
                self.assertFalse((self.drafts_root / "capcut_version_001").exists())
                if component == "version":
                    version.unlink()
                elif component == "editor":
                    (version / "editor").unlink()
                elif component == "capcut":
                    (version / "editor" / "capcut").unlink()
                else:
                    (version / "editor" / "capcut" / "staging").unlink()

    def test_handoff_rejects_a_symlinked_versions_root_before_compile(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        outside = self.temp_path / "outside_versions"
        outside.mkdir()
        sentinel = outside / "sentinel.txt"
        sentinel.write_text("keep", encoding="utf-8")
        shutil.rmtree(self.versions_dir)
        self.versions_dir.symlink_to(outside, target_is_directory=True)
        calls = self.temp_path / "versions.calls"

        report = handoff_capcut(self.run_dir, self._fake_capcut(
            compile_failure=False, call_log=calls
        ))

        self.assertEqual(report["versions"][0]["failed_stage"], "spec")
        self.assertEqual(calls.read_text(encoding="utf-8"), "doctor\n")
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
        self.assertFalse((outside / "capcut").exists())

    def test_handoff_skips_a_missing_version_directory_without_compiling(self):
        self._manifest(["version_001"])
        calls = self.temp_path / "missing-version.calls"

        report = handoff_capcut(self.run_dir, self._fake_capcut(
            compile_failure=False, call_log=calls
        ))

        self.assertEqual(report["versions"], [{
            "video_id": "version_001", "status": "skipped", "stages": []
        }])
        self.assertEqual(calls.read_text(encoding="utf-8"), "doctor\n")

    def test_handoff_rejects_file_and_dangling_components_before_compile(self):
        for component in ("version", "editor", "capcut", "staging"):
            for variant in ("file", "dangling"):
                with self.subTest(component=component, variant=variant):
                    existing = self.versions_dir / "version_001"
                    if existing.is_symlink() or existing.is_file():
                        existing.unlink()
                    else:
                        shutil.rmtree(existing, ignore_errors=True)
                    self._accept("version_001")
                    self._manifest(["version_001"])
                    outside = self.temp_path / f"{component}_{variant}_outside"
                    outside.mkdir()
                    sentinel = outside / "sentinel.txt"
                    sentinel.write_text("keep", encoding="utf-8")
                    version = self.versions_dir / "version_001"
                    target = {
                        "version": version,
                        "editor": version / "editor",
                        "capcut": version / "editor" / "capcut",
                        "staging": version / "editor" / "capcut" / "staging",
                    }[component]
                    if component == "version":
                        shutil.rmtree(version)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                    if variant == "file":
                        target.write_text("not a directory", encoding="utf-8")
                    else:
                        target.symlink_to(self.temp_path / f"missing_{component}_{variant}", target_is_directory=True)
                    calls = self.temp_path / f"{component}_{variant}.calls"

                    report = handoff_capcut(self.run_dir, self._fake_capcut(
                        compile_failure=False, call_log=calls
                    ))

                    entry = report["versions"][0]
                    self.assertEqual(entry["status"], "failed")
                    self.assertIn(entry["failed_stage"], {"spec", "staging_target"})
                    self.assertEqual(calls.read_text(encoding="utf-8"), "doctor\n")
                    self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
                    self.assertFalse((outside / "capcut").exists())
                    self.assertFalse((outside / "staging").exists())

    def test_handoff_uses_unique_direct_children_of_the_doctor_drafts_root(self):
        self._accept("version_001")
        self._accept("version_002")
        self._manifest(["version_001", "version_002"])

        report = handoff_capcut(self.run_dir, self._fake_capcut(compile_failure=False))

        by_id = {item["video_id"]: item for item in report["versions"]}
        outputs = [
            (self.versions_dir / version / "editor" / "capcut" / "staging" / f"capcut_{version}").resolve()
            for version in ("version_001", "version_002")
        ]
        self.assertEqual(report["status"], "completed")
        self.assertEqual(len(set(outputs)), 2)
        for version, output in zip(("version_001", "version_002"), outputs):
            stages = {stage["stage"]: stage for stage in by_id[version]["stages"]}
            target = self.drafts_root.resolve() / f"capcut_{version}"
            self.assertEqual(Path(stages["compile"]["argv"][-1]), output)
            self.assertEqual(Path(stages["diagnose_staging"]["argv"][-1]), output)
            self.assertEqual(Path(stages["lint_staging"]["argv"][-1]), output)
            self.assertEqual(Path(stages["diagnose"]["argv"][-1]), target)
            self.assertEqual(Path(stages["lint"]["argv"][-1]), target)
            self.assertEqual(Path(stages["register"]["argv"][-2]), target)
            self.assertEqual(by_id[version]["promote"], {"source": str(output), "target": str(target), "copied": True})

    def test_handoff_uses_a_user_template_for_modern_capcut_without_registering(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        template = self.temp_path / "capcut9_template"
        template.mkdir()
        (template / "draft_info.json").write_text("{}", encoding="utf-8")
        calls = self.temp_path / "modern.calls"

        report = handoff_capcut(
            self.run_dir, self._fake_capcut(compile_failure=False, modern=True, call_log=calls), template
        )

        entry = report["versions"][0]
        target = self.drafts_root.resolve() / "capcut_version_001"
        stages = {stage["stage"]: stage for stage in entry["stages"]}
        self.assertEqual(entry["status"], "handoff_ready")
        self.assertIn("compile_target", stages)
        self.assertIn("projects", stages)
        self.assertEqual(Path(stages["compile_target"]["argv"][-1]), target)
        self.assertEqual(stages["compile_target"]["argv"][-4:-2], ["--template", str(template.resolve())])
        calls_text = calls.read_text(encoding="utf-8")
        self.assertEqual(calls_text.count(f"--template {template.resolve()}"), 3)
        self.assertNotIn("register", calls_text)

    def test_handoff_rejects_symlinked_modern_template_before_running_capcut(self):
        template = self.temp_path / "template_link"
        template.symlink_to(self.temp_path / "missing_template", target_is_directory=True)
        calls = self.temp_path / "template-link.calls"

        with self.assertRaisesRegex(ValueError, "template"):
            handoff_capcut(self.run_dir, self._fake_capcut(call_log=calls), template)

        self.assertFalse(calls.exists())

    def test_handoff_requires_template_after_modern_staging_diagnosis(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        calls = self.temp_path / "modern-without-template.calls"

        report = handoff_capcut(self.run_dir, self._fake_capcut(
            compile_failure=False, modern=True, call_log=calls
        ))

        entry = report["versions"][0]
        self.assertEqual(entry["failed_stage"], "template_required")
        self.assertEqual(entry["cleanup"], {"attempted": True, "removed": True})
        self.assertNotIn("register", calls.read_text(encoding="utf-8"))
        self.assertFalse((self.drafts_root / "capcut_version_001").exists())

    def test_modern_target_compile_failure_preserves_the_real_target(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        template = self.temp_path / "compile_failure_template"
        template.mkdir()
        (template / "draft_info.json").write_text("{}", encoding="utf-8")
        target = self.drafts_root / "capcut_version_001"
        real_run = editor_handoff._run

        def fail_target_compile(command, args, stage, timeout):
            result = real_run(command, args, stage, timeout)
            if stage == "compile_target":
                result["json"] = {"ok": False, "error": "target compile failed"}
            return result

        with mock.patch("tiktok_remix.editor_handoff._run", side_effect=fail_target_compile):
            report = handoff_capcut(
                self.run_dir, self._fake_capcut(compile_failure=False, modern=True), template
            )

        entry = report["versions"][0]
        self.assertEqual(entry["failed_stage"], "compile_target")
        self.assertTrue((target / "draft_info.json").is_file())
        self.assertFalse(any(stage["stage"] == "register" for stage in entry["stages"]))

    def test_handoff_requires_matching_modern_target_evidence(self):
        template = self.temp_path / "modern_template"
        template.mkdir()
        (template / "draft_info.json").write_text("{}", encoding="utf-8")
        failures = {
            "missing_projects": ({"projects_payload": {"ok": True, "projects": []}}, {}),
            "wrong_projects": ({"projects_payload": {"ok": True, "projects": [{"folder": "wrong", "path": "/tmp/wrong", "name": "wrong"}]}}, {}),
            "wrong_version": ({}, {"version": "9.2"}),
            "diverged": ({}, {"diverged": True}),
            "missing_candidates": ({}, {"candidates": []}),
        }
        for name, (fake_options, diagnosis_change) in failures.items():
            with self.subTest(name=name):
                shutil.rmtree(self.versions_dir / "version_001", ignore_errors=True)
                shutil.rmtree(self.drafts_root / "capcut_version_001", ignore_errors=True)
                self._accept("version_001")
                self._manifest(["version_001"])
                target = (self.drafts_root / "capcut_version_001").resolve()
                real_run = editor_handoff._run

                def change_target_diagnose(command, args, stage, timeout):
                    result = real_run(command, args, stage, timeout)
                    if diagnosis_change and stage == "diagnose" and Path(args[-1]).resolve(strict=True) == target:
                        result["json"] = {**result["json"], **diagnosis_change}
                    return result

                with mock.patch("tiktok_remix.editor_handoff._run", side_effect=change_target_diagnose):
                    report = handoff_capcut(
                        self.run_dir,
                        self._fake_capcut(compile_failure=False, modern=True, **fake_options),
                        template,
                    )

                entry = report["versions"][0]
                self.assertEqual(entry["failed_stage"], "target_validation")
                self.assertTrue(target.is_dir())
                self.assertFalse(any(stage["stage"] == "register" for stage in entry["stages"]))

    def test_handoff_accepts_real_shape_projects_evidence_without_name(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        template = self.temp_path / "real_shape_template"
        template.mkdir()
        (template / "draft_info.json").write_text("{}", encoding="utf-8")
        target = self.drafts_root.resolve() / "capcut_version_001"
        projects = {"ok": True, "projects": [{
            "folder": "capcut_version_001", "path": str(target / "draft_info.json"),
            "mtime": "2026-07-25T00:00:00.000Z", "root": "custom",
        }]}

        report = handoff_capcut(
            self.run_dir,
            self._fake_capcut(compile_failure=False, modern=True, projects_payload=projects),
            template,
        )

        self.assertEqual(report["versions"][0]["status"], "handoff_ready")

    def test_handoff_rejects_existing_draft_target_without_compiling(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        target = self.drafts_root / "capcut_version_001"
        target.mkdir()
        (target / "sentinel.txt").write_text("keep", encoding="utf-8")

        report = handoff_capcut(self.run_dir, self._fake_capcut(compile_failure=False))

        entry = report["versions"][0]
        self.assertEqual(entry["failed_stage"], "promote_target")
        self.assertEqual((target / "sentinel.txt").read_text(encoding="utf-8"), "keep")

    def test_handoff_preserves_raced_real_target_when_copytree_fails(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        target = self.drafts_root / "capcut_version_001"

        def raced_copytree(_source, destination):
            destination.mkdir()
            (destination / "sentinel.txt").write_text("race", encoding="utf-8")
            raise FileExistsError("raced")

        with mock.patch("tiktok_remix.editor_handoff.shutil.copytree", side_effect=raced_copytree):
            report = handoff_capcut(self.run_dir, self._fake_capcut(compile_failure=False))

        entry = report["versions"][0]
        self.assertEqual(entry["failed_stage"], "promote")
        self.assertEqual(entry["cleanup"], {"attempted": True, "removed": True})
        self.assertEqual((target / "sentinel.txt").read_text(encoding="utf-8"), "race")

    def test_handoff_stops_if_promotion_target_is_swapped_after_copytree(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        target = self.drafts_root / "capcut_version_001"
        outside = self.temp_path / "swapped_after_copytree"
        outside.mkdir()
        sentinel = outside / "sentinel.txt"
        sentinel.write_text("keep", encoding="utf-8")
        real_copytree = shutil.copytree
        calls = self.temp_path / "copytree-swap.calls"

        def copy_then_swap(source, destination):
            result = real_copytree(source, destination)
            shutil.rmtree(destination)
            destination.symlink_to(outside, target_is_directory=True)
            return result

        with mock.patch("tiktok_remix.editor_handoff.shutil.copytree", side_effect=copy_then_swap):
            report = handoff_capcut(self.run_dir, self._fake_capcut(
                compile_failure=False, call_log=calls
            ))

        entry = report["versions"][0]
        self.assertEqual(entry["failed_stage"], "promote_target")
        self.assertTrue(target.is_symlink())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
        self.assertFalse(any(str(target) in line for line in calls.read_text(encoding="utf-8").splitlines()))

    def test_handoff_stops_before_lint_if_target_is_swapped_after_diagnose(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        target = self.drafts_root / "capcut_version_001"
        outside = self.temp_path / "swapped_after_diagnose"
        outside.mkdir()
        sentinel = outside / "sentinel.txt"
        sentinel.write_text("keep", encoding="utf-8")
        calls = self.temp_path / "diagnose-swap.calls"
        real_run = editor_handoff._run

        def run_then_swap(command, args, stage, timeout):
            result = real_run(command, args, stage, timeout)
            if stage == "diagnose" and Path(args[-1]).resolve(strict=True) == target.resolve(strict=True):
                shutil.rmtree(target)
                target.symlink_to(outside, target_is_directory=True)
            return result

        with mock.patch("tiktok_remix.editor_handoff._run", side_effect=run_then_swap):
            report = handoff_capcut(self.run_dir, self._fake_capcut(
                compile_failure=False, call_log=calls
            ))

        entry = report["versions"][0]
        self.assertTrue(target.is_symlink())
        self.assertEqual(entry["failed_stage"], "promote_target")
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
        target_calls = [
            line for line in calls.read_text(encoding="utf-8").splitlines()
            if line.startswith("diagnose ") and "staging" not in line
        ]
        self.assertEqual(len(target_calls), 1)
        self.assertFalse(any(line.startswith("lint ") and "staging" not in line for line in calls.read_text(encoding="utf-8").splitlines()))
        self.assertFalse(any(line.startswith("register ") for line in calls.read_text(encoding="utf-8").splitlines()))

    def test_handoff_rejects_existing_or_dangling_draft_target_symlink_before_compile(self):
        for dangling in (False, True):
            with self.subTest(dangling=dangling):
                shutil.rmtree(self.versions_dir / "version_001", ignore_errors=True)
                self._accept("version_001")
                self._manifest(["version_001"])
                target = self.drafts_root / "capcut_version_001"
                linked = self.temp_path / ("missing" if dangling else "existing")
                if not dangling:
                    linked.mkdir()
                target.symlink_to(linked, target_is_directory=True)
                call_log = self.temp_path / "calls.log"
                call_log.unlink(missing_ok=True)

                report = handoff_capcut(self.run_dir, self._fake_capcut(compile_failure=False, call_log=call_log))

                entry = report["versions"][0]
                self.assertEqual(entry["failed_stage"], "promote_target")
                self.assertTrue(target.is_symlink())
                self.assertIn("compile", call_log.read_text())
                target.unlink()
                shutil.rmtree(self.versions_dir / "version_001" / "editor")

    def test_handoff_removes_only_new_unregistered_compile_target_after_failure(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        staging = self.versions_dir / "version_001" / "editor" / "capcut" / "staging" / "capcut_version_001"
        target = self.drafts_root / "capcut_version_001"
        sentinel = self.drafts_root / "sentinel"
        sentinel.mkdir()
        (sentinel / "keep.txt").write_text("keep", encoding="utf-8")

        report = handoff_capcut(self.run_dir, self._fake_capcut(
            compile_failure=False,
            forced_failure_stage="compile",
            create_target_stage="compile",
        ))

        entry = report["versions"][0]
        self.assertEqual(entry["failed_stage"], "compile")
        self.assertEqual(entry["cleanup"], {"attempted": True, "removed": True})
        self.assertFalse(staging.exists())
        self.assertFalse(target.exists())
        self.assertEqual((sentinel / "keep.txt").read_text(encoding="utf-8"), "keep")

    def test_handoff_records_cleanup_failure_without_touching_target_or_sentinel(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        staging = self.versions_dir / "version_001" / "editor" / "capcut" / "staging" / "capcut_version_001"
        target = self.drafts_root / "capcut_version_001"
        sentinel = self.drafts_root / "sentinel"
        sentinel.mkdir()

        with mock.patch("tiktok_remix.editor_handoff.shutil.rmtree", side_effect=OSError("locked")):
            report = handoff_capcut(self.run_dir, self._fake_capcut(
                compile_failure=False,
                forced_failure_stage="compile",
                create_target_stage="compile",
            ))

        entry = report["versions"][0]
        self.assertEqual(entry["failed_stage"], "compile")
        self.assertEqual(entry["cleanup"], {"attempted": True, "removed": False, "error": "locked"})
        self.assertTrue(staging.is_dir())
        self.assertFalse(target.exists())
        self.assertTrue(sentinel.is_dir())

    def test_handoff_stage_failure_cleans_only_local_staging_before_promotion(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        staging = self.versions_dir / "version_001" / "editor" / "capcut" / "staging" / "capcut_version_001"
        target = self.drafts_root / "capcut_version_001"
        sibling = self.drafts_root / "user_draft"
        sibling.mkdir()

        report = handoff_capcut(self.run_dir, self._fake_capcut(
            compile_failure=False,
            forced_failure_stage="diagnose",
        ))

        entry = report["versions"][0]
        self.assertEqual(entry["failed_stage"], "diagnose_staging")
        self.assertEqual(entry["cleanup"], {"attempted": True, "removed": True})
        self.assertFalse(staging.exists())
        self.assertFalse(target.exists())
        self.assertTrue(sibling.is_dir())

    def test_handoff_rejects_register_evidence_for_another_store_root(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        outside = self.temp_path / "other_store"
        outside.mkdir()

        report = handoff_capcut(self.run_dir, self._fake_capcut(
            compile_failure=False,
            register_payload={"ok": True, "store_root": str(outside)},
        ))

        entry = report["versions"][0]
        self.assertEqual(entry["failed_stage"], "register")
        self.assertTrue((self.drafts_root / "capcut_version_001").is_dir())

    def test_handoff_blocks_missing_or_nonexistent_capcut_draft_root(self):
        self._manifest([])
        missing = self.temp_path / "missing_drafts"
        payload = {
            "ok": True,
            "checks": [
                {"name": "node", "status": "ok"},
                {"name": "draft-dir", "status": "ok", "detail": f"CapCut: found ({missing})"},
            ],
        }

        report = handoff_capcut(self.run_dir, self._fake_capcut(doctor_payload=payload))

        self.assertEqual(report["status"], "blocked")

    def test_handoff_blocks_ambiguous_or_nonfound_capcut_draft_roots(self):
        self._manifest([])
        payloads = (
            [
                {"name": "node", "status": "ok"},
                {"name": "draft-dir", "status": "ok", "detail": f"CapCut: not found ({self.drafts_root})"},
            ],
            [
                {"name": "node", "status": "ok"},
                {"name": "draft-dir", "status": "ok", "detail": "CapCut: found (relative/drafts)"},
            ],
            [
                {"name": "node", "status": "ok"},
                {"name": "draft-dir", "status": "ok", "detail": f"CapCut: found ({self.drafts_root})"},
                {"name": "draft-dir", "status": "ok", "detail": f"CapCut: found ({self.temp_path})"},
            ],
        )

        for checks in payloads:
            with self.subTest(checks=checks):
                report = handoff_capcut(self.run_dir, self._fake_capcut(doctor_payload={"ok": True, "checks": checks}))
                self.assertEqual(report["status"], "blocked")

        for field in ("name", "id", "label", "detail"):
            check = {"name": "draft-dir", "status": "ok", "detail": f"CapCut: found ({self.drafts_root})"}
            check[field] = f"JianYing {check.get(field, '')}".strip()
            with self.subTest(jianying_field=field):
                report = handoff_capcut(self.run_dir, self._fake_capcut(doctor_payload={
                    "ok": True,
                    "checks": [{"name": "node", "status": "ok"}, check],
                }))
                self.assertEqual(report["status"], "blocked")

    def test_handoff_isolates_compile_failure_and_uses_only_qc_accepted_versions(self):
        first = self._accept("version_001")
        second = self._accept("version_002")
        rejected = self.versions_dir / "version_003"
        rejected.mkdir()
        (rejected / "timeline.json").write_text(json.dumps(self._timeline("version_003")), encoding="utf-8")
        (rejected / "roughcut.mp4").write_bytes(b"wrong")
        (rejected / "qc.json").write_text(json.dumps({"status": "rejected", "sha256": "wrong"}), encoding="utf-8")
        self._manifest(["version_001", "version_002", "version_003"])

        report = handoff_capcut(self.run_dir, self._fake_capcut())

        by_id = {item["video_id"]: item for item in report["versions"]}
        self.assertEqual(by_id["version_001"]["status"], "handoff_ready")
        self.assertEqual(by_id["version_002"]["failed_stage"], "compile")
        self.assertEqual(by_id["version_003"]["status"], "skipped")
        self.assertTrue((first / "editor" / "capcut" / "handoff.json").is_file())
        self.assertTrue((second / "editor" / "capcut" / "handoff.json").is_file())
        self.assertFalse((rejected / "editor").exists())

    def test_handoff_isolates_malformed_transform_and_overlay_spec_failures(self):
        first = self._accept("version_001")
        malformed = self._timeline("version_002")
        malformed["tracks"][0]["segments"][0]["transform"]["x"] = None
        self._accept("version_002", malformed)
        overlay = self._timeline("version_003")
        overlay["tracks"].append({"track_id": "overlay_001", "type": "overlay", "segments": []})
        self._accept("version_003", overlay)
        self._manifest(["version_001", "version_002", "version_003"])

        report = handoff_capcut(self.run_dir, self._fake_capcut())

        by_id = {item["video_id"]: item for item in report["versions"]}
        self.assertEqual(by_id["version_001"]["status"], "handoff_ready")
        self.assertEqual(by_id["version_002"]["failed_stage"], "spec")
        self.assertEqual(by_id["version_003"]["failed_stage"], "spec")
        self.assertTrue((first / "editor" / "capcut" / "handoff.json").is_file())

    def test_handoff_rejects_zero_exit_bad_json_stage_and_bad_write_guard(self):
        self._accept("version_001")
        self._accept("version_002")
        self._manifest(["version_001", "version_002"])

        report = handoff_capcut(self.run_dir, self._fake_capcut("compile_check", [], compile_failure=False))

        by_id = {item["video_id"]: item for item in report["versions"]}
        self.assertEqual(by_id["version_001"]["status"], "handoff_ready")
        self.assertEqual(by_id["version_002"]["failed_stage"], "compile_check")
        report = handoff_capcut(self.run_dir, self._fake_capcut("diagnose", {"ok": True, "write_guard": "blocked"}, compile_failure=False))
        by_id = {item["video_id"]: item for item in report["versions"]}
        self.assertEqual(by_id["version_002"]["failed_stage"], "diagnose_staging")

    def test_handoff_rejects_run_dir_outside_render_parent(self):
        with self.assertRaisesRegex(ValueError, "invalid run directory"):
            handoff_capcut(self.job_dir / "render" / ".." / "escaped", self._fake_capcut())


class JianYingHandoffTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temporary_directory.name)
        self.job_dir = make_plannable_job(self.temp_path, clip_count=12)
        self.run_dir = self.job_dir / "render" / "remix_test"
        self.versions_dir = self.run_dir / "versions"
        self.versions_dir.mkdir(parents=True)

    def tearDown(self):
        self.temporary_directory.cleanup()

    def _timeline(self, video_id):
        return CapCutHandoffTests._timeline(self, video_id)

    def _accept(self, video_id, accepted=True):
        version_dir = self.versions_dir / video_id
        version_dir.mkdir()
        (self.job_dir / "audio" / "music.wav").write_bytes(b"m")
        (version_dir / "timeline.json").write_text(
            json.dumps(self._timeline(video_id)), encoding="utf-8"
        )
        roughcut = version_dir / "roughcut.mp4"
        roughcut.write_bytes(video_id.encode())
        (version_dir / "qc.json").write_text(json.dumps({
            "status": "accepted" if accepted else "rejected",
            "sha256": hashlib.sha256(roughcut.read_bytes()).hexdigest(),
        }), encoding="utf-8")

    def _manifest(self, video_ids):
        (self.run_dir / "batch_manifest.json").write_text(json.dumps({
            "requested_count": len(video_ids),
            "versions": [{"video_id": video_id} for video_id in video_ids],
        }), encoding="utf-8")

    @staticmethod
    def _fake_cut(source, start_us, end_us, target):
        target.write_bytes(
            hashlib.sha256(
                source.read_bytes() + f":{start_us}:{end_us}".encode()
            ).digest()
        )

    def _package(self):
        with mock.patch(
            "tiktok_remix.editor_handoff._precut_media",
            side_effect=self._fake_cut,
        ):
            return build_jianying_package(self.run_dir)

    def _profile(self):
        profile = self.temp_path / "jianying-10.7.json"
        profile.write_text(json.dumps({
            "version": "10.7",
            "process_name": "JianyingPro.exe",
            "window_title_re": ".*剪映.*",
            "window_rect": [0, 0, 1920, 1080],
            "display_scale": 1.0,
            "draft_format": "encrypted",
            "timeline_origin_x": 100,
            "pixels_per_second": 100.0,
            "position_tolerance_us": 50_000,
            "saved_text": "Saved",
            "selectors": {
                "new_button": {"auto_id": "new"},
                "draft_name_input": {"auto_id": "draft-name"},
                "draft_identity": {"title": "{draft_name}"},
                "import_media_button": {"auto_id": "import-media"},
                "import_srt_button": {"auto_id": "import-srt"},
                "file_dialog": {"scope": "desktop", "title": "Open"},
                "file_name_input": {"scope": "desktop", "auto_id": "files"},
                "file_confirm": {"scope": "desktop", "auto_id": "file-confirm"},
                "imported_media_item": {"title": "{media_name}"},
                "imported_srt": {"title": "{srt_name}"},
                "media_item": {"title": "{media_name}"},
                "save_marker": {"title": "Saved"},
                "back_to_projects": {"auto_id": "back"},
                "projects_page": {"auto_id": "projects"},
                "draft_card": {"title": "{draft_name}"},
                "video_track": {"auto_id": "video-track"},
                "overlay_track": {"auto_id": "overlay-track"},
                "voice_track": {"auto_id": "voice-track"},
                "music_track": {"auto_id": "music-track"},
                "subtitle_track": {"auto_id": "subtitle-track"},
            },
        }), encoding="utf-8")
        return profile

    def test_package_rejects_stale_external_music_provenance(self):
        outside = self.temp_path / "library-music.wav"
        outside.write_bytes(b"library")
        original_digest = hashlib.sha256(outside.read_bytes()).hexdigest()
        music_plan_path = self.job_dir / "audio" / "music_plan.json"
        music_plan = json.loads(music_plan_path.read_text())
        music_plan["variants"][0]["file"] = str(outside)
        music_plan["variants"][0]["sha256"] = original_digest
        music_plan_path.write_text(json.dumps(music_plan), encoding="utf-8")
        self._accept("version_001")
        timeline_path = self.versions_dir / "version_001" / "timeline.json"
        timeline = json.loads(timeline_path.read_text())
        timeline["tracks"][2]["segments"][0]["provenance"] = {
            "source_id": str(outside),
            "source_fingerprint": original_digest,
        }
        timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
        outside.write_bytes(b"changed")
        music_plan["variants"][0]["sha256"] = hashlib.sha256(
            outside.read_bytes()
        ).hexdigest()
        music_plan_path.write_text(json.dumps(music_plan), encoding="utf-8")
        self._manifest(["version_001"])

        package_dir = self._package()
        report = json.loads((package_dir / "package.json").read_text())

        self.assertEqual(
            report["versions"],
            [{"video_id": "version_001", "status": "failed", "error": "invalid_version"}],
        )

    def test_media_path_accepts_only_hash_bound_derived_music_inside_job(self):
        item = self.job_dir / "render" / "audio_fix"
        audio = item / "audio"
        audio.mkdir(parents=True)
        music = audio / "music-bed.wav"
        music.write_bytes(b"derived licensed music")
        digest = hashlib.sha256(music.read_bytes()).hexdigest()
        (item / "audio-binding.json").write_text(json.dumps({
            "status": "ready",
            "music_track": {
                "source": "audio/music-bed.wav",
                "sha256": digest,
            },
        }), encoding="utf-8")
        source_id = music.relative_to(self.job_dir).as_posix()

        resolved = editor_handoff._media_path(
            source_id,
            self.job_dir,
            kind="music",
            source_fingerprint=digest,
        )

        self.assertEqual(resolved, source_id)
        music.write_bytes(b"mutated")
        with self.assertRaisesRegex(ValueError, "music integrity mismatch"):
            editor_handoff._media_path(
                source_id,
                self.job_dir,
                kind="music",
                source_fingerprint=digest,
            )

    def test_package_accepts_verified_absolute_music_from_formal_plan(self):
        outside = self.temp_path / "library-music.wav"
        outside.write_bytes(b"library")
        digest = hashlib.sha256(outside.read_bytes()).hexdigest()
        music_plan_path = self.job_dir / "audio" / "music_plan.json"
        music_plan = json.loads(music_plan_path.read_text())
        music_plan["variants"][0]["file"] = str(outside)
        music_plan["variants"][0]["sha256"] = digest
        music_plan_path.write_text(json.dumps(music_plan), encoding="utf-8")
        self._accept("version_001")
        timeline_path = self.versions_dir / "version_001" / "timeline.json"
        timeline = json.loads(timeline_path.read_text())
        timeline["tracks"][2]["segments"][0]["provenance"] = {
            "source_id": str(outside),
            "source_fingerprint": digest,
        }
        timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
        self._manifest(["version_001"])

        package_dir = self._package()

        report = json.loads((package_dir / "package.json").read_text())
        self.assertEqual(
            report["versions"],
            [{"video_id": "version_001", "status": "handoff_ready"}],
        )

    def test_package_rejects_mutated_relative_music_with_stale_plan_and_timeline(self):
        self._accept("version_001")
        music_path = self.job_dir / "audio" / "music.wav"
        original_digest = hashlib.sha256(music_path.read_bytes()).hexdigest()
        music_plan_path = self.job_dir / "audio" / "music_plan.json"
        music_plan = json.loads(music_plan_path.read_text())
        music_plan["variants"][0]["sha256"] = original_digest
        music_plan_path.write_text(json.dumps(music_plan), encoding="utf-8")
        timeline_path = self.versions_dir / "version_001" / "timeline.json"
        timeline = json.loads(timeline_path.read_text())
        timeline["tracks"][2]["segments"][0]["provenance"]["source_fingerprint"] = original_digest
        timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
        music_path.write_bytes(b"changed")
        self._manifest(["version_001"])

        package_dir = self._package()
        report = json.loads((package_dir / "package.json").read_text())

        self.assertEqual(
            report["versions"],
            [{"video_id": "version_001", "status": "failed", "error": "invalid_version"}],
        )

    def test_package_uses_only_qc_accepted_manifest_versions_and_relative_checked_paths(self):
        self._accept("version_001")
        self._accept("version_002", accepted=False)
        self._manifest(["version_001", "version_002"])

        package_dir = self._package()

        package = json.loads((package_dir / "package.json").read_text())
        self.assertEqual(package["status"], "handoff_ready")
        self.assertEqual(
            [(item["video_id"], item["status"]) for item in package["versions"]],
            [("version_001", "handoff_ready"), ("version_002", "skipped")],
        )
        version_manifest = json.loads(
            (package_dir / "versions" / "version_001" / "manifest.json").read_text()
        )
        self.assertEqual(version_manifest["subtitles"], "versions/version_001/subtitles.srt")
        paths = [
            segment["path"]
            for track in version_manifest["tracks"]
            for segment in track["segments"]
        ]
        self.assertTrue(paths)
        self.assertTrue(all(not Path(path).is_absolute() and ".." not in Path(path).parts for path in paths))
        self.assertFalse((package_dir / "versions" / "version_002").exists())
        checksums = json.loads((package_dir / "checksums.json").read_text())
        self.assertEqual(
            checksums,
            {
                path: hashlib.sha256((package_dir / path).read_bytes()).hexdigest()
                for path in checksums
            },
        )
        serialized = json.dumps(version_manifest)
        self.assertNotIn(str(self.temp_path), serialized)
        self.assertNotIn("/Users/", serialized)

    def test_package_reuses_identical_source_ranges_and_isolates_bad_version(self):
        self._accept("version_001")
        self._accept("version_002")
        bad = self._timeline("version_003")
        bad["tracks"][0]["segments"][0]["provenance"]["source_id"] = "../outside.mp4"
        self._accept("version_003")
        (self.versions_dir / "version_003" / "timeline.json").write_text(json.dumps(bad))
        self._manifest(["version_001", "version_002", "version_003"])

        with mock.patch(
            "tiktok_remix.editor_handoff._precut_media",
            side_effect=self._fake_cut,
        ) as cut:
            package_dir = build_jianying_package(self.run_dir)

        package = json.loads((package_dir / "package.json").read_text())
        by_id = {item["video_id"]: item for item in package["versions"]}
        self.assertEqual(by_id["version_001"]["status"], "handoff_ready")
        self.assertEqual(by_id["version_002"]["status"], "handoff_ready")
        self.assertEqual(by_id["version_003"]["status"], "failed")
        first = json.loads((package_dir / "versions" / "version_001" / "manifest.json").read_text())
        second = json.loads((package_dir / "versions" / "version_002" / "manifest.json").read_text())
        self.assertEqual(
            [segment["path"] for track in first["tracks"] for segment in track["segments"]],
            [segment["path"] for track in second["tracks"] for segment in track["segments"]],
        )
        self.assertEqual(cut.call_count, 3)

    def test_package_isolates_ffmpeg_timeout_and_continues_next_version(self):
        self._accept("version_001")
        self._accept("version_002")
        self._manifest(["version_001", "version_002"])
        calls = 0

        def timeout_once(source, start_us, end_us, target):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise subprocess.TimeoutExpired(["ffmpeg"], 120)
            self._fake_cut(source, start_us, end_us, target)

        with mock.patch(
            "tiktok_remix.editor_handoff._precut_media",
            side_effect=timeout_once,
        ):
            package_dir = build_jianying_package(self.run_dir)

        package = json.loads((package_dir / "package.json").read_text())
        self.assertEqual(
            [(item["video_id"], item["status"]) for item in package["versions"]],
            [("version_001", "failed"), ("version_002", "handoff_ready")],
        )

    def test_environment_dispatches_conservatively_and_fails_before_ui(self):
        valid = ready_jianying_probes()
        self.assertEqual(check_jianying_environment(valid)["strategy"], "ui")
        plaintext = check_jianying_environment(valid | {
            "version": "5.9", "expected_version": "5.9", "draft_format": "plaintext"
        })
        self.assertEqual((plaintext["status"], plaintext["strategy"]), ("ready", "direct"))
        self.assertEqual(
            check_jianying_environment(valid | {"draft_format": "plaintext"})["strategy"],
            "ui",
        )

        mutations = {
            "locked": {"input_unlocked": False},
            "wrong_rectangle": {"window_rect": (1, 0, 1920, 1080)},
            "wrong_scale": {"display_scale": 1.25},
            "wrong_version": {"version": "10.6"},
            "unverified": {"evidence_verified": False},
        }
        for reason, mutation in mutations.items():
            with self.subTest(reason=reason):
                result = check_jianying_environment(valid | mutation)
                self.assertEqual(result["status"], "blocked")
                self.assertIn(reason, result["errors"])
        self.assertEqual(
            check_jianying_environment(valid | {"draft_format": "unknown"})["strategy"],
            "ui",
        )

    def test_queue_resumes_by_step_and_continues_after_one_version_failure(self):
        for video_id in ("version_001", "version_002", "version_003"):
            self._accept(video_id)
        self._manifest(["version_001", "version_002", "version_003"])
        package_dir = self._package()
        ready = ready_jianying_probes()

        class Backend:
            def __init__(self):
                self.calls = []
                self.fail = True

            def run_step(self, step, manifest):
                video_id = manifest["video_id"]
                self.calls.append((video_id, step))
                if self.fail and video_id == "version_002" and step == "assemble_order":
                    raise RuntimeError("injected")
                return verified_jianying_step(step, manifest)

            def capture_failure(self, video_id):
                path = package_dir / "evidence" / f"{video_id}.png"
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"png")
                return path

        backend = Backend()
        first = run_jianying_queue(package_dir, probes=ready, backend=backend)

        by_id = {item["video_id"]: item for item in first["versions"]}
        self.assertEqual(by_id["version_001"]["status"], "completed")
        self.assertEqual(by_id["version_002"]["failed_step"], "assemble_order")
        self.assertEqual(by_id["version_003"]["status"], "completed")
        screenshot = Path(by_id["version_002"]["failure_screenshot"])
        self.assertFalse(screenshot.is_absolute())
        self.assertTrue((package_dir / screenshot).is_file())
        completed_calls = list(backend.calls)

        backend.fail = False
        second = run_jianying_queue(package_dir, probes=ready, backend=backend)

        self.assertEqual(second["status"], "completed")
        new_calls = backend.calls[len(completed_calls):]
        self.assertEqual(new_calls[0], ("version_002", "assemble_order"))
        self.assertFalse(any(video_id in {"version_001", "version_003"} for video_id, _ in new_calls))

    def test_real_queue_on_mac_blocks_without_loading_windows_backend(self):
        with mock.patch(
            "tiktok_remix.jianying_ui._windows_backend",
            side_effect=AssertionError("must not load"),
        ):
            report = run_jianying_queue(self.temp_path)
        self.assertEqual(report["status"], "blocked")

    def test_queue_rejects_nonprefix_resume_state_before_backend(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        package_dir = self._package()
        state_dir = package_dir / "queue" / "version_001"
        state_dir.mkdir(parents=True)
        (state_dir / "state.json").write_text(json.dumps({
            "video_id": "version_001",
            "completed_steps": ["save"],
            "evidence": {},
        }))
        probes = ready_jianying_probes()
        backend = mock.Mock()

        report = run_jianying_queue(package_dir, probes=probes, backend=backend)

        self.assertEqual(report["versions"][0]["failed_step"], "load")
        backend.run_step.assert_not_called()

    def test_queue_rejects_checksum_valid_media_symlink_before_backend(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        package_dir = self._package()
        media = next((package_dir / "media").iterdir())
        outside = self.temp_path / media.name
        media.replace(outside)
        media.symlink_to(outside)
        probes = ready_jianying_probes()
        backend = mock.Mock()

        report = run_jianying_queue(package_dir, probes=probes, backend=backend)

        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["reason"], "invalid_package")
        backend.run_step.assert_not_called()

    def test_queue_rejects_checksum_missing_or_extra_immutable_file(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        for mutation in ("missing_checksum", "extra_file"):
            with self.subTest(mutation=mutation):
                shutil.rmtree(self.run_dir / "jianying_package", ignore_errors=True)
                package_dir = self._package()
                if mutation == "missing_checksum":
                    checksums_path = package_dir / "checksums.json"
                    checksums = json.loads(checksums_path.read_text())
                    checksums.pop(next(iter(checksums)))
                    checksums_path.write_text(json.dumps(checksums))
                else:
                    (package_dir / "rogue.txt").write_text("not declared")
                backend = mock.Mock()

                report = run_jianying_queue(
                    package_dir, probes=ready_jianying_probes(), backend=backend
                )

                self.assertEqual(report["status"], "blocked")
                self.assertEqual(report["reason"], "invalid_package")
                backend.run_step.assert_not_called()

    def test_nested_runtime_named_files_remain_checksum_protected(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        for name in ("queue_report.json", "checksums.json"):
            with self.subTest(name=name):
                shutil.rmtree(self.run_dir / "jianying_package", ignore_errors=True)
                package_dir = self._package()
                (package_dir / "versions" / "version_001" / name).write_text("rogue")
                backend = mock.Mock()

                report = run_jianying_queue(
                    package_dir, probes=ready_jianying_probes(), backend=backend
                )

                self.assertEqual(report["status"], "blocked")
                self.assertEqual(report["reason"], "invalid_package")
                backend.run_step.assert_not_called()

    def test_queue_rejects_symlinked_queue_root_before_backend(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        package_dir = self._package()
        outside = self.temp_path / "outside_queue"
        outside.mkdir()
        (package_dir / "queue").symlink_to(outside, target_is_directory=True)
        backend = mock.Mock()

        report = run_jianying_queue(
            package_dir, probes=ready_jianying_probes(), backend=backend
        )

        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["reason"], "unsafe_queue")
        backend.run_step.assert_not_called()
        self.assertEqual(list(outside.iterdir()), [])

    def test_queue_rejects_symlinked_version_state_directory_before_backend(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        package_dir = self._package()
        queue = package_dir / "queue"
        queue.mkdir()
        outside = self.temp_path / "outside_state"
        outside.mkdir()
        (queue / "version_001").symlink_to(outside, target_is_directory=True)
        backend = mock.Mock()

        report = run_jianying_queue(
            package_dir, probes=ready_jianying_probes(), backend=backend
        )

        self.assertEqual(report["versions"][0]["failed_step"], "load")
        backend.run_step.assert_not_called()
        self.assertEqual(list(outside.iterdir()), [])

    def test_queue_rejects_untrusted_resume_identity_or_evidence_before_backend(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        payloads = (
            {
                "video_id": "version_999",
                "completed_steps": ["create_blank_draft"],
                "evidence": {"create_blank_draft": verified_jianying_step("create_blank_draft")},
            },
            {
                "video_id": "version_001",
                "completed_steps": ["create_blank_draft"],
                "evidence": {},
            },
            {
                "video_id": "version_001",
                "completed_steps": list(STEPS),
                "evidence": {
                    step: {"verified": True}
                    for step in (
                        "create_blank_draft", "import_media_srt", "assemble_order",
                        "save", "reopen", "verify_tracks",
                    )
                },
            },
        )
        for index, payload in enumerate(payloads):
            with self.subTest(index=index):
                shutil.rmtree(self.run_dir / "jianying_package", ignore_errors=True)
                package_dir = self._package()
                state_dir = package_dir / "queue" / "version_001"
                state_dir.mkdir(parents=True)
                (state_dir / "state.json").write_text(json.dumps(payload))
                backend = mock.Mock()

                report = run_jianying_queue(
                    package_dir, probes=ready_jianying_probes(), backend=backend
                )

                self.assertEqual(report["versions"][0]["failed_step"], "load")
                backend.run_step.assert_not_called()

    def test_queue_rejects_final_draft_identity_mismatch_before_backend(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        package_dir = self._package()
        manifest = json.loads(
            (package_dir / "versions" / "version_001" / "manifest.json").read_text()
        )
        evidence = {
            step: verified_jianying_step(step, manifest)
            for step in STEPS
        }
        evidence["verify_tracks"]["native_draft_id"] = "another-draft"
        state_dir = package_dir / "queue" / "version_001"
        state_dir.mkdir(parents=True)
        (state_dir / "state.json").write_text(json.dumps({
            "video_id": "version_001",
            "completed_steps": list(STEPS),
            "evidence": evidence,
        }))
        backend = mock.Mock()

        report = run_jianying_queue(
            package_dir, probes=ready_jianying_probes(), backend=backend
        )

        self.assertEqual(report["versions"][0]["failed_step"], "load")
        backend.run_step.assert_not_called()

    def test_queue_rejects_forged_nonempty_save_marker_before_backend(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        package_dir = self._package()
        manifest = json.loads(
            (package_dir / "versions" / "version_001" / "manifest.json").read_text()
        )
        completed = list(STEPS[:4])
        evidence = {
            step: verified_jianying_step(step, manifest)
            for step in completed
        }
        evidence["save"]["save_marker"] = "forged-but-nonempty"
        state_dir = package_dir / "queue" / "version_001"
        state_dir.mkdir(parents=True)
        (state_dir / "state.json").write_text(json.dumps({
            "video_id": "version_001",
            "completed_steps": completed,
            "evidence": evidence,
        }))
        backend = mock.Mock()

        report = run_jianying_queue(
            package_dir,
            probes=ready_jianying_probes(),
            backend=backend,
            profile_path=self._profile(),
        )

        self.assertEqual(report["versions"][0]["failed_step"], "load")
        backend.run_step.assert_not_called()

    def test_queue_rejects_verified_flag_without_manifest_postcondition(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        package_dir = self._package()

        class Backend:
            def run_step(self, step, _manifest):
                return {"step": step, "verified": True}

            def capture_failure(self, video_id):
                path = package_dir / "evidence" / f"{video_id}.png"
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"failure")
                return path

        report = run_jianying_queue(
            package_dir, probes=ready_jianying_probes(), backend=Backend()
        )

        self.assertEqual(report["versions"][0]["failed_step"], "create_blank_draft")
        self.assertEqual(
            json.loads(
                (package_dir / "queue" / "version_001" / "state.json").read_text()
            )["completed_steps"],
            [],
        )

    def test_environment_requires_every_probe_and_verified_process(self):
        valid = ready_jianying_probes()
        for key in valid:
            with self.subTest(missing=key):
                probes = dict(valid)
                probes.pop(key)
                result = check_jianying_environment(probes)
                self.assertEqual(result["status"], "blocked")
                self.assertIn(f"missing_{key}", result["errors"])
        result = check_jianying_environment(valid | {"process_verified": False})
        self.assertEqual(result["status"], "blocked")
        self.assertIn("process_unverified", result["errors"])

    def test_win32_signatures_are_pointer_safe_and_input_desktop_gate_is_conservative(self):
        import ctypes
        from ctypes import wintypes

        class Function:
            pass

        user32 = SimpleNamespace(**{
            name: Function() for name in (
                "EnumWindows", "GetWindowTextLengthW", "GetWindowTextW",
                "GetWindowThreadProcessId", "GetWindowRect", "GetDpiForWindow",
                "OpenInputDesktop", "GetUserObjectInformationW", "CloseDesktop",
                "GetForegroundWindow",
            )
        })
        kernel32 = SimpleNamespace(**{
            name: Function() for name in (
                "OpenProcess", "QueryFullProcessImageNameW", "CloseHandle",
            )
        })
        version = SimpleNamespace(**{
            name: Function() for name in (
                "GetFileVersionInfoSizeW", "GetFileVersionInfoW", "VerQueryValueW",
            )
        })

        jianying_ui._configure_windows_apis(user32, kernel32, version)

        self.assertIs(user32.GetForegroundWindow.restype, wintypes.HWND)
        self.assertIs(user32.OpenInputDesktop.restype, wintypes.HANDLE)
        self.assertIs(kernel32.OpenProcess.restype, wintypes.HANDLE)
        self.assertEqual(user32.GetWindowRect.argtypes[0], wintypes.HWND)
        self.assertEqual(kernel32.CloseHandle.argtypes, [wintypes.HANDLE])

        class DesktopApi:
            def __init__(self, name, foreground):
                self.name = name
                self.foreground = foreground

            def OpenInputDesktop(self, *_):
                return 123

            def GetUserObjectInformationW(self, _handle, _index, buffer, _size, needed):
                text = ctypes.create_unicode_buffer(self.name)
                ctypes.memmove(buffer, text, ctypes.sizeof(text))
                needed._obj.value = ctypes.sizeof(text)
                return True

            def GetForegroundWindow(self):
                return self.foreground

            def CloseDesktop(self, _):
                return True

        self.assertTrue(jianying_ui._input_desktop_ready(DesktopApi("Default", 77), 77))
        self.assertFalse(jianying_ui._input_desktop_ready(DesktopApi("Other", 77), 77))
        self.assertFalse(jianying_ui._input_desktop_ready(DesktopApi("Default", 88), 77))

    def test_default_windows_profile_path_executes_native_probe_and_pywinauto_backend(self):
        self._accept("version_001")
        timeline_path = self.versions_dir / "version_001" / "timeline.json"
        timeline = json.loads(timeline_path.read_text())
        repeated = json.loads(json.dumps(timeline["tracks"][0]["segments"][0]))
        repeated["segment_id"] = "clip-repeat"
        repeated["timeline_range"] = {"start_us": 1_500_000, "end_us": 2_500_000}
        timeline["tracks"][0]["segments"].append(repeated)
        timeline_path.write_text(json.dumps(timeline))
        self._manifest(["version_001"])
        package_dir = self._package()
        profile = self._profile()
        clicked = []
        manifest = json.loads(
            (package_dir / "versions" / "version_001" / "manifest.json").read_text()
        )

        class Rectangle:
            def __init__(self, left, top, right, bottom):
                self.left, self.top, self.right, self.bottom = left, top, right, bottom

        class NativeClip:
            def __init__(self, name, left, width):
                self.name = name
                self.bounds = Rectangle(left, 0, left + width, 20)

            def window_text(self):
                return self.name

            def rectangle(self):
                return self.bounds

            def is_enabled(self):
                return True

        native_tracks = {}
        for track in manifest["tracks"]:
            native_tracks[f"{track['type']}-track"] = [
                NativeClip(
                    Path(segment["path"]).name,
                    round(100 + segment["timeline_start_us"] / 1_000_000 * 100),
                    round(segment["duration_us"] / 1_000_000 * 100),
                )
                for segment in sorted(
                    track["segments"], key=lambda item: item["timeline_start_us"]
                )
            ]
        native_tracks["subtitle-track"] = [NativeClip("subtitles.srt", 100, 100)]
        track_y = {
            "video-track": 120,
            "overlay-track": 180,
            "voice-track": 240,
            "music-track": 300,
            "subtitle-track": 360,
        }

        class Control:
            def __init__(self, locator):
                self.locator = locator

            def wait(self, *_args, **_kwargs):
                return self

            def click_input(self, double=False):
                clicked.append(("click", self.locator, double))

            def double_click_input(self):
                clicked.append(("double_click", self.locator, True))

            def set_edit_text(self, value):
                clicked.append(("set_text", self.locator, value))

            def drag_mouse_input(self, *, dst):
                clicked.append(("drag", self.locator, dst))

            def exists(self, **_kwargs):
                return True

            def is_enabled(self):
                return True

            def children(self):
                return native_tracks.get(self.locator.get("auto_id"), [])

            def rectangle(self):
                y = track_y.get(self.locator.get("auto_id"), 20)
                return Rectangle(0, y - 20, 1920, y + 20)

            def window_text(self):
                return self.locator.get("title", "")

        class Window(Control):
            def child_window(self, **locator):
                return Control(locator)

            def capture_as_image(self):
                return SimpleNamespace(save=lambda path: Path(path).write_bytes(b"png"))

        desktop = SimpleNamespace(window=lambda **locator: Window(locator))
        modules = {
            "pywinauto": SimpleNamespace(Desktop=lambda **_kwargs: desktop),
            "pywinauto.keyboard": SimpleNamespace(
                send_keys=lambda keys: clicked.append(("send_keys", keys))
            ),
        }
        snapshot = {
            "process_verified": True,
            "version": "10.7",
            "input_unlocked": True,
            "window_rect": (0, 0, 1920, 1080),
            "display_scale": 1.0,
            "evidence_verified": True,
        }

        def snapshot_after_profile_replace(_profile):
            profile.write_text("{}")
            return snapshot

        with mock.patch.object(platform, "system", return_value="Windows"), mock.patch(
            "tiktok_remix.jianying_ui._windows_snapshot",
            side_effect=snapshot_after_profile_replace,
        ) as native, mock.patch.dict(sys.modules, modules):
            report = run_jianying_queue(package_dir, profile_path=profile)

        self.assertEqual(report["status"], "completed")
        native.assert_called_once()
        self.assertTrue(any(call[0] == "set_text" and "version_001" in call[2] for call in clicked))
        self.assertTrue(any(call[0] == "send_keys" and call[1] == "^s" for call in clicked))
        control_clicks = [
            call[1].get("auto_id")
            for call in clicked
            if call[0] in {"click", "double_click"}
        ]
        self.assertEqual(
            [
                value for value in control_clicks
                if value in {"import-media", "import-srt", "file-confirm"}
            ],
            ["import-media", "file-confirm", "import-srt", "file-confirm"],
        )
        back_index = next(
            index for index, call in enumerate(clicked)
            if call[0] in {"click", "double_click"} and call[1].get("auto_id") == "back"
        )
        reopen_index = next(
            index for index, call in enumerate(clicked)
            if call[0] == "double_click"
            and call[1].get("title") == "jianying_version_001"
        )
        self.assertLess(back_index, reopen_index)
        expected_drag = [
            (
                Path(segment["path"]).name,
                (
                    round(100 + segment["timeline_start_us"] / 1_000_000 * 100),
                    track_y[f"{track_type}-track"],
                ),
            )
            for _, _, track_type, segment in sorted(
                (
                    (segment["timeline_start_us"], track_index, track["type"], segment)
                    for track_index, track in enumerate(manifest["tracks"])
                    for segment in track["segments"]
                ),
                key=lambda item: (item[0], item[1]),
            )
        ]
        self.assertEqual(
            [
                (call[1]["title"], call[2])
                for call in clicked if call[0] == "drag"
            ],
            expected_drag,
        )
        verify = json.loads(
            (package_dir / "queue" / "version_001" / "state.json").read_text()
        )["evidence"]["verify_tracks"]
        self.assertEqual(
            verify["track_counts"],
            {"video": 2, "overlay": 0, "voice": 1, "music": 1, "subtitle": 1},
        )
        self.assertEqual(
            verify["editable"],
            {
                "video": True, "overlay": True, "voice": True,
                "music": True, "subtitle": True,
            },
        )
        self.assertTrue(verify["reopened"])
        self.assertEqual(verify["native_draft_id"], "jianying_version_001")

    def test_queue_carries_skipped_package_versions_and_never_reports_false_completion(self):
        self._accept("version_001")
        self._accept("version_002", accepted=False)
        self._manifest(["version_001", "version_002", "version_003"])
        package_dir = self._package()

        class Backend:
            def run_step(self, step, manifest):
                return verified_jianying_step(step, manifest)

            def capture_failure(self, _video_id):
                raise AssertionError("not used")

        report = run_jianying_queue(
            package_dir, probes=ready_jianying_probes(), backend=Backend()
        )

        self.assertEqual(report["status"], "needs_attention")
        self.assertEqual(report["requested_count"], 3)
        self.assertEqual(
            [(item["video_id"], item["status"]) for item in report["versions"]],
            [
                ("version_001", "completed"),
                ("version_002", "skipped"),
                ("version_003", "skipped"),
            ],
        )

    def test_invalid_profile_control_blocks_before_native_probe_or_desktop(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        package_dir = self._package()
        profile_path = self._profile()
        profile = json.loads(profile_path.read_text())
        profile["selectors"]["new_button"] = {}
        profile_path.write_text(json.dumps(profile))

        with mock.patch.object(platform, "system", return_value="Windows"), mock.patch(
            "tiktok_remix.jianying_ui._windows_snapshot"
        ) as native, mock.patch.dict(
            sys.modules,
            {"pywinauto": SimpleNamespace(Desktop=mock.Mock(side_effect=AssertionError("desktop")))},
        ):
            report = run_jianying_queue(package_dir, profile_path=profile_path)

        self.assertEqual(report["status"], "blocked")
        native.assert_not_called()

    def test_profile_rejects_scope_locator_types_and_regex_before_native_probe(self):
        mutations = (
            ("file_dialog", "scope", "main"),
            ("new_button", "scope", "desktop"),
            ("new_button", "auto_id", ""),
            ("new_button", "found_index", True),
            ("new_button", "found_index", -1),
            ("new_button", "title_re", "("),
        )
        for selector, key, value in mutations:
            with self.subTest(selector=selector, key=key, value=value):
                profile_path = self._profile()
                profile = json.loads(profile_path.read_text())
                profile["selectors"][selector][key] = value
                if key == "scope" and selector == "file_dialog":
                    profile["selectors"][selector].pop("title", None)
                profile_path.write_text(json.dumps(profile))
                with mock.patch(
                    "tiktok_remix.jianying_ui._windows_snapshot"
                ) as native:
                    with self.assertRaisesRegex(ValueError, "invalid JianYing profile"):
                        jianying_ui._load_profile(profile_path)
                native.assert_not_called()

    def test_profile_rejects_timeline_origin_outside_window_and_unsafe_tolerance(self):
        mutations = (
            {"window_rect": [101, 0, 1920, 1080]},
            {"timeline_origin_x": 1921},
            {"position_tolerance_us": -1},
            {"position_tolerance_us": 50_001},
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                profile_path = self._profile()
                profile = json.loads(profile_path.read_text())
                profile.update(mutation)
                profile_path.write_text(json.dumps(profile))

                with self.assertRaisesRegex(ValueError, "invalid JianYing profile"):
                    jianying_ui._load_profile(profile_path)

    def test_assemble_rejects_native_track_bounds_before_any_drag(self):
        profile = json.loads(self._profile().read_text())
        manifest = {
            "tracks": [{
                "type": "video",
                "segments": [{
                    "path": "media/checksum.mp4",
                    "timeline_start_us": 0,
                    "duration_us": 1_000_000,
                }],
            }],
        }

        class Rectangle:
            def __init__(self, left, top, right, bottom):
                self.left, self.top = left, top
                self.right, self.bottom = right, bottom

        class Control:
            def wait(self, *_args, **_kwargs):
                return self

            def exists(self, **_kwargs):
                return True

            def children(self):
                return []

        cases = (
            Rectangle(101, 100, 500, 140),
            Rectangle(0, 100, 150, 140),
            Rectangle(0, 140, 500, 100),
        )
        for rectangle in cases:
            with self.subTest(rectangle=vars(rectangle)):
                dragged = []

                class Media(Control):
                    def drag_mouse_input(self, *, dst):
                        dragged.append(dst)

                class Track(Control):
                    def rectangle(self):
                        return rectangle

                class Window(Control):
                    def child_window(self, **locator):
                        if locator.get("title") == "checksum.mp4":
                            return Media()
                        if locator.get("auto_id") == "video-track":
                            return Track()
                        return Control()

                backend = jianying_ui._PywinautoBackend(
                    self.temp_path,
                    profile,
                    SimpleNamespace(window=lambda **_locator: Window()),
                    lambda _keys: None,
                )

                with self.assertRaisesRegex(ValueError, "outside native track"):
                    backend._assemble_order(manifest)

                self.assertEqual(dragged, [])

    def test_assemble_validates_all_placements_before_first_drag(self):
        profile = json.loads(self._profile().read_text())
        manifest = {
            "tracks": [{
                "type": "video",
                "segments": [
                    {
                        "path": "media/first.mp4",
                        "timeline_start_us": 0,
                        "duration_us": 500_000,
                    },
                    {
                        "path": "media/second.mp4",
                        "timeline_start_us": 1_000_000,
                        "duration_us": 1_000_000,
                    },
                ],
            }],
        }
        dragged = []

        class Rectangle:
            left, top, right, bottom = 0, 100, 250, 140

        class Control:
            def wait(self, *_args, **_kwargs):
                return self

            def exists(self, **_kwargs):
                return True

        class Media(Control):
            def drag_mouse_input(self, *, dst):
                dragged.append(dst)

        class Track(Control):
            def rectangle(self):
                return Rectangle()

        class Window(Control):
            def child_window(self, **locator):
                if locator.get("title") in {"first.mp4", "second.mp4"}:
                    return Media()
                if locator.get("auto_id") == "video-track":
                    return Track()
                return Control()

        backend = jianying_ui._PywinautoBackend(
            self.temp_path,
            profile,
            SimpleNamespace(window=lambda **_locator: Window()),
            lambda _keys: None,
        )

        with self.assertRaisesRegex(ValueError, "outside native track"):
            backend._assemble_order(manifest)

        self.assertEqual(dragged, [])

    def test_failure_screenshot_refuses_existing_or_symlink_target_atomically(self):
        package_dir = self.temp_path / "package"
        package_dir.mkdir()
        evidence = package_dir / "evidence"
        evidence.mkdir()
        profile = json.loads(self._profile().read_text())

        class Window:
            def wait(self, *_args, **_kwargs):
                return self

            def capture_as_image(self):
                return SimpleNamespace(save=lambda path: Path(path).write_bytes(b"new"))

        desktop = SimpleNamespace(window=lambda **_locator: Window())
        backend = jianying_ui._PywinautoBackend(
            package_dir, profile, desktop, lambda _keys: None
        )
        outside = self.temp_path / "outside.png"
        outside.write_bytes(b"keep")
        target = evidence / "version_001.png"
        for symlink in (False, True):
            with self.subTest(symlink=symlink):
                target.unlink(missing_ok=True)
                if symlink:
                    target.symlink_to(outside)
                else:
                    target.write_bytes(b"keep")

                with self.assertRaisesRegex(ValueError, "unsafe screenshot target"):
                    backend.capture_failure("version_001")

                self.assertEqual(outside.read_bytes(), b"keep")
                self.assertFalse((evidence / "version_001.tmp.png").exists())
        target.unlink()
        shutil.rmtree(evidence)
        evidence.symlink_to(self.temp_path, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "unsafe directory"):
            backend.capture_failure("version_001")
        evidence.unlink()
        evidence.mkdir()
        saved = backend.capture_failure("version_001")
        self.assertEqual(saved.read_bytes(), b"new")
        self.assertFalse((evidence / "version_001.tmp.png").exists())

    def test_save_postcondition_uses_native_saved_text_not_manifest_value(self):
        profile = json.loads(self._profile().read_text())

        class Control:
            def wait(self, *_args, **_kwargs):
                return self

            def exists(self, **_kwargs):
                return True

            def window_text(self):
                return "Not saved"

        class Window(Control):
            def child_window(self, **_locator):
                return Control()

        backend = jianying_ui._PywinautoBackend(
            self.temp_path,
            profile,
            SimpleNamespace(window=lambda **_locator: Window()),
            lambda _keys: None,
        )

        evidence = backend._save({"draft_name": "jianying_version_001"})

        self.assertFalse(evidence["verified"])
        self.assertEqual(evidence["save_marker"], "Not saved")

    def test_native_snapshot_rejects_wrong_order_timing_editability_and_missing_subtitle(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        package_dir = self._package()
        manifest = json.loads(
            (package_dir / "versions" / "version_001" / "manifest.json").read_text()
        )
        video = next(track for track in manifest["tracks"] if track["type"] == "video")
        duplicate = json.loads(json.dumps(video["segments"][0]))
        duplicate["timeline_start_us"] += 2_000_000
        video["segments"].append(duplicate)
        facts = jianying_ui._manifest_facts(manifest)
        snapshot = verified_jianying_step("assemble_order", manifest)["native_snapshot"]

        self.assertTrue(jianying_ui._snapshot_matches_manifest(snapshot, facts, 50_000))
        self.assertEqual(
            [item["media_name"] for item in snapshot["tracks"]["video"]],
            [
                Path(video["segments"][0]["path"]).name,
                Path(duplicate["path"]).name,
            ],
        )

        wrong_basename = json.loads(json.dumps(snapshot))
        wrong_basename["tracks"]["video"][0]["media_name"] = "wrong-sha.mp4"
        self.assertFalse(
            jianying_ui._snapshot_matches_manifest(wrong_basename, facts, 50_000)
        )
        wrong_track = json.loads(json.dumps(snapshot))
        wrong_track["tracks"]["overlay"].append(
            wrong_track["tracks"]["video"].pop(0)
        )
        self.assertFalse(
            jianying_ui._snapshot_matches_manifest(wrong_track, facts, 50_000)
        )
        wrong_order = json.loads(json.dumps(snapshot))
        wrong_order["tracks"]["video"].reverse()
        self.assertFalse(
            jianying_ui._snapshot_matches_manifest(wrong_order, facts, 50_000)
        )
        wrong_timing = json.loads(json.dumps(snapshot))
        wrong_timing["tracks"]["video"][0]["start_us"] += 50_001
        self.assertFalse(
            jianying_ui._snapshot_matches_manifest(wrong_timing, facts, 50_000)
        )
        wrong_duration = json.loads(json.dumps(snapshot))
        wrong_duration["tracks"]["video"][0]["duration_us"] += 50_001
        self.assertFalse(
            jianying_ui._snapshot_matches_manifest(wrong_duration, facts, 50_000)
        )
        locked = json.loads(json.dumps(snapshot))
        locked["tracks"]["voice"][0]["editable"] = False
        self.assertFalse(jianying_ui._snapshot_matches_manifest(locked, facts, 50_000))
        missing_subtitle = json.loads(json.dumps(snapshot))
        missing_subtitle["subtitle"] = []
        self.assertFalse(
            jianying_ui._snapshot_matches_manifest(missing_subtitle, facts, 50_000)
        )

    def test_package_removes_failed_version_temporary_and_orphan_media(self):
        failed = self._timeline("version_001")
        failed["tracks"][0]["segments"][0]["provenance"]["source_id"] = (
            "materials/clips/clip_002.mp4"
        )
        failed["tracks"][1]["segments"][0]["provenance"]["source_id"] = "missing.wav"
        (self.job_dir / "materials" / "clips" / "clip_002.mp4").write_bytes(b"unique-failed")
        self._accept("version_001")
        (self.versions_dir / "version_001" / "timeline.json").write_text(json.dumps(failed))
        self._accept("version_002")
        self._manifest(["version_001", "version_002"])

        package_dir = self._package()

        manifest = json.loads(
            (package_dir / "versions" / "version_002" / "manifest.json").read_text()
        )
        referenced = {
            segment["path"]
            for track in manifest["tracks"]
            for segment in track["segments"]
        }
        actual = {
            path.relative_to(package_dir).as_posix()
            for path in (package_dir / "media").iterdir()
        }
        self.assertEqual(actual, referenced)
        self.assertFalse((package_dir / "versions" / "version_001.tmp").exists())

    def test_package_removes_staging_when_batch_manifest_is_invalid(self):
        self._manifest(["version_001"])
        (self.run_dir / "batch_manifest.json").write_text("{")

        with self.assertRaisesRegex(ValueError, "invalid batch manifest"):
            build_jianying_package(self.run_dir)

        self.assertFalse((self.run_dir / "jianying_package.tmp").exists())

    def test_package_rejects_requested_count_mismatch_and_cleans_staging(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        batch = json.loads((self.run_dir / "batch_manifest.json").read_text())
        batch["requested_count"] = 2
        (self.run_dir / "batch_manifest.json").write_text(json.dumps(batch))

        with self.assertRaisesRegex(ValueError, "invalid batch manifest"):
            build_jianying_package(self.run_dir)

        self.assertFalse((self.run_dir / "jianying_package.tmp").exists())

    def test_queue_rejects_package_requested_count_mismatch(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        package_dir = self._package()
        package_path = package_dir / "package.json"
        package = json.loads(package_path.read_text())
        package["requested_count"] = 2
        package_path.write_text(json.dumps(package))
        checksums_path = package_dir / "checksums.json"
        checksums = json.loads(checksums_path.read_text())
        checksums["package.json"] = hashlib.sha256(package_path.read_bytes()).hexdigest()
        checksums_path.write_text(json.dumps(checksums))
        backend = mock.Mock()

        report = run_jianying_queue(
            package_dir, probes=ready_jianying_probes(), backend=backend
        )

        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["reason"], "invalid_package")
        backend.run_step.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe required")
    def test_package_precuts_one_bounded_real_media_version(self):
        self._accept("version_001")
        self._manifest(["version_001"])
        subprocess.run([
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
            "color=c=blue:s=320x568:d=3", "-c:v", "libx264",
            "-g", "90", "-keyint_min", "90", "-sc_threshold", "0",
            str(self.job_dir / "materials" / "clips" / "clip_001.mp4"),
        ], check=True)
        for name, frequency in (("voice.wav", 440), ("music.wav", 220)):
            subprocess.run([
                "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                f"sine=frequency={frequency}:duration=3",
                str(self.job_dir / "audio" / name),
            ], check=True)

        music_path = self.job_dir / "audio" / "music.wav"
        music_sha256 = hashlib.sha256(music_path.read_bytes()).hexdigest()
        music_plan_path = self.job_dir / "audio" / "music_plan.json"
        music_plan = json.loads(music_plan_path.read_text())
        music_plan["variants"][0]["sha256"] = music_sha256
        music_plan_path.write_text(json.dumps(music_plan), encoding="utf-8")
        timeline_path = self.versions_dir / "version_001" / "timeline.json"
        timeline = json.loads(timeline_path.read_text())
        next(track for track in timeline["tracks"] if track["type"] == "music")["segments"][0]["provenance"]["source_fingerprint"] = music_sha256
        timeline_path.write_text(json.dumps(timeline), encoding="utf-8")

        package_dir = build_jianying_package(self.run_dir)

        packaged = list((package_dir / "media").iterdir())
        self.assertEqual(len(packaged), 3)
        for path in packaged:
            with self.subTest(path=path.name):
                result = subprocess.run(
                    [
                        "ffprobe", "-v", "error", "-count_frames",
                        "-show_entries",
                        "format=duration,start_time:stream=codec_type,codec_name,pix_fmt,nb_read_frames",
                        "-of", "json", str(path),
                    ],
                    check=False, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                probe = json.loads(result.stdout)
                self.assertGreaterEqual(float(probe["format"].get("start_time", 0)), 0)
                duration = float(probe["format"]["duration"])
                self.assertGreaterEqual(duration, 0.5)
                self.assertLessEqual(duration, 1.5)
                stream = probe["streams"][0]
                if stream["codec_type"] == "video":
                    self.assertAlmostEqual(duration, 1.0, delta=0.08)
                    self.assertEqual((stream["codec_name"], stream["pix_fmt"]), ("h264", "yuv420p"))
                    self.assertGreaterEqual(int(stream["nb_read_frames"]), 24)
                    pixel = subprocess.run([
                        "ffmpeg", "-v", "error", "-i", str(path), "-vf", "scale=1:1",
                        "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
                    ], check=True, capture_output=True).stdout
                    self.assertEqual(len(pixel), 3)
                    self.assertGreater(pixel[2], pixel[0] + pixel[1])
                else:
                    self.assertEqual(stream["codec_name"], "aac")


class RemixerCliTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temporary_directory.name)
        self.job_dir = make_plannable_job(self.temp_path, clip_count=12)
        self._make_renderable_fixture()

    def tearDown(self):
        self.temporary_directory.cleanup()

    def _make_renderable_fixture(self):
        ffmpeg = "/private/tmp/codex-ffmpeg-runtime/ffmpeg"
        materials_path = self.job_dir / "materials" / "materials.json"
        materials = json.loads(materials_path.read_text())
        for index, clip in enumerate(materials["clips"]):
            subprocess.run(
                [
                    ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"color=c=0x{index + 1:06x}:s=320x568:d=1",
                    "-c:v", "libx264", str(self.job_dir / clip["file"]),
                ], check=True, capture_output=True,
            )
            clip["sha256"] = hashlib.sha256(
                (self.job_dir / clip["file"]).read_bytes()
            ).hexdigest()
        materials_path.write_text(json.dumps(materials), encoding="utf-8")
        for frequency, name in ((440, "voice.wav"), (220, "music.wav")):
            subprocess.run(
                [
                    ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency={frequency}:duration=6", str(self.job_dir / "audio" / name),
                ], check=True, capture_output=True,
            )
        music_plan_path = self.job_dir / "audio" / "music_plan.json"
        music_plan = json.loads(music_plan_path.read_text())
        music_plan["variants"][0]["sha256"] = hashlib.sha256(
            (self.job_dir / "audio" / "music.wav").read_bytes()
        ).hexdigest()
        music_plan_path.write_text(json.dumps(music_plan), encoding="utf-8")
        sources = [
            {
                "source_id": clip["clip_id"], "kind": "video",
                "original_path": str((self.job_dir / clip["file"]).resolve()),
                "source_relative_path": clip["file"], "sha256": clip["sha256"],
                "size_bytes": (self.job_dir / clip["file"]).stat().st_size,
                "media_type": "video/mp4",
            }
            for clip in materials["clips"]
        ]
        for name in ("voice.wav", "music.wav"):
            path = self.job_dir / "audio" / name
            sources.append({
                "source_id": f"audio/{name}", "kind": "audio",
                "original_path": str(path.resolve()),
                "source_relative_path": f"audio/{name}",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "size_bytes": path.stat().st_size, "media_type": "audio/wav",
            })
        (self.job_dir / "inputs").mkdir()
        (self.job_dir / "inputs" / "manifest.json").write_text(
            json.dumps({"schema_version": "1.0.0", "manifest_id": "manifest_remix_test",
                        "job_id": "remix_test", "revision": 1, "sources": sources,
                        "extensions": {}}),
            encoding="utf-8",
        )

    def _cli(self, *arguments):
        environment = os.environ | {
            "PATH": "/private/tmp/codex-ffmpeg-runtime:/usr/bin:/bin",
        }
        return subprocess.run(
            [sys.executable, "-m", "tiktok_remix", *map(str, arguments)],
            check=False,
            capture_output=True,
            text=True,
            env=environment,
        )

    def test_plan_prints_machine_readable_manifest_location(self):
        result = self._cli("remix", "plan", self.job_dir, "--count", 5)

        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["requested_count"], 5)
        self.assertTrue(payload["run_id"])
        self.assertTrue(Path(payload["manifest_path"]).is_file())

    def test_handoff_prints_capcut_report_from_path_command(self):
        batch = plan_batch(self.job_dir, 10)
        run_dir = self.job_dir / "render" / batch["run_id"]
        for version_dir in (run_dir / "versions").glob("version_*"):
            roughcut = version_dir / "roughcut.mp4"
            roughcut.write_bytes(version_dir.name.encode())
            (version_dir / "qc.json").write_text(json.dumps({
                "status": "accepted",
                "sha256": hashlib.sha256(roughcut.read_bytes()).hexdigest(),
            }), encoding="utf-8")
        fake_dir = self.temp_path / "bin"
        fake_dir.mkdir()
        fake = fake_dir / "capcut"
        fake.write_text(
            "#!" + sys.executable + "\n"
            "import json, pathlib, sys\n"
            "args = sys.argv[1:]\n"
            f"if args == ['doctor']: print(json.dumps({{'ok': True, 'checks': [{{'name': 'node', 'status': 'ok'}}, {{'name': 'draft-dir', 'status': 'ok', 'detail': 'CapCut: found ({fake_dir})'}}]}}))\n"
            "elif args[0] == 'compile' and '--out' in args: pathlib.Path(args[args.index('--out') + 1]).mkdir(parents=True, exist_ok=True); print(json.dumps({'ok': True}))\n"
            "elif args[0] == 'diagnose': print(json.dumps({'ok': True, 'write_guard': 'ok', 'supported': True}))\n"
            f"elif args[0] == 'register': print(json.dumps({{'ok': True, 'store_root': {str(fake_dir)!r}}}))\n"
            "else: print(json.dumps({'ok': True}))\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
        environment = os.environ | {"PATH": f"{fake_dir}:/private/tmp/codex-ffmpeg-runtime:/usr/bin:/bin"}

        result = subprocess.run(
            [sys.executable, "-m", "tiktok_remix", "remix", "handoff", self.job_dir, "--run-id", batch["run_id"], "--target", "capcut"],
            check=False, capture_output=True, text=True, env=environment,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["versions"][0]["status"], "handoff_ready")

    def test_handoff_passes_template_draft_to_capcut_adapter(self):
        batch = plan_batch(self.job_dir, 10)
        run_dir = self.job_dir / "render" / batch["run_id"]
        template = self.temp_path / "capcut_template"
        template.mkdir()
        with mock.patch.object(
            sys, "argv", ["tiktok-remix", "remix", "handoff", str(self.job_dir), "--run-id", batch["run_id"], "--target", "capcut", "--template-draft", str(template)]
        ), mock.patch("tiktok_remix.editor_handoff.handoff_capcut", return_value={"status": "completed", "versions": []}) as handoff:
            self.assertEqual(remix_cli.main(), 0)

        handoff.assert_called_once_with(run_dir.resolve(), ("capcut",), template)

    def test_handoff_builds_and_runs_jianying_package(self):
        batch = plan_batch(self.job_dir, 10)
        run_dir = self.job_dir / "render" / batch["run_id"]
        package_dir = run_dir / "jianying_package"
        with mock.patch.object(
            sys, "argv", ["tiktok-remix", "remix", "handoff", str(self.job_dir), "--run-id", batch["run_id"], "--target", "jianying"]
        ), mock.patch(
            "tiktok_remix.editor_handoff.build_jianying_package", return_value=package_dir
        ) as build, mock.patch(
            "tiktok_remix.jianying_ui.run_jianying_queue",
            return_value={"status": "completed", "versions": []},
        ) as queue:
            self.assertEqual(remix_cli.main(), 0)

        build.assert_called_once_with(run_dir.resolve())
        queue.assert_called_once_with(package_dir, profile_path=None)

    def test_handoff_passes_version_locked_profile_to_jianying(self):
        batch = plan_batch(self.job_dir, 10)
        run_dir = self.job_dir / "render" / batch["run_id"]
        package_dir = run_dir / "jianying_package"
        profile = self.temp_path / "jianying-10.7.json"
        profile.write_text("{}")
        with mock.patch.object(
            sys, "argv", [
                "tiktok-remix", "remix", "handoff", str(self.job_dir),
                "--run-id", batch["run_id"], "--target", "jianying",
                "--jianying-profile", str(profile),
            ]
        ), mock.patch(
            "tiktok_remix.editor_handoff.build_jianying_package", return_value=package_dir
        ), mock.patch(
            "tiktok_remix.jianying_ui.run_jianying_queue",
            return_value={"status": "completed", "versions": []},
        ) as queue:
            self.assertEqual(remix_cli.main(), 0)

        queue.assert_called_once_with(package_dir, profile_path=profile)

    def test_package_requires_version_locked_paths_and_delegates_to_workflow(self):
        batch = plan_batch(self.job_dir, 5)
        run_dir = self.job_dir / "render" / batch["run_id"]
        registry = self.temp_path / "registry.json"
        profile = self.temp_path / "jianying.json"
        template = self.temp_path / "capcut-template"
        registry.write_text("{}", encoding="utf-8")
        profile.write_text("{}", encoding="utf-8")
        template.mkdir()
        with mock.patch.object(sys, "argv", [
            "tiktok-remix", "remix", "package", str(self.job_dir),
            "--run-id", batch["run_id"], "--registry", str(registry),
            "--capcut-template", str(template), "--jianying-profile", str(profile),
        ]), mock.patch(
            "tiktok_remix.remixer.run_packaging",
            return_value={"status": "completed", "completed": ["version_001"]},
        ) as package:
            self.assertEqual(remix_cli.main(), 0)

        package.assert_called_once_with(
            run_dir.resolve(), registry, mock.ANY, remix_cli._remix_progress,
            capcut_template=template, jianying_profile=profile,
        )

    def test_package_rejects_each_missing_version_locked_path(self):
        batch = plan_batch(self.job_dir, 5)
        for missing in ("--registry", "--capcut-template", "--jianying-profile"):
            arguments = [
                "remix", "package", self.job_dir, "--run-id", batch["run_id"],
                "--registry", self.temp_path / "registry.json",
                "--capcut-template", self.temp_path / "capcut-template",
                "--jianying-profile", self.temp_path / "jianying.json",
            ]
            index = arguments.index(missing)
            del arguments[index:index + 2]
            with self.subTest(missing=missing):
                result = self._cli(*arguments)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(missing, result.stderr)

    def test_resume_rejects_partial_packaging_paths(self):
        batch = plan_batch(self.job_dir, 5)
        result = self._cli(
            "remix", "resume", self.job_dir, "--run-id", batch["run_id"],
            "--registry", self.temp_path / "registry.json",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("resume packaging requires registry", result.stderr)

    def test_cli_reports_version_results_before_profile_validation(self):
        batch = plan_batch(self.job_dir, 5)
        registry = self.temp_path / "registry.json"
        template = self.temp_path / "capcut-template"
        profile = self.temp_path / "jianying.json"
        template.mkdir()
        registry.write_text(json.dumps(capability_registry_fixture()), encoding="utf-8")
        (template / "capcut-profile.json").write_text(json.dumps({
            "profile_id": "wrong-capcut-version", "template_sha256": "a" * 64,
        }), encoding="utf-8")
        profile.write_text(json.dumps({
            "profile_id": "windows-jianying-runtime-profile", "executable_version": "10.7",
        }), encoding="utf-8")

        result = self._cli(
            "remix", "package", self.job_dir, "--run-id", batch["run_id"],
            "--registry", registry, "--capcut-template", template,
            "--jianying-profile", profile,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout)["status"], "needs_attention")

    def test_handoff_rejects_unsafe_run_identifier_before_resolving_a_path(self):
        result = self._cli("remix", "handoff", self.job_dir, "--run-id", "../outside", "--target", "capcut")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsafe run id", result.stderr)

    def test_positional_resume_reports_the_resolved_identifier(self):
        result = self._cli("remix", "resume", self.job_dir, "missing_run")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("run not found: missing_run", result.stderr)

    def test_run_rejects_out_of_range_count_before_work(self):
        for count in (4, 101):
            with self.subTest(count=count):
                result = self._cli("remix", "run", self.job_dir, "--count", count)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("count must be in 5..100", result.stderr)
                self.assertFalse(any((self.job_dir / "render").iterdir()))

    def test_run_rejects_out_of_range_workers_before_work(self):
        for workers in (0, 9):
            with self.subTest(workers=workers):
                result = self._cli("remix", "run", self.job_dir, "--count", 10, "--workers", workers)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("workers must be in 1..8", result.stderr)
                self.assertFalse(any((self.job_dir / "render").iterdir()))

    def _make_renderable(self):
        materials_path = self.job_dir / "materials" / "materials.json"
        materials = json.loads(materials_path.read_text())
        for index, clip in enumerate(materials["clips"]):
            subprocess.run(
                [
                    "/private/tmp/codex-ffmpeg-runtime/ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"color=c=0x{index + 1:06x}:s=320x568:d=1",
                    "-c:v", "libx264", str(self.job_dir / clip["file"]),
                ],
                check=True,
            )
        subprocess.run(
            [
                "/private/tmp/codex-ffmpeg-runtime/ffmpeg", "-v", "error", "-y",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                str(self.job_dir / "audio" / "voice.wav"),
            ],
            check=True,
        )
        subprocess.run(
            [
                "/private/tmp/codex-ffmpeg-runtime/ffmpeg", "-v", "error", "-y",
                "-f", "lavfi", "-i", "sine=frequency=220:duration=6",
                str(self.job_dir / "audio" / "music.wav"),
            ],
            check=True,
        )
        music_plan_path = self.job_dir / "audio" / "music_plan.json"
        music_plan = json.loads(music_plan_path.read_text())
        music_plan["variants"][0]["sha256"] = hashlib.sha256(
            (self.job_dir / "audio" / "music.wav").read_bytes()
        ).hexdigest()
        music_plan_path.write_text(json.dumps(music_plan), encoding="utf-8")
        template_path = self.job_dir / "templates" / "remix.json"
        template = json.loads(template_path.read_text())
        template["canvas"] = {"width": 320, "height": 568}
        template_path.write_text(json.dumps(template), encoding="utf-8")

    def test_resume_retries_only_failed_version_then_is_idempotent(self):
        self._make_renderable()
        first = self._cli("remix", "run", self.job_dir, "--count", 10, "--workers", 1)
        self.assertEqual(first.returncode, 0, first.stderr)
        run_id = json.loads(first.stdout)["run_id"]
        versions = self.job_dir / "render" / run_id / "versions"
        successful_hashes = {
            version.name: tuple(
                hashlib.sha256((version / name).read_bytes()).hexdigest()
                for name in ("timeline.roughcut.json", "roughcut.mp4", "qc.json")
            )
            for version in sorted(versions.glob("version_00[1-9]"))
        }
        failed = versions / "version_010"
        write_version_state(
            failed,
            {"status": "failed", "input_fingerprint": fingerprint_inputs(self.job_dir)},
        )

        resumed = self._cli("remix", "resume", self.job_dir, "--run-id", run_id, "--workers", 1)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(
            successful_hashes,
            {
                version.name: tuple(
                    hashlib.sha256((version / name).read_bytes()).hexdigest()
                    for name in ("timeline.roughcut.json", "roughcut.mp4", "qc.json")
                )
                for version in sorted(versions.glob("version_00[1-9]"))
            },
        )
        all_hashes = {
            version.name: tuple(
                hashlib.sha256((version / name).read_bytes()).hexdigest()
                for name in ("timeline.roughcut.json", "roughcut.mp4", "qc.json")
            )
            for version in sorted(versions.glob("version_*"))
        }

        second = self._cli("remix", "resume", self.job_dir, "--run-id", run_id, "--workers", 1)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(
            all_hashes,
            {
                version.name: tuple(
                    hashlib.sha256((version / name).read_bytes()).hexdigest()
                    for name in ("timeline.roughcut.json", "roughcut.mp4", "qc.json")
                )
                for version in sorted(versions.glob("version_*"))
            },
        )

    def test_resume_with_changed_v1_inputs_creates_a_fresh_plan(self):
        original = plan_batch(self.job_dir, 5)
        original_version = self.job_dir / "render" / original["run_id"] / "versions" / "version_001"
        write_version_state(original_version, {
            "status": "packaging_qc_passed", "input_fingerprint": original["input_fingerprint"],
            "packaging_input_fingerprint": "old-v2",
        })
        template_path = self.job_dir / "templates" / "remix.json"
        template = json.loads(template_path.read_text())
        template["template_id"] = "changed_template"
        template_path.write_text(json.dumps(template), encoding="utf-8")

        result = self._cli("remix", "resume", self.job_dir, "--run-id", original["run_id"], "--workers", 1)

        payload = json.loads(result.stdout)
        self.assertNotEqual(payload["run_id"], original["run_id"])
        self.assertTrue((self.job_dir / "render" / payload["run_id"] / "batch_manifest.json").is_file())
        new_state = load_version_state(
            self.job_dir / "render" / payload["run_id"] / "versions" / "version_001",
        )
        self.assertNotEqual(new_state.get("packaging_input_fingerprint"), "old-v2")
        self.assertNotEqual(new_state.get("status"), "packaging_qc_passed")
        self.assertEqual(load_version_state(original_version)["status"], "packaging_qc_passed")

    def test_changed_v1_resume_runs_fresh_roughcut_before_packaging(self):
        original = plan_batch(self.job_dir, 5)
        fresh = plan_batch(self.job_dir, 5)
        fresh_run = self.job_dir / "render" / fresh["run_id"]
        for version in (fresh_run / "versions").glob("version_*"):
            roughcut = version / "roughcut.mp4"
            roughcut.write_bytes(b"fresh")
            (version / "qc.json").write_text(json.dumps({
                "status": "accepted", "sha256": hashlib.sha256(b"fresh").hexdigest(),
            }), encoding="utf-8")
            write_version_state(version, {
                "status": "roughcut_qc_passed", "input_fingerprint": fresh["input_fingerprint"],
            })
        registry, template, profile = self.temp_path / "registry.json", self.temp_path / "template", self.temp_path / "profile.json"
        registry.write_text("{}", encoding="utf-8")
        template.mkdir()
        profile.write_text("{}", encoding="utf-8")
        calls = []
        with mock.patch.object(sys, "argv", [
            "tiktok-remix", "remix", "resume", str(self.job_dir), "--run-id", original["run_id"],
            "--registry", str(registry), "--capcut-template", str(template), "--jianying-profile", str(profile),
        ]), mock.patch("tiktok_remix.remixer.fingerprint_inputs", return_value="changed"), mock.patch(
            "tiktok_remix.remixer.plan_batch", side_effect=lambda *_: calls.append("plan") or fresh,
        ) as plan, mock.patch(
            "tiktok_remix.remixer.run_batch", side_effect=lambda *_: calls.append("roughcut") or {
                "status": "completed", "completed": [item["video_id"] for item in fresh["versions"]],
                "failed": [], "pending": [],
            },
        ) as roughcut, mock.patch(
            "tiktok_remix.remixer.run_packaging", side_effect=lambda *_1, **_2: calls.append("packaging") or {"status": "completed", "completed": []},
        ) as package:
            self.assertEqual(remix_cli.main(), 0)

        plan.assert_called_once_with(self.job_dir, original["requested_count"])
        roughcut.assert_called_once()
        package.assert_called_once()
        self.assertEqual(calls, ["plan", "roughcut", "packaging"])

    def test_changed_v1_resume_does_not_package_after_roughcut_attention(self):
        original = plan_batch(self.job_dir, 5)
        fresh = plan_batch(self.job_dir, 5)
        registry, template, profile = self.temp_path / "registry.json", self.temp_path / "template", self.temp_path / "profile.json"
        registry.write_text("{}", encoding="utf-8")
        template.mkdir()
        profile.write_text("{}", encoding="utf-8")
        with mock.patch.object(sys, "argv", [
            "tiktok-remix", "remix", "resume", str(self.job_dir), "--run-id", original["run_id"],
            "--registry", str(registry), "--capcut-template", str(template), "--jianying-profile", str(profile),
        ]), mock.patch("tiktok_remix.remixer.fingerprint_inputs", return_value="changed"), mock.patch(
            "tiktok_remix.remixer.plan_batch", return_value=fresh,
        ), mock.patch("tiktok_remix.remixer.run_batch", return_value={"status": "needs_attention"}), mock.patch(
            "tiktok_remix.remixer.run_packaging",
        ) as package:
            self.assertEqual(remix_cli.main(), 1)

        package.assert_not_called()

    def test_same_fingerprint_resume_recovers_roughcut_before_packaging(self):
        batch = plan_batch(self.job_dir, 5)
        run_dir = self.job_dir / "render" / batch["run_id"]
        first_version = run_dir / "versions" / "version_001"
        registry, template, profile = self.temp_path / "registry.json", self.temp_path / "template", self.temp_path / "profile.json"
        registry.write_text("{}", encoding="utf-8")
        template.mkdir()
        profile.write_text("{}", encoding="utf-8")
        for version in (run_dir / "versions").glob("version_*"):
            if version == first_version:
                continue
            roughcut = version / "roughcut.mp4"
            roughcut.write_bytes(b"recovered")
            (version / "qc.json").write_text(json.dumps({
                "status": "accepted", "sha256": hashlib.sha256(b"recovered").hexdigest(),
            }), encoding="utf-8")
            write_version_state(version, {
                "status": "roughcut_qc_passed", "input_fingerprint": batch["input_fingerprint"],
            })
        first_version.joinpath("roughcut.mp4").unlink(missing_ok=True)
        calls = []

        def recover_roughcut(*_):
            first_version.joinpath("roughcut.mp4").write_bytes(b"recovered")
            first_version.joinpath("qc.json").write_text(json.dumps({
                "status": "accepted", "sha256": hashlib.sha256(b"recovered").hexdigest(),
            }), encoding="utf-8")
            write_version_state(first_version, {
                "status": "roughcut_qc_passed", "input_fingerprint": batch["input_fingerprint"],
            })
            calls.append("roughcut")
            return {
                "status": "completed", "completed": [item["video_id"] for item in batch["versions"]],
                "failed": [], "pending": [],
            }

        with mock.patch.object(sys, "argv", [
            "tiktok-remix", "remix", "resume", str(self.job_dir), "--run-id", batch["run_id"],
            "--registry", str(registry), "--capcut-template", str(template), "--jianying-profile", str(profile),
        ]), mock.patch("tiktok_remix.remixer.run_batch", side_effect=recover_roughcut), mock.patch(
            "tiktok_remix.remixer.run_packaging", side_effect=lambda *_1, **_2: calls.append("packaging") or {"status": "completed", "completed": []},
        ) as package:
            self.assertEqual(remix_cli.main(), 0)

        package.assert_called_once()
        self.assertEqual(calls, ["roughcut", "packaging"])

    def test_same_fingerprint_resume_does_not_package_after_roughcut_attention(self):
        batch = plan_batch(self.job_dir, 5)
        registry, template, profile = self.temp_path / "registry.json", self.temp_path / "template", self.temp_path / "profile.json"
        registry.write_text("{}", encoding="utf-8")
        template.mkdir()
        profile.write_text("{}", encoding="utf-8")
        with mock.patch.object(sys, "argv", [
            "tiktok-remix", "remix", "resume", str(self.job_dir), "--run-id", batch["run_id"],
            "--registry", str(registry), "--capcut-template", str(template), "--jianying-profile", str(profile),
        ]), mock.patch("tiktok_remix.remixer.run_batch", return_value={"status": "needs_attention"}), mock.patch(
            "tiktok_remix.remixer.run_packaging",
        ) as package:
            self.assertEqual(remix_cli.main(), 1)

        package.assert_not_called()

    def test_same_fingerprint_resume_packages_after_completed_v1_gate_for_v2_states(self):
        states = (
            ("packaging_planning", {}),
            ("capcut_native_verified", {}),
            ("packaging_qc_passed", {}),
            ("failed", {"failed_stage": "capcut"}),
        )
        for status, extra in states:
            with self.subTest(status=status):
                batch = plan_batch(self.job_dir, 5)
                run_dir = self.job_dir / "render" / batch["run_id"]
                for version in (run_dir / "versions").glob("version_*"):
                    roughcut = version / "roughcut.mp4"
                    roughcut.write_bytes(b"accepted")
                    (version / "qc.json").write_text(json.dumps({
                        "status": "accepted", "sha256": hashlib.sha256(b"accepted").hexdigest(),
                    }), encoding="utf-8")
                    write_version_state(version, {
                        "status": status, "input_fingerprint": batch["input_fingerprint"], **extra,
                    })
                registry = self.temp_path / f"registry-{status}.json"
                template = self.temp_path / f"template-{status}"
                profile = self.temp_path / f"profile-{status}.json"
                registry.write_text("{}", encoding="utf-8")
                template.mkdir()
                profile.write_text("{}", encoding="utf-8")
                with mock.patch.object(sys, "argv", [
                    "tiktok-remix", "remix", "resume", str(self.job_dir), "--run-id", batch["run_id"],
                    "--registry", str(registry), "--capcut-template", str(template), "--jianying-profile", str(profile),
                ]), mock.patch(
                    "tiktok_remix.remixer.run_batch", return_value={"status": "completed", "completed": [
                        item["video_id"] for item in batch["versions"]], "failed": [], "pending": []},
                ) as roughcut, mock.patch(
                    "tiktok_remix.remixer.run_packaging", return_value={"status": "completed", "completed": []},
                ) as package:
                    self.assertEqual(remix_cli.main(), 0)

                roughcut.assert_called_once()
                package.assert_called_once()


if __name__ == "__main__":
    unittest.main()
