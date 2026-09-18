import unittest

from tiktok_remix.material_standardizer_v2 import (
    classify_asset,
    classify_segment,
    decide_adoption,
    downstream_eligible,
    infer_product_identity,
    infer_purpose,
)


class MaterialStandardizerV2Tests(unittest.TestCase):
    def test_downstream_requires_explicit_gate_one_adoption(self):
        pending = {
            "selection_status": "pending_review",
            "adopted": False,
            "eligible_for_downstream": False,
        }
        self.assertFalse(downstream_eligible(pending))
        self.assertTrue(downstream_eligible({
            **pending,
            "selection_status": "adopted",
            "adopted": True,
            "eligible_for_downstream": True,
        }))

    def test_asset_visual_evidence_overrides_nested_folder_hint(self):
        result = classify_asset(
            {
                "source_id": "source_001",
                "source_relative_path": "使用场景/涂膝盖/demo.mov",
                "sha256": "a" * 64,
                "media_type": "video/quicktime",
            },
            {
                "primary_context": "product_display",
                "classification_confidence": 0.92,
                "visible_evidence": ["front package and readable product label"],
            },
        )

        self.assertEqual(result["primary_context"], "product_display")
        self.assertEqual(result["logical_directory"], "产品展示")
        self.assertEqual(result["classification_source"], "visual_evidence")
        self.assertEqual(
            result["context_proportions"],
            [{"context": "product_display", "share": 1.0}],
        )
        self.assertEqual(
            result["visible_evidence"],
            ["front package and readable product label"],
        )

    def test_asset_folder_hint_stays_low_confidence_and_reviewable(self):
        result = classify_asset({
            "source_id": "source_001",
            "source_relative_path": "使用场景/涂膝盖/demo.mov",
            "sha256": "a" * 64,
            "media_type": "video/quicktime",
        })

        self.assertEqual(result["primary_context"], "usage_scene")
        self.assertEqual(result["classification_source"], "folder_hint")
        self.assertLess(result["classification_confidence"], 0.5)
        self.assertTrue(result["review_required"])

    def test_asset_majority_context_selects_logical_subdirectory(self):
        result = classify_asset(
            {
                "source_id": "source_001",
                "source_relative_path": "mixed/demo.mov",
                "sha256": "a" * 64,
                "media_type": "video/quicktime",
            },
            {
                "context_proportions": [
                    {"context": "product_display", "share": 0.3},
                    {"context": "usage_scene", "share": 0.7},
                ],
                "primary_subcategory": "apply_knee",
                "secondary_subcategories": ["texture"],
                "classification_confidence": 0.9,
                "visible_evidence": ["gel is applied to a knee for most of the video"],
            },
        )

        self.assertEqual(result["primary_context"], "usage_scene")
        self.assertEqual(result["logical_directory"], "使用场景/涂膝盖")
        self.assertEqual(result["primary_subcategory"], "apply_knee")
        self.assertEqual(result["secondary_subcategories"], ["texture"])
        self.assertEqual(
            result["context_proportions"],
            [
                {"context": "usage_scene", "share": 0.7},
                {"context": "product_display", "share": 0.3},
            ],
        )

    def test_asset_close_context_shares_require_mixed_review(self):
        result = classify_asset(
            {
                "source_id": "source_001",
                "source_relative_path": "mixed/demo.mov",
                "sha256": "a" * 64,
                "media_type": "video/quicktime",
            },
            {
                "context_proportions": [
                    {"context": "usage_scene", "share": 0.55},
                    {"context": "product_display", "share": 0.45},
                ],
                "primary_subcategory": None,
                "secondary_subcategories": [],
                "classification_confidence": 0.72,
                "visible_evidence": ["usage and packaging occupy similar durations"],
            },
        )

        self.assertEqual(result["primary_context"], "mixed_context")
        self.assertEqual(result["logical_directory"], "混合语境")
        self.assertTrue(result["review_required"])

    def test_pain_hook_keeps_hook_and_problem_slots(self):
        result = infer_purpose({
            "primary_use": "Hook",
            "source_text": "01_钩子开头/疼痛冲击",
            "tags": ["Hook", "Problem", "膝盖"],
        })
        self.assertEqual(result["micro_use"], "pain_shock")
        self.assertEqual(result["primary"], "Hook")
        self.assertEqual(result["secondary"], ["Problem"])
        self.assertEqual(result["script_slots"], ["Hook", "Problem"])

    def test_other_product_is_rejected_only_when_visible(self):
        rejected = decide_adoption(
            identity={"status": "other", "confidence": 0.98},
            purpose={"primary": "Product", "micro_use": "packshot"},
            product_visible=True,
            risk={"level": "normal"},
        )
        retained = decide_adoption(
            identity={"status": "other", "confidence": 0.98},
            purpose={"primary": "Problem", "micro_use": "pain_expression"},
            product_visible=False,
            risk={"level": "restricted_wording"},
        )
        self.assertEqual(rejected["status"], "ineligible")
        self.assertEqual(retained["status"], "eligible_with_risk")

    def test_ingredient_requires_manual_fact_binding(self):
        result = decide_adoption(
            identity={"status": "ambiguous", "confidence": 0.55},
            purpose={"primary": "Product", "micro_use": "ingredient_explanation"},
            product_visible=True,
            risk={"level": "restricted_wording"},
            manual_required=True,
        )
        self.assertEqual(result["status"], "manual_only")
        self.assertIn("fact_binding", result["restrictions"])

    def test_reference_tokens_can_confirm_target_product(self):
        result = infer_product_identity(
            {"ocr_text": "Gypsophila Soothing Pain Relief Massage Gel"},
            {"brand_tokens": ["gypsophila"], "product_tokens": ["massage gel"]},
        )
        self.assertEqual(result["status"], "target")
        self.assertGreaterEqual(result["confidence"], 0.9)

    def test_classify_segment_returns_four_layers(self):
        result = classify_segment(
            {
                "primary_use": "Problem",
                "source_text": "02_痛点场景/膝盖疼痛",
                "tags": ["Problem", "膝盖"],
                "visible_product": False,
            }
        )
        self.assertEqual(set(result), {"product_identity", "purpose", "risk", "adoption"})
        self.assertEqual(result["product_identity"]["status"], "none")
        self.assertEqual(result["adoption"]["status"], "eligible_with_risk")


if __name__ == "__main__":
    unittest.main()
