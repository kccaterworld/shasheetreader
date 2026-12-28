"""Score each singer's line against a MusicXML ground truth, and show where it goes wrong.

`score_runs.py` compares staves by position, which a percussion staff or a part read twice
throws off, and `e2e_midi.py` pools every note. This answers what a singer would ask: is my
line right, are my words right, and which bars are wrong?

Both the ground truth and the reading go through the app's own analysis in written order. Each
line the app sings is matched to the ground-truth part it shares most notes with (a divisi
pair both go to one part), and per part it reports:

- notes: onset+pitch F1 against the part's notes;
- in order: pitch-sequence F1, so that one early slip in rhythm costs only the notes it got
  wrong rather than every note after it;
- words: the share of the part's sung syllables found on a note at the same onset and pitch;
- the bars where fewer than half of all parts' notes are found.

Usage: uv run --group eval python eval/singer_report.py eval/runs/<run> [--piece NAME]
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from fractions import Fraction
from pathlib import Path

from mxl_notes import _lcs_len, _norm_lyric

from shasheetreader.core.model import Score
from shasheetreader.pipeline import analyze

Note = tuple[Fraction, int, str | None]  # onset, MIDI pitch, syllable


def _attacks(score: Score, events) -> list[Note]:
    """Notes as attacked: a tied continuation is not a new note."""
    return sorted(
        (
            (e.onset, e.pitch.midi, _norm_lyric(e.lyric))
            for e in events
            if e.is_sounding and e.pitch is not None and not e.tied_from_previous
        ),
        key=lambda n: n[:2],
    )


def truth_parts(score: Score) -> dict[str, list[Note]]:
    """Each ground-truth part with pitched notes, by name (numbered when names repeat)."""
    out: dict[str, list[Note]] = {}
    for part in score.parts:
        notes = _attacks(score, [e for e in score.events if e.part_id == part.part_id])
        if notes:
            name = part.name or part.part_id
            out[name if name not in out else f"{name} ({part.part_id})"] = notes
    return out


def sung_lines(score: Score) -> dict[str, list[Note]]:
    by_voice = defaultdict(list)
    for e in score.events:
        by_voice[e.voice_id].append(e)
    return {v.name: _attacks(score, by_voice[v.voice_id]) for v in score.voices}


def _f1(matched: int, n_truth: int, n_out: int) -> float:
    return 2 * matched / (n_truth + n_out) if n_truth + n_out else 0.0


def compare(truth: dict[str, list[Note]], lines: dict[str, list[Note]]) -> list[dict]:
    keys = {name: {(o, p) for o, p, _ in notes} for name, notes in truth.items()}
    assigned: dict[str, list[str]] = defaultdict(list)
    for line, notes in lines.items():
        mine = {(o, p) for o, p, _ in notes}
        best = max(keys, key=lambda name: len(mine & keys[name]), default=None)
        if best is not None and mine & keys[best]:
            assigned[best].append(line)
    rows = []
    for name, notes in truth.items():
        ours = sorted({n for line in assigned[name] for n in lines[line]}, key=lambda n: n[:2])
        heard = {(o, p) for o, p, _ in ours}
        words = {(o, p): w for o, p, w in ours if w}
        matched = len(keys[name] & heard)
        sung = [(o, p, w) for o, p, w in notes if w]
        rows.append(
            {
                "part": name,
                "lines": assigned[name],
                "notes": round(_f1(matched, len(keys[name]), len(heard)), 3),
                "in_order": round(
                    _f1(
                        _lcs_len([p for _, p, _ in notes], [p for _, p, _ in ours]),
                        len(notes),
                        len(ours),
                    ),
                    3,
                ),  # fmt: skip
                "words": round(sum(words.get((o, p)) == w for o, p, w in sung) / len(sung), 3)
                if sung
                else None,
                "truth_notes": len(notes),
                "our_notes": len(ours),
            }
        )
    return rows


def bad_bars(truth_score: Score, ours: Score) -> list[tuple[int, int]]:
    """Runs of ground-truth bars (numbered from 1) where under half the notes are found."""
    heard = {(e.onset, e.pitch.midi) for e in ours.events if e.is_sounding and e.pitch}
    found, total = defaultdict(int), defaultdict(int)
    for e in truth_score.events:
        if e.is_sounding and e.pitch is not None and not e.tied_from_previous:
            total[e.measure] += 1
            found[e.measure] += (e.onset, e.pitch.midi) in heard
    order = [m.number for m in truth_score.measures] if truth_score.measures else sorted(total)
    bad = [i for i, m in enumerate(order, 1) if total[m] and found[m] / total[m] < 0.5]
    runs: list[tuple[int, int]] = []
    for i in bad:
        if runs and runs[-1][1] == i - 1:
            runs[-1] = (runs[-1][0], i)
        else:
            runs.append((i, i))
    return runs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--piece", action="append", default=[])
    args = ap.parse_args()
    for piece in sorted((args.run / "audiveris").iterdir()):
        if args.piece and piece.name not in args.piece:
            continue
        info = json.loads((piece / "run.json").read_text())
        truth, xml = info.get("ground_truth"), piece / "score.corrected.musicxml"
        if not truth or not truth.endswith(".musicxml") or not xml.exists():
            continue
        gt, ours = analyze(Path(truth)).score, analyze(xml).score
        bars = (len(ours.measures), len(gt.measures))
        print(f"\n{piece.name}: {bars[0]} of {bars[1]} bars read")
        print(f"  {'part':16} {'notes':>6} {'in order':>9} {'words':>6}  lines")
        for r in compare(truth_parts(gt), sung_lines(ours)):
            words = "-" if r["words"] is None else f"{r['words']:.2f}"
            print(f"  {r['part'][:16]:16} {r['notes']:6.2f} {r['in_order']:9.2f} {words:>6}  "
                  f"{', '.join(r['lines']) or '(none)'}")  # fmt: skip
        runs = bad_bars(gt, ours)
        shown = ", ".join(f"{a}" if a == b else f"{a}-{b}" for a, b in runs)
        print(f"  bars with under half the notes: {shown or 'none'}")


if __name__ == "__main__":
    main()
