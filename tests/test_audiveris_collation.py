from xml.etree import ElementTree as ET

import pytest

from shasheetreader.omr.audiveris_collation import (
    CollationError,
    PhysicalPart,
    collate,
    merge_parts,
    names_match,
)


@pytest.mark.parametrize(
    ("a", "b"),
    [("S.", "Soprano"), ("Soprano", "SOPRANO"), ("T 1", "Tenor 1"), ("Bar.", "Baritone")],
)
def test_names_match(a, b):
    assert names_match(a, b)


@pytest.mark.parametrize(
    ("a", "b"),
    [("S.", "Alto"), ("T1", "Tenor 2"), (None, "Bass"), ("", "Bass"), ("Pno.", "Soprano")],
)
def test_names_do_not_match(a, b):
    assert not names_match(a, b)


def P(name, lid, staves=1):
    return PhysicalPart(name, lid, staves)


def test_same_layout_maps_positionally_despite_abbreviations():
    systems = [
        [P("Soprano", 5), P("Alto", 6), P("Piano", 9, 2)],
        [P("S.", 1), P("A.", 2), P(None, 9, 2)],
    ]
    assert collate(systems) == [[0, 1, 2], [0, 1, 2]]


def test_dropped_part_maps_by_name_then_order():
    systems = [
        [P("Soprano", 1), P("Alto", 2), P("Tenor", 3), P("Bass", 4)],
        [P("A.", 5), P("B.", 6)],  # soprano and tenor tacet on this system
        [P(None, 7), P(None, 8)],  # unnamed: fall back to order
    ]
    assert collate(systems) == [[0, 1, 2, 3], [1, 3], [0, 1]]


def test_unmappable_staff_configuration_raises():
    systems = [[P("Piano", 1, 2)], [P("Soprano", 2), P("Alto", 3)]]
    with pytest.raises(CollationError):
        collate(systems)


def _measure(number, *, new_system=False, divisions=None, clef=None, pitch=None):
    m = ET.Element("measure", number=str(number))
    if new_system:
        ET.SubElement(m, "print", {"new-system": "yes"})
    if divisions or clef:
        attrs = ET.SubElement(m, "attributes")
        if divisions:
            ET.SubElement(attrs, "divisions").text = str(divisions)
        if clef:
            c = ET.SubElement(attrs, "clef")
            ET.SubElement(c, "sign").text = clef
    n = ET.SubElement(m, "note")
    if pitch:
        p = ET.SubElement(n, "pitch")
        ET.SubElement(p, "step").text = pitch
    else:
        ET.SubElement(n, "rest", measure="yes")
    return m


def _score(parts: dict[str, list[ET.Element]], names: dict[str, str]) -> ET.Element:
    score = ET.Element("score-partwise")
    plist = ET.SubElement(score, "part-list")
    for pid in parts:
        sp = ET.SubElement(plist, "score-part", id=pid)
        ET.SubElement(sp, "part-name").text = names[pid]
    for pid, measures in parts.items():
        part = ET.SubElement(score, "part", id=pid)
        part.extend(measures)
    return score


def test_merge_joins_abbreviated_part_and_carries_its_divisions():
    # P1 "S." only sounds on system 2; P2 "Soprano" only on system 1. Their divisions differ.
    score = _score(
        {
            "P1": [
                _measure(1, divisions=4, clef="G"),
                _measure(2, new_system=True, pitch="E"),
            ],
            "P2": [
                _measure(1, divisions=8, clef="G", pitch="C"),
                _measure(2, new_system=True),
            ],
        },
        {"P1": "S.", "P2": "Soprano"},
    )
    systems = [[P("Soprano", 2)], [P("S.", 1)]]
    merged = merge_parts(score, systems)

    parts = merged.findall("part")
    assert [p.get("id") for p in parts] == ["P1"]
    assert [sp.findtext("part-name") for sp in merged.iter("score-part")] == ["Soprano"]
    m1, m2 = parts[0].findall("measure")
    assert m1.find("note/pitch/step").text == "C"
    assert m2.find("note/pitch/step").text == "E"
    # System 2 comes from a different source part, so its divisions are restated after <print>.
    assert m2[0].tag == "print"
    assert m2[1].tag == "attributes"
    assert m2[1].findtext("divisions") == "4"


def test_merge_fills_measure_audiveris_omitted_with_whole_rest():
    full = [_measure(1, divisions=2, pitch="C"), _measure(2, pitch="D"), _measure(3, pitch="E")]
    gappy = [_measure(1, divisions=2, pitch="G"), _measure(3, pitch="B")]  # no measure 2
    for m in full + gappy:
        m.find("note").append(ET.Element("duration"))
        m.find("note/duration").text = "8"
    score = _score({"P1": full, "P2": gappy}, {"P1": "Soprano", "P2": "Alto"})

    merged = merge_parts(score, [[P("Soprano", 1), P("Alto", 2)]])

    alto = merged.findall("part")[1].findall("measure")
    assert [m.get("number") for m in alto] == ["1", "2", "3"]
    filler = alto[1].find("note")
    assert filler.find("rest").get("measure") == "yes"
    assert filler.findtext("duration") == "8"
    assert alto[1].findtext("attributes/divisions") == "2"
    assert alto[2].findtext("note/pitch/step") == "B"


def test_merge_rejects_system_count_mismatch():
    score = _score({"P1": [_measure(1, pitch="C")]}, {"P1": "Soprano"})
    with pytest.raises(CollationError):
        merge_parts(score, [[P("Soprano", 1)], [P("S.", 1)]])
