import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tiktok_remix.state import (
    archive_current,
    append_event,
    checkpoint_path,
    read_approval,
    read_checkpoint,
    record_error,
    require_safe_id,
    mark_stale,
    write_approval,
    write_checkpoint,
)


SHA256 = "a" * 64
FINGERPRINT = f"sha256:{SHA256}"


class StateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.job = Path(self.temporary.name) / "job_001"
        (self.job / "state/checkpoints").mkdir(parents=True)
        (self.job / "state/approvals").mkdir()
        (self.job / "state/errors").mkdir()

    def tearDown(self):
        self.temporary.cleanup()

    def checkpoint(self, revision=1, status="completed", **changes):
        payload = {
            "schema_version": "1.0.0", "checkpoint_id": "checkpoint_research", "job_id": "job_001",
            "stage_id": "01_research", "revision": revision, "status": status,
            "started_at": "2026-08-03T00:00:00Z", "finished_at": "2026-08-03T00:01:00Z",
            "input_fingerprint": FINGERPRINT,
            "inputs": [{"artifact_id": "brief", "revision": 1, "sha256": SHA256}],
            "outputs": [{"artifact_id": "facts", "revision": 1, "path": "artifacts/01_research/facts.json", "sha256": SHA256}],
            "validation": {"status": "passed", "report_path": "reviews/gate_01/validation.json", "report_sha256": SHA256},
            "error_ref": None,
        }
        payload.update(changes)
        return payload

    def approval(self, revision=1, **changes):
        payload = {
            "schema_version": "1.0.0", "approval_id": "approval_gate_01", "job_id": "job_001",
            "gate_id": "gate_01", "revision": revision, "decision": "approved",
            "decided_by": {"type": "human", "name": "user"}, "decided_at": "2026-08-03T00:02:00Z",
            "review_path": "reviews/gate_01/index.html", "review_sha256": SHA256,
            "checkpoint_refs": [{"checkpoint_id": "checkpoint_research", "revision": 1, "sha256": SHA256}],
            "constraints": [], "comment": "approved",
        }
        payload.update(changes)
        return payload

    def error(self, error_id="attempt_001", **changes):
        payload = {
            "schema_version": "1.0.0", "error_id": error_id, "job_id": "job_001", "stage_id": "01_research",
            "occurred_at": "2026-08-03T00:03:00Z", "command": ["ffmpeg", "-version"], "exit_code": 1,
            "stdout_path": f"state/errors/{error_id}.stdout.log", "stderr_path": f"state/errors/{error_id}.stderr.log",
            "screenshot_paths": [], "diagnosis": None, "retry_of": None,
        }
        payload.update(changes)
        return payload

    def test_write_checkpoint_archives_previous_revision(self):
        write_checkpoint(self.job, self.checkpoint())
        write_checkpoint(self.job, self.checkpoint(2, "stale"))

        self.assertEqual(read_checkpoint(self.job, "01_research")["revision"], 2)
        self.assertTrue((self.job / "state/history/checkpoints/01_research.r1.json").is_file())

    def test_checkpoint_rejects_non_monotonic_revision_without_replacing_current(self):
        write_checkpoint(self.job, self.checkpoint(2))

        with self.assertRaisesRegex(ValueError, "revision"):
            write_checkpoint(self.job, self.checkpoint(2, "stale"))

        self.assertEqual(read_checkpoint(self.job, "01_research")["status"], "completed")

    def test_checkpoint_requires_status(self):
        with self.assertRaisesRegex(ValueError, "missing checkpoint"):
            write_checkpoint(self.job, {"stage_id": "01_research", "revision": 1})

    def test_checkpoint_keeps_current_file_when_new_payload_cannot_be_serialized(self):
        write_checkpoint(self.job, self.checkpoint())

        with self.assertRaises(TypeError):
            write_checkpoint(self.job, self.checkpoint(2, extensions={"not-json"}))

        self.assertEqual(read_checkpoint(self.job, "01_research")["revision"], 1)

    def test_mark_stale_creates_a_new_revision(self):
        write_checkpoint(self.job, self.checkpoint())

        mark_stale(self.job, "01_research")

        self.assertEqual(read_checkpoint(self.job, "01_research")["status"], "stale")
        self.assertEqual(read_checkpoint(self.job, "01_research")["revision"], 2)

    def test_checkpoint_path_rejects_directory_escape(self):
        with self.assertRaisesRegex(ValueError, "stage_id"):
            checkpoint_path(self.job, "../outside")

    def test_archive_current_rejects_a_path_outside_the_job(self):
        outside = Path(self.temporary.name) / "outside.json"
        outside.write_text('{"revision": 1}\n', encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "path escapes"):
            archive_current(self.job, outside, "checkpoints")

    def test_approval_rejects_unbound_review_hash(self):
        with self.assertRaisesRegex(ValueError, "review hash"):
            write_approval(self.job, self.approval(review_sha256="bad"))

    def test_approval_requires_review_and_checkpoint_binding(self):
        with self.assertRaisesRegex(ValueError, "review_path"):
            write_approval(self.job, self.approval(review_path=""))
        with self.assertRaisesRegex(ValueError, "checkpoint_refs"):
            write_approval(self.job, self.approval(checkpoint_refs=[]))

    def test_approval_rejects_unknown_decision(self):
        with self.assertRaisesRegex(ValueError, "decision"):
            write_approval(self.job, self.approval(decision="automatic"))

    def test_approval_archives_previous_revision(self):
        payload = self.approval()
        write_approval(self.job, payload)
        write_approval(self.job, self.approval(2))

        self.assertEqual(read_approval(self.job, "gate_01")["revision"], 2)
        self.assertTrue((self.job / "state/history/approvals/gate_01.r1.json").is_file())

    def test_safe_id_allows_only_ascii_word_characters_and_hyphens(self):
        self.assertEqual(require_safe_id("gate_01-v2", "gate_id"), "gate_01-v2")
        for value in ("", "gate/01", "gate 01", "门", "../gate"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "gate_id"):
                    require_safe_id(value, "gate_id")

    def test_append_event_writes_one_json_line_and_flushes_stream(self):
        path = append_event(self.job, {"event": "checkpoint_written", "stage_id": "01_research"})

        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), {"event": "checkpoint_written", "stage_id": "01_research"})

    def test_record_error_preserves_stdout_and_stderr(self):
        path = record_error(
            self.job,
            self.error(),
            stdout="partial output\n",
            stderr="failure details\n",
        )

        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["exit_code"], 1)
        self.assertEqual((self.job / "state/errors/attempt_001.stdout.log").read_text(encoding="utf-8"), "partial output\n")
        self.assertEqual((self.job / "state/errors/attempt_001.stderr.log").read_text(encoding="utf-8"), "failure details\n")

    def test_write_checkpoint_retries_after_current_publish_failure(self):
        write_checkpoint(self.job, self.checkpoint())
        with patch("tiktok_remix.state.atomic_write_json", side_effect=lambda path, payload: (_ for _ in ()).throw(OSError("disk full")) if path.name == "01_research.json" else __import__("tiktok_remix.io", fromlist=["atomic_write_json"]).atomic_write_json(path, payload)):
            with self.assertRaises(OSError):
                write_checkpoint(self.job, self.checkpoint(2, "stale"))

        write_checkpoint(self.job, self.checkpoint(2, "stale"))
        self.assertEqual(read_checkpoint(self.job, "01_research")["revision"], 2)

    def test_record_error_rejects_duplicate_id_without_overwriting_evidence(self):
        record_error(self.job, self.error(), stdout="first", stderr="first")
        with self.assertRaisesRegex(FileExistsError, "attempt_001"):
            record_error(self.job, self.error(), stdout="second", stderr="second")
        self.assertEqual((self.job / "state/errors/attempt_001.stdout.log").read_text(encoding="utf-8"), "first")

    def test_record_error_rejects_noncanonical_or_escaping_evidence_paths(self):
        with self.assertRaisesRegex(ValueError, "stdout_path"):
            record_error(self.job, self.error(stdout_path="../../claim.log"))
        outside = Path(self.temporary.name) / "outside.png"
        outside.write_text("x", encoding="utf-8")
        (self.job / "reviews").mkdir()
        (self.job / "reviews/escape.png").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "path escapes"):
            record_error(self.job, self.error(screenshot_paths=["reviews/escape.png"]))

    def test_record_error_publishes_logs_before_error_json(self):
        with patch("tiktok_remix.state.atomic_write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                record_error(self.job, self.error(), stdout="stdout", stderr="stderr")

        self.assertTrue((self.job / "state/errors/attempt_001.stdout.log").is_file())
        self.assertTrue((self.job / "state/errors/attempt_001.stderr.log").is_file())
        self.assertFalse((self.job / "state/errors/attempt_001.json").exists())

    def test_mark_stale_rejects_pending_checkpoint(self):
        write_checkpoint(self.job, self.checkpoint(status="pending"))
        with self.assertRaisesRegex(ValueError, "completed"):
            mark_stale(self.job, "01_research")

    def test_checkpoint_rejects_unknown_status(self):
        with self.assertRaisesRegex(ValueError, "status"):
            write_checkpoint(self.job, self.checkpoint(status="invented"))

    def test_checkpoint_inputs_must_be_a_list_of_objects(self):
        for value in (None, "brief", ["brief"]):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    write_checkpoint(self.job, self.checkpoint(inputs=value))

    def test_checkpoint_outputs_must_be_a_list_of_objects(self):
        for value in (None, "facts", ["facts"]):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    write_checkpoint(self.job, self.checkpoint(outputs=value))

    def test_approval_requires_exact_human_decider_shape(self):
        for revision, value in enumerate(({"type": "bot", "name": "user"}, {"type": "human", "name": ""}, {"type": "human", "name": "user", "extra": True}), 1):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "decided_by"):
                    write_approval(self.job, self.approval(revision, decided_by=value))

    def test_simulated_controller_requires_test_mode_and_exact_identity(self):
        actor = {"type": "simulated_test_controller", "name": "codex_e2e_test"}
        (self.job / "job.json").write_text(
            json.dumps({"test_mode": False}) + "\n", encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "test_mode=true"):
            write_approval(self.job, self.approval(
                decided_by=actor, comment="NON_PRODUCTION_SIMULATION",
            ))

        (self.job / "job.json").write_text(
            json.dumps({"test_mode": True}) + "\n", encoding="utf-8"
        )
        for revision, changes in enumerate((
            {"decided_by": {"type": "simulated_test_controller", "name": "other"}, "comment": "NON_PRODUCTION_SIMULATION"},
            {"decided_by": actor, "comment": "reviewed"},
        ), 1):
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(ValueError, "decided_by"):
                    write_approval(self.job, self.approval(revision, **changes))

        write_approval(self.job, self.approval(
            decided_by=actor, comment="NON_PRODUCTION_SIMULATION",
        ))
        self.assertEqual(read_approval(self.job, "gate_01")["decided_by"], actor)

    def test_approval_requires_exact_root_and_checkpoint_reference_keys(self):
        root_extra = self.approval()
        root_extra["extra"] = True
        reference_extra = self.approval()
        reference_extra["checkpoint_refs"][0]["extra"] = True
        for name, payload, message in (
            ("root_extra", root_extra, "approval"),
            ("reference_extra", reference_extra, "checkpoint_refs"),
        ):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, message):
                    write_approval(self.job, payload)

    def test_approval_requires_current_schema_and_timezone_aware_decision_time(self):
        cases = (
            ("schema", {"schema_version": "2.0.0"}, "schema_version"),
            ("none", {"decided_at": None}, "decided_at"),
            ("invalid", {"decided_at": "not-a-date"}, "decided_at"),
            ("naive", {"decided_at": "2026-08-03T00:02:00"}, "decided_at"),
        )
        for name, changes, message in cases:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, message):
                    write_approval(self.job, self.approval(**changes))

    def test_approval_constraints_are_a_list_of_strings(self):
        for value in ({"claim": "blocked"}, ["allowed", 1]):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "constraints"):
                    write_approval(self.job, self.approval(constraints=value))

    def test_error_requires_string_command_and_non_boolean_integer_exit_code(self):
        for number, changes in enumerate(({"command": "ffmpeg"}, {"command": ["ffmpeg", 1]}, {"exit_code": True}), 1):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    record_error(self.job, self.error(error_id=f"attempt_{number:03d}", **changes))


if __name__ == "__main__":
    unittest.main()
