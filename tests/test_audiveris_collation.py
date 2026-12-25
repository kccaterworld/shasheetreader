import io
import zipfile
from dataclasses import replace
from xml.etree import ElementTree as ET

import numpy as np
import pymupdf
import pytest
from PIL import Image

from shasheetreader.omr.audiveris_collation import (
    CollationError,
    PhysicalPart,
    collate,
    collate_closed,
    collate_layout,
    join_movements,
    merge_parts,
    names_match,
    read_book_movements,
    split_fragments,
    with_lines,
)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("S.", "Soprano"),
        ("Soprano", "SOPRANO"),
        ("T 1", "Tenor 1"),
        ("Bar.", "Baritone"),
        ("81", "Soprano 1"),  # OCR's "S1"
        ("S1", "Sl"),  # OCR's "S I" or "S1"
        ("SI", "Soprano 1"),
        ("SI]", "S2"),  # OCR's "S II"
        ("SZ", "S2"),  # OCR's "S2"
    ],
)
def test_names_match(a, b):
    assert names_match(a, b)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("S.", "Alto"),
        ("T1", "Tenor 2"),
        (None, "Bass"),
        ("", "Bass"),
        ("Pno.", "Soprano"),
        ("Sl", "S2"),
        ("Si", "S1"),  # a word, not OCR's numeral
        ("S", "Solo"),  # a section is not a soloist
    ],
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


def test_a_name_spelt_as_the_reference_spells_it_wins_over_an_abbreviation():
    """ "S." abbreviates "Solo" as well, but the reference has an "S." of its own."""
    systems = [
        [P("Solo", 1), P("S.", 2), P("S2.", 3), P("A.", 4)],
        [P("W.", 5), P("S.", 2), P("A.", 4)],
        [P("S.", 2), P("A.", 4)],
    ]
    assert collate(systems)[1:] == [[0, 1, 3], [1, 3]]


def test_a_staff_labelled_for_another_number_of_its_section_is_not_that_part():
    """SSAA under a descant: OCR read "S1" as "81" on the full system and kept "Soprano 2" and
    "Alto 2" on the first, which has no descant. Soprano 2 cannot be S1, so the first system's
    staves are the four under the descant; an unlabelled system of the same staves follows."""
    full = [G(1, 0), G(2, 13, name="81"), G(4, 27), G(5, 41), G(6, 55)]
    first = [G(3, 0), G(4, 13, name="Soprano 2"), G(5, 26), G(6, 39, name="Alto 2")]
    later = [G(3, 0), G(4, 13), G(5, 26), G(6, 39)]
    assert collate([full, first, later]) == [[0, 1, 2, 3, 4], [1, 2, 3, 4], [1, 2, 3, 4]]


def test_a_label_ocr_misread_still_finds_its_part():
    """SSAA under a descant, the reference's "S1" read as "Sl". A system without the descant
    labels its staves "S1", "SZ" and "A.": they are the three under it, not the top three."""
    full = [G(1, 0, name="descant"), G(2, 13, name="Sl"), G(3, 26, name="S2"), G(4, 39)]
    later = [G(5, 0, name="S1"), G(6, 13, name="SZ"), G(7, 28, name="A.")]
    assert collate([full, later]) == [[0, 1, 2, 3], [1, 2, 3]]


def test_a_section_its_labels_number_sings_one_staff_in_unison():
    """The labels number the sopranos' two staves (OCR's "Sl" and "SI]" for S I and S II); a
    system printing one soprano staff, one line on it, gives that line to both."""
    full = [G(1, 0, name="Sl"), G(2, 13, name="SI]"), G(3, 26, name="A."), G(4, 39, "F", "B.")]
    one = [G(5, 0, name="S"), G(3, 13, name="A."), G(4, 26, "F", "B.")]
    _, mapping, closed = collate_closed([full, one])
    assert mapping[1] == [0, 2, 3]
    assert closed[1] == {0: (0, True), 1: (0, False)}


def test_a_treble_clef_with_an_8_under_it_is_the_tenors():
    """Only the tenors sing: their one staff is not the sopranos', whatever the order says."""
    tenor = PhysicalPart(None, 3, 1, 24, "G", octave_below=True)
    full = [G(1, 0), G(2, 12), tenor, G(4, 36, "F")]
    alone = [PhysicalPart(None, 5, 1, 0, "G", octave_below=True)]
    assert collate([full, alone]) == [[0, 1, 2, 3], [2]]


def test_labels_of_the_reference_layout_place_a_system_the_reference_has_none_on():
    """The engine read no labels on the first full system, but did on the next of its layout:
    "T." and "B." alone are the tenors and basses, not the top two staves."""
    plain = [G(1, 0), G(2, 12), G(3, 24), G(4, 36)]
    named = [G(5, 0, name="S."), G(6, 12, name="A."), G(7, 24, name="T."), G(8, 36, name="B.")]
    low = [G(9, 0, name="T."), G(10, 12, name="B.")]
    assert collate([plain, named, low]) == [[0, 1, 2, 3], [0, 1, 2, 3], [2, 3]]


def test_a_soloists_staff_is_a_part_of_its_own():
    """A soloist over the altos while the sopranos rest, then over the sopranos: not the
    sopranos' part, but one of its own, above the part under it where it first appears."""
    piano = PhysicalPart(None, 7, 2, 48, "G")
    full = [G(1, 0, name="S."), G(2, 12, name="A."), G(3, 24, name="T."), G(4, 36, "F"), piano]
    solo = [G(5, 0, name="(Solo)"), G(2, 12, name="A."), G(3, 24), G(4, 36, "F"), piano]
    both = [G(5, 0, name="(Solo)"), G(6, 12, name="(others)"), G(2, 24), G(3, 36), G(4, 48, "F")]
    reference, mapping = collate_layout([full, solo, both])
    assert [p.name for p in reference] == ["S.", "(Solo)", "A.", "T.", None, None]
    assert mapping == [[0, 2, 3, 4, 5], [1, 2, 3, 4, 5], [1, 0, 2, 3, 4]]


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


def test_a_piano_read_as_two_parts_in_one_system_is_still_one_part():
    """The longest system has the piano's hands as two parts; the usual layout is the reference,
    and both hands map to the piano."""
    split = [P("S", 1), P("A", 2), P(None, 3), P(None, 4)]
    systems = [
        split,
        [P(None, 1), P(None, 2), P("Piano", 5, 2)],
        [P(None, 1), P(None, 2), P(None, 5, 2)],
    ]
    reference, mapping = collate_layout(systems)
    assert [p.staff_count for p in reference] == [1, 1, 2]
    assert mapping == [[0, 1, 2, 2], [0, 1, 2], [0, 1, 2]]
    # The upper hand may carry the piano's label, where the whole piano has none.
    labelled = [P("S", 1), P("A", 2), P("PIANO.", 3), P(None, 4)]
    assert collate_layout([labelled, systems[1], systems[2]])[1][0] == [0, 1, 2, 2]
    # Hands with labels of their own are singers' staves, as the piano's layout is not the usual.
    singers = [P("S", 1), P("A", 2), P("T", 3), P("B", 4)]
    assert collate_layout([singers, systems[1]])[1] == [[0, 1, 2, 3], [0, 1, 4]]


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
    assert filler.get("print-object") == "no"  # nothing of the altos was printed there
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


def _staves_movement(parts: list[tuple[str, str, int]]) -> ET.Element:
    """A movement of one measure per part, each part given as (name, clef, staves)."""
    ids = [f"P{i + 1}" for i in range(len(parts))]
    score = _score(
        {pid: [_measure(1, divisions=1, clef=clef, pitch="C")]
         for pid, (_, clef, _) in zip(ids, parts, strict=True)},
        {pid: name for pid, (name, _, _) in zip(ids, parts, strict=True)},
    )  # fmt: skip
    for part, (_, _, staves) in zip(score.findall("part"), parts, strict=True):
        if staves > 1:
            ET.SubElement(part.find("measure/attributes"), "staves").text = str(staves)
    for note in score.iter("note"):
        ET.SubElement(note, "duration").text = "4"
    return score


SATB_STAVES = [("Voice", "G", 1), ("Voice", "G", 1), ("Voice", "G", 1), ("Voice", "F", 1)]
PIANO = ("Piano", "G", 2)


def test_movements_parts_are_not_the_same_parts_by_number():
    """Within a book a logical part is one part from system to system, but each movement's parts
    are its own: where a soloist's movement (Solo, Piano) goes says nothing about a men's
    chorus movement's (T, B), though both are parts 1 and 2."""
    full = _staves_movement([*SATB_STAVES, PIANO])
    solo = _staves_movement([("Solo", "G", 1), PIANO])
    men = _staves_movement([("Voice", "G", 1), ("Voice", "F", 1)])
    _, mapping = join_movements([full, solo, men])
    assert mapping[2] == [2, 3]  # the tenors and basses, not a part of its own and the piano


def test_after_a_double_chorus_the_choir_is_the_first_and_the_children_their_own():
    """Carmina Burana: a movement for two choirs, then one for a children's choir over the
    choir. The choir is the first choir's, though the second's staves sit by the piano; the
    children ("Ragazzi") are a part of their own, as a soloist's staff is."""
    double = _staves_movement([*SATB_STAVES, *SATB_STAVES, PIANO])
    children = _staves_movement([("Ragazzi", "G", 1), *SATB_STAVES, PIANO])
    reference, mapping = join_movements([double, children])
    names = [sp.findtext("part-name") for sp in reference.iter("score-part")]
    assert names[0] == "Ragazzi"
    assert mapping == [list(range(1, 10)), [0, 1, 2, 3, 4, 9]]


def test_a_label_misread_in_a_joined_movement_gives_way_to_clefs_in_order():
    """A movement whose only label, "S", sits on its third staff (OCR of "T"): the label
    cannot hold with the clefs in order, so it is not the sopranos'."""
    names = ("Soprani", "Contralti", "Tenori", "Bassi")
    first_choir = [(name, clef, 1) for name, (_, clef, _) in zip(names, SATB_STAVES, strict=True)]
    double = _staves_movement([*first_choir, *SATB_STAVES, PIANO])
    misread = [("Voice", "G", 1), ("Voice", "G", 1), ("S", "G", 1), ("Voice", "F", 1), PIANO]
    _, mapping = join_movements([double, _staves_movement(misread)])
    assert mapping[1] == [0, 1, 2, 3, 8]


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
    assert rest.get("print-object") == "no"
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


IL = 20  # interline of the drawn pages, pixels


def _book(tmp_path, systems, joined, ocr=None, printed=None):
    """An .omr of one page: systems are lists of (logical id, staff top y, clef); joined says
    which neighbouring systems a barline runs between. Every system has two measures.

    ocr names parts as Audiveris read them, by (system, logical id); printed gives each
    system's labels as the page's PDF prints them, one per part (None: no label).
    """
    height = max(top for system in systems for _, top, _ in system) + 200
    book = ET.Element("book")
    book_sheet = ET.SubElement(book, "sheet", number="1")
    if printed is not None:
        pdf = tmp_path / "score.pdf"
        doc = pymupdf.open()
        page = doc.new_page(width=800, height=height)  # one point per sheet pixel
        for system, labels in zip(systems, printed, strict=True):
            for (_, top, _), label in zip(system, labels, strict=True):
                if label:
                    page.insert_text((20, top + 2.5 * IL), label, fontsize=IL)
        doc.save(pdf)
        source = ET.SubElement(book_sheet, "input")
        ET.SubElement(source, "path").text = str(pdf)
        ET.SubElement(source, "number").text = "1"
    sheet = ET.SubElement(book_sheet, "page", id="1")
    score = ET.SubElement(book, "score")
    for lid in sorted({lid for system in systems for lid, _, _ in system}):
        ET.SubElement(score, "logical-part", id=str(lid), **{"staff-count": "1"})
    ET.SubElement(score, "page", **{"sheet-number": "1", "sheet-page-id": "1"})
    drawn = ET.Element("sheet")
    ET.SubElement(drawn, "picture", width="800", height=str(height))
    ET.SubElement(ET.SubElement(drawn, "scale"), "interline", main=str(IL))
    page = ET.SubElement(drawn, "page")
    dark = np.zeros((height, 800), dtype=bool)
    staff_id = 0
    for s, system in enumerate(systems):
        names = [(ocr or {}).get((s, lid)) for lid, _, _ in system]
        ET.SubElement(sheet, "system").extend(
            ET.Element("part", {"logical-id": str(lid), **({"name": n} if n else {})})
            for (lid, _, _), n in zip(system, names, strict=True)
        )
        drawn_system = ET.SubElement(page, "system")
        for _ in range(2):
            ET.SubElement(drawn_system, "stack")
        for lid, top, clef in system:
            staff_id += 1
            staff = ET.SubElement(ET.SubElement(drawn_system, "part", id=str(lid)), "staff",
                                  id=str(staff_id), left="100", right="700")  # fmt: skip
            lines = ET.SubElement(staff, "lines")
            for k in range(5):
                line = ET.SubElement(lines, "line")
                for x in (100, 700):
                    ET.SubElement(line, "point", x=str(x), y=str(top + k * IL))
                dark[top + k * IL : top + k * IL + 2, 100:700] = True
            sig = ET.SubElement(ET.SubElement(drawn_system, "sig"), "inters")
            bounds = ET.SubElement(ET.SubElement(sig, "clef", shape=f"{clef}_CLEF",
                                                 staff=str(staff_id)), "bounds")  # fmt: skip
            bounds.attrib.update(x="110", y=str(top), w="20", h="80")
        dark[system[0][1] : system[-1][1] + 4 * IL, 100:103] = True  # each system's barline
    for upper, lower in joined:
        dark[systems[upper][-1][1] : systems[lower][0][1], 100:103] = True
    png = io.BytesIO()
    Image.fromarray(np.where(dark, 0, 255).astype(np.uint8)).save(png, "PNG")
    omr = tmp_path / "score.omr"
    with zipfile.ZipFile(omr, "w") as z:
        z.writestr("book.xml", ET.tostring(book))
        z.writestr("sheet#1/sheet#1.xml", ET.tostring(drawn))
        z.writestr("sheet#1/BINARY.png", png.getvalue())
    return omr


def test_a_system_audiveris_split_is_read_back_as_one(tmp_path):
    """Its treble staff came out as one system and its bass staff as the next."""
    systems = [[(2, 100, "G")], [(3, 260, "F")], [(2, 500, "G"), (3, 660, "F")]]
    omr = _book(tmp_path, systems, joined=[(0, 1)])
    [movement] = read_book_movements(omr)
    assert [[(p.logical_id, p.fragment, p.offset) for p in s] for s in movement] == [
        [(2, 0, 0.0), (3, 1, 8.0)],
        [(2, 0, 0.0), (3, 0, 8.0)],
    ]
    assert split_fragments(movement, collate(movement)) == [[0], [1], [0, 1]]


def test_a_part_the_engine_left_unlinked_is_a_collation_failure(tmp_path):
    """A sheet the engine broke off reading leaves parts with no logical part: the book cannot
    be collated (and the export is used as it is), rather than the reading failing."""
    omr = _book(tmp_path, [[(2, 100, "G"), (3, 260, "F")]], joined=[])
    with zipfile.ZipFile(omr) as z:
        files = {name: z.read(name) for name in z.namelist()}
    book = ET.fromstring(files["book.xml"])
    del book.find(".//system/part").attrib["logical-id"]
    files["book.xml"] = ET.tostring(book)
    with zipfile.ZipFile(omr, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    with pytest.raises(CollationError):
        read_book_movements(omr)


def test_systems_not_joined_by_a_line_stay_apart(tmp_path):
    systems = [[(2, 100, "G")], [(3, 260, "F")], [(2, 500, "G"), (3, 660, "F")]]
    [movement] = read_book_movements(_book(tmp_path, systems, joined=[]))
    assert [[p.logical_id for p in s] for s in movement] == [[2], [3], [2, 3]]


def test_merge_lays_the_measures_of_a_split_system_side_by_side():
    """Audiveris exported the split system as two: the bass's measures 3-4 are 1-2's."""

    def part(first, second, third):  # each a pair of pitches, or None for rests
        return [
            _measure(n, divisions=1 if n == 1 else None, new_system=n in (3, 5), pitch=pitch)
            for n, pitch in enumerate([*(first or [None] * 2), *(second or [None] * 2), *third], 1)
        ]

    score = _score({"P1": part("CD", None, "GA"), "P2": part(None, "EF", "BC")},
                   {"P1": "Voice", "P2": "Voice"})  # fmt: skip
    split = [G(1, 0), replace(G(2, 8, "F"), fragment=1)]
    merged = merge_parts(score, [split, [G(1, 0), G(2, 8, "F")]])
    parts = merged.findall("part")
    steps = [[m.findtext("note/pitch/step") for m in p.findall("measure")] for p in parts]
    assert steps == [list("CDGA"), list("EFBC")]
    assert [m.get("number") for m in parts[1].findall("measure")] == ["1", "2", "3", "4"]


def test_printed_labels_place_staves_ocr_misread(tmp_path):
    """Don't Worry Be Happy hides staves while they rest: systems of Whistle, Soprano, Alto,
    Tenor and Bass, and later of Solo, S., S2., A., A2., T. and B., all evenly spaced. OCR read
    "8." and "82." for the S labels, so neither name nor spacing placed the short systems; the
    PDF's own text holds the labels as printed."""
    five = [(1, 100, "G"), (2, 200, "G"), (3, 300, "G"), (4, 400, "G"), (5, 500, "F")]
    seven = [(6, 700, "G"), (7, 800, "G"), (8, 900, "G"), (9, 1000, "G"), (10, 1100, "G"),
             (4, 1200, "G"), (5, 1300, "F")]  # fmt: skip
    ocr = {(0, 2): "8.", (1, 6): "Solo", (1, 8): "82.", (1, 10): "AZ."}
    printed = [["Whistle", "Soprano", "Alto", "Tenor", "Bass"],
               ["Solo", "S.", "S2.", "A.", "A2.", "T.", "B."]]  # fmt: skip

    [as_read] = read_book_movements(_book(tmp_path, [five, seven], [], ocr=ocr))
    assert collate(as_read)[0] == [2, 3, 4, 5, 6]  # pushed down past the soprano

    [movement] = read_book_movements(_book(tmp_path, [five, seven], [], ocr, printed))
    assert [p.name for p in movement[1]] == printed[1]
    assert all(p.printed for system in movement for p in system)
    assert collate(movement) == [[0, 1, 3, 5, 6], list(range(7))]


def test_ocr_names_stay_where_the_page_prints_no_labels(tmp_path):
    systems = [[(1, 100, "G"), (2, 200, "F")], [(1, 400, "G"), (2, 500, "F")]]
    ocr = {(0, 1): "Soprano", (0, 2): "Bass"}
    omr = _book(tmp_path, systems, [], ocr, printed=[[None, None], [None, None]])
    [movement] = read_book_movements(omr)
    assert [[p.name for p in system] for system in movement] == [["Soprano", "Bass"], [None, None]]
    assert not any(p.printed for system in movement for p in system)


def test_a_part_absent_from_a_system_borrows_neither_notes_nor_name():
    """This Land Is Your Land: a first system of one choir staff ("Soprano Alto", read as
    "Alto"), later the choir on two staves. Audiveris gave that first staff the logical part
    the tenors' bass staff has later, so the part's first measures are the choir's notes and its
    name is the choir staff's label; neither belongs to the tenors and basses."""
    score = _score(
        {
            "P1": [_measure(1, divisions=1), _measure(2, new_system=True, clef="G", pitch="E")],
            "P2": [
                _measure(1, divisions=1, clef="G", pitch="C"),
                _measure(2, new_system=True, clef="F", pitch="D"),
            ],
        },
        {"P1": "Voice", "P2": "Alto"},
    )
    systems = [[P("Alto", 2)], [P(None, 1), P(None, 2)]]
    merged = merge_parts(score, systems)

    upper, lower = merged.findall("part")
    assert [sp.findtext("part-name") for sp in merged.iter("score-part")] == ["Alto", "Voice"]
    assert [m.findtext("note/pitch/step") for m in upper.findall("measure")] == ["C", "E"]
    first, second = lower.findall("measure")
    assert first.find("note/rest") is not None  # not the choir's C a second time
    # The clef in force before is not restated ahead of the part's own, as if it were the part's.
    assert [c.findtext("sign") for c in second.iter("clef")] == ["F"]
    assert second.findtext("note/pitch/step") == "D"


def _bar(number, *pitches, new_system=False, clef=None, times=1):
    """A bar of one whole note, a chord of several (pitches such as "C5"), or a rest; or of
    that note or chord struck times over."""
    m = ET.Element("measure", number=str(number))
    if new_system:
        ET.SubElement(m, "print", {"new-system": "yes"})
    attrs = ET.SubElement(m, "attributes")
    ET.SubElement(attrs, "divisions").text = "1"
    if clef:
        ET.SubElement(ET.SubElement(attrs, "clef"), "sign").text = clef
    for _ in range(times):
        for k, name in enumerate(pitches or [None]):
            n = ET.SubElement(m, "note")
            if k:
                ET.SubElement(n, "chord")
            if name:
                pitch = ET.SubElement(n, "pitch")
                ET.SubElement(pitch, "step").text = name[0]
                ET.SubElement(pitch, "octave").text = name[1:]
            else:
                ET.SubElement(n, "rest")
            ET.SubElement(n, "duration").text = str(4 // times)
    return m


def _sounding(part):
    return [
        [
            n.findtext("pitch/step") + n.findtext("pitch/octave")
            for n in m.iter("note")
            if n.find("pitch") is not None
        ]
        for m in part.findall("measure")
    ]


def test_a_system_in_closed_score_gives_each_singer_their_line():
    """Open score S, A, T, B, then a system of SA and TB staves sharing stems: the women's
    staff's top notes are the sopranos', its bottom ones the altos', and so on."""
    score = _score(
        {
            "P1": [_bar(1, "C5", clef="G"), _bar(2, new_system=True)],
            "P2": [_bar(1, "A4", clef="G"), _bar(2, new_system=True)],
            "P3": [_bar(1, "E4", clef="G"), _bar(2, new_system=True)],
            "P4": [_bar(1, "C3", clef="F"), _bar(2, new_system=True)],
            "P5": [_bar(1), _bar(2, "D5", "B4", new_system=True, clef="G", times=4)],
            "P6": [_bar(1), _bar(2, "G3", "G2", new_system=True, clef="F", times=4)],
        },
        {"P1": "S.", "P2": "A.", "P3": "T.", "P4": "B.", "P5": "Voice", "P6": "Voice"},
    )
    systems = [
        [G(1, 0, "G", "S."), G(2, 10, "G", "A."), G(3, 20, "G", "T."), G(4, 30, "F", "B.")],
        [G(5, 0), G(6, 12, "F")],
    ]
    merged = merge_parts(score, with_lines(score, systems))
    assert [sp.findtext("part-name") for sp in merged.iter("score-part")] == [
        "S.",
        "A.",
        "T.",
        "B.",
    ]
    assert [_sounding(p) for p in merged.findall("part")] == [
        [["C5"], ["D5"] * 4],
        [["A4"], ["B4"] * 4],
        [["E4"], ["G3"] * 4],
        [["C3"], ["G2"] * 4],
    ]


def test_a_section_divided_over_two_staves_shares_one_where_the_score_prints_one():
    """The altos on two staves in the first system; on one in the second, two lines on it; and
    singing in unison on it in the third, the sopranos resting. Each half takes its line, and
    both the unison; the halves are named after the section's label."""
    score = _score(
        {
            "P1": [
                _bar(1, "C5", clef="G"),
                _bar(2, "D5", new_system=True),
                _bar(3, new_system=True),
            ],
            "P2": [_bar(1, "A4", clef="G"), _bar(2, new_system=True), _bar(3, new_system=True)],
            "P3": [_bar(1, "F4", clef="G"), _bar(2, new_system=True), _bar(3, new_system=True)],
            "P4": [
                _bar(1, "C3", clef="F"),
                _bar(2, "D3", new_system=True),
                _bar(3, "E3", new_system=True),
            ],
            "P5": [
                _bar(1),
                _bar(2, "B4", "G4", new_system=True, clef="G", times=4),
                _bar(3, "A4", new_system=True, times=4),
            ],
        },
        {"P1": "S.", "P2": "", "P3": "", "P4": "B.", "P5": "A."},
    )
    systems = [
        [G(1, 0, "G", "S."), G(2, 12), G(3, 24), G(4, 36, "F", "B.")],
        [G(1, 0, "G", "S."), G(5, 12, "G", "A."), G(4, 24, "F", "B.")],
        [G(5, 0, "G", "A."), G(4, 12, "F", "B.")],
    ]
    merged = merge_parts(score, with_lines(score, systems))
    assert [sp.findtext("part-name") for sp in merged.iter("score-part")] == [
        "S.",
        "A. 1",
        "A. 2",
        "B.",
    ]
    assert [_sounding(p) for p in merged.findall("part")] == [
        [["C5"], ["D5"], []],
        [["A4"], ["B4"] * 4, ["A4"] * 4],
        [["F4"], ["G4"] * 4, ["A4"] * 4],
        [["C3"], ["D3"], ["E3"]],
    ]


def test_two_staves_of_one_singer_each_are_not_closed_score():
    """Tenors and basses resting, their staves hidden: the sopranos and altos keep their own."""
    score = _score(
        {
            "P1": [_bar(1, "C5", clef="G"), _bar(2, "D5", new_system=True)],
            "P2": [_bar(1, "A4", clef="G"), _bar(2, "B4", new_system=True)],
            "P3": [_bar(1, "E4", clef="G"), _bar(2, new_system=True)],
            "P4": [_bar(1, "C3", clef="F"), _bar(2, new_system=True)],
        },
        {"P1": "S.", "P2": "A.", "P3": "T.", "P4": "B."},
    )
    systems = [
        [G(1, 0, "G", "S."), G(2, 10, "G", "A."), G(3, 20, "G", "T."), G(4, 30, "F", "B.")],
        [G(1, 0), G(2, 10)],
    ]
    merged = merge_parts(score, with_lines(score, systems))
    assert [_sounding(p) for p in merged.findall("part")][:2] == [
        [["C5"], ["D5"]],
        [["A4"], ["B4"]],
    ]


def test_a_piano_read_as_two_staves_of_chords_is_not_closed_score():
    """A system the engine read as the piano's two hands alone: chords on both, no singers.
    Its staves are not SA and TB, so no singer takes a note of a chord."""
    score = _score(
        {
            "P1": [_bar(1, "C5", clef="G"), _bar(2, new_system=True)],
            "P2": [_bar(1, "A4", clef="G"), _bar(2, new_system=True)],
            "P3": [_bar(1, "E4", clef="G"), _bar(2, new_system=True)],
            "P4": [_bar(1, "C3", clef="F"), _bar(2, new_system=True)],
            "P5": [_bar(1, "C4", "E4", clef="G"), _bar(2, new_system=True)],
            "P6": [_bar(1), _bar(2, "B4", "G4", new_system=True, clef="G", times=4)],
            "P7": [_bar(1), _bar(2, "C6", "A5", new_system=True, times=4)],
        },
        {"P1": "S", "P2": "A", "P3": "T", "P4": "B", "P5": "Piano", "P6": "", "P7": ""},
    )
    piano = PhysicalPart(None, 5, 2, 40, "G")
    systems = [
        [G(1, 0, "G", "S"), G(2, 10, "G", "A"), G(3, 20, "G", "T"), G(4, 30, "F", "B"), piano],
        [G(6, 0), G(7, 12, None)],
    ]
    merged = merge_parts(score, with_lines(score, systems))
    second = [_sounding(p)[1] for p in merged.findall("part")]
    assert all(len(notes) != 4 for notes in second), second


def test_a_piano_read_as_two_parts_is_stacked_back_into_its_two_staves():
    piano = ET.Element("measure", number="1")
    attrs = ET.SubElement(piano, "attributes")
    ET.SubElement(attrs, "divisions").text = "1"
    ET.SubElement(attrs, "staves").text = "2"
    for staff, sign in enumerate("GF", 1):
        clef = ET.SubElement(attrs, "clef", number=str(staff))
        ET.SubElement(clef, "sign").text = sign
    for staff, pitch in enumerate(("E4", "C3"), 1):
        if staff == 2:
            ET.SubElement(ET.SubElement(piano, "backup"), "duration").text = "4"
        n = ET.SubElement(piano, "note")
        p = ET.SubElement(n, "pitch")
        ET.SubElement(p, "step").text, ET.SubElement(p, "octave").text = pitch[0], pitch[1:]
        ET.SubElement(n, "duration").text = "4"
        ET.SubElement(n, "voice").text = str(4 * staff - 3)
        ET.SubElement(n, "staff").text = str(staff)
    score = _score(
        {
            "P1": [_bar(1, "C5", clef="G"), _bar(2, "D5", new_system=True)],
            "P2": [_bar(1, "A4", clef="G"), _bar(2, "B4", new_system=True)],
            "P3": [piano, _bar(2, new_system=True)],
            "P4": [_bar(1), _bar(2, "G4", "B4", new_system=True, clef="G")],
            "P5": [_bar(1), _bar(2, "G2", new_system=True, clef="F")],
        },
        {"P1": "S", "P2": "A", "P3": "Piano", "P4": "", "P5": ""},
    )
    systems = [
        [G(1, 0, "G", "S"), G(2, 10, "G", "A"), PhysicalPart("Piano", 3, 2, 20, "G")],
        [G(1, 0), G(2, 10), G(4, 20), G(5, 30, "F")],
    ]
    merged = merge_parts(score, with_lines(score, systems))
    assert [sp.findtext("part-name") for sp in merged.iter("score-part")] == ["S", "A", "Piano"]
    second = merged.findall("part")[2].findall("measure")[1]
    staves = [(n.findtext("pitch/step") + n.findtext("pitch/octave"), n.findtext("staff"))
              for n in second.iter("note")]  # fmt: skip
    assert staves == [("G4", "1"), ("B4", "1"), ("G2", "2")]
    assert [c.findtext("sign") for c in second.iter("clef") if c.get("number") == "2"] == ["F"]


def test_a_movement_with_the_piano_read_as_two_parts_joins_it_as_one():
    whole = _movement(
        {"P1": [_bar(1, "C5")], "P2": [_bar(1, "A4")], "P3": [_bar(1, "E4", "C4")]},
        staves={"P3": 2},
    )
    split = _movement(
        {
            "P1": [_bar(1, "D5")],
            "P2": [_bar(1, "B4")],
            "P3": [_bar(1, "G4", "B4")],
            "P4": [_bar(1, "G2", clef="F")],
        }
    )
    for sp in split.iter("score-part"):
        if sp.get("id") in ("P3", "P4"):
            sp.find(
                "part-name"
            ).text = "Voice"  # the engine's name for a staff it read no label for
    joined, mapping = join_movements([whole, split])
    assert mapping == [[0, 1, 2], [0, 1, 2, 2]]
    piano = joined.findall("part")[2].findall("measure")[1]
    assert [n.findtext("staff") for n in piano.iter("note")] == ["1", "1", "2"]


def test_a_movement_in_closed_score_joins_an_open_one_line_by_line():
    """Long PDFs are read in batches: one all in closed score joins one in open score."""
    open_score = _movement(
        {
            "P1": [_bar(1, "C5")],
            "P2": [_bar(1, "A4")],
            "P3": [_bar(1, "E4")],
            "P4": [_bar(1, "C3", clef="F")],
        }  # fmt: skip
    )
    closed = _movement(
        {"P1": [_bar(1, "D5", "B4", times=4)], "P2": [_bar(1, "G3", "G2", clef="F", times=4)]}
    )
    joined, _ = join_movements([open_score, closed])
    assert [_sounding(p) for p in joined.findall("part")] == [
        [["C5"], ["D5"] * 4],
        [["A4"], ["B4"] * 4],
        [["E4"], ["G3"] * 4],
        [["C3"], ["G2"] * 4],
    ]
