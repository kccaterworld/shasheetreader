"""MIDI -> MusicXML, so a part someone already has as MIDI can be practised like a score.

MIDI keeps notes and times but no notation: no bars, spelling, clefs, ties or beams. This
writes the plainest MusicXML that reads back as the same notes:

- a part per track (per channel, where a track holds several); drums are left out;
- bars from the time signatures; a short first bar ahead of the real signature is a pickup;
- times to the nearest 32nd note or triplet 16th, whichever fits the note better;
- notes that overlap in a track go in separate voices of the staff; notes that start and end
  together are chords;
- pitches spelled for the key signature (or a key worked out from the notes when the file
  has none), with the accidentals a reader needs, bar by bar;
- a treble, tenor-treble or bass clef by the part's range, and two staves for a keyboard
  or a wide choir reduction;
- lyric events as lyrics, and the first tempo as a metronome mark.
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field

import mido

UNITS = 24  # MusicXML divisions per quarter: a 32nd note is 3, a triplet 16th is 4
MAX_MIDI_BYTES = 4 * 1024 * 1024  # a long choral work's MIDI is tens of KB
MAX_NOTES = 100_000
MAX_MEASURES = 3_000
MAX_LAYERS = 4  # voices on one staff

# (units, type, dots, triplet): every length written, longest first.
_VALUES = [
    (144, "whole", 1, False), (96, "whole", 0, False), (72, "half", 1, False),
    (48, "half", 0, False), (36, "quarter", 1, False), (32, "half", 0, True),
    (24, "quarter", 0, False), (18, "eighth", 1, False), (16, "quarter", 0, True),
    (12, "eighth", 0, False), (9, "16th", 1, False), (8, "eighth", 0, True),
    (6, "16th", 0, False), (4, "16th", 0, True), (3, "32nd", 0, False), (2, "32nd", 0, True),
]  # fmt: skip
_BEAMABLE = {"eighth", "16th", "32nd"}

_STEPS = "CDEFGAB"
_NATURAL = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_SHARP_ORDER = "FCGDAEB"
_KEYS = {
    "C": 0, "G": 1, "D": 2, "A": 3, "E": 4, "B": 5, "F#": 6, "C#": 7,
    "F": -1, "Bb": -2, "Eb": -3, "Ab": -4, "Db": -5, "Gb": -6, "Cb": -7,
}  # fmt: skip
_MINOR_KEYS = {
    "A": 0, "E": 1, "B": 2, "F#": 3, "C#": 4, "G#": 5, "D#": 6, "A#": 7,
    "D": -1, "G": -2, "C": -3, "F": -4, "Bb": -5, "Eb": -6, "Ab": -7,
}  # fmt: skip
# Key profiles (Krumhansl and Kessler) for a file with no key signature.
_MAJOR_PROFILE = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
_MINOR_PROFILE = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
_TONIC_FIFTHS = {0: 0, 7: 1, 2: 2, 9: 3, 4: 4, 11: 5, 6: 6, 1: -5, 8: -4, 3: -3, 10: -2, 5: -1}

_KEYBOARD = re.compile(r"piano|organ|keyboard|harp|klavier|orgel|cembalo|harpsichord|accomp|"
                       r"\bpno\b|\bkbd\b|\bpf\b", re.I)  # fmt: skip
_TENOR = re.compile(r"\bten(or|ore|ors|\.)?\b", re.I)


class MidiError(ValueError):
    """A file that is not MIDI this can read; `user_message` is safe to show on the site."""

    def __init__(self, user_message: str):
        super().__init__(user_message)
        self.user_message = user_message


@dataclass
class _Note:
    on: int  # units
    off: int
    pitch: int
    lyric: str | None = None


@dataclass
class _Group:
    """Notes that start and end together: one chord (or a single note) in one voice."""

    on: int
    off: int
    pitches: list[int]
    lyric: str | None = None


@dataclass
class _Stream:
    name: str
    notes: list[_Note] = field(default_factory=list)


@dataclass
class _Bar:
    start: int
    length: int
    beats: int  # as printed
    beat_type: int
    pickup: bool = False


@dataclass
class _Key:
    fifths: int
    minor: bool


@dataclass
class _Piece:
    """One written note, chord or rest: a whole group, or part of one split by a barline."""

    start: int  # units from the start of the piece
    units: int
    kind: str
    dots: int
    triplet: bool
    pitches: list[int]  # empty: a rest
    forward: bool = False  # an unseen gap in a second voice
    tie_start: bool = False
    tie_stop: bool = False
    lyric: tuple[str, str] | None = None  # (syllabic, text)
    beam: str | None = None
    tuplet: str | None = None
    accidentals: dict[int, str] = field(default_factory=dict)


def midi_to_musicxml(data: bytes) -> bytes:
    """A MIDI file's bytes as MusicXML bytes, or MidiError with a message for the user."""
    if len(data) > MAX_MIDI_BYTES:
        raise MidiError("This MIDI file is too large to read.")
    try:
        midi = mido.MidiFile(file=io.BytesIO(data))
    except Exception as exc:  # mido raises several kinds for a damaged file
        raise MidiError("This file is not a MIDI file that can be read.") from exc
    if midi.type == 2:
        raise MidiError("This MIDI file holds several separate songs (type 2). Export one song "
                        "as an ordinary MIDI file.")  # fmt: skip
    ppq = midi.ticks_per_beat
    if not ppq or ppq <= 0:
        raise MidiError("This MIDI file counts time in video frames, not beats. Export it again "
                        "from notation software.")  # fmt: skip

    streams, meta = _read(midi, ppq)
    streams = [s for s in streams if s.notes]
    if not streams:
        raise MidiError("This MIDI file has no notes in it.")
    end = max(n.off for s in streams for n in s.notes)
    bars = _bars(meta["signatures"], end)
    keys = _keys(meta["keys"], streams)
    root = _score(streams, bars, keys, meta["tempo"])
    ET.indent(root)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8")


# --- Reading -----------------------------------------------------------------------------


def _text(value: str) -> str:
    """MIDI text is bytes; mido reads it as Latin-1, but notation software writes UTF-8."""
    try:
        value = value.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return "".join(ch for ch in value if ch.isprintable()).strip()


def _quantize(on: int, off: int, ppq: int) -> tuple[int, int]:
    """Start and end in units, on the 32nd or the triplet-16th grid, whichever is nearer."""
    raw_on, raw_off = on * UNITS / ppq, off * UNITS / ppq
    best = None
    for grid in (3, 4):
        q_on = round(raw_on / grid) * grid
        q_off = round(raw_off / grid) * grid
        error = abs(q_on - raw_on) + abs(q_off - raw_off)
        if best is None or error < best[0] - 1e-9:
            best = (error, q_on, q_off, grid)
    _, q_on, q_off, grid = best
    return q_on, max(q_off, q_on + grid)


def _read(midi: mido.MidiFile, ppq: int) -> tuple[list[_Stream], dict]:
    meta: dict = {"signatures": [], "keys": [], "tempo": None}
    streams: list[_Stream] = []
    count = 0
    for track in midi.tracks:
        name = instrument = ""
        notes: dict[int, list[_Note]] = defaultdict(list)  # by channel
        open_: dict[tuple[int, int], list[int]] = defaultdict(list)  # (channel, pitch) -> starts
        lyrics: dict[int, str] = {}
        tick = 0
        for msg in track:
            tick += msg.time
            if msg.is_meta:
                if msg.type == "track_name" and not name:
                    name = _text(msg.name)
                elif msg.type == "instrument_name" and not instrument:
                    instrument = _text(msg.name)
                elif msg.type == "set_tempo" and meta["tempo"] is None:
                    meta["tempo"] = mido.tempo2bpm(msg.tempo)
                elif msg.type == "time_signature":
                    at = _quantize(tick, tick, ppq)[0]
                    meta["signatures"].append((at, msg.numerator, msg.denominator))
                elif msg.type == "key_signature":
                    meta["keys"].append((_quantize(tick, tick, ppq)[0], msg.key))
                elif msg.type == "lyrics":
                    text = _text(msg.text).strip("/\\")
                    if text:
                        lyrics[_quantize(tick, tick, ppq)[0]] = text
                continue
            if msg.type not in ("note_on", "note_off") or msg.channel == 9:  # 9: drums
                continue
            key = (msg.channel, msg.note)
            if msg.type == "note_on" and msg.velocity > 0:
                open_[key].append(tick)
            elif open_[key]:
                start = open_[key].pop(0)
                on, off = _quantize(start, tick, ppq)
                notes[msg.channel].append(_Note(on, off, msg.note))
                count += 1
                if count > MAX_NOTES:
                    raise MidiError("This MIDI file has too many notes to read.")
        for (channel, pitch), starts in open_.items():  # never released: to the track's end
            for start in starts:
                on, off = _quantize(start, max(tick, start + 1), ppq)
                notes[channel].append(_Note(on, off, pitch))
        channels = sorted(notes)
        for channel in channels:
            label = name or instrument or _program_name(track, channel)
            label = label or f"Part {len(streams) + 1}"
            if len(channels) > 1:
                label = f"{label} (channel {channel + 1})"
            stream = _Stream(label, sorted(notes[channel], key=lambda n: (n.on, -n.pitch)))
            _attach_lyrics(stream.notes, lyrics)
            streams.append(stream)
    return streams, meta


def _program_name(track: mido.MidiTrack, channel: int) -> str:
    for msg in track:
        if msg.type == "program_change" and msg.channel == channel:
            if msg.program <= 7:
                return "Piano"
            if 16 <= msg.program <= 23:
                return "Organ"
            return ""
    return ""


def _attach_lyrics(notes: list[_Note], lyrics: dict[int, str]) -> None:
    """A lyric event goes on the highest note starting at its time."""
    taken = set()
    for note in notes:  # sorted by onset, highest first
        if note.on in lyrics and note.on not in taken:
            note.lyric = lyrics[note.on]
            taken.add(note.on)


# --- Bars and keys -----------------------------------------------------------------------


def _bar_units(beats: int, beat_type: int) -> int:
    return max(1, round(beats * 4 * UNITS / max(1, beat_type)))


def _bars(signatures: list[tuple[int, int, int]], end: int) -> list[_Bar]:
    """Bars to cover every note, by the time signatures (at unit positions). A first bar
    whose signature lasts exactly one short bar before the real one is a pickup: that is how
    notation software writes an upbeat to MIDI."""
    by_start: dict[int, tuple[int, int]] = {}
    for at, beats, beat_type in signatures:
        by_start[at] = (beats, beat_type)  # the last at one place wins
    changes = sorted(by_start.items())
    if not changes or changes[0][0] > 0:
        changes.insert(0, (0, (4, 4)))  # MIDI's default
    bars: list[_Bar] = []
    at = 0
    first = changes[0][1]
    pickup_units = _bar_units(*first)
    pickup = (
        len(changes) > 1
        and changes[1][0] == pickup_units
        and pickup_units < _bar_units(*changes[1][1])
    )
    if pickup:
        bars.append(_Bar(0, pickup_units, *changes[1][1], pickup=True))
        at = pickup_units
    while at < end or not bars:
        signature = [sig for tick, sig in changes if tick <= at][-1]
        length = _bar_units(*signature)
        bars.append(_Bar(at, length, *signature))
        at += length
        if len(bars) > MAX_MEASURES:
            raise MidiError("This MIDI file is too long to read.")
    return bars


def _keys(events: list[tuple[int, str]], streams: list[_Stream]) -> list[tuple[int, _Key]]:
    """Key signatures by start unit; a key worked out from the notes when the file has none.

    A signature that does not say minor may still be one: many files (ours among them) write
    every key as major. The notes decide between the major key and its relative minor, which
    matters for spelling the raised 6th and 7th as sharps."""
    weights = _pitch_weights(streams)
    keys = []
    for at, name in sorted(events, key=lambda e: e[0]):
        minor = name.endswith("m")
        fifths = (_MINOR_KEYS if minor else _KEYS).get(name[:-1] if minor else name)
        if fifths is None:
            continue
        if not minor:
            major = (7 * fifths) % 12
            minor = _fit(weights, _MINOR_PROFILE, (major + 9) % 12) > _fit(
                weights, _MAJOR_PROFILE, major
            )
        keys.append((at, _Key(fifths, minor)))
    return keys or [(0, _guess_key(weights))]


def _pitch_weights(streams: list[_Stream]) -> list[float]:
    """How long each pitch class sounds, over the whole piece."""
    weights = [0.0] * 12
    for stream in streams:
        for n in stream.notes:
            weights[n.pitch % 12] += n.off - n.on
    return weights


def _fit(weights: list[float], profile: list[float], tonic: int) -> float:
    """Correlation of the piece's pitch classes with a key profile on `tonic`."""
    rotated = [profile[(pc - tonic) % 12] for pc in range(12)]
    mw, mp = sum(weights) / 12, sum(rotated) / 12
    num = sum((w - mw) * (p - mp) for w, p in zip(weights, rotated, strict=True))
    den = (sum((w - mw) ** 2 for w in weights) * sum((p - mp) ** 2 for p in rotated)) ** 0.5
    return num / den if den else 0.0


def _guess_key(weights: list[float]) -> _Key:
    if not any(weights):
        return _Key(0, False)
    fits = [(_fit(weights, profile, tonic), tonic, minor)
            for minor, profile in ((False, _MAJOR_PROFILE), (True, _MINOR_PROFILE))
            for tonic in range(12)]  # fmt: skip
    _, tonic, minor = max(fits, key=lambda f: f[0])
    major_tonic = (tonic + 3) % 12 if minor else tonic
    return _Key(_TONIC_FIFTHS[major_tonic], minor)


def _key_alters(fifths: int) -> dict[str, int]:
    alters = dict.fromkeys(_STEPS, 0)
    if fifths > 0:
        for step in _SHARP_ORDER[:fifths]:
            alters[step] = 1
    else:
        for step in _SHARP_ORDER[::-1][:-fifths]:
            alters[step] = -1
    return alters


# Notes outside the key, by semitones above the tonic: spelled as the degree below raised
# (+1) or the degree above lowered (-1), the way tonal music mostly spells them: raised
# leading notes to other degrees, the lowered 7th and 3rd in major, the Neapolitan in minor.
_CHROMATIC_MAJOR = {1: 1, 3: -1, 6: 1, 8: 1, 10: -1}
_CHROMATIC_MINOR = {1: -1, 4: 1, 6: 1, 9: 1, 11: 1}


def _speller(key: _Key):
    """Pitch -> (step, alter, octave) in this key: its own notes as the signature has them,
    and the others from the key's neighbouring letter, raised or lowered as above."""
    alters = _key_alters(key.fifths)
    diatonic = {(_NATURAL[step] + alters[step]) % 12: (step, alters[step]) for step in _STEPS}
    major = (7 * key.fifths) % 12
    tonic, chromatic = (
        ((major + 9) % 12, _CHROMATIC_MINOR) if key.minor else (major, _CHROMATIC_MAJOR)
    )
    by_class = dict(diatonic)
    for pc in range(12):
        if pc in by_class:
            continue
        direction = chromatic.get((pc - tonic) % 12, 1 if key.fifths >= 0 else -1)
        neighbour = diatonic.get((pc - direction) % 12)
        if neighbour is None:  # both ways: whichever neighbour the key has
            direction = -direction
            neighbour = diatonic[(pc - direction) % 12]
        step, alter = neighbour
        by_class[pc] = (step, alter + direction)

    def spell(pitch: int) -> tuple[str, int, int]:
        step, alter = by_class[pitch % 12]
        return step, alter, (pitch - alter) // 12 - 1

    return spell


# --- Voices and parts --------------------------------------------------------------------


def _staves(stream: _Stream) -> list[list[_Note]]:
    """One staff, or two (split at middle C) for a keyboard or a part that spans both clefs."""
    pitches = [n.pitch for n in stream.notes]
    high = sum(p >= 64 for p in pitches) / len(pitches)
    low = sum(p < 55 for p in pitches) / len(pitches)
    if _KEYBOARD.search(stream.name) or (high >= 0.2 and low >= 0.2):
        upper = [n for n in stream.notes if n.pitch >= 60]
        return [upper, [n for n in stream.notes if n.pitch < 60]]
    return [stream.notes]


def _clef(notes: list[_Note], name: str, staff: int, staves: int) -> tuple[str, int, int]:
    """(sign, line, octave change) for a staff."""
    if staves == 2:
        return ("G", 2, 0) if staff == 1 else ("F", 4, 0)
    pitches = sorted(n.pitch for n in notes)
    median = pitches[len(pitches) // 2] if pitches else 60
    if _TENOR.search(name):
        return "G", 2, -1
    if median < 55:
        return "F", 4, 0
    if median < 60 and not _KEYBOARD.search(name):
        return "G", 2, -1  # a tenor's range
    return "G", 2, 0


def _layers(notes: list[_Note]) -> list[list[_Group]]:
    """Voices of one staff: chords that overlap nothing, each voice taking the next group it
    is free for, nearest in pitch to where it was."""
    chords: dict[tuple[int, int], _Group] = {}
    for n in notes:
        group = chords.setdefault((n.on, n.off), _Group(n.on, n.off, []))
        group.pitches.append(n.pitch)
        group.lyric = group.lyric or n.lyric
    order = sorted(chords.values(), key=lambda g: (g.on, -max(g.pitches)))
    layers: list[list[_Group]] = []
    for group in order:
        free = [layer for layer in layers if layer[-1].off <= group.on]
        if free:
            layer = min(free, key=lambda la: abs(max(la[-1].pitches) - max(group.pitches)))
        elif len(layers) < MAX_LAYERS:
            layer = []
            layers.append(layer)
        else:  # too many at once: the voice that started earliest lets go
            layer = min(layers, key=lambda la: la[-1].on)
            layer[-1].off = group.on
            if layer[-1].off - layer[-1].on < 2:
                layer.pop()
        layer.append(group)
    for layer in layers:
        layer[:] = [g for g in layer if g.off - g.on >= 2]
        for a, b in zip(layer, layer[1:], strict=False):  # a gap too short to write: hold on
            if 0 < b.on - a.off < 3:
                a.off = b.on
    return [layer for layer in layers if layer]


def _split(at: int, length: int) -> list[tuple[int, int, str, int, bool]]:
    """Written lengths for `length` units from `at` into a bar, longest first, each starting
    where a reader expects it: (offset, units, type, dots, triplet)."""
    pieces = []
    binary = at % 3 == 0 and length % 3 == 0
    while length > 1:
        choice = None
        for strict in (True, False):
            for units, kind, dots, triplet in _VALUES:
                if units > length or length - units == 1 or (binary and triplet):
                    continue
                step = units if triplet else units // 3 if dots else max(3, units // 2)
                if strict and at % step:
                    continue
                choice = (units, kind, dots, triplet)
                break
            if choice:
                break
        if choice is None:
            break
        pieces.append((at, *choice))
        at += choice[0]
        length -= choice[0]
    return pieces


def _syllables(groups: list[_Group]) -> dict[int, tuple[str, str]]:
    """Lyric syllables by group onset: a trailing hyphen joins a word to the next syllable."""
    out = {}
    joined = False
    for g in groups:
        if not g.lyric:
            continue
        text = g.lyric
        hyphen = text.endswith("-")
        text = text.rstrip("-").strip() or text
        syllabic = ("middle" if joined else "begin") if hyphen else ("end" if joined else "single")
        out[g.on] = (syllabic, text)
        joined = hyphen
    return out


# --- Writing -----------------------------------------------------------------------------


def _score(streams: list[_Stream], bars: list[_Bar], keys: list[tuple[int, _Key]],
           tempo: float | None) -> ET.Element:  # fmt: skip
    root = ET.Element("score-partwise", version="4.0")
    ident = ET.SubElement(root, "identification")
    ET.SubElement(ET.SubElement(ident, "encoding"), "software").text = "shasheetreader (from MIDI)"
    part_list = ET.SubElement(root, "part-list")
    for i, stream in enumerate(streams, 1):
        score_part = ET.SubElement(part_list, "score-part", id=f"P{i}")
        ET.SubElement(score_part, "part-name").text = stream.name
    for i, stream in enumerate(streams, 1):
        part = ET.SubElement(root, "part", id=f"P{i}")
        _write_part(part, stream, bars, keys, tempo if i == 1 else None)
    return root


def _write_part(part: ET.Element, stream: _Stream, bars: list[_Bar],
                keys: list[tuple[int, _Key]], tempo: float | None) -> None:  # fmt: skip
    staves = _staves(stream)
    clefs = [_clef(notes, stream.name, k, len(staves)) for k, notes in enumerate(staves, 1)]
    layered = [_layers(notes) for notes in staves]
    lyrics = [_syllables(sorted((g for la in layers for g in la), key=lambda g: g.on))
              for layers in layered]  # fmt: skip
    shown: tuple | None = None
    shown_key: _Key | None = None
    number = 0 if bars[0].pickup else 1
    for bar in bars:
        measure = ET.SubElement(part, "measure", number=str(number))
        number += 1
        if bar.pickup:
            measure.set("implicit", "yes")
        key = next((k for at, k in reversed(keys) if at <= bar.start), keys[0][1])
        attrs = ET.Element("attributes")
        if shown is None:
            ET.SubElement(attrs, "divisions").text = str(UNITS)
        if key != shown_key:
            key_el = ET.SubElement(attrs, "key")
            ET.SubElement(key_el, "fifths").text = str(key.fifths)
            ET.SubElement(key_el, "mode").text = "minor" if key.minor else "major"
            shown_key = key
        if (bar.beats, bar.beat_type) != shown:
            time_el = ET.SubElement(attrs, "time")
            ET.SubElement(time_el, "beats").text = str(bar.beats)
            ET.SubElement(time_el, "beat-type").text = str(bar.beat_type)
            if shown is None:
                if len(staves) > 1:
                    ET.SubElement(attrs, "staves").text = str(len(staves))
                for k, (sign, line, change) in enumerate(clefs, 1):
                    clef = ET.SubElement(attrs, "clef", number=str(k)) if len(staves) > 1 \
                        else ET.SubElement(attrs, "clef")  # fmt: skip
                    ET.SubElement(clef, "sign").text = sign
                    ET.SubElement(clef, "line").text = str(line)
                    if change:
                        ET.SubElement(clef, "clef-octave-change").text = str(change)
            shown = (bar.beats, bar.beat_type)
        if len(attrs):
            measure.append(attrs)
        if tempo and bar is bars[0]:
            _tempo_mark(measure, tempo)
        spell = _speller(key)
        written_any = False
        for staff, layers in enumerate(layered, 1):
            # Each voice keeps its number all through; a second voice silent in a bar is left out.
            voices = [(k, _pieces(layer, bar, k == 0, lyrics[staff - 1]))
                      for k, layer in enumerate(layers)]  # fmt: skip
            voices = [(k, p) for k, p in voices if k == 0 or _sounds(p)] or [(0, [_rest_bar(bar)])]
            _mark_accidentals([p for _, p in voices], spell, key)
            for k, pieces in voices:
                _beam(pieces, bar)
                _tuplets(pieces)
                if written_any:
                    backup = ET.SubElement(measure, "backup")
                    ET.SubElement(backup, "duration").text = str(bar.length)
                voice = (staff - 1) * MAX_LAYERS + k + 1
                for piece in pieces:
                    _write_piece(measure, piece, voice, staff if len(staves) > 1 else None, spell)
                written_any = True


def _sounds(pieces: list[_Piece]) -> bool:
    return any(p.pitches for p in pieces)


def _rest_bar(bar: _Bar) -> _Piece:
    return _Piece(bar.start, bar.length, "", 0, False, [])


def _pieces(layer: list[_Group], bar: _Bar, first: bool,
            lyrics: dict[int, tuple[str, str]]) -> list[_Piece]:  # fmt: skip
    """One voice's written notes and rests in one bar."""
    end = bar.start + bar.length
    pieces: list[_Piece] = []
    cursor = bar.start

    def gap(until: int) -> None:
        if until <= cursor:
            return
        if not first:
            pieces.append(_Piece(cursor, until - cursor, "", 0, False, [], forward=True))
            return
        if cursor == bar.start and until == end:
            pieces.append(_rest_bar(bar))
            return
        for at, units, kind, dots, triplet in _split(cursor - bar.start, until - cursor):
            pieces.append(_Piece(bar.start + at, units, kind, dots, triplet, []))

    for group in layer:
        if group.off <= bar.start or group.on >= end:
            continue
        start, stop = max(group.on, bar.start), min(group.off, end)
        gap(start)
        split = _split(start - bar.start, stop - start)
        for k, (at, units, kind, dots, triplet) in enumerate(split):
            at += bar.start
            piece = _Piece(at, units, kind, dots, triplet, sorted(group.pitches, reverse=True),
                           tie_stop=at > group.on, tie_start=at + units < group.off)  # fmt: skip
            if k == 0 and at == group.on and group.on in lyrics:
                piece.lyric = lyrics[group.on]
            pieces.append(piece)
        cursor = start + sum(s[1] for s in split)
    gap(end)
    return pieces


def _mark_accidentals(layers: list[list[_Piece]], spell, key: _Key) -> None:
    """What a reader needs, bar by bar on one staff: an accidental where a note differs from
    the signature or from the last note of its line and octave in the bar."""
    state: dict[tuple[str, int], int] = {}
    signature = _key_alters(key.fifths)
    played = sorted(((p.start, k, p) for k, layer in enumerate(layers) for p in layer if p.pitches),
                    key=lambda x: (x[0], x[1]))  # fmt: skip
    for _, _, piece in played:
        for pitch in piece.pitches:
            step, alter, octave = spell(pitch)
            if piece.tie_stop:
                continue
            current = state.get((step, octave), signature[step])
            if alter != current:
                piece.accidentals[pitch] = {2: "double-sharp", 1: "sharp", 0: "natural",
                                            -1: "flat", -2: "flat-flat"}[alter]  # fmt: skip
                state[(step, octave)] = alter


def _beat_units(bar: _Bar) -> int:
    compound = bar.beat_type >= 8 and bar.beats % 3 == 0 and bar.beats > 3
    return UNITS * 3 // 2 if compound else UNITS


def _beam(pieces: list[_Piece], bar: _Bar) -> None:
    """Beam eighths and shorter within each beat."""
    beat = _beat_units(bar)
    run: list[_Piece] = []

    def close() -> None:
        if len(run) > 1:
            for p in run:
                p.beam = "continue"
            run[0].beam, run[-1].beam = "begin", "end"
        run.clear()

    for piece in pieces:
        offset = piece.start - bar.start
        same_beat = run and (run[0].start - bar.start) // beat == offset // beat
        beamable = piece.pitches and piece.kind in _BEAMABLE
        if beamable and (offset + piece.units - 1) // beat == offset // beat:
            if run and not same_beat:
                close()
            run.append(piece)
        else:
            close()
    close()


def _tuplets(pieces: list[_Piece]) -> None:
    """A "3" bracket over each run of triplet lengths, closed when the run fills a beat."""
    run: list[_Piece] = []

    def close() -> None:
        if len(run) > 1:
            run[0].tuplet, run[-1].tuplet = "start", "stop"
        run.clear()

    for piece in pieces:
        if not piece.triplet or piece.forward:
            close()
            continue
        run.append(piece)
        if sum(p.units for p in run) % UNITS == 0:
            close()
    close()


def _tempo_mark(measure: ET.Element, bpm: float) -> None:
    direction = ET.SubElement(measure, "direction", placement="above")
    metronome = ET.SubElement(ET.SubElement(direction, "direction-type"), "metronome")
    ET.SubElement(metronome, "beat-unit").text = "quarter"
    ET.SubElement(metronome, "per-minute").text = f"{round(bpm)}"
    ET.SubElement(direction, "sound", tempo=f"{round(bpm, 2):g}")


def _write_piece(measure: ET.Element, piece: _Piece, voice: int, staff: int | None,
                 spell) -> None:  # fmt: skip
    if piece.forward:
        forward = ET.SubElement(measure, "forward")
        ET.SubElement(forward, "duration").text = str(piece.units)
        ET.SubElement(forward, "voice").text = str(voice)
        if staff:
            ET.SubElement(forward, "staff").text = str(staff)
        return
    for k, pitch in enumerate(piece.pitches or [None]):
        note = ET.SubElement(measure, "note")
        if k:
            ET.SubElement(note, "chord")
        if pitch is None:
            rest = ET.SubElement(note, "rest")
            if not piece.kind:
                rest.set("measure", "yes")
        else:
            step, alter, octave = spell(pitch)
            pitch_el = ET.SubElement(note, "pitch")
            ET.SubElement(pitch_el, "step").text = step
            if alter:
                ET.SubElement(pitch_el, "alter").text = str(alter)
            ET.SubElement(pitch_el, "octave").text = str(octave)
        ET.SubElement(note, "duration").text = str(piece.units)
        if pitch is not None:
            if piece.tie_stop:
                ET.SubElement(note, "tie", type="stop")
            if piece.tie_start:
                ET.SubElement(note, "tie", type="start")
        ET.SubElement(note, "voice").text = str(voice)
        if piece.kind:
            ET.SubElement(note, "type").text = piece.kind
            for _ in range(piece.dots):
                ET.SubElement(note, "dot")
        if pitch in piece.accidentals:
            ET.SubElement(note, "accidental").text = piece.accidentals[pitch]
        if piece.triplet:
            mod = ET.SubElement(note, "time-modification")
            ET.SubElement(mod, "actual-notes").text = "3"
            ET.SubElement(mod, "normal-notes").text = "2"
        if staff:
            ET.SubElement(note, "staff").text = str(staff)
        if piece.beam and not k:
            ET.SubElement(note, "beam", number="1").text = piece.beam
        notations = ET.Element("notations")
        if pitch is not None:
            if piece.tie_stop:
                ET.SubElement(notations, "tied", type="stop")
            if piece.tie_start:
                ET.SubElement(notations, "tied", type="start")
        if piece.tuplet and not k:
            ET.SubElement(notations, "tuplet", type=piece.tuplet, bracket="yes")
        if len(notations):
            note.append(notations)
        if piece.lyric and not k:
            lyric = ET.SubElement(note, "lyric", number="1")
            ET.SubElement(lyric, "syllabic").text = piece.lyric[0]
            ET.SubElement(lyric, "text").text = piece.lyric[1]
