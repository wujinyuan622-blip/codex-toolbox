import glob
import sys
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


CANVAS = (700, 700)


def _dilate(mask, iterations=2):
    for _ in range(iterations):
        padded = np.pad(mask, 1, constant_values=False)
        mask = np.logical_or.reduce([
            padded[0:-2, 0:-2], padded[0:-2, 1:-1], padded[0:-2, 2:],
            padded[1:-1, 0:-2], padded[1:-1, 1:-1], padded[1:-1, 2:],
            padded[2:, 0:-2], padded[2:, 1:-1], padded[2:, 2:],
        ])
    return mask


def _keep_components(mask, min_area=350):
    seen = np.zeros_like(mask)
    selected = np.zeros_like(mask)
    for sy, sx in np.argwhere(mask):
        if seen[sy, sx]:
            continue
        seen[sy, sx] = True
        queue = deque([(sx, sy)])
        component = []
        while queue:
            x, y = queue.popleft()
            component.append((x, y))
            for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if (
                    0 <= nx < mask.shape[1] and 0 <= ny < mask.shape[0]
                    and mask[ny, nx] and not seen[ny, nx]
                ):
                    seen[ny, nx] = True
                    queue.append((nx, ny))
        if len(component) >= min_area:
            for x, y in component:
                selected[y, x] = True
    return selected


def _fill_holes(mask):
    outside = np.zeros_like(mask)
    queue = deque()
    for x in range(mask.shape[1]):
        for y in (0, mask.shape[0] - 1):
            if not mask[y, x] and not outside[y, x]:
                outside[y, x] = True
                queue.append((x, y))
    for y in range(mask.shape[0]):
        for x in (0, mask.shape[1] - 1):
            if not mask[y, x] and not outside[y, x]:
                outside[y, x] = True
                queue.append((x, y))
    while queue:
        x, y = queue.popleft()
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if (
                0 <= nx < mask.shape[1] and 0 <= ny < mask.shape[0]
                and not mask[ny, nx] and not outside[ny, nx]
            ):
                outside[ny, nx] = True
                queue.append((nx, ny))
    return ~outside


def _yellow_mask(rgb):
    return (
        (rgb[:, :, 0] > 165)
        & (rgb[:, :, 1] > 95)
        & (rgb[:, :, 2] < 145)
        & ((rgb[:, :, 0] - rgb[:, :, 2]) > 55)
    )


def _face_mask(yellow):
    face_points = np.argwhere(yellow[:120])
    x1, x2 = face_points[:, 1].min(), face_points[:, 1].max()
    y1 = face_points[:, 0].min()
    diameter = round((x2 - x1) * 1.05)
    ellipse = Image.new("1", (yellow.shape[1], yellow.shape[0]))
    ImageDraw.Draw(ellipse).ellipse((x1, y1, x2, y1 + diameter), fill=1)
    return np.asarray(ellipse, dtype=bool)


def _foreground_layer(image, box, min_area=350, fill_face=False):
    x1, y1, x2, y2 = box
    crop = image.crop(box).convert("RGBA")
    rgb = np.asarray(crop.convert("RGB"))
    yellow = _yellow_mask(rgb)
    mask = _fill_holes(_dilate(_keep_components(yellow, min_area), 4))
    if fill_face:
        mask |= _face_mask(yellow)
    alpha = Image.fromarray((mask * 255).astype(np.uint8)).filter(
        ImageFilter.GaussianBlur(0.65)
    )
    crop.putalpha(alpha)
    layer = Image.new("RGBA", CANVAS)
    layer.alpha_composite(crop, (x1, y1))
    return layer


def _crop_content(image):
    box = image.getchannel("A").getbbox()
    return image.crop(box) if box else image


def main():
    source_paths = sorted(glob.glob(str(Path(sys.argv[1]) / "*.png")))
    if len(source_paths) != 36:
        raise ValueError(f"expected 36 source frames, got {len(source_paths)}")
    output_dir = Path(sys.argv[2])
    frames_dir = Path(sys.argv[3])
    output_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)
    sources = [Image.open(path).convert("RGBA") for path in source_paths]

    frames = [
        _foreground_layer(source, (20, 130, 540, 600), fill_face=True)
        for source in sources
    ]
    assert all(
        (box := frame.getchannel("A").getbbox())
        and box[2] - box[0] > 350
        and box[3] - box[1] > 300
        for frame in frames
    )

    frames[0].save(output_dir / "sticker.png")
    for index, frame in enumerate(frames):
        frame.save(frames_dir / f"frame_{index:03d}.png")


if __name__ == "__main__":
    main()
