"""Run the OMR backend over a corpus of PDFs and record outputs, warnings, runtime and memory.

The eval goes through the same AudiverisBackend the pipeline uses, so it measures what ships.
Every engine call runs in a systemd user scope with a hard memory cap, so a runaway engine is
killed on its own instead of exhausting WSL memory.

Layout written to <out>/<engine>/<score>/:
  *.mxl, *.omr                 Audiveris export and book
  <score>.corrected.musicxml   backend output after all repairs (what we score)
  audiveris.log                engine stdout/stderr
  run.json                     exit code, wall time, peak RSS, pages, warnings

Usage: uv run --group eval python eval/run_engines.py [--corpus DIR] [--split dev]
                                                      [--constant KEY=VALUE] [--out DIR] [--mem 2G]
                                                      [--match GLOB] [--timeout SECONDS]
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import pymupdf

from shasheetreader.omr.audiveris import DEFAULT_CONSTANTS, AudiverisBackend
from shasheetreader.omr.audiveris_collation import CollationError
from shasheetreader.omr.audiveris_postprocess import postprocess
from shasheetreader.omr.base import OmrError

ROOT = Path(__file__).resolve().parent.parent


def run_audiveris(pdf: Path, out: Path, mem: str, constants: list[str], timeout_s: float) -> dict:
    timing = out / "time.txt"
    prefix = [
        "systemd-run", "--user", "--scope", "--quiet",
        "-p", f"MemoryMax={mem}", "-p", "MemorySwapMax=0",
        "/usr/bin/time", "-f", "%e %M", "-o", str(timing),
    ]  # fmt: skip
    settings = dict(DEFAULT_CONSTANTS) | dict(c.split("=", 1) for c in constants)
    backend = AudiverisBackend(constants=settings, command_prefix=prefix, timeout_s=timeout_s)
    start = time.monotonic()
    res: dict = {"constants": [f"{k}={v}" for k, v in settings.items()]}
    try:
        result = backend.recognize(pdf, out)
        res.update(exit=0, warnings=len(result.warnings), needs_report=result.needs_report,
                   collation="; ".join(f"{w.kind.value}: {w.message}" for w in result.warnings
                                       if w.kind.value != "engine_warning"))  # fmt: skip
    except OmrError as exc:
        res.update(exit=1, error=f"{type(exc).__name__}: {exc.detail}")
    res["wall_s"] = round(time.monotonic() - start, 1)
    res["peak_mb"] = None
    if timing.exists():
        fields = timing.read_text().split()
        if fields and fields[-1].isdigit():
            res["peak_mb"] = int(fields[-1]) // 1024
    return res


def run_postprocess(mxls: list[Path] | Path, omr: Path, dest: Path) -> str:
    try:
        r = postprocess(mxls, omr, dest)
    except CollationError as exc:
        return f"failed: {exc}"
    ts = [f"m{f.measure} {f.old}->{f.new}" for f in r.time_signature_fixes]
    return (
        f"ok ({r.raw_parts}->{r.parts} parts, octave staves {r.octave_staves}, "
        f"{r.notes_lowered} notes lowered, time sigs {ts}, {r.rhythm_notes_fixed} rhythm fixes, "
        f"{r.measures_padded} measures padded, {r.notes_trimmed} trimmed)"
    )


def scored_outputs(piece_dir: Path) -> list[Path]:
    """The MusicXML to score for a piece: backend output, else older runs' re-collated output,
    else the raw engine export."""
    for pattern in ("*.corrected.musicxml", "*.collated.musicxml"):
        if found := sorted(piece_dir.glob(pattern)):
            return found
    return sorted(p for p in piece_dir.glob("*") if p.suffix in (".mxl", ".musicxml"))


def split_of(pdf: Path | str) -> str | None:
    """Corpus split ('dev', 'test', 'out_of_scope') from a split.json beside the piece folders."""
    piece = Path(pdf).parent
    split_file = piece.parent / "split.json"
    if not split_file.exists() or not piece.name.isdigit():
        return None
    split = json.loads(split_file.read_text())
    return next((k for k in ("dev", "test", "out_of_scope") if int(piece.name) in split[k]), None)


def ground_truth_for(pdf: Path) -> Path | None:
    """MusicXML next to the PDF, else LilyPond's MIDI.

    MIDI is skipped when the .ly unfolds repeats, because the PDF writes them only once.
    """
    xml = pdf.with_suffix(".musicxml")
    if xml.exists():
        return xml
    mid, ly = pdf.with_suffix(".mid"), pdf.with_suffix(".ly")
    if mid.exists() and not (ly.exists() and "unfoldRepeats" in ly.read_text(errors="replace")):
        return mid
    return None


# oemer 0.1.8 was evaluated and dropped (see RESULTS.md); add new candidate engines here.
ENGINES = {"audiveris": run_audiveris}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--corpus", type=Path, default=ROOT / "eval/corpus")
    ap.add_argument("--engines", nargs="+", choices=list(ENGINES), default=list(ENGINES))
    ap.add_argument("--out", type=Path, default=ROOT / "eval/runs" / time.strftime("%Y%m%d-%H%M%S"))
    ap.add_argument("--mem", default="2G", help="per-process memory cap (systemd MemoryMax)")
    ap.add_argument("--constant", action="append", default=[], metavar="KEY=VALUE",
                    help="extra Audiveris -constant (repeatable)")  # fmt: skip
    ap.add_argument("--split", choices=["dev", "test", "out_of_scope"],
                    help="only PDFs in this corpus split")  # fmt: skip
    ap.add_argument("--match", action="append", default=[], metavar="GLOB",
                    help="only PDFs whose path in the corpus matches (repeatable)")  # fmt: skip
    ap.add_argument("--timeout", type=float, default=3600, help="seconds per PDF, all batches")
    args = ap.parse_args()
    # Engines run with cwd set to their output folder, so every path must be absolute.
    corpus, run_dir = args.corpus.resolve(), args.out.resolve()

    pdfs = sorted(
        p
        for p in corpus.rglob("*.pdf")
        if (not args.split or split_of(p) == args.split)
        and (not args.match or any(p.relative_to(corpus).match(g) for g in args.match))
    )
    print(f"{len(pdfs)} PDFs -> {run_dir}")
    failures = 0
    for engine in args.engines:
        for pdf in pdfs:
            # Mutopia files are all named score.pdf, so name runs by corpus path.
            name = "-".join(pdf.relative_to(corpus).with_suffix("").parts[-3:])
            out = run_dir / engine / name
            out.mkdir(parents=True, exist_ok=True)
            res = ENGINES[engine](pdf, out, args.mem, args.constant, args.timeout)
            gt = ground_truth_for(pdf)
            res.update(pdf=str(pdf), ground_truth=str(gt) if gt else None,
                       pages=pymupdf.open(pdf).page_count)  # fmt: skip
            (out / "run.json").write_text(json.dumps(res, indent=2))
            failures += res["exit"] != 0
            print(f"{engine:9} {name:32} exit={res['exit']} {res['wall_s']}s {res['peak_mb']}MB")
    if failures:
        raise SystemExit(f"{failures} engine run(s) failed; see log.txt in each output folder")


if __name__ == "__main__":
    main()
