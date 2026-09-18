import copy
import tempfile
import unittest
import json
import hashlib
import shutil
import subprocess
import warnings
from pathlib import Path
from unittest.mock import patch

from tiktok_remix.audio import run_audio_stage
from tiktok_remix.io import atomic_write_json
from tiktok_remix.render import inspect_loudness

from tiktok_remix.compose import _publish_batch, _stage_copy, run_compose_stage
from tiktok_remix.framework import init_job, schema_matches
from tiktok_remix.hyperframes_adapter import verify_formal_packaging
from tiktok_remix.packaging import anchor_packaging_plan, packaging_plan_sha256
from tiktok_remix.render import (
    _source_path,
    build_mix_command,
    inspect_media,
    mix_audio,
    publish_preview,
    render_anchor_cut,
)


ROOT = Path(__file__).parents[1]


class ComposeRenderTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)

    def tearDown(self):
        self.temporary_directory.cleanup()

    def _dynamic_anchor_fixture(self):
        job = init_job(self.root, "dynamic_anchor")
        job_payload = json.loads((job / "job.json").read_text())
        job_payload["templates"] = {"packaging": "templates/packaging.json"}
        job_payload["extensions"] = {"dynamic_packaging_seed": 41}
        atomic_write_json(job / "job.json", job_payload)
        atomic_write_json(job / "templates/packaging.json", {
            "version": "2.0", "preset_id": "tiktok_shop_warm_product",
            "revision": 1, "parameters": {"product_source_id": "image_001"},
        })
        atomic_write_json(job / "templates/visual-style.json", {
            "version": "2.0", "preset_id": "shampoo_warm_botanical", "revision": 1,
            "parameters": {
                "colors": {"background": "#FFF7E8", "primary": "#2E6B45"},
                "font_family": "Arial",
                "safe_area": {"top": 20, "right": 10, "bottom": 30, "left": 10},
            },
        })
        script = {
            "schema_version": "1.0.0", "artifact_id": "script",
            "job_id": "dynamic_anchor", "revision": 2,
            "generated_at": "2026-08-13T00:00:00Z",
            "produced_by": {"stage": "03_script", "module": "tiktok-script-builder", "version": "2.0.0"},
            "input_refs": [
                {"ref_type": "artifact", "ref_id": name, "revision": 1}
                for name in ("product_facts", "materials", "proposal")
            ],
            "extensions": {}, "version": "1.0", "script_id": "script_001",
            "template": "adaptive", "template_reason": "fixture", "language": "en-US",
            "target_duration_us": 1_000_000, "approved": True,
            "segments": [{
                "segment_id": "seg_001", "role": "Product", "text": "Meet the product",
                "material_category": "Product", "target_duration_us": 1_000_000,
                "highlight_text": "product", "fact_refs": ["fact_001"],
                "visual_requirement": "Show the product", "authorization_type": "fact_bound",
            }],
        }
        script_path = job / "artifacts/03_script/script.json"
        atomic_write_json(script_path, script)
        atomic_write_json(job / "artifacts/03_script/fact_ledger.json", {
            "schema_version": "1.0.0", "artifact_id": "fact_ledger",
            "job_id": "dynamic_anchor", "revision": 2,
            "generated_at": "2026-08-13T00:00:00Z", "produced_by": {},
            "input_refs": [{"ref_type": "artifact", "ref_id": "script", "revision": 2}],
            "extensions": {}, "version": "1.0", "entries": [{
                "segment_id": "seg_001", "authorization_type": "fact_bound",
                "fact_refs": ["fact_001"], "text": "Meet the product",
            }],
        })
        scene = {
            "scene_id": "scene_001", "segment_id": "seg_001", "fact_refs": ["fact_001"],
            "candidate_id": "candidate_0000000000000001", "source_id": "source_001",
            "source_range": {"start_us": 0, "end_us": 1_000_000},
            "timeline_range": {"start_us": 0, "end_us": 1_000_000},
            "visible_action": "product reveal",
            "sound_anchor": {"kind": "VOICE", "cue": "Meet the product", "at_us": 0},
            "transition": {"in": "cut", "out": "cut"}, "keyframes": [],
            "effects": [], "stickers": [],
            "voice_delivery": {"pace": "steady", "emotion": "clear", "emphasis": "product"},
            "compliance_risks": [], "emotional_rhythm": "steady",
        }
        atomic_write_json(job / "artifacts/04_scene_plan/scene_plan.json", {
            "schema_version": "1.0.0", "artifact_id": "scene_plan",
            "job_id": "dynamic_anchor", "revision": 3,
            "generated_at": "2026-08-13T00:00:00Z",
            "produced_by": {"stage": "04_scene_plan", "module": "tiktok-script-builder", "version": "2.0.0"},
            "input_refs": [
                {"ref_type": "artifact", "ref_id": "materials", "revision": 1},
                {"ref_type": "artifact", "ref_id": "script", "revision": 2},
            ],
            "extensions": {}, "version": "1.0", "scene_plan_id": "scene_plan_001",
            "script_id": "script_001", "script_revision": 2,
            "target_duration_us": 1_000_000, "scenes": [scene],
        })
        variants = [f"version_{index:03d}" for index in range(1, 6)]
        formal_variants, intents = [], []
        for variant_index, variant_id in enumerate(variants, 1):
            formal_variant_id = f"video_{variant_index:03d}"
            formal_scenes = []
            for scene_index in range(1, 13):
                scene_id = f"{formal_variant_id}_scene_{scene_index:03d}"
                beat_id = f"beat_{scene_index:03d}"
                binding = {
                    "candidate_id": f"candidate_{variant_index:04d}_{scene_index:04d}",
                    "source_id": f"source_{variant_index:03d}",
                    "source_range": {"start_us": 0, "end_us": 1_000_000},
                    "match_reason": "fixture", "risks": [],
                    "speed": {"mode": "original", "rate": 1.0, "reason": "fixture"},
                    "visual_review": {},
                }
                formal_scenes.append({
                    "scene_id": scene_id, "beat_id": beat_id, "segment_id": "seg_001",
                    "role": "Product", "spoken_phrase": "Meet the product",
                    "timeline_range": {"start_us": 0, "end_us": 1_000_000},
                    "primary": binding, "backups": [copy.deepcopy(binding)],
                })
                intents.append({
                    "variant_id": formal_variant_id, "scene_id": scene_id, "beat_id": beat_id,
                    "spoken_phrase": "Meet the product",
                    "timeline_range": {"start_us": 0, "end_us": 1_000_000},
                    "motion": {}, "caption": {}, "sticker": {},
                    "effect": {"enabled": True, "purpose": "product focus", "target": "Product"},
                    "sfx": (
                        {"enabled": True, "cue_id": "product_reveal_chime", "at_us": 100_000}
                        if scene_index == 1 else {}
                    ),
                    "transition": {}, "avoid": [],
                    "emotional_rhythm": "steady", "visual_priority": "product_readability",
                })
            formal_variants.append({
                "variant_id": formal_variant_id, "visual_route": {}, "scenes": formal_scenes,
            })
        formal_refs = [
            {"ref_type": "artifact", "ref_id": "script", "revision": 2},
            {"ref_type": "artifact", "ref_id": "materials", "revision": 1},
            {"ref_type": "artifact", "ref_id": "product_facts_ref", "revision": 1},
        ]
        atomic_write_json(job / "artifacts/04_scene_plan/variant_scene_plans.json", {
            "schema_version": "1.0.0", "artifact_id": "variant_scene_plans",
            "job_id": "dynamic_anchor", "revision": 3,
            "generated_at": "2026-08-13T00:00:00Z",
            "produced_by": {"stage": "04_scene_plan", "module": "tiktok-script-builder", "version": "2.1.0"},
            "input_refs": formal_refs, "extensions": {}, "version": "1.0",
            "script_id": "script_001", "script_revision": 2, "variant_count": 5,
            "semantic_beats": [{"beat_id": f"beat_{index:03d}"} for index in range(1, 13)],
            "variants": formal_variants,
        })
        atomic_write_json(job / "artifacts/04_scene_plan/creative_intent.json", {
            "schema_version": "1.0.0", "artifact_id": "creative_intent",
            "job_id": "dynamic_anchor", "revision": 3,
            "generated_at": "2026-08-13T00:00:00Z", "produced_by": {},
            "input_refs": formal_refs,
            "extensions": {}, "version": "1.0", "script_id": "script_001",
            "script_revision": 2, "intents": intents,
        })
        atomic_write_json(job / "artifacts/05_assets_audio/audio_plan.json", {
            "version": "1.0", "audio_plan_id": "audio_plan_001",
            "script_id": "script_001", "script_revision": 2,
            "scene_plan_id": "scene_plan_001", "scene_plan_revision": 3,
            "duration_us": 1_000_000,
        })
        atomic_write_json(job / "artifacts/05_assets_audio/timings.json", {
            "version": "2.0", "duration_us": 1_000_000,
            "segments": [{
                "segment_id": "seg_001", "text": "Meet the product",
                "start_us": 0, "end_us": 1_000_000, "duration_us": 1_000_000,
            }],
        })
        voice = job / "artifacts/05_assets_audio/assets/voice.wav"
        voice.parent.mkdir(parents=True, exist_ok=True)
        voice.write_bytes(b"voice")
        atomic_write_json(job / "artifacts/05_assets_audio/word_timings.json", {
            "version": "1.0", "method": "whisperx", "formal_export_allowed": True,
            "audio_sha256": hashlib.sha256(b"voice").hexdigest(),
            "script_sha256": hashlib.sha256(script_path.read_bytes()).hexdigest(),
            "language": "en", "words": [{
                "word_index": index, "segment_id": "seg_001", "text": text,
                "start_us": index * 300_000, "end_us": (index + 1) * 300_000,
                "confidence": 0.9,
            } for index, text in enumerate(("Meet", "the", "product"))],
        })
        frame = job / "reviews/gate_05/targets/scene_001-first.png"
        mask = job / "artifacts/07_compose/masks/scene_001.png"
        frame.parent.mkdir(parents=True, exist_ok=True)
        mask.parent.mkdir(parents=True, exist_ok=True)
        frame.write_bytes(b"frame")
        mask.write_bytes(b"mask")
        observations = []
        for variant_index, variant_id in enumerate(variants, 1):
            for scene_index in range(1, 13):
                observations.append({
                "variant_id": variant_id,
                "scene_id": f"video_{variant_index:03d}_scene_{scene_index:03d}",
                "target_id": "product_001", "target_kind": "product", "confidence": 0.94,
                "evidence_frames": [{
                    "path": "reviews/gate_05/targets/scene_001-first.png",
                    "sha256": hashlib.sha256(b"frame").hexdigest(),
                }],
                "keyframes": [{
                    "at_us": 100_000,
                    "bbox": {"x": 0.58, "y": 0.24, "width": 0.25, "height": 0.48},
                }],
                "mask_path": "artifacts/07_compose/masks/scene_001.png",
                "mask_sha256": hashlib.sha256(b"mask").hexdigest(),
                "occupied_regions": [
                    {"kind": "person", "bbox": {"x": 0.05, "y": 0.1, "width": 0.38, "height": 0.62}},
                    {"kind": "product", "bbox": {"x": 0.58, "y": 0.24, "width": 0.25, "height": 0.48}},
                ],
                })
        atomic_write_json(job / "artifacts/07_compose/dynamic_packaging_observations.json", {
            "version": "1.0", "observations": observations,
        })
        transition_observations = []
        for variant_id in variants:
            common = {
                "variant_id": variant_id,
                "visual_relation": {
                    "subject_relation": "same_product", "motion_direction": "right",
                    "motion_speed": "medium", "shot_scale_change": "same",
                    "brightness_change": "small", "baked_transition": False,
                },
                "semantic_relation": "new_point",
                "timing_relation": {"speech_boundary": True, "beat_strength": "medium"},
                "safety": {"critical_event": False, "occupied_regions": []},
                "handles": {"outgoing_tail_us": 500_000, "incoming_head_us": 500_000},
            }
            transition_observations.extend((
                {
                    **common, "event_type": "opening", "anchor_id": "opening_000",
                    "source_segment_ids": ["scene_001"], "anchor_us": 0,
                    "evidence_frames": [{
                        "role": "first", "path": "reviews/gate_05/targets/scene_001-first.png",
                        "sha256": hashlib.sha256(b"frame").hexdigest(),
                    }],
                },
                {
                    **common, "event_type": "cut", "anchor_id": "cut_001",
                    "source_segment_ids": ["scene_001", "scene_002"], "anchor_us": 500_000,
                    "evidence_frames": [
                        {"role": "left", "path": "reviews/gate_05/targets/scene_001-first.png", "sha256": hashlib.sha256(b"frame").hexdigest()},
                        {"role": "right", "path": "reviews/gate_05/targets/scene_001-first.png", "sha256": hashlib.sha256(b"frame").hexdigest()},
                    ],
                },
            ))
        atomic_write_json(job / "artifacts/07_compose/transition_observations.json", {
            "version": "1.0", "observations": transition_observations,
        })
        edit = {
            "schema_version": "1.0.0", "artifact_id": "edit_decisions",
            "job_id": "dynamic_anchor", "revision": 7,
            "generated_at": "2026-08-13T00:00:00Z",
            "produced_by": {"stage": "06_edit", "module": "tiktok-smart-remixer", "version": "2.0.0"},
            "input_refs": [
                {"ref_type": "artifact", "ref_id": "scene_plan", "revision": 3},
                {"ref_type": "artifact", "ref_id": "asset_manifest", "revision": 1},
            ],
            "extensions": {}, "version": "1.0", "mode": "material_swap",
            "requested_count": 5, "input_fingerprint": "a" * 64, "seed": 1,
            "locks": {"script": True, "voice": True, "timings": True, "packaging": True},
            "decisions": [],
        }
        edit_path = job / "artifacts/06_edit/edit_decisions.json"
        atomic_write_json(edit_path, edit)
        decisions = []
        for variant_id in variants:
            timeline = job / f"renders/variants/{variant_id}/timeline.json"
            timeline.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": "2.0", "video_id": variant_id, "duration_us": 1_000_000,
                "tracks": [{"track_id": "video_001", "type": "video", "segments": [
                    {"segment_id": "scene_001", "timeline_range": {"start_us": 0, "end_us": 500_000}},
                    {"segment_id": "scene_002", "timeline_range": {"start_us": 500_000, "end_us": 1_000_000}},
                ]}],
            }
            atomic_write_json(timeline, payload)
            decisions.append({
                "decision_id": f"decision_{variant_id.removeprefix('version_')}",
                "variant_id": variant_id, "timeline_path": timeline.relative_to(job).as_posix(),
                "timeline_sha256": hashlib.sha256(timeline.read_bytes()).hexdigest(),
            })
        batch = {
            "version": "2.0", "run_id": "edit_dynamic_005", "job_id": "dynamic_anchor",
            "requested_count": 5, "input_fingerprint": "a" * 64, "variants": variants,
            "mode": "material_swap", "status": "pending", "decisions": decisions,
            "edit_decisions": {
                "path": "artifacts/06_edit/edit_decisions.json",
                "sha256": hashlib.sha256(edit_path.read_bytes()).hexdigest(),
            },
        }
        atomic_write_json(job / "artifacts/06_edit/batch_manifest.json", batch)
        assets = {
            "schema_version": "1.0.0", "artifact_id": "asset_manifest",
            "job_id": "dynamic_anchor", "revision": 1,
            "assets": [
                {"asset_id": "caption_001", "kind": "caption"},
                {"asset_id": "voice_001", "kind": "voice", "sha256": hashlib.sha256(b"voice").hexdigest()},
            ],
        }
        atomic_write_json(job / "artifacts/05_assets_audio/asset_manifest.json", assets)
        return job, job_payload, batch, assets

    def test_anchor_plan_binds_dynamic_catalog_observations_and_batch_decisions(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()

        packaging = anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)
        dynamic = packaging["dynamic_packaging"]

        self.assertEqual(dynamic["mode"], "structured_v1")
        self.assertEqual(dynamic["catalog_id"], "tiktok_dynamic_packaging_v1")
        self.assertRegex(dynamic["catalog_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(dynamic["observations_path"], "artifacts/07_compose/dynamic_packaging_observations.json")
        self.assertRegex(dynamic["observations_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(dynamic["seed"], 41)
        self.assertEqual({item["variant_id"] for item in dynamic["decisions"]}, set(batch["variants"]))

    def test_anchor_plan_binds_structured_transition_motion(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()

        packaging = anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)
        transition = packaging["transition_motion"]

        self.assertEqual(transition["track_id"], "transition_motion")
        self.assertEqual(transition["catalog_id"], "tiktok_transition_motion_v1")
        self.assertEqual({item["variant_id"] for item in transition["decisions"]}, set(batch["variants"]))

    def test_anchor_plan_binds_structured_sfx_decisions_without_approving_them(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()

        packaging = anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)
        sfx = packaging.get("sfx_packaging")

        self.assertIsInstance(sfx, dict)
        self.assertEqual(sfx["track_id"], "sfx_packaging")
        self.assertEqual(sfx["state"], "pending_verification")
        self.assertEqual(sfx["catalog_id"], "tiktok_sfx_packaging_v1")
        self.assertTrue(sfx["decisions"])
        self.assertEqual({item["review_status"] for item in sfx["decisions"]}, {"pending"})
        schema = json.loads((ROOT / "schemas/packaging.schema.json").read_text())
        self.assertTrue(schema_matches(packaging, schema))

        legacy = copy.deepcopy(packaging)
        legacy.pop("sfx_packaging")
        legacy["packaging_plan_sha256"] = packaging_plan_sha256(legacy)
        self.assertTrue(schema_matches(legacy, schema))

        derived = copy.deepcopy(packaging)
        derived["sfx_packaging"]["state"] = "portable_verified"
        derived["sfx_packaging"]["decisions"][0]["review_status"] = "approved"
        self.assertEqual(packaging_plan_sha256(derived), packaging["packaging_plan_sha256"])

    def test_current_schema_still_accepts_legacy_two_layer_evidence(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()
        legacy = anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)
        legacy.pop("transition_motion", None)

        schema = json.loads((ROOT / "schemas/packaging.schema.json").read_text())
        self.assertTrue(schema_matches(legacy, schema))

    def test_anchor_plan_joins_reordered_multi_variant_scenes_by_identity(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()
        path = job / "artifacts/04_scene_plan/creative_intent.json"
        creative = json.loads(path.read_text())
        creative["intents"].reverse()
        atomic_write_json(path, creative)

        packaging = anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)

        self.assertEqual(len(packaging["dynamic_packaging"]["decisions"]), 60)
        self.assertEqual(
            {(item["variant_id"], item["scene_id"]) for item in packaging["dynamic_packaging"]["decisions"]},
            {
                (f"version_{variant:03d}", f"video_{variant:03d}_scene_{scene:03d}")
                for variant in range(1, 6) for scene in range(1, 13)
            },
        )

    def test_formal_verifier_rejects_tampered_dynamic_decision(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()
        packaging = anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)
        packaging.pop("transition_motion")
        packaging["caption_motion"]["state"] = "portable_verified"
        packaging["dynamic_packaging"]["state"] = "portable_verified"
        packaging["dynamic_packaging"]["decisions"][0]["effect_id"] = "product.unknown"
        packaging["packaging_plan_sha256"] = packaging_plan_sha256(packaging)

        with self.assertRaisesRegex(ValueError, "dynamic packaging"):
            verify_formal_packaging(packaging, job_dir=job)

    def test_formal_verifier_rejects_rehashed_top_level_file_claims(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()
        packaging = anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)
        packaging.pop("transition_motion")
        packaging["caption_motion"]["state"] = "portable_verified"
        packaging["dynamic_packaging"]["state"] = "portable_verified"
        packaging["source_batch_sha256"] = "0" * 64
        packaging["template_sha256"] = "1" * 64
        packaging["style_sha256"] = "2" * 64
        packaging["packaging_plan_sha256"] = packaging_plan_sha256(packaging)

        with self.assertRaisesRegex(ValueError, "formal packaging bound inputs"):
            verify_formal_packaging(packaging, job_dir=job)

    def test_formal_verifier_rejects_tampered_bound_file_after_rehashing_plan(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()
        packaging = anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)
        packaging.pop("transition_motion")
        packaging["caption_motion"]["state"] = "portable_verified"
        packaging["dynamic_packaging"]["state"] = "portable_verified"
        style_path = job / "templates/visual-style.json"
        style = json.loads(style_path.read_text())
        style["revision"] = 2
        atomic_write_json(style_path, style)
        packaging["packaging_plan_sha256"] = packaging_plan_sha256(packaging)

        with self.assertRaisesRegex(ValueError, "formal packaging bound inputs"):
            verify_formal_packaging(packaging, job_dir=job)

    def test_anchor_plan_rejects_mismatched_creative_intent_identity(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()
        path = job / "artifacts/04_scene_plan/creative_intent.json"
        creative = json.loads(path.read_text())
        creative["intents"][0]["scene_id"] = "scene_999"
        atomic_write_json(path, creative)

        with self.assertRaisesRegex(ValueError, "scene identity"):
            anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)

    def test_anchor_plan_rejects_duplicate_formal_input_refs(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()
        for relative in (
            "artifacts/04_scene_plan/variant_scene_plans.json",
            "artifacts/04_scene_plan/creative_intent.json",
        ):
            path = job / relative
            payload = json.loads(path.read_text())
            payload["input_refs"].append(copy.deepcopy(payload["input_refs"][0]))
            atomic_write_json(path, payload)

        with self.assertRaisesRegex(ValueError, "input identity or revision"):
            anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)

    def test_anchor_plan_rejects_cross_variant_scene_id_when_all_joins_are_tampered(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()
        plans_path = job / "artifacts/04_scene_plan/variant_scene_plans.json"
        creative_path = job / "artifacts/04_scene_plan/creative_intent.json"
        observations_path = (
            job / "artifacts/07_compose/dynamic_packaging_observations.json"
        )
        plans = json.loads(plans_path.read_text())
        creative = json.loads(creative_path.read_text())
        observations = json.loads(observations_path.read_text())
        original_scene_id = plans["variants"][0]["scenes"][0]["scene_id"]
        tampered_scene_id = "video_002_scene_999"
        plans["variants"][0]["scenes"][0]["scene_id"] = tampered_scene_id
        next(
            item for item in creative["intents"]
            if item["variant_id"] == "video_001"
            and item["scene_id"] == original_scene_id
        )["scene_id"] = tampered_scene_id
        next(
            item for item in observations["observations"]
            if item["variant_id"] == "version_001"
            and item["scene_id"] == original_scene_id
        )["scene_id"] = tampered_scene_id
        atomic_write_json(plans_path, plans)
        atomic_write_json(creative_path, creative)
        atomic_write_json(observations_path, observations)

        with self.assertRaisesRegex(ValueError, "formal scene identity"):
            anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)

    def test_anchor_plan_rejects_missing_beat_hidden_by_duplicate_in_one_variant(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()
        plans_path = job / "artifacts/04_scene_plan/variant_scene_plans.json"
        creative_path = job / "artifacts/04_scene_plan/creative_intent.json"
        plans = json.loads(plans_path.read_text())
        creative = json.loads(creative_path.read_text())
        scene = plans["variants"][0]["scenes"][0]
        original_beat_id = scene["beat_id"]
        scene["beat_id"] = "beat_002"
        next(
            item for item in creative["intents"]
            if item["variant_id"] == "video_001"
            and item["scene_id"] == scene["scene_id"]
            and item["beat_id"] == original_beat_id
        )["beat_id"] = "beat_002"
        atomic_write_json(plans_path, plans)
        atomic_write_json(creative_path, creative)

        with self.assertRaisesRegex(ValueError, "formal scene identity"):
            anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)

    def test_anchor_plan_rejects_extra_beat_in_one_variant(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()
        plans_path = job / "artifacts/04_scene_plan/variant_scene_plans.json"
        creative_path = job / "artifacts/04_scene_plan/creative_intent.json"
        plans = json.loads(plans_path.read_text())
        creative = json.loads(creative_path.read_text())
        scene = plans["variants"][0]["scenes"][0]
        original_beat_id = scene["beat_id"]
        scene["beat_id"] = "beat_999"
        next(
            item for item in creative["intents"]
            if item["variant_id"] == "video_001"
            and item["scene_id"] == scene["scene_id"]
            and item["beat_id"] == original_beat_id
        )["beat_id"] = "beat_999"
        atomic_write_json(plans_path, plans)
        atomic_write_json(creative_path, creative)

        with self.assertRaisesRegex(ValueError, "formal scene identity"):
            anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)

    def test_anchor_plan_rejects_scene_and_intent_with_same_stale_script_text(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()
        plans_path = job / "artifacts/04_scene_plan/variant_scene_plans.json"
        creative_path = job / "artifacts/04_scene_plan/creative_intent.json"
        plans = json.loads(plans_path.read_text())
        creative = json.loads(creative_path.read_text())
        scene = plans["variants"][0]["scenes"][0]
        scene["spoken_phrase"] = "Stale approved text"
        next(
            item for item in creative["intents"]
            if item["variant_id"] == "video_001"
            and item["scene_id"] == scene["scene_id"]
            and item["beat_id"] == scene["beat_id"]
        )["spoken_phrase"] = "Stale approved text"
        atomic_write_json(plans_path, plans)
        atomic_write_json(creative_path, creative)

        with self.assertRaisesRegex(ValueError, "scene identity"):
            anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)

    def test_packaging_schema_keeps_legacy_dynamic_shape_read_only(self):
        job, job_payload, batch, assets = self._dynamic_anchor_fixture()
        packaging = anchor_packaging_plan(job, job_payload, batch, assets, 1, 7)
        legacy = copy.deepcopy(packaging)
        legacy.pop("transition_motion")
        legacy["dynamic_packaging"] = {
            "track_id": "dynamic_packaging", "state": "portable_verified",
        }
        legacy["caption_motion"]["state"] = "portable_verified"
        legacy["packaging_plan_sha256"] = packaging_plan_sha256(legacy)
        schema = json.loads((ROOT / "schemas/packaging.schema.json").read_text())

        self.assertTrue(schema_matches(legacy, schema))
        with self.assertRaisesRegex(ValueError, "structured dynamic packaging"):
            verify_formal_packaging(legacy, job_dir=job)

    def test_mix_command_keeps_voice_primary_and_disables_amix_normalize(self):
        voice = self.root / "voice.wav"
        bgm = self.root / "bgm.mp3"
        sfx = self.root / "sfx.wav"
        output = self.root / "mix.m4a"

        command = build_mix_command(
            voice,
            bgm,
            sfx,
            output,
            {"duration_us": 37_000_000, "voice_lufs": -16.0, "bgm_gain": 0.18, "sfx_gain": 0.35},
        )

        joined = " ".join(command)
        self.assertIn("-nostdin", command)
        self.assertIn("normalize=0", joined)
        self.assertIn("loudnorm", joined)
        self.assertNotIn("volume=0.35", joined)

    def test_sfx_stem_uses_only_persisted_selected_event_timing(self):
        import tiktok_remix.render as render_runtime

        self.assertTrue(hasattr(render_runtime, "build_sfx_stem_command"))
        selected = self.root / "selected.mp3"
        ignored = self.root / "ignored.mp3"
        selected.write_bytes(b"selected")
        ignored.write_bytes(b"ignored")
        output = self.root / "sfx-stem.wav"
        decisions = [
            {
                "decision_id": "sfx_a", "state": "selected", "asset_id": "selected",
                "source_start_us": 100_000, "duration_us": 500_000,
                "at_us": 1_250_000, "gain_db": -14.0,
                "fade_in_us": 20_000, "fade_out_us": 30_000,
            },
            {
                "decision_id": "sfx_b", "state": "unmatched", "asset_id": "ignored",
                "source_start_us": 0, "duration_us": 500_000,
                "at_us": 2_000_000, "gain_db": -3.0,
                "fade_in_us": 0, "fade_out_us": 0,
            },
        ]

        command = render_runtime.build_sfx_stem_command(
            decisions, {"selected": selected, "ignored": ignored}, output, 3_000_000,
        )
        joined = " ".join(command)

        self.assertIn(str(selected), command)
        self.assertNotIn(str(ignored), command)
        self.assertIn("atrim=start=0.100000:duration=0.500000", joined)
        self.assertIn("adelay=60000S:all=1", joined)
        self.assertIn("volume=-14.0dB", joined)
        self.assertIn("afade=t=in", joined)
        self.assertIn("afade=t=out", joined)
        self.assertIn("amix=inputs=1:duration=longest:normalize=0", joined)

    def test_sfx_stem_skips_output_when_no_event_is_selected(self):
        import tiktok_remix.render as render_runtime

        self.assertTrue(hasattr(render_runtime, "render_sfx_stem"))
        output = self.root / "sfx-stem.wav"
        report = render_runtime.render_sfx_stem(
            [{"state": "unmatched"}], {}, output, 1_000_000,
        )

        self.assertEqual(report, {"status": "no_selected_events"})
        self.assertFalse(output.exists())

    def test_real_sfx_stem_is_decodable_and_reports_audio_metrics(self):
        import tiktok_remix.render as render_runtime
        from tiktok_remix.sfx_packaging import SFX_CATALOG_PATH, load_sfx_catalog

        self.assertTrue(hasattr(render_runtime, "render_sfx_stem"))
        catalog = load_sfx_catalog()
        asset = next(item for item in catalog["assets"] if item["asset_id"] == "sfx_ui_bright_chime_0547")
        output = self.root / "sfx-stem.wav"
        report = render_runtime.render_sfx_stem([{
            "decision_id": "sfx_real", "state": "selected", "asset_id": asset["asset_id"],
            "source_start_us": 0, "duration_us": 700_000, "at_us": 200_000,
            "gain_db": -18.0, "fade_in_us": 20_000, "fade_out_us": 20_000,
        }], {asset["asset_id"]: SFX_CATALOG_PATH.parent / asset["file"]}, output, 2_000_000)

        self.assertEqual(report["status"], "rendered")
        self.assertEqual(report["sample_rate"], 48_000)
        self.assertEqual(report["channels"], 2)
        self.assertLessEqual(report["duration_drift_ms"], 250)
        self.assertRegex(report["sha256"], r"^[0-9a-f]{64}$")
        self.assertIsInstance(report["loudness_lufs"], float)
        self.assertIsInstance(report["true_peak_db"], float)

    def test_failed_probe_does_not_replace_previous_preview(self):
        previous = self.root / "preview.mp4"
        partial = self.root / "preview.partial.mp4"
        previous.write_bytes(b"known-good")
        partial.write_bytes(b"broken")

        def fail_probe(_path):
            raise RuntimeError("undecodable media")

        with self.assertRaisesRegex(RuntimeError, "undecodable media"):
            publish_preview(partial, previous, probe=fail_probe)

        self.assertEqual(previous.read_bytes(), b"known-good")
        self.assertEqual(partial.read_bytes(), b"broken")

    def test_source_resolver_rejects_unregistered_absolute_media_inside_formal_job(self):
        job = init_job(self.root, "source_guard")
        registered = job / "inputs" / "registered.mp4"
        rogue = self.root / "rogue.mp4"
        registered.write_bytes(b"registered")
        rogue.write_bytes(b"rogue")
        (job / "inputs" / "manifest.json").write_text(json.dumps({"sources": [{
            "source_id": "registered_001",
            "original_path": str(registered),
            "size_bytes": registered.stat().st_size,
            "sha256": hashlib.sha256(registered.read_bytes()).hexdigest(),
        }]}), encoding="utf-8")
        timeline_path = job / "renders" / "variants" / "version_001" / "timeline.json"
        timeline_path.parent.mkdir(parents=True)
        timeline_path.write_text("{}\n", encoding="utf-8")

        with self.assertRaisesRegex(RuntimeError, "unregistered media"):
            _source_path(timeline_path, str(rogue))

    def test_anchor_cut_command_derives_dense_gop_from_timeline_fps(self):
        job = init_job(self.root, "gop_command")
        source = job / "inputs/source.mp4"
        source.write_bytes(b"registered")
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        (job / "inputs/manifest.json").write_text(json.dumps({"sources": [{
            "source_id": "source_001", "kind": "video", "original_path": str(source),
            "size_bytes": source.stat().st_size, "sha256": digest,
        }]}), encoding="utf-8")
        timeline = {
            "canvas": {"width": 160, "height": 284}, "fps": 24, "duration_us": 1_000_000,
            "tracks": [{"type": "video", "segments": [{
                "source_range": {"start_us": 0, "end_us": 1_000_000},
                "timeline_range": {"start_us": 0, "end_us": 1_000_000},
                "provenance": {"source_id": "source_001", "source_fingerprint": digest},
            }]}],
        }
        timeline_path = job / "renders/variants/version_001/timeline.json"
        timeline_path.parent.mkdir(parents=True)
        timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
        commands = []

        with patch("tiktok_remix.render.require_binary"), patch(
            "tiktok_remix.render._run", side_effect=lambda command: commands.append(command),
        ), patch(
            "tiktok_remix.render.inspect_media", return_value={"has_video": True, "has_audio": False},
        ), patch("pathlib.Path.replace"):
            render_anchor_cut(timeline_path, self.root / "anchor.mp4")

        self.assertEqual(len(commands), 1)
        command = commands[0]
        self.assertEqual(command[command.index("-g") + 1], "24")
        self.assertEqual(command[command.index("-keyint_min") + 1], "24")
        self.assertEqual(command[command.index("-sc_threshold") + 1], "0")

    def test_render_report_schema_distinguishes_anchor_and_preview_media_contracts(self):
        schema = json.loads((Path(__file__).parents[1] / "schemas" / "render-report.schema.json").read_text())
        base_media = {
            "path": "renders/preview.mp4", "sha256": "a" * 64,
            "duration_seconds": 1.0, "duration_drift_ms": 0.0,
            "width": 160, "height": 284, "has_video": True, "has_audio": True,
            "loudness_lufs": -16.0, "true_peak_db": -2.0,
        }
        variants = []
        for index in range(1, 6):
            anchor = dict(base_media)
            anchor.update({"path": "renders/anchor.mp4", "has_audio": False})
            anchor.pop("loudness_lufs")
            anchor.pop("true_peak_db")
            variants.append({
                "variant_id": f"version_{index:03d}", "timeline_sha256": "b" * 64,
                "anchor_cut": anchor, "preview": dict(base_media),
                "caption_preview": dict(base_media),
                "caption_safety": {
                    "status": "manual_review_required", "sync_status": "passed",
                    "size_status": "passed", "safe_area_status": "manual_review_required",
                    "selected_layout": "lower_safe", "size_scale": 1.0,
                    "recommended_layout": None, "recommended_size_scale": None,
                    "issues": ["missing_occupied_regions:person,product"],
                    "resolution_steps": ["try_layout:lower_safe"],
                },
                "caption_verification": {"path": "renders/hyperframes/caption-project/verification.json", "sha256": "d" * 64},
                "hyperframes_preview": dict(base_media),
                "hyperframes_verification": {"path": "renders/hyperframes/verification.json", "sha256": "c" * 64},
            })
        report = {
            "schema_version": "1.0.0", "artifact_id": "render_report", "job_id": "schema_test",
            "revision": 1, "generated_at": "2026-08-03T00:00:00Z",
            "produced_by": {"stage": "07_compose", "module": "tiktok-smart-remixer", "version": "2.0.0"},
            "input_refs": [{"ref_type": "artifact", "ref_id": "packaging", "revision": 1}],
            "extensions": {}, "version": "1.0", "run_id": "render_test", "status": "awaiting_content_review",
            "qa": {"contract": {"status": "passed"}, "media": {"status": "passed"},
                   "timeline": {"status": "passed"}, "content": {"status": "awaiting_gate_05"}},
            "variants": variants,
        }
        self.assertTrue(schema_matches(report, schema))

        legacy = copy.deepcopy(report)
        for variant in legacy["variants"]:
            variant.pop("caption_preview")
            variant.pop("caption_verification")
        self.assertTrue(schema_matches(legacy, schema))

        missing_loudness = json.loads(json.dumps(report))
        missing_loudness["variants"][0]["preview"].pop("loudness_lufs")
        self.assertFalse(schema_matches(missing_loudness, schema))
        silent_preview = json.loads(json.dumps(report))
        silent_preview["variants"][0]["preview"]["has_audio"] = False
        self.assertFalse(schema_matches(silent_preview, schema))
        audio_anchor = json.loads(json.dumps(report))
        audio_anchor["variants"][0]["anchor_cut"]["has_audio"] = True
        self.assertFalse(schema_matches(audio_anchor, schema))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg required")
    def test_real_anchor_cut_and_voice_primary_mix_are_decodable(self):
        job = init_job(self.root, "real_anchor")
        video = job / "inputs" / "video.mp4"
        image = job / "inputs" / "product.png"
        voice = self.root / "voice.wav"
        bgm = self.root / "bgm.wav"
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
            "color=c=red:s=160x284:d=0.5:r=30", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
        ], check=True)
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
            "color=c=blue:s=160x284", "-frames:v", "1", str(image),
        ], check=True)
        for frequency, output in ((440, voice), (220, bgm)):
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                f"sine=frequency={frequency}:duration=1", str(output),
            ], check=True)
        source_items = []
        for source_id, kind, source in (("video_001", "video", video), ("image_001", "image", image)):
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            source_items.append({
                "source_id": source_id, "kind": kind, "original_path": str(source),
                "size_bytes": source.stat().st_size, "sha256": digest,
            })
        (job / "inputs" / "manifest.json").write_text(json.dumps({"sources": source_items}), encoding="utf-8")
        timeline = {
            "canvas": {"width": 160, "height": 284}, "fps": 30, "duration_us": 1_000_000,
            "tracks": [{"type": "video", "segments": [
                {"source_range": {"start_us": 0, "end_us": 500_000}, "timeline_range": {"start_us": 0, "end_us": 500_000}, "provenance": {"source_id": "video_001", "source_fingerprint": source_items[0]["sha256"]}},
                {"source_range": {"start_us": 0, "end_us": 500_000}, "timeline_range": {"start_us": 500_000, "end_us": 1_000_000}, "provenance": {"source_id": "image_001", "source_fingerprint": source_items[1]["sha256"]}},
            ]}],
        }
        timeline_path = job / "renders" / "variants" / "version_001" / "timeline.json"
        timeline_path.parent.mkdir(parents=True)
        timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
        anchor = self.root / "anchor.mp4"
        mixed = self.root / "mixed.m4a"

        render_anchor_cut(timeline_path, anchor)
        mix_audio(voice, bgm, None, mixed, {"duration_us": 1_000_000})

        anchor_report = inspect_media(anchor, expected_duration_us=1_000_000, canvas=timeline["canvas"], require_audio=False)
        mixed_report = inspect_media(mixed, expected_duration_us=1_000_000, require_video=False)
        self.assertTrue(anchor_report["has_video"])
        self.assertFalse(anchor_report["has_audio"])
        self.assertTrue(mixed_report["has_audio"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg required")
    def test_transition_publish_failure_restores_previous_batch(self):
        job = init_job(self.root, "compose_test")
        runtime = job / "hyperframes"
        runtime.write_text("#!/bin/sh\necho 'hyperframes 0.7.86'\n", encoding="utf-8")
        runtime.chmod(0o755)
        job_payload = json.loads((job / "job.json").read_text())
        job_payload.update({"canvas": {"width": 160, "height": 284}, "target_duration_us": 1_000_000, "variant_count": 5})
        job_payload["runtimes"] = {"ffmpeg": "ffmpeg", "hyperframes": str(runtime), "capcut": "deferred"}
        job_payload["templates"] = {"audio": "templates/audio.json", "packaging": "templates/packaging.json", "capcut": "templates/capcut.json"}
        job_payload["extensions"] = {
            "selected_variant_id": "version_003",
            "caption_occupied_regions": {"version_001": [
                {"kind": "person", "x": 0, "y": 0, "width": 160, "height": 284},
                {"kind": "product", "x": 0, "y": 0, "width": 160, "height": 284},
            ]},
        }
        (job / "job.json").write_text(json.dumps(job_payload), encoding="utf-8")
        (job / "templates" / "audio.json").write_text(json.dumps({
            "tts": {"command": ["test"], "model": "test", "voice": "test", "language": "en-US", "speed": 1.0},
            "music_required": False, "instrumental_required": True, "allowed_licenses": ["CC0"],
        }), encoding="utf-8")
        (job / "templates" / "capcut.json").write_text("{}\n", encoding="utf-8")
        (job / "templates" / "packaging.json").write_text(json.dumps({
            "version": "2.0", "preset_id": "tiktok_shop_warm_product", "revision": 1,
            "parameters": {"product_source_id": "image_001"},
        }), encoding="utf-8")
        (job / "templates" / "visual-style.json").write_text(json.dumps({
            "version": "2.0", "preset_id": "shampoo_warm_botanical", "revision": 1,
            "parameters": {
                "colors": {"background": "#FFF7E8", "primary": "#2E6B45", "accent": "#A86F1D", "caption_fill": "#E95A8B", "caption_outline": "#FFFFFF", "text": "#3B2A1F"},
                "font_family": "Arial", "safe_area": {"top": 20, "right": 10, "bottom": 30, "left": 10},
            },
        }), encoding="utf-8")

        sources = []
        timelines = []
        transform = {"x": 0.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation_deg": 0.0}
        for index in range(1, 6):
            source = job / "inputs" / f"source_{index}.mp4"
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                f"color=c=0x{index * 200000:06x}:s=160x284:d=1:r=30", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source),
            ], check=True)
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            sources.append({"source_id": f"source_{index}", "kind": "video", "original_path": str(source), "source_relative_path": source.name, "sha256": digest, "size_bytes": source.stat().st_size, "media_type": "video/mp4"})
            variant = f"version_{index:03d}"
            timeline = {
                "version": "2.0", "video_id": variant, "seed": index, "template_id": "material_swap",
                "input_fingerprint": "a" * 64, "canvas": {"width": 160, "height": 284}, "duration_us": 1_000_000,
                "tracks": [{"track_id": "video_001", "type": "video", "segments": [
                    {
                        "segment_id": "scene_001", "source_range": {"start_us": 0, "end_us": 500_000},
                        "timeline_range": {"start_us": 0, "end_us": 500_000}, "volume": 1.0,
                        "transform": transform, "provenance": {"source_id": f"source_{index}", "source_fingerprint": digest, "candidate_id": f"candidate_{index:016x}", "operation": "material_swap"},
                    },
                    {
                        "segment_id": "scene_002", "source_range": {"start_us": 500_000, "end_us": 1_000_000},
                        "timeline_range": {"start_us": 500_000, "end_us": 1_000_000}, "volume": 1.0,
                        "transform": transform, "provenance": {"source_id": f"source_{index}", "source_fingerprint": digest, "candidate_id": f"candidate_{index:016x}", "operation": "material_swap"},
                    },
                ]}], "selection_signature": json.dumps([f"candidate_{index:016x}"]), "similarity": 0.0,
                "mode": "material_swap", "edit_decision_id": f"decision_{index:03d}",
                "locks": {"script": True, "voice": True, "timings": True, "packaging": True},
            }
            timeline_path = job / "renders" / "variants" / variant / "timeline.json"
            timeline_path.parent.mkdir(parents=True)
            timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
            timelines.append((variant, timeline_path))
        product = job / "inputs" / "product.jpg"
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
            "color=c=green:s=160x284", "-frames:v", "1", str(product),
        ], check=True)
        sources.append({
            "source_id": "image_001", "kind": "image", "original_path": str(product),
            "source_relative_path": product.name, "sha256": hashlib.sha256(product.read_bytes()).hexdigest(),
            "size_bytes": product.stat().st_size, "media_type": "image/jpeg",
        })
        (job / "inputs" / "manifest.json").write_text(json.dumps({"sources": sources}), encoding="utf-8")

        staged = job / "audio" / "staged"
        staged.mkdir(parents=True)
        voice, segment = staged / "voice.wav", staged / "seg_001.wav"
        for output in (voice, segment):
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(output)], check=True)
        caption = staged / "caption.srt"
        caption.write_text("1\n00:00:00,000 --> 00:00:01,000\nTest\n", encoding="utf-8")
        script = {
            "schema_version": "1.0.0", "artifact_id": "script", "job_id": "compose_test", "revision": 1,
            "generated_at": "2026-08-03T00:00:00Z", "produced_by": {"stage": "03_script", "module": "tiktok-script-builder", "version": "2.0.0"},
            "input_refs": [{"ref_type": "artifact", "ref_id": "product_facts", "revision": 1}, {"ref_type": "artifact", "ref_id": "materials", "revision": 1}, {"ref_type": "artifact", "ref_id": "proposal", "revision": 1}], "extensions": {},
            "version": "1.0", "script_id": "script_001", "template": "adaptive", "template_reason": "test", "language": "en-US", "target_duration_us": 1_000_000, "approved": True,
            "segments": [{"segment_id": "seg_001", "role": "Product", "text": "Test", "material_category": "Product", "target_duration_us": 1_000_000, "highlight_text": "Test", "fact_refs": [], "visual_requirement": "product"}],
        }
        scene = {
            "schema_version": "1.0.0", "artifact_id": "scene_plan", "job_id": "compose_test", "revision": 1,
            "generated_at": "2026-08-03T00:00:00Z", "produced_by": {"stage": "04_scene_plan", "module": "tiktok-script-builder", "version": "2.0.0"},
            "input_refs": [{"ref_type": "artifact", "ref_id": "materials", "revision": 1}, {"ref_type": "artifact", "ref_id": "script", "revision": 1}], "extensions": {},
            "version": "1.0", "scene_plan_id": "scene_plan_001", "script_id": "script_001", "script_revision": 1, "target_duration_us": 1_000_000,
            "scenes": [{"scene_id": "scene_001", "segment_id": "seg_001", "fact_refs": [], "candidate_id": "candidate_0123456789abcdef", "source_id": "source_001", "source_range": {"start_us": 0, "end_us": 1_000_000}, "timeline_range": {"start_us": 0, "end_us": 1_000_000}, "visible_action": "product", "sound_anchor": {"kind": "VOICE", "cue": "product", "at_us": 0}, "transition": {"in": "cut", "out": "cut"}, "keyframes": [], "effects": [], "stickers": [], "voice_delivery": {"pace": "fast", "emotion": "confident", "emphasis": "test"}, "compliance_risks": [], "emotional_rhythm": "body"}],
        }
        for relative, payload in (("artifacts/03_script/script.json", script), ("artifacts/04_scene_plan/scene_plan.json", scene)):
            path = job / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload), encoding="utf-8")
        def candidate(asset_id, kind, path, **extra):
            return {"asset_id": asset_id, "kind": kind, "file": path.relative_to(job).as_posix(), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "duration_us": 1_000_000, **extra}
        (job / "inputs/audio_plan.json").write_text(json.dumps({
            "version": "1.0", "audio_plan_id": "audio_plan_001", "script_id": "script_001", "script_revision": 1,
            "scene_plan_id": "scene_plan_001", "scene_plan_revision": 1, "duration_us": 1_000_000, "pause_us": 0,
            "segments": [{"segment_id": "seg_001", "duration_us": 1_000_000}],
            "assets": [
                candidate("voice_001", "voice", voice, loudness_lufs=-16.0, true_peak_db=-1.0),
                candidate("voice_seg_001", "voice_segment", segment, segment_id="seg_001", loudness_lufs=-16.0, true_peak_db=-1.0),
                candidate("caption_001", "caption", caption),
            ],
        }), encoding="utf-8")
        with patch("tiktok_remix.audio.approval_is_current", return_value=True):
            run_audio_stage(job)
        manifest = json.loads((job / "artifacts/05_assets_audio/asset_manifest.json").read_text())
        self.assertFalse(any(item.get("kind") == "word_timings" for item in manifest["assets"]))
        voice = job / next(item["file"] for item in manifest["assets"] if item["kind"] == "voice")
        edit = job / "artifacts" / "06_edit" / "edit_decisions.json"
        edit.write_text(
            '{"job_id":"compose_test","revision":7,"seed":1}\n', encoding="utf-8",
        )
        decisions = [{"decision_id": f"decision_{index:03d}", "variant_id": variant, "timeline_path": timeline.relative_to(job).as_posix(), "timeline_sha256": hashlib.sha256(timeline.read_bytes()).hexdigest()} for index, (variant, timeline) in enumerate(timelines, 1)]
        batch = {"version": "2.0", "run_id": "edit_test_005", "job_id": "compose_test", "requested_count": 5, "input_fingerprint": "a" * 64, "variants": [item[0] for item in timelines], "mode": "material_swap", "status": "pending", "decisions": decisions, "edit_decisions": {"path": "artifacts/06_edit/edit_decisions.json", "sha256": hashlib.sha256(edit.read_bytes()).hexdigest()}}
        (job / "artifacts" / "06_edit" / "batch_manifest.json").write_text(json.dumps(batch), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "does not exist"):
            anchor_packaging_plan(job, job_payload, batch, manifest, 1, 7)
        script_path = job / "artifacts/03_script/script.json"
        word_timings = {
            "version": "1.0", "method": "whisperx", "formal_export_allowed": True,
            "audio_sha256": hashlib.sha256(voice.read_bytes()).hexdigest(),
            "script_sha256": hashlib.sha256(script_path.read_bytes()).hexdigest(),
            "language": "en", "words": [{
                "word_index": 0, "segment_id": "seg_001", "text": "Test",
                "start_us": 0, "end_us": 900_000, "confidence": 0.9,
            }],
        }
        word_path = job / "artifacts" / "05_assets_audio" / "word_timings.json"
        word_path.write_text(json.dumps(word_timings), encoding="utf-8")

        formal_plan_path = job / "artifacts/05_assets_audio/audio_plan.json"
        legacy_plan = json.loads(formal_plan_path.read_text(encoding="utf-8"))
        explicit_plan = json.loads(json.dumps(legacy_plan))
        explicit_plan["version"] = "1.1"
        explicit_plan.pop("pause_us")
        explicit_plan["approved_voice"] = {
            "batch_job": "jobs/approved_batch", "slot_id": "slot_001",
            "voice_id": "voice",
        }
        explicit_plan["segments"][0].update(start_us=0, end_us=1_000_000)
        formal_plan_path.write_text(json.dumps(explicit_plan), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "word timings manifest"):
            anchor_packaging_plan(job, job_payload, batch, manifest, 1, 7)
        with self.assertRaisesRegex(ValueError, "word timings manifest"):
            run_compose_stage(job)
        formal_plan_path.write_text(json.dumps(legacy_plan), encoding="utf-8")

        donor, _, _, _ = self._dynamic_anchor_fixture()
        for relative in (
            "artifacts/03_script/script.json",
            "artifacts/03_script/fact_ledger.json",
            "artifacts/04_scene_plan/scene_plan.json",
            "artifacts/04_scene_plan/variant_scene_plans.json",
            "artifacts/04_scene_plan/creative_intent.json",
            "artifacts/07_compose/dynamic_packaging_observations.json",
            "artifacts/07_compose/transition_observations.json",
        ):
            payload = json.loads((donor / relative).read_text())
            if "job_id" in payload:
                payload["job_id"] = "compose_test"
            if payload.get("artifact_id") == "script":
                payload["segments"][0]["text"] = "Test"
                payload["segments"][0]["highlight_text"] = "Test"
            elif payload.get("artifact_id") == "fact_ledger":
                payload["entries"][0]["text"] = "Test"
            elif payload.get("artifact_id") == "variant_scene_plans":
                for variant in payload["variants"]:
                    for formal_scene in variant["scenes"]:
                        formal_scene["spoken_phrase"] = "Test"
            elif payload.get("artifact_id") == "creative_intent":
                for intent in payload["intents"]:
                    intent["spoken_phrase"] = "Test"
            atomic_write_json(job / relative, payload)
        (job / "reviews/gate_05/targets").mkdir(parents=True, exist_ok=True)
        (job / "artifacts/07_compose/masks").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(
            donor / "reviews/gate_05/targets/scene_001-first.png",
            job / "reviews/gate_05/targets/scene_001-first.png",
        )
        shutil.copyfile(
            donor / "artifacts/07_compose/masks/scene_001.png",
            job / "artifacts/07_compose/masks/scene_001.png",
        )
        word_timings["script_sha256"] = hashlib.sha256(
            (job / "artifacts/03_script/script.json").read_bytes()
        ).hexdigest()
        atomic_write_json(job / "artifacts/05_assets_audio/word_timings.json", word_timings)
        job_payload["extensions"]["dynamic_packaging_seed"] = 41
        atomic_write_json(job / "job.json", job_payload)

        def verify(output, **kwargs):
            output = Path(output)
            rendered = Path(kwargs["render_output"])
            base = next((output / "assets").glob("*.mp4"))
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-y",
                "-i", str(base), "-i", str(voice),
                "-map", "0:v:0", "-map", "1:a:0", "-shortest",
                "-c:v", "copy", "-c:a", "aac", str(rendered),
            ], check=True)
            payload = json.loads((output / "verification.json").read_text())
            at = ",".join(f"{value / 1000:.3f}" for value in payload["keyframe_ms"])
            resolved_runtime = str(runtime.resolve())
            commands = []
            for phase in ("lint", "check", "inspect", "render"):
                argv = [resolved_runtime, phase]
                if phase == "lint":
                    argv.append("--json")
                elif phase == "inspect":
                    argv.extend(["--json", "--at", at, "--timeout", "30000"])
                elif phase == "render":
                    argv.extend([
                        "--output", ".preview.fixture.mp4", "--fps", "30",
                        "--quality", "standard", "--workers", "1",
                    ])
                commands.append({"phase": phase, "argv": argv, "returncode": 0, "stdout": "", "stderr": ""})
            payload.update({
                "status": "portable_verified",
                "capabilities": {layer: "portable_verified" for layer in payload["rendered_layers"]},
                "runtime": runtime_evidence,
                "commands": commands,
                "keyframe_inspection": {
                    "requested_ms": payload["keyframe_ms"],
                    "sample_seconds": [value / 1000 for value in payload["keyframe_ms"]],
                    "error_count": 0,
                    "warning_count": 0,
                    "issue_count": 0,
                },
                "render": {**inspect_media(rendered, expected_duration_us=1_000_000, canvas={"width": 160, "height": 284}), **inspect_loudness(rendered), "path": rendered.name},
            })
            atomic_write_json(output / "verification.json", payload)
            return payload

        runtime_evidence = {
            "requested_path": str(runtime), "resolved_path": str(runtime.resolve()),
            "sha256": hashlib.sha256(runtime.resolve().read_bytes()).hexdigest(), "version": "0.7.86",
        }
        published_destinations = []
        frame_seek_seconds = []
        real_subprocess_run = subprocess.run

        def capture_frame_seeks(command, *args, **kwargs):
            if "-frames:v" in command:
                frame_seek_seconds.append(command[command.index("-ss") + 1])
            return real_subprocess_run(command, *args, **kwargs)

        def publish_batch(pairs, backup_root):
            published_destinations.extend(
                destination.resolve().relative_to(job.resolve()).as_posix()
                for _, destination in pairs
            )
            return _publish_batch(pairs, backup_root)

        with patch("tiktok_remix.compose.verify_hyperframes_project", side_effect=verify), patch(
            "tiktok_remix.hyperframes_adapter.hyperframes_runtime_identity", return_value=runtime_evidence,
        ), patch(
            "tiktok_remix.compose._publish_batch", side_effect=publish_batch,
        ), patch(
            "tiktok_remix.compose.subprocess.run", side_effect=capture_frame_seeks,
        ):
            result = run_compose_stage(job)

        self.assertEqual(result["status"], "completed")
        packaging = json.loads((job / "artifacts" / "07_compose" / "packaging.json").read_text())
        report = json.loads((job / "artifacts" / "07_compose" / "render_report.json").read_text())
        import tiktok_remix.compose as compose_runtime

        self.assertIn("sfx_evidence", report)
        self.assertTrue(hasattr(compose_runtime, "verify_sfx_render_evidence"))
        self.assertEqual(
            compose_runtime.verify_sfx_render_evidence(job, packaging, report),
            report["sfx_evidence"],
        )
        self.assertFalse(packaging["preview_mp4_capcut_main_track"])
        self.assertEqual(packaging["input_refs"][0]["revision"], 7)
        self.assertNotEqual(packaging["caption_motion"]["track_id"], packaging["dynamic_packaging"]["track_id"])
        self.assertEqual(packaging["caption_motion"]["catalog_id"], "tiktok_caption_minimal_v1")
        self.assertEqual(packaging["dynamic_packaging"]["mode"], "structured_v1")
        self.assertEqual(packaging["dynamic_packaging"]["catalog_id"], "tiktok_dynamic_packaging_v1")
        self.assertEqual(
            {item["variant_id"] for item in packaging["dynamic_packaging"]["decisions"]},
            set(batch["variants"]),
        )
        self.assertEqual(packaging["transition_motion"]["state"], "portable_verified")
        self.assertEqual(
            {item["variant_id"] for item in packaging["transition_motion"]["decisions"]},
            set(batch["variants"]),
        )
        selected = next(
            item for item in report["variants"] if item["variant_id"] == "version_003"
        )
        transition_review = selected["transition_review"]
        selected_decisions = [
            item for item in packaging["transition_motion"]["decisions"]
            if item["variant_id"] == "version_003"
        ]
        self.assertEqual(transition_review["status"], "awaiting_content_review")
        self.assertEqual(
            [item["transition_id"] for item in transition_review["items"]],
            [item["transition_id"] for item in selected_decisions],
        )
        expected_seeks = []
        frame_us = 1_000_000 // round(job_payload["fps"])
        for decision in selected_decisions:
            if decision["render_mode"] == "hard_cut":
                continue
            times = (
                decision["start_us"],
                (decision["start_us"] + decision["end_us"]) // 2,
                decision["end_us"] - frame_us,
            )
            expected_seeks.extend(
                f"{max(0, min(1_000_000 - frame_us, value)) / 1_000_000:.6f}"
                for value in times
            )
        self.assertEqual(frame_seek_seconds, expected_seeks)
        decisions_by_id = {
            item["transition_id"]: item for item in selected_decisions
        }
        for item in transition_review["items"]:
            decision = decisions_by_id[item["transition_id"]]
            if decision["render_mode"] == "hard_cut":
                self.assertEqual(item["frames"], [])
                continue
            self.assertEqual(set(item["frames"]), {"start", "peak", "end"})
            for frame in item["frames"].values():
                path = job / frame["path"]
                self.assertTrue(path.is_file())
                self.assertEqual(frame["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        validation = json.loads((job / "reviews/gate_05/07_compose.validation.json").read_text())
        for item in transition_review["items"]:
            if item["frames"] == []:
                continue
            for frame in item["frames"].values():
                self.assertIn(frame["path"], published_destinations)
                self.assertEqual(
                    next(output for output in result["outputs"] if output["path"] == frame["path"])["sha256"],
                    frame["sha256"],
                )
                self.assertEqual(
                    next(output for output in validation["outputs"] if output["path"] == frame["path"])["media"],
                    "passed",
                )
        transition_evidence = next(
            item for item in validation["outputs"]
            if item["path"] == "artifacts/07_compose/transition_observations.json"
        )
        self.assertEqual(
            transition_evidence["schema_path"],
            "artifacts/07_compose/schemas/transition-observations.schema.json",
        )
        transition_frame = "reviews/gate_05/targets/scene_001-first.png"
        frame_sha256 = hashlib.sha256((job / transition_frame).read_bytes()).hexdigest()
        frame_output = next(
            item for item in result["outputs"] if item["path"] == transition_frame
        )
        self.assertEqual(frame_output["sha256"], frame_sha256)
        frame_evidence = next(
            item for item in validation["outputs"] if item["path"] == transition_frame
        )
        self.assertEqual(
            frame_evidence, {"path": transition_frame, "sha256": frame_sha256, "media": "not_applicable"},
        )
        self.assertIn(transition_frame, published_destinations)
        self.assertEqual(len(packaging["caption_motion"]["assignments"]), 5)
        self.assertEqual(
            {item["variant_id"] for item in packaging["caption_motion"]["assignments"]},
            set(batch["variants"]),
        )
        self.assertEqual(report["qa"]["content"]["status"], "awaiting_gate_05")
        selected_report = next(
            item for item in report["variants"] if item["variant_id"] == "version_003"
        )
        self.assertIn("sfx_stem", selected_report)
        self.assertIn("sfx_preview", selected_report)
        self.assertEqual(selected_report["sfx_stem"]["status"], "rendered")
        self.assertEqual(selected_report["sfx_stem"]["sample_rate"], 48_000)
        self.assertEqual(selected_report["sfx_stem"]["channels"], 2)
        self.assertLessEqual(selected_report["sfx_preview"]["true_peak_db"], -1.0)
        self.assertTrue((job / selected_report["sfx_stem"]["path"]).is_file())
        self.assertTrue((job / selected_report["sfx_preview"]["path"]).is_file())
        selected_sfx = next(
            item for item in packaging["sfx_packaging"]["decisions"]
            if item["variant_id"] == "version_003" and item["state"] == "selected"
        )
        raw_sfx_relative = f'artifacts/07_compose/sfx-assets/{selected_sfx["asset_id"]}.mp3'
        raw_sfx = job / raw_sfx_relative
        self.assertTrue(raw_sfx.is_file())
        self.assertEqual(hashlib.sha256(raw_sfx.read_bytes()).hexdigest(), selected_sfx["asset_sha256"])
        self.assertEqual(
            next(item for item in validation["outputs"] if item["path"] == raw_sfx_relative)["sha256"],
            selected_sfx["asset_sha256"],
        )
        self.assertIn("artifacts/07_compose/sfx-assets", published_destinations)
        self.assertTrue(all(
            "sfx_stem" not in item and "sfx_preview" not in item
            for item in report["variants"] if item["variant_id"] != "version_003"
        ))
        self.assertEqual(len([item for item in report["variants"] if "caption_preview" in item]), 5)
        self.assertNotIn("missing_occupied_regions:person,product", report["variants"][0]["caption_safety"]["issues"])
        self.assertTrue(all("caption_safety" in item for item in report["variants"]))
        self.assertEqual(
            [item["variant_id"] for item in report["variants"] if "hyperframes_preview" in item],
            ["version_003"],
        )
        self.assertIsInstance(report["variants"][0]["preview"]["loudness_lufs"], float)
        self.assertIsInstance(report["variants"][0]["preview"]["true_peak_db"], float)
        self.assertEqual(packaging["packaging_plan_sha256"], packaging_plan_sha256(packaging))
        formal_plan_path.write_text(json.dumps(explicit_plan), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "word timings manifest"):
            verify_formal_packaging(packaging, job_dir=job)
        formal_plan_path.write_text(json.dumps(legacy_plan), encoding="utf-8")
        changed_caption = copy.deepcopy(packaging)
        changed_caption["caption_motion"]["assignments"][0]["size_scale"] = 1.01
        self.assertNotEqual(
            packaging["packaging_plan_sha256"], packaging_plan_sha256(changed_caption),
        )
        for variant, _ in timelines:
            self.assertTrue((job / "renders" / "variants" / variant / "anchor-cut.mp4").is_file())
            self.assertTrue((job / "renders" / "variants" / variant / "preview.mp4").is_file())
            packaged = job / "renders" / "variants" / variant / "hyperframes" / "preview.mp4"
            self.assertEqual(packaged.is_file(), variant == "version_003")
            self.assertTrue((job / "renders" / "variants" / variant / "hyperframes" / "caption-preview.mp4").is_file())
            caption_verification = json.loads((
                job / "renders" / "variants" / variant / "hyperframes" / "caption-project" / "verification.json"
            ).read_text())
            assignment = next(item for item in packaging["caption_motion"]["assignments"] if item["variant_id"] == variant)
            assignment_sha256 = hashlib.sha256(json.dumps(
                assignment, ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
            self.assertEqual(caption_verification["rendered_layers"], ["caption_motion"])
            self.assertEqual(caption_verification["input_sha256"]["assignment"], assignment_sha256)
        self.assertEqual(packaging["selected_variant_id"], "version_003")
        self.assertEqual(
            [item["variant_id"] for item in packaging["variants"] if "hyperframes" in item],
            ["version_003"],
        )
        verification = json.loads((job / "renders/variants/version_003/hyperframes/verification.json").read_text())
        self.assertEqual(verification["status"], "portable_verified")
        self.assertEqual(verification["layers"], [
            "caption_motion", "dynamic_packaging", "transition_motion",
        ])
        self.assertEqual(
            verification["capabilities"]["transition_motion"], "portable_verified",
        )
        self.assertEqual(verification["input_sha256"]["packaging_plan"], packaging["packaging_plan_sha256"])
        self.assertEqual(
            verification["input_sha256"]["base_preview"],
            selected_report["sfx_preview"]["sha256"],
        )

        verify_formal_packaging(packaging, job_dir=job)
        wrong_sfx = copy.deepcopy(packaging)
        selected_decision = next(
            item for item in wrong_sfx["sfx_packaging"]["decisions"]
            if item["state"] == "selected" and item["variant_id"] == "version_003"
        )
        selected_decision["at_us"] += 1
        wrong_sfx["packaging_plan_sha256"] = packaging_plan_sha256(wrong_sfx)
        with self.assertRaisesRegex(ValueError, "SFX packaging"):
            verify_formal_packaging(wrong_sfx, job_dir=job)

        wrong_report = copy.deepcopy(report)
        wrong_report["sfx_evidence"]["stem_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "SFX render evidence"):
            compose_runtime.verify_sfx_render_evidence(job, packaging, wrong_report)

        stem_path = job / selected_report["sfx_stem"]["path"]
        original_stem = stem_path.read_bytes()
        stem_path.write_bytes(original_stem + b"tampered")
        with self.assertRaisesRegex(ValueError, "SFX render evidence"):
            compose_runtime.verify_sfx_render_evidence(job, packaging, report)
        stem_path.write_bytes(original_stem)
        for mutate in (
            lambda assignments: assignments.pop(),
            lambda assignments: assignments.__setitem__(
                1, dict(assignments[1], variant_id=assignments[0]["variant_id"]),
            ),
            lambda assignments: assignments.__setitem__(
                0, dict(assignments[0], variant_id="version_999"),
            ),
        ):
            wrong_assignments = copy.deepcopy(packaging)
            mutate(wrong_assignments["caption_motion"]["assignments"])
            wrong_assignments["packaging_plan_sha256"] = packaging_plan_sha256(
                wrong_assignments,
            )
            with self.assertRaisesRegex(ValueError, "caption assignment identities"):
                verify_formal_packaging(wrong_assignments, job_dir=job)
        changed_parameter = copy.deepcopy(packaging)
        changed_parameter["preset"]["parameters"]["product_source_id"] = "image_999"
        with self.assertRaisesRegex(ValueError, "packaging plan"):
            verify_formal_packaging(changed_parameter, job_dir=job)

        wrong_path = copy.deepcopy(packaging)
        wrong_path["variants"][2]["hyperframes"]["verification_path"] = (
            "renders/variants/version_002/hyperframes/verification.json"
        )
        with self.assertRaisesRegex(ValueError, "verification path"):
            verify_formal_packaging(wrong_path, job_dir=job)

        wrong_hash = copy.deepcopy(packaging)
        wrong_hash["variants"][2]["hyperframes"]["verification_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "verification hash"):
            verify_formal_packaging(wrong_hash, job_dir=job)

        first_verification_path = job / packaging["variants"][2]["hyperframes"]["verification_path"]
        original_verification = first_verification_path.read_bytes()
        changed_input = json.loads(original_verification)
        changed_input["input_sha256"]["timeline"] = "0" * 64
        atomic_write_json(first_verification_path, changed_input)
        wrong_input = copy.deepcopy(packaging)
        wrong_input["variants"][2]["hyperframes"]["verification_sha256"] = hashlib.sha256(
            first_verification_path.read_bytes()
        ).hexdigest()
        with self.assertRaisesRegex(ValueError, "input refs"):
            verify_formal_packaging(wrong_input, job_dir=job)
        first_verification_path.write_bytes(original_verification)

        missing_commands = json.loads(original_verification)
        missing_commands.pop("commands")
        atomic_write_json(first_verification_path, missing_commands)
        wrong_evidence = copy.deepcopy(packaging)
        wrong_evidence["variants"][2]["hyperframes"]["verification_sha256"] = hashlib.sha256(
            first_verification_path.read_bytes()
        ).hexdigest()
        with self.assertRaisesRegex(ValueError, "verification schema"):
            verify_formal_packaging(wrong_evidence, job_dir=job)
        first_verification_path.write_bytes(original_verification)

        command_mutations = {
            "lint_tail": lambda evidence: evidence["commands"][0]["argv"].__setitem__(-1, "--text"),
            "check_tail": lambda evidence: evidence["commands"][1]["argv"].append("--json"),
            "inspect_middle": lambda evidence: evidence["commands"][2]["argv"].__setitem__(3, "--samples"),
            "render_output": lambda evidence: evidence["commands"][3]["argv"].__setitem__(3, "../forged.mp4"),
            "render_tail": lambda evidence: evidence["commands"][3]["argv"].__setitem__(-1, "2"),
            "render_self_consistent_fps": lambda evidence: (
                evidence.__setitem__("fps", 60),
                evidence["commands"][3]["argv"].__setitem__(5, "60"),
            ),
        }
        for name, mutate in command_mutations.items():
            with self.subTest(command_mutation=name):
                changed_commands = json.loads(original_verification)
                mutate(changed_commands)
                atomic_write_json(first_verification_path, changed_commands)
                wrong_commands = copy.deepcopy(packaging)
                wrong_commands["variants"][2]["hyperframes"]["verification_sha256"] = hashlib.sha256(
                    first_verification_path.read_bytes()
                ).hexdigest()
                with self.assertRaisesRegex(ValueError, "runtime or commands"):
                    verify_formal_packaging(wrong_commands, job_dir=job)
        first_verification_path.write_bytes(original_verification)

        selected_timeline_path = timelines[2][1]
        original_timeline = selected_timeline_path.read_bytes()
        batch_path = job / "artifacts/06_edit/batch_manifest.json"
        original_batch = batch_path.read_bytes()
        changed_timeline = json.loads(original_timeline)
        changed_timeline["canvas"] = {"width": 320, "height": 568}
        changed_timeline["fps"] = 60
        atomic_write_json(selected_timeline_path, changed_timeline)
        changed_timeline_sha256 = hashlib.sha256(selected_timeline_path.read_bytes()).hexdigest()
        changed_batch = json.loads(original_batch)
        next(
            item for item in changed_batch["decisions"]
            if item["variant_id"] == "version_003"
        )["timeline_sha256"] = changed_timeline_sha256
        atomic_write_json(batch_path, changed_batch)
        changed_verification = json.loads(original_verification)
        changed_verification["input_sha256"]["timeline"] = changed_timeline_sha256
        changed_verification["canvas"] = {"width": 320, "height": 568}
        changed_verification["fps"] = 60
        changed_verification["commands"][3]["argv"][5] = "60"
        changed_verification["render"]["width"] = 320
        changed_verification["render"]["height"] = 568
        synchronized_forgery = copy.deepcopy(packaging)
        synchronized_forgery["source_batch_sha256"] = hashlib.sha256(
            batch_path.read_bytes()
        ).hexdigest()
        synchronized_forgery["variants"][2]["timeline_sha256"] = changed_timeline_sha256
        synchronized_forgery["packaging_plan_sha256"] = packaging_plan_sha256(
            synchronized_forgery,
        )
        changed_verification["input_sha256"]["packaging_plan"] = synchronized_forgery[
            "packaging_plan_sha256"
        ]
        atomic_write_json(first_verification_path, changed_verification)
        synchronized_forgery["variants"][2]["hyperframes"]["verification_sha256"] = hashlib.sha256(
            first_verification_path.read_bytes()
        ).hexdigest()
        with self.assertRaisesRegex(ValueError, "Job canvas or fps"):
            verify_formal_packaging(synchronized_forgery, job_dir=job)
        selected_timeline_path.write_bytes(original_timeline)
        batch_path.write_bytes(original_batch)
        first_verification_path.write_bytes(original_verification)

        protected = {
            path.relative_to(job).as_posix(): path.read_bytes()
            for root in (job / "renders", job / "artifacts" / "07_compose", job / "reviews" / "gate_05")
            for path in root.rglob("*") if path.is_file()
        }
        transition_frame = "reviews/gate_05/targets/scene_001-first.png"

        extracted = 0

        def fail_second_transition_frame(command, *args, **kwargs):
            nonlocal extracted
            if "-frames:v" in command:
                extracted += 1
                if extracted == 2:
                    raise subprocess.CalledProcessError(1, command, stderr="frame extraction failed")
            return real_subprocess_run(command, *args, **kwargs)

        with patch(
            "tiktok_remix.compose.verify_hyperframes_project", side_effect=verify,
        ), patch(
            "tiktok_remix.hyperframes_adapter.hyperframes_runtime_identity",
            return_value=runtime_evidence,
        ), patch(
            "tiktok_remix.compose.subprocess.run", side_effect=fail_second_transition_frame,
        ):
            with self.assertRaisesRegex(RuntimeError, "transition review frame extraction failed"):
                run_compose_stage(job)
        self.assertGreaterEqual(extracted, 2)
        self.assertEqual(protected, {
            path.relative_to(job).as_posix(): path.read_bytes()
            for root in (
                job / "renders", job / "artifacts" / "07_compose",
                job / "reviews" / "gate_05",
            )
            for path in root.rglob("*") if path.is_file()
        })
        self.assertFalse(any(path.name.startswith(".compose-batch-") for path in job.iterdir()))

        def tamper_staged_frame(job_dir, stage_dir, relative):
            staged = _stage_copy(job_dir, stage_dir, relative)
            if relative == transition_frame:
                staged.write_bytes(b"tampered staged frame")
            return staged

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            with patch(
                "tiktok_remix.compose._stage_copy", side_effect=tamper_staged_frame,
            ), patch(
                "tiktok_remix.compose.build_hyperframes_project",
                side_effect=AssertionError("staged frame hash check did not fail"),
            ):
                with self.assertRaisesRegex(ValueError, "transition observation frame hash mismatch"):
                    run_compose_stage(job)
        self.assertFalse([
            item for item in caught if issubclass(item.category, ResourceWarning)
        ])
        self.assertEqual(protected, {
            path.relative_to(job).as_posix(): path.read_bytes()
            for root in (
                job / "renders", job / "artifacts" / "07_compose",
                job / "reviews" / "gate_05",
            )
            for path in root.rglob("*") if path.is_file()
        })
        self.assertFalse(any(path.name.startswith(".compose-batch-") for path in job.iterdir()))

        with patch(
            "tiktok_remix.compose.build_hyperframes_project",
            side_effect=RuntimeError("dynamic render failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "dynamic render failed"):
                run_compose_stage(job)
        self.assertEqual(protected, {
            path.relative_to(job).as_posix(): path.read_bytes()
            for root in (job / "renders", job / "artifacts" / "07_compose", job / "reviews" / "gate_05")
            for path in root.rglob("*") if path.is_file()
        })
        self.assertFalse(any(path.name.startswith(".compose-batch-") for path in job.iterdir()))

        held_stage_contexts = []
        actual_temporary_directory = tempfile.TemporaryDirectory
        actual_replace = Path.replace
        publish_replacements = 0
        injected = False

        def capture_batch_stage(*args, **kwargs):
            context = actual_temporary_directory(*args, **kwargs)
            if kwargs.get("prefix") == ".compose-batch-":
                held_stage_contexts.append(context)
            return context

        def fail_during_publish(source, destination):
            nonlocal publish_replacements, injected
            source = Path(source)
            destination = Path(destination)
            staged_source = any(
                part.startswith(".compose-batch-") for part in source.parts
            )
            official_destination = not any(
                part.startswith(".compose-batch-") for part in destination.parts
            )
            if staged_source and official_destination and not injected:
                publish_replacements += 1
                if publish_replacements == 2:
                    injected = True
                    raise RuntimeError("publish injected")
            return actual_replace(source, destination)

        with patch(
            "tiktok_remix.compose.verify_hyperframes_project", side_effect=verify,
        ), patch(
            "tiktok_remix.hyperframes_adapter.hyperframes_runtime_identity",
            return_value=runtime_evidence,
        ), patch(
            "tiktok_remix.compose.tempfile.TemporaryDirectory",
            side_effect=capture_batch_stage,
        ), patch.object(Path, "replace", new=fail_during_publish):
            with self.assertRaisesRegex(RuntimeError, "publish injected"):
                run_compose_stage(job)

        self.assertTrue(injected)
        self.assertEqual(publish_replacements, 2)
        self.assertEqual(protected, {
            path.relative_to(job).as_posix(): path.read_bytes()
            for root in (
                job / "renders", job / "artifacts" / "07_compose",
                job / "reviews" / "gate_05",
            )
            for path in root.rglob("*") if path.is_file()
        })
        self.assertFalse(any(path.name == ".backup" for path in job.rglob("*")))
        self.assertFalse(any(
            path.name.startswith(".compose-batch-") for path in job.iterdir()
        ))


if __name__ == "__main__":
    unittest.main()
