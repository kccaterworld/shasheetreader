"""Group vocal events into singing lines, one Voice per output MIDI pair (spec §7).

Strategy, in order (spec §7 "Strategy"):
1. Trust explicit MusicXML voice IDs: they are what the engraver wrote and usually right.
2. For each (part, voice) with vocal events, build one `Voice`.
3. Name voices from the part name; where a part has multiple voices (closed SATB on two staves,
   or two singers on one staff), name them "<part> 1", "<part> 2", ordered high to low by the
   median pitch over the piece.
4. Record `method`, `confidence`, and a `warning` list the player and diagnostics show.

Divisi (spec §7 "Divisi") is handled minimally for now: a MusicXML chord in a vocal line is a
divisi moment, but we keep the chord as-is for the first-pass MIDI export rather than splitting
into S1/S2 full-length tracks. That upgrade needs a chord-to-stream splitter and is a known
limitation.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass

from shasheetreader.core.model import Event, PartKind, Score, Voice


@dataclass(frozen=True)
class _VoiceStats:
    part_id: str
    voice_id: str
    staff_ids: tuple[str, ...]
    median_midi: float
    event_count: int


def assign_voices(score: Score) -> None:
    """Fill `score.voices` from the vocal parts. Ignores non-vocal parts entirely."""
    stats = _collect_stats(score)
    by_part: dict[str, list[_VoiceStats]] = {}
    for s in stats:
        by_part.setdefault(s.part_id, []).append(s)

    voices: list[Voice] = []
    for part in score.parts:
        if part.kind is not PartKind.VOCAL:
            continue
        part_voices = sorted(by_part.get(part.part_id, []), key=lambda s: -s.median_midi)
        if not part_voices:
            continue
        for rank, s in enumerate(part_voices, start=1):
            name = part.name or part.part_id
            if len(part_voices) > 1:
                name = f"{name} {rank}"
            warning = []
            if s.event_count < 4:
                warning.append(f"only {s.event_count} notes: likely an engine artifact")
            voices.append(
                Voice(
                    voice_id=s.voice_id,
                    name=name,
                    part_id=part.part_id,
                    staff_ids=list(s.staff_ids),
                    method="musicxml-voice-id",
                    confidence=0.9 if s.event_count >= 4 else 0.4,
                    warnings=warning,
                )
            )
    score.voices = voices


def _collect_stats(score: Score) -> list[_VoiceStats]:
    by_voice: dict[tuple[str, str], list[Event]] = {}
    for event in score.events:
        if event.pitch is None:
            continue
        by_voice.setdefault((event.part_id, event.voice_id), []).append(event)
    out = []
    for (part_id, voice_id), events in by_voice.items():
        pitches = [e.pitch.midi for e in events]
        staves = tuple(sorted({e.staff_id for e in events}))
        out.append(
            _VoiceStats(
                part_id=part_id,
                voice_id=voice_id,
                staff_ids=staves,
                median_midi=statistics.median(pitches) if pitches else 60.0,
                event_count=len(events),
            )
        )
    return out
