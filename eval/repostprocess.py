"""Re-run post-processing on an existing eval run (no Audiveris rerun), then rescore it.

Usage: uv run --group eval python eval/repostprocess.py eval/runs/<run-id>
"""

import json
import re
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

from run_engines import run_postprocess

from shasheetreader.omr.audiveris_collation import CollationError, join_movements
from shasheetreader.omr.audiveris_postprocess import last_time, movement_files, postprocess

_PIECE = re.compile(r"^(?:pages|sheets|page)-(\d+)")


def pieces(folder: Path) -> list[Path]:
    """The folders the backend read folder's pages into, in page order: batches (pages-001-017)
    of a long PDF, or the runs of sheets (sheets-001-006) and single pages (page-007) of a book
    read around the sheets Audiveris crashed on."""
    found = [f for f in folder.iterdir() if f.is_dir() and _PIECE.match(f.name)]
    return sorted(found, key=lambda f: int(_PIECE.match(f.name)[1]))


def corrected(folder: Path, name: str, time, failed: list[str]):
    """Post-process what the engine read into folder as the backend does, writing
    folder/name: one book, or its pieces joined, with the time signature in force carried from
    piece to piece. Returns the corrected score (None if nothing was read) and the time
    signature in force after it."""
    mxls, omr = movement_files(folder), next(folder.glob("*.omr"), None)
    out = folder / name
    if mxls and omr:
        try:
            postprocess(mxls, omr, out, time=time)
        except CollationError as exc:
            failed.append(f"{folder.name}: {exc}")
            return None, time
        root = ET.parse(out).getroot()
        return root, last_time(root) or time
    roots = []
    for piece in pieces(folder):
        root, time = corrected(piece, name, time, failed)
        if root is not None:
            roots.append(root)
    if not roots:
        failed.append(f"{folder.name}: not read")  # a page the engine failed on again
        return None, time
    joined, _ = join_movements(roots)
    ET.ElementTree(joined).write(out, encoding="utf-8", xml_declaration=True)
    return joined, time


run = Path(sys.argv[1])
for d in sorted((run / "audiveris").iterdir()):
    if not (d / "run.json").exists():
        continue
    info = json.loads((d / "run.json").read_text())
    mxls, omr = movement_files(d), next(d.glob("*.omr"), None)
    if mxls and omr:
        # Named as the backend names it, after the PDF (the .omr's stem), whatever the movements.
        info["collation"] = run_postprocess(mxls, omr, d / f"{omr.stem}.corrected.musicxml")
    elif (book := next(d.rglob("*.omr"), None)) and pieces(d):
        # Read in batches, or around sheets the engine crashed on: rebuilt piece by piece.
        failed: list[str] = []
        root, _ = corrected(d, f"{book.stem}.corrected.musicxml", None, failed)
        state = "failed" if root is None else f"ok ({len(pieces(d))} pieces joined)"
        info["collation"] = state + "".join(f"; {f}" for f in failed)
    else:
        continue
    (d / "run.json").write_text(json.dumps(info, indent=2))
    print(d.name, info["collation"])
subprocess.run([sys.executable, str(Path(__file__).with_name("score_runs.py")), str(run)],
               stdout=subprocess.DEVNULL, check=True)  # fmt: skip
