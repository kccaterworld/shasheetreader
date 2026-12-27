"""The page's own score reader, for when no computer is on (deploy/self-hosting.md): MusicXML
and MIDI files opened, corrected and downloaded in the browser, under Pyodide, by the same code
the server runs for them (`web/scores.py`). Reading PDFs and videos still needs a computer.

The page's worker (frontend/src/lib/local.worker.ts) calls `handle` with an operation and its
arguments as JSON, and gets JSON back. Files go through the in-memory file system: an upload is
written to the path it names, and a download is left at the path the answer names.

What the server would report (spec §11.2), this reports too: a crash, a score in which nothing is
sung, a reading that fell back to guessing which parts are sung, and Report a problem. The answer
then carries the report, which the page sends on through the Supabase project
(deploy/send-report/index.ts), as it can't hold the email or Discord keys itself.
"""

from __future__ import annotations

import base64
import io
import json
import shutil
import tempfile
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path

from shasheetreader.core.midi import sanitize
from shasheetreader.core.midi_import import MidiError
from shasheetreader.core.normalize import MusicXmlError
from shasheetreader.pipeline import Analysis, export_files, title_from_filename
from shasheetreader.reporting.report import ErrorReport, UserNote
from shasheetreader.reporting.service import (
    report_for_analysis,
    report_for_exception,
    report_for_user,
)
from shasheetreader.web.scores import (
    NO_VOICES,
    NOT_SUNG_AFTER_EDIT,
    NoVoicesError,
    OptionError,
    check_edit,
    check_midi,
    check_musicxml,
    download_options,
    is_midi,
    is_musicxml,
    read_sung,
    write_voice,
)
from shasheetreader.web.summary import player_payload

NOT_HERE = "PDFs and videos are read on the score reader's computer, which is off right now."
USER_REPORTS = 3  # Report a problem presses per score, as USER_REPORTS_PER_JOB on a server
ENOUGH_REPORTS = "Thanks — we already have your reports for this score."
# The files travel by email (Brevo), like the server's bundle; over this, the report goes alone.
MAX_BUNDLE_BYTES = 6 * 1024 * 1024
# What a report may attach. deploy/send-report/index.ts accepts these names and no others.
UPLOAD_SUFFIXES = (".musicxml", ".xml", ".mxl", ".mid", ".midi")
CRASHED = "Something went wrong in the browser's score reader"


class UserError(Exception):
    """What the page shows, with the status the server would have answered, and the report the
    server would have sent about it, if any."""

    def __init__(self, status: int, message: str, report: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.report = report


@dataclass
class _Job:
    filename: str
    folder: Path
    analysis: Analysis
    edited: bool = False  # a correction was saved
    user_reports: int = 0

    def files(self) -> dict[str, Path]:
        """The score as read, and as corrected, as a server's report attaches them."""
        names = ["score.musicxml"] + (["edited.musicxml"] if self.edited else [])
        return {name: self.folder / name for name in names}


_jobs: dict[str, _Job] = {}


def _root() -> Path:
    root = Path(tempfile.gettempdir()) / "shasheetreader"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _job(job_id: str) -> _Job:
    try:
        return _jobs[job_id]
    except KeyError:
        raise UserError(404, "This score is no longer here. Please open it again.") from None


def _report(report: ErrorReport, files: dict[str, Path]) -> dict:
    """A report for the page to send: its fields, and its files zipped, in base64. The relay adds
    report.json and summary.txt, so the email matches a server's."""
    report.versions["reader"] = "browser"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, path in files.items():
            if path.is_file():
                bundle.write(path, name)
        attached = bool(bundle.namelist())
    data = buffer.getvalue() if attached else b""
    if len(data) > MAX_BUNDLE_BYTES:
        # A huge score is exactly the kind that fails, so a report without it still beats none.
        omitted = f"{len(data) / 1e6:.1f} MB zipped, limit {MAX_BUNDLE_BYTES / 1e6:.0f} MB"
        report.detail = f"{report.detail}\n\n[attachments omitted: {omitted}]".strip()
        data = b""
    return {"report": asdict(report), "bundle": base64.b64encode(data).decode() if data else None}


def _crash(exc: Exception, op: str, files: dict[str, Path]) -> dict | None:
    """The report a server sends for a bug, with the score's files; None if even that fails."""
    try:
        return _report(report_for_exception(exc, f"browser-{op}"), files)
    except Exception:  # noqa: BLE001 - a report that fails to build must not hide the error
        return None


def _upload(path: Path) -> dict[str, Path]:
    """The file being opened, for a report, under a name the relay accepts."""
    suffix = path.suffix.lower()
    return {f"upload{suffix}": path} if suffix in UPLOAD_SUFFIXES and path.is_file() else {}


def open_file(job_id: str, filename: str, upload: str, report: bool = True) -> dict:
    """An upload, as POST /api/jobs and the job's run take a MusicXML or MIDI file: the player's
    payload, and the score as plain MusicXML for the engraver. `report` is off when the page
    opens a score again after a reload, which a server wouldn't read twice."""
    name = Path(filename or "score.musicxml").name[:200]
    path = Path(upload)
    if not (is_musicxml(path) or is_midi(path)):
        raise UserError(400, NOT_HERE)
    folder = Path(tempfile.mkdtemp(dir=_root()))
    try:
        check = check_midi if is_midi(path) else check_musicxml
        try:
            score = check(path, folder / "score.musicxml")
        except (MusicXmlError, MidiError) as exc:  # the user's file: no report, as on a server
            raise UserError(400, exc.user_message) from None
        try:
            analysis = read_sung(score, name)
        except NoVoicesError as exc:
            sent = None
            if report and exc.analysis:
                sent = _report(report_for_analysis(exc.analysis), {"score.musicxml": score})
            raise UserError(422, NO_VOICES, sent) from None
        _jobs[job_id] = _Job(name, folder, analysis)
    except UserError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except Exception as exc:  # a bug: reported with the file, before the folder holding it goes
        read = folder / "score.musicxml"
        sent = _crash(exc, "open", {"score.musicxml": read} if read.is_file() else _upload(path))
        shutil.rmtree(folder, ignore_errors=True)
        raise UserError(500, f"{CRASHED}: {exc}", sent if report else None) from exc
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    answer = {"player": player_payload(analysis, name), "musicxml": score.read_text("utf-8")}
    if report and analysis.needs_report:
        answer["report"] = _report(report_for_analysis(analysis), _jobs[job_id].files())
    return answer


def save(job_id: str, upload: str) -> dict:
    """The score as corrected in the editor, read again, as PUT score.musicxml does."""
    job = _job(job_id)
    data = Path(upload).read_bytes()
    try:
        check_edit(data)
    except MusicXmlError as exc:
        raise UserError(400, exc.user_message) from None
    draft = job.folder / "edited.musicxml"
    draft.write_bytes(data)
    try:
        analysis = read_sung(draft, job.filename)
    except NoVoicesError:
        raise UserError(422, NOT_SUNG_AFTER_EDIT) from None
    job.analysis = analysis
    job.edited = True
    return {"player": player_payload(analysis, job.filename)}


def report(job_id: str, note: str = "", measure: int | None = None, voice: str = "") -> dict:
    """Report a problem, as POST report does: the user's note, bar and voice, with the score."""
    job = _job(job_id)
    if job.user_reports >= USER_REPORTS:
        raise UserError(429, ENOUGH_REPORTS)
    job.user_reports += 1
    text = note.strip()[:2000]
    if job.edited:  # the corrections ride along as edited.musicxml
        text = f"{text}\n\n(Corrected in the editor before this report.)".strip()
    user = UserNote(note=text, measure=measure, voice=voice.strip()[:100])
    return {"report": _report(report_for_user(user), job.files())}


def _options(job: _Job, args: dict):
    try:
        return download_options(job.analysis, args.get("order", "performed"),
                                args.get("tempo"), args.get("featured"), args.get("vol"),
                                args.get("pan"))  # fmt: skip
    except (OptionError, ValueError) as exc:
        raise UserError(422, str(exc)) from None


def _scratch(job: _Job) -> Path:
    shutil.rmtree(job.folder / "download", ignore_errors=True)
    folder = job.folder / "download"
    folder.mkdir()
    return folder


def midi(job_id: str, voice: int, kind: str, **args) -> dict:
    """One voice's MIDI file, alone or its practice mix, as GET midi/{voice}/{kind} makes it."""
    job = _job(job_id)
    if not 0 <= voice < len(job.analysis.score.voices) or kind not in ("isolated", "predominant"):
        raise UserError(404, "No such voice.")
    order, bpm, mix = _options(job, args)
    path = write_voice(job.analysis, voice, kind, order, bpm, mix, _scratch(job))
    return {"file": str(path), "name": path.name, "type": "audio/midi"}


def zip_all(job_id: str, **args) -> dict:
    """Every voice's files in one archive, as GET all.zip makes it."""
    job = _job(job_id)
    order, bpm, mix = _options(job, args)
    conversion = export_files(job.analysis, _scratch(job), order, bpm, mix)
    if conversion.zip_path is None:
        raise UserError(500, "The MIDI files could not be written.")
    return {"file": str(conversion.zip_path), "name": conversion.zip_path.name,
            "type": "application/zip"}  # fmt: skip


def close(job_id: str) -> dict:
    """The page is done with this score."""
    job = _jobs.pop(job_id, None)
    if job:
        shutil.rmtree(job.folder, ignore_errors=True)
    return {}


def score_name(job_id: str) -> dict:
    """The name the server gives the MusicXML download."""
    job = _job(job_id)
    title = job.analysis.score.title or title_from_filename(job.filename)
    return {"name": f"{sanitize(title)}.musicxml"}


OPERATIONS = {
    "ready": lambda: {},  # started early, while the user chooses a file
    "open": open_file,
    "save": save,
    "midi": midi,
    "zip": zip_all,
    "close": close,
    "score_name": score_name,
    "report": report,
}


def _crash_files(args: dict) -> dict[str, Path]:
    """For a crash: the score's files if it is open (with a correction being saved), else the
    file the call brought."""
    job = _jobs.get(str(args.get("job_id")))
    if job:
        return {**job.files(), "edited.musicxml": job.folder / "edited.musicxml"}
    return _upload(Path(str(args["upload"]))) if args.get("upload") else {}


def handle(op: str, args: str) -> str:
    """One call from the page: {"ok": result} or {"error": {"status", "message"}}. Anything
    unexpected is a 500 with its message, so the page can show it instead of hanging."""
    arguments: dict = {}
    try:
        arguments = json.loads(args)
        return json.dumps({"ok": OPERATIONS[op](**arguments)})
    except UserError as exc:
        answer = {"error": {"status": exc.status, "message": str(exc)}}
        if exc.report:
            answer["report"] = exc.report
        return json.dumps(answer)
    except Exception as exc:  # noqa: BLE001 - every failure must reach the page
        answer = {"error": {"status": 500, "message": f"{CRASHED}: {exc}"}}
        sent = _crash(exc, op, _crash_files(arguments))
        if sent:
            answer["report"] = sent
        return json.dumps(answer)
