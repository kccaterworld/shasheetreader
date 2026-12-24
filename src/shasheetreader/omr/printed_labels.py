"""Staff labels read from a typeset PDF's own text, not from its picture.

Audiveris finds a part's label by OCR on the page it rendered, and misreads short ones: "S2."
comes back as "82.", "S." as "8.". Collation matches systems by these labels, so one misread
can put a whole system's staves in the wrong parts. A PDF typeset by notation software holds
the labels as text, exactly; this reads them from there, for the staves Audiveris found.

Pages that are pictures (scans, photos) have no text of their own and are left to OCR.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pymupdf

# A label has letters; music fonts draw clefs, braces and key signatures as other characters
# ("&", "?", "#####"), and accented ones ("Ó" for a rest) stay out with them. A number counts
# only on a line with letters ("Soprano 1"), not on its own (a measure number).
_LETTER = re.compile(r"[A-Za-z]")
_NUMBER = re.compile(r"^\(?(\d+|[IV]+)[.)]?$")
# How far above or below a part's staves its label may sit, in interlines.
REACH = 1.0
# How far a label may run into the staff, in interlines: labels end before the staff starts.
OVERLAP = 0.5


@dataclass(frozen=True)
class Word:
    """A word on the page, in the sheet's pixels."""

    x0: float
    y0: float
    x1: float
    y1: float
    text: str

    @property
    def middle(self) -> float:
        return (self.y0 + self.y1) / 2


@dataclass(frozen=True)
class Span:
    """Where a part sits: its staves' left end and its top and bottom lines, in pixels."""

    left: float
    top: float
    bottom: float


class PrintedText:
    """The text of the pages a book was read from, opened once per PDF."""

    def __init__(self) -> None:
        self._docs: dict[str, pymupdf.Document | None] = {}

    def __enter__(self) -> PrintedText:
        return self

    def __exit__(self, *exc) -> None:
        for doc in self._docs.values():
            if doc is not None:
                doc.close()

    def words(self, pdf: str | None, number: str | None, width_px: float) -> list[Word]:
        """The words on page `number` (1-based) of pdf, scaled to a sheet width_px wide. None of
        them if the page is a picture, or the PDF is gone."""
        if not pdf or not number or not number.isdigit() or width_px <= 0:
            return []
        if pdf not in self._docs:
            try:
                self._docs[pdf] = pymupdf.open(pdf) if Path(pdf).is_file() else None
            except Exception:  # noqa: BLE001 - pymupdf raises several unrelated types
                self._docs[pdf] = None
        doc = self._docs[pdf]
        if doc is None or not 1 <= int(number) <= doc.page_count:
            return []
        page = doc[int(number) - 1]
        if page.get_images() and len(page.get_drawings()) < 20:
            return []  # a scan: any text on it is someone's OCR, no better than Audiveris's
        # Words come in the page's own coordinates; Audiveris read it as shown, turned by its
        # rotation. page.rect is the page as shown.
        scale = width_px / page.rect.width
        words = []
        for x0, y0, x1, y1, text, *_ in page.get_text("words"):
            if not (_LETTER.search(text) or _NUMBER.match(text)):
                continue
            r = pymupdf.Rect(x0, y0, x1, y1) * page.rotation_matrix
            if r.height > 2 * r.width and len(text) > 2:
                continue  # running up the margin, not along a staff
            words.append(Word(r.x0 * scale, r.y0 * scale, r.x1 * scale, r.y1 * scale, text))
        return words


def staff_labels(words: list[Word], spans: list[Span], interline: float) -> list[str | None]:
    """Each part's label: the words left of its staves and level with them, in reading order.

    A word level with two parts (a label centred between them) goes to the nearer.
    """
    found: list[list[Word]] = [[] for _ in spans]
    for word in words:
        best = None
        for k, span in enumerate(spans):
            if word.x1 > span.left + OVERLAP * interline:
                continue
            if not span.top - REACH * interline <= word.middle <= span.bottom + REACH * interline:
                continue
            distance = abs(word.middle - (span.top + span.bottom) / 2)
            if best is None or distance < best[0]:
                best = (distance, k)
        if best is not None:
            found[best[1]].append(word)
    return [_reading_order(ws, interline) or None for ws in found]


def _reading_order(words: list[Word], interline: float) -> str:
    """Words joined line by line, top to bottom ("Soprano" over "Alto": "Soprano Alto")."""
    lines: list[list[Word]] = []
    for word in sorted(words, key=lambda w: w.middle):
        if lines and word.middle - lines[-1][-1].middle < 0.5 * interline:
            lines[-1].append(word)
        else:
            lines.append([word])
    lines = [line for line in lines if any(_LETTER.search(w.text) for w in line)]
    return " ".join(w.text for line in lines for w in sorted(line, key=lambda w: w.x0))
