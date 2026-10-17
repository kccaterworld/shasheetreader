"""The report itself: a stable id, a dedupe signature, report.json, and the attachment bundle.

The format is machine-parseable on purpose (spec §11.4): the diagnostics CLI finds reports by
subject prefix and reads report.json, so field names here are a contract with that tool.
"""

from __future__ import annotations

import hashlib
import json
import platform
import re
import secrets
import sys
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from shasheetreader.omr.base import OmrWarning

REPORT_VERSION = 1

# Digits, hex blobs and paths differ between runs of the same bug; drop them from the signature.
_VOLATILE = re.compile(r"(0x[0-9a-f]+|#\d+|\d+|/\S+)", re.IGNORECASE)


@dataclass
class UserNote:
    """What the user typed into the Report error form. All optional (spec §9.2)."""

    note: str = ""
    measure: int | None = None
    voice: str = ""


@dataclass
class ErrorReport:
    trigger: str  # "user", "auto" or "crash"
    error_type: str  # exception class name, or the warning kind for auto reports
    stage: str  # pipeline stage from spec §3: "omr", "normalize", "voices", "midi", ...
    detail: str = ""
    stack_trace: str = ""
    warnings: list[str] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    pages: int | None = None
    user: UserNote = field(default_factory=UserNote)
    versions: dict[str, str] = field(default_factory=dict)
    report_id: str = field(default_factory=lambda: secrets.token_hex(4))
    created: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))

    @property
    def signature(self) -> str:
        """Stable hash of what the failure *is*, so identical errors can be deduped."""
        basis = f"{self.stage}|{self.error_type}|{_VOLATILE.sub('N', self.detail)}"
        return hashlib.sha1(basis.encode()).hexdigest()[:12]

    @property
    def subject(self) -> str:
        return f"{self.report_id} {self.error_type}"

    def to_json(self) -> str:
        body = asdict(self)
        body["report_version"] = REPORT_VERSION
        body["signature"] = self.signature
        return json.dumps(body, indent=2, sort_keys=True)

    def summary(self) -> str:
        """Plain text for the email body; the attachments hold the detail."""
        lines = [
            f"report:    {self.report_id}",
            f"signature: {self.signature}",
            f"trigger:   {self.trigger}",
            f"stage:     {self.stage}",
            f"error:     {self.error_type}",
            f"created:   {self.created}",
        ]
        if self.pages is not None:
            lines.append(f"pages:     {self.pages}")
        if self.detail:
            lines.append(f"\ndetail:\n{self.detail}")
        if self.warnings:
            lines.append("\nwarnings:\n" + "\n".join(f"  - {w}" for w in self.warnings))
        if self.timings:
            timings = ", ".join(f"{k}={v:.1f}s" for k, v in self.timings.items())
            lines.append(f"\ntimings: {timings}")
        u = self.user
        if u.note or u.measure is not None or u.voice:
            where = ", ".join(
                p for p in (f"measure {u.measure}" if u.measure is not None else "", u.voice) if p
            )
            lines.append(f"\nuser said: {u.note or '(no note)'}" + (f" [{where}]" if where else ""))
        return "\n".join(lines) + "\n"


def environment_versions() -> dict[str, str]:
    return {"python": sys.version.split()[0], "platform": platform.platform()}


def warning_lines(warnings: list[OmrWarning]) -> list[str]:
    return [f"{w.kind}: {w.message}" for w in warnings]


def build_bundle(report: ErrorReport, files: dict[str, Path], dest: Path) -> Path:
    """Zip report.json plus the named files (pdf, MusicXML, logs). Missing files are skipped."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("report.json", report.to_json())
        z.writestr("summary.txt", report.summary())
        for name, path in files.items():
            if path and path.exists():
                z.write(path, name)
    return dest
