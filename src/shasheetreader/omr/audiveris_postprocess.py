"""Fix known Audiveris export problems.

Order: part collation, octave clefs, time signatures, voice rhythms, then trimming
and padding of measures that are still too long or short.
"""

from __future__ import annotations

import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree as ET

from shasheetreader.omr.audiveris_clefs import (
    apply_octave_clefs,
    find_clef_sightings,
    octave_staves,
)
from shasheetreader.omr.audiveris_collation import (
    CollationError,
    collate,
    fragment_count,
    join_movements,
    merge_parts,
    read_book_movements,
    split_fragments,
    with_lines,
)
from shasheetreader.omr.measure_padding import pad_short_measures, trim_overfull_measures
from shasheetreader.omr.rhythm_repair import repair_voice_rhythms
from shasheetreader.omr.timesig_repair import TimeSigFix, repair_time_signatures


@dataclass
class PostprocessReport:
    raw_parts: int
    parts: int
    octave_staves: list[tuple[int, int]]  # (part index, staff number) lowered an octave
    notes_lowered: int
    time_signature_fixes: list[TimeSigFix]
    rhythm_notes_fixed: int
    measures_padded: int
    notes_trimmed: int
    movements: int = 1
    collation_failures: list[str] = field(default_factory=list)  # movements kept as exported


def read_mxl(mxl: Path) -> ET.Element:
    with zipfile.ZipFile(mxl) as z:
        name = next(n for n in z.namelist() if not n.startswith("META-INF"))
        score = ET.fromstring(z.read(name))
    repair_zero_divisions(score)
    return score


def last_time(score: ET.Element) -> tuple[str, str] | None:
    """The time signature in force at a score's end, as (beats, beat-type)."""
    found = None
    for t in score.findall("part[1]/measure/attributes/time"):
        if t.findtext("beats") and t.findtext("beat-type"):
            found = (t.findtext("beats"), t.findtext("beat-type"))
    return found


def carry_time(score: ET.Element, time: tuple[str, str]) -> None:
    """Give a score that starts without a time signature the one carried into it."""
    parts = score.findall("part")
    if not parts or parts[0].find("measure/attributes/time") is not None:
        return
    for part in parts:
        m = part.find("measure")
        if m is None:
            continue
        attrs = m.find("attributes")
        if attrs is None:
            attrs = ET.Element("attributes")
            m.insert(1 if len(m) and m[0].tag == "print" else 0, attrs)
        # MusicXML order inside <attributes>: divisions, key, time, staves, clef...
        after = [i for i, el in enumerate(attrs) if el.tag in ("divisions", "key")]
        el = ET.Element("time")
        ET.SubElement(el, "beats").text, ET.SubElement(el, "beat-type").text = time
        attrs.insert(after[-1] + 1 if after else 0, el)


_QUARTERS = {"whole": 4, "half": 2, "quarter": 1, "eighth": Fraction(1, 2), "16th": Fraction(1, 4)}


def repair_zero_divisions(score: ET.Element) -> int:
    """Rescale measures that Audiveris gave <divisions>0</divisions>; give how many.

    It counts durations in units of the shortest note and writes how many units make a quarter,
    rounded down: where the shortest note is a half, that is 0, and the score cannot be read.
    Each note's written type says what a unit is (a half note lasting 1: half a quarter's
    count), so those measures' durations are scaled to whole quarters, at one division each.
    """
    fixed = 0
    for part in score.findall("part"):
        zero, governed = False, []
        for m in part.findall("measure"):
            for d in m.iter("divisions"):
                zero = (d.text or "").strip() == "0"
                if zero:
                    d.text = "1"
            if zero:
                governed.append(m)
        if not governed:
            continue
        scales = Counter(
            Fraction(_QUARTERS[n.findtext("type")], int(n.findtext("duration")))
            for m in governed
            for n in m.iter("note")
            if n.findtext("type") in _QUARTERS
            and n.find("dot") is None
            and n.find("time-modification") is None
            and int(n.findtext("duration") or 0) > 0
        )
        scale = scales.most_common(1)[0][0] if scales else Fraction(1)
        if scale.denominator != 1:
            scale = Fraction(1)
        for m in governed:
            for el in m.iter("duration"):
                el.text = str(int(el.text) * scale.numerator)
        fixed += len(governed)
    return fixed


def movement_number(mxl: Path) -> int:
    """1 for "score.mxl" and "score.mvt1.mxl", 10 for "score.mvt10.mxl"."""
    found = re.search(r"\.mvt(\d+)$", mxl.stem)
    return int(found.group(1)) if found else 1


def movement_files(folder: Path) -> list[Path]:
    """Audiveris's MusicXML exports in a folder, in movement order (mvt10 after mvt9)."""
    return sorted(folder.glob("*.mxl"), key=movement_number)


def postprocess(
    mxls: list[Path] | Path, omr: Path, dest: Path, time: tuple[str, str] | None = None
) -> PostprocessReport:
    """Write corrected MusicXML to dest, joining all movements into one score.

    time is the time signature in force where these pages start, when they continue a piece
    read in parts: a score prints it once, so later pages would have none.

    Raises CollationError if the book and export disagree for a one-movement score, or if the
    movement count doesn't match. A movement that fails on its own is kept as exported and
    listed in collation_failures, so the rest of the piece still benefits.
    """
    mxls = [mxls] if isinstance(mxls, Path) else sorted(mxls, key=movement_number)
    movements = read_book_movements(omr)
    if len(movements) != len(mxls):
        raise CollationError(f"{len(mxls)} movements exported vs {len(movements)} in book")
    merged_movements, collated, failures = [], [], []
    raw_parts = 0
    for k, (mxl, systems) in enumerate(zip(mxls, movements, strict=True)):
        score = read_mxl(mxl)
        raw_parts = max(raw_parts, len(score.findall("part")))
        systems = with_lines(score, systems)  # a staff two singers share, in closed score
        try:
            merged_movements.append(merge_parts(score, systems))
            # Clefs are seen on Audiveris's own systems, split ones too.
            collated.append(split_fragments(systems, collate(systems)))
        except CollationError as exc:
            if len(mxls) == 1:
                raise
            failures.append(f"movement {k + 1}: {exc}")
            merged_movements.append(score)
            # Its parts are unknown: no clef votes.
            collated.append([[] for system in systems for _ in range(fragment_count(system))])
    joined, join_map = join_movements(merged_movements)
    # Octave clefs are voted on over the whole piece: one movement's handful of systems is too
    # few votes to overrule the rest.
    system_map = [
        [join_map[k][c] for c in parts] for k, local in enumerate(collated) for parts in local
    ]
    names = {i: sp.findtext("part-name") or "" for i, sp in enumerate(joined.iter("score-part"))}
    staves = octave_staves(find_clef_sightings(omr), system_map, names)
    lowered = apply_octave_clefs(joined, staves)
    if time:
        carry_time(joined, time)
    ts_fixes = repair_time_signatures(joined)
    rhythm = repair_voice_rhythms(joined)
    trimmed = trim_overfull_measures(joined)
    padded = pad_short_measures(joined)  # after time-signature repair: it uses bar lengths
    ET.ElementTree(joined).write(dest, encoding="utf-8", xml_declaration=True)
    return PostprocessReport(
        raw_parts=raw_parts,
        parts=len(joined.findall("part")),
        octave_staves=sorted(staves),
        notes_lowered=lowered,
        time_signature_fixes=ts_fixes,
        rhythm_notes_fixed=rhythm,
        measures_padded=padded,
        notes_trimmed=trimmed,
        movements=len(mxls),
        collation_failures=failures,
    )
