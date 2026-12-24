from xml.etree import ElementTree as ET

import pytest

from shasheetreader.omr.audiveris_collation import (
    CollationError,
    PhysicalPart,
    collate,
    collate_layout,
    join_movements,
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


def test_part_missing_from_the_reference_becomes_its_own_line():
    # The longest system leaves the piano out; dropping its music would lose notes.
    systems = [[P("Piano", 1, 2)], [P("Soprano", 2), P("Alto", 3)]]
    reference, mapping = collate_layout(systems)
    assert reference == [P("Soprano", 2), P("Alto", 3), P("Piano", 1, 2)]
    assert mapping == [[2], [0, 1]]


def test_extra_line_is_reused_when_audiveris_links_the_same_part_again():
    systems = [[P(None, 1), P(None, 2)], [P(None, 3, 2)], [P(None, 3, 2)]]
    assert collate(systems) == [[0, 1], [2], [2]]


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


def _movement(parts: dict[str, list[ET.Element]], staves: dict[str, int] | None = None):
    score = _score(parts, {pid: pid for pid in parts})
    for pid, n in (staves or {}).items():
        part = next(p for p in score.findall("part") if p.get("id") == pid)
        attrs = part.find("measure/attributes")
        if attrs is None:
            attrs = ET.Element("attributes")
            part.find("measure").insert(0, attrs)
        ET.SubElement(attrs, "staves").text = str(n)
    for note in score.iter("note"):
        ET.SubElement(note, "duration").text = "4"
    return score


def test_join_movements_renumbers_and_matches_parts_by_layout():
    first = _movement(
        {
            "P1": [_measure(1, divisions=1, pitch="C"), _measure(2, pitch="D")],
            "P2": [_measure(1, divisions=1, pitch="E"), _measure(2, pitch="F")],
            "P3": [_measure(1, divisions=1, pitch="G"), _measure(2, pitch="A")],
        },
        {"P3": 2},
    )
    # The second movement lost the middle part; the piano is still recognisable by its two staves.
    second = _movement(
        {
            "P1": [_measure(1, divisions=1, pitch="B")],
            "P2": [_measure(1, divisions=1, pitch="C")],
        },
        {"P2": 2},
    )
    joined, mapping = join_movements([first, second])

    assert mapping == [[0, 1, 2], [0, 2]]
    parts = joined.findall("part")
    assert len(parts) == 3
    for part in parts:
        assert [m.get("number") for m in part.findall("measure")] == ["1", "2", "3"]
    assert parts[0].findall("measure")[2].findtext("note/pitch/step") == "B"
    assert parts[2].findall("measure")[2].findtext("note/pitch/step") == "C"
    rest = parts[1].findall("measure")[2].find("note")
    assert rest.find("rest").get("measure") == "yes"
    assert rest.findtext("duration") == "4"


def test_join_of_one_movement_is_unchanged():
    only = _movement({"P1": [_measure(1, divisions=1, pitch="C")]})
    joined, mapping = join_movements([only])
    assert joined is only
    assert mapping == [[0]]


def G(lid, offset, clef="G", name=None):
    """A part placed on the page: offset in interlines below the system's first staff."""
    return PhysicalPart(name, lid, 1, offset, clef)


def test_a_staff_missing_from_a_system_leaves_a_gap_that_places_the_rest():
    # Audiveris lost the alto staff: soprano, then a double gap, then tenor and bass.
    satb = [G(5, 0, name="Soprano"), G(6, 10.8, name="Alto"), G(7, 21.6, name="Tenor"),
            G(8, 32.6, "F", name="Bass")]  # fmt: skip
    assert collate([satb, [G(6, 0), G(7, 21.6), G(8, 32.3, "F")]])[1] == [0, 2, 3]


def test_choir_staves_under_a_descant_keep_their_place():
    """Closed score with a descant over some systems: the usual two staves are the choir's,
    and a lone bass staff is the bass, though order alone would put them at the top."""
    with_descant = [G(1, 0), G(2, 12.3), G(3, 27.5, "F")]
    systems = [with_descant, [G(2, 0), G(3, 14.3, "F")], [G(3, 0, "F")]]
    assert collate(systems) == [[0, 1, 2], [1, 2], [2]]


def test_tighter_spacing_alone_does_not_move_parts():
    # A system set closer than the reference, and the percussion staff resting.
    full = [G(19, 0, name="Soprano"), G(20, 13.5, name="Alto"), G(21, 27.7, name="Tenor"),
            G(22, 42.3, "F", name="Bass"), G(23, 53.4, "P", name="Vocal Percussion")]  # fmt: skip
    tight = [G(20, 0), G(21, 10.8), G(22, 23.3), G(23, 34.2, "F")]
    assert collate([full, tight])[1] == [0, 1, 2, 3]


@pytest.mark.parametrize("default_name", ["", "Voice"])
def test_join_movements_follows_clefs_when_names_are_missing(default_name):
    """A closed SATB score whose second movement adds a descant on top: the first movement's
    treble and bass staves are the second's lower two, not its upper two. The bass part's clef
    was misread once at its start; the clef it holds for most measures is the one that counts.
    Audiveris exports an unlabelled part as "Voice", which names nothing."""

    def unnamed(parts):
        score = _movement(parts)
        for name in score.iter("part-name"):
            name.text = default_name
        return score

    first = unnamed({
        "P1": [_measure(1, divisions=1, clef="G", pitch="E")],
        "P2": [_measure(1, divisions=1, clef="F", pitch="C")],
    })  # fmt: skip
    second = unnamed({
        "P1": [_measure(1, divisions=1, clef="G", pitch="A"), _measure(2), _measure(3)],
        "P2": [_measure(1, divisions=1, clef="G", pitch="F"), _measure(2), _measure(3)],
        "P3": [_measure(1, divisions=1, clef="C", pitch="D"), _measure(2, clef="F"), _measure(3)],
    })  # fmt: skip
    _, mapping = join_movements([first, second])
    assert mapping == [[1, 2], [0, 1, 2]]


def test_merge_keeps_measures_that_share_a_number_apart():
    """Audiveris numbers the first two measures of a new page alike (17, 17), in every part."""
    numbers = [16, 17, 17, 18]
    score = _score(
        {
            "P1": [
                _measure(n, divisions=1 if i == 0 else None, pitch="CDEF"[i], new_system=i == 1)
                for i, n in enumerate(numbers)
            ],
            "P2": [
                _measure(n, divisions=1 if i == 0 else None, pitch="GABC"[i], new_system=i == 1)
                for i, n in enumerate(numbers)
            ],
        },  # fmt: skip
        {"P1": "S.", "P2": "A."},
    )
    systems = [[P("Soprano", 1), P("Alto", 2)], [P("S.", 1), P("A.", 2)]]
    out = merge_parts(score, systems)
    parts = out.findall("part")
    steps = [[m.findtext("note/pitch/step") for m in p.findall("measure")] for p in parts]
    assert steps == [list("CDEF"), list("GABC")]


def test_join_counts_staves_audiveris_numbered_but_did_not_declare():
    """A piano part whose <staves> was left out still has notes on staff 2: it is the piano."""
    first = _movement(
        {"P1": [_measure(1, divisions=1, pitch="C")], "P2": [_measure(1, divisions=1, pitch="E")]},
        staves={"P2": 2},
    )
    second = _movement(
        {"P1": [_measure(1, divisions=1, pitch="D")], "P2": [_measure(1, divisions=1, pitch="F")]}
    )
    ET.SubElement(second.findall("part")[1].find("measure/note"), "staff").text = "2"
    joined, mapping = join_movements([first, second])
    assert mapping == [[0, 1], [0, 1]]
    assert len(joined.findall("part")) == 2


def test_merge_names_a_part_after_a_labelled_staff_when_the_reference_has_none():
    """The widest system may be one where OCR read no labels; another system's labels count."""
    score = _score(
        {
            "P1": [_measure(1, divisions=1, pitch="C"), _measure(2, new_system=True)],
            "P2": [_measure(1, divisions=1, pitch="E"), _measure(2, new_system=True)],
            "P3": [_measure(1, divisions=1), _measure(2, new_system=True, pitch="D")],
        },
        {"P1": "Voice", "P2": "Voice", "P3": "Soprano"},
    )
    systems = [[P(None, 1), P(None, 2)], [P("Soprano", 3)]]
    merged = merge_parts(score, systems)
    assert [sp.findtext("part-name") for sp in merged.iter("score-part")] == ["Soprano", "Voice"]
    assert [sp.get("id") for sp in merged.iter("score-part")] == ["P1", "P2"]


def test_merge_does_not_take_a_stray_letter_for_a_label():
    """OCR picks up single letters of lyrics or verse marks as part names: "i" names nothing."""
    score = _score(
        {
            "P1": [_measure(1, divisions=1, pitch="C"), _measure(2, new_system=True)],
            "P2": [_measure(1, divisions=1), _measure(2, new_system=True, pitch="D")],
        },
        {"P1": "Voice", "P2": "i"},
    )
    systems = [[P(None, 1)], [P("i", 2)]]
    merged = merge_parts(score, systems)
    assert [sp.findtext("part-name") for sp in merged.iter("score-part")] == ["Voice"]
