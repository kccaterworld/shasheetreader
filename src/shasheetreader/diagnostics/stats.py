"""Aggregate failures across stored reports, so the most common one can be worked on first."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from shasheetreader.diagnostics.store import StoredReport


@dataclass
class Cluster:
    signature: str
    error_type: str
    stage: str
    count: int
    report_ids: list[str]
    newest: str

    @property
    def example(self) -> str:
        return self.report_ids[0]


def clusters(reports: list[StoredReport]) -> list[Cluster]:
    """Group by signature — the server's dedupe key — biggest first."""
    grouped: dict[str, list[StoredReport]] = {}
    for report in reports:
        grouped.setdefault(report.signature or report.error_type, []).append(report)
    out = [
        Cluster(
            signature=key,
            error_type=group[0].error_type,
            stage=group[0].stage,
            count=len(group),
            report_ids=[r.report_id for r in group],
            newest=max(r.created for r in group),
        )
        for key, group in grouped.items()
    ]
    return sorted(out, key=lambda c: (-c.count, c.newest))


def counts(reports: list[StoredReport], field: str) -> list[tuple[str, int]]:
    return Counter(getattr(r, field) for r in reports).most_common()
