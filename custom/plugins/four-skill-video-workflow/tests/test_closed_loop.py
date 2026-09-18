import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class TieredTestReportTests(unittest.TestCase):
    def test_runner_records_real_command_failure_in_code_tests_report(self):
        from tiktok_remix.testing import run_test_command

        with tempfile.TemporaryDirectory() as temp_dir:
            report_path = Path(temp_dir) / "test-report.json"
            report = run_test_command(
                "smoke",
                [sys.executable, "-c", "import sys; print('Ran 3 tests'); print('boom', file=sys.stderr); sys.exit(2)"],
                report_path,
            )

            self.assertEqual(report["level"], "smoke")
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["code_tests"]["exit_code"], 2)
            self.assertEqual(report["code_tests"]["test_count"], 3)
            self.assertEqual(report["code_tests"]["stderr"], "boom\n")
            self.assertEqual(json.loads(report_path.read_text(encoding="utf-8")), report)
            self.assertEqual(report["real_media"]["status"], "unverified")
            self.assertIn("code_tests: failed", report_path.with_suffix(".md").read_text(encoding="utf-8"))

    def test_runner_groups_known_remixer_failure_without_calling_it_task_failure(self):
        from tiktok_remix.testing import run_test_command

        with tempfile.TemporaryDirectory() as temp_dir:
            report = run_test_command(
                "full",
                [sys.executable, "-c", "import sys; print('test_resume_retries_only_failed_version_then_is_idempotent'); sys.exit(1)"],
                Path(temp_dir) / "test-report.json",
            )

            self.assertEqual(report["status"], "blocked_known_failure")
            self.assertEqual(report["known_failures"][0]["group"], "remixer_fixture_fingerprint")
            self.assertEqual(report["task_status"], "not_passed")

    def test_level_command_contract_has_smoke_focused_and_full(self):
        from tiktok_remix.testing import test_command

        self.assertEqual(test_command("smoke")[:3], [sys.executable, "-m", "unittest"])
        self.assertIn("tests.test_framework", test_command("smoke"))
        self.assertIn("tests.test_capcut_ui", test_command("focused"))
        self.assertEqual(test_command("full")[-3:], ["discover", "-s", "tests"])

    def test_cli_writes_a_single_smoke_report(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            report_path = Path(temp_dir) / "test-report.json"
            result = subprocess.run(
                [
                    sys.executable, "-m", "tiktok_remix", "verify", "--level", "smoke",
                    "--report", str(report_path),
                ],
                check=False, capture_output=True, text=True,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(report_path.read_text(encoding="utf-8"))["level"], "smoke")


if __name__ == "__main__":
    unittest.main()
