"""Score an eval run against ground-truth MusicXML and write metrics.json + report.md.

Usage: uv run --group eval python eval/score_runs.py eval/runs/<run-id>
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import mean

from mxl_notes import compare, compare_events, extract_staves, midi_events, musicxml_events
from run_engines import split_of

COLUMNS = [
    "onset_pitch_f1", "pitch_only_f1", "pitch_seq_f1", "duration_acc", "voice_acc", "lyric_acc",
]  # fmt: skip


def score_one(run_dir: Path) -> dict:
    run = json.loads((run_dir / "run.json").read_text())
    # Score our re-collated Audiveris output when present; it is what the pipeline will consume.
    outputs = sorted(run_dir.glob("*.collated.musicxml")) or sorted(
        p for p in run_dir.glob("*") if p.suffix in (".mxl", ".musicxml")
    )
    row = {"score": run_dir.name, **{k: run[k] for k in ("exit", "wall_s", "peak_mb", "pages")}}
    row["warnings"] = run.get("warnings")
    row["collation"] = run.get("collation")
    row["pdf"] = run.get("pdf", "")
    if not outputs:
        row["error"] = "no MusicXML output"
        return row
    if not run["ground_truth"]:
        row["error"] = "no ground truth"
        return row
    gt = Path(run["ground_truth"])
    try:
        if gt.suffix == ".mid":
            return row | score_against_midi(gt, outputs)
        m = compare(extract_staves([gt]), extract_staves(outputs))
    except Exception as exc:  # noqa: BLE001 - engine output may be arbitrarily malformed
        row["error"] = f"parse failed: {exc}"
        return row
    row.update(
        onset_pitch_f1=m["onset_pitch"]["f1"],
        pitch_only_f1=m["pitch_only"]["f1"],
        duration_acc=m["duration_acc"],
        voice_acc=m["voice_acc"],
        lyric_acc=m["lyric_acc"],
        staves=f"{m['staves']['out']}/{m['staves']['gt']}",
        measures=f"{m['measures']['out']}/{m['measures']['gt']}",
        voices=f"{m['voices_per_staff']['out']} vs {m['voices_per_staff']['gt']}",
        names=m["staff_names"]["out"],
        detail=m,
    )
    return row


def score_against_midi(gt: Path, outputs: list[Path]) -> dict:
    """MIDI has no measures, voices or lyrics: compare whole-piece note events only."""
    m = compare_events(midi_events(gt), musicxml_events(outputs))
    staves = extract_staves(outputs)
    return {
        "onset_pitch_f1": m["onset_pitch"]["f1"],
        "pitch_seq_f1": m["pitch_sequence"]["f1"],
        "duration_acc": m["duration_acc"],
        "staves": str(len(staves)),
        "measures": str(max((len(s.measures) for s in staves), default=0)),
        "voices": str([len({n.voice for ms in s.measures for n in ms}) for s in staves]),
        "names": [s.name for s in staves],
        "detail": m,
    }


def _fmt(v) -> str:
    return "–" if v is None else f"{v:.3f}" if isinstance(v, float) else str(v)


def split_summary(results: dict[str, list[dict]]) -> list[str]:
    lines = ["", "## Target metric by split (mean onset+pitch F1; goal >= 0.85)", ""]
    lines += [
        "| engine | split | scored | onset_pitch_f1 | pitch_seq_f1 | worst |",
        "|---|---|---|---|---|---|",
    ]
    found = False
    for engine, rows in results.items():
        groups: dict[str, list[dict]] = {}
        for r in rows:
            s = split_of(r.get("pdf", ""))
            if s and r.get("onset_pitch_f1") is not None:
                groups.setdefault(s, []).append(r)
        for s, rs in sorted(groups.items()):
            found = True
            worst = min(rs, key=lambda r: r["onset_pitch_f1"])
            seq = [r["pitch_seq_f1"] for r in rs if r.get("pitch_seq_f1") is not None]
            worst_label = f"{worst['score']} {worst['onset_pitch_f1']:.3f}"
            cells = [engine, s, len(rs), mean(r["onset_pitch_f1"] for r in rs),
                     mean(seq) if seq else None, worst_label]  # fmt: skip
            lines.append("| " + " | ".join(_fmt(c) for c in cells) + " |")
    return lines if found else []


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    args = ap.parse_args()

    results: dict[str, list[dict]] = {}
    for engine_dir in sorted(p for p in args.run.iterdir() if p.is_dir()):
        results[engine_dir.name] = [
            score_one(d) for d in sorted(engine_dir.iterdir()) if (d / "run.json").exists()
        ]
    (args.run / "metrics.json").write_text(json.dumps(results, indent=2, default=str))

    lines = [f"# OMR evaluation: {args.run.name}", ""]
    lines += ["## Summary (mean over scored files)", ""]
    lines += ["| engine | scored | failed | " + " | ".join(COLUMNS) + " | mean s/page | peak MB |"]
    lines += ["|" + "---|" * (len(COLUMNS) + 5)]
    for engine, rows in results.items():
        ok = [r for r in rows if "error" not in r]
        means = [mean(v) if (v := [r[c] for r in ok if r.get(c) is not None]) else None
                 for c in COLUMNS]  # fmt: skip
        spp = mean(r["wall_s"] / r["pages"] for r in rows) if rows else None
        peak = max((r["peak_mb"] or 0 for r in rows), default=None)
        cells = [engine, len(ok), len(rows) - len(ok), *means, spp, peak]
        lines.append("| " + " | ".join(_fmt(c) for c in cells) + " |")
    lines += split_summary(results)
    for engine, rows in results.items():
        lines += ["", f"## {engine}", ""]
        lines += ["| score | exit | s | MB | " + " | ".join(COLUMNS)
                  + " | staves | measures | voices/staff | names | error |"]  # fmt: skip
        lines += ["|" + "---|" * (len(COLUMNS) + 10)]
        for r in rows:
            cells = [r["score"], r["exit"], r["wall_s"], r["peak_mb"],
                     *(r.get(c) for c in COLUMNS), r.get("staves"), r.get("measures"),
                     r.get("voices"), r.get("names"), r.get("error", "")]  # fmt: skip
            lines.append("| " + " | ".join(_fmt(c) for c in cells) + " |")
    (args.run / "report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
