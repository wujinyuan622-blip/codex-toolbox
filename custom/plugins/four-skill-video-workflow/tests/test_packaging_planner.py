import hashlib
import copy
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from tiktok_remix.packaging import plan_packaging, roughcut_timeline_path, write_packaged_timeline
from tiktok_remix.capcut_adapter import capcut_packaging_spec
from tests.test_capcut_adapter import capcut_profile_fixture


ROOT = Path(__file__).parents[1]


class PackagingPlannerTests(unittest.TestCase):
    def test_runtime_lives_in_smart_remixer_skill_code_directory(self):
        runtime_path = ROOT / "skills" / "tiktok-smart-remixer" / "code" / "packaging.py"

        self.assertTrue(runtime_path.exists())
        spec = importlib.util.spec_from_file_location(
            "smart_remixer_packaging_runtime_contract",
            runtime_path,
        )
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        self.assertEqual(
            module.packaging_plan_sha256({"version": "1.0"}),
            module.packaging_plan_sha256({"version": "1.0"}),
        )

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.job = Path(self.temporary.name)
        self.version = self.job / "render" / "run" / "versions" / "version_001"
        self.version.mkdir(parents=True)
        (self.job / "templates").mkdir()
        self.roughcut = {
            "version": "1.0",
            "video_id": "version_001",
            "seed": 42,
            "template_id": "remix_001",
            "input_fingerprint": "input-sha256",
            "canvas": {"width": 1080, "height": 1920},
            "duration_us": 10_000_000,
            "tracks": [
                {"track_id": "video", "type": "video", "segments": [self._roughcut_segment("video_001", 0, 10_000_000)]},
                {"track_id": "voice", "type": "voice", "segments": [self._roughcut_segment("voice_001", 0, 10_000_000)]},
            ],
            "selection_signature": "[\"clip_001\"]",
            "similarity": 0.0,
        }
        self.roughcut_path = self.version / "timeline.roughcut.json"
        self.roughcut_path.write_text(json.dumps(self.roughcut), encoding="utf-8")
        (self.version / "roughcut.mp4").write_bytes(b"accepted")
        (self.version / "roughcut_qc.json").write_text(json.dumps({
            "status": "accepted",
            "sha256": hashlib.sha256(b"accepted").hexdigest(),
        }), encoding="utf-8")
        (self.job / "product.md").write_text(
            "# Product\n\n"
            "## Facts\n"
            "- fact_001: Supported fact.\n"
            "- fact_002: Unreferenced fact.\n\n"
            "## Allowed Claims\n"
            "- Broad allowed claim.\n",
            encoding="utf-8",
        )
        (self.job / "scripts").mkdir()
        (self.job / "scripts" / "script.json").write_text(json.dumps({
            "approved": True,
            "segments": [{
                "segment_id": "seg_001",
                "text": "Learn more",
                "highlight_text": "Exact duplicate",
                "fact_refs": ["fact_001"],
            }, {
                "segment_id": "seg_002",
                "text": "Exact duplicate",
                "highlight_text": "Second highlight",
                "fact_refs": ["fact_001"],
            }],
        }), encoding="utf-8")
        self._write_template([self._text_operation()])

    def tearDown(self):
        self.temporary.cleanup()

    @staticmethod
    def _text_operation(**changes):
        operation = {
            "operation_id": "cta_001",
            "capability": "text.basic",
            "kind": "text",
            "text": "Learn more",
            "start_us": 7_000_000,
            "end_us": 9_000_000,
            "style_preset": "cta.primary",
        }
        operation.update(changes)
        return operation

    @staticmethod
    def _roughcut_segment(segment_id, start_us, end_us):
        return {
            "segment_id": segment_id,
            "source_range": {"start_us": start_us, "end_us": end_us},
            "timeline_range": {"start_us": start_us, "end_us": end_us},
            "volume": 1.0,
            "transform": {"x": 0.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation_deg": 0.0},
            "provenance": {"source_id": segment_id, "source_fingerprint": "roughcut-source"},
        }

    def _write_template(self, operations):
        (self.job / "templates" / "packaging.json").write_text(json.dumps({
            "version": "1.0",
            "template_id": "portable-product-v1",
            "operations": operations,
        }), encoding="utf-8")
        (self.job / "templates" / "visual-style.json").write_text(json.dumps({
            "version": "1.0",
            "style_id": "test-style",
            "colors": {"primary": "#FF0050", "text": "#FFFFFF"},
            "font_family": "Arial",
            "safe_area": {"top": 120, "right": 80, "bottom": 320, "left": 80},
        }), encoding="utf-8")

    def test_planner_derives_packaged_timeline_without_mutating_v1(self):
        before = self.roughcut_path.read_bytes()

        packaged = plan_packaging(self.job, self.version)

        self.assertEqual(self.roughcut_path.read_bytes(), before)
        self.assertEqual(packaged["required_capabilities"], ["text.basic"])
        self.assertEqual(packaged["video_id"], "version_001")
        self.assertEqual(packaged["parent_timeline_sha256"], hashlib.sha256(before).hexdigest())
        for key, value in self.roughcut.items():
            if key not in {"version", "tracks"}:
                self.assertEqual(packaged[key], value)
        self.assertEqual(packaged["version"], "2.0")
        self.assertEqual(packaged["tracks"][:2], self.roughcut["tracks"])
        self.assertEqual(packaged["tracks"][2]["track_id"], "packaging:text")
        self.assertEqual(packaged["tracks"][2]["type"], "text")
        packaged["tracks"][0]["segments"][0]["volume"] = 0.5
        self.assertEqual(json.loads(self.roughcut_path.read_text(encoding="utf-8")), self.roughcut)

    def test_writer_is_deterministic_and_atomic(self):
        first = write_packaged_timeline(self.job, self.version)
        first_bytes = first.read_bytes()

        second = write_packaged_timeline(self.job, self.version)

        self.assertEqual(first, second)
        self.assertEqual(first_bytes, second.read_bytes())
        self.assertFalse(first.with_name(first.name + ".tmp").exists())

    def test_rejects_duplicate_ids_and_overlapping_portable_tracks(self):
        self._write_template([
            self._text_operation(),
            self._text_operation(operation_id="cta_002", start_us=8_000_000),
        ])
        with self.assertRaisesRegex(ValueError, "overlap"):
            plan_packaging(self.job, self.version)
        self._write_template([
            self._text_operation(),
            self._text_operation(),
        ])
        with self.assertRaisesRegex(ValueError, "duplicate operation_id"):
            plan_packaging(self.job, self.version)

    def test_rejects_unaccepted_roughcut_and_uses_legacy_only_as_fallback(self):
        (self.version / "roughcut_qc.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "pass QC"):
            plan_packaging(self.job, self.version)
        self.roughcut_path.unlink()
        legacy = self.version / "timeline.json"
        legacy.write_text(json.dumps(self.roughcut), encoding="utf-8")
        (self.version / "roughcut_qc.json").write_text(json.dumps({
            "status": "qc_passed",
            "sha256": hashlib.sha256(b"accepted").hexdigest(),
        }), encoding="utf-8")
        self.assertEqual(roughcut_timeline_path(self.version), legacy)

    def test_rejects_collision_with_a_portable_only_track(self):
        self.roughcut["tracks"].append({
            "track_id": "packaging:text", "type": "text", "segments": [],
        })
        self.roughcut_path.write_text(json.dumps(self.roughcut), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "portable track collision"):
            plan_packaging(self.job, self.version)

    def test_real_v1_planner_output_maps_to_capcut_without_v2_labels(self):
        (self.job / "media").mkdir()
        (self.job / "media" / "video.mp4").write_bytes(b"video")
        (self.job / "media" / "voice.wav").write_bytes(b"voice")
        video = self.roughcut["tracks"][0]["segments"][0]
        voice = self.roughcut["tracks"][1]["segments"][0]
        video["provenance"]["source_id"] = "media/video.mp4"
        voice["provenance"]["source_id"] = "media/voice.wav"
        video["volume"] = 0.8
        video["transform"].update({
            "x": 12.0,
            "y": -4.0,
            "scale_x": 1.1,
            "scale_y": 1.1,
            "rotation_deg": 3.0,
        })
        self.roughcut_path.write_text(
            json.dumps(self.roughcut), encoding="utf-8",
        )
        self._write_template([])

        packaged = plan_packaging(self.job, self.version)
        spec = capcut_packaging_spec(
            packaged, self.job, capcut_profile_fixture(),
        )

        self.assertEqual(packaged["required_capabilities"], [])
        self.assertEqual([item["type"] for item in spec["items"]], [
            "video", "audio",
        ])
        mapped_video = spec["items"][0]
        self.assertEqual(mapped_video["source_range"], video["source_range"])
        self.assertEqual(mapped_video["timeline_range"], video["timeline_range"])
        self.assertEqual(mapped_video["volume"], 0.8)
        self.assertEqual(mapped_video["opacity"], 1.0)
        self.assertEqual(mapped_video["speed"], 1.0)
        self.assertEqual(mapped_video["keyframes"], [])
        self.assertEqual(mapped_video["transform"], {
            "x": 12.0,
            "y": -4.0,
            "scale": 1.1,
            "rotation": 3.0,
        })

    def test_targeted_keyframe_speed_and_music_fade_preserve_slots(self):
        self.roughcut["tracks"][1]["type"] = "music"
        self.roughcut["tracks"][1]["track_id"] = "music"
        self.roughcut["tracks"][1]["segments"][0]["segment_id"] = "music_001"
        self.roughcut_path.write_text(
            json.dumps(self.roughcut), encoding="utf-8",
        )
        (self.job / "materials").mkdir()
        (self.job / "materials" / "materials.json").write_text(json.dumps({
            "clips": [{
                "clip_id": "video_001",
                "duration": 15.0,
            }],
        }), encoding="utf-8")
        target_video = {
            "track_id": "video",
            "segment_id": "video_001",
        }
        target_music = {
            "track_id": "music",
            "segment_id": "music_001",
        }
        self._write_template([
            self._text_operation(
                operation_id="keyframe_001",
                capability="keyframe.transform",
                kind="keyframe",
                text="",
                start_us=0,
                end_us=10_000_000,
                target=target_video,
                parameters={"keyframes": [
                    {
                        "offset_us": 1_000_000,
                        "property": "scale",
                        "value": 1.25,
                    },
                    {
                        "offset_us": 2_000_000,
                        "property": "opacity",
                        "value": 0.5,
                    },
                ]},
            ),
            self._text_operation(
                operation_id="speed_001",
                capability="speed.constant",
                kind="speed",
                text="",
                start_us=0,
                end_us=10_000_000,
                target=target_video,
                parameters={"rate": 1.25},
            ),
            self._text_operation(
                operation_id="fade_001",
                capability="audio.fade",
                kind="audio-fade",
                text="",
                start_us=0,
                end_us=10_000_000,
                target=target_music,
                parameters={
                    "fade_in_us": 500_000,
                    "fade_out_us": 750_000,
                },
            ),
        ])
        before = copy.deepcopy(self.roughcut)

        packaged = plan_packaging(self.job, self.version)

        video = packaged["tracks"][0]["segments"][0]
        music = packaged["tracks"][1]["segments"][0]
        self.assertEqual(video["timeline_range"], before["tracks"][0]["segments"][0]["timeline_range"])
        self.assertEqual(video["source_range"], {
            "start_us": 0,
            "end_us": 12_500_000,
        })
        self.assertEqual(video["speed"], 1.25)
        self.assertEqual(video["keyframes"], [
            {"offset_us": 1_000_000, "property": "scale_x", "value": 1.25},
            {"offset_us": 1_000_000, "property": "scale_y", "value": 1.25},
            {"offset_us": 2_000_000, "property": "opacity", "value": 0.5},
        ])
        self.assertEqual(music["source_range"], before["tracks"][1]["segments"][0]["source_range"])
        self.assertEqual(music["timeline_range"], before["tracks"][1]["segments"][0]["timeline_range"])
        self.assertEqual(music["keyframes"], [
            {"offset_us": 0, "property": "volume", "value": 0.0},
            {"offset_us": 500_000, "property": "volume", "value": 1.0},
            {"offset_us": 9_250_000, "property": "volume", "value": 1.0},
            {"offset_us": 10_000_000, "property": "volume", "value": 0.0},
        ])
        self.assertEqual(
            (self.version / "timeline.roughcut.json").read_text(
                encoding="utf-8",
            ),
            json.dumps(self.roughcut),
        )

    def test_targeted_operation_rejects_range_mismatch_and_ambiguous_target(self):
        operation = self._text_operation(
            capability="speed.constant",
            kind="speed",
            text="",
            start_us=1,
            end_us=10_000_000,
            target={"track_id": "video", "segment_id": "video_001"},
            parameters={"rate": 1.25},
        )
        self._write_template([operation])
        with self.assertRaisesRegex(ValueError, "target timeline range"):
            plan_packaging(self.job, self.version)

        duplicate = copy.deepcopy(
            self.roughcut["tracks"][0]["segments"][0],
        )
        self.roughcut["tracks"][0]["segments"].append(duplicate)
        self.roughcut_path.write_text(
            json.dumps(self.roughcut), encoding="utf-8",
        )
        operation["start_us"] = 0
        self._write_template([operation])
        with self.assertRaisesRegex(ValueError, "resolve uniquely"):
            plan_packaging(self.job, self.version)

    def test_packaging_text_uses_only_exact_approved_segment_sources(self):
        self._write_template([
            self._text_operation(text="Exact duplicate"),
        ])

        packaged = plan_packaging(self.job, self.version)

        segment = packaged["tracks"][-1]["segments"][0]
        self.assertEqual(
            segment["provenance"]["source_id"],
            "seg_001:highlight_text",
        )
        self.assertEqual(
            segment["provenance"]["source_fingerprint"],
            hashlib.sha256(
                b"seg_001:highlight_text\0Exact duplicate",
            ).hexdigest(),
        )
        for rejected in (
            "exact duplicate",
            " Exact duplicate",
            "Unreferenced fact.",
            "Broad allowed claim.",
            "Exact duplicateSecond highlight",
        ):
            with self.subTest(text=rejected):
                self._write_template([
                    self._text_operation(text=rejected),
                ])
                with self.assertRaisesRegex(
                    ValueError, "approved script source",
                ):
                    plan_packaging(self.job, self.version)

    def test_referenced_product_fact_is_an_approved_text_source(self):
        self._write_template([
            self._text_operation(text="Supported fact."),
        ])

        packaged = plan_packaging(self.job, self.version)

        self.assertEqual(
            packaged["tracks"][-1]["segments"][0]["provenance"]["source_id"],
            "seg_001:fact_001",
        )


if __name__ == "__main__":
    unittest.main()
