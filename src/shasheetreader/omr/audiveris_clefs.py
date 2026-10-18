"""Detect octave-treble ("tenor") clefs that Audiveris reads as plain treble clefs, and fix them.

Audiveris exports a treble clef with a small "8" below it as an ordinary G clef, which puts every
note on that staff an octave too high. Its .omr book keeps each clef's bounding box, the staff
lines and the binarized page image. A plain G clef's tail ends about 1.5 interlines below the
bottom staff line; with the "8" underneath, attached or separate, ink continues to about 2.5.
Measured on the Mutopia corpus: plain clefs reached at most 1.6, octave clefs at least 2.44.

Scanning blurs the "8" away at its edges, which pulls that depth down to about 1.9 — below the
threshold, so the clef reads as plain and the whole part sounds an octave too high. (Measured on
the degraded corpus: octave clefs fell from a median 2.57 to 2.33, and two pieces lost detection
entirely.) Depth alone therefore cannot be trusted near the boundary, so a borderline depth has
to be corroborated by ink *mass* in the band where only an "8" can sit: below a plain clef's tail
and above the lyrics. Deep ink on its own is still conclusive.

Detections are combined per staff across systems by majority vote. A treble staff labelled
"Tenor", "T." and so on is treated as octave-down regardless, since many editions leave the
"8" implied.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from PIL import Image

INK_THRESHOLD = 128
OCTAVE_DEPTH = 2.0  # interlines of ink below the bottom staff line that signal an "8" on its own
BORDERLINE_DEPTH = 1.6  # below this, there is no "8" at all; between the two, mass decides
OCTAVE_MASS = 0.02  # share of the band below that must be ink to confirm a borderline depth
BAND = (1.75, 2.9)  # interlines below the staff where an "8" sits, clear of a plain clef's tail


@dataclass(frozen=True)
class ClefSighting:
    system: int  # index over all systems of the book, in order
    part: int  # physical part index within the system
    staff: int  # 1-based staff number within the part
    has_eight: bool


def ink_depth_below(
    img: Image.Image, bounds: tuple[int, int, int, int], bottom_line_y: int, interline: int
) -> float:
    """How far (in interlines) ink continues below the bottom staff line under a clef's centre.

    Scans a one-interline-wide band down from the bottom line and stops at the first blank run
    longer than about a third of an interline, so lyrics further down are not counted.
    """
    x, _, w, _ = bounds
    centre = x + w / 2
    cols = range(
        max(0, int(centre - 0.5 * interline)), min(img.width, int(centre + 0.5 * interline) + 1)
    )
    px = img.load()
    last, gap, y = bottom_line_y, 0, bottom_line_y
    while y < min(img.height, bottom_line_y + 4 * interline):
        if any(px[c, y] < INK_THRESHOLD for c in cols):
            last, gap = y, 0
        else:
            gap += 1
            if gap > 0.35 * interline:
                break
        y += 1
    return (last - bottom_line_y) / interline


def ink_mass_below(
    img: Image.Image,
    bounds: tuple[int, int, int, int],
    bottom_line_y: int,
    interline: int,
    band: tuple[float, float] = BAND,
) -> float:
    """Share of ink in the box under a clef where an "8" would be, and nothing else should be.

    Blur moves ink around but does not remove it, so this survives scanning better than following
    a connected trail downwards does.
    """
    x, _, w, _ = bounds
    centre = x + w / 2
    half = 0.55 * interline
    cols = range(max(0, int(centre - half)), min(img.width, int(centre + half) + 1))
    rows = range(
        max(0, int(bottom_line_y + band[0] * interline)),
        min(img.height, int(bottom_line_y + band[1] * interline) + 1),
    )
    if not len(cols) or not len(rows):
        return 0.0
    px = img.load()
    return sum(1 for y in rows for c in cols if px[c, y] < INK_THRESHOLD) / (len(cols) * len(rows))


def has_octave_eight(depth: float, mass: float) -> bool:
    """Deep ink is conclusive; a borderline depth needs ink where only an "8" can be."""
    return depth >= OCTAVE_DEPTH or (depth >= BORDERLINE_DEPTH and mass >= OCTAVE_MASS)


def line_y_at(points: list[tuple[float, float]], x: float) -> float:
    """Height of a staff line at one x, interpolating between the points Audiveris recorded.

    A scanned page is never quite straight: a 0.7 degree skew moves a staff line by over an
    interline across the page. Taking the line's lowest point as "the" bottom line then starts
    the search below the clef entirely, and every clef reads as plain.
    """
    ordered = sorted(points)
    if not ordered:
        raise ValueError("staff line has no points")
    if x <= ordered[0][0]:
        return ordered[0][1]
    for (x0, y0), (x1, y1) in zip(ordered, ordered[1:], strict=False):
        if x <= x1:
            return y0 if x1 == x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return ordered[-1][1]


def find_clef_sightings(omr: Path) -> list[ClefSighting]:
    """Every plain G clef that starts a staff, per system, with whether an "8" hangs below it."""
    sightings = []
    system_index = 0
    with zipfile.ZipFile(omr) as z:
        book = ET.fromstring(z.read("book.xml"))
        for sheet in book.findall("sheet"):
            n = sheet.get("number")
            sheet_xml = ET.fromstring(z.read(f"sheet#{n}/sheet#{n}.xml"))
            img = Image.open(io.BytesIO(z.read(f"sheet#{n}/BINARY.png"))).convert("L")
            interline = int(sheet_xml.find(".//scale/interline").get("main"))
            staff_pos: dict[str, tuple[int, int, int]] = {}
            bottom_line: dict[str, list[tuple[float, float]]] = {}
            n_systems = 0
            for s, system in enumerate(sheet_xml.iter("system")):
                n_systems += 1
                for p, part in enumerate(system.findall("part")):
                    for k, staff in enumerate(part.findall("staff"), start=1):
                        staff_pos[staff.get("id")] = (system_index + s, p, k)
                        lines = staff.findall("lines/line")
                        if lines:
                            bottom_line[staff.get("id")] = [
                                (float(pt.get("x")), float(pt.get("y")))
                                for pt in lines[-1].findall("point")
                            ]
            # The leftmost clef on each staff is the system-start clef.
            first_clef: dict[str, ET.Element] = {}
            for clef in sheet_xml.iter("clef"):
                st, b = clef.get("staff"), clef.find("bounds")
                if st not in staff_pos or b is None:
                    continue
                if st not in first_clef or int(b.get("x")) < int(
                    first_clef[st].find("bounds").get("x")
                ):
                    first_clef[st] = clef
            for st, clef in first_clef.items():
                if clef.get("shape") != "G_CLEF" or st not in bottom_line:
                    continue
                b = clef.find("bounds")
                bounds = tuple(int(b.get(k)) for k in ("x", "y", "w", "h"))
                # Measure from the staff line where the clef actually sits, not where it ends.
                line_y = round(line_y_at(bottom_line[st], bounds[0] + bounds[2] / 2))
                depth = ink_depth_below(img, bounds, line_y, interline)
                mass = ink_mass_below(img, bounds, line_y, interline)
                sys_i, part_i, staff_i = staff_pos[st]
                sightings.append(
                    ClefSighting(sys_i, part_i, staff_i, has_octave_eight(depth, mass))
                )
            system_index += n_systems
    return sightings


_TENOR_WORDS = {"t", "ten", "tenor", "tenors", "tenore", "tenori", "tenöre", "ténor", "ténors"}
_NUMBERING = {"i", "ii", "iii", "iv", "und", "and", "et", "e"}


def is_tenor_name(name: str | None) -> bool:
    """'Tenor', 'T.', 'T1', 'Tenor I, II', 'Ten. 2' and similar."""
    words = [w for w in re.findall(r"[^\W\d_]+", (name or "").lower()) if w not in _NUMBERING]
    return bool(words) and all(w in _TENOR_WORDS for w in words)


def octave_staves(
    sightings: list[ClefSighting],
    mapping: list[list[int]],
    part_names: dict[int, str],
) -> set[tuple[int, int]]:
    """(canonical part index, staff number) pairs to treat as octave-treble clef staves."""
    votes: dict[tuple[int, int], list[bool]] = defaultdict(list)
    for s in sightings:
        if s.system < len(mapping) and s.part < len(mapping[s.system]):
            votes[(mapping[s.system][s.part], s.staff)].append(s.has_eight)
    # A treble staff labelled as tenor sounds an octave down even when the "8" is not printed.
    return {
        key
        for key, seen in votes.items()
        if sum(seen) * 2 > len(seen) or is_tenor_name(part_names.get(key[0]))
    }


def apply_octave_clefs(score: ET.Element, staves: set[tuple[int, int]]) -> int:
    """Lower notes on the given staves by an octave and mark their G clefs; return notes moved."""
    moved = 0
    for c, part in enumerate(score.findall("part")):
        targets = {k for pc, k in staves if pc == c}
        if not targets:
            continue
        for clef in part.iter("clef"):
            if int(clef.get("number", "1")) in targets and clef.findtext("sign") == "G":
                oc = clef.find("clef-octave-change")
                if oc is None:
                    oc = ET.SubElement(clef, "clef-octave-change")
                oc.text = "-1"
        for n in part.iter("note"):
            if int(n.findtext("staff") or "1") not in targets:
                continue
            octave = n.find("pitch/octave")
            if octave is not None:
                octave.text = str(int(octave.text) - 1)
                moved += 1
    return moved
