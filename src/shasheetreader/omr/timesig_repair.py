"""Correct time signatures that disagree with what the measures actually contain.

Audiveris sometimes misreads a time signature (6/8 as 9/8 on LilyPond scores). Each measure is
then laid out at the wrong length and every later note drifts. When most inner measures of a
time-signature region hold the same, different amount of music, and that amount is a whole
number of the signature's beat unit, the beat count is rewritten. If no time signature was
recognized at all, one is inferred from the measures and inserted.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from xml.etree import ElementTree as ET

from shasheetreader.omr.audiveris_collation import measure_length

MIN_AGREEMENT = 0.6  # share of inner measures that must agree on the actual length
COMMON_BEATS = {2, 3, 4, 6, 9, 12}  # beat counts we are willing to infer


@dataclass(frozen=True)
class TimeSigFix:
    measure: str  # number of the measure carrying the corrected <time>
    old: str  # e.g. "9/8"
    new: str


def _lengths_in_quarters(part: ET.Element) -> list[Fraction]:
    divisions = 1
    lengths = []
    for m in part.findall("measure"):
        for d in m.iter("divisions"):
            divisions = int(d.text)
        lengths.append(Fraction(measure_length(m), divisions))
    return lengths


def _insert_missing(parts: list[ET.Element], actual: list[Fraction]) -> TimeSigFix | None:
    """No time signature was recognized at all (e.g. a common-time "C" was missed): infer one."""
    inner = actual[1:-1]
    if len(inner) < 3:
        return None
    length, count = Counter(inner).most_common(1)[0]
    if length <= 0 or count < MIN_AGREEMENT * len(inner):
        return None
    for beat_type in (4, 8, 2):
        beats = length * beat_type / 4
        if beats.denominator == 1 and beats in COMMON_BEATS:
            break
    else:
        return None
    for part in parts:
        m = part.find("measure")
        attrs = m.find("attributes")
        if attrs is None:
            attrs = ET.Element("attributes")
            m.insert(1 if len(m) and m[0].tag == "print" else 0, attrs)
        # MusicXML order inside <attributes>: divisions, key, time, staves, clef...
        after = [i for i, el in enumerate(attrs) if el.tag in ("divisions", "key")]
        time = ET.Element("time")
        ET.SubElement(time, "beats").text = str(beats.numerator)
        ET.SubElement(time, "beat-type").text = str(beat_type)
        attrs.insert(after[-1] + 1 if after else 0, time)
    return TimeSigFix(parts[0].find("measure").get("number"), "none", f"{beats}/{beat_type}")


def repair_time_signatures(score: ET.Element) -> list[TimeSigFix]:
    parts = score.findall("part")
    if not parts:
        return []
    per_part = [_lengths_in_quarters(p) for p in parts]
    n = min(len(lengths) for lengths in per_part)
    # A measure's actual length is the longest voice content in any part.
    actual = [max(lengths[i] for lengths in per_part) for i in range(n)]

    first = parts[0].findall("measure")
    regions: list[tuple[int, ET.Element]] = [
        (i, t) for i, m in enumerate(first[:n]) for t in m.findall("attributes/time")
    ]
    if not regions:
        inserted = _insert_missing(parts, actual)
        return [inserted] if inserted else []
    fixes = []
    for r, (start, time_el) in enumerate(regions):
        stop = regions[r + 1][0] if r + 1 < len(regions) else n
        beats, beat_type = time_el.findtext("beats"), time_el.findtext("beat-type")
        if not (beats and beat_type and beats.isdigit() and beat_type.isdigit()):
            continue
        declared = Fraction(int(beats) * 4, int(beat_type))
        # Skip the region's first and the piece's last measure (pickups, final bars).
        inner = actual[start + 1 : min(stop, n - 1)]
        if len(inner) < 3:
            continue
        length, count = Counter(inner).most_common(1)[0]
        if length == declared or length <= 0 or count < MIN_AGREEMENT * len(inner):
            continue
        new_beats = length * int(beat_type) / 4
        if new_beats.denominator != 1 or new_beats not in COMMON_BEATS:
            continue
        number = first[start].get("number")
        for part in parts:
            for m in part.findall("measure"):
                if m.get("number") == number:
                    for t in m.findall("attributes/time"):
                        t.find("beats").text = str(new_beats.numerator)
        fixes.append(TimeSigFix(number, f"{beats}/{beat_type}", f"{new_beats}/{beat_type}"))
    return fixes
