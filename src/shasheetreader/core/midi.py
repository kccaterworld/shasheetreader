"""Isolated and part-predominant MIDI export (spec §8.1).

For each vocal voice, two MIDI files are written: one with only that voice's notes, and one with
every vocal voice but the featured voice louder and centred (velocity + pan). Each voice of the
predominant file has its own MIDI channel, since pan is a per-channel control.

The predominant mix is a `Mix`: a volume and pan per voice plus the voice it features, as the
player's mixer holds it, so a download sounds like what the user was listening to (spec §8.1).

Timing is converted from exact `Fraction` quarter notes to integer ticks at a fixed resolution
(960 PPQ), chosen because it divides cleanly by 2, 3, 4, 5, 6 and 8 — common tuplet denominators.
Rounding is to the nearest tick; a Fraction with a prime denominator above 2x480 cannot be
represented exactly, which is a rounding error of about 1 ms at 100 BPM.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import mido

from shasheetreader.core.model import Event, Measure, Score, Voice

TICKS_PER_QUARTER = 960
PIANO_PROGRAM = 0  # General MIDI program 1 "Acoustic Grand Piano", 0-indexed (spec §8.1)

# Spec §8.1 defaults for the predominant mix.
FEATURED_VELOCITY = 110  # what volume 1.0 means
BACKGROUND_VELOCITY = 60  # ~40% of featured, within MIDI's useful dynamic range
BACKGROUND_VOLUME = BACKGROUND_VELOCITY / FEATURED_VELOCITY
BACKGROUND_PANS = (-0.5, 0.5)  # left and right of centre (MIDI pan 32 and 96), round-robin
DRUM_CHANNEL = 9  # General MIDI percussion: never a voice
VOICE_CHANNELS = [c for c in range(16) if c != DRUM_CHANNEL]


@dataclass(frozen=True)
class Channel:
    """One voice's place in a mix: volume 1.0 is the featured loudness, pan -1 left to 1 right."""

    volume: float = 1.0
    pan: float = 0.0

    @property
    def velocity(self) -> int:
        """0 silences the voice: its notes are left out (a zero-velocity note-on is a note-off)."""
        return max(0, min(127, round(FEATURED_VELOCITY * self.volume)))

    @property
    def pan_value(self) -> int:
        return max(0, min(127, round(64 + 63 * self.pan)))


FEATURED = Channel(1.0, 0.0)


@dataclass
class Mix:
    """The player's mixer: a channel per voice id, and the voice it currently features."""

    channels: dict[str, Channel]
    featured: str | None = None

    @classmethod
    def default(cls, voices: list[Voice], featured: str | None = None) -> Mix:
        """Featured voice (the first by default) centred and loud; the rest quieter, panned."""
        if featured is None and voices:
            featured = voices[0].voice_id
        channels: dict[str, Channel] = {}
        background = 0
        for voice in voices:
            if voice.voice_id == featured:
                channels[voice.voice_id] = FEATURED
            else:
                pan = BACKGROUND_PANS[background % len(BACKGROUND_PANS)]
                channels[voice.voice_id] = Channel(BACKGROUND_VOLUME, pan)
                background += 1
        return cls(channels, featured)

    def featuring(self, voice_id: str) -> dict[str, Channel]:
        """The mix for `voice_id`'s predominant file: it trades places with the featured voice,
        and every other voice keeps the level and pan the user gave it."""
        channels = dict(self.channels)
        lead = self.featured
        if lead and lead != voice_id and lead in channels and voice_id in channels:
            channels[voice_id], channels[lead] = channels[lead], channels[voice_id]
        return channels


@dataclass
class VoiceExport:
    """What was written for one voice, both files (spec §8.3)."""

    voice: Voice
    isolated: Path
    predominant: Path
    notes: int


def ticks(quarters: Fraction) -> int:
    return round(quarters * TICKS_PER_QUARTER)


# MIDI text is Latin-1. Typographic punctuation, common in part names read off a page, becomes
# its plain form; any other character Latin-1 lacks is dropped.
_PLAIN = str.maketrans({"\u201a": ",", "\u2018": "'", "\u2019": "'", "\u201c": '"',
                        "\u201d": '"', "\u201e": '"', "\u2013": "-", "\u2014": "-",
                        "\u2026": "..."})  # fmt: skip


def midi_text(text: str) -> str:
    """Text a MIDI file can hold."""
    return text.translate(_PLAIN).encode("latin-1", "ignore").decode("latin-1")


def sanitize(name: str) -> str:
    """A filesystem-safe fragment: letters, digits, dash, underscore. "schönes" -> "schones"."""
    ascii_name = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    clean = re.sub(r"\s+", "_", ascii_name.strip())
    clean = re.sub(r"[^A-Za-z0-9_\-]", "", clean)
    return clean or "untitled"


def file_names(score: Score, voice: Voice) -> tuple[str, str]:
    """(isolated, predominant) file names: `song_soprano.mid`, `song_soprano_predominant.mid`."""
    base = f"{sanitize(score.title or 'score')}_{sanitize(voice.name)}"
    return f"{base}.mid", f"{base}_predominant.mid"


def note_count(events: list[Event]) -> int:
    """Attacks a singer hears: sounding notes, a tied chain counted once."""
    return sum(1 for e in events if e.is_sounding and not e.tied_from_previous)


def export(
    score: Score,
    events: list[Event],
    measures: list[Measure],
    dest: Path,
    tempo_bpm: float | None = None,
    mix: Mix | None = None,
) -> list[VoiceExport]:
    """Write every vocal voice's pair of MIDI files into `dest`. Returns one record per voice.

    Without a mix, each predominant file uses the default mix featuring its own voice.
    """
    dest.mkdir(parents=True, exist_ok=True)
    bpm = tempo_bpm or score.tempo_bpm or 100.0
    exports = []
    for voice in score.voices:
        voice_events = [e for e in events if e.voice_id == voice.voice_id]
        iso_name, pre_name = file_names(score, voice)
        iso, pre = dest / iso_name, dest / pre_name
        write_isolated(iso, voice, voice_events, measures, bpm)
        write_predominant(pre, score, voice, events, measures, bpm, mix)
        exports.append(VoiceExport(voice, iso, pre, note_count(voice_events)))
    return exports


def write_isolated(
    path: Path, voice: Voice, events: list[Event], measures: list[Measure], bpm: float
) -> None:
    """Only this voice, centred at the featured volume."""
    _write(path, [(voice, events, FEATURED)], measures, bpm)


def write_predominant(
    path: Path,
    score: Score,
    featured: Voice,
    events: list[Event],
    measures: list[Measure],
    bpm: float,
    mix: Mix | None = None,
) -> None:
    """Every vocal voice on its own track and channel, mixed to feature `featured`."""
    if mix is None:
        mix = Mix.default(score.voices, featured=featured.voice_id)
    channels = mix.featuring(featured.voice_id)
    fallback = Mix.default(score.voices, featured=featured.voice_id).channels  # voices not in mix
    tracks = []
    for voice in score.voices:
        voice_events = [e for e in events if e.voice_id == voice.voice_id]
        tracks.append((voice, voice_events, channels.get(voice.voice_id, fallback[voice.voice_id])))
    _write(path, tracks, measures, bpm)


def _write(
    path: Path,
    tracks: list[tuple[Voice, list[Event], Channel]],
    measures: list[Measure],
    bpm: float,
) -> None:
    midi = mido.MidiFile(ticks_per_beat=TICKS_PER_QUARTER, type=1)
    midi.tracks.append(_meta_track(measures, bpm))
    for index, (voice, events, channel) in enumerate(tracks):
        # More voices than channels (16 minus drums) share channels; their pans then collide.
        midi_channel = VOICE_CHANNELS[index % len(VOICE_CHANNELS)]
        midi.tracks.append(_voice_track(voice, events, channel, midi_channel))
    midi.save(path)


# Key signatures by sharps (+) or flats (-), as MIDI names them; the mode is not known here.
KEY_NAMES = {-7: "Cb", -6: "Gb", -5: "Db", -4: "Ab", -3: "Eb", -2: "Bb", -1: "F", 0: "C",
             1: "G", 2: "D", 3: "A", 4: "E", 5: "B", 6: "F#", 7: "C#"}  # fmt: skip


def _meta_track(measures: list[Measure], bpm: float) -> mido.MidiTrack:
    track = mido.MidiTrack()
    track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm), time=0))
    # The time and key signatures at each change, so other software spells and bars the notes.
    events: list[tuple[int, int, mido.MetaMessage]] = []
    signature: tuple[int, int] | None = None
    key: int | None = None
    for measure in measures:
        at = ticks(measure.start) if events else 0
        shown = (measure.beats, measure.beat_type)
        if measure is measures[0] and measure.is_pickup:
            # An upbeat is a short first bar of its own, as notation software writes one.
            beats = measure.length * measure.beat_type / 4
            if 0 < beats < measure.beats and beats.denominator == 1:
                shown = (int(beats), measure.beat_type)
        if shown != signature:
            signature = shown
            events.append((at, 0, mido.MetaMessage("time_signature", numerator=shown[0],
                                                   denominator=shown[1])))  # fmt: skip
        if measure.key_fifths != key and measure.key_fifths in KEY_NAMES:
            key = measure.key_fifths
            events.append((at, 1, mido.MetaMessage("key_signature", key=KEY_NAMES[key])))
    now = 0
    for at, _, message in sorted(events, key=lambda e: (e[0], e[1])):
        message.time = at - now
        track.append(message)
        now = at
    return track


def _voice_track(
    voice: Voice, events: list[Event], channel: Channel, midi_channel: int
) -> mido.MidiTrack:
    track = mido.MidiTrack()
    track.append(mido.MetaMessage("track_name", name=midi_text(voice.name), time=0))
    track.append(mido.Message("program_change", program=PIANO_PROGRAM, time=0,
                              channel=midi_channel))  # fmt: skip
    track.append(mido.Message("control_change", control=10, value=channel.pan_value, time=0,
                              channel=midi_channel))  # fmt: skip

    velocity = channel.velocity
    messages: list[tuple[int, mido.Message]] = []
    # Collapse tied runs: a chain of tied notes becomes one attack and one release at the end.
    for run in _tied_runs(events) if velocity else []:
        if run.pitch is None:
            continue
        start = ticks(run.onset)
        end = start + ticks(run.duration)
        if end <= start:
            end = start + 1  # a grace note gets one tick so the attack is audible
        note = run.pitch.midi
        messages.append(
            (start, mido.Message("note_on", note=note, velocity=velocity, channel=midi_channel))
        )
        messages.append(
            (end, mido.Message("note_off", note=note, velocity=0, channel=midi_channel))
        )

    messages.sort(key=lambda m: (m[0], 0 if m[1].type == "note_off" else 1))
    now = 0
    for absolute, message in messages:
        message.time = absolute - now
        track.append(message)
        now = absolute
    track.append(mido.MetaMessage("end_of_track", time=0))
    return track


@dataclass
class _Run:
    """A tied chain of notes seen as one MIDI event (no re-attack on a tie)."""

    pitch: object  # Pitch, left loose to avoid an import cycle with model
    onset: Fraction
    duration: Fraction


def _tied_runs(events: list[Event]) -> list[_Run]:
    """Join tied events of the same pitch into one `_Run` (spec §8.1 "tied notes")."""
    runs: list[_Run] = []
    for event in sorted(events, key=lambda e: (e.onset, e.pitch.midi if e.pitch else 0)):
        if not event.is_sounding or event.duration <= 0:
            continue
        if event.tied_from_previous and runs:
            # The matching tied-start was the most recent run at the same pitch; extend it.
            for run in reversed(runs):
                if run.pitch is event.pitch or (
                    run.pitch
                    and event.pitch
                    and run.pitch.midi == event.pitch.midi
                    and abs(float(run.onset + run.duration - event.onset)) < 1e-9
                ):
                    run.duration += event.duration
                    break
            else:
                runs.append(_Run(event.pitch, event.onset, event.duration))
        else:
            runs.append(_Run(event.pitch, event.onset, event.duration))
    return runs
