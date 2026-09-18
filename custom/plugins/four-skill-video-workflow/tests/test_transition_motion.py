import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from tiktok_remix.framework import sha256_path
from tiktok_remix.transition_motion import (
    build_structured_transition_motion,
    load_transition_catalog,
    load_transition_observations,
    plan_transition_motion,
)


APPROVED = {
    "opening.focus_reveal", "cut.hard", "cut.directional_whip",
    "cut.flash_white", "cut.dip_black", "cut.soft_dissolve",
    "cut.radial_burst", "cut.spin", "cut.brush_wipe",
    "cut.diagonal_wipe", "cut.radial_zoom",
}


def timeline_fixture(segment_ends=(2_000_000, 5_000_000, 8_000_000)):
    starts = (0, *segment_ends[:-1])
    return {
        "video_id": "version_001",
        "duration_us": segment_ends[-1],
        "canvas": {"width": 1080, "height": 1920},
        "tracks": [{
            "track_id": "main_video", "type": "video",
            "segments": [{
                "segment_id": f"scene_{index:03d}",
                "source_range": {"start_us": start, "end_us": end},
                "timeline_range": {"start_us": start, "end_us": end},
                "volume": 1.0,
                "transform": {"x": 0.0, "y": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation_deg": 0.0},
                "provenance": {"source_id": f"source_{index:03d}", "source_fingerprint": f"sha-{index}"},
            } for index, (start, end) in enumerate(zip(starts, segment_ends), 1)],
        }],
    }


def observations_fixture(timeline, *, variant_id="version_001", drop_anchor=None,
                         duplicate_anchor=None, anchor_us_override=None):
    video = timeline["tracks"][0]["segments"]
    anchors = [("opening", "opening_000", 0, [video[0]["segment_id"]])]
    anchors += [
        ("cut", f"cut_{index:03d}", left["timeline_range"]["end_us"],
         [left["segment_id"], right["segment_id"]])
        for index, (left, right) in enumerate(zip(video, video[1:]), 1)
    ]
    items = [{
        "variant_id": variant_id, "event_type": event_type,
        "anchor_id": anchor_id,
        "source_segment_ids": segment_ids,
        "anchor_us": anchor_us_override if anchor_us_override is not None and anchor_id == "cut_001" else anchor_us,
        "evidence_frames": [{
            "role": "first" if event_type == "opening" else "left",
            "path": f"reviews/gate_05/transitions/{variant_id}/{anchor_id}-left.png",
            "sha256": "a" * 64,
        }] + ([] if event_type == "opening" else [{
            "role": "right",
            "path": f"reviews/gate_05/transitions/{variant_id}/{anchor_id}-right.png",
            "sha256": "b" * 64,
        }]),
        "visual_relation": {
            "subject_relation": "same_product", "motion_direction": "right",
            "motion_speed": "fast", "shot_scale_change": "same",
            "brightness_change": "small", "baked_transition": False,
        },
        "semantic_relation": "continuation",
        "timing_relation": {"speech_boundary": True, "beat_strength": "medium"},
        "safety": {"critical_event": False, "occupied_regions": []},
        "handles": {"outgoing_tail_us": 500_000, "incoming_head_us": 0},
    } for event_type, anchor_id, anchor_us, segment_ids in anchors if anchor_id != drop_anchor]
    if duplicate_anchor is not None:
        items.append(next(dict(item) for item in items if item["anchor_id"] == duplicate_anchor))
    return {"version": "1.0", "observations": items}


def attach_edit_seed(job_dir, batch, seed=41):
    edit_path = job_dir / "artifacts/06_edit/edit_decisions.json"
    edit_path.parent.mkdir(parents=True, exist_ok=True)
    edit_path.write_text(json.dumps({"seed": seed}), encoding="utf-8")
    batch["edit_decisions"] = {
        "path": "artifacts/06_edit/edit_decisions.json",
        "sha256": sha256_path(edit_path),
    }
    return batch


def write_single_variant_job(job_dir, *, seed=41):
    timeline = timeline_fixture((3_000_000, 6_000_000))
    timeline_path = job_dir / "renders/variants/version_001/timeline.json"
    timeline_path.parent.mkdir(parents=True)
    timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
    observations = observations_fixture(timeline)
    for item in observations["observations"]:
        for frame in item["evidence_frames"]:
            path = job_dir / frame["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(frame["role"].encode())
            frame["sha256"] = sha256_path(path)
    observations_path = job_dir / "artifacts/07_compose/transition_observations.json"
    observations_path.parent.mkdir(parents=True)
    observations_path.write_text(json.dumps(observations), encoding="utf-8")
    return attach_edit_seed(job_dir, {
        "decisions": [{
            "variant_id": "version_001",
            "timeline_path": "renders/variants/version_001/timeline.json",
            "timeline_sha256": sha256_path(timeline_path),
        }],
    }, seed)


class TransitionCatalogTests(unittest.TestCase):
    def test_catalog_contains_only_approved_presets(self):
        catalog = load_transition_catalog()
        self.assertEqual(catalog["catalog_id"], "tiktok_transition_motion_v1")
        self.assertEqual({item["preset_id"] for item in catalog["presets"]}, APPROVED)

    def test_catalog_locks_single_overlay_and_dual_shot_modes(self):
        presets = {
            item["preset_id"]: item for item in load_transition_catalog()["presets"]
        }
        expected = {
            "opening.focus_reveal": "opening_reveal",
            "cut.hard": "hard_cut",
            "cut.flash_white": "single_cut_overlay",
            "cut.dip_black": "single_cut_overlay",
            "cut.radial_burst": "single_cut_overlay",
            "cut.brush_wipe": "single_cut_overlay",
            "cut.directional_whip": "dual_shot_blend",
            "cut.soft_dissolve": "dual_shot_blend",
            "cut.spin": "dual_shot_blend",
            "cut.diagonal_wipe": "dual_shot_blend",
            "cut.radial_zoom": "dual_shot_blend",
        }
        self.assertEqual(
            {preset_id: preset["render_mode"] for preset_id, preset in presets.items()},
            expected,
        )
        for preset_id, mode in expected.items():
            if mode == "dual_shot_blend":
                self.assertIn("outgoing_tail_handle", presets[preset_id]["requires"])

    def test_catalog_rejects_duplicate_and_freeform_renderer(self):
        duplicate = load_transition_catalog()
        duplicate["presets"].append(copy.deepcopy(duplicate["presets"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate preset"):
            load_transition_catalog(duplicate)
        freeform = load_transition_catalog()
        freeform["presets"][0]["renderer"] = "browser.freeform"
        with self.assertRaisesRegex(ValueError, "renderer"):
            load_transition_catalog(freeform)

    def test_catalog_rejects_mutated_hard_cut_contract(self):
        mutations = [
            ("renderer", "flash_white"),
            ("render_mode", "dual_shot_blend"),
            ("duration_us", {"min": 1, "preferred": 1, "max": 1}),
            ("duration_us", {"min": 0, "preferred": 1, "max": 1}),
        ]
        for field, value in mutations:
            with self.subTest(field=field, value=value):
                catalog = load_transition_catalog()
                hard_cut = next(
                    preset for preset in catalog["presets"]
                    if preset["preset_id"] == "cut.hard"
                )
                hard_cut[field] = value
                with self.assertRaisesRegex(ValueError, "cut.hard"):
                    load_transition_catalog(catalog)


class TransitionObservationTests(unittest.TestCase):
    def test_loader_validates_job_relative_evidence_and_hashes(self):
        timeline = timeline_fixture()
        payload = observations_fixture(timeline)
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            for item in payload["observations"]:
                for frame in item["evidence_frames"]:
                    path = job / frame["path"]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(frame["role"].encode())
                    frame["sha256"] = sha256_path(path)
            source = job / "artifacts/07_compose/transition_observations.json"
            source.parent.mkdir(parents=True)
            source.write_text(json.dumps(payload), encoding="utf-8")

            self.assertEqual(load_transition_observations(job), payload)

            payload["observations"][0]["evidence_frames"][0]["path"] = "../outside.png"
            source.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "observation path"):
                load_transition_observations(job)


class TransitionPlannerTests(unittest.TestCase):
    def test_zero_outgoing_handle_disables_dual_shot_presets(self):
        timeline = timeline_fixture((3_000_000, 6_000_000))
        observations = observations_fixture(timeline)
        observations["observations"][1]["handles"]["outgoing_tail_us"] = 0

        decisions = [
            plan_transition_motion("version_001", timeline, observations, load_transition_catalog(), seed)[1]
            for seed in (0, 1)
        ]

        self.assertEqual([item["preset_id"] for item in decisions], ["cut.hard", "cut.hard"])
        self.assertTrue(all(item["state"] == "hard_cut" for item in decisions))
        self.assertTrue(all(item["render_mode"] == "hard_cut" for item in decisions))
        self.assertTrue(all(item["score"]["total"] >= item["score"]["best"] - 5 for item in decisions))

    def test_dual_shot_with_short_right_segment_uses_declared_fallback(self):
        timeline = timeline_fixture((3_000_000, 3_100_000))
        observations = observations_fixture(timeline)
        catalog = load_transition_catalog()
        for preset in catalog["presets"]:
            if preset["preset_id"] not in {
                "opening.focus_reveal", "cut.directional_whip", "cut.flash_white", "cut.hard",
            }:
                preset["event_types"] = ["opening"]
        hard = next(item for item in catalog["presets"] if item["preset_id"] == "cut.hard")
        hard["semantic_relations"] = ["contrast"]
        flash = next(item for item in catalog["presets"] if item["preset_id"] == "cut.flash_white")
        flash["semantic_relations"] = ["continuation"]

        decision = plan_transition_motion(
            "version_001", timeline, observations, catalog, 41,
        )[1]

        self.assertEqual(
            (decision["preset_id"], decision["render_mode"], decision["state"]),
            ("cut.flash_white", "single_cut_overlay", "downgraded"),
        )
        self.assertEqual(
            decision["fallback_chain"],
            ["cut.directional_whip", "cut.flash_white"],
        )
        self.assertEqual(
            (decision["start_us"], decision["end_us"]),
            (2_880_000, 3_000_000),
        )
        right_end_us = timeline["tracks"][0]["segments"][1]["timeline_range"]["end_us"]
        self.assertNotEqual(decision["render_mode"], "dual_shot_blend")
        self.assertLessEqual(decision["end_us"], right_end_us)

    def test_planner_limits_non_hard_families_to_three(self):
        timeline = timeline_fixture(tuple(index * 2_000_000 for index in range(1, 9)))
        observations = observations_fixture(timeline)
        relations = ["continuation", "emphasis", "contrast", "action_to_result", "new_point", "continuation", "emphasis"]
        directions = ["right", "none", "none", "in", "out", "left", "none"]
        for item, relation, direction in zip(observations["observations"][1:], relations, directions):
            item["semantic_relation"] = relation
            item["visual_relation"]["motion_direction"] = direction
            item["handles"] = {"outgoing_tail_us": 600_000, "incoming_head_us": 600_000}
        catalog = load_transition_catalog()
        families = {item["preset_id"]: item["family"] for item in catalog["presets"]}

        decisions = plan_transition_motion("version_001", timeline, observations, catalog, 41)

        self.assertLessEqual(len({families[item["preset_id"]] for item in decisions if item["preset_id"] != "cut.hard"}), 3)

    def test_repetition_penalty_resets_after_a_different_family(self):
        timeline = timeline_fixture((2_000_000, 4_000_000, 6_000_000, 8_000_000))
        observations = observations_fixture(timeline)
        for item, relation in zip(observations["observations"][1:], ("emphasis", "contrast", "emphasis")):
            item["semantic_relation"] = relation
            item["visual_relation"]["motion_direction"] = "none"
        catalog = load_transition_catalog()
        for preset in catalog["presets"]:
            if preset["preset_id"] not in {"opening.focus_reveal", "cut.flash_white", "cut.dip_black", "cut.hard"}:
                preset["event_types"] = ["opening"]
        hard = next(item for item in catalog["presets"] if item["preset_id"] == "cut.hard")
        hard["semantic_relations"] = ["continuation"]
        hard["motion_directions"] = ["right"]

        decisions = plan_transition_motion("version_001", timeline, observations, catalog, 41)

        self.assertEqual([item["preset_id"] for item in decisions[1:]], ["cut.flash_white", "cut.dip_black", "cut.flash_white"])
        self.assertEqual(decisions[3]["score"]["repetition_penalty"], 0)

    def test_hard_cut_can_be_selected_as_a_normal_noop_candidate(self):
        timeline = timeline_fixture((3_000_000, 6_000_000))
        observations = observations_fixture(timeline)
        observations["observations"][1]["visual_relation"]["motion_direction"] = "none"
        catalog = load_transition_catalog()
        for preset in catalog["presets"]:
            if preset["preset_id"] not in {"opening.focus_reveal", "cut.hard"}:
                preset["event_types"] = ["opening"]

        decision = plan_transition_motion("version_001", timeline, observations, catalog, 41)[1]

        self.assertEqual((decision["preset_id"], decision["state"], decision["reason"]), ("cut.hard", "hard_cut", "eligible"))
        self.assertEqual((decision["start_us"], decision["end_us"], decision["fallback_chain"]), (3_000_000, 3_000_000, []))

    def test_occupied_region_shape_is_closed(self):
        timeline = timeline_fixture((3_000_000, 6_000_000))
        observations = observations_fixture(timeline)
        observations["observations"][1]["safety"]["occupied_regions"] = [{
            "kind": "product",
            "bbox": {"x": 0.2, "y": 0.2, "width": 0.4, "height": 0.4},
            "freeform": True,
        }]

        with self.assertRaisesRegex(ValueError, "invalid transition observations"):
            plan_transition_motion("version_001", timeline, observations, load_transition_catalog(), 41)

    def test_occupied_region_conflict_cancels_decoration_with_real_safety_score(self):
        timeline = timeline_fixture((3_000_000, 6_000_000))
        observations = observations_fixture(timeline)
        observations["observations"][1]["safety"]["occupied_regions"] = [{
            "kind": "product",
            "bbox": {"x": 0.2, "y": 0.2, "width": 0.4, "height": 0.4},
        }]

        decision = plan_transition_motion("version_001", timeline, observations, load_transition_catalog(), 41)[1]

        self.assertEqual((decision["preset_id"], decision["state"], decision["reason"]), ("cut.hard", "cancelled", "occupied_region_conflict"))
        self.assertEqual(decision["score"]["safety"], 0)

    def test_seed_pool_accepts_dual_shot_after_opening_interval(self):
        timeline = timeline_fixture((800_000, 1_600_000))
        observations = observations_fixture(timeline)
        decisions = [
            plan_transition_motion("version_001", timeline, observations, load_transition_catalog(), seed)[1]
            for seed in (0, 1, 41)
        ]

        self.assertTrue(all(item["render_mode"] == "dual_shot_blend" for item in decisions))
        self.assertTrue(all(item["start_us"] == item["anchor_us"] for item in decisions))
        self.assertTrue(all(item["end_us"] <= timeline["duration_us"] for item in decisions))
        self.assertTrue(all(item["score"]["total"] >= item["score"]["best"] - 5 for item in decisions))
        self.assertTrue(all(item["fallback_chain"] == [] for item in decisions))

    def test_overlapping_decision_interval_uses_fixed_fallback_to_hard_cut(self):
        timeline = timeline_fixture((650_000, 800_000))
        observations = observations_fixture(timeline)
        catalog = load_transition_catalog()
        for preset in catalog["presets"]:
            if preset["preset_id"] not in {
                "opening.focus_reveal", "cut.flash_white", "cut.hard",
            }:
                preset["event_types"] = ["opening"]
        next(item for item in catalog["presets"] if item["preset_id"] == "cut.hard")[
            "semantic_relations"
        ] = ["contrast"]
        observations["observations"][0]["semantic_relation"] = "opening"
        observations["observations"][0]["visual_relation"]["motion_direction"] = "in"
        observations["observations"][1]["semantic_relation"] = "new_point"
        observations["observations"][1]["visual_relation"]["motion_direction"] = "none"

        decisions = plan_transition_motion(
            "version_001", timeline, observations, catalog, 41,
        )

        self.assertEqual(
            (decisions[1]["preset_id"], decisions[1]["state"], decisions[1]["reason"]),
            ("cut.hard", "hard_cut", "interval_overlap"),
        )
        self.assertEqual(
            decisions[1]["fallback_chain"],
            ["cut.flash_white", "cut.hard"],
        )
        intervals = [
            (item["start_us"], item["end_us"])
            for item in decisions if item["start_us"] < item["end_us"]
        ]
        self.assertTrue(all(right[0] >= left[1] for left, right in zip(intervals, intervals[1:])))

    def test_target_can_only_degrade_along_its_declared_fallback_chain(self):
        timeline = timeline_fixture((650_000, 800_000))
        observations = observations_fixture(timeline)
        catalog = load_transition_catalog()
        next(item for item in catalog["presets"] if item["preset_id"] == "opening.focus_reveal")["family"] = "dip"
        next(item for item in catalog["presets"] if item["preset_id"] == "cut.hard")[
            "semantic_relations"
        ] = ["contrast"]
        for preset in catalog["presets"]:
            if preset["preset_id"] not in {
                "opening.focus_reveal", "cut.directional_whip", "cut.flash_white",
                "cut.dip_black", "cut.hard",
            }:
                preset["event_types"] = ["opening"]
                preset["semantic_relations"] = ["contrast"]
                preset["motion_directions"] = ["none"]

        decision = plan_transition_motion("version_001", timeline, observations, catalog, 4)[1]

        self.assertEqual(
            (decision["preset_id"], decision["state"], decision["reason"]),
            ("cut.hard", "hard_cut", "fallback"),
        )
        self.assertEqual(
            decision["fallback_chain"],
            ["cut.directional_whip", "cut.flash_white", "cut.hard"],
        )
        self.assertNotIn("cut.dip_black", decision["fallback_chain"])

    def test_batch_builder_uses_hashed_edit_decision_seed(self):
        with tempfile.TemporaryDirectory() as directory:
            job_dir = Path(directory)
            batch = write_single_variant_job(job_dir, seed=73)

            result = build_structured_transition_motion(job_dir, {"extensions": {"transition_seed": 99}}, batch)

            self.assertEqual(result["seed"], 73)

    def test_batch_builder_rejects_missing_formal_edit_seed(self):
        with tempfile.TemporaryDirectory() as directory:
            job_dir = Path(directory)
            batch = write_single_variant_job(job_dir)
            batch.pop("edit_decisions")

            with self.assertRaisesRegex(ValueError, "transition edit seed"):
                build_structured_transition_motion(job_dir, {"extensions": {}}, batch)

    def test_planner_covers_opening_and_every_formal_cut_once(self):
        timeline = timeline_fixture()
        decisions = plan_transition_motion(
            "version_001", timeline, observations_fixture(timeline),
            load_transition_catalog(), 41,
        )
        self.assertEqual(
            [item["anchor_id"] for item in decisions],
            ["opening_000", "cut_001", "cut_002"],
        )
        self.assertEqual(len({item["anchor_id"] for item in decisions}), 3)

    def test_planner_is_reproducible_and_seed_only_changes_near_top_choice(self):
        timeline = timeline_fixture((3_000_000, 6_000_000))
        observations = observations_fixture(timeline)
        first = plan_transition_motion("version_001", timeline, observations, load_transition_catalog(), 41)
        second = plan_transition_motion("version_001", timeline, observations, load_transition_catalog(), 41)
        alternate = plan_transition_motion("version_001", timeline, observations, load_transition_catalog(), 42)
        self.assertEqual(first, second)
        self.assertTrue(all(item["score"]["total"] >= item["score"]["best"] - 5 for item in alternate))

    def test_observations_fail_closed_on_missing_duplicate_or_foreign_cut(self):
        timeline = timeline_fixture((3_000_000, 6_000_000))
        for payload in (
            observations_fixture(timeline, drop_anchor="cut_001"),
            observations_fixture(timeline, duplicate_anchor="cut_001"),
            observations_fixture(timeline, variant_id="version_002"),
            observations_fixture(timeline, anchor_us_override=3_100_000),
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    plan_transition_motion("version_001", timeline, payload, load_transition_catalog(), 41)

    def test_local_ineligible_primary_resolves_before_final_outcome_randomization(self):
        timeline = timeline_fixture((3_000_000, 6_000_000))
        observations = observations_fixture(timeline)
        observations["observations"][1]["handles"]["outgoing_tail_us"] = 0
        catalog = load_transition_catalog()
        hard = next(item for item in catalog["presets"] if item["preset_id"] == "cut.hard")
        hard["semantic_relations"] = ["contrast"]
        for preset in catalog["presets"]:
            if preset["preset_id"] not in {"cut.directional_whip", "cut.flash_white", "cut.hard"}:
                preset["requires"] = ["outgoing_tail_handle"]
                preset["semantic_relations"] = ["contrast"]
                preset["motion_directions"] = ["none"]

        decisions = [
            plan_transition_motion("version_001", timeline, observations, catalog, seed)[1]
            for seed in range(10)
        ]
        downgraded = [item for item in decisions if item["preset_id"] == "cut.flash_white"]

        self.assertEqual({item["preset_id"] for item in decisions}, {"cut.flash_white", "cut.hard"})
        self.assertTrue(all(item["score"]["total"] == item["score"]["best"] == 55 for item in decisions))
        self.assertTrue(downgraded)
        self.assertTrue(all(item["state"] == "downgraded" and item["reason"] == "fallback" for item in downgraded))
        self.assertTrue(all(
            item["fallback_chain"] == ["cut.directional_whip", "cut.flash_white"]
            for item in downgraded
        ))

    def test_batch_builder_binds_formal_timelines_and_observation_hash(self):
        timeline = timeline_fixture()
        with tempfile.TemporaryDirectory() as directory:
            job_dir = Path(directory)
            timeline_path = job_dir / "renders/variants/version_001/timeline.json"
            timeline_path.parent.mkdir(parents=True)
            timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
            payload = observations_fixture(timeline)
            for item in payload["observations"]:
                for frame in item["evidence_frames"]:
                    path = job_dir / frame["path"]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(frame["role"].encode())
                    frame["sha256"] = sha256_path(path)
            observations_path = job_dir / "artifacts/07_compose/transition_observations.json"
            observations_path.parent.mkdir(parents=True)
            observations_path.write_text(json.dumps(payload), encoding="utf-8")
            batch = attach_edit_seed(job_dir, {"decisions": [{
                "variant_id": "version_001",
                "timeline_path": "renders/variants/version_001/timeline.json",
                "timeline_sha256": sha256_path(timeline_path),
            }]})

            result = build_structured_transition_motion(job_dir, {}, batch)
            self.assertEqual(result["catalog_id"], "tiktok_transition_motion_v1")
            self.assertEqual(result["observations_sha256"], sha256_path(observations_path))
            self.assertEqual([item["variant_id"] for item in result["decisions"]], ["version_001"] * 3)

    def test_batch_builder_binds_each_variant_to_its_own_observations(self):
        timelines = {
            "version_001": timeline_fixture((3_000_000, 6_000_000)),
            "version_002": timeline_fixture((3_000_000, 6_000_000)),
        }
        timelines["version_002"]["video_id"] = "version_002"
        with tempfile.TemporaryDirectory() as directory:
            job_dir = Path(directory)
            observations = {"version": "1.0", "observations": []}
            references = []
            for variant_id, timeline in timelines.items():
                timeline_path = job_dir / f"renders/variants/{variant_id}/timeline.json"
                timeline_path.parent.mkdir(parents=True, exist_ok=True)
                timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
                observations["observations"].extend(observations_fixture(timeline, variant_id=variant_id)["observations"])
                references.append({
                    "variant_id": variant_id,
                    "timeline_path": f"renders/variants/{variant_id}/timeline.json",
                    "timeline_sha256": sha256_path(timeline_path),
                })
            for item in observations["observations"]:
                for frame in item["evidence_frames"]:
                    path = job_dir / frame["path"]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(frame["role"].encode())
                    frame["sha256"] = sha256_path(path)
            observations_path = job_dir / "artifacts/07_compose/transition_observations.json"
            observations_path.parent.mkdir(parents=True)
            observations_path.write_text(json.dumps(observations), encoding="utf-8")

            result = build_structured_transition_motion(job_dir, {}, attach_edit_seed(job_dir, {"decisions": references}))

            self.assertEqual(
                [item["variant_id"] for item in result["decisions"]],
                ["version_001", "version_001", "version_002", "version_002"],
            )

    def test_batch_builder_rejects_observations_for_nonformal_variant(self):
        timeline = timeline_fixture((3_000_000, 6_000_000))
        with tempfile.TemporaryDirectory() as directory:
            job_dir = Path(directory)
            timeline_path = job_dir / "renders/variants/version_001/timeline.json"
            timeline_path.parent.mkdir(parents=True)
            timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
            observations = observations_fixture(timeline)
            observations["observations"].extend(observations_fixture(timeline, variant_id="version_002")["observations"])
            for item in observations["observations"]:
                for frame in item["evidence_frames"]:
                    path = job_dir / frame["path"]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(frame["role"].encode())
                    frame["sha256"] = sha256_path(path)
            observations_path = job_dir / "artifacts/07_compose/transition_observations.json"
            observations_path.parent.mkdir(parents=True)
            observations_path.write_text(json.dumps(observations), encoding="utf-8")
            batch = attach_edit_seed(job_dir, {"decisions": [{
                "variant_id": "version_001",
                "timeline_path": "renders/variants/version_001/timeline.json",
                "timeline_sha256": sha256_path(timeline_path),
            }]})

            with self.assertRaisesRegex(ValueError, "foreign transition observation"):
                build_structured_transition_motion(job_dir, {}, batch)
