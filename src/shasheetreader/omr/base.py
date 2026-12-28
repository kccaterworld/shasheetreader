"""The OMR stage's interface: PDF in, corrected MusicXML plus warnings out (spec §3 step 2).

Backends raise an OmrError subclass for each failure category in spec §11.1, so callers can
explain the problem to the user and decide whether to send an error report.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol


class WarningKind(StrEnum):
    MISSING_CLEF = "missing_clef"  # engine found no clef at a staff start
    TIME_SIGNATURE_REPAIRED = "time_signature_repaired"
    MEASURE_DURATION_REPAIRED = "measure_duration_repaired"  # padded or rhythm-fixed
    # A sung note ran past its bar line and was shortened to end there (the name is older).
    NOTES_DISCARDED = "notes_discarded"
    OCTAVE_CLEF_APPLIED = "octave_clef_applied"
    COLLATION_FAILED = "collation_failed"  # parts could not be re-linked across systems
    ENGINE_EXPORT_ERROR = "engine_export_error"
    ENGINE_WARNING = "engine_warning"  # any other warning the engine logged
    SCANNED_PAGES = "scanned_pages"  # pages are images, which recognize less reliably
    PAGES_SKIPPED = "pages_skipped"  # the engine found no music it could read on a page
    PAGE_FAILED = "page_failed"  # the engine crashed on a page: its music is missing
    VIDEO = "video"  # what reading the pages out of a video found


# Spec §11.2: these are auto-detected issues that send an error report.
#
# Repairing a measure's duration is deliberately absent. On the Mutopia test split it fires on 11
# of 14 pieces and does not predict accuracy: the piece scoring 1.000 has 8 padded measures, while
# the worst piece (F1 0.293) has 3. Padding a short measure is routine; discarding notes from an
# overfull one is not, so NOTES_DISCARDED carries the signal instead. See eval/RESULTS.md.
REPORTABLE = {
    WarningKind.MISSING_CLEF,
    WarningKind.TIME_SIGNATURE_REPAIRED,
    WarningKind.NOTES_DISCARDED,
    WarningKind.COLLATION_FAILED,
    WarningKind.ENGINE_EXPORT_ERROR,
    WarningKind.PAGE_FAILED,
}


@dataclass(frozen=True)
class OmrWarning:
    kind: WarningKind
    message: str
    page: int | None = None

    @property
    def reportable(self) -> bool:
        return self.kind in REPORTABLE


@dataclass
class OmrResult:
    musicxml: Path  # corrected MusicXML, the input to normalization
    raw_outputs: list[Path]  # engine files kept for diagnostics and error reports
    log: Path
    pages: int
    seconds: float
    warnings: list[OmrWarning] = field(default_factory=list)
    # Pixels between staff lines on its scanned pages, as scanned (or as a video shows them):
    # how sharp the pictures it read were. None for a typeset PDF.
    scan_spacing: float | None = None

    @property
    def needs_report(self) -> bool:
        return any(w.reportable for w in self.warnings)


class OmrError(Exception):
    """Base class; `user_message` is safe to show on the website."""

    user_message = "Something went wrong while reading the score."

    def __init__(self, detail: str, log: Path | None = None):
        super().__init__(detail)
        self.detail = detail
        self.log = log


class InvalidPdfError(OmrError):
    user_message = "This file could not be opened as a PDF."


class OmrNotInstalledError(OmrError):
    user_message = "The music reader is not available right now. Please try again later."


class OmrFailedError(OmrError):
    user_message = "The music reader could not recognize this score."


class OmrTimeoutError(OmrFailedError):
    user_message = "The score took too long to read. Try a shorter PDF."


class OmrOutOfMemoryError(OmrFailedError):
    user_message = "The score is too large to read on this server. Try fewer pages."


class OmrCancelledError(OmrError):
    """The caller gave up (the user left); nothing went wrong, so nothing is reported."""

    user_message = "Reading was stopped."


class Progress(Protocol):
    """How a long recognition tells its caller how far it got, and learns it should stop."""

    def pages(self, done: int, total: int) -> None: ...

    def cancelled(self) -> bool: ...


class OmrBackend(Protocol):
    name: str

    def recognize(
        self, pdf: Path, workdir: Path, progress: Progress | None = None
    ) -> OmrResult: ...
