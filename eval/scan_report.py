"""Describe what OMR found in PDFs that have no ground truth, such as real scans.

`score_runs.py` can only compare against known-correct MIDI or MusicXML. A scan has neither, so
this reports what can still be judged without it: did it survive, how long did it take, how much
structure came back, and how much of that structure is self-inconsistent (measures whose voices
do not fill the time signature are wrong whatever the right answer is).

Usage: uv run --group eval python eval/scan_report.py eval/runs/<run-id>
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pymupdf
from mxl_notes import extract_staves, incomplete_measures
from run_engines import scored_outputs

from shasheetreader.omr.audiveris import inspect_pdf


def describe(piece_dir: Path) -> dict:
    run = json.loads((piece_dir / "run.json").read_text())
    pdf = Path(run["pdf"])
    row = {
        "piece": piece_dir.name,
        "pages": run.get("pages"),
        "exit": run.get("exit"),
        "s_per_page": round(run["wall_s"] / max(run.get("pages") or 1, 1), 1),
        "peak_mb": run.get("peak_mb"),
        "warnings": run.get("collation") or "",
    }
    if pdf.exists():
        info = inspect_pdf(pdf)
        row["scanned_pages"] = f"{len(info.scanned_pages)}/{info.pages}"
        row["pdf_mb"] = round(pdf.stat().st_size / 1e6, 1)
    outputs = scored_outputs(piece_dir)
    if run.get("exit") != 0 or not outputs:
        row["error"] = run.get("error", "no MusicXML output")
        return row
    try:
        staves = extract_staves(outputs)
        bad, total = incomplete_measures(outputs)
    except Exception as exc:  # noqa: BLE001 - engine output may be arbitrarily malformed
        row["error"] = f"parse failed: {exc}"
        return row
    notes = sum(len(measure) for staff in staves for measure in staff.measures)
    row.update(
        staves=len(staves),
        measures=max((len(s.measures) for s in staves), default=0),
        notes=notes,
        bad_measures=f"{bad}/{total}" if total else "0/0",
        bad_share=round(bad / total, 3) if total else 0.0,
        names="; ".join(s.name or "?" for s in staves)[:60],
    )
    return row


def expected_staves(pdf: Path) -> int | None:
    """A rough sanity figure: a choral page usually shows 2–8 staves per system."""
    try:
        return pymupdf.open(pdf).page_count
    except Exception:  # noqa: BLE001
        return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--engine", default="audiveris")
    args = ap.parse_args()

    rows = [
        describe(d) for d in sorted((args.run / args.engine).iterdir()) if (d / "run.json").exists()
    ]
    if not rows:
        raise SystemExit(f"no runs under {args.run / args.engine}")

    columns = ["piece", "pages", "scanned_pages", "s_per_page", "peak_mb", "staves", "measures",
               "notes", "bad_measures", "error"]  # fmt: skip
    print("| " + " | ".join(columns) + " |")
    print("|" + "---|" * len(columns))
    for row in rows:
        print("| " + " | ".join(str(row.get(c, "")) for c in columns) + " |")

    ok = [r for r in rows if "error" not in r]
    print(f"\n{len(ok)}/{len(rows)} produced MusicXML")
    if ok:
        shares = [r["bad_share"] for r in ok]
        print(f"incomplete measures: {sum(shares) / len(shares):.1%} on average, "
              f"worst {max(shares):.1%}")  # fmt: skip
        print(f"staves found per piece: {sorted(r['staves'] for r in ok)}")
    print("\nwarnings per piece:")
    for row in rows:
        if row.get("warnings"):
            print(f"  {row['piece']}: {row['warnings'][:160]}")


if __name__ == "__main__":
    main()
