"""Write a self-contained Markdown fix brief for a report or a cluster (spec §12 `brief`).

The brief is meant to be handed to a coding agent with no other context, so it states the
reproduction command, the inputs by absolute path, what happened, what should have happened, and
where the relevant code lives. It never guesses a cause.
"""

from __future__ import annotations

from pathlib import Path

from shasheetreader.diagnostics.replay import Replay
from shasheetreader.diagnostics.stats import Cluster
from shasheetreader.diagnostics.store import StoredReport

# Where each pipeline stage lives, so the brief can point an agent at the right code.
STAGE_CODE = {
    "omr": "src/shasheetreader/omr/ (audiveris.py drives the engine; the repairs are in "
    "audiveris_collation.py, audiveris_clefs.py, timesig_repair.py, rhythm_repair.py, "
    "measure_padding.py)",
    "normalize": "src/shasheetreader/ (score model and MusicXML normalization)",
    "voices": "src/shasheetreader/ (voice separation)",
    "midi": "src/shasheetreader/ (MIDI export)",
    "player": "the frontend; the server side is the report API",
}

LOG_TAIL_LINES = 40


def _tail(path: Path, lines: int = LOG_TAIL_LINES) -> str:
    text = path.read_text(errors="replace").splitlines()
    return "\n".join(text[-lines:])


def brief_for(report: StoredReport, replay: Replay | None = None) -> str:
    data = report.data
    out = [
        f"# Fix brief: {report.report_id} — {report.error_type}",
        "",
        f"- **stage:** {report.stage}",
        f"- **trigger:** {report.trigger}",
        f"- **signature:** `{report.signature}` (the server's dedupe key)",
        f"- **reported:** {report.created}",
        f"- **pages:** {data.get('pages', '?')}",
        f"- **code to look at:** {STAGE_CODE.get(report.stage, 'unknown stage')}",
        "",
        "## Reproduce",
        "",
        "```bash",
        f"uv run shasheetreader-omr {report.pdf} --out /tmp/replay-{report.report_id}",
        "```" if report.pdf else "# no PDF was attached to this report\n```",
        "",
        "## What happened",
        "",
        data.get("detail") or "_no detail recorded_",
    ]
    if note := report.user_note:
        out += ["", "## What the user said", "", f"> {note}", "",
                "The user's description is the only statement of what the output *should* be; "
                "trust it over any guess from the files."]  # fmt: skip
    if warnings := data.get("warnings"):
        out += ["", "## Warnings at the time", "", *[f"- `{w}`" for w in warnings]]
    if trace := data.get("stack_trace"):
        out += ["", "## Stack trace", "", "```", trace.strip(), "```"]
    if replay is not None:
        out += ["", "## Replay with the current code", ""]
        if not replay.ok:
            out.append(f"Still fails: `{replay.error}`")
        else:
            verdict = (
                "still raises a reportable warning." if replay.still_reports else "is now clean."
            )
            out.append(f"Ran in {replay.seconds:.0f}s and {verdict}")
        if replay.fixed:
            out.append(f"- no longer raised: {', '.join(f'`{w}`' for w in replay.fixed)}")
        if replay.new:
            out.append(f"- new since the report: {', '.join(f'`{w}`' for w in replay.new)}")
    logs = [p for p in report.files() if p.suffix == ".log"]
    if logs:
        out += ["", "## Log tail", "", f"`{logs[0]}`", "", "```", _tail(logs[0]), "```"]
    out += ["", "## Files", "", *[f"- `{p}`" for p in report.files()]]
    return "\n".join(out) + "\n"


def brief_for_cluster(cluster: Cluster, reports: list[StoredReport]) -> str:
    """One brief covering every report that shares a signature."""
    members = [r for r in reports if r.report_id in cluster.report_ids]
    out = [
        f"# Fix brief: {cluster.count} reports of {cluster.error_type}",
        "",
        f"- **signature:** `{cluster.signature}`",
        f"- **stage:** {cluster.stage}",
        f"- **most recent:** {cluster.newest}",
        f"- **code to look at:** {STAGE_CODE.get(cluster.stage, 'unknown stage')}",
        "",
        "These reports share a signature, so they are one bug seen on several scores. Fixing it "
        "must fix all of them; replay every PDF below before calling it done.",
        "",
        "## Cases",
        "",
    ]
    for report in members:
        note = f" — user: {report.user_note}" if report.user_note else ""
        out.append(f"- `{report.report_id}` ({report.created}) `{report.pdf}`{note}")
    out += ["", "## One case in full", "", "---", "", brief_for(members[0])]
    return "\n".join(out) + "\n"
