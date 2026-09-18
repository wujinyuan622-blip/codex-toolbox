import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tiktok_remix.framework import init_job
from tiktok_remix.review import build_review
from tiktok_remix.scene_plan import run_scene_plan_stage, validate_scene_plan


_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class ScenePlanContractTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.job = init_job(Path(self.temporary.name), "job_001")
        job = self.read_json("job.json")
        job["runtimes"] = {"ffmpeg": "test", "hyperframes": "test", "capcut": "test"}
        self.write_json("job.json", job)
        self.write_json("inputs/manifest.json", {"sources": [{"source_id": "source_001"}]})
        self.write_json("inputs/references.json", {"references": [{"reference_id": "reference_001", "production_eligible": False}]})
        self.write_json("artifacts/01_research/materials.json", self.materials())
        self.write_json("artifacts/01_research/product_facts.json", self.product_facts())
        self.write_json("artifacts/02_proposal/proposal.json", self.proposal())
        self.write_json("artifacts/03_script/script.json", self.script())
        for index in range(1, 5):
            path = self.job / f"reviews/gate_01/materials/candidate_{index:016x}.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(_PNG)

    def write_json(self, relative, payload):
        path = self.job / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    def read_json(self, relative):
        return json.loads((self.job / relative).read_text(encoding="utf-8"))

    def product_facts(self):
        return {
            "schema_version": "1.0.0", "artifact_id": "product_facts", "job_id": "job_001", "revision": 1,
            "generated_at": "2026-08-03T00:00:00Z",
            "produced_by": {"stage": "01_research", "module": "tiktok-material-standardizer", "version": "2.0.0"},
            "input_refs": [{"ref_type": "source", "ref_id": "source_001"}], "extensions": {}, "version": "1.0",
            "facts": [{"fact_id": "fact_001", "statement": "Cleans gently", "source_ids": ["source_001"], "status": "verified"}],
            "claim_authorizations": [
                {"claim_id": "claim_001", "claim": "Cleans gently", "authorized": True, "source_fact_ids": ["fact_001"], "risk_labels": []},
                {"claim_id": "claim_002", "claim": "Cures hair loss", "authorized": False, "source_fact_ids": [], "risk_labels": ["prohibited_claim"]},
            ],
        }

    def materials(self):
        categories = ("Problem", "Product", "Demo", "Product")
        return {
            "schema_version": "1.0.0", "artifact_id": "materials", "job_id": "job_001", "revision": 1,
            "generated_at": "2026-08-03T00:00:00Z",
            "produced_by": {"stage": "01_research", "module": "tiktok-material-standardizer", "version": "2.0.0"},
            "input_refs": [{"ref_type": "source", "ref_id": "source_001"}], "extensions": {}, "version": "2.0", "clips": [],
            "candidates": [{
                "candidate_id": f"candidate_{index:016x}", "decision_key": f"source_001:{index}", "source_id": "source_001",
                "source_file": "source.mp4", "start_us": 0, "end_us": 5_000_000, "duration_us": 5_000_000,
                "contact_sheet": f"reviews/gate_01/materials/candidate_{index:016x}.jpg", "primary_use": category,
                "tags": [], "visible_reasons": ["visible action"], "quality_score": 80, "priority": "normal",
                "risk_labels": [], "selection_status": "adopted", "adopted": True,
                "eligible_for_downstream": True, "claim_authorized": False,
                "width": 1080, "height": 1920, "fps": 30, "has_audio": True,
            } for index, category in enumerate(categories, 1)], "rejected": [],
        }

    def proposal(self):
        return {
            "schema_version": "1.0.0", "artifact_id": "proposal", "job_id": "job_001", "revision": 1,
            "generated_at": "2026-08-03T00:00:00Z",
            "produced_by": {"stage": "02_proposal", "module": "tiktok-script-builder", "version": "2.0.0"},
            "input_refs": [{"ref_type": "artifact", "ref_id": "product_facts", "revision": 1}, {"ref_type": "artifact", "ref_id": "materials", "revision": 1}],
            "extensions": {}, "version": "1.0", "proposal_id": "proposal_001", "language": "en-US", "target_duration_us": 20_000_000,
            "cta": "Shop now", "fact_refs": ["fact_001"], "claims": ["Cleans gently"],
            "required_visuals": [{"category": "Demo", "minimum": 1}], "runtime_locks": {"ffmpeg": "test", "hyperframes": "test", "capcut": "test"},
        }

    def script(self):
        roles = (("Problem", "Problem", []), ("Product", "Product", ["fact_001"]), ("Demo", "Demo", ["fact_001"]), ("CTA", "Product", []))
        return {
            "schema_version": "1.0.0", "artifact_id": "script", "job_id": "job_001", "revision": 1,
            "generated_at": "2026-08-03T00:00:00Z",
            "produced_by": {"stage": "03_script", "module": "tiktok-script-builder", "version": "2.0.0"},
            "input_refs": [{"ref_type": "artifact", "ref_id": "product_facts", "revision": 1}, {"ref_type": "artifact", "ref_id": "materials", "revision": 1}, {"ref_type": "artifact", "ref_id": "proposal", "revision": 1}],
            "extensions": {}, "version": "1.0", "script_id": "script_001", "template": "adaptive", "template_reason": "Four beats fit.",
            "language": "en-US", "target_duration_us": 20_000_000, "approved": True,
            "segments": [{
                "segment_id": f"seg_{index:03d}", "role": role, "text": f"Line {index}", "material_category": category,
                "target_duration_us": 5_000_000, "highlight_text": f"Line {index}", "fact_refs": facts,
                "visual_requirement": f"Show {category}.",
            } for index, (role, category, facts) in enumerate(roles, 1)],
        }

    def valid_plan(self):
        return {
            "version": "1.0", "scene_plan_id": "scene_plan_001", "script_id": "script_001", "script_revision": 1, "target_duration_us": 20_000_000,
            "scenes": [{
                "scene_id": f"scene_{index:03d}", "segment_id": f"seg_{index:03d}", "fact_refs": facts,
                "candidate_id": f"candidate_{index:016x}", "source_id": "source_001",
                "source_range": {"start_us": 0, "end_us": 5_000_000},
                "timeline_range": {"start_us": (index - 1) * 5_000_000, "end_us": index * 5_000_000},
                "visible_action": f"Visible action {index}",
                "sound_anchor": {"kind": "BGM" if index != 2 else "SFX", "cue": "soft pulse" if index != 2 else "pump click", "at_us": (index - 1) * 5_000_000},
                "transition": {"in": "cut", "out": "match_cut"}, "keyframes": [{"at_us": (index - 1) * 5_000_000, "property": "scale", "value": "1.0"}],
                "effects": [{"name": "none", "purpose": "keep product legible"}], "stickers": [{"text": f"Line {index}", "at_us": (index - 1) * 5_000_000, "duration_us": 1_000_000}],
                "voice_delivery": {"pace": "steady", "emotion": "calm", "emphasis": "Line"}, "compliance_risks": ["no efficacy claim"], "emotional_rhythm": "build",
            } for index, facts in enumerate(([], ["fact_001"], ["fact_001"], []), 1)],
        }

    def test_scene_requires_exact_production_source_and_five_bindings(self):
        scene = self.valid_plan()["scenes"][0]
        scene.pop("sound_anchor")
        scene["source_id"] = "reference_001"

        issues = validate_scene_plan(self.job, {**self.valid_plan(), "scenes": [scene]})

        self.assertIn("scene_001: missing sound_anchor", issues)
        self.assertIn("scene_001: reference source is not production eligible", issues)

    def test_scene_rejects_non_integer_source_range_and_wrong_segment_evidence(self):
        plan = self.valid_plan()
        plan["scenes"][1]["source_range"]["start_us"] = 0.5
        plan["scenes"][2]["fact_refs"] = []

        issues = validate_scene_plan(self.job, plan)

        self.assertIn("scene_002: source_range must use integer microseconds", issues)
        self.assertIn("scene_003: fact_refs do not match script segment", issues)

    def test_scene_rejects_speedless_source_duration_mismatch(self):
        plan = self.valid_plan()
        plan["scenes"][0]["source_range"]["end_us"] = 4_000_000

        issues = validate_scene_plan(self.job, plan)

        self.assertIn("scene_001: source_range duration does not match timeline without speed", issues)

    def test_scene_rejects_candidate_not_explicitly_adopted_at_gate_one(self):
        materials = self.read_json("artifacts/01_research/materials.json")
        materials["candidates"][0].update(
            selection_status="pending_review", adopted=False,
            eligible_for_downstream=False,
        )
        self.write_json("artifacts/01_research/materials.json", materials)

        issues = validate_scene_plan(self.job, self.valid_plan())

        self.assertIn("scene_001: candidate is not production eligible", issues)

    def test_scene_rejects_sound_and_motion_nodes_outside_its_timeline(self):
        plan = self.valid_plan()
        scene = plan["scenes"][0]
        scene["sound_anchor"]["at_us"] = 5_000_000
        scene["keyframes"][0]["at_us"] = 5_000_000
        scene["stickers"][0].update(at_us=4_500_000, duration_us=600_000)

        issues = validate_scene_plan(self.job, plan)

        self.assertIn("scene_001: sound_anchor.at_us is outside timeline_range", issues)
        self.assertIn("scene_001: keyframe at_us is outside timeline_range", issues)
        self.assertIn("scene_001: sticker range exceeds timeline_range", issues)

    def test_scene_rejects_stale_script_or_material_provenance(self):
        plan = self.valid_plan()
        plan["script_revision"] = 2
        script = self.read_json("artifacts/03_script/script.json")
        script["input_refs"][1]["revision"] = 2
        self.write_json("artifacts/03_script/script.json", script)

        issues = validate_scene_plan(self.job, plan)

        self.assertIn("script_revision does not match current script", issues)
        self.assertIn("script input materials revision does not match current materials", issues)

    def test_scene_rejects_boolean_or_non_integer_script_revision(self):
        for revision in (True, "1"):
            with self.subTest(revision=revision):
                plan = self.valid_plan()
                plan["script_revision"] = revision

                issues = validate_scene_plan(self.job, plan)

                self.assertIn("script_revision must be a positive integer", issues)

    def test_runner_publishes_a_job_local_scene_plan_after_gate_two(self):
        self.write_json("inputs/scene_plan.json", self.valid_plan())

        with mock.patch("tiktok_remix.scene_plan.approval_is_current", return_value=True):
            result = run_scene_plan_stage(self.job)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["outputs"][0]["path"], "artifacts/04_scene_plan/scene_plan.json")
        self.assertTrue((self.job / result["validation"]["report_path"]).is_file())

    def test_formal_runner_publishes_all_six_hash_bound_scene_artifacts(self):
        from tests.test_skill2_scene_package import FormalScenePackageTests

        inputs, script = FormalScenePackageTests.inputs(), FormalScenePackageTests.script()
        job = self.read_json("job.json")
        job.update(target_duration_us=30_000_000, language="en-US")
        self.write_json("job.json", job)
        self.write_json("inputs/skill1-input.json", {"formal": True})
        entries = inputs["artifacts"]["purpose_match_index"]["entries"]
        self.write_json("inputs/manifest.json", {"sources": [{"source_id": entry["source_id"]} for entry in entries]})
        materials = self.materials()
        materials.update(revision=3, input_refs=[{"ref_type": "source", "ref_id": entries[0]["source_id"]}])
        materials["candidates"] = [{
            "candidate_id": entry["candidate_id"], "decision_key": f'{entry["source_id"]}:{entry["start_us"]}:{entry["end_us"]}',
            "source_id": entry["source_id"], "source_file": f'{entry["source_id"]}.mp4',
            "start_us": entry["start_us"], "end_us": entry["end_us"], "duration_us": entry["end_us"] - entry["start_us"],
            "contact_sheet": f'reviews/gate_01/materials/{entry["candidate_id"]}.jpg', "primary_use": entry["facets"]["primary_use"],
            "tags": [], "visible_reasons": ["precise shot observation"], "quality_score": 90, "priority": "normal",
            "risk_labels": [], "selection_status": "pending_review", "adopted": False,
            "eligible_for_downstream": False, "claim_authorized": False,
            "width": 1080, "height": 1920, "fps": 30, "has_audio": True,
        } for entry in entries]
        self.write_json("artifacts/01_research/materials.json", materials)
        script.update({
            "schema_version": "1.0.0", "generated_at": "2026-08-12T00:00:00Z",
            "produced_by": {"stage": "03_script", "module": "tiktok-script-builder", "version": "2.1.0"},
            "input_refs": [{"ref_type": "artifact", "ref_id": "product_facts_ref", "revision": 3}, {"ref_type": "artifact", "ref_id": "materials", "revision": 3}, {"ref_type": "artifact", "ref_id": "proposal", "revision": 1}],
            "extensions": {}, "version": "1.0", "template": "problem_sales", "template_reason": "approved route", "language": "en-US", "approved": True,
        })
        for segment in script["segments"]:
            segment["authorization_type"] = "fact_bound" if segment["fact_refs"] else "approved_cta" if segment["role"] == "CTA" else "rhetorical_hook" if segment["role"] == "Hook" else "rhetorical_problem"
        self.write_json("artifacts/03_script/script.json", script)

        with mock.patch("tiktok_remix.scene_plan.approval_is_current", return_value=True), mock.patch("tiktok_remix.scene_plan.load_skill2_inputs", return_value=inputs):
            result = run_scene_plan_stage(self.job)

        self.assertEqual({item["artifact_id"] for item in result["outputs"]}, {"scene_plan", "variant_scene_plans", "creative_intent", "material_matching", "skill1_feedback", "reuse_report"})
        report = self.read_json(result["validation"]["report_path"])
        self.assertEqual(len(report["outputs"]), 6)

    def test_gate_two_and_three_render_decision_ready_evidence(self):
        self.write_json("inputs/scene_plan.json", self.valid_plan())
        with mock.patch("tiktok_remix.scene_plan.approval_is_current", return_value=True):
            result = run_scene_plan_stage(self.job)
        self.write_json("state/checkpoints/02_proposal.json", {"job_id": "job_001", "stage_id": "02_proposal", "revision": 1, "status": "completed", "outputs": [], "validation": {"status": "passed"}})
        self.write_json("state/checkpoints/03_script.json", {"job_id": "job_001", "stage_id": "03_script", "revision": 1, "status": "awaiting_approval", "outputs": [], "validation": {"status": "passed"}})
        self.write_json("state/checkpoints/04_scene_plan.json", {"job_id": "job_001", "stage_id": "04_scene_plan", "revision": 1, "status": "awaiting_approval", "outputs": result["outputs"], "validation": result["validation"]})
        self.write_json("artifacts/04_scene_plan/variant_scene_plans.json", {
            "variant_count": 1, "semantic_beats": [{"beat_id": "beat_001", "spoken_phrase": "Line 1", "narrative_task": "Show the problem"}],
            "variants": [{"variant_id": "video_001", "scenes": [{"scene_id": "video_001_scene_001", "beat_id": "beat_001", "role": "Problem", "spoken_phrase": "Line 1", "primary": {"candidate_id": "candidate_0000000000000001", "source_id": "source_001", "source_range": {"start_us": 0, "end_us": 5000000}, "match_reason": "semantic match", "speed": {"rate": 1.25, "reason": "tighten repeated action"}, "visual_review": {"status": "metadata_pass_human_gate_required", "previews": {"first_frame": "first.jpg", "middle_frame": "middle.jpg", "last_frame": "last.jpg", "short_preview": "preview.mp4"}}}, "backups": [{"candidate_id": "candidate_0000000000000002", "source_id": "source_001"}]}]}],
        })
        self.write_json("artifacts/04_scene_plan/creative_intent.json", {"intents": [{"variant_id": "video_001", "scene_id": "video_001_scene_001", "beat_id": "beat_001", "motion": {"kind": "push_in", "strength": "medium"}, "caption": {"emphasis_words": ["Line 1"]}, "sticker": {"type": "text_callout"}, "effect": {"purpose": "emphasis"}, "sfx": {"event_type": "whoosh"}, "transition": {"preference": "hard_cut"}, "visual_priority": "action_clarity"}]})
        self.write_json("artifacts/04_scene_plan/reuse_report.json", {"unique_exact_range_count": 1, "unique_candidate_count": 1, "unique_source_count": 1, "exact_range_reuse_count": 0, "controlled_reuse": []})
        self.write_json("artifacts/04_scene_plan/skill1_feedback.json", {"items": []})

        gate_two = build_review(self.job, "gate_02").read_text(encoding="utf-8")
        gate_three = build_review(self.job, "gate_03").read_text(encoding="utf-8")

        for text in (
            "Proposal", "语言", "en-US", "目标时长", "CTA", "Shop now", "事实引用", "fact_001", "必需视觉", "Demo", "运行时锁", "hyperframes", "test", "Cleans gently",
            "完整脚本", "模板", "adaptive", "模板理由", "Four beats fit.", "已批准", "逐段", "Problem", "Line 1", "素材类别", "Product", "5000000", "高亮", "视觉要求",
            "Hook 强度", "痛点具体性", "Product/Demo 事实支持", "CTA 转化力度", "素材支持", "授权类型", "违规报告",
            "商品事实与表达授权", "允许", "不允许", "Cures hair loss",
        ):
            self.assertIn(text, gate_two)
        for text in (
            "脚本与镜头审核矩阵", "脚本项", "口播", "视频素材展示", "其他附加内容", "scene-review-row", "scene-pair", "scene_001", "candidate_0000000000000001", "source_001", "source.mp4", "fact_001", "前接", "后接", "0–5000000", "0.0–5.0s",
            "BGM", "soft pulse", "声音锚点", "情绪节奏", "关键帧", "scale@0=1.0", "特效", "none · keep product legible", "贴纸", "Line 1@0/1000000", "口播", "steady / calm", "合规风险", "no efficacy claim",
        ):
            self.assertIn(text, gate_three)
        self.assertIn('body class="gate-three-page"', gate_three)
        self.assertNotIn("data-scene-button", gate_three)
        self.assertEqual(gate_three.count('class="scene-review-row"'), 4)
        for text in (
            "多视频独立视觉路线", "video_001", "语义节拍", "Line 1", "主镜头", "备用镜头",
            "精确复核", "metadata_pass_human_gate_required", "formal-preview-grid", "源区间", "实际动作", "商品身份", "边界准确", "备用镜头复核", "播放速度", "1.25", "镜头运动意图",
            "字幕强调意图", "贴纸意图", "动态特效意图", "SFX 意图", "转场意图",
            "复用报告", "精确区间复用", "Skill 1 分类反馈", "无反馈项", "Skill 4 交接完整性",
        ):
            self.assertIn(text, gate_three)


if __name__ == "__main__":
    unittest.main()
