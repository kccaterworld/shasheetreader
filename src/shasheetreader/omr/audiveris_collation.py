"""Re-collate Audiveris parts across systems.

Audiveris links a staff on system N to a part on system 1 only when the OCR'd names match
exactly, so "S." on later systems never joins "Soprano" and the export grows one MusicXML part
per label spelling. Its .omr book records which physical parts each system really contains, in
top-to-bottom order; this module uses that to map every system's parts onto the parts of a
reference system and rewrites the MusicXML so each part is one continuous line.

A system Audiveris split in two (see system_joins) is put back together first.
"""

from __future__ import annotations

import copy
import io
import math
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
from PIL import Image

from shasheetreader.omr.printed_labels import PrintedText, Span, staff_labels
from shasheetreader.omr.system_joins import joined_at_left


@dataclass(frozen=True)
class PhysicalPart:
    name: str | None
    logical_id: int
    staff_count: int
    # Where the part sits: its first staff's top line, in interlines below the system's first
    # staff, and that staff's clef ("G", "F", "C" or "P" for percussion). Read from the book's
    # sheets; None when unknown (a MusicXML layout has neither).
    offset: float | None = None
    clef: str | None = None
    # Which of the systems Audiveris split this one into the part was read in, top-down; its
    # measures are that system's. 0 for a system it read whole.
    fragment: int = 0
    # The name was read from the PDF's own text, not by OCR (see printed_labels).
    printed: bool = False


class CollationError(Exception):
    """The .omr book and the MusicXML export disagree; keep Audiveris's own collation."""


def read_book_movements(omr: Path) -> list[list[list[PhysicalPart]]]:
    """Every movement's systems, each a list of physical parts in top-to-bottom order.

    Audiveris starts a new movement (one MusicXML file each) wherever a page's layout breaks
    with the one before, which on a poor scan can happen several times in one song. Each
    movement numbers its logical parts from 1 with its own staff counts, so its systems only
    make sense against its own logical-part list.

    Systems Audiveris split in two are returned as one, their parts marked with the fragment
    they were read in; each fragment is still a system of its own in the MusicXML.
    """
    with zipfile.ZipFile(omr) as z, PrintedText() as text:
        book = ET.fromstring(z.read("book.xml"))
        # A sheet the engine found no music on (a cover) is marked invalid and has no systems.
        sheets = {
            sheet.get("number"): sheet.findall("page")
            for sheet in book.findall("sheet")
            if sheet.get("invalid") != "true"
        }
        inputs = {
            sheet.get("number"): (sheet.findtext("input/path"), sheet.findtext("input/number"))
            for sheet in book.findall("sheet")
        }
        layouts = {n: _sheet_layout(z, n, text, *inputs[n]) for n in sheets}
        fullest = max(
            (s.staves for pages in layouts.values() for page in pages for s in page), default=0
        )
        for n, pages in layouts.items():
            _find_splits(z, n, pages, fullest)
    scores = book.findall("score")
    if not scores:  # a book without movement records: treat it as one movement
        counts = _staff_counts(book.iter("logical-part"))
        refs = [(n, i) for n, pages in sheets.items() for i in range(len(pages))]
    movements = []
    for score in scores or [None]:
        if score is not None:
            counts = _staff_counts(score.findall("logical-part"))
            refs = [
                (ref.get("sheet-number"), int(ref.get("sheet-page-id", "1")) - 1)
                for ref in score.findall("page")
            ]
        systems = []
        for number, idx in refs:
            sheet_pages = sheets.get(number, [])
            if not 0 <= idx < len(sheet_pages):
                raise CollationError(f"book refers to missing page {idx + 1} of sheet {number}")
            page = layouts[number][idx] if idx < len(layouts[number]) else []
            on_page: list[list[PhysicalPart]] = []
            for k, sy in enumerate(sheet_pages[idx].findall("system")):
                layout = page[k] if k < len(page) else None
                parts = _system(sy, counts, layout.places if layout else [],
                                layout.labels if layout else [])  # fmt: skip
                if on_page and layout and layout.joins_previous:
                    fragment = on_page[-1][-1].fragment + 1
                    on_page[-1] += [replace(p, fragment=fragment) for p in parts]
                else:
                    on_page.append(parts)
            systems += [_from_first_staff(system) for system in on_page]
        movements.append(systems)
    return movements


def _staff_counts(logical_parts) -> dict[int, int]:
    return {int(lp.get("id")): int(lp.get("staff-count", "1")) for lp in logical_parts}


def _system(
    system: ET.Element,
    counts: dict[int, int],
    places: list[tuple[float, str | None]],
    labels: list[str | None],
) -> list[PhysicalPart]:
    """The system's parts. Where the PDF's text labels any of them, its text names them all: a
    part it does not label has no label, whatever OCR made of the page there."""
    parts = []
    found = system.findall("part")
    if len(places) != len(found):
        places = [(None, None)] * len(found)  # the sheet disagrees: go without
    printed = len(labels) == len(found) and any(labels)
    for k, (part, (offset, clef)) in enumerate(zip(found, places, strict=True)):
        lid = int(part.get("logical-id"))
        name = labels[k] if printed else part.get("name")
        parts.append(
            PhysicalPart(name, lid, counts.get(lid, 1), offset, clef, printed=bool(printed))
        )
    return parts


def _from_first_staff(system: list[PhysicalPart]) -> list[PhysicalPart]:
    """The system with its parts' offsets measured from its first staff, not the page top."""
    if not system or any(p.offset is None for p in system):
        return [replace(p, offset=None) for p in system]
    top = system[0].offset
    return [replace(p, offset=p.offset - top) for p in system]


@dataclass
class _Layout:
    """A system as the sheet draws it. Positions in pixels, unless said otherwise."""

    # Each part's first staff: its top line, in interlines below the page top, and its clef
    # ("G", "F", "C" or "P" for percussion). Empty if a staff has no lines to measure.
    places: list[tuple[float, str | None]]
    staves: int
    measures: int
    first_top: tuple[float, float] | None  # left end of the first staff's top line
    last_bottom: tuple[float, float] | None  # left end of the last staff's bottom line
    interline: float
    joins_previous: bool = False
    # Each part's label in the PDF's own text, if the page has text (see printed_labels).
    labels: list[str | None] = field(default_factory=list)


def _sheet_layout(
    z: zipfile.ZipFile,
    number: str,
    text: PrintedText,
    pdf: str | None = None,
    page_number: str | None = None,
) -> list[list[_Layout]]:
    """For each page of a sheet, each system's layout (see _Layout). pdf and page_number are the
    page the sheet was read from, for its text."""
    try:
        sheet = ET.fromstring(z.read(f"sheet#{number}/sheet#{number}.xml"))
    except (KeyError, ET.ParseError):
        return []
    scale = sheet.find("scale/interline")
    interline = float(scale.get("main", 0)) if scale is not None else 0.0
    if interline <= 0:
        return []
    picture = sheet.find("picture")
    width = float(picture.get("width", 0)) if picture is not None else 0.0
    words = text.words(pdf, page_number, width)
    pages = []
    for page in sheet.findall("page"):
        systems = []
        for system in page.findall("system"):
            clefs: dict[str, tuple[float, str]] = {}  # staff id -> leftmost clef's (x, family)
            for clef in system.iter("clef"):
                shape, staff = clef.get("shape") or "", clef.get("staff")
                bounds = clef.find("bounds")
                if staff is None or bounds is None or shape[:1] not in ("G", "F", "C", "P"):
                    continue
                x = float(bounds.get("x", 0))
                if x < clefs.get(staff, (float("inf"), ""))[0]:
                    clefs[staff] = (x, shape[:1])
            places: list[tuple[float, str | None]] = []
            for part in system.findall("part"):
                points = part.findall("staff[1]/lines/line[1]/point")
                if not points:
                    places = []
                    break
                top = sum(float(pt.get("y", 0)) for pt in points) / len(points)
                staff_id = part.find("staff").get("id")
                places.append((top / interline, clefs.get(staff_id, (0, None))[1]))
            staves = system.findall("part/staff")
            spans = [_span(part) for part in system.findall("part")] if words else []
            labels = staff_labels(words, spans, interline) if spans and all(spans) else []
            first = staves[0].find("lines/line/point") if staves else None
            last = staves[-1].findall("lines/line")[-1:] if staves else []
            last_point = last[0].find("point") if last else None
            systems.append(
                _Layout(
                    places,
                    len(staves),
                    len(system.findall("stack")),
                    _xy(first),
                    _xy(last_point),
                    interline,
                    labels=labels,
                )
            )
        pages.append(systems)
    return pages


def _span(part: ET.Element) -> Span | None:
    """Where a part's staves sit on the sheet, or None if they have no lines to measure."""
    staves = part.findall("staff")
    top = staves[0].findall("lines/line[1]/point") if staves else []
    bottom = staves[-1].findall("lines/line")[-1:] if staves else []
    bottom = bottom[0].findall("point") if bottom else []
    if not top or not bottom or staves[0].get("left") is None:
        return None
    return Span(
        float(staves[0].get("left")),
        sum(float(pt.get("y", 0)) for pt in top) / len(top),
        sum(float(pt.get("y", 0)) for pt in bottom) / len(bottom),
    )


def _xy(point: ET.Element | None) -> tuple[float, float] | None:
    return None if point is None else (float(point.get("x", 0)), float(point.get("y", 0)))


def _find_splits(z: zipfile.ZipFile, number: str, pages: list[list[_Layout]], fullest: int):
    """Mark each system that is the lower part of one Audiveris split (joins_previous).

    Only systems short of the fullest system's staves, that together are no fuller, with the
    same measures, are looked at, so the page image is read only for pages that have some.
    """
    dark = None
    for page in pages:
        group = 0  # staves of the system the one before belongs to, so far
        for k, lower in enumerate(page):
            upper = page[k - 1] if k else None
            if upper is None or not _could_join(upper, lower, group, fullest):
                group = lower.staves
                continue
            if dark is None:
                try:
                    png = Image.open(io.BytesIO(z.read(f"sheet#{number}/BINARY.png")))
                except KeyError:
                    return
                dark = np.asarray(png.convert("L")) < 128
            x = min(upper.last_bottom[0], lower.first_top[0])
            lower.joins_previous = joined_at_left(
                dark, lower.interline, x, upper.last_bottom[1], lower.first_top[1]
            )
            group = group + lower.staves if lower.joins_previous else lower.staves


def _could_join(upper: _Layout, lower: _Layout, group: int, fullest: int) -> bool:
    return (
        upper.last_bottom is not None
        and lower.first_top is not None
        and upper.staves < fullest
        and lower.staves < fullest
        and group + lower.staves <= fullest
        and upper.measures == lower.measures
    )


def _norm(name: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def _label_like(name: str | None) -> bool:
    """Whether OCR could have read name off a part label, not a stray letter of a lyric: two
    letters or more, or a section's initial ("T", "B1")."""
    letters = re.sub(r"[^A-Za-z]", "", name or "")
    return len(letters) >= 2 or letters.upper() in ("S", "A", "T", "B")


def names_match(a: str | None, b: str | None) -> bool:
    """True when one name is plausibly the other or its abbreviation ("S." ~ "Soprano")."""
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    short, full = sorted((na, nb), key=len)
    letters_s, digits_s = re.sub(r"\d", "", short), re.sub(r"\D", "", short)
    letters_f, digits_f = re.sub(r"\d", "", full), re.sub(r"\D", "", full)
    return bool(letters_s) and letters_f.startswith(letters_s) and digits_s == digits_f


def collate(systems: list[list[PhysicalPart]]) -> list[list[int]]:
    """Map each system's physical parts to canonical part indices (see collate_layout)."""
    return collate_layout(systems)[1]


def collate_layout(
    systems: list[list[PhysicalPart]],
) -> tuple[list[PhysicalPart], list[list[int]]]:
    """The canonical parts, and each system's physical parts mapped onto them.

    The reference layout is the first system with the most parts. A system with the same
    staff-count signature maps positionally; otherwise parts are matched by name, then by where
    they sit on the page (see _place), then by order among the remaining reference parts with
    the same staff count. A part that still has no place (say a piano left out of the longest
    system) becomes a canonical part of its own: a separate line is better than losing its
    music.
    """
    reference = list(max(systems, key=len))
    base = len(reference)  # parts appended later come from other systems: no common geometry
    ref_sig = [p.staff_count for p in reference]
    # Audiveris gives an unnamed staff the logical part of the staff in the same place on a
    # system it saw before, so a system made of exactly the logical parts of one that names
    # helped place goes the same way, whatever its spacing says.
    named: dict[tuple[int, ...], list[int]] = {}
    for system in systems:
        fixed = _matched_by_name(system, reference)
        if fixed and [p.staff_count for p in system] != ref_sig:
            placed = _place(system, reference[:base], fixed)
            if placed is not None:
                named.setdefault(tuple(p.logical_id for p in system), placed)
    mapping = []
    for system in systems:
        if [p.staff_count for p in system] == ref_sig:
            mapping.append(list(range(len(ref_sig))))
            continue
        fixed = _matched_by_name(system, reference)
        same = named.get(tuple(p.logical_id for p in system))
        if not fixed and same is not None:
            mapping.append(list(same))
            continue
        assigned: list[int | None] = [fixed.get(i) for i in range(len(system))]
        used: set[int] = set(fixed.values())
        placed = _place(system, reference[:base], fixed)
        if placed is not None:
            mapping.append(placed)
            continue
        floor = -1
        for i, part in enumerate(system):
            if assigned[i] is not None:
                floor = assigned[i]
                continue
            for j in range(floor + 1, len(reference)):
                if j not in used and reference[j].staff_count == part.staff_count:
                    assigned[i], floor = j, j
                    used.add(j)
                    break
            else:
                # Same logical part as an earlier extra line: Audiveris linked them itself.
                j = next(
                    (
                        j
                        for j, ref in enumerate(reference)
                        if j not in used
                        and (ref.logical_id, ref.staff_count) == (part.logical_id, part.staff_count)
                    ),
                    None,
                )
                if j is None:
                    reference.append(part)
                    j = len(reference) - 1
                assigned[i] = j
                used.add(j)
        mapping.append([a for a in assigned if a is not None])  # all assigned by now
    return reference, mapping


def _matched_by_name(system: list[PhysicalPart], reference: list[PhysicalPart]) -> dict[int, int]:
    """System part index -> reference index, for parts whose names match, top-down."""
    fixed: dict[int, int] = {}
    for i, part in enumerate(system):
        for j, ref in enumerate(reference):
            if (
                j not in fixed.values()
                and ref.staff_count == part.staff_count
                and names_match(part.name, ref.name)
            ):
                fixed[i] = j
                break
    return fixed


# Systems space their staves differently (lyrics, ledger lines), so only a gap that differs from
# the reference's by more than this factor counts: a missing staff makes a gap about twice the
# usual. Costs are in log-ratio units past that allowance.
GAP_TOLERANCE = math.log(1.35)
CLEF_MISMATCH = 1.0  # outweighs a doubled gap (0.39): a bass staff is never a soprano's
TOP_DOWN = 1e-3  # when nothing else decides, keep parts as high up as they will go
SKIPPED = 0.1  # without positions, prefer neighbours to stay neighbours


def _place(
    system: list[PhysicalPart], reference: list[PhysicalPart], fixed: dict[int, int]
) -> list[int] | None:
    """Map a system's parts onto reference parts by where they sit, or None if that is unknown.

    A system lacking some parts, because they rest or because a staff went unrecognized,
    keeps the others' spacing: a missing staff leaves a gap twice the usual, and the staves
    keep their clefs. The best mapping keeps the parts in order, gives name matches (fixed)
    their part, and best agrees with the reference on gaps and clefs. Without names, order
    alone would put the parts at the top whatever was missing.

    Movements have no positions, only clefs; then parts that are neighbours in the system
    stay neighbours unless the clefs say otherwise.
    """
    n, m = len(system), len(reference)
    geometry = all(p.offset is not None for p in (*system, *reference))
    if not geometry and not any(p.clef for p in system):
        return None
    taken = set(fixed.values())

    def own(i: int, j: int) -> float:  # inf when part i cannot be reference part j
        part, ref = system[i], reference[j]
        if (fixed[i] != j) if i in fixed else (j in taken or ref.staff_count != part.staff_count):
            return math.inf
        clash = part.clef and ref.clef and part.clef != ref.clef
        return (CLEF_MISMATCH if clash else 0.0) + TOP_DOWN * j

    def gap_cost(mine: float, theirs: float) -> float:
        if mine <= 0 or theirs <= 0:
            return math.inf
        return max(0.0, abs(math.log(mine / theirs)) - GAP_TOLERANCE)

    cost = [[own(0, j) for j in range(m)]] + [[math.inf] * m for _ in range(n - 1)]
    back = [[-1] * m for _ in range(n)]
    for i in range(1, n):
        gap = system[i].offset - system[i - 1].offset if geometry else 0.0
        for j in range(m):
            here = own(i, j)
            if here == math.inf:
                continue
            for k in range(j):
                if cost[i - 1][k] < math.inf:
                    c = cost[i - 1][k] + here
                    if geometry:
                        c += gap_cost(gap, reference[j].offset - reference[k].offset)
                    else:  # clefs only (movements): parts left out between matches cost a little
                        c += SKIPPED * (j - k - 1)
                    if c < cost[i][j]:
                        cost[i][j], back[i][j] = c, k
    j = min(range(m), key=lambda j: cost[n - 1][j], default=-1)
    if j < 0 or cost[n - 1][j] == math.inf:
        return None
    out = [0] * n
    for i in range(n - 1, -1, -1):
        out[i], j = j, back[i][j]
    return out


def _measure_keys(measures: list[ET.Element]) -> list[tuple[str | None, int]]:
    """Each measure's number, and how many measures before it had that number."""
    seen: Counter[str | None] = Counter()
    keys = []
    for m in measures:
        number = m.get("number")
        keys.append((number, seen[number]))
        seen[number] += 1
    return keys


def _system_starts_of(measures: list[ET.Element]) -> list[int]:
    starts = []
    for i, m in enumerate(measures):
        pr = m.find("print")
        if i == 0 or (
            pr is not None and (pr.get("new-system") == "yes" or pr.get("new-page") == "yes")
        ):
            starts.append(i)
    return starts


_ATTR_ORDER = ["divisions", "key", "time", "staves", "clef"]


def _carried_attributes(measures: list[ET.Element], upto: int) -> ET.Element | None:
    """Attributes in force at the start of measure `upto` (divisions, key, time, staves, clefs)."""
    state: dict[str, list[ET.Element]] = {}
    for m in measures[:upto]:
        for attrs in m.findall("attributes"):
            for tag in _ATTR_ORDER:
                found = attrs.findall(tag)
                if not found:
                    continue
                if tag == "clef":
                    clefs = {c.get("number", "1"): c for c in state.get("clef", [])}
                    clefs.update({c.get("number", "1"): c for c in found})
                    state["clef"] = [clefs[k] for k in sorted(clefs)]
                else:
                    state[tag] = found
    if not state:
        return None
    attrs = ET.Element("attributes")
    for tag in _ATTR_ORDER:
        for el in state.get(tag, []):
            attrs.append(copy.deepcopy(el))
    return attrs


def _drop_restated(carried: ET.Element, measure: ET.Element) -> None:
    """Leave out of carried what the measure sets again before its first note: a part can change
    clef where it changes staff ("Alto" on a first system, the tenors' bass staff after), and
    the old clef restated ahead of the new one would look like the part's own."""
    own = []
    for el in measure:
        if el.tag in ("note", "forward", "backup"):
            break
        if el.tag == "attributes":
            own.append(el)
    clefs = {c.get("number", "1") for attrs in own for c in attrs.findall("clef")}
    tags = {child.tag for attrs in own for child in attrs if child.tag != "clef"}
    for child in list(carried):
        if child.tag in tags or (child.tag == "clef" and child.get("number", "1") in clefs):
            carried.remove(child)


def measure_length(m: ET.Element) -> int:
    """Duration of a measure's content, in its own divisions."""
    pos = longest = 0
    for el in m:
        if el.tag == "note" and el.find("chord") is None and el.find("grace") is None:
            pos += int(el.findtext("duration") or 0)
        elif el.tag == "forward":
            pos += int(el.findtext("duration") or 0)
        elif el.tag == "backup":
            pos -= int(el.findtext("duration") or 0)
        longest = max(longest, pos)
    return longest


def _divisions_through(measures: list[ET.Element], idx: int) -> str | None:
    found = None
    for m in measures[: idx + 1]:
        for d in m.iter("divisions"):
            found = d.text
    return found


def _rest_measure(master: list[ET.Element], idx: int) -> ET.Element:
    """A whole-measure rest shaped like the master part's measure idx (Audiveris omitted it)."""
    src = master[idx]
    m = ET.Element("measure", src.attrib)
    divisions = _divisions_through(master, idx)
    if divisions:
        attrs = ET.SubElement(m, "attributes")
        ET.SubElement(attrs, "divisions").text = divisions
    note = ET.SubElement(m, "note")
    ET.SubElement(note, "rest", measure="yes")
    ET.SubElement(note, "duration").text = str(measure_length(src))
    return m


def merge_parts(score: ET.Element, systems: list[list[PhysicalPart]]) -> ET.Element:
    """Return a new score-partwise tree with one part per canonical (reference) part.

    Measures are aligned by their number attribute because Audiveris sometimes omits a measure
    from a part instead of padding it; such gaps become whole-measure rests. It also sometimes
    gives the first two measures of a page the same number, in every part alike, so a repeated
    number is told apart by how many times it came before.

    A system Audiveris split is exported as several, one after the other; each part's measures
    are taken from the one it was read in, and laid beside the others', not after them. Later
    measures are renumbered to close the gap.
    """
    reference, mapping = collate_layout(systems)
    # Audiveris exports logical part N as MusicXML part "PN".
    parts = {p.get("id"): p for p in score.findall("part")}
    master = max(parts.values(), key=lambda p: len(p.findall("measure"))).findall("measure")
    numbers = _measure_keys(master)
    starts = _system_starts_of(master)
    exported = sum(fragment_count(system) for system in systems)
    if len(starts) != exported:
        raise CollationError(f"{len(starts)} systems in MusicXML vs {exported} in book")
    for system in systems:
        for phys in system:
            if f"P{phys.logical_id}" not in parts:
                raise CollationError(f"no MusicXML part for logical {phys.logical_id}")

    out = ET.Element(score.tag, score.attrib)
    for child in score:
        if child.tag not in ("part-list", "part"):
            out.append(copy.deepcopy(child))
    part_list = ET.SubElement(out, "part-list")
    # The labels read on each canonical part's staves, in any system.
    labels: list[set[str]] = [set() for _ in reference]
    for system, m in zip(systems, mapping, strict=True):
        for phys, c in zip(system, m, strict=True):
            if phys.name:
                labels[c].add(_norm(phys.name))
    for c, ref in enumerate(reference):
        # The reference system may be one where Audiveris read no labels: then the part is
        # named after a staff that did have one, in whichever system mapped it here.
        if not ref.name:
            pairs = zip(systems, mapping, strict=True)
            mapped = (system[m.index(c)] for system, m in pairs if c in m)
            ref = next((phys for phys in mapped if _label_like(phys.name)), ref)
        sp = copy.deepcopy(
            next(sp for sp in score.iter("score-part") if sp.get("id") == f"P{ref.logical_id}")
        )
        sp.set("id", f"P{c + 1}")
        name = None
        if ref.printed and ref.name:
            name = ref.name  # Audiveris named the part by OCR; the PDF's text says what is printed
        elif not ref.name:
            # No staff of this part has a label. Audiveris names a logical part after the first
            # staff it gave that id, which may be another part's ("Alto" over "Tenor Bass" on a
            # first system of one choir staff): that name is not this part's.
            given = _norm(sp.findtext("part-name"))
            if given and given not in labels[c] and any(given in other for other in labels):
                name = "Voice"  # Audiveris's own name for a part it read no label for
        if name:
            for tag in ("part-name", "part-abbreviation"):
                if (el := sp.find(tag)) is not None:
                    el.text = name
        for el in sp.iter():
            if el.get("id", "").startswith(f"P{ref.logical_id}-"):
                el.set("id", el.get("id").replace(f"P{ref.logical_id}-", f"P{c + 1}-", 1))
        part_list.append(sp)

    bounds = starts + [len(master)]
    # Each system's MusicXML systems: one, or one per fragment of a split system.
    first = [sum(fragment_count(system) for system in systems[:s]) for s in range(len(systems))]
    renumber = _closing_numbers(master, bounds, first) if exported > len(systems) else None
    for c in range(len(reference)):
        new_part = ET.SubElement(out, "part", {"id": f"P{c + 1}"})
        prev_source = None
        restate = False  # next copied measure must restate its source's attributes
        for s, system in enumerate(systems):
            fragment = 0
            if c in mapping[s]:
                phys = system[mapping[s].index(c)]
                source_id, fragment = f"P{phys.logical_id}", phys.fragment
            else:
                # Part absent from this system (e.g. dropped staff): keep Audiveris's filler,
                # unless that logical part sings here in another part's place, as one staff
                # can be the choir's on a first system and the tenors' later: then rests.
                source_id = prev_source or f"P{reference[c].logical_id}"
                if any(f"P{p.logical_id}" == source_id for p in system):
                    source_id = None
            measures = parts[source_id].findall("measure") if source_id else []
            index = {key: i for i, key in enumerate(_measure_keys(measures))}
            restate |= source_id != prev_source or fragment > 0
            slots = range(bounds[first[s]], bounds[first[s] + 1])
            read = range(bounds[first[s] + fragment], bounds[first[s] + fragment + 1])
            for n, k in enumerate(slots):
                i = index.get(numbers[read[n]]) if n < len(read) else None
                if i is None:
                    new_part.append(_rest_measure(master, k))
                    restate = True
                else:
                    m = copy.deepcopy(measures[i])
                    if restate:
                        carried = _carried_attributes(measures, i)
                        if carried is not None:
                            _drop_restated(carried, m)
                            at = 1 if len(m) and m[0].tag == "print" else 0
                            m.insert(at, carried)
                        restate = False
                    new_part.append(m)
                if renumber:
                    new_part[-1].set("number", renumber[k])
            restate |= fragment > 0  # the next system's measures follow fragment 0's
            prev_source = source_id or prev_source
    return out


def fragment_count(system: list[PhysicalPart]) -> int:
    """How many systems Audiveris read this one as."""
    return 1 + max((p.fragment for p in system), default=0)


def split_fragments(systems: list[list[PhysicalPart]], mapping: list[list[int]]):
    """A collation's mapping as Audiveris's own systems see it: one list per fragment."""
    return [
        [m for p, m in zip(system, parts, strict=True) if p.fragment == f]
        for system, parts in zip(systems, mapping, strict=True)
        for f in range(fragment_count(system))
    ]


def _closing_numbers(master: list[ET.Element], bounds: list[int], first: list[int]) -> dict:
    """Master measure index -> its new number, once fragments' measures are dropped."""
    dropped = 0
    out = {}
    for s, g in enumerate(first):
        last = first[s + 1] if s + 1 < len(first) else len(bounds) - 1
        for k in range(bounds[g], bounds[g + 1]):
            number = master[k].get("number", "")
            out[k] = str(int(number) - dropped) if number.isdigit() else number
        dropped += bounds[last] - bounds[g + 1]
    return out


def _layout(score: ET.Element) -> list[PhysicalPart]:
    """A score's parts as one 'system', so movements can be collated like systems are.

    Audiveris exports a part it read no label for as "Voice", so that name says nothing about
    which part it is: such parts are placed by clef, like unnamed staves in a system.
    """
    names = {
        sp.get("id"): None
        if _norm(sp.findtext("part-name")) == "voice"
        else sp.findtext("part-name")
        for sp in score.iter("score-part")
    }
    return [
        PhysicalPart(
            names.get(part.get("id")),
            i,
            _staff_count(part),
            clef=_usual_clef(part),
        )
        for i, part in enumerate(score.findall("part"))
    ]


def _staff_count(part: ET.Element) -> int:
    """Staves of a part; Audiveris sometimes leaves out <staves> but still numbers the notes."""
    declared = (int(st.text) for st in part.iter("staves") if st.text)
    used = (int(st.text) for st in part.iter("staff") if st.text and st.text.isdigit())
    return max([*declared, *used], default=1)


_CLEF_FAMILY = {"G": "G", "F": "F", "C": "C", "percussion": "P"}


def _usual_clef(part: ET.Element) -> str | None:
    """The clef a part's first staff is in for most measures, as a PhysicalPart clef family.

    Counted per measure, not per clef sign: a misread clef at the start is printed once,
    while the right one may then hold for the rest of the piece.
    """
    counts: Counter[str] = Counter()
    current = None
    for measure in part.findall("measure"):
        for clef in measure.iter("clef"):
            if clef.get("number") in (None, "1"):
                current = _CLEF_FAMILY.get(clef.findtext("sign") or "", current)
        if current:
            counts[current] += 1
    return counts.most_common(1)[0][0] if counts else None


def join_movements(scores: list[ET.Element]) -> tuple[ET.Element, list[list[int]]]:
    """Join movements into one score, matching their parts like systems; return the mapping too.

    Measures are renumbered 1, 2, 3 ... across the whole piece. A part a movement lacks gets
    whole-measure rests for it. The header (title, credits) comes from the first movement.
    """
    if len(scores) == 1:
        return scores[0], [list(range(len(scores[0].findall("part"))))]
    layouts = [_layout(score) for score in scores]
    reference, mapping = collate_layout(layouts)

    out = ET.Element(scores[0].tag, scores[0].attrib)
    for child in scores[0]:
        if child.tag not in ("part-list", "part"):
            out.append(copy.deepcopy(child))
    part_list = ET.SubElement(out, "part-list")
    for c in range(len(reference)):
        s = next(s for s in range(len(scores)) if c in mapping[s])
        source = scores[s].findall("part")[mapping[s].index(c)].get("id")
        sp = copy.deepcopy(
            next(sp for sp in scores[s].iter("score-part") if sp.get("id") == source)
        )
        sp.set("id", f"P{c + 1}")
        for el in sp.iter():
            if el.get("id", "").startswith(f"{source}-"):
                el.set("id", el.get("id").replace(f"{source}-", f"P{c + 1}-", 1))
        part_list.append(sp)

    new_parts = [ET.SubElement(out, "part", {"id": f"P{c + 1}"}) for c in range(len(reference))]
    number = 0
    for s, score in enumerate(scores):
        parts = score.findall("part")
        master = max(parts, key=lambda p: len(p.findall("measure"))).findall("measure")
        for c, new_part in enumerate(new_parts):
            measures = parts[mapping[s].index(c)].findall("measure") if c in mapping[s] else []
            for k in range(len(master)):
                m = copy.deepcopy(measures[k]) if k < len(measures) else _rest_measure(master, k)
                m.set("number", str(number + k + 1))
                new_part.append(m)
        number += len(master)
    return out, mapping
