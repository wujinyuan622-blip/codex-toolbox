import unittest
import hashlib
import json
import tempfile
from pathlib import Path
from unittest import mock

from tiktok_remix.capcut_adapter import (
    capcut_capabilities,
    capcut_packaging_spec,
    verify_capcut_profile,
)
from tiktok_remix.editor_handoff import (
    capcut_native_evidence_matches,
    run_capcut_packaging,
    run_capcut_stage,
)
from tiktok_remix.framework import init_job


CAPABILITIES = {
    "text.basic",
    "caption.basic_style",
    "sticker.image",
    "keyframe.transform",
    "speed.constant",
    "transition.crossfade",
    "effect.video_preset",
    "audio.fade",
}


def capcut_profile_fixture():
    return {
        "profile_id": "macos-capcut-9.1",
        "app_version": "9.1",
        "adapter_version": "0.15.0",
        "template_sha256": "a" * 64,
        "capabilities": {name: "verified_native" for name in CAPABILITIES},
        "mappings": {name: f"native.{name}" for name in CAPABILITIES},
        "evidence": {"native_test_sha256": "b" * 64},
    }


def segment(segment_id, asset_kind, **changes):
    value = {
        "segment_id": segment_id,
        "asset_kind": asset_kind,
        "text": "Native text" if asset_kind == "text" else "",
        "source_range": {"start_us": 0, "end_us": 1_000_000},
        "timeline_range": {"start_us": 0, "end_us": 1_000_000},
        "volume": 1.0,
        "opacity": 0.75,
        "speed": 1.25 if asset_kind == "video" else 1.0,
        "style_preset": "title.primary",
        "transform": {
            "x": 10.0,
            "y": 20.0,
            "scale_x": 1.1,
            "scale_y": 1.1,
            "rotation_deg": 5.0,
        },
        "keyframes": [],
        "provenance": {"source_id": "media/source.mp4", "source_fingerprint": "source"},
    }
    value.update(changes)
    return value


def packaged_fixture():
    text = segment("text_001", "text", keyframes=[
        {"offset_us": 100_000, "property": "opacity", "value": 0.5},
    ])
    image = segment(
        "image_001", "image", asset_path="images/card.png",
        provenance={"source_id": "images/card.png", "source_fingerprint": "image"},
    )
    audio = segment("audio_001", "audio", keyframes=[
        {"offset_us": 200_000, "property": "volume", "value": 0.5},
    ])
    return {
        "version": "2.0",
        "video_id": "version_001",
        "parent_timeline_sha256": "c" * 64,
        "required_capabilities": sorted(CAPABILITIES),
        "tracks": [
            {"track_id": "title", "type": "text", "segments": [text]},
            {"track_id": "overlay", "type": "overlay", "segments": [image]},
            {"track_id": "voice", "type": "voice", "segments": [audio]},
        ],
        "transitions": [{
            "operation_id": "transition_001", "capability": "transition.crossfade",
            "preset": "crossfade", "start_us": 400_000, "end_us": 600_000,
        }],
        "effects": [{
            "operation_id": "effect_001", "capability": "effect.video_preset",
            "preset": "warm", "start_us": 0, "end_us": 1_000_000,
        }],
    }


def deterministic_draft_fixture(root: Path):
    source = root / "inputs" / "source.mp4"
    source.parent.mkdir()
    source.write_bytes(b"approved-source")
    drafts_root = root / "drafts"; drafts_root.mkdir()
    artifact = root / "artifacts" / "08_capcut"; artifact.mkdir(parents=True)
    specs = artifact / "specs"; specs.mkdir()
    variants = []
    for index in range(1, 6):
        variant_id = f"version_{index:03d}"
        spec = specs / f"{variant_id}.json"; spec.write_text(json.dumps({"variant_id": variant_id}), encoding="utf-8")
        check = specs / f"{variant_id}.check.json"; check.write_text(json.dumps({"ok": True, "write": False}), encoding="utf-8")
        variants.append({
            "variant_id": variant_id, "draft_name": f"draft_{index:03d}",
            "spec_path": spec.relative_to(root).as_posix(), "spec_sha256": hashlib.sha256(spec.read_bytes()).hexdigest(),
            "check_path": check.relative_to(root).as_posix(), "check_sha256": hashlib.sha256(check.read_bytes()).hexdigest(),
        })
    handoff = {"profile": {"drafts_root": str(drafts_root), "runtime": {"requested_path": "/unused/capcut-cli"}}, "variants": variants}

    def compile_draft(_spec_path, staged_path, _profile, *, allowed_root):
        if staged_path.parent != allowed_root:
            raise AssertionError("staged draft outside staging root")
        draft_id = f"timeline-{staged_path.name.replace('_', '-')}"
        timeline = {"id": draft_id, "name": staged_path.name, "duration": 1, "tracks": [{} for _ in range(7)], "materials": {}}
        nested = staged_path / "Timelines" / draft_id; nested.mkdir(parents=True)
        for path in (staged_path / "draft_info.json", staged_path / "template-2.tmp", nested / "draft_info.json", nested / "template-2.tmp"):
            path.write_text(json.dumps(timeline), encoding="utf-8")
        (staged_path / "draft_meta_info.json").write_text(json.dumps({"draft_id": draft_id, "draft_name": staged_path.name, "draft_fold_path": str(staged_path), "draft_json_file": str(staged_path / "draft_info.json")}), encoding="utf-8")
        (staged_path / "Timelines" / "project.json").write_text(json.dumps({"id": draft_id, "main_timeline_id": draft_id, "timelines": [{"id": draft_id}]}), encoding="utf-8")
        (staged_path / "timeline_layout.json").write_text(json.dumps({"dockItems": [{"timelineIds": [draft_id]}]}), encoding="utf-8")
        return {"ok": True, "draft_path": str(staged_path)}

    staging = artifact / "staging"; staging.mkdir()
    return handoff, drafts_root, staging, source, compile_draft


class CapCutAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.job = Path(self.temporary.name)
        (self.job / "images").mkdir()
        (self.job / "images" / "card.png").write_bytes(b"png")
        (self.job / "media").mkdir()
        (self.job / "media" / "source.mp4").write_bytes(b"media")

    def tearDown(self):
        self.temporary.cleanup()

    def test_profile_requires_exact_version_cli_and_template_hash(self):
        with self.assertRaisesRegex(ValueError, "CapCut profile"):
            verify_capcut_profile({
                "profile_id": "macos-capcut-9.1",
                "app_version": "9.1",
            })

    def test_spec_maps_only_portable_operations(self):
        spec = capcut_packaging_spec(
            packaged_fixture(), self.job, capcut_profile_fixture(),
        )

        self.assertEqual(spec["profile_id"], "macos-capcut-9.1")
        self.assertEqual(
            [operation["op"] for operation in spec["operations"]],
            ["text-style", "keyframe", "transition", "effect", "audio-fade"],
        )
        image = next(item for item in spec["items"] if item["ref"] == "overlay:image_001")
        self.assertEqual(image["type"], "image")
        self.assertEqual(image["path"], str((self.job / "images" / "card.png").resolve()))
        self.assertNotIn("jianying", str(spec).lower())

    def test_unverified_capability_is_rejected_before_compile(self):
        profile = capcut_profile_fixture()
        profile["capabilities"]["keyframe.transform"] = "implemented_unverified"

        with self.assertRaisesRegex(ValueError, "keyframe.transform"):
            capcut_packaging_spec(packaged_fixture(), self.job, profile)

    def test_alpha_keyframe_requires_export_verification(self):
        spec = capcut_packaging_spec(
            packaged_fixture(), self.job, capcut_profile_fixture(),
        )

        alpha = next(operation for operation in spec["operations"] if operation["op"] == "keyframe")
        self.assertTrue(alpha["requires_export_verification"])
        self.assertEqual(alpha["verification_reason"], "capcut_alpha_keyframe_render")

    def test_transform_keyframes_keep_time_order_after_uniform_scale_mapping(self):
        payload = packaged_fixture()
        payload["tracks"][0]["segments"][0]["keyframes"] = [
            {"offset_us": 100_000, "property": "scale_x", "value": 1.5},
            {"offset_us": 100_000, "property": "scale_y", "value": 1.5},
            {"offset_us": 200_000, "property": "x", "value": 30},
        ]

        spec = capcut_packaging_spec(payload, self.job, capcut_profile_fixture())

        keyframes = next(
            operation["keyframes"]
            for operation in spec["operations"]
            if operation["op"] == "keyframe"
        )
        self.assertEqual([frame["offset_us"] for frame in keyframes], [100_000, 200_000])
        self.assertEqual(
            [(frame["property"], frame["value"]) for frame in keyframes],
            [("scale", 1.5), ("x", 30.0)],
        )

    def test_profile_rejects_wildcard_mappings_and_incomplete_capabilities(self):
        profile = capcut_profile_fixture()
        profile["mappings"]["text.basic"] = "*"
        with self.assertRaisesRegex(ValueError, "CapCut profile"):
            verify_capcut_profile(profile)
        profile = capcut_profile_fixture()
        profile["capabilities"].pop("text.basic")
        with self.assertRaisesRegex(ValueError, "CapCut profile"):
            verify_capcut_profile(profile)

    def test_rejects_nonuniform_scale_and_asset_outside_job(self):
        payload = packaged_fixture()
        payload["tracks"][0]["segments"][0]["transform"]["scale_y"] = 2.0
        with self.assertRaises(ValueError):
            capcut_packaging_spec(payload, self.job, capcut_profile_fixture())
        payload = packaged_fixture()
        payload["tracks"][1]["segments"][0]["asset_path"] = "../outside.png"
        with self.assertRaises(ValueError):
            capcut_packaging_spec(payload, self.job, capcut_profile_fixture())

    def test_capabilities_returns_a_copy_of_the_verified_profile_statuses(self):
        profile = capcut_profile_fixture()
        statuses = capcut_capabilities(profile)
        statuses["text.basic"] = "unsupported"

        self.assertEqual(profile["capabilities"]["text.basic"], "verified_native")

    def test_five_draft_compile_is_gui_free_and_preserves_source_hash(self):
        from tiktok_remix.editor_handoff import _compile_and_validate_capcut_variants

        handoff, drafts_root, staging, source, compile_draft = deterministic_draft_fixture(self.job)
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        with mock.patch("tiktok_remix.editor_handoff.compile_capcut_draft", side_effect=compile_draft):
            drafts = _compile_and_validate_capcut_variants(self.job, handoff, drafts_root, staging)

        published = [drafts_root / variant["draft_name"] for variant in handoff["variants"]]
        self.assertTrue(all(path.is_dir() for path in published))
        self.assertEqual([item["draft_path"] for item in drafts], [str(path.resolve()) for path in published])
        self.assertTrue(all(len(item["draft_sha256"]) == 64 for item in drafts))
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_hash)

    def test_deterministic_failure_recovers_published_staged_and_root_index(self):
        from tiktok_remix.editor_handoff import _compile_and_validate_capcut_variants

        handoff, drafts_root, staging, _, compile_draft = deterministic_draft_fixture(self.job)
        root_index = drafts_root / "root_meta_info.json"
        root_index.write_text("before", encoding="utf-8")

        def register(draft, _profile):
            root_index.write_text(f"mutated:{draft.name}", encoding="utf-8")
            if draft.name == "draft_003":
                raise RuntimeError("injected_register_failure")

        with mock.patch("tiktok_remix.editor_handoff.compile_capcut_draft", side_effect=compile_draft), \
             mock.patch("tiktok_remix.editor_handoff._register_capcut_draft", side_effect=register):
            with self.assertRaisesRegex(RuntimeError, "injected_register_failure"):
                _compile_and_validate_capcut_variants(self.job, handoff, drafts_root, staging)

        self.assertFalse(any((drafts_root / variant["draft_name"]).exists() for variant in handoff["variants"]))
        self.assertFalse(any((staging / variant["draft_name"]).exists() for variant in handoff["variants"]))
        self.assertEqual(root_index.read_text(encoding="utf-8"), "before")
        recovery = list((self.job / "recovery" / "failed-drafts").glob("*/recovery.json"))
        self.assertEqual(len(recovery), 1)
        self.assertEqual(json.loads(recovery[0].read_text(encoding="utf-8"))["status"], "recovered_failed")
        self.assertFalse((staging / "capcut_root_meta_info.before").exists())

    def test_formal_spec_has_six_core_tracks_and_separate_packaging_elements(self):
        from tiktok_remix.capcut_adapter import formal_capcut_packaging_spec

        timeline = {
            "version": "2.0", "video_id": "version_001",
            "canvas": {"width": 1080, "height": 1920}, "duration_us": 4_000_000,
            "tracks": [
                {"track_id": "video_001", "type": "video", "segments": [{
                    "segment_id": "scene_001", "source_range": {"start_us": 0, "end_us": 4_000_000},
                    "timeline_range": {"start_us": 0, "end_us": 4_000_000}, "volume": 1.0,
                    "transform": {"x": 0.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation_deg": 0.0},
                    "provenance": {"source_id": "video_001", "source_fingerprint": "a" * 64},
                }]},
                {"track_id": "voice_001", "type": "voice", "segments": [{
                    "segment_id": "voice_001", "source_range": {"start_us": 0, "end_us": 4_000_000},
                    "timeline_range": {"start_us": 0, "end_us": 4_000_000}, "volume": 1.0,
                    "transform": {"x": 0.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation_deg": 0.0},
                    "provenance": {"source_id": "voice_001", "source_fingerprint": "b" * 64},
                }]},
                {"track_id": "music_001", "type": "music", "segments": [{
                    "segment_id": "music_001", "source_range": {"start_us": 0, "end_us": 4_000_000},
                    "timeline_range": {"start_us": 0, "end_us": 4_000_000}, "volume": 0.2,
                    "transform": {"x": 0.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation_deg": 0.0},
                    "provenance": {"source_id": "music_001", "source_fingerprint": "c" * 64},
                }]},
            ],
        }
        packaging = {
            "preview_mp4_capcut_main_track": False,
            "caption_motion": {"track_id": "caption_motion", "source_asset_id": "caption_001", "state": "portable_verified"},
            "dynamic_packaging": {"track_id": "dynamic_packaging", "state": "portable_verified"},
            "transition_motion": {
                "track_id": "transition_motion", "state": "portable_verified",
                "catalog_id": "tiktok_transition_motion_v1", "catalog_sha256": "9" * 64,
                "decisions": [{
                    "transition_id": "version_001:cut_001", "variant_id": "version_001",
                    "anchor_id": "cut_001", "anchor_us": 2_000_000,
                    "preset_id": "cut.directional_whip", "render_mode": "single_cut_overlay",
                    "state": "selected",
                }],
            },
            "preset": {"parameters": {"product_source_id": "image_001"}},
        }
        assets = {"assets": [
            {"asset_id": "voice_001", "kind": "voice", "file": "voice.wav", "sha256": "b" * 64},
            {"asset_id": "music_001", "kind": "music", "file": "music.mp3", "sha256": "c" * 64},
            {"asset_id": "caption_001", "kind": "caption", "file": "caption.srt", "sha256": "d" * 64},
            {"asset_id": "sfx_placeholder", "kind": "placeholder_silence", "file": "silence.wav", "sha256": "1" * 64},
        ]}
        sources = {"sources": [
            {"source_id": "video_001", "kind": "video", "original_path": "/source.mp4", "sha256": "a" * 64},
            {"source_id": "image_001", "kind": "image", "original_path": "/product.jpg", "sha256": "e" * 64},
        ]}
        timings = {"version": "2.0", "duration_us": 4_000_000, "segments": [
            {"segment_id": "seg_001", "start_us": 0, "end_us": 4_000_000, "duration_us": 4_000_000, "text": "Learn more about the product."},
        ]}
        profile = {
            "version": "1.0", "required_targets": ["capcut"],
            "optional_tracks": ["dedup_visual", "sticker"],
            "app": {"bundle_id": "com.lemon.lvoverseas", "version": "9.1.0"},
            "template": {"path": "/blank", "sha256": "f" * 64},
            "runtime": {"requested_path": "/capcut-cli", "resolved_path": "/dist/index.js", "version": "0.15.0", "sha256": "0" * 64},
        }

        spec = formal_capcut_packaging_spec(timeline, packaging, assets, profile, timings, sources)

        self.assertEqual(set(spec["logical_tracks"]), {
            "main_video", "caption_motion", "dynamic_packaging", "voiceover", "bgm", "sfx",
        })
        self.assertNotIn("dedup_visual", spec["logical_tracks"])
        self.assertNotIn("sticker", spec["logical_tracks"])
        self.assertFalse(spec["logical_tracks"]["main_video"]["flattened"])
        self.assertTrue(set(spec["logical_tracks"]["caption_motion"]["element_refs"]).isdisjoint(
            spec["logical_tracks"]["dynamic_packaging"]["element_refs"],
        ))
        self.assertEqual(
            spec["logical_tracks"]["caption_motion"]["timing_source"],
            "preview_only_proportional",
        )
        main_paths = [item["path"] for track in spec["compile_spec"]["tracks"] if track["name"] == "main_video" for item in track["items"]]
        self.assertEqual(main_paths, ["/source.mp4"])
        self.assertFalse(any("preview.mp4" in path or "hyperframes" in path for path in main_paths))
        native_sfx = [track for track in spec["compile_spec"]["tracks"] if track["name"] == "sfx"]
        self.assertEqual(len(native_sfx), 1)
        self.assertEqual(native_sfx[0]["items"][0]["path"], "silence.wav")
        self.assertEqual(native_sfx[0]["items"][0]["volume"], 0.0)
        self.assertEqual(spec["logical_tracks"]["sfx"]["native_track_names"], ["sfx"])
        self.assertEqual(spec["logical_tracks"]["sfx"]["state"], "placeholder_silence")

        legacy_non_sfx = [
            track for track in spec["compile_spec"]["tracks"] if track["name"] != "sfx"
        ]
        packaging.update({
            "selected_variant_id": "version_001",
            "sfx_packaging": {
                "state": "portable_verified",
                "decisions": [
                    {
                        "decision_id": "sfx_1111111111111111", "variant_id": "version_001",
                        "state": "selected", "asset_id": "sfx_click", "asset_sha256": "2" * 64,
                        "at_us": 100_000, "source_start_us": 0, "duration_us": 500_000,
                        "gain_db": -12.0,
                    },
                    {
                        "decision_id": "sfx_2222222222222222", "variant_id": "version_001",
                        "state": "selected", "asset_id": "sfx_chime", "asset_sha256": "3" * 64,
                        "at_us": 2_000_000, "source_start_us": 0, "duration_us": 750_000,
                        "gain_db": -6.0,
                    },
                    {
                        "decision_id": "sfx_3333333333333333", "variant_id": "version_002",
                        "state": "selected", "asset_id": "not_for_this_variant", "asset_sha256": "4" * 64,
                        "at_us": 0, "source_start_us": 0, "duration_us": 100_000,
                        "gain_db": -3.0,
                    },
                ],
            },
        })
        assets["assets"].extend((
            {"asset_id": "sfx_click", "kind": "sfx", "file": "click.mp3", "sha256": "2" * 64},
            {"asset_id": "sfx_chime", "kind": "sfx", "file": "chime.mp3", "sha256": "3" * 64},
        ))

        with_sfx = formal_capcut_packaging_spec(
            timeline, packaging, assets, profile, timings, sources,
        )

        native_sfx = next(
            track for track in with_sfx["compile_spec"]["tracks"] if track["name"] == "sfx"
        )
        self.assertEqual(native_sfx["items"], [
            {
                "ref": "sfx:sfx_1111111111111111", "path": "click.mp3",
                "start": 0.1, "duration": 0.5, "sourceStart": 0.0,
                "volume": 10 ** (-12.0 / 20),
            },
            {
                "ref": "sfx:sfx_2222222222222222", "path": "chime.mp3",
                "start": 2.0, "duration": 0.75, "sourceStart": 0.0,
                "volume": 10 ** (-6.0 / 20),
            },
        ])
        self.assertFalse(any(item["path"] == "silence.wav" for item in native_sfx["items"]))
        self.assertEqual(with_sfx["logical_tracks"]["sfx"]["state"], "event_clips")
        self.assertEqual(with_sfx["transition_motion"], {
            "track_id": "transition_motion",
            "packaging_state": "portable_verified",
            "native_verification_status": "not_verified_native",
            "catalog_id": "tiktok_transition_motion_v1",
            "catalog_sha256": "9" * 64,
            "decisions": [{
                "transition_id": "version_001:cut_001", "anchor_id": "cut_001",
                "anchor_us": 2_000_000, "preset_id": "cut.directional_whip",
                "render_mode": "single_cut_overlay", "state": "selected",
            }],
        })
        self.assertFalse(any(
            track["name"] == "transition_motion"
            for track in with_sfx["compile_spec"]["tracks"]
        ))
        self.assertEqual(
            [track for track in with_sfx["compile_spec"]["tracks"] if track["name"] != "sfx"],
            legacy_non_sfx,
        )

    def test_formal_spec_fails_closed_on_unverified_layer_or_non_mac_target(self):
        from tiktok_remix.capcut_adapter import formal_capcut_packaging_spec

        with self.assertRaisesRegex(ValueError, "caption_motion"):
            formal_capcut_packaging_spec(
                {"version": "2.0", "video_id": "v", "canvas": {"width": 1080, "height": 1920}, "duration_us": 1, "tracks": []},
                {"preview_mp4_capcut_main_track": False, "caption_motion": {"state": "pending_verification"}, "dynamic_packaging": {"state": "portable_verified"}},
                {"assets": []}, {"version": "1.0", "required_targets": ["capcut"]},
                {"version": "2.0", "duration_us": 1, "segments": []}, {"sources": []},
            )

    def test_handoff_binds_only_hash_verified_sfx_for_selected_variant(self):
        from tiktok_remix.editor_handoff import _selected_sfx_assets

        raw = self.job / "artifacts/07_compose/sfx-assets/sfx_click.mp3"
        raw.parent.mkdir(parents=True)
        raw.write_bytes(b"approved-sfx")
        digest = hashlib.sha256(raw.read_bytes()).hexdigest()
        packaging = {
            "selected_variant_id": "version_003",
            "sfx_packaging": {"decisions": [
                {
                    "decision_id": "sfx_1111111111111111", "variant_id": "version_003",
                    "state": "selected", "asset_id": "sfx_click", "asset_sha256": digest,
                },
                {
                    "decision_id": "sfx_2222222222222222", "variant_id": "version_002",
                    "state": "selected", "asset_id": "not_selected_variant", "asset_sha256": "0" * 64,
                },
            ]},
        }

        self.assertEqual(_selected_sfx_assets(self.job, packaging), [{
            "asset_id": "sfx_click", "kind": "sfx", "file": str(raw.resolve()),
            "sha256": digest, "size_bytes": raw.stat().st_size,
        }])

        raw.write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "SFX asset integrity"):
            _selected_sfx_assets(self.job, packaging)

    def test_formal_spec_rejects_any_capcut_version_except_9_1_0(self):
        from tiktok_remix.capcut_adapter import formal_capcut_packaging_spec

        with self.assertRaisesRegex(ValueError, "profile"):
            formal_capcut_packaging_spec(
                {"version": "2.0", "video_id": "v", "canvas": {"width": 1080, "height": 1920}, "duration_us": 1, "tracks": []},
                {"preview_mp4_capcut_main_track": False, "caption_motion": {"state": "portable_verified"}, "dynamic_packaging": {"state": "portable_verified"}, "transition_motion": {"state": "portable_verified"}},
                {"assets": []},
                {"version": "1.0", "required_targets": ["capcut"], "optional_tracks": [], "app": {"bundle_id": "com.lemon.lvoverseas", "version": "99.0"}, "template": {"path": "/blank", "sha256": "f" * 64}, "runtime": {"requested_path": "/cli", "resolved_path": "/cli", "version": "0.15.0", "sha256": "0" * 64}},
                {"version": "2.0", "duration_us": 1, "segments": []}, {"sources": []},
            )

    def test_runner_rejects_symlinked_output_before_writing_spec(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            job = root / "job"
            version = job / "render" / "run" / "versions" / "version_001"
            version.mkdir(parents=True)
            (job / "images").mkdir()
            (job / "images" / "card.png").write_bytes(b"image")
            (job / "media").mkdir()
            (job / "media" / "source.mp4").write_bytes(b"video")
            (version / "timeline.packaged.json").write_text(
                json.dumps(packaged_fixture()),
                encoding="utf-8",
            )
            template = root / "template"
            template.mkdir()
            profile = capcut_profile_fixture()
            (template / "capcut-profile.json").write_text(
                json.dumps(profile), encoding="utf-8",
            )
            outside = root / "outside"
            outside.mkdir()
            (version / "capcut").symlink_to(
                outside, target_is_directory=True,
            )
            registry = {
                "targets": {
                    "capcut": {
                        "profile_id": profile["profile_id"],
                        "template_sha256": profile["template_sha256"],
                    },
                },
            }

            with self.assertRaisesRegex(ValueError, "unsafe"):
                run_capcut_packaging(
                    version, job, registry, template,
                )

            self.assertFalse((outside / "packaging-spec.json").exists())

    def test_runner_rejects_symlinked_spec_before_any_output_write(self):
        version = (
            self.job / "render" / "run" / "versions" / "version_001"
        )
        output = version / "capcut"
        output.mkdir(parents=True)
        (version / "timeline.packaged.json").write_text(
            json.dumps(packaged_fixture()), encoding="utf-8",
        )
        outside = self.job / "outside-spec.json"
        outside.write_text("sentinel", encoding="utf-8")
        (output / "packaging-spec.json").symlink_to(outside)
        template = self.job / "template"
        template.mkdir()
        profile = capcut_profile_fixture()
        (template / "capcut-profile.json").write_text(
            json.dumps(profile), encoding="utf-8",
        )
        registry = {
            "targets": {
                "capcut": {
                    "profile_id": profile["profile_id"],
                    "template_sha256": profile["template_sha256"],
                },
            },
        }

        with self.assertRaisesRegex(ValueError, "unsafe CapCut output"):
            run_capcut_packaging(
                version, self.job, registry, template,
            )

        self.assertEqual(outside.read_text(encoding="utf-8"), "sentinel")
        self.assertTrue((output / "packaging-spec.json").is_symlink())

    def test_injected_executor_claiming_real_native_stays_unverified(self):
        version = (
            self.job / "render" / "run" / "versions" / "version_001"
        )
        version.mkdir(parents=True)
        (version / "timeline.packaged.json").write_text(
            json.dumps(packaged_fixture()), encoding="utf-8",
        )
        template = self.job / "template"
        template.mkdir()
        profile = capcut_profile_fixture()
        (template / "capcut-profile.json").write_text(
            json.dumps(profile), encoding="utf-8",
        )
        registry = {
            "targets": {
                "capcut": {
                    "profile_id": profile["profile_id"],
                    "template_sha256": profile["template_sha256"],
                },
            },
        }

        class FakeExecutor:
            real_native = True

            def __init__(self):
                self.calls = []

            def execute(self, spec, output_dir):
                self.calls.append(spec)
                draft = output_dir / "draft.native"
                draft.write_bytes(b"draft")
                export = output_dir / "alpha-export.mp4"
                export.write_bytes(b"export")
                mutation = {
                    "ref": spec["items"][0]["ref"],
                    "property": "text",
                    "before": "Native text",
                    "after": "Changed text",
                }
                readback = {
                    "items": spec["items"],
                    "operations": spec["operations"],
                }
                return {
                    "draft_path": str(draft),
                    "element_readback": readback,
                    "save_reopen": {
                        "saved": True,
                        "closed": True,
                        "reopened": True,
                        "readback": readback,
                        "mutation_requests": [mutation],
                        "mutation_saved": True,
                        "mutation_closed": True,
                        "mutation_reopened": True,
                        "mutation_readback": [mutation],
                    },
                    "alpha_export": {
                        "path": str(export),
                        "sha256": hashlib.sha256(
                            export.read_bytes(),
                        ).hexdigest(),
                    },
                }

        executor = FakeExecutor()
        result = run_capcut_packaging(
            version, self.job, registry, template, executor=executor,
        )

        self.assertEqual(len(executor.calls), 1)
        self.assertEqual(result["status"], "unverified")
        evidence = json.loads(
            (version / "capcut" / "native_evidence.json").read_text(),
        )
        self.assertEqual(evidence["status"], "unverified")
        self.assertEqual(
            evidence["element_readback"]["items"],
            executor.calls[0]["items"],
        )

    def test_precreated_capcut_evidence_is_replaced_by_blocked_result(self):
        version = (
            self.job / "render" / "run" / "versions" / "version_001"
        )
        output = version / "capcut"
        output.mkdir(parents=True)
        (version / "timeline.packaged.json").write_text(
            json.dumps(packaged_fixture()), encoding="utf-8",
        )
        (output / "native_evidence.json").write_text(json.dumps({
            "status": "verified",
            "draft_sha256": "a" * 64,
        }), encoding="utf-8")
        template = self.job / "template"
        template.mkdir()
        profile = capcut_profile_fixture()
        (template / "capcut-profile.json").write_text(
            json.dumps(profile), encoding="utf-8",
        )
        registry = {
            "targets": {
                "capcut": {
                    "profile_id": profile["profile_id"],
                    "template_sha256": profile["template_sha256"],
                },
            },
        }

        result = run_capcut_packaging(
            version, self.job, registry, template,
        )

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(json.loads(
            (output / "native_evidence.json").read_text(),
        )["reason"], "native_executor_required")

    def test_matcher_rejects_precreated_verified_native_evidence(self):
        version = (
            self.job / "render" / "run" / "versions" / "version_001"
        )
        output = version / "capcut"
        output.mkdir(parents=True)
        packaged = packaged_fixture()
        (version / "timeline.packaged.json").write_text(
            json.dumps(packaged), encoding="utf-8",
        )
        template = self.job / "template"
        template.mkdir()
        profile = capcut_profile_fixture()
        (template / "capcut-profile.json").write_text(
            json.dumps(profile), encoding="utf-8",
        )
        registry = {"targets": {"capcut": {
            "profile_id": profile["profile_id"],
            "template_sha256": profile["template_sha256"],
        }}}
        spec = capcut_packaging_spec(packaged, self.job, profile)
        spec_path = output / "packaging-spec.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        draft = output / "draft.native"
        draft.write_bytes(b"draft")
        export = output / "alpha-export.mp4"
        export.write_bytes(b"export")
        readback = {
            "items": spec["items"],
            "operations": spec["operations"],
        }
        mutation = {
            "ref": spec["items"][0]["ref"],
            "property": "text",
            "before": "Native text",
            "after": "Changed text",
        }
        (output / "native_evidence.json").write_text(json.dumps({
            "status": "verified",
            "profile_id": profile["profile_id"],
            "template_sha256": profile["template_sha256"],
            "spec_sha256": hashlib.sha256(spec_path.read_bytes()).hexdigest(),
            "draft_path": str(draft.resolve()),
            "draft_sha256": hashlib.sha256(draft.read_bytes()).hexdigest(),
            "element_readback": readback,
            "save_reopen": {
                "saved": True,
                "closed": True,
                "reopened": True,
                "readback": readback,
                "mutation_requests": [mutation],
                "mutation_saved": True,
                "mutation_closed": True,
                "mutation_reopened": True,
                "mutation_readback": [mutation],
            },
            "alpha_export": {
                "path": str(export.resolve()),
                "sha256": hashlib.sha256(export.read_bytes()).hexdigest(),
            },
        }), encoding="utf-8")

        self.assertFalse(capcut_native_evidence_matches(
            version, self.job, registry, template,
        ))


class RenderedMinimalDeliveryTests(unittest.TestCase):
    def test_rendered_delivery_finishes_without_capcut_gui(self):
        with tempfile.TemporaryDirectory() as temporary:
            job = init_job(Path(temporary), "minimal_delivery")
            job_payload = json.loads((job / "job.json").read_text())
            job_payload["extensions"] = {
                "delivery_mode": "rendered_minimal",
                "music_mode": "licensed_bgm",
                "selected_variant_id": "version_003",
            }
            (job / "job.json").write_text(json.dumps(job_payload))
            final_video = job / "renders/variants/version_003/hyperframes/preview.mp4"
            final_video.parent.mkdir(parents=True)
            final_video.write_bytes(b"rendered-video")
            (job / "artifacts/07_compose/packaging.json").write_text(json.dumps({
                "selected_variant_id": "version_003",
            }))
            (job / "artifacts/07_compose/render_report.json").write_text(json.dumps({
                "variants": [{
                    "variant_id": "version_003",
                    "hyperframes_preview": {
                        "path": final_video.relative_to(job).as_posix(),
                        "sha256": hashlib.sha256(final_video.read_bytes()).hexdigest(),
                    },
                }],
            }))
            (job / "artifacts/05_assets_audio").mkdir(parents=True, exist_ok=True)
            (job / "artifacts/05_assets_audio/asset_manifest.json").write_text(json.dumps({
                "assets": [{"asset_id": "music_001", "kind": "music", "licensed": True}],
            }))

            result = run_capcut_stage(job)

            self.assertEqual(result["status"], "completed")
            delivery = json.loads((job / "artifacts/08_capcut/delivery.json").read_text())
            self.assertEqual(delivery["mode"], "rendered_minimal")
            self.assertEqual(delivery["selected_variant_id"], "version_003")
            self.assertEqual(delivery["music"]["status"], "licensed")
            self.assertEqual(delivery["native_editor"]["status"], "not_run")
