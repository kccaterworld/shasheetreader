"""Re-collate Audiveris parts across systems.

Audiveris links a staff on system N to a part on system 1 only when the OCR'd names match
exactly, so "S." on later systems never joins "Soprano" and the export grows one MusicXML part
per label spelling. Its .omr book records which physical parts each system really contains, in
top-to-bottom order; this module uses that to map every system's parts onto the parts of a
reference system and rewrites the MusicXML so each part is one continuous line.

Only the standard library is used so this can run inside the slim web container.
"""

from __future__ import annotations

import copy
import math
import re
import zipfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET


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


class CollationError(Exception):
    """The .omr book and the MusicXML export disagree; keep Audiveris's own collation."""


def read_book_movements(omr: Path) -> list[list[list[PhysicalPart]]]:
    """Every movement's systems, each a list of physical parts in top-to-bottom order.

    Audiveris starts a new movement (one MusicXML file each) wherever a page's layout breaks
    with the one before, which on a poor scan can happen several times in one song. Each
    movement numbers its logical parts from 1 with its own staff counts, so its systems only
    make sense against its own logical-part list.
    """
    with zipfile.ZipFile(omr) as z:
        book = ET.fromstring(z.read("book.xml"))
        sheets = {sheet.get("number"): sheet.findall("page") for sheet in book.findall("sheet")}
        places = {n: _sheet_places(z, n) for n in sheets}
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
            page_places = places[number][idx] if idx < len(places[number]) else []
            for k, sy in enumerate(sheet_pages[idx].findall("system")):
                systems.append(_system(sy, counts, page_places[k] if k < len(page_places) else []))
        movements.append(systems)
    return movements


def _staff_counts(logical_parts) -> dict[int, int]:
    return {int(lp.get("id")): int(lp.get("staff-count", "1")) for lp in logical_parts}


def _system(
    system: ET.Element, counts: dict[int, int], places: list[tuple[float, str | None]]
) -> list[PhysicalPart]:
    parts = []
    found = system.findall("part")
    if len(places) != len(found):
        places = [(None, None)] * len(found)  # the sheet disagrees: go without
    for part, (offset, clef) in zip(found, places, strict=True):
        lid = int(part.get("logical-id"))
        parts.append(PhysicalPart(part.get("name"), lid, counts.get(lid, 1), offset, clef))
    return parts


def _sheet_places(z: zipfile.ZipFile, number: str) -> list[list[list[tuple[float, str | None]]]]:
    """For each page of a sheet, each system's parts as (offset, clef); see PhysicalPart."""
    try:
        sheet = ET.fromstring(z.read(f"sheet#{number}/sheet#{number}.xml"))
    except (KeyError, ET.ParseError):
        return []
    scale = sheet.find("scale/interline")
    interline = float(scale.get("main", 0)) if scale is not None else 0.0
    if interline <= 0:
        return []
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
            parts: list[tuple[float, str | None]] = []
            tops = []
            for part in system.findall("part"):
                points = part.findall("staff[1]/lines/line[1]/point")
                if not points:
                    parts = []
                    break
                tops.append(sum(float(pt.get("y", 0)) for pt in points) / len(points))
                staff_id = part.find("staff").get("id")
                parts.append(((tops[-1] - tops[0]) / interline, clefs.get(staff_id, (0, None))[1]))
            systems.append(parts)
        pages.append(systems)
    return pages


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
    """
    reference, mapping = collate_layout(systems)
    # Audiveris exports logical part N as MusicXML part "PN".
    parts = {p.get("id"): p for p in score.findall("part")}
    master = max(parts.values(), key=lambda p: len(p.findall("measure"))).findall("measure")
    numbers = _measure_keys(master)
    starts = _system_starts_of(master)
    if len(starts) != len(systems):
        raise CollationError(f"{len(starts)} systems in MusicXML vs {len(systems)} in book")
    for system in systems:
        for phys in system:
            if f"P{phys.logical_id}" not in parts:
                raise CollationError(f"no MusicXML part for logical {phys.logical_id}")

    out = ET.Element(score.tag, score.attrib)
    for child in score:
        if child.tag not in ("part-list", "part"):
            out.append(copy.deepcopy(child))
    part_list = ET.SubElement(out, "part-list")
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
        for el in sp.iter():
            if el.get("id", "").startswith(f"P{ref.logical_id}-"):
                el.set("id", el.get("id").replace(f"P{ref.logical_id}-", f"P{c + 1}-", 1))
        part_list.append(sp)

    bounds = starts + [len(master)]
    for c in range(len(reference)):
        new_part = ET.SubElement(out, "part", {"id": f"P{c + 1}"})
        prev_source = None
        restate = False  # next copied measure must restate its source's attributes
        for s, system in enumerate(systems):
            if c in mapping[s]:
                source_id = f"P{system[mapping[s].index(c)].logical_id}"
            else:
                # Part absent from this system (e.g. dropped staff): keep Audiveris's filler.
                source_id = prev_source or f"P{reference[c].logical_id}"
            measures = parts[source_id].findall("measure")
            index = {key: i for i, key in enumerate(_measure_keys(measures))}
            restate |= source_id != prev_source
            for k in range(bounds[s], bounds[s + 1]):
                i = index.get(numbers[k])
                if i is None:
                    new_part.append(_rest_measure(master, k))
                    restate = True
                    continue
                m = copy.deepcopy(measures[i])
                if restate:
                    carried = _carried_attributes(measures, i)
                    if carried is not None:
                        at = 1 if len(m) and m[0].tag == "print" else 0
                        m.insert(at, carried)
                    restate = False
                new_part.append(m)
            prev_source = source_id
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
