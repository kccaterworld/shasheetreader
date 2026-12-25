"""Staves and the lines on them, in MusicXML: two singers' lines on one staff, two staves in one
part.

A choral score often prints sopranos and altos on one staff, and tenors and basses on another,
in some systems, and gives each section a staff of its own in others. Where the two share a
staff they share stems where their rhythms agree (chords) and have a voice each where they part.

The engine may also read the two staves of one part (a piano's hands) as two parts of a staff
each, in some systems: stack puts them back together.
"""

from __future__ import annotations

import copy
from collections import defaultdict
from xml.etree import ElementTree as ET

_STEPS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
# Where pitches start together at this share of a staff's attacks, two singers share it. A
# singer's own staff divides now and then (under 10% of attacks on the real scans); two
# singers in closed score sound apart at most attacks, unless they sing in unison throughout.
TWO_LINES_SHARE = 0.25
# And at least this many times: a misread bar with a stray note over the line is not a singer.
TWO_LINES_MIN = 4


def midi(note: ET.Element) -> int:
    pitch = note.find("pitch")
    if pitch is None:
        return -1
    step, octave = pitch.findtext("step") or "C", int(pitch.findtext("octave") or 4)
    return 12 * (octave + 1) + _STEPS.get(step, 0) + int(float(pitch.findtext("alter") or 0))


def two_lines(total: int, together: int) -> bool:
    """Whether a staff whose notes start total times, together times with two pitches or more,
    carries two singers' lines (see attacks)."""
    return together >= max(TWO_LINES_MIN, TWO_LINES_SHARE * total)


def attacks(measures: list[ET.Element]) -> tuple[int, int]:
    """How many times notes start on a staff, and how many of those start two pitches or more."""
    total = together = 0
    for m in measures:
        at: dict[int, set[int]] = defaultdict(set)
        position = last = 0
        for el in m:
            if el.tag == "note":
                if el.find("grace") is not None:
                    continue
                if el.find("chord") is not None:
                    start = last
                else:
                    start = last = position
                    position += int(el.findtext("duration") or 0)
                if el.find("pitch") is not None:
                    at[start].add(midi(el))
            elif el.tag == "backup":
                position -= int(el.findtext("duration") or 0)
            elif el.tag == "forward":
                position += int(el.findtext("duration") or 0)
        total += len(at)
        together += sum(1 for pitches in at.values() if len(pitches) > 1)
    return total, together


def keep_line(measure: ET.Element, upper: bool) -> ET.Element:
    """The upper or lower singer's part of a measure on a staff two singers share.

    Where each has a voice, that is the higher or lower voice; where they share stems, the top
    or bottom note of each chord (a single note is both singers', in unison). The other voice's
    notes become forwards, so everything keeps its time.
    """
    m = copy.deepcopy(measure)
    voices: dict[str, list[int]] = defaultdict(list)
    for n in m.iter("note"):
        voices[n.findtext("voice") or "1"].append(midi(n))
    keep = None
    if len(voices) > 1:
        pitched = {v: [p for p in ps if p >= 0] for v, ps in voices.items()}
        if all(pitched.values()):  # the higher-sounding voice is the upper singer's
            order = sorted(voices, key=lambda v: -sum(pitched[v]) / len(pitched[v]))
        else:  # one voice only rests here: voice 1 is written stems up, for the upper singer
            order = sorted(voices, key=lambda v: int(v) if v.isdigit() else 0)
        keep = order[0] if upper else order[-1]

    out = ET.Element(m.tag, m.attrib)
    chord: list[ET.Element] = []

    def flush() -> None:
        if not chord:
            return
        head = chord[0]
        if keep is not None and (head.findtext("voice") or "1") != keep:
            if head.find("grace") is None:
                forward = ET.SubElement(out, "forward")
                ET.SubElement(forward, "duration").text = head.findtext("duration") or "0"
        else:
            pitched = [n for n in chord if n.find("pitch") is not None]
            kept = head
            if len(pitched) > 1:
                kept = (max if upper else min)(pitched, key=midi)
                if kept is not head:
                    if (mark := kept.find("chord")) is not None:
                        kept.remove(mark)
                    if kept.find("lyric") is None:
                        kept.extend(copy.deepcopy(lyric) for lyric in head.findall("lyric"))
            out.append(kept)
        chord.clear()

    for el in m:
        if el.tag == "note" and el.find("chord") is not None and chord:
            chord.append(el)
            continue
        flush()
        if el.tag == "note":
            chord.append(el)
        else:
            out.append(el)
    flush()
    return out


# What may follow <staff> in a note, and <staves> in attributes, in MusicXML's order.
_AFTER_STAFF = ("beam", "notations", "lyric", "play", "listen")
_AFTER_STAVES = ("part-symbol", "instruments", "clef", "staff-details", "transpose")


def _place(parent: ET.Element, child: ET.Element, before: tuple[str, ...]) -> None:
    at = next((i for i, el in enumerate(parent) if el.tag in before), len(parent))
    parent.insert(at, child)


def _set_staff(el: ET.Element, staff: int, before: tuple[str, ...]) -> None:
    mark = el.find("staff")
    if mark is None:
        mark = ET.Element("staff")
        _place(el, mark, before)
    mark.text = str(staff)


def _end(measure: ET.Element) -> int:
    """Where a measure's music leaves off: its notes, backups and forwards in order."""
    position = 0
    for el in measure:
        if el.tag == "note" and el.find("chord") is None and el.find("grace") is None:
            position += int(el.findtext("duration") or 0)
        elif el.tag == "backup":
            position -= int(el.findtext("duration") or 0)
        elif el.tag == "forward":
            position += int(el.findtext("duration") or 0)
    return position


def _opening_attributes(measure: ET.Element) -> ET.Element | None:
    """The attributes a measure starts with, before its first note, if any."""
    for el in measure:
        if el.tag == "note":
            return None
        if el.tag == "attributes":
            return el
    return None


def stack(upper: ET.Element, lower: ET.Element) -> ET.Element:
    """One measure of a two-staff part from its two staves' measures, read as two parts.

    The upper staff's music, then a backup, then the lower's as staff 2, its voices numbered
    after the upper's. The lower measure's opening clef joins the upper's opening attributes as
    clef 2; its later attributes, directions and notes keep their places in its music. Barlines
    and layout are the upper's. Both are read in the same divisions, as the engine writes a page.
    """
    out = copy.deepcopy(upper)
    for el in out:
        if el.tag == "note":
            _set_staff(el, 1, _AFTER_STAFF)
        elif el.tag == "direction":
            _set_staff(el, 1, ("sound", "listening"))
        elif el.tag == "attributes":
            for clef in el.findall("clef"):
                clef.set("number", "1")
    voices = [int(v) for n in out.iter("note") if (v := n.findtext("voice") or "1").isdigit()]
    shift = max([4, *voices])
    head = _opening_attributes(out)
    lower = copy.deepcopy(lower)
    opening = _opening_attributes(lower)
    if opening is not None and opening.find("clef") is not None and head is None:
        head = ET.Element("attributes")
        out.insert(1 if len(out) and out[0].tag == "print" else 0, head)
    if head is not None and head.find("staves") is None:
        staves = ET.Element("staves")
        staves.text = "2"
        _place(head, staves, _AFTER_STAVES)
    if (end := _end(out)) > 0:
        ET.SubElement(ET.SubElement(out, "backup"), "duration").text = str(end)
    for el in lower:
        if el.tag in ("print", "barline", "sound"):
            continue
        if el.tag == "attributes":
            for clef in el.findall("clef"):
                clef.set("number", "2")
            if el is opening:
                if head is not None:
                    for clef in el.findall("clef"):
                        _place(head, clef, ("staff-details", "transpose"))
                continue
        elif el.tag == "note":
            voice = el.find("voice")
            if voice is not None and (voice.text or "").isdigit():
                voice.text = str(int(voice.text) + shift)
            _set_staff(el, 2, _AFTER_STAFF)
        elif el.tag == "direction":
            _set_staff(el, 2, ("sound", "listening"))
        out.append(el)
    return out
