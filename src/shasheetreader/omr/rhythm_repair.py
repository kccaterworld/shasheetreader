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


def _bar_states(part: ET.Element) -> list[tuple[ET.Element, int, int | None]]:
    """(measure, divisions, bar length in divisions or None) for each measure of a part."""
    divisions, bar, out = 1, None, []
    for m in part.findall("measure"):
        for d in m.iter("divisions"):
            divisions = int(d.text)
        for t in m.iter("time"):
            beats, beat_type = t.findtext("beats"), t.findtext("beat-type")
            if beats and beat_type and beats.isdigit() and beat_type.isdigit():
                bar = Fraction(int(beats) * 4, int(beat_type))
        length = bar * divisions if bar is not None else None
        out.append((m, divisions, int(length) if length and length.denominator == 1 else None))
    return out


def _complete_notes(m: ET.Element, bar: int) -> list[ScannedNote]:
    notes = scan_notes(m)
    ends: dict[str, int] = {}
    for n in notes:
        ends[n.voice] = max(ends.get(n.voice, 0), n.onset + n.duration)
    return [n for n in notes if ends[n.voice] == bar]


def repair_voice_rhythms(score: ET.Element) -> int:
    """Fix voices whose measure is too short or long; return the number of notes changed.

    Partners come from complete voices on the same staff first; failing that, from complete
    voices in other parts at the same measure (choral voices across staves usually share
    rhythm too).
    """
    parts = [_bar_states(p) for p in score.findall("part")]
    fixed = 0
    for states in parts:
        for m, _, bar in states:
            if bar is not None:
                fixed += _repair_measure(m, bar)
    for pi, states in enumerate(parts):
        for i, (m, divisions, bar) in enumerate(states):
            if bar is None:
                continue
            extra = []
            for pj, other in enumerate(parts):
                if pj == pi or i >= len(other) or other[i][2] is None:
                    continue
                om, odiv, obar = other[i]
                for n in _complete_notes(om, obar):
                    onset, dur = (
                        Fraction(n.onset * divisions, odiv),
                        Fraction(n.duration * divisions, odiv),
                    )
                    if onset.denominator == dur.denominator == 1:
                        extra.append(
                            ScannedNote(n.el, -1, "other", "other", int(onset), int(dur), n.pitch)
                        )
            if extra:
                fixed += _repair_measure(m, bar, extra)
    return fixed


def _repair_measure(m: ET.Element, bar: int, extra: list[ScannedNote] = ()) -> int:
    """Repair voices in one measure; `extra` holds complete-voice notes from other parts."""
    fixed = 0
    for _ in range(6):  # each pass fixes at most one note per voice; positions then shift
        notes = scan_notes(m)
        ends: dict[str, int] = {}
        for n in notes:
            ends[n.voice] = max(ends.get(n.voice, 0), n.onset + n.duration)
        complete = {v for v, e in ends.items() if e == bar}
        own = [o for o in notes if o.voice in complete]
        changed = False
        for voice, end in ends.items():
            delta = bar - end  # >0: voice too short, <0: too long
            if delta == 0:
                continue
            best = None  # (rank, note, partner); lower rank is better
            for n in (x for x in notes if x.voice == voice):
                for rank_base, pool, same_staff in ((0, own, True), (2, extra, False)):
                    for o in pool:
                        aligned = o.onset == n.onset and (not same_staff or o.staff == n.staff)
                        if aligned and o.duration - n.duration == delta:
                            # Prefer the shared-notehead case, then this staff, then earliest.
                            same_pitch = n.pitch is not None and o.pitch == n.pitch
                            rank = rank_base + (0 if same_pitch else 1)
                            if best is None or rank < best[0]:
                                best = (rank, n, o)
            if best is None:
                continue
            _, n, partner = best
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
