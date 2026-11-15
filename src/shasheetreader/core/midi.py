"""Isolated and part-predominant MIDI export (spec §8.1).

For each vocal voice, two MIDI files are written: one with only that voice's notes, and one with
every vocal voice but the featured voice louder and centred (velocity + pan).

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
FEATURED_VELOCITY = 110
BACKGROUND_VELOCITY = 60  # ~40% of featured, within MIDI's useful dynamic range
FEATURED_PAN = 64  # centred
BACKGROUND_PANS = (32, 96)  # left and right of centre, assigned round-robin


@dataclass
class VoiceExport:
    """What was written for one voice, both files (spec §8.3)."""

    voice: Voice
    isolated: Path
    predominant: Path
    notes: int


def ticks(quarters: Fraction) -> int:
    return round(quarters * TICKS_PER_QUARTER)


def sanitize(name: str) -> str:
    """A filesystem-safe fragment: letters, digits, dash, underscore. "schönes" -> "schones"."""
    ascii_name = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    clean = re.sub(r"\s+", "_", ascii_name.strip())
    clean = re.sub(r"[^A-Za-z0-9_\-]", "", clean)
    return clean or "untitled"


def export(
    score: Score,
    events: list[Event],
    measures: list[Measure],
    dest: Path,
    tempo_bpm: float | None = None,
) -> list[VoiceExport]:
    """Write every vocal voice's pair of MIDI files into `dest`. Returns one record per voice."""
    dest.mkdir(parents=True, exist_ok=True)
    bpm = tempo_bpm or score.tempo_bpm or 100.0
    title_slug = sanitize(score.title or "score")

    exports = []
    for voice in score.voices:
        voice_events = [e for e in events if e.voice_id == voice.voice_id]
        base = f"{title_slug}_{sanitize(voice.name)}"
        iso = dest / f"{base}.mid"
        pre = dest / f"{base}_predominant.mid"
        _write(iso, [(voice, voice_events, True)], measures, bpm)
        _write(pre, _predominant_tracks(score, voice, events), measures, bpm)
        exports.append(VoiceExport(voice=voice, isolated=iso, predominant=pre,
                                   notes=sum(1 for e in voice_events if e.is_sounding
                                             and not e.tied_from_previous)))  # fmt: skip
    return exports


def _predominant_tracks(
    score: Score, featured: Voice, events: list[Event]
) -> list[tuple[Voice, list[Event], bool]]:
    """Featured voice plus every other vocal voice in the score, each on its own track."""
    tracks: list[tuple[Voice, list[Event], bool]] = []
    for voice in score.voices:
        voice_events = [e for e in events if e.voice_id == voice.voice_id]
        tracks.append((voice, voice_events, voice.voice_id == featured.voice_id))
    return tracks


def _write(
    path: Path,
    tracks: list[tuple[Voice, list[Event], bool]],
    measures: list[Measure],
    bpm: float,
) -> None:
    midi = mido.MidiFile(ticks_per_beat=TICKS_PER_QUARTER, type=1)
    midi.tracks.append(_meta_track(measures, bpm))
    background_index = 0
    for voice, events, is_featured in tracks:
        if is_featured:
            pan = FEATURED_PAN
            velocity = FEATURED_VELOCITY
        else:
            pan = BACKGROUND_PANS[background_index % len(BACKGROUND_PANS)]
            background_index += 1
            velocity = BACKGROUND_VELOCITY
        midi.tracks.append(_voice_track(voice, events, velocity, pan))
    midi.save(path)


def _meta_track(measures: list[Measure], bpm: float) -> mido.MidiTrack:
    track = mido.MidiTrack()
    track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm), time=0))
    # The first time signature at each change: a mid-piece change gets its own event.
    seen: tuple[int, int] | None = None
    for measure in measures:
        signature = (measure.beats, measure.beat_type)
        if signature != seen:
            track.append(
                mido.MetaMessage(
                    "time_signature",
                    numerator=measure.beats,
                    denominator=measure.beat_type,
                    time=ticks(measure.start) if seen is not None else 0,
                )  # fmt: skip
            )
            seen = signature
    return track


def _voice_track(voice: Voice, events: list[Event], velocity: int, pan: int) -> mido.MidiTrack:
    track = mido.MidiTrack()
    track.append(mido.MetaMessage("track_name", name=voice.name, time=0))
    track.append(mido.Message("program_change", program=PIANO_PROGRAM, time=0, channel=0))
    track.append(mido.Message("control_change", control=10, value=pan, time=0, channel=0))

    # Collapse tied runs: a chain of tied notes becomes one attack and one release at the end.
    runs = _tied_runs(events)

    messages: list[tuple[int, mido.Message]] = []
    for run in runs:
        if run.pitch is None:
            continue
        start = ticks(run.onset)
        end = start + ticks(run.duration)
        if end <= start:
            end = start + 1  # a grace note gets one tick so the attack is audible
        messages.append(
            (start, mido.Message("note_on", note=run.pitch.midi, velocity=velocity, channel=0))
        )
        messages.append((end, mido.Message("note_off", note=run.pitch.midi, velocity=0, channel=0)))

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
