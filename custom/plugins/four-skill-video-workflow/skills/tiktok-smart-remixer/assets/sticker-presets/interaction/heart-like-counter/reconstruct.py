import glob
import sys
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter


CANVAS = (560, 500)


def _dilate(mask, iterations=2):
    for _ in range(iterations):
        padded = np.pad(mask, 1, constant_values=False)
        mask = np.logical_or.reduce([
            padded[0:-2, 0:-2], padded[0:-2, 1:-1], padded[0:-2, 2:],
            padded[1:-1, 0:-2], padded[1:-1, 1:-1], padded[1:-1, 2:],
            padded[2:, 0:-2], padded[2:, 1:-1], padded[2:, 2:],
        ])
    return mask


def _largest_component(mask):
    seen = np.zeros_like(mask)
    largest = []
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
        if len(component) > len(largest):
            largest = component
    selected = np.zeros_like(mask)
    for x, y in largest:
        selected[y, x] = True
    return selected


def _fill_holes(shape):
    outside = np.zeros_like(shape)
    queue = deque()
    height, width = shape.shape
    for x in range(width):
        for y in (0, height - 1):
            if not shape[y, x] and not outside[y, x]:
                outside[y, x] = True
                queue.append((x, y))
    for y in range(height):
        for x in (0, width - 1):
            if not shape[y, x] and not outside[y, x]:
                outside[y, x] = True
                queue.append((x, y))
    while queue:
        x, y = queue.popleft()
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if (
                0 <= nx < width and 0 <= ny < height
                and not shape[ny, nx] and not outside[ny, nx]
            ):
                outside[ny, nx] = True
                queue.append((nx, ny))
    return ~outside


def _extract_badge(image):
    rgb = np.asarray(image.convert("RGB"))
    red = (
        (rgb[:, :, 0] > 185)
        & (rgb[:, :, 0].astype(int) - rgb[:, :, 1].astype(int) > 55)
        & (rgb[:, :, 0].astype(int) - rgb[:, :, 2].astype(int) > 35)
    )
    shape = _fill_holes(_dilate(_largest_component(red), 1))
    alpha = Image.fromarray((shape * 255).astype(np.uint8)).filter(
        ImageFilter.GaussianBlur(0.55)
    )
    rgba = np.asarray(image.convert("RGBA")).copy()
    alpha_array = np.asarray(alpha)
    edge = (alpha_array > 0) & (alpha_array < 250)
    rgba[edge, :3] = np.median(rgb[red], axis=0).astype(np.uint8)
    rgba[:, :, 3] = alpha_array
    return Image.fromarray(rgba, "RGBA")


def main():
    source_paths = sorted(glob.glob(str(Path(sys.argv[1]) / "*.png")))
    if len(source_paths) != 14:
        raise ValueError(f"expected 14 source frames, got {len(source_paths)}")
    output_dir = Path(sys.argv[2])
    frames_dir = Path(sys.argv[3])
    output_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    sequence = [_extract_badge(Image.open(path)) for path in source_paths]
    boxes = [frame.getchannel("A").getbbox() for frame in sequence]
    assert all(box and box[2] - box[0] > 250 and box[3] - box[1] > 150 for box in boxes)
    assert all(
        int(((np.asarray(frame.convert("RGB")).min(axis=2) > 235)
             & (np.asarray(frame.getchannel("A")) > 200)).sum()) > 1500
        for frame in sequence
    )

    sequence[0].crop(boxes[0]).save(output_dir / "sticker.png")
    for index, frame in enumerate(sequence):
        for repeat in range(6):
            frame.save(frames_dir / f"frame_{index * 6 + repeat:03d}.png")


if __name__ == "__main__":
    main()
