"""The HTTP API (spec §9): upload, queue and progress, the player's data, downloads, reports,
and shared links.

Everything lives under /api; the built frontend, when present, is served at /. A job's id is
the only key to it, as a link's id is to a shared score: there are no accounts (spec §9.1).

Downloads are written on request, so they follow the player: order, tempo and mix come in the
query string (spec §8.1 "the download uses the current mix").
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import pymupdf
from fastapi import (
    BackgroundTasks,
    FastAPI,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.types import Scope

from shasheetreader.core.midi import (
    Channel,
    Mix,
    file_names,
    sanitize,
    write_isolated,
    write_predominant,
)
from shasheetreader.core.midi_import import MidiError, midi_to_musicxml
from shasheetreader.core.normalize import (
    MAX_MUSICXML_BYTES,
    MusicXmlError,
    musicxml_bytes,
    parse_musicxml,
)
from shasheetreader.omr.audiveris import AudiverisBackend, find_audiveris
from shasheetreader.omr.base import InvalidPdfError, OmrBackend
from shasheetreader.pipeline import Order, export_files, title_from_filename
from shasheetreader.reporting.report import UserNote
from shasheetreader.reporting.service import PDF_NOTICE, Reporter, report_for_user
from shasheetreader.video.frames import VideoError, is_video, probe
from shasheetreader.web.config import WebConfig
from shasheetreader.web.jobs import Job, JobQueue, NoVoicesError, ReportSender, State
from shasheetreader.web.ratelimit import RateLimiter, client_ip
from shasheetreader.web.shares import ShareError, Shares, SupabaseStore

log = logging.getLogger(__name__)

CHUNK = 1 << 20
MIN_TEMPO, MAX_TEMPO = 20.0, 300.0
MAX_VOLUME = 1.5  # a little above the featured level, for a quiet voice the user wants louder


def check_pdf(path: Path) -> int:
    """Cheap upload-time check, so a wrong file is refused before it queues. Returns pages."""
    with path.open("rb") as fh:
        if b"%PDF-" not in fh.read(1024):
            raise InvalidPdfError("no %PDF- header")
    try:
        doc = pymupdf.open(path)
    except Exception as exc:  # noqa: BLE001 - pymupdf raises several unrelated types
        raise InvalidPdfError(f"cannot open: {exc}") from exc
    with doc:
        if doc.needs_pass:
            raise InvalidPdfError("password-protected")
        if doc.page_count == 0:
            raise InvalidPdfError("no pages")
        return doc.page_count


def check_video(path: Path, max_minutes: float) -> None:
    """Upload-time check of a video: one that opens, with a picture, not too long to watch."""
    info = probe(path)
    if not info.width or not info.height:
        raise VideoError("This file has no picture in it, only sound.")
    if max_minutes and info.seconds > max_minutes * 60:
        raise VideoError(
            f"This video is {info.seconds / 60:.0f} minutes long; videos of up to "
            f"{max_minutes:g} minutes can be read."
        )


MUSICXML_SUFFIXES = (".musicxml", ".xml", ".mxl")


def is_musicxml(path: Path) -> bool:
    return path.suffix.lower() in MUSICXML_SUFFIXES


def check_musicxml(upload: Path, dest: Path) -> Path:
    """Upload-time check of MusicXML: a score with music in it. Written to `dest` as plain
    MusicXML, unpacked if it came compressed, for the pipeline and the page's engraver."""
    data = musicxml_bytes(upload)
    if parse_musicxml(data).find("part/measure") is None:
        raise MusicXmlError("This MusicXML file has no music in it.")
    dest.write_bytes(data)
    upload.unlink()
    return dest


MIDI_SUFFIXES = (".mid", ".midi")


def is_midi(path: Path) -> bool:
    return path.suffix.lower() in MIDI_SUFFIXES


def check_midi(upload: Path, dest: Path) -> Path:
    """Upload-time reading of MIDI: written out as MusicXML, which the job then reads like
    any MusicXML upload."""
    dest.write_bytes(midi_to_musicxml(upload.read_bytes()))
    upload.unlink()
    return dest


GONE_LINK = "This link has expired or was taken down."


class TakeDownIn(BaseModel):
    token: str = Field(..., min_length=1, max_length=100)


class UserReportIn(BaseModel):
    note: str = Field("", max_length=2000)
    measure: int | None = Field(None, ge=0, le=1_000_000)
    voice: str = Field("", max_length=100)


def create_app(
    cfg: WebConfig | None = None,
    backend: OmrBackend | None = None,
    reporter: Reporter | None = None,
    shares: Shares | None = None,
) -> FastAPI:
    cfg = cfg or WebConfig.from_env()
    if shares is None and cfg.sharing:
        shares = Shares(SupabaseStore(cfg.supabase_url, cfg.supabase_secret_key), cfg.share_days)
    backend = backend or AudiverisBackend(
        timeout_s=cfg.omr_timeout_seconds, seconds_per_page=cfg.omr_seconds_per_page
    )
    reports = ReportSender(reporter)
    queue = JobQueue(cfg, backend, reports)
    uploads = RateLimiter(cfg.uploads_per_hour)
    links_made = RateLimiter(cfg.shares_per_hour)
    links_opened = RateLimiter(cfg.link_opens_per_hour)
    edits_saved = RateLimiter(cfg.edits_per_hour)
    chain_lengths: set[int] = set()  # logged once each, to check FORWARDED_HOPS behind a proxy

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        queue.start()
        if shares:  # say in the log at once whether the project is set up right
            threading.Thread(target=check_shares, name="shares-check", daemon=True).start()
        try:
            yield
        finally:
            queue.stop()
            reports.shutdown()

    app = FastAPI(title="shasheetreader", lifespan=lifespan, docs_url="/api/docs",
                  openapi_url="/api/openapi.json", redoc_url=None)  # fmt: skip
    app.add_middleware(GZipMiddleware, minimum_size=2048)
    if cfg.allowed_origins:  # a page on another site, such as the GitHub Pages front
        app.add_middleware(CORSMiddleware, allow_origins=list(cfg.allowed_origins),
                           allow_methods=["GET", "POST", "PUT", "DELETE"],
                           allow_headers=["Content-Type"], max_age=600)  # fmt: skip
    app.state.queue = queue
    app.state.cfg = cfg
    app.state.shares = shares
    app.state.reports = reports

    def check_shares() -> None:
        try:
            shares.store.check()
        except ShareError as exc:
            log.error("shared links are set up but do not work: %s", exc)
            return
        log.info("shared links: ready")
        shares.sweep(force=True)

    def ip_of(request: Request) -> str:
        return client_ip(request.client.host if request.client else None,
                         request.headers.get("x-forwarded-for"), cfg.forwarded_hops)  # fmt: skip

    def limited(limiter: RateLimiter, ip: str, what: str) -> None:
        wait = limiter.check(ip)
        if wait:
            minutes = max(1, round(wait / 60))
            raise HTTPException(
                429,
                f"That's a lot of {what} for one hour. Please try again in {minutes} minutes.",
                headers={"Retry-After": str(int(wait))},
            )

    def sharing() -> Shares:
        if shares is None:
            raise HTTPException(404, "Shared links are not set up on this server.")
        return shares

    def job_or_404(job_id: str) -> Job:
        job = queue.get(job_id)
        if job is None:
            raise HTTPException(404, "This score is no longer here. Please upload it again.")
        return job

    def finished(job_id: str) -> Job:
        job = job_or_404(job_id)
        if job.state is not State.DONE or job.analysis is None:
            raise HTTPException(409, "This score is not ready yet.")
        return job

    def status(job: Job) -> dict:
        report = None
        if job.report:
            report = {
                "state": job.report.state,
                "notice": PDF_NOTICE if job.report.pdf_included else None,
            }
        video = None
        if job.video:  # seconds of the video looked at, then pages sharpened, while it is read
            watched, total = job.watched or (0.0, None)
            sharpened = job.sharpened and {"done": job.sharpened[0], "total": job.sharpened[1]}
            video = {"watched": watched, "total": total, "sharpened": sharpened}
        return {
            "id": job.id,
            "filename": job.filename,
            "state": job.state,
            "stage": job.stage,
            "position": queue.position(job),
            "pages": {"done": job.pages_done, "total": job.pages_total},
            "source": job.source,
            "video": video,
            "seconds_per_page": job.seconds_per_page(queue.clock()),
            "error": job.error,
            "report": report,
            "sharing": shares is not None,
            "link": job.link,
        }

    @app.get("/api/health")
    def health() -> dict:
        omr_ready = not isinstance(backend, AudiverisBackend) or bool(
            backend.executable or find_audiveris()
        )
        return {"ok": True, "omr": omr_ready, "waiting": queue.waiting(), "busy": queue.busy}

    @app.post("/api/jobs", status_code=201)
    def upload(request: Request, file: Annotated[UploadFile, File()]) -> dict:
        forwarded = request.headers.get("x-forwarded-for")
        ip = client_ip(request.client.host if request.client else None, forwarded,
                       cfg.forwarded_hops)  # fmt: skip
        hops = len([a for a in (forwarded or "").split(",") if a.strip()])
        if hops not in chain_lengths and len(chain_lengths) < 8:
            chain_lengths.add(hops)  # a count only: addresses are not logged
            log.info("upload with %d X-Forwarded-For address(es); FORWARDED_HOPS=%d",
                     hops, cfg.forwarded_hops)  # fmt: skip
        limit = cfg.max_upload_mb * CHUNK
        declared = int(request.headers.get("content-length") or 0)
        if limit and declared > limit + CHUNK:  # the form's own bytes ride along
            raise HTTPException(413, f"This file is larger than {cfg.max_upload_mb:g} MB.")
        limited(uploads, ip, "scores")
        name = Path(file.filename or "score.pdf").name[:200]
        job = queue.create(ip, name)
        suffix, target = Path(name).suffix.lower(), job.pdf
        if is_video(Path(name)):
            job.video = target = job.workdir / f"video{suffix}"
        elif is_musicxml(Path(name)) or is_midi(Path(name)):
            target = job.workdir / f"upload{suffix}"
        try:
            size = 0
            with target.open("wb") as out:
                while chunk := file.file.read(CHUNK):
                    size += len(chunk)
                    if limit and size > limit:
                        raise HTTPException(
                            413, f"This file is larger than {cfg.max_upload_mb:g} MB."
                        )
                    out.write(chunk)
            if job.video:
                check_video(job.video, cfg.max_video_minutes)
            elif target != job.pdf:
                check = check_midi if is_midi(target) else check_musicxml
                job.musicxml = check(target, job.workdir / "score.musicxml")
            else:
                job.pages_total = check_pdf(job.pdf)
        except (InvalidPdfError, VideoError, MusicXmlError, MidiError) as exc:
            queue.discard(job)
            raise HTTPException(400, exc.user_message) from exc
        except BaseException:
            queue.discard(job)
            raise
        queue.submit(job)
        return status(job)

    @app.get("/api/jobs/{job_id}")
    def job_status(job_id: str) -> dict:
        return status(job_or_404(job_id))

    @app.delete("/api/jobs/{job_id}", status_code=204)
    def delete_job(job_id: str) -> Response:
        if not queue.delete(job_id):
            raise HTTPException(404, "No such score.")
        return Response(status_code=204)

    @app.post("/api/jobs/{job_id}/close", status_code=204)
    def close_job(job_id: str) -> Response:
        """For navigator.sendBeacon when the page goes away; a reload can still reclaim it."""
        queue.close(job_id)
        return Response(status_code=204)

    @app.get("/api/jobs/{job_id}/player")
    def player(job_id: str) -> dict:
        return finished(job_id).payload

    @app.get("/api/jobs/{job_id}/score.musicxml")
    def score_musicxml(job_id: str) -> FileResponse:
        """The recognized score for Verovio to engrave (spec §9.2), as last corrected. Named,
        so it downloads as a file from a page on another site, which may not name it itself."""
        job = finished(job_id)
        title = job.payload.get("title") or title_from_filename(job.filename)
        return FileResponse(job.score, media_type="application/vnd.recordare.musicxml+xml",
                            filename=f"{sanitize(title)}.musicxml")  # fmt: skip

    @app.put("/api/jobs/{job_id}/score.musicxml")
    async def save_score(job_id: str, request: Request) -> dict:
        """The score as the user corrected it in the editor, whole: read again, and from now on
        what the player plays and the downloads and shared links hold. Returns the player."""
        job = finished(job_id)
        too_large = HTTPException(413, "This score is too large to save.")
        if int(request.headers.get("content-length") or 0) > MAX_MUSICXML_BYTES:
            raise too_large
        limited(edits_saved, ip_of(request), "saved changes")
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_MUSICXML_BYTES:
                raise too_large
        try:
            return await run_in_threadpool(queue.save_edit, job, bytes(data))
        except MusicXmlError as exc:
            raise HTTPException(400, exc.user_message) from exc
        except NoVoicesError as exc:
            raise HTTPException(
                422,
                "After these changes no part is sung, so they were not saved. "
                "Check the part names.",
            ) from exc
        except FileNotFoundError as exc:  # the job was removed meanwhile
            raise HTTPException(
                404, "This score is no longer here. Please upload it again."
            ) from exc

    def options(job: Job, order: str, tempo: float | None, featured: int | None,
                vol: str | None, pan: str | None) -> tuple[Order, float, Mix]:  # fmt: skip
        voices = job.analysis.score.voices
        bpm = tempo or job.analysis.score.tempo_bpm
        if not MIN_TEMPO <= bpm <= MAX_TEMPO:
            raise HTTPException(422, f"Tempo must be {MIN_TEMPO:g}-{MAX_TEMPO:g} BPM.")
        mix = Mix.default(voices)
        if featured is not None:
            if not 0 <= featured < len(voices):
                raise HTTPException(422, "No such voice to feature.")
            mix = Mix.default(voices, featured=voices[featured].voice_id)
        if vol is not None or pan is not None:
            volumes = _floats(vol, len(voices), 0.0, MAX_VOLUME, "vol")
            pans = _floats(pan, len(voices), -1.0, 1.0, "pan")
            for i, voice in enumerate(voices):
                old = mix.channels[voice.voice_id]
                mix.channels[voice.voice_id] = Channel(
                    volumes[i] if volumes else old.volume, pans[i] if pans else old.pan
                )
        return Order(order), bpm, mix

    def scratch(job: Job) -> Path:
        """A folder for one download, inside the job's so session cleanup catches leftovers."""
        root = job.workdir / "downloads"
        root.mkdir(exist_ok=True)
        return Path(tempfile.mkdtemp(dir=root))

    @app.get("/api/jobs/{job_id}/midi/{voice}/{kind}")
    def midi(
        job_id: str,
        voice: int,
        kind: Literal["isolated", "predominant"],
        order: Literal["performed", "written"] = "performed",
        tempo: Annotated[float | None, Query()] = None,
        featured: Annotated[int | None, Query()] = None,
        vol: Annotated[str | None, Query()] = None,
        pan: Annotated[str | None, Query()] = None,
    ) -> FileResponse:
        job = finished(job_id)
        analysis = job.analysis
        if not 0 <= voice < len(analysis.score.voices):
            raise HTTPException(404, "No such voice.")
        the_order, bpm, mix = options(job, order, tempo, featured, vol, pan)
        target = analysis.score.voices[voice]
        name = file_names(analysis.score, target)[0 if kind == "isolated" else 1]
        folder = scratch(job)
        events, measures = analysis.events(the_order), analysis.measures(the_order)
        if kind == "isolated":
            own = [e for e in events if e.voice_id == target.voice_id]
            write_isolated(folder / name, target, own, measures, bpm)
        else:
            write_predominant(folder / name, analysis.score, target, events, measures, bpm, mix)
        return FileResponse(folder / name, media_type="audio/midi", filename=name,
                            background=BackgroundTask(shutil.rmtree, folder, True))  # fmt: skip

    @app.get("/api/jobs/{job_id}/all.zip")
    def download_all(
        job_id: str,
        order: Literal["performed", "written"] = "performed",
        tempo: Annotated[float | None, Query()] = None,
        featured: Annotated[int | None, Query()] = None,
        vol: Annotated[str | None, Query()] = None,
        pan: Annotated[str | None, Query()] = None,
    ) -> FileResponse:
        job = finished(job_id)
        the_order, bpm, mix = options(job, order, tempo, featured, vol, pan)
        folder = scratch(job)
        conversion = export_files(job.analysis, folder, the_order, bpm, mix)
        if conversion.zip_path is None:
            shutil.rmtree(folder, ignore_errors=True)
            raise HTTPException(500, "The MIDI files could not be written.")
        return FileResponse(conversion.zip_path, media_type="application/zip",
                            filename=conversion.zip_path.name,
                            background=BackgroundTask(shutil.rmtree, folder, True))  # fmt: skip

    @app.post("/api/jobs/{job_id}/report")
    def user_report(job_id: str, body: UserReportIn) -> dict:
        """Report error (spec §9.2): the user's note, measure and voice, with the PDF."""
        job = job_or_404(job_id)
        if job.state in (State.QUEUED, State.RUNNING):
            raise HTTPException(409, "Please wait until the score has been read.")
        if job.user_reports >= cfg.user_reports_per_job:
            raise HTTPException(429, "Thanks — we already have your reports for this score.")
        job.user_reports += 1
        text = body.note.strip()
        if job.shared:  # so a score shared without the right to can be taken down
            text = f"{text}\n\n(Opened from shared link {job.shared.id}.)".strip()
        if job.edits:  # the corrections ride along as edited.musicxml
            text = f"{text}\n\n(Corrected in the editor before this report.)".strip()
        note = UserNote(note=text, measure=body.measure, voice=body.voice.strip())
        outcome = reports.send_now(report_for_user(note, job.omr), job.report_files())
        return {
            "sent": outcome.sent,
            "notice": PDF_NOTICE if outcome.emailed else None,
            "report_id": outcome.report_id if outcome.sent else None,
        }

    @app.post("/api/jobs/{job_id}/share")
    def share(job_id: str, request: Request, background: BackgroundTasks) -> dict:
        """A link to this score that anyone can open, and the token that takes it down."""
        store = sharing()
        job = finished(job_id)
        if job.link:  # made already, or opened from one: the same link again
            return {"id": job.link, "token": None, "days": cfg.share_days}
        limited(links_made, ip_of(request), "shared links")
        score = job.score
        title = job.payload.get("title") or title_from_filename(job.filename)
        try:
            link, token = store.make(title, job.filename, job.source, job.payload["warnings"],
                                     score.read_bytes())  # fmt: skip
        except ShareError as exc:
            log.warning("could not share job %s: %s", job.id, exc)
            raise HTTPException(503, exc.user_message) from exc
        job.link = link
        background.add_task(store.sweep)
        return {"id": link, "token": token, "days": cfg.share_days}

    @app.post("/api/shared/{share_id}", status_code=201)
    def open_link(share_id: str, request: Request, background: BackgroundTasks) -> dict:
        """Open a shared score: it is read again as MusicXML, in seconds, as a job of its own."""
        store = sharing()
        ip = ip_of(request)
        limited(links_opened, ip, "shared scores")
        try:
            found = store.open(share_id)
        except ShareError as exc:
            log.warning("could not open shared link %s: %s", share_id, exc)
            raise HTTPException(503, exc.user_message) from exc
        if found is None:
            raise HTTPException(404, GONE_LINK)
        shared, musicxml = found
        job = queue.create(ip, shared.filename)
        job.musicxml = job.workdir / "score.musicxml"
        job.musicxml.write_bytes(musicxml)
        job.shared, job.link = shared, shared.id
        queue.submit(job)
        background.add_task(store.sweep)
        return status(job)

    @app.delete("/api/shared/{share_id}", status_code=204)
    def take_down(share_id: str, body: TakeDownIn) -> Response:
        """Stop sharing: only with the token given when the link was made."""
        store = sharing()
        try:
            removed = store.take_down(share_id, body.token)
        except ShareError as exc:
            log.warning("could not take down shared link %s: %s", share_id, exc)
            raise HTTPException(503, exc.user_message) from exc
        if removed is None:
            raise HTTPException(404, GONE_LINK)
        if not removed:
            raise HTTPException(403, "This link was made in another browser.")
        for job in queue.with_link(share_id):
            job.link = None
        return Response(status_code=204)

    if cfg.static_dir and cfg.static_dir.is_dir():
        app.mount("/", Frontend(cfg.static_dir), name="frontend")

    return app


class Frontend(StaticFiles):
    """The built frontend. Files in assets/ carry a hash of their content in their names, so a
    browser may keep them for good. Everything else (index.html) it checks each time, so after a
    new version is deployed no page starts from an index that names assets no longer here."""

    def __init__(self, directory: Path) -> None:
        super().__init__(directory=directory, html=True)
        self.assets = (directory / "assets").resolve()

    def file_response(self, full_path: os.PathLike[str] | str, stat_result: os.stat_result,
                      scope: Scope, status_code: int = 200) -> Response:  # fmt: skip
        response = super().file_response(full_path, stat_result, scope, status_code)
        hashed = Path(full_path).resolve().is_relative_to(self.assets)
        response.headers["cache-control"] = (
            "public, max-age=31536000, immutable" if hashed else "no-cache"
        )
        return response


def _floats(raw: str | None, count: int, low: float, high: float, name: str) -> list[float]:
    """ "1,0.5,0.5" -> one value per voice, each within [low, high]; None when not given."""
    if raw is None:
        return []
    try:
        values = [float(v) for v in raw.split(",")]
    except ValueError as exc:
        raise HTTPException(422, f"{name} must be numbers separated by commas.") from exc
    if len(values) != count:
        raise HTTPException(422, f"{name} needs one value per voice ({count}).")
    if not all(low <= v <= high for v in values):
        raise HTTPException(422, f"{name} values must be between {low:g} and {high:g}.")
    return values
