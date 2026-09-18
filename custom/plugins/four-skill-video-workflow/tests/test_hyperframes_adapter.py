import copy
import hashlib
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tiktok_remix.hyperframes_adapter import (
    build_hyperframes_project,
    hyperframes_evidence_is_fresh,
    hyperframes_capabilities,
    verify_formal_packaging,
    verify_hyperframes_project,
)
from tiktok_remix import hyperframes_adapter
from tiktok_remix.packaging import packaging_plan_sha256, plan_packaging
from tiktok_remix.transition_motion import load_transition_catalog, plan_transition_motion


render_dynamic_packaging_layer = getattr(
    hyperframes_adapter, "render_dynamic_packaging_layer", None,
)
render_transition_motion_layer = getattr(
    hyperframes_adapter, "render_transition_motion_layer", None,
)


def style_fixture():
    return {
        "version": "1.0",
        "style_id": "electric-product",
        "colors": {"primary": "#FF0050", "text": "#FFFFFF", "background": "#101820"},
        "font_family": "Arial",
        "safe_area": {"top": 120, "right": 80, "bottom": 320, "left": 80},
    }


def packaged_fixture(*, required_capabilities=None):
    return {
        "version": "2.0",
        "video_id": "version_001",
        "parent_timeline_sha256": "a" * 64,
        "required_capabilities": ["text.basic"] if required_capabilities is None else required_capabilities,
        "canvas": {"width": 1080, "height": 1920},
        "duration_us": 9_000_000,
        "tracks": [{
            "track_id": "text_001",
            "type": "text",
            "segments": [{
                "segment_id": "cta_001",
                "asset_kind": "text",
                "text": "Shop <now> & save",
                "source_range": {"start_us": 0, "end_us": 2_000_000},
                "timeline_range": {"start_us": 7_000_000, "end_us": 9_000_000},
                "volume": 1.0,
                "opacity": 1.0,
                "speed": 1.0,
                "style_preset": "cta.primary",
                "transform": {"x": 0, "y": 500, "scale_x": 1, "scale_y": 1, "rotation_deg": 0},
                "keyframes": [],
                "provenance": {"source_id": "text", "source_fingerprint": "approved-script-hash"},
            }],
        }],
        "transitions": [],
        "effects": [],
    }


def packaged_text_fixture():
    payload = packaged_fixture(required_capabilities=["keyframe.transform", "text.basic"])
    payload["tracks"][0]["segments"][0]["keyframes"] = [
        {"offset_us": 0, "property": "x", "value": 0},
        {"offset_us": 500_000, "property": "x", "value": 20},
    ]
    return payload


def roughcut_segment(source_id, start_us=0, end_us=9_000_000):
    return {
        "segment_id": "media_001",
        "source_range": {"start_us": 0, "end_us": end_us - start_us},
        "timeline_range": {"start_us": start_us, "end_us": end_us},
        "volume": 1.0,
        "transform": {"x": 0, "y": 0, "scale_x": 1, "scale_y": 1, "rotation_deg": 0},
        "provenance": {"source_id": source_id, "source_fingerprint": "media-hash"},
    }


def dynamic_decisions_fixture(effect_ids, *, execution_status="selected", safety="passed"):
    decisions = []
    for index, effect_id in enumerate(effect_ids):
        start_us = index * 1_000_000
        target = {
            "target_id": f"target_{index:03d}", "target_kind": "product",
            "confidence": 0.94,
            "keyframes": [
                {"at_us": start_us, "bbox": {"x": 0.55, "y": 0.22, "width": 0.25, "height": 0.46}},
                {"at_us": start_us + 500_000, "bbox": {"x": 0.57, "y": 0.23, "width": 0.25, "height": 0.46}},
            ],
        }
        if effect_id in {
            "product.outline", "product.surface_sweep", "product.local_magnifier",
        }:
            target["keyframes"] = target["keyframes"][:1]
        if effect_id in {"product.outline", "product.surface_sweep"}:
            target.update(
                mask_path=f"artifacts/07_compose/masks/scene_{index:03d}.png",
                mask_sha256=f"{index + 1:064x}",
            )
        if effect_id == "cta.generic_prompt":
            target = {"target_id": "purchase_entry", "target_kind": "purchase_entry"}
        decisions.append({
            "variant_id": "version_001", "scene_id": f"scene_{index:03d}",
            "event_type": "cta" if effect_id == "cta.generic_prompt" else "product_emphasis",
            "target": target,
            "source_evidence": {
                "segment_id": f"seg_{index:03d}", "intent_tags": [], "fact_refs": [],
                "timing_segment_id": f"seg_{index:03d}",
                **({"cta_copy": "查看商品"} if effect_id == "cta.generic_prompt" else {}),
            },
            "effect_id": effect_id, "start_us": start_us, "end_us": start_us + 900_000,
            "placement": {
                "anchor": "bottom_right", "fallback_anchors": ["top_left"],
                "bbox": None if effect_id == "cta.generic_prompt" else {
                    "x": 0.55, "y": 0.22, "width": 0.25, "height": 0.46,
                },
            },
            "intensity": "medium", "sfx_cue": None,
            "fallback": {"original_effect_id": effect_id, "reasons": []},
            "execution_status": execution_status,
            "safety": {"status": safety, "issues": []}, "review_status": "pending",
        })
    return decisions


def dynamic_asset_urls_fixture():
    return {
        "artifacts/07_compose/masks/scene_001.png": "assets/mask-outline.png",
        "artifacts/07_compose/masks/scene_002.png": "assets/mask-sweep.png",
    }


def transition_decisions_fixture(preset_ids, *, outgoing_tail_us=500_000):
    overlay = {
        "cut.flash_white", "cut.dip_black", "cut.radial_burst", "cut.brush_wipe",
    }
    return [{
        "transition_id": f"transition_{index:03d}", "variant_id": "version_001",
        "event_type": "opening" if preset_id.startswith("opening.") else "cut",
        "anchor_id": "opening_000" if preset_id.startswith("opening.") else "cut_001",
        "source_segment_ids": ["scene_001"] if preset_id.startswith("opening.") else ["scene_001", "scene_002"],
        "anchor_us": 0 if preset_id.startswith("opening.") else 2_000_000,
        "start_us": 0 if preset_id.startswith("opening.") else 2_000_000,
        "end_us": 400_000 if preset_id.startswith("opening.") else 2_300_000,
        "preset_id": preset_id,
        "render_mode": (
            "opening_reveal" if preset_id.startswith("opening.")
            else "hard_cut" if preset_id == "cut.hard"
            else "single_cut_overlay" if preset_id in overlay
            else "dual_shot_blend"
        ),
        "direction": "right", "intensity": "medium",
        "score": {"total": 90, "best": 90}, "seed": 41,
        "state": "hard_cut" if preset_id == "cut.hard" else "selected",
        "reason": "fixture", "fallback_chain": ["cut.hard"],
        "sfx_cue": "none", "safety": {"critical_event": False, "occupied_regions": []},
        "handles": {"outgoing_tail_us": outgoing_tail_us, "incoming_head_us": 500_000},
    } for index, preset_id in enumerate(preset_ids)]


def transition_timeline_fixture():
    return {
        "video_id": "version_001", "duration_us": 4_000_000,
        "canvas": {"width": 1080, "height": 1920},
        "tracks": [{
            "track_id": "main_video", "type": "video",
            "segments": [{
                "segment_id": "scene_001",
                "source_range": {"start_us": 0, "end_us": 1_500_000},
                "timeline_range": {"start_us": 0, "end_us": 2_000_000},
                "provenance": {"source_id": "source_left", "source_fingerprint": "left"},
            }, {
                "segment_id": "scene_002",
                "source_range": {"start_us": 0, "end_us": 2_000_000},
                "timeline_range": {"start_us": 2_000_000, "end_us": 4_000_000},
                "provenance": {"source_id": "source_right", "source_fingerprint": "right"},
            }],
        }],
    }


class HyperFramesAdapterTests(unittest.TestCase):
    def test_transition_layer_sits_between_dynamic_and_captions(self):
        self.assertIsNotNone(render_transition_motion_layer)
        html_output, _, _ = render_transition_motion_layer(
            transition_decisions_fixture(["opening.focus_reveal"]),
            transition_timeline_fixture(), {"width": 1080, "height": 1920},
            "assets/base.mp4", {},
        )
        self.assertIn('data-transition-preset="opening.focus_reveal"', html_output)
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(
                root, with_transitions=True,
            )
            output = root / "out"
            report = build_hyperframes_project(
                packaging, style, output, timeline_path=timeline,
                timings_path=timings, asset_manifest_path=assets,
                source_manifest_path=sources, preview_path=preview, fps=30,
            )
            project = (output / "index.html").read_text(encoding="utf-8")
            self.assertEqual(report["layers"], [
                "caption_motion", "dynamic_packaging", "transition_motion",
            ])
            self.assertIn("#transition_motion{z-index:25}", project)
            self.assertLess(project.index('id="dynamic_packaging"'), project.index('id="transition_motion"'))
            self.assertLess(project.index('id="transition_motion"'), project.index('id="caption_motion"'))
            self.assertIn('font-family:"Arial"', project)
            for key in (
                "transition_catalog", "transition_observations",
                "transition_decisions", "transition_sources",
            ):
                self.assertIn(key, report["input_sha256"])

    def test_hard_cut_creates_no_dom_or_tween(self):
        self.assertIsNotNone(render_transition_motion_layer)
        html_output, calls, keyframes = render_transition_motion_layer(
            transition_decisions_fixture(["cut.hard"]), transition_timeline_fixture(),
            {"width": 1080, "height": 1920}, "assets/base.mp4", {},
        )
        self.assertEqual((html_output, calls, keyframes), ("", [], []))

    def test_opening_focus_reveal_blurs_visible_main_track_without_opaque_cover(self):
        html_output, calls, _ = render_transition_motion_layer(
            transition_decisions_fixture(["opening.focus_reveal"]),
            transition_timeline_fixture(), {"width": 1080, "height": 1920},
            "assets/base.mp4", {},
        )

        opening = re.search(r'<div id="transition_000"[^>]+>', html_output).group()
        self.assertIn("backdrop-filter:blur(18px)", opening)
        self.assertNotIn("background:", opening)
        self.assertIn('backdropFilter: "blur(18px)"', "".join(calls))
        self.assertIn('backdropFilter: "blur(0px)"', "".join(calls))

    def test_every_approved_visual_preset_has_a_closed_renderer(self):
        self.assertIsNotNone(render_transition_motion_layer)
        visual_presets = {
            "opening.focus_reveal", "cut.directional_whip", "cut.flash_white",
            "cut.dip_black", "cut.soft_dissolve", "cut.radial_burst", "cut.spin",
            "cut.brush_wipe", "cut.diagonal_wipe", "cut.radial_zoom",
        }
        for preset_id in sorted(visual_presets):
            with self.subTest(preset_id=preset_id):
                html_output, calls, _ = render_transition_motion_layer(
                    transition_decisions_fixture([preset_id]), transition_timeline_fixture(),
                    {"width": 1080, "height": 1920}, "assets/base.mp4",
                    {"scene_001": "assets/source-left.mp4"},
                )
                self.assertIn(f'data-transition-preset="{preset_id}"', html_output)
                self.assertTrue(calls)

    def test_real_planner_dual_shot_window_keeps_incoming_media_continuous(self):
        self.assertIsNotNone(render_transition_motion_layer)
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            packaging, timeline, *_ = self._formal_inputs(root, with_transitions=True)
            timeline_payload = json.loads(timeline.read_text(encoding="utf-8"))
            decision = next(
                item for item in json.loads(packaging.read_text(encoding="utf-8"))["transition_motion"]["decisions"]
                if item["render_mode"] == "dual_shot_blend"
            )

            html_output, calls, _ = render_transition_motion_layer(
                [decision], timeline_payload, {"width": 1080, "height": 1920},
                "assets/base.mp4", {"scene_001": "assets/source-left.mp4"},
            )

        self.assertEqual(
            (decision["preset_id"], decision["start_us"], decision["anchor_us"], decision["end_us"]),
            ("cut.directional_whip", 2_000_000, 2_000_000, 2_260_000),
        )
        incoming = re.search(r'<video id="transition_000_incoming"[^>]+>', html_output).group()
        self.assertIn('data-start="2.000000" data-duration="0.260000"', incoming)
        self.assertIn('data-media-start="2.000000"', incoming)
        self.assertEqual(2.0 + 0.26, decision["end_us"] / 1_000_000)
        self.assertIn('data-transition-source="scene_001"', html_output)
        self.assertIn('src="assets/source-left.mp4"', html_output)
        self.assertIn('data-media-start="2.000000"', html_output)
        self.assertIn("opacity", "".join(calls))

    def test_dynamic_renderer_emits_four_product_families_and_generic_cta(self):
        self.assertIsNotNone(render_dynamic_packaging_layer)
        html_output, calls, keyframes = render_dynamic_packaging_layer(
            dynamic_decisions_fixture([
                "product.tracked_marker", "product.outline",
                "product.surface_sweep", "product.local_magnifier",
                "cta.generic_prompt",
            ]),
            {"width": 1080, "height": 1920},
            {"top": 120, "right": 80, "bottom": 320, "left": 80},
            "assets/base.mp4", dynamic_asset_urls_fixture(),
        )

        for family in (
            "tracked-marker", "product-outline", "surface-sweep",
            "local-magnifier", "cta-prompt",
        ):
            self.assertIn(f'data-effect-family="{family}"', html_output)
        self.assertIn('data-element-kind="cta_text"', html_output)
        self.assertTrue(calls)
        self.assertTrue(keyframes)

    def test_cancelled_or_failed_decisions_are_not_rendered(self):
        self.assertIsNotNone(render_dynamic_packaging_layer)
        html_output, _, _ = render_dynamic_packaging_layer(
            dynamic_decisions_fixture(
                ["product.outline"], execution_status="cancelled", safety="failed",
            ),
            {"width": 1080, "height": 1920},
            {"top": 120, "right": 80, "bottom": 320, "left": 80},
            "assets/base.mp4", {},
        )

        self.assertNotIn("product-outline", html_output)

    def test_dynamic_renderer_uses_only_bound_approved_alpha_for_sticker_fallback(self):
        decisions = dynamic_decisions_fixture(
            ["annotation.focus_circle"], execution_status="degraded",
        )
        decisions[0]["fallback"] = {
            "original_effect_id": "product.outline", "reasons": ["missing_mask"],
        }
        html_output, calls, _ = render_dynamic_packaging_layer(
            decisions,
            {"width": 1080, "height": 1920},
            {"top": 120, "right": 80, "bottom": 320, "left": 80},
            "assets/base.mp4", {"annotation.focus_circle": "assets/focus-circle.mov"},
        )

        self.assertIn('data-effect-family="sticker-fallback"', html_output)
        self.assertIn('src="assets/focus-circle.mov"', html_output)
        self.assertTrue(calls)

    def test_local_magnifier_fails_closed_for_a_moving_target(self):
        decisions = dynamic_decisions_fixture(["product.local_magnifier"])
        decisions[0]["target"]["keyframes"].append({
            "at_us": 500_000,
            "bbox": {"x": 0.57, "y": 0.23, "width": 0.25, "height": 0.46},
        })
        with self.assertRaisesRegex(ValueError, "static magnifier"):
            render_dynamic_packaging_layer(
                decisions,
                {"width": 1080, "height": 1920},
                {"top": 120, "right": 80, "bottom": 320, "left": 80},
                "assets/base.mp4", {},
            )

    def test_local_magnifier_scales_clone_and_keeps_target_centered(self):
        html_output, _, _ = render_dynamic_packaging_layer(
            dynamic_decisions_fixture(["product.local_magnifier"]),
            {"width": 1080, "height": 1920},
            {"top": 120, "right": 80, "bottom": 320, "left": 80},
            "assets/base.mp4", {},
        )

        match = re.search(
            r'data-effect-family="local-magnifier"[^>]*width:(?P<outer_width>[\d.]+)px;'
            r'height:(?P<outer_height>[\d.]+)px[^>]*>.*?<video[^>]*style="[^"]*'
            r'width:(?P<video_width>[\d.]+)px;height:(?P<video_height>[\d.]+)px;'
            r'left:(?P<left>-?[\d.]+)px;top:(?P<top>-?[\d.]+)px',
            html_output,
        )
        self.assertIsNotNone(match)
        geometry = {key: float(value) for key, value in match.groupdict().items()}
        scale = geometry["video_width"] / 1080
        self.assertGreater(scale, 1)
        self.assertAlmostEqual(geometry["video_height"] / 1920, scale, places=6)
        self.assertAlmostEqual(geometry["left"] + 729 * scale, geometry["outer_width"] / 2, places=3)
        self.assertAlmostEqual(geometry["top"] + 864 * scale, geometry["outer_height"] / 2, places=3)

    def test_local_magnifier_inner_timed_video_has_stable_id(self):
        html_output, _, _ = render_dynamic_packaging_layer(
            dynamic_decisions_fixture(["product.local_magnifier"]),
            {"width": 1080, "height": 1920},
            {"top": 120, "right": 80, "bottom": 320, "left": 80},
            "assets/base.mp4", {},
        )

        self.assertIn('id="dynamic_000_media" data-start="0"', html_output)

    def test_tracked_marker_interpolates_bbox_at_observation_times_and_decision_edges(self):
        decisions = dynamic_decisions_fixture(["product.tracked_marker"])
        decisions[0]["start_us"] = 200_000
        decisions[0]["end_us"] = 800_000
        decisions[0]["target"]["keyframes"] = [
            {"at_us": 0, "bbox": {"x": .1, "y": .2, "width": .2, "height": .3}},
            {"at_us": 400_000, "bbox": {"x": .3, "y": .4, "width": .25, "height": .2}},
            {"at_us": 1_000_000, "bbox": {"x": .5, "y": .6, "width": .3, "height": .1}},
        ]

        try:
            html_output, calls, keyframes = render_dynamic_packaging_layer(
                decisions,
                {"width": 1080, "height": 1920},
                {"top": 120, "right": 80, "bottom": 320, "left": 80},
                "assets/base.mp4", {},
            )
        except ValueError as error:
            self.fail(f"valid scene keyframes were rejected: {error}")

        self.assertIn("transform-origin:top left", html_output)
        self.assertNotIn("transform:translate", html_output)
        self.assertTrue(any(
            'fromTo("#dynamic_000", { opacity: 0, x: 216.000, y: 576.000, scaleX: 1, scaleY: 1 }' in call
            for call in calls
        ))
        self.assertTrue(any(
            'x: 324.000, y: 768.000, scaleX: 1.111111, scaleY: 0.800000, '
            'duration: 0.200000, ease: "none" }, 0.200000);' in call
            for call in calls
        ))
        self.assertTrue(any(
            'x: 468.000, y: 1024.000, scaleX: 1.259259, scaleY: 0.533333, '
            'duration: 0.400000, ease: "none" }, 0.400000);' in call
            for call in calls
        ))
        self.assertFalse(any("left:" in call or "top:" in call or "width:" in call or "height:" in call for call in calls))
        self.assertTrue({200, 400, 800}.issubset(keyframes))

    def test_surface_sweep_marks_only_its_intentional_clipped_overflow(self):
        html_output, _, _ = render_dynamic_packaging_layer(
            dynamic_decisions_fixture(["product.surface_sweep"]),
            {"width": 1080, "height": 1920},
            {"top": 120, "right": 80, "bottom": 320, "left": 80},
            "assets/base.mp4", {"artifacts/07_compose/masks/scene_000.png": "assets/mask.png"},
        )

        self.assertIn('<div data-layout-allow-overflow ', html_output)
        self.assertEqual(html_output.count("data-layout-allow-overflow"), 1)

    def test_product_outline_uses_mask_as_luminance_not_visible_image(self):
        html_output, _, _ = render_dynamic_packaging_layer(
            dynamic_decisions_fixture(["product.outline"]),
            {"width": 1080, "height": 1920},
            {"top": 120, "right": 80, "bottom": 320, "left": 80},
            "assets/base.mp4", {"artifacts/07_compose/masks/scene_000.png": "assets/mask.png"},
        )

        self.assertIn('data-effect-family="product-outline"', html_output)
        self.assertIn("mask-mode:luminance", html_output)
        self.assertIn("-webkit-mask:", html_output)
        self.assertNotIn('<img id="dynamic_000"', html_output)

    def test_short_cta_clamps_every_animation_to_its_decision_interval(self):
        decisions = dynamic_decisions_fixture(["cta.generic_prompt"])
        decisions[0]["start_us"] = 3_400_000
        decisions[0]["end_us"] = 4_000_000

        _, calls, _ = render_dynamic_packaging_layer(
            decisions,
            {"width": 1080, "height": 1920},
            {"top": 120, "right": 80, "bottom": 320, "left": 80},
            "assets/base.mp4", {},
        )

        self.assertTrue(calls)
        for call in calls:
            start_match = re.search(r', ([\d.]+)\);$', call)
            self.assertIsNotNone(start_match, call)
            animation_start = float(start_match.group(1))
            self.assertGreaterEqual(animation_start, 3.4, call)
            self.assertLessEqual(animation_start, 4.0, call)
            duration_match = re.search(r'duration: ([\d.]+)', call)
            if duration_match:
                animation_duration = float(duration_match.group(1))
                repeat_match = re.search(r'repeat: (\d+)', call)
                cycles = int(repeat_match.group(1)) + 1 if repeat_match else 1
                self.assertGreater(animation_duration, 0, call)
                self.assertLessEqual(
                    animation_start + animation_duration * cycles,
                    4.0 + 1e-9,
                    call,
                )

    def test_short_cta_preserves_microsecond_decision_boundary(self):
        decisions = dynamic_decisions_fixture(["cta.generic_prompt"])
        decisions[0]["start_us"] = 3_400_001
        decisions[0]["end_us"] = 4_000_501

        _, calls, _ = render_dynamic_packaging_layer(
            decisions,
            {"width": 1080, "height": 1920},
            {"top": 120, "right": 80, "bottom": 320, "left": 80},
            "assets/base.mp4", {},
        )

        for call in calls:
            start_match = re.search(r', ([\d.]+)\);$', call)
            self.assertIsNotNone(start_match, call)
            animation_start = float(start_match.group(1))
            duration_match = re.search(r'duration: ([\d.]+)', call)
            repeat_match = re.search(r'repeat: (\d+)', call)
            animation_duration = float(duration_match.group(1)) if duration_match else 0
            cycles = int(repeat_match.group(1)) + 1 if repeat_match else 1
            self.assertLessEqual(
                animation_start + animation_duration * cycles,
                4.000501 + 1e-9,
                call,
            )

    def test_sticker_anchor_maps_to_safe_area_instead_of_stale_target_bbox(self):
        decisions = dynamic_decisions_fixture(
            ["annotation.focus_circle"], execution_status="degraded",
        )
        html_output, _, _ = render_dynamic_packaging_layer(
            decisions,
            {"width": 1080, "height": 1920},
            {"top": 120, "right": 80, "bottom": 320, "left": 80},
            "assets/base.mp4", {"annotation.focus_circle": "assets/focus-circle.mov"},
        )

        match = re.search(
            r'data-effect-family="sticker-fallback"[^>]*style="[^"]*'
            r'left:(?P<left>[\d.]+)px;top:(?P<top>[\d.]+)px;'
            r'width:(?P<width>[\d.]+)px;height:(?P<height>[\d.]+)px',
            html_output,
        )
        self.assertIsNotNone(match)
        box = {key: float(value) for key, value in match.groupdict().items()}
        self.assertNotEqual(box["left"], 594)
        self.assertAlmostEqual(box["left"] + box["width"], 1000, places=3)
        self.assertAlmostEqual(box["top"] + box["height"], 1600, places=3)

    def test_target_bound_sticker_uses_observed_target_bbox(self):
        decisions = dynamic_decisions_fixture(
            ["annotation.focus_circle"], execution_status="degraded",
        )
        decisions[0]["placement"]["anchor"] = None
        decisions[0]["placement"]["bbox"] = {
            "x": .1, "y": .1, "width": .1, "height": .1,
        }
        html_output, _, _ = render_dynamic_packaging_layer(
            decisions,
            {"width": 1080, "height": 1920},
            {"top": 120, "right": 80, "bottom": 320, "left": 80},
            "assets/base.mp4", {"annotation.focus_circle": "assets/focus-circle.mov"},
        )

        self.assertIn(
            "left:594.000px;top:422.400px;width:270.000px;height:883.200px",
            html_output,
        )

    def test_sticker_rejects_anchor_outside_closed_approved_set(self):
        decisions = dynamic_decisions_fixture(
            ["annotation.focus_circle"], execution_status="degraded",
        )
        decisions[0]["placement"]["anchor"] = "job_defined_anchor"
        with self.assertRaisesRegex(ValueError, "approved sticker anchor"):
            render_dynamic_packaging_layer(
                decisions,
                {"width": 1080, "height": 1920},
                {"top": 120, "right": 80, "bottom": 320, "left": 80},
                "assets/base.mp4", {"annotation.focus_circle": "assets/focus-circle.mov"},
            )

    def test_all_closed_sticker_anchors_map_to_the_named_safe_position(self):
        for anchor in (
            "top_left", "top_center", "top_right", "left_center", "center",
            "right_center", "bottom_left", "bottom_center", "bottom_right",
        ):
            with self.subTest(anchor=anchor):
                decisions = dynamic_decisions_fixture(
                    ["annotation.focus_circle"], execution_status="degraded",
                )
                decisions[0]["placement"]["anchor"] = anchor
                try:
                    html_output, _, _ = render_dynamic_packaging_layer(
                        decisions,
                        {"width": 1080, "height": 1920},
                        {"top": 120, "right": 80, "bottom": 320, "left": 80},
                        "assets/base.mp4",
                        {"annotation.focus_circle": "assets/focus-circle.mov"},
                    )
                except (KeyError, ValueError) as error:
                    self.fail(f"approved anchor {anchor} was rejected: {error}")
                match = re.search(
                    r'left:(?P<left>[\d.]+)px;top:(?P<top>[\d.]+)px;'
                    r'width:(?P<width>[\d.]+)px;height:(?P<height>[\d.]+)px',
                    html_output,
                )
                self.assertIsNotNone(match)
                box = {key: float(value) for key, value in match.groupdict().items()}
                expected_left = 80 if "left" in anchor else (
                    1000 - box["width"] if "right" in anchor
                    else 80 + (920 - box["width"]) / 2
                )
                expected_top = 120 if "top" in anchor else (
                    1600 - box["height"] if "bottom" in anchor
                    else 120 + (1480 - box["height"]) / 2
                )
                self.assertAlmostEqual(box["left"], expected_left, places=3)
                self.assertAlmostEqual(box["top"], expected_top, places=3)

    def _formal_inputs(self, root: Path, *, with_transitions=False):
        (root / "job.json").write_text(json.dumps({
            "schema_version": "1.0.0", "job_id": "formal_fixture",
            "workflow_version": "2.0", "created_at": "2026-08-13T00:00:00Z",
            "product_ref": {"product_id": "product_fixture"},
            "platform": "tiktok", "language": "en-US",
            "canvas": {"width": 1080, "height": 1920}, "fps": 30,
            "target_duration_us": 4_000_000, "variant_count": 1,
            "runtimes": {"ffmpeg": None, "hyperframes": None, "capcut": None},
            "templates": {"audio": None, "packaging": None, "capcut": None},
            "extensions": {},
        }), encoding="utf-8")
        preview = root / "preview.mp4"
        preview.write_bytes(b"preview")
        product = root / "product.jpg"
        product.write_bytes(b"\xff\xd8\xffproduct")
        packaging = root / "packaging.json"
        frame = root / "reviews/gate_05/targets/scene_000-first.png"
        frame.parent.mkdir(parents=True)
        frame.write_bytes(b"frame")
        observations = root / "artifacts/07_compose/dynamic_packaging_observations.json"
        observations.parent.mkdir(parents=True)
        observations.write_text(json.dumps({
            "version": "1.0", "observations": [{
                "variant_id": "version_001", "scene_id": "scene_000",
                "target_id": "purchase_entry", "target_kind": "purchase_entry",
                "confidence": 0.94,
                "evidence_frames": [{
                    "path": "reviews/gate_05/targets/scene_000-first.png",
                    "sha256": hashlib.sha256(frame.read_bytes()).hexdigest(),
                }],
                "keyframes": [{
                    "at_us": 0,
                    "bbox": {"x": 0.55, "y": 0.22, "width": 0.25, "height": 0.46},
                }],
                "occupied_regions": [], "known_collision": False,
            }],
        }), encoding="utf-8")
        dynamic_catalog = (
            Path(__file__).parents[1]
            / "skills/tiktok-smart-remixer/assets/dynamic-packaging-presets/catalog.json"
        )
        packaging_payload = {
            "version": "1.0",
            "caption_motion": {
                "track_id": "caption_motion", "source_asset_id": "caption_001",
                "state": "pending_verification", "catalog_id": "tiktok_caption_minimal_v1",
                "catalog_sha256": "0" * 64,
                "word_timings_path": "artifacts/05_assets_audio/word_timings.json",
                "word_timings_sha256": "0" * 64, "seed": 0,
                "assignments": [{
                    "variant_id": "version_001", "preset_id": "stable_phrase_highlight",
                    "font_id": "Noto Sans CJK SC", "palette_id": "palette_001",
                    "edge_style": "outline", "motion_family": "phrase_sweep",
                    "layout_family": "lower_safe", "size_scale": 1.0,
                    "selection_reason": "fixture",
                }],
            },
            "dynamic_packaging": {
                "track_id": "dynamic_packaging", "state": "pending_verification",
                "mode": "structured_v1", "catalog_id": "tiktok_dynamic_packaging_v1",
                "catalog_sha256": hashlib.sha256(dynamic_catalog.read_bytes()).hexdigest(),
                "observations_path": "artifacts/07_compose/dynamic_packaging_observations.json",
                "observations_sha256": hashlib.sha256(observations.read_bytes()).hexdigest(),
                "seed": 41,
                "decisions": dynamic_decisions_fixture(["cta.generic_prompt"]),
            },
            "preset": {
                "preset_id": "tiktok_shop_warm_product",
                "revision": 1,
                "parameters": {"product_source_id": "image_006"},
            },
        }
        timeline = root / "timeline.json"
        timeline_payload = {
            "video_id": "version_001",
            "canvas": {"width": 1080, "height": 1920},
            "fps": 30,
            "duration_us": 4_000_000,
        }
        if with_transitions:
            source_paths = []
            for name, color, duration in (
                ("source-left.mp4", "red", "2.5"),
                ("source-right.mp4", "blue", "2.0"),
            ):
                source = root / name
                subprocess.run([
                    "ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"color=c={color}:s=16x16:d={duration}:r=30", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", str(source),
                ], check=True)
                source_paths.append(source)
            left_sha = hashlib.sha256(source_paths[0].read_bytes()).hexdigest()
            right_sha = hashlib.sha256(source_paths[1].read_bytes()).hexdigest()
            timeline_payload["tracks"] = [{
                "track_id": "main_video", "type": "video", "segments": [{
                    "segment_id": "scene_001",
                    "source_range": {"start_us": 0, "end_us": 2_000_000},
                    "timeline_range": {"start_us": 0, "end_us": 2_000_000},
                    "provenance": {"source_id": "source_left", "source_fingerprint": left_sha},
                }, {
                    "segment_id": "scene_002",
                    "source_range": {"start_us": 0, "end_us": 2_000_000},
                    "timeline_range": {"start_us": 2_000_000, "end_us": 4_000_000},
                    "provenance": {"source_id": "source_right", "source_fingerprint": right_sha},
                }],
            }]
        timeline.write_text(json.dumps(timeline_payload), encoding="utf-8")
        timings = root / "timings.json"
        timings.write_text(json.dumps({
            "version": "2.0", "duration_us": 4_000_000,
            "segments": [{
                "segment_id": "seg_001", "start_us": 0, "end_us": 4_000_000,
                "duration_us": 4_000_000, "role": "CTA",
                "text": "Learn more about the product.",
            }],
        }), encoding="utf-8")
        script = root / "scripts" / "script.json"
        script.parent.mkdir()
        script.write_text(json.dumps({
            "approved": True,
            "segments": [{
                "segment_id": "seg_001", "role": "CTA",
                "text": "Learn more about the product.",
            }],
        }), encoding="utf-8")
        voice = root / "voice.wav"
        voice.write_bytes(b"voice")
        word_timings = root / "artifacts" / "05_assets_audio" / "word_timings.json"
        word_timings.parent.mkdir(parents=True)
        values = [
            ("Learn", 100_000, 500_000), ("more", 600_000, 1_000_000),
            ("about", 1_100_000, 1_500_000), ("the", 1_600_000, 2_000_000),
            ("product", 2_100_000, 2_700_000),
        ]
        word_timings.write_text(json.dumps({
            "version": "1.0", "method": "whisperx", "formal_export_allowed": True,
            "audio_sha256": hashlib.sha256(voice.read_bytes()).hexdigest(),
            "script_sha256": hashlib.sha256(script.read_bytes()).hexdigest(),
            "language": "en", "words": [{
                "word_index": index, "segment_id": "seg_001", "text": text,
                "start_us": start, "end_us": end, "confidence": 0.9,
            } for index, (text, start, end) in enumerate(values)],
        }), encoding="utf-8")
        (word_timings.parent / "audio_plan.json").write_text(json.dumps({
            "version": "1.0",
        }), encoding="utf-8")
        packaging_payload["caption_motion"]["word_timings_sha256"] = hashlib.sha256(
            word_timings.read_bytes()
        ).hexdigest()
        catalog = Path(__file__).parents[1] / "skills/tiktok-smart-remixer/assets/caption-presets/catalog.json"
        packaging_payload["caption_motion"]["catalog_sha256"] = hashlib.sha256(
            catalog.read_bytes()
        ).hexdigest()
        other_variant = copy.deepcopy(packaging_payload["dynamic_packaging"]["decisions"][0])
        other_variant["variant_id"] = "version_002"
        other_variant["source_evidence"]["cta_copy"] = "DO NOT RENDER"
        packaging_payload["dynamic_packaging"]["decisions"].append(other_variant)
        packaging_payload["packaging_plan_sha256"] = packaging_plan_sha256(packaging_payload)
        packaging.write_text(json.dumps(packaging_payload), encoding="utf-8")
        caption = root / "caption.srt"
        caption.write_text("1\n00:00:00,000 --> 00:00:04,000\nLearn more about the product.\n", encoding="utf-8")
        asset_manifest = root / "asset_manifest.json"
        asset_manifest.write_text(json.dumps({
            "assets": [{
                "asset_id": "caption_001", "kind": "caption", "file": str(caption),
                "sha256": hashlib.sha256(caption.read_bytes()).hexdigest(),
                "size_bytes": caption.stat().st_size, "duration_us": 4_000_000,
            }, {
                "asset_id": "voice_001", "kind": "voice", "file": str(voice),
                "sha256": hashlib.sha256(voice.read_bytes()).hexdigest(),
                "size_bytes": voice.stat().st_size, "duration_us": 4_000_000,
            }],
        }), encoding="utf-8")
        source_manifest = root / "manifest.json"
        source_items = [{
            "source_id": "image_006", "kind": "image", "original_path": str(product),
            "source_relative_path": "product.jpg", "media_type": "image/jpeg",
            "sha256": hashlib.sha256(product.read_bytes()).hexdigest(),
            "size_bytes": product.stat().st_size,
        }]
        if with_transitions:
            for source_id, source in zip(("source_left", "source_right"), source_paths):
                source_items.append({
                    "source_id": source_id, "kind": "video", "original_path": str(source),
                    "source_relative_path": source.name, "media_type": "video/mp4",
                    "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                    "size_bytes": source.stat().st_size,
                })
            frames = []
            for role in ("first", "left", "right"):
                frame_path = root / f"reviews/gate_05/transitions/{role}.png"
                frame_path.parent.mkdir(parents=True, exist_ok=True)
                frame_path.write_bytes(role.encode())
                frames.append({
                    "role": role, "path": frame_path.relative_to(root).as_posix(),
                    "sha256": hashlib.sha256(frame_path.read_bytes()).hexdigest(),
                })
            transition_observations = root / "artifacts/07_compose/transition_observations.json"
            transition_observations.write_text(json.dumps({
                "version": "1.0", "observations": [{
                    "variant_id": "version_001", "event_type": "opening",
                    "anchor_id": "opening_000", "source_segment_ids": ["scene_001"],
                    "anchor_us": 0, "evidence_frames": [frames[0]],
                    "visual_relation": {
                        "subject_relation": "same_product", "motion_direction": "in",
                        "motion_speed": "medium", "shot_scale_change": "same",
                        "brightness_change": "small", "baked_transition": False,
                    },
                    "semantic_relation": "opening",
                    "timing_relation": {"speech_boundary": True, "beat_strength": "medium"},
                    "safety": {"critical_event": False, "occupied_regions": []},
                    "handles": {"outgoing_tail_us": 0, "incoming_head_us": 500_000},
                }, {
                    "variant_id": "version_001", "event_type": "cut",
                    "anchor_id": "cut_001", "source_segment_ids": ["scene_001", "scene_002"],
                    "anchor_us": 2_000_000, "evidence_frames": frames[1:],
                    "visual_relation": {
                        "subject_relation": "same_product", "motion_direction": "right",
                        "motion_speed": "medium", "shot_scale_change": "same",
                        "brightness_change": "small", "baked_transition": False,
                    },
                    "semantic_relation": "continuation",
                    "timing_relation": {"speech_boundary": True, "beat_strength": "medium"},
                    "safety": {"critical_event": False, "occupied_regions": []},
                    "handles": {"outgoing_tail_us": 500_000, "incoming_head_us": 500_000},
                }],
            }), encoding="utf-8")
            decisions = plan_transition_motion(
                "version_001", timeline_payload,
                json.loads(transition_observations.read_text(encoding="utf-8")),
                load_transition_catalog(), 41,
            )
            transition_catalog = (
                Path(__file__).parents[1]
                / "skills/tiktok-smart-remixer/assets/transition-presets/catalog.json"
            )
            packaging_payload["transition_motion"] = {
                "track_id": "transition_motion", "state": "pending_verification",
                "mode": "structured_v1", "catalog_id": "tiktok_transition_motion_v1",
                "catalog_sha256": hashlib.sha256(transition_catalog.read_bytes()).hexdigest(),
                "observations_path": "artifacts/07_compose/transition_observations.json",
                "observations_sha256": hashlib.sha256(transition_observations.read_bytes()).hexdigest(),
                "seed": 41, "decisions": decisions,
            }
            packaging_payload["packaging_plan_sha256"] = packaging_plan_sha256(packaging_payload)
            packaging.write_text(json.dumps(packaging_payload), encoding="utf-8")
        source_manifest.write_text(json.dumps({"sources": source_items}), encoding="utf-8")
        style = root / "visual-style.json"
        style.write_text(json.dumps({
            "version": "2.0", "preset_id": "shampoo_warm_botanical", "revision": 1,
            "parameters": {
                "colors": {
                    "background": "#FFF7E8", "primary": "#2E6B45", "accent": "#A86F1D",
                    "caption_fill": "#E95A8B", "caption_outline": "#FFFFFF", "text": "#3B2A1F",
                },
                "font_family": "Arial",
                "safe_area": {"top": 120, "right": 80, "bottom": 320, "left": 80},
            },
        }), encoding="utf-8")
        return packaging, timeline, timings, asset_manifest, source_manifest, style, preview

    def test_missing_or_tampered_source_handle_is_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(
                root, with_transitions=True,
            )
            observation_path = root / "artifacts/07_compose/transition_observations.json"
            observations = json.loads(observation_path.read_text(encoding="utf-8"))
            observations["observations"][1]["handles"]["outgoing_tail_us"] = 0
            observation_path.write_text(json.dumps(observations), encoding="utf-8")
            payload = json.loads(packaging.read_text(encoding="utf-8"))
            payload["transition_motion"]["observations_sha256"] = hashlib.sha256(
                observation_path.read_bytes()
            ).hexdigest()
            payload["packaging_plan_sha256"] = packaging_plan_sha256(payload)
            packaging.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "transition.*(?:source|handle|decision)"):
                build_hyperframes_project(
                    packaging, style, root / "out", timeline_path=timeline,
                    timings_path=timings, asset_manifest_path=assets,
                    source_manifest_path=sources, preview_path=preview, fps=30,
                )

    def test_formal_build_rejects_timeline_canvas_or_fps_not_current_job(self):
        mutations = {
            "canvas": lambda timeline: timeline.__setitem__(
                "canvas", {"width": 720, "height": 1280},
            ),
            "fps": lambda timeline: timeline.__setitem__("fps", 60),
        }
        for name, mutate in mutations.items():
            with self.subTest(identity=name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(root)
                changed_timeline = json.loads(timeline.read_text(encoding="utf-8"))
                mutate(changed_timeline)
                timeline.write_text(json.dumps(changed_timeline), encoding="utf-8")

                with self.assertRaisesRegex(ValueError, "Job canvas or fps"):
                    build_hyperframes_project(
                        packaging, style, root / "out", timeline_path=timeline,
                        timings_path=timings, asset_manifest_path=assets,
                        source_manifest_path=sources, preview_path=preview,
                    )

    def test_formal_preview_keeps_caption_and_packaging_layers_separate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(root)

            project = build_hyperframes_project(
                packaging, style, root / "out", timeline_path=timeline,
                timings_path=timings, asset_manifest_path=assets,
                source_manifest_path=sources, preview_path=preview,
            )

            self.assertEqual(project["layers"], ["caption_motion", "dynamic_packaging"])
            generated = (root / "out" / "index.html").read_text(encoding="utf-8")
            self.assertIn('id="caption_motion"', generated)
            self.assertIn('id="dynamic_packaging"', generated)
            self.assertIn('id="base_video"', generated)
            self.assertEqual(generated.count('preload="metadata"'), 2)
            self.assertIn('data-word-index="0"', generated)
            self.assertIn('data-word-index="4"', generated)
            self.assertNotIn('Learn more about the</div>', generated)
            self.assertIn('data-preset="stable_phrase_highlight"', generated)
            self.assertIn('duration: 0.120, ease: "power2.in"', generated)
            self.assertIn('visibility:hidden', generated)
            self.assertIn('visibility: "visible"', generated)
            self.assertIn('visibility: "hidden"', generated)
            self.assertNotIn('id="product_card"', generated)
            self.assertNotIn('id="cta_card"', generated)
            self.assertIn('data-effect-family="cta-prompt"', generated)
            self.assertIn('data-element-kind="cta_text"', generated)
            self.assertNotIn('gsap.to("#base_video"', generated)
            self.assertNotIn('tl.to("#base_video"', generated)
            self.assertEqual(generated.count('id="caption_motion"'), 1)
            self.assertEqual(generated.count('id="dynamic_packaging"'), 1)
            self.assertIn("dynamic_catalog", project["input_sha256"])
            self.assertIn("dynamic_observations", project["input_sha256"])
            self.assertIn("dynamic_decisions", project["input_sha256"])
            payload = json.loads(packaging.read_text(encoding="utf-8"))
            current = [
                item for item in payload["dynamic_packaging"]["decisions"]
                if item["variant_id"] == "version_001"
            ]
            self.assertEqual(
                project["input_sha256"]["dynamic_decisions"],
                hashlib.sha256(json.dumps(
                    current, ensure_ascii=False, allow_nan=False,
                    sort_keys=True, separators=(",", ":"),
                ).encode("utf-8")).hexdigest(),
            )
            self.assertNotIn("DO NOT RENDER", generated)
            self.assertNotIn("Math.random", generated)
            self.assertEqual(
                json.loads((root / "out" / "caption-overrides.json").read_text(encoding="utf-8")),
                {},
            )

    def test_formal_build_rejects_word_timings_not_bound_by_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(root)
            manifest = json.loads(assets.read_text(encoding="utf-8"))
            declared = root / "declared-word-timings.json"
            declared.write_bytes((root / "artifacts/05_assets_audio/word_timings.json").read_bytes())
            manifest["assets"].append({
                "asset_id": "word_timings_001", "kind": "word_timings",
                "file": str(declared), "sha256": hashlib.sha256(declared.read_bytes()).hexdigest(),
                "size_bytes": declared.stat().st_size, "duration_us": 0,
            })
            assets.write_text(json.dumps(manifest), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "word timings manifest"):
                build_hyperframes_project(
                    packaging, style, root / "out", timeline_path=timeline,
                    timings_path=timings, asset_manifest_path=assets,
                    source_manifest_path=sources, preview_path=preview,
                )
            self.assertFalse((root / "out").exists())

    def test_audio_plan_1_1_cannot_use_legacy_top_level_word_timings(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(root)
            (root / "artifacts/05_assets_audio/audio_plan.json").write_text(
                json.dumps({"version": "1.1"}), encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "word timings manifest"):
                build_hyperframes_project(
                    packaging, style, root / "out", timeline_path=timeline,
                    timings_path=timings, asset_manifest_path=assets,
                    source_manifest_path=sources, preview_path=preview,
                )

    def test_formal_caption_only_preview_closes_layers_and_binds_caption_inputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(root)

            report = build_hyperframes_project(
                packaging, style, root / "out", timeline_path=timeline,
                timings_path=timings, asset_manifest_path=assets,
                source_manifest_path=sources, preview_path=preview,
                layers=("caption_motion",),
            )

            generated = (root / "out" / "index.html").read_text(encoding="utf-8")
            assignment = json.loads(packaging.read_text(encoding="utf-8"))["caption_motion"]["assignments"][0]
            assignment_sha256 = hashlib.sha256(json.dumps(
                assignment, ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
            catalog = Path(__file__).parents[1] / "skills/tiktok-smart-remixer/assets/caption-presets/catalog.json"
            words = root / "artifacts/05_assets_audio/word_timings.json"
            self.assertEqual(report["layers"], ["caption_motion"])
            self.assertEqual(report["rendered_layers"], ["caption_motion"])
            self.assertNotIn('id="dynamic_packaging"', generated)
            self.assertNotIn('id="product_card"', generated)
            self.assertEqual(report["input_sha256"]["word_timings"], hashlib.sha256(words.read_bytes()).hexdigest())
            self.assertEqual(report["input_sha256"]["catalog"], hashlib.sha256(catalog.read_bytes()).hexdigest())
            self.assertEqual(report["input_sha256"]["assignment"], assignment_sha256)

    def test_formal_dynamic_mask_is_copied_and_hash_bound(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(root)
            mask = root / "artifacts/07_compose/masks/scene_000.png"
            mask.parent.mkdir(parents=True)
            mask.write_bytes(b"mask")
            mask_sha256 = hashlib.sha256(mask.read_bytes()).hexdigest()
            observation_path = root / "artifacts/07_compose/dynamic_packaging_observations.json"
            observations = json.loads(observation_path.read_text(encoding="utf-8"))
            observations["observations"][0].update(
                target_id="product_000", target_kind="product",
                mask_path="artifacts/07_compose/masks/scene_000.png",
                mask_sha256=mask_sha256,
            )
            observation_path.write_text(json.dumps(observations), encoding="utf-8")
            payload = json.loads(packaging.read_text(encoding="utf-8"))
            decision = dynamic_decisions_fixture(["product.outline"])[0]
            decision["target"]["mask_sha256"] = mask_sha256
            payload["dynamic_packaging"]["decisions"] = [decision]
            payload["dynamic_packaging"]["observations_sha256"] = hashlib.sha256(
                observation_path.read_bytes()
            ).hexdigest()
            payload["packaging_plan_sha256"] = packaging_plan_sha256(payload)
            packaging.write_text(json.dumps(payload), encoding="utf-8")

            report = build_hyperframes_project(
                packaging, style, root / "out", timeline_path=timeline,
                timings_path=timings, asset_manifest_path=assets,
                source_manifest_path=sources, preview_path=preview,
            )

            asset_name = f"{mask_sha256}.png"
            self.assertEqual(report["asset_sha256"][asset_name], mask_sha256)
            self.assertEqual((root / "out/assets" / asset_name).read_bytes(), b"mask")
            self.assertIn(
                f"-webkit-mask:url('assets/{asset_name}')",
                (root / "out/index.html").read_text(encoding="utf-8"),
            )

    def test_formal_sticker_fallback_copies_fixed_approved_alpha(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(root)
            payload = json.loads(packaging.read_text(encoding="utf-8"))
            decision = dynamic_decisions_fixture(
                ["annotation.focus_circle"], execution_status="degraded",
            )[0]
            decision["fallback"] = {
                "original_effect_id": "product.outline", "reasons": ["missing_mask"],
            }
            payload["dynamic_packaging"]["decisions"] = [decision]
            payload["packaging_plan_sha256"] = packaging_plan_sha256(payload)
            packaging.write_text(json.dumps(payload), encoding="utf-8")
            alpha = (
                Path(__file__).parents[1]
                / "skills/tiktok-smart-remixer/assets/sticker-presets/annotation/focus-circle/preview-alpha.mov"
            )
            alpha_sha256 = hashlib.sha256(alpha.read_bytes()).hexdigest()

            report = build_hyperframes_project(
                packaging, style, root / "out", timeline_path=timeline,
                timings_path=timings, asset_manifest_path=assets,
                source_manifest_path=sources, preview_path=preview,
            )

            asset_name = f"{alpha_sha256}.mov"
            self.assertEqual(report["asset_sha256"][asset_name], alpha_sha256)
            self.assertIn(
                f'src="assets/{asset_name}"',
                (root / "out/index.html").read_text(encoding="utf-8"),
            )

    def test_formal_preview_rejects_open_or_reordered_layer_sets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(root)
            common = {
                "timeline_path": timeline, "timings_path": timings,
                "asset_manifest_path": assets, "source_manifest_path": sources,
                "preview_path": preview,
            }
            for layers in (
                (), ("dynamic_packaging",), ("transition_motion",),
                ("caption_motion", "transition_motion"),
                ("dynamic_packaging", "caption_motion"),
                ("caption_motion", "transition_motion", "dynamic_packaging"),
                ("caption_motion", "other"),
            ):
                with self.subTest(layers=layers), self.assertRaisesRegex(ValueError, "layers"):
                    build_hyperframes_project(packaging, style, root / "out", layers=layers, **common)

    def test_legacy_dynamic_shape_cannot_start_a_new_formal_render(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(root)
            payload = json.loads(packaging.read_text(encoding="utf-8"))
            payload["dynamic_packaging"] = {
                "track_id": "dynamic_packaging", "state": "portable_verified",
            }
            payload["packaging_plan_sha256"] = packaging_plan_sha256(payload)
            packaging.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "structured dynamic packaging"):
                build_hyperframes_project(
                    packaging, style, root / "out", timeline_path=timeline,
                    timings_path=timings, asset_manifest_path=assets,
                    source_manifest_path=sources, preview_path=preview,
                    layers=("caption_motion",),
                )

    def test_formal_preview_rejects_self_consistent_caption_text_not_in_approved_script(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(root)
            timing_payload = json.loads(timings.read_text(encoding="utf-8"))
            timing_payload["segments"][0]["text"] = "Shop now."
            timings.write_text(json.dumps(timing_payload), encoding="utf-8")
            word_path = root / "artifacts/05_assets_audio/word_timings.json"
            word_payload = json.loads(word_path.read_text(encoding="utf-8"))
            word_payload["words"] = [
                {"word_index": 0, "segment_id": "seg_001", "text": "Shop",
                 "start_us": 100_000, "end_us": 500_000, "confidence": .9},
                {"word_index": 1, "segment_id": "seg_001", "text": "now",
                 "start_us": 600_000, "end_us": 1_000_000, "confidence": .9},
            ]
            word_path.write_text(json.dumps(word_payload), encoding="utf-8")
            packaging_payload = json.loads(packaging.read_text(encoding="utf-8"))
            packaging_payload["caption_motion"]["word_timings_sha256"] = hashlib.sha256(
                word_path.read_bytes()
            ).hexdigest()
            packaging_payload["packaging_plan_sha256"] = packaging_plan_sha256(packaging_payload)
            packaging.write_text(json.dumps(packaging_payload), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "approved script"):
                build_hyperframes_project(
                    packaging, style, root / "out", timeline_path=timeline,
                    timings_path=timings, asset_manifest_path=assets,
                    source_manifest_path=sources, preview_path=preview,
                )

    def test_preview_only_capability_cannot_pass_gate_5b(self):
        with self.assertRaisesRegex(ValueError, "not portable_verified"):
            verify_formal_packaging({
                "caption_motion": {"state": "preview_only"},
                "dynamic_packaging": {"state": "portable_verified"},
                "variants": [],
            })

    def test_formal_preset_rejects_freeform_html_css_or_javascript(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(root)
            payload = json.loads(packaging.read_text(encoding="utf-8"))
            payload["preset"]["parameters"]["html"] = "<script>alert(1)</script>"
            payload["packaging_plan_sha256"] = packaging_plan_sha256(payload)
            packaging.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "preset parameters"):
                build_hyperframes_project(
                    packaging, style, root / "out", timeline_path=timeline,
                    timings_path=timings, asset_manifest_path=assets,
                    source_manifest_path=sources, preview_path=preview,
                )

    def test_formal_verification_runs_render_and_marks_both_layers_portable_verified(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(root)
            output = root / "out"
            build_hyperframes_project(
                packaging, style, output, timeline_path=timeline,
                timings_path=timings, asset_manifest_path=assets,
                source_manifest_path=sources, preview_path=preview,
            )
            render_output = output / "preview.mp4"
            runtime = root / "hyperframes"
            runtime.write_text("runtime", encoding="utf-8")
            runtime.chmod(0o755)

            def run(argv, **_kwargs):
                if "--version" in argv:
                    return subprocess.CompletedProcess(argv, 0, "hyperframes 0.7.86\n", "")
                if "render" in argv:
                    target = Path(argv[argv.index("--output") + 1])
                    (target if target.is_absolute() else output / target).write_bytes(b"rendered")
                if "inspect" in argv:
                    samples = [float(value) for value in argv[argv.index("--at") + 1].split(",")]
                    return subprocess.CompletedProcess(argv, 0, json.dumps({
                        "ok": True,
                        "errorCount": 0,
                        "warningCount": 0,
                        "issueCount": 0,
                        "samples": samples,
                    }), "")
                return subprocess.CompletedProcess(argv, 0, '{"errors":[],"issues":[],"consoleErrors":[]}', "")

            media = {
                "sha256": hashlib.sha256(b"rendered").hexdigest(),
                "duration_seconds": 4.0, "duration_drift_ms": 0.0,
                "width": 1080, "height": 1920, "has_video": True, "has_audio": True,
            }
            with patch("tiktok_remix.hyperframes_adapter.subprocess.run", side_effect=run), patch(
                "tiktok_remix.render.inspect_media", return_value=media,
            ), patch("tiktok_remix.render.inspect_loudness", return_value={"loudness_lufs": -16.0, "true_peak_db": -2.0}):
                report = verify_hyperframes_project(
                    output, command=(str(runtime),), render_output=render_output,
                    expected_duration_us=4_000_000, canvas={"width": 1080, "height": 1920}, fps=30,
                )

            self.assertEqual(report["status"], "portable_verified")
            self.assertEqual(report["capabilities"], {
                "caption_motion": "portable_verified",
                "dynamic_packaging": "portable_verified",
            })
            self.assertEqual([item["phase"] for item in report["commands"]], ["lint", "check", "inspect", "render"])
            inspect_argv = report["commands"][2]["argv"]
            self.assertEqual(inspect_argv[inspect_argv.index("--timeout") + 1], "30000")
            self.assertIn("--at", inspect_argv)
            self.assertNotIn("--samples", inspect_argv)
            render_argv = report["commands"][3]["argv"]
            render_target = Path(render_argv[render_argv.index("--output") + 1])
            self.assertEqual(render_target.parent, Path("."))
            self.assertTrue(render_target.name.startswith(".preview."))
            self.assertEqual(render_target.suffix, ".mp4")
            self.assertEqual(report["runtime"]["version"], "0.7.86")
            self.assertEqual(report["runtime"]["sha256"], hashlib.sha256(runtime.read_bytes()).hexdigest())
            self.assertEqual(report["keyframe_inspection"]["error_count"], 0)
            self.assertEqual(report["keyframe_inspection"]["warning_count"], 0)
            self.assertEqual(report["keyframe_inspection"]["issue_count"], 0)
            self.assertEqual(report["keyframe_inspection"]["requested_ms"], report["keyframe_ms"])
            self.assertTrue(render_output.is_file())

            schema = json.loads((Path(__file__).parents[1] / "schemas/hyperframes-verification.schema.json").read_text())
            legacy = copy.deepcopy(report)
            legacy.pop("rendered_layers")
            for key in (
                "word_timings", "catalog", "assignment", "dynamic_catalog",
                "dynamic_observations", "dynamic_decisions",
            ):
                legacy["input_sha256"].pop(key)
            from tiktok_remix.framework import schema_matches
            self.assertTrue(schema_matches(legacy, schema))

    def test_formal_verification_rejects_tampered_caption_overrides_before_commands(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            packaging, timeline, timings, assets, sources, style, preview = self._formal_inputs(root)
            output = root / "out"
            build_hyperframes_project(
                packaging, style, output, timeline_path=timeline,
                timings_path=timings, asset_manifest_path=assets,
                source_manifest_path=sources, preview_path=preview,
            )
            (output / "caption-overrides.json").write_text('{"forged":true}', encoding="utf-8")

            with patch("tiktok_remix.hyperframes_adapter.subprocess.run") as run:
                with self.assertRaisesRegex(ValueError, "caption overrides"):
                    verify_hyperframes_project(output)
            run.assert_not_called()

    def test_real_planner_targeted_v1_media_keeps_unsupported_preview_status_truthful(self):
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary)
            version = job / "render" / "run_001" / "versions" / "version_001"
            version.mkdir(parents=True)
            (job / "templates").mkdir()
            (job / "media").mkdir()
            (job / "materials").mkdir()
            video = job / "media" / "video.mp4"
            music = job / "media" / "music.wav"
            video.write_bytes(b"video")
            music.write_bytes(b"music")
            (job / "materials" / "materials.json").write_text(json.dumps({
                "clips": [{
                    "clip_id": "clip_001",
                    "file": "media/video.mp4",
                    "duration": 15.0,
                }],
            }), encoding="utf-8")
            (job / "templates" / "visual-style.json").write_text(
                json.dumps(style_fixture()),
                encoding="utf-8",
            )
            operations = [{
                "operation_id": "keyframe_001",
                "capability": "keyframe.transform",
                "kind": "keyframe",
                "text": "",
                "start_us": 0,
                "end_us": 10_000_000,
                "style_preset": "source.default",
                "target": {
                    "track_id": "video_001",
                    "segment_id": "segment_001",
                },
                "parameters": {"keyframes": [{
                    "offset_us": 1_000_000,
                    "property": "scale",
                    "value": 1.25,
                }]},
            }, {
                "operation_id": "speed_001",
                "capability": "speed.constant",
                "kind": "speed",
                "text": "",
                "start_us": 0,
                "end_us": 10_000_000,
                "style_preset": "source.default",
                "target": {
                    "track_id": "video_001",
                    "segment_id": "segment_001",
                },
                "parameters": {"rate": 1.25},
            }, {
                "operation_id": "fade_001",
                "capability": "audio.fade",
                "kind": "audio-fade",
                "text": "",
                "start_us": 0,
                "end_us": 10_000_000,
                "style_preset": "source.default",
                "target": {
                    "track_id": "music_001",
                    "segment_id": "music_001",
                },
                "parameters": {
                    "fade_in_us": 500_000,
                    "fade_out_us": 750_000,
                },
            }]
            (job / "templates" / "packaging.json").write_text(json.dumps({
                "version": "1.0",
                "template_id": "targeted-v1",
                "operations": operations,
            }), encoding="utf-8")
            video_segment = roughcut_segment("clip_001", end_us=10_000_000)
            video_segment["segment_id"] = "segment_001"
            video_segment["provenance"]["source_fingerprint"] = hashlib.sha256(
                video.read_bytes(),
            ).hexdigest()
            music_segment = roughcut_segment(
                "media/music.wav",
                end_us=10_000_000,
            )
            music_segment["segment_id"] = "music_001"
            music_segment["volume"] = 0.18
            music_segment["provenance"]["source_fingerprint"] = hashlib.sha256(
                music.read_bytes(),
            ).hexdigest()
            roughcut = {
                "version": "1.0",
                "video_id": "version_001",
                "seed": 1,
                "template_id": "test",
                "input_fingerprint": "input",
                "canvas": {"width": 1080, "height": 1920},
                "duration_us": 10_000_000,
                "tracks": [
                    {
                        "track_id": "video_001",
                        "type": "video",
                        "segments": [video_segment],
                    },
                    {
                        "track_id": "music_001",
                        "type": "music",
                        "segments": [music_segment],
                    },
                ],
                "selection_signature": "[]",
                "similarity": 0,
            }
            roughcut_path = version / "timeline.roughcut.json"
            roughcut_path.write_text(json.dumps(roughcut), encoding="utf-8")
            accepted = version / "roughcut.mp4"
            accepted.write_bytes(b"accepted")
            (version / "roughcut_qc.json").write_text(json.dumps({
                "status": "accepted",
                "sha256": hashlib.sha256(accepted.read_bytes()).hexdigest(),
            }), encoding="utf-8")
            packaged = plan_packaging(job, version)
            timeline = version / "timeline.packaged.json"
            timeline.write_text(json.dumps(packaged), encoding="utf-8")

            report = build_hyperframes_project(
                timeline,
                job / "templates" / "visual-style.json",
                version / "hyperframes",
            )
            good = subprocess.CompletedProcess([], 0, "{}", "")
            with patch(
                "tiktok_remix.hyperframes_adapter.subprocess.run",
                return_value=good,
            ):
                verified = verify_hyperframes_project(version / "hyperframes")

            generated = (
                version / "hyperframes" / "index.html"
            ).read_text(encoding="utf-8")
            self.assertEqual(
                packaged["tracks"][0]["segments"][0]["provenance"],
                video_segment["provenance"],
            )
            self.assertEqual(
                report["capabilities"],
                {
                    "audio.fade": "unknown",
                    "keyframe.transform": "preview_supported",
                    "speed.constant": "unknown",
                },
            )
            self.assertEqual(
                verified["unsupported"],
                ["audio.fade", "speed.constant"],
            )
            self.assertEqual(verified["status"], "verified")
            self.assertIn(
                'tl.to("#el_001_001", { scale: 1.25, duration: 1, ease: "none" }, 0);',
                generated,
            )
            self.assertNotIn("playbackRate", generated)

            rogue = copy.deepcopy(packaged)
            rogue_text = packaged_fixture()["tracks"][0]
            rogue_text["segments"][0]["speed"] = 1.25
            rogue["tracks"].append(rogue_text)
            rogue["required_capabilities"].append("text.basic")
            rogue["required_capabilities"].sort()
            timeline.write_text(json.dumps(rogue), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "speed.constant"):
                build_hyperframes_project(
                    timeline,
                    job / "templates" / "visual-style.json",
                    version / "rogue-hyperframes",
                )

    def test_freshness_helper_rejects_deleted_or_tampered_owned_assets(self):
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary)
            (job / "templates").mkdir()
            (job / "images").mkdir()
            image = job / "images" / "card.png"
            image.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
            style = job / "templates" / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            timeline = job / "timeline.packaged.json"
            payload = packaged_fixture(required_capabilities=["sticker.image"])
            payload["tracks"][0].update({"track_id": "overlay_001", "type": "overlay"})
            payload["tracks"][0]["segments"][0].update({
                "asset_kind": "image", "asset_path": "images/card.png", "text": "",
            })
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            output = job / "hyperframes"
            build_hyperframes_project(timeline, style, output)
            good = subprocess.CompletedProcess([], 0, "{}", "")
            with patch("tiktok_remix.hyperframes_adapter.subprocess.run", return_value=good):
                verify_hyperframes_project(output)

            self.assertTrue(hyperframes_evidence_is_fresh(output, timeline))
            asset = next((output / "assets").iterdir())
            asset.unlink()
            self.assertFalse(hyperframes_evidence_is_fresh(output, timeline))
            build_hyperframes_project(timeline, style, output)
            with patch("tiktok_remix.hyperframes_adapter.subprocess.run", return_value=good):
                verify_hyperframes_project(output)
            asset = next((output / "assets").iterdir())
            asset.write_bytes(b"tampered")
            self.assertFalse(hyperframes_evidence_is_fresh(output, timeline))

    def test_actual_portable_content_must_be_declared(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            payload = packaged_text_fixture()
            payload["required_capabilities"] = ["text.basic"]
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "keyframe.transform"):
                build_hyperframes_project(timeline, style, root / "keyframe")

            payload = packaged_fixture(required_capabilities=["text.basic"])
            payload["transitions"] = [{
                "operation_id": "t1", "capability": "transition.crossfade", "preset": "crossfade",
                "start_us": 1_000_000, "end_us": 2_000_000,
            }]
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "transition.crossfade"):
                build_hyperframes_project(timeline, style, root / "transition")

    def test_declared_crossfade_generates_only_deterministic_source_target_fade(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            payload = packaged_fixture(required_capabilities=["text.basic", "transition.crossfade"])
            source = payload["tracks"][0]["segments"][0]
            source["timeline_range"] = {"start_us": 0, "end_us": 5_000_000}
            target = copy.deepcopy(source)
            target["segment_id"] = "cta_002"
            target["text"] = "Next scene"
            target["timeline_range"] = {"start_us": 4_000_000, "end_us": 9_000_000}
            payload["tracks"].append({
                "track_id": "text_002", "type": "text", "segments": [target],
            })
            payload["transitions"] = [{
                "operation_id": "t1", "capability": "transition.crossfade", "preset": "crossfade",
                "start_us": 4_000_000, "end_us": 5_000_000,
            }]
            timeline.write_text(json.dumps(payload), encoding="utf-8")

            build_hyperframes_project(timeline, style, root / "out")
            generated = (root / "out" / "index.html").read_text(encoding="utf-8")

            self.assertIn('tl.to("#el_001_001", { opacity: 0, duration: 1, ease: "none" }, 4);', generated)
            self.assertIn('tl.to("#el_002_001", { opacity: 1, duration: 1, ease: "none" }, 4);', generated)
            self.assertNotIn("shader", generated.lower())

    def test_declared_crossfade_rejects_same_track_overlap(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            payload = packaged_fixture(required_capabilities=["text.basic", "transition.crossfade"])
            source = payload["tracks"][0]["segments"][0]
            source["timeline_range"] = {"start_us": 0, "end_us": 5_000_000}
            target = copy.deepcopy(source)
            target["segment_id"] = "cta_002"
            target["timeline_range"] = {"start_us": 4_000_000, "end_us": 9_000_000}
            payload["tracks"][0]["segments"].append(target)
            payload["transitions"] = [{
                "operation_id": "t1", "capability": "transition.crossfade", "preset": "crossfade",
                "start_us": 4_000_000, "end_us": 5_000_000,
            }]
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "different tracks"):
                build_hyperframes_project(timeline, style, root / "out")

    def test_declared_crossfade_rejects_ambiguous_source_or_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            payload = packaged_fixture(required_capabilities=["text.basic", "transition.crossfade"])
            payload["transitions"] = [{
                "operation_id": "t1", "capability": "transition.crossfade", "preset": "crossfade",
                "start_us": 4_000_000, "end_us": 5_000_000,
            }]
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "source.*target"):
                build_hyperframes_project(timeline, style, root / "out")

    def test_segment_lifecycle_is_timeline_controlled_before_start_and_after_end(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            timeline.write_text(json.dumps(packaged_fixture()), encoding="utf-8")
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")

            build_hyperframes_project(timeline, style, root / "out")
            generated = (root / "out" / "index.html").read_text(encoding="utf-8")

            self.assertIn('tl.set("#el_001_001", { opacity: 0 }, 0);', generated)
            self.assertIn('tl.set("#el_001_001", { x: 0, y: 500, scale: 1, rotation: 0, opacity: 1 }, 7);', generated)
            self.assertIn('tl.set("#el_001_001", { opacity: 0 }, 9);', generated)
            self.assertNotIn("gsap.set", generated)

    def test_image_is_validated_copied_and_unowned_assets_are_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary)
            (job / "templates").mkdir()
            (job / "images").mkdir()
            image = job / "images" / "card.png"
            image.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
            style = job / "templates" / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            timeline = job / "timeline.packaged.json"
            payload = packaged_fixture(required_capabilities=["sticker.image"])
            segment = payload["tracks"][0]["segments"][0]
            segment.update({"asset_kind": "image", "asset_path": "images/card.png", "text": ""})
            payload["tracks"][0].update({"track_id": "overlay_001", "type": "overlay"})
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            output = job / "arbitrary" / "preview"

            build_hyperframes_project(timeline, style, output)
            copied = list((output / "assets").iterdir())
            self.assertEqual(len(copied), 1)
            self.assertEqual(copied[0].read_bytes(), image.read_bytes())
            self.assertIn(f'src="assets/{copied[0].name}"', (output / "index.html").read_text())
            (output / "assets" / "stale.png").write_bytes(b"stale")

            build_hyperframes_project(timeline, style, output)
            self.assertEqual(
                {path.name for path in (output / "assets").iterdir()},
                {copied[0].name, "stale.png"},
            )

    def test_output_assets_must_not_contain_an_input_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary)
            (job / "templates").mkdir()
            (job / "assets").mkdir()
            source = job / "assets" / "card.png"
            original = b"\x89PNG\r\n\x1a\nsource-must-survive"
            source.write_bytes(original)
            style = job / "templates" / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            timeline = job / "timeline.packaged.json"
            payload = packaged_fixture(required_capabilities=["sticker.image"])
            segment = payload["tracks"][0]["segments"][0]
            segment.update({"asset_kind": "image", "asset_path": "assets/card.png", "text": ""})
            payload["tracks"][0].update({"track_id": "overlay_001", "type": "overlay"})
            timeline.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "input|source|collision"):
                build_hyperframes_project(timeline, style, job)

            self.assertEqual(source.read_bytes(), original)

    def test_image_rejects_missing_escape_and_symlink_outside_job(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            job = root / "job"
            (job / "templates").mkdir(parents=True)
            style = job / "templates" / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            timeline = job / "timeline.packaged.json"
            outside = root / "outside.png"
            outside.write_bytes(b"\x89PNG\r\n\x1a\noutside")
            link = job / "linked.png"
            link.symlink_to(outside)
            for asset_path in ("missing.png", "../outside.png", "linked.png"):
                with self.subTest(asset_path=asset_path):
                    payload = packaged_fixture(required_capabilities=["sticker.image"])
                    segment = payload["tracks"][0]["segments"][0]
                    segment.update({"asset_kind": "image", "asset_path": asset_path, "text": ""})
                    payload["tracks"][0].update({"track_id": "overlay_001", "type": "overlay"})
                    timeline.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "image|asset path"):
                        build_hyperframes_project(timeline, style, job / "out")

    def test_visual_style_rejects_markdown_html_and_css_injection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            timeline.write_text(json.dumps(packaged_fixture()), encoding="utf-8")
            for field, value in (
                ("style_id", "safe\n<script>"),
                ("font_family", "Arial;}</style><script>"),
                ("colors", {"primary\n## Injected": "#FFFFFF"}),
            ):
                with self.subTest(field=field):
                    candidate = style_fixture()
                    candidate[field] = value
                    style.write_text(json.dumps(candidate), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "visual style"):
                        build_hyperframes_project(timeline, style, root / field)

    def test_unknown_text_or_caption_style_preset_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            payload = packaged_fixture()
            payload["tracks"][0]["segments"][0]["style_preset"] = "freeform.css"
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "style preset"):
                build_hyperframes_project(timeline, style, root / "out")

    def test_v1_media_tracks_are_allowed_but_packaging_media_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary)
            (job / "templates").mkdir()
            (job / "media").mkdir()
            (job / "media" / "source.mp4").write_bytes(b"video")
            (job / "media" / "voice.wav").write_bytes(b"audio")
            style = job / "templates" / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            timeline = job / "timeline.packaged.json"
            payload = packaged_fixture(required_capabilities=[])
            payload["tracks"] = [
                {"track_id": "video_001", "type": "video", "segments": [roughcut_segment("media/source.mp4")]},
                {"track_id": "voice_001", "type": "voice", "segments": [roughcut_segment("media/voice.wav")]},
            ]
            timeline.write_text(json.dumps(payload), encoding="utf-8")

            report = build_hyperframes_project(timeline, style, job / "out")
            generated = (job / "out" / "index.html").read_text(encoding="utf-8")
            self.assertIn("<video", generated)
            self.assertIn("muted playsinline", generated)
            self.assertIn("<audio", generated)
            self.assertNotIn(".play(", generated)
            self.assertEqual(report["fingerprint_status"], "unverifiable_legacy")

            disguised = packaged_fixture(required_capabilities=[])
            segment = disguised["tracks"][0]["segments"][0]
            segment.update({"asset_kind": "video", "asset_path": "media/source.mp4", "text": ""})
            disguised["tracks"][0].update({"track_id": "video_001", "type": "video"})
            timeline.write_text(json.dumps(disguised), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "packaging media"):
                build_hyperframes_project(timeline, style, job / "bad")

            disguised = packaged_fixture(required_capabilities=[])
            disguised["tracks"] = [{
                "track_id": "packaging:video",
                "type": "video",
                "segments": [roughcut_segment("media/source.mp4")],
            }]
            timeline.write_text(json.dumps(disguised), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "packaging media"):
                build_hyperframes_project(timeline, style, job / "bad-v1")

    def test_v1_media_requires_exact_producer_track_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary)
            (job / "templates").mkdir()
            (job / "media").mkdir()
            (job / "media" / "source.mp4").write_bytes(b"video")
            style = job / "templates" / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            timeline = job / "timeline.packaged.json"
            payload = packaged_fixture(required_capabilities=[])
            payload["tracks"] = [{
                "track_id": "video_fake",
                "type": "video",
                "segments": [roughcut_segment("media/source.mp4")],
            }]
            timeline.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "track identity"):
                build_hyperframes_project(timeline, style, job / "out")

    def test_duplicate_track_id_cannot_add_a_second_v1_media_track(self):
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary)
            (job / "templates").mkdir()
            (job / "media").mkdir()
            (job / "media" / "source.mp4").write_bytes(b"video")
            style = job / "templates" / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            timeline = job / "timeline.packaged.json"
            track = {
                "track_id": "video_001",
                "type": "video",
                "segments": [roughcut_segment("media/source.mp4")],
            }
            payload = packaged_fixture(required_capabilities=[])
            payload["tracks"] = [track, copy.deepcopy(track)]
            timeline.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "duplicate track_id"):
                build_hyperframes_project(timeline, style, job / "out")

    def test_reused_output_removes_only_old_owned_hash_assets(self):
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary)
            (job / "templates").mkdir()
            (job / "images").mkdir()
            first = job / "images" / "first.png"
            second = job / "images" / "second.png"
            first.write_bytes(b"\x89PNG\r\n\x1a\nfirst")
            second.write_bytes(b"\x89PNG\r\n\x1a\nsecond")
            style = job / "templates" / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            timeline = job / "timeline.packaged.json"
            output = job / "out"
            payload = packaged_fixture(required_capabilities=["sticker.image"])
            segment = payload["tracks"][0]["segments"][0]
            segment.update({"asset_kind": "image", "asset_path": "images/first.png", "text": ""})
            payload["tracks"][0].update({"track_id": "overlay_001", "type": "overlay"})
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            build_hyperframes_project(timeline, style, output)
            old_owned = next((output / "assets").iterdir())
            unowned = output / "assets" / "notes.txt"
            unowned.write_text("keep", encoding="utf-8")

            segment["asset_path"] = "images/second.png"
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            build_hyperframes_project(timeline, style, output)

            self.assertFalse(old_owned.exists())
            self.assertEqual(unowned.read_text(encoding="utf-8"), "keep")
            self.assertEqual(
                {path.name for path in (output / "assets").iterdir()},
                {unowned.name, f"{hashlib.sha256(second.read_bytes()).hexdigest()}.png"},
            )

    def test_old_owned_symlink_is_unlinked_without_touching_its_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary)
            (job / "templates").mkdir()
            (job / "images").mkdir()
            first = job / "images" / "first.png"
            second = job / "images" / "second.png"
            first.write_bytes(b"\x89PNG\r\n\x1a\nfirst")
            second.write_bytes(b"\x89PNG\r\n\x1a\nsecond")
            style = job / "templates" / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            timeline = job / "timeline.packaged.json"
            output = job / "out"
            payload = packaged_fixture(required_capabilities=["sticker.image"])
            segment = payload["tracks"][0]["segments"][0]
            segment.update({"asset_kind": "image", "asset_path": "images/first.png", "text": ""})
            payload["tracks"][0].update({"track_id": "overlay_001", "type": "overlay"})
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            build_hyperframes_project(timeline, style, output)
            old_owned = next((output / "assets").iterdir())
            victim = job / "victim.txt"
            victim.write_text("keep", encoding="utf-8")
            old_owned.unlink()
            old_owned.symlink_to(victim)

            segment["asset_path"] = "images/second.png"
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            build_hyperframes_project(timeline, style, output)

            self.assertFalse(old_owned.exists())
            self.assertFalse(old_owned.is_symlink())
            self.assertEqual(victim.read_text(encoding="utf-8"), "keep")

    def test_forged_or_escaping_owned_asset_records_do_not_delete_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            output = root / "out"
            timeline.write_text(json.dumps(packaged_fixture()), encoding="utf-8")
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            build_hyperframes_project(timeline, style, output)
            (output / "assets").mkdir()
            forged_content = b"\x89PNG\r\n\x1a\nunowned"
            forged_digest = hashlib.sha256(forged_content).hexdigest()
            forged = output / "assets" / f"{forged_digest}.png"
            forged.write_bytes(forged_content)
            victim = output / "victim.txt"
            victim.write_text("keep", encoding="utf-8")
            report = json.loads((output / "verification.json").read_text())
            report["asset_sha256"] = {
                forged.name: forged_digest,
                "../victim.txt": hashlib.sha256(b"keep").hexdigest(),
            }
            (output / "verification.json").write_text(json.dumps(report), encoding="utf-8")

            build_hyperframes_project(timeline, style, output)

            self.assertEqual(forged.read_bytes(), forged_content)
            self.assertEqual(victim.read_text(encoding="utf-8"), "keep")

    def test_keyframe_offset_cannot_exceed_segment_duration(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            payload = packaged_text_fixture()
            payload["tracks"][0]["segments"][0]["keyframes"][-1]["offset_us"] = 2_000_001
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "keyframe offset"):
                build_hyperframes_project(timeline, style, root / "out")

    def test_duplicate_crossfade_id_or_range_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            payload = packaged_fixture(required_capabilities=["text.basic", "transition.crossfade"])
            source = payload["tracks"][0]["segments"][0]
            source["timeline_range"] = {"start_us": 0, "end_us": 5_000_000}
            target = copy.deepcopy(source)
            target["segment_id"] = "cta_002"
            target["timeline_range"] = {"start_us": 4_000_000, "end_us": 9_000_000}
            payload["tracks"].append({
                "track_id": "text_002", "type": "text", "segments": [target],
            })
            transition = {
                "operation_id": "t1", "capability": "transition.crossfade", "preset": "crossfade",
                "start_us": 4_000_000, "end_us": 5_000_000,
            }
            for duplicate in (
                dict(transition),
                dict(transition, operation_id="t2"),
            ):
                with self.subTest(duplicate=duplicate["operation_id"]):
                    payload["transitions"] = [transition, duplicate]
                    timeline.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "duplicate crossfade"):
                        build_hyperframes_project(timeline, style, root / duplicate["operation_id"])

    def test_sha256_source_fingerprint_is_verified_and_mismatch_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary)
            (job / "templates").mkdir()
            (job / "media").mkdir()
            media = job / "media" / "source.mp4"
            media.write_bytes(b"video")
            style = job / "templates" / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            timeline = job / "timeline.packaged.json"
            payload = packaged_fixture(required_capabilities=[])
            segment = roughcut_segment("media/source.mp4")
            segment["provenance"]["source_fingerprint"] = hashlib.sha256(b"video").hexdigest()
            payload["tracks"] = [{
                "track_id": "video_001", "type": "video", "segments": [segment],
            }]
            timeline.write_text(json.dumps(payload), encoding="utf-8")

            report = build_hyperframes_project(timeline, style, job / "verified")
            self.assertEqual(report["fingerprint_status"], "verified")

            segment["provenance"]["source_fingerprint"] = "0" * 64
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "fingerprint"):
                build_hyperframes_project(timeline, style, job / "mismatch")

    def test_generation_rejects_unverified_speed_and_audio_fade(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            for capability in ("speed.constant", "audio.fade", "effect.video_preset"):
                with self.subTest(capability=capability):
                    timeline.write_text(json.dumps(packaged_fixture(required_capabilities=[capability])), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, capability):
                        build_hyperframes_project(timeline, style, root / capability)

    def test_generation_is_deterministic_escapes_text_and_contains_no_freeform_script(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            output = root / "hyperframes"
            timeline.write_text(json.dumps(packaged_text_fixture()), encoding="utf-8")
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")

            first = build_hyperframes_project(timeline, style, output)
            first_html = (output / "index.html").read_bytes()
            second = build_hyperframes_project(timeline, style, output)

            self.assertEqual(first_html, (output / "index.html").read_bytes())
            self.assertEqual(first["status"], second["status"])
            self.assertIn("Shop &lt;now&gt; &amp; save", first_html.decode())
            self.assertIn("paused: true", first_html.decode())
            self.assertIn('window.__timelines["preview"] = tl', first_html.decode())
            self.assertTrue((output / "DESIGN.md").is_file())
            for forbidden in ("Math.random", "Date.now", "repeat: -1", "playbackRate", "autoAlpha", "<script>Shop"):
                self.assertNotIn(forbidden, first_html.decode())

    def test_generation_rejects_nonuniform_scale_keyframes_and_undeclared_transition(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            payload = packaged_text_fixture()
            payload["tracks"][0]["segments"][0]["keyframes"] = [
                {"offset_us": 1, "property": "scale_x", "value": 1.1},
            ]
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "uniform scale"):
                build_hyperframes_project(timeline, style, root / "out")

            payload = packaged_fixture(required_capabilities=["text.basic"])
            payload["transitions"] = [{
                "operation_id": "t1", "capability": "transition.crossfade", "preset": "wipe",
                "start_us": 1_000_000, "end_us": 2_000_000,
            }]
            timeline.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "crossfade"):
                build_hyperframes_project(timeline, style, root / "out")

    def test_verification_runs_lint_check_then_inspect_without_preview(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            output = root / "hyperframes"
            timeline.write_text(json.dumps(packaged_fixture()), encoding="utf-8")
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            build_hyperframes_project(timeline, style, output)
            responses = [
                subprocess.CompletedProcess([], 0, '{"errors": []}', ""),
                subprocess.CompletedProcess([], 0, "check passed", ""),
                subprocess.CompletedProcess([], 0, '{"issues": []}', ""),
            ]
            with patch("tiktok_remix.hyperframes_adapter.subprocess.run", side_effect=responses) as run:
                report = verify_hyperframes_project(output)

            self.assertEqual(report["status"], "verified")
            self.assertEqual([call.args[0][2] for call in run.call_args_list], ["lint", "check", "inspect"])
            self.assertTrue(all(call.kwargs["shell"] is False for call in run.call_args_list))
            self.assertEqual(report["commands"][0]["json"], {"errors": []})
            self.assertEqual(report["commands"][2]["json"], {"issues": []})

    def test_verification_uses_check_as_the_runtime_gate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            output = root / "hyperframes"
            timeline.write_text(json.dumps(packaged_fixture()), encoding="utf-8")
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            build_hyperframes_project(timeline, style, output)
            responses = [
                subprocess.CompletedProcess([], 0, '{"errors": []}', ""),
                subprocess.CompletedProcess([], 0, "check passed", ""),
                subprocess.CompletedProcess([], 0, '{"issues": []}', ""),
            ]
            with patch("tiktok_remix.hyperframes_adapter.subprocess.run", side_effect=responses):
                report = verify_hyperframes_project(output)

            self.assertEqual(report["status"], "verified")
            self.assertEqual(
                [item["argv"][2] for item in report["commands"]],
                ["lint", "check", "inspect"],
            )

    def test_verification_writes_atomic_failure_evidence_and_stops_early(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            output = root / "hyperframes"
            timeline.write_text(json.dumps(packaged_fixture()), encoding="utf-8")
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            build_hyperframes_project(timeline, style, output)
            response = subprocess.CompletedProcess([], 2, '{"errors": ["broken"]}', "bad")
            with patch("tiktok_remix.hyperframes_adapter.subprocess.run", return_value=response) as run:
                with self.assertRaisesRegex(ValueError, "lint"):
                    verify_hyperframes_project(output)

            evidence = json.loads((output / "verification.json").read_text(encoding="utf-8"))
            self.assertEqual(run.call_count, 1)
            self.assertEqual(evidence["status"], "failed")
            self.assertEqual(evidence["failed_phase"], "lint")
            self.assertFalse((output / "verification.json.tmp").exists())

    def test_capabilities_return_a_copy(self):
        capabilities = hyperframes_capabilities()
        capabilities["text.basic"] = "changed"
        self.assertEqual(hyperframes_capabilities()["text.basic"], "preview_supported_approx")

    def test_generation_rejects_an_output_path_that_is_a_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            timeline = root / "timeline.packaged.json"
            style = root / "visual-style.json"
            output = root / "not-a-directory"
            timeline.write_text(json.dumps(packaged_fixture()), encoding="utf-8")
            style.write_text(json.dumps(style_fixture()), encoding="utf-8")
            output.write_text("file", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "output directory"):
                build_hyperframes_project(timeline, style, output)
