import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter


SIZE = (680, 520)
FPS = 30
FRAMES = 33
RESAMPLE = Image.Resampling.LANCZOS


def _ring_points():
    points = []
    for index in range(97):
        angle = math.radians(145 + 360 * index / 96)
        wobble = 1 + 0.025 * math.sin(angle * 5 + 0.7) + 0.012 * math.sin(angle * 9)
        x = 340 + 268 * wobble * math.cos(angle)
        y = 268 + 164 * wobble * math.sin(angle)
        points.append((round(x), round(y)))
    points.extend([(117, 373), (91, 391), (128, 383)])
    return points


POINTS = _ring_points()


def _stroke(points, width, color, blur=0):
    scale = 4
    layer = Image.new("RGBA", (SIZE[0] * scale, SIZE[1] * scale))
    draw = ImageDraw.Draw(layer)
    scaled = [(x * scale, y * scale) for x, y in points]
    if len(scaled) >= 2:
        draw.line(scaled, fill=color, width=width * scale, joint="curve")
        radius = width * scale // 2
        for x, y in (scaled[0], scaled[-1]):
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color)
    if blur:
        layer = layer.filter(ImageFilter.GaussianBlur(blur * scale))
    return layer.resize(SIZE, RESAMPLE)


def ring_layer(progress=1.0):
    count = max(2, round((len(POINTS) - 1) * max(0, min(1, progress))) + 1)
    points = POINTS[:count]
    layer = Image.new("RGBA", SIZE)
    shadow = _stroke([(x + 7, y + 9) for x, y in points], 36, (45, 8, 13, 105), 3)
    white = _stroke(points, 34, (255, 255, 255, 255))
    red = _stroke(points, 19, (244, 35, 58, 255))
    layer.alpha_composite(shadow)
    layer.alpha_composite(white)
    layer.alpha_composite(red)
    return layer


def sparkle_layer(alpha=255):
    layer = Image.new("RGBA", SIZE)
    draw = ImageDraw.Draw(layer)
    for x, y, radius in ((575, 91, 29), (616, 133, 16)):
        fill = (255, 255, 255, alpha)
        draw.polygon(
            [
                (x, y - radius),
                (x + radius // 4, y - radius // 4),
                (x + radius, y),
                (x + radius // 4, y + radius // 4),
                (x, y + radius),
                (x - radius // 4, y + radius // 4),
                (x - radius, y),
                (x - radius // 4, y - radius // 4),
            ],
            fill=fill,
        )
    return layer


def _scale_center(image, scale):
    resized = image.resize(
        (round(SIZE[0] * scale), round(SIZE[1] * scale)),
        RESAMPLE,
    )
    frame = Image.new("RGBA", SIZE)
    frame.alpha_composite(
        resized,
        ((SIZE[0] - resized.width) // 2, (SIZE[1] - resized.height) // 2),
    )
    return frame


def render_frame(index):
    t = index / FPS
    draw_progress = min(1, t / 0.90)
    draw_progress = 1 - (1 - draw_progress) ** 2
    ring = ring_layer(draw_progress)
    if t >= 0.88:
        bounce_progress = min(1, (t - 0.88) / 0.20)
        scale = 1 + 0.035 * math.sin(math.pi * bounce_progress)
        ring = _scale_center(ring, scale)
    if 0.87 <= t <= 1.07:
        sparkle_progress = (t - 0.87) / 0.20
        ring.alpha_composite(sparkle_layer(round(255 * math.sin(math.pi * sparkle_progress))))
    return ring


def main():
    output_dir = Path(sys.argv[1])
    frames_dir = Path(sys.argv[2])
    output_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    ring_layer().save(output_dir / "focus-ring.png")
    sparkle_layer().save(output_dir / "sparkle.png")
    render_frame(29).save(output_dir / "sticker.png")
    for index in range(FRAMES):
        render_frame(index).save(frames_dir / f"frame_{index:03d}.png")

    first = Image.open(frames_dir / "frame_000.png")
    middle = Image.open(frames_dir / "frame_015.png")
    last = Image.open(frames_dir / "frame_032.png")
    assert first.mode == middle.mode == last.mode == "RGBA"
    assert first.getchannel("A").getbbox()
    assert middle.getchannel("A").getbbox()
    assert last.getchannel("A").getextrema() == (0, 255)
    assert len(list(frames_dir.glob("frame_*.png"))) == FRAMES


if __name__ == "__main__":
    main()
