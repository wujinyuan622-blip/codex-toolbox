import glob
import sys
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter


CANVAS = (610, 760)


def _dilate(mask, iterations=2):
    for _ in range(iterations):
        padded = np.pad(mask, 1, constant_values=False)
        mask = np.logical_or.reduce([
            padded[0:-2, 0:-2], padded[0:-2, 1:-1], padded[0:-2, 2:],
            padded[1:-1, 0:-2], padded[1:-1, 1:-1], padded[1:-1, 2:],
            padded[2:, 0:-2], padded[2:, 1:-1], padded[2:, 2:],
        ])
    return mask


def _component_mask(image, box, seed):
    x1, y1, x2, y2 = box
    rgb = np.asarray(image.convert("RGB"))[y1:y2, x1:x2]
    spread = rgb.max(axis=2) - rgb.min(axis=2)
    barrier = _dilate((rgb.min(axis=2) > 232) & (spread < 22), 2)
    height, width = barrier.shape
    outside = np.zeros_like(barrier)
    queue = deque()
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
    sx, sy = seed[0] - x1, seed[1] - y1
    if not candidate[sy, sx]:
        nearest = np.argwhere(candidate)
        if not len(nearest):
            raise ValueError(f"no enclosed sticker component in {box}")
        sy, sx = min(
            nearest,
            key=lambda point: (point[1] - sx) ** 2 + (point[0] - sy) ** 2,
        )

    component = np.zeros_like(candidate)
    component[sy, sx] = True
    queue = deque([(sx, sy)])
    while queue:
        x, y = queue.popleft()
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if (
                0 <= nx < width and 0 <= ny < height
                and candidate[ny, nx] and not component[ny, nx]
            ):
                component[ny, nx] = True
                queue.append((nx, ny))

    alpha = Image.fromarray((component * 255).astype(np.uint8)).filter(
        ImageFilter.GaussianBlur(0.55)
    )
    layer = Image.new("RGBA", CANVAS)
    crop = image.crop(box).convert("RGBA")
    crop.putalpha(alpha)
    layer.alpha_composite(crop, (x1, y1))
    return layer


def _crop_content(image):
    box = image.getchannel("A").getbbox()
    return image.crop(box) if box else image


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


def _hand_mask(image, box):
    x1, y1, x2, y2 = box
    crop = image.crop(box).convert("RGBA")
    rgb = np.asarray(crop.convert("RGB"))
    yellow = (
        (rgb[:, :, 0] > 185)
        & (rgb[:, :, 1] > 115)
        & (rgb[:, :, 2] < 170)
        & ((rgb[:, :, 0] - rgb[:, :, 2]) > 45)
    )
    mask = _dilate(_largest_component(yellow), 11)
    alpha = Image.fromarray((mask * 255).astype(np.uint8)).filter(
        ImageFilter.GaussianBlur(0.5)
    )
    crop.putalpha(alpha)
    layer = Image.new("RGBA", CANVAS)
    layer.alpha_composite(crop, (x1, y1))
    return layer


def main():
    source_paths = sorted(glob.glob(str(Path(sys.argv[1]) / "*.png")))
    if len(source_paths) != 15:
        raise ValueError(f"expected 15 source frames, got {len(source_paths)}")
    output_dir = Path(sys.argv[2])
    frames_dir = Path(sys.argv[3])
    output_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)
    sources = [Image.open(path).convert("RGBA") for path in source_paths]

    source = sources[2]
    cat = _component_mask(source, (195, 0, 600, 505), (390, 250))
    cat_alpha = np.asarray(cat.getchannel("A")).copy()
    yy, xx = np.indices(cat_alpha.shape)
    cat_alpha[(yy > 430) & ((xx < 225) | (xx > 535))] = 0
    cat.putalpha(Image.fromarray(cat_alpha))
    left_layers = [
        _hand_mask(frame, (20, 320, 315, 675))
        for frame in sources
    ]
    right_layers = [
        _hand_mask(frame, (285, 350, 545, 720))
        for frame in sources
    ]
    assert all(
        (box := layer.getchannel("A").getbbox())
        and box[2] - box[0] > 100
        and box[3] - box[1] > 170
        for layer in left_layers + right_layers
    )

    _crop_content(cat).save(output_dir / "cat.png")
    _crop_content(left_layers[0]).save(output_dir / "hand-left.png")
    _crop_content(right_layers[0]).save(output_dir / "hand-right.png")
    cycle = []
    for left, right in zip(left_layers, right_layers):
        frame = Image.new("RGBA", CANVAS)
        frame.alpha_composite(cat)
        frame.alpha_composite(left)
        frame.alpha_composite(right)
        cycle.append(frame)
    frames = cycle * 3
    frames[0].save(output_dir / "sticker.png")
    for index, frame in enumerate(frames):
        frame.save(frames_dir / f"frame_{index:03d}.png")


if __name__ == "__main__":
    main()
