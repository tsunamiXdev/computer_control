"""Visual recognition, used only when the accessibility tree is missing or too thin.

A detector finds on-screen elements in a screenshot (OCR words, icons, buttons) and returns
them with bounds in *screenshot pixels*. The Controller converts them to screen units and
merges them with the accessibility tree.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .accessibility import Element
from .types import Rect, Screenshot


@runtime_checkable
class VisualDetector(Protocol):
    def detect(self, screenshot: Screenshot) -> list[Element]:
        """Return elements with ``bounds`` in screenshot pixels and ``source='visual'``."""
        ...


class OcrDetector:
    """Text detector built on Tesseract (``pip install pytesseract`` plus the tesseract binary).

    Each recognised word line becomes a ``text`` element whose bounds can be clicked in
    pixel or hybrid mode.
    """

    def __init__(self, min_confidence: float = 60.0, lang: str = "eng") -> None:
        import pytesseract  # noqa: F401  (fail early if missing)

        self.min_confidence = min_confidence
        self.lang = lang

    def detect(self, screenshot: Screenshot) -> list[Element]:
        import pytesseract

        data = pytesseract.image_to_data(screenshot.image, lang=self.lang,
                                         output_type=pytesseract.Output.DICT)
        lines: dict[tuple[int, int, int], list[int]] = {}
        for i, text in enumerate(data["text"]):
            if not text.strip() or float(data["conf"][i]) < self.min_confidence:
                continue
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            lines.setdefault(key, []).append(i)
        out: list[Element] = []
        for indexes in lines.values():
            x0 = min(data["left"][i] for i in indexes)
            y0 = min(data["top"][i] for i in indexes)
            x1 = max(data["left"][i] + data["width"][i] for i in indexes)
            y1 = max(data["top"][i] + data["height"][i] for i in indexes)
            text = " ".join(data["text"][i] for i in indexes)
            out.append(Element(role="text", name=text, bounds=Rect(x0, y0, x1 - x0, y1 - y0),
                               actions=("click",), source="visual"))
        return out


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def merge(tree_elements: list[Element], visual: list[Element], *, overlap: float = 0.6) -> list[Element]:
    """Drop visual elements that duplicate a tree element (same text, overlapping bounds)."""
    kept: list[Element] = []
    for v in visual:
        duplicate = False
        for t in tree_elements:
            if t.bounds is None or v.bounds is None:
                continue
            if t.bounds.overlap(v.bounds) >= overlap and (
                    not v.name or _norm(v.name) in (_norm(t.name), _norm(t.value or ""))):
                duplicate = True
                break
        if not duplicate:
            kept.append(v)
    return kept
