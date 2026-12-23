"""Turn a failure into a report and send it: throttle, bundle, email, Discord ping (spec §11).

Sending a report must never break a user's job, so every failure here is caught and returned in
the outcome instead of raised. The bundle is written to a temporary directory and deleted once
sent: nothing is stored server-side except an in-flight report (spec §9.1).
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from shasheetreader.omr.base import OmrError, OmrResult
from shasheetreader.pipeline import REPORTABLE_SCORE_WARNINGS, Analysis
from shasheetreader.reporting.channels import AttachmentTooLarge, ping_discord, send_email
from shasheetreader.reporting.config import ReportingConfig
from shasheetreader.reporting.report import (
    ErrorReport,
    UserNote,
    build_bundle,
    environment_versions,
    warning_lines,
)
from shasheetreader.reporting.throttle import ReportThrottle
from shasheetreader.reporting.transport import Http, HttpResponse, UrllibHttp

log = logging.getLogger(__name__)

# Shown to the user the moment a report is triggered (spec §9.2, §11.1).
PDF_NOTICE = "Including your PDF in the error report — it will be sent to the developer."


@dataclass
class ReportOutcome:
    report_id: str
    signature: str
    emailed: bool = False
    pinged: bool = False
    suppressed: str | None = None  # throttled or deduped: why
    problems: list[str] = field(default_factory=list)

    @property
    def sent(self) -> bool:
        return self.emailed or self.pinged


class Reporter:
    def __init__(
        self,
        cfg: ReportingConfig | None = None,
        http: Http | None = None,
        throttle: ReportThrottle | None = None,
    ):
        self.cfg = cfg or ReportingConfig.from_env()
        self.http = http or UrllibHttp()
        self.throttle = throttle or ReportThrottle(
            per_hour=self.cfg.reports_per_hour, dedupe_hours=self.cfg.dedupe_hours
        )

    def send(self, report: ErrorReport, files: dict[str, Path]) -> ReportOutcome:
        """Send one report. Attachment names are the keys of `files`; missing files are skipped."""
        out = ReportOutcome(report.report_id, report.signature)
        # A user pressing Report error is never a duplicate of someone else's report.
        suppressed = self.throttle.check(report.signature, dedupe=report.trigger != "user")
        if suppressed:
            out.suppressed = suppressed
            log.info("report %s suppressed: %s", report.report_id, suppressed)
            return out
        if not (self.cfg.email_enabled or self.cfg.discord_enabled):
            out.suppressed = "reporting is not configured"
            log.warning("report %s not sent: %s\n%s", report.report_id, out.suppressed,
                        report.summary())  # fmt: skip
            return out

        work = Path(tempfile.mkdtemp(prefix="report-"))
        try:
            if self.cfg.email_enabled:
                try:
                    response = self._email(report, files, work, out)
                    out.emailed = response.ok
                    if not response.ok:
                        out.problems.append(f"brevo {response.status}: {response.body[:200]}")
                except Exception as exc:  # noqa: BLE001 - a report must not break the job
                    out.problems.append(f"email failed: {exc}")
            if self.cfg.discord_enabled:
                try:
                    response = ping_discord(self.cfg, report, self.http)
                    out.pinged = response.ok
                    if not response.ok:
                        out.problems.append(f"discord {response.status}: {response.body[:200]}")
                except Exception as exc:  # noqa: BLE001
                    out.problems.append(f"discord failed: {exc}")
        finally:
            shutil.rmtree(work, ignore_errors=True)

        if out.sent:
            self.throttle.record(report.signature)
        for problem in out.problems:
            log.error("report %s: %s", report.report_id, problem)
        return out

    def _email(
        self, report: ErrorReport, files: dict[str, Path], work: Path, out: ReportOutcome
    ) -> HttpResponse:
        """Send the bundle; if it exceeds Brevo's limit, send the report without the attachments.

        A huge score is exactly the kind that fails, so a report with no PDF still beats none.
        """
        path = work / f"report-{report.report_id}.zip"
        try:
            return send_email(self.cfg, report, build_bundle(report, files, path), self.http)
        except AttachmentTooLarge as exc:
            out.problems.append(f"attachments dropped: {exc}")
            report.detail = (report.detail + f"\n\n[attachments omitted: {exc}]").strip()
            return send_email(self.cfg, report, build_bundle(report, {}, path), self.http)


def report_for_exception(
    exc: BaseException, stage: str, pages: int | None = None, seconds: float | None = None
) -> ErrorReport:
    detail = exc.detail if isinstance(exc, OmrError) else str(exc)
    return ErrorReport(
        trigger="crash",
        error_type=type(exc).__name__,
        stage=stage,
        detail=detail,
        stack_trace="".join(traceback.format_exception(exc)),
        pages=pages,
        timings={stage: seconds} if seconds is not None else {},
        versions=environment_versions(),
    )


def report_for_result(result: OmrResult, stage: str = "omr") -> ErrorReport:
    """Auto report for a successful run that raised reportable warnings (spec §11.2)."""
    reportable = [w for w in result.warnings if w.reportable]
    kinds = sorted({str(w.kind) for w in reportable})
    return ErrorReport(
        trigger="auto",
        error_type=",".join(kinds) or "unknown_warning",
        stage=stage,
        detail="; ".join(f"{w.kind}: {w.message}" for w in reportable),
        warnings=warning_lines(result.warnings),
        pages=result.pages,
        timings={stage: result.seconds},
        versions=environment_versions(),
    )


def report_for_analysis(analysis: Analysis) -> ErrorReport:
    """Auto report for a converted score with a reportable issue (spec §11.2): an OMR warning
    in REPORTABLE, the classification fallback, or no singers found at all."""
    omr = analysis.omr
    reportable = [w for w in omr.warnings if w.reportable] if omr else []
    score_issues = [w for w in analysis.score.warnings if w.startswith(REPORTABLE_SCORE_WARNINGS)]
    if not analysis.score.voices and not score_issues:
        score_issues.append("no_voices: nothing sung was found")
    kinds = sorted({str(w.kind) for w in reportable})
    kinds += sorted({w.split(":", 1)[0] for w in score_issues})
    return ErrorReport(
        trigger="auto",
        error_type=",".join(kinds) or "unknown_warning",
        stage="omr" if reportable else "analysis",
        detail="; ".join([f"{w.kind}: {w.message}" for w in reportable] + score_issues),
        warnings=(warning_lines(omr.warnings) if omr else []) + list(analysis.score.warnings),
        pages=omr.pages if omr else None,
        timings=dict(analysis.timings),
        versions=environment_versions(),
    )


def report_for_user(
    user: UserNote, result: OmrResult | None = None, stage: str = "player"
) -> ErrorReport:
    """A user pressed Report error; nothing is known to be wrong (spec §11.2)."""
    return ErrorReport(
        trigger="user",
        error_type="user_reported",
        stage=stage,
        warnings=warning_lines(result.warnings) if result else [],
        pages=result.pages if result else None,
        timings={stage: result.seconds} if result else {},
        user=user,
        versions=environment_versions(),
    )
