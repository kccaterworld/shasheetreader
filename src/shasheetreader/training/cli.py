"""Training pipeline CLI (spec §12.1).

    shasheetreader-train status                     what model Audiveris is using
    shasheetreader-train harvest <eval-run>         sample the books the eval read correctly
    shasheetreader-train build <eval-run>           harvest + merge into one repository
    shasheetreader-train run <eval-run>             build, train, evaluate, promote if better
    shasheetreader-train rollback                   go back to the shipped model

A candidate model is never kept on faith: `run` scores the held-out split with the current model
and with the candidate, and keeps the candidate only if the mean onset+pitch F1 improves.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
from pathlib import Path

from shasheetreader.training.model import (
    archive_model,
    current_model,
    install_model,
    install_samples,
    model_path,
    train_folder,
    uninstall_model,
)
from shasheetreader.training.samples import (
    DEFAULT_MIN_F1,
    harvest,
    merge_repositories,
    trustworthy_pieces,
)
from shasheetreader.training.trainer import train

ROOT = Path(__file__).resolve().parents[3]
ARCHIVE = ROOT / "models"
MEM_PREFIX = ["systemd-run", "--user", "--scope", "--quiet", "-p", "MemoryMax=3G",
              "-p", "MemorySwapMax=0"]  # fmt: skip


def _books(run: Path, pieces: list[str]) -> dict[str, Path]:
    found = {}
    for piece in pieces:
        book = next((run / "audiveris" / piece).glob("*.omr"), None)
        if book:
            found[piece] = book
    return found


def cmd_status(args) -> int:
    state = current_model()
    print(f"train folder: {train_folder()}")
    print(f"model:        {state.describe()}")
    samples = train_folder() / "samples.zip"
    print(f"samples:      {samples if samples.exists() else 'none installed'}")
    archived = sorted(ARCHIVE.glob("*basic-classifier.zip")) if ARCHIVE.exists() else []
    print(f"archived:     {len(archived)} model(s) in {ARCHIVE}")
    return 0


def harvest_run(args) -> dict[str, Path]:
    """Sample every book the eval read well enough to learn from. Returns piece -> samples zip."""
    metrics = args.run / "metrics.json"
    if not metrics.exists():
        raise FileNotFoundError(f"no metrics.json in {args.run}; score the run first")
    pieces = trustworthy_pieces(metrics, args.min_f1)
    books = _books(args.run, pieces)
    print(f"{len(pieces)} piece(s) at or above F1 {args.min_f1}; {len(books)} with a book")
    harvested: dict[str, Path] = {}
    total = 0
    for piece, book in books.items():
        try:
            result = harvest(book, command_prefix=MEM_PREFIX)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            print(f"  {piece:16} failed: {exc}")
            continue
        harvested[piece] = result.samples
        total += result.count
        print(f"  {piece:16} {result.count:5} samples")
    print(f"{total} samples harvested from {len(harvested)} book(s)")
    return harvested


def cmd_harvest(args) -> int:
    return 0 if harvest_run(args) else 1


def cmd_build(args) -> int:
    # Only the pieces that just passed the gate: a stale zip from an earlier, worse run would
    # otherwise teach exactly the readings this gate exists to exclude.
    sources = harvest_run(args)
    if not sources:
        return 1
    dest = args.out or args.run / "samples-merged.zip"
    total = merge_repositories(sources, dest)
    print(f"merged {len(sources)} book(s), {total} samples -> {dest}")
    return 0


def _eval_score(corpus: Path, out: Path, split: str) -> float:
    """Run the eval harness and return the mean onset+pitch F1 over the split."""
    for script, extra in (
        ("eval/run_engines.py", ["--corpus", str(corpus), "--split", split, "--out", str(out)]),
        ("eval/score_runs.py", [str(out)]),
    ):
        completed = subprocess.run(
            ["uv", "run", "--group", "eval", "python", str(ROOT / script), *extra],
            cwd=ROOT, capture_output=True, text=True,
        )  # fmt: skip
        if completed.returncode != 0 and "run_engines" in script:
            print(completed.stdout[-800:], completed.stderr[-800:], file=sys.stderr)
    data = json.loads((out / "metrics.json").read_text())
    scores = [
        row["onset_pitch_f1"]
        for rows in data.values()
        for row in rows
        if row.get("onset_pitch_f1") is not None
    ]
    return statistics.mean(scores) if scores else 0.0


def _check_not_contaminated(sources: dict[str, Path], run: Path, split: str) -> None:
    """Refuse to judge a model on pieces it was trained on."""
    sys.path.insert(0, str(ROOT / "eval"))
    from run_engines import split_of  # noqa: PLC0415 - eval harness is not an installed package

    def piece_split(piece: str) -> str | None:
        info = json.loads((run / "audiveris" / piece / "run.json").read_text())
        return split_of(info["pdf"])

    overlap = sorted(piece for piece in sources if piece_split(piece) == split)
    if overlap:
        raise ValueError(
            f"{len(overlap)} harvested piece(s) are in the '{split}' split "
            f"({', '.join(overlap[:4])}): train on dev and judge on test, or pass a different "
            f"--split. A model judged on its own training data proves nothing."
        )


def cmd_run(args) -> int:
    sources = harvest_run(args)
    if not sources:
        return 1
    _check_not_contaminated(sources, args.run, args.split)
    merged = args.out or args.run / "samples-merged.zip"
    total = merge_repositories(sources, merged)
    print(f"merged {len(sources)} book(s), {total} samples -> {merged}")

    print("\nscoring the current model on the held-out split ...")
    before = _eval_score(args.corpus, args.run.parent / f"{args.run.name}-before", args.split)
    print(f"  before: {before:.3f}")

    backup = archive_model(ARCHIVE)
    install_samples(merged)
    result = train(ROOT, epochs=args.epochs, command_prefix=MEM_PREFIX)
    print(f"trained on {result.samples} samples, {result.epochs} epochs, "
          f"final mse {result.final_mse}, {result.seconds:.0f}s")  # fmt: skip

    print("\nscoring the candidate ...")
    after = _eval_score(args.corpus, args.run.parent / f"{args.run.name}-after", args.split)
    print(f"  after:  {after:.3f}  (before {before:.3f})")

    candidate = archive_model(ARCHIVE)
    if after > before + args.margin:
        print(f"KEPT: +{after - before:.3f}. Candidate archived at {candidate}")
        return 0
    # Put back exactly what was there before, so a failed experiment leaves no trace.
    uninstall_model()
    if backup:
        install_model(backup)
    print(f"ROLLED BACK: {after - before:+.3f} is not above the margin {args.margin}")
    print(f"  the candidate is kept at {candidate} for inspection")
    print(f"  model now: {current_model().describe()}")
    return 0


def cmd_rollback(args) -> int:
    removed = uninstall_model()
    print("removed the user model; Audiveris is back on its shipped one" if removed
          else f"nothing installed at {model_path()}")  # fmt: skip
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="shasheetreader-train", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="which model Audiveris is using").set_defaults(func=cmd_status)
    sub.add_parser("rollback", help="restore the shipped model").set_defaults(func=cmd_rollback)

    for name, func, help_text in (
        ("harvest", cmd_harvest, "sample the books the eval read correctly"),
        ("build", cmd_build, "harvest and merge into one repository"),
        ("run", cmd_run, "build, train, evaluate and promote if better"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("run", type=Path, help="a scored eval run directory")
        p.add_argument("--min-f1", type=float, default=DEFAULT_MIN_F1,
                       help="only learn from pieces scoring at least this")  # fmt: skip
        p.add_argument("--out", type=Path, help="merged repository path")
        if func is cmd_run:
            p.add_argument("--corpus", type=Path, default=ROOT / "eval/corpus/mutopia")
            p.add_argument("--split", default="test", help="split to judge the candidate on")
            p.add_argument("--epochs", type=int, default=0, help="0 uses Audiveris's default")
            p.add_argument("--margin", type=float, default=0.002,
                           help="required improvement before a candidate is kept")  # fmt: skip
        p.set_defaults(func=func)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
