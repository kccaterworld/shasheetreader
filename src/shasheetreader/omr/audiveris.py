"""Audiveris OMR backend: validate the PDF, run Audiveris, repair its output, report warnings."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from xml.etree import ElementTree as ET

import pymupdf

from shasheetreader.omr.audiveris_collation import CollationError, join_movements
from shasheetreader.omr.audiveris_postprocess import (
    PostprocessReport,
    movement_files,
    postprocess,
    read_mxl,
)
from shasheetreader.omr.base import (
    InvalidPdfError,
    OmrCancelledError,
    OmrFailedError,
    OmrNotInstalledError,
    OmrOutOfMemoryError,
    OmrResult,
    OmrTimeoutError,
    OmrWarning,
    Progress,
    WarningKind,
)
from shasheetreader.omr.dewarp import render_gray, straighten_page

# Measured on the Mutopia corpus: 400 DPI is needed to see small dots and clef parts.
PDF_RESOLUTION = "org.audiveris.omr.image.ImageLoading.pdfResolution"
DEFAULT_CONSTANTS = {
    PDF_RESOLUTION: "400",
    "org.audiveris.omr.text.Language.defaultSpecification": "eng+deu+lat",
}
# Java heap for Audiveris. Its launcher allows 8 GB, so the heap grows lazily and a
# memory-capped process is killed instead of collecting garbage. With 1.5 GB a 27-page score
# peaked at 1.7 GB resident (2.5 GB uncapped) at the same speed.
DEFAULT_HEAP_MB = 1536


# Audiveris drops a sheet whose image is over 20 million pixels ("Too large image"). Phone
# screenshots placed at 72 DPI on 16-34 inch pages hit it at 400 DPI (55-123 MP) and lost every
# page, while holding only 2-4 MP of real detail. Such pages are shrunk to fit before reading.
# Lowering the resolution for the whole book instead fails when page sizes are mixed: the same
# screenshots placed at 216 DPI on other pages then render with staff lines 8 pixels apart,
# which Audiveris also refuses.
MAX_SHEET_PIXELS = 20_000_000
PIXEL_HEADROOM = 0.9


def fit_scale(page_sq_in: float, dpi: int) -> float:
    """How much to shrink a page so it renders within Audiveris's pixel limit at dpi (1: as is)."""
    if page_sq_in <= 0:
        return 1.0
    return min(1.0, (MAX_SHEET_PIXELS * PIXEL_HEADROOM / (page_sq_in * dpi**2)) ** 0.5)


@dataclass
class Prepared:
    """What prepare_pages changed: 1-based page numbers."""

    shrunk: list[int] = field(default_factory=list)
    straightened: list[int] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.shrunk or self.straightened)


def prepare_pages(
    pdf: Path,
    dest: Path,
    dpi: int,
    scanned: list[int],
    cancelled: Callable[[], bool] = lambda: False,
) -> Prepared:
    """Write pdf to dest as Audiveris should read it, and say what changed.

    A page too large to render at dpi is shrunk to fit. A scanned page whose staves bend, or
    whose barlines slant, is replaced by a straightened image of it, at the size Audiveris would
    render it (a little wider if squaring it up needed the room). Other pages are copied
    untouched.
    """
    done = Prepared()
    with pymupdf.open(pdf) as src, pymupdf.open() as out:
        for number, page in enumerate(src, start=1):
            if cancelled():
                raise OmrCancelledError("cancelled while preparing pages")
            scale = fit_scale(page.rect.width * page.rect.height / 72**2, dpi)
            size = pymupdf.Rect(0, 0, page.rect.width * scale, page.rect.height * scale)
            if number in scanned:
                image = render_gray(page, dpi * scale / 72)
                straight, warp = straighten_page(image)
                if warp.changed:
                    h, w = straight.shape
                    pix = pymupdf.Pixmap(pymupdf.csGRAY, w, h, straight.tobytes(), 0)
                    # Exactly one image pixel per rendered pixel at dpi.
                    new = out.new_page(width=w * 72 / dpi, height=h * 72 / dpi)
                    new.insert_image(new.rect, pixmap=pix)
                    done.straightened.append(number)
                    continue
            if scale >= 1:
                out.insert_pdf(src, from_page=number - 1, to_page=number - 1)
                continue
            fitted = out.new_page(width=size.width, height=size.height)
            fitted.show_pdf_page(fitted.rect, src, number - 1)
            done.shrunk.append(number)
        if done:
            out.save(dest, deflate=True)  # straightened pages are raw pixels otherwise
    return done


def heap_from_env() -> int | None:
    """AUDIVERIS_HEAP_MB, or the default; 0 keeps the launcher's own setting."""
    value = int(os.environ.get("AUDIVERIS_HEAP_MB", DEFAULT_HEAP_MB))
    return value or None


# Audiveris holds every sheet in memory while it exports a book. 27 pages peaked at 1.7 GB with
# the heap above; 61 pages did not fit in 2 GB at all. Longer PDFs are read in batches.
DEFAULT_BATCH_PAGES = 20


def batch_pages_from_env() -> int:
    """AUDIVERIS_BATCH_PAGES, or the default."""
    return max(1, int(os.environ.get("AUDIVERIS_BATCH_PAGES", DEFAULT_BATCH_PAGES)))


def page_batches(pages: int, size: int) -> list[tuple[int, int]]:
    """Inclusive 1-based page ranges of at most size pages, as even as possible (61, 20 ->
    16 + 15 + 15 + 15), so no batch is a lonely last page."""
    count = -(-pages // size)
    base, extra = divmod(pages, count)
    ranges, first = [], 1
    for k in range(count):
        last = first + base + (1 if k < extra else 0) - 1
        ranges.append((first, last))
        first = last + 1
    return ranges


def extract_pages(pdf: Path, first: int, last: int, dest: Path) -> None:
    """Write pages first..last (1-based, inclusive) of pdf to dest."""
    with pymupdf.open(pdf) as src, pymupdf.open() as part:
        part.insert_pdf(src, from_page=first - 1, to_page=last - 1)
        part.save(dest)


_REPO_TOOL = Path(__file__).resolve().parents[3] / "tools/audiveris/opt/audiveris/bin/Audiveris"
_LOG_LINE = re.compile(r"^(WARN|ERROR)\s+\[[^\]]*\]\s+\S+\s+\d+\s+\|\s+(.*)$")
# Audiveris logs each step of each sheet; PAGE is the last step, so one line per finished page.
_PAGE_DONE = re.compile(rb"StepMonitoring\s+\d+\s+\|\s+PAGE\s*$", re.MULTILINE)
# A sheet Audiveris could not read at all: "No regularly spaced lines found" on a cover, say.
_SHEET_FAILED = re.compile(
    r"^WARN\s+\[[^\]#]*#(\d+)\]\s+Book\s+\d+\s+\|\s+Error processing stub", re.MULTILINE
)
POLL_S = 0.5  # how often a running engine is checked for progress, cancellation and time


def find_audiveris() -> Path | None:
    """$AUDIVERIS_BIN, then the repo's tools/ install, then Audiveris on PATH."""
    candidates = [os.environ.get("AUDIVERIS_BIN"), str(_REPO_TOOL)]
    candidates += [shutil.which("Audiveris"), shutil.which("audiveris")]
    for c in candidates:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return Path(c)
    return None


def launch_command(exe: Path, heap_mb: int | None) -> list[str]:
    """The command that starts Audiveris, with its Java heap capped at heap_mb if given.

    The packaged launcher hard-codes -Xmx8G in lib/app/Audiveris.cfg, so the JVM lets its heap
    grow towards 8 GB before collecting garbage and a memory-capped process is killed instead.
    With a heap size, run the bundled Java directly with the launcher's own classpath and
    options. Anything that isn't a packaged install is run as is.
    """
    root = exe.resolve().parent.parent
    cfg, java = root / "lib/app" / f"{exe.name}.cfg", root / "lib/runtime/bin/java"
    if heap_mb is None or not (cfg.is_file() and java.is_file()):
        return [str(exe)]
    app_dir = str(cfg.parent)
    main, classpath, options = None, [], []
    for line in cfg.read_text().splitlines():
        key, _, value = line.partition("=")
        value = value.replace("$APPDIR", app_dir)
        if key == "app.mainclass":
            main = value
        elif key == "app.classpath":
            classpath.append(value)
        elif key == "java-options" and not value.startswith("-Xmx"):
            options.append(value)
    if main is None:
        return [str(exe)]
    return [str(java), *options, f"-Xmx{heap_mb}m", "-cp", os.pathsep.join(classpath), main]


@dataclass
class PdfInfo:
    pages: int
    scanned_pages: list[int]  # 1-based pages that look like images rather than vector notation
    largest_page_sq_in: float = 0.0


def inspect_pdf(pdf: Path) -> PdfInfo:
    try:
        doc = pymupdf.open(pdf)
    except Exception as exc:  # noqa: BLE001 - pymupdf raises several unrelated types
        raise InvalidPdfError(f"cannot open {pdf.name}: {exc}") from exc
    with doc:
        if not doc.is_pdf:
            raise InvalidPdfError(f"{pdf.name} is not a PDF")
        if doc.needs_pass:
            raise InvalidPdfError(f"{pdf.name} is password-protected")
        if doc.page_count == 0:
            raise InvalidPdfError(f"{pdf.name} has no pages")
        scanned, largest = [], 0.0
        for number, page in enumerate(doc, start=1):
            # Typeset notation is drawn as vector paths; a scan is one big image with few paths.
            if page.get_images() and len(page.get_drawings()) < 20:
                scanned.append(number)
            largest = max(largest, page.rect.width * page.rect.height / 72**2)
        return PdfInfo(doc.page_count, scanned, largest)


def _log_warnings(log_text: str) -> list[OmrWarning]:
    warnings, seen = [], set()
    for line in log_text.splitlines():
        match = _LOG_LINE.match(line.strip())
        if not match:
            continue
        level, message = match.groups()
        if "no recognized header clef" in message:
            kind = WarningKind.MISSING_CLEF
        elif message.startswith("Error visiting") or level == "ERROR":
            kind = WarningKind.ENGINE_EXPORT_ERROR
        else:
            kind = WarningKind.ENGINE_WARNING
        if (kind, message) not in seen:
            seen.add((kind, message))
            warnings.append(OmrWarning(kind, message))
    return warnings


def _repair_warnings(r: PostprocessReport) -> list[OmrWarning]:
    # A movement kept as exported loses nothing but may split a voice across parts: report it.
    out = [OmrWarning(WarningKind.COLLATION_FAILED, msg) for msg in r.collation_failures]
    for fix in r.time_signature_fixes:
        out.append(
            OmrWarning(
                WarningKind.TIME_SIGNATURE_REPAIRED,
                f"measure {fix.measure}: time signature {fix.old} -> {fix.new}",
            )
        )
    if r.octave_staves:
        out.append(
            OmrWarning(
                WarningKind.OCTAVE_CLEF_APPLIED,
                f"{len(r.octave_staves)} staff(s) read as octave-treble clef, "
                f"{r.notes_lowered} notes lowered",
            )
        )
    if r.rhythm_notes_fixed or r.measures_padded:
        out.append(
            OmrWarning(
                WarningKind.MEASURE_DURATION_REPAIRED,
                f"{r.rhythm_notes_fixed} note durations repaired, "
                f"{r.measures_padded} measures padded",
            )
        )
    if r.notes_trimmed:
        out.append(
            OmrWarning(
                WarningKind.NOTES_DISCARDED,
                f"{r.notes_trimmed} notes dropped from overfull measures",
            )
        )
    return out


def _write_raw(mxls: list[Path], dest: Path) -> None:
    """Audiveris's own export, movements joined: parts may be split per system, nothing lost."""
    joined, _ = join_movements([read_mxl(m) for m in mxls])
    ET.ElementTree(joined).write(dest, encoding="utf-8", xml_declaration=True)


@dataclass
class AudiverisBackend:
    executable: Path | None = None
    constants: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_CONSTANTS))
    timeout_s: float = 900
    command_prefix: list[str] = field(default_factory=list)  # e.g. a memory-capping wrapper
    heap_mb: int | None = field(default_factory=heap_from_env)
    batch_pages: int = field(default_factory=batch_pages_from_env)
    name: str = "audiveris"

    def recognize(self, pdf: Path, workdir: Path, progress: Progress | None = None) -> OmrResult:
        info = inspect_pdf(pdf)
        exe = self.executable or find_audiveris()
        if exe is None:
            raise OmrNotInstalledError("Audiveris not found (set AUDIVERIS_BIN)")
        workdir.mkdir(parents=True, exist_ok=True)
        start = time.monotonic()
        source, notes = self._prepared(pdf, info, workdir, progress)
        constants = self.constants
        ranges = page_batches(info.pages, self.batch_pages)
        out = workdir / f"{pdf.stem}.corrected.musicxml"
        if progress:
            progress.pages(0, info.pages)
        if len(ranges) == 1:
            pages = _Pages(progress, 0, info.pages)
            batch = self._read(exe, source, workdir, out, self.timeout_s, pages, constants)
            warnings, raw, log = batch.warnings, batch.raw_outputs, batch.log
        else:
            # Audiveris loads every sheet back into memory to export a book, so memory grows
            # with the page count. Long PDFs are read in batches, each in its own process.
            warnings, raw, scores, logs = [], [], [], []
            for first, last in ranges:
                folder = workdir / f"pages-{first:03d}-{last:03d}"
                folder.mkdir(exist_ok=True)
                part = folder / pdf.name
                extract_pages(source, first, last, part)
                left = self.timeout_s - (time.monotonic() - start)
                pages = _Pages(progress, first - 1, info.pages)
                batch = self._read(exe, part, folder, folder / out.name, left, pages, constants)
                warnings += [
                    replace(w, message=f"pages {first}-{last}: {w.message}") for w in batch.warnings
                ]
                raw += batch.raw_outputs
                scores.append(batch.musicxml)
                logs.append((first, last, batch.log))
            joined, _ = join_movements([ET.parse(s).getroot() for s in scores])
            ET.ElementTree(joined).write(out, encoding="utf-8", xml_declaration=True)
            log = workdir / "audiveris.log"
            log.write_text(
                "".join(
                    f"===== pages {first}-{last} =====\n{path.read_text(errors='replace')}"
                    for first, last, path in logs
                )
            )
            warnings.append(
                OmrWarning(
                    WarningKind.ENGINE_WARNING,
                    f"read in {len(ranges)} batches of at most {self.batch_pages} pages; joined",
                )
            )
        warnings += notes
        warnings += [
            OmrWarning(WarningKind.SCANNED_PAGES, "page looks scanned", page=p)
            for p in info.scanned_pages
        ]
        return OmrResult(
            musicxml=out,
            raw_outputs=raw,
            log=log,
            pages=info.pages,
            seconds=time.monotonic() - start,
            warnings=warnings,
        )

    def _read(
        self,
        exe: Path,
        pdf: Path,
        workdir: Path,
        out: Path,
        timeout_s: float,
        pages: _Pages,
        constants: dict[str, str],
    ) -> OmrResult:
        """One Audiveris process over one PDF, repaired into out."""
        if timeout_s <= 0:
            raise OmrTimeoutError(f"Audiveris exceeded {self.timeout_s:.0f} s")
        log = workdir / "audiveris.log"
        cmd = [*self.command_prefix, *launch_command(exe, self.heap_mb)]
        cmd += ["-batch", "-transcribe", "-export"]
        for key, value in constants.items():
            cmd += ["-constant", f"{key}={value}"]
        cmd += ["-output", str(workdir), "--", str(pdf.resolve())]

        start = time.monotonic()
        proc = self._run(cmd, workdir, log, timeout_s, pages)
        text = log.read_text(errors="replace")

        if proc.returncode in (137, 143, -9, -15) or "OutOfMemoryError" in text:
            raise OmrOutOfMemoryError(f"Audiveris ran out of memory (exit {proc.returncode})", log)
        mxls = movement_files(workdir)
        omr = next(workdir.glob("*.omr"), None)
        skipped = sorted({int(n) for n in _SHEET_FAILED.findall(text)})
        if proc.returncode != 0 and not mxls and omr is not None and skipped:
            # Audiveris exports nothing from a book in which any sheet failed, and a cover or a
            # page of notes is enough. The book it saved holds every other sheet, read: export
            # those, which takes seconds.
            export_log = workdir / "audiveris-export.log"
            cmd = [*self.command_prefix, *launch_command(exe, self.heap_mb)]
            cmd += ["-batch", "-export", "-output", str(workdir), "--", str(omr.resolve())]
            left = timeout_s - (time.monotonic() - start)
            if left <= 0:
                raise OmrTimeoutError(f"Audiveris exceeded {self.timeout_s:.0f} s")
            proc = self._run(cmd, workdir, export_log, left, pages)
            text += export_log.read_text(errors="replace")
            mxls = movement_files(workdir)
        if proc.returncode != 0 or not mxls:
            raise OmrFailedError(
                f"Audiveris exit {proc.returncode}, {len(mxls)} MusicXML files", log
            )

        seconds = time.monotonic() - start
        warnings = _log_warnings(text)
        warnings += [
            OmrWarning(WarningKind.PAGES_SKIPPED, "no music found", page=pages.before + n)
            for n in skipped
        ]
        if len(mxls) > 1:
            warnings.append(
                OmrWarning(
                    WarningKind.ENGINE_WARNING,
                    f"Audiveris split the score into {len(mxls)} movements; joined them",
                )
            )
        try:
            if omr is None:
                raise CollationError("no .omr book was written")
            warnings += _repair_warnings(postprocess(mxls, omr, out))
        except CollationError as exc:
            _write_raw(mxls, out)
            warnings.append(OmrWarning(WarningKind.COLLATION_FAILED, str(exc)))

        return OmrResult(
            musicxml=out,
            raw_outputs=[*mxls, *([omr] if omr else [])],
            log=log,
            pages=0,
            seconds=seconds,
            warnings=warnings,
        )

    def _prepared(
        self, pdf: Path, info: PdfInfo, workdir: Path, progress: Progress | None
    ) -> tuple[Path, list[OmrWarning]]:
        """The PDF to read: pdf itself, or a copy with oversized pages shrunk to fit and warped
        scans straightened. The copy keeps pdf's name, so Audiveris names its output files the
        same either way."""
        dpi = int(self.constants.get(PDF_RESOLUTION, 300))
        if fit_scale(info.largest_page_sq_in, dpi) >= 1 and not info.scanned_pages:
            return pdf, []
        folder = workdir / "prepared"
        folder.mkdir(exist_ok=True)
        source = folder / pdf.name
        cancelled = progress.cancelled if progress else lambda: False
        done = prepare_pages(pdf, source, dpi, info.scanned_pages, cancelled)
        notes = []
        if done.shrunk:
            notes.append(
                f"{len(done.shrunk)} of {info.pages} pages (up to "
                f"{info.largest_page_sq_in:.0f} sq in) shrunk to fit the engine's "
                f"{MAX_SHEET_PIXELS // 10**6} MP limit at {dpi} DPI"
            )
        if done.straightened:
            pages = ", ".join(map(str, done.straightened))
            notes.append(f"bent or slanted page(s) {pages} straightened")
        warnings = [OmrWarning(WarningKind.ENGINE_WARNING, n) for n in notes]
        return (source if done else pdf), warnings

    def _run(
        self, cmd: list[str], workdir: Path, log: Path, timeout_s: float, pages: _Pages
    ) -> subprocess.Popen:
        """Start the engine and wait, reporting finished pages and stopping on time or cancel.

        The engine gets its own process group, so a wrapper (command_prefix) and the JVM it
        starts are stopped together.
        """
        deadline = time.monotonic() + timeout_s
        with log.open("wb") as fh:
            try:
                proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, cwd=workdir,
                                        start_new_session=True)  # fmt: skip
            except OSError as exc:
                raise OmrNotInstalledError(f"cannot run {cmd[0]}: {exc}", log) from exc
            try:
                with log.open("rb") as reader:
                    counter = _PageCounter(reader)
                    while True:
                        try:
                            proc.wait(timeout=POLL_S)
                            break
                        except subprocess.TimeoutExpired:
                            pass
                        pages.report(counter.count())
                        if pages.cancelled():
                            raise OmrCancelledError("cancelled by the caller", log)
                        if time.monotonic() > deadline:
                            raise OmrTimeoutError(f"Audiveris exceeded {self.timeout_s:.0f} s", log)
                    pages.report(counter.count())
            finally:
                _stop(proc)
        return proc


def _stop(proc: subprocess.Popen) -> None:
    """Kill the engine's whole process group if anything in it is still running."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()


class _PageCounter:
    """Counts finished pages in a log that is still being written."""

    def __init__(self, reader):
        self.reader = reader
        self.tail = b""
        self.done = 0

    def count(self) -> int:
        chunk = self.tail + self.reader.read()
        complete, _, self.tail = chunk.rpartition(b"\n")
        self.done += len(_PAGE_DONE.findall(complete))
        return self.done


@dataclass
class _Pages:
    """Progress for one batch: its pages are counted after the batches before it."""

    progress: Progress | None
    before: int
    total: int

    def report(self, done: int) -> None:
        if self.progress:
            self.progress.pages(min(self.total, self.before + done), self.total)

    def cancelled(self) -> bool:
        return bool(self.progress and self.progress.cancelled())
