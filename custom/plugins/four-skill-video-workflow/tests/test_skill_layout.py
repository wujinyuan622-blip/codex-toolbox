import re
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
SKILLS = (
    "tiktok-material-standardizer",
    "tiktok-script-builder",
    "tiktok-audio-builder",
    "tiktok-smart-remixer",
)


class SkillLayoutTests(unittest.TestCase):
    def test_each_skill_declares_existing_test_ownership(self):
        for skill in SKILLS:
            with self.subTest(skill=skill):
                implementation = ROOT / "skills" / skill / "implementation.md"
                text = implementation.read_text(encoding="utf-8")

                self.assertIn("## 测试归属", text)
                section = text.split("## 测试归属", 1)[1].split("\n## ", 1)[0]
                self.assertIn("Focused tests", section)
                paths = sorted(set(re.findall(r"`(tests/[^`]+)`", section)))
                self.assertTrue(paths)
                for relative_path in paths:
                    self.assertTrue((ROOT / relative_path).is_file(), relative_path)


if __name__ == "__main__":
    unittest.main()
