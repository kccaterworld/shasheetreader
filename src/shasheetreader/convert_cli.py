"""Command line: choral PDF, score video or recognized MusicXML -> rehearsal MIDI files.

Usage:
    shasheetreader score.pdf --out out/              # full pipeline, performed order
    shasheetreader score.mp4 --out out/              # the pages a score video shows
    shasheetreader score.musicxml --out out/         # skip OMR
    shasheetreader score.pdf --out out/ --written --tempo 84
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from shasheetreader.omr.audiveris import AudiverisBackend
from shasheetreader.omr.base import OmrError
from shasheetreader.pipeline import (
    Order,
    convert_musicxml,
    convert_pdf,
    convert_video,
    title_from_filename,
)
from shasheetreader.video.frames import VideoError, is_video


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="shasheetreader", description=__doc__.splitlines()[0])
    ap.add_argument("input", type=Path, help="a PDF, a video of a score, or MusicXML")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--written", action="store_true", help="written order: repeats not expanded")
    ap.add_argument("--tempo", type=float, help="BPM; default is the detected tempo")
    ap.add_argument("--timeout", type=float, default=900, help="OMR time limit in seconds")
    args = ap.parse_args(argv)

    order = Order.WRITTEN if args.written else Order.PERFORMED
    backend = AudiverisBackend(timeout_s=args.timeout)
    try:
        if args.input.suffix.lower() == ".pdf":
            result = convert_pdf(args.input, args.out, backend, order=order, tempo_bpm=args.tempo)
        elif is_video(args.input):
            result = convert_video(args.input, args.out, backend, order=order,
                                   tempo_bpm=args.tempo)  # fmt: skip
        else:
            result = convert_musicxml(
                args.input,
                args.out,
                order=order,
                tempo_bpm=args.tempo,
                fallback_title=title_from_filename(args.input.name),
            )
    except (OmrError, VideoError) as exc:
        print(f"error: {exc.user_message}\n  detail: {exc.detail}", file=sys.stderr)
        return 1

    score = result.score
    print(f"{score.title or args.input.stem}  ({score.composer or 'composer unknown'})")
    tempo_from = "set" if args.tempo else score.tempo_source
    print(f"  {len(score.measures)} measures, {result.order} order, "
          f"{result.tempo_bpm:g} BPM ({tempo_from})")  # fmt: skip
    vocal = ", ".join(p.name or p.part_id for p in score.vocal_parts())
    others = [p.name or p.part_id for p in score.parts if p not in score.vocal_parts()]
    print(f"  singers from: {vocal}" + (f"; left out: {', '.join(others)}" if others else ""))
    for e in result.exports:
        print(f"  {e.voice.name:14} {e.notes:4} notes  {e.isolated.name}")
    if result.zip_path:
        print(f"  all files: {result.zip_path}")
    for w in result.warnings:
        print(f"  warning: {w}")
    if result.needs_report:
        print("  (this result would be sent to the developer as an error report)")
    return 0 if result.exports else 1


if __name__ == "__main__":
    sys.exit(main())
