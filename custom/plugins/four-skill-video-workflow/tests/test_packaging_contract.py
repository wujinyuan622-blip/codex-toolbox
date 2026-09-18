import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tiktok_remix.packaging_contract import (
    PORTABLE_CAPABILITIES,
    load_packaging_inputs,
    load_capability_registry,
    resolve_compatibility,
    validate_packaged_timeline,
    write_compatibility,
)
from tiktok_remix.io import atomic_write_json, atomic_write_text
from tiktok_remix.framework import schema_matches


ROOT = Path(__file__).parents[1]


def valid_segment(**changes):
    segment = {
        "segment_id": "cta_001",
        "asset_kind": "text",
        "text": "Learn more",
        "source_range": {"start_us": 0, "end_us": 2_000_000},
        "timeline_range": {"start_us": 7_000_000, "end_us": 9_000_000},
        "volume": 1.0,
        "opacity": 1.0,
        "speed": 1.0,
        "style_preset": "cta.primary",
        "transform": {
            "x": 0,
            "y": 500,
            "scale_x": 1,
            "scale_y": 1,
            "rotation_deg": 0,
        },
        "keyframes": [],
        "provenance": {
            "source_id": "text",
            "source_fingerprint": "approved-script-hash",
        },
    }
    segment.update(changes)
    return segment


def valid_timeline(**changes):
    payload = {
        "version": "2.0",
        "video_id": "version_001",
        "parent_timeline_sha256": "a" * 64,
        "required_capabilities": ["text.basic"],
        "tracks": [
            {
                "track_id": "text_001",
                "type": "text",
                "segments": [valid_segment()],
            }
        ],
        "transitions": [],
        "effects": [],
    }
    payload.update(changes)
    return payload


def verified_registry(operation="text.basic"):
    def target(profile_id, app_name, app_version, capabilities):
        return {
            "profile_id": profile_id,
            "app": {"name": app_name, "version": app_version},
            "adapter": {"name": "test-adapter", "version": "1.0"},
            "template_sha256": "a" * 64,
            "environment": {"os": "test-os"},
            "capabilities": capabilities,
            "native_mappings": {},
            "evidence_hashes": {"test_sha256": "b" * 64},
            "verified_at": "2026-07-29T00:00:00Z",
        }

    editor_capabilities = {name: "unsupported" for name in PORTABLE_CAPABILITIES}
    editor_capabilities[operation] = "verified_native"
    return {
        "version": "1.0",
        "targets": {
            "hyperframes": target(
                "hyperframes-0.1.2", "HyperFrames", "0.1.2", {
                    name: "preview_supported" if name == operation else "unknown"
                    for name in PORTABLE_CAPABILITIES
                },
            ),
            "capcut": target(
                "macos-capcut-9.1", "CapCut", "9.1", editor_capabilities.copy(),
            ),
            "jianying": target(
                "windows-jianying-runtime-profile", "JianYing", "10.7", editor_capabilities.copy(),
            ),
        },
    }


class PackagingContractTests(unittest.TestCase):
    def test_compatibility_requires_verified_native_on_both_editors(self):
        registry = verified_registry()
        registry["targets"]["capcut"]["capabilities"]["text.basic"] = "implemented_unverified"
        registry["targets"]["jianying"]["capabilities"]["text.basic"] = "unsupported"

        report = resolve_compatibility(["text.basic"], registry)

        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["unsupported"], [
            {
                "operation": "text.basic",
                "target": "capcut",
                "status": "implemented_unverified",
            },
            {
                "operation": "text.basic",
                "target": "jianying",
                "status": "unsupported",
            },
        ])

    def test_compatibility_passes_only_with_preview_and_two_native_gates(self):
        report = resolve_compatibility(["text.basic"], verified_registry())

        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["unsupported"], [])

    def test_compatibility_rejects_unknown_required_capability(self):
        with self.assertRaisesRegex(ValueError, "portable capability"):
            resolve_compatibility(["browser.freeform"], verified_registry())

    def test_verified_native_rejects_a_runtime_supplied_editor_version(self):
        registry = verified_registry()
        registry["targets"]["jianying"]["app"]["version"] = "runtime-supplied"

        with self.assertRaisesRegex(ValueError, "capability registry"):
            resolve_compatibility(["text.basic"], registry)

    def test_registry_rejects_non_string_template_hash(self):
        registry = verified_registry()
        registry["targets"]["capcut"]["template_sha256"] = []

        with self.assertRaisesRegex(ValueError, "capability registry"):
            resolve_compatibility(["text.basic"], registry)

    def test_registry_rejects_nonexistent_utc_timestamp(self):
        registry = verified_registry()
        registry["targets"]["capcut"]["verified_at"] = "2026-99-99T99:99:99Z"

        with self.assertRaisesRegex(ValueError, "capability registry"):
            resolve_compatibility(["text.basic"], registry)

    def test_registry_requires_exact_targets_profiles_and_capabilities(self):
        registry = verified_registry()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "registry.json"
            path.write_text(json.dumps(registry), encoding="utf-8")
            self.assertEqual(load_capability_registry(path), registry)
            del registry["targets"]["capcut"]["evidence_hashes"]
            path.write_text(json.dumps(registry), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "capability registry"):
                load_capability_registry(path)

    def test_registry_rejects_non_hex_evidence_and_wildcard_mappings(self):
        registry = verified_registry()
        registry["targets"]["capcut"]["evidence_hashes"]["test_sha256"] = "upper" * 16
        with self.assertRaisesRegex(ValueError, "capability registry"):
            resolve_compatibility(["text.basic"], registry)
        registry = verified_registry()
        registry["targets"]["capcut"]["native_mappings"] = {"*": {}}
        with self.assertRaisesRegex(ValueError, "capability registry"):
            resolve_compatibility(["text.basic"], registry)
        registry = verified_registry()
        registry["targets"]["capcut"]["native_mappings"] = {"text.basic": {"*": "text"}}
        with self.assertRaisesRegex(ValueError, "capability registry"):
            resolve_compatibility(["text.basic"], registry)

    def test_committed_capability_registry_blocks_text_basic(self):
        registry = load_capability_registry(
            ROOT / "skills" / "tiktok-smart-remixer" / "references" / "native-capability-registry.json"
        )
        self.assertEqual(resolve_compatibility(["text.basic"], registry)["status"], "blocked")

    def test_example_profile_is_accepted_as_a_blocked_capcut_target(self):
        registry = verified_registry()
        registry["targets"]["capcut"] = json.loads((
            ROOT / "skills" / "tiktok-smart-remixer" / "references" / "native-capability-profile.example.json"
        ).read_text(encoding="utf-8"))

        report = resolve_compatibility(["text.basic"], registry)

        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["unsupported"], [{
            "operation": "text.basic",
            "target": "capcut",
            "status": "implemented_unverified",
        }])

    def test_write_compatibility_uses_version_directory(self):
        report = resolve_compatibility(["text.basic"], verified_registry())
        with tempfile.TemporaryDirectory() as temporary:
            version_dir = Path(temporary) / "version_001"
            path = write_compatibility(version_dir, report)

            self.assertEqual(path, version_dir / "compatibility.json")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), report)

    def test_known_capability_is_accepted_and_unknown_is_rejected(self):
        payload = {
            "version": "2.0",
            "video_id": "version_001",
            "parent_timeline_sha256": "a" * 64,
            "required_capabilities": ["text.basic"],
            "tracks": [],
            "transitions": [],
            "effects": [],
        }
        validate_packaged_timeline(payload)
        payload["required_capabilities"] = ["browser.freeform"]
        with self.assertRaisesRegex(ValueError, "portable capability"):
            validate_packaged_timeline(payload)

    def test_packaged_timeline_rejects_editor_ids_and_missing_parent_hash(self):
        payload = {
            "version": "2.0",
            "video_id": "version_001",
            "parent_timeline_sha256": "",
            "required_capabilities": ["text.basic"],
            "tracks": [],
            "transitions": [],
            "effects": [],
        }
        with self.assertRaisesRegex(ValueError, "parent timeline"):
            validate_packaged_timeline(payload)
        payload["parent_timeline_sha256"] = "a" * 64
        payload["capcut_effect_id"] = "forbidden"
        with self.assertRaisesRegex(ValueError, "editor-specific"):
            validate_packaged_timeline(payload)

    def test_packaging_inputs_are_job_relative_and_schema_shaped(self):
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary)
            (job / "templates").mkdir()
            (job / "templates" / "packaging.json").write_text(json.dumps({
                "version": "1.0",
                "template_id": "portable-product-v1",
                "operations": [],
            }))
            (job / "templates" / "visual-style.json").write_text(json.dumps({
                "version": "1.0",
                "style_id": "test-style",
                "colors": {"primary": "#FF0050", "text": "#FFFFFF"},
                "font_family": "Arial",
                "safe_area": {"top": 120, "right": 80, "bottom": 320, "left": 80},
            }))
            packaging, style = load_packaging_inputs(job)
            self.assertEqual(packaging["template_id"], "portable-product-v1")
            self.assertEqual(style["style_id"], "test-style")

    def test_packaged_timeline_requires_exact_top_level_shape(self):
        payload = valid_timeline()
        validate_packaged_timeline(payload)
        payload["unexpected"] = True
        with self.assertRaisesRegex(ValueError, "top-level"):
            validate_packaged_timeline(payload)

    def test_segment_rejects_invalid_ranges_transform_and_speed(self):
        payload = valid_timeline()
        segment = payload["tracks"][0]["segments"][0]
        for field, invalid in (
            ("source_range", {"start_us": 1, "end_us": 1}),
            ("timeline_range", {"start_us": 2, "end_us": 1}),
            ("opacity", 1.1),
            ("speed", 0),
        ):
            with self.subTest(field=field):
                candidate = valid_timeline()
                candidate["tracks"][0]["segments"][0][field] = invalid
                with self.assertRaises(ValueError):
                    validate_packaged_timeline(candidate)
        segment["transform"]["scale_y"] = 2
        with self.assertRaisesRegex(ValueError, "uniform scale"):
            validate_packaged_timeline(payload)

    def test_segment_rejects_unsafe_asset_path_and_unsorted_keyframes(self):
        payload = valid_timeline()
        payload["tracks"][0]["segments"][0]["asset_path"] = "../outside.png"
        with self.assertRaisesRegex(ValueError, "relative asset path"):
            validate_packaged_timeline(payload)
        payload = valid_timeline()
        payload["tracks"][0]["segments"][0]["keyframes"] = [
            {"offset_us": 2, "property": "x", "value": 1},
            {"offset_us": 1, "property": "x", "value": 2},
        ]
        with self.assertRaisesRegex(ValueError, "keyframe offsets"):
            validate_packaged_timeline(payload)

    def test_schema_objects_are_closed_and_describe_portable_segments(self):
        for name in ("packaging-template", "visual-style", "packaged-timeline"):
            schema = json.loads((ROOT / "schemas" / f"{name}.schema.json").read_text())
            self.assertFalse(schema["additionalProperties"])
        schema = json.loads((ROOT / "schemas" / "packaged-timeline.schema.json").read_text())
        segment = schema["$defs"]["segment"]
        self.assertFalse(segment["additionalProperties"])
        self.assertTrue({"asset_kind", "opacity", "speed", "keyframes"} <= set(segment["required"]))

    def test_atomic_write_json_creates_parent_and_keeps_valid_json(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "nested" / "payload.json"
            atomic_write_json(path, {"status": "ready"})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"status": "ready"})

    def test_atomic_writes_do_not_follow_a_fixed_tmp_symlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.txt"
            source.write_text("do-not-truncate", encoding="utf-8")
            target = root / "result.json"
            target.with_name("result.json.tmp").symlink_to(source)

            atomic_write_json(target, {"status": "ready"})

            self.assertEqual(source.read_text(encoding="utf-8"), "do-not-truncate")
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"status": "ready"})
            self.assertTrue(target.with_name("result.json.tmp").is_symlink())

    def test_atomic_write_text_cleans_only_its_random_temp_on_replace_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "result.txt"
            fixed = root / "result.txt.tmp"
            fixed.write_text("unowned", encoding="utf-8")
            with patch("tiktok_remix.io.os.replace", side_effect=OSError("replace failed")):
                with self.assertRaisesRegex(OSError, "replace failed"):
                    atomic_write_text(target, "payload")

            self.assertEqual(fixed.read_text(encoding="utf-8"), "unowned")
            self.assertEqual(list(root.iterdir()), [fixed])

    def test_transitions_and_effects_accept_only_portable_timed_operations(self):
        payload = valid_timeline(
            transitions=[{
                "operation_id": "transition_001",
                "capability": "transition.crossfade",
                "preset": "crossfade",
                "start_us": 7_000_000,
                "end_us": 9_000_000,
            }],
            effects=[{
                "operation_id": "effect_001",
                "capability": "effect.video_preset",
                "preset": "warm",
                "start_us": 0,
                "end_us": 2_000_000,
            }],
        )
        validate_packaged_timeline(payload)
        payload["effects"][0]["capability"] = "browser.freeform"
        with self.assertRaisesRegex(ValueError, "portable capability"):
            validate_packaged_timeline(payload)
        payload = valid_timeline(transitions=[{
            "operation_id": "transition_001",
            "capability": "transition.crossfade",
            "preset": "crossfade",
            "start_us": 7_000_000,
            "end_us": 9_000_000,
            "capcut_draft_path": "/tmp/CapCut/project",
        }])
        with self.assertRaisesRegex(ValueError, "editor-specific"):
            validate_packaged_timeline(payload)
        payload = valid_timeline(effects=[{
            "operation_id": "effect_001",
            "capability": "effect.video_preset",
            "preset": "capcut-warm",
            "start_us": 0,
            "end_us": 2_000_000,
        }])
        with self.assertRaisesRegex(ValueError, "editor-specific"):
            validate_packaged_timeline(payload)

    def test_unhashable_required_capabilities_raise_value_error(self):
        for capability in (["text.basic"], {"name": "text.basic"}):
            with self.subTest(capability=capability):
                with self.assertRaisesRegex(ValueError, "portable capability"):
                    validate_packaged_timeline(valid_timeline(
                        required_capabilities=[capability],
                    ))

    def test_nested_unknown_capability_is_rejected_before_shape_validation(self):
        payload = valid_timeline()
        payload["tracks"][0]["segments"][0]["provenance"]["capability"] = "browser.freeform"
        with self.assertRaisesRegex(ValueError, "portable capability"):
            validate_packaged_timeline(payload)

    def test_schema_enumerates_runtime_capabilities_and_closed_operations(self):
        schema = json.loads((ROOT / "schemas" / "packaged-timeline.schema.json").read_text())
        self.assertEqual(schema["$defs"]["capability"]["enum"], sorted(PORTABLE_CAPABILITIES))
        for name in ("transitions", "effects"):
            operation = schema["$defs"][f"{name[:-1]}_operation"]
            self.assertFalse(operation["additionalProperties"])
            self.assertEqual(
                set(operation["required"]),
                {"operation_id", "capability", "preset", "start_us", "end_us"},
            )

    def test_packaging_template_schema_closes_capabilities_to_the_portable_set(self):
        schema = json.loads((ROOT / "schemas" / "packaging-template.schema.json").read_text())
        capability = schema["properties"]["operations"]["items"]["properties"]["capability"]
        self.assertEqual(capability["enum"], sorted(PORTABLE_CAPABILITIES))
        self.assertNotIn("browser.freeform", capability["enum"])

    def test_formal_hyperframes_presets_are_versioned_and_closed(self):
        packaging_schema = json.loads((ROOT / "schemas" / "packaging-template.schema.json").read_text())
        formal_packaging = {
            "version": "2.0", "preset_id": "tiktok_shop_warm_product", "revision": 1,
            "parameters": {"product_source_id": "image_006"},
        }
        self.assertTrue(schema_matches(formal_packaging, packaging_schema))
        formal_packaging["parameters"]["html"] = "<script>alert(1)</script>"
        self.assertFalse(schema_matches(formal_packaging, packaging_schema))

        style_schema = json.loads((ROOT / "schemas" / "visual-style.schema.json").read_text())
        formal_style = {
            "version": "2.0", "preset_id": "shampoo_warm_botanical", "revision": 1,
            "parameters": {
                "colors": {"background": "#FFF7E8", "primary": "#2E6B45", "accent": "#A86F1D", "caption_fill": "#E95A8B", "caption_outline": "#FFFFFF", "text": "#3B2A1F"},
                "font_family": "Arial",
                "safe_area": {"top": 120, "right": 80, "bottom": 320, "left": 80},
            },
        }
        self.assertTrue(schema_matches(formal_style, style_schema["anyOf"][1]))
        formal_style["parameters"]["css"] = "body{}"
        self.assertFalse(schema_matches(formal_style, style_schema["anyOf"][1]))

    def test_segment_style_preset_rejects_editor_specific_reference(self):
        payload = valid_timeline()
        payload["tracks"][0]["segments"][0]["style_preset"] = "jianying-title"
        with self.assertRaisesRegex(ValueError, "editor-specific"):
            validate_packaged_timeline(payload)
