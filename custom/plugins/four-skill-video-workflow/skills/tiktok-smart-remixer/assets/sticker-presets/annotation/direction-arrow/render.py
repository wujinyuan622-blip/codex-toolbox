import math
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter


SIZE = (420, 560)
FRAMES = 30


def arrow_layer(gloss_x=None):
    mask = Image.new("L", SIZE)
    draw = ImageDraw.Draw(mask)
    draw.polygon(
        [(139, 55), (281, 55), (281, 294), (371, 294),
         (210, 510), (49, 294), (139, 294)],
        fill=255,
    )
    mask = mask.filter(ImageFilter.GaussianBlur(0.5))

    layer = Image.new("RGBA", SIZE)
    shadow = Image.new("RGBA", SIZE, (0, 0, 0, 100))
    shadow.putalpha(mask.filter(ImageFilter.GaussianBlur(11)).point(lambda value: round(value * 0.4)))
    layer.alpha_composite(shadow, (7, 10))

    outline = Image.new("RGBA", SIZE, (255, 255, 255, 255))
    outline.putalpha(mask.filter(ImageFilter.MaxFilter(17)))
    layer.alpha_composite(outline)

    gradient = Image.new("RGBA", SIZE)
    gradient_draw = ImageDraw.Draw(gradient)
    for y in range(SIZE[1]):
        ratio = y / (SIZE[1] - 1)
        gradient_draw.line(
            (0, y, SIZE[0], y),
            fill=(255, round(48 - 18 * ratio), round(48 - 30 * ratio), 255),
        )
    gradient.putalpha(mask)
    layer.alpha_composite(gradient)

    detail = Image.new("RGBA", SIZE)
    detail_draw = ImageDraw.Draw(detail)
    detail_draw.line((166, 85, 166, 290), fill=(255, 170, 170, 150), width=14)
    detail_draw.line((86, 316, 210, 482), fill=(150, 0, 0, 70), width=7)
    detail.putalpha(ImageChops.multiply(detail.getchannel("A"), mask))
    layer.alpha_composite(detail)

    if gloss_x is not None:
        gloss = Image.new("RGBA", SIZE)
        ImageDraw.Draw(gloss).polygon(
            [(gloss_x - 55, 30), (gloss_x + 20, 30),
             (gloss_x - 90, 530), (gloss_x - 165, 530)],
            fill=(255, 245, 210, 105),
        )
        gloss.putalpha(ImageChops.multiply(gloss.getchannel("A"), mask))
        layer.alpha_composite(gloss)
    return layer


def shifted_frame(layer, progress):
    offset = round(18 * math.sin(math.pi * progress) ** 2)
    scale = 1 + 0.025 * math.sin(math.pi * progress) ** 2
    resized = layer.resize(
        (round(SIZE[0] * scale), round(SIZE[1] * scale)),
        Image.Resampling.LANCZOS,
    )
    frame = Image.new("RGBA", SIZE)
    frame.alpha_composite(resized, ((SIZE[0] - resized.width) // 2, (SIZE[1] - resized.height) // 2 + offset))
    return frame


def main():
    output = Path(sys.argv[1])
    frames_dir = Path(sys.argv[2])
    output.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)
    arrow_layer().save(output / "arrow.png")
    arrow_layer(270).save(output / "sticker.png")

    frames = []
    for index in range(FRAMES):
        progress = index / (FRAMES - 1)
        gloss_x = round(-50 + 560 * progress) if 0.18 <= progress <= 0.68 else None
        frame = shifted_frame(arrow_layer(gloss_x), progress)
        frames.append(frame)
        frame.save(frames_dir / f"frame_{index:03d}.png")
    assert len(frames) == FRAMES
    assert frames[0].getchannel("A").getextrema() == (0, 255)
    assert frames[-1].getchannel("A").getextrema() == (0, 255)


if __name__ == "__main__":
    main()
