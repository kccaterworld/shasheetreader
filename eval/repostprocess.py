"""Re-run post-processing on an existing eval run (no Audiveris rerun), then rescore it.

Usage: uv run --group eval python eval/repostprocess.py eval/runs/<run-id>
"""

import json
import subprocess
import sys
from pathlib import Path

from run_engines import run_postprocess

from shasheetreader.omr.audiveris_postprocess import movement_files

run = Path(sys.argv[1])
for d in sorted((run / "audiveris").iterdir()):
    mxls, omr = movement_files(d), next(d.glob("*.omr"), None)
    if not (mxls and omr and (d / "run.json").exists()):
        continue
    # Named as the backend names it, after the PDF (the .omr's stem), whatever the movements.
    info = json.loads((d / "run.json").read_text())
    info["collation"] = run_postprocess(mxls, omr, d / f"{omr.stem}.corrected.musicxml")
    (d / "run.json").write_text(json.dumps(info, indent=2))
    print(d.name, info["collation"])
subprocess.run([sys.executable, str(Path(__file__).with_name("score_runs.py")), str(run)],
               stdout=subprocess.DEVNULL, check=True)  # fmt: skip
