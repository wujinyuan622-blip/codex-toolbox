import base64
import copy
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tiktok_remix.framework import init_job
import tiktok_remix.review as review_module
from tiktok_remix.review import approval_is_current, build_review, review_sha256
from tiktok_remix.sfx_packaging import (
    SFX_CATALOG_PATH,
    load_sfx_catalog,
    sfx_decisions_sha256,
)
from tiktok_remix.state import read_checkpoint, record_error, write_approval, write_checkpoint
from tiktok_remix.workflow import start


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.job = init_job(Path(self.temporary.name), "job_001")
        (self.job / "schemas").mkdir()
        schema_source = Path(__file__).parents[1] / "schemas/timings.schema.json"
        shutil.copy(schema_source, self.job / "schemas/timings.schema.json")
        source = self.job / "inputs/source.bin"
        source.write_bytes(b"source")
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        common = {
            "kind": "video", "original_path": str(source), "source_relative_path": "source.bin",
            "sha256": digest, "size_bytes": source.stat().st_size,
            "media_type": "application/octet-stream",
        }
        self._write_json("inputs/manifest.json", {
            "schema_version": "1.0.0", "manifest_id": "m", "job_id": "job_001", "revision": 1,
            "sources": [{"source_id": "s", **common}], "extensions": {},
        })
        self._write_json("inputs/references.json", {
            "schema_version": "1.0.0", "manifest_id": "r", "job_id": "job_001", "revision": 1,
            "references": [{"reference_id": "r", **common, "production_eligible": False}], "extensions": {},
        })
        self._write_json("inputs/brief.json", {"job_id": "job_001"})
        job = self._read_json("job.json")
        job["runtimes"] = {"ffmpeg": "test", "hyperframes": "test", "capcut": "test"}
        for name in ("audio", "packaging", "capcut"):
            (self.job / "templates" / name).write_text(name, encoding="utf-8")
        job["templates"] = {name: f"templates/{name}" for name in ("audio", "packaging", "capcut")}
        self._write_json("job.json", job)

    def tearDown(self):
        self.temporary.cleanup()

    def _read_json(self, relative):
        return json.loads((self.job / relative).read_text(encoding="utf-8"))

    def _write_json(self, relative, payload):
        (self.job / relative).write_text(json.dumps(payload) + "\n", encoding="utf-8")

    def _gate_five_formal_evidence(self, *, decisions=None, with_transition=True):
        sha = "a" * 64
        if decisions is None:
            decisions = [{
                "variant_id": "version_003", "scene_id": "scene_003",
                "event_type": "product_emphasis", "effect_id": "product.outline",
                "target": {"target_id": "product_001", "target_kind": "product"},
                "source_evidence": {
                    "segment_id": "seg_003", "intent_tags": ["product_reveal"],
                    "fact_refs": ["fact_001"], "timing_segment_id": "seg_003",
                    "evidence_frames": [],
                },
                "start_us": 1_000_000, "end_us": 2_000_000,
                "placement": {
                    "anchor": "top_left", "fallback_anchors": [], "bbox": None,
                },
                "intensity": "medium", "sfx_cue": None,
                "fallback": {"original_effect_id": "product.outline", "reasons": []},
                "execution_status": "selected",
                "safety": {"status": "passed", "issues": []},
                "review_status": "pending",
            }]
        variants, packaging_variants, assignments = [], [], []
        for index in range(1, 6):
            variant_id = f"version_{index:03d}"
            root = self.job / f"renders/variants/{variant_id}"
            (root / "hyperframes").mkdir(parents=True, exist_ok=True)
            for name in ("anchor-cut.mp4", "preview.mp4"):
                (root / name).write_bytes(name.encode())
            media = {
                "path": f"renders/variants/{variant_id}/preview.mp4",
                "sha256": sha, "duration_seconds": 3.0,
                "duration_drift_ms": 0.0, "width": 1080, "height": 1920,
                "has_video": True, "has_audio": True,
                "loudness_lufs": -16.0, "true_peak_db": -2.0,
            }
            anchor = dict(media)
            anchor.update(
                path=f"renders/variants/{variant_id}/anchor-cut.mp4",
                has_audio=False,
            )
            anchor.pop("loudness_lufs")
            anchor.pop("true_peak_db")
            variants.append({
                "variant_id": variant_id, "timeline_sha256": sha,
                "anchor_cut": anchor, "preview": media,
            })
            packaging_variants.append({
                "variant_id": variant_id,
                "timeline_path": f"renders/variants/{variant_id}/timeline.json",
                "timeline_sha256": sha,
                "anchor_cut_path": f"renders/variants/{variant_id}/anchor-cut.mp4",
                "preview_path": f"renders/variants/{variant_id}/preview.mp4",
            })
            assignments.append({
                "variant_id": variant_id, "preset_id": "word_focus",
                "font_id": "Arial", "palette_id": "palette_001",
                "edge_style": "outline", "motion_family": "word_pop",
                "layout_family": "lower_safe", "size_scale": 1.0,
                "selection_reason": f"reason {index}",
            })
        selected_report = variants[2]
        selected_packaging = packaging_variants[2]
        preview_path = self.job / "renders/variants/version_003/hyperframes/preview.mp4"
        preview_path.write_bytes(b"full")
        preview_sha256 = hashlib.sha256(preview_path.read_bytes()).hexdigest()
        selected_report["hyperframes_preview"] = {
            **selected_report["preview"],
            "path": "renders/variants/version_003/hyperframes/preview.mp4",
            "sha256": preview_sha256,
        }
        frame_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        frame_sha256 = hashlib.sha256(frame_bytes).hexdigest()
        transition_decisions, transition_items, transition_observation_items = [], [], []
        for index in range(18):
            opening = index == 0
            visual = index < 5
            anchor_id = "opening_001" if opening else f"cut_{index:03d}"
            transition_id = f"version_003:{anchor_id}"
            source_segment_ids = ["scene_001"] if opening else [
                f"scene_{index:03d}", f"scene_{index + 1:03d}",
            ]
            anchor_us = index * 100_000
            cancelled = index == 17
            state = "selected" if visual else ("cancelled" if cancelled else "hard_cut")
            decision = {
                "transition_id": transition_id, "variant_id": "version_003",
                "event_type": "opening" if opening else "cut", "anchor_id": anchor_id,
                "source_segment_ids": source_segment_ids, "anchor_us": anchor_us,
                "start_us": anchor_us, "end_us": anchor_us + (180_000 if visual else 0),
                "preset_id": "opening.focus_reveal" if opening else (
                    "cut.directional_whip" if visual else "cut.hard"
                ),
                "render_mode": "opening_reveal" if opening else (
                    "dual_shot_blend" if visual else "hard_cut"
                ),
                "direction": "in" if opening else ("right" if visual else "none"),
                "intensity": "light" if opening else ("medium" if visual else "none"),
                "score": {"total": 95 - index, "best": 97 - index}, "seed": 41,
                "state": state,
                "reason": "opening_hook" if opening else (
                    "motion_match" if visual else (
                        "critical_event_cancelled" if cancelled else "hard_cut_best_match"
                    )
                ),
                "fallback_chain": [],
                "sfx_cue": "focus_rise" if opening else (
                    "whoosh_horizontal" if visual else "none"
                ),
                "safety": {
                    "critical_event": cancelled,
                    "occupied_regions": [],
                },
            }
            frames = []
            if visual:
                frames = {}
                for role in ("start", "peak", "end"):
                    relative = (
                        "reviews/gate_05/transitions/version_003/"
                        f"{transition_id}-{role}.png"
                    )
                    path = self.job / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(frame_bytes)
                    frames[role] = {"path": relative, "sha256": frame_sha256}
            evidence_frames = [{
                "role": "first", "path": (
                    frames["start"]["path"] if visual else "reviews/gate_05/targets/opening.png"
                ), "sha256": frame_sha256,
            }] if opening else [{
                "role": role,
                "path": (
                    frames["start" if role == "left" else "end"]["path"]
                    if visual else f"reviews/gate_05/targets/{anchor_id}-{role}.png"
                ),
                "sha256": frame_sha256,
            } for role in ("left", "right")]
            observation = {
                "variant_id": "version_003", "event_type": decision["event_type"],
                "anchor_id": anchor_id, "source_segment_ids": source_segment_ids,
                "anchor_us": anchor_us, "evidence_frames": evidence_frames,
                "visual_relation": {
                    "subject_relation": "same_product", "motion_direction": "right",
                    "motion_speed": "fast", "shot_scale_change": "far_to_near",
                    "brightness_change": "small", "baked_transition": False,
                },
                "semantic_relation": "opening" if opening else "continuation",
                "timing_relation": {"speech_boundary": True, "beat_strength": "medium"},
                "safety": decision["safety"],
                "handles": {"outgoing_tail_us": 500_000, "incoming_head_us": 0},
            }
            transition_decisions.append(decision)
            transition_observation_items.append(observation)
            transition_items.append({
                **{key: decision[key] for key in (
                    "transition_id", "anchor_id", "preset_id", "state", "reason",
                    "score", "seed", "safety", "sfx_cue",
                )},
                "handles": observation["handles"], "frames": frames,
            })
        transition_decision_sha256 = hashlib.sha256(json.dumps(
            transition_decisions, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        transition_observations = {
            "version": "1.0", "observations": transition_observation_items,
        }
        self._write_json(
            "artifacts/07_compose/transition_observations.json", transition_observations,
        )
        transition_observations_sha256 = hashlib.sha256((
            self.job / "artifacts/07_compose/transition_observations.json"
        ).read_bytes()).hexdigest()
        if with_transition:
            selected_report["transition_review"] = {
                "status": "awaiting_content_review",
                "decision_sha256": transition_decision_sha256,
                "items": transition_items,
            }
        verification = {
            "status": "portable_verified",
            "layers": ["caption_motion", "dynamic_packaging"] + (["transition_motion"] if with_transition else []),
            "rendered_layers": ["caption_motion", "dynamic_packaging"] + (["transition_motion"] if with_transition else []),
            "preset": {
                "preset_id": "tiktok_shop_warm_product", "revision": 1,
                "parameters": {"product_source_id": "product_001"},
            },
            "canvas": {"width": 1080, "height": 1920}, "fps": 30,
            "duration_us": 3_000_000,
            "safe_area": {"top": 120, "right": 80, "bottom": 320, "left": 80},
            "keyframe_ms": [0, 1000, 1260],
            "input_sha256": {
                key: sha for key in (
                    "packaging_plan", "timeline", "timings", "word_timings", "catalog",
                    "assignment", "dynamic_catalog", "dynamic_observations",
                    "dynamic_decisions", "transition_catalog", "transition_observations",
                    "transition_decisions", "transition_sources", "asset_manifest",
                    "source_manifest", "visual_style", "base_preview",
                )
            },
            "runtime": {
                "requested_path": "/runtime/hyperframes", "resolved_path": "/runtime/hyperframes",
                "sha256": sha, "version": "0.7.86",
            },
            "artifacts": {
                "index_html_sha256": sha, "design_sha256": sha,
                "caption_overrides_sha256": sha,
            },
            "asset_sha256": {}, "fingerprint_status": "verified",
            "capabilities": {
                "caption_motion": "portable_verified",
                "dynamic_packaging": "portable_verified",
                **({"transition_motion": "portable_verified"} if with_transition else {}),
            },
            "unsupported": [],
            "commands": [{
                "argv": ["/runtime/hyperframes", phase], "returncode": 0,
                "stdout": "", "stderr": "", "phase": phase,
            } for phase in ("lint", "check", "inspect", "render")],
            "keyframe_inspection": {
                "requested_ms": [0, 1000, 1260], "sample_seconds": [0.0, 1.0, 1.26],
                "error_count": 0, "warning_count": 0, "issue_count": 0,
            },
            "render": {
                "path": "preview.mp4", "sha256": preview_sha256,
                "duration_seconds": 3.0, "duration_drift_ms": 0.0,
                "width": 1080, "height": 1920, "has_video": True,
                "has_audio": True, "loudness_lufs": -16.0, "true_peak_db": -2.0,
            },
        }
        if with_transition:
            verification["input_sha256"]["transition_decisions"] = transition_decision_sha256
            verification["input_sha256"]["transition_observations"] = transition_observations_sha256
        else:
            for key in tuple(verification["input_sha256"]):
                if key.startswith("transition_"):
                    verification["input_sha256"].pop(key)
        verification_path = self.job / "renders/variants/version_003/hyperframes/verification.json"
        self._write_json(
            "renders/variants/version_003/hyperframes/verification.json", verification,
        )
        verification_sha256 = hashlib.sha256(verification_path.read_bytes()).hexdigest()
        selected_report["hyperframes_verification"] = {
            "path": "renders/variants/version_003/hyperframes/verification.json",
            "sha256": verification_sha256,
        }
        selected_packaging["hyperframes"] = {
            "status": "portable_verified",
            "preview_path": "renders/variants/version_003/hyperframes/preview.mp4",
            "preview_sha256": preview_sha256,
            "verification_path": "renders/variants/version_003/hyperframes/verification.json",
            "verification_sha256": verification_sha256,
        }
        packaging = {
            "schema_version": "1.0.0", "artifact_id": "packaging",
            "job_id": "job_001", "revision": 1,
            "generated_at": "2026-08-13T00:00:00Z",
            "produced_by": {
                "stage": "07_compose", "module": "tiktok-smart-remixer",
                "version": "2.0.0",
            },
            "input_refs": [
                {"ref_type": "artifact", "ref_id": value, "revision": 1}
                for value in ("edit_decisions", "assets", "timings", "script")
            ],
            "extensions": {}, "version": "1.0", "run_id": "run_001",
            "selected_variant_id": "version_003",
            "packaging_plan_sha256": sha, "source_batch_sha256": sha,
            "template_sha256": sha, "style_sha256": sha,
            "preset": {
                "preset_id": "tiktok_shop_warm_product", "revision": 1,
                "parameters": {"product_source_id": "product_001"},
            },
            "visual_style": {"preset_id": "shampoo_warm_botanical", "revision": 1},
            "preview_mp4_capcut_main_track": False,
            "caption_motion": {
                "track_id": "caption_motion", "source_asset_id": "captions_001",
                "state": "portable_verified", "catalog_id": "tiktok_caption_minimal_v1",
                "catalog_sha256": sha,
                "word_timings_path": "artifacts/05_assets_audio/word_timings.json",
                "word_timings_sha256": sha, "seed": 41,
                "assignments": assignments,
            },
            "dynamic_packaging": {
                "track_id": "dynamic_packaging", "state": "portable_verified",
                "mode": "structured_v1", "catalog_id": "tiktok_dynamic_packaging_v1",
                "catalog_sha256": sha,
                "observations_path": "artifacts/07_compose/dynamic_packaging_observations.json",
                "observations_sha256": sha, "seed": 41,
                "decisions": decisions,
            },
            "transition_motion": {
                "track_id": "transition_motion", "state": "portable_verified",
                "mode": "structured_v1", "catalog_id": "tiktok_transition_motion_v1",
                "catalog_sha256": sha,
                "observations_path": "artifacts/07_compose/transition_observations.json",
                "observations_sha256": transition_observations_sha256, "seed": 41,
                "decisions": transition_decisions,
            },
            "variants": packaging_variants,
        }
        if not with_transition:
            packaging.pop("transition_motion")
        report = {
            "schema_version": "1.0.0", "artifact_id": "render_report",
            "job_id": "job_001", "revision": 1,
            "generated_at": "2026-08-13T00:00:01Z",
            "produced_by": {
                "stage": "07_compose", "module": "tiktok-smart-remixer",
                "version": "2.0.0",
            },
            "input_refs": [{
                "ref_type": "artifact", "ref_id": "packaging", "revision": 1,
            }],
            "extensions": {}, "version": "1.0", "run_id": "run_001",
            "status": "awaiting_content_review",
            "qa": {
                "contract": {"status": "passed"}, "media": {"status": "passed"},
                "timeline": {"status": "passed"},
                "content": {"status": "awaiting_gate_05"},
            },
            "variants": variants,
        }
        self._write_json("artifacts/07_compose/packaging.json", packaging)
        self._write_json("artifacts/07_compose/render_report.json", report)
        return packaging, report

    def _gate_five_sfx_evidence(self):
        packaging, report = self._gate_five_formal_evidence()
        catalog = load_sfx_catalog()
        asset = next(
            item for item in catalog["assets"]
            if item["asset_id"] == "sfx_ui_bright_chime_0547"
        )
        selected_id = packaging["selected_variant_id"]
        selected_packaging = next(
            item for item in packaging["variants"] if item["variant_id"] == selected_id
        )
        selected_report = next(
            item for item in report["variants"] if item["variant_id"] == selected_id
        )
        timeline = self.job / selected_packaging["timeline_path"]
        timeline.write_bytes(b"timeline")
        selected_packaging["timeline_sha256"] = hashlib.sha256(timeline.read_bytes()).hexdigest()
        selected_report["timeline_sha256"] = selected_packaging["timeline_sha256"]
        baseline = self.job / selected_report["preview"]["path"]
        selected_report["preview"]["sha256"] = hashlib.sha256(baseline.read_bytes()).hexdigest()
        voice = self.job / "artifacts/05_assets_audio/assets/voice.wav"
        voice.parent.mkdir(parents=True, exist_ok=True)
        voice.write_bytes(b"voice")
        voice_sha256 = hashlib.sha256(voice.read_bytes()).hexdigest()
        self._write_json("artifacts/05_assets_audio/asset_manifest.json", {
            "assets": [{
                "asset_id": "voice_001", "kind": "voice",
                "file": voice.relative_to(self.job).as_posix(),
                "size_bytes": voice.stat().st_size, "sha256": voice_sha256,
            }],
        })
        stem = self.job / f"renders/variants/{selected_id}/sfx-stem.wav"
        sfx_preview = self.job / f"renders/variants/{selected_id}/sfx-preview.mp4"
        stem.write_bytes(b"stem")
        sfx_preview.write_bytes(b"sfx preview")
        stem_sha256 = hashlib.sha256(stem.read_bytes()).hexdigest()
        preview_sha256 = hashlib.sha256(sfx_preview.read_bytes()).hexdigest()
        selected_report["sfx_stem"] = {
            "path": stem.relative_to(self.job).as_posix(), "status": "rendered",
            "sha256": stem_sha256, "duration_seconds": 3.0,
            "duration_drift_ms": 0.0, "sample_rate": 48000, "channels": 2,
            "loudness_lufs": -24.0, "true_peak_db": -10.0,
        }
        selected_report["sfx_preview"] = {
            **selected_report["preview"], "path": sfx_preview.relative_to(self.job).as_posix(),
            "sha256": preview_sha256, "loudness_lufs": -15.8, "true_peak_db": -2.2,
        }
        decision = {
            "decision_id": "sfx_1234567890abcdef", "variant_id": selected_id,
            "scene_id": "scene_003", "event_source": "creative_intent",
            "event_ref": "creative:version_003:scene_003", "cue_id": "product_reveal_chime",
            "at_us": 100_000, "asset_id": asset["asset_id"],
            "asset_sha256": asset["sha256"], "source_start_us": 0,
            "duration_us": 1_071_000, "gain_db": -14.0,
            "fade_in_us": 20_000, "fade_out_us": 20_000, "priority": 1,
            "state": "selected", "reason": "exact_cue_match",
            "license_status": "commercial_use_confirmed", "review_status": "pending",
        }
        packaging["sfx_packaging"] = {
            "track_id": "sfx_packaging", "state": "pending_verification",
            "mode": "structured_v1", "catalog_id": catalog["catalog_id"],
            "catalog_sha256": hashlib.sha256(SFX_CATALOG_PATH.read_bytes()).hexdigest(),
            "seed": 41,
            "constraints": {
                "min_spacing_us": 750_000, "max_per_scene": 1,
                "max_per_video": 5, "max_asset_reuse": 2, "voice_first": True,
            },
            "decisions": [decision],
        }
        raw_asset = self.job / f"artifacts/07_compose/sfx-assets/{asset['asset_id']}.mp3"
        raw_asset.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SFX_CATALOG_PATH.parent / asset["file"], raw_asset)
        report["sfx_evidence"] = {
            "status": "awaiting_content_review", "selected_variant_id": selected_id,
            "catalog_sha256": packaging["sfx_packaging"]["catalog_sha256"],
            "decisions_sha256": sfx_decisions_sha256([decision]),
            "timeline_sha256": selected_packaging["timeline_sha256"],
            "voice_sha256": voice_sha256, "music_sha256": None,
            "baseline_preview_sha256": selected_report["preview"]["sha256"],
            "selected_event_count": 1, "stem_sha256": stem_sha256,
            "sfx_preview_sha256": preview_sha256,
        }
        self._write_json("artifacts/07_compose/packaging.json", packaging)
        self._write_json("artifacts/07_compose/render_report.json", report)
        return packaging, report, raw_asset

    def _checkpoint(self, *, output_path="artifacts/01_research/result.json", status="awaiting_approval"):
        output = self.job / output_path
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.suffix.lower() == ".json":
            output.write_text('{"version":"1","duration":0,"segments":[]}\n', encoding="utf-8")
        else:
            output.write_bytes(base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
            ))
        report = self.job / "reviews/gate_01/validation.json"
        digest = hashlib.sha256(output.read_bytes()).hexdigest()
        evidence = {"path": output_path, "sha256": digest}
        if output.suffix.lower() == ".json":
            schema = self.job / "schemas/timings.schema.json"
            evidence.update({"schema_path": "schemas/timings.schema.json",
                             "schema_sha256": hashlib.sha256(schema.read_bytes()).hexdigest(),
                             "media": "not_applicable"})
        else:
            evidence["media"] = "passed"
        report.write_text(json.dumps({"stage_id": "01_research", "outputs": [evidence]}), encoding="utf-8")
        payload = {
            "schema_version": "1.0.0", "checkpoint_id": "checkpoint_01_research",
            "job_id": "job_001", "stage_id": "01_research", "revision": 1, "status": status,
            "started_at": "2026-08-03T00:00:00Z", "finished_at": "2026-08-03T00:00:01Z",
            "input_fingerprint": "sha256:" + "1" * 64, "inputs": [],
            "outputs": [{"artifact_id": "result", "revision": 1, "path": output_path, "sha256": digest}],
            "validation": {"status": "passed", "report_path": "reviews/gate_01/validation.json",
                           "report_sha256": hashlib.sha256(report.read_bytes()).hexdigest()},
            "error_ref": None,
        }
        write_checkpoint(self.job, payload)
        return payload

    def _write_v3_gate_one(self, **shot_changes):
        common = {
            "schema_version": "1.0.0", "job_id": "job_001", "revision": 1,
            "generated_at": "2026-08-11T09:52:00Z",
            "produced_by": {
                "stage": "01_research", "module": "tiktok-material-standardizer",
                "version": "3.0.0",
            },
            "input_refs": [{"ref_type": "source", "ref_id": "s"}],
            "extensions": {}, "version": "3.0",
        }
        assets = {
            **common, "artifact_id": "asset_classification",
            "assets": [{
                "source_id": "s", "source_file": "使用场景/涂膝盖/demo.mov",
                "source_sha256": "0" * 64, "media_type": "video/quicktime",
                "primary_context": "usage_scene",
                "context_proportions": [
                    {"context": "usage_scene", "share": 0.85},
                    {"context": "product_display", "share": 0.15},
                ],
                "primary_subcategory": "apply_knee", "secondary_subcategories": [],
                "logical_directory": "使用场景/涂膝盖",
                "classification_confidence": 0.92,
                "classification_source": "visual_evidence",
                "visible_evidence": ["可见涂抹动作占主导"], "review_required": False,
            }],
        }
        shots = []
        for index, (start_us, end_us, identity, action) in enumerate((
            (0, 5_000_000, "other", "apply_start"),
            (5_000_000, 10_000_000, "target", "spread"),
        ), 1):
            shot_id = f"candidate_{index:016x}"
            evidence_dir = self.job / f"reviews/gate_01/materials/{shot_id}"
            evidence_dir.mkdir(parents=True, exist_ok=True)
            for name in ("start.jpg", "middle.jpg", "end.jpg", "preview.mp4"):
                (evidence_dir / name).write_bytes(b"evidence")
            shot = {
                "shot_id": shot_id, "decision_key": f"s:{start_us}:{end_us}",
                "source_id": "s", "source_file": "使用场景/涂膝盖/demo.mov",
                "source_range": {"start_us": start_us, "end_us": end_us},
                "contact_sheet": f"reviews/gate_01/materials/{shot_id}/middle.jpg",
                "verification": {
                    "start_frame": f"reviews/gate_01/materials/{shot_id}/start.jpg",
                    "middle_frame": f"reviews/gate_01/materials/{shot_id}/middle.jpg",
                    "end_frame": f"reviews/gate_01/materials/{shot_id}/end.jpg",
                    "short_preview": f"reviews/gate_01/materials/{shot_id}/preview.mp4",
                },
                "product_identity": {
                    "status": identity, "confidence": 0.95,
                    "evidence": ["other bottle visible" if identity == "other" else "target label visible"],
                },
                "brand_readable": identity == "target", "action_phase": action,
                "body_part": "knee", "shot_size": "medium", "occlusion": "none",
                "embedded_text": [], "suitable_tasks": ["Demo"], "confidence": 0.9,
                "risk_labels": ["product_mismatch"] if identity == "other" else [],
                "review_required": identity != "target",
            }
            if index == 2:
                shot.update(shot_changes)
            shots.append(shot)
        shot_manifest = {**common, "artifact_id": "shot_manifest", "shots": shots}
        selections = {
            **common, "artifact_id": "selection", "selections": [{
                "shot_id": shots[0]["shot_id"], "status": "ineligible", "adopted": False,
                "eligible_for_downstream": False,
                "rejection_reasons": ["confirmed_other_product"],
            }, {
                "shot_id": shots[1]["shot_id"], "status": "pending_review", "adopted": False,
                "eligible_for_downstream": False,
                "rejection_reasons": ["pending_gate_1_review"],
            }],
        }
        payloads = {"assets": assets, "shots": shot_manifest, "selections": selections}
        for name, payload in (
            ("asset_classification", assets), ("shot_manifest", shot_manifest),
            ("selection", selections),
        ):
            self._write_json(f"artifacts/01_research/{name}.json", payload)
        return payloads

    def _approved_evidence(self):
        self._checkpoint()
        review = build_review(self.job, "gate_01")
        self._approve_directly(review)
        return review, self.job / "reviews/gate_01/validation.json", self.job / "artifacts/01_research/result.json"

    def _assert_evidence_is_blocking(self):
        self.assertFalse(approval_is_current(self.job, "gate_01"))
        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")
        self.assertIn("验证证据无效：01_research", html)
        self.assertNotIn("01_research</strong> · revision 1 · passed", html)

    def _approve_directly(self, review):
        checkpoint = read_checkpoint(self.job, "01_research")
        checkpoint_path = self.job / "state/checkpoints/01_research.json"
        write_approval(self.job, {
            "schema_version": "1.0.0", "approval_id": "approval_gate_01", "job_id": "job_001",
            "gate_id": "gate_01", "revision": 1, "decision": "approved",
            "decided_by": {"type": "human", "name": "reviewer"},
            "decided_at": "2026-08-03T00:01:00Z", "review_path": "reviews/gate_01/index.html",
            "review_sha256": hashlib.sha256(review.read_bytes()).hexdigest(),
            "checkpoint_refs": [{"checkpoint_id": checkpoint["checkpoint_id"],
                                 "revision": checkpoint["revision"],
                                 "sha256": hashlib.sha256(checkpoint_path.read_bytes()).hexdigest()}],
            "constraints": [], "comment": "approved",
        })

    def _research_runner(self, report_relative="reviews/gate_01/validation.json"):
        output = self.job / "artifacts/01_research/result.json"
        report = self.job / report_relative
        report.parent.mkdir(parents=True, exist_ok=True)

        def runner(job_dir):
            output.write_text('{"version":"1","duration":0,"segments":[]}\n', encoding="utf-8")
            evidence = {"stage_id": "01_research", "outputs": [{
                "path": "artifacts/01_research/result.json",
                "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "schema_path": "schemas/timings.schema.json",
                "schema_sha256": hashlib.sha256((self.job / "schemas/timings.schema.json").read_bytes()).hexdigest(),
                "media": "not_applicable",
            }]}
            report.write_text(json.dumps(evidence), encoding="utf-8")
            return {
                "status": "completed", "outputs": [{"artifact_id": "result", "revision": 1,
                    "path": "artifacts/01_research/result.json", "sha256": hashlib.sha256(output.read_bytes()).hexdigest()}],
                "validation": {"status": "passed", "report_path": report_relative,
                    "report_sha256": hashlib.sha256(report.read_bytes()).hexdigest()},
            }
        return runner

    def test_review_contains_navigation_three_columns_anomalies_and_normal_evidence(self):
        self._checkpoint()
        record_error(self.job, {
            "schema_version": "1.0.0", "error_id": "error_01", "job_id": "job_001",
            "stage_id": "01_research", "occurred_at": "2026-08-03T00:00:02Z",
            "command": ["workflow", "01_research"], "exit_code": 1,
            "stdout_path": "state/errors/error_01.stdout.log",
            "stderr_path": "state/errors/error_01.stderr.log", "screenshot_paths": [],
            "diagnosis": "input mismatch", "retry_of": None,
        }, stderr="private stack")

        path = build_review(self.job, "gate_01")
        html = path.read_text(encoding="utf-8")

        for gate in range(1, 7):
            self.assertIn(f"Gate {gate}", html)
        self.assertIn('class="evidence"', html)
        self.assertIn('class="issues"', html)
        self.assertIn('data-filter="risk"', html)
        self.assertIn("error_01 · 01_research", html)
        self.assertIn("result.json", html)
        self.assertNotIn("private stack", html)
        self.assertNotIn("fetch(", html)

    def test_hyperframes_failure_bundle_is_not_counted_as_a_second_workflow_error(self):
        self._checkpoint()
        record_error(self.job, {
            "schema_version": "1.0.0", "error_id": "error_01", "job_id": "job_001",
            "stage_id": "01_research", "occurred_at": "2026-08-03T00:00:02Z",
            "command": ["workflow", "01_research"], "exit_code": 1,
            "stdout_path": "state/errors/error_01.stdout.log",
            "stderr_path": "state/errors/error_01.stderr.log", "screenshot_paths": [],
            "diagnosis": "hyperframes_failure_bundle:state/errors/error_01.hyperframes.json",
            "retry_of": None,
        })
        self._write_json("state/errors/error_01.hyperframes.json", {
            "status": "failed", "failed_phase": "inspect", "commands": [],
        })

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        self.assertEqual(html.count("error_01 · 01_research"), 1)
        self.assertNotIn("错误记录归属异常", html)

    def test_successful_later_checkpoint_hides_resolved_historical_error(self):
        self._checkpoint()
        record_error(self.job, {
            "schema_version": "1.0.0", "error_id": "error_01", "job_id": "job_001",
            "stage_id": "01_research", "occurred_at": "2026-08-03T00:00:00Z",
            "command": ["workflow", "01_research"], "exit_code": 1,
            "stdout_path": "state/errors/error_01.stdout.log",
            "stderr_path": "state/errors/error_01.stderr.log", "screenshot_paths": [],
            "diagnosis": "resolved by retry", "retry_of": None,
        })

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        self.assertNotIn("error_01 · 01_research", html)

    def test_review_escapes_dynamic_text_and_hides_absolute_source_paths(self):
        self._checkpoint(output_path="artifacts/01_research/<clip>&.json")
        record_error(self.job, {
            "schema_version": "1.0.0", "error_id": "error_02", "job_id": "job_001",
            "stage_id": "01_research", "occurred_at": "2026-08-03T00:00:02Z",
            "command": [], "exit_code": 1, "stdout_path": "state/errors/error_02.stdout.log",
            "stderr_path": "state/errors/error_02.stderr.log", "screenshot_paths": [],
            "diagnosis": '<script>alert("x")</script>', "retry_of": None,
        })

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        self.assertIn("&lt;clip&gt;&amp;.json", html)
        self.assertNotIn("alert", html)
        self.assertNotIn('<script>alert("x")</script>', html)
        self.assertNotIn(str((self.job / "inputs/source.bin").resolve()), html)

    def test_review_is_deterministic_and_updates_unified_entry(self):
        self._checkpoint()
        first = build_review(self.job, "gate_01")
        first_bytes = first.read_bytes()
        first_hash = review_sha256(first)
        second = build_review(self.job, "gate_01")

        self.assertEqual(second, (self.job / "reviews/gate_01/index.html").resolve())
        self.assertEqual(second.read_bytes(), first_bytes)
        self.assertEqual(review_sha256(second), first_hash)
        self.assertTrue((self.job / "reviews/index.html").is_file())
        self.assertIn("Gate 1", (self.job / "reviews/index.html").read_text(encoding="utf-8"))

    def test_gate_six_blocked_page_shows_zero_evidence_and_unlock_steps(self):
        self._write_json("reviews/gate_06/preflight.json", {
            "version": "1.0", "gate_id": "gate_06", "status": "blocked",
            "handoff_sha256": "a" * 64, "checks": ["six_core_tracks"],
            "screenshots": [], "gui_evidence": [],
            "blocker": "screen_locked: Computer Use host reported a locked Mac",
        })

        html = build_review(self.job, "gate_06").read_text(encoding="utf-8")

        for text in ("Gate 6 已阻塞", "screen_locked", "草稿 0", "截图 0", "GUI 证据 0"):
            self.assertIn(text, html)
        for step in ("解锁 Mac", "编译 5 个 CapCut 草稿", "分别开关字幕与动态包装", "保存、关闭、重开并回读", "生成截图并停在人工 Gate 6"):
            self.assertIn(step, html)
        self.assertNotIn("awaiting_approval", html)
        self.assertNotIn("verified_native", html)

    def test_gate_six_rendered_delivery_is_reviewable_without_capcut(self):
        final_video = self.job / "renders/final.mp4"
        final_video.parent.mkdir(parents=True, exist_ok=True)
        final_video.write_bytes(b"video")
        self._write_json("artifacts/08_capcut/delivery.json", {
            "version": "1.0", "mode": "rendered_minimal", "status": "awaiting_gate_06",
            "selected_variant_id": "version_003",
            "final_video": {"path": "renders/final.mp4", "sha256": "a" * 64},
            "music": {"mode": "licensed_bgm", "status": "licensed", "asset_id": "music_001"},
            "native_editor": {"required": False, "status": "not_run"},
        })

        html = build_review(self.job, "gate_06").read_text(encoding="utf-8")

        for text in ("最小成片交付", "version_003", "已授权 BGM", "未做 CapCut 原生回读"):
            self.assertIn(text, html)
        self.assertIn('src="../../renders/final.mp4"', html)

    def _gate_six_handoff(self, deterministic_status="passed"):
        variants = [
            {
                "variant_id": f"version_{index:03d}",
                "draft_path": f"drafts/version_{index:03d}",
                "draft_sha256": f"{index:x}" * 64,
                "spec_sha256": f"{index:x}" * 64,
                "check_sha256": f"{index:x}" * 64,
                "transition_motion": {
                    "native_verification_status": "not_verified_native",
                },
            }
            for index in range(1, 6)
        ]
        self._write_json("artifacts/08_capcut/handoff.json", {
            "variants": variants,
            "verification": {
                "deterministic_status": deterministic_status,
                "gui_sample_status": "deferred",
                "sample_variant_id": "version_003",
            },
        })
        self._write_json("reviews/gate_06/preflight.json", {
            "version": "1.0", "gate_id": "gate_06", "status": "deferred",
            "handoff_sha256": "a" * 64, "checks": ["six_core_tracks"],
            "sample_variant_id": "version_003", "screenshots": [], "gui_evidence": [],
            "gui_error": "computer_use_worker_timeout:preflight",
            "gui_error_ref": None,
            "blocker": "computer_use_window_channel_unavailable",
        })

    def test_gate_six_deferred_gui_shows_wave_five_can_continue_and_raw_error(self):
        self._gate_six_handoff()

        html = build_review(self.job, "gate_06").read_text(encoding="utf-8")

        for text in (
            "5/5 确定性草稿哈希已验证",
            "GUI 抽查待补",
            "可进入 Wave 5（GUI 抽查待补）",
            "computer_use_worker_timeout:preflight",
            "version_003",
            "仅现有 6 条逻辑轨 / 7 条物理轨可审",
            "转场原生映射未验证",
            "不在本次原生 Gate 6 批准范围",
        ):
            self.assertIn(text, html)
        self.assertNotIn("必须 5 套 GUI 证据", html)
        self.assertNotIn("完整原生转场已通过", html)

    def test_gate_six_blocked_deterministic_verification_cannot_continue(self):
        self._gate_six_handoff("blocked")

        html = build_review(self.job, "gate_06").read_text(encoding="utf-8")

        self.assertIn("确定性草稿哈希未通过", html)
        self.assertIn("不可进入 Wave 5", html)
        self.assertNotIn("可进入 Wave 5（GUI 抽查待补）", html)

    def test_approval_becomes_invalid_when_review_or_checkpoint_changes(self):
        self._checkpoint()
        review = build_review(self.job, "gate_01")
        self._approve_directly(review)
        self.assertTrue(approval_is_current(self.job, "gate_01"))

        original = review.read_text(encoding="utf-8")
        review.write_text(original + "changed", encoding="utf-8")
        self.assertFalse(approval_is_current(self.job, "gate_01"))
        review.write_text(original, encoding="utf-8")
        checkpoint = read_checkpoint(self.job, "01_research")
        checkpoint["revision"] = 2
        write_checkpoint(self.job, checkpoint)
        self.assertFalse(approval_is_current(self.job, "gate_01"))

    def test_missing_validation_report_blocks_page_and_approval(self):
        _, report, _ = self._approved_evidence()
        report.unlink()
        self._assert_evidence_is_blocking()

    def test_tampered_validation_report_blocks_page_and_approval(self):
        _, report, _ = self._approved_evidence()
        report.write_text('{"tampered":true}', encoding="utf-8")
        self._assert_evidence_is_blocking()

    def test_missing_output_blocks_page_and_approval(self):
        _, _, output = self._approved_evidence()
        output.unlink()
        self._assert_evidence_is_blocking()

    def test_tampered_output_blocks_page_and_approval(self):
        _, _, output = self._approved_evidence()
        output.write_text("tampered", encoding="utf-8")
        self._assert_evidence_is_blocking()

    def test_unified_entry_shows_approval_without_changing_bound_snapshot(self):
        self._checkpoint()
        review = build_review(self.job, "gate_01")
        self._approve_directly(review)
        bound_hash = review_sha256(review)

        build_review(self.job, "gate_01")

        self.assertEqual(review_sha256(review), bound_hash)
        self.assertTrue(approval_is_current(self.job, "gate_01"))
        self.assertIn("已批准", (self.job / "reviews/index.html").read_text(encoding="utf-8"))

    def test_corrupt_approval_is_a_fail_safe_risk(self):
        self._checkpoint()
        (self.job / "state/approvals/gate_01.json").write_text("{broken", encoding="utf-8")

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        self.assertIn("Approval 损坏", html)

    def test_semantically_corrupt_approvals_fail_safe(self):
        self._checkpoint()
        review = build_review(self.job, "gate_01")
        self._approve_directly(review)
        original = self._read_json("state/approvals/gate_01.json")
        mutations = {
            "refs_non_list": lambda item: item.update(checkpoint_refs="bad"),
            "refs_empty": lambda item: item.update(checkpoint_refs=[]),
            "ref_non_dict": lambda item: item.update(checkpoint_refs=["bad"]),
            "ref_missing": lambda item: item.update(checkpoint_refs=[{}]),
            "ref_revision_zero": lambda item: item["checkpoint_refs"][0].update(revision=0),
            "ref_illegal_id": lambda item: item["checkpoint_refs"][0].update(checkpoint_id="<bad>"),
            "approval_revision_zero": lambda item: item.update(revision=0),
            "approval_illegal_id": lambda item: item.update(approval_id="<bad>"),
            "approval_wrong_id": lambda item: item.update(approval_id="approval_other"),
            "decided_by": lambda item: item.update(decided_by={}),
            "review_hash": lambda item: item.update(review_sha256="bad"),
            "review_path": lambda item: item.update(review_path="../outside.html"),
            "schema_version": lambda item: item.update(schema_version="2.0.0"),
            "foreign_job": lambda item: item.update(job_id="foreign_job"),
            "foreign_gate": lambda item: item.update(gate_id="gate_02"),
            "root_extra": lambda item: item.update(extra=True),
            "ref_extra": lambda item: item["checkpoint_refs"][0].update(extra=True),
            "decided_at_none": lambda item: item.update(decided_at=None),
            "decided_at_invalid": lambda item: item.update(decided_at="not-a-date"),
            "decided_at_naive": lambda item: item.update(decided_at="2026-08-03T00:01:00"),
            "constraints_object": lambda item: item.update(constraints={}),
            "constraints_non_string": lambda item: item.update(constraints=["allowed", 1]),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                payload = json.loads(json.dumps(original))
                mutate(payload)
                self._write_json("state/approvals/gate_01.json", payload)
                self.assertFalse(approval_is_current(self.job, "gate_01"))
                html = build_review(self.job, "gate_01").read_text(encoding="utf-8")
                self.assertIn("Approval 损坏：gate_01", html)

    def test_foreign_error_never_renders_diagnosis_or_secrets(self):
        self._checkpoint()
        self._write_json("state/errors/error_foreign.json", {
            "error_id": "foreign_error", "job_id": "foreign_job", "stage_id": "01_research",
            "diagnosis": "/home/alice/secret token=SECRET Traceback",
        })

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        self.assertIn("错误记录归属异常", html)
        self.assertNotIn("/home/", html)
        self.assertNotIn("SECRET", html)
        self.assertNotIn("Traceback", html)

    def test_build_is_read_only_outside_reviews(self):
        self._checkpoint()
        before = {path.relative_to(self.job): path.read_bytes() for path in (self.job / "state").rglob("*") if path.is_file()}
        build_review(self.job, "gate_01")
        after = {path.relative_to(self.job): path.read_bytes() for path in (self.job / "state").rglob("*") if path.is_file()}
        self.assertEqual(after, before)

    def test_unsafe_gate_and_job_id_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "invalid gate"):
            build_review(self.job, "../gate_01")
        job = self._read_json("job.json")
        job["job_id"] = "<unsafe>"
        self._write_json("job.json", job)
        with self.assertRaisesRegex(ValueError, "invalid job"):
            build_review(self.job, "gate_01")

    def test_review_symlink_escape_is_rejected_before_any_external_write(self):
        outside = Path(self.temporary.name) / "outside_reviews"
        outside.mkdir()
        shutil.rmtree(self.job / "reviews")
        (self.job / "reviews").symlink_to(outside, target_is_directory=True)

        with self.assertRaisesRegex(ValueError, "invalid review path"):
            build_review(self.job, "gate_01")

        self.assertEqual(list(outside.iterdir()), [])

    def test_gate_symlink_escape_is_rejected_before_root_write(self):
        outside = Path(self.temporary.name) / "outside_gate"
        outside.mkdir()
        shutil.rmtree(self.job / "reviews/gate_01")
        (self.job / "reviews/gate_01").symlink_to(outside, target_is_directory=True)

        with self.assertRaisesRegex(ValueError, "invalid review path"):
            build_review(self.job, "gate_01")

        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((self.job / "reviews/index.html").exists())

    def test_error_directory_symlink_is_rejected_before_review_write(self):
        outside = Path(self.temporary.name) / "outside_errors"
        outside.mkdir()
        self._write_json("state/errors/local.json", {"error_id": "outside"})
        shutil.move(self.job / "state/errors/local.json", outside / "local.json")
        (self.job / "state/errors").rmdir()
        (self.job / "state/errors").symlink_to(outside, target_is_directory=True)

        with self.assertRaisesRegex(ValueError, "invalid review path"):
            build_review(self.job, "gate_01")

        self.assertFalse((self.job / "reviews/index.html").exists())

    def test_single_error_file_symlink_is_rejected_without_rendering_external_content(self):
        outside = Path(self.temporary.name) / "external_error.json"
        outside.write_text(json.dumps({
            "error_id": "outside_error", "job_id": "job_001", "stage_id": "01_research",
            "diagnosis": "SECRET",
        }), encoding="utf-8")
        (self.job / "state/errors/error_linked.json").symlink_to(outside)

        with self.assertRaisesRegex(ValueError, "invalid review path"):
            build_review(self.job, "gate_01")

        self.assertFalse((self.job / "reviews/index.html").exists())

    def test_corrupt_checkpoint_is_rendered_as_bounded_risk(self):
        checkpoint = self.job / "state/checkpoints/01_research.json"
        checkpoint.write_text("{broken", encoding="utf-8")
        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")
        self.assertIn("Checkpoint 损坏", html)
        self.assertLess(len(html), 40_000)

    def test_missing_and_corrupt_inputs_are_bounded_gate_risks(self):
        (self.job / "inputs/manifest.json").unlink()
        (self.job / "inputs/references.json").write_text("{broken", encoding="utf-8")

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        self.assertIn("输入缺失：inputs/manifest.json", html)
        self.assertIn("输入损坏：inputs/references.json", html)
        self.assertLess(len(html), 40_000)

    def test_media_uses_job_local_lazy_url(self):
        self._checkpoint(output_path="artifacts/01_research/preview.png")
        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")
        self.assertIn('src="../../artifacts/01_research/preview.png"', html)
        self.assertIn('loading="lazy"', html)

    def test_gate_five_shows_current_vs_packaged_visual_comparison(self):
        self._gate_five_formal_evidence()

        html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

        self.assertIn("当前版 vs 动态包装版", html)
        self.assertIn("version_003 · 当前版", html)
        self.assertIn("version_003 · 包装版", html)
        self.assertIn("version_002 · 粗剪候选", html)
        self.assertIn("未选中，不执行完整包装", html)
        self.assertIn("../../renders/variants/version_003/hyperframes/preview.mp4", html)

    def test_gate_five_shows_every_caption_style_and_safety_result(self):
        presets = (
            ("word_focus", "Arial Black", "outline", "word_pop", "lower_safe"),
            ("stable_phrase_highlight", "Arial", "underline", "phrase_sweep", "lower_safe"),
            ("full_sentence", "Noto Sans CJK SC", "shadow", "sentence_fade", "lower_safe"),
            ("split_hook_body", "Arial Black", "outline", "hook_body_stagger", "center_safe"),
            ("semantic_keyword", "Arial", "underline", "keyword_pulse", "top_safe"),
        )
        packaging, report = self._gate_five_formal_evidence()
        assignments = []
        for index, (preset, font, edge, motion, layout) in enumerate(presets, 1):
            variant_id = f"version_{index:03d}"
            root = self.job / f"renders/variants/{variant_id}"
            (root / "hyperframes/caption-preview.mp4").write_bytes(b"caption")
            (root / "hyperframes/caption-verification.json").write_text("{}\n")
            assignments.append({
                "variant_id": variant_id, "preset_id": preset, "font_id": font,
                "palette_id": "palette_001", "edge_style": edge,
                "motion_family": motion, "layout_family": layout,
                "size_scale": 1.0, "selection_reason": f"reason {index}",
            })
            variant = report["variants"][index - 1]
            variant["caption_preview"] = {
                **variant["preview"],
                "path": f"renders/variants/{variant_id}/hyperframes/caption-preview.mp4",
            }
            variant["caption_verification"] = {
                "path": f"renders/variants/{variant_id}/hyperframes/caption-verification.json",
                "sha256": "a" * 64,
            }
            variant["caption_safety"] = {
                    "status": "manual_review_required", "sync_status": "passed",
                    "size_status": "passed", "safe_area_status": "manual_review_required",
                    "selected_layout": layout, "size_scale": 1.0,
                    "recommended_layout": None, "recommended_size_scale": None,
                    "issues": ["missing_occupied_regions:person,product"],
                    "resolution_steps": [f"try_layout:{layout}"],
                }
        packaging["caption_motion"]["assignments"] = assignments
        (self.job / "artifacts/05_assets_audio").mkdir(parents=True)
        self._write_json("artifacts/05_assets_audio/timings.json", {"segments": [{
            "segment_id": "seg_001", "role": "Hook", "text": "Dry hair?",
            "start_us": 0, "end_us": 800000,
        }]})
        self._write_json("artifacts/05_assets_audio/word_timings.json", {"words": [
            {"word_index": 0, "segment_id": "seg_001", "text": "Dry", "start_us": 0, "end_us": 300000, "confidence": 0.9},
            {"word_index": 1, "segment_id": "seg_001", "text": "hair?", "start_us": 350000, "end_us": 750000, "confidence": 0.9},
        ]})
        self._write_json("templates/visual-style.json", {
            "parameters": {"safe_area": {"top": 120, "right": 80, "bottom": 320, "left": 80}},
        })

        report["variants"][0]["caption_safety"].update(
            status="failed", safe_area_status="failed", issues=["occupied_collision"],
        )
        self._write_json("artifacts/07_compose/packaging.json", packaging)
        self._write_json("artifacts/07_compose/render_report.json", report)
        with patch("tiktok_remix.caption_motion.check_caption_safety", side_effect=AssertionError("must use persisted evidence")):
            html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

        for value in ("逐词聚焦", "稳定短句高亮", "完整句稳读", "上下分层", "语义关键词强化"):
            self.assertIn(value, html)
        for value in ("字幕同步", "字号范围", "主体与安全区", "需要人工复核", "reason 5"):
            self.assertIn(value, html)
        self.assertEqual(html.count("· 字幕版"), 5)
        self.assertIn("version_003 · 完整包装版", html)
        self.assertIn("碰撞失败", html)
        self.assertNotIn("自动批准", html)

        for variant in report["variants"]:
            variant.pop("caption_safety")
        self._write_json("artifacts/07_compose/render_report.json", report)
        with patch("tiktok_remix.caption_motion.check_caption_safety", side_effect=AssertionError("must not recompute")):
            missing = build_review(self.job, "gate_05").read_text(encoding="utf-8")
        self.assertIn("正式证据身份不一致", missing)

    def test_gate_five_shows_sfx_ab_players_and_event_listening_details(self):
        self._gate_five_sfx_evidence()

        html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

        for text in (
            "音效 A/B 听审", "无音效基线", "音效包装版", "逐事件试听",
            "product_reveal_chime", "sfx_ui_bright_chime_0547", "0.10s",
            "-14.0 dB", "exact_cue_match", "commercial_use_confirmed",
            "pending", "manual_review_required", "自动媒体 QA", "人工听审",
            "同步准确", "口播清楚", "音量自然", "错误情绪", "合规误导",
        ):
            self.assertIn(text, html)
        self.assertIn("<audio controls", html)
        self.assertIn("sfx-preview.mp4#t=0.100000", html)
        self.assertNotIn("自动批准", html)

    def test_gate_five_shows_valid_no_selected_sfx_without_tamper_warning(self):
        packaging, report, _ = self._gate_five_sfx_evidence()
        decision = packaging["sfx_packaging"]["decisions"][0]
        decision.update(
            state="suppressed", reason="scene_limit", asset_id=None,
            asset_sha256=None, duration_us=0, gain_db=0.0,
            fade_in_us=0, fade_out_us=0, license_status="not_applicable",
        )
        selected_id = packaging["selected_variant_id"]
        selected_report = next(
            item for item in report["variants"] if item["variant_id"] == selected_id
        )
        selected_report.pop("sfx_stem")
        selected_report.pop("sfx_preview")
        report["sfx_evidence"].update(
            status="no_selected_events", selected_event_count=0,
            decisions_sha256=sfx_decisions_sha256([decision]),
            stem_sha256=None, sfx_preview_sha256=None,
        )
        self._write_json("artifacts/07_compose/packaging.json", packaging)
        self._write_json("artifacts/07_compose/render_report.json", report)

        html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

        self.assertIn("无选中音效", html)
        self.assertIn("无 A/B 成片", html)
        self.assertIn("preview.mp4", html)
        self.assertNotIn("SFX 证据缺失或篡改", html)

    def test_gate_five_sfx_tampering_fails_closed(self):
        cases = ("catalog", "event_hash", "stem", "raw_asset")
        for case in cases:
            with self.subTest(case=case):
                packaging, report, raw_asset = self._gate_five_sfx_evidence()
                if case == "catalog":
                    packaging["sfx_packaging"]["catalog_sha256"] = "0" * 64
                    self._write_json("artifacts/07_compose/packaging.json", packaging)
                elif case == "event_hash":
                    report["sfx_evidence"]["decisions_sha256"] = "0" * 64
                    self._write_json("artifacts/07_compose/render_report.json", report)
                elif case == "stem":
                    stem = self.job / report["variants"][2]["sfx_stem"]["path"]
                    stem.write_bytes(b"tampered")
                else:
                    raw_asset.unlink()

                html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

                self.assertIn("SFX 证据缺失或篡改", html)
                self.assertIn("manual_review_required", html)
                self.assertNotIn("自动批准", html)

    def test_gate_five_shows_dynamic_decision_evidence_and_pending_status(self):
        self._gate_five_formal_evidence(decisions=[{
            "variant_id": "version_001",
            "scene_id": "scene_002",
                "event_type": "cta", "effect_id": "cta.generic_prompt",
                "target": {
                    "target_id": "purchase_entry<script>alert(1)</script>",
                    "target_kind": "purchase_entry",
                },
                "source_evidence": {
                    "segment_id": "seg_002", "intent_tags": ["conversion_cta"],
                    "fact_refs": ["fact_001"], "timing_segment_id": "seg_002",
                    "authorization_type": "fact_bound", "cta_copy": "Shop <now>",
                },
                "start_us": 2_100_000, "end_us": 3_000_000,
                "placement": {
                    "anchor": "bottom_right", "fallback_anchors": [], "bbox": None,
                },
                "intensity": "medium", "sfx_cue": None,
                "fallback": {"original_effect_id": "cta.generic_prompt", "reasons": []},
                "execution_status": "selected",
                "safety": {
                    "status": "manual_review_required",
                    "issues": ["missing_occupied_regions:person"],
                },
                "review_status": "pending",
        }])

        with patch(
            "tiktok_remix.packaging.plan_dynamic_packaging",
            side_effect=AssertionError("must use persisted decisions"),
        ):
            html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

        for text in (
            "商品强调与 CTA", "version_001",
            "purchase_entry", "cta.generic_prompt", "cta", "Shop &lt;now&gt;",
            "fact_001", "fact_bound", "2.10–3.00", "已选择",
            "selected", "missing_occupied_regions:person", "需要人工复核",
            "manual_review_required", "待人工审核", "pending",
        ):
            self.assertIn(text, html)
        self.assertIn("purchase_entry&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn("自动批准", html)

    def test_gate_five_shows_transition_decisions_and_review_frames(self):
        self._gate_five_formal_evidence()

        with patch(
            "tiktok_remix.transition_motion.plan_transition_motion",
            side_effect=AssertionError("Gate 5 must use persisted transition evidence"),
        ):
            html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

        for text in (
            "开场与镜头转场", "cut.directional_whip", "选择原因",
            "motion_match", "start", "peak", "end",
            "SFX planner cue", "实际生成／授权／混音状态见音效 A/B 听审", "whoosh_horizontal",
            "事件 / 源镜头", "opening / scene_001", "语义关系", "continuation",
            "主体 / 运动方向", "same_product / right",
            "镜别 / 亮度", "far_to_near / small", "时序关系",
            "speech_boundary=true / beat_strength=medium", "硬切，无需动画帧",
        ):
            self.assertIn(text, html)
        self.assertEqual(html.count('<article class="transition-decision">'), 18)
        for role in ("start", "peak", "end"):
            self.assertEqual(html.count(f"<figure><figcaption>{role}</figcaption>"), 5)
        self.assertEqual(html.count("硬切，无需动画帧"), 13)
        self.assertNotIn("音效提示：未生成／未混音", html)
        self.assertNotIn("自动批准", html)

    def test_gate_five_transition_evidence_uses_three_state_legacy_compatibility(self):
        cases = (
            ("legacy_both_absent", False, False, False),
            ("current_both_present", True, True, True),
            ("packaging_only", True, False, None),
            ("report_only", False, True, None),
        )
        for label, packaging_declares, report_declares, expected_transition in cases:
            with self.subTest(label=label):
                packaging, report = self._gate_five_formal_evidence(
                    with_transition=packaging_declares or report_declares,
                )
                if not packaging_declares:
                    packaging.pop("transition_motion", None)
                if not report_declares:
                    report["variants"][2].pop("transition_review", None)
                self._write_json("artifacts/07_compose/packaging.json", packaging)
                self._write_json("artifacts/07_compose/render_report.json", report)

                html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

                if expected_transition is None:
                    self.assertIn(
                        "转场证据缺失或身份不一致，需要人工复核", html,
                    )
                    self.assertNotIn("安全</dt><dd>通过", html)
                else:
                    self.assertIn("当前版 vs 动态包装版", html)
                    self.assertIn("商品强调与 CTA", html)
                    self.assertEqual("开场与镜头转场" in html, expected_transition)
                    self.assertNotIn("转场证据缺失或身份不一致", html)

    def test_gate_five_transition_handles_require_unique_bound_observation(self):
        def observation_path():
            return self.job / "artifacts/07_compose/transition_observations.json"

        def missing_file(packaging, report):
            observation_path().unlink()

        def missing_anchor(packaging, report):
            self._write_json(
                "artifacts/07_compose/transition_observations.json",
                {"version": "1.0", "observations": []},
            )

        def duplicate_anchor(packaging, report):
            payload = self._read_json("artifacts/07_compose/transition_observations.json")
            payload["observations"].append(copy.deepcopy(payload["observations"][0]))
            self._write_json("artifacts/07_compose/transition_observations.json", payload)

        def foreign_anchor(packaging, report):
            payload = self._read_json("artifacts/07_compose/transition_observations.json")
            payload["observations"][0]["variant_id"] = "version_002"
            self._write_json("artifacts/07_compose/transition_observations.json", payload)

        def self_consistent_wrong_hash(packaging, report):
            wrong = "b" * 64
            packaging["transition_motion"]["observations_sha256"] = wrong
            verification = self._read_json(
                "renders/variants/version_003/hyperframes/verification.json"
            )
            verification["input_sha256"]["transition_observations"] = wrong
            self._write_json(
                "renders/variants/version_003/hyperframes/verification.json", verification,
            )
            digest = hashlib.sha256((
                self.job / "renders/variants/version_003/hyperframes/verification.json"
            ).read_bytes()).hexdigest()
            packaging["variants"][2]["hyperframes"]["verification_sha256"] = digest
            report["variants"][2]["hyperframes_verification"]["sha256"] = digest

        def tampered_handles(packaging, report):
            report["variants"][2]["transition_review"]["items"][0]["handles"][
                "outgoing_tail_us"
            ] = 123

        def mismatched_observation_source_identity(packaging, report):
            path = observation_path()
            payload = self._read_json("artifacts/07_compose/transition_observations.json")
            payload["observations"][1]["source_segment_ids"] = ["scene_099", "scene_100"]
            self._write_json("artifacts/07_compose/transition_observations.json", payload)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            packaging["transition_motion"]["observations_sha256"] = digest
            verification = self._read_json(
                "renders/variants/version_003/hyperframes/verification.json"
            )
            verification["input_sha256"]["transition_observations"] = digest
            self._write_json(
                "renders/variants/version_003/hyperframes/verification.json", verification,
            )
            verification_sha256 = hashlib.sha256((
                self.job / "renders/variants/version_003/hyperframes/verification.json"
            ).read_bytes()).hexdigest()
            packaging["variants"][2]["hyperframes"]["verification_sha256"] = verification_sha256
            report["variants"][2]["hyperframes_verification"]["sha256"] = verification_sha256

        cases = {
            "observation_file_missing": missing_file,
            "selected_anchor_missing": missing_anchor,
            "duplicate_selected_anchor": duplicate_anchor,
            "foreign_variant_anchor": foreign_anchor,
            "self_consistent_wrong_hash": self_consistent_wrong_hash,
            "report_handles_tampered": tampered_handles,
            "observation_source_identity_mismatch": mismatched_observation_source_identity,
        }
        for label, mutate in cases.items():
            with self.subTest(label=label):
                packaging, report = self._gate_five_formal_evidence()
                mutate(packaging, report)
                self._write_json("artifacts/07_compose/packaging.json", packaging)
                self._write_json("artifacts/07_compose/render_report.json", report)

                html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

                self.assertIn(
                    "转场证据缺失或身份不一致，需要人工复核", html,
                )
                self.assertNotIn("outgoing 123 µs", html)
                self.assertNotIn("安全</dt><dd>通过", html)

    def test_gate_five_transition_items_fail_closed_on_list_identity_mismatch(self):
        def items(report):
            return report["variants"][2]["transition_review"]["items"]

        cases = {
            "missing": lambda report: items(report).pop(),
            "extra": lambda report: items(report).append(copy.deepcopy(items(report)[0])),
            "duplicate": lambda report: items(report).__setitem__(
                1, copy.deepcopy(items(report)[0]),
            ),
            "wrong_identity": lambda report: items(report)[0].update(
                anchor_id="opening_999",
            ),
        }
        for label, mutate in cases.items():
            with self.subTest(label=label):
                packaging, report = self._gate_five_formal_evidence()
                mutate(report)
                self._write_json("artifacts/07_compose/packaging.json", packaging)
                self._write_json("artifacts/07_compose/render_report.json", report)

                html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

                self.assertIn(
                    "转场证据缺失或身份不一致，需要人工复核", html,
                )
                self.assertNotIn('<article class="transition-decision">', html)

    def test_gate_five_transition_evidence_fails_closed_on_missing_or_tampered_identity(self):
        cases = {
            "packaging_missing": lambda packaging, report: (
                self.job / "artifacts/07_compose/packaging.json"
            ).unlink(),
            "report_missing": lambda packaging, report: (
                self.job / "artifacts/07_compose/render_report.json"
            ).unlink(),
            "packaging_revision": lambda packaging, report: packaging.update(revision=2),
            "run_id": lambda packaging, report: report.update(run_id="run_002"),
            "selected_variant": lambda packaging, report: packaging.update(
                selected_variant_id="version_002",
            ),
            "transition_decision_hash": lambda packaging, report: report["variants"][2][
                "transition_review"
            ].update(decision_sha256="b" * 64),
            "frame_path": lambda packaging, report: report["variants"][2][
                "transition_review"
            ]["items"][0]["frames"]["peak"].update(
                path="reviews/gate_05/transitions/version_003/wrong-peak.png",
            ),
            "frame_hash": lambda packaging, report: report["variants"][2][
                "transition_review"
            ]["items"][0]["frames"]["end"].update(sha256="b" * 64),
            "hyperframes_preview_hash": lambda packaging, report: report["variants"][2][
                "hyperframes_preview"
            ].update(sha256="b" * 64),
        }
        for label, mutate in cases.items():
            with self.subTest(label=label):
                packaging, report = self._gate_five_formal_evidence()
                mutate(packaging, report)
                packaging_path = self.job / "artifacts/07_compose/packaging.json"
                report_path = self.job / "artifacts/07_compose/render_report.json"
                if packaging_path.exists():
                    self._write_json("artifacts/07_compose/packaging.json", packaging)
                if report_path.exists():
                    self._write_json("artifacts/07_compose/render_report.json", report)

                html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

                self.assertIn(
                    "转场证据缺失或身份不一致，需要人工复核", html,
                )
                self.assertNotIn("通过", html)

    def test_gate_five_distinguishes_failed_degraded_and_missing_evidence(self):
        decisions = [
            {
                "variant_id": "version_001", "scene_id": "scene_001",
                "event_type": "product_emphasis", "effect_id": "product.outline",
                "target": {"target_id": "bottle", "target_kind": "product"},
                "source_evidence": {
                    "segment_id": "seg_001", "intent_tags": ["product_reveal"],
                    "fact_refs": ["fact_001"], "timing_segment_id": "seg_001",
                    "authorization_type": "fact_bound",
                },
                "start_us": 1_000_000, "end_us": 2_000_000,
                "placement": {
                    "anchor": "top_left", "fallback_anchors": [], "bbox": None,
                },
                "intensity": "medium", "sfx_cue": None,
                "fallback": {
                    "original_effect_id": "product.outline",
                    "reasons": ["occupied_collision"],
                },
                "execution_status": "cancelled",
                "safety": {"status": "failed", "issues": ["occupied_collision"]},
                "review_status": "pending",
            },
            {
                "variant_id": "version_002", "scene_id": "scene_002",
                "event_type": "cta", "effect_id": "cta.generic_prompt",
                "target": {"target_id": "purchase_entry", "target_kind": "purchase_entry"},
                "source_evidence": {
                    "segment_id": "seg_002", "intent_tags": ["conversion_cta"],
                    "fact_refs": [], "timing_segment_id": "seg_002",
                    "authorization_type": None, "cta_copy": "查看商品",
                },
                "start_us": 2_000_000, "end_us": 2_800_000,
                "placement": {
                    "anchor": "bottom_right", "fallback_anchors": [], "bbox": None,
                },
                "intensity": "medium", "sfx_cue": None,
                "fallback": {
                    "original_effect_id": "cta.generic_prompt",
                    "reasons": ["unverified_offer_copy"],
                },
                "execution_status": "degraded",
                "safety": {
                    "status": "manual_review_required",
                    "issues": ["missing_occupied_regions:person,product"],
                },
                "review_status": "pending",
            },
        ]
        self._gate_five_formal_evidence(decisions=decisions)

        html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

        for text in (
            "已取消", "已降级", "通用 CTA", "事实来源缺失",
            "cancelled", "degraded", "需要人工复核", "失败", "failed",
            "unverified_offer_copy",
        ):
            self.assertIn(text, html)
        self.assertNotIn("自动批准", html)

    def test_gate_five_render_report_failures_require_manual_review(self):
        report = self.job / "artifacts/07_compose/render_report.json"
        cases = {
            "missing": None,
            "malformed_json": "{broken",
            "non_object": "[]",
            "variants_not_list": '{"variants": {}}',
            "no_valid_variant_card": '{"variants": [null, {"variant_id": ""}]}',
        }
        for label, payload in cases.items():
            with self.subTest(label=label):
                report.unlink(missing_ok=True)
                if payload is not None:
                    report.parent.mkdir(parents=True, exist_ok=True)
                    report.write_text(payload, encoding="utf-8")

                html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

                self.assertIn("渲染报告证据缺失或畸形", html)
                self.assertIn("需要人工复核", html)
                self.assertNotIn("自动批准", html)

    def test_gate_five_malformed_dynamic_decisions_never_look_safe(self):
        valid = {
            "variant_id": "version_001", "scene_id": "scene_001",
            "event_type": "product_emphasis", "effect_id": "product.outline",
            "target": {
                "target_id": "product_001", "target_kind": "product",
                "confidence": 0.94,
                "keyframes": [{
                    "at_us": 1_000_000,
                    "bbox": {"x": 0.5, "y": 0.2, "width": 0.2, "height": 0.4},
                }],
                "mask_path": "artifacts/07_compose/masks/scene_001.png",
                "mask_sha256": "a" * 64,
            },
            "source_evidence": {
                "segment_id": "seg_001", "intent_tags": ["product_reveal"],
                "fact_refs": ["fact_001"], "timing_segment_id": "seg_001",
                "evidence_frames": [],
            },
            "start_us": 1_000_000, "end_us": 2_000_000,
            "placement": {
                "anchor": "top_left", "fallback_anchors": [],
                "bbox": {"x": 0.5, "y": 0.2, "width": 0.2, "height": 0.4},
            },
            "intensity": "medium", "sfx_cue": None,
            "fallback": {"original_effect_id": "product.outline", "reasons": []},
            "execution_status": "selected",
            "safety": {"status": "passed", "issues": []},
            "review_status": "pending",
        }
        cases = {
            "missing_fallback_reasons": lambda item: item["fallback"].pop("reasons"),
            "fallback_reasons_not_list": lambda item: item["fallback"].update(reasons="none"),
            "missing_safety_issues": lambda item: item["safety"].pop("issues"),
            "safety_issues_not_list": lambda item: item["safety"].update(issues="none"),
            "unknown_effect": lambda item: item.update(effect_id="product.unknown"),
            "unknown_event": lambda item: item.update(event_type="offer"),
            "fact_refs_not_string_list": lambda item: item["source_evidence"].update(fact_refs=[1]),
            "missing_required_field": lambda item: item.pop("placement"),
        }
        for label, mutate in cases.items():
            with self.subTest(label=label):
                decision = copy.deepcopy(valid)
                packaging, _ = self._gate_five_formal_evidence(decisions=[decision])
                mutate(decision)
                self._write_json("artifacts/07_compose/packaging.json", packaging)

                with patch(
                    "tiktok_remix.packaging.plan_dynamic_packaging",
                    side_effect=AssertionError("must not replan malformed evidence"),
                ):
                    html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

                self.assertIn("正式证据身份不一致", html)
                self.assertIn("需要人工复核", html)
                self.assertNotIn("安全</dt><dd>通过", html)
                self.assertNotIn("fallback 原因</dt><dd>无", html)

    def test_gate_five_rejects_mismatched_formal_evidence_identity(self):
        def stale_packaging(packaging, report):
            packaging.update(revision=1, run_id="run_stale")
            report.update(revision=2, run_id="run_current")
            report["input_refs"][0]["revision"] = 2

        def mismatched_variant_set(packaging, _report):
            item = packaging["variants"][-1]
            item["variant_id"] = "version_006"
            for key in ("timeline_path", "anchor_cut_path", "preview_path"):
                item[key] = item[key].replace("version_005", "version_006")

        cases = {
            "stale_packaging_current_report": stale_packaging,
            "run_id_mismatch": lambda packaging, report: report.update(run_id="run_002"),
            "revision_mismatch": lambda packaging, report: report.update(revision=2),
            "packaging_input_ref_mismatch": lambda packaging, report: report["input_refs"][0].update(revision=2),
            "packaging_job_mismatch": lambda packaging, report: packaging.update(job_id="job_002"),
            "report_schema_malformed": lambda packaging, report: report.pop("qa"),
            "packaging_schema_malformed": lambda packaging, report: packaging.pop("preset"),
            "duplicate_report_variant": lambda packaging, report: report["variants"].__setitem__(
                -1, copy.deepcopy(report["variants"][-2]),
            ),
            "mismatched_variant_set": mismatched_variant_set,
            "selected_variant_missing": lambda packaging, report: packaging.update(
                selected_variant_id="version_999",
            ),
            "selected_hyperframes_mismatch": lambda packaging, report: packaging["variants"][2]["hyperframes"].update(
                preview_sha256="b" * 64,
            ),
        }
        for label, mutate in cases.items():
            with self.subTest(label=label):
                packaging, report = self._gate_five_formal_evidence()
                mutate(packaging, report)
                self._write_json("artifacts/07_compose/packaging.json", packaging)
                self._write_json("artifacts/07_compose/render_report.json", report)

                html = build_review(self.job, "gate_05").read_text(encoding="utf-8")

                self.assertIn("正式证据身份不一致", html)
                self.assertIn("需要人工复核", html)
                self.assertNotIn("安全</dt><dd>通过", html)

    def test_gate_one_material_table_shows_candidate_metadata_and_filters(self):
        self._checkpoint()
        sheet = self.job / "reviews/gate_01/materials/candidate_0123456789abcdef.jpg"
        sheet.parent.mkdir(parents=True, exist_ok=True)
        sheet.write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        ))
        self._write_json("artifacts/01_research/materials.json", {
            "candidates": [{
                "candidate_id": "candidate_0123456789abcdef",
                "source_file": "洗发水-医生推荐/demo.MOV",
                "start_us": 1000000, "end_us": 3000000,
                "contact_sheet": "reviews/gate_01/materials/candidate_0123456789abcdef.jpg",
                "primary_use": "Proof", "tags": ["Proof/Expert", "Hair Texture"],
                "visible_reasons": ["白大褂人物与非目标瓶身同框"],
                "quality_score": 72, "priority": "low",
                "risk_labels": ["product_mismatch", "claim_not_authorized"],
                "selection_status": "ineligible",
            }], "rejected": [{"source_id": "source_001", "issues": ["probe failed"]}],
        })

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        for value in ("洗发水-医生推荐/demo.MOV", "1000000–3000000", "Proof/Expert",
                      "Hair Texture", "product_mismatch", "ineligible", "72", "白大褂人物"):
            self.assertIn(value, html)
        self.assertIn('data-candidate-card', html)
        self.assertIn('data-filter="product_mismatch"', html)
        self.assertIn('data-filter="Proof/Expert"', html)
        self.assertIn('data-filter="Hair Texture"', html)
        self.assertIn('data-filter="Problem"', html)
        self.assertIn('data-filter="quality"', html)
        self.assertIn('data-filter="risk"', html)
        self.assertIn('data-filter="status"', html)
        self.assertLess(html.index('素材候选审核'), html.index('当前正式证据'))
        self.assertIn('activeFilter', html)

    def test_gate_one_joins_assets_shots_and_selections(self):
        self._checkpoint()
        self._write_v3_gate_one()

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        for value in ("使用场景/涂膝盖", "0–5000000", "5000000–10000000",
                      "confirmed_other_product", "pending_gate_1_review"):
            self.assertIn(value, html)

    def test_gate_one_v3_join_errors_fail_closed(self):
        self._checkpoint()
        mutations = (
            (lambda payloads: payloads["assets"]["assets"].append(
                dict(payloads["assets"]["assets"][0])
            ), "V3 source_id 重复"),
            (lambda payloads: payloads["shots"]["shots"][0].update(source_id="unknown"),
             "V3 镜头没有所属素材"),
            (lambda payloads: payloads["selections"]["selections"].pop(),
             "V3 镜头缺少 selection"),
            (lambda payloads: payloads["selections"]["selections"][0].update(
                shot_id="candidate_ffffffffffffffff"
            ), "V3 selection 引用了未知镜头"),
            (lambda payloads: payloads["selections"]["selections"][1].update(
                status="adopted", adopted=True, eligible_for_downstream=False,
                rejection_reasons=[]
            ), "V3 selection 状态冲突"),
            (lambda payloads: payloads["selections"]["selections"][0].update(
                status="adopted", adopted=True, eligible_for_downstream=True,
                rejection_reasons=[]
            ), "V3 错商品镜头与 selection 冲突"),
        )
        for mutate, message in mutations:
            with self.subTest(message=message):
                payloads = self._write_v3_gate_one()
                mutate(payloads)
                self._write_json(
                    "artifacts/01_research/asset_classification.json", payloads["assets"]
                )
                self._write_json(
                    "artifacts/01_research/shot_manifest.json", payloads["shots"]
                )
                self._write_json(
                    "artifacts/01_research/selection.json", payloads["selections"]
                )
                html = build_review(self.job, "gate_01").read_text(encoding="utf-8")
                self.assertIn(message, html)
                self.assertNotIn('data-downstream-eligible="1"', html)

    def test_gate_one_asset_library_shows_classification_and_source_summary(self):
        self._checkpoint()
        self._write_v3_gate_one()

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        for value in ('data-gate-one-workbench', 'data-review-mode="assets"',
                      "usage_scene", "使用场景/涂膝盖", "apply_knee",
                      "可见涂抹动作占主导", "同源镜头"):
            self.assertIn(value, html)

    def test_gate_one_shot_view_shows_four_evidence_files_and_hard_rejection(self):
        self._checkpoint()
        self._write_v3_gate_one()

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        for value in ("start.jpg", "middle.jpg", "end.jpg", "preview.mp4",
                      "other", "ineligible", "eligible_for_downstream=false",
                      "confirmed_other_product"):
            self.assertIn(value, html)

    def test_gate_one_shot_view_shows_text_remediation_and_blocks_invalid_text(self):
        self._checkpoint()
        payloads = self._write_v3_gate_one(embedded_text=[{
            "kind": "original_subtitle", "text": "sale", "handling": "repackage",
        }])

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        self.assertIn("original_subtitle", html)
        self.assertIn("repackage", html)
        payloads["shots"]["shots"][1]["embedded_text"][0]["handling"] = "none"
        self._write_json("artifacts/01_research/shot_manifest.json", payloads["shots"])

        blocked = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        self.assertIn("画面文字处理指令无效", blocked)
        self.assertNotIn('data-downstream-eligible="1"', blocked)

    def test_gate_one_v3_has_required_modes_and_filters(self):
        self._checkpoint()
        self._write_v3_gate_one()

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        for value in (
            'data-review-mode-button="assets"', 'data-review-mode-button="shots"',
            'data-review-mode-button="exceptions"', 'data-shot-filter="wrong_product"',
            'data-shot-filter="ambiguous"', 'data-shot-filter="embedded_text"',
            'data-shot-filter="bad_packshot"', 'data-action-filter', 'data-body-filter',
            'data-status-filter', 'aria-label="搜索镜头"', 'aria-pressed="true"',
        ):
            self.assertIn(value, html)

    def test_gate_one_v3_escapes_dynamic_text_and_hides_original_paths(self):
        self._checkpoint()
        payloads = self._write_v3_gate_one()
        malicious = "<script>alert(1)</script>.mov"
        payloads["assets"]["assets"][0]["source_file"] = malicious
        for shot in payloads["shots"]["shots"]:
            shot["source_file"] = malicious
        self._write_json("artifacts/01_research/asset_classification.json", payloads["assets"])
        self._write_json("artifacts/01_research/shot_manifest.json", payloads["shots"])

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;.mov", html)
        self.assertNotIn(malicious, html)
        self.assertNotIn(str((self.job / "inputs/source.bin").resolve()), html)
        self.assertNotIn("fetch(", html)

    def test_gate_one_v3_is_deterministic_and_selection_change_invalidates_approval(self):
        self._checkpoint()
        payloads = self._write_v3_gate_one()
        review = build_review(self.job, "gate_01")
        first = review.read_bytes()

        self.assertEqual(first, build_review(self.job, "gate_01").read_bytes())
        self._approve_directly(review)
        self.assertTrue(approval_is_current(self.job, "gate_01"))
        payloads["selections"]["selections"][1].update(
            status="adopted", adopted=True, eligible_for_downstream=True,
            rejection_reasons=[],
        )
        self._write_json("artifacts/01_research/selection.json", payloads["selections"])

        changed = build_review(self.job, "gate_01").read_bytes()

        self.assertNotEqual(first, changed)
        self.assertIn(b'data-downstream-eligible="1"', changed)
        self.assertFalse(approval_is_current(self.job, "gate_01"))

    def test_gate_one_partial_v3_artifacts_block_without_legacy_fallback(self):
        self._checkpoint()
        self._write_v3_gate_one()
        (self.job / "artifacts/01_research/selection.json").unlink()

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        self.assertIn("V3 素材、镜头或选择清单不完整", html)
        self.assertNotIn("V2 兼容视图", html)
        self.assertNotIn('data-downstream-eligible="1"', html)
    def test_generated_review_script_is_valid_javascript(self):
        self._checkpoint()
        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")
        script = re.search(r"<script>(.*?)</script>", html, re.DOTALL)
        self.assertIsNotNone(script)
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is required for generated review JavaScript validation")

        result = subprocess.run(
            [node, "--check"], input=script.group(1), text=True,
            capture_output=True, check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_review_validation_rejects_broken_javascript(self):
        page = self.job / "reviews/gate_01/broken.html"
        page.write_text("<script>(function(){</script>", encoding="utf-8")
        validator = getattr(review_module, "validate_review_page", lambda _path: None)

        with self.assertRaisesRegex(ValueError, "review JavaScript is invalid"):
            validator(page)

    def test_gate_one_validation_requires_every_review_filter(self):
        page = self.job / "reviews/gate_01/incomplete.html"
        page.write_text(
            '<article class="candidate-card"></article>'
            '<input data-material-search>'
            '<button data-filter="all"></button>'
            '<button data-filter="quality"></button>'
            '<button data-filter="risk"></button>'
            '<button data-filter="status"></button>'
            '<script>(function(){})()</script>',
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "Gate 1 review controls are incomplete"):
            review_module.validate_review_page(page)
    def test_gate_one_shows_product_facts_and_claim_authorizations_as_text(self):
        self._checkpoint()
        self._write_json("artifacts/01_research/product_facts.json", {
            "facts": [{
                "fact_id": "fact_001", "statement": "Pump-bottle shampoo.",
                "source_ids": ["s"], "status": "verified",
            }],
            "claim_authorizations": [{
                "claim_id": "claim_001", "claim": "Show the visible packaging.",
                "authorized": True, "source_fact_ids": ["fact_001"],
                "risk_labels": ["visible_packaging_only"],
            }],
        })

        html = build_review(self.job, "gate_01").read_text(encoding="utf-8")

        for value in ("商品事实与表达授权", "<strong>1</strong> 条事实", "<strong>1</strong> 条表达授权", "fact_001",
                      "Pump-bottle shampoo.", "verified", "s", "claim_001",
                      "Show the visible packaging.", "允许", "visible_packaging_only"):
            self.assertIn(value, html)

    def test_navigation_links_only_to_existing_gate_snapshots(self):
        self._checkpoint()
        gate_one = build_review(self.job, "gate_01")
        self._approve_directly(gate_one)
        bound = gate_one.read_bytes()
        first_html = bound.decode()

        self.assertNotRegex(first_html, r'href="\.\./gate_02/index\.html"')
        for href in re.findall(r'href="([^"]+)"', first_html):
            self.assertTrue((gate_one.parent / href).resolve().is_file())

        gate_two = build_review(self.job, "gate_02")

        self.assertTrue(gate_two.is_file())
        self.assertEqual(gate_one.read_bytes(), bound)
        self.assertTrue(approval_is_current(self.job, "gate_01"))
        self.assertIn('href="../gate_01/index.html"', gate_two.read_text(encoding="utf-8"))

    def test_current_gate_status_and_approval_command_follow_real_checkpoint_state(self):
        no_checkpoint = build_review(self.job, "gate_01").read_text(encoding="utf-8")
        self.assertIn("未开始", no_checkpoint)
        self.assertIn("当前不可审批", no_checkpoint)
        self.assertNotIn("workflow approve", no_checkpoint)

        checkpoint = self._checkpoint()
        path = self.job / "state/checkpoints/01_research.json"
        for status, label in (("pending", "未开始"), ("running", "未开始"),
                              ("failed", "有异常"), ("stale", "有异常")):
            with self.subTest(status=status):
                payload = dict(checkpoint)
                payload["status"] = status
                self._write_json("state/checkpoints/01_research.json", payload)
                html = build_review(self.job, "gate_01").read_text(encoding="utf-8")
                self.assertIn(label, html)
                self.assertIn(f"status {status}", html)
                self.assertNotIn(f"status {status} · validation passed", html)
                self.assertIn("当前不可审批", html)
                self.assertNotIn("workflow approve", html)

        self._write_json("state/checkpoints/01_research.json", checkpoint)
        awaiting = build_review(self.job, "gate_01").read_text(encoding="utf-8")
        self.assertIn("待审批", awaiting)
        self.assertIn("status awaiting_approval · validation passed", awaiting)
        self.assertIn("workflow approve", awaiting)

    def test_multi_stage_gates_recognize_their_real_awaiting_stage(self):
        from tiktok_remix.review import _checkpoint_status

        completed = {"status": "completed"}
        awaiting = {"status": "awaiting_approval"}
        cases = (
            ("gate_02", {"02_proposal": completed, "03_script": awaiting}),
            ("gate_05", {"06_edit": awaiting}),
            ("gate_05", {"06_edit": awaiting, "07_compose": {"status": "pending"}}),
            ("gate_05", {"06_edit": completed, "07_compose": awaiting}),
            ("gate_05", {"06_edit": awaiting, "07_compose": awaiting}),
        )
        for gate_id, checkpoints in cases:
            with self.subTest(gate_id=gate_id, checkpoints=checkpoints):
                self.assertEqual(_checkpoint_status(checkpoints, gate_id), "待审批")

    def test_runner_builds_review_before_writing_awaiting_checkpoint(self):
        result = start(self.job, stage_runners={"01_research": self._research_runner()})

        self.assertEqual(result["status"], "awaiting_approval")
        page = self.job / "reviews/gate_01/index.html"
        self.assertIn("待审批", page.read_text(encoding="utf-8"))
        self.assertRegex(page.read_text(encoding="utf-8"), r"Gate 2</span><small>未开始")
        self.assertTrue((self.job / "reviews/index.html").is_file())
        self.assertEqual(read_checkpoint(self.job, "01_research")["status"], "awaiting_approval")

    def test_runner_rejects_validation_outside_the_current_gate_review(self):
        with self.assertRaisesRegex(ValueError, "validation report must belong to gate"):
            start(self.job, stage_runners={"01_research": self._research_runner("reviews/gate_02/validation.json")})

        self.assertEqual(read_checkpoint(self.job, "01_research")["status"], "failed")
        self.assertFalse((self.job / "reviews/gate_01/index.html").exists())


if __name__ == "__main__":
    unittest.main()
