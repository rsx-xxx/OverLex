"""Match screen text against installed fonts that can render Cyrillic."""
from functools import lru_cache
from math import log
from typing import NamedTuple

from PIL import Image, ImageChops, ImageFilter, ImageStat
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QFont, QFontDatabase, QFontMetrics, QImage, QPainter


FAMILIES = (
    "Segoe UI", "Arial", "Helvetica Neue", "Calibri", "Aptos", "Tahoma", "Verdana",
    "Trebuchet MS", "Inter", "Roboto", "Times New Roman", "Georgia", "Cambria",
    "Palatino Linotype", "Garamond", "Consolas", "Courier New", "Menlo",
)


class Face(NamedTuple):
    family: str
    weight: QFont.Weight = QFont.Normal
    italic: bool = False

    def font(self, size):
        font = QFont(self.family)
        font.setPixelSize(size)
        font.setWeight(self.weight)
        font.setItalic(self.italic)
        return font


def _normalize(ink, size):
    return ink.resize(size, Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(.65))


@lru_cache(maxsize=512)
def _template(text, face, size):
    font = face.font(36)
    metrics = QFontMetrics(font)
    bounds = metrics.tightBoundingRect(text)
    if bounds.isEmpty():
        return None
    # Each worker paints its own image. The cached mask is read-only Pillow data.
    canvas = QImage(bounds.width()+8, bounds.height()+8, QImage.Format_RGB32)
    canvas.fill(Qt.black)
    with QPainter(canvas) as painter:
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.setFont(font)
        painter.setPen(Qt.white)
        painter.drawText(QPoint(4-bounds.left(), 4-bounds.top()), text)
    gray = canvas.convertToFormat(QImage.Format_Grayscale8)
    ink = Image.frombytes("L", (gray.width(), gray.height()), bytes(gray.constBits()),
                          "raw", "L", gray.bytesPerLine())
    area = ink.point(lambda pixel: 255 if pixel >= 48 else 0).getbbox()
    if area is None:
        return None
    ink = ink.crop(area)
    return _normalize(ink, size), ink.width/ink.height


def match_font(text, ink):
    """Return the closest supported face when the capture has usable text pixels."""
    if sum(c.isalpha() for c in text) < 4 or len(text) > 120:
        return None
    bounds = ink.point(lambda pixel: 255 if pixel >= 48 else 0).getbbox()
    if bounds is None:
        return None
    ink = ink.crop(bounds)
    if ink.height < 9 or ink.width < 18:
        return None
    aspect = ink.width/ink.height
    size = max(24, min(320, round(24*aspect))), 24
    sample = _normalize(ink, size)
    installed = set(QFontDatabase.families(QFontDatabase.Cyrillic))
    best_score, best = 46, None
    for family in FAMILIES:
        if family not in installed:
            continue
        for weight, italic in ((QFont.Normal, False), (QFont.DemiBold, False),
                               (QFont.Bold, False), (QFont.Normal, True), (QFont.Bold, True)):
            face = Face(family, weight, italic)
            template = _template(text, face, size)
            if template is None:
                continue
            expected, ratio = template
            delta = ImageStat.Stat(ImageChops.difference(sample, expected)).mean[0]
            score = delta + 24*abs(log(aspect/ratio))
            if score < best_score:
                best_score, best = score, face
    return best
