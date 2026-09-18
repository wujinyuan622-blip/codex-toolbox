import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tiktok_remix.framework import init_job, load_job
from tiktok_remix.proposal import (
    rank_structure_routes,
    run_proposal_stage,
    summarize_material_capabilities,
    validate_structure_selection,
    validate_proposal,
)


class Skill2RoutingTests(unittest.TestCase):
    @staticmethod
    def entry(role, index, *, qualified=True, body_parts=None, micro_use="generic"):
        return {
            "shot_id": f"shot_{index:016x}", "candidate_id": f"candidate_{index:016x}",
            "source_id": f"source_{index:03d}", "start_us": 0, "end_us": 1_000_000,
            "facets": {
                "primary_use": role, "secondary_uses": [], "micro_use": micro_use,
                "body_parts": body_parts or [], "actions": [], "action_stage": "static",
                "identity_status": "target" if role in {"Product", "Demo"} else "none",
                "brand_readable": role == "Product", "product_name_readable": role == "Product",
                "shot_scale": "close", "angle": "front", "subject_variant": f"person_{index}",
                "adoption": "eligible", "risk_level": "normal",
            },
            "match_reasons": ["visible"], "mismatch_risks": [],
            "visually_qualified": qualified,
        }

    def inputs(self, entries):
        return {
            "handoff": {"revision": 3},
            "product_facts": {
                "facts": [{
                    "fact_id": "fact_001", "category": "product_attribute",
                    "statement": "Massage gel", "status": "approved",
                }],
            },
            "claim_policy": {"claims": []},
            "artifacts": {
                "purpose_match_index": {"revision": 3, "entries": entries},
                "replacement_pools": {"revision": 3, "pools": []},
                "material_coverage": {"revision": 3, "dimensions": []},
                "material_gap_report": {"revision": 3, "gaps": []},
            },
        }

    def test_capability_summary_uses_only_visually_qualified_exact_ranges(self):
        inputs = self.inputs([
            self.entry("Product", 1, micro_use="full_packshot"),
            self.entry("Hook", 2, qualified=False, body_parts=["knee"]),
        ])

        summary = summarize_material_capabilities(
            inputs, job_id="job_001", variant_count=10,
            generated_at="2026-08-12T00:00:00Z",
        )

        roles = {row["role"]: row for row in summary["role_capacity"]}
        self.assertEqual(roles["Product"]["visually_qualified_count"], 1)
        self.assertEqual(roles["Product"]["estimated_source_reuse"], 9)
        self.assertEqual(roles["Product"]["estimated_exact_range_reuse"], 9)
        self.assertEqual(roles["Product"]["reuse_pressure"], "high")
        self.assertEqual(roles["Hook"]["visually_qualified_count"], 0)
        dimensions = {row["dimension"]: row for row in summary["dimension_capacity"]}
        self.assertEqual(dimensions["micro_use:full_packshot"]["visually_qualified_count"], 1)
        self.assertNotIn("body_part:knee", dimensions)

    def test_structure_router_excludes_unsupported_result_proof_and_offer(self):
        entries = [
            self.entry(role, index)
            for index, role in enumerate(
                ("Hook", "Problem", "Product", "Demo", "CTA"), 1
            )
        ]
        inputs = self.inputs(entries)
        summary = summarize_material_capabilities(
            inputs, job_id="job_001", variant_count=10,
            generated_at="2026-08-12T00:00:00Z",
        )

        routes = rank_structure_routes(
            inputs, summary, target_duration_us=30_000_000,
            generated_at="2026-08-12T00:00:00Z",
        )

        self.assertEqual(len(routes["candidates"]), 3)
        self.assertEqual(
            [row["rank"] for row in routes["candidates"]], [1, 2, 3]
        )
        excluded = {row["structure_id"]: row["reasons"] for row in routes["excluded"]}
        self.assertIn("result_first", excluded)
        self.assertIn("proof_first", excluded)
        self.assertIn("offer_first", excluded)
        for candidate in routes["candidates"]:
            self.assertIn("fact_support", candidate)
            self.assertIn("material_support", candidate)
            self.assertIn("reuse_pressure", candidate)
            self.assertEqual(candidate["expected_duration_us"], 30_000_000)

    def test_formal_structure_selection_must_use_a_current_ranked_candidate(self):
        routes = {
            "candidates": [{"structure_id": "problem_sales", "rank": 1}],
            "excluded": [{"structure_id": "proof_first", "reasons": ["missing Proof evidence"]}],
        }

        self.assertEqual(
            validate_structure_selection({}, routes),
            ["structure_id is required for formal Skill 2 routing"],
        )
        self.assertEqual(
            validate_structure_selection({"structure_id": "proof_first"}, routes),
            ["selected structure is not a current ranked candidate: proof_first"],
        )
        self.assertEqual(
            validate_structure_selection({"structure_id": "problem_sales"}, routes),
            [],
        )


class ProposalContractTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.job = init_job(Path(self.temp_dir.name), "job_001")
        job_payload = json.loads((self.job / "job.json").read_text(encoding="utf-8"))
        job_payload["runtimes"] = {"ffmpeg": "test", "hyperframes": "test", "capcut": "test"}
        (self.job / "job.json").write_text(json.dumps(job_payload), encoding="utf-8")
        self.job_config = load_job(self.job)
        self.write_json("inputs/brief.json", {
            "job_id": "job_001", "language": "en-US",
            "target_duration_us": 30_000_000, "cta": "Shop now",
        })
        self.write_json("artifacts/01_research/product_facts.json", {
            "job_id": "job_001", "revision": 1,
            "facts": [{"fact_id": "fact_001", "status": "verified"}],
            "claim_authorizations": [
                {"claim": "Cleans gently", "authorized": True},
                {"claim": "grows hair", "authorized": False},
            ],
        })
        self.write_json("artifacts/01_research/materials.json", {
            "job_id": "job_001", "revision": 1,
            "candidates": [{
                "candidate_id": "candidate_0000000000000001",
                "primary_use": "Demo", "selection_status": "adopted",
                "adopted": True, "eligible_for_downstream": True,
            }],
        })

    def write_json(self, relative, payload):
        path = self.job / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    def valid_proposal(self):
        return {
            "version": "1.0", "proposal_id": "proposal_001",
            "language": "en-US", "target_duration_us": 30_000_000,
            "cta": "Shop now", "fact_refs": ["fact_001"],
            "claims": ["Cleans gently"],
            "required_visuals": [{"category": "Demo", "minimum": 1}],
            "runtime_locks": self.job_config["runtimes"],
        }

    def formal_inputs(self):
        entries = [
            Skill2RoutingTests.entry("Product", 1, micro_use="full_packshot"),
            Skill2RoutingTests.entry("Demo", 2, micro_use="initial_apply"),
        ]
        return {
            "handoff": {"revision": 2},
            "product_intake": {"revision": 1},
            "product_facts": {
                "revision": 1,
                "facts": [{
                    "fact_id": "fact_001", "category": "product_attribute",
                    "statement": "Cleans gently", "status": "approved",
                }],
            },
            "claim_policy": {"revision": 1, "claims": [{
                "claim_id": "claim_001", "claim": "Cleans gently",
                "status": "allowed", "source_fact_ids": ["fact_001"],
                "allowed_wording": ["Cleans gently"], "risk_labels": [],
            }]},
            "artifacts": {
                "product_facts_ref": {"revision": 2},
                "materials": {"revision": 2},
                "purpose_match_index": {"revision": 2, "entries": entries},
                "replacement_pools": {"revision": 2, "pools": []},
                "material_coverage": {"revision": 2, "dimensions": []},
                "material_gap_report": {"revision": 2, "gaps": []},
            },
        }

    def enable_formal_routes(self):
        self.write_json("inputs/skill1-input.json", {"formal": True})
        inputs = self.formal_inputs()
        summary = summarize_material_capabilities(
            inputs, job_id="job_001", variant_count=1,
            generated_at="2026-08-12T00:00:00Z",
        )
        routes = rank_structure_routes(
            inputs, summary, target_duration_us=30_000_000,
            generated_at="2026-08-12T00:00:00Z",
        )
        self.write_json("artifacts/02_proposal/material_capability_summary.json", summary)
        self.write_json("artifacts/02_proposal/structure_routes.json", routes)
        return inputs, routes

    def test_proposal_rejects_unapproved_claim_and_missing_visual_capacity(self):
        proposal = self.valid_proposal()
        proposal["claims"].append("grows hair")
        proposal["required_visuals"].append({"category": "Proof", "minimum": 2})

        issues = validate_proposal(self.job, proposal)

        self.assertIn("claim is prohibited: grows hair", issues)
        self.assertIn("material capacity missing: Proof", issues)

    def test_proposal_ignores_candidate_not_explicitly_adopted(self):
        materials = json.loads(
            (self.job / "artifacts/01_research/materials.json").read_text(encoding="utf-8")
        )
        materials["candidates"][0].update(
            selection_status="pending_review", adopted=False,
            eligible_for_downstream=False,
        )
        self.write_json("artifacts/01_research/materials.json", materials)

        issues = validate_proposal(self.job, self.valid_proposal())

        self.assertIn("material capacity missing: Demo", issues)

    def test_runner_requires_a_current_gate_one_approval(self):
        self.write_json("inputs/proposal.json", self.valid_proposal())

        with self.assertRaisesRegex(ValueError, "gate_01 approval is not current"):
            run_proposal_stage(self.job)

    def test_runner_publishes_valid_job_local_candidate(self):
        self.write_json("inputs/proposal.json", self.valid_proposal())

        with mock.patch("tiktok_remix.proposal.approval_is_current", return_value=True):
            result = run_proposal_stage(self.job)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["outputs"][0]["path"], "artifacts/02_proposal/proposal.json")
        published = json.loads((self.job / "artifacts/02_proposal/proposal.json").read_text(encoding="utf-8"))
        self.assertEqual(published["claims"], ["Cleans gently"])
        self.assertTrue((self.job / result["validation"]["report_path"]).is_file())

    def test_gate_one_allows_unused_later_runtime_sentinels(self):
        proposal = self.valid_proposal()
        proposal["runtime_locks"]["hyperframes"] = "not_used_gate_01"
        proposal["runtime_locks"]["capcut"] = "not_used_gate_01"
        self.assertEqual(validate_proposal(self.job, proposal), [])

    def test_proposal_accepts_selected_structure_metadata(self):
        proposal = self.valid_proposal()
        proposal.update({
            "structure_id": "problem_sales",
            "structure_reason": "Selected by the human reviewer.",
        })

        self.assertEqual(validate_proposal(self.job, proposal), [])

    def test_proposal_accepts_localized_copy_declared_by_schema(self):
        proposal = self.valid_proposal()
        proposal["localized_copy"] = [{"text": "Limpia suavemente", "fact_refs": ["fact_001"]}]

        self.assertEqual(validate_proposal(self.job, proposal), [])

    def test_formal_proposal_requires_a_ranked_structure_selection(self):
        inputs, routes = self.enable_formal_routes()
        proposal = self.valid_proposal()

        with mock.patch("tiktok_remix.proposal.load_skill2_inputs", return_value=inputs):
            issues = validate_proposal(self.job, proposal)
            proposal["structure_id"] = routes["candidates"][0]["structure_id"]
            proposal["structure_reason"] = "Selected after reviewing current routes."
            selected_issues = validate_proposal(self.job, proposal)

        self.assertIn("structure_id is required for formal Skill 2 routing", issues)
        self.assertEqual(selected_issues, [])

    def test_formal_runner_publishes_capability_routes_and_selected_proposal_together(self):
        inputs, routes = self.enable_formal_routes()
        proposal = self.valid_proposal()
        proposal["structure_id"] = routes["candidates"][0]["structure_id"]
        proposal["structure_reason"] = "Selected after reviewing current routes."
        self.write_json("inputs/proposal.json", proposal)

        with mock.patch("tiktok_remix.proposal.approval_is_current", return_value=True), mock.patch(
            "tiktok_remix.proposal.load_skill2_inputs", return_value=inputs
        ):
            result = run_proposal_stage(self.job)

        self.assertEqual(
            [item["artifact_id"] for item in result["outputs"]],
            ["material_capability_summary", "structure_routes", "proposal"],
        )
        published = json.loads(
            (self.job / "artifacts/02_proposal/proposal.json").read_text(encoding="utf-8")
        )
        self.assertEqual(published["structure_id"], proposal["structure_id"])

    def test_test_controller_persists_plan_a_with_explicit_hook(self):
        inputs, routes = self.enable_formal_routes()
        job = self.job_config | {
            "test_mode": True,
            "extensions": {"test_controller": {
                "type": "simulated_test_controller", "name": "codex_e2e_test",
                "comment": "NON_PRODUCTION_SIMULATION",
            }},
        }
        self.write_json("job.json", job)
        brief = json.loads((self.job / "inputs/brief.json").read_text(encoding="utf-8"))
        brief.pop("cta")
        self.write_json("inputs/brief.json", brief)

        with mock.patch("tiktok_remix.proposal.approval_is_current", return_value=True), mock.patch(
            "tiktok_remix.proposal.load_skill2_inputs", return_value=inputs
        ):
            result = run_proposal_stage(self.job)

        proposal = json.loads((self.job / "inputs/proposal.json").read_text(encoding="utf-8"))
        self.assertEqual(proposal["structure_id"], routes["candidates"][0]["structure_id"])
        self.assertEqual(proposal["cta"], "Shop now")
        self.assertEqual(routes["candidates"][0]["role_order"][0], "Hook")
        self.assertEqual(result["status"], "completed")

    def test_production_job_still_requires_explicit_proposal(self):
        inputs, _ = self.enable_formal_routes()

        with mock.patch("tiktok_remix.proposal.approval_is_current", return_value=True), mock.patch(
            "tiktok_remix.proposal.load_skill2_inputs", return_value=inputs
        ), self.assertRaisesRegex(ValueError, "invalid proposal.json"):
            run_proposal_stage(self.job)


if __name__ == "__main__":
    unittest.main()
