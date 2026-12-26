"""Pad inner measures that OMR left short, so one misread measure doesn't shift the rest.

A measure lasts as long as its time signature says, however much music was recognized in it.
When OMR drops a note or a dot, the measure comes out short, and every later note would play
early. Appending an invisible rest restores its length and keeps the error local.
Measures that are short in every part at the start, the end, or beside a repeat sign or double
bar are written short on purpose (pickups and their completions) and are left alone.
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


def _bar_states(part: ET.Element) -> list[tuple[ET.Element, int, Fraction | None]]:
    """(measure, divisions, bar length in quarters or None) for each measure of a part."""
    divisions, bar, out = 1, None, []
    for m in part.findall("measure"):
        for d in m.iter("divisions"):
            divisions = int(d.text)
        for t in m.iter("time"):
            beats, beat_type = t.findtext("beats"), t.findtext("beat-type")
            if beats and beat_type and beats.isdigit() and beat_type.isdigit():
                bar = Fraction(int(beats) * 4, int(beat_type))
        out.append((m, divisions, bar))
    return out


def _at_section_boundary(m: ET.Element, following: ET.Element | None) -> bool:
    """Repeat signs or double bars around a measure, where partial measures are written."""
    for bl in m.findall("barline"):
        if bl.get("location", "right") == "right" and (
            bl.find("repeat") is not None
            or bl.findtext("bar-style") in ("light-heavy", "light-light")
        ):
            return True
    if following is not None:
        for bl in following.findall("barline"):
            if bl.get("location") == "left" and bl.find("repeat") is not None:
                return True
    return False


def pad_short_measures(score: ET.Element) -> int:
    """Pad short measures in place; return how many were padded (summed over parts).

    A measure that is short in every part is written that way when it is the first (pickup),
    the last, or next to a repeat sign or double bar (completing a pickup), and is left alone.
    Otherwise a part that is short merely lost notes, and is padded.
    """
    parts = [_bar_states(p) for p in score.findall("part")]
    n = min((len(states) for states in parts), default=0)

    def fills(m: ET.Element, divisions: int, bar: Fraction | None) -> bool:
        return bar is not None and _timing(m)[1] >= bar * divisions

    # Does any part fill measure i? If so, a short part there lost notes.
    filled = [any(fills(*states[i]) for states in parts) for i in range(n)]
    padded = 0
    for states in parts:
        for i, (m, divisions, bar) in enumerate(states):
            if bar is None or i >= n:
                continue
            following = states[i + 1][0] if i + 1 < len(states) else None
            intentional = i in (0, n - 1) or _at_section_boundary(m, following)
            if not filled[i] and (intentional or m.get("implicit") == "yes"):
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
    """Shorten a voice's last note where the voice runs past the bar line; return how many
    pitched notes were shortened.

    The counterpart of padding: an extra flag or dot misread earlier in the measure would
    otherwise push every later measure late. Only the last note is shortened, and only when it
    is longer than the excess, so no note is dropped. Rests and drums are shortened too but not
    counted: nobody sings them, and the count is a sign of misreading worth a report.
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
                trimmed += n.el.find("pitch") is not None
    return trimmed
