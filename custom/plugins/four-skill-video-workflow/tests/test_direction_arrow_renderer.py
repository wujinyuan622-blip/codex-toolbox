import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image


ROOT = Path(__file__).parents[1]
RENDER = ROOT / "skills/tiktok-smart-remixer/assets/sticker-presets/annotation/direction-arrow/render.py"


class DirectionArrowRendererTests(unittest.TestCase):
    def test_renderer_outputs_transparent_down_arrow_cycle(self):
        self.assertTrue(RENDER.is_file(), RENDER)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "output"
            frames = Path(temporary) / "frames"
            subprocess.run([sys.executable, str(RENDER), str(output), str(frames)], check=True)
            generated = sorted(frames.glob("frame_*.png"))
            self.assertEqual(len(generated), 30)
            for name in ("arrow.png", "sticker.png"):
                with Image.open(output / name) as image:
                    self.assertEqual(image.size, (420, 560))
                    self.assertEqual(image.mode, "RGBA")
                    self.assertEqual(image.getchannel("A").getextrema(), (0, 255))


if __name__ == "__main__":
    unittest.main()
