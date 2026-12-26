"""The job queue: one OMR job at a time, progress by stage and page, and session cleanup.

Spec §9.1: a single worker reads one score at a time; everything else waits in a visible queue.
Spec §9.1 persistence: uploads and outputs live only while the user's page does. A page polls
its job; a job nobody asks about is cancelled (if it hasn't finished) or deleted (if it has).
Nothing survives a restart, and leftovers from a previous run are deleted at start.
"""

from __future__ import annotations

import logging
import secrets
import shutil
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import StrEnum
from functools import partial
from pathlib import Path

from shasheetreader.core.normalize import MusicXmlError, parse_musicxml
from shasheetreader.omr.base import (
    InvalidPdfError,
    OmrBackend,
    OmrCancelledError,
    OmrError,
    OmrResult,
)
from shasheetreader.pipeline import Analysis, analyze, export_files, title_from_filename
from shasheetreader.reporting.report import ErrorReport
from shasheetreader.reporting.service import (
    Reporter,
    ReportOutcome,
    report_for_analysis,
    report_for_exception,
)
from shasheetreader.video.convert import VideoPdf, video_to_pdf
from shasheetreader.video.frames import VideoError
from shasheetreader.web.config import WebConfig
from shasheetreader.web.shares import Shared
from shasheetreader.web.summary import player_payload

log = logging.getLogger(__name__)

JOB_MARKER = ".shasheetreader-job"  # only folders holding this are ever deleted


class State(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Stage(StrEnum):
    """Spec §9.2's stages, in order. The report stage names follow spec §3."""

    FINDING_PAGES = "finding_pages"  # a video only: the pages it shows, written as a PDF
    RENDERING = "rendering"  # opening the PDF, splitting long ones into batches
    RECOGNIZING = "recognizing"  # the OMR engine, page by page
    ANALYZING = "analyzing"  # normalize, classify, voices, performed order
    EXPORTING = "exporting"  # MIDI files and the player's data

    @property
    def report_stage(self) -> str:
        stages = {"finding_pages": "video", "rendering": "omr", "recognizing": "omr",
                  "analyzing": "analysis"}  # fmt: skip
        return stages.get(self.value, "midi")


# Plain-language failures for the stages after OMR (OMR errors carry their own, spec §11.1).
STAGE_FAILURE = {
    Stage.ANALYZING: "The music was read, but it could not be sorted into voices.",
    Stage.EXPORTING: "The voices were found, but the MIDI files could not be written.",
}
NO_VOICES = "No singing parts were found in this score."


class NoVoicesError(Exception):
    """The score was read but nothing in it is sung (or nothing was recognized at all)."""


@dataclass
class ReportStatus:
    state: str  # "sending", "sent" or "not_sent"
    pdf_included: bool  # the user is told their PDF goes to the developer (spec §9.2)


@dataclass
class Job:
    id: str
    ip: str
    filename: str
    workdir: Path
    created: float
    touched: float
    state: State = State.QUEUED
    stage: Stage | None = None
    pages_done: int = 0
    pages_total: int | None = None
    reading_since: float | None = None  # when the engine began on the first page
    video: Path | None = None  # the upload, when it is a video; its pages become `pdf`
    watched: tuple[float, float] | None = None  # (seconds, of seconds) of the video looked at
    sharpened: tuple[int, int] | None = None  # (pages, of pages) of the video's enlarged
    musicxml: Path | None = None  # the upload as MusicXML (it may have come as MIDI): no OMR
    shared: Shared | None = None  # the link this score was opened from
    link: str | None = None  # this score's shared link: the one it came from, or one made of it
    edited: Path | None = None  # the score as the user corrected it in the editor, once saved
    edits: int = 0  # corrections saved
    edit_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    error: str | None = None
    omr: OmrResult | None = None
    analysis: Analysis | None = None
    payload: dict | None = None
    report: ReportStatus | None = None
    user_reports: int = 0
    reports_in_flight: int = 0
    started: float | None = None
    finished: float | None = None
    closing_since: float | None = None
    deleted: bool = False  # the page asked for it gone: remove once nothing uses it
    cancel: threading.Event = field(default_factory=threading.Event)

    @property
    def pdf(self) -> Path:
        return self.workdir / "score.pdf"

    @property
    def score(self) -> Path | None:
        """The MusicXML the player shows and a shared link carries: the user's corrections,
        else what was read or uploaded."""
        return self.edited or (self.omr.musicxml if self.omr else self.musicxml)

    @property
    def source(self) -> str:
        """What was uploaded: "pdf", "video", "musicxml" or "midi"; "shared" for a link."""
        if self.shared:
            return "shared"
        if self.musicxml:
            return "midi" if Path(self.filename).suffix.lower() in (".mid", ".midi") else "musicxml"
        return "video" if self.video else "pdf"

    def seconds_per_page(self, now: float) -> float | None:
        """How long a page has taken so far, once one is read: scans take several times as
        long as typeset PDFs, so the page's estimate goes by this score's own pace."""
        if self.reading_since is None or self.pages_done < 1:
            return None
        return (now - self.reading_since) / self.pages_done

    def report_files(self, exc: BaseException | None = None) -> dict[str, Path]:
        """The bundle (spec §11.3): the PDF, recognized MusicXML, the engine's own export and log.

        The engine's .omr book is left out: it is large, and a bundle over the email limit
        loses every attachment, the PDF included.
        """
        files = {"score.pdf": self.pdf} if self.pdf.exists() else {}
        if self.musicxml:
            files["score.musicxml"] = self.musicxml
        omr_dir = self.workdir / "omr"
        musicxml = self.omr.musicxml if self.omr else next(omr_dir.glob("*.corrected.musicxml"),
                                                            None)  # fmt: skip
        engine_log = self.omr.log if self.omr else getattr(exc, "log", None)
        if musicxml:
            files["recognized.musicxml"] = musicxml
        if self.edited:
            files["edited.musicxml"] = self.edited
        if engine_log:
            files["audiveris.log"] = engine_log
        for raw in self.omr.raw_outputs if self.omr else []:
            if raw.suffix == ".mxl":
                files[f"engine-{raw.parent.name}-{raw.name}"] = raw
        return files


class _JobProgress:
    """The OMR backend's progress hook for one job."""

    def __init__(self, job: Job, clock: Callable[[], float] = time.monotonic):
        self.job, self.clock = job, clock

    def pages(self, done: int, total: int) -> None:
        self.job.stage = Stage.RECOGNIZING
        if self.job.reading_since is None:
            self.job.reading_since = self.clock()
        self.job.pages_done, self.job.pages_total = done, total

    def cancelled(self) -> bool:
        return self.job.cancel.is_set()


class ReportSender:
    """Sends reports one at a time: the throttle is shared, and a report must not slow a job."""

    def __init__(self, reporter: Reporter | None = None):
        self.reporter = reporter or Reporter()
        self._lock = threading.Lock()
        self._count = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="report")

    @property
    def includes_pdf(self) -> bool:
        """The PDF travels only by email; the Discord ping is metadata only (spec §11.3)."""
        return self.reporter.cfg.email_enabled

    def send_now(self, report: ErrorReport, files: dict[str, Path]) -> ReportOutcome:
        with self._lock:
            return self.reporter.send(report, files)

    def send_later(self, job: Job, report: ErrorReport, files: dict[str, Path]) -> None:
        job.report = ReportStatus("sending", self.includes_pdf)
        with self._count:
            job.reports_in_flight += 1

        def run() -> None:
            try:
                outcome = self.send_now(report, files)
                job.report = ReportStatus("sent" if outcome.sent else "not_sent", outcome.emailed)
            except Exception:  # noqa: BLE001 - Reporter.send already catches; belt and braces
                log.exception("report for job %s failed", job.id)
                job.report = ReportStatus("not_sent", False)
            finally:
                with self._count:
                    job.reports_in_flight -= 1

        self._pool.submit(run)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=True)


class JobQueue:
    def __init__(
        self,
        cfg: WebConfig,
        backend: OmrBackend,
        reports: ReportSender,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.cfg = cfg
        self.backend = backend
        self.reports = reports
        self.clock = clock
        self._jobs: dict[str, Job] = {}
        # Two lanes, each with its own worker: scores the engine reads, which take minutes, and
        # scores that are already MusicXML (uploaded, from MIDI or a shared link), which take
        # seconds and so never wait behind a scan.
        self._waiting: deque[str] = deque()
        self._quick: deque[str] = deque()
        self._running: Job | None = None
        self._running_quick: Job | None = None
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._stopping = threading.Event()
        self._threads: list[threading.Thread] = []

    # --- lifecycle --------------------------------------------------------------------------

    def start(self, sweep_every_s: float = 15) -> None:
        self.cfg.work_root.mkdir(parents=True, exist_ok=True)
        for leftover in self.cfg.work_root.iterdir():
            if (leftover / JOB_MARKER).exists():
                shutil.rmtree(leftover, ignore_errors=True)
        self._threads = [
            threading.Thread(target=self._work, args=(False,), name="omr-worker", daemon=True),
            threading.Thread(target=self._work, args=(True,), name="score-worker", daemon=True),
            threading.Thread(
                target=self._janitor, args=(sweep_every_s,), name="janitor", daemon=True
            ),  # fmt: skip
        ]
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        self._stopping.set()
        with self._lock:
            for job in self._jobs.values():
                job.cancel.set()
            self._wake.notify_all()
        for thread in self._threads:
            thread.join(timeout=10)

    # --- requests ---------------------------------------------------------------------------

    def create(self, ip: str, filename: str) -> Job:
        """A job with its own folder; the caller writes the upload to job.pdf, then submits."""
        job_id = secrets.token_urlsafe(12)  # the job id is the only key to its files
        workdir = self.cfg.work_root / job_id
        workdir.mkdir(parents=True)
        (workdir / JOB_MARKER).touch()
        now = self.clock()
        return Job(id=job_id, ip=ip, filename=filename, workdir=workdir, created=now, touched=now)

    def submit(self, job: Job) -> None:
        with self._lock:
            self._jobs[job.id] = job
            self._lane(job).append(job.id)
            self._wake.notify_all()

    def discard(self, job: Job) -> None:
        """An upload that never became a job."""
        shutil.rmtree(job.workdir, ignore_errors=True)

    def get(self, job_id: str, touch: bool = True) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job and touch:
                job.touched = self.clock()
            return job

    def with_link(self, share_id: str) -> list[Job]:
        """Jobs that show this shared link: made from it, or opened from it."""
        with self._lock:
            return [job for job in self._jobs.values() if job.link == share_id]

    def position(self, job: Job) -> int:
        """1 = next to run in its lane; 0 = not waiting."""
        with self._lock:
            try:
                return self._lane(job).index(job.id) + 1
            except ValueError:
                return 0

    def waiting(self) -> int:
        with self._lock:
            return len(self._waiting) + len(self._quick)

    @property
    def busy(self) -> bool:
        return self._running is not None or self._running_quick is not None

    def _lane(self, job: Job) -> deque[str]:
        return self._quick if job.musicxml else self._waiting

    def close(self, job_id: str) -> None:
        """The page is going away. A reload within the grace period claims the job back."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job.closing_since = self.clock()

    def delete(self, job_id: str) -> bool:
        """Stop the job if it is still going, and delete it as soon as nothing uses it."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            self._cancel(job)
            job.deleted = True
        self.sweep()
        return True

    # --- the worker -------------------------------------------------------------------------

    def _work(self, quick: bool) -> None:
        lane = self._quick if quick else self._waiting
        slot = "_running_quick" if quick else "_running"
        while not self._stopping.is_set():
            with self._wake:
                while not lane and not self._stopping.is_set():
                    self._wake.wait(timeout=1)
                if self._stopping.is_set():
                    return
                job = self._jobs.get(lane.popleft())
                if job is None or job.cancel.is_set():
                    continue
                setattr(self, slot, job)
            try:
                self.run(job)
            finally:
                setattr(self, slot, None)

    def save_edit(self, job: Job, data: bytes) -> dict:
        """The user's corrected score, read again: from now on what the job plays, exports and
        shares. Returns the player's new payload.

        Raises MusicXmlError for a document that is not a score and NoVoicesError when the
        corrections leave nothing sung; the job is then as it was. Not queued: reading most
        scores again takes under a second, too little to wait behind a scan for.
        """
        with job.edit_lock:
            if parse_musicxml(data).find("part/measure") is None:
                raise MusicXmlError("This score has no measures.")
            draft = job.workdir / f"edited-{job.edits + 1}.musicxml"
            draft.write_bytes(data)
            try:
                analysis = analyze(draft, job.omr, fallback_title=title_from_filename(job.filename))
                if not analysis.score.voices:
                    raise NoVoicesError(", ".join(analysis.score.warnings) or "no sung notes")
            except BaseException:
                draft.unlink(missing_ok=True)
                raise
            payload = player_payload(analysis, job.filename)
            if job.shared:  # as in run(): the sharer's warnings, which a link's score lacks
                payload["warnings"] = job.shared.warnings
            previous, job.edited = job.edited, draft
            job.analysis, job.payload, job.edits = analysis, payload, job.edits + 1
            job.link = None  # a link made before carries the score without these corrections
            if previous:
                previous.unlink(missing_ok=True)
            return payload

    def run(self, job: Job) -> None:
        """Every stage of one job. Never raises: failures become the job's state and a report.

        A report is started before the job's final state is set, so a page that sees the job
        finish sees the report notice with it.
        """
        job.state, job.started = State.RUNNING, self.clock()
        job.stage = Stage.ANALYZING if job.musicxml else Stage.RENDERING
        try:
            score, timings = job.musicxml, {}
            if not score:
                found = self._find_pages(job) if job.video else None
                progress = _JobProgress(job, self.clock)
                job.omr = self.backend.recognize(job.pdf, job.workdir / "omr", progress)
                if found:
                    found.annotate(job.omr)
                score, timings = job.omr.musicxml, {"omr": job.omr.seconds}
            job.stage = Stage.ANALYZING
            analysis = analyze(
                score, job.omr, timings, fallback_title=title_from_filename(job.filename)
            )
            job.analysis = analysis
            if not analysis.score.voices:
                raise NoVoicesError(", ".join(analysis.score.warnings) or "no sung notes")
            job.stage = Stage.EXPORTING
            conversion = export_files(analysis, job.workdir / "midi")
            if not conversion.exports:
                raise NoVoicesError("no MIDI files were written")
            job.payload = player_payload(analysis, job.filename)
            if job.shared:  # what the sharer was told about the reading, which this one lacks
                job.payload["warnings"] = job.shared.warnings
            if analysis.needs_report:
                self._report(job, lambda: report_for_analysis(analysis))
            job.state = State.DONE
        except OmrCancelledError:
            job.state = State.CANCELLED
        except (InvalidPdfError, VideoError, MusicXmlError) as exc:  # the user's file: no report
            self._fail(job, exc.user_message)
        except NoVoicesError:
            self._report(job, lambda: report_for_analysis(job.analysis))
            self._fail(job, NO_VOICES)
        except OmrError as exc:
            self._report(job, partial(self._crash_report, job, exc), exc)
            self._fail(job, exc.user_message)
        except Exception as exc:  # noqa: BLE001 - any bug must still end the job cleanly
            log.exception("job %s failed while %s", job.id, job.stage)
            self._report(job, partial(self._crash_report, job, exc), exc)
            self._fail(job, STAGE_FAILURE.get(job.stage, OmrError.user_message))
        finally:
            job.finished = self.clock()

    def _find_pages(self, job: Job) -> VideoPdf:
        """The pages the job's video shows, as its PDF. The video goes once they are found."""
        job.stage = Stage.FINDING_PAGES

        def watched(seconds: float, total: float) -> None:
            if job.cancel.is_set():
                raise OmrCancelledError("cancelled while finding the pages in the video")
            job.watched = (seconds, total)

        def sharpened(done: int, total: int) -> None:
            if job.cancel.is_set():
                raise OmrCancelledError("cancelled while sharpening the video's pages")
            job.sharpened = (done, total)

        found = video_to_pdf(job.video, job.pdf, watched, sharpening=sharpened)
        job.pages_total = len(found.pages)
        job.video.unlink(missing_ok=True)
        job.stage = Stage.RENDERING
        return found

    def _fail(self, job: Job, message: str) -> None:
        job.error = message
        job.state = State.FAILED

    def _crash_report(self, job: Job, exc: BaseException) -> ErrorReport:
        stage = (job.stage or Stage.RENDERING).report_stage
        seconds = (self.clock() - job.started) if job.started else None
        return report_for_exception(exc, stage, pages=job.pages_total, seconds=seconds)

    def _report(
        self, job: Job, build: Callable[[], ErrorReport], exc: BaseException | None = None
    ) -> None:
        """Queue a report; a failure to build one is logged and never stops the job ending."""
        try:
            self.reports.send_later(job, build(), job.report_files(exc))
        except Exception:  # noqa: BLE001
            log.exception("could not build a report for job %s", job.id)

    # --- cleanup ----------------------------------------------------------------------------

    def _janitor(self, every_s: float) -> None:
        while not self._stopping.wait(every_s):
            try:
                self.sweep()
            except Exception:  # noqa: BLE001 - the janitor must keep running
                log.exception("sweep failed")

    def sweep(self) -> None:
        """Cancel jobs whose page left; delete finished ones nobody needs any more."""
        now = self.clock()
        session_s = self.cfg.session_minutes * 60
        gone: list[Job] = []
        with self._lock:
            for job in list(self._jobs.values()):
                closed = job.deleted or (
                    job.closing_since is not None
                    and job.touched <= job.closing_since
                    and now - job.closing_since >= self.cfg.close_grace_seconds
                )
                idle = now - job.touched
                if job.state in (State.QUEUED, State.RUNNING):
                    if closed or idle > self.cfg.abandon_seconds:
                        self._cancel(job)
                    continue
                if job.reports_in_flight:
                    continue  # a report still needs the PDF
                if closed or idle > session_s or job.state is State.CANCELLED:
                    gone.append(self._jobs.pop(job.id))
        for job in gone:
            shutil.rmtree(job.workdir, ignore_errors=True)

    def _cancel(self, job: Job) -> None:
        """Under the lock. A waiting job is dropped now; a running one stops at the next poll."""
        job.cancel.set()
        lane = self._lane(job)
        if job.id in lane:
            lane.remove(job.id)
            job.state = State.CANCELLED
