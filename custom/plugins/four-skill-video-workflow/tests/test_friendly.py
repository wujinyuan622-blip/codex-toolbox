import tempfile
import unittest
from pathlib import Path
import subprocess
import sys

from tiktok_remix.friendly import gate0_intake, progress_view, write_review_pages


class FriendlyWorkflowTests(unittest.TestCase):
    def test_gate0_intake_counts_inputs_without_creating_a_job(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            videos = root / "videos"
            images = root / "images"
            videos.mkdir()
            images.mkdir()
            (videos / "one.mp4").write_bytes(b"video")
            (videos / "ignore.txt").write_text("note", encoding="utf-8")
            (images / "front.jpg").write_bytes(b"image")
            (images / "label.png").write_bytes(b"image")

            result = gate0_intake(videos, images)

            self.assertEqual(result["inputs"], {"videos": 1, "product_images": 2})
            self.assertEqual(
                result["defaults"],
                {"platform": "TikTok", "aspect_ratio": "9:16", "duration_seconds": 30, "count": 1,
                 "music_mode": "licensed_bgm"},
            )
            self.assertEqual(result["missing"], ["output_language", "commercial_authorization"])
            self.assertFalse((root / "jobs").exists())
            self.assertIn("批准 Gate 0，选择 Skill 1 方案 A/B/C", result["review_markdown"])
            self.assertIn("已授权 BGM", result["review_markdown"])

    def test_progress_view_maps_public_gate_to_skill_and_remaining_work(self):
        result = progress_view({"status": "awaiting_approval", "gate_id": "gate_03"})

        self.assertEqual(result["current"], "Skill 2 / Gate 3")
        self.assertEqual(result["completed_gates"], ["Gate 0", "Gate 1", "Gate 2"])
        self.assertEqual(result["next"], "审核并批准 Gate 3")
        self.assertEqual(result["remaining_gate_count"], 4)
        self.assertEqual(result["progress_percent"], 43)
        self.assertEqual(result["progress_bar"], "███░░░░ 43%")
        self.assertEqual(result["current_page"], "内容方案")
        self.assertEqual(result["remaining_page_count"], 3)
        self.assertEqual(result["public_progress_bar"], "█░░░ 25%")

    def test_progress_view_marks_all_gates_complete(self):
        result = progress_view({"status": "workflow_completed", "gate_id": None})

        self.assertEqual(result["current"], "已完成")
        self.assertEqual(result["remaining_gate_count"], 0)
        self.assertEqual(result["progress_percent"], 100)
        self.assertEqual(result["current_page"], "已完成")
        self.assertEqual(result["remaining_page_count"], 0)

    def test_writes_four_stable_friendly_review_pages(self):
        with tempfile.TemporaryDirectory() as temporary:
            job = Path(temporary)
            (job / "reviews/gate_03").mkdir(parents=True)
            (job / "reviews/gate_03/index.html").write_text("approved script", encoding="utf-8")

            result = write_review_pages(job)

            self.assertEqual(result["page_count"], 4)
            self.assertEqual(
                [Path(path).parent.name for path in result["pages"]],
                ["01-input", "02-content", "03-audio-rough", "04-delivery"],
            )
            content = (job / "reviews/friendly/02-content/index.html").read_text(encoding="utf-8")
            self.assertIn("内容方案", content)
            self.assertIn("Content Lock", content)
            self.assertIn("../../gate_03/index.html", content)
            self.assertNotIn("<script", content)

    def test_review_pages_do_not_create_a_missing_job(self):
        with tempfile.TemporaryDirectory() as temporary:
            missing = Path(temporary) / "missing-job"

            with self.assertRaisesRegex(ValueError, "Job 目录不存在"):
                write_review_pages(missing)
            self.assertFalse(missing.exists())

    def test_cli_prints_gate0_review_without_technical_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            videos = root / "videos"
            images = root / "images"
            videos.mkdir()
            images.mkdir()
            (videos / "one.mp4").write_bytes(b"video")
            (images / "front.jpg").write_bytes(b"image")

            process = subprocess.run(
                [sys.executable, "-m", "tiktok_remix", "friendly", "gate0", str(videos), str(images)],
                cwd=Path(__file__).resolve().parents[1],
                text=True,
                capture_output=True,
            )

            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertIn("| 正式输入 | 1 个视频、1 张产品图 |", process.stdout)
            self.assertIn("批准 Gate 0，选择 Skill 1 方案 A/B/C", process.stdout)
            self.assertNotIn("sha256", process.stdout.lower())

    def test_cli_writes_four_review_pages(self):
        with tempfile.TemporaryDirectory() as temporary:
            process = subprocess.run(
                [sys.executable, "-m", "tiktok_remix", "friendly", "reviews", temporary],
                cwd=Path(__file__).resolve().parents[1],
                text=True,
                capture_output=True,
            )

            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertIn('"page_count": 4', process.stdout)
            self.assertTrue(Path(temporary, "reviews/friendly/04-delivery/index.html").is_file())


if __name__ == "__main__":
    unittest.main()
