"""Locate where an OMR output starts drifting in time against MIDI ground truth.

For every output note, the nearest ground-truth note of the same pitch (within a window) gives a
time offset. The median offset per output measure shows where time is lost or gained, and
measures whose voices don't fill the time signature are listed with their contents.

Usage: uv run --group eval python eval/diagnose.py <run-dir>/audiveris/<piece> [--window 6]
"""

from __future__ import annotations

import argparse
import json
from bisect import bisect_left
from collections import defaultdict
from fractions import Fraction
from pathlib import Path
from statistics import median

from music21 import converter, stream
from mxl_notes import _frac, midi_events
from run_engines import scored_outputs


def describe(n) -> str:
    name = "r" if n.isRest else ("ch" if n.isChord else n.pitch.nameWithOctave)
    dots = "." * n.duration.dots
    tup = "t" if n.duration.tuplets else ""
    return f"{name}:{n.duration.quarterLength}{dots}{tup}"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("piece", type=Path)
    ap.add_argument("--window", type=float, default=6.0, help="match window in quarter notes")
    args = ap.parse_args()

    run = json.loads((args.piece / "run.json").read_text())
    gt = midi_events(Path(run["ground_truth"]))
    by_pitch: dict[int, list[Fraction]] = defaultdict(list)
    for onset, pitch, _ in gt:
        by_pitch[pitch].append(onset)

    out = scored_outputs(args.piece)[0]
    score = converter.parse(str(out)).stripTies()
    drift: dict[int, list[Fraction]] = defaultdict(list)  # measure number -> offsets
    for part in score.parts:
        for m in part.getElementsByClass(stream.Measure):
            for n in m.recurse().notes:
                onset = _frac(n.getOffsetInHierarchy(score))
                for p in n.pitches:
                    cands = by_pitch.get(p.midi, [])
                    i = bisect_left(cands, onset)
                    near = [
                        c for c in cands[max(0, i - 2) : i + 2] if abs(c - onset) <= args.window
                    ]
                    if near:
                        drift[m.number].append(onset - min(near, key=lambda c: abs(c - onset)))

    print(f"{args.piece.name}: median offset (output - truth, quarters) per measure")
    prev = None
    for number in sorted(drift):
        d = median(drift[number])
        mark = "" if prev is None or d == prev else f"   <-- changed by {float(d - prev):+g}"
        print(f"  m{number:<4} {float(d):+7.2f}{mark}")
        prev = d

    print("\nincomplete measures (voice length vs time signature):")
    for pi, part in enumerate(score.parts):
        measures = list(part.getElementsByClass(stream.Measure))
        for m in measures[1:-1]:
            ts = m.getContextByClass("TimeSignature")
            if ts is None:
                continue
            bar = _frac(ts.barDuration.quarterLength)
            for v in list(m.voices) or [m]:
                if v.notesAndRests and _frac(v.highestTime) != bar:
                    items = " ".join(describe(n) for n in v.notesAndRests)
                    vid = getattr(v, "id", "-")
                    print(f"  part{pi} m{m.number} v{vid}: {float(v.highestTime)} vs {float(bar)}"
                          f"  [{items}]")  # fmt: skip


if __name__ == "__main__":
    main()
