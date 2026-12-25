"""Voice separation (spec §7): artifact absorption, divisi and shared stems, naming."""

from dataclasses import replace
from fractions import Fraction

from shasheetreader.core.model import (
    Direction,
    Event,
    EventKind,
    Measure,
    Part,
    PartKind,
    Pitch,
    Score,
    Staff,
)
from shasheetreader.core.voices import assign_voices


def _note(part, voice, pitch_name, onset=0, duration=1):
    step, octave = pitch_name[0], int(pitch_name[1:])
    return Event(
        kind=EventKind.NOTE, onset=Fraction(onset), duration=Fraction(duration),
        part_id=part, staff_id=f"{part}#1", voice_id=f"{part}#{voice}", measure=1,
        pitch=Pitch(step, octave),
    )  # fmt: skip


def _part(part_id, name, kind=PartKind.VOCAL):
    return Part(part_id=part_id, name=name, kind=kind, staff_ids=[f"{part_id}#1"])


def _line(part, voice, pitch, n=8, start=0):
    return [_note(part, voice, pitch, onset=start + i) for i in range(n)]


def names(score):
    return [v.name for v in score.voices]


def test_open_satb_keeps_part_names():
    score = Score(parts=[_part("P1", "Soprano"), _part("P2", "Alto"),
                         _part("P3", "Tenor"), _part("P4", "Bass")])  # fmt: skip
    for part, pitch in zip(score.parts, ["C5", "A4", "E4", "C3"], strict=True):
        score.events += _line(part.part_id, 1, pitch)
    assign_voices(score)
    assert names(score) == ["Soprano", "Alto", "Tenor", "Bass"]


def test_closed_satb_on_generic_staves_becomes_satb():
    """Mutopia labels every staff "Voice": four lines, top down, are S, A, T and B."""
    score = Score(parts=[_part("P1", "Voice"), _part("P2", "Voice")])
    score.events += _line("P1", 1, "C5") + _line("P1", 2, "E4")
    score.events += _line("P2", 1, "G3") + _line("P2", 2, "C3")
    assign_voices(score)
    assert names(score) == ["Soprano", "Alto", "Tenor", "Bass"]


def test_two_named_singers_on_one_staff():
    score = Score(parts=[_part("P1", "Soprano/Alto")])
    score.events += _line("P1", 1, "C5") + _line("P1", 2, "C4")
    assign_voices(score)
    assert names(score) == ["Soprano", "Alto"]


def test_artifact_voice_is_absorbed_where_a_voice_is_silent():
    """A 1-note voice is an engine artifact; its note goes to the line resting at that moment."""
    score = Score(parts=[_part("P1", "Choir")])
    score.events += _line("P1", 1, "C5", n=8)
    lower = _line("P1", 2, "C4", n=8)
    del lower[3]  # the alto rests on beat 3...
    score.events += lower
    score.events.append(_note("P1", 3, "D4", onset=3))  # ...where the stray note sits
    assign_voices(score)
    assert len(score.voices) == 2
    alto = score.voices[1]
    assert any(e.onset == 3 and e.pitch.name == "D4" for e in score.events_of(alto.voice_id))
    assert any("separate voice" in n for n in alto.notes)


def test_divisi_becomes_two_full_length_lines():
    """Spec §7: S1 and S2 are full-length; outside the split both carry the unison."""
    score = Score(parts=[_part("P1", "Soprano")])
    unison = _line("P1", 1, "C5", n=6)
    split = [_note("P1", 1, "E5", onset=6 + i) for i in range(4)]
    split += [_note("P1", 1, "C5", onset=6 + i) for i in range(4)]
    score.events += unison + split
    assign_voices(score)
    assert names(score) == ["Soprano 1", "Soprano 2"]
    s1, s2 = score.voices
    assert s1.divisi_of == "Soprano" and s2.divisi_of == "Soprano"
    for voice in (s1, s2):
        assert len(score.events_of(voice.voice_id)) == 10  # 6 unison + 4 split
    assert {e.pitch.name for e in score.events_of(s1.voice_id) if e.onset >= 6} == {"E5"}
    assert {e.pitch.name for e in score.events_of(s2.voice_id) if e.onset >= 6} == {"C5"}


def test_numbered_divisi_lines_get_letters():
    """Three lines on staves called "Voice" are numbered; the third's divisi is 3a and 3b."""
    score = Score(parts=[_part("P1", "Voice"), _part("P2", "Voice")])
    score.events += _line("P1", 1, "C5", n=10) + _line("P1", 2, "E4", n=10)
    score.events += _line("P2", 1, "C3", n=10)
    score.events += [_note("P2", 1, "G3", onset=i) for i in range(4)]
    assign_voices(score)
    assert names(score) == ["Voice 1", "Voice 2", "Voice 3a", "Voice 3b"]
    assert score.voices[2].divisi_of == "Voice 3"


def test_a_few_stray_chords_stay_chords():
    """Three chords in a long line are not a divisi; no duplicate track."""
    score = Score(parts=[_part("P1", "Soprano")])
    score.events += _line("P1", 1, "C5", n=40)
    score.events += [_note("P1", 1, "E5", onset=i) for i in (5, 9, 13)]
    assign_voices(score)
    assert names(score) == ["Soprano"]
    assert any("chords kept" in w for w in score.voices[0].warnings)


def test_names_are_unique():
    """Names become file names; two staves both called "Choir" must not collide."""
    score = Score(parts=[_part("P1", "Choir"), _part("P2", "Choir")])
    score.events += _line("P1", 1, "C5") + _line("P2", 1, "C3")
    assign_voices(score)
    assert len(set(names(score))) == 2


def test_accompaniment_parts_get_no_voices():
    """A piano must not be exported as a vocal line (spec §6)."""
    score = Score(parts=[_part("P1", "Soprano"), _part("P2", "Piano", PartKind.ACCOMPANIMENT)])
    score.events += _line("P1", 1, "C5") + _line("P2", 1, "C3")
    assign_voices(score)
    assert [v.part_id for v in score.voices] == ["P1"]
    assert all(e.voice_id == "P2#1" for e in score.events if e.part_id == "P2")


def test_closed_satb_under_a_descant_becomes_satb():
    """Two staves of two singers, women over men, are S/A/T/B whatever OCR made of their labels."""
    score = Score(parts=[_part("P1", "Descant"), _part("P2", "Alto"), _part("P3", "Bass")])
    score.events += _line("P1", 1, "G5")
    score.events += _line("P2", 1, "C5") + _line("P2", 2, "E4")
    score.events += _line("P3", 1, "G3") + _line("P3", 2, "C3")
    assign_voices(score)
    assert names(score) == ["Descant", "Soprano", "Alto", "Tenor", "Bass"]


def test_an_unlabelled_solo_over_closed_satb_is_just_voice():
    """No staff has a label: the solo over the choir's two staves needs no number."""
    score = Score(parts=[_part("P1", "Voice"), _part("P2", "Voice"), _part("P3", "Voice")])
    score.events += _line("P1", 1, "A4")
    score.events += _line("P2", 1, "C5") + _line("P2", 2, "E4")
    score.events += _line("P3", 1, "G3") + _line("P3", 2, "C3")
    assign_voices(score)
    assert names(score) == ["Voice", "Soprano", "Alto", "Tenor", "Bass"]


def _chords_over_two_voices(lower_clef):
    score = Score(parts=[_part("P1", "Alto"), _part("P2", "Bass")])
    score.staves = [Staff("P1#1", "P1", "G"), Staff("P2#1", "P2", lower_clef)]
    score.events += _line("P1", 1, "C5", n=10)  # a divisi now and then: one singer
    score.events += [_note("P1", 1, "E4", onset=i) for i in (0, 2, 4, 6)]
    score.events += _line("P2", 1, "G3") + _line("P2", 2, "C3")
    return score


def test_a_treble_staff_over_a_bass_staff_is_closed_satb():
    """A divisi over two voices: the clefs say S/A over T/B, whatever the labels."""
    score = _chords_over_two_voices("F")
    assign_voices(score)
    assert names(score) == ["Soprano", "Alto", "Tenor", "Bass"]

    score = _chords_over_two_voices("G")  # two treble staves: nothing says the lower is men
    assign_voices(score)
    assert "Soprano" not in names(score)


def test_a_staff_read_by_one_of_its_two_labels_names_both():
    """ "Soprano I" over "Soprano II" beside one staff: OCR keeps one line of the label. With
    no staff of its own for Soprano 1, the staff's two lines are Soprano 1 and 2."""
    score = Score(parts=[_part("P1", "Soprano 2"), _part("P2", "Alto 1")])
    score.events += _line("P1", 1, "C5", n=10) + [
        _note("P1", 1, "A4", onset=i) for i in (0, 2, 4, 6)
    ]
    score.events += _line("P2", 1, "F4", n=10) + [
        _note("P2", 1, "D4", onset=i) for i in (0, 2, 4, 6)
    ]
    assign_voices(score)
    assert names(score) == ["Soprano 1", "Soprano 2", "Alto 1", "Alto 2"]

    divided = Score(parts=[_part("P1", "Soprano 1"), _part("P2", "Soprano 2")])
    divided.events += _line("P1", 1, "C5")
    divided.events += _line("P2", 1, "A4", n=10) + [
        _note("P2", 1, "F4", onset=i) for i in (0, 2, 4, 6)
    ]
    assign_voices(divided)
    assert names(divided) == ["Soprano 1", "Soprano 2a", "Soprano 2b"]

    # Read as two singers rather than one's divisi, the same (and the staff below is the altos').
    two = Score(parts=[_part("P1", "Soprano 1"), _part("P2", "Voice")])
    two.events += _line("P1", 1, "C5") + _line("P1", 2, "A4") + _line("P2", 1, "F4")
    assign_voices(two)
    assert names(two) == ["Soprano 1", "Soprano 2", "Alto"]

    # Soprano 2 is two singers of its own staff: Soprano 1's divisi is still 1a and 1b.
    beside = Score(parts=[_part("P1", "Soprano 1"), _part("P2", "Soprano 2")])
    beside.events += _line("P1", 1, "C5", n=10) + [
        _note("P1", 1, "A4", onset=i) for i in (0, 2, 4, 6)
    ]
    beside.events += _line("P2", 1, "G4") + _line("P2", 2, "E4")
    assign_voices(beside)
    assert names(beside)[:2] == ["Soprano 1a", "Soprano 1b"]


def test_unlabelled_staves_beside_numbered_ones_take_the_numbers_between():
    """SSAA with OCR keeping "Soprano 1" and "Alto 2" only: the staves between are Soprano 2
    and Alto 1."""
    parts = [
        ("P1", "Soprano 1", "C5"),
        ("P2", "Voice", "A4"),
        ("P3", "", "F4"),
        ("P4", "Alto 2", "D4"),
    ]
    score = Score(parts=[_part(pid, name) for pid, name, _ in parts])
    for pid, _, pitch in parts:
        score.events += _line(pid, 1, pitch)
    assign_voices(score)
    assert names(score) == ["Soprano 1", "Soprano 2", "Alto 1", "Alto 2"]


def test_an_unlabelled_staff_under_the_sopranos_of_ssa_is_the_altos():
    """ "Soprano I / Soprano II" on one staff, "Alto" lost by OCR on the staff below."""
    score = Score(parts=[_part("P1", "Soprano 1"), _part("P2", "Voice")])
    score.events += _line("P1", 1, "D5") + _line("P1", 2, "B4") + _line("P2", 1, "G4")
    assign_voices(score)
    assert names(score) == ["Soprano 1", "Soprano 2", "Alto"]

    # A staff of tenors' notes is not taken for the altos: with a bass below it, say.
    mixed = Score(parts=[_part("P1", "Soprano"), _part("P2", "Voice"), _part("P3", "Voice")])
    mixed.events += _line("P1", 1, "D5") + _line("P2", 1, "G4") + _line("P3", 1, "C3")
    assign_voices(mixed)
    assert names(mixed)[1] != "Alto"


def test_labels_in_capitals_name_lines_in_title_case():
    score = Score(parts=[_part("P1", "SOPRANO"), _part("P2", "BASS 1"), _part("P3", "SATB")])
    for part, pitch in zip(score.parts, ["C5", "C3", "E4"], strict=True):
        score.events += _line(part.part_id, 1, pitch)
    assign_voices(score)
    assert names(score) == ["Soprano", "Bass 1", "SATB"]


def test_a_bracketed_label_names_its_line_without_the_brackets():
    score = Score(parts=[_part("P1", "(Solo)"), _part("P2", "Soprano")])
    score.events += _line("P1", 1, "E5") + _line("P2", 1, "C5")
    assign_voices(score)
    assert names(score) == ["Solo", "Soprano"]


def test_two_singers_on_a_numbered_staff_get_letters():
    """Two singers sharing the "Soprano 2" staff are 2a and 2b, as its divisi would be."""
    score = Score(parts=[_part("P1", "Soprano 1"), _part("P2", "Soprano 2")])
    score.events += _line("P1", 1, "C5") + _line("P2", 1, "A4") + _line("P2", 2, "F4")
    assign_voices(score)
    assert names(score) == ["Soprano 1", "Soprano 2a", "Soprano 2b"]


def test_divided_sections_keep_their_names():
    """SSAA and TTBB on two staves are not closed SATB: their names or pitches say so."""
    ssaa = Score(parts=[_part("P1", "Soprano"), _part("P2", "Alto")])
    ssaa.events += _line("P1", 1, "C5") + _line("P1", 2, "A4")
    ssaa.events += _line("P2", 1, "F4") + _line("P2", 2, "D4")
    assign_voices(ssaa)
    assert names(ssaa) == ["Soprano 1", "Soprano 2", "Alto 1", "Alto 2"]

    ttbb = Score(parts=[_part("P1", "Men"), _part("P2", "Men")])
    ttbb.events += _line("P1", 1, "D4") + _line("P1", 2, "B3")
    ttbb.events += _line("P2", 1, "G3") + _line("P2", 2, "D3")
    assign_voices(ttbb)
    assert "Soprano" not in names(ttbb)


def _at(part, voice, pitch, onset, measure):
    note = _note(part, voice, pitch, onset=onset)
    return replace(note, measure=measure)


def test_a_staff_written_as_chords_and_as_two_voices_is_two_singers():
    """Closed score: shared stems where the rhythm agrees, two voices where it does not."""
    score = Score(parts=[_part("P1", "Tenor/Bass")])
    for i in range(8):  # measures 1-2: one voice of chords
        score.events += [_at("P1", 1, "E4", i, 1 + i // 4), _at("P1", 1, "C3", i, 1 + i // 4)]
    for i in range(8, 16):  # measures 3-4: tenor and bass in voices of their own
        score.events += [_at("P1", 1, "G3", i, 1 + i // 4), _at("P1", 2, "C3", i, 1 + i // 4)]
    for i in range(16, 20):  # measure 5: shared stems again, singing in unison
        score.events.append(_at("P1", 1, "A3", i, 5))
    assign_voices(score)
    assert names(score) == ["Tenor", "Bass"]
    tenor, bass = (sorted(score.events_of(v.voice_id), key=lambda e: e.onset) for v in score.voices)
    assert [e.pitch.name for e in tenor] == ["E4"] * 8 + ["G3"] * 8 + ["A3"] * 4
    assert [e.pitch.name for e in bass] == ["C3"] * 16 + ["A3"] * 4


def test_notes_misread_as_too_long_do_not_make_a_divisi():
    """Three pitches sound at once where a long note overlaps, but no three start together."""
    score = Score(parts=[_part("P1", "Tenor/Bass")])
    for i in range(8):
        score.events += [_at("P1", 1, "E4", i, 1 + i // 4), _at("P1", 1, "C3", i, 1 + i // 4)]
    for i in range(8, 16):
        score.events += [_at("P1", 1, "G3", i, 1 + i // 4), _at("P1", 2, "C3", i, 1 + i // 4)]
    for start in (Fraction(1, 2), Fraction(9, 2)):  # misread: held over the next three chords
        score.events.append(replace(_at("P1", 2, "D3", start, 1), duration=Fraction(3)))
    assign_voices(score)
    assert names(score) == ["Tenor", "Bass"]


def test_a_divisi_under_a_soprano_keeps_three_lines():
    """Three pitches at once, often enough, is three singers: S, A1 and A2."""
    score = Score(parts=[_part("P1", "Voice")])
    for i in range(12):
        score.events.append(_at("P1", 1, "C5", i, 1 + i // 4))
        score.events.append(_at("P1", 2, "E4", i, 1 + i // 4))
        if i % 3 == 0:
            score.events.append(_at("P1", 2, "C4", i, 1 + i // 4))
    assign_voices(score)
    assert len(score.voices) == 3


def test_names_stay_unique_after_divisi_lines_are_numbered():
    """A divisi "Voice" becomes Voice 1 and 2, as do two singers on another "Voice" staff."""
    score = Score(parts=[_part("P1", "Soprano"), _part("P2", "Voice"), _part("P3", "Voice")])
    score.events += _line("P1", 1, "C5", n=20)
    score.events += _line("P2", 1, "E4", n=20)
    score.events += [_note("P2", 1, "G4", onset=i) for i in range(0, 20, 4)]  # a divisi
    score.events += _line("P3", 1, "C4", n=20) + _line("P3", 1, "C3", n=20)  # shared stems
    assign_voices(score)
    assert len(names(score)) == 5
    assert len(set(names(score))) == 5


def _unison_score(printed_rests=False):
    """Sopranos sing four bars; "All unis." over their staff in bar 2, the only staff printed in
    bars 1-3. Tenors, basses and a soloist enter on staves of their own in bar 4."""
    score = Score(
        parts=[_part("P1", "Soprano"), _part("P2", "Solo"), _part("P3", "Tenor"),
               _part("P4", "Bass")],
        measures=[Measure(number=n + 1, start=Fraction(4 * n), length=Fraction(4))
                  for n in range(4)],
        directions=[Direction("P1", 1, "All unis.")],
    )  # fmt: skip
    score.events += _line("P1", 1, "C5", n=16)
    for part, pitch in (("P2", "G4"), ("P3", "E3"), ("P4", "C3")):
        score.events += _line(part, 1, pitch, n=4, start=12)
        if not printed_rests:
            score.part(part).unprinted = {0, 1, 2}
    assign_voices(score)
    return score


def _onsets(score, name, octave):
    voice = next(v for v in score.voices if v.name == name)
    return sorted(int(e.onset) for e in score.events_of(voice.voice_id)
                  if e.pitch and e.pitch.octave == octave)  # fmt: skip


def test_where_everyone_sings_one_staff_the_others_sing_its_line():
    """The men sing the sopranos' staff an octave down, from the marking until their own staves
    are printed; the soloist keeps silent."""
    score = _unison_score()
    assert names(score) == ["Soprano", "Solo", "Tenor", "Bass"]
    assert _onsets(score, "Tenor", 4) == list(range(4, 12))
    assert _onsets(score, "Bass", 4) == list(range(4, 12))
    assert _onsets(score, "Solo", 5) == []
    tenor = next(v for v in score.voices if v.name == "Tenor")
    assert any("octave lower in measures 2-3" in w for w in tenor.warnings)


def test_all_over_one_staff_among_printed_rests_is_that_sections():
    score = _unison_score(printed_rests=True)
    assert _onsets(score, "Tenor", 4) == []
    assert _onsets(score, "Bass", 4) == []
