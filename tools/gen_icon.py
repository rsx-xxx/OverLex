"""OverLex mark on a 64-unit grid. No fonts or external artwork required."""
from pathlib import Path
import sys

from PIL import Image, ImageDraw

INK = "#112527"
MINT = "#77F2C1"


def render(size: int, *, tray: bool = False, installer: bool = False) -> Image.Image:
    scale = max(8, (size * 2 + 63) // 64)
    image = Image.new("RGBA", (64 * scale,) * 2)
    draw = ImageDraw.Draw(image)

    def points(*coords):
        return tuple(v * scale for v in coords)

    def box(bounds, radius, color):
        draw.rounded_rectangle(points(*bounds), radius * scale, fill=color)

    # The counter of the speech bubble doubles as the L in OverLex.
    if tray:
        # A freestanding bubble with a one-pixel keyline at 16 px.
        box((0, 4, 63, 54), 16, INK)
        draw.polygon(points(12, 42, 12, 64, 40, 42), fill=INK)
        box((4, 8, 59, 50), 12, MINT)
        draw.polygon(points(16, 42, 16, 56, 34, 42), fill=MINT)
        box((20, 16, 28, 40), 1, INK)
        box((20, 32, 44, 40), 1, INK)
    else:
        box((1, 1, 63, 63), 15, INK)
        box((11, 11, 53, 50), 14, MINT)
        draw.polygon(points(17, 43, 17, 56, 35, 43), fill=MINT)
        box((22, 19, 29, 41), 2, INK)
        box((22, 34, 42, 41), 2, INK)
    if installer:
        # Keep the app mark and add a download arrow that stays legible at 16 px.
        draw.ellipse(points(34, 34, 64, 64), fill=INK)
        draw.ellipse(points(37, 37, 62, 62), fill=MINT)
        draw.polygon(points(47, 41, 52, 41, 52, 49, 57, 49, 49.5, 57, 42, 49, 47, 49), fill=INK)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def render_tray(size: int) -> Image.Image:
    return render(size, tray=True)


if __name__ == "__main__":
    out = Path(sys.argv[1])
    size = int(sys.argv[2]) if len(sys.argv) > 2 else 1024
    out.parent.mkdir(parents=True, exist_ok=True)
    render(size).save(out)
