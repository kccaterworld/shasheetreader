"""The internal score model (spec §5).

Everything downstream of OMR works on these objects, never on pixels or raw MusicXML. Timing is
always exact `Fraction` quarter notes; ticks appear only in the MIDI writer, at export.

Written order is canonical: `onset` is the position in the score as printed. Performance order
(repeats expanded) is derived from it and kept alongside, never instead of it (spec §5 timing).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from fractions import Fraction

# Pitch classes for each note letter, used to turn a notated spelling into a MIDI number.
_STEPS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


class EventKind(StrEnum):
    NOTE = "note"
    REST = "rest"
    GRACE = "grace"  # no duration of its own; kept so nothing is silently dropped


class PartKind(StrEnum):
    VOCAL = "vocal"
    ACCOMPANIMENT = "accompaniment"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Pitch:
    """A notated pitch. `midi` is derived, so a wrong spelling cannot disagree with the sound."""

    step: str  # C..B
    octave: int  # 4 = the octave starting at middle C
    alter: int = 0  # semitones: -1 flat, +1 sharp

    @property
    def midi(self) -> int:
        return (self.octave + 1) * 12 + _STEPS[self.step.upper()] + self.alter

    @property
    def name(self) -> str:
        return f"{self.step}{'#' * self.alter}{'b' * -self.alter}{self.octave}"

    def transposed(self, semitones: int) -> Pitch:
        """Only whole octaves keep the spelling; anything else would need respelling."""
        if semitones % 12:
            raise ValueError("only octave transposition keeps the notated spelling")
        return Pitch(self.step, self.octave + semitones // 12, self.alter)


@dataclass
class Event:
    """One note, rest or grace note on one voice (spec §5 "musical event")."""

    kind: EventKind
    onset: Fraction  # absolute position in quarter notes, written order
    duration: Fraction  # quarter notes; zero for grace notes
    part_id: str
    staff_id: str
    voice_id: str
    measure: int
    pitch: Pitch | None = None
    beat: Fraction = Fraction(0)  # position within its measure
    tied_from_previous: bool = False  # continues the previous note: no new attack
    tied_to_next: bool = False
    in_tuplet: bool = False
    lyric: str | None = None  # player only; never written to MIDI (spec §8.1)
    source_page: int | None = None
    confidence: float | None = None
    event_id: str = ""

    @property
    def end(self) -> Fraction:
        return self.onset + self.duration

    @property
    def is_sounding(self) -> bool:
        return self.kind is not EventKind.REST and self.pitch is not None


@dataclass
class Measure:
    """Measure geometry in written order, so onsets can be mapped back to bars."""

    number: int
    start: Fraction
    length: Fraction  # what the time signature asks for
    beats: int = 4
    beat_type: int = 4
    key_fifths: int = 0
    is_pickup: bool = False
    repeat_start: bool = False
    repeat_end: bool = False
    repeat_times: int = 2
    endings: tuple[int, ...] = ()  # volta numbers that cover this measure

    @property
    def end(self) -> Fraction:
        return self.start + self.length


@dataclass
class Staff:
    staff_id: str
    part_id: str
    clef_sign: str = "G"
    clef_octave_change: int = 0


@dataclass
class Part:
    """A printed part: one staff for open SATB, two for closed SATB or piano."""

    part_id: str
    name: str = ""
    abbreviation: str = ""
    kind: PartKind = PartKind.UNKNOWN
    confidence: float | None = None
    evidence: list[str] = field(default_factory=list)
    staff_ids: list[str] = field(default_factory=list)
    # Indexes of the measures where nothing of the part is printed: a system that leaves its
    # staff out, as a score does where everyone sings one staff.
    unprinted: set[int] = field(default_factory=set)


@dataclass
class Direction:
    """Words printed at a part's staff: "All - unis.", "Tutti", "rit."."""

    part_id: str
    measure: int  # index into Score.measures
    text: str


@dataclass
class Voice:
    """A singable line. One of these becomes one pair of MIDI files (spec §8.1)."""

    voice_id: str
    name: str
    part_id: str
    staff_ids: list[str] = field(default_factory=list)
    method: str = ""  # how it was assigned, for the warning text and the diagnostics CLI
    confidence: float | None = None
    divisi_of: str | None = None  # "Soprano" when this is S1 or S2
    warnings: list[str] = field(default_factory=list)  # shown to the user (spec §8.3)
    notes: list[str] = field(default_factory=list)  # diagnostics only: logs, reports, CLI


@dataclass
class Score:
    title: str = ""
    composer: str = ""
    source: str = ""
    parts: list[Part] = field(default_factory=list)
    staves: list[Staff] = field(default_factory=list)
    measures: list[Measure] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    voices: list[Voice] = field(default_factory=list)
    directions: list[Direction] = field(default_factory=list)
    tempo_bpm: float = 100.0  # spec §5: metronome mark, else Italian term, else 100
    tempo_source: str = "default"
    warnings: list[str] = field(default_factory=list)

    @property
    def length(self) -> Fraction:
        return max((m.end for m in self.measures), default=Fraction(0))

    def part(self, part_id: str) -> Part | None:
        return next((p for p in self.parts if p.part_id == part_id), None)

    def vocal_parts(self) -> list[Part]:
        return [p for p in self.parts if p.kind is PartKind.VOCAL]

    def events_of(self, voice_id: str) -> list[Event]:
        return [e for e in self.events if e.voice_id == voice_id]

    def sounding_events(self) -> Iterator[Event]:
        return (e for e in self.events if e.is_sounding)

    def measure_at(self, onset: Fraction) -> Measure | None:
        return next((m for m in self.measures if m.start <= onset < m.end), None)
