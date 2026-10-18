"""Re-run the current pipeline on a report's PDF and diff it against the reported run (spec §12).

This answers the only question that matters after a code change: would this report still happen?
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from shasheetreader.diagnostics.store import StoredReport
from shasheetreader.omr.audiveris import AudiverisBackend
from shasheetreader.omr.base import OmrBackend, OmrError, OmrResult


@dataclass
class Replay:
    report_id: str
    ok: bool
    seconds: float
    error: str = ""
    result: OmrResult | None = None
    warnings_now: list[str] = field(default_factory=list)
    warnings_then: list[str] = field(default_factory=list)

    @property
    def fixed(self) -> list[str]:
        """Warnings the report had that the current code no longer raises."""
        return sorted(set(self.warnings_then) - set(self.warnings_now))

    @property
    def new(self) -> list[str]:
        return sorted(set(self.warnings_now) - set(self.warnings_then))

    @property
    def still_reports(self) -> bool:
        return bool(self.result and self.result.needs_report) or not self.ok


def _kinds(lines: list[str]) -> list[str]:
    """Warning kinds only: messages carry counts that change between versions."""
    return [line.split(":", 1)[0].strip() for line in lines if line]


def replay(report: StoredReport, workdir: Path, backend: OmrBackend | None = None) -> Replay:
    pdf = report.pdf
    then = _kinds(report.data.get("warnings") or [])
    if pdf is None:
        return Replay(report.report_id, False, 0.0, "no PDF in this report", warnings_then=then)
    backend = backend or AudiverisBackend()
    workdir.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    try:
        result = backend.recognize(pdf, workdir)
    except OmrError as exc:
        return Replay(
            report.report_id,
            False,
            time.monotonic() - start,
            f"{type(exc).__name__}: {exc.detail}",
            warnings_then=then,
        )
    return Replay(
        report_id=report.report_id,
        ok=True,
        seconds=time.monotonic() - start,
        result=result,
        warnings_now=[str(w.kind) for w in result.warnings],
        warnings_then=then,
    )
