import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


SIZE = 520
FRAMES = 36
RESAMPLE = Image.Resampling.LANCZOS


def _line_mask(points, width):
    scale = 4
    mask = Image.new("L", (SIZE * scale, SIZE * scale))
    draw = ImageDraw.Draw(mask)
    scaled = [(x * scale, y * scale) for x, y in points]
    draw.line(scaled, fill=255, width=width * scale, joint="curve")
    radius = width * scale // 2
    for x, y in scaled:
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=255)
    return mask.resize((SIZE, SIZE), RESAMPLE)


def _base_layers():
    points = [(105, 275), (215, 380), (410, 145)]
    shadow_mask = _line_mask([(x + 14, y + 17) for x, y in points], 142).filter(
        ImageFilter.GaussianBlur(7)
    )
    outline_mask = _line_mask(points, 132)
    inner_mask = _line_mask(points, 88)

    shadow = Image.new("RGBA", (SIZE, SIZE), (12, 22, 18, 0))
    shadow.putalpha(shadow_mask.point(lambda value: int(value * 0.48)))
    outline = Image.new("RGBA", (SIZE, SIZE), (255, 255, 255, 0))
    outline.putalpha(outline_mask)

    y = np.linspace(0, 1, SIZE)[:, None]
    top = np.array([92, 239, 94], dtype=float)
    bottom = np.array([0, 158, 72], dtype=float)
    rgb = (top[None, None, :] * (1 - y[:, :, None]) + bottom[None, None, :] * y[:, :, None])
    rgb = np.repeat(rgb, SIZE, axis=1).astype(np.uint8)
    alpha = np.asarray(inner_mask, dtype=np.uint8)[:, :, None]
    green = Image.fromarray(np.concatenate([rgb, alpha], axis=2), "RGBA")

    base = Image.new("RGBA", (SIZE, SIZE))
    base.alpha_composite(shadow)
    base.alpha_composite(outline)
    base.alpha_composite(green)
    return base, inner_mask


BASE, INNER_MASK = _base_layers()


def _gloss(progress):
    center = -170 + progress * 860
    band = Image.new("L", (SIZE, SIZE))
    draw = ImageDraw.Draw(band)
    draw.polygon([
        (center - 70, SIZE), (center + 15, SIZE),
        (center + 210, 0), (center + 125, 0),
    ], fill=190)
    band = band.filter(ImageFilter.GaussianBlur(18))
    band = Image.fromarray(np.minimum(np.asarray(band), np.asarray(INNER_MASK)).astype(np.uint8))
    gloss = Image.new("RGBA", (SIZE, SIZE), (255, 255, 255, 0))
    gloss.putalpha(band)
    return gloss


def _ease_out_back(value):
    c1 = 1.70158
    c3 = c1 + 1
    return 1 + c3 * (value - 1) ** 3 + c1 * (value - 1) ** 2


def render_frame(t):
    if t < 0.18:
        entered = _ease_out_back(t / 0.18)
        scale = 0.32 + 0.76 * entered
        rotation = -10 * (1 - min(1, t / 0.18))
    elif t < 0.28:
        progress = (t - 0.18) / 0.10
        scale = 1.08 - 0.08 * progress
        rotation = 0
    else:
        scale = 1 + (0.025 * math.sin((t - 0.28) / 0.37 * math.pi) if t < 0.65 else 0)
        rotation = 0

    frame = BASE.copy()
    if 0.23 <= t <= 0.57:
        frame.alpha_composite(_gloss((t - 0.23) / 0.34))

    scaled_size = max(1, round(SIZE * scale))
    frame = frame.resize((scaled_size, scaled_size), RESAMPLE)
    if rotation:
        frame = frame.rotate(rotation, resample=Image.Resampling.BICUBIC, expand=True)
    canvas = Image.new("RGBA", (SIZE, SIZE))
    canvas.alpha_composite(frame, ((SIZE - frame.width) // 2, (SIZE - frame.height) // 2))

    opacity = 1.0
    if t < 0.05:
        opacity = t / 0.05
    elif t > 0.85:
        opacity = max(0, (1 - t) / 0.15)
    if opacity < 1:
        canvas.putalpha(canvas.getchannel("A").point(lambda value: round(value * opacity)))
    return canvas


def _save_cropped(image, path):
    box = image.getchannel("A").getbbox()
    if not box:
        raise ValueError(f"empty image: {path}")
    image.crop(box).save(path)
    return box


def main():
    output_dir = Path(sys.argv[1])
    frames_dir = Path(sys.argv[2])
    output_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    check_box = _save_cropped(BASE, output_dir / "checkmark.png")
    gloss = _gloss(0.5)
    gloss_box = _save_cropped(gloss, output_dir / "gloss.png")
    sticker = render_frame(0.47)
    sticker_box = _save_cropped(sticker, output_dir / "sticker.png")
    for index in range(FRAMES):
        render_frame(index / (FRAMES - 1)).save(frames_dir / f"frame_{index:03d}.png")

    first = Image.open(frames_dir / "frame_000.png").getchannel("A")
    middle = Image.open(frames_dir / "frame_017.png").getchannel("A")
    last = Image.open(frames_dir / "frame_035.png").getchannel("A")
    assert first.getextrema()[1] == 0
    assert middle.getbbox() and middle.getextrema()[1] == 255
    assert last.getextrema()[1] == 0
    print({"checkmark": check_box, "gloss": gloss_box, "sticker": sticker_box})


if __name__ == "__main__":
    main()
