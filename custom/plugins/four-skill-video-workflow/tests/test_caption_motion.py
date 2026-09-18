import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

import tiktok_remix.caption_motion as caption_motion


ROOT = Path(__file__).parents[1]
CATALOG = ROOT / "skills" / "tiktok-smart-remixer" / "assets" / "caption-presets" / "catalog.json"
AUDIO_SHA256 = "a" * 64
SCRIPT_SHA256 = "b" * 64


def segments_fixture():
    return [
        {
            "segment_id": "seg_001", "role": "Hook",
            "text": "Dry brittle hair?", "start_us": 0, "end_us": 900_000,
        },
        {
            "segment_id": "seg_002", "role": "Product",
            "text": "Try this botanical shampoo.",
            "start_us": 900_000, "end_us": 2_400_000,
        },
    ]


def words_fixture():
    values = [
        ("seg_001", "Dry", 0, 200_000),
        ("seg_001", "brittle", 240_000, 480_000),
        ("seg_001", "hair?", 520_000, 820_000),
        ("seg_002", "Try", 900_000, 1_100_000),
        ("seg_002", "this", 1_150_000, 1_350_000),
        ("seg_002", "botanical", 1_400_000, 1_850_000),
        ("seg_002", "shampoo.", 1_900_000, 2_300_000),
    ]
    return [
        {
            "word_index": index, "segment_id": segment_id, "text": text,
            "start_us": start_us, "end_us": end_us, "confidence": 0.9,
        }
        for index, (segment_id, text, start_us, end_us) in enumerate(values)
    ]


def timings_fixture():
    return {"segments": segments_fixture()}


def word_fixture(method="whisperx", formal_export_allowed=True):
    return {
        "version": "1.0", "method": method,
        "formal_export_allowed": formal_export_allowed,
        "audio_sha256": AUDIO_SHA256, "script_sha256": SCRIPT_SHA256,
        "language": "en", "words": words_fixture(),
    }


def write_words(directory, payload):
    path = Path(directory) / "word_timings.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def sentence_segments_fixture():
    return [{
        "segment_id": "seg_001", "role": "Hook",
        "text": "Dry brittle hair? Try this botanical shampoo.",
        "start_us": 0, "end_us": 2_400_000,
    }]


def sentence_words_fixture():
    return [dict(word, segment_id="seg_001") for word in words_fixture()]


def semantic_segments_fixture():
    values = [
        ("Hook", "Hair crisis?"),
        ("Problem", "Frizz returns."),
        ("Product", "Botanical shampoo."),
        ("Result", "Softer shine."),
        ("Offer", "Save twenty."),
        ("CTA", "Shop now."),
    ]
    return [
        {
            "segment_id": f"seg_{index:03d}", "role": role, "text": text,
            "start_us": (index - 1) * 500_000, "end_us": index * 500_000,
        }
        for index, (role, text) in enumerate(values, 1)
    ]


def semantic_words_fixture():
    values = [
        ("seg_001", "Hair", 0, 180_000), ("seg_001", "crisis?", 220_000, 450_000),
        ("seg_002", "Frizz", 500_000, 680_000), ("seg_002", "returns.", 720_000, 950_000),
        ("seg_003", "Botanical", 1_000_000, 1_180_000), ("seg_003", "shampoo.", 1_220_000, 1_450_000),
        ("seg_004", "Softer", 1_500_000, 1_680_000), ("seg_004", "shine.", 1_720_000, 1_950_000),
        ("seg_005", "Save", 2_000_000, 2_180_000), ("seg_005", "twenty.", 2_220_000, 2_450_000),
        ("seg_006", "Shop", 2_500_000, 2_680_000), ("seg_006", "now.", 2_720_000, 2_950_000),
    ]
    return [
        {
            "word_index": index, "segment_id": segment_id, "text": text,
            "start_us": start_us, "end_us": end_us, "confidence": 0.9,
        }
        for index, (segment_id, text, start_us, end_us) in enumerate(values)
    ]


class CaptionCatalogTests(unittest.TestCase):
    def load_invalid(self, catalog):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.json"
            path.write_text(json.dumps(catalog), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "invalid caption preset catalog"):
                caption_motion.load_caption_catalog(path)

    def test_catalog_contains_exactly_five_closed_presets(self):
        catalog = caption_motion.load_caption_catalog(CATALOG)
        self.assertEqual(
            [item["preset_id"] for item in catalog["presets"]],
            ["word_focus", "stable_phrase_highlight", "full_sentence",
             "split_hook_body", "semantic_keyword"],
        )
        for preset in catalog["presets"]:
            self.assertGreaterEqual(preset["size_scale"]["min"], 0.92)
            self.assertLessEqual(preset["size_scale"]["max"], 1.08)
            self.assertLessEqual(preset["max_lines"], 2)

    def test_rejects_non_object_json_root(self):
        self.load_invalid([])

    def test_rejects_unknown_fields(self):
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        catalog["presets"][0]["html"] = "<div>unsafe</div>"
        self.load_invalid(catalog)

    def test_rejects_duplicate_preset_id(self):
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        catalog["presets"][1]["preset_id"] = catalog["presets"][0]["preset_id"]
        self.load_invalid(catalog)

    def test_rejects_illegal_color(self):
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        catalog["presets"][0]["palettes"][0]["fill"] = "#123456"
        self.load_invalid(catalog)

    def test_rejects_size_outside_hard_bounds(self):
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        catalog["presets"][0]["size_scale"]["min"] = 0.91
        self.load_invalid(catalog)
        catalog["presets"][0]["size_scale"]["min"] = 0.92
        catalog["presets"][0]["size_scale"]["max"] = 1.09
        self.load_invalid(catalog)

    def test_rejects_empty_font_list(self):
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        catalog["presets"][0]["fonts"] = []
        self.load_invalid(catalog)

    def test_rejects_layout_that_overlaps_tiktok_bottom_safe_zone(self):
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        catalog["presets"][0]["layout_family"] = "bottom_unsafe"
        self.load_invalid(catalog)


class CaptionTimingTests(unittest.TestCase):
    def load(self, payload, *, audio_sha256=AUDIO_SHA256, script_sha256=SCRIPT_SHA256):
        with tempfile.TemporaryDirectory() as directory:
            return caption_motion.load_formal_words(
                write_words(directory, payload), timings_fixture(),
                expected_audio_sha256=audio_sha256,
                expected_script_sha256=script_sha256,
            )

    def test_loads_schema_valid_exact_words(self):
        self.assertEqual(self.load(word_fixture()), words_fixture())

    def test_formal_words_reject_proportional_alignment(self):
        payload = word_fixture(method="proportional", formal_export_allowed=False)
        with self.assertRaisesRegex(ValueError, "formal word timings required"):
            self.load(payload)

    def test_formal_words_reject_shared_schema_failure(self):
        payload = word_fixture()
        payload["unexpected"] = True
        with self.assertRaisesRegex(ValueError, "invalid formal word timings"):
            self.load(payload)

    def test_formal_words_reject_audio_hash_mismatch(self):
        with self.assertRaisesRegex(ValueError, "audio hash mismatch"):
            self.load(word_fixture(), audio_sha256="c" * 64)

    def test_formal_words_reject_script_hash_mismatch(self):
        with self.assertRaisesRegex(ValueError, "script hash mismatch"):
            self.load(word_fixture(), script_sha256="c" * 64)

    def test_formal_words_reject_word_order_mismatch(self):
        payload = word_fixture()
        payload["words"][0]["text"], payload["words"][1]["text"] = (
            payload["words"][1]["text"], payload["words"][0]["text"],
        )
        with self.assertRaisesRegex(ValueError, "word order mismatch"):
            self.load(payload)

    def test_formal_words_reject_non_monotonic_time(self):
        payload = word_fixture()
        payload["words"][1]["start_us"] = 100_000
        with self.assertRaisesRegex(ValueError, "word timings are not monotonic"):
            self.load(payload)

    def test_formal_words_reject_word_outside_segment(self):
        payload = word_fixture()
        payload["words"][2]["end_us"] = 920_000
        payload["words"][3]["start_us"] = 950_000
        with self.assertRaisesRegex(ValueError, "word outside segment"):
            self.load(payload)

    def test_formal_words_reject_confidence_below_shared_minimum(self):
        payload = word_fixture()
        payload["words"][0]["confidence"] = 0.49
        with self.assertRaisesRegex(ValueError, "invalid formal word timings"):
            self.load(payload)

    def test_word_focus_activates_exactly_one_timed_word_per_group(self):
        groups = caption_motion.build_caption_groups(
            segments_fixture(), words_fixture(), "word_focus",
        )
        self.assertEqual(len(groups), len(words_fixture()))
        self.assertTrue(all(len(group["words"]) == 1 for group in groups))
        self.assertEqual(
            [group["active_word_index"] for group in groups], list(range(7)),
        )

    def test_stable_phrase_uses_semantic_boundaries_not_fixed_four_words(self):
        groups = caption_motion.build_caption_groups(
            segments_fixture(), words_fixture(), "stable_phrase_highlight",
        )
        self.assertEqual(
            [group["text"] for group in groups],
            ["Dry brittle hair?", "Try this botanical shampoo."],
        )
        self.assertTrue(all(2 <= len(group["words"]) <= 5 for group in groups))
        self.assertEqual(groups[0]["words"][1]["start_us"], 240_000)

    def test_stable_phrase_balances_six_words_without_single_word_tail(self):
        segment = [{
            "segment_id": "seg_001", "text": "One two three four five six",
            "start_us": 0, "end_us": 1_200_000,
        }]
        words = [
            {
                "word_index": index, "segment_id": "seg_001", "text": text,
                "start_us": index * 200_000, "end_us": (index + 1) * 200_000,
                "confidence": 0.9,
            }
            for index, text in enumerate("One two three four five six".split())
        ]
        groups = caption_motion.build_caption_groups(
            segment, words, "stable_phrase_highlight",
        )
        self.assertEqual([len(group["words"]) for group in groups], [4, 2])

    def test_full_sentence_splits_on_punctuation_and_uses_at_most_two_lines(self):
        words = [
            dict(word, text=word["text"].rstrip(".?!"))
            for word in sentence_words_fixture()
        ]
        groups = caption_motion.build_caption_groups(
            sentence_segments_fixture(), words, "full_sentence",
        )
        self.assertEqual(
            [group["text"] for group in groups],
            ["Dry brittle hair?", "Try this botanical shampoo."],
        )
        self.assertTrue(all(1 <= len(group["lines"]) <= 2 for group in groups))

    def test_formal_words_accept_unicode_accents_after_normalization(self):
        segments = [{
            "segment_id": "seg_001", "text": "Caf\u00e9", "start_us": 0,
            "end_us": 500_000,
        }]
        words = [{
            "word_index": 0, "segment_id": "seg_001", "text": "Cafe\u0301",
            "start_us": 0, "end_us": 400_000, "confidence": 0.9,
        }]
        caption_motion._validate_words_against_segments(words, segments)

    def test_unspaced_cjk_consumes_multiple_exact_words_and_source_punctuation(self):
        segments = [{
            "segment_id": "seg_001", "text": "\u5934\u53d1\u5e72\u71e5\u3002\u7acb\u523b\u6539\u5584\uff1f",
            "start_us": 0, "end_us": 1_200_000,
        }]
        words = [
            {
                "word_index": index, "segment_id": "seg_001", "text": text,
                "start_us": index * 300_000, "end_us": (index + 1) * 300_000,
                "confidence": 0.9,
            }
            for index, text in enumerate(["\u5934\u53d1", "\u5e72\u71e5", "\u7acb\u523b", "\u6539\u5584"])
        ]
        caption_motion._validate_words_against_segments(words, segments)
        groups = caption_motion.build_caption_groups(
            segments, words, "full_sentence",
        )
        self.assertEqual(
            [group["text"] for group in groups],
            ["\u5934\u53d1 \u5e72\u71e5\u3002", "\u7acb\u523b \u6539\u5584?"],
        )

    def test_split_hook_body_only_places_hook_in_top_title(self):
        groups = caption_motion.build_caption_groups(
            segments_fixture(), words_fixture(), "split_hook_body",
        )
        self.assertEqual(
            [group["segment_id"] for group in groups if group["placement"] == "top_title"],
            ["seg_001"],
        )
        self.assertTrue(all(
            group["placement"] == "top_title"
            if group["role"] == "Hook" else group["placement"] == "body"
            for group in groups
        ))

    def test_semantic_keyword_marks_six_role_categories_and_timed_keywords(self):
        groups = caption_motion.build_caption_groups(
            semantic_segments_fixture(), semantic_words_fixture(), "semantic_keyword",
        )
        self.assertEqual(
            [group["semantic_category"] for group in groups],
            ["hook", "problem", "product", "result", "offer", "cta"],
        )
        self.assertTrue(all(len(group["keyword_word_indices"]) == 1 for group in groups))
        self.assertTrue(all(
            group["keyword_word_indices"][0]
            in {word["word_index"] for word in group["words"]}
            for group in groups
        ))

    def test_grouping_without_role_falls_back_to_punctuation_and_length(self):
        segments = segments_fixture()
        for segment in segments:
            segment.pop("role")
        groups = caption_motion.build_caption_groups(
            segments, words_fixture(), "stable_phrase_highlight",
        )
        self.assertEqual(
            [group["text"] for group in groups],
            ["Dry brittle hair?", "Try this botanical shampoo."],
        )

    def test_grouping_rejects_unknown_preset(self):
        with self.assertRaisesRegex(ValueError, "unknown caption preset"):
            caption_motion.build_caption_groups(
                segments_fixture(), words_fixture(), "custom_html",
            )


class CaptionAssignmentTests(unittest.TestCase):
    def setUp(self):
        self.catalog = caption_motion.load_caption_catalog(CATALOG)
        self.variants = [f"version_{index:03d}" for index in range(1, 11)]
        self.context = {
            "roles": ["Problem", "Product", "Demo", "Result", "CTA"],
            "text_density": 2.4,
            "safe_layouts": ["top_safe", "center_safe", "lower_safe"],
        }

    def test_assignments_are_deterministic_balanced_and_bounded(self):
        first = caption_motion.plan_caption_assignments(
            self.variants, self.catalog, self.context, seed=42,
        )
        second = caption_motion.plan_caption_assignments(
            self.variants, self.catalog, self.context, seed=42,
        )
        self.assertEqual(first, second)
        counts = Counter(item["preset_id"] for item in first)
        self.assertEqual(set(counts), set(caption_motion.PRESET_IDS))
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)
        self.assertEqual([item["variant_id"] for item in first], self.variants)
        self.assertTrue(all(0.92 <= item["size_scale"] <= 1.08 for item in first))

    def test_different_seed_changes_an_allowed_parameter(self):
        first = caption_motion.plan_caption_assignments(
            self.variants, self.catalog, self.context, seed=41,
        )
        second = caption_motion.plan_caption_assignments(
            self.variants, self.catalog, self.context, seed=42,
        )
        self.assertNotEqual(first, second)

    def test_role_and_safe_layout_exclude_unsuitable_presets(self):
        context = {
            "roles": ["Hook"],
            "safe_layouts": ["top_safe", "center_safe", "lower_safe"],
        }
        ranked = caption_motion._rank_presets(
            self.catalog["presets"], context, Counter(),
        )
        self.assertEqual(
            {item["preset_id"] for item in ranked}, {"word_focus", "split_hook_body"},
        )

    def test_unknown_user_preset_whitelist_fails_closed(self):
        context = dict(self.context, allowed_preset_ids=["word_focus", "custom_html"])
        with self.assertRaisesRegex(ValueError, "unknown caption preset whitelist"):
            caption_motion.plan_caption_assignments(
                self.variants, self.catalog, context, seed=42,
            )

    def test_unhashable_user_preset_whitelist_fails_closed(self):
        context = dict(self.context, allowed_preset_ids=[["word_focus"]])
        with self.assertRaisesRegex(ValueError, "unknown caption preset whitelist"):
            caption_motion.plan_caption_assignments(
                self.variants, self.catalog, context, seed=42,
            )

    def test_each_variant_has_one_closed_assignment(self):
        assignment = caption_motion.plan_caption_assignments(
            ["version_001"], self.catalog, self.context, seed=42,
        )[0]
        self.assertEqual(
            set(assignment),
            {
                "variant_id", "preset_id", "font_id", "palette_id",
                "edge_style", "motion_family", "layout_family", "size_scale",
                "selection_reason",
            },
        )


class CaptionRenderTests(unittest.TestCase):
    def setUp(self):
        self.catalog = caption_motion.load_caption_catalog(CATALOG)
        self.canvas = {"width": 1080, "height": 1920}
        self.safe = {"top": 120, "right": 80, "bottom": 320, "left": 80}

    def assignment(self, preset_id):
        preset = next(
            item for item in self.catalog["presets"]
            if item["preset_id"] == preset_id
        )
        return {
            "variant_id": "version_001", "preset_id": preset_id,
            "font_id": preset["fonts"][0], "palette_id": "palette_001",
            "edge_style": preset["edge_styles"][0],
            "motion_family": preset["motion_family"],
            "layout_family": preset["layout_family"],
            "size_scale": preset["size_scale"]["min"],
            "selection_reason": "fixture",
        }

    def test_each_preset_renders_distinct_safe_motion(self):
        outputs = {}
        for preset_id in caption_motion.PRESET_IDS:
            groups = caption_motion.build_caption_groups(
                segments_fixture(), words_fixture(), preset_id,
            )
            outputs[preset_id] = caption_motion.render_caption_layer(
                groups, self.assignment(preset_id), self.canvas, self.safe,
            )

        self.assertEqual(len({html for html, _, _ in outputs.values()}), 5)
        for rendered, calls, keyframes in outputs.values():
            combined = rendered + "".join(calls)
            self.assertIn('data-word-index="0"', rendered)
            self.assertIn("sans-serif", rendered)
            self.assertIn("--caption-scale:", rendered)
            self.assertIn("data-max-lines=\"2\"", rendered)
            self.assertIn('visibility: "hidden"', combined)
            self.assertNotIn("Math.random", combined)
            self.assertNotIn("Date.now", combined)
            self.assertTrue(keyframes)
            for banned in ("Inter", "Roboto", "Noto Sans", "Arial", "Poppins"):
                self.assertNotIn(banned, rendered)

    def test_render_declares_local_fonts_for_hyperframes(self):
        rendered, _, _ = caption_motion.render_caption_layer(
            caption_motion.build_caption_groups(
                segments_fixture(), words_fixture(), "word_focus",
            ), self.assignment("word_focus"), self.canvas, self.safe,
        )

        self.assertIn("@font-face", rendered)
        self.assertIn("src:local(\"Avenir Next Condensed\")", rendered)
        self.assertNotIn(", Impact", rendered)

    def test_short_word_group_compresses_entrance_before_exit(self):
        groups = caption_motion.build_caption_groups(
            segments_fixture(), words_fixture(), "word_focus",
        )
        groups[0]["start_us"] = 100_000
        groups[0]["end_us"] = 220_000
        groups[0]["words"][0]["start_us"] = 100_000
        groups[0]["words"][0]["end_us"] = 220_000
        _, calls, _ = caption_motion.render_caption_layer(
            [groups[0]], self.assignment("word_focus"), self.canvas, self.safe,
        )

        script = "".join(calls)
        self.assertIn("duration: 0.035", script)
        self.assertIn("}, 0.140);", script)
        self.assertIn("}, 0.180);", script)
        self.assertIn('visibility: "hidden" }, 0.220);', script)

    def test_render_escapes_text_and_keeps_color_block_tight_to_words(self):
        groups = caption_motion.build_caption_groups(
            segments_fixture(), words_fixture(), "stable_phrase_highlight",
        )
        groups[0]["text"] = '<script>alert("x")</script>'
        groups[0]["words"][0]["text"] = "<b>Dry</b>"
        rendered, _, _ = caption_motion.render_caption_layer(
            groups, self.assignment("stable_phrase_highlight"),
            self.canvas, self.safe,
        )

        self.assertNotIn("<script>", rendered)
        self.assertNotIn("<b>", rendered)
        self.assertIn("caption-chip", rendered)
        self.assertIn("display:inline-block", rendered)
        self.assertNotIn("width:100%", rendered)

    def test_split_hook_title_only_uses_top_zone_for_hook_group(self):
        groups = caption_motion.build_caption_groups(
            segments_fixture(), words_fixture(), "split_hook_body",
        )
        rendered, _, _ = caption_motion.render_caption_layer(
            groups, self.assignment("split_hook_body"), self.canvas, self.safe,
        )

        markup = rendered.split("</style>", 1)[1]
        self.assertEqual(markup.count("caption-zone-top"), 1)
        self.assertEqual(markup.count("caption-zone-body"), 1)

    def test_split_hook_body_zone_overrides_center_top_and_stays_lower(self):
        groups = caption_motion.build_caption_groups(
            segments_fixture(), words_fixture(), "split_hook_body",
        )
        rendered, _, _ = caption_motion.render_caption_layer(
            groups, self.assignment("split_hook_body"), self.canvas, self.safe,
        )

        self.assertIn(
            ".caption-zone-body{top:auto;bottom:600px}", rendered,
        )

    def test_render_rejects_assignment_outside_catalog_bounds(self):
        assignment = self.assignment("word_focus")
        assignment["size_scale"] = 1.081
        with self.assertRaisesRegex(ValueError, "caption assignment"):
            caption_motion.render_caption_layer(
                caption_motion.build_caption_groups(
                    segments_fixture(), words_fixture(), "word_focus",
                ),
                assignment, self.canvas, self.safe,
            )

    def test_full_sentence_restores_source_punctuation_and_emits_at_most_two_fitted_lines(self):
        words = [
            dict(word, text=word["text"].rstrip(".?!"))
            for word in sentence_words_fixture()
        ]
        groups = caption_motion.build_caption_groups(
            sentence_segments_fixture(), words, "full_sentence",
        )
        rendered, calls, _ = caption_motion.render_caption_layer(
            groups, self.assignment("full_sentence"), self.canvas, self.safe,
        )

        self.assertIn("hair?", rendered)
        self.assertIn("shampoo.", rendered)
        self.assertLessEqual(rendered.count('class="caption-line"'), 2 * len(groups))
        self.assertIn("fitTextFontSize", "".join(calls))
        self.assertIn("maxWidth:760", "".join(calls))
        self.assertIn("caption-keyword-soft", rendered)

    def test_allowed_layout_edge_and_semantic_category_change_output_and_pulse_resets(self):
        stable = self.assignment("stable_phrase_highlight")
        stable["edge_style"] = "underline"
        underlined, _, _ = caption_motion.render_caption_layer(
            caption_motion.build_caption_groups(
                segments_fixture(), words_fixture(), "stable_phrase_highlight",
            ), stable, self.canvas, self.safe,
        )
        self.assertIn("caption-edge-underline", underlined)
        self.assertIn("text-decoration", underlined)

        groups = caption_motion.build_caption_groups(
            semantic_segments_fixture(), semantic_words_fixture(),
            "semantic_keyword",
        )
        semantic, calls, _ = caption_motion.render_caption_layer(
            groups, self.assignment("semantic_keyword"), self.canvas, self.safe,
        )
        script = "".join(calls)
        self.assertIn("caption-layout-top_safe", semantic)
        self.assertIn("semantic-category-product", semantic)
        markup = semantic.split("</style>", 1)[1]
        self.assertNotIn("caption-zone-body", markup)
        self.assertNotIn("caption-zone-top", markup)
        category_calls = {
            group["semantic_category"]: next(
                call for call in calls
                if f'data-word-index=\\"{group["keyword_word_indices"][0]}\\"' in call
                and "scale: 1.04" in call
            )
            for group in groups
        }
        self.assertIn('#FFEA00', category_calls["hook"])
        self.assertIn('#FFFFFF', category_calls["product"])
        self.assertIn('#000000', category_calls["result"])
        self.assertIn("scale: 1, duration: 0.08", script)
        self.assertNotIn("}, 0.000);", script)

    def test_semantic_motion_highlights_only_planned_keyword(self):
        groups = caption_motion.build_caption_groups(
            semantic_segments_fixture(), semantic_words_fixture(),
            "semantic_keyword",
        )
        rendered, calls, _ = caption_motion.render_caption_layer(
            groups, self.assignment("semantic_keyword"), self.canvas, self.safe,
        )

        self.assertEqual(
            "".join(calls).count("scale: 1.04"), len(groups),
        )
        self.assertIn('data-word-index="0"', rendered)


class CaptionSafetyTests(unittest.TestCase):
    def setUp(self):
        catalog = caption_motion.load_caption_catalog(CATALOG)
        preset = next(item for item in catalog["presets"] if item["preset_id"] == "stable_phrase_highlight")
        self.assignment = {
            "variant_id": "version_001", "preset_id": preset["preset_id"],
            "font_id": preset["fonts"][0], "palette_id": "palette_001",
            "edge_style": preset["edge_styles"][0],
            "motion_family": preset["motion_family"],
            "layout_family": preset["layout_family"], "size_scale": 1.0,
            "selection_reason": "fixture",
        }
        self.groups = caption_motion.build_caption_groups(
            segments_fixture(), words_fixture(), "stable_phrase_highlight",
        )
        self.canvas = {"width": 1080, "height": 1920}
        self.safe = {"top": 120, "right": 80, "bottom": 320, "left": 80}

    def test_missing_person_or_product_regions_requires_manual_review(self):
        groups = json.loads(json.dumps(self.groups))
        for group in groups:
            group["words"] = group["words"][:1]
            group["line_word_counts"] = [1]
        result = caption_motion.check_caption_safety(
            groups, self.assignment, self.canvas, self.safe, [],
        )

        self.assertEqual(result["status"], "manual_review_required")
        self.assertEqual(result["sync_status"], "passed")
        self.assertEqual(result["size_status"], "passed")
        self.assertEqual(result["safe_area_status"], "manual_review_required")
        self.assertIn("missing_occupied_regions:person,product", result["issues"])

    def test_missing_regions_do_not_mask_known_geometry_overflow(self):
        groups = json.loads(json.dumps(self.groups))
        groups[0]["words"] = [dict(groups[0]["words"][0], display_text="W" * 30)]
        groups[0]["line_word_counts"] = [1]

        result = caption_motion.check_caption_safety(
            groups, self.assignment, self.canvas, self.safe, [],
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["safe_area_status"], "failed")
        self.assertIn("missing_occupied_regions:person,product", result["issues"])
        self.assertIn("safe_area_overflow", result["issues"])

    def test_invalid_size_lines_and_word_time_fail_closed(self):
        assignment = dict(self.assignment, size_scale=0.91)
        groups = json.loads(json.dumps(self.groups))
        groups[0]["line_word_counts"] = [1, 1, 1]
        groups[0]["words"][0].pop("start_us")

        result = caption_motion.check_caption_safety(
            groups, assignment, self.canvas, self.safe,
            [{"kind": "person", "x": 0, "y": 0, "width": 1, "height": 1},
             {"kind": "product", "x": 0, "y": 0, "width": 1, "height": 1}],
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["sync_status"], "failed")
        self.assertEqual(result["size_status"], "failed")
        self.assertIn("more_than_two_lines", result["issues"])
        self.assertIn("missing_word_time", result["issues"])

    def test_no_safe_layout_fails_after_bounded_scale_and_decoration_steps(self):
        result = caption_motion.check_caption_safety(
            self.groups, self.assignment, self.canvas, self.safe,
            [{"kind": "person", "x": 0, "y": 0, "width": 1080, "height": 1920},
             {"kind": "product", "x": 0, "y": 0, "width": 1080, "height": 1920},
             {"kind": "packaging", "x": 0, "y": 0, "width": 1080, "height": 1920}],
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["selected_layout"], "lower_safe")
        self.assertEqual(result["resolution_steps"][-2:], [
            "suggest_remove_decoration", "fail_no_safe_position",
        ])
        self.assertTrue(any(step.startswith("try_layout:") for step in result["resolution_steps"]))
        self.assertIn("try_size_scale:0.92", result["resolution_steps"])

    def test_known_collision_requires_rerender_instead_of_passing_old_preview(self):
        groups = json.loads(json.dumps(self.groups))
        for group in groups:
            group["words"] = group["words"][:1]
            group["line_word_counts"] = [1]
        result = caption_motion.check_caption_safety(
            groups, self.assignment, self.canvas, self.safe,
            [{"kind": "person", "x": 0, "y": 900, "width": 1080, "height": 1020},
             {"kind": "product", "x": 0, "y": 0, "width": 1, "height": 1}],
        )

        self.assertEqual(result["status"], "adjustment_required")
        self.assertEqual(result["selected_layout"], "lower_safe")
        self.assertNotEqual(result["recommended_layout"], "lower_safe")
        self.assertIn("occupied_collision", result["issues"])

    def test_caption_box_outside_safe_area_is_reported(self):
        result = caption_motion.check_caption_safety(
            self.groups, self.assignment, self.canvas,
            {"top": 900, "right": 80, "bottom": 900, "left": 80},
            [{"kind": "person", "x": 0, "y": 0, "width": 1, "height": 1},
             {"kind": "product", "x": 1079, "y": 0, "width": 1, "height": 1}],
        )

        self.assertEqual(result["status"], "failed")
        self.assertIn("safe_area_overflow", result["issues"])

    def test_split_hook_geometry_uses_rendered_top_title_offset(self):
        catalog = caption_motion.load_caption_catalog(CATALOG)
        preset = next(item for item in catalog["presets"] if item["preset_id"] == "split_hook_body")
        assignment = dict(
            self.assignment, preset_id="split_hook_body", font_id=preset["fonts"][0],
            edge_style=preset["edge_styles"][0], motion_family=preset["motion_family"],
            layout_family=preset["layout_family"],
        )
        groups = caption_motion.build_caption_groups(
            segments_fixture(), words_fixture(), "split_hook_body",
        )

        result = caption_motion.check_caption_safety(
            groups, assignment, self.canvas, self.safe,
            [{"kind": "person", "x": 0, "y": 230, "width": 1080, "height": 100},
             {"kind": "product", "x": 0, "y": 0, "width": 1, "height": 1}],
        )

        self.assertNotEqual(result["status"], "passed")
        self.assertIn("occupied_collision", result["issues"])

    def test_long_unfitted_line_and_malformed_counts_fail_closed(self):
        groups = json.loads(json.dumps(self.groups))
        groups[0]["words"][0]["display_text"] = "W" * 40
        overflow = caption_motion.check_caption_safety(
            groups, self.assignment, self.canvas, self.safe,
            [{"kind": "person", "x": 0, "y": 0, "width": 1, "height": 1},
             {"kind": "product", "x": 1079, "y": 0, "width": 1, "height": 1}],
        )
        self.assertNotEqual(overflow["status"], "passed")
        self.assertIn("safe_area_overflow", overflow["issues"])

        for counts in ([1.5, 1.5], [1, 1], [0, 3], "3"):
            with self.subTest(counts=counts):
                malformed = json.loads(json.dumps(self.groups))
                malformed[0]["line_word_counts"] = counts
                result = caption_motion.check_caption_safety(
                    malformed, self.assignment, self.canvas, self.safe, [],
                )
                self.assertEqual(result["status"], "failed")
                self.assertIn("invalid_line_word_counts", result["issues"])

    def test_wide_latin_cjk_and_chip_padding_use_conservative_bounds(self):
        regions = [
            {"kind": "person", "x": 0, "y": 0, "width": 1, "height": 1},
            {"kind": "product", "x": 1079, "y": 0, "width": 1, "height": 1},
        ]
        for text in ("W" * 18, "洗护" * 7):
            with self.subTest(text=text):
                groups = json.loads(json.dumps(self.groups))
                groups[0]["words"] = [dict(groups[0]["words"][0], display_text=text)]
                groups[0]["line_word_counts"] = [1]
                result = caption_motion.check_caption_safety(
                    groups, self.assignment, self.canvas, self.safe, regions,
                )
                self.assertNotEqual(result["status"], "passed")
                self.assertIn("safe_area_overflow", result["issues"])

        chip = json.loads(json.dumps(self.groups))
        chip[0]["words"] = [dict(chip[0]["words"][0], display_text="AAAAAAAA")]
        chip[0]["line_word_counts"] = [1]
        result = caption_motion.check_caption_safety(
            chip, self.assignment, {"width": 600, "height": 1920}, self.safe,
            [{"kind": "person", "x": 0, "y": 0, "width": 1, "height": 1},
             {"kind": "product", "x": 599, "y": 0, "width": 1, "height": 1}],
        )
        self.assertNotEqual(result["status"], "passed")
        self.assertIn("safe_area_overflow", result["issues"])


if __name__ == "__main__":
    unittest.main()
