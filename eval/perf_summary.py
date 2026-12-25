"""Summarize OMR time and memory for one or more eval runs, as a Markdown table row.

Paste the output into the Performance table in README.md after each evaluation run.

Usage: uv run --group eval python eval/perf_summary.py eval/runs/<run-id> [more runs ...]
"""

from __future__ import annotations

import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

from shasheetreader.omr.audiveris_collation import CollationError
from shasheetreader.omr.audiveris_postprocess import movement_files, postprocess


def main() -> None:
    runs = [Path(a) for a in sys.argv[1:]]
    rows, post = [], []
    settings = set()
    for run in runs:
        for f in sorted(run.glob("audiveris/*/run.json")):
            r = json.loads(f.read_text())
            rows.append((r["wall_s"], r["pages"], r["peak_mb"]))  # None: not recorded
            settings.update(c for c in r.get("constants", []) if "Language" not in c)
            mxls, omr = movement_files(f.parent), next(f.parent.glob("*.omr"), None)
            if mxls and omr:
                with tempfile.TemporaryDirectory() as tmp:
                    t = time.perf_counter()
                    try:
                        postprocess(mxls, omr, Path(tmp) / "out.musicxml")
                    except CollationError:
                        continue  # the pipeline falls back to raw output; no repair time to count
                    post.append(time.perf_counter() - t)
    if not rows:
        sys.exit("no run.json files found")
    per_page = [w / p for w, p, _ in rows]
    peaks = [m for _, _, m in rows if m is not None]
    one_page = [w for w, p, _ in rows if p == 1]
    cells = [
        time.strftime("%Y-%m-%d"),
        ", ".join(r.name for r in runs),
        "; ".join(sorted(s.rsplit(".", 1)[-1] for s in settings)) or "defaults",
        f"{len(rows)} / {sum(p for _, p, _ in rows)}",
        f"{sum(w for w, _, _ in rows) / sum(p for _, p, _ in rows):.1f}",
        f"{min(per_page):.1f}–{max(per_page):.1f}",
        f"{statistics.median(one_page):.1f}" if one_page else "–",
        f"{statistics.median(peaks):.0f} / {max(peaks)}" if peaks else "–",
        f"{statistics.median(post):.2f}" if post else "–",
    ]
    print("| " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main()
