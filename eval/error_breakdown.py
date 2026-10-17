"""Classify the notes an eval run gets wrong, summed over a corpus split.

For every ground-truth note without an exact (onset, pitch) match in the output:
  pitch    - some output note starts at the same onset (wrong pitch read)
  timing   - an output note of the same pitch starts within one quarter note
  missing  - neither
Output notes without a match are counted the same way from the other side (extra).

Usage: uv run --group eval python eval/error_breakdown.py eval/runs/<run-id> [--split dev]
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from mxl_notes import midi_events, musicxml_events
from run_engines import split_of


def classify(ref, other) -> Counter:
    """Classify notes in ref that have no exact counterpart in other."""
    exact = Counter((o, p) for o, p, _ in other)
    onsets = {o for o, _, _ in other}
    by_pitch: dict[int, list] = {}
    for o, p, _ in other:
        by_pitch.setdefault(p, []).append(o)
    out = Counter()
    for o, p, _ in ref:
        if exact[(o, p)] > 0:
            exact[(o, p)] -= 1
            out["ok"] += 1
        elif o in onsets:
            out["pitch"] += 1
        elif any(abs(x - o) <= 1 for x in by_pitch.get(p, ())):
            out["timing"] += 1
        else:
            out["missing"] += 1
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--split", default="dev")
    args = ap.parse_args()

    total_gt, total_out = Counter(), Counter()
    per_piece = []
    for d in sorted((args.run / "audiveris").iterdir()):
        info = json.loads((d / "run.json").read_text())
        gt_path = info.get("ground_truth")
        if split_of(info["pdf"]) != args.split or not gt_path or not gt_path.endswith(".mid"):
            continue
        outs = sorted(d.glob("*.collated.musicxml"))
        if not outs:
            continue
        gt, out = midi_events(Path(gt_path)), musicxml_events(outs)
        g, o = classify(gt, out), classify(out, gt)
        total_gt += g
        total_out += o
        per_piece.append((d.name, g, o))

    n_gt = sum(total_gt.values())
    print(f"ground-truth notes: {n_gt}")
    for k in ("ok", "pitch", "timing", "missing"):
        print(f"  {k:8} {total_gt[k]:5}  {total_gt[k] / n_gt:6.1%}")
    n_out = sum(total_out.values())
    print(f"output notes: {n_out}  (unmatched: pitch {total_out['pitch']}, "
          f"timing {total_out['timing']}, extra {total_out['missing']})")  # fmt: skip
    print("\nworst pieces by unmatched ground-truth notes:")
    for name, g, _ in sorted(per_piece, key=lambda x: -(sum(x[1].values()) - x[1]["ok"]))[:8]:
        bad = sum(g.values()) - g["ok"]
        print(f"  {name:12} {bad:4} wrong: pitch {g['pitch']}, timing {g['timing']}, "
              f"missing {g['missing']}")  # fmt: skip


if __name__ == "__main__":
    main()
