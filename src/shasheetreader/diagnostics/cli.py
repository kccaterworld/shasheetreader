"""Developer diagnostics CLI (spec §12): pull reports, inspect them, replay them, promote them.

    shasheetreader-reports pull [--limit N]      fetch new report bundles from the mailbox
    shasheetreader-reports list [--stage omr]    one line per stored report, newest first
    shasheetreader-reports show <id>             the full report, warnings and files
    shasheetreader-reports replay <id>           re-run the current pipeline and diff
    shasheetreader-reports stats                 failure clusters, biggest first
    shasheetreader-reports brief <id|--cluster>  Markdown fix brief for an agent
    shasheetreader-reports promote <id> <mxml>   add to the regression corpus
    shasheetreader-reports bench                 run the eval harness over the corpus
    shasheetreader-reports export-training <dir> write the training manifest

Credentials come from the environment (IMAP_USER, IMAP_PASSWORD, ...) and stay local.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from shasheetreader.diagnostics import mailbox as mail
from shasheetreader.diagnostics.brief import brief_for, brief_for_cluster
from shasheetreader.diagnostics.corpus import REGRESSION_DIR, export_training, promote
from shasheetreader.diagnostics.replay import replay
from shasheetreader.diagnostics.stats import clusters, counts
from shasheetreader.diagnostics.store import ReportStore, StoredReport

ROOT = Path(__file__).resolve().parents[3]


def _store(args) -> ReportStore:
    return ReportStore(args.reports)


def _select(store: ReportStore, args) -> list[StoredReport]:
    reports = store.all()
    if getattr(args, "stage", None):
        reports = [r for r in reports if r.stage == args.stage]
    if getattr(args, "type", None):
        reports = [r for r in reports if args.type in r.error_type]
    if getattr(args, "since", None):
        reports = [r for r in reports if r.created >= args.since]
    return reports


def cmd_pull(args) -> int:
    cfg = mail.MailboxConfig.from_env()
    if not cfg.configured:
        print("set IMAP_USER and IMAP_PASSWORD (Gmail: an app password)", file=sys.stderr)
        return 2
    store = _store(args)
    seen = {r.report_id for r in store.all()}
    pulled = 0
    with mail.connect(cfg) as box:
        for bundle in mail.fetch_bundles(box, cfg.subject_prefix, skip=seen, limit=args.limit):
            report = store.save_bundle(
                bundle.raw, {"uid": bundle.uid, "subject": bundle.subject, "via": cfg.host}
            )
            pulled += 1
            print(f"{report.report_id}  {report.error_type:28} {report.created}")
    print(f"{pulled} new report(s) in {store.root}" if pulled else "no new reports")
    return 0


def cmd_list(args) -> int:
    reports = _select(_store(args), args)
    if not reports:
        print("no reports")
        return 0
    for r in reports:
        note = f"  “{r.user_note[:40]}”" if r.user_note else ""
        print(f"{r.report_id}  {r.created:20} {r.trigger:6} {r.stage:10} {r.error_type:28}{note}")
    print(f"\n{len(reports)} report(s) in {_store(args).root}")
    return 0


def cmd_show(args) -> int:
    report = _store(args).load(args.report_id)
    summary = report.directory / "summary.txt"
    print(summary.read_text() if summary.exists() else json.dumps(report.data, indent=2))
    print("files:")
    for path in report.files():
        print(f"  {path}  ({path.stat().st_size / 1024:.0f} KB)")
    return 0


def cmd_replay(args) -> int:
    report = _store(args).load(args.report_id)
    workdir = args.out or Path(tempfile.mkdtemp(prefix=f"replay-{report.report_id}-"))
    outcome = replay(report, workdir)
    print(f"replayed {report.report_id} in {outcome.seconds:.0f}s -> {workdir}")
    if not outcome.ok:
        print(f"  still fails: {outcome.error}")
    else:
        verdict = "still reportable" if outcome.still_reports else "clean now"
        print(f"  {verdict}; warnings: {', '.join(outcome.warnings_now) or 'none'}")
    for kind in outcome.fixed:
        print(f"  fixed:  {kind}")
    for kind in outcome.new:
        print(f"  new:    {kind}")
    return 0 if outcome.ok else 1


def cmd_stats(args) -> int:
    reports = _select(_store(args), args)
    if not reports:
        print("no reports")
        return 0
    print(f"{len(reports)} report(s)\n")
    for field in ("trigger", "stage", "error_type"):
        print(f"by {field}:")
        for value, count in counts(reports, field):
            print(f"  {count:4}  {value}")
        print()
    print("clusters (same signature = same bug):")
    for cluster in clusters(reports):
        ids = ", ".join(cluster.report_ids[:4]) + (" ..." if cluster.count > 4 else "")
        print(f"  {cluster.count:4}  {cluster.signature}  {cluster.error_type:28} [{ids}]")
    return 0


def cmd_brief(args) -> int:
    store = _store(args)
    if args.cluster:
        reports = _select(store, args)
        found = [c for c in clusters(reports) if c.signature.startswith(args.cluster)]
        if not found:
            print(f"no cluster matching {args.cluster}", file=sys.stderr)
            return 2
        text = brief_for_cluster(found[0], reports)
    else:
        if not args.report_id:
            print("give a report id or --cluster <signature>", file=sys.stderr)
            return 2
        report = store.load(args.report_id)
        outcome = None
        if args.replay:
            outcome = replay(report, Path(tempfile.mkdtemp(prefix="brief-replay-")))
        text = brief_for(report, outcome)
    if args.out:
        args.out.write_text(text)
        print(f"wrote {args.out}")
    else:
        print(text)
    return 0


def cmd_promote(args) -> int:
    report = _store(args).load(args.report_id)
    case = promote(report, args.corrected, args.corpus, name=args.name)
    print(f"added {case.directory} to the regression corpus")
    print("run `shasheetreader-reports bench` to score it")
    return 0


def cmd_bench(args) -> int:
    """Delegate to the eval harness so there is one scoring implementation, not two."""
    run_dir = args.out or ROOT / "eval/runs" / f"bench-{args.corpus.name}"
    for script, extra in (
        ("eval/run_engines.py", ["--corpus", str(args.corpus), "--out", str(run_dir)]),
        ("eval/score_runs.py", [str(run_dir)]),
    ):
        command = ["uv", "run", "--group", "eval", "python", str(ROOT / script), *extra]
        print("$ " + " ".join(command))
        completed = subprocess.run(command, cwd=ROOT, check=False)
        if completed.returncode != 0:
            return completed.returncode
    return 0


def cmd_export_training(args) -> int:
    manifest = export_training(args.corpus, args.dest)
    lines = len(manifest.read_text().splitlines())
    print(f"{lines} case(s) -> {manifest}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="shasheetreader-reports", description=__doc__.splitlines()[0])
    ap.add_argument("--reports", type=Path, default=None, help="reports directory")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("pull", help="fetch new report bundles from the mailbox")
    p.add_argument("--limit", type=int, default=None)
    p.set_defaults(func=cmd_pull)

    for name, func, help_text in (
        ("list", cmd_list, "list stored reports"),
        ("stats", cmd_stats, "failure clusters and counts"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--stage")
        p.add_argument("--type", help="substring of the error type")
        p.add_argument("--since", help="ISO date, e.g. 2026-10-01")
        p.set_defaults(func=func)

    p = sub.add_parser("show", help="show one report")
    p.add_argument("report_id")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("replay", help="re-run the current pipeline on a report's PDF")
    p.add_argument("report_id")
    p.add_argument("--out", type=Path, help="working folder (default: a temp folder)")
    p.set_defaults(func=cmd_replay)

    p = sub.add_parser("brief", help="Markdown fix brief for an agent")
    p.add_argument("report_id", nargs="?")
    p.add_argument("--cluster", help="signature prefix instead of one report")
    p.add_argument("--replay", action="store_true", help="replay first and include the diff")
    p.add_argument("--out", type=Path)
    p.add_argument("--stage")
    p.add_argument("--type")
    p.set_defaults(func=cmd_brief)

    p = sub.add_parser("promote", help="add a corrected report to the regression corpus")
    p.add_argument("report_id")
    p.add_argument("corrected", type=Path, help="hand-corrected MusicXML")
    p.add_argument("--corpus", type=Path, default=ROOT / REGRESSION_DIR)
    p.add_argument("--name", default="", help="folder name (default: the report id)")
    p.set_defaults(func=cmd_promote)

    p = sub.add_parser("bench", help="run the eval harness over a corpus")
    p.add_argument("--corpus", type=Path, default=ROOT / REGRESSION_DIR)
    p.add_argument("--out", type=Path)
    p.set_defaults(func=cmd_bench)

    p = sub.add_parser("export-training", help="write the training manifest")
    p.add_argument("dest", type=Path)
    p.add_argument("--corpus", type=Path, default=ROOT / "eval/corpus")
    p.set_defaults(func=cmd_export_training)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
