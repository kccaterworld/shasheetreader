"""The opening tempo mark of a typeset PDF, read from its text, for when the engine loses it.

Notation programs write a metronome mark's note as a character of a music text font: one of
SMuFL's metronome glyphs (MuseScore's Leland Text and Bravura Text, Dorico), a Unicode music
symbol, or a letter of one of Finale's older text fonts ("q = 138" in Helsinki or Maestro).
Audiveris reads the mark as notation and sometimes loses it: it misses the note, or crashes
exporting a mark whose note it could not read, and playback then starts at the default tempo.
A typeset PDF's text has the mark exactly. A scan has no text, and nothing is found.

Only the mark at the top of the first page of music is taken: the one above its first staff,
which is where an opening tempo is printed. A tempo change later on is not the opening tempo.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

import pymupdf

log = logging.getLogger(__name__)

# SMuFL "Metronome marks" (U+ECA0-ECB7): each note with its stem up and down, then the dot.
_SMUFL = {
    0xECA0: "breve", 0xECA1: "breve", 0xECA2: "whole", 0xECA3: "half", 0xECA4: "half",
    0xECA5: "quarter", 0xECA6: "quarter", 0xECA7: "eighth", 0xECA8: "eighth",
    0xECA9: "16th", 0xECAA: "16th", 0xECAB: "32nd", 0xECAC: "32nd",
}  # fmt: skip
_UNICODE = {
    0x1D15C: "breve", 0x1D15D: "whole", 0x1D15E: "half", 0x1D15F: "quarter", 0x2669: "quarter",
    0x1D160: "eighth", 0x266A: "eighth", 0x1D161: "16th", 0x1D162: "32nd",
}  # fmt: skip
_DOTS = {0xECB7, 0x1D16D}
# Finale's older text fonts put the notes on letters.
_LETTER_FONTS = re.compile(
    r"helsinki|maestro|opus|engraver|petrucci|jazz|broadway|golden ?age|sonata|reprise|finale",
    re.IGNORECASE,
)
_LETTERS = {"w": "whole", "h": "half", "q": "quarter", "e": "eighth", "x": "16th"}

_QUARTERS = {"breve": 8.0, "whole": 4.0, "half": 2.0, "quarter": 1.0, "eighth": 0.5,
             "16th": 0.25, "32nd": 0.125}  # fmt: skip
_SYMBOL = {"whole": "𝅝", "half": "𝅗𝅥", "quarter": "♩", "eighth": "♪"}
_MARK = re.compile(
    r"\{(?P<unit>breve|whole|half|quarter|eighth|16th|32nd)\}\s*(?P<dots>(?:\{dot\}\s*|\.\s*)*)"
    r"=\s*(?:(?:c|ca|circa)\.?\s*)?(?P<bpm>\d{2,3})(?!\d)"
)
MIN_BPM, MAX_BPM = 20, 300
FIRST_PAGES = 3  # a cover or a page of notes may come before the music
NOTATION_DRAWINGS = 20  # a page of typeset music has many more; a cover has few
STAFF_MIN_LENGTH = 40  # points: a staff line, or one bar of it
STAFF_GAP = (2.5, 12.0)  # points between staff lines, from a small cue staff to a large print


@dataclass(frozen=True)
class Tempo:
    beat_unit: str  # as MusicXML names it: "quarter", "half", ...
    dots: int
    per_minute: int
    page: int  # 1-based

    @property
    def quarters_per_minute(self) -> float:
        return self.per_minute * _QUARTERS[self.beat_unit] * (2 - 0.5**self.dots)

    @property
    def text(self) -> str:
        note = _SYMBOL.get(self.beat_unit, self.beat_unit)
        return f"{note}{'.' * self.dots} = {self.per_minute}"


def tempo_in_line(spans: list[tuple[str, str]], page: int = 1) -> Tempo | None:
    """A metronome mark in one line of text, given as (text, font name) spans."""
    written = []
    for text, font in spans:
        letters = bool(_LETTER_FONTS.search(font))
        for ch in text:
            code = ord(ch)
            if code in _DOTS:
                written.append("{dot}")
            elif unit := _SMUFL.get(code) or _UNICODE.get(code):
                written.append(f"{{{unit}}}")
            elif letters and ch in _LETTERS:
                written.append(f"{{{_LETTERS[ch]}}}")
            else:
                written.append(ch)
    match = _MARK.search("".join(written))
    if not match:
        return None
    bpm = int(match["bpm"])
    if not MIN_BPM <= bpm <= MAX_BPM:
        return None
    dots = match["dots"].count("{dot}") + match["dots"].count(".")
    return Tempo(match["unit"], dots, bpm, page)


def opening_tempo(pdf: Path) -> Tempo | None:
    """The tempo printed above the first staff of the PDF's first page of music, if its text
    has one; None for a scan, or a score without a mark there."""
    try:
        doc = pymupdf.open(pdf)
    except Exception:  # noqa: BLE001 - pymupdf raises several unrelated types
        return None
    with doc:
        for number in range(min(FIRST_PAGES, doc.page_count)):
            page = doc[number]
            drawings = page.get_drawings()
            if len(drawings) < NOTATION_DRAWINGS:
                continue  # a cover, a page of notes, or a scan: not yet the music
            top = _first_staff_top(drawings, page.rect.width)
            marks = []
            for block in page.get_text("dict")["blocks"]:
                for line in block.get("lines", []):
                    tempo = tempo_in_line([(s["text"], s["font"]) for s in line["spans"]],
                                          number + 1)  # fmt: skip
                    if tempo and (top is None or line["bbox"][3] <= top + 2):
                        marks.append((line["bbox"][1], tempo))
            return min(marks, key=lambda m: m[0])[1] if marks else None
    return None


def _first_staff_top(drawings: list[dict], width: float) -> float | None:
    """The height of the page's first staff: its top line, the highest of five evenly spaced
    horizontal lines that start together. Staff lines are stroked lines or thin filled
    rectangles, whole or a bar at a time; a page's background is neither."""
    lines: set[tuple[float, float]] = set()  # (x, y) where a horizontal line starts
    for d in drawings:
        for item in d["items"]:
            if item[0] == "l" and "s" in (d.get("type") or ""):
                a, b = item[1], item[2]
                if abs(a.y - b.y) < 0.3 and abs(a.x - b.x) > STAFF_MIN_LENGTH:
                    lines.add((round(min(a.x, b.x)), round(a.y, 1)))
            elif item[0] == "re" and item[1].height < 1.5 and item[1].width > STAFF_MIN_LENGTH:
                lines.add((round(item[1].x0), round(item[1].y0 + item[1].height / 2, 1)))
    by_start: dict[float, list[float]] = {}
    for x, y in lines:
        by_start.setdefault(x, []).append(y)
    tops = []
    for ys in by_start.values():
        ys.sort()
        for i in range(len(ys) - 4):
            gaps = [ys[i + k + 1] - ys[i + k] for k in range(4)]
            if STAFF_GAP[0] <= gaps[0] <= STAFF_GAP[1] and max(gaps) - min(gaps) < 0.5:
                tops.append(ys[i])
                break
    return min(tops) if tops else None


def has_tempo(score: ET.Element) -> bool:
    return any(True for _ in score.iter("metronome")) or any(
        s.get("tempo") for s in score.iter("sound")
    )


def add_tempo(score: ET.Element, tempo: Tempo) -> bool:
    """Print the mark at the start of the first part, as the engine would have; False when the
    score has no measure to put it in."""
    measure = score.find("part/measure")
    if measure is None:
        return False
    direction = ET.Element("direction", {"placement": "above"})
    metronome = ET.SubElement(ET.SubElement(direction, "direction-type"), "metronome")
    ET.SubElement(metronome, "beat-unit").text = tempo.beat_unit
    for _ in range(tempo.dots):
        ET.SubElement(metronome, "beat-unit-dot")
    ET.SubElement(metronome, "per-minute").text = str(tempo.per_minute)
    ET.SubElement(direction, "sound", {"tempo": f"{tempo.quarters_per_minute:g}"})
    children = list(measure)
    at = next((i for i, c in enumerate(children) if c.tag not in ("attributes", "print")),
              len(children))  # fmt: skip
    measure.insert(at, direction)
    return True


def restore_tempo(pdf: Path, musicxml: Path) -> Tempo | None:
    """Put the PDF's printed opening tempo into the engine's MusicXML when it has no tempo at
    all; the tempo restored, else None."""
    try:
        tree = ET.parse(musicxml)
        if has_tempo(tree.getroot()):
            return None
        tempo = opening_tempo(pdf)
        if tempo is None or not add_tempo(tree.getroot(), tempo):
            return None
        tree.write(musicxml, encoding="utf-8", xml_declaration=True)
        return tempo
    except Exception:  # noqa: BLE001 - a tempo is never worth failing the reading over
        log.exception("could not restore the printed tempo from %s", pdf.name)
        return None
