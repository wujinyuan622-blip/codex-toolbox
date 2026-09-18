import json
import hashlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from tiktok_remix.framework import init_job
from tiktok_remix.state import mark_stale, read_approval, read_checkpoint, write_checkpoint
from tiktok_remix.workflow import (
    _schema_ok,
    _lock_path,
    _stage_fingerprint,
    _valid_approval,
    _waiting_gate,
    approve,
    canonical_fingerprint,
    default_stage_runners,
    inspect,
    resume_gate_one,
    review_server,
    resume,
    start,
    status,
)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.job = init_job(Path(self.temporary.name), "job_001")
        (self.job / "schemas").mkdir()
        shutil.copy(Path(__file__).parents[1] / "schemas/timings.schema.json", self.job / "schemas/timings.schema.json")
        source = self.job / "inputs/source.bin"; source.write_bytes(b"source")
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        entry = {"kind":"video","original_path":str(source),"source_relative_path":"source.bin","sha256":digest,"size_bytes":source.stat().st_size,"media_type":"application/octet-stream"}
        (self.job / "inputs/manifest.json").write_text(json.dumps({"schema_version":"1.0.0","manifest_id":"m","job_id": "job_001", "revision":1,"sources": [{"source_id":"s",**entry}],"extensions":{}}), encoding="utf-8")
        (self.job / "inputs/references.json").write_text(json.dumps({"schema_version":"1.0.0","manifest_id":"r","job_id": "job_001", "revision":1,"references": [{"reference_id":"r",**entry,"production_eligible": False}],"extensions":{}}), encoding="utf-8")
        (self.job / "inputs/brief.json").write_text(json.dumps({"job_id": "job_001"}), encoding="utf-8")
        for name in ("proposal.json", "script.json", "scene_plan.json", "audio_plan.json"):
            (self.job / "inputs" / name).write_text(json.dumps({"candidate": name, "revision": 1}), encoding="utf-8")
        job = json.loads((self.job / "job.json").read_text(encoding="utf-8"))
        job["runtimes"] = {"ffmpeg": "test", "hyperframes": "test", "capcut": "test"}
        for name in ("audio", "packaging", "capcut"): (self.job / "templates" / name).write_text(name)
        job["templates"] = {name: f"templates/{name}" for name in ("audio", "packaging", "capcut")}
        (self.job / "job.json").write_text(json.dumps(job) + "\n", encoding="utf-8")

    def tearDown(self):
        self.temporary.cleanup()

    def read_json(self, relative_path):
        return json.loads((self.job / relative_path).read_text(encoding="utf-8"))

    def write_json(self, relative_path, payload):
        (self.job / relative_path).write_text(json.dumps(payload) + "\n", encoding="utf-8")

    def reject_start(self, pattern):
        with self.assertRaisesRegex(ValueError, pattern):
            start(self.job, stage_runners=self.runners([]))

    def mutated_evidence_runner(self, mutate):
        base = self.runner([], "01_research")

        def run(job_dir):
            result = base(job_dir)
            report = job_dir / result["validation"]["report_path"]
            evidence = json.loads(report.read_text(encoding="utf-8"))
            mutate(job_dir, result, evidence)
            report.write_text(json.dumps(evidence), encoding="utf-8")
            result["validation"]["report_sha256"] = hashlib.sha256(report.read_bytes()).hexdigest()
            return result

        return run

    def reject_evidence(self, mutate):
        with self.assertRaisesRegex(ValueError, "validation evidence"):
            start(self.job, stage_runners={"01_research": self.mutated_evidence_runner(mutate)})
        self.assertEqual(read_checkpoint(self.job, "01_research")["status"], "failed")

    def runner(self, calls, stage_id):
        def run(job_dir):
            calls.append(stage_id)
            artifact_dir = {"05_assets_audio": "05_assets", "08_capcut_final": "08_capcut"}.get(stage_id, stage_id)
            output = job_dir / "artifacts" / artifact_dir / "result.json"
            if output.is_file():
                revision = int(json.loads(output.read_text(encoding="utf-8"))["version"]) + 1
            else:
                revision = 1
            output.write_text(json.dumps({"version":str(revision),"duration":0,"segments":[]}) + "\n", encoding="utf-8")
            gate = {"01_research": "gate_01", "03_script": "gate_02", "04_scene_plan": "gate_03",
                    "05_assets_audio": "gate_04", "06_edit": "gate_05", "07_compose": "gate_05",
                    "08_capcut_final": "gate_06"}.get(stage_id)
            review_dir = job_dir / "reviews" / (gate or "gate_01")
            if gate:
                (review_dir / "index.html").write_text(f"{stage_id} review\n", encoding="utf-8")
            report = review_dir / f"{stage_id}.validation.json"
            evidence = {"stage_id": stage_id, "outputs": [{"path": str(output.relative_to(job_dir)), "sha256": hashlib.sha256(output.read_bytes()).hexdigest(), "schema_path":"schemas/timings.schema.json", "schema_sha256": hashlib.sha256((Path(__file__).parents[1]/"schemas/timings.schema.json").read_bytes()).hexdigest(), "media": "not_applicable"}]}
            report.write_text(json.dumps(evidence), encoding="utf-8")
            return {
                "status": "completed",
                "outputs": [{
                    "artifact_id": f"{stage_id}_result", "revision": revision,
                    "path": str(output.relative_to(job_dir)),
                    "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                }],
                "validation": {"status": "passed", "report_path": str(report.relative_to(job_dir)), "report_sha256": hashlib.sha256(report.read_bytes()).hexdigest()},
            }
        return run

    def runners(self, calls):
        return {stage_id: self.runner(calls, stage_id) for stage_id in (
            "01_research", "02_proposal", "03_script", "04_scene_plan",
            "05_assets_audio", "06_edit", "07_compose", "08_capcut_final",
        )}

    def approve_gate(self, gate_id):
        return approve(self.job, gate_id, "approved", "approved for test")

    def start_to_gate_one(self):
        return start(
            self.job,
            stage_runners={"01_research": self.runner([], "01_research")},
        )

    def write_gate_one_handoff(self):
        path = self.job / "state/gate1-handoff.json"
        self.write_json("state/gate1-handoff.json", {
            "version": "1.0",
            "mode": "warm_resume",
            "job_id": "job_001",
            "job_path": str(self.job.resolve()),
            "gate_0_approval": "approved",
            "skill_1_plan": "A",
            "checkpoint_status": "awaiting_approval",
            "input_manifest_sha256": hashlib.sha256(
                (self.job / "inputs/manifest.json").read_bytes()
            ).hexdigest(),
            "preview_cache_version": "v1",
            "code_root": str(Path(__file__).parents[1].resolve()),
        })
        return path

    def test_start_runs_to_first_gate_and_stops(self):
        calls = []

        def research(job_dir):
            calls.append("01_research")
            output = job_dir / "artifacts/01_research/facts.json"
            output.write_text('{"version":"1","duration":0,"segments":[]}\n', encoding="utf-8")
            report = job_dir / "reviews/gate_01/validation.json"
            evidence = {"stage_id": "01_research", "outputs": [{"path": str(output.relative_to(job_dir)), "sha256": hashlib.sha256(output.read_bytes()).hexdigest(), "schema_path":"schemas/timings.schema.json", "schema_sha256":hashlib.sha256((job_dir/"schemas/timings.schema.json").read_bytes()).hexdigest(), "media": "not_applicable"}]}
            report.write_text(json.dumps(evidence), encoding="utf-8")
            (job_dir / "reviews/gate_01/index.html").write_text("review\n", encoding="utf-8")
            return {
                "status": "completed",
                "outputs": [{
                    "artifact_id": "facts", "revision": 1,
                    "path": str(output.relative_to(job_dir)),
                    "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                }],
                "validation": {"status": "passed", "report_path": str(report.relative_to(job_dir)), "report_sha256": hashlib.sha256(report.read_bytes()).hexdigest()},
            }

        result = start(self.job, stage_runners={"01_research": research})

        self.assertEqual(calls, ["01_research"])
        self.assertEqual(result["status"], "awaiting_approval")
        self.assertEqual(result["stage_id"], "01_research")
        self.assertEqual(result["gate_id"], "gate_01")
        checkpoint = json.loads(
            (self.job / "state/checkpoints/01_research.json").read_text(encoding="utf-8")
        )
        self.assertEqual(checkpoint["status"], "awaiting_approval")

    def test_approve_writes_bound_decision_without_resuming(self):
        calls = []
        start(self.job, stage_runners=self.runners(calls))

        result = self.approve_gate("gate_01")

        self.assertEqual(result["status"], "approved")
        self.assertEqual(calls, ["01_research"])
        self.assertEqual(read_checkpoint(self.job, "01_research")["status"], "awaiting_approval")
        self.assertEqual(read_approval(self.job, "gate_01")["checkpoint_refs"][0]["checkpoint_id"], "checkpoint_01_research")

    def test_simulated_approval_is_confined_to_test_mode(self):
        calls = []
        start(self.job, stage_runners=self.runners(calls))
        actor_args = ("simulated_test_controller", "codex_e2e_test")
        with self.assertRaisesRegex(ValueError, "test_mode=true"):
            approve(
                self.job, "gate_01", "approved",
                "NON_PRODUCTION_SIMULATION", *actor_args,
            )
        self.assertFalse((self.job / "state/approvals/gate_01.json").exists())

        job = self.read_json("job.json")
        job["test_mode"] = True
        self.write_json("job.json", job)
        result = approve(
            self.job, "gate_01", "approved",
            "NON_PRODUCTION_SIMULATION", *actor_args,
        )

        self.assertEqual(result["status"], "approved")
        approval = read_approval(self.job, "gate_01")
        self.assertEqual(approval["decided_by"], {
            "type": "simulated_test_controller", "name": "codex_e2e_test",
        })
        decisions = self.read_json("state/decision_log.json")
        self.assertEqual(decisions[-1]["comment"], "NON_PRODUCTION_SIMULATION")

    def test_resume_does_not_rerun_an_unapproved_gate(self):
        calls = []
        start(self.job, stage_runners=self.runners(calls))

        result = resume(self.job, stage_runners=self.runners(calls))

        self.assertEqual(result, {"status": "awaiting_approval", "stage_id": "01_research", "gate_id": "gate_01"})
        self.assertEqual(calls, ["01_research"])

    def test_resume_starts_at_earliest_stale_stage(self):
        calls = []
        runners = self.runners(calls)
        start(self.job, stage_runners=runners)
        self.approve_gate("gate_01")
        resume(self.job, stage_runners=runners)
        resume(self.job, stage_runners=runners)
        self.approve_gate("gate_02")
        mark_stale(self.job, "02_proposal")
        calls.clear()

        result = resume(self.job, stage_runners=runners)

        self.assertEqual(result["resumed_from"], "02_proposal")
        self.assertEqual(result["stage_id"], "03_script")
        self.assertEqual(calls, ["02_proposal", "03_script"])

    def test_resume_rebuilds_checkpoint_when_output_exists_but_fingerprint_is_stale(self):
        calls = []
        runners = self.runners(calls)
        start(self.job, stage_runners=runners)
        self.approve_gate("gate_01")
        resume(self.job, stage_runners=runners)
        checkpoint = read_checkpoint(self.job, "02_proposal")
        checkpoint["revision"] += 1
        checkpoint["input_fingerprint"] = "sha256:" + "0" * 64
        write_checkpoint(self.job, checkpoint)
        calls.clear()

        result = resume(self.job, stage_runners=runners)

        self.assertEqual(result["resumed_from"], "02_proposal")
        self.assertEqual(result["stage_id"], "03_script")
        self.assertEqual(calls, ["02_proposal", "03_script"])
        self.assertNotEqual(read_checkpoint(self.job, "02_proposal")["input_fingerprint"], "sha256:" + "0" * 64)

    def test_gate_05_is_one_visible_approval_for_edit_and_compose(self):
        calls = []
        runners = self.runners(calls)
        self._seed_to_gate_05(runners)

        self.assertEqual(status(self.job)["stage_id"], "07_compose")
        self.assertEqual(calls[-2:], ["06_edit", "07_compose"])
        approval = self.approve_gate("gate_05")
        self.assertEqual(approval["revision"], 1)
        self.assertEqual(
            [item["checkpoint_id"] for item in read_approval(self.job, "gate_05")["checkpoint_refs"]],
            ["checkpoint_06_edit", "checkpoint_07_compose"],
        )
        result = resume(self.job, stage_runners=runners)
        self.assertEqual(result["gate_id"], "gate_06")
        self.assertEqual(calls[-1], "08_capcut_final")

    def test_gate_six_only_accepts_complete_deterministic_hash_set(self):
        from tiktok_remix.workflow import _gate_six_handoff_ready

        handoff = {
            "verification": {"deterministic_status": "passed"},
            "variants": [
                {
                    "variant_id": f"version_{index:03d}",
                    "draft_path": f"drafts/version_{index:03d}",
                    "draft_sha256": f"{index:x}" * 64,
                    "spec_sha256": f"{index:x}" * 64,
                    "check_sha256": f"{index:x}" * 64,
                    "transition_motion": {
                        "native_verification_status": "not_verified_native",
                    },
                }
                for index in range(1, 6)
            ],
        }

        self.assertTrue(_gate_six_handoff_ready(handoff))
        handoff["variants"][2]["draft_sha256"] = None
        self.assertFalse(_gate_six_handoff_ready(handoff))
        handoff["variants"][2]["draft_sha256"] = "3" * 64
        handoff["variants"][2]["transition_motion"].pop("native_verification_status")
        self.assertFalse(_gate_six_handoff_ready(handoff))
        handoff["variants"][2]["transition_motion"]["native_verification_status"] = "not_verified_native"
        handoff["verification"]["deterministic_status"] = "blocked"
        self.assertFalse(_gate_six_handoff_ready(handoff))
        handoff["verification"] = "invalid"
        self.assertFalse(_gate_six_handoff_ready(handoff))

    def test_gate_six_accepts_hash_bound_rendered_minimal_delivery(self):
        from tiktok_remix.workflow import _gate_six_checkpoint_ready

        final_video = self.job / "renders/final.mp4"
        final_video.parent.mkdir(parents=True, exist_ok=True)
        final_video.write_bytes(b"final")
        delivery = {
            "version": "1.0", "mode": "rendered_minimal", "status": "awaiting_gate_06",
            "selected_variant_id": "version_003",
            "final_video": {
                "path": "renders/final.mp4",
                "sha256": hashlib.sha256(final_video.read_bytes()).hexdigest(),
            },
            "music": {"mode": "licensed_bgm", "status": "licensed", "asset_id": "music_001"},
            "native_editor": {"required": False, "status": "not_run"},
        }
        path = self.job / "artifacts/08_capcut/delivery.json"
        path.write_text(json.dumps(delivery), encoding="utf-8")
        checkpoint = {"outputs": [{
            "path": "artifacts/08_capcut/delivery.json",
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }]}

        self.assertTrue(_gate_six_checkpoint_ready(self.job, checkpoint))
    def _capcut_handoff_runner(self, deterministic_status):
        def run(job_dir):
            artifact = job_dir / "artifacts" / "08_capcut"
            artifact.mkdir(parents=True, exist_ok=True)
            handoff = {
                "verification": {"deterministic_status": deterministic_status},
                "variants": [
                    {
                        "variant_id": f"version_{index:03d}",
                        "draft_path": f"drafts/version_{index:03d}",
                        "draft_sha256": f"{index:x}" * 64,
                        "spec_sha256": f"{index:x}" * 64,
                        "check_sha256": f"{index:x}" * 64,
                        "transition_motion": {
                            "native_verification_status": "not_verified_native",
                        },
                    }
                    for index in range(1, 6)
                ],
            }
            handoff_path = artifact / "handoff.json"
            handoff_path.write_text(json.dumps(handoff), encoding="utf-8")
            schema = job_dir / "schemas" / "capcut-ready.schema.json"
            schema.write_text(json.dumps({"type": "object", "required": ["verification", "variants"]}), encoding="utf-8")
            report = job_dir / "reviews" / "gate_06" / "08_capcut_final.validation.json"
            evidence = {
                "path": "artifacts/08_capcut/handoff.json", "sha256": hashlib.sha256(handoff_path.read_bytes()).hexdigest(),
                "schema_path": "schemas/capcut-ready.schema.json", "schema_sha256": hashlib.sha256(schema.read_bytes()).hexdigest(),
                "media": "not_applicable",
            }
            report.write_text(json.dumps({"stage_id": "08_capcut_final", "outputs": [evidence]}), encoding="utf-8")
            return {
                "status": "completed", "outputs": [{"artifact_id": "capcut_handoff", "revision": 1,
                    "path": evidence["path"], "sha256": evidence["sha256"]}],
                "validation": {"status": "passed", "report_path": "reviews/gate_06/08_capcut_final.validation.json",
                    "report_sha256": hashlib.sha256(report.read_bytes()).hexdigest()},
            }
        return run

    def _seed_to_gate_06(self, deterministic_status):
        calls, runners = [], self.runners([])
        self._seed_to_gate_05(runners)
        self.approve_gate("gate_05")
        runners["08_capcut_final"] = self._capcut_handoff_runner(deterministic_status)
        return resume(self.job, stage_runners=runners)

    def test_gate_six_deferred_gui_can_be_human_approved_after_deterministic_hashes(self):
        result = self._seed_to_gate_06("passed")

        self.assertEqual(result["gate_id"], "gate_06")
        self.assertEqual(self.approve_gate("gate_06")["status"], "approved")
        self.assertEqual(
            read_approval(self.job, "gate_06")["constraints"],
            ["transition_motion_excluded_from_native_gate"],
        )
        handoff_path = self.job / "artifacts/08_capcut/handoff.json"
        handoff = json.loads(handoff_path.read_text(encoding="utf-8"))
        handoff["variants"][0]["transition_motion"]["native_verification_status"] = "verified_native"
        handoff_path.write_text(json.dumps(handoff), encoding="utf-8")
        self.assertFalse(_valid_approval(self.job, "08_capcut_final"))

    def test_gate_six_failed_deterministic_hashes_are_reported_as_blocked(self):
        self._seed_to_gate_06("blocked")

        result = status(self.job)

        self.assertEqual(result["status"], "blocked")
        self.assertIn("deterministic", result["reason"])

    def _seed_to_gate_05(self, runners):
        start(self.job, stage_runners=runners)
        self.approve_gate("gate_01")
        resume(self.job, stage_runners=runners)
        resume(self.job, stage_runners=runners)
        self.approve_gate("gate_02")
        resume(self.job, stage_runners=runners)
        self.approve_gate("gate_03")
        resume(self.job, stage_runners=runners)
        self.approve_gate("gate_04")
        resume(self.job, stage_runners=runners)

    def test_status_is_read_only_and_does_not_take_a_write_lock(self):
        before = sorted(path.relative_to(self.job) for path in self.job.rglob("*"))

        result = status(self.job)

        self.assertEqual(result["status"], "pending")
        self.assertEqual(sorted(path.relative_to(self.job) for path in self.job.rglob("*")), before)
        self.assertFalse((self.job / "state/workflow.lock").exists())

    def test_missing_earlier_gate_approval_blocks_existing_downstream_state(self):
        runners = self.runners([])
        self._seed_to_gate_05(runners)
        (self.job / "state/approvals/gate_02.json").unlink()

        result = status(self.job)

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["stage_id"], "04_scene_plan")
        self.assertIn("03_script", result["reason"])
        with self.assertRaisesRegex(ValueError, "downstream state conflict"):
            resume(self.job, stage_runners=runners)

    def test_changed_stage_five_assets_block_after_stage_six_advanced(self):
        runners = self.runners([])
        self._seed_to_gate_05(runners)
        output = self.job / "artifacts/05_assets/result.json"
        output.write_text('{"tampered":true}\n', encoding="utf-8")

        result = status(self.job)

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["stage_id"], "06_edit")
        self.assertIn("05_assets_audio", result["reason"])
        with self.assertRaisesRegex(ValueError, "downstream state conflict"):
            resume(self.job, stage_runners=runners)

    def test_dependency_checkpoint_read_error_blocks_status_and_resume(self):
        from tiktok_remix.workflow import _checkpoint as read

        runners = self.runners([])
        self._seed_to_gate_05(runners)
        reads = 0

        def fail_second_stage_five(job_dir, stage_id):
            nonlocal reads
            if stage_id == "05_assets_audio":
                reads += 1
                if reads > 1:
                    raise PermissionError("denied")
            return read(job_dir, stage_id)

        with mock.patch("tiktok_remix.workflow._checkpoint", side_effect=fail_second_stage_five):
            self.assertEqual(status(self.job)["status"], "blocked")
        reads = 0
        with mock.patch("tiktok_remix.workflow._checkpoint", side_effect=fail_second_stage_five):
            with self.assertRaisesRegex(ValueError, "downstream state conflict"):
                resume(self.job, stage_runners=runners)

    def test_write_commands_reject_an_active_job_lock(self):
        (self.job / "state/workflow.lock").write_text("active\n", encoding="utf-8")

        with self.assertRaises(FileExistsError):
            start(self.job, stage_runners=self.runners([]))

    def test_start_without_a_runner_does_not_initialize_checkpoints(self):
        with self.assertRaisesRegex(ValueError, "no runner"):
            start(self.job)

        self.assertEqual(list((self.job / "state/checkpoints").iterdir()), [])

    def test_start_requires_preflight_inputs_before_initializing_checkpoints(self):
        (self.job / "inputs/manifest.json").unlink()

        with self.assertRaisesRegex(ValueError, "missing input"):
            start(self.job, stage_runners=self.runners([]))

        self.assertEqual(list((self.job / "state/checkpoints").iterdir()), [])

    def test_start_rejects_empty_input_objects(self):
        (self.job / "inputs/manifest.json").write_text("{}", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "schema validation failed"):
            start(self.job, stage_runners=self.runners([]))

    def test_start_rejects_invalid_job_schema_data(self):
        job = self.read_json("job.json")
        job["created_at"] = "not-a-date"
        self.write_json("job.json", job)

        self.reject_start("job.schema.json")

    def test_start_rejects_nan_fps_before_runner(self):
        job = self.read_json("job.json")
        job["fps"] = float("nan")
        self.write_json("job.json", job)

        self.reject_start("job.schema.json")
        self.assertEqual(list((self.job / "state/checkpoints").iterdir()), [])

    def test_start_rejects_infinite_fps_before_runner(self):
        job = self.read_json("job.json")
        job["fps"] = float("inf")
        self.write_json("job.json", job)

        self.reject_start("job.schema.json")
        self.assertEqual(list((self.job / "state/checkpoints").iterdir()), [])

    def test_start_rejects_invalid_input_manifest_schema_data(self):
        manifest = self.read_json("inputs/manifest.json")
        manifest.pop("manifest_id")
        self.write_json("inputs/manifest.json", manifest)

        self.reject_start("input-manifest.schema.json")

    def test_start_rejects_invalid_reference_manifest_schema_data(self):
        references = self.read_json("inputs/references.json")
        references["unexpected"] = True
        self.write_json("inputs/references.json", references)

        self.reject_start("reference-manifest.schema.json")

    def test_start_rejects_changed_source_content(self):
        (self.job / "inputs/source.bin").write_bytes(b"changed")

        self.reject_start("source integrity mismatch")

    def test_start_rejects_changed_source_size_record(self):
        manifest = self.read_json("inputs/manifest.json")
        manifest["sources"][0]["size_bytes"] += 1
        self.write_json("inputs/manifest.json", manifest)

        self.reject_start("source integrity mismatch")

    def test_start_rejects_changed_source_hash_record(self):
        manifest = self.read_json("inputs/manifest.json")
        manifest["sources"][0]["sha256"] = "0" * 64
        self.write_json("inputs/manifest.json", manifest)

        self.reject_start("source integrity mismatch")

    def test_start_rejects_changed_reference_hash_record(self):
        references = self.read_json("inputs/references.json")
        references["references"][0]["sha256"] = "0" * 64
        self.write_json("inputs/references.json", references)

        self.reject_start("reference integrity mismatch")

    def test_start_rejects_changed_reference_size_record(self):
        references = self.read_json("inputs/references.json")
        references["references"][0]["size_bytes"] += 1
        self.write_json("inputs/references.json", references)

        self.reject_start("reference integrity mismatch")

    def test_start_rejects_empty_brief(self):
        self.write_json("inputs/brief.json", {})

        self.reject_start("input job_id mismatch|invalid brief")

    def test_start_rejects_brief_job_mismatch(self):
        self.write_json("inputs/brief.json", {"job_id": "other_job"})

        self.reject_start("input job_id mismatch")

    def test_start_accepts_known_brief_status_metadata(self):
        self.write_json("inputs/brief.json", {
            "job_id": "job_001",
            "language_status": "confirmed",
            "target_duration_status": "confirmed",
            "test_scope": "skill2_isolated",
        })

        result = start(self.job, stage_runners={"01_research": self.runner([], "01_research")})

        self.assertEqual(result["stage_id"], "01_research")
        self.assertEqual(result["gate_id"], "gate_01")

    def test_start_rejects_empty_runtime(self):
        job = self.read_json("job.json")
        job["runtimes"]["ffmpeg"] = ""
        self.write_json("job.json", job)

        self.reject_start("invalid runtimes")

    def test_start_rejects_empty_template(self):
        job = self.read_json("job.json")
        job["templates"]["audio"] = ""
        self.write_json("job.json", job)

        self.reject_start("invalid templates")

    def test_start_rejects_template_path_escape(self):
        job = self.read_json("job.json")
        job["templates"]["audio"] = "../outside"
        self.write_json("job.json", job)

        self.reject_start("invalid templates")

    def test_failed_runner_writes_failure_and_error_evidence(self):
        def fail(_):
            raise RuntimeError("test failure")

        with self.assertRaisesRegex(RuntimeError, "test failure"):
            start(self.job, stage_runners={"01_research": fail})

        checkpoint = read_checkpoint(self.job, "01_research")
        self.assertEqual(checkpoint["status"], "failed")
        self.assertTrue((self.job / "state/errors" / f"{checkpoint['error_ref']}.json").is_file())

    def test_failed_runner_preserves_hyperframes_subcommand_bundle(self):
        def fail(_):
            error = RuntimeError("HyperFrames inspect failed")
            error.hyperframes_failure = {
                "status": "failed", "failed_phase": "inspect",
                "commands": [{
                    "phase": "inspect", "argv": ["/fixed/hyperframes", "inspect", "--json"],
                    "returncode": 1, "stdout": '{"error":"Navigation timeout"}',
                    "stderr": "inspect stderr",
                }],
            }
            raise error

        with self.assertRaisesRegex(RuntimeError, "inspect failed"):
            start(self.job, stage_runners={"01_research": fail})

        checkpoint = read_checkpoint(self.job, "01_research")
        error_id = checkpoint["error_ref"]
        top = self.read_json(f"state/errors/{error_id}.json")
        bundle_path = top["diagnosis"].split(":", 1)[1]
        bundle = self.read_json(bundle_path)
        self.assertEqual(bundle["failed_phase"], "inspect")
        self.assertEqual(bundle["commands"][0]["stdout"], '{"error":"Navigation timeout"}')
        self.assertIn("Navigation timeout", (self.job / top["stdout_path"]).read_text())
        self.assertIn("inspect stderr", (self.job / top["stderr_path"]).read_text())

    def test_invalid_runner_result_writes_failure_and_error_evidence(self):
        def invalid(_):
            return {"status": "completed", "outputs": [], "validation": {"status": "passed", "report_path": "reviews/gate_01/validation.json"}}

        with self.assertRaisesRegex(ValueError, "invalid runner result"):
            start(self.job, stage_runners={"01_research": invalid})

        checkpoint = read_checkpoint(self.job, "01_research")
        self.assertEqual(checkpoint["status"], "failed")
        self.assertTrue((self.job / "state/errors" / f"{checkpoint['error_ref']}.json").is_file())

    def test_fake_mp4_is_rejected_even_when_evidence_says_not_applicable(self):
        def fake(job_dir):
            output = job_dir / "artifacts/01_research/fake.mp4"; output.write_bytes(b"not video")
            report = job_dir / "reviews/gate_01/fake.json"
            report.write_text(json.dumps({"stage_id":"01_research","outputs":[{"path":str(output.relative_to(job_dir)),"sha256":hashlib.sha256(output.read_bytes()).hexdigest(),"media":"not_applicable"}]}))
            return {"status":"completed","outputs":[{"artifact_id":"fake","revision":1,"path":str(output.relative_to(job_dir)),"sha256":hashlib.sha256(output.read_bytes()).hexdigest()}],"validation":{"status":"passed","report_path":str(report.relative_to(job_dir)),"report_sha256":hashlib.sha256(report.read_bytes()).hexdigest()}}
        with self.assertRaisesRegex(ValueError, "validation evidence"):
            start(self.job, stage_runners={"01_research": fake})

    def test_fake_mp4_is_rejected_even_when_evidence_says_passed(self):
        def fake(job_dir):
            output = job_dir / "artifacts/01_research/fake.mp4"; output.write_bytes(b"not video")
            report = job_dir / "reviews/gate_01/fake.json"; digest = hashlib.sha256(output.read_bytes()).hexdigest()
            report.write_text(json.dumps({"stage_id":"01_research","outputs":[{"path":str(output.relative_to(job_dir)),"sha256":digest,"media":"passed"}]}))
            return {"status":"completed","outputs":[{"artifact_id":"fake","revision":1,"path":str(output.relative_to(job_dir)),"sha256":digest}],"validation":{"status":"passed","report_path":str(report.relative_to(job_dir)),"report_sha256":hashlib.sha256(report.read_bytes()).hexdigest()}}
        with self.assertRaisesRegex(ValueError, "validation evidence"):
            start(self.job, stage_runners={"01_research": fake})

    def test_validation_report_rejects_extra_output(self):
        def extra(_, __, evidence):
            evidence["outputs"].append({"path": "extra.bin", "sha256": "0" * 64, "media": "not_applicable"})

        self.reject_evidence(extra)

    def test_validation_report_rejects_missing_output(self):
        def missing(_, __, evidence):
            evidence["outputs"].clear()

        self.reject_evidence(missing)

    def test_validation_report_rejects_wrong_output_hash(self):
        def wrong_hash(_, __, evidence):
            evidence["outputs"][0]["sha256"] = "0" * 64

        self.reject_evidence(wrong_hash)

    def test_validation_report_rejects_duplicate_output(self):
        def duplicate(_, __, evidence):
            evidence["outputs"].append(dict(evidence["outputs"][0]))

        self.reject_evidence(duplicate)

    def test_json_output_rejects_absolute_schema_path(self):
        def absolute(job_dir, _, evidence):
            evidence["outputs"][0]["schema_path"] = str((job_dir / "schemas/timings.schema.json").resolve())

        self.reject_evidence(absolute)

    def test_json_output_rejects_escaping_schema_path(self):
        def escaping(_, __, evidence):
            evidence["outputs"][0]["schema_path"] = "../timings.schema.json"

        self.reject_evidence(escaping)

    def test_json_output_rejects_missing_schema(self):
        def missing(_, __, evidence):
            evidence["outputs"][0]["schema_path"] = "schemas/missing.schema.json"

        self.reject_evidence(missing)

    def test_json_output_rejects_schema_hash_change(self):
        def changed(job_dir, _, __):
            (job_dir / "schemas/timings.schema.json").write_text('{"type":"object"}\n', encoding="utf-8")

        self.reject_evidence(changed)

    def test_json_output_rejects_invalid_schema_document(self):
        def invalid_schema(job_dir, _, evidence):
            schema = job_dir / "schemas/timings.schema.json"
            schema.write_text("not json\n", encoding="utf-8")
            evidence["outputs"][0]["schema_sha256"] = hashlib.sha256(schema.read_bytes()).hexdigest()

        self.reject_evidence(invalid_schema)

    def test_json_output_rejects_data_that_fails_schema(self):
        def invalid(job_dir, result, evidence):
            output = job_dir / result["outputs"][0]["path"]
            output.write_text('{"unexpected":true}\n', encoding="utf-8")
            digest = hashlib.sha256(output.read_bytes()).hexdigest()
            result["outputs"][0]["sha256"] = digest
            evidence["outputs"][0]["sha256"] = digest

        self.reject_evidence(invalid)

    def test_approve_writes_decision_log(self):
        start(self.job, stage_runners=self.runners([]))

        self.approve_gate("gate_01")

        decisions = json.loads((self.job / "state/decision_log.json").read_text(encoding="utf-8"))
        self.assertEqual(decisions[-1]["gate_id"], "gate_01")

    def test_status_reports_a_corrupt_checkpoint_as_blocked(self):
        (self.job / "state/checkpoints/01_research.json").write_text("not json\n", encoding="utf-8")

        result = status(self.job)

        self.assertEqual(result["status"], "blocked")

    def test_inspect_reports_a_corrupt_checkpoint_without_crashing(self):
        (self.job / "state/checkpoints/01_research.json").write_text("not json\n", encoding="utf-8")

        result = inspect(self.job)

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["current_stage"], "01_research")
        self.assertEqual(result["checkpoint"], "unavailable")
        self.assertEqual(result["approval"], "gate_01")
        self.assertIn("state/checkpoints/01_research.json", result["evidence_paths"])

    def test_status_reports_structurally_corrupt_checkpoint_as_blocked(self):
        (self.job / "state/checkpoints/01_research.json").write_text(json.dumps({"status": "completed", "outputs": [{}]}), encoding="utf-8")

        self.assertEqual(status(self.job)["status"], "blocked")

    def test_resume_without_required_runner_does_not_mark_cache_stale(self):
        calls = []
        runners = self.runners(calls)
        start(self.job, stage_runners=runners)
        self.approve_gate("gate_01")
        resume(self.job, stage_runners=runners)
        checkpoint = read_checkpoint(self.job, "02_proposal")
        checkpoint["revision"] += 1
        checkpoint["input_fingerprint"] = "sha256:" + "0" * 64
        write_checkpoint(self.job, checkpoint)
        before = read_checkpoint(self.job, "02_proposal")

        with self.assertRaisesRegex(ValueError, "no runner"):
            resume(self.job)

        self.assertEqual(read_checkpoint(self.job, "02_proposal"), before)

    def test_foreign_checkpoint_is_not_waiting_and_blocks_status_and_resume(self):
        start(self.job, stage_runners=self.runners([]))
        checkpoint = self.read_json("state/checkpoints/01_research.json")
        checkpoint["job_id"] = "other_job"
        self.write_json("state/checkpoints/01_research.json", checkpoint)
        job = self.read_json("job.json")

        self.assertFalse(_waiting_gate(self.job, job, "01_research", checkpoint))
        self.assertEqual(status(self.job)["status"], "blocked")
        with self.assertRaisesRegex(ValueError, "current job"):
            resume(self.job, stage_runners=self.runners([]))

    def test_foreign_approval_blocks_status_and_resume(self):
        start(self.job, stage_runners=self.runners([]))
        self.approve_gate("gate_01")
        approval = self.read_json("state/approvals/gate_01.json")
        approval["job_id"] = "other_job"
        self.write_json("state/approvals/gate_01.json", approval)
        checkpoint = read_checkpoint(self.job, "01_research")
        job = self.read_json("job.json")

        self.assertFalse(_waiting_gate(self.job, job, "01_research", checkpoint))
        self.assertEqual(status(self.job)["status"], "blocked")
        with self.assertRaisesRegex(ValueError, "current job"):
            resume(self.job, stage_runners=self.runners([]))

    def test_semantically_invalid_approvals_block_status_and_resume(self):
        mutations = {
            "bot": lambda payload: payload.update(decided_by={"type": "bot", "name": "automation"}),
            "extra": lambda payload: payload.update(extra=True),
            "invalid_date": lambda payload: payload.update(decided_at="not-a-date"),
            "constraints": lambda payload: payload.update(constraints={"claim": "blocked"}),
            "approval_id": lambda payload: payload.update(approval_id="approval_other"),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                job = Path(self.temporary.name) / f"job_{name}"
                shutil.copytree(self.job, job)
                calls = []
                start(job, stage_runners=self.runners(calls))
                approve(job, "gate_01", "approved", "approved for test")
                approval_path = job / "state/approvals/gate_01.json"
                payload = json.loads(approval_path.read_text(encoding="utf-8"))
                mutate(payload)
                approval_path.write_text(json.dumps(payload) + "\n", encoding="utf-8")

                self.assertFalse(_valid_approval(job, "01_research"))
                self.assertEqual(status(job)["status"], "blocked")
                with self.assertRaises(ValueError):
                    resume(job, stage_runners=self.runners(calls))
                self.assertEqual(calls, ["01_research"])

    def test_changed_review_allows_next_approval_revision(self):
        start(self.job, stage_runners=self.runners([]))
        self.approve_gate("gate_01")
        review = self.job / "reviews/gate_01/index.html"
        review.write_text(review.read_text(encoding="utf-8") + "changed\n", encoding="utf-8")

        self.assertEqual(status(self.job)["status"], "awaiting_approval")
        result = self.approve_gate("gate_01")

        self.assertEqual(result["revision"], 2)
        self.assertTrue(_valid_approval(self.job, "01_research"))

    def test_state_symlink_rejects_lock_before_external_write(self):
        shutil.rmtree(self.job / "state")
        outside = Path(self.temporary.name) / "outside_state"
        for relative in ("checkpoints", "approvals", "errors", "history"):
            (outside / relative).mkdir(parents=True, exist_ok=True)
        (self.job / "state").symlink_to(outside, target_is_directory=True)
        before = sorted(path.relative_to(outside) for path in outside.rglob("*"))

        with self.assertRaisesRegex(ValueError, "escapes job directory"):
            _lock_path(self.job)
        with self.assertRaisesRegex(ValueError, "escapes job directory"):
            start(self.job, stage_runners=self.runners([]))

        self.assertEqual(sorted(path.relative_to(outside) for path in outside.rglob("*")), before)

    def test_history_symlink_rejects_stale_lock_archive_before_external_write(self):
        outside = Path(self.temporary.name) / "outside_history"
        outside.mkdir()
        shutil.rmtree(self.job / "state/history")
        (self.job / "state/history").symlink_to(outside, target_is_directory=True)
        lock = self.job / "state/workflow.lock"
        lock.write_text(json.dumps({"pid": 99_999_999, "host": socket.gethostname()}), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "escapes job directory"):
            start(self.job, stage_runners=self.runners([]))

        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue(lock.is_file())

    def test_locks_symlink_rejects_stale_lock_archive_before_external_write(self):
        outside = Path(self.temporary.name) / "outside_locks"
        outside.mkdir()
        (self.job / "state/history/locks").symlink_to(outside, target_is_directory=True)
        lock = self.job / "state/workflow.lock"
        lock.write_text(json.dumps({"pid": 99_999_999, "host": socket.gethostname()}), encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "escapes job directory"):
            start(self.job, stage_runners=self.runners([]))

        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue(lock.is_file())

    def test_stage_07_fingerprint_tracks_both_runtimes(self):
        start(self.job, stage_runners=self.runners([]))
        job = self.read_json("job.json")
        baseline = _stage_fingerprint(self.job, job, "07_compose")

        for runtime in ("ffmpeg", "hyperframes"):
            changed = json.loads(json.dumps(job))
            changed["runtimes"][runtime] = "changed"
            with self.subTest(runtime=runtime):
                self.assertNotEqual(_stage_fingerprint(self.job, changed, "07_compose"), baseline)

    def test_stage_07_fingerprint_tracks_hyperframes_binary_content(self):
        start(self.job, stage_runners=self.runners([]))
        runtime = self.job / "hyperframes"
        runtime.write_text("#!/bin/sh\necho 'hyperframes 0.7.86'\n", encoding="utf-8")
        runtime.chmod(0o755)
        job = self.read_json("job.json")
        job["runtimes"]["hyperframes"] = str(runtime)
        baseline = _stage_fingerprint(self.job, job, "07_compose")

        runtime.write_text("#!/bin/sh\necho 'hyperframes 0.7.86'\n# replacement\n", encoding="utf-8")

        self.assertNotEqual(_stage_fingerprint(self.job, job, "07_compose"), baseline)

    def test_stage_07_fingerprint_tracks_packaging_template_content(self):
        start(self.job, stage_runners=self.runners([]))
        job = self.read_json("job.json")
        baseline = _stage_fingerprint(self.job, job, "07_compose")

        (self.job / job["templates"]["packaging"]).write_text("changed", encoding="utf-8")

        self.assertNotEqual(_stage_fingerprint(self.job, job, "07_compose"), baseline)

    def test_stage_02_to_05_candidate_inputs_change_their_stage_fingerprint(self):
        runners = self.runners([])
        start(self.job, stage_runners=runners)
        self.approve_gate("gate_01")
        resume(self.job, stage_runners=runners)
        self.approve_gate("gate_02")
        resume(self.job, stage_runners=runners)

        cases = (
            ("02_proposal", "proposal.json"),
            ("03_script", "script.json"),
            ("04_scene_plan", "scene_plan.json"),
            ("05_assets_audio", "audio_plan.json"),
        )
        for stage_id, name in cases:
            with self.subTest(stage_id=stage_id):
                job = self.read_json("job.json")
                path = self.job / "inputs" / name
                original = path.read_text(encoding="utf-8")
                baseline = _stage_fingerprint(self.job, job, stage_id)
                path.write_text(json.dumps({"candidate": name, "revision": 2}), encoding="utf-8")
                self.assertNotEqual(_stage_fingerprint(self.job, job, stage_id), baseline)
                if stage_id != "05_assets_audio":
                    self.assertEqual((status(self.job)["status"], status(self.job)["stage_id"]), ("stale", stage_id))
                path.write_text(original, encoding="utf-8")

    def test_stage_07_checkpoint_is_stale_after_hyperframes_or_packaging_change(self):
        runners = self.runners([])
        self._seed_to_gate_05(runners)
        self.approve_gate("gate_05")
        original = self.read_json("job.json")

        changed = json.loads(json.dumps(original))
        changed["runtimes"]["hyperframes"] = "changed"
        self.write_json("job.json", changed)
        self.assertEqual((status(self.job)["status"], status(self.job)["stage_id"]), ("stale", "07_compose"))

        self.write_json("job.json", original)
        (self.job / original["templates"]["packaging"]).write_text("changed", encoding="utf-8")
        self.assertEqual((status(self.job)["status"], status(self.job)["stage_id"]), ("stale", "07_compose"))

    def test_stage_05_06_08_fingerprints_track_relevant_configuration(self):
        start(self.job, stage_runners=self.runners([]))
        job = self.read_json("job.json")
        for stage_id, runtime in (("05_assets_audio", "ffmpeg"), ("06_edit", "ffmpeg"), ("08_capcut_final", "capcut")):
            baseline = _stage_fingerprint(self.job, job, stage_id)
            changed = json.loads(json.dumps(job))
            changed["runtimes"][runtime] = "changed"
            with self.subTest(stage_id=stage_id, runtime=runtime):
                self.assertNotEqual(_stage_fingerprint(self.job, changed, stage_id), baseline)
        for stage_id, template in (("05_assets_audio", "audio"), ("08_capcut_final", "capcut")):
            baseline = _stage_fingerprint(self.job, job, stage_id)
            path = self.job / job["templates"][template]
            original = path.read_text(encoding="utf-8")
            path.write_text("changed", encoding="utf-8")
            with self.subTest(stage_id=stage_id, template=template):
                self.assertNotEqual(_stage_fingerprint(self.job, job, stage_id), baseline)
            path.write_text(original, encoding="utf-8")

    def test_schema_subset_resolves_root_refs_and_enforces_pattern_and_date_time(self):
        schema = {
            "type": "object",
            "required": ["id", "created_at"],
            "properties": {
                "id": {"$ref": "#/$defs/id"},
                "created_at": {"type": "string", "format": "date-time"},
            },
            "$defs": {"id": {"type": "string", "pattern": "item-[0-9]+"}},
        }

        self.assertTrue(_schema_ok({"id": "prefix-item-1-suffix", "created_at": "2026-08-03T09:00:00Z"}, schema))
        self.assertFalse(_schema_ok({"id": "missing", "created_at": "2026-08-03T09:00:00Z"}, schema))
        self.assertFalse(_schema_ok({"id": "item-1", "created_at": "not-a-date"}, schema))

    def test_canonical_fingerprint_is_order_independent(self):
        self.assertEqual(
            canonical_fingerprint({"b": [2, 1], "a": "值"}),
            canonical_fingerprint({"a": "值", "b": [2, 1]}),
        )

    def test_cli_workflow_status_is_read_only(self):
        before = sorted(path.relative_to(self.job) for path in self.job.rglob("*"))

        result = subprocess.run(
            [sys.executable, "-m", "tiktok_remix", "workflow", "status", str(self.job)],
            check=False, capture_output=True, text=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "pending")
        self.assertEqual(sorted(path.relative_to(self.job) for path in self.job.rglob("*")), before)

    def test_default_research_runner_forwards_preview_worker_limit(self):
        with mock.patch("tiktok_remix.materials.run_research_stage", return_value={}) as run:
            default_stage_runners(preview_workers=3)["01_research"](self.job)

        run.assert_called_once_with(self.job, workers=3)

    def test_gate_one_warm_resume_reuses_the_exact_awaiting_job(self):
        self.start_to_gate_one()
        handoff = self.write_gate_one_handoff()
        before = {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (self.job / "inputs").iterdir() if path.is_file()
        }

        result = resume_gate_one(self.job, handoff)

        self.assertEqual(result["status"], "awaiting_approval")
        self.assertEqual(result["performance_mode"], "warm_resume")
        self.assertEqual(result["delivery_status"], "browser_check_required")
        self.assertEqual(result["preview_cache_version"], "v1")
        self.assertEqual(result["code_root"], str(Path(__file__).parents[1].resolve()))
        self.assertEqual(before, {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (self.job / "inputs").iterdir() if path.is_file()
        })

    def test_gate_one_warm_resume_rejects_handoff_drift_without_cold_start(self):
        self.start_to_gate_one()
        handoff = self.write_gate_one_handoff()
        payload = self.read_json(handoff.relative_to(self.job))
        payload["code_root"] = "/wrong/code/root"
        self.write_json(handoff.relative_to(self.job), payload)

        with self.assertRaisesRegex(ValueError, "code root mismatch"):
            resume_gate_one(self.job, handoff)

        self.assertEqual(read_checkpoint(self.job, "01_research")["status"], "awaiting_approval")

    def test_review_server_is_read_only_and_confined_to_reviews(self):
        page = self.job / "reviews/gate_01/index.html"
        page.write_text("<h1>Gate 1</h1>", encoding="utf-8")
        server = review_server(self.job, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with urllib.request.urlopen(base + "/reviews/gate_01/index.html") as response:
                self.assertEqual(response.read(), b"<h1>Gate 1</h1>")
            for request in (
                urllib.request.Request(base + "/reviews/gate_01/index.html", method="POST"),
                urllib.request.Request(base + "/job.json"),
                urllib.request.Request(base + "/../job.json"),
            ):
                with self.subTest(url=request.full_url, method=request.get_method()):
                    with self.assertRaises(urllib.error.HTTPError):
                        urllib.request.urlopen(request)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
