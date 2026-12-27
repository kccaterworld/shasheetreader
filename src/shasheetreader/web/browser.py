"""The page's own score reader, for when no computer is on (deploy/self-hosting.md): MusicXML
and MIDI files opened, corrected and downloaded in the browser, under Pyodide, by the same code
the server runs for them (`web/scores.py`). Reading PDFs and videos still needs a computer.

The page's worker (frontend/src/lib/local.worker.ts) calls `handle` with an operation and its
arguments as JSON, and gets JSON back. Files go through the in-memory file system: an upload is
written to the path it names, and a download is left at the path the answer names.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from shasheetreader.core.midi import sanitize
from shasheetreader.core.midi_import import MidiError
from shasheetreader.core.normalize import MusicXmlError
from shasheetreader.pipeline import Analysis, export_files, title_from_filename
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


class UserError(Exception):
    """What the page shows, with the status the server would have answered."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class _Job:
    filename: str
    folder: Path
    analysis: Analysis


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


def _read(job_id: str, filename: str, score: Path, folder: Path) -> dict:
    try:
        analysis = read_sung(score, filename)
    except NoVoicesError:
        raise UserError(422, NO_VOICES) from None
    _jobs[job_id] = _Job(filename, folder, analysis)
    return player_payload(analysis, filename)


def open_file(job_id: str, filename: str, upload: str) -> dict:
    """An upload, as POST /api/jobs and the job's run take a MusicXML or MIDI file: the player's
    payload, and the score as plain MusicXML for the engraver."""
    name = Path(filename or "score.musicxml").name[:200]
    path = Path(upload)
    if not (is_musicxml(path) or is_midi(path)):
        raise UserError(400, NOT_HERE)
    folder = Path(tempfile.mkdtemp(dir=_root()))
    try:
        check = check_midi if is_midi(path) else check_musicxml
        try:
            score = check(path, folder / "score.musicxml")
        except (MusicXmlError, MidiError) as exc:
            raise UserError(400, exc.user_message) from None
        player = _read(job_id, name, score, folder)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return {"player": player, "musicxml": score.read_text(encoding="utf-8")}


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
    return {"player": player_payload(analysis, job.filename)}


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
}


def handle(op: str, args: str) -> str:
    """One call from the page: {"ok": result} or {"error": {"status", "message"}}. Anything
    unexpected is a 500 with its message, so the page can show it instead of hanging."""
    try:
        return json.dumps({"ok": OPERATIONS[op](**json.loads(args))})
    except UserError as exc:
        return json.dumps({"error": {"status": exc.status, "message": str(exc)}})
    except Exception as exc:  # noqa: BLE001 - every failure must reach the page
        message = f"Something went wrong in the browser's score reader: {exc}"
        return json.dumps({"error": {"status": 500, "message": message}})
