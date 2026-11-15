"""MIDI export (spec §8.1): isolated + predominant per voice, tied notes, piano program."""

from fractions import Fraction

import mido

from shasheetreader.core.midi import PIANO_PROGRAM, TICKS_PER_QUARTER, export, sanitize, ticks
from shasheetreader.core.model import (
    Event,
    EventKind,
    Measure,
    Part,
    PartKind,
    Pitch,
    Score,
    Voice,
)


def _measure(number, start, length=Fraction(4)):
    return Measure(number=number, start=Fraction(start), length=length)


def _event(voice_id, pitch_name, onset, duration=1, tie_from=False, tie_to=False):
    step, octave = pitch_name[0], int(pitch_name[1:])
    return Event(
        kind=EventKind.NOTE,
        onset=Fraction(onset),
        duration=Fraction(duration),
        part_id="P1",
        staff_id="P1#1",
        voice_id=voice_id,
        measure=1,
        pitch=Pitch(step, octave),
        tied_from_previous=tie_from,
        tied_to_next=tie_to,
    )


def _score(voice_defs: list[tuple[str, str]]) -> Score:
    """voice_defs: [(voice_id, display_name), ...]"""
    return Score(
        title="Test",
        parts=[Part(part_id="P1", name="Choir", kind=PartKind.VOCAL, staff_ids=["P1#1"])],
        measures=[_measure(1, 0)],
        voices=[
            Voice(voice_id=vid, name=name, part_id="P1", staff_ids=["P1#1"])
            for vid, name in voice_defs
        ],  # fmt: skip
    )


def test_isolated_and_predominant_files_per_voice(tmp_path):
    score = _score([("v1", "Soprano"), ("v2", "Bass")])
    events = [_event("v1", "C5", 0), _event("v2", "C3", 0)]
    exports = export(score, events, score.measures, tmp_path)
    assert len(exports) == 2
    for e in exports:
        assert e.isolated.exists() and e.predominant.exists()
        assert str(e.isolated).endswith(".mid")
    # Isolated for Soprano has only one note; predominant has every voice.
    iso = mido.MidiFile(exports[0].isolated)
    pre = mido.MidiFile(exports[0].predominant)
    iso_notes = sum(1 for m in iso if m.type == "note_on" and m.velocity > 0)
    pre_notes = sum(1 for m in pre if m.type == "note_on" and m.velocity > 0)
    assert iso_notes == 1 and pre_notes == 2


def test_piano_program_on_every_voice(tmp_path):
    """Every voice uses General MIDI piano 0 (spec §8.1)."""
    score = _score([("v1", "Soprano"), ("v2", "Alto")])
    events = [_event("v1", "C5", 0), _event("v2", "A4", 0)]
    exports = export(score, events, score.measures, tmp_path)
    for e in exports:
        for file in (e.isolated, e.predominant):
            programs = [m.program for m in mido.MidiFile(file) if m.type == "program_change"]
            assert programs and all(p == PIANO_PROGRAM for p in programs)


def test_tied_notes_do_not_re_attack(tmp_path):
    """A tie-start followed by tie-stop at the same pitch is one note held (spec §8.1)."""
    score = _score([("v1", "Soprano")])
    events = [
        _event("v1", "C5", 0, duration=4, tie_to=True),
        _event("v1", "C5", 4, duration=4, tie_from=True),
    ]
    score.measures.append(_measure(2, 4))
    [exported] = export(score, events, score.measures, tmp_path)
    attacks = [
        m for m in mido.MidiFile(exported.isolated) if m.type == "note_on" and m.velocity > 0
    ]
    releases = [m for m in mido.MidiFile(exported.isolated) if m.type == "note_off"]
    assert len(attacks) == 1 and len(releases) == 1


def test_overlapping_notes_within_one_voice_are_preserved(tmp_path):
    """Overlaps within a voice must survive export (spec §8.1 'overlaps')."""
    score = _score([("v1", "Soprano")])
    events = [_event("v1", "C5", 0, duration=4), _event("v1", "E5", 2, duration=2)]
    [exported] = export(score, events, score.measures, tmp_path)
    attacks = [
        m for m in mido.MidiFile(exported.isolated) if m.type == "note_on" and m.velocity > 0
    ]
    assert len(attacks) == 2


def test_predominant_mix_centres_the_featured_voice(tmp_path):
    """Featured voice centred, others panned off-centre; velocities differ (spec §8.1)."""
    score = _score([("v1", "Soprano"), ("v2", "Bass")])
    events = [_event("v1", "C5", 0), _event("v2", "C3", 0)]
    [sop, bas] = export(score, events, score.measures, tmp_path)
    midi = mido.MidiFile(sop.predominant)
    featured_vel, background_vel = None, None
    featured_pan, background_pan = None, None
    for track in midi.tracks:
        name = next((m.name for m in track if m.type == "track_name"), None)
        pans = [m.value for m in track if m.type == "control_change" and m.control == 10]
        vels = [m.velocity for m in track if m.type == "note_on" and m.velocity > 0]
        if name == "Soprano":
            featured_pan, featured_vel = pans[0], vels[0]
        elif name == "Bass":
            background_pan, background_vel = pans[0], vels[0]
    assert featured_pan == 64 and background_pan != 64
    assert featured_vel > background_vel


def test_tempo_and_time_signature_in_meta(tmp_path):
    score = _score([("v1", "Soprano")])
    score.tempo_bpm = 90
    [exported] = export(score, [_event("v1", "C5", 0)], score.measures, tmp_path)
    meta = [m for m in mido.MidiFile(exported.isolated) if m.is_meta]
    assert any(m.type == "set_tempo" and abs(mido.tempo2bpm(m.tempo) - 90) < 0.1 for m in meta)
    assert any(m.type == "time_signature" for m in meta)


def test_lyrics_are_not_exported(tmp_path):
    """Lyrics appear only in the web player (spec §8.1 'Not contain lyrics')."""
    score = _score([("v1", "Soprano")])
    events = [_event("v1", "C5", 0)]
    events[0].lyric = "Al-"
    [exported] = export(score, events, score.measures, tmp_path)
    assert not any(m.type == "lyrics" for m in mido.MidiFile(exported.isolated))


def test_ticks_rounding():
    """960 PPQ divides exactly for binary and ternary tuplets we care about."""
    assert ticks(Fraction(1)) == 960
    assert ticks(Fraction(1, 3)) == 320  # triplet eighth
    assert ticks(Fraction(1, 2)) == 480  # eighth


def test_sanitize_handles_awkward_titles():
    assert sanitize("Brich, o schönes Morgenlicht!") == "Brich_o_schones_Morgenlicht"
    assert sanitize("") == "untitled"
    assert sanitize("///") == "untitled"


def test_consistent_tick_resolution(tmp_path):
    score = _score([("v1", "Soprano")])
    [exported] = export(score, [_event("v1", "C5", 0)], score.measures, tmp_path)
    assert mido.MidiFile(exported.isolated).ticks_per_beat == TICKS_PER_QUARTER


def test_every_chord_member_sounds(tmp_path):
    """A divisi chord in one voice must export every note, not just the first."""
    score = _score([("v1", "Soprano")])
    events = [_event("v1", "C5", 0, duration=2), _event("v1", "E5", 0, duration=2)]
    [exported] = export(score, events, score.measures, tmp_path)
    attacks = [
        m for m in mido.MidiFile(exported.isolated) if m.type == "note_on" and m.velocity > 0
    ]
    assert sorted(m.note for m in attacks) == [72, 76]
