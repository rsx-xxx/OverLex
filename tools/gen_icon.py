"""OverLex mark on a 64-unit grid. No fonts or external artwork required."""
from pathlib import Path
import sys

from PIL import Image, ImageDraw

INK = "#112527"
MINT = "#77F2C1"


def render(size: int, *, tray: bool = False) -> Image.Image:
    scale = max(8, (size * 2 + 63) // 64)
    image = Image.new("RGBA", (64 * scale,) * 2)
    draw = ImageDraw.Draw(image)

    def points(*coords):
        return tuple(v * scale for v in coords)

    def box(bounds, radius, color):
        draw.rounded_rectangle(points(*bounds), radius * scale, fill=color)

    # The counter of the speech bubble doubles as the L in OverLex.
    box((1, 1, 63, 63), 15, INK)
    pad = 8 if tray else 11
    box((pad, pad, 64-pad, 61-pad), 14, MINT)
    draw.polygon(points(17, 43, 17, 59 if tray else 56, 35, 43), fill=MINT)
    stem = 9 if tray else 7
    box((22, 19, 22+stem, 41), 2, INK)
    box((22, 41-stem, 42, 41), 2, INK)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def render_tray(size: int) -> Image.Image:
    return render(size, tray=True)


if __name__ == "__main__":
    out = Path(sys.argv[1])
    size = int(sys.argv[2]) if len(sys.argv) > 2 else 1024
    out.parent.mkdir(parents=True, exist_ok=True)
    render(size).save(out)
