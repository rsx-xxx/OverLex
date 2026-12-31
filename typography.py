"""Match screen text against installed fonts that can render Cyrillic."""
from functools import lru_cache
from math import log
from typing import NamedTuple

from PIL import Image, ImageChops, ImageFilter, ImageStat
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import (QFont, QFontDatabase, QFontMetrics, QFontMetricsF, QImage,
                           QPainter, QTextLayout, QTextOption)


FAMILIES = (
    "Segoe UI", "Arial", "Helvetica Neue", "Calibri", "Aptos", "Tahoma", "Verdana",
    "Trebuchet MS", "Inter", "Roboto", "Times New Roman", "Georgia", "Cambria",
    "Palatino Linotype", "Garamond", "Consolas", "Courier New", "Menlo",
)
REFERENCE_PIXELS = 36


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


class FontMatch(NamedTuple):
    face: Face
    pixels: float


def estimate_size(text, ink_height, face):
    """Calibrate the visible glyph height even when the exact face is unknown."""
    reference = QFontMetricsF(face.font(REFERENCE_PIXELS)).tightBoundingRect(text).height()
    return REFERENCE_PIXELS*ink_height/reference if reference > 0 else ink_height


def wrap_lines(text, font, rects):
    """Shape and wrap into the available screen rows at one candidate font size."""
    layout = QTextLayout(text, font)
    options = QTextOption()
    options.setWrapMode(QTextOption.WordWrap)
    layout.setTextOption(options)
    # Qt text offsets are UTF-16 code units rather than Python character offsets.
    encoded = text.encode("utf-16-le")
    metrics = QFontMetricsF(font)
    lines = []
    layout.beginLayout()
    try:
        for rect in rects:
            line = layout.createLine()
            if not line.isValid():
                lines.append("")
                continue
            line.setLineWidth(rect.width())
            start, end = line.textStart(), line.textStart()+line.textLength()
            text_line = encoded[2*start:2*end].decode("utf-16-le").strip()
            ink = metrics.tightBoundingRect(text_line)
            if ink.width() > rect.width() or ink.height() > rect.height():
                return None
            lines.append(text_line)
            if end*2 == len(encoded):
                return lines + [""]*(len(rects)-len(lines))
    finally:
        layout.endLayout()
    return None


def _normalize(ink, size):
    return ink.resize(size, Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(.65))


@lru_cache(maxsize=512)
def _template(text, face, size):
    font = face.font(REFERENCE_PIXELS)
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
    return _normalize(ink, size), ink.width/ink.height, ink.height


def match_font(text, ink):
    """Return the closest face and estimated em size in capture pixels."""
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
            expected, ratio, height = template
            delta = ImageStat.Stat(ImageChops.difference(sample, expected)).mean[0]
            width_ratio = aspect/ratio
            score = delta + 38*abs(log(width_ratio))
            if score < best_score:
                best_score = score
                # Use height as the primary ruler. Width adds a modest correction
                # because letter and word spacing can vary by app.
                correction = (2+min(1.15, max(.85, width_ratio)))/3
                best = FontMatch(face, REFERENCE_PIXELS*ink.height/height*correction)
    return best
