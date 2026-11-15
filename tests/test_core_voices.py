"""Voice separation (spec §7): one Voice per (part, voice), named high-to-low by pitch."""

from fractions import Fraction

from shasheetreader.core.model import Event, EventKind, Part, PartKind, Pitch, Score
from shasheetreader.core.voices import assign_voices


def _note(part, voice, pitch_name, onset=0):
    step, octave = pitch_name[0], int(pitch_name[1:])
    return Event(
        kind=EventKind.NOTE,
        onset=Fraction(onset),
        duration=Fraction(1),
        part_id=part,
        staff_id=f"{part}#1",
        voice_id=f"{part}#{voice}",
        measure=1,
        pitch=Pitch(step, octave),
    )


def test_open_satb_is_one_voice_per_part():
    score = Score(
        parts=[
            Part(part_id=p, name=n, kind=PartKind.VOCAL, staff_ids=[f"{p}#1"])
            for p, n in [("P1", "Soprano"), ("P2", "Alto"), ("P3", "Tenor"), ("P4", "Bass")]
        ]
    )
    for part, pitch in zip(score.parts, ["C5", "A4", "E4", "C3"], strict=False):
        score.events.extend([_note(part.part_id, 1, pitch, onset=i) for i in range(5)])
    assign_voices(score)
    assert [v.name for v in score.voices] == ["Soprano", "Alto", "Tenor", "Bass"]
    assert all(v.confidence >= 0.9 for v in score.voices)


def test_closed_satb_labels_by_pitch():
    """Two voices on one staff: the higher median pitch becomes voice 1 (spec §7 ordering)."""
    score = Score(parts=[Part(part_id="P1", name="Soprano/Alto",
                              kind=PartKind.VOCAL, staff_ids=["P1#1"])])  # fmt: skip
    score.events.extend([_note("P1", 1, "C5", onset=i) for i in range(5)])
    score.events.extend([_note("P1", 2, "C4", onset=i) for i in range(5)])
    assign_voices(score)
    assert len(score.voices) == 2
    assert score.voices[0].name == "Soprano/Alto 1"
    assert score.voices[0].staff_ids == ["P1#1"]
    assert any("P1#1" in v.voice_id for v in score.voices)


def test_tiny_voices_are_flagged():
    """A voice of 2 notes next to a real one is usually an engine artifact."""
    score = Score(parts=[Part(part_id="P1", name="Choir",
                              kind=PartKind.VOCAL, staff_ids=["P1#1"])])  # fmt: skip
    score.events.extend([_note("P1", 1, "C5", onset=i) for i in range(10)])
    score.events.extend([_note("P1", 2, "D5", onset=0)])
    assign_voices(score)
    tiny = next(v for v in score.voices if v.voice_id.endswith("#2"))
    assert tiny.warnings and "artifact" in tiny.warnings[0]
    assert tiny.confidence < 0.5


def test_accompaniment_parts_get_no_voices():
    """A piano must not be exported as a vocal line (spec §6 'must not export piano as vocal')."""
    score = Score(
        parts=[
            Part(part_id="P1", name="Soprano", kind=PartKind.VOCAL, staff_ids=["P1#1"]),
            Part(
                part_id="P2", name="Piano", kind=PartKind.ACCOMPANIMENT, staff_ids=["P2#1", "P2#2"]
            ),
        ]
    )
    score.events.extend([_note("P1", 1, "C5")] * 5)
    score.events.extend([_note("P2", 1, "C3")] * 5)
    assign_voices(score)
    assert [v.part_id for v in score.voices] == ["P1"]
