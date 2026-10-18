"""The local reports directory: one folder per report, unpacked from its emailed bundle.

Layout (default `~/.shasheetreader/reports/`, override with SHASHEETREADER_REPORTS):

    <report-id>/
        report.json      the machine-readable report (spec §11.4)
        summary.txt      the email body
        score.pdf        the user's PDF, when it was attached
        ...              MusicXML and logs, under the names the bundle used
        pulled.json      where this copy came from: mailbox uid, subject, fetch time
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_ROOT = Path.home() / ".shasheetreader" / "reports"


def reports_root() -> Path:
    return Path(os.environ.get("SHASHEETREADER_REPORTS", DEFAULT_ROOT)).expanduser()


@dataclass(frozen=True)
class StoredReport:
    directory: Path
    data: dict

    @property
    def report_id(self) -> str:
        return self.data.get("report_id", self.directory.name)

    @property
    def created(self) -> str:
        return self.data.get("created", "")

    @property
    def signature(self) -> str:
        return self.data.get("signature", "")

    @property
    def error_type(self) -> str:
        return self.data.get("error_type", "?")

    @property
    def stage(self) -> str:
        return self.data.get("stage", "?")

    @property
    def trigger(self) -> str:
        return self.data.get("trigger", "?")

    @property
    def pdf(self) -> Path | None:
        return next((p for p in sorted(self.directory.glob("*.pdf"))), None)

    @property
    def musicxml(self) -> Path | None:
        """The MusicXML the server produced, if the run got that far."""
        found = sorted(self.directory.glob("*.musicxml")) + sorted(self.directory.glob("*.mxl"))
        return found[0] if found else None

    @property
    def user_note(self) -> str:
        user = self.data.get("user") or {}
        where = ", ".join(
            str(p)
            for p in (
                f"m{user['measure']}" if user.get("measure") is not None else "",
                user.get("voice", ""),
            )
            if p
        )
        note = user.get("note", "")
        return f"{note} [{where}]" if note and where else note or where

    def files(self) -> list[Path]:
        return sorted(p for p in self.directory.rglob("*") if p.is_file())


class ReportStore:
    def __init__(self, root: Path | None = None):
        self.root = (root or reports_root()).expanduser()

    def save_bundle(self, raw: bytes, source: dict | None = None) -> StoredReport:
        """Unpack one emailed bundle. Re-saving the same report id overwrites it."""
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            if "report.json" not in z.namelist():
                raise ValueError("not a report bundle: no report.json inside")
            data = json.loads(z.read("report.json"))
            directory = self.root / data.get("report_id", "unknown")
            directory.mkdir(parents=True, exist_ok=True)
            for name in z.namelist():
                # Zip entries come from an email; never let one escape the report folder.
                target = (directory / name).resolve()
                if not target.is_relative_to(directory.resolve()) or name.endswith("/"):
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(name))
        if source is not None:
            (directory / "pulled.json").write_text(
                json.dumps({**source, "pulled_at": datetime.now(UTC).isoformat()}, indent=2)
            )
        return StoredReport(directory, data)

    def load(self, report_id: str) -> StoredReport:
        directory = self.root / report_id
        path = directory / "report.json"
        if not path.exists():
            raise FileNotFoundError(f"no report {report_id} in {self.root}")
        return StoredReport(directory, json.loads(path.read_text()))

    def all(self) -> list[StoredReport]:
        """Newest first."""
        out = []
        for path in self.root.glob("*/report.json"):
            try:
                out.append(StoredReport(path.parent, json.loads(path.read_text())))
            except json.JSONDecodeError:
                continue
        return sorted(out, key=lambda r: (r.created, r.report_id), reverse=True)

    def has(self, report_id: str) -> bool:
        return (self.root / report_id / "report.json").exists()
