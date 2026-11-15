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
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET


@dataclass(frozen=True)
class PhysicalPart:
    name: str | None
    logical_id: int
    staff_count: int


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
    pages = {sheet.get("number"): sheet.findall("page") for sheet in book.findall("sheet")}
    scores = book.findall("score")
    if not scores:  # a book without movement records: treat it as one movement
        counts = _staff_counts(book.iter("logical-part"))
        return [[_system(sy, counts) for sy in book.iter("system")]]
    movements = []
    for score in scores:
        counts = _staff_counts(score.findall("logical-part"))
        systems = []
        for ref in score.findall("page"):
            sheet_pages = pages.get(ref.get("sheet-number"), [])
            idx = int(ref.get("sheet-page-id", "1")) - 1
            if not 0 <= idx < len(sheet_pages):
                raise CollationError(f"book refers to missing page {ref.attrib}")
            systems += [_system(sy, counts) for sy in sheet_pages[idx].findall("system")]
        movements.append(systems)
    return movements


def _staff_counts(logical_parts) -> dict[int, int]:
    return {int(lp.get("id")): int(lp.get("staff-count", "1")) for lp in logical_parts}


def _system(system: ET.Element, counts: dict[int, int]) -> list[PhysicalPart]:
    parts = []
    for part in system.findall("part"):
        lid = int(part.get("logical-id"))
        parts.append(PhysicalPart(part.get("name"), lid, counts.get(lid, 1)))
    return parts


def _norm(name: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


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
    staff-count signature maps positionally; otherwise parts are matched by name, then by order
    among the remaining reference parts with the same staff count. A part that still has no
    place (say a piano left out of the longest system) becomes a canonical part of its own:
    a separate line is better than losing its music.
    """
    reference = list(max(systems, key=len))
    ref_sig = [p.staff_count for p in reference]
    mapping = []
    for system in systems:
        if [p.staff_count for p in system] == ref_sig:
            mapping.append(list(range(len(ref_sig))))
            continue
        assigned: list[int | None] = [None] * len(system)
        used: set[int] = set()
        for i, part in enumerate(system):
            for j, ref in enumerate(reference):
                if (
                    j not in used
                    and ref.staff_count == part.staff_count
                    and names_match(part.name, ref.name)
                ):
                    assigned[i] = j
                    used.add(j)
                    break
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
    from a part instead of padding it; such gaps become whole-measure rests.
    """
    reference, mapping = collate_layout(systems)
    # Audiveris exports logical part N as MusicXML part "PN".
    parts = {p.get("id"): p for p in score.findall("part")}
    master = max(parts.values(), key=lambda p: len(p.findall("measure"))).findall("measure")
    numbers = [m.get("number") for m in master]
    if len(set(numbers)) != len(numbers):
        raise CollationError("duplicate measure numbers")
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
            index = {m.get("number"): i for i, m in enumerate(measures)}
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
    """A score's parts as one 'system', so movements can be collated like systems are."""
    names = {sp.get("id"): sp.findtext("part-name") for sp in score.iter("score-part")}
    return [
        PhysicalPart(
            names.get(part.get("id")),
            i,
            max((int(st.text) for st in part.iter("staves") if st.text), default=1),
        )
        for i, part in enumerate(score.findall("part"))
    ]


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
