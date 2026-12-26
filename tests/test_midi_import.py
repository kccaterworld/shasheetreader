"""MIDI -> MusicXML: parts, bars, spelling, voices and lyrics, and that the notes come back."""

import io
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import mido
import pytest

from shasheetreader.core.midi_import import MidiError, midi_to_musicxml
from shasheetreader.pipeline import Order, analyze, export_files

PPQ = 480


def _midi(tracks, signatures=((0, 4, 4),), key=None, tempo=None, ppq=PPQ, kind=1) -> bytes:
    """tracks: (name, [(start, length, pitch[, lyric]), ...]) in quarter notes."""
    midi = mido.MidiFile(ticks_per_beat=ppq, type=kind)
    conductor = mido.MidiTrack()
    events = [(int(at * ppq), mido.MetaMessage("time_signature", numerator=n, denominator=d))
              for at, n, d in signatures]  # fmt: skip
    if key:
        events.append((0, mido.MetaMessage("key_signature", key=key)))
    if tempo:
        events.append((0, mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(tempo))))
    _append(conductor, events)
    midi.tracks.append(conductor)
    for channel, (name, notes) in enumerate(tracks):
        track = mido.MidiTrack()
        events = [(0, mido.MetaMessage("track_name", name=name))] if name else []
        for note in notes:
            start, length, pitch = note[:3]
            on, off = round(start * ppq), round((start + length) * ppq)
            if len(note) > 3:
                events.append((on, mido.MetaMessage("lyrics", text=note[3])))
            events.append((on, mido.Message("note_on", note=pitch, velocity=80, channel=channel)))
            events.append((off, mido.Message("note_off", note=pitch, velocity=0, channel=channel)))
        _append(track, events)
        midi.tracks.append(track)
    out = io.BytesIO()
    midi.save(file=out)
    return out.getvalue()


def _append(track: mido.MidiTrack, events) -> None:
    now = 0
    for at, message in sorted(events, key=lambda e: (e[0], e[1].type == "note_on")):
        message.time = at - now
        track.append(message)
        now = at


def _analysis(tmp_path: Path, data: bytes, name: str = "Test Piece"):
    path = tmp_path / "score.musicxml"
    path.write_bytes(midi_to_musicxml(data))
    return analyze(path, fallback_title=name)


def _attacks(analysis, voice_name: str) -> list[tuple[Fraction, Fraction, int]]:
    """(onset, length, pitch) of each sung attack, tied notes joined."""
    voice = next(v for v in analysis.score.voices if v.name == voice_name)
    out = []
    for e in sorted((e for e in analysis.score.events if e.voice_id == voice.voice_id and e.pitch),
                    key=lambda e: e.onset):  # fmt: skip
        if e.tied_from_previous and out and out[-1][2] == e.pitch.midi:
            out[-1] = (out[-1][0], out[-1][1] + e.duration, out[-1][2])
        else:
            out.append((e.onset, e.duration, e.pitch.midi))
    return out


SOPRANO = [  # bar 1: quarters, a note tied over the bar; bar 2: dotted, eighths, a triplet
    (0, 1, 72), (1, 1, 74), (2, 1, 76), (3, 2, 77),
    (5, 1.5, 76), (6.5, 0.5, 74), (7, Fraction(1, 3), 72), (Fraction(22, 3), Fraction(1, 3), 74),
    (Fraction(23, 3), Fraction(1, 3), 76), (8, 4, 77),
]  # fmt: skip
ALTO = [(0, 4, 65), (4, 2, 64), (6, 2, 62), (8, 4, 65)]
TENOR = [(0, 2, 57), (2, 2, 60), (4, 4, 60), (8, 4, 57)]
BASS = [(0, 4, 53), (4, 4, 48), (8, 4, 41)]


def _hymn() -> bytes:
    return _midi([("Soprano", SOPRANO), ("Alto", ALTO), ("Tenor", TENOR), ("Bass", BASS)],
                 key="F", tempo=90)  # fmt: skip


def test_a_choir_midi_reads_back_as_the_same_notes(tmp_path):
    analysis = _analysis(tmp_path, _hymn())
    assert [v.name for v in analysis.score.voices] == ["Soprano", "Alto", "Tenor", "Bass"]
    for name, notes in [("Soprano", SOPRANO), ("Alto", ALTO), ("Tenor", TENOR), ("Bass", BASS)]:
        expected = [(Fraction(s), Fraction(d), p) for s, d, p in notes]
        assert _attacks(analysis, name) == expected, name
    assert len(analysis.score.measures) == 3
    assert analysis.score.tempo_bpm == 90
    assert {m.key_fifths for m in analysis.score.measures} == {-1}
    assert not analysis.normalize_report.measure_mismatches


def test_the_score_is_written_for_reading(tmp_path):
    root = ET.fromstring(midi_to_musicxml(_hymn()))
    soprano = root.find("part[@id='P1']")
    notes = soprano.findall(".//note")
    tied = [n for n in notes if n.find("tie[@type='start']") is not None]
    assert len(tied) == 1 and tied[0].findtext("pitch/step") == "F"  # held over the barline
    triplets = [n for n in notes if n.find("time-modification") is not None]
    assert [n.findtext("type") for n in triplets] == ["eighth"] * 3
    assert [t.get("type") for n in triplets for t in n.iter("tuplet")] == ["start", "stop"]
    # The eighth after the dotted quarter is alone in its beat; the triplet is beamed.
    assert [n.findtext("beam") for n in notes if n.findtext("beam")] == ["begin", "continue", "end"]
    assert soprano.find(".//direction/sound").get("tempo") == "90"
    clefs = {p.get("id"): p.find(".//clef") for p in root.findall("part")}
    assert clefs["P1"].findtext("sign") == "G" and clefs["P4"].findtext("sign") == "F"
    assert clefs["P3"].findtext("clef-octave-change") == "-1"  # the tenor's treble clef


def test_a_short_first_bar_before_the_signature_is_a_pickup(tmp_path):
    notes = [(0, 1, 67), (1, 1, 72), (2, 1, 72), (3, 1, 71), (4, 1, 72), (5, 4, 74)]
    data = _midi([("Melody", notes)], signatures=((0, 1, 4), (1, 4, 4)))
    root = ET.fromstring(midi_to_musicxml(data))
    first = root.find("part/measure")
    assert first.get("number") == "0" and first.get("implicit") == "yes"
    assert first.findtext("attributes/time/beats") == "4"  # the real signature is shown
    analysis = _analysis(tmp_path, data)
    assert analysis.score.measures[0].is_pickup
    assert [m.number for m in analysis.score.measures] == [0, 1, 2]


def test_notes_are_spelled_for_the_key_with_the_accidentals_a_reader_needs():
    # D minor: C sharp (the raised 7th), B flat (the key's own), B natural (the raised 6th), then
    # B flat again in the same bar, which needs its flat back.
    notes = [(0, 1, 73), (1, 1, 70), (2, 1, 71), (3, 1, 70)]
    root = ET.fromstring(midi_to_musicxml(_midi([("Alto", notes)], key="Dm")))
    written = [
        (n.findtext("pitch/step"), n.findtext("pitch/alter"), n.findtext("accidental"))
        for n in root.iter("note")
    ]
    assert written == [("C", "1", "sharp"), ("B", "-1", None), ("B", None, "natural"),
                       ("B", "-1", "flat")]  # fmt: skip
    assert root.findtext(".//key/mode") == "minor"


def test_a_minor_tune_under_a_major_key_name_is_spelled_in_minor():
    # Files often name only the signature ("F" for one flat). The notes are D minor here, so its
    # raised 6th and 7th and the leading note to A come out as sharps, not as flats.
    tune = [62, 64, 65, 67, 69, 71, 73, 74, 73, 69, 68, 69, 65, 64, 62]
    notes = [(i, 1, p) for i, p in enumerate(tune)]
    root = ET.fromstring(midi_to_musicxml(_midi([("Alto", notes)], key="F")))
    assert root.findtext(".//key/fifths") == "-1"
    assert root.findtext(".//key/mode") == "minor"
    written = [n.findtext("pitch/step") + (n.findtext("pitch/alter") or "")
               for n in root.iter("note") if n.find("pitch") is not None]  # fmt: skip
    assert written == ["D", "E", "F", "G", "A", "B", "C1", "D", "C1", "A", "G1", "A", "F", "E", "D"]


def test_notes_outside_a_major_key_take_the_usual_letters():
    # C major: F sharp and G sharp lead up, B flat and E flat come down.
    notes = [(0, 1, 66), (1, 1, 67), (2, 1, 68), (3, 1, 69), (4, 1, 70), (5, 1, 69), (6, 1, 63),
             (7, 1, 62), (8, 4, 60)]  # fmt: skip
    root = ET.fromstring(midi_to_musicxml(_midi([("Tune", notes)], key="C")))
    written = [n.findtext("pitch/step") + (n.findtext("pitch/alter") or "")
               for n in root.iter("note") if n.find("pitch") is not None]  # fmt: skip
    assert written == ["F1", "G", "G1", "A", "B-1", "A", "E-1", "D", "C"]


def test_a_key_is_worked_out_when_the_file_has_none():
    scale = [67, 69, 71, 72, 74, 76, 78, 79, 74, 71, 67]  # G major, with its F sharp
    notes = [(i, 1, p) for i, p in enumerate(scale)]
    root = ET.fromstring(midi_to_musicxml(_midi([("Tune", notes)])))
    assert root.findtext(".//key/fifths") == "1"
    assert [n.findtext("accidental") for n in root.iter("note") if n.findtext("accidental")] == []


def test_overlapping_notes_in_one_track_become_two_voices(tmp_path):
    women = [(0, 4, 69), (0, 1, 72), (1, 1, 74), (2, 1, 76), (3, 1, 77), (4, 4, 72), (4, 4, 65)]
    data = _midi([("Women", women)])
    root = ET.fromstring(midi_to_musicxml(data))
    first = root.find("part/measure")
    assert {n.findtext("voice") for n in first.iter("note")} == {"1", "2"}
    assert first.find("backup") is not None
    second = root.findall("part/measure")[1]
    assert len(second.findall("note/chord")) == 1  # two notes starting and ending together
    analysis = _analysis(tmp_path, data)
    sounding = sorted((e.onset, e.duration, e.pitch.midi) for e in analysis.score.events if e.pitch)
    assert sounding == sorted((Fraction(s), Fraction(d), p) for s, d, p in women)


def test_lyrics_come_through_as_syllables():
    notes = [(0, 1, 67, "Ky-"), (1, 1, 69, "ri-"), (2, 2, 71, "e"), (4, 4, 72, "Lord")]
    root = ET.fromstring(midi_to_musicxml(_midi([("Soprano", notes)])))
    lyrics = [(ly.findtext("syllabic"), ly.findtext("text")) for ly in root.iter("lyric")]
    assert lyrics == [("begin", "Ky"), ("middle", "ri"), ("end", "e"), ("single", "Lord")]


def test_a_keyboard_track_gets_two_staves():
    piano = [(0, 4, 48), (0, 4, 72), (4, 4, 43), (4, 4, 67)]
    root = ET.fromstring(midi_to_musicxml(_midi([("Piano", piano)])))
    attrs = root.find("part/measure/attributes")
    assert attrs.findtext("staves") == "2"
    assert [c.findtext("sign") for c in attrs.findall("clef")] == ["G", "F"]
    staves = [(n.findtext("pitch/step"), n.findtext("staff")) for n in root.iter("note")]
    assert ("C", "1") in staves and ("C", "2") in staves


def test_our_own_practice_mix_reads_back(tmp_path):
    first = _analysis(tmp_path, _hymn())
    out = tmp_path / "out"
    out.mkdir()
    conversion = export_files(first, out, Order.WRITTEN)
    mix = next(e.predominant for e in conversion.exports if e.voice.name == "Alto")
    again = _analysis(tmp_path, mix.read_bytes())
    for name in ["Soprano", "Alto", "Tenor", "Bass"]:
        assert _attacks(again, name) == _attacks(first, name), name
    assert {m.key_fifths for m in again.score.measures} == {-1}  # the export keeps the key


def test_our_own_export_keeps_a_pickup(tmp_path):
    notes = [(0, 1, 67), (1, 1, 72), (2, 1, 72), (3, 1, 71), (4, 1, 72), (5, 4, 74)]
    first = _analysis(tmp_path, _midi([("Soprano", notes)], signatures=((0, 1, 4), (1, 4, 4))))
    out = tmp_path / "out"
    out.mkdir()
    exported = export_files(first, out, Order.WRITTEN).exports[0].isolated
    again = _analysis(tmp_path, exported.read_bytes())
    assert again.score.measures[0].is_pickup
    assert [m.number for m in again.score.measures] == [0, 1, 2]
    assert _attacks(again, "Soprano") == _attacks(first, "Soprano")


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"not a midi file", "This file is not a MIDI file that can be read."),
        (_midi([("Drums", [])]), "This MIDI file has no notes in it."),
        (b"MThd" + b"\0" * (5 * 1024 * 1024), "This MIDI file is too large to read."),
    ],
)
def test_files_that_cannot_be_read_say_why(data, message):
    with pytest.raises(MidiError) as caught:
        midi_to_musicxml(data)
    assert caught.value.user_message == message


def test_drums_are_left_out():
    midi = mido.MidiFile(ticks_per_beat=PPQ)
    track = mido.MidiTrack()
    track.append(mido.Message("note_on", note=36, velocity=90, channel=9, time=0))
    track.append(mido.Message("note_off", note=36, velocity=0, channel=9, time=PPQ))
    midi.tracks.append(track)
    out = io.BytesIO()
    midi.save(file=out)
    with pytest.raises(MidiError, match="no notes"):
        midi_to_musicxml(out.getvalue())
