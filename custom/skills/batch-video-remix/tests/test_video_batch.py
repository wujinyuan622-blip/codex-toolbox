from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path


SCRIPT = Path(__file__).parents[1] / "scripts" / "video_batch.py"
SPEC = importlib.util.spec_from_file_location("video_batch", SCRIPT)
assert SPEC and SPEC.loader
video_batch = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = video_batch
SPEC.loader.exec_module(video_batch)


class VideoBatchTests(unittest.TestCase):
    def test_natural_key_sorts_numbered_names(self) -> None:
        values = ["片段10.mp4", "片段2.mp4", "片段1.mp4"]
        self.assertEqual(
            sorted(values, key=video_batch.natural_key),
            ["片段1.mp4", "片段2.mp4", "片段10.mp4"],
        )

    def test_stable_seed_is_reproducible(self) -> None:
        audio = Path("音频01.mp3")
        hook = Path("开头01.mp4")
        self.assertEqual(
            video_batch.stable_seed(42, audio, hook),
            video_batch.stable_seed(42, audio, hook),
        )

    def test_safe_name_removes_path_punctuation(self) -> None:
        self.assertEqual(video_batch.safe_name("新品 / 开头:01"), "新品_开头_01")


if __name__ == "__main__":
    unittest.main()
