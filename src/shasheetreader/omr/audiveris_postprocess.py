"""Fix known Audiveris export problems.

Order: part collation, octave clefs, time signatures, voice rhythms, then trimming
and padding of measures that are still too long or short.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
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
        return ET.fromstring(z.read(name))


def movement_number(mxl: Path) -> int:
    """1 for "score.mxl" and "score.mvt1.mxl", 10 for "score.mvt10.mxl"."""
    found = re.search(r"\.mvt(\d+)$", mxl.stem)
    return int(found.group(1)) if found else 1


def movement_files(folder: Path) -> list[Path]:
    """Audiveris's MusicXML exports in a folder, in movement order (mvt10 after mvt9)."""
    return sorted(folder.glob("*.mxl"), key=movement_number)


def postprocess(mxls: list[Path] | Path, omr: Path, dest: Path) -> PostprocessReport:
    """Write corrected MusicXML to dest, joining all movements into one score.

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
