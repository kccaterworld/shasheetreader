"""Repair a voice's rhythm from another voice on the same staff that fills the measure.

Choral voices sharing a staff mostly move together. OMR errors break that in recognizable ways:
two voices on one pitch are engraved as one notehead with one dot, and OMR gives the dot to only
one voice; or a flag or dot is missed on one voice's note. The faulty voice then comes out short
or long, and its later notes in the measure play early or late.

When a voice's measure is off by delta and a complete voice on the same staff has a note at the
same onset whose duration differs by exactly delta, the faulty note takes the partner's duration
(and type and dots). Same-pitch partners, the shared-notehead case, are preferred.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from fractions import Fraction
from xml.etree import ElementTree as ET


@dataclass
class ScannedNote:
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


def scan_notes(m: ET.Element) -> list[ScannedNote]:
    notes: list[ScannedNote] = []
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
                ScannedNote(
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


def _set_duration(note: ScannedNote, partner: ScannedNote) -> None:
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


def repair_voice_rhythms(score: ET.Element) -> int:
    """Fix voices whose measure is too short or long; return the number of notes changed."""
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
    for _ in range(6):  # each pass fixes at most one note per voice; positions then shift
        notes = scan_notes(m)
        ends: dict[str, int] = {}
        for n in notes:
            ends[n.voice] = max(ends.get(n.voice, 0), n.onset + n.duration)
        complete = {v for v, e in ends.items() if e == bar}
        changed = False
        for voice, end in ends.items():
            delta = bar - end  # >0: voice too short, <0: too long
            if delta == 0 or not complete:
                continue
            best = None
            for n in (x for x in notes if x.voice == voice):
                for o in notes:
                    aligned = o.staff == n.staff and o.onset == n.onset
                    if o.voice in complete and aligned and o.duration - n.duration == delta:
                        same_pitch = n.pitch is not None and o.pitch == n.pitch
                        # Prefer the shared-notehead case, then the earliest note.
                        if best is None or (same_pitch and not best[2]):
                            best = (n, o, same_pitch)
                if best and best[2]:
                    break
            if best is None:
                continue
            n, partner, _ = best
            _set_duration(n, partner)
            # Later voices in this measure start after a <backup>; keep them aligned.
            backup = next((el for el in list(m)[n.index + 1 :] if el.tag == "backup"), None)
            if backup is not None:
                backup.find("duration").text = str(int(backup.findtext("duration")) + delta)
            fixed += 1
            changed = True
        if not changed:
            break
    return fixed
