import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw


CANVAS = (520, 620)
FPS = 30
HAND_POS = (150, 70)
CONTACT = (198, 462)


def ring_layer(progress):
    layer = Image.new("RGBA", CANVAS)
    if progress <= 0 or progress >= 1:
        return layer
    draw = ImageDraw.Draw(layer)
    radius = 18 + 68 * progress
    alpha = int(255 * (1 - progress) ** 0.7)
    for offset, color, width in ((0, (255, 255, 255, alpha), 10), (12, (255, 79, 104, alpha), 8)):
        r = radius + offset
        draw.ellipse((CONTACT[0] - r, CONTACT[1] - r, CONTACT[0] + r, CONTACT[1] + r), outline=color, width=width)
    return layer


def main():
    source = Image.open(sys.argv[1]).convert("RGBA")
    output = Path(sys.argv[2])
    frames_dir = Path(sys.argv[3])
    output.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    hand = source.resize((279, 355), Image.Resampling.LANCZOS)
    hand.save(output / "hand.png")
    peak_ring = ring_layer(0.28)
    peak_ring.save(output / "tap-ring.png")

    frames = []
    for index in range(FPS):
        t = index / (FPS - 1)
        press = math.sin(math.pi * t) ** 4
        y = HAND_POS[1] + round(24 * press)
        frame = Image.new("RGBA", CANVAS)
        frame.alpha_composite(hand, (HAND_POS[0], y))
        ring_progress = (t - 0.32) / 0.52
        frame.alpha_composite(ring_layer(ring_progress))
        frames.append(frame)
        frame.save(frames_dir / f"frame_{index:03d}.png")

    frames[12].save(output / "sticker.png")
    assert len(frames) == FPS
    assert frames[0].getchannel("A").getbbox() == frames[-1].getchannel("A").getbbox()
    assert frames[12].getchannel("A").getextrema() == (0, 255)


if __name__ == "__main__":
    main()
