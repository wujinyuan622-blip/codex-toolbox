import copy
import hashlib
import json
import math
import unittest
import tempfile
from pathlib import Path

from tiktok_remix.jianying_adapter import (
    jianying_packaging_manifest,
    packaging_snapshot_matches,
    verify_jianying_profile,
)
from tiktok_remix.jianying_ui import NativePackagingBackend
from tiktok_remix.editor_handoff import (
    jianying_native_evidence_matches,
    run_jianying_packaging,
)
from tiktok_remix.packaging_contract import PORTABLE_CAPABILITIES


CAPABILITIES = frozenset({
    "text.basic",
    "caption.basic_style",
    "sticker.image",
    "keyframe.transform",
    "speed.constant",
    "transition.crossfade",
    "effect.video_preset",
    "audio.fade",
})


def jianying_profile_fixture():
    profile = {
        "profile_id": "windows-jianying-runtime-profile",
        "executable_version": "10.7",
        "executable_sha256": "a" * 64,
        "locale": "zh-CN",
        "window_rect": [0, 0, 1920, 1080],
        "display_scale": 1.0,
        "capabilities": {name: "verified_native" for name in CAPABILITIES},
        "native_mappings": {
            name: {"selector": f"native-{name}"}
            for name in CAPABILITIES
        },
        "selectors": {
            name: {"auto_id": f"native-{name}"}
            for name in (
                "text_add", "text_editor", "caption_style_panel", "image_import",
                "sticker_track", "inspector_transform", "keyframe_add", "speed_input",
                "transition_search", "transition_apply", "effect_search", "effect_apply",
                "audio_fade_in", "audio_fade_out", "save_marker", "app_close",
                "app_launch_identity", "property_readback",
            )
        },
        "verification_tolerance": {"timing_us": 50_000},
        "profile_sha256": "",
        "evidence": {"native_test_sha256": "c" * 64},
    }
    profile["profile_sha256"] = hashlib.sha256(json.dumps(
        {key: value for key, value in profile.items() if key != "profile_sha256"},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")).hexdigest()
    return profile


def segment(segment_id, asset_kind, **changes):
    value = {
        "segment_id": segment_id,
        "asset_kind": asset_kind,
        "text": "Native text" if asset_kind == "text" else "",
        "source_range": {"start_us": 0, "end_us": 1_000_000},
        "timeline_range": {"start_us": 0, "end_us": 1_000_000},
        "volume": 1.0,
        "opacity": 0.75,
        "speed": 1.0,
        "style_preset": "title.primary",
        "transform": {
            "x": 10.0,
            "y": 20.0,
            "scale_x": 1.0,
            "scale_y": 1.0,
            "rotation_deg": 5.0,
        },
        "keyframes": [],
        "provenance": {
            "source_id": "media/source.mp4",
            "source_fingerprint": "source",
        },
    }
    value.update(changes)
    return value


def packaged_fixture():
    return {
        "version": "2.0",
        "video_id": "version_001",
        "parent_timeline_sha256": "d" * 64,
        "required_capabilities": sorted(CAPABILITIES),
        "tracks": [
            {
                "track_id": "title",
                "type": "text",
                "segments": [segment("text_001", "text")],
            },
            {
                "track_id": "caption",
                "type": "caption",
                "segments": [segment("caption_001", "text", text="字幕")],
            },
            {
                "track_id": "overlay",
                "type": "overlay",
                "segments": [segment(
                    "image_001", "image", asset_path="images/card.png",
                    provenance={
                        "source_id": "images/card.png",
                        "source_fingerprint": "image",
                    },
                )],
            },
            {
                "track_id": "video",
                "type": "video",
                "segments": [segment(
                    "video_001", "video", speed=1.25,
                    keyframes=[
                        {"offset_us": 100_000, "property": "x", "value": 20.0},
                    ],
                )],
            },
            {
                "track_id": "voice",
                "type": "voice",
                "segments": [segment(
                    "audio_001", "audio",
                    keyframes=[
                        {"offset_us": 0, "property": "volume", "value": 0.0},
                        {"offset_us": 200_000, "property": "volume", "value": 1.0},
                    ],
                )],
            },
        ],
        "transitions": [{
            "operation_id": "transition_001",
            "capability": "transition.crossfade",
            "preset": "crossfade",
            "start_us": 400_000,
            "end_us": 600_000,
        }],
        "effects": [{
            "operation_id": "effect_001",
            "capability": "effect.video_preset",
            "preset": "warm",
            "start_us": 0,
            "end_us": 1_000_000,
        }],
    }


def launch_identity(manifest, process_id):
    return {
        "process_id": process_id,
        "profile_id": manifest["profile_id"],
        "executable_version": manifest["executable_version"],
        "executable_sha256": manifest["executable_sha256"],
    }


def readback(manifest, process_id, elements):
    return {
        "launch_identity": launch_identity(manifest, process_id),
        "manifest_sha256": manifest["manifest_sha256"],
        "profile_sha256": manifest["profile_sha256"],
        "elements": copy.deepcopy(elements),
    }


def matching_snapshot(manifest):
    return {
        "executable_sha256": manifest["executable_sha256"],
        "profile_sha256": manifest["profile_sha256"],
        "manifest_sha256": manifest["manifest_sha256"],
        "initial_readback": readback(
            manifest, 101, manifest["expected_readback"],
        ),
        "first_save": {
            "marker_selector": copy.deepcopy(manifest["save_marker_selector"]),
            "evidence_sha256": "e" * 64,
        },
        "first_exit": {
            "process_id": 101,
            "exit_code": 0,
            "executable_sha256": manifest["executable_sha256"],
        },
        "first_reopen_readback": readback(
            manifest, 202, manifest["expected_readback"],
        ),
        "mutation_requests": copy.deepcopy(manifest["expected_mutations"]),
        "second_save": {
            "marker_selector": copy.deepcopy(manifest["save_marker_selector"]),
            "evidence_sha256": "f" * 64,
        },
        "second_exit": {
            "process_id": 202,
            "exit_code": 0,
            "executable_sha256": manifest["executable_sha256"],
        },
        "second_reopen_readback": readback(
            manifest, 303, manifest["expected_mutated_readback"],
        ),
    }


class JianYingAdapterTests(unittest.TestCase):
    def test_native_backend_protocol_supports_deterministic_fake(self):
        class FakeBackend:
            def __init__(self):
                self.calls = []

            def _record(self, name, element=None):
                self.calls.append((name, element))

            create_text = lambda self, value: self._record("create_text", value)
            apply_caption_style = lambda self, value: self._record("apply_caption_style", value)
            import_image = lambda self, value: self._record("import_image", value)
            apply_keyframes = lambda self, value: self._record("apply_keyframes", value)
            set_speed = lambda self, value: self._record("set_speed", value)
            apply_transition = lambda self, value: self._record("apply_transition", value)
            apply_effect = lambda self, value: self._record("apply_effect", value)
            apply_audio_fade = lambda self, value: self._record("apply_audio_fade", value)
            apply_mutation = lambda self, value: self._record("apply_mutation", value)
            read_packaging_properties = lambda self: {"elements": []}
            save = lambda self: self._record("save")
            close_application = lambda self: self._record("close_application")
            launch_application = lambda self: self._record("launch_application")

        backend = FakeBackend()
        backend.create_text({"text": "Learn more"})
        backend.close_application()
        backend.launch_application()

        self.assertIsInstance(backend, NativePackagingBackend)
        self.assertEqual(backend.calls, [
            ("create_text", {"text": "Learn more"}),
            ("close_application", None),
            ("launch_application", None),
        ])

    def test_profile_uses_canonical_registry_and_version_locked_identity(self):
        self.assertEqual(CAPABILITIES, PORTABLE_CAPABILITIES)
        profile = jianying_profile_fixture()
        verify_jianying_profile(profile)

        for field, value in (
            ("profile_id", "jianying-pro-10.7"),
            ("executable_version", "unavailable"),
            ("executable_version", "10.7.1"),
            ("executable_sha256", "A" * 64),
            ("profile_sha256", "B" * 64),
        ):
            with self.subTest(field=field, value=value):
                invalid = jianying_profile_fixture()
                invalid[field] = value
                with self.assertRaisesRegex(ValueError, field):
                    verify_jianying_profile(invalid)

    def test_profile_rejects_forged_well_formed_canonical_hash(self):
        profile = jianying_profile_fixture()
        profile["profile_sha256"] = "d" * 64

        with self.assertRaisesRegex(ValueError, "profile_sha256"):
            verify_jianying_profile(profile)

    def test_profile_rejects_missing_selector_status_and_nonfinite_numbers(self):
        profile = jianying_profile_fixture()
        del profile["selectors"]["property_readback"]
        with self.assertRaisesRegex(ValueError, "property_readback"):
            verify_jianying_profile(profile)

        profile = jianying_profile_fixture()
        profile["capabilities"]["audio.fade"] = "implemented_unverified"
        with self.assertRaisesRegex(ValueError, "audio.fade"):
            verify_jianying_profile(profile)

        profile = jianying_profile_fixture()
        profile["native_mappings"]["text.basic"] = "native.text"
        with self.assertRaisesRegex(ValueError, "native_mappings"):
            verify_jianying_profile(profile)

        profile = jianying_profile_fixture()
        profile["native_mappings"]["text.basic"] = {
            "*": "native.text",
        }
        with self.assertRaisesRegex(ValueError, "native_mappings"):
            verify_jianying_profile(profile)

        profile = jianying_profile_fixture()
        profile["selectors"]["text_add"] = "native-text-add"
        with self.assertRaisesRegex(ValueError, "text_add"):
            verify_jianying_profile(profile)

        for field, value in (
            ("display_scale", math.inf),
            ("display_scale", math.nan),
            ("window_rect", [0, 0, math.inf, 1080]),
            ("verification_tolerance", {"timing_us": math.inf}),
        ):
            with self.subTest(field=field):
                profile = jianying_profile_fixture()
                profile[field] = value
                with self.assertRaisesRegex(ValueError, field):
                    verify_jianying_profile(profile)

    def test_manifest_consumes_canonical_tracks_and_root_operations(self):
        packaged = packaged_fixture()
        manifest = jianying_packaging_manifest(
            packaged, Path("/job"), jianying_profile_fixture(),
        )

        self.assertEqual(manifest["schema_version"], "2")
        self.assertEqual(manifest["required_capabilities"], sorted(CAPABILITIES))
        self.assertEqual(
            {operation["capability"] for operation in manifest["operations"]},
            CAPABILITIES,
        )
        self.assertEqual(manifest["tracks"], packaged["tracks"])
        self.assertEqual(manifest["transitions"], packaged["transitions"])
        self.assertEqual(manifest["effects"], packaged["effects"])
        transition = next(
            item for item in manifest["operations"]
            if item["capability"] == "transition.crossfade"
        )
        effect = next(
            item for item in manifest["operations"]
            if item["capability"] == "effect.video_preset"
        )
        audio_fade = next(
            item for item in manifest["operations"]
            if item["capability"] == "audio.fade"
        )
        self.assertEqual(transition["parameters"]["preset"], "crossfade")
        self.assertEqual(effect["parameters"]["preset"], "warm")
        self.assertEqual(audio_fade["parameters"]["keyframes"], [
            {"offset_us": 0, "value": 0.0},
            {"offset_us": 200_000, "value": 1.0},
        ])
        self.assertIn("images/card.png", manifest["media_references"])

    def test_manifest_validates_canonical_shape_before_profile(self):
        packaged = packaged_fixture()
        packaged["unknown"] = True
        invalid_profile = {}

        with self.assertRaisesRegex(ValueError, "top-level"):
            jianying_packaging_manifest(packaged, Path("/job"), invalid_profile)

    def test_manifest_rejects_required_audio_fade_without_parameters(self):
        packaged = packaged_fixture()
        packaged["tracks"][-1]["segments"][0]["keyframes"] = []

        with self.assertRaisesRegex(ValueError, "audio.fade parameters"):
            jianying_packaging_manifest(
                packaged, Path("/job"), jianying_profile_fixture(),
            )

    def test_manifest_rejects_ambiguous_duplicate_element_refs(self):
        packaged = packaged_fixture()
        packaged["tracks"][0]["segments"].append(
            copy.deepcopy(packaged["tracks"][0]["segments"][0]),
        )

        with self.assertRaisesRegex(ValueError, "duplicate element ref"):
            jianying_packaging_manifest(
                packaged, Path("/job"), jianying_profile_fixture(),
            )

    def test_expected_elements_plus_all_true_is_not_persistence_evidence(self):
        manifest = jianying_packaging_manifest(
            packaged_fixture(), Path("/job"), jianying_profile_fixture(),
        )
        snapshot = {
            "executable_sha256": manifest["executable_sha256"],
            "profile_sha256": manifest["profile_sha256"],
            "manifest_sha256": manifest["manifest_sha256"],
            "elements": copy.deepcopy(manifest["expected_readback"]),
            "verification": {
                "process_restarts": True,
                "mutations_persisted": True,
                "save_marker": True,
                "is_enabled": True,
            },
        }

        self.assertFalse(packaging_snapshot_matches(manifest, snapshot))

    def test_snapshot_requires_structured_two_reopen_mutation_evidence(self):
        manifest = jianying_packaging_manifest(
            packaged_fixture(), Path("/job"), jianying_profile_fixture(),
        )
        snapshot = matching_snapshot(manifest)
        self.assertTrue(packaging_snapshot_matches(manifest, snapshot))

        mutations = (
            ("missing_stage", lambda value: value.pop("first_reopen_readback")),
            (
                "same_process",
                lambda value: value["first_reopen_readback"]["launch_identity"].update(
                    process_id=101,
                ),
            ),
            (
                "uppercase_save_evidence",
                lambda value: value["first_save"].update(
                    evidence_sha256="E" * 64,
                ),
            ),
            (
                "reused_save_evidence",
                lambda value: value["second_save"].update(
                    evidence_sha256=value["first_save"]["evidence_sha256"],
                ),
            ),
            (
                "forged_mutation",
                lambda value: value["mutation_requests"][0].update(after="forged"),
            ),
            (
                "unchanged_second_readback",
                lambda value: value["second_reopen_readback"].update(
                    elements=copy.deepcopy(manifest["expected_readback"]),
                ),
            ),
            (
                "extra_element",
                lambda value: value["second_reopen_readback"]["elements"].append(
                    {"ref": "unexpected"},
                ),
            ),
            (
                "missing_element",
                lambda value: value["second_reopen_readback"]["elements"].pop(),
            ),
        )
        for name, mutate in mutations:
            with self.subTest(name=name):
                invalid = matching_snapshot(manifest)
                mutate(invalid)
                self.assertFalse(packaging_snapshot_matches(manifest, invalid))

    def test_runner_rejects_symlinked_output_before_writing_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            job = root / "job"
            version = job / "render" / "run" / "versions" / "version_001"
            version.mkdir(parents=True)
            (version / "timeline.packaged.json").write_text(
                json.dumps(packaged_fixture()), encoding="utf-8",
            )
            profile = jianying_profile_fixture()
            profile_path = root / "jianying-profile.json"
            profile_path.write_text(json.dumps(profile), encoding="utf-8")
            outside = root / "outside"
            outside.mkdir()
            (version / "jianying").symlink_to(
                outside, target_is_directory=True,
            )
            registry = {
                "targets": {
                    "jianying": {
                        "profile_id": profile["profile_id"],
                        "app": {"version": profile["executable_version"]},
                    },
                },
            }

            with self.assertRaisesRegex(ValueError, "unsafe"):
                run_jianying_packaging(
                    version, job, registry, profile_path,
                )

            self.assertFalse(
                (outside / "packaging-manifest.json").exists(),
            )

    def test_runner_rejects_symlinked_manifest_before_any_output_write(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            job = root / "job"
            version = job / "render" / "run" / "versions" / "version_001"
            output = version / "jianying"
            output.mkdir(parents=True)
            (version / "timeline.packaged.json").write_text(
                json.dumps(packaged_fixture()), encoding="utf-8",
            )
            outside = root / "outside-manifest.json"
            outside.write_text("sentinel", encoding="utf-8")
            (output / "packaging-manifest.json").symlink_to(outside)
            profile = jianying_profile_fixture()
            profile_path = root / "jianying-profile.json"
            profile_path.write_text(json.dumps(profile), encoding="utf-8")
            registry = {
                "targets": {
                    "jianying": {
                        "profile_id": profile["profile_id"],
                        "app": {"version": profile["executable_version"]},
                    },
                },
            }

            with self.assertRaisesRegex(ValueError, "unsafe JianYing output"):
                run_jianying_packaging(
                    version, job, registry, profile_path,
                )

            self.assertEqual(
                outside.read_text(encoding="utf-8"), "sentinel",
            )
            self.assertTrue(
                (output / "packaging-manifest.json").is_symlink(),
            )

    def test_matcher_rejects_symlinked_native_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            job = root / "job"
            version = job / "render" / "run" / "versions" / "version_001"
            output = version / "jianying"
            output.mkdir(parents=True)
            (version / "timeline.packaged.json").write_text(
                json.dumps(packaged_fixture()), encoding="utf-8",
            )
            profile = jianying_profile_fixture()
            profile_path = root / "jianying-profile.json"
            profile_path.write_text(json.dumps(profile), encoding="utf-8")
            registry = {
                "targets": {
                    "jianying": {
                        "profile_id": profile["profile_id"],
                        "app": {"version": profile["executable_version"]},
                    },
                },
            }
            manifest = jianying_packaging_manifest(
                packaged_fixture(), job, profile,
            )
            (output / "packaging-manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8",
            )
            outside = root / "native-evidence.json"
            outside.write_text(json.dumps({
                "status": "verified",
                "snapshot": matching_snapshot(manifest),
            }), encoding="utf-8")
            (output / "native_evidence.json").symlink_to(outside)

            self.assertFalse(jianying_native_evidence_matches(
                version, job, registry, profile_path,
            ))

    def test_matcher_rejects_precreated_verified_native_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            job = root / "job"
            version = (
                job / "render" / "run" / "versions" / "version_001"
            )
            output = version / "jianying"
            output.mkdir(parents=True)
            packaged = packaged_fixture()
            (version / "timeline.packaged.json").write_text(
                json.dumps(packaged), encoding="utf-8",
            )
            profile = jianying_profile_fixture()
            profile_path = root / "jianying-profile.json"
            profile_path.write_text(
                json.dumps(profile), encoding="utf-8",
            )
            registry = {"targets": {"jianying": {
                "profile_id": profile["profile_id"],
                "app": {"version": profile["executable_version"]},
            }}}
            manifest = jianying_packaging_manifest(
                packaged, job, profile,
            )
            (output / "packaging-manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8",
            )
            (output / "native_evidence.json").write_text(json.dumps({
                "status": "verified",
                "snapshot": matching_snapshot(manifest),
            }), encoding="utf-8")

            self.assertFalse(jianying_native_evidence_matches(
                version, job, registry, profile_path,
            ))

    def test_injected_backend_claiming_real_native_stays_unverified(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            job = root / "job"
            version = job / "render" / "run" / "versions" / "version_001"
            version.mkdir(parents=True)
            (version / "timeline.packaged.json").write_text(
                json.dumps(packaged_fixture()), encoding="utf-8",
            )
            profile = jianying_profile_fixture()
            profile_path = root / "jianying-profile.json"
            profile_path.write_text(json.dumps(profile), encoding="utf-8")
            registry = {
                "targets": {
                    "jianying": {
                        "profile_id": profile["profile_id"],
                        "app": {"version": profile["executable_version"]},
                    },
                },
            }

            manifest = jianying_packaging_manifest(
                packaged_fixture(), job, profile,
            )
            snapshot = matching_snapshot(manifest)

            class FakeBackend:
                real_native = True

                def __init__(self):
                    self.calls = []
                    self.readbacks = iter([
                        snapshot["initial_readback"],
                        snapshot["first_reopen_readback"],
                        snapshot["second_reopen_readback"],
                    ])
                    self.saves = iter([
                        snapshot["first_save"],
                        snapshot["second_save"],
                    ])
                    self.exits = iter([
                        snapshot["first_exit"],
                        snapshot["second_exit"],
                    ])

                def record(self, name, value=None):
                    self.calls.append((name, value))

                create_text = lambda self, value: self.record("create_text", value)
                apply_caption_style = lambda self, value: self.record("apply_caption_style", value)
                import_image = lambda self, value: self.record("import_image", value)
                apply_keyframes = lambda self, value: self.record("apply_keyframes", value)
                set_speed = lambda self, value: self.record("set_speed", value)
                apply_transition = lambda self, value: self.record("apply_transition", value)
                apply_effect = lambda self, value: self.record("apply_effect", value)
                apply_audio_fade = lambda self, value: self.record("apply_audio_fade", value)
                apply_mutation = lambda self, value: self.record("apply_mutation", value)
                read_packaging_properties = lambda self: next(self.readbacks)
                save = lambda self: next(self.saves)
                close_application = lambda self: next(self.exits)
                launch_application = lambda self: {}

            backend = FakeBackend()
            result = run_jianying_packaging(
                version, job, registry, profile_path, backend=backend,
            )
            written_manifest = json.loads(
                (
                    version / "jianying" / "packaging-manifest.json"
                ).read_text(),
            )

            dispatched = [
                name for name, _ in backend.calls
                if name != "apply_mutation"
            ]
            self.assertEqual(
                len(dispatched), len(written_manifest["operations"]),
            )
            self.assertEqual(result["status"], "unverified")
            self.assertEqual(
                json.loads(
                    (
                        version / "jianying" / "native_evidence.json"
                    ).read_text(),
                )["status"],
                "unverified",
            )


if __name__ == "__main__":
    unittest.main()
