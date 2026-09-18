from pathlib import Path
import copy
import hashlib
import json
import tempfile
import unittest

from tiktok_remix import packaging


DYNAMIC_PACKAGING_CATALOG_PATH = packaging.DYNAMIC_PACKAGING_CATALOG_PATH
load_dynamic_packaging_catalog = packaging.load_dynamic_packaging_catalog
load_dynamic_packaging_observations = getattr(
    packaging, "load_dynamic_packaging_observations", None,
)
plan_dynamic_packaging = getattr(packaging, "plan_dynamic_packaging", None)


def scenes_fixture(*, role="Product", available_anchors=None):
    tags = (
        ["purchase_guidance", "conversion_cta"]
        if role in {"Offer", "CTA"}
        else ["product_reveal", "selling_point_highlight"]
    )
    scene = {
        "scene_id": "scene_001", "segment_id": "seg_001", "role": role,
        "start_us": 2_000_000, "end_us": 5_000_000,
        "intent_tags": tags,
        "available_anchors": (
            ["top_left", "bottom_right"]
            if available_anchors is None else available_anchors
        ),
        "events": {"keyword_us": 2_200_000},
        "evidence_frames": ["reviews/gate_05/targets/scene_001-first.png"],
    }
    return {
        "version_001": [copy.deepcopy(scene)],
        "version_002": [copy.deepcopy(scene)],
    }


def script_fixture(*, role="Product", text="Meet the product", fact_refs=None,
                   authorization_type=None):
    refs = ["fact_001"] if fact_refs is None else fact_refs
    return [{
        "segment_id": "seg_001", "role": role, "text": text,
        "fact_refs": refs,
        "authorization_type": authorization_type or (
            "approved_cta" if role == "CTA" and not refs else "fact_bound"
        ),
    }]


def timings_fixture(*, text="Meet the product", start_us=2_150_000, end_us=3_150_000):
    return [{
        "segment_id": "seg_001", "text": text,
        "start_us": start_us, "end_us": end_us,
    }]


def fact_ledger_fixture(*, entries=None):
    return {"entries": ([{
        "segment_id": "seg_001", "authorization_type": "fact_bound",
        "fact_refs": ["fact_001"], "text": "Meet the product",
    }] if entries is None else entries)}


def observations_fixture(*, mask_path="artifacts/07_compose/masks/scene_001.png",
                         at_us=2_100_000, known_collision=False):
    items = []
    for variant_id in ("version_001", "version_002"):
        item = {
            "variant_id": variant_id, "scene_id": "scene_001",
            "target_id": "product_001", "target_kind": "product",
            "confidence": 0.94,
            "evidence_frames": [{
                "path": "reviews/gate_05/targets/scene_001-first.png",
                "sha256": "b" * 64,
            }],
            "keyframes": [{
                "at_us": at_us,
                "bbox": {"x": 0.58, "y": 0.24, "width": 0.25, "height": 0.48},
            }],
            "occupied_regions": [
                {"kind": "person", "bbox": {
                    "x": 0.05, "y": 0.10, "width": 0.38, "height": 0.62,
                }},
                {"kind": "product", "bbox": {
                    "x": 0.58, "y": 0.24, "width": 0.25, "height": 0.48,
                }},
            ],
            "known_collision": known_collision,
        }
        if mask_path is not None:
            item.update(mask_path=mask_path, mask_sha256="a" * 64)
        items.append(item)
    return {"version": "1.0", "observations": items}


def sticker_presets_fixture():
    def preset(preset_id, roles, tags, anchor):
        return {
            "preset_id": preset_id,
            "scene_rules": {
                "allow_roles": roles, "deny_roles": [], "semantic_tags": tags,
            },
            "placement": {"anchor": anchor, "fallback_anchors": ["top_left"]},
            "duration_policy": {
                "mode": "scene_bound", "min_duration_us": 600_000,
                "preferred_duration_us": 900_000, "max_duration_us": 1_200_000,
                "anchor": "scene_start",
            },
        }
    return [
        preset(
            "annotation.focus_circle",
            ["Product", "Demo", "Result", "Proof"],
            ["product_reveal", "selling_point_highlight"], "top_left",
        ),
        preset(
            "cta.tap_hand_guide", ["Offer", "CTA"],
            ["purchase_guidance", "conversion_cta"], "bottom_right",
        ),
    ]


class DynamicPackagingCatalogTests(unittest.TestCase):
    def test_catalog_contains_exact_approved_effects(self):
        catalog = load_dynamic_packaging_catalog()
        self.assertEqual(catalog["catalog_id"], "tiktok_dynamic_packaging_v1")
        self.assertEqual(
            {item["effect_id"] for item in catalog["effects"]},
            {
                "product.tracked_marker", "product.outline",
                "product.surface_sweep", "product.local_magnifier",
                "cta.generic_prompt",
            },
        )
        cta = next(item for item in catalog["effects"] if item["effect_id"] == "cta.generic_prompt")
        self.assertEqual(
            cta["allowed_copy"],
            ["点击查看", "查看商品", "了解更多", "点击商品链接"],
        )

    def test_catalog_rejects_duplicate_or_unknown_renderer(self):
        catalog = load_dynamic_packaging_catalog()
        duplicate = copy.deepcopy(catalog)
        duplicate["effects"].append(copy.deepcopy(duplicate["effects"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate effect"):
            load_dynamic_packaging_catalog(duplicate)
        unknown = copy.deepcopy(catalog)
        unknown["effects"][0]["renderer"] = "browser.freeform"
        with self.assertRaisesRegex(ValueError, "renderer"):
            load_dynamic_packaging_catalog(unknown)


class DynamicPackagingObservationTests(unittest.TestCase):
    def test_loader_validates_job_relative_paths_and_mask_hash(self):
        self.assertIsNotNone(load_dynamic_packaging_observations)
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            frame = job / "reviews/gate_05/targets/scene_001-first.png"
            mask = job / "artifacts/07_compose/masks/scene_001.png"
            frame.parent.mkdir(parents=True)
            mask.parent.mkdir(parents=True)
            frame.write_bytes(b"frame")
            mask.write_bytes(b"mask")
            payload = observations_fixture()
            payload["observations"] = payload["observations"][:1]
            payload["observations"][0]["evidence_frames"][0]["sha256"] = hashlib.sha256(b"frame").hexdigest()
            payload["observations"][0]["mask_sha256"] = hashlib.sha256(b"mask").hexdigest()
            source = job / "artifacts/07_compose/dynamic_packaging_observations.json"
            source.write_text(json.dumps(payload), encoding="utf-8")

            self.assertEqual(load_dynamic_packaging_observations(job), payload)

    def test_loader_rejects_path_escape_and_mask_hash_mismatch(self):
        self.assertIsNotNone(load_dynamic_packaging_observations)
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            source = job / "artifacts/07_compose/dynamic_packaging_observations.json"
            source.parent.mkdir(parents=True)
            payload = observations_fixture()
            payload["observations"] = payload["observations"][:1]
            payload["observations"][0]["evidence_frames"] = [{
                "path": "../outside.png", "sha256": "b" * 64,
            }]
            source.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "observation path"):
                load_dynamic_packaging_observations(job)

            frame = job / "reviews/gate_05/targets/scene_001-first.png"
            frame.parent.mkdir(parents=True)
            frame.write_bytes(b"frame")
            payload["observations"][0]["evidence_frames"] = [{
                "path": "reviews/gate_05/targets/scene_001-first.png",
                "sha256": hashlib.sha256(b"frame").hexdigest(),
            }]
            payload["observations"][0]["mask_sha256"] = "0" * 64
            mask = job / payload["observations"][0]["mask_path"]
            mask.parent.mkdir(parents=True)
            mask.write_bytes(b"mask")
            source.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "mask hash"):
                load_dynamic_packaging_observations(job)

    def test_loader_rejects_replaced_evidence_frame_content(self):
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            frame = job / "reviews/gate_05/targets/scene_001-first.png"
            mask = job / "artifacts/07_compose/masks/scene_001.png"
            frame.parent.mkdir(parents=True)
            mask.parent.mkdir(parents=True)
            frame.write_bytes(b"frame")
            mask.write_bytes(b"mask")
            payload = observations_fixture()
            payload["observations"] = payload["observations"][:1]
            payload["observations"][0]["evidence_frames"] = [{
                "path": "reviews/gate_05/targets/scene_001-first.png",
                "sha256": hashlib.sha256(b"frame").hexdigest(),
            }]
            payload["observations"][0]["mask_sha256"] = hashlib.sha256(b"mask").hexdigest()
            source = job / "artifacts/07_compose/dynamic_packaging_observations.json"
            source.write_text(json.dumps(payload), encoding="utf-8")

            try:
                self.assertEqual(load_dynamic_packaging_observations(job), payload)
            except ValueError as error:
                self.fail(f"hashed evidence frame should load before replacement: {error}")
            frame.write_bytes(b"replacement")
            with self.assertRaisesRegex(ValueError, "evidence frame hash"):
                load_dynamic_packaging_observations(job)


class DynamicPackagingPlannerTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(plan_dynamic_packaging)

    def plan(self, variants=None, scenes=None, script=None, timings=None,
             ledger=None, observations=None, catalog=None, stickers=None, seed=41):
        return plan_dynamic_packaging(
            ["version_001", "version_002"] if variants is None else variants,
            scenes_fixture() if scenes is None else scenes,
            script_fixture() if script is None else script,
            timings_fixture() if timings is None else timings,
            fact_ledger_fixture() if ledger is None else ledger,
            observations_fixture() if observations is None else observations,
            load_dynamic_packaging_catalog() if catalog is None else catalog,
            sticker_presets_fixture() if stickers is None else stickers,
            seed,
        )

    def test_planner_is_deterministic_and_limits_one_primary_effect_per_scene(self):
        first = self.plan(seed=41)
        second = self.plan(seed=41)

        self.assertEqual(first, second)
        product_events = [item for item in first if item["event_type"] != "cta"]
        self.assertEqual(
            len({(item["variant_id"], item["scene_id"]) for item in product_events}),
            len(product_events),
        )
        self.assertTrue(all(item["intensity"] == "medium" for item in first))

    def test_missing_mask_degrades_outline_to_focus_circle(self):
        decision = self.plan(
            variants=["version_001"], scenes=scenes_fixture(role="Product"),
            observations=observations_fixture(mask_path=None), seed=7,
        )[0]

        self.assertEqual(decision["effect_id"], "annotation.focus_circle")
        self.assertEqual(decision["execution_status"], "degraded")
        self.assertIn("missing_mask", decision["fallback"]["reasons"])
        self.assertEqual((decision["start_us"], decision["end_us"]), (2_000_000, 3_200_000))

    def test_short_primary_timing_uses_valid_fallback_timeline(self):
        decision = self.plan(
            variants=["version_001"], scenes=scenes_fixture(role="Product"),
            timings=timings_fixture(start_us=2_150_000, end_us=2_300_000),
            observations=observations_fixture(mask_path=None), seed=7,
        )[0]

        self.assertEqual(decision["execution_status"], "degraded")
        self.assertEqual(decision["effect_id"], "annotation.focus_circle")
        self.assertEqual((decision["start_us"], decision["end_us"]), (2_000_000, 3_200_000))
        self.assertGreaterEqual(decision["end_us"] - decision["start_us"], 600_000)

    def test_timing_outside_scene_is_rejected_before_decision(self):
        with self.assertRaisesRegex(ValueError, "packaging timing outside scene"):
            self.plan(
                variants=["version_001"],
                timings=timings_fixture(start_us=0, end_us=100_000), seed=41,
            )

    def test_unverified_offer_copy_falls_back_to_generic_cta(self):
        decision = self.plan(
            variants=["version_001"], scenes=scenes_fixture(role="CTA"),
            script=script_fixture(role="CTA", text="50% OFF today", fact_refs=[]),
            timings=timings_fixture(text="50% OFF today"),
            ledger=fact_ledger_fixture(entries=[]), seed=9,
        )[0]

        self.assertEqual(decision["effect_id"], "cta.generic_prompt")
        self.assertIn(decision["source_evidence"]["cta_copy"], {
            "点击查看", "查看商品", "了解更多", "点击商品链接",
        })

    def test_approved_offer_copy_is_bound_to_fact_evidence(self):
        decision = self.plan(
            variants=["version_001"], scenes=scenes_fixture(role="CTA"),
            script=script_fixture(role="CTA", text="50% OFF today", fact_refs=["fact_050"]),
            timings=timings_fixture(text="50% OFF today"),
            ledger=fact_ledger_fixture(entries=[{
                "segment_id": "seg_001", "authorization_type": "fact_bound",
                "fact_refs": ["fact_050"], "text": "50% OFF today",
            }]), seed=9,
        )[0]

        self.assertEqual(decision["source_evidence"]["cta_copy"], "50% OFF today")
        self.assertEqual(decision["source_evidence"]["fact_refs"], ["fact_050"])

    def test_cta_original_copy_requires_exact_fact_ledger_binding(self):
        generic = {"点击查看", "查看商品", "了解更多", "点击商品链接"}
        cases = [
            (
                "unknown_fact", ["fact_999"], "fact_bound",
                {"text": "50% OFF today", "fact_refs": ["fact_001"], "authorization_type": "fact_bound"},
            ),
            (
                "stale_text", ["fact_050"], "fact_bound",
                {"text": "40% OFF yesterday", "fact_refs": ["fact_050"], "authorization_type": "fact_bound"},
            ),
            (
                "wrong_ref_type", "fact_050", "fact_bound",
                {"text": "50% OFF today", "fact_refs": ["fact_050"], "authorization_type": "fact_bound"},
            ),
            (
                "authorization_drift", ["fact_050"], "fact_bound",
                {"text": "50% OFF today", "fact_refs": ["fact_050"], "authorization_type": "approved_cta"},
            ),
        ]
        for label, fact_refs, authorization_type, ledger_values in cases:
            with self.subTest(label=label):
                decision = self.plan(
                    variants=["version_001"], scenes=scenes_fixture(role="CTA"),
                    script=script_fixture(
                        role="CTA", text="50% OFF today", fact_refs=fact_refs,
                        authorization_type=authorization_type,
                    ),
                    timings=timings_fixture(text="50% OFF today"),
                    ledger=fact_ledger_fixture(entries=[{
                        "segment_id": "seg_001", **ledger_values,
                    }]), seed=9,
                )[0]
                self.assertIn(decision["source_evidence"]["cta_copy"], generic)
                self.assertIn("unverified_offer_copy", decision["fallback"]["reasons"])

    def test_cta_can_coexist_with_one_primary_product_effect(self):
        decisions = self.plan(
            variants=["version_001"], scenes=scenes_fixture(role="Product"),
            script=script_fixture(role="CTA", text="Shop today", fact_refs=[]),
            timings=timings_fixture(text="Shop today"),
            ledger=fact_ledger_fixture(entries=[{
                "segment_id": "seg_001", "authorization_type": "approved_cta",
                "fact_refs": [], "text": "Shop today",
            }]),
        )

        self.assertEqual([item["event_type"] for item in decisions], ["product_emphasis", "cta"])
        self.assertEqual(decisions[1]["source_evidence"]["cta_copy"], "Shop today")

    def test_planner_rejects_out_of_scene_keyframe_and_unknown_effect(self):
        with self.assertRaisesRegex(ValueError, "target keyframe"):
            self.plan(
                variants=["version_001"],
                observations=observations_fixture(at_us=99_000_000), seed=1,
            )

        catalog = load_dynamic_packaging_catalog()
        catalog["effects"][0]["effect_id"] = "product.unknown"
        with self.assertRaises(ValueError):
            self.plan(variants=["version_001"], catalog=catalog, seed=1)

    def test_planner_rejects_multiple_targets_before_order_can_hide_bad_keyframe(self):
        for invalid_first in (True, False):
            with self.subTest(invalid_first=invalid_first):
                observations = observations_fixture()
                valid = observations["observations"][0]
                invalid = copy.deepcopy(valid)
                invalid["target_id"] = "product_002"
                invalid["keyframes"][0]["at_us"] = 99_000_000
                observations["observations"] = (
                    [invalid, valid] if invalid_first else [valid, invalid]
                )
                with self.assertRaisesRegex(ValueError, "multiple target observations"):
                    self.plan(
                        variants=["version_001"], observations=observations, seed=1,
                    )

    def test_planner_rejects_duplicate_scene_ids(self):
        scenes = scenes_fixture()
        scenes["version_001"].append(copy.deepcopy(scenes["version_001"][0]))

        with self.assertRaisesRegex(ValueError, "duplicate scene"):
            self.plan(variants=["version_001"], scenes=scenes, seed=1)

    def test_known_collision_cancels_effect_instead_of_manual_review(self):
        decision = self.plan(
            variants=["version_001"],
            observations=observations_fixture(known_collision=True), seed=1,
        )[0]

        self.assertEqual(decision["execution_status"], "cancelled")
        self.assertEqual(decision["safety"]["status"], "failed")

    def test_missing_occupied_regions_requires_manual_review(self):
        observations = observations_fixture()
        observations["observations"][0]["occupied_regions"] = []
        decision = self.plan(
            variants=["version_001"], observations=observations, seed=41,
        )[0]

        self.assertEqual(decision["safety"]["status"], "manual_review_required")
        self.assertIn(
            "missing_occupied_regions:person,product", decision["safety"]["issues"],
        )

    def test_missing_safe_anchor_cancels_product_effect(self):
        decision = self.plan(
            variants=["version_001"],
            scenes=scenes_fixture(role="Product", available_anchors=[]), seed=41,
        )[0]

        self.assertEqual(decision["execution_status"], "cancelled")
        self.assertIn("missing_safe_area", decision["safety"]["issues"])


if __name__ == "__main__":
    unittest.main()
