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
from shasheetreader.omr.staff_lines import attacks, keep_line, stack, two_lines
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
    # That clef has an 8 under it: the tenors' treble. The engine misses the 8 at times.
    octave_below: bool = False
    # Which of the systems Audiveris split this one into the part was read in, top-down; its
    # measures are that system's. 0 for a system it read whole.
    fragment: int = 0
    # The name was read from the PDF's own text, not by OCR (see printed_labels).
    printed: bool = False
    # Singers' lines on a one-staff part: 2 where its pitches often start together, as two
    # singers' do on a staff they share (see with_lines). 1 until the music is read.
    lines: int = 1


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
        if not (part.get("logical-id") or "").isdigit():
            # A sheet the engine broke off reading leaves its parts unlinked to the score's.
            raise CollationError("a part in the book has no logical part")
        lid = int(part.get("logical-id"))
        name = labels[k] if printed else part.get("name")
        family, below = (clef[:1], clef[1:] == "8") if clef else (None, False)
        parts.append(
            PhysicalPart(
                name,
                lid,
                counts.get(lid, 1),
                offset,
                family,
                printed=bool(printed),
                octave_below=below,
            )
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
    # ("G", "F", "C" or "P" for percussion; "G8" for a treble clef with an 8 under it). Empty if
    # a staff has no lines to measure.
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
            clefs: dict[str, tuple[float, str]] = {}  # staff id -> leftmost clef's (x, kind)
            for clef in system.iter("clef"):
                shape, staff = clef.get("shape") or "", clef.get("staff")
                bounds = clef.find("bounds")
                if staff is None or bounds is None or shape[:1] not in ("G", "F", "C", "P"):
                    continue
                x = float(bounds.get("x", 0))
                if x < clefs.get(staff, (float("inf"), ""))[0]:
                    clefs[staff] = (x, "G8" if shape == "G_CLEF_8VB" else shape[:1])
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


# OCR's readings of a section letter's number: the strokes of a roman numeral as l, |, ], [ or !
# ("Sl" and "SI" are S I, "SI]" is S II), never a lowercase i, so that "Si" stays a word; and a 2
# as Z ("SZ").
_OCR_STROKES = re.compile(r"^([SATBsatb])\.?\s*([Il|!\[\]]{1,3})$")
_OCR_TWO = re.compile(r"^([SATBsatb])\.?\s*[Zz]$")


def _read_label(name: str | None) -> str:
    """A label as compared: lower case letters and digits, with OCR's "81", "Sl", "SI" and "SZ"
    read as "S1", "S1", "S1" and "S2"."""
    raw = (name or "").strip()
    if found := _OCR_STROKES.match(raw):
        return found.group(1).lower() + str(len(found.group(2)))
    if found := _OCR_TWO.match(raw):
        return found.group(1).lower() + "2"
    n = _norm(name)
    return "s" + n[1:] if re.fullmatch(r"8[1-4]", n) else n


def names_match(a: str | None, b: str | None) -> bool:
    """True when one name is plausibly the other or its abbreviation ("S." ~ "Soprano"). A
    soloist's is never a section's ("S." is not "Solo"), nor a children's choir's."""
    na, nb = _read_label(a), _read_label(b)
    if not na or not nb or _own(a) != _own(b):
        return False
    if na == nb:
        return True
    short, full = sorted((na, nb), key=len)
    letters_s, digits_s = re.sub(r"\d", "", short), re.sub(r"\D", "", short)
    letters_f, digits_f = re.sub(r"\d", "", full), re.sub(r"\D", "", full)
    return bool(letters_s) and letters_f.startswith(letters_s) and digits_s == digits_f


def _numbers_differ(a: str | None, b: str | None) -> bool:
    """Whether two labels name one section by different numbers ("Soprano 2" and "S1"): the
    staves are not one part, whatever their places say."""
    na, nb = _read_label(a), _read_label(b)
    if not na or not nb:
        return False
    short, full = sorted((na, nb), key=len)
    letters_s, digits_s = re.sub(r"\d", "", short), re.sub(r"\D", "", short)
    letters_f, digits_f = re.sub(r"\d", "", full), re.sub(r"\D", "", full)
    return (
        bool(letters_s and digits_s and digits_f)
        and letters_f.startswith(letters_s)
        and (digits_s != digits_f)
    )


def collate(systems: list[list[PhysicalPart]]) -> list[list[int]]:
    """Map each system's physical parts to canonical part indices (see collate_layout)."""
    return collate_layout(systems)[1]


def collate_layout(
    systems: list[list[PhysicalPart]],
) -> tuple[list[PhysicalPart], list[list[int]]]:
    """The canonical parts, and each system's physical parts mapped onto them (collate_closed)."""
    reference, mapping, _ = collate_closed(systems)
    return reference, mapping


def collate_closed(
    systems: list[list[PhysicalPart]],
) -> tuple[list[PhysicalPart], list[list[int]], list[dict[int, tuple[int, bool]]]]:
    """The canonical parts, and each system's physical parts mapped onto them.

    Also, per system, the canonical parts that take one singer's line of a staff two share:
    canonical index -> (system part index, whether it is the upper line). A system that prints
    sopranos and altos on one staff, where the reference gives each a staff, maps that staff to
    the soprano part (see _closed), and the altos take its lower line.

    The reference layout is the first system with the most parts, unless that is the usual
    layout with a two-staff part read as two parts (see _split_at). A system with the same
    staff-count signature maps positionally, as does one with that part split: both its halves
    map to it, and merge_parts stacks them again. Otherwise parts are matched by name, then by where
    they sit on the page (see _place), then by order among the remaining reference parts with
    the same staff count. A part that still has no place (say a piano left out of the longest
    system) becomes a canonical part of its own: a separate line is better than losing its
    music. It goes where the first system to have it puts it (see _in_place).

    Where the reference's labels number a section's two staves, or some system's staff two
    singers share takes two reference staves, the score divides that section over two staves:
    a staff where the section sings in unison takes both too (see _place), in a second pass
    where only the shared staves tell.
    """
    layouts = Counter(_signature(system) for system in systems)
    reference = list(_reference(systems, layouts))
    base = len(reference)
    known = _divided(_labelled(reference, systems))
    first = _collated(systems, list(reference), layouts, known)
    sections = known | frozenset(
        j for shared in first[2] for j, (_, upper) in shared.items() if upper and j < base
    )
    reference, mapping, closed = (
        _collated(systems, reference, layouts, sections) if sections != known else first
    )
    return _in_place(reference, base, mapping, closed)


def _divided(reference: list[PhysicalPart]) -> frozenset[int]:
    """The reference staves labelled as the first half of a section whose second half is the
    staff under it ("S1" over "S2", OCR's "Al" over "All")."""
    out = set()
    for j in range(len(reference) - 1):
        upper, lower = _read_label(reference[j].name), _read_label(reference[j + 1].name)
        section = re.sub(r"\d", "", upper)
        if (
            section
            and re.sub(r"\d", "", lower) == section
            and (upper, lower)
            == (
                f"{section}1",
                f"{section}2",
            )
        ):
            out.add(j)
    return frozenset(out)


def _collated(
    systems: list[list[PhysicalPart]],
    reference: list[PhysicalPart],
    layouts: Counter[tuple[int, ...]],
    sections: frozenset[int],
) -> tuple[list[PhysicalPart], list[list[int]], list[dict[int, tuple[int, bool]]]]:
    """One pass of collate_closed against reference, which gains the parts of their own;
    sections are the reference staves a section divides over with the one under each."""
    base = len(reference)  # parts appended later come from other systems: no common geometry
    ref_sig = [p.staff_count for p in reference]
    # Audiveris gives an unnamed staff the logical part of the staff in the same place on a
    # system it saw before, so a system made of exactly the logical parts of one that names
    # helped place (matching the reference's, or ruling one out) goes the same way, whatever its
    # spacing says.
    labelled = _labelled(reference, systems)
    named: dict[tuple[int, ...], tuple[list[int | None], set[int]]] = {}
    for system in systems:
        fixed = _matched_by_name(system, labelled)
        ruled_out = any(_numbers_differ(p.name, ref.name) for p in system for ref in labelled)
        if (fixed or ruled_out) and [p.staff_count for p in system] != ref_sig:
            placed = _placement(system, labelled, fixed, sections)
            if placed is not None:
                named.setdefault(tuple(p.logical_id for p in system), placed)
    mapping = []
    closed: list[dict[int, tuple[int, bool]]] = []
    for system in systems:
        closed.append({})
        if [p.staff_count for p in system] == ref_sig and not _solo_moved(system, labelled):
            mapping.append(list(range(len(ref_sig))))
            continue
        at = _rejoined_at(system, reference[:base], layouts)
        if at is not None:
            mapping.append(list(range(at + 1)) + list(range(at, len(ref_sig))))
            continue
        shared = _closed(system, reference[:base])
        if shared is not None:
            mapping.append(shared)
            for i, part in enumerate(system):
                if part.staff_count == 1:
                    closed[-1][shared[i]] = (i, True)
                    closed[-1][shared[i] + 1] = (i, False)
            continue
        fixed = _matched_by_name(system, labelled + reference[base:])
        placed = named.get(tuple(p.logical_id for p in system))
        if fixed or placed is None:
            placed = _placement(system, labelled, fixed, sections)
        if placed is None and fixed and all(p.offset is None for p in (*system, *reference)):
            # Movements: a label is the first the engine read for the part anywhere in its
            # movement. Where it cannot hold with the clefs in order, it is likelier misread
            # ("S" for "T") than the sections reordered, if clefs and order place them alone.
            unnamed = _placement(system, labelled, {}, sections)
            if unnamed is not None:
                fixed, placed = {}, unnamed
        if placed is not None:
            order = list(placed[0])
            for i, j in enumerate(order):
                if j is None:  # a part of its own: a soloist's of that name, or an earlier
                    j = fixed.get(i)  # system's extra one
                    kind = _own(system[i].name)
                    solos = [
                        k for k, ref in enumerate(reference) if kind and _own(ref.name) == kind
                    ]
                    if j is None or (j < base and j not in solos) or j in order:
                        j = next((k for k in solos if k not in order), None)
                    if j is None:
                        reference.append(system[i])
                        j = len(reference) - 1
                    order[i] = j
            mapping.append(order)  # type: ignore[arg-type]  # every part placed
            two = placed[1]
            for i in two:
                closed[-1][order[i]] = (i, True)
                closed[-1][order[i] + 1] = (i, False)
            continue
        assigned: list[int | None] = [fixed.get(i) for i in range(len(system))]
        used: set[int] = set(fixed.values())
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
    return reference, mapping, closed


def _in_place(
    reference: list[PhysicalPart],
    base: int,
    mapping: list[list[int]],
    closed: list[dict[int, tuple[int, bool]]],
) -> tuple[list[PhysicalPart], list[list[int]], list[dict[int, tuple[int, bool]]]]:
    """reference, mapping and closed with the parts after the reference's own (base) moved to
    where the first system to have each puts it: over the part below it there, or at the bottom
    (parts missing from that system may sit between it and the part above)."""
    order = list(range(base))
    for c in range(base, len(reference)):
        s = next(s for s, m in enumerate(mapping) if c in m)
        below = [k for k in mapping[s][mapping[s].index(c) + 1 :] if k in order]
        order.insert(order.index(below[0]) if below else len(order), c)
    if order == list(range(len(reference))):
        return reference, mapping, closed
    new = {old: k for k, old in enumerate(order)}
    return (
        [reference[old] for old in order],
        [[new[c] for c in m] for m in mapping],
        [{new[c]: line for c, line in shared.items()} for shared in closed],
    )


# A label naming one section, as _norm leaves it ("A." is "a").
_SECTION_LABEL = re.compile(
    r"^(s|a|t|b|sop|soprano|sopran|mezzo|alt|alto|contralto|ten|tenor|tenore|bar|bari|baritone"
    r"|bariton|bas|bass|basso)$"
)
# A staff labelled for a soloist ("Solo", "S. solo", "Soloist").
_SOLO = re.compile(r"\bsolo", re.IGNORECASE)
# A staff labelled for a children's choir ("Ragazzi", "Children's choir", "Kinderchor").
_CHILDREN = re.compile(r"\b(ragazzi|children|kinder|voci bianche|boys)", re.IGNORECASE)


def _own(name: str | None) -> str | None:
    """What makes a staff a part of its own, never a section's: "solo" for a soloist's,
    "children" for a children's choir's; None for others."""
    if _SOLO.search(name or ""):
        return "solo"
    if _CHILDREN.search(name or ""):
        return "children"
    return None


def _placement(
    system: list[PhysicalPart],
    reference: list[PhysicalPart],
    fixed: dict[int, int],
    sections: frozenset[int] = frozenset(),
) -> tuple[list[int | None], set[int]] | None:
    """_place, with the system's parts of their own left out (None): those its names tie to a
    part after the reference's, and soloists' and children's staves (the soprano solo over
    the sopranos, who sing on, is not one of them; nor need it be where the reference has a
    soloist's)."""
    keep = [
        i
        for i, part in enumerate(system)
        if fixed.get(i, -1) < len(reference) and not _own(part.name)
    ]
    order: list[int | None] = [None] * len(system)
    if not keep:
        return order, set()
    placed = _place(
        [system[i] for i in keep],
        reference,
        {k: fixed[i] for k, i in enumerate(keep) if i in fixed},
        sections,
    )
    if placed is None:
        return None
    for k, i in enumerate(keep):
        order[i] = placed[0][k]
    return order, {keep[k] for k in placed[1]}


def _labelled(
    reference: list[PhysicalPart], systems: list[list[PhysicalPart]]
) -> list[PhysicalPart]:
    """The reference, its unlabelled parts named after the label a system of its layout gives
    the staff in their place, for matching names: the engine may have read no labels on the
    system it is, and the others of its layout map to it staff for staff."""
    out = list(reference)
    for system in systems:
        if _signature(system) != _signature(reference):
            continue
        if _solo_moved(system, reference):
            continue
        for j, part in enumerate(system):
            if not out[j].name and _label_like(part.name):
                out[j] = replace(out[j], name=part.name)
    return out


def _solo_moved(system: list[PhysicalPart], reference: list[PhysicalPart]) -> bool:
    """Whether system has a soloist's (or children's choir's) staff where the reference, of its
    layout, has another part's: a layout of its own, whatever its staff counts."""
    return any(
        _own(part.name) and _own(part.name) != _own(ref.name)
        for part, ref in zip(system, reference, strict=False)
    )


# A label naming a keyboard, as a two-staff part's label on its upper staff may.
_KEYBOARD = re.compile(r"pian|pno|pf|klav|organ|orgel|harp|cembal|accomp|keyboard", re.IGNORECASE)


def _signature(system: list[PhysicalPart]) -> tuple[int, ...]:
    return tuple(p.staff_count for p in system)


def _split_at(system: list[PhysicalPart], layout: list[PhysicalPart]) -> int | None:
    """Where system has layout's two-staff part read as two parts of a staff each: the first of
    them, when joining the two makes system's staff counts layout's.

    The engine reads a piano's hands as two parts in some systems of a scan, where the brace
    is faint or broken. The rest of the system must be there, part for part, to say so; and the
    two must have no labels of their own (singers on staves of their own would), but for the
    part's own label on the upper one: its name, or a keyboard's ("PIANO.") where it has none.
    """
    sig, want = _signature(system), _signature(layout)
    if len(sig) != len(want) + 1 or len(want) < 2:
        return None
    for i, count in enumerate(want):
        if count == 2 and sig[i] == sig[i + 1] == 1 and sig[:i] == want[:i]:
            if sig[i + 2 :] != want[i + 1 :] or system[i + 1].name:
                return None
            upper, whole = system[i].name, layout[i].name
            if not upper or names_match(upper, whole) or (not whole and _KEYBOARD.search(upper)):
                return i
            return None
    return None


def _rejoined_at(
    system: list[PhysicalPart], layout: list[PhysicalPart], layouts: Counter[tuple[int, ...]]
) -> int | None:
    """Where system's two parts are to be stacked into layout's two-staff part (_split_at): when
    one of them plays chords (a piano's hands do; a singer's staff rarely), or when layout is
    the more usual of the two (counted in layouts)."""
    at = _split_at(system, layout)
    if at is None:
        return None
    chords = system[at].lines == 2 or system[at + 1].lines == 2
    usual = layouts[_signature(layout)] >= layouts[_signature(system)]
    return at if chords or usual else None


def _reference(
    systems: list[list[PhysicalPart]], layouts: Counter[tuple[int, ...]]
) -> list[PhysicalPart]:
    """The first system with the most parts; but where that one is the layout of others with a
    two-staff part read as two (see _rejoined_at), the first of those."""
    longest = max(systems, key=len)
    return next(
        (system for system in systems if _rejoined_at(longest, system, layouts) is not None),
        longest,
    )


def _closed(system: list[PhysicalPart], reference: list[PhysicalPart]) -> list[int] | None:
    """A system in closed score where the reference is open: its mapping, or None.

    Its one-staff parts are half the reference's, each pair of neighbouring reference staves
    has the clef of the staff in its place (SA and TB over S, A, T, B), and its staves carry two
    singers' lines where most of the reference's carry one. One of them may sing in unison all
    system long (the women, say): both singers then take its one line. Each shared staff maps
    to the upper of its pair; other parts (the piano) to the reference's of their size, in order.
    The reference's piano must be there whole: a system that is only the piano's two hands, read
    as two one-staff parts full of chords, looks like SA and TB too.
    """
    singles = [j for j, ref in enumerate(reference) if ref.staff_count == 1]
    shared = [i for i, part in enumerate(system) if part.staff_count == 1]
    if not shared or len(singles) != 2 * len(shared):
        return None
    if all(system[i].lines == 1 for i in shared):
        return None
    if 2 * sum(reference[j].lines == 2 for j in singles) >= len(singles):
        return None
    out: list[int | None] = [None] * len(system)
    for k, i in enumerate(shared):
        upper, lower = singles[2 * k], singles[2 * k + 1]
        clefs = {reference[upper].clef, reference[lower].clef} - {None}
        if lower != upper + 1 or (system[i].clef and clefs and system[i].clef not in clefs):
            return None
        out[i] = upper
    used = set(singles)
    for i, part in enumerate(system):
        if out[i] is None:
            j = next(
                (
                    j
                    for j, ref in enumerate(reference)
                    if j not in used and ref.staff_count == part.staff_count
                ),
                None,
            )
            if j is None:
                return None
            out[i] = j
            used.add(j)
    if any(ref.staff_count > 1 and j not in used for j, ref in enumerate(reference)):
        return None
    return out  # type: ignore[return-value]  # every part placed


def with_lines(score: ET.Element, systems: list[list[PhysicalPart]]) -> list[list[PhysicalPart]]:
    """systems, with each one-staff part's lines read from the music (see PhysicalPart.lines).

    Counted over every system laid out alike (the same parts, sizes and clefs), so a few bars in
    unison on a shared staff do not make it one singer's.
    """
    parts = {p.get("id"): p for p in score.findall("part")}
    master = max(parts.values(), key=lambda p: len(p.findall("measure"))).findall("measure")
    numbers = _measure_keys(master)
    bounds = _system_starts_of(master) + [len(master)]
    if len(bounds) - 1 != sum(fragment_count(system) for system in systems):
        return systems
    first = [sum(fragment_count(system) for system in systems[:s]) for s in range(len(systems))]
    counts: dict[tuple, list[int]] = {}
    for s, system in enumerate(systems):
        layout = tuple((p.logical_id, p.staff_count, p.clef) for p in system)
        for i, phys in enumerate(system):
            source = parts.get(f"P{phys.logical_id}")
            if phys.staff_count != 1 or source is None:
                continue
            index = {key: n for n, key in enumerate(_measure_keys(source.findall("measure")))}
            measures = source.findall("measure")
            read = range(bounds[first[s] + phys.fragment], bounds[first[s] + phys.fragment + 1])
            mine = [measures[index[numbers[k]]] for k in read if numbers[k] in index]
            total, together = attacks(mine)
            tally = counts.setdefault((layout, i), [0, 0])
            tally[0] += total
            tally[1] += together
    out = []
    for system in systems:
        layout = tuple((p.logical_id, p.staff_count, p.clef) for p in system)
        out.append(
            [
                replace(phys, lines=2)
                if (tally := counts.get((layout, i))) and two_lines(*tally)
                else phys
                for i, phys in enumerate(system)
            ]
        )
    return out


def _matched_by_name(system: list[PhysicalPart], reference: list[PhysicalPart]) -> dict[int, int]:
    """System part index -> reference index, for parts whose names match, top-down.

    Names spelt as the reference spells them are matched first: "S." is the reference's "S.",
    not the "Solo" above it that it could also abbreviate.
    """
    fixed: dict[int, int] = {}
    for same in (True, False):
        for i, part in enumerate(system):
            if i in fixed:
                continue
            for j, ref in enumerate(reference):
                if j in fixed.values() or ref.staff_count != part.staff_count:
                    continue
                if (
                    _norm(part.name) and _norm(part.name) == _norm(ref.name)
                    if same
                    else names_match(part.name, ref.name)
                ):
                    fixed[i] = j
                    break
    return fixed


# Systems space their staves differently (lyrics, ledger lines), so only a gap that differs from
# the reference's by more than this factor counts: a missing staff makes a gap about twice the
# usual. Costs are in log-ratio units past that allowance.
GAP_TOLERANCE = math.log(1.35)
CLEF_MISMATCH = 1.0  # outweighs a doubled gap (0.39): a bass staff is never a soprano's
# A treble clef with an 8 under it where the other has none: tenors' and altos' staves, unless
# the engine missed the 8. Decides only where the gaps do not.
OCTAVE_MISMATCH = 0.1
# A staff taking one of the two staves of a section the score divides: one half resting. Where
# the score prints one staff for the section, both halves sing it.
HALF_SECTION = 0.02
TOP_DOWN = 1e-3  # when nothing else decides, keep parts as high up as they will go
SKIPPED = 0.1  # without positions, prefer neighbours to stay neighbours


def _clef_cost(part: PhysicalPart, ref: PhysicalPart) -> float:
    """What part's clef says against its being ref (see CLEF_MISMATCH, OCTAVE_MISMATCH)."""
    if not part.clef or not ref.clef:
        return 0.0
    if part.clef != ref.clef:
        return CLEF_MISMATCH
    return OCTAVE_MISMATCH if part.octave_below != ref.octave_below else 0.0


def _place(
    system: list[PhysicalPart],
    reference: list[PhysicalPart],
    fixed: dict[int, int],
    sections: frozenset[int] = frozenset(),
) -> tuple[list[int], set[int]] | None:
    """Map a system's parts onto reference parts by where they sit, or None if that is unknown;
    with the parts that two reference parts share.

    A system lacking some parts, because they rest or because a staff went unrecognized,
    keeps the others' spacing: a missing staff leaves a gap twice the usual, and the staves
    keep their clefs. The best mapping keeps the parts in order, gives name matches (fixed)
    their part, and best agrees with the reference on gaps and clefs. Without names, order
    alone would put the parts at the top whatever was missing.

    A staff two singers share (its lines) may take two neighbouring reference staves of one
    line each: the altos on one staff where the reference divides them over two. It then sits
    where the upper of them would, and the staff under it where the one under the lower would.
    The shared staff maps to the upper; it is in the set returned. A staff of one line may take
    two such staves only where the score is known to divide a section over them (sections: the
    upper of each pair): the section sings in unison there.

    Movements have no positions, only clefs; then parts that are neighbours in the system
    stay neighbours unless the clefs say otherwise.
    """
    n, m = len(system), len(reference)
    geometry = all(p.offset is not None for p in (*system, *reference))
    if not geometry and not any(p.clef for p in system):
        return None
    # A soloist's part is placed by name alone (see _placement), and takes none of the others;
    # so is a children's choir's.
    soloists = {j for j, ref in enumerate(reference) if _own(ref.name)}
    taken = set(fixed.values()) | soloists

    def own(i: int, j: int) -> float:  # inf when part i cannot be reference part j
        part, ref = system[i], reference[j]
        if (fixed[i] != j) if i in fixed else (j in taken or ref.staff_count != part.staff_count):
            return math.inf
        if _numbers_differ(part.name, ref.name):
            return math.inf
        half = HALF_SECTION if j in sections or j - 1 in sections else 0.0
        return _clef_cost(part, ref) + TOP_DOWN * j + half

    # A system that is only a piano's hands, read as two one-staff parts of chords, looks like
    # shared staves: none where the reference has a part of more staves and the system none.
    hands = any(r.staff_count > 1 for r in reference) and all(p.staff_count == 1 for p in system)

    def shared(i: int, j: int) -> float:  # inf when part i cannot be reference parts j and j + 1
        part = system[i]
        if hands or j < 0 or j + 1 >= m or part.staff_count != 1:
            return math.inf
        if part.lines != 2 and j not in sections:
            return math.inf
        refs = reference[j], reference[j + 1]
        if any(ref.staff_count != 1 or ref.lines != 1 for ref in refs) or j + 1 in taken:
            return math.inf
        if (fixed[i] != j) if i in fixed else j in taken:
            return math.inf
        if any(_numbers_differ(part.name, ref.name) for ref in refs):
            return math.inf
        return sum(_clef_cost(part, ref) for ref in refs) + TOP_DOWN * j

    def gap_cost(mine: float, theirs: float) -> float:
        if mine <= 0 or theirs <= 0:
            return math.inf
        return max(0.0, abs(math.log(mine / theirs)) - GAP_TOLERANCE)

    # cost[i][j]: the best mapping of parts 0..i with part i ending on reference part j; back
    # holds the part before's end, and whether part i takes j - 1 and j together.
    cost = [[math.inf] * m for _ in range(n)]
    back = [[(-1, False)] * m for _ in range(n)]
    for i in range(n):
        gap = system[i].offset - system[i - 1].offset if geometry and i else 0.0
        for j in range(m):
            for top, here, two in ((j, own(i, j), False), (j - 1, shared(i, j - 1), True)):
                if here == math.inf:
                    continue
                if i == 0:
                    if here < cost[i][j]:
                        cost[i][j], back[i][j] = here, (-1, two)
                    continue
                for k in range(top):
                    if cost[i - 1][k] < math.inf:
                        c = cost[i - 1][k] + here
                        if geometry:
                            c += gap_cost(gap, reference[top].offset - reference[k].offset)
                        elif system[i].staff_count == system[i - 1].staff_count:
                            # Clefs only (movements): singers' staves left out between matches
                            # cost. The piano's place says nothing of which choir sings above it.
                            c += SKIPPED * len(set(range(k + 1, top)) - soloists)
                        if c < cost[i][j]:
                            cost[i][j], back[i][j] = c, (k, two)
    j = min(range(m), key=lambda j: cost[n - 1][j], default=-1)
    if j < 0 or cost[n - 1][j] == math.inf:
        return None
    out, two_of = [0] * n, set()
    for i in range(n - 1, -1, -1):
        k, two = back[i][j]
        out[i] = j - 1 if two else j
        if two:
            two_of.add(i)
        j = k
    return out, two_of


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
    """A whole-measure rest shaped like the master part's measure idx, where nothing of the part
    was printed (Audiveris omitted it). It is invisible, so a reader can tell a staff the
    system leaves out (as where everyone sings one staff) from a staff of rests."""
    src = master[idx]
    m = ET.Element("measure", src.attrib)
    divisions = _divisions_through(master, idx)
    if divisions:
        attrs = ET.SubElement(m, "attributes")
        ET.SubElement(attrs, "divisions").text = divisions
    note = ET.SubElement(m, "note", {"print-object": "no"})
    ET.SubElement(note, "rest", measure="yes")
    ET.SubElement(note, "duration").text = str(measure_length(src))
    return m


def _restate(measures: list[ET.Element], idx: int, m: ET.Element) -> None:
    """Give m, a copy of measures[idx] placed after another source's, the attributes in force."""
    carried = _carried_attributes(measures, idx)
    if carried is not None:
        _drop_restated(carried, m)
        m.insert(1 if len(m) and m[0].tag == "print" else 0, carried)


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
    reference, mapping, closed = collate_closed(systems)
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
    for system, m, shared in zip(systems, mapping, closed, strict=True):
        for phys, c in zip(system, m, strict=True):
            if phys.name and c not in shared:  # a shared staff's label names neither singer
                labels[c].add(_norm(phys.name))
    # A section's label on a staff the two halves of a divided section share (the altos' "A.",
    # where other systems give each half a staff): each half's name, where it has no label of
    # its own. Two sections' label ("S.A.") names neither.
    halves: dict[int, str] = {}
    for system, shared in zip(systems, closed, strict=True):
        for c, (i, upper) in shared.items():
            label = system[i].name or ""
            if c not in halves and _SECTION_LABEL.match(_norm(label)):
                halves[c] = f"{label.strip()} {1 if upper else 2}"
    for c, ref in enumerate(reference):
        # The reference system may be one where Audiveris read no labels: then the part is
        # named after a staff that did have one, in whichever system mapped it here.
        if not ref.name:
            pairs = zip(systems, mapping, closed, strict=True)
            mapped = (system[m.index(c)] for system, m, own in pairs if c in m and c not in own)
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
            if c in halves:
                name = halves[c]
            elif given and given not in labels[c] and any(given in other for other in labels):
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
            line = closed[s].get(c)  # one singer's line of a staff two share
            if line is not None:
                phys = system[line[0]]
                source_id, fragment = f"P{phys.logical_id}", phys.fragment
            elif c in mapping[s]:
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
            read = range(bounds[first[s] + fragment], bounds[first[s] + fragment + 1])
            # A two-staff part the engine read as two parts here (_split_at): its lower staff.
            halves = [i for i, mapped in enumerate(mapping[s]) if mapped == c]
            lower = system[halves[1]] if line is None and len(halves) == 2 else None
            if lower is not None:
                low_measures = parts[f"P{lower.logical_id}"].findall("measure")
                low_index = {key: i for i, key in enumerate(_measure_keys(low_measures))}
                low_read = range(
                    bounds[first[s] + lower.fragment], bounds[first[s] + lower.fragment + 1]
                )
            restate |= source_id != prev_source or fragment > 0
            slots = range(bounds[first[s]], bounds[first[s] + 1])
            for n, k in enumerate(slots):
                i = index.get(numbers[read[n]]) if n < len(read) else None
                j = None
                if lower is not None and n < len(low_read):
                    j = low_index.get(numbers[low_read[n]])
                if i is None and j is None:
                    new_part.append(_rest_measure(master, k))
                    restate = True
                else:
                    if i is None:
                        m = _rest_measure(master, k)
                    else:
                        m = copy.deepcopy(measures[i])
                        if line is not None:
                            m = keep_line(m, upper=line[1])
                        if restate:
                            _restate(measures, i, m)
                    if lower is not None:
                        low = _rest_measure(master, k)
                        if j is not None:
                            low = copy.deepcopy(low_measures[j])
                            if restate:
                                _restate(low_measures, j, low)
                        m = stack(m, low)
                    restate = i is None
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


def _layout(score: ET.Element, first_id: int = 0) -> list[PhysicalPart]:
    """A score's parts as one 'system', so movements can be collated like systems are.

    Audiveris exports a part it read no label for as "Voice", so that name says nothing about
    which part it is: such parts are placed by clef, like unnamed staves in a system. Their
    logical ids count from first_id: within a book a logical part is the same part from system
    to system, but a movement's part 2 is not another's.
    """
    names = {
        sp.get("id"): None
        if _norm(sp.findtext("part-name")) == "voice"
        else sp.findtext("part-name")
        for sp in score.iter("score-part")
    }
    layout = []
    for i, part in enumerate(score.findall("part")):
        staves = _staff_count(part)
        total, together = attacks(part.findall("measure")) if staves == 1 else (0, 0)
        layout.append(
            PhysicalPart(
                names.get(part.get("id")),
                first_id + i,
                staves,
                clef=_usual_clef(part),
                lines=2 if two_lines(total, together) else 1,
            )
        )
    return layout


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
    layouts: list[list[PhysicalPart]] = []
    for score in scores:
        layouts.append(_layout(score, sum(len(layout) for layout in layouts)))
    reference, mapping, closed = collate_closed(layouts)

    out = ET.Element(scores[0].tag, scores[0].attrib)
    for child in scores[0]:
        if child.tag not in ("part-list", "part"):
            out.append(copy.deepcopy(child))
    part_list = ET.SubElement(out, "part-list")
    for c in range(len(reference)):
        # Named from a movement that has the part to itself, not a staff it shares; the first
        # that has a label for it, if any does (the engine reads labels on some pages only).
        own = [s for s in range(len(scores)) if c in mapping[s] and c not in closed[s]]
        labelled = [s for s in own if layouts[s][mapping[s].index(c)].name]
        s = next(
            iter(labelled or own),
            next(s for s in range(len(scores)) if c in mapping[s] or c in closed[s]),
        )
        k = mapping[s].index(c) if c in mapping[s] else closed[s][c][0]
        source = scores[s].findall("part")[k].get("id")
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
            line = closed[s].get(c)  # one singer's line of a part two share
            halves = [i for i, mapped in enumerate(mapping[s]) if mapped == c]
            lower: list[ET.Element] | None = None  # a two-staff part read as two (_split_at)
            if line is not None:
                measures = parts[line[0]].findall("measure")
            elif halves:
                measures = parts[halves[0]].findall("measure")
                if len(halves) == 2:
                    lower = parts[halves[1]].findall("measure")
            else:
                measures = []
            for k in range(len(master)):
                m = copy.deepcopy(measures[k]) if k < len(measures) else _rest_measure(master, k)
                if line is not None and k < len(measures):
                    m = keep_line(m, upper=line[1])
                if lower is not None:
                    m = stack(m, lower[k] if k < len(lower) else _rest_measure(master, k))
                m.set("number", str(number + k + 1))
                new_part.append(m)
        number += len(master)
    return out, mapping
