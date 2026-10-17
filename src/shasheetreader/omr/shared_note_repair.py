"""Give a shared notehead's duration to both voices that sing it.

In closed score, two voices on the same pitch at the same time are engraved as one notehead
(stems up and down) with one augmentation dot. OMR often gives the dot to only one voice, so the
other voice gets the undotted value, comes up short, and its later notes in that measure play
early. When a voice is short by exactly the difference to a same-pitch, same-onset note in
another voice on the same staff, that note takes the partner's duration (and type and dots).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from fractions import Fraction
from xml.etree import ElementTree as ET


@dataclass
class _Note:
    el: ET.Element
    index: int  # position among the measure's children
    voice: str
    staff: str
    onset: int  # divisions from measure start
    duration: int
    pitch: tuple | None
    chord_members: list[ET.Element] = field(default_factory=list)


def _pitch(n: ET.Element) -> tuple | None:
    p = n.find("pitch")
    if p is None:
        return None
    return (p.findtext("step"), p.findtext("alter") or "0", p.findtext("octave"))


def _scan(m: ET.Element) -> list[_Note]:
    notes: list[_Note] = []
    pos = 0
    for i, el in enumerate(m):
        if el.tag == "backup":
            pos -= int(el.findtext("duration") or 0)
        elif el.tag == "forward":
            pos += int(el.findtext("duration") or 0)
        elif el.tag == "note":
            if el.find("grace") is not None:
                continue
            if el.find("chord") is not None and notes:
                notes[-1].chord_members.append(el)
                continue
            dur = int(el.findtext("duration") or 0)
            notes.append(
                _Note(
                    el,
                    i,
                    el.findtext("voice") or "1",
                    el.findtext("staff") or "1",
                    pos,
                    dur,
                    _pitch(el),
                )  # fmt: skip
            )
            pos += dur
    return notes


def _set_duration(note: _Note, partner: _Note) -> None:
    for el in (note.el, *note.chord_members):
        el.find("duration").text = str(partner.duration)
        for tag in ("type", "dot"):
            for old in el.findall(tag):
                el.remove(old)
        # Insert type/dots where MusicXML expects them: after voice (or duration).
        anchor = el.find("voice") if el.find("voice") is not None else el.find("duration")
        at = list(el).index(anchor) + 1
        for new in [*partner.el.findall("type"), *partner.el.findall("dot")]:
            el.insert(at, copy.deepcopy(new))
            at += 1


def repair_shared_notes(score: ET.Element) -> int:
    """Fix voices that lost a shared notehead's dot; return the number of notes changed."""
    fixed = 0
    for part in score.findall("part"):
        divisions, bar = 1, None
        for m in part.findall("measure"):
            for d in m.iter("divisions"):
                divisions = int(d.text)
            for t in m.iter("time"):
                beats, beat_type = t.findtext("beats"), t.findtext("beat-type")
                if beats and beat_type and beats.isdigit() and beat_type.isdigit():
                    bar = Fraction(int(beats) * 4, int(beat_type))
            if bar is None:
                continue
            fixed += _repair_measure(m, int(bar * divisions))
    return fixed


def _repair_measure(m: ET.Element, bar: int) -> int:
    fixed = 0
    for _ in range(4):  # each pass fixes at most one note per voice; positions then shift
        notes = _scan(m)
        ends: dict[str, int] = {}
        for n in notes:
            ends[n.voice] = max(ends.get(n.voice, 0), n.onset + n.duration)
        changed = False
        for voice, end in ends.items():
            short = bar - end
            if short <= 0:
                continue
            for n in (x for x in notes if x.voice == voice and x.pitch):
                partner = next(
                    (o for o in notes
                     if o.voice != voice and o.staff == n.staff and o.onset == n.onset
                     and o.pitch == n.pitch and o.duration - n.duration == short),
                    None,
                )  # fmt: skip
                if partner is None:
                    continue
                _set_duration(n, partner)
                # Later voices in this measure start after a <backup>; keep them aligned.
                backup = next((el for el in list(m)[n.index + 1 :] if el.tag == "backup"), None)
                if backup is not None:
                    backup.find("duration").text = str(int(backup.findtext("duration")) + short)
                fixed += 1
                changed = True
                break
        if not changed:
            break
    return fixed
