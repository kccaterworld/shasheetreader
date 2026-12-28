"""Classification (spec §6): singers vs instruments, with the all-vocal fallback."""

from dataclasses import replace
from fractions import Fraction

from shasheetreader.core.classify import classify
from shasheetreader.core.model import Event, EventKind, Part, PartKind, Pitch, Score


def _part(part_id, name, staves=1, lyric: str | None = None):
    staff_ids = [f"{part_id}#{i + 1}" for i in range(staves)]
    part = Part(part_id=part_id, name=name, staff_ids=staff_ids)
    events = []
    if lyric is not None:
        events.append(
            Event(
                EventKind.NOTE,
                Fraction(0),
                Fraction(1),
                part_id,
                staff_ids[0],
                f"{part_id}#1",
                1,
                pitch=Pitch("C", 4),
                lyric=lyric,
            )  # fmt: skip
        )
    return part, events


def _score(*entries) -> Score:
    score = Score()
    for part, events in entries:
        score.parts.append(part)
        score.events.extend(events)
    return score


def test_named_singers_win():
    s = _score(_part("P1", "Soprano", lyric="a"), _part("P2", "Alto", lyric="b"))
    classify(s)
    assert all(p.kind is PartKind.VOCAL for p in s.parts)
    assert all(p.confidence >= 0.9 for p in s.parts)


def test_named_singers_without_lyrics_stay_singers():
    """Hymns print the words once, under the soprano; the other named lines still sing."""
    s = _score(
        _part("P1", "Soprano", lyric="a"),
        _part("P2", "Alto"),
        _part("P3", "Tenor"),
        _part("P4", "Bass"),
        _part("P5", "", lyric="x"),  # a stray lyric on an unnamed staff is still not a singer
    )
    classify(s)
    assert [p.kind for p in s.parts[:4]] == [PartKind.VOCAL] * 4
    assert s.part("P5").kind is PartKind.ACCOMPANIMENT


def test_piano_is_not_vocal():
    """A named piano was classified, so the all-vocal fallback must not promote it."""
    s = _score(_part("P1", "Piano", staves=2))
    classify(s)
    assert s.parts[0].kind is PartKind.ACCOMPANIMENT
    assert any("no_vocal_parts" in w for w in s.warnings)


def test_section_label_counts_as_vocal():
    """'S1', 'A.II' and similar are standard choral abbreviations."""
    s = _score(_part("P1", "S1"), _part("P2", "A.II"), _part("P3", "Ten.3"))
    classify(s)
    assert all(p.kind is PartKind.VOCAL for p in s.parts)


def test_ocr_garbled_section_labels_are_read_as_sections():
    """A scan's "S I", "S II", "A I", "A II" come out of OCR as "Sl", "SI]", "Al", "All"."""
    s = _score(*(_part(f"P{i}", n) for i, n in enumerate(["Sl", "SI]", "Al", "All", "Tenor"])))
    classify(s)
    assert [p.name for p in s.parts] == ["Soprano 1", "Soprano 2", "Alto 1", "Alto 2", "Tenor"]
    assert all(p.kind is PartKind.VOCAL for p in s.parts)
    assert "name read as 'SI]'" in s.parts[1].evidence


def test_names_are_not_mistaken_for_garbled_sections():
    s = _score(_part("P1", "Bill"), _part("P2", "Ali"), _part("P3", "S II"), _part("P4", "Soprano"))
    classify(s)
    assert [p.name for p in s.parts] == ["Bill", "Ali", "Soprano 2", "Soprano"]


def test_section_labels_are_spelt_out_one_way():
    """OCR lost the first system's "Soprano", leaving the later systems' "S" beside "Alto";
    another score writes "Soprano I" beside "Alto 2", and an Italian one "Tenore." and
    "Basso", or the plurals "Soprani" and "Contralti". Singers see these names."""
    names = ["S", "A.", "Tenor", "B", "Soprano I", "Alto 2", "Ten. II", "bass1", "Basso continuo",
             "S2.", "Soprano l", "Alto ll", "Tenore.", "Basso-.", "Sopran",
             "Tenore II", "SZ", "Soprani", "Contralti", "Tenori", "Bassi", "Alti"]  # fmt: skip
    s = _score(*(_part(f"P{i}", n) for i, n in enumerate(names)))
    classify(s)
    assert [p.name for p in s.parts] == [
        "Soprano", "Alto", "Tenor", "Bass", "Soprano 1", "Alto 2", "Tenor 2", "Bass 1",
        "Basso continuo", "Soprano 2", "Soprano 1", "Alto 2", "Tenor", "Bass", "Soprano",
        "Tenor 2", "Soprano 2", "Soprano", "Alto", "Tenor", "Bass", "Alto",
    ]  # fmt: skip
    assert "name read as 'S'" in s.parts[0].evidence
    assert not any("name read as" in e for e in s.parts[2].evidence)


def test_a_descant_over_named_singers_sings_but_a_descant_recorder_does_not():
    s = _score(
        _part("P1", "Descant", lyric="a"),
        _part("P2", "Soprano", lyric="b"),
        _part("P3", "Alto", lyric="c"),
        _part("P4", "Descant Recorder"),
    )
    classify(s)
    assert [p.kind for p in s.parts] == [PartKind.VOCAL] * 3 + [PartKind.ACCOMPANIMENT]


def test_a_singer_labelled_only_in_digits_is_a_voice():
    """OCR read a smudged "S1" as "81": a singer, by its lyrics among the others, but no name."""
    s = _score(_part("P1", "Soprano", lyric="a"), _part("P2", "81", lyric="b"),
               _part("P3", "Alto", lyric="c"))  # fmt: skip
    classify(s)
    assert s.parts[1].kind is PartKind.VOCAL and s.parts[1].name == "Voice"
    assert "name read as '81'" in s.parts[1].evidence


def test_lyrics_beside_named_singers_do_not_make_an_instrument_vocal():
    """Audiveris sometimes glues a lyric onto an accompaniment staff; the labels should win."""
    s = _score(
        _part("P1", "Soprano", lyric="a"),
        _part("P2", "Alto", lyric="b"),
        _part("P3", "Violino I", lyric="x"),
    )
    classify(s)
    assert s.part("P1").kind is PartKind.VOCAL
    assert s.part("P2").kind is PartKind.VOCAL
    assert s.part("P3").kind is PartKind.ACCOMPANIMENT


def test_a_staff_between_the_singers_and_the_piano_sings():
    """SSA: OCR read the Alto label as "_", and the words, printed once between the staves, went
    to the staff above. A staff between the choir and the piano is the lowest singers'."""
    s = _score(
        _part("P1", "Soprano", lyric="a"),
        _part("P2", "_", lyric="b"),
        _part("P3", "Piano", staves=2),
    )
    classify(s)
    assert [p.kind for p in s.parts] == [PartKind.VOCAL, PartKind.VOCAL, PartKind.ACCOMPANIMENT]

    # Below the piano, or above a single staff, it is still a stray lyric.
    s = _score(
        _part("P1", "Soprano", lyric="a"),
        _part("P2", "Piano", staves=2),
        _part("P3", "_", lyric="b"),
    )
    classify(s)
    assert s.part("P3").kind is PartKind.ACCOMPANIMENT


def test_unknown_parts_beside_singers_become_accompaniment():
    s = _score(_part("P1", "Soprano", lyric="a"), _part("P2", "", staves=1))
    classify(s)
    assert s.part("P2").kind is PartKind.ACCOMPANIMENT
    assert "labelled singers" in " ".join(s.part("P2").evidence)


def test_in_B_does_not_match_bass():
    """A transposing-instrument indicator must not slip into the vocal set."""
    s = _score(_part("P1", "Soprano", lyric="a"), _part("P2", "in B"))
    classify(s)
    assert s.part("P2").kind is not PartKind.VOCAL


def test_two_staves_without_a_label_defaults_to_accompaniment():
    """Classical convention: a grand staff with no name is piano, not an unnamed choir."""
    s = _score(_part("P1", "", staves=2))
    classify(s)
    # No singers at all triggers the all-vocal fallback; add one so the piano decision stands.
    s2 = _score(_part("P1", "Soprano", lyric="a"), _part("P2", "", staves=2))
    classify(s2)
    assert s2.part("P2").kind is PartKind.ACCOMPANIMENT


def test_fallback_when_nothing_classifies():
    """Spec §6: all-vocal fallback with a warning that triggers an auto-report."""
    s = _score(_part("P1", "???", staves=1), _part("P2", "", staves=1))
    classify(s)
    assert all(p.kind is PartKind.VOCAL for p in s.parts)
    assert all(p.confidence == 0.0 for p in s.parts)
    assert any("classification_fallback" in w for w in s.warnings)


def test_instruments_in_many_languages():
    s = _score(_part("P1", "Soprano", lyric="a"), _part("P2", "Flöte"), _part("P3", "Fagotto"),
               _part("P4", "Violoncello"))  # fmt: skip
    classify(s)
    assert [p.kind for p in s.parts[1:]] == [PartKind.ACCOMPANIMENT] * 3


def test_a_section_label_repeated_as_its_abbreviation_is_still_a_singer():
    """Audiveris often gives a staff labelled "T" the abbreviation "T" too: still one label."""
    tenor, events = _part("P2", "T", lyric="la")
    tenor.abbreviation = "T"
    second, more = _part("P3", "S2", lyric="la")
    second.abbreviation = "S2"
    s = _score(_part("P1", "Soprano", lyric="a"), (tenor, events), (second, more))
    classify(s)
    assert [p.kind for p in s.parts] == [PartKind.VOCAL] * 3


def test_a_lyric_staff_between_labelled_singers_is_a_singer():
    """OCR made "Soprano / Alto" into "mm"; a staff with lyrics between two singers is one too."""
    s = _score(
        _part("P1", "Voice", lyric="a"),
        _part("P2", "mm", lyric="b"),
        _part("P3", "Bass", lyric="c"),
    )
    classify(s)
    assert s.part("P2").kind is PartKind.VOCAL
    assert "between labelled singers" in " ".join(s.part("P2").evidence)
    below = _score(_part("P1", "Soprano", lyric="a"), _part("P2", "", lyric="x"))
    classify(below)
    assert below.part("P2").kind is PartKind.ACCOMPANIMENT


def test_a_lead_is_a_singer_but_a_lead_guitar_is_not():
    s = _score(_part("P1", "Lead", lyric="a"), _part("P2", "Soprano", lyric="b"),
               _part("P3", "Lead Guitar"), _part("P4", "Violin Solo"))  # fmt: skip
    classify(s)
    vocal, accompaniment = PartKind.VOCAL, PartKind.ACCOMPANIMENT
    assert [p.kind for p in s.parts] == [vocal, vocal, accompaniment, accompaniment]


def test_an_unlabelled_staff_without_lyrics_beside_singers_is_not_one():
    """Audiveris calls a staff it read no label for "Voice"; split-off piano staves end up so."""
    s = _score(_part("P0", "Voice"), _part("P1", "Soprano", lyric="a"), _part("P2", "Alto"),
               _part("P3", "Voice"), _part("P4", "Voice", lyric="b"),
               _part("P5", "Piano", staves=2))  # fmt: skip
    classify(s)
    vocal, accompaniment = PartKind.VOCAL, PartKind.ACCOMPANIMENT
    # Above the choir it may be a descant; below, a stray staff unless it has words.
    assert [p.kind for p in s.parts] == [vocal, vocal, vocal, accompaniment, vocal, accompaniment]


def test_a_stray_syllable_does_not_make_an_unlabelled_staff_a_singer():
    """OCR hangs a syllable of the singers' words on a split-off piano staff now and then."""
    piano, events = _part("P3", "Voice", lyric="love")
    events += [replace(events[0], onset=Fraction(i), lyric=None) for i in range(1, 40)]
    s = _score(_part("P1", "Soprano", lyric="a"), _part("P2", "Alto"), (piano, events))
    classify(s)
    assert s.part("P3").kind is PartKind.ACCOMPANIMENT


def test_a_shows_roles_sing_beside_its_chorus_and_its_lead_sheet_does_not():
    """A musical's vocal score: roles by name, the Company as S/A over T/B (read as "S" and
    "B"), and a "Lead Sheet", which is the piano with chord symbols."""
    s = _score(
        _part("P1", "Hermes", lyric="a"),
        _part("P2", "W 5", lyric="b"),
        _part("P3", "S", lyric="c"),
        _part("P4", "B"),
        _part("P5", "Co.", lyric="d"),
        _part("P6", "Lead Sheet", staves=2),
        _part("P7", "Vc.", lyric="e"),
    )
    classify(s)
    assert [p.kind for p in s.parts] == [PartKind.VOCAL] * 5 + [PartKind.ACCOMPANIMENT] * 2
    assert "labelled, with lyrics of its own" in s.part("P1").evidence


def test_a_labelled_staff_with_a_few_of_the_singers_words_is_not_a_singer():
    """Horns "in Es" caught 1-4% of the singers' syllables; a role sings its own words."""
    horn, events = _part("P3", "in Es", lyric="love")
    events += [replace(events[0], onset=Fraction(i), lyric=None) for i in range(1, 40)]
    s = _score(_part("P1", "Soprano", lyric="a"), _part("P2", "Alto"), (horn, events))
    classify(s)
    assert s.part("P3").kind is PartKind.ACCOMPANIMENT


def test_voice_staves_without_lyrics_stay_singers_when_no_staff_has_a_singers_name():
    """A hymn on staves all called "Voice" prints its words under the top staff only."""
    s = _score(_part("P1", "Voice", lyric="a"), _part("P2", "Voice"))
    classify(s)
    assert [p.kind for p in s.parts] == [PartKind.VOCAL, PartKind.VOCAL]


def test_lyrics_under_staves_only_called_voice_make_a_singer():
    """OCR read a closed-score hymn's lower label as "I": nothing else names a singer there."""
    s = _score(_part("P1", "Voice", lyric="a"), _part("P2", "I", lyric="b"))
    classify(s)
    assert [p.kind for p in s.parts] == [PartKind.VOCAL, PartKind.VOCAL]
