import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from tiktok_remix.framework import (
    init_job,
    load_job,
    load_research_inputs,
    load_skill1_inputs,
    validate_skill1_handoff,
)
from tiktok_remix.materials import run_research_stage
from tiktok_remix.workflow import _stage_fingerprint


class Skill1ContractTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.job = init_job(Path(self.temporary.name), "job_001")
        (self.job / "schemas").mkdir()
        job = json.loads((self.job / "job.json").read_text(encoding="utf-8"))
        job["product_ref"]["product_id"] = "product_001"
        self._write_json("job.json", job)
        self.source = self._external("source.mp4", b"video")
        self.reference = self._external("reference.jpg", b"reference")
        self.product_image = self._external("product.jpg", b"product")
        self._write_json("inputs/manifest.json", self._manifest())
        self._write_json("inputs/references.json", self._references())
        self._write_json("inputs/brief.json", {"job_id": "job_001"})
        (self.job / "reviews/gate_00").mkdir()
        (self.job / "reviews/gate_00/index.html").write_text("approved\n", encoding="utf-8")
        self._copy_schema("product-intake.schema.json")
        self._copy_schema("product-facts-intake.schema.json")
        self._copy_schema("claim-policy.schema.json")
        self._copy_schema("skill1-input.schema.json")
        self._copy_schema("skill1-handoff.schema.json")
        self._copy_schema("input-manifest.schema.json")
        self._copy_schema("reference-manifest.schema.json")
        self._write_json("inputs/product_facts.json", self._product_facts())
        self._write_json("inputs/claim_policy.json", self._claim_policy())
        self._write_json("inputs/product_intake.json", self._product_intake())
        self._write_json("inputs/skill1-input.json", self._skill1_input())

    def _external(self, name, content):
        path = Path(self.temporary.name) / name
        path.write_bytes(content)
        return path

    @staticmethod
    def _sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def _write_json(self, relative, payload):
        path = self.job / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload) + "\n", encoding="utf-8")

    def _copy_schema(self, name):
        source = Path(__file__).parents[1] / "schemas" / name
        (self.job / "schemas" / name).write_bytes(source.read_bytes())

    def _media(self, path, *, kind, relative):
        return {
            "kind": kind,
            "original_path": str(path),
            "source_relative_path": relative,
            "sha256": self._sha(path),
            "size_bytes": path.stat().st_size,
            "media_type": "image/jpeg" if path.suffix == ".jpg" else "video/mp4",
        }

    def _manifest(self):
        return {
            "schema_version": "1.0.0", "manifest_id": "manifest_001",
            "job_id": "job_001", "revision": 1,
            "sources": [{"source_id": "source_001", **self._media(self.source, kind="video", relative="source.mp4")}],
            "extensions": {},
        }

    def _references(self):
        return {
            "schema_version": "1.0.0", "manifest_id": "references_001",
            "job_id": "job_001", "revision": 1,
            "references": [{"reference_id": "reference_001", **self._media(self.reference, kind="reference", relative="reference.jpg"), "production_eligible": False}],
            "extensions": {},
        }

    def _artifact_ref(self, path, schema_name, revision=1):
        schema_path = self.job / "schemas" / schema_name
        return {
            "path": path,
            "revision": revision,
            "sha256": self._sha(self.job / path),
            "schema_path": f"schemas/{schema_name}",
            "schema_sha256": self._sha(schema_path),
        }

    def _product_facts(self):
        return {
            "schema_version": "1.0.0", "artifact_id": "product_facts",
            "job_id": "job_001", "revision": 1, "generated_at": "2026-08-12T00:00:00Z",
            "facts": [{
                "fact_id": "fact_001", "category": "product_attribute",
                "statement": "Massage gel", "evidence_image_ids": ["image_001"],
                "evidence_level": "visible", "status": "approved",
                "allowed_wording": ["massage gel"],
            }],
            "extensions": {},
        }

    def _claim_policy(self):
        return {
            "schema_version": "1.0.0", "artifact_id": "claim_policy",
            "job_id": "job_001", "revision": 1, "generated_at": "2026-08-12T00:00:00Z",
            "claims": [{
                "claim_id": "claim_001", "claim": "Massage gel",
                "status": "allowed", "source_fact_ids": ["fact_001"],
                "allowed_wording": ["massage gel"], "risk_labels": [],
            }],
            "extensions": {},
        }

    def _product_intake(self):
        review = self.job / "reviews/gate_00/index.html"
        return {
            "schema_version": "1.0.0", "artifact_id": "product_intake",
            "job_id": "job_001", "revision": 1, "generated_at": "2026-08-12T00:00:00Z",
            "product": {
                "product_id": "product_001", "category": "massage_gel",
                "target_markets": ["US"], "language": "en-US", "platform": "tiktok",
            },
            "product_images": [{
                "image_id": "image_001",
                **self._media(self.product_image, kind="product_reference_image", relative="product.jpg"),
                "evidence_level": "visible",
            }],
            "product_facts_ref": self._artifact_ref("inputs/product_facts.json", "product-facts-intake.schema.json"),
            "claim_policy_ref": self._artifact_ref("inputs/claim_policy.json", "claim-policy.schema.json"),
            "rights": {"commercial_use": "approved", "notes": ""},
            "approval": {
                "decision": "approved", "decided_by": {"type": "human", "name": "operator"},
                "decided_at": "2026-08-12T00:00:00Z", "review_path": "reviews/gate_00/index.html",
                "review_sha256": self._sha(review),
            },
            "extensions": {},
        }

    def _skill1_input(self):
        return {
            "schema_version": "1.0.0", "contract_version": "3.0",
            "job_id": "job_001", "revision": 1, "generated_at": "2026-08-12T00:00:00Z",
            "product_intake": self._artifact_ref("inputs/product_intake.json", "product-intake.schema.json"),
            "production_manifest": self._artifact_ref("inputs/manifest.json", "input-manifest.schema.json"),
            "reference_manifest": self._artifact_ref("inputs/references.json", "reference-manifest.schema.json"),
            "extensions": {},
        }

    def test_load_skill1_inputs_accepts_hash_bound_approved_product_intake(self):
        result = load_skill1_inputs(self.job, load_job(self.job))

        self.assertEqual(result["product_intake"]["approval"]["decision"], "approved")
        self.assertEqual(result["product_facts"]["facts"][0]["fact_id"], "fact_001")
        self.assertEqual(result["claim_policy"]["claims"][0]["status"], "allowed")

    def test_simulated_product_intake_requires_test_mode(self):
        intake = self._product_intake()
        intake["approval"].update({
            "decided_by": {
                "type": "simulated_test_controller", "name": "codex_e2e_test",
            },
            "comment": "NON_PRODUCTION_SIMULATION",
        })
        self._write_json("inputs/product_intake.json", intake)
        contract = self._skill1_input()
        self._write_json("inputs/skill1-input.json", contract)

        with self.assertRaisesRegex(ValueError, "test_mode=true"):
            load_skill1_inputs(self.job, load_job(self.job))

        job = load_job(self.job)
        job["test_mode"] = True
        self._write_json("job.json", job)
        self.assertEqual(
            load_skill1_inputs(self.job, load_job(self.job))["product_intake"]["approval"]["decided_by"]["type"],
            "simulated_test_controller",
        )

    def test_load_skill1_inputs_rejects_changed_bound_file(self):
        facts = self.job / "inputs/product_facts.json"
        facts.write_text(facts.read_text(encoding="utf-8") + " ", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "product facts hash mismatch"):
            load_skill1_inputs(self.job, load_job(self.job))

    def test_load_skill1_inputs_rejects_substituted_schema_snapshot(self):
        schema = self.job / "schemas/product-intake.schema.json"
        schema.write_text("{}\n", encoding="utf-8")
        contract = json.loads((self.job / "inputs/skill1-input.json").read_text(encoding="utf-8"))
        contract["product_intake"]["schema_sha256"] = self._sha(schema)
        self._write_json("inputs/skill1-input.json", contract)

        with self.assertRaisesRegex(ValueError, "product intake schema snapshot mismatch"):
            load_skill1_inputs(self.job, load_job(self.job))

    def test_contract_mode_rejects_product_facts_in_legacy_brief(self):
        self._write_json("inputs/brief.json", {"job_id": "job_001", "facts": []})

        with self.assertRaisesRegex(ValueError, "brief must not contain product facts"):
            load_research_inputs(self.job, load_job(self.job))

    def test_research_fingerprint_changes_when_product_intake_changes(self):
        job = load_job(self.job)
        baseline = _stage_fingerprint(self.job, job, "01_research")
        intake = self.job / "inputs/product_intake.json"
        intake.write_text(intake.read_text(encoding="utf-8") + " ", encoding="utf-8")

        self.assertNotEqual(_stage_fingerprint(self.job, job, "01_research"), baseline)

    def test_handoff_rejects_missing_required_artifact(self):
        self._write_json("artifacts/01_research/skill1_handoff.json", {
            "schema_version": "1.0.0", "artifact_id": "skill1_handoff",
            "job_id": "job_001", "revision": 1, "generated_at": "2026-08-12T00:00:00Z",
            "product_intake_ref": self._artifact_ref("inputs/product_intake.json", "product-intake.schema.json"),
            "artifacts": [], "extensions": {},
        })

        with self.assertRaisesRegex(ValueError, "missing Skill 1 handoff artifacts"):
            validate_skill1_handoff(self.job, load_job(self.job))

    def test_research_uses_product_intake_facts_instead_of_legacy_brief(self):
        def probe(_):
            return {"duration": 3.0, "width": 1080, "height": 1920, "fps": 30.0, "has_audio": False}

        def render(_, output, __, ___):
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"P6\n2 2\n255\n" + b"\xff\x00\x00" * 4)

        result = run_research_stage(self.job, probe=probe, render=render)

        self.assertEqual(result["product_facts"]["facts"], [{
            "fact_id": "fact_001", "statement": "Massage gel",
            "source_ids": ["image_001"], "status": "verified",
        }])
        self.assertEqual(result["product_facts"]["claim_authorizations"], [{
            "claim_id": "claim_001", "claim": "Massage gel", "authorized": True,
            "source_fact_ids": ["fact_001"], "risk_labels": [],
        }])


if __name__ == "__main__":
    unittest.main()
