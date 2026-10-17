"""Pad inner measures that OMR left short, so one misread measure doesn't shift the rest.

A measure lasts as long as its time signature says, however much music was recognized in it.
When OMR drops a note or a dot, the measure comes out short, and every later note would play
early. Appending an invisible rest restores its length and keeps the error local.
The first measure (possibly a pickup) and the last (possibly completing it) are left alone.
"""

from __future__ import annotations

from fractions import Fraction
from xml.etree import ElementTree as ET


def _timing(m: ET.Element) -> tuple[int, int]:
    """(position after the last element, furthest position reached), in divisions."""
    pos = longest = 0
    for el in m:
        if el.tag == "note" and el.find("chord") is None and el.find("grace") is None:
            pos += int(el.findtext("duration") or 0)
        elif el.tag == "forward":
            pos += int(el.findtext("duration") or 0)
        elif el.tag == "backup":
            pos -= int(el.findtext("duration") or 0)
        longest = max(longest, pos)
    return pos, longest


def pad_short_measures(score: ET.Element) -> int:
    """Pad short inner measures in place; return how many were padded (summed over parts)."""
    padded = 0
    for part in score.findall("part"):
        divisions, bar = 1, None  # bar length in quarters, from the current time signature
        measures = part.findall("measure")
        for i, m in enumerate(measures):
            for d in m.iter("divisions"):
                divisions = int(d.text)
            for t in m.iter("time"):
                beats, beat_type = t.findtext("beats"), t.findtext("beat-type")
                if beats and beat_type and beats.isdigit() and beat_type.isdigit():
                    bar = Fraction(int(beats) * 4, int(beat_type))
            if bar is None or i == 0 or i == len(measures) - 1 or m.get("implicit") == "yes":
                continue
            end, longest = _timing(m)
            missing = bar * divisions - longest
            if missing <= 0 or missing.denominator != 1:
                continue
            # An invisible rest, not a <forward>: some readers (music21) drop trailing forwards.
            last_note = next((n for n in reversed(m.findall("note"))), None)
            rest = ET.SubElement(m, "note", {"print-object": "no"})
            ET.SubElement(rest, "rest")
            ET.SubElement(rest, "duration").text = str(int(bar * divisions - end))
            for tag in ("voice", "staff"):
                value = last_note.findtext(tag) if last_note is not None else None
                if value:
                    ET.SubElement(rest, tag).text = value
            padded += 1
    return padded
