"""Command line: run the OMR stage on a PDF and print what it found.

Usage: shasheetreader-omr score.pdf --out workdir/
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from shasheetreader.omr.audiveris import AudiverisBackend
from shasheetreader.omr.base import OmrError


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Recognize a choral PDF into corrected MusicXML.")
    ap.add_argument("pdf", type=Path)
    ap.add_argument("--out", type=Path, required=True, help="working folder for engine output")
    ap.add_argument("--timeout", type=float, default=900, help="seconds before giving up")
    ap.add_argument("--json", action="store_true", help="print a machine-readable summary")
    args = ap.parse_args(argv)

    try:
        result = AudiverisBackend(timeout_s=args.timeout).recognize(args.pdf, args.out)
    except OmrError as exc:
        print(f"error: {exc.user_message}\n  detail: {exc.detail}", file=sys.stderr)
        if exc.log:
            print(f"  log: {exc.log}", file=sys.stderr)
        return 1

    if args.json:
        summary = {
            "musicxml": str(result.musicxml),
            "pages": result.pages,
            "seconds": round(result.seconds, 1),
            "needs_report": result.needs_report,
            "warnings": [
                {"kind": w.kind.value, "message": w.message, "page": w.page}
                for w in result.warnings
            ],
        }
        print(json.dumps(summary, indent=2))
        return 0
    per_page = result.seconds / result.pages
    print(
        f"{result.musicxml}  ({result.pages} pages, {result.seconds:.0f} s, {per_page:.0f} s/page)"
    )
    for w in result.warnings:
        flag = "report" if w.reportable else "      "
        print(f"  [{flag}] {w.kind.value}: {w.message}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
