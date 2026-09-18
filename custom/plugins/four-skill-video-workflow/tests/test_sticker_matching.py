import unittest

from tiktok_remix import packaging


class StickerMatchingTests(unittest.TestCase):
    def test_scene_language_controls_preset_timing_and_placement(self):
        plan_sticker = getattr(packaging, "plan_sticker", None)
        self.assertIsNotNone(plan_sticker)

        arrow = {
            "preset_id": "cta.purchase_arrow",
            "scene_rules": {
                "allow_roles": ["CTA"],
                "deny_roles": [],
                "semantic_tags": ["purchase_guidance", "click"],
            },
            "placement": {"anchor": "bottom_right", "fallback_anchors": ["left_center"]},
            "duration_policy": {
                "mode": "loopable", "min_duration_us": 800000,
                "preferred_duration_us": 1600000, "max_duration_us": 2400000,
                "cycle_us": 800000, "anchor": "scene_start",
            },
        }
        generic = {
            **arrow,
            "preset_id": "recommend.generic",
            "scene_rules": {"allow_roles": ["CTA"], "deny_roles": [], "semantic_tags": []},
        }
        cta = {
            "scene_id": "cta-1", "role": "CTA", "start_us": 1000000, "end_us": 3500000,
            "intent_tags": ["purchase_guidance", "click"],
            "available_anchors": ["left_center"], "events": {},
            "evidence_frames": ["cta-start.jpg", "cta-end.jpg"],
        }
        decision = plan_sticker([generic, arrow], cta)
        self.assertEqual(decision["preset_id"], "cta.purchase_arrow")
        self.assertEqual(decision["anchor"], "left_center")
        self.assertEqual(decision["duration_us"], 2400000)
        self.assertEqual(decision["repeat_count"], 3)
        self.assertEqual(decision["review_status"], "pending")

        firework = {
            "preset_id": "atmosphere.firework",
            "scene_rules": {
                "allow_roles": ["Product"], "deny_roles": ["CTA"],
                "semantic_tags": ["transition"],
            },
            "placement": {"anchor": "top_left", "fallback_anchors": ["top_right"]},
            "duration_policy": {
                "mode": "one_shot", "min_duration_us": 1500000,
                "preferred_duration_us": 2050000, "max_duration_us": 2400000,
                "anchor": "transition_cut", "anchor_offset_us": 150000,
                "speed_range": [0.85, 1.2],
            },
        }
        transition = {
            "scene_id": "product-1", "role": "Product", "start_us": 5000000,
            "end_us": 7400000, "intent_tags": ["transition"],
            "available_anchors": ["top_left"],
            "events": {"transition_cut_us": 5200000},
        }
        decision = plan_sticker([firework], transition)
        self.assertEqual(decision["timeline_range"]["start_us"], 5050000)
        self.assertLessEqual(decision["timeline_range"]["end_us"], transition["end_us"])
        self.assertEqual(decision["repeat_count"], 1)

        too_short = {**transition, "end_us": 6100000}
        self.assertIsNone(plan_sticker([firework], too_short))


if __name__ == "__main__":
    unittest.main()
