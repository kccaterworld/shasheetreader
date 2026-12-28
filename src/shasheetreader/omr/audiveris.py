"""Audiveris OMR backend: validate the PDF, run Audiveris, repair its output, report warnings."""

from __future__ import annotations

import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from xml.etree import ElementTree as ET

import pymupdf

from shasheetreader.omr.audiveris_collation import CollationError, join_movements
from shasheetreader.omr.audiveris_postprocess import (
    PostprocessReport,
    last_time,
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
from shasheetreader.omr.printed_tempo import restore_tempo
from shasheetreader.omr.quality import FAIR_SPACING
from shasheetreader.omr.scan_spacing import enlarged, page_spacing, scan_spacing

_logger = logging.getLogger(__name__)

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


# A scan whose staff lines are under FAIR_SPACING pixels apart is enlarged until they are this
# far apart. On the dev split's 150 DPI scans (lines about 8 pixels apart) that raised note F1
# from 0.30 to 0.70; enlarging 200 DPI scans (about 11 apart) gained nothing, and the trained
# enlarger did no better than plain resizing (eval/RESULTS.md, "Rating a score").
ENLARGE_TO = 20.0


@dataclass
class Prepared:
    """What prepare_pages changed: 1-based page numbers."""

    shrunk: list[int] = field(default_factory=list)
    straightened: list[int] = field(default_factory=list)
    enlarged: list[int] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.shrunk or self.straightened or self.enlarged)


def native_zoom(page: pymupdf.Page) -> float | None:
    """The zoom that renders a scanned page at its biggest image's own resolution."""
    images = page.get_images(full=True)
    if not images:
        return None
    xref, _, w, h = max(images, key=lambda i: i[2] * i[3])[:4]
    rects = page.get_image_rects(xref)
    if not rects or rects[0].is_empty:
        return None
    return max(w, h) / max(rects[0].width, rects[0].height)


def scan_pixels(page: pymupdf.Page):
    """The scan's own pixels, grey: its one image, when that fills the page upright, else the
    page rendered at the image's resolution.

    Rendering resamples, if only by a fraction of a pixel, and smears the thin strokes (flags,
    beams, dots) that enlarging must keep: on the dev split's 150 DPI scans, enlarging the
    rendered page lost a third of what enlarging the image itself gained, most of it rhythm."""
    import io

    import numpy as np
    from PIL import Image

    zoom = native_zoom(page)
    if zoom is None:
        return None
    rendered = render_gray(page, zoom)
    images = page.get_images(full=True)
    if len(images) != 1 or page.rotation:
        return rendered
    placed = page.get_image_rects(images[0][0], transform=True)
    if len(placed) != 1:
        return rendered
    rect, m = placed[0]
    upright = m.a > 0 and m.d > 0 and abs(m.b) < 1e-6 and abs(m.c) < 1e-6
    if not upright or rect.get_area() < 0.95 * page.rect.get_area():
        return rendered
    try:
        data = page.parent.extract_image(images[0][0])["image"]
        own = np.asarray(Image.open(io.BytesIO(data)).convert("L"))
    except Exception:  # noqa: BLE001 - an image PIL can't open is rendered instead
        return rendered
    # An image drawn other than as stored (inverted, odd colours, masked) looks different.
    same_size = abs(own.shape[0] - rendered.shape[0]) <= 0.02 * rendered.shape[0]
    if not same_size or abs(float(own.mean()) - float(rendered.mean())) > 25:
        return rendered
    return own


def scan_image(page: pymupdf.Page, zoom: float) -> tuple:
    """A scanned page as grey pixels to read, and whether it was enlarged.

    Rendered at zoom, as the engine would render it, unless its staff lines sit under
    FAIR_SPACING pixels apart in the scan's own pixels: then the scan's own pixels are enlarged
    until they sit ENLARGE_TO apart, within the engine's pixel limit."""
    small = scan_pixels(page)
    if small is not None:
        spacing = page_spacing(small)
        if spacing is not None and spacing < FAIR_SPACING:
            h, w = small.shape
            factor = min(ENLARGE_TO / spacing, (MAX_SHEET_PIXELS * PIXEL_HEADROOM / (w * h)) ** 0.5)
            if factor > 1:
                return enlarged(small, factor), True
    return render_gray(page, zoom), False


def prepare_pages(
    pdf: Path,
    dest: Path,
    dpi: int,
    scanned: list[int],
    cancelled: Callable[[], bool] = lambda: False,
) -> Prepared:
    """Write pdf to dest as Audiveris should read it, and say what changed.

    A page too large to render at dpi is shrunk to fit. A scanned page whose staff lines are too
    close is enlarged (`scan_image`). A scanned page whose staves bend, or whose barlines slant,
    is replaced by a straightened image of it, at the size Audiveris would render it (a little
    wider if squaring it up needed the room). Other pages are copied untouched.
    """
    done = Prepared()
    with pymupdf.open(pdf) as src, pymupdf.open() as out:
        for number, page in enumerate(src, start=1):
            if cancelled():
                raise OmrCancelledError("cancelled while preparing pages")
            scale = fit_scale(page.rect.width * page.rect.height / 72**2, dpi)
            size = pymupdf.Rect(0, 0, page.rect.width * scale, page.rect.height * scale)
            if number in scanned:
                image, bigger = scan_image(page, dpi * scale / 72)
                straight, warp = straighten_page(image)
                if warp.changed or bigger:
                    h, w = straight.shape
                    pix = pymupdf.Pixmap(pymupdf.csGRAY, w, h, straight.tobytes(), 0)
                    # Exactly one image pixel per rendered pixel at dpi.
                    new = out.new_page(width=w * 72 / dpi, height=h * 72 / dpi)
                    new.insert_image(new.rect, pixmap=pix)
                    if bigger:
                        done.enlarged.append(number)
                    if warp.changed:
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
# A sheet Audiveris could not read: "No regularly spaced lines found" on a cover, which it
# marks invalid in its book, or one on which it crashed, which it leaves half-read.
_SHEET_FAILED = re.compile(
    r"^WARN\s+\[[^\]#]*#(\d+)\]\s+Book\s+\d+\s+\|\s+Error processing stub", re.MULTILINE
)
# A sheet Audiveris crashed on is read once more at this resolution: of two crashes on the
# choir's scans, one (a chord stack, at 400 DPI) passed at 300. The other (a volta at the end of
# a staff) failed at 300, 350 and 400.
RETRY_DPI = 300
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


def _spacing(pdf: Path, scanned: list[int]) -> float | None:
    """The scans' staff spacing, for the score's quality rating; never fails the reading."""
    if not scanned:
        return None
    try:
        return scan_spacing(pdf, scanned)
    except Exception:  # noqa: BLE001 - a rating left out is better than a reading lost
        _logger.warning("could not measure the staff spacing of %s", pdf.name, exc_info=True)
        return None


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
        elif message.startswith("Error visiting MetronomeInter"):
            # Audiveris crashes exporting a tempo mark whose note it could not read. Only the
            # mark is lost (the crash is caught around that one direction), and a typeset PDF's
            # text gives it back (printed_tempo): not worth a report.
            kind = WarningKind.ENGINE_WARNING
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
                f"{r.notes_trimmed} notes shortened to end at the bar line",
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
    # A long PDF may take this long per page instead, where that is longer: the engine takes
    # 20-130 s a page, so one limit for every PDF either stops long works or waits on a hang.
    seconds_per_page: float = 0
    command_prefix: list[str] = field(default_factory=list)  # e.g. a memory-capping wrapper
    heap_mb: int | None = field(default_factory=heap_from_env)
    batch_pages: int = field(default_factory=batch_pages_from_env)
    name: str = "audiveris"

    def limit_s(self, pages: int) -> float:
        """Seconds the engine may take over a PDF of this many pages, across its batches."""
        return max(self.timeout_s, self.seconds_per_page * pages)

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
            limit = self.limit_s(info.pages)
            batch = self._read(exe, source, workdir, out, limit, pages, constants)
            warnings, raw, log = batch.warnings, batch.raw_outputs, batch.log
        else:
            # Audiveris loads every sheet back into memory to export a book, so memory grows
            # with the page count. Long PDFs are read in batches, each in its own process.
            warnings, raw, scores, logs = [], [], [], []
            time_in_force = None  # printed once, so a later batch starts without it
            for first, last in ranges:
                folder = workdir / f"pages-{first:03d}-{last:03d}"
                folder.mkdir(exist_ok=True)
                part = folder / pdf.name
                extract_pages(source, first, last, part)
                left = self.limit_s(info.pages) - (time.monotonic() - start)
                pages = _Pages(progress, first - 1, info.pages)
                try:
                    batch = self._read(
                        exe, part, folder, folder / out.name, left, pages, constants, time_in_force
                    )
                except (OmrFailedError, OmrOutOfMemoryError) as exc:
                    # One batch the engine could not read loses its pages, not the piece.
                    warnings += [
                        OmrWarning(WarningKind.PAGE_FAILED, "the engine failed on it", page=p)
                        for p in range(first, last + 1)
                    ]
                    if exc.log is not None and exc.log.exists():
                        logs.append((first, last, exc.log))
                    pages.report(last - first + 1)
                    continue
                time_in_force = last_time(ET.parse(batch.musicxml).getroot()) or time_in_force
                warnings += [
                    replace(w, message=f"pages {first}-{last}: {w.message}") for w in batch.warnings
                ]
                raw += batch.raw_outputs
                scores.append(batch.musicxml)
                logs.append((first, last, batch.log))
            if not scores:
                raise OmrFailedError(f"Audiveris failed on every batch of {info.pages} pages")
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
        tempo = restore_tempo(pdf, out)
        if tempo:
            warnings.append(
                OmrWarning(
                    WarningKind.ENGINE_WARNING,
                    f"tempo {tempo.text} read from the PDF's text: the engine exported none",
                    page=tempo.page,
                )
            )
        return OmrResult(
            musicxml=out,
            raw_outputs=raw,
            log=log,
            pages=info.pages,
            seconds=time.monotonic() - start,
            warnings=warnings,
            scan_spacing=_spacing(pdf, info.scanned_pages),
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
        time_in_force: tuple[str, str] | None = None,
        retry: bool = True,
    ) -> OmrResult:
        """One Audiveris process over one PDF, repaired into out.

        time_in_force is the time signature where the PDF's pages start, if they continue a
        piece."""
        if timeout_s <= 0:
            raise OmrTimeoutError(f"Audiveris exceeded {self.limit_s(pages.total):.0f} s")
        start = time.monotonic()
        deadline = start + timeout_s
        log = workdir / "audiveris.log"
        cmd = [*self.command_prefix, *launch_command(exe, self.heap_mb)]
        cmd += ["-batch", "-transcribe", "-export"]
        for key, value in constants.items():
            cmd += ["-constant", f"{key}={value}"]
        # Audiveris runs in workdir, and would read a relative -output from there.
        cmd += ["-output", str(workdir.resolve()), "--", str(pdf.resolve())]

        proc = self._run(cmd, workdir, log, timeout_s, pages)
        text = log.read_text(errors="replace")

        if proc.returncode in (137, 143, -9, -15) or "OutOfMemoryError" in text:
            raise OmrOutOfMemoryError(f"Audiveris ran out of memory (exit {proc.returncode})", log)
        mxls = movement_files(workdir)
        omr = next(workdir.glob("*.omr"), None)
        failed = sorted({int(n) for n in _SHEET_FAILED.findall(text)})
        crashed: list[int] = []
        warnings = _log_warnings(text)
        if proc.returncode != 0 and not mxls and omr is not None and failed:
            # Audiveris exports nothing from a book in which any sheet failed, and a cover or a
            # page of notes is enough. The book it saved holds every other sheet, read: export
            # those, which takes seconds. A sheet it crashed on would be read again, and crash
            # again, unless it is set aside as Audiveris sets aside a cover.
            crashed = set_aside(omr, failed)
            if crashed:
                warnings += self._around(
                    exe, pdf, omr, crashed, out, deadline, pages, constants, time_in_force, retry
                )
            else:
                proc, mxls = self._export(exe, omr, workdir, deadline, pages)
                text += (workdir / "audiveris-export.log").read_text(errors="replace")
                warnings = _log_warnings(text)
        if not crashed and (proc.returncode != 0 or not mxls):
            raise OmrFailedError(
                f"Audiveris exit {proc.returncode}, {len(mxls)} MusicXML files", log
            )

        warnings += [
            OmrWarning(WarningKind.PAGES_SKIPPED, "no music found", page=pages.before + n)
            for n in failed
            if n not in crashed
        ]
        if not crashed:
            warnings += _repaired(mxls, omr, out, time_in_force)
        return OmrResult(
            musicxml=out,
            raw_outputs=[*mxls, *([omr] if omr else [])],
            log=log,
            pages=0,
            seconds=time.monotonic() - start,
            warnings=warnings,
        )

    def _export(
        self, exe: Path, omr: Path, workdir: Path, deadline: float, pages: _Pages
    ) -> tuple[subprocess.Popen, list[Path]]:
        """Export a saved book's read sheets as MusicXML into workdir."""
        left = deadline - time.monotonic()
        if left <= 0:
            raise OmrTimeoutError(f"Audiveris exceeded {self.limit_s(pages.total):.0f} s")
        cmd = [*self.command_prefix, *launch_command(exe, self.heap_mb)]
        cmd += ["-batch", "-export", "-output", str(workdir.resolve()), "--", str(omr.resolve())]
        proc = self._run(cmd, workdir, workdir / "audiveris-export.log", left, pages)
        return proc, movement_files(workdir)

    def _around(
        self,
        exe: Path,
        pdf: Path,
        omr: Path,
        crashed: list[int],
        out: Path,
        deadline: float,
        pages: _Pages,
        constants: dict[str, str],
        time_in_force: tuple[str, str] | None,
        retry: bool,
    ) -> list[OmrWarning]:
        """Join into out the book read around the sheets Audiveris crashed on, and those sheets.

        Each run of sheets between them is exported from a copy of the book in which every
        other sheet is set aside. Each crashed sheet is read again on its own at a lower
        resolution: a crash can hang on how a symbol falls on the pixel grid. One that fails
        again is left out, and named.
        """
        sheets = _sheets(omr)
        dpi = int(constants.get(PDF_RESOLUTION, 300))
        pieces: list[Path] = []
        warnings: list[OmrWarning] = []
        run: list[int] = []
        carried = time_in_force

        def keep(piece: Path) -> None:
            nonlocal carried
            pieces.append(piece)
            carried = last_time(ET.parse(piece).getroot()) or carried

        def export_run() -> None:
            if not any(sheets[n] for n in run):  # only covers, or nothing
                run.clear()
                return
            folder = omr.parent / f"sheets-{run[0]:03d}-{run[-1]:03d}"
            folder.mkdir(exist_ok=True)
            book = folder / omr.name
            shutil.copyfile(omr, book)
            set_aside(book, [n for n in sheets if n not in run])
            proc, mxls = self._export(exe, book, folder, deadline, pages)
            if proc.returncode != 0 or not mxls:
                raise OmrFailedError(
                    f"Audiveris exit {proc.returncode} exporting sheets {run[0]}-{run[-1]}",
                    folder / "audiveris-export.log",
                )
            warnings.extend(_repaired(mxls, book, folder / out.name, carried))
            keep(folder / out.name)
            run.clear()

        for n in sorted(sheets):
            if n not in crashed:
                run.append(n)
                continue
            export_run()
            page = pages.before + n
            if retry and dpi > RETRY_DPI:
                folder = omr.parent / f"page-{n:03d}"
                folder.mkdir(exist_ok=True)
                one = folder / pdf.name
                extract_pages(pdf, n, n, one)
                # Its progress is counted at the end of this PDF's pages, which are all read.
                done = _Pages(pages.progress, pages.before + len(sheets) - 1, pages.total)
                lower = constants | {PDF_RESOLUTION: str(RETRY_DPI)}
                try:
                    again = self._read(
                        exe, one, folder, folder / out.name, deadline - time.monotonic(),
                        done, lower, carried, retry=False,
                    )  # fmt: skip
                except (OmrFailedError, OmrOutOfMemoryError):
                    pass
                else:
                    warnings.append(
                        OmrWarning(
                            WarningKind.ENGINE_WARNING,
                            f"read again at {RETRY_DPI} DPI after the engine failed on it at {dpi}",
                            page=page,
                        )
                    )
                    warnings += [replace(w, page=page) if w.page else w for w in again.warnings]
                    keep(again.musicxml)
                    continue
            warnings.append(OmrWarning(WarningKind.PAGE_FAILED, "the engine failed on it", page))
        export_run()

        if not pieces:
            raise OmrFailedError(f"Audiveris failed on sheet(s) {crashed} and read no other")
        joined, _ = join_movements([ET.parse(p).getroot() for p in pieces])
        ET.ElementTree(joined).write(out, encoding="utf-8", xml_declaration=True)
        return warnings

    def _prepared(
        self, pdf: Path, info: PdfInfo, workdir: Path, progress: Progress | None
    ) -> tuple[Path, list[OmrWarning]]:
        """The PDF to read: pdf itself, or a copy with oversized pages shrunk to fit, small scans
        enlarged and warped scans straightened. The copy keeps pdf's name, so Audiveris names its
        output files the same either way."""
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
        if done.enlarged:
            pages = ", ".join(map(str, done.enlarged))
            notes.append(f"low-resolution page(s) {pages} enlarged before reading")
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
                            raise OmrTimeoutError(
                                f"Audiveris exceeded {self.limit_s(pages.total):.0f} s", log
                            )
                    pages.report(counter.count())
            finally:
                _stop(proc)
        return proc


def _sheets(omr: Path) -> dict[int, bool]:
    """The book's sheets, each with whether Audiveris read it (it marks a cover invalid)."""
    with zipfile.ZipFile(omr) as z:
        book = ET.fromstring(z.read("book.xml"))
    return {int(s.get("number", 0)): s.get("invalid") != "true" for s in book.findall("sheet")}


def _repaired(
    mxls: list[Path], omr: Path | None, out: Path, time_in_force: tuple[str, str] | None = None
) -> list[OmrWarning]:
    """Audiveris's movements, collated and repaired into out; what was repaired."""
    warnings = []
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
        warnings += _repair_warnings(postprocess(mxls, omr, out, time=time_in_force))
    except CollationError as exc:
        _write_raw(mxls, out)
        warnings.append(OmrWarning(WarningKind.COLLATION_FAILED, str(exc)))
    return warnings


def set_aside(omr: Path, sheets: list[int]) -> list[int]:
    """Mark these sheets invalid in the book, as Audiveris marks a cover; give those it had not.

    A sheet it found no staves on is already marked, holds no page and is in no score. One it
    crashed on keeps the steps it reached, its page, and its place in a score, so exporting the
    book reads it again. Made to look like the former, it is passed over; so is a sheet it read,
    which is how one run of the book's pages is exported on its own.
    """
    try:
        with zipfile.ZipFile(omr) as z:
            book = ET.fromstring(z.read("book.xml"))
    except (zipfile.BadZipFile, KeyError, ET.ParseError):
        return []
    crashed = [
        n
        for sheet in book.findall("sheet")
        if (n := int(sheet.get("number", 0))) in sheets and sheet.get("invalid") != "true"
    ]
    if not crashed:
        return []
    for sheet in book.findall("sheet"):
        if int(sheet.get("number", 0)) in crashed:
            for key in [k for k in sheet.attrib if k != "number"]:
                del sheet.attrib[key]
            sheet.set("invalid", "true")
            for page in sheet.findall("page"):
                sheet.remove(page)
            steps = sheet.find("steps")
            if steps is not None:
                steps.text = "LOAD BINARY"
    for score in book.findall("score"):
        for ref in score.findall("page"):
            if int(ref.get("sheet-number", 0)) in crashed:
                score.remove(ref)
        if score.find("page") is None:
            book.remove(score)
    with tempfile.NamedTemporaryFile(dir=omr.parent, suffix=".omr", delete=False) as tmp:
        with zipfile.ZipFile(omr) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "book.xml":
                    data = ET.tostring(book, encoding="utf-8", xml_declaration=True)
                zout.writestr(item, data)
    Path(tmp.name).replace(omr)
    return crashed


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
