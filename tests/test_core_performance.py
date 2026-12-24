"""Performance-order expansion (spec §3 step 6, §7 "performed order by default")."""

from fractions import Fraction

from shasheetreader.core import performance
from shasheetreader.core.model import Event, EventKind, Measure, Pitch, Score
from shasheetreader.core.performance import expand


def _bar(number, start, length=Fraction(4), **kw):
    return Measure(number=number, start=Fraction(start), length=length, **kw)


def _note(measure, onset, pitch_name="C4"):
    step, octave = pitch_name[0], int(pitch_name[1:])
    return Event(
        kind=EventKind.NOTE,
        onset=Fraction(onset),
        duration=Fraction(1),
        part_id="P1",
        staff_id="P1#1",
        voice_id="P1#1",
        measure=measure,
        pitch=Pitch(step, octave),
    )


def test_no_repeat_is_a_no_op():
    score = Score(measures=[_bar(1, 0), _bar(2, 4)], events=[_note(1, 0), _note(2, 4)])
    plan, events = expand(score)
    assert [(float(m.performance_onset), m.source.number) for m in plan] == [(0, 1), (4, 2)]
    assert [float(e.onset) for e in events] == [0, 4]


def test_simple_repeat_plays_twice():
    """|: m1 m2 :| plays m1 m2 m1 m2 in performance order (spec §3 step 6)."""
    score = Score(measures=[
        _bar(1, 0, repeat_start=True),
        _bar(2, 4, repeat_end=True),
        _bar(3, 8),
    ], events=[_note(1, 0), _note(2, 4), _note(3, 8)])  # fmt: skip
    plan, events = expand(score)
    assert [(m.source.number, m.pass_index) for m in plan] == [
        (1, 1),
        (2, 1),
        (1, 2),
        (2, 2),
        (3, 1),
    ]
    # Measures 1-2 (8 quarters) play twice, so measure 3 starts at 16, not 8.
    assert float(plan[-1].performance_onset) == 16
    assert [float(e.onset) for e in events] == [0, 4, 8, 12, 16]


def test_first_and_second_endings():
    """|: m1 [1 m2 :| [2 m3  plays m1 m2 m1 m3  (spec §7 'performed order by default')."""
    score = Score(measures=[
        _bar(1, 0, repeat_start=True),
        _bar(2, 4, repeat_end=True, endings=(1,)),
        _bar(3, 8, endings=(2,)),
    ], events=[_note(1, 0), _note(2, 4), _note(3, 8)])  # fmt: skip
    plan, events = expand(score)
    assert [(m.source.number, m.pass_index) for m in plan] == [(1, 1), (2, 1), (1, 2), (3, 2)]
    assert [float(e.onset) for e in events] == [0, 4, 8, 12]


def test_explicit_repeat_times():
    """A repeat with times="3" plays the section three times total."""
    score = Score(measures=[
        _bar(1, 0, repeat_start=True),
        _bar(2, 4, repeat_end=True, repeat_times=3),
    ], events=[_note(1, 0), _note(2, 4)])  # fmt: skip
    plan, _ = expand(score)
    passes = [m.pass_index for m in plan]
    assert passes == [1, 1, 2, 2, 3, 3]


def test_empty_score_returns_empty():
    assert expand(Score()) == ([], [])


def _plan(*bars):
    score = Score(measures=[_bar(i + 1, 4 * i, **kw) for i, kw in enumerate(bars)])
    return [(m.source.number, m.pass_index) for m in expand(score)[0]]


def test_a_repeat_without_its_own_start_repeats_from_the_last_one():
    """|: m1 :| m2 :| m3: the second :| goes back to m2, not round to m1 for ever."""
    plan = _plan({"repeat_start": True, "repeat_end": True}, {"repeat_end": True}, {})
    assert plan == [(1, 1), (1, 2), (2, 1), (2, 2), (3, 1)]


def test_a_repeat_after_second_endings_starts_after_them():
    """|: m1 [1 m2 :| [2 m3 | m4 :| m5: the endings close their section; m4 repeats alone."""
    plan = _plan(
        {"repeat_start": True},
        {"repeat_end": True, "endings": (1,)},
        {"endings": (2,)},
        {"repeat_end": True},
        {},
    )
    assert plan == [(1, 1), (2, 1), (1, 2), (3, 2), (4, 1), (4, 2), (5, 1)]


def test_a_runaway_repeat_falls_back_to_written_order(monkeypatch):
    monkeypatch.setattr(performance, "MAX_PASSES", 1)
    plan = _plan({"repeat_start": True}, {"repeat_end": True}, {})
    assert plan == [(1, 1), (2, 1), (3, 1)]
