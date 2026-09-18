import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter


SIZE = 600
FPS = 30
FRAMES = 33
RESAMPLE = Image.Resampling.LANCZOS


def _triangle_layer():
    scale = 4
    size = SIZE * scale
    points = [(300 * scale, 42 * scale), (558 * scale, 520 * scale), (42 * scale, 520 * scale)]

    mask = Image.new("L", (size, size))
    ImageDraw.Draw(mask).polygon(points, fill=255)

    shadow_mask = mask.filter(ImageFilter.GaussianBlur(11 * scale))
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    shadow.putalpha(shadow_mask.point(lambda value: round(value * 0.50)))

    layer = Image.new("RGBA", (size, size))
    layer.alpha_composite(shadow, (8 * scale, 13 * scale))
    draw = ImageDraw.Draw(layer)
    draw.polygon(points, fill=(255, 255, 255, 255))

    black = [(300 * scale, 63 * scale), (536 * scale, 500 * scale), (64 * scale, 500 * scale)]
    yellow = [(300 * scale, 82 * scale), (516 * scale, 484 * scale), (84 * scale, 484 * scale)]
    draw.polygon(black, fill=(24, 22, 18, 255))
    draw.polygon(yellow, fill=(255, 205, 23, 255))

    draw.polygon(
        [(300 * scale, 102 * scale), (477 * scale, 448 * scale), (123 * scale, 448 * scale)],
        fill=(255, 220, 42, 255),
    )
    draw.rounded_rectangle(
        (276 * scale, 190 * scale, 324 * scale, 355 * scale),
        radius=23 * scale,
        fill=(18, 18, 18, 255),
    )
    draw.ellipse(
        (274 * scale, 382 * scale, 326 * scale, 434 * scale),
        fill=(18, 18, 18, 255),
    )
    draw.line(
        (167 * scale, 409 * scale, 433 * scale, 409 * scale),
        fill=(255, 238, 98, 145),
        width=5 * scale,
    )
    return layer.resize((SIZE, SIZE), RESAMPLE)


def _flash_layer(alpha=255):
    layer = Image.new("RGBA", (SIZE, SIZE))
    draw = ImageDraw.Draw(layer)
    red = (255, 35, 45, alpha)
    rays = [
        [(47, 123), (127, 157), (75, 184)],
        [(553, 123), (525, 184), (473, 157)],
        [(8, 303), (100, 288), (100, 330)],
        [(592, 303), (500, 330), (500, 288)],
    ]
    for ray in rays:
        draw.polygon(ray, fill=red)
    glow = Image.new("L", (SIZE, SIZE))
    ImageDraw.Draw(glow).ellipse((67, 50, 533, 540), fill=alpha)
    glow = glow.filter(ImageFilter.GaussianBlur(42))
    glow = glow.point(lambda value: round(value * 0.28))
    halo = Image.new("RGBA", (SIZE, SIZE), (255, 24, 36, 0))
    halo.putalpha(glow)
    halo.alpha_composite(layer)
    return halo


BASE = _triangle_layer()


def _ease_out_back(value):
    c1 = 1.70158
    c3 = c1 + 1
    return 1 + c3 * (value - 1) ** 3 + c1 * (value - 1) ** 2


def render_frame(t):
    if t < 0.30:
        progress = _ease_out_back(t / 0.30)
        scale = 0.34 + 0.76 * progress
    elif t < 0.43:
        scale = 1.10 - 0.10 * ((t - 0.30) / 0.13)
    else:
        scale = 1.0

    shake = [0, -11, 10, -7, 5, -2, 0]
    if 0.40 <= t < 0.63:
        index = min(len(shake) - 1, int((t - 0.40) * FPS))
        rotation = shake[index]
        offset_x = round(rotation * 0.7)
    else:
        rotation = 0
        offset_x = 0

    image = BASE.copy()
    if 0.46 <= t <= 0.66:
        flash_alpha = round(255 * math.sin(math.pi * (t - 0.46) / 0.20))
        image.alpha_composite(_flash_layer(flash_alpha))

    resized = image.resize((round(SIZE * scale), round(SIZE * scale)), RESAMPLE)
    if rotation:
        resized = resized.rotate(rotation, resample=Image.Resampling.BICUBIC, expand=True)
    frame = Image.new("RGBA", (SIZE, SIZE))
    frame.alpha_composite(
        resized,
        ((SIZE - resized.width) // 2 + offset_x, (SIZE - resized.height) // 2),
    )
    if t < 0.08:
        opacity = t / 0.08
        frame.putalpha(frame.getchannel("A").point(lambda value: round(value * opacity)))
    return frame


def main():
    output = Path(sys.argv[1])
    frames_dir = Path(sys.argv[2])
    output.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    BASE.save(output / "warning-triangle.png")
    _flash_layer().save(output / "red-alert-flash.png")
    render_frame(0.83).save(output / "sticker.png")
    frames = []
    for index in range(FRAMES):
        frame = render_frame(index / FPS)
        frame.save(frames_dir / f"frame_{index:03d}.png")
        frames.append(frame)

    assert frames[0].getchannel("A").getextrema() == (0, 0)
    assert frames[17].getchannel("A").getextrema()[1] == 255
    assert frames[-1].getchannel("A").getbbox()
    assert frames[-1].getchannel("A").getextrema() == (0, 255)


if __name__ == "__main__":
    main()
