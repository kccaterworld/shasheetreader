"""Show how far an eval run has got: finished pieces, the one in progress, and a time estimate.

A piece is finished when its folder has a run.json. The estimate is the remaining pages times
the seconds per page measured so far in this run.

Usage: uv run --group eval python eval/progress.py eval/runs/<run-id> --corpus eval/corpus/<name>
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import pymupdf


def _started(folder: Path) -> float:
    """When the engine began on this piece, from the minute stamp in Audiveris's log name.

    The folder's own timestamps move every time a file in it is written, so they cannot be used.
    """
    for log in folder.glob("*-????????T????.log"):
        stamp = log.stem.rsplit("-", 1)[-1]
        return time.mktime(time.strptime(stamp, "%Y%m%dT%H%M"))
    return time.time()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--corpus", type=Path, required=True, help="the corpus the run was started on")
    args = ap.parse_args()

    pdfs = sorted(args.corpus.rglob("*.pdf"))
    pages = {}
    for pdf in pdfs:  # the same naming run_engines.py uses for its output folders
        name = "-".join(pdf.relative_to(args.corpus).with_suffix("").parts[-3:])
        pages[name] = pymupdf.open(pdf).page_count
    done_pages = done_seconds = 0.0
    waiting = []
    for name, count in pages.items():
        folder = args.run / "audiveris" / name
        if (folder / "run.json").exists():
            r = json.loads((folder / "run.json").read_text())
            done_pages += count
            done_seconds += r["wall_s"]
            status = "ok" if r["exit"] == 0 else "FAILED"
            print(f"  done     {name:40} {count:3} pages {r['wall_s']:6.0f}s  {status}")
        elif folder.exists():
            running = time.time() - _started(folder)
            print(f"  RUNNING  {name:40} {count:3} pages {running:6.0f}s so far")
            waiting.append(count)
        else:
            waiting.append(count)
    finished = sum(1 for n in pages if (args.run / "audiveris" / n / "run.json").exists())
    total = sum(pages.values())
    print(f"\n{finished} of {len(pages)} pieces finished, {done_pages:.0f} of {total} pages")
    if done_pages:
        rate = done_seconds / done_pages
        left = sum(waiting) * rate
        print(f"{rate:.0f} s/page so far; roughly {left / 60:.0f} minutes left")
    else:
        print(f"no piece finished yet; at the usual 26-33 s/page, about "
              f"{sum(waiting) * 30 / 60:.0f} minutes in total")  # fmt: skip


if __name__ == "__main__":
    main()
