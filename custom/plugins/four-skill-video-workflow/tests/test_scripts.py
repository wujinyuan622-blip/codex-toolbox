import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

from tiktok_remix.scripts import (
    check_script,
    parse_product,
    run_script_stage,
    script_issues,
    validate_script_v2,
)


ROOT = Path(__file__).parents[1]


class ScriptContractTests(unittest.TestCase):
    def test_problem_sales_accepts_current_and_legacy_role_orders(self):
        from tiktok_remix.scripts import _template_roles_valid

        self.assertTrue(_template_roles_valid(
            "problem_sales", ("Hook", "Problem", "Product", "Demo", "CTA"),
        ))
        self.assertTrue(_template_roles_valid(
            "problem_sales", ("Problem", "Product", "Demo", "Result", "CTA"),
        ))

    def test_runtime_lives_in_script_builder_skill_code_directory(self):
        runtime_path = ROOT / "skills" / "tiktok-script-builder" / "code" / "scripts.py"

        self.assertTrue(runtime_path.exists())
        spec = importlib.util.spec_from_file_location(
            "script_builder_runtime_contract",
            runtime_path,
        )
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        product = {
            "name": "RootLift Shampoo",
            "facts": {"fact_001": "Supported fact."},
            "prohibited_claims": [],
            "cta": ["Learn more."],
            "sections": {"Facts", "Allowed Claims", "Prohibited Claims", "CTA"},
        }
        self.assertEqual(
            module.script_issues(product, materials_payload(), fixed_script()),
            [],
        )

    def test_schema_defines_script_and_segment_contract(self):
        schema = json.loads((ROOT / "schemas" / "script.schema.json").read_text())
        self.assertEqual(
            set(schema["required"]),
            {
                "schema_version",
                "artifact_id",
                "job_id",
                "revision",
                "generated_at",
                "produced_by",
                "input_refs",
                "extensions",
                "version",
                "script_id",
                "template",
                "template_reason",
                "language",
                "target_duration_us",
                "approved",
                "segments",
            },
        )
        self.assertEqual(
            set(schema["properties"]["template"]["enum"]),
            {"problem_sales", "ugc", "result_first", "demo_first", "proof_first", "offer_first", "ugc_story", "comparison", "listicle", "adaptive"},
        )
        segment = schema["properties"]["segments"]["items"]
        self.assertEqual(
            set(segment["required"]),
            {
                "segment_id",
                "role",
                "text",
                "material_category",
                "target_duration_us",
                "highlight_text",
                "fact_refs",
                "visual_requirement",
            },
        )
        self.assertFalse(
            {"transition", "keyframes", "effects", "stickers", "bgm", "voice_emotion"}
            & set(segment["properties"])
        )
        self.assertEqual(segment["properties"]["fact_refs"]["items"], {"type": "string", "minLength": 1})

    def test_artifact_reader_uses_its_job_local_schema_snapshot(self):
        from tiktok_remix.framework import init_job
        from tiktok_remix.scripts import _read_v2_artifact

        with tempfile.TemporaryDirectory() as temporary:
            job = init_job(Path(temporary), "job_001")
            artifact = job / "artifacts/03_script/script.json"
            artifact.write_text(json.dumps({
                "artifact_id": "script", "job_id": "job_001", "legacy": True,
            }), encoding="utf-8")
            snapshot = artifact.parent / "schemas/script.schema.json"
            snapshot.parent.mkdir(parents=True)
            snapshot.write_text(json.dumps({
                "type": "object", "additionalProperties": False,
                "required": ["artifact_id", "job_id", "legacy"],
                "properties": {
                    "artifact_id": {"const": "script"},
                    "job_id": {"const": "job_001"},
                    "legacy": {"const": True},
                },
            }), encoding="utf-8")

            loaded = _read_v2_artifact(
                job, "artifacts/03_script/script.json",
                "script.schema.json", "script", "job_001",
            )

        self.assertTrue(loaded["legacy"])


def product_text():
    return """# RootLift Shampoo

## Facts
- fact_001: RootLift Shampoo is applied to wet hair.
- fact_002: The bottle contains 250 ml.

## Allowed Claims
- Helps hair look fuller.

## Prohibited Claims
- cures hair loss

## CTA
- Learn more today.
"""


def materials_payload():
    return {
        "version": "2.0",
        "clips": [
            {
                "clip_id": f"clip_{index:03d}",
                "category": category,
                "licensed": True,
                "status": "ready",
            }
            for index, category in enumerate(
                ["Problem", "Product", "Demo", "Result", "Proof"],
                1,
            )
        ],
        "rejected": [],
    }


def valid_product():
    return {
        "name": "RootLift Shampoo",
        "facts": {"fact_001": "Supported fact."},
        "prohibited_claims": [],
        "cta": ["Learn more."],
        "sections": {"Facts", "Allowed Claims", "Prohibited Claims", "CTA"},
    }


def fixed_script():
    roles = ["Problem", "Product", "Demo", "Result", "CTA"]
    categories = ["Problem", "Product", "Demo", "Result", "Product"]
    return {
        "version": "1.0",
        "script_id": "script_001",
        "template": "problem_sales",
        "template_reason": "",
        "language": "en-US",
        "target_duration": 20,
        "approved": True,
        "segments": [
            {
                "segment_id": f"seg_{index:03d}",
                "role": role,
                "text": f"RootLift line {index}.",
                "material_category": category,
                "target_duration": 4,
                "highlight_text": f"Line {index}",
                "fact_refs": ["fact_001"],
            }
            for index, (role, category) in enumerate(
                zip(roles, categories),
                1,
            )
        ],
    }


class V2ScriptValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        from tiktok_remix.framework import init_job

        self.job = init_job(Path(self.temp_dir.name), "job_001")
        job = json.loads((self.job / "job.json").read_text(encoding="utf-8"))
        job["runtimes"] = {"ffmpeg": "test", "hyperframes": "test", "capcut": "test"}
        self.write_json("job.json", job)
        self.write_json("artifacts/01_research/product_facts.json", {
            "schema_version": "1.0.0", "artifact_id": "product_facts",
            "job_id": "job_001", "revision": 1, "generated_at": "2026-08-03T00:00:00Z",
            "produced_by": {"stage": "01_research", "module": "tiktok-material-standardizer", "version": "2.0.0"},
            "input_refs": [{"ref_type": "source", "ref_id": "source_001"}],
            "extensions": {}, "version": "1.0",
            "facts": [
                {"fact_id": "fact_001", "statement": "Cleans gently", "source_ids": ["source_001"], "status": "verified"},
                {"fact_id": "fact_002", "statement": "Use it as directed", "source_ids": ["source_001"], "status": "verified"},
            ],
            "claim_authorizations": [
                {
                    "claim_id": "claim_001", "claim": "Cleans gently", "authorized": True,
                    "source_fact_ids": ["fact_001"], "risk_labels": [],
                },
                {
                    "claim_id": "claim_002", "claim": "A gentler wash routine starts here", "authorized": True,
                    "source_fact_ids": ["fact_001"], "risk_labels": [],
                },
                {
                    "claim_id": "claim_003", "claim": "Gentler wash routine", "authorized": True,
                    "source_fact_ids": ["fact_001"], "risk_labels": [],
                },
            ],
        })
        self.write_json("artifacts/01_research/materials.json", {
            "schema_version": "1.0.0", "artifact_id": "materials",
            "job_id": "job_001", "revision": 1, "generated_at": "2026-08-03T00:00:00Z",
            "produced_by": {"stage": "01_research", "module": "tiktok-material-standardizer", "version": "2.0.0"},
            "input_refs": [{"ref_type": "source", "ref_id": "source_001"}],
            "extensions": {}, "version": "2.0", "clips": [],
            "candidates": [
                {
                    "candidate_id": f"candidate_{index:016x}", "decision_key": f"source_001:{index}",
                    "source_id": "source_001", "source_file": "source.mp4",
                    "start_us": index * 1_000_000, "end_us": (index + 1) * 1_000_000,
                    "duration_us": 1_000_000, "contact_sheet": f"reviews/gate_01/materials/candidate_{index:016x}.jpg",
                    "primary_use": category, "tags": [], "visible_reasons": [],
                    "quality_score": 80, "priority": "normal", "risk_labels": ["claim_not_authorized"],
                    "selection_status": "adopted", "adopted": True,
                    "eligible_for_downstream": True, "claim_authorized": False,
                    "width": 1080, "height": 1920, "fps": 30, "has_audio": False,
                }
                for index, category in enumerate(("Problem", "Product", "Product", "Demo"), 1)
            ],
            "rejected": [],
        })
        self.write_json("artifacts/02_proposal/proposal.json", {
            "schema_version": "1.0.0", "artifact_id": "proposal",
            "job_id": "job_001", "revision": 1, "generated_at": "2026-08-03T00:00:00Z",
            "produced_by": {"stage": "02_proposal", "module": "tiktok-script-builder", "version": "2.0.0"},
            "input_refs": [
                {"ref_type": "artifact", "ref_id": "product_facts", "revision": 1},
                {"ref_type": "artifact", "ref_id": "materials", "revision": 1},
            ],
            "extensions": {}, "version": "1.0", "proposal_id": "proposal_001",
            "language": "en-US",
            "target_duration_us": 20_000_000, "cta": "Shop now",
            "fact_refs": ["fact_001", "fact_002"],
            "claims": ["Cleans gently", "A gentler wash routine starts here", "Gentler wash routine"],
            "required_visuals": [{"category": "Demo", "minimum": 1}],
            "runtime_locks": job["runtimes"],
        })

    def write_json(self, relative, payload):
        path = self.job / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    def read_json(self, relative):
        return json.loads((self.job / relative).read_text(encoding="utf-8"))

    def script(self, fact_refs):
        return {
            "version": "1.0", "script_id": "script_001",
            "template": "adaptive", "template_reason": "Four narrative beats fit the brief.",
            "language": "en-US", "target_duration_us": 20_000_000,
            "approved": True,
            "segments": [
                {
                    "segment_id": "seg_001", "role": "Problem",
                    "text": "A gentler wash routine starts here.",
                    "material_category": "Problem", "target_duration_us": 5_000_000,
                    "highlight_text": "Gentler wash routine", "fact_refs": fact_refs,
                    "visual_requirement": "Show the wash-routine problem.",
                },
                {
                    "segment_id": "seg_002", "role": "Product",
                    "text": "Cleans gently.", "material_category": "Product",
                    "target_duration_us": 5_000_000, "highlight_text": "Cleans gently",
                    "fact_refs": ["fact_001"],
                    "visual_requirement": "Show the product bottle.",
                },
                {
                    "segment_id": "seg_003", "role": "Demo",
                    "text": "Use it as directed.", "material_category": "Demo",
                    "target_duration_us": 5_000_000, "highlight_text": "Use it as directed",
                    "fact_refs": ["fact_002"],
                    "visual_requirement": "Show an application demonstration.",
                },
                {
                    "segment_id": "seg_004", "role": "CTA", "text": "Shop now",
                    "material_category": "Product", "target_duration_us": 5_000_000,
                    "highlight_text": "Shop now", "fact_refs": [],
                    "visual_requirement": "Show the product and CTA.",
                },
            ],
        }

    def test_v2_script_uses_product_fact_json_not_product_markdown(self):
        (self.job / "product.md").write_text("fact_999: invented", encoding="utf-8")

        issues = validate_script_v2(self.job, self.script(fact_refs=["fact_999"]))

        self.assertIn("unknown fact reference: fact_999", issues)

    def test_v2_runner_publishes_a_valid_job_local_candidate(self):
        self.write_json("inputs/script.json", self.script(fact_refs=["fact_001"]))

        with mock.patch("tiktok_remix.scripts.approval_is_current", return_value=True):
            result = run_script_stage(self.job)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["outputs"][0]["path"], "artifacts/03_script/script.json")
        self.assertEqual(
            {item["artifact_id"] for item in result["outputs"]},
            {"script", "fact_ledger", "script_violation_report"},
        )
        published = json.loads(
            (self.job / "artifacts/03_script/script.json").read_text(encoding="utf-8")
        )
        self.assertEqual(published["segments"][0]["visual_requirement"], "Show the wash-routine problem.")
        report = json.loads((self.job / result["validation"]["report_path"]).read_text(encoding="utf-8"))
        self.assertEqual({Path(item["path"]).name for item in report["outputs"]}, {"script.json", "fact_ledger.json", "script_violation_report.json"})

    def test_check_script_reads_the_formal_v2_artifact(self):
        self.write_json("inputs/script.json", self.script(fact_refs=["fact_001"]))
        with mock.patch("tiktok_remix.scripts.approval_is_current", return_value=True):
            run_script_stage(self.job)

        self.assertEqual(check_script(self.job), [])

    def test_v2_rejects_product_copy_outside_authorized_proposal_wording(self):
        script = self.script(fact_refs=["fact_001"])
        script["segments"][1]["text"] = "Guaranteed permanent results."

        issues = validate_script_v2(self.job, script)

        self.assertIn("seg_002: text is not authorized by proposal", issues)

    def test_v2_rejects_unauthorized_problem_text(self):
        script = self.script(fact_refs=["fact_001"])
        script["segments"][0]["text"] = "Guaranteed permanent results."

        issues = validate_script_v2(self.job, script)

        self.assertIn("seg_001: text is not authorized by proposal", issues)

    def test_v2_rejects_unauthorized_highlight_text(self):
        script = self.script(fact_refs=["fact_001"])
        script["segments"][2]["highlight_text"] = "Guaranteed permanent results"

        issues = validate_script_v2(self.job, script)

        self.assertIn("seg_003: highlight_text is not authorized by proposal", issues)

    def test_v2_accepts_fact_bound_localized_copy_from_proposal(self):
        proposal = self.read_json("artifacts/02_proposal/proposal.json")
        proposal["localized_copy"] = [{
            "text": "Limpieza suave", "fact_refs": ["fact_001"],
        }]
        self.write_json("artifacts/02_proposal/proposal.json", proposal)
        script = self.script(fact_refs=["fact_001"])
        script["segments"][1]["text"] = "Limpieza suave"

        issues = validate_script_v2(self.job, script)

        self.assertNotIn("seg_002: text is not authorized by proposal", issues)

    def test_v2_accepts_fact_bound_localized_cta_from_proposal(self):
        proposal = self.read_json("artifacts/02_proposal/proposal.json")
        proposal["localized_copy"] = [{
            "text": "Compra RootLift por USD 23.99",
            "fact_refs": ["fact_001"],
        }]
        self.write_json("artifacts/02_proposal/proposal.json", proposal)
        script = self.script(fact_refs=["fact_001"])
        script["segments"][-1].update(
            text="Compra RootLift por USD 23.99",
            fact_refs=["fact_001"],
        )

        issues = validate_script_v2(self.job, script)

        self.assertNotIn("seg_004: CTA does not match proposal", issues)
        self.assertNotIn("seg_004: text is not authorized by proposal", issues)

    def test_v2_runner_rejects_candidate_artifact_metadata(self):
        candidate = self.script(fact_refs=["fact_001"])
        candidate["job_id"] = "foreign_job"
        self.write_json("inputs/script.json", candidate)

        with mock.patch("tiktok_remix.scripts.approval_is_current", return_value=True):
            with self.assertRaisesRegex(ValueError, "unknown script field: job_id"):
                run_script_stage(self.job)

        self.assertFalse((self.job / "artifacts/03_script/script.json").exists())

    def test_v2_requires_formal_owned_input_artifacts(self):
        formal = {
            relative: self.read_json(relative)
            for relative in (
                "artifacts/01_research/product_facts.json",
                "artifacts/01_research/materials.json",
                "artifacts/02_proposal/proposal.json",
            )
        }
        skeletons = {
            "artifacts/01_research/product_facts.json": {
                key: formal["artifacts/01_research/product_facts.json"][key]
                for key in ("job_id", "revision", "facts", "claim_authorizations")
            },
            "artifacts/01_research/materials.json": {
                key: formal["artifacts/01_research/materials.json"][key]
                for key in ("job_id", "revision", "candidates")
            },
            "artifacts/02_proposal/proposal.json": {
                key: formal["artifacts/02_proposal/proposal.json"][key]
                for key in (
                    "job_id", "revision", "language", "target_duration_us", "cta",
                    "fact_refs", "claims", "required_visuals",
                )
            },
        }
        labels = {
            "artifacts/01_research/product_facts.json": "product_facts.json",
            "artifacts/01_research/materials.json": "materials.json",
            "artifacts/02_proposal/proposal.json": "proposal.json",
        }
        for relative, skeleton in skeletons.items():
            with self.subTest(relative=relative):
                self.write_json(relative, skeleton)
                with self.assertRaisesRegex(ValueError, f"invalid {labels[relative]}"):
                    validate_script_v2(self.job, self.script(fact_refs=["fact_001"]))
                self.write_json(relative, formal[relative])

        product = formal["artifacts/01_research/product_facts.json"]
        product["job_id"] = "foreign_job"
        self.write_json("artifacts/01_research/product_facts.json", product)
        with self.assertRaisesRegex(ValueError, "product_facts.json does not belong to current job"):
            validate_script_v2(self.job, self.script(fact_refs=["fact_001"]))

    def test_v2_enforces_proposal_visual_minimums_and_candidate_capacity(self):
        materials = self.read_json("artifacts/01_research/materials.json")
        materials["candidates"] = [
            candidate for candidate in materials["candidates"]
            if candidate["primary_use"] != "Product"
        ] + [next(
            candidate for candidate in self.read_json("artifacts/01_research/materials.json")["candidates"]
            if candidate["primary_use"] == "Product"
        )]
        self.write_json("artifacts/01_research/materials.json", materials)

        issues = validate_script_v2(self.job, self.script(fact_refs=["fact_001"]))

        self.assertIn("material capacity missing: Product", issues)

        proposal = self.read_json("artifacts/02_proposal/proposal.json")
        proposal["required_visuals"] = [{"category": "Result", "minimum": 1}]
        self.write_json("artifacts/02_proposal/proposal.json", proposal)
        issues = validate_script_v2(self.job, self.script(fact_refs=["fact_001"]))
        self.assertIn("proposal visual requirement missing: Result", issues)

    def test_v2_ignores_candidate_not_explicitly_adopted(self):
        materials = self.read_json("artifacts/01_research/materials.json")
        for candidate in materials["candidates"]:
            if candidate["primary_use"] == "Demo":
                candidate.update(
                    selection_status="pending_review", adopted=False,
                    eligible_for_downstream=False,
                )
        self.write_json("artifacts/01_research/materials.json", materials)

        issues = validate_script_v2(self.job, self.script(fact_refs=["fact_001"]))

        self.assertIn("material capacity missing: Demo", issues)

    def test_v2_accepts_current_formal_route_refs_and_enforces_selected_structure(self):
        from tiktok_remix.proposal import rank_structure_routes, summarize_material_capabilities

        def entry(role, index):
            return {
                "shot_id": f"shot_{index:016x}", "candidate_id": f"candidate_{index:016x}",
                "source_id": "source_001", "start_us": index * 1_000_000,
                "end_us": (index + 1) * 1_000_000,
                "facets": {
                    "primary_use": role, "secondary_uses": [], "micro_use": "generic",
                    "body_parts": [], "actions": [], "action_stage": "static",
                    "identity_status": "target", "brand_readable": True,
                    "product_name_readable": True, "shot_scale": "close",
                    "angle": "front", "subject_variant": f"subject_{index}",
                    "adoption": "eligible", "risk_level": "normal",
                },
                "match_reasons": ["visible"], "mismatch_risks": [],
                "visually_qualified": True,
            }

        inputs = {
            "product_facts": {"facts": [{"status": "approved", "category": "product_attribute"}]},
            "artifacts": {
                "purpose_match_index": {"revision": 1, "entries": [entry("Product", 1), entry("Demo", 2), entry("Product", 3), entry("Demo", 4)]},
                "replacement_pools": {"revision": 1, "pools": []},
                "material_coverage": {"revision": 1, "dimensions": []},
                "material_gap_report": {"revision": 1, "gaps": []},
            },
        }
        summary = summarize_material_capabilities(
            inputs, job_id="job_001", variant_count=1,
            generated_at="2026-08-12T00:00:00Z",
        )
        routes = rank_structure_routes(
            inputs, summary, target_duration_us=20_000_000,
            generated_at="2026-08-12T00:00:00Z",
        )
        self.write_json("artifacts/02_proposal/material_capability_summary.json", summary)
        self.write_json("artifacts/02_proposal/structure_routes.json", routes)
        proposal = self.read_json("artifacts/02_proposal/proposal.json")
        proposal["structure_id"] = "demo_first"
        proposal["structure_reason"] = "Selected from the current ranked routes."
        proposal["localized_copy"] = [
            {"text": "Watch this wash-day step.", "fact_refs": []},
            {"text": "Watch this", "fact_refs": []},
        ]
        proposal["input_refs"] = [
            {"ref_type": "artifact", "ref_id": "product_facts_ref", "revision": 1},
            {"ref_type": "artifact", "ref_id": "materials", "revision": 1},
            {"ref_type": "artifact", "ref_id": "material_capability_summary", "revision": 1},
            {"ref_type": "artifact", "ref_id": "structure_routes", "revision": 1},
        ]
        self.write_json("artifacts/02_proposal/proposal.json", proposal)
        script = {
            "version": "1.0", "script_id": "script_001", "template": "demo_first",
            "template_reason": "", "language": "en-US", "target_duration_us": 20_000_000,
            "approved": True, "segments": [
                {"segment_id": "seg_001", "role": "Hook", "text": "Watch this wash-day step.", "material_category": "Demo", "target_duration_us": 3_000_000, "highlight_text": "Watch this", "fact_refs": [], "authorization_type": "rhetorical_hook", "visual_requirement": "Open on the application."},
                {"segment_id": "seg_002", "role": "Demo", "text": "Use it as directed.", "material_category": "Demo", "target_duration_us": 6_000_000, "highlight_text": "Use it as directed", "fact_refs": ["fact_002"], "authorization_type": "fact_bound", "visual_requirement": "Show application."},
                {"segment_id": "seg_003", "role": "Product", "text": "Cleans gently.", "material_category": "Product", "target_duration_us": 6_000_000, "highlight_text": "Cleans gently", "fact_refs": ["fact_001"], "authorization_type": "fact_bound", "visual_requirement": "Show product."},
                {"segment_id": "seg_004", "role": "CTA", "text": "Shop now", "material_category": "Product", "target_duration_us": 5_000_000, "highlight_text": "Shop now", "fact_refs": [], "authorization_type": "approved_cta", "visual_requirement": "Show CTA."},
            ],
        }

        self.assertEqual(validate_script_v2(self.job, script), [])
        script["approved"] = False
        self.assertNotIn("script is not approved", validate_script_v2(self.job, script))
        script["approved"] = True

        del script["segments"][0]["authorization_type"]
        self.assertIn(
            "seg_001: authorization_type is required for formal routing",
            validate_script_v2(self.job, script),
        )
        script["segments"][0]["authorization_type"] = "rhetorical_hook"

        script["segments"][2]["authorization_type"] = "rhetorical_problem"
        self.assertIn(
            "seg_003: authorization_type does not match Product",
            validate_script_v2(self.job, script),
        )
        script["segments"][2]["authorization_type"] = "fact_bound"

        script["template"] = "adaptive"
        script["template_reason"] = "Manual override."
        self.assertIn(
            "script template does not match selected structure: demo_first",
            validate_script_v2(self.job, script),
        )


class ScriptValidationTests(unittest.TestCase):
    def test_parse_product_reads_fixed_sections(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "product.md"
            path.write_text(product_text())

            product = parse_product(path)

            self.assertEqual(product["name"], "RootLift Shampoo")
            self.assertEqual(
                product["facts"]["fact_002"],
                "The bottle contains 250 ml.",
            )
            self.assertEqual(product["prohibited_claims"], ["cures hair loss"])
            self.assertIn("CTA", product["sections"])

    def test_valid_fixed_script_writes_valid_report(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = Path(temp_dir)
            (job_dir / "materials").mkdir()
            (job_dir / "scripts").mkdir()
            (job_dir / "product.md").write_text(product_text())
            (job_dir / "materials" / "materials.json").write_text(
                json.dumps(materials_payload())
            )
            (job_dir / "scripts" / "script.json").write_text(
                json.dumps(fixed_script())
            )

            self.assertEqual(check_script(job_dir), [])
            report = (job_dir / "scripts" / "script_report.md").read_text()
            self.assertIn("- Status: valid", report)
            self.assertIn("- Template: problem_sales", report)

    def test_valid_adaptive_script_passes(self):
        script = fixed_script()
        script.update(
            {
                "template": "adaptive",
                "template_reason": "A 10-second target needs three segments.",
                "target_duration": 10,
                "segments": [
                    {
                        **script["segments"][0],
                        "segment_id": "seg_001",
                        "role": "Hook",
                        "material_category": "Result",
                        "target_duration": 3,
                        "fact_refs": [],
                    },
                    {
                        **script["segments"][1],
                        "segment_id": "seg_002",
                        "role": "Demo",
                        "material_category": "Demo",
                        "target_duration": 4,
                    },
                    {
                        **script["segments"][2],
                        "segment_id": "seg_003",
                        "role": "CTA",
                        "material_category": "Product",
                        "target_duration": 3,
                    },
                ],
            }
        )

        self.assertEqual(script_issues(valid_product(), materials_payload(), script), [])

    def test_script_issues_rejects_unsafe_or_incomplete_scripts(self):
        product = {
            "name": "RootLift Shampoo",
            "facts": {"fact_001": "Supported fact."},
            "prohibited_claims": ["cures hair loss"],
            "cta": ["Learn more."],
            "sections": {"Facts", "Allowed Claims", "Prohibited Claims", "CTA"},
        }
        cases = [
            (
                lambda value: value["segments"][0].update({"role": "Hook"}),
                "problem_sales role order is invalid",
            ),
            (
                lambda value: value.update(
                    {"template": "adaptive", "template_reason": ""}
                ),
                "adaptive template reason is required",
            ),
            (
                lambda value: value["segments"][0].update(
                    {"fact_refs": ["fact_999"]}
                ),
                "seg_001: unknown fact reference: fact_999",
            ),
            (
                lambda value: value["segments"][0].update(
                    {"text": "This cures hair loss."}
                ),
                "seg_001: prohibited wording: cures hair loss",
            ),
            (
                lambda value: value["segments"][0].update(
                    {"material_category": "Hook"}
                ),
                "seg_001: material category unavailable: Hook",
            ),
            (
                lambda value: value.update({"target_duration": 40}),
                "segment duration total 20 is outside target tolerance",
            ),
            (
                lambda value: value.update({"approved": False}),
                "script is not approved",
            ),
            (
                lambda value: value.update({"template_reason": None}),
                "template_reason must be a string",
            ),
            (
                lambda value: value["segments"][1].update(
                    {"segment_id": "seg_001"}
                ),
                "seg_001: duplicate segment_id",
            ),
            (
                lambda value: value["segments"][1].update(
                    {"text": value["segments"][0]["text"]}
                ),
                "seg_002: duplicate segment text",
            ),
        ]

        for mutate, expected in cases:
            with self.subTest(expected=expected):
                script = deepcopy(fixed_script())
                mutate(script)
                self.assertIn(
                    expected,
                    script_issues(product, materials_payload(), script),
                )

    def test_script_issues_rejects_incomplete_product_contract(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "product.md"
            path.write_text("# RootLift Shampoo\n\n## Facts\n- bad fact\n")
            product = parse_product(path)

        issues = script_issues(product, materials_payload(), fixed_script())

        self.assertIn("product section missing: CTA", issues)
        self.assertIn("product facts missing", issues)
        self.assertIn("invalid fact entry: bad fact", issues)

    def test_script_issues_rejects_unhashable_segment_id(self):
        script = fixed_script()
        script["segments"][0]["segment_id"] = []

        self.assertIn(
            "segment 1: segment_id is invalid",
            script_issues(valid_product(), materials_payload(), script),
        )

    def test_script_issues_rejects_non_object_materials(self):
        self.assertIn(
            "materials must be an object",
            script_issues(valid_product(), [], fixed_script()),
        )

    def test_script_issues_rejects_non_list_material_clips(self):
        self.assertIn(
            "materials clips must be a list",
            script_issues(valid_product(), {"clips": {}}, fixed_script()),
        )

    def test_script_issues_ignores_non_object_material_clip(self):
        self.assertIn(
            "seg_001: material category unavailable: Problem",
            script_issues(valid_product(), {"clips": [None]}, fixed_script()),
        )

    def test_check_script_reports_non_list_segments(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = Path(temp_dir)
            (job_dir / "materials").mkdir()
            (job_dir / "scripts").mkdir()
            (job_dir / "product.md").write_text(product_text())
            (job_dir / "materials" / "materials.json").write_text(
                json.dumps(materials_payload())
            )
            script = fixed_script()
            script["segments"] = None
            (job_dir / "scripts" / "script.json").write_text(json.dumps(script))

            self.assertEqual(check_script(job_dir), ["segments must be a non-empty list"])
            self.assertIn(
                "- Status: invalid",
                (job_dir / "scripts" / "script_report.md").read_text(),
            )

    def test_scripts_cli_checks_valid_and_unapproved_scripts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            job_dir = Path(temp_dir)
            (job_dir / "materials").mkdir()
            (job_dir / "scripts").mkdir()
            for name in ("audio", "templates", "render"):
                (job_dir / name).mkdir()
            (job_dir / "job.json").write_text("{}")
            (job_dir / "product.md").write_text(product_text())
            (job_dir / "materials" / "materials.json").write_text(
                json.dumps(materials_payload())
            )
            script_path = job_dir / "scripts" / "script.json"
            script_path.write_text(json.dumps(fixed_script()))

            valid = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tiktok_remix",
                    "scripts",
                    "check",
                    str(job_dir),
                ],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
            )
            unapproved_script = fixed_script()
            unapproved_script["approved"] = False
            script_path.write_text(json.dumps(unapproved_script))
            invalid = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "tiktok_remix",
                    "scripts",
                    "check",
                    str(job_dir),
                ],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
            )

            self.assertEqual((valid.returncode, valid.stdout.strip()), (0, "valid"))
            self.assertEqual(invalid.returncode, 1)
            self.assertEqual(invalid.stdout.strip(), "script is not approved")


if __name__ == "__main__":
    unittest.main()
