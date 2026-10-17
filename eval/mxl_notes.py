"""Flatten MusicXML into comparable note records and score OMR output against ground truth.

Staves are compared by top-to-bottom index and measures by sequential index, so the
metrics punish merged/split staves and dropped/extra measures rather than hiding them.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

from music21 import chord, converter, note, stream


@dataclass(frozen=True)
class NoteRec:
    offset: Fraction  # quarter notes from start of measure
    midi: int
    duration: Fraction
    voice: str
    lyric: str | None


@dataclass
class Staff:
    name: str
    measures: list[list[NoteRec]] = field(default_factory=list)


def _norm_lyric(text: str | None) -> str | None:
    # OCR output differs from the source in apostrophes, hyphens and trailing punctuation.
    letters = "".join(ch for ch in (text or "").lower() if ch.isalnum())
    return letters or None


def _frac(x) -> Fraction:
    return Fraction(x).limit_denominator(10_000)


def _measure_notes(m: stream.Stream) -> list[NoteRec]:
    containers = list(m.voices) or [m]
    recs = []
    for c in containers:
        voice = str(c.id) if isinstance(c, stream.Voice) else "1"
        base = _frac(c.offset) if isinstance(c, stream.Voice) else Fraction(0)
        for n in c.notes:
            off = base + _frac(n.offset)
            dur = _frac(n.duration.quarterLength)
            lyric = _norm_lyric(n.lyric)
            if isinstance(n, chord.Chord):
                pitches = [p.midi for p in n.pitches]
            elif isinstance(n, note.Note):
                pitches = [n.pitch.midi]
            else:
                continue
            for midi in pitches:
                recs.append(NoteRec(off, midi, dur, voice, lyric))
    return recs


def extract_staves(paths: list[Path]) -> list[Staff]:
    """Parse one or more MusicXML files (e.g. one per page) and concatenate per staff index."""
    staves: list[Staff] = []
    for path in paths:
        score = converter.parse(str(path))
        for i, part in enumerate(score.parts):
            if i >= len(staves):
                staves.append(Staff(name=part.partName or f"staff{i + 1}"))
            measures = list(part.getElementsByClass(stream.Measure)) or [part]
            staves[i].measures.extend(_measure_notes(m) for m in measures)
    return staves


def incomplete_measures(paths: list[Path]) -> tuple[int, int]:
    """(inner measures with a voice that doesn't fill the time signature, inner measures).

    First and last measures are skipped: pickups and final bars are legitimately short.
    """
    bad = total = 0
    for path in paths:
        for part in converter.parse(str(path)).parts:
            measures = list(part.getElementsByClass(stream.Measure))
            for m in measures[1:-1]:
                ts = m.getContextByClass("TimeSignature")
                if ts is None:
                    continue
                total += 1
                bar = _frac(ts.barDuration.quarterLength)
                voices = [v for v in (list(m.voices) or [m]) if v.notesAndRests]
                if any(_frac(v.highestTime) != bar for v in voices):
                    bad += 1
    return bad, total


# --- Whole-piece comparison, for ground truth that has no measures (MIDI) ---------------------

Event = tuple[Fraction, int, Fraction]  # absolute onset (quarters), MIDI pitch, duration


def musicxml_events(paths: list[Path], skip_parts: set[int] = frozenset()) -> list[Event]:
    """All notes of all parts with ties merged, as absolute (onset, pitch, duration)."""
    events: list[Event] = []
    start = Fraction(0)
    for path in paths:
        score = converter.parse(str(path)).stripTies()
        for i, part in enumerate(score.parts):
            if i in skip_parts:
                continue
            for n in part.flatten().notes:
                pitches = n.pitches if isinstance(n, chord.Chord) else [n.pitch]
                for p in pitches:
                    events.append(
                        (start + _frac(n.offset), p.midi, _frac(n.duration.quarterLength))
                    )
        start += _frac(score.highestTime)
    return sorted(events)


def midi_events(path: Path) -> list[Event]:
    import mido

    mf = mido.MidiFile(str(path))
    events: list[Event] = []
    for track in mf.tracks:
        now, sounding = 0, defaultdict(list)
        for msg in track:
            now += msg.time
            if msg.type == "note_on" and msg.velocity > 0:
                sounding[(msg.channel, msg.note)].append(now)
            elif msg.type in ("note_off", "note_on") and sounding[(msg.channel, msg.note)]:
                began = sounding[(msg.channel, msg.note)].pop(0)
                q = mf.ticks_per_beat
                events.append((Fraction(began, q), msg.note, Fraction(now - began, q)))
    return sorted(events)


def _lcs_len(a: list, b: list) -> int:
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b):
            cur.append(prev[j] + 1 if x == y else max(prev[j + 1], cur[j]))
        prev = cur
    return prev[-1]


def compare_events(gt: list[Event], out: list[Event]) -> dict:
    """Exact (onset, pitch) matching plus a drift-tolerant pitch-sequence alignment."""
    out_by_key = Counter((o, p) for o, p, _ in out)
    gt_by_key = Counter((o, p) for o, p, _ in gt)
    matched = sum((gt_by_key & out_by_key).values())
    durations = defaultdict(list)
    for o, p, d in out:
        durations[(o, p)].append(d)
    dur_ok = sum(1 for o, p, d in gt if d in durations.get((o, p), ()))
    return {
        "gt_notes": len(gt),
        "out_notes": len(out),
        "onset_pitch": _f1(matched, len(gt), len(out)),
        # Same pitches in the same order, even if one misread rhythm shifts later onsets.
        "pitch_sequence": _f1(
            _lcs_len([p for _, p, _ in gt], [p for _, p, _ in out]), len(gt), len(out)
        ),
        "duration_acc": round(min(dur_ok, matched) / matched, 4) if matched else 0.0,
    }


def _pair(gt: list[NoteRec], out: list[NoteRec]) -> list[tuple[NoteRec, NoteRec]]:
    """Pair notes with equal (offset, pitch); prefer pairs whose durations also agree."""
    by_key: dict[tuple, list[NoteRec]] = defaultdict(list)
    for o in out:
        by_key[(o.offset, o.midi)].append(o)
    pairs = []
    leftovers = []
    for g in gt:
        cands = by_key.get((g.offset, g.midi))
        if not cands:
            continue
        same = next((o for o in cands if o.duration == g.duration), None)
        if same is not None:
            cands.remove(same)
            pairs.append((g, same))
        else:
            leftovers.append(g)
    for g in leftovers:
        cands = by_key.get((g.offset, g.midi))
        if cands:
            pairs.append((g, cands.pop()))
    return pairs


def _f1(matched: int, n_gt: int, n_out: int) -> dict:
    p = matched / n_out if n_out else 0.0
    r = matched / n_gt if n_gt else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(f, 4)}


def compare(gt: list[Staff], out: list[Staff]) -> dict:
    n_gt = n_out = 0
    pitch_only_matched = 0
    lyrics_gt = lyrics_found = 0
    pairs: list[tuple[int, NoteRec, NoteRec]] = []
    for si, g_staff in enumerate(gt):
        o_staff = out[si] if si < len(out) else Staff(name="")
        for mi, g_notes in enumerate(g_staff.measures):
            o_notes = o_staff.measures[mi] if mi < len(o_staff.measures) else []
            pitch_only_matched += sum(
                (Counter(n.midi for n in g_notes) & Counter(n.midi for n in o_notes)).values()
            )
            pairs.extend((si, g, o) for g, o in _pair(g_notes, o_notes))
            n_gt += len(g_notes)
            # Lyrics count by position, not voice: engines often hang a shared staff's lyric
            # line on the lower voice, and reassigning it is the pipeline's job, not OCR's.
            g_lyr = {(n.offset, n.lyric) for n in g_notes if n.lyric}
            o_lyr = {(n.offset, n.lyric) for n in o_notes if n.lyric}
            lyrics_gt += len(g_lyr)
            lyrics_found += len(g_lyr & o_lyr)
        n_out += sum(len(m) for m in o_staff.measures)
    for o_staff in out[len(gt) :]:
        n_out += sum(len(m) for m in o_staff.measures)

    # Map each output (staff, voice) to the GT voice it most often agrees with.
    votes: dict[tuple, Counter] = defaultdict(Counter)
    for si, g, o in pairs:
        votes[(si, o.voice)][(si, g.voice)] += 1
    voice_correct = sum(c.most_common(1)[0][1] for c in votes.values())

    return {
        "gt_notes": n_gt,
        "out_notes": n_out,
        "onset_pitch": _f1(len(pairs), n_gt, n_out),
        "pitch_only": _f1(pitch_only_matched, n_gt, n_out),
        "duration_acc": round(sum(g.duration == o.duration for _, g, o in pairs) / len(pairs), 4)
        if pairs
        else 0.0,
        "voice_acc": round(voice_correct / len(pairs), 4) if pairs else 0.0,
        "lyric_acc": round(lyrics_found / lyrics_gt, 4) if lyrics_gt else None,
        "staves": {"gt": len(gt), "out": len(out)},
        "measures": {
            "gt": max((len(s.measures) for s in gt), default=0),
            "out": max((len(s.measures) for s in out), default=0),
        },
        "voices_per_staff": {
            "gt": [len({n.voice for m in s.measures for n in m}) for s in gt],
            "out": [len({n.voice for m in s.measures for n in m}) for s in out],
        },
        "staff_names": {"gt": [s.name for s in gt], "out": [s.name for s in out]},
    }
