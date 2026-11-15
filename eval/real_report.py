"""Smoke-test report for real PDFs without ground truth: OMR plus the whole musical core.

For each piece: did recognition survive, how long did it take, what singers came out, how many
notes each got, and what the user would be warned about. Without ground truth this cannot say
"correct", but it does say "would a choir member get usable files", and flags results that look
wrong on their face (no singers, a singer with almost no notes, too many lines).

Usage: uv run --group eval python eval/real_report.py eval/runs/<run-id>
"""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from scan_report import describe

from shasheetreader.pipeline import convert_musicxml


def suspicious(voices: list[tuple[str, int]], pages: int) -> list[str]:
    flags = []
    if not voices:
        flags.append("no singers")
    if len(voices) > 8:
        flags.append(f"{len(voices)} lines (more than SSAATTBB)")
    biggest = max((n for _, n in voices), default=0)
    thin = [name for name, n in voices if n < 0.2 * biggest]
    if thin:
        flags.append(f"almost empty: {', '.join(thin)}")
    if voices and pages and biggest / pages < 15:
        flags.append(f"few notes per page ({biggest / pages:.0f} for the busiest singer)")
    return flags


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    args = ap.parse_args()

    summary = []
    for piece in sorted((args.run / "audiveris").iterdir()):
        if not (piece / "run.json").exists():
            continue
        omr = describe(piece)
        run = json.loads((piece / "run.json").read_text())
        xml = next(piece.glob("*.corrected.musicxml"), None)
        print(f"\n## {piece.name}  ({omr.get('pages')} pages, {omr.get('scanned_pages')} scanned, "
              f"{omr.get('s_per_page')} s/page, {omr.get('peak_mb')} MB)")  # fmt: skip
        if run.get("exit") != 0 or xml is None:
            print(f"   OMR FAILED: {run.get('error', 'no MusicXML')}")
            summary.append((piece.name, "omr failed", []))
            continue
        try:
            with tempfile.TemporaryDirectory() as tmp:
                result = convert_musicxml(xml, Path(tmp))
        except Exception as exc:  # noqa: BLE001 - a smoke test reports every failure
            print(f"   PIPELINE FAILED: {type(exc).__name__}: {exc}")
            summary.append((piece.name, "pipeline failed", []))
            continue
        score = result.score
        parts = ", ".join(f"{p.name or '?'}={p.kind}" for p in score.parts)
        print(f"   parts: {parts}")
        voices = [(e.voice.name, e.notes) for e in result.exports]
        print("   singers: " + (", ".join(f"{n} ({c})" for n, c in voices) or "none"))
        tempo = f"{result.tempo_bpm:g} ({score.tempo_source})"
        print(f"   tempo {tempo}, {len(score.measures)} measures,"
              f" bad measures {omr.get('bad_measures')}")  # fmt: skip
        for w in result.warnings[:6]:
            print(f"   warning: {w[:150]}")
        flags = suspicious(voices, omr.get("pages") or 0)
        for f in flags:
            print(f"   SUSPICIOUS: {f}")
        if result.needs_report:
            print("   -> would auto-report to the developer")
        summary.append((piece.name, "ok" if not flags else "suspicious", voices))

    print("\n## Summary")
    for name, status, voices in summary:
        print(f"  {name:36} {status:16} {len(voices)} singers")


if __name__ == "__main__":
    main()
