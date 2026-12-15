"""Draw the classic icon set: the mascot's note without a face on a blue square.

Only needs Pillow (already in requirements-tray.txt), no SVG renderer. Writes the
same file names as the other icon sets to airman-icons/classic and
airman/static/icons/classic.

    python scripts/make_classic_icons.py
"""

from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
TARGETS = (ROOT / "airman-icons" / "classic", ROOT / "airman" / "static" / "icons" / "classic")
BLUE = "#3557C8"
WHITE = "#FFFFFF"
SUPERSAMPLE = 4

# The note of favicon.svg (in its own coordinates, before the transform).
START = (58.1, 67.6)
SEGMENTS = [
    ("L", (58.1, 18)),
    ("Q", (58.1, 14), (62.1, 14)),
    ("Q", (64.1, 14), (64.9, 15.6)),
    ("C", (67.6, 22), (73.1, 24.8), (78.1, 30)),
    ("C", (84.1, 36.5), (83.1, 46), (78.6, 51)),
    ("C", (79.6, 44), (77.1, 38.5), (71.6, 35)),
    ("C", (68.9, 33.3), (66.7, 32.6), (65.1, 32.4)),
    ("L", (65.1, 67.6)),
]
ELLIPSE = (44, 70, 21.5, 17, -18)  # cx, cy, rx, ry, rotation in degrees


def _flag_points() -> list[tuple[float, float]]:
    points = [START]
    for kind, *ctrl in SEGMENTS:
        p0 = points[-1]
        if kind == "L":
            points.append(ctrl[0])
            continue
        for i in range(1, 25):
            t = i / 24
            if kind == "Q":
                (x1, y1), (x2, y2) = ctrl
                x = (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * x1 + t * t * x2
                y = (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * y1 + t * t * y2
            else:
                (x1, y1), (x2, y2), (x3, y3) = ctrl
                x = ((1 - t) ** 3 * p0[0] + 3 * (1 - t) ** 2 * t * x1
                     + 3 * (1 - t) * t * t * x2 + t ** 3 * x3)
                y = ((1 - t) ** 3 * p0[1] + 3 * (1 - t) ** 2 * t * y1
                     + 3 * (1 - t) * t * t * y2 + t ** 3 * y3)
            points.append((x, y))
    return points


def _ellipse_points() -> list[tuple[float, float]]:
    import math

    cx, cy, rx, ry, angle = ELLIPSE
    a = math.radians(angle)
    points = []
    for i in range(96):
        u = 2 * math.pi * i / 96
        x, y = rx * math.cos(u), ry * math.sin(u)
        points.append((cx + x * math.cos(a) - y * math.sin(a), cy + x * math.sin(a) + y * math.cos(a)))
    return points


def draw(size: int, *, rounded: bool, note_scale: float = 0.58) -> Image.Image:
    """The icon at `size` px; `rounded` gives the 15/64 corners, else full bleed."""
    big = size * SUPERSAMPLE
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    pen = ImageDraw.Draw(image)
    radius = big * 15 / 64 if rounded else 0
    pen.rounded_rectangle((0, 0, big - 1, big - 1), radius=radius, fill=BLUE)
    unit = big / 64

    def place(points):  # same as translate(32 32) scale(s) translate(-53 -51)
        return [((32 + note_scale * (x - 53)) * unit, (32 + note_scale * (y - 51)) * unit)
                for x, y in points]

    pen.polygon(place(_flag_points()), fill=WHITE)
    pen.polygon(place(_ellipse_points()), fill=WHITE)
    return image.resize((size, size), Image.LANCZOS)


def main() -> None:
    svg = TARGETS[1] / "favicon.svg"
    for folder in TARGETS:
        folder.mkdir(parents=True, exist_ok=True)
        if folder != svg.parent:
            shutil.copyfile(svg, folder / "favicon.svg")
        shutil.copyfile(svg, folder / "airman-icon.svg")
        draw(180, rounded=False).save(folder / "apple-touch-icon.png")
        for size in (192, 512):
            draw(size, rounded=True).save(folder / f"icon-{size}.png")
            # Android crops maskable icons to a circle: full bleed, note in the safe zone.
            draw(size, rounded=False, note_scale=0.46).save(folder / f"icon-maskable-{size}.png")
        draw(256, rounded=True).save(folder / "favicon.ico",
                                     sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64),
                                            (128, 128), (256, 256)])
    extra = TARGETS[0]
    draw(1024, rounded=True).save(extra / "airman-icon-1024.png")
    for size in (16, 32):
        draw(size, rounded=True).save(extra / f"favicon-{size}.png")
    print("ok")


if __name__ == "__main__":
    main()
