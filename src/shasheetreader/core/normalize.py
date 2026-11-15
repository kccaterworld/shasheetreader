"""MusicXML -> internal score model (spec §3 step 3, §5).

Reads one MusicXML file (or an .mxl zip) and produces a Score with exact `Fraction` timing. The
normalizer trusts MusicXML's structure but checks what it can: measures that disagree with the
time signature are reported, ties are tracked, and tuplets become proper `Fraction` ratios so
their duration adds up exactly.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from shasheetreader.core.model import (
    Event,
    EventKind,
    Measure,
    Part,
    Pitch,
    Score,
    Staff,
)

ITALIAN_TEMPO = {
    "grave": 40, "largo": 50, "lento": 55, "larghetto": 60, "adagio": 70,
    "andante": 76, "andantino": 80, "moderato": 100, "allegretto": 112,
    "allegro": 130, "vivace": 150, "presto": 170, "prestissimo": 200,
}  # fmt: skip


@dataclass
class NormalizeReport:
    """What normalization observed, for the Score's warnings and the diagnostics CLI."""

    measure_mismatches: list[tuple[int, Fraction, Fraction]]  # (number, actual, expected)
    unresolved_ties: int
    pickup_quarter_length: Fraction | None


def read_musicxml(path: Path) -> ET.Element:
    """Open .musicxml or .mxl and return the score-partwise root."""
    data = path.read_bytes() if path.suffix != ".mxl" else _mxl_body(path)
    root = ET.fromstring(data)
    if root.tag != "score-partwise":
        raise ValueError(f"only score-partwise is supported here; got {root.tag}")
    return root


def _mxl_body(path: Path) -> bytes:
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist() if not n.startswith("META-INF"))
        return z.read(name)


def normalize(path: Path) -> tuple[Score, NormalizeReport]:
    root = read_musicxml(path)
    score = Score(source=str(path))
    _read_metadata(root, score)
    parts = _read_parts(root, score)

    cursor = Fraction(0)
    report = NormalizeReport([], 0, None)
    # One pass per MusicXML `<part>`: each has its own divisions and tuplet state.
    for part_el in root.findall("part"):
        part_id = part_el.get("id") or ""
        if not any(p.part_id == part_id for p in parts):
            continue
        _normalize_part(part_el, part_id, score, cursor, report)
    return score, report


def _read_metadata(root: ET.Element, score: Score) -> None:
    """Title and composer from `<work>` and `<identification>` (MusicXML's conventions)."""
    score.title = (
        root.findtext("work/work-title") or root.findtext("movement-title") or ""
    ).strip()
    for creator in root.findall("identification/creator"):
        if (creator.get("type") or "").lower() == "composer":
            score.composer = (creator.text or "").strip()
            break


def _read_parts(root: ET.Element, score: Score) -> list[Part]:
    for score_part in root.findall("part-list/score-part"):
        part = Part(
            part_id=score_part.get("id") or "",
            name=(score_part.findtext("part-name") or "").strip(),
            abbreviation=(score_part.findtext("part-abbreviation") or "").strip(),
        )
        score.parts.append(part)
    return score.parts


def _normalize_part(
    part_el: ET.Element,
    part_id: str,
    score: Score,
    start_cursor: Fraction,
    report: NormalizeReport,
) -> None:
    divisions = 1  # MusicXML's duration unit; redefined per `<attributes>` block
    beats, beat_type = 4, 4
    key = 0
    pickup_recorded = False
    cursor = start_cursor
    # Open ties, keyed by (staff, voice, midi, step, octave): the next matching note starts tied.
    open_ties: dict[tuple[str, str, int, str, int], bool] = {}
    staves_seen: set[str] = set()
    first_measure_for_part = True

    for measure_el in part_el.findall("measure"):
        number = _measure_number(measure_el.get("number", ""))
        implicit = measure_el.get("implicit") == "yes"
        attrs = measure_el.find("attributes")
        if attrs is not None:
            divisions = int(attrs.findtext("divisions") or divisions)
            time_sig = attrs.find("time")
            if time_sig is not None:
                beats = int(time_sig.findtext("beats") or beats)
                beat_type = int(time_sig.findtext("beat-type") or beat_type)
            fifths_el = attrs.find("key/fifths")
            if fifths_el is not None and fifths_el.text:
                key = int(fifths_el.text)
            for clef in attrs.findall("clef"):
                staff_num = clef.get("number", "1")
                staff_id = f"{part_id}#{staff_num}"
                if staff_id not in staves_seen:
                    staves_seen.add(staff_id)
                    change = int(clef.findtext("clef-octave-change") or 0)
                    score.staves.append(
                        Staff(
                            staff_id=staff_id,
                            part_id=part_id,
                            clef_sign=clef.findtext("sign") or "G",
                            clef_octave_change=change,
                        )  # fmt: skip
                    )
                    part = score.part(part_id)
                    if part and staff_id not in part.staff_ids:
                        part.staff_ids.append(staff_id)

        # Add the measure once, for the first part; later parts share the geometry.
        bar_length = Fraction(beats * 4, beat_type)
        measure = next((m for m in score.measures if m.number == number), None)
        if measure is None:
            measure = Measure(number=number, start=cursor, length=bar_length,
                              beats=beats, beat_type=beat_type, key_fifths=key,
                              is_pickup=implicit)  # fmt: skip
            _apply_barlines(measure_el, measure)
            score.measures.append(measure)
            if implicit:
                played = _pickup_length(measure_el, divisions)
                if played > 0:
                    measure.length = played
                if not pickup_recorded:
                    report.pickup_quarter_length = played
                    pickup_recorded = True
        measure_start = measure.start

        # Walk the measure, tracking the cursor per voice; `<backup>` and `<forward>` move it.
        bar_cursor = Fraction(0)
        max_bar_cursor = Fraction(0)
        for child in measure_el:
            if child.tag == "backup":
                bar_cursor -= _duration_quarters(child, divisions)
            elif child.tag == "forward":
                bar_cursor += _duration_quarters(child, divisions)
            elif child.tag == "note":
                event = _read_note(child, part_id, measure, measure_start + bar_cursor,
                                   bar_cursor, divisions, open_ties, report)  # fmt: skip
                if event is not None:
                    score.events.append(event)
                    bar_cursor += event.duration
                    max_bar_cursor = max(max_bar_cursor, bar_cursor)
            elif child.tag == "direction":
                tempo = _find_tempo(child)
                if tempo and (score.tempo_source == "default" or first_measure_for_part):
                    score.tempo_bpm = tempo[0]
                    score.tempo_source = tempo[1]

        actual = max_bar_cursor
        expected = measure.length
        if not implicit and actual != expected:
            # One part's cursor is less reliable than the engine's bar length, but a persistent
            # mismatch across every part is a real problem (handled downstream by rhythm_repair).
            report.measure_mismatches.append((number, actual, expected))

        cursor = measure_start + measure.length
        first_measure_for_part = False

    report.unresolved_ties += sum(1 for still_open in open_ties.values() if still_open)


def _measure_number(raw: str) -> int:
    """MusicXML measure numbers can be 'X4', '2a' etc.; keep the digits, else 0."""
    import re as _re

    match = _re.search(r"\d+", raw)
    return int(match.group()) if match else 0


def _duration_quarters(el: ET.Element, divisions: int) -> Fraction:
    """A raw `<duration>` is in divisions; divide by `divisions` to get quarter notes."""
    text = el.findtext("duration")
    if text is None:
        return Fraction(0)
    return Fraction(int(text), divisions)


def _tuplet_ratio(note_el: ET.Element) -> Fraction:
    """`<time-modification>` says 3 notes play in the time of 2, etc. Returns actual/notated."""
    mod = note_el.find("time-modification")
    if mod is None:
        return Fraction(1)
    actual = int(mod.findtext("actual-notes") or 1)
    normal = int(mod.findtext("normal-notes") or 1)
    return Fraction(normal, actual)


def _read_note(
    note_el: ET.Element,
    part_id: str,
    measure: Measure,
    onset: Fraction,
    beat: Fraction,
    divisions: int,
    open_ties: dict,
    report: NormalizeReport,
) -> Event | None:
    """Build one Event. Returns None for a chord member, which has no onset of its own."""
    is_chord = note_el.find("chord") is not None
    is_grace = note_el.find("grace") is not None
    is_rest = note_el.find("rest") is not None
    duration = Fraction(0) if is_grace else _duration_quarters(note_el, divisions)
    # The duration is already in actual time, so the tuplet ratio is informational only.
    staff = note_el.findtext("staff") or "1"
    voice = note_el.findtext("voice") or "1"

    pitch = None
    if not is_rest:
        step_el = note_el.find("pitch")
        if step_el is not None:
            pitch = Pitch(
                step=step_el.findtext("step") or "C",
                octave=int(step_el.findtext("octave") or 4),
                alter=int(step_el.findtext("alter") or 0),
            )
    kind = EventKind.REST if is_rest else (EventKind.GRACE if is_grace else EventKind.NOTE)

    tied_from_previous = tied_to_next = False
    key = None
    if pitch is not None:
        key = (staff, voice, pitch.midi, pitch.step, pitch.octave)
        for tie in note_el.findall("tie"):
            kind_attr = tie.get("type")
            if kind_attr == "start":
                tied_to_next = True
                open_ties[key] = True
            elif kind_attr == "stop":
                tied_from_previous = open_ties.pop(key, False)

    lyric = note_el.findtext("lyric/text")

    # A chord member sits on top of its chord-root at the same onset but adds no time.
    event_onset = onset
    event_beat = beat
    if is_chord:
        event_onset = onset - duration if duration else onset
        event_beat = beat - duration if duration else beat
        duration = Fraction(0)

    return Event(
        kind=kind,
        onset=event_onset,
        duration=duration,
        part_id=part_id,
        staff_id=f"{part_id}#{staff}",
        voice_id=f"{part_id}#{voice}",
        measure=measure.number,
        pitch=pitch,
        beat=event_beat,
        tied_from_previous=tied_from_previous,
        tied_to_next=tied_to_next,
        in_tuplet=_tuplet_ratio(note_el) != 1,
        lyric=lyric,
    )


def _apply_barlines(measure_el: ET.Element, measure: Measure) -> None:
    for bar in measure_el.findall("barline"):
        repeat = bar.find("repeat")
        if repeat is not None:
            if repeat.get("direction") == "forward":
                measure.repeat_start = True
            elif repeat.get("direction") == "backward":
                measure.repeat_end = True
                times = repeat.get("times")
                if times and times.isdigit():
                    measure.repeat_times = int(times)
        ending = bar.find("ending")
        if ending is not None:
            number = ending.get("number", "")
            voltas = tuple(int(n) for n in re.findall(r"\d+", number))
            measure.endings = measure.endings + voltas


def _pickup_length(measure_el: ET.Element, divisions: int) -> Fraction:
    """The actual quarter-note span of a pickup, taken from the longest voice's cursor."""
    total = Fraction(0)
    cursor = Fraction(0)
    for child in measure_el:
        if child.tag == "note" and child.find("chord") is None:
            cursor += _duration_quarters(child, divisions)
            total = max(total, cursor)
        elif child.tag == "backup":
            cursor -= _duration_quarters(child, divisions)
        elif child.tag == "forward":
            cursor += _duration_quarters(child, divisions)
    return total


def _find_tempo(direction_el: ET.Element) -> tuple[float, str] | None:
    """Prefer a metronome mark, else an Italian word (spec §5 timing)."""
    sound = direction_el.find("sound")
    if sound is not None and sound.get("tempo"):
        return float(sound.get("tempo")), "metronome"
    metronome = direction_el.find("direction-type/metronome")
    if metronome is not None:
        per_minute = metronome.findtext("per-minute")
        if per_minute:
            return float(per_minute), "metronome"
    for words_el in direction_el.findall("direction-type/words"):
        word = (words_el.text or "").strip().lower()
        if word in ITALIAN_TEMPO:
            return float(ITALIAN_TEMPO[word]), f"italian:{word}"
    return None
