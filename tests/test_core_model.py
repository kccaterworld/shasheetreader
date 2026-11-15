"""The score model: pitch spelling, derived MIDI numbers, event helpers."""

from fractions import Fraction

import pytest

from shasheetreader.core.model import (
    Event,
    EventKind,
    Measure,
    PartKind,
    Pitch,
    Score,
    Staff,
    Voice,
)


@pytest.mark.parametrize("step,octave,alter,midi,name", [
    ("C", 4, 0, 60, "C4"),
    ("A", 4, 0, 69, "A4"),
    ("F", 4, 1, 66, "F#4"),
    ("B", 3, -1, 58, "Bb3"),
    ("C", -1, 0, 0, "C-1"),
])  # fmt: skip
def test_pitch_midi_and_name(step, octave, alter, midi, name):
    """A notated spelling and the sounding pitch cannot disagree because `midi` is derived."""
    assert Pitch(step, octave, alter).midi == midi
    assert Pitch(step, octave, alter).name == name


def test_only_octave_transposition_keeps_the_spelling():
    assert Pitch("C", 4).transposed(-12) == Pitch("C", 3)
    with pytest.raises(ValueError, match="octave"):
        Pitch("C", 4).transposed(1)


def test_event_end_is_onset_plus_duration():
    event = Event(EventKind.NOTE, Fraction(3), Fraction(1, 2), "P", "P#1", "P#1", 1)
    assert event.end == Fraction(7, 2)


def test_rest_is_not_sounding_even_with_a_pitch():
    rest = Event(EventKind.REST, Fraction(0), Fraction(1), "P", "P#1", "P#1", 1)
    assert not rest.is_sounding
    note = Event(
        EventKind.NOTE, Fraction(0), Fraction(1), "P", "P#1", "P#1", 1, pitch=Pitch("C", 4)
    )
    assert note.is_sounding


def test_measure_at_finds_the_right_bar():
    """Looking up a measure by onset: left-inclusive, right-exclusive."""
    score = Score(measures=[
        Measure(number=1, start=Fraction(0), length=Fraction(4)),
        Measure(number=2, start=Fraction(4), length=Fraction(4)),
    ])  # fmt: skip
    assert score.measure_at(Fraction(0)).number == 1
    assert score.measure_at(Fraction(7, 2)).number == 1
    assert score.measure_at(Fraction(4)).number == 2
    assert score.measure_at(Fraction(100)) is None


def test_vocal_parts_filters_to_singers():
    score = Score(parts=[
        _part("P1", "Soprano", PartKind.VOCAL),
        _part("P2", "Piano", PartKind.ACCOMPANIMENT),
        _part("P3", "", PartKind.UNKNOWN),
    ])  # fmt: skip
    assert [p.part_id for p in score.vocal_parts()] == ["P1"]


def _part(part_id, name, kind):
    from shasheetreader.core.model import Part

    return Part(part_id=part_id, name=name, kind=kind)


def test_voices_can_belong_to_many_staves():
    """A voice spread over multiple staves is still one output file (spec §8.1)."""
    voice = Voice(voice_id="V1", name="Bass", part_id="P1", staff_ids=["P1#1", "P1#2"])
    assert voice.staff_ids == ["P1#1", "P1#2"]


def test_score_length_is_the_last_measure_end():
    score = Score(measures=[
        Measure(number=1, start=Fraction(0), length=Fraction(3)),
        Measure(number=2, start=Fraction(3), length=Fraction(4)),
    ])  # fmt: skip
    assert score.length == Fraction(7)


def test_staff_defaults():
    staff = Staff(staff_id="P1#1", part_id="P1")
    assert staff.clef_sign == "G" and staff.clef_octave_change == 0
