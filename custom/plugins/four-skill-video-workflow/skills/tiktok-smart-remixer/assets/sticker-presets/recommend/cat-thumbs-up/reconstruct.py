import glob
import sys
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter


CANVAS = (440, 520)


def _dilate(mask, iterations=2):
    for _ in range(iterations):
        padded = np.pad(mask, 1, constant_values=False)
        mask = np.logical_or.reduce([
            padded[0:-2, 0:-2], padded[0:-2, 1:-1], padded[0:-2, 2:],
            padded[1:-1, 0:-2], padded[1:-1, 1:-1], padded[1:-1, 2:],
            padded[2:, 0:-2], padded[2:, 1:-1], padded[2:, 2:],
        ])
    return mask


def _sticker_mask(image):
    rgb = np.asarray(image.convert("RGB"))
    spread = rgb.max(axis=2) - rgb.min(axis=2)
    white_edge = (rgb.min(axis=2) > 218) & (spread < 48)
    black_edge = (rgb.max(axis=2) < 72) & (spread < 46)
    barrier = _dilate(white_edge | black_edge, 2)

    outside = np.zeros_like(barrier)
    queue = deque()
    height, width = barrier.shape
    for x in range(width):
        for y in (0, height - 1):
            if not barrier[y, x] and not outside[y, x]:
                outside[y, x] = True
                queue.append((x, y))
    for y in range(height):
        for x in (0, width - 1):
            if not barrier[y, x] and not outside[y, x]:
                outside[y, x] = True
                queue.append((x, y))
    while queue:
        x, y = queue.popleft()
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if (
                0 <= nx < width and 0 <= ny < height
                and not barrier[ny, nx] and not outside[ny, nx]
            ):
                outside[ny, nx] = True
                queue.append((nx, ny))

    candidate = ~outside
    seed = (180, 190)
    component = np.zeros_like(candidate)
    component[seed[1], seed[0]] = True
    queue = deque([seed])
    while queue:
        x, y = queue.popleft()
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if (
                0 <= nx < width and 0 <= ny < height
                and candidate[ny, nx] and not component[ny, nx]
            ):
                component[ny, nx] = True
                queue.append((nx, ny))

    green_background = (
        (rgb[:, :, 1].astype(int) - rgb[:, :, 0].astype(int) > 10)
        & (rgb[:, :, 1].astype(int) - rgb[:, :, 2].astype(int) > 5)
    )
    component &= ~green_background

    alpha = Image.fromarray((component * 255).astype(np.uint8)).filter(
        ImageFilter.GaussianBlur(0.45)
    )
    result = image.convert("RGBA")
    result.putalpha(alpha)
    return result


def main():
    source_paths = sorted(glob.glob(str(Path(sys.argv[1]) / "*.png")))
    if len(source_paths) != 10:
        raise ValueError(f"expected 10 source frames, got {len(source_paths)}")
    output_dir = Path(sys.argv[2])
    frames_dir = Path(sys.argv[3])
    output_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    cycle = [_sticker_mask(Image.open(path)) for path in source_paths]
    boxes = [frame.getchannel("A").getbbox() for frame in cycle]
    assert all(box and box[2] - box[0] > 280 and box[3] - box[1] > 260 for box in boxes)

    first_box = boxes[0]
    cycle[0].crop(first_box).save(output_dir / "sticker.png")
    for index, frame in enumerate(cycle):
        for repeat in range(3):
            frame.save(frames_dir / f"frame_{index * 3 + repeat:03d}.png")


if __name__ == "__main__":
    main()
