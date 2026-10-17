"""Fix known Audiveris export problems.

Order: part collation, octave clefs, time signatures, voice rhythms, then trimming
and padding of measures that are still too long or short.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from shasheetreader.omr.audiveris_clefs import (
    apply_octave_clefs,
    find_clef_sightings,
    octave_staves,
)
from shasheetreader.omr.audiveris_collation import collate, merge_parts, read_book_systems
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


def read_mxl(mxl: Path) -> ET.Element:
    with zipfile.ZipFile(mxl) as z:
        name = next(n for n in z.namelist() if not n.startswith("META-INF"))
        return ET.fromstring(z.read(name))


def postprocess(mxl: Path, omr: Path, dest: Path) -> PostprocessReport:
    """Write corrected MusicXML to dest. Raises CollationError if the book and export disagree."""
    score = read_mxl(mxl)
    systems, _ = read_book_systems(omr)
    merged = merge_parts(score, systems)
    names = {i: sp.findtext("part-name") or "" for i, sp in enumerate(merged.iter("score-part"))}
    staves = octave_staves(find_clef_sightings(omr), collate(systems), names)
    lowered = apply_octave_clefs(merged, staves)
    ts_fixes = repair_time_signatures(merged)
    rhythm = repair_voice_rhythms(merged)
    trimmed = trim_overfull_measures(merged)
    padded = pad_short_measures(merged)  # after time-signature repair: it uses bar lengths
    ET.ElementTree(merged).write(dest, encoding="utf-8", xml_declaration=True)
    return PostprocessReport(
        raw_parts=len(score.findall("part")),
        parts=len(merged.findall("part")),
        octave_staves=sorted(staves),
        notes_lowered=lowered,
        time_signature_fixes=ts_fixes,
        rhythm_notes_fixed=rhythm,
        measures_padded=padded,
        notes_trimmed=trimmed,
    )
