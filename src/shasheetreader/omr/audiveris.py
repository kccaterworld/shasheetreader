"""Audiveris OMR backend: validate the PDF, run Audiveris, repair its output, report warnings."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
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
    OmrFailedError,
    OmrNotInstalledError,
    OmrOutOfMemoryError,
    OmrResult,
    OmrTimeoutError,
    OmrWarning,
    WarningKind,
)

# Measured on the Mutopia corpus: 400 DPI is needed to see small dots and clef parts.
DEFAULT_CONSTANTS = {
    "org.audiveris.omr.image.ImageLoading.pdfResolution": "400",
    "org.audiveris.omr.text.Language.defaultSpecification": "eng+deu+lat",
}
_REPO_TOOL = Path(__file__).resolve().parents[3] / "tools/audiveris/opt/audiveris/bin/Audiveris"
_LOG_LINE = re.compile(r"^(WARN|ERROR)\s+\[[^\]]*\]\s+\S+\s+\d+\s+\|\s+(.*)$")


def find_audiveris() -> Path | None:
    """$AUDIVERIS_BIN, then the repo's tools/ install, then Audiveris on PATH."""
    candidates = [os.environ.get("AUDIVERIS_BIN"), str(_REPO_TOOL)]
    candidates += [shutil.which("Audiveris"), shutil.which("audiveris")]
    for c in candidates:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return Path(c)
    return None


@dataclass
class PdfInfo:
    pages: int
    scanned_pages: list[int]  # 1-based pages that look like images rather than vector notation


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
        scanned = []
        for number, page in enumerate(doc, start=1):
            # Typeset notation is drawn as vector paths; a scan is one big image with few paths.
            if page.get_images() and len(page.get_drawings()) < 20:
                scanned.append(number)
        return PdfInfo(doc.page_count, scanned)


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
    name: str = "audiveris"

    def recognize(self, pdf: Path, workdir: Path) -> OmrResult:
        info = inspect_pdf(pdf)
        exe = self.executable or find_audiveris()
        if exe is None:
            raise OmrNotInstalledError("Audiveris not found (set AUDIVERIS_BIN)")
        workdir.mkdir(parents=True, exist_ok=True)
        log = workdir / "audiveris.log"
        cmd = [*self.command_prefix, str(exe), "-batch", "-transcribe", "-export"]
        for key, value in self.constants.items():
            cmd += ["-constant", f"{key}={value}"]
        cmd += ["-output", str(workdir), "--", str(pdf.resolve())]

        start = time.monotonic()
        try:
            with log.open("wb") as fh:
                proc = subprocess.run(
                    cmd,
                    stdout=fh,
                    stderr=subprocess.STDOUT,
                    cwd=workdir,
                    timeout=self.timeout_s,
                    check=False,
                )
        except subprocess.TimeoutExpired as exc:
            raise OmrTimeoutError(f"Audiveris exceeded {self.timeout_s:.0f} s", log) from exc
        except OSError as exc:
            raise OmrNotInstalledError(f"cannot run {exe}: {exc}", log) from exc
        seconds = time.monotonic() - start
        text = log.read_text(errors="replace")

        if proc.returncode in (137, 143, -9, -15) or "OutOfMemoryError" in text:
            raise OmrOutOfMemoryError(f"Audiveris ran out of memory (exit {proc.returncode})", log)
        mxls = movement_files(workdir)
        omr = next(workdir.glob("*.omr"), None)
        if proc.returncode != 0 or not mxls:
            raise OmrFailedError(
                f"Audiveris exit {proc.returncode}, {len(mxls)} MusicXML files", log
            )

        warnings = _log_warnings(text)
        warnings += [
            OmrWarning(WarningKind.SCANNED_PAGES, "page looks scanned", page=p)
            for p in info.scanned_pages
        ]
        if len(mxls) > 1:
            warnings.append(
                OmrWarning(
                    WarningKind.ENGINE_WARNING,
                    f"Audiveris split the score into {len(mxls)} movements; joined them",
                )
            )
        out = workdir / f"{pdf.stem}.corrected.musicxml"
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
            pages=info.pages,
            seconds=seconds,
            warnings=warnings,
        )
