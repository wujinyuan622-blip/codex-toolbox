import hashlib
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
LIBRARY = ROOT / "skills" / "tiktok-smart-remixer" / "assets" / "sticker-presets"


class StickerPresetLibraryTests(unittest.TestCase):
    def test_highlight_sparkle_is_cataloged_and_unchanged(self):
        preset_path = LIBRARY / "atmosphere" / "highlight-sparkle" / "preset.json"
        preset = json.loads(preset_path.read_text(encoding="utf-8"))
        catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))

        entry = next(
            item for item in catalog["presets"]
            if item["preset_id"] == "atmosphere.highlight_sparkle"
        )
        self.assertEqual(preset["status"], "approved")
        self.assertEqual(entry["path"], "atmosphere/highlight-sparkle/preset.json")
        self.assertEqual(preset["duration_policy"]["mode"], "one_shot")
        self.assertEqual(preset["duration_policy"]["anchor"], "highlight")
        for name, expected in preset["sha256"].items():
            asset = preset_path.parent / name
            self.assertTrue(asset.is_file(), name)
            self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(), expected, name)

    def test_approved_presets_define_elastic_duration_and_fallback_anchors(self):
        catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))

        for entry in catalog["presets"]:
            preset = json.loads((LIBRARY / entry["path"]).read_text(encoding="utf-8"))
            policy = preset["duration_policy"]
            self.assertIn(policy["mode"], {"loopable", "one_shot", "scene_bound"})
            self.assertLessEqual(policy["min_duration_us"], policy["preferred_duration_us"])
            self.assertLessEqual(policy["preferred_duration_us"], policy["max_duration_us"])
            self.assertTrue(preset["placement"]["fallback_anchors"])

    def test_champagne_firework_is_cataloged_as_one_shot_transition(self):
        catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))
        entries = {entry["preset_id"]: entry for entry in catalog["presets"]}

        self.assertIn("atmosphere.champagne_firework", entries)
        entry = entries["atmosphere.champagne_firework"]
        preset_path = LIBRARY / entry["path"]
        preset = json.loads(preset_path.read_text(encoding="utf-8"))

        self.assertEqual(preset["placement"]["anchor"], "top_left")
        self.assertEqual(preset["motion"]["loop"]["kind"], "single_radial_firework")
        self.assertEqual(preset["motion"]["loop"]["repeat"], 1)
        for name, expected in preset["sha256"].items():
            asset = preset_path.parent / name
            self.assertTrue(asset.is_file(), name)
            self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(), expected, name)

    def test_bubble_hearts_is_cataloged_for_opening_emotion(self):
        catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))
        entries = {entry["preset_id"]: entry for entry in catalog["presets"]}

        self.assertIn("atmosphere.bubble_hearts", entries)
        entry = entries["atmosphere.bubble_hearts"]
        preset_path = LIBRARY / entry["path"]
        preset = json.loads(preset_path.read_text(encoding="utf-8"))

        self.assertEqual(entry["scene_roles"], ["Hook", "Product", "Result", "Proof"])
        self.assertEqual(preset["placement"]["anchor"], "bottom_left")
        self.assertEqual(preset["motion"]["loop"]["kind"], "bubble_hearts_float")
        for name, expected in preset["sha256"].items():
            asset = preset_path.parent / name
            self.assertTrue(asset.is_file(), name)
            self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(), expected, name)

    def test_cataloged_preset_is_complete_and_unchanged(self):
        catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))
        entry = next(
            item for item in catalog["presets"]
            if item["preset_id"] == "recommend.winking_double_down"
        )
        preset_path = LIBRARY / entry["path"]
        preset = json.loads(preset_path.read_text(encoding="utf-8"))

        self.assertEqual(entry["preset_id"], preset["preset_id"])
        self.assertEqual(entry["scene_roles"], preset["scene_rules"]["allow_roles"])
        self.assertTrue(set(preset["scene_rules"]["allow_roles"]).isdisjoint(
            preset["scene_rules"]["deny_roles"]
        ))
        self.assertEqual(
            set(preset["motion"]["loop"]["targets"]),
            {"hand-left", "hand-right"},
        )

        for name, expected in preset["sha256"].items():
            asset = preset_path.parent / name
            self.assertTrue(asset.is_file(), name)
            self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(), expected, name)

        self.assertEqual(
            preset["integration"]["automatic_timeline_expansion"],
            "not_implemented",
        )
        self.assertEqual(preset["integration"]["native_editability"], "unverified")

    def test_cat_recommendation_is_cataloged_with_reference_cycle(self):
        catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))
        entry = next(
            item for item in catalog["presets"]
            if item["preset_id"] == "recommend.cat_double_point"
        )
        preset_path = LIBRARY / entry["path"]
        preset = json.loads(preset_path.read_text(encoding="utf-8"))

        self.assertEqual(preset["status"], "approved")
        self.assertEqual(preset["motion"]["loop"]["kind"], "reference_frame_cycle")
        self.assertEqual(preset["duration_policy"]["cycle_us"], 500000)
        self.assertEqual(entry["scene_roles"], preset["scene_rules"]["allow_roles"])
        for name, expected in preset["sha256"].items():
            asset = preset_path.parent / name
            self.assertTrue(asset.is_file(), name)
            self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(), expected, name)

    def test_sun_thumbs_up_is_cataloged_after_approval(self):
        catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))
        entry = next(
            item for item in catalog["presets"]
            if item["preset_id"] == "recommend.sun_thumbs_up"
        )
        preset_path = LIBRARY / entry["path"]
        preset = json.loads(preset_path.read_text(encoding="utf-8"))

        self.assertEqual(preset["status"], "approved")
        self.assertEqual(preset["approved_at"], "2026-08-11")
        self.assertEqual(preset["integration"]["catalog_lookup"], "available")
        self.assertEqual(entry["scene_roles"], preset["scene_rules"]["allow_roles"])
        for name, expected in preset["sha256"].items():
            asset = preset_path.parent / name
            self.assertTrue(asset.is_file(), name)
            self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(), expected, name)

    def test_cat_thumbs_up_is_cataloged_after_approval(self):
        catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))
        entry = next(
            item for item in catalog["presets"]
            if item["preset_id"] == "recommend.cat_thumbs_up"
        )
        preset_path = LIBRARY / entry["path"]
        preset = json.loads(preset_path.read_text(encoding="utf-8"))

        self.assertEqual(preset["status"], "approved")
        self.assertEqual(preset["approved_at"], "2026-08-11")
        self.assertEqual(preset["integration"]["catalog_lookup"], "available")
        self.assertEqual(entry["scene_roles"], preset["scene_rules"]["allow_roles"])
        for name, expected in preset["sha256"].items():
            asset = preset_path.parent / name
            self.assertTrue(asset.is_file(), name)
            self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(), expected, name)

    def test_checkmark_confirm_is_cataloged_after_approval(self):
        catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))
        entry = next(
            item for item in catalog["presets"]
            if item["preset_id"] == "annotation.checkmark_confirm"
        )
        preset_path = LIBRARY / entry["path"]
        preset = json.loads(preset_path.read_text(encoding="utf-8"))

        self.assertEqual(preset["status"], "approved")
        self.assertEqual(preset["approved_at"], "2026-08-11")
        self.assertEqual(preset["duration_policy"]["mode"], "one_shot")
        self.assertEqual(preset["integration"]["catalog_lookup"], "available")
        for name, expected in preset["sha256"].items():
            asset = preset_path.parent / name
            self.assertTrue(asset.is_file(), name)
            self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(), expected, name)

    def test_heart_like_counter_is_cataloged_after_approval(self):
        catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))
        entry = next(
            item for item in catalog["presets"]
            if item["preset_id"] == "interaction.heart_like_counter"
        )
        preset_path = LIBRARY / entry["path"]
        preset = json.loads(preset_path.read_text(encoding="utf-8"))

        self.assertEqual(preset["status"], "approved")
        self.assertEqual(preset["approved_at"], "2026-08-11")
        self.assertEqual(preset["duration_policy"]["mode"], "one_shot")
        self.assertEqual(preset["motion"]["loop"]["start_value"], 702)
        self.assertEqual(preset["motion"]["loop"]["end_value"], 859)
        self.assertEqual(preset["integration"]["catalog_lookup"], "available")
        for name, expected in preset["sha256"].items():
            asset = preset_path.parent / name
            self.assertTrue(asset.is_file(), name)
            self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(), expected, name)

    def test_tap_hand_guide_is_cataloged_after_approval(self):
        catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))
        entry = next(
            item for item in catalog["presets"]
            if item["preset_id"] == "cta.tap_hand_guide"
        )
        preset_path = LIBRARY / entry["path"]
        preset = json.loads(preset_path.read_text(encoding="utf-8"))

        self.assertEqual(preset["status"], "approved")
        self.assertEqual(preset["approved_at"], "2026-08-11")
        self.assertEqual(preset["motion"]["loop"]["kind"], "press_down_with_tap_rings")
        self.assertEqual(preset["duration_policy"]["mode"], "loopable")
        self.assertEqual(preset["integration"]["catalog_lookup"], "available")
        self.assertEqual(entry["scene_roles"], preset["scene_rules"]["allow_roles"])
        for name, expected in preset["sha256"].items():
            asset = preset_path.parent / name
            self.assertTrue(asset.is_file(), name)
            self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(), expected, name)

    def test_discount_tag_is_cataloged_after_approval(self):
        catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))
        entry = next(
            item for item in catalog["presets"]
            if item["preset_id"] == "cta.discount_tag"
        )
        preset_path = LIBRARY / entry["path"]
        preset = json.loads(preset_path.read_text(encoding="utf-8"))

        self.assertEqual(preset["status"], "approved")
        self.assertEqual(preset["approved_at"], "2026-08-11")
        self.assertEqual(preset["integration"]["catalog_lookup"], "available")
        self.assertEqual(preset["integration"]["native_text_slots"], "required")
        self.assertEqual(entry["scene_roles"], preset["scene_rules"]["allow_roles"])
        for name, expected in preset["sha256"].items():
            asset = preset_path.parent / name
            self.assertTrue(asset.is_file(), name)
            self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(), expected, name)

    def test_annotation_batch_is_cataloged_after_approval(self):
        catalog = json.loads((LIBRARY / "catalog.json").read_text(encoding="utf-8"))
        entries = {entry["preset_id"]: entry for entry in catalog["presets"]}
        expected_widths = {
            "annotation.direction_arrow": 220,
            "annotation.focus_circle": 680,
            "annotation.emphasis_underline": 760,
            "annotation.warning_alert": 280,
        }

        for preset_id, width in expected_widths.items():
            entry = entries[preset_id]
            preset_path = LIBRARY / entry["path"]
            preset = json.loads(preset_path.read_text(encoding="utf-8"))
            self.assertEqual(preset["status"], "approved")
            self.assertEqual(preset["approved_at"], "2026-08-11")
            self.assertEqual(preset["integration"]["catalog_lookup"], "available")
            self.assertEqual(preset["placement"]["default_width"], width)
            self.assertEqual(entry["scene_roles"], preset["scene_rules"]["allow_roles"])
            for name, expected in preset["sha256"].items():
                asset = preset_path.parent / name
                self.assertTrue(asset.is_file(), name)
                self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(), expected, name)


if __name__ == "__main__":
    unittest.main()
