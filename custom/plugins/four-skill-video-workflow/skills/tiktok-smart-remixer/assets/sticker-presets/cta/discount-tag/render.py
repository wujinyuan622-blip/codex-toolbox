import math
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter


SIZE = (680, 440)
FPS = 30
FRAMES = 36
TAG_BOX = (32, 45, 648, 395)


def _mask():
    scale = 2
    mask = Image.new("L", (SIZE[0] * scale, SIZE[1] * scale))
    draw = ImageDraw.Draw(mask)
    points = [(78, 82), (535, 54), (646, 220), (535, 386), (78, 358), (28, 220)]
    draw.polygon([(x * scale, y * scale) for x, y in points], fill=255)
    return mask.resize(SIZE, Image.Resampling.LANCZOS)


def _gradient(mask):
    gradient = Image.new("RGBA", SIZE)
    draw = ImageDraw.Draw(gradient)
    for x in range(SIZE[0]):
        ratio = x / (SIZE[0] - 1)
        color = (
            round(229 + 26 * ratio),
            round(31 + 54 * ratio),
            round(50 - 22 * ratio),
            255,
        )
        draw.line((x, 0, x, SIZE[1]), fill=color)
    gradient.putalpha(mask)
    return gradient


def _star(draw, center, radius, fill):
    x, y = center
    draw.polygon(
        [(x, y - radius), (x + radius // 3, y - radius // 3),
         (x + radius, y), (x + radius // 3, y + radius // 3),
         (x, y + radius), (x - radius // 3, y + radius // 3),
         (x - radius, y), (x - radius // 3, y - radius // 3)],
        fill=fill,
    )


def tag_layer(gloss_x=None, sparkle_alpha=0):
    mask = _mask()
    layer = Image.new("RGBA", SIZE)

    shadow_alpha = mask.filter(ImageFilter.GaussianBlur(13))
    shadow = Image.new("RGBA", SIZE, (0, 0, 0, 105))
    shadow.putalpha(shadow_alpha.point(lambda value: round(value * 0.42)))
    layer.alpha_composite(shadow, (7, 11))

    outline_alpha = mask.filter(ImageFilter.MaxFilter(19))
    outline = Image.new("RGBA", SIZE, (255, 255, 255, 255))
    outline.putalpha(outline_alpha)
    layer.alpha_composite(outline)
    layer.alpha_composite(_gradient(mask))

    detail = Image.new("RGBA", SIZE)
    draw = ImageDraw.Draw(detail)
    draw.line((84, 327, 545, 351), fill=(112, 0, 20, 100), width=5)
    draw.ellipse((67, 192, 123, 248), fill=(255, 255, 255, 245))
    draw.ellipse((78, 203, 112, 237), fill=(166, 21, 39, 255))
    layer.alpha_composite(detail)

    if gloss_x is not None:
        gloss = Image.new("RGBA", SIZE)
        ImageDraw.Draw(gloss).polygon(
            [(gloss_x - 95, 30), (gloss_x + 15, 30),
             (gloss_x - 130, 410), (gloss_x - 240, 410)],
            fill=(255, 246, 191, 120),
        )
        gloss.putalpha(ImageChops.multiply(gloss.getchannel("A"), mask))
        layer.alpha_composite(gloss)

    if sparkle_alpha:
        sparkles = Image.new("RGBA", SIZE)
        draw = ImageDraw.Draw(sparkles)
        _star(draw, (558, 103), 25, (255, 248, 191, sparkle_alpha))
        _star(draw, (604, 143), 14, (255, 255, 255, sparkle_alpha))
        layer.alpha_composite(sparkles)
    return layer


def _scale_center(image, scale, opacity):
    crop = image.crop(TAG_BOX)
    resized = crop.resize(
        (round(crop.width * scale), round(crop.height * scale)),
        Image.Resampling.LANCZOS,
    )
    resized.putalpha(resized.getchannel("A").point(lambda value: round(value * opacity)))
    frame = Image.new("RGBA", SIZE)
    frame.alpha_composite(resized, ((SIZE[0] - resized.width) // 2, (SIZE[1] - resized.height) // 2))
    return frame


def _motion(t):
    if t < 0.25:
        progress = 1 - (1 - t / 0.25) ** 3
        return 0.45 + 0.63 * progress, min(1, t / 0.12)
    if t < 0.45:
        progress = (t - 0.25) / 0.20
        return 1.08 - 0.10 * progress, 1
    if t < 0.58:
        progress = (t - 0.45) / 0.13
        return 0.98 + 0.02 * progress, 1
    return 1, 1


def main():
    output = Path(sys.argv[1])
    frames_dir = Path(sys.argv[2])
    output.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    tag_layer().save(output / "tag-background.png")
    tag_layer(500, 245).save(output / "sticker.png")

    frames = []
    for index in range(FRAMES):
        t = index / FPS
        scale, opacity = _motion(t)
        gloss_x = None
        sparkle_alpha = 0
        if 0.45 <= t <= 0.80:
            progress = (t - 0.45) / 0.35
            gloss_x = round(-80 + 900 * progress)
            sparkle_alpha = round(255 * math.sin(math.pi * progress))
        frame = _scale_center(tag_layer(gloss_x, sparkle_alpha), scale, opacity)
        frames.append(frame)
        frame.save(frames_dir / f"frame_{index:03d}.png")

    assert len(frames) == FRAMES
    assert frames[-1].getchannel("A").getextrema() == (0, 255)
    assert frames[-1].getchannel("A").getbbox()


if __name__ == "__main__":
    main()
