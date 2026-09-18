import math
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter


CANVAS = (760, 220)
FPS = 30
FRAMES = 36
DRAW_SECONDS = 0.9
SCALE = 4
POINTS = [(54, 126), (148, 119), (252, 127), (360, 116), (470, 123), (588, 111), (700, 119)]


def _line_mask(points, width):
    mask = Image.new("L", (CANVAS[0] * SCALE, CANVAS[1] * SCALE))
    draw = ImageDraw.Draw(mask)
    scaled = [(x * SCALE, y * SCALE) for x, y in points]
    draw.line(scaled, fill=255, width=width * SCALE, joint="curve")
    radius = width * SCALE // 2
    for x, y in (scaled[0], scaled[-1]):
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=255)
    return mask.resize(CANVAS, Image.Resampling.LANCZOS)


def _base():
    layer = Image.new("RGBA", CANVAS)
    shadow_mask = _line_mask([(x + 7, y + 9) for x, y in POINTS], 34).filter(ImageFilter.GaussianBlur(3))
    shadow = Image.new("RGBA", CANVAS, (224, 54, 18, 0))
    shadow.putalpha(shadow_mask.point(lambda value: round(value * 0.78)))
    layer.alpha_composite(shadow)

    orange_mask = _line_mask(POINTS, 31)
    orange = Image.new("RGBA", CANVAS, (255, 91, 18, 0))
    orange.putalpha(orange_mask)
    layer.alpha_composite(orange)

    yellow_mask = _line_mask([(x, y - 3 if index % 2 else y) for index, (x, y) in enumerate(POINTS)], 21)
    yellow = Image.new("RGBA", CANVAS, (255, 226, 38, 0))
    yellow.putalpha(yellow_mask)
    layer.alpha_composite(yellow)

    highlight_mask = _line_mask([(x, y - 7) for x, y in POINTS], 5)
    highlight = Image.new("RGBA", CANVAS, (255, 249, 158, 0))
    highlight.putalpha(highlight_mask.point(lambda value: round(value * 0.72)))
    layer.alpha_composite(highlight)
    return layer


BASE = _base()


def _sparkle(alpha=255):
    layer = Image.new("RGBA", CANVAS)
    draw = ImageDraw.Draw(layer)
    x, y = POINTS[-1][0] + 19, POINTS[-1][1] - 20
    draw.polygon(
        [(x, y - 25), (x + 6, y - 6), (x + 27, y), (x + 6, y + 6),
         (x, y + 25), (x - 6, y + 6), (x - 27, y), (x - 6, y - 6)],
        fill=(255, 248, 171, alpha),
    )
    draw.polygon(
        [(x + 27, y - 26), (x + 31, y - 14), (x + 43, y - 10), (x + 31, y - 6),
         (x + 27, y + 6), (x + 23, y - 6), (x + 11, y - 10), (x + 23, y - 14)],
        fill=(255, 109, 28, round(alpha * 0.86)),
    )
    return layer.filter(ImageFilter.GaussianBlur(0.35))


def _ease_out_cubic(value):
    return 1 - (1 - value) ** 3


def render_frame(t):
    progress = _ease_out_cubic(min(1, t / DRAW_SECONDS))
    edge = round(30 + (CANVAS[0] - 50) * progress)
    reveal = Image.new("L", CANVAS)
    ImageDraw.Draw(reveal).rectangle((0, 0, edge, CANVAS[1]), fill=255)
    frame = BASE.copy()
    frame.putalpha(ImageChops.multiply(frame.getchannel("A"), reveal))

    if 0.78 <= t <= 1.08:
        sparkle_progress = (t - 0.78) / 0.30
        frame.alpha_composite(_sparkle(round(255 * math.sin(math.pi * sparkle_progress))))
    return frame


def main():
    output_dir = Path(sys.argv[1])
    frames_dir = Path(sys.argv[2])
    output_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    BASE.save(output_dir / "underline.png")
    _sparkle().save(output_dir / "sparkle.png")
    render_frame(0.93).save(output_dir / "sticker.png")
    for index in range(FRAMES):
        render_frame(index / FPS).save(frames_dir / f"frame_{index:03d}.png")

    first = Image.open(frames_dir / "frame_000.png").getchannel("A")
    drawn = Image.open(frames_dir / "frame_027.png").getchannel("A")
    last = Image.open(frames_dir / "frame_035.png").getchannel("A")
    assert first.getbbox() is None
    assert drawn.getbbox() and drawn.getbbox()[2] > 690
    assert last.getbbox() == BASE.getchannel("A").getbbox()
    assert last.getextrema() == (0, 255)


if __name__ == "__main__":
    main()
