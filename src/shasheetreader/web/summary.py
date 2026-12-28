"""What the player page gets: the export summary and the timeline it plays (spec §3 step 7, §8.3).

Warnings are turned into plain language here, each with the measures it points at, so the page
can list them and highlight those measures in the score. Measures are referred to by position
(index) because the engine can give two measures the same number; the printed number is used
only in the text.

Notes are sent in written order, with the performed-order plan alongside: the page expands the
repeats itself, the same way the MIDI export does (measure by measure, by onset).
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import defaultdict
from fractions import Fraction

from shasheetreader.core.midi import Mix, file_names, note_count, sanitize
from shasheetreader.core.model import Event, Measure, Score
from shasheetreader.omr.base import WarningKind
from shasheetreader.omr.quality import rate
from shasheetreader.pipeline import Analysis

DEFAULT_TEMPO_BPM = 100


def _q(value: Fraction | float) -> float:
    """Quarter notes as a float, rounded for the wire; the page matches with a tolerance."""
    return round(float(value), 4)


def measure_index(measures: list[Measure]):
    """onset -> index of the measure it falls in, by position (as `performance.expand` does)."""
    starts = [m.start for m in measures]

    def find(onset: Fraction) -> int:
        return max(0, bisect_right(starts, onset) - 1)

    return find


def player_payload(analysis: Analysis, filename: str = "") -> dict:
    score = analysis.score
    find = measure_index(score.measures)
    staff_index = {s.staff_id: i for i, s in enumerate(score.staves)}
    mix = Mix.default(score.voices)
    voice_index = {v.voice_id: i for i, v in enumerate(score.voices)}
    by_voice: dict[str, list[Event]] = defaultdict(list)
    for event in score.events:
        if event.voice_id in voice_index and event.is_sounding:
            by_voice[event.voice_id].append(event)

    voices = []
    for i, voice in enumerate(score.voices):
        isolated, predominant = file_names(score, voice)
        events = by_voice[voice.voice_id]
        voices.append(
            {
                "index": i,
                "id": voice.voice_id,
                "name": voice.name,
                "part": voice.part_id,
                "staves": [staff_index[s] for s in voice.staff_ids if s in staff_index],
                "divisi_of": voice.divisi_of,
                "method": voice.method,
                "confidence": voice.confidence,
                "notes": note_count(events),
                "files": {"isolated": isolated, "predominant": predominant},
                "mix": {
                    "volume": round(mix.channels[voice.voice_id].volume, 3),
                    "pan": mix.channels[voice.voice_id].pan,
                },
            }
        )

    notes = []
    for voice in score.voices:
        notes += _notes(by_voice[voice.voice_id], voice_index[voice.voice_id], staff_index, find)

    omr = analysis.omr
    return {
        "title": score.title,
        "composer": score.composer,
        "filename": filename,
        "tempo": {"bpm": score.tempo_bpm, "source": score.tempo_source},
        "parts": [
            {
                "id": p.part_id,
                "name": p.name,
                "kind": str(p.kind),
                "staves": [staff_index[s] for s in p.staff_ids if s in staff_index],
            }  # fmt: skip
            for p in score.parts
        ],
        "staves": [{"id": s.staff_id, "part": s.part_id} for s in score.staves],
        "measures": [
            {
                "index": i,
                "number": m.number,
                "start": _q(m.start),
                "length": _q(m.length),
                "beats": m.beats,
                "beat_type": m.beat_type,
                "pickup": m.is_pickup,
            }
            for i, m in enumerate(score.measures)
        ],
        "performed": [
            {
                "measure": find(p.source.start),
                "start": _q(p.performance_onset),
                "pass": p.pass_index,
            }
            for p in analysis.plan
        ],
        "voices": voices,
        "featured": 0 if voices else None,
        "notes": notes,
        "warnings": user_warnings(analysis),
        "downloads": {
            "zip": f"{sanitize(score.title or 'score')}_all.zip",
            "files": 2 * len(voices),
        },
        "pages": omr.pages if omr else None,
        # How well it was likely read, for the chorus library to keep with it.
        "quality": rate(omr).as_dict(),
    }


def _notes(events: list[Event], voice: int, staff_index: dict[str, int], find) -> list[dict]:
    """Every notated note of one voice. `sound` is how long it rings from its attack: a tied
    chain sounds once, from its first note, for the whole chain (as in the MIDI files)."""
    out: list[dict] = []
    open_ties: dict[int, dict] = {}  # pitch -> the note that started the chain still ringing
    for event in sorted(events, key=lambda e: (e.onset, e.pitch.midi)):
        pitch = event.pitch.midi
        note = {
            "voice": voice,
            "onset": _q(event.onset),
            "duration": _q(event.duration),
            "sound": _q(event.duration),
            "pitch": pitch,
            "staff": staff_index.get(event.staff_id, 0),
            "measure": find(event.onset),
        }
        if event.lyric:
            note["lyric"] = event.lyric
        if event.duration <= 0:
            note["sound"] = 0.0  # grace note: shown, not played (the MIDI files leave it out)
        head = open_ties.get(pitch)
        if event.tied_from_previous and head is not None and head["_end"] == event.onset:
            head["sound"] = _q(head["_end"] + event.duration - head["_start"])
            head["_end"] = event.end
            note["sound"] = 0.0
            note["tied"] = True
        else:
            note["_start"], note["_end"] = event.onset, event.end
            head = note
        if event.tied_to_next:
            open_ties[pitch] = head
        else:
            open_ties.pop(pitch, None)
        out.append(note)
    for note in out:
        note.pop("_start", None)
        note.pop("_end", None)
    return out


# --- warnings -------------------------------------------------------------------------------

_OMR_TEXT = {
    WarningKind.MISSING_CLEF: (
        "Clef",
        "warn",
        "A clef could not be read at the start of a line, so some notes there may be in the "
        "wrong octave or clef.",
    ),
    WarningKind.NOTES_DISCARDED: (
        "Notes",
        "warn",
        "Some notes ran past the end of their measure and were shortened to fit.",
    ),
    WarningKind.COLLATION_FAILED: (
        "Voices",
        "warn",
        "The parts could not be matched up on every line of the score, so a voice may jump "
        "between tracks.",
    ),
    WarningKind.ENGINE_EXPORT_ERROR: (
        "Reading",
        "warn",
        "The music reader hit an error on part of the score; some notes may be missing.",
    ),
    WarningKind.OCTAVE_CLEF_APPLIED: (
        "Octave",
        "info",
        "A line uses the tenor clef (treble with an 8 below); it plays an octave lower, as sung.",
    ),
    WarningKind.MEASURE_DURATION_REPAIRED: (
        "Rhythm",
        "info",
        "Some note lengths could not be read and were adjusted to fill their measures.",
    ),
}
_MEASURE_IN = re.compile(r"measure (\d+)")


def user_warnings(analysis: Analysis) -> list[dict]:
    """Plain-language warnings, most important first: `warn` before `info`."""
    score = analysis.score
    numbers = _numbers_to_indices(score)
    out: list[dict] = []

    def add(kind, tag, severity, message, measures=(), voice=None):
        out.append({"kind": kind, "tag": tag, "severity": severity, "message": message,
                    "measures": sorted(set(measures)), "voice": voice})  # fmt: skip

    for warning in score.warnings:
        kind, _, detail = warning.partition(":")
        if kind == "classification_fallback":
            add(kind, "Parts", "warn",
                "The singing parts could not be told apart from instruments, so every part was "
                "kept as a voice. Some tracks may be accompaniment.")  # fmt: skip
        elif kind == "no_vocal_parts":
            add(kind, "Parts", "warn", "Every part is named as an instrument; none is a singer.")
        elif kind == "unexpanded_jump":
            at = [int(n) for n in _MEASURE_IN.findall(detail)]
            jump = re.search(r"'([^']+)'", detail)
            what = f"“{jump.group(1)}”" if jump else "A jump"
            where = f" in measure {at[0]}" if at else ""
            add(kind, "Order", "warn",
                f"{what}{where} is not followed yet, so that part plays as written.",
                [i for n in at for i in numbers.get(n, [])])  # fmt: skip
        else:
            add(kind, "Score", "warn", warning)

    omr = analysis.omr
    if omr:
        by_kind = defaultdict(list)
        for w in omr.warnings:
            by_kind[w.kind].append(w)
        for kind, (tag, severity, text) in _OMR_TEXT.items():
            if by_kind.get(kind):
                add(str(kind), tag, severity, text)
        fixes = by_kind.get(WarningKind.TIME_SIGNATURE_REPAIRED, [])
        if fixes:
            at = sorted({int(n) for w in fixes for n in _MEASURE_IN.findall(w.message)})
            where = f" in {_measure_words(at)}" if at else ""
            add(str(WarningKind.TIME_SIGNATURE_REPAIRED), "Time", "warn",
                f"The time signature{where} looked wrong and was corrected. Check that the "
                "rhythm sounds right there.",
                [i for n in at for i in numbers.get(n, [])])  # fmt: skip
        for w in by_kind.get(WarningKind.VIDEO, []):
            # The first says what was found; the others are what will read badly.
            found = w.message.startswith("Read ")
            add(str(WarningKind.VIDEO), "Video", "info" if found else "warn", w.message)
        scanned = sorted({w.page for w in by_kind.get(WarningKind.SCANNED_PAGES, []) if w.page})
        if scanned:
            pages = "This PDF looks" if len(scanned) == omr.pages else (
                f"{'Pages' if len(scanned) > 1 else 'Page'} {_join(scanned)} look"
                f"{'' if len(scanned) > 1 else 's'}")  # fmt: skip
            add(str(WarningKind.SCANNED_PAGES), "Scan", "warn",
                f"{pages} scanned. Scans read less reliably than typeset PDFs; for the best "
                "result, scan at 400 DPI or more.")  # fmt: skip
        failed = sorted({w.page for w in by_kind.get(WarningKind.PAGE_FAILED, []) if w.page})
        if failed:
            one = len(failed) == 1
            add(str(WarningKind.PAGE_FAILED), "Pages", "warn",
                f"{'Page' if one else 'Pages'} {_join(failed)} could not be read: the music "
                f"reader failed on {'it' if one else 'them'}. The rest of the piece is here, but "
                f"{'that page is' if one else 'those pages are'} missing.")  # fmt: skip
        skipped = sorted({w.page for w in by_kind.get(WarningKind.PAGES_SKIPPED, []) if w.page})
        if skipped:
            one = len(skipped) == 1
            add(str(WarningKind.PAGES_SKIPPED), "Pages", "info",
                f"No music was found on {'page' if one else 'pages'} {_join(skipped)}, so "
                f"{'it was' if one else 'they were'} left out: a cover or notes, usually. "
                f"If {'it has' if one else 'one has'} music on it, that music is missing.",
                )  # fmt: skip

    short = [i for i, m in enumerate(score.measures) if not m.is_pickup and m.length != _full(m)]
    if short:
        printed = [score.measures[i].number for i in short]
        add("measure_duration", "Timing", "warn",
            f"{_measure_words(printed).capitalize()} "
            f"{'does' if len(short) == 1 else 'do'} not fill the time signature. "
            f"{'It plays' if len(short) == 1 else 'They play'} as written.", short)  # fmt: skip

    # Both lines of a split carry the same note: say it once, naming both.
    shared: dict[tuple[str, str], list[int]] = defaultdict(list)
    for index, voice in enumerate(score.voices):
        for text in voice.warnings:
            shared[(voice.part_id, text)].append(index)
    for (_, text), indices in shared.items():
        who = _join_words([score.voices[i].name for i in indices])
        split = _SPLIT.fullmatch(text)
        if split and len(indices) > 1:
            chords, notes = split.groups()
            message = (f"{who} were printed as one line with chords at {chords} of {notes} "
                       "notes; its upper and lower notes were split apart.")  # fmt: skip
        else:
            message = f"{who}: {text}."
        add("voice", "Voices", "info", message, voice=indices[0])

    if score.tempo_source == "default":
        add("tempo", "Tempo", "info",
            f"No tempo marking found, so playback starts at {score.tempo_bpm:g} BPM.")  # fmt: skip

    out.sort(key=lambda w: w["severity"] != "warn")
    return out


_SPLIT = re.compile(r"(\d+) of (\d+) onsets were chords; split into two full-length lines")


def _join_words(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _full(measure: Measure) -> Fraction:
    return Fraction(4 * measure.beats, measure.beat_type)


def _numbers_to_indices(score: Score) -> dict[int, list[int]]:
    found: dict[int, list[int]] = defaultdict(list)
    for i, m in enumerate(score.measures):
        found[m.number].append(i)
    return found


def _join(items: list[int], limit: int = 6) -> str:
    """1, 2 and 3; a long list ends "and N more"."""
    words = [str(i) for i in items]
    if len(words) > limit:
        return f"{', '.join(words[:limit])} and {len(words) - limit} more"
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _measure_words(numbers: list[int]) -> str:
    unique = sorted(set(numbers))
    return f"measure{'s' if len(unique) > 1 else ''} {_join(unique)}"
