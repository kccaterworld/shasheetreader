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


def read_book_systems(omr: Path) -> tuple[list[list[PhysicalPart]], dict[int, int]]:
    """Return every system's physical parts (all pages, in order) and staff counts per logical."""
    with zipfile.ZipFile(omr) as z:
        book = ET.fromstring(z.read("book.xml"))
    staff_counts = {
        int(lp.get("id")): int(lp.get("staff-count", "1")) for lp in book.iter("logical-part")
    }
    systems = []
    for system in book.iter("system"):
        parts = []
        for part in system.findall("part"):
            lid = int(part.get("logical-id"))
            parts.append(PhysicalPart(part.get("name"), lid, staff_counts.get(lid, 1)))
        systems.append(parts)
    return systems, staff_counts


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
    """Map each system's physical parts to canonical part indices.

    The reference layout is the first system with the most parts. A system with the same
    staff-count signature maps positionally; otherwise parts are matched by name, then by order
    among the remaining reference parts with the same staff count.
    """
    reference = max(systems, key=len)
    ref_sig = [p.staff_count for p in reference]
    mapping = []
    for system in systems:
        if [p.staff_count for p in system] == ref_sig:
            mapping.append(list(range(len(reference))))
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
        if any(a is None for a in assigned):
            raise CollationError(f"cannot map system parts {system} onto {reference}")
        mapping.append(assigned)
    return mapping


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


def _measure_length(m: ET.Element) -> int:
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
    ET.SubElement(note, "duration").text = str(_measure_length(src))
    return m


def merge_parts(score: ET.Element, systems: list[list[PhysicalPart]]) -> ET.Element:
    """Return a new score-partwise tree with one part per canonical (reference) part.

    Measures are aligned by their number attribute because Audiveris sometimes omits a measure
    from a part instead of padding it; such gaps become whole-measure rests.
    """
    mapping = collate(systems)
    reference = max(systems, key=len)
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
