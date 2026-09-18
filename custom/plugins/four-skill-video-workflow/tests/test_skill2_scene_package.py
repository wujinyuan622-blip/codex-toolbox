import unittest
from unittest import mock

from tiktok_remix.scene_plan import (
    build_formal_scene_artifacts,
    build_semantic_beats,
    load_skill4_handoff,
    validate_formal_scene_artifacts,
)


class FormalScenePackageTests(unittest.TestCase):
    @staticmethod
    def script():
        roles = ("Hook", "Problem", "Product", "Demo", "CTA")
        texts = (
            "Stop scrolling if joint pain keeps interrupting your day",
            "Stiff knees and sore shoulders can make simple movement frustrating",
            "Meet the soothing massage gel made for an easy daily routine",
            "Apply a small amount massage it in and let the gel absorb",
            "Click the shopping cart now and add it to your routine",
        )
        return {
            "artifact_id": "script", "job_id": "job_001", "revision": 4,
            "script_id": "script_001", "target_duration_us": 30_000_000,
            "segments": [{
                "segment_id": f"seg_{index:03d}", "role": role,
                "material_category": role if role != "CTA" else "Product",
                "text": text, "highlight_text": text.split()[0],
                "visual_requirement": f"Show {role}", "target_duration_us": 6_000_000,
                "fact_refs": [] if role in {"Hook", "Problem", "CTA"} else ["fact_001"],
            } for index, (role, text) in enumerate(zip(roles, texts), 1)],
        }

    @staticmethod
    def inputs():
        roles = ("Hook", "Problem", "Product", "Demo", "Product")
        entries, shots = [], []
        for index in range(1, 41):
            role = roles[(index - 1) % len(roles)]
            candidate_id, source_id = f"candidate_{index:016x}", f"source_{index:03d}"
            facets = {
                "primary_use": role, "secondary_uses": [], "micro_use": "generic",
                "body_parts": ["knee"] if role == "Problem" else [],
                "actions": ["massage"] if role == "Demo" else ["show"],
                "action_stage": "process", "identity_status": "target" if role in {"Product", "Demo"} else "none",
                "brand_readable": role == "Product", "product_name_readable": role == "Product",
                "shot_scale": "close", "angle": "front", "subject_variant": f"person_{index}",
                "adoption": "eligible", "risk_level": "normal",
            }
            entries.append({
                "shot_id": f"shot_{index:016x}", "candidate_id": candidate_id,
                "source_id": source_id, "start_us": 0, "end_us": 3_000_000,
                "facets": facets, "match_reasons": ["visible semantic match"],
                "mismatch_risks": [], "visually_qualified": True,
            })
            shots.append({
                "shot_id": f"shot_{index:016x}", "candidate_id": candidate_id,
                "source_id": source_id, "start_us": 0, "end_us": 3_000_000,
                "product_identity": {"status": facets["identity_status"], "brand_readable": facets["brand_readable"], "product_name_readable": facets["product_name_readable"]},
                "purpose": {"primary": role, "confidence": 0.9},
                "visual": {"actions": facets["actions"], "body_parts": facets["body_parts"], "action_stage": "process", "shot_scale": "close", "angle": "front", "subject_position": "center", "composition": "clean", "subject_variant": f"person_{index}"},
                "text_overlays": {"original_subtitles": False, "promotion": False, "watermark": False, "wrong_brand": False, "other": []},
                "risk": {"level": "normal", "reasons": [], "treatment_suggestions": []},
                "adoption": {"status": "eligible", "reason": "reviewed", "restrictions": []},
                "quality": {"total": 90, "issues": []}, "boundary": {"accurate": True},
                "previews": {"first_frame": f"shots/{index}/first.jpg", "middle_frame": f"shots/{index}/middle.jpg", "last_frame": f"shots/{index}/last.jpg", "short_preview": f"shots/{index}/preview.mp4"},
                "review_status": "reviewed", "eligible_for_downstream": True,
            })
        return {
            "handoff": {"revision": 3},
            "product_facts": {"revision": 2, "facts": [{"fact_id": "fact_001", "status": "approved"}]},
            "artifacts": {
                "product_facts_ref": {"revision": 3}, "materials": {"revision": 3}, "purpose_match_index": {"revision": 3, "entries": entries},
                "replacement_pools": {"revision": 3, "pools": [{
                    "pool_id": "pool_0000000000000001",
                    "semantic_key": {"primary_use": "Product"},
                    "candidates": [{"candidate_id": entry["candidate_id"]} for entry in entries if entry["facets"]["primary_use"] == "Product"],
                }]}, "shot_manifest": {"revision": 3, "shots": shots},
            },
        }

    def test_semantic_beats_cover_script_words_and_timeline_in_12_to_18_nodes(self):
        script = self.script()
        beats = build_semantic_beats(script)

        self.assertGreaterEqual(len(beats), 12)
        self.assertLessEqual(len(beats), 18)
        self.assertEqual(beats[0]["timeline_range"]["start_us"], 0)
        self.assertEqual(beats[-1]["timeline_range"]["end_us"], 30_000_000)
        self.assertTrue(all(beat["shot_requirements"]["shot_scales"] and beat["shot_requirements"]["action_stages"] for beat in beats))
        for segment in script["segments"]:
            joined = " ".join(beat["spoken_phrase"] for beat in beats if beat["segment_id"] == segment["segment_id"])
            self.assertEqual(joined, segment["text"])

    def test_semantic_beats_do_not_force_four_nodes_into_a_two_word_cta(self):
        script = self.script()
        script["segments"] = [script["segments"][0], script["segments"][3], script["segments"][4]]
        script["segments"][-1]["text"] = "Shop now"
        for segment in script["segments"]:
            segment["target_duration_us"] = 10_000_000

        beats = build_semantic_beats(script)

        self.assertEqual(len(beats), 12)
        self.assertLessEqual(len([beat for beat in beats if beat["role"] == "CTA"]), 2)

    def test_builder_uses_all_qualified_candidates_before_exact_range_reuse(self):
        artifacts = build_formal_scene_artifacts(self.script(), self.inputs(), job_id="job_001", variant_count=2, generated_at="2026-08-12T00:00:00Z")

        variants = artifacts["variant_scene_plans"]["variants"]
        bindings = [scene["primary"] for variant in variants for scene in variant["scenes"]]
        exact = [(item["source_id"], item["source_range"]["start_us"], item["source_range"]["end_us"]) for item in bindings]
        self.assertEqual(len(variants), 2)
        self.assertNotEqual(variants[0]["visual_route"]["person_route"], variants[1]["visual_route"]["person_route"])
        self.assertEqual(len(exact), len(set(exact)))
        self.assertTrue(all(scene["backups"] for variant in variants for scene in variant["scenes"]))
        self.assertEqual(artifacts["reuse_report"]["exact_range_reuse_count"], 0)
        product_match = next(item for item in artifacts["material_matching"]["matches"] if item["query"]["primary_use"] == "Product")
        self.assertIn("pool_0000000000000001", product_match["pool_traversed"])
        self.assertTrue(product_match["query"]["shot_requirements"]["shot_scales"])
        self.assertIn(
            {"ref_type": "artifact", "ref_id": "product_facts_ref", "revision": 3},
            artifacts["variant_scene_plans"]["input_refs"],
        )
        self.assertEqual(validate_formal_scene_artifacts(artifacts, self.script(), self.inputs()), [])

    def test_builder_reports_conflicting_skill1_label_and_does_not_select_it(self):
        inputs = self.inputs()
        bad_entry = next(item for item in inputs["artifacts"]["purpose_match_index"]["entries"] if item["facets"]["primary_use"] == "Product")
        bad_shot = next(item for item in inputs["artifacts"]["shot_manifest"]["shots"] if item["candidate_id"] == bad_entry["candidate_id"])
        bad_shot["product_identity"]["status"] = "other"

        artifacts = build_formal_scene_artifacts(self.script(), inputs, job_id="job_001", variant_count=1, generated_at="2026-08-12T00:00:00Z")

        selected = {scene["primary"]["candidate_id"] for scene in artifacts["variant_scene_plans"]["variants"][0]["scenes"]}
        feedback = artifacts["skill1_feedback"]["items"]
        self.assertNotIn(bad_entry["candidate_id"], selected)
        self.assertTrue(any(item["candidate_id"] == bad_entry["candidate_id"] and item["field"] == "product_identity" for item in feedback))

    def test_backup_can_use_a_different_exact_range_from_the_same_source(self):
        inputs = self.inputs()
        for offset, entry in enumerate((item for item in inputs["artifacts"]["purpose_match_index"]["entries"] if item["facets"]["primary_use"] == "Product")):
            entry.update(source_id="shared_product", start_us=offset * 4_000_000, end_us=offset * 4_000_000 + 3_000_000)
            shot = next(item for item in inputs["artifacts"]["shot_manifest"]["shots"] if item["candidate_id"] == entry["candidate_id"])
            shot.update(source_id="shared_product", start_us=entry["start_us"], end_us=entry["end_us"])

        artifacts = build_formal_scene_artifacts(self.script(), inputs, job_id="job_001", variant_count=1, generated_at="2026-08-12T00:00:00Z")

        product_scene = next(scene for scene in artifacts["variant_scene_plans"]["variants"][0]["scenes"] if scene["role"] == "Product")
        self.assertEqual(product_scene["primary"]["source_id"], "shared_product")
        self.assertTrue(product_scene["backups"])
        self.assertNotEqual(product_scene["primary"]["source_range"], product_scene["backups"][0]["source_range"])

    def test_handoff_validation_fails_closed_on_wrong_product_or_missing_intent(self):
        inputs = self.inputs()
        artifacts = build_formal_scene_artifacts(self.script(), inputs, job_id="job_001", variant_count=1, generated_at="2026-08-12T00:00:00Z")
        product_scene = next(scene for scene in artifacts["variant_scene_plans"]["variants"][0]["scenes"] if scene["role"] == "Product")
        product_scene["primary"]["visual_review"]["product_identity"] = "other"
        product_scene["primary"]["visual_review"]["previews"].pop("middle_frame")
        product_scene["primary"]["speed"]["rate"] = 2
        product_scene["backups"][0]["source_range"]["end_us"] = 99_000_000
        artifacts["creative_intent"]["intents"].pop()

        issues = validate_formal_scene_artifacts(artifacts, self.script(), inputs)

        self.assertTrue(any("product identity" in issue for issue in issues))
        self.assertTrue(any("preview evidence" in issue for issue in issues))
        self.assertTrue(any("speed does not fit" in issue for issue in issues))
        self.assertTrue(any("backup" in issue and "source range" in issue for issue in issues))
        self.assertTrue(any("creative intent" in issue for issue in issues))

    def test_handoff_validation_rejects_missing_match_stale_range_and_incomplete_intent(self):
        inputs = self.inputs()
        artifacts = build_formal_scene_artifacts(self.script(), inputs, job_id="job_001", variant_count=1, generated_at="2026-08-12T00:00:00Z")
        scene = artifacts["variant_scene_plans"]["variants"][0]["scenes"][0]
        scene["primary"]["source_range"]["end_us"] = 9_000_000
        artifacts["material_matching"]["matches"].pop()
        intent = artifacts["creative_intent"]["intents"][0]
        del intent["sfx"]
        artifacts["reuse_report"]["input_refs"][0]["revision"] = 99

        issues = validate_formal_scene_artifacts(artifacts, self.script(), inputs)

        self.assertTrue(any("source range" in issue for issue in issues))
        self.assertTrue(any("material matching" in issue for issue in issues))
        self.assertTrue(any("incomplete creative intent" in issue for issue in issues))
        self.assertTrue(any("input refs" in issue for issue in issues))

    def test_skill4_loader_requires_current_gate_three_and_matching_revisions(self):
        script, inputs = self.script(), self.inputs()
        artifacts = build_formal_scene_artifacts(script, inputs, job_id="job_001", variant_count=1, generated_at="2026-08-12T00:00:00Z")
        payloads = {"script": script, **artifacts, "scene_plan": {"artifact_id": "scene_plan", "revision": 1}}

        with mock.patch("tiktok_remix.scene_plan.approval_is_current", return_value=False):
            with self.assertRaisesRegex(ValueError, "gate_03"):
                load_skill4_handoff("job")

        with mock.patch("tiktok_remix.scene_plan.approval_is_current", return_value=True), \
             mock.patch("tiktok_remix.scene_plan.load_job", return_value={"job_id": "job_001"}), \
             mock.patch("tiktok_remix.scene_plan.load_skill2_inputs", return_value=inputs), \
             mock.patch("tiktok_remix.scene_plan.validate_scene_plan", return_value=[]), \
             mock.patch("tiktok_remix.scene_plan._read_v2_artifact", side_effect=lambda _job, _path, _schema, artifact_id, _job_id: payloads[artifact_id]):
            loaded = load_skill4_handoff("job")
        self.assertEqual(set(loaded), {"scene_plan", *artifacts})

        artifacts["creative_intent"]["revision"] = 2
        with mock.patch("tiktok_remix.scene_plan.approval_is_current", return_value=True), \
             mock.patch("tiktok_remix.scene_plan.load_job", return_value={"job_id": "job_001"}), \
             mock.patch("tiktok_remix.scene_plan.load_skill2_inputs", return_value=inputs), \
             mock.patch("tiktok_remix.scene_plan.validate_scene_plan", return_value=[]), \
             mock.patch("tiktok_remix.scene_plan._read_v2_artifact", side_effect=lambda _job, _path, _schema, artifact_id, _job_id: payloads[artifact_id]):
            with self.assertRaisesRegex(ValueError, "revision mismatch"):
                load_skill4_handoff("job")

        artifacts["creative_intent"]["revision"] = 1
        with mock.patch("tiktok_remix.scene_plan.approval_is_current", return_value=True), \
             mock.patch("tiktok_remix.scene_plan.load_job", return_value={"job_id": "job_001"}), \
             mock.patch("tiktok_remix.scene_plan.load_skill2_inputs", return_value=inputs), \
             mock.patch("tiktok_remix.scene_plan.validate_scene_plan", return_value=["baseline mismatch"]), \
             mock.patch("tiktok_remix.scene_plan._read_v2_artifact", side_effect=lambda _job, _path, _schema, artifact_id, _job_id: payloads[artifact_id]):
            with self.assertRaisesRegex(ValueError, "baseline mismatch"):
                load_skill4_handoff("job")


if __name__ == "__main__":
    unittest.main()
