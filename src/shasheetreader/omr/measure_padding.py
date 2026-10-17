"""Pad inner measures that OMR left short, so one misread measure doesn't shift the rest.

A measure lasts as long as its time signature says, however much music was recognized in it.
When OMR drops a note or a dot, the measure comes out short, and every later note would play
early. Appending an invisible rest restores its length and keeps the error local.
The last measure (possibly completing a pickup) is left alone, and so is the first when it is
short in every part (a pickup).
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


def _first_measure_is_pickup(score: ET.Element) -> bool:
    """A short first measure is a pickup only if it is short in every part.

    When one part fills it, the others merely lost notes and should be padded.
    """
    for part in score.findall("part"):
        m = part.find("measure")
        if m is None or m.get("implicit") == "yes":
            return True
        divisions = int(m.findtext(".//divisions") or 1)
        beats, beat_type = m.findtext(".//time/beats"), m.findtext(".//time/beat-type")
        if not (beats and beat_type and beats.isdigit() and beat_type.isdigit()):
            return True
        if _timing(m)[1] >= Fraction(int(beats) * 4, int(beat_type)) * divisions:
            return False
    return True


def pad_short_measures(score: ET.Element) -> int:
    """Pad short inner measures in place; return how many were padded (summed over parts)."""
    padded = 0
    pickup = _first_measure_is_pickup(score)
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
            if bar is None or (i == 0 and pickup) or i == len(measures) - 1:
                continue
            if i > 0 and m.get("implicit") == "yes":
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


def trim_overfull_measures(score: ET.Element) -> int:
    """Shorten a voice's last note where the voice runs past the bar line; return notes trimmed.

    The counterpart of padding: an extra flag or dot misread earlier in the measure would
    otherwise push every later measure late. Only the last note is shortened, and only when it
    is longer than the excess, so no note is dropped.
    """
    from shasheetreader.omr.rhythm_repair import scan_notes

    trimmed = 0
    for part in score.findall("part"):
        divisions, bar = 1, None
        measures = part.findall("measure")
        for i, m in enumerate(measures):
            for d in m.iter("divisions"):
                divisions = int(d.text)
            for t in m.iter("time"):
                beats, beat_type = t.findtext("beats"), t.findtext("beat-type")
                if beats and beat_type and beats.isdigit() and beat_type.isdigit():
                    bar = Fraction(int(beats) * 4, int(beat_type))
            if bar is None or i == len(measures) - 1:
                continue
            limit = bar * divisions
            if limit.denominator != 1:
                continue
            notes = scan_notes(m)
            last: dict[str, object] = {}
            for n in notes:
                last[n.voice] = n
            for n in last.values():
                excess = n.onset + n.duration - int(limit)
                if excess <= 0 or n.duration <= excess:
                    continue
                for el in (n.el, *n.chord_members):
                    el.find("duration").text = str(n.duration - excess)
                backup = next((el for el in list(m)[n.index + 1 :] if el.tag == "backup"), None)
                if backup is not None:
                    backup.find("duration").text = str(int(backup.findtext("duration")) - excess)
                trimmed += 1
    return trimmed
