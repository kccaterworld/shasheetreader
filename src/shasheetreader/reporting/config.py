"""Reporting configuration, all from environment variables (spec §9.4, §11.3).

Secrets never have defaults. With no Brevo key or recipient the reporter stays disabled and
callers still work: reports are built and logged, just not sent.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


@dataclass(frozen=True)
class ReportingConfig:
    brevo_api_key: str = ""
    recipient: str = ""  # developer's address
    sender_email: str = "reports@shasheetreader.invalid"
    sender_name: str = "shasheetreader"
    discord_webhook_url: str = ""
    subject_prefix: str = "[choral-report]"
    reports_per_hour: int = 50
    dedupe_hours: int = 24
    max_attachment_mb: int = 8  # Brevo rejects larger payloads

    @classmethod
    def from_env(cls) -> ReportingConfig:
        return cls(
            brevo_api_key=os.environ.get("BREVO_API_KEY", ""),
            recipient=os.environ.get("REPORT_EMAIL_TO", ""),
            sender_email=os.environ.get("REPORT_EMAIL_FROM", cls.sender_email),
            sender_name=os.environ.get("REPORT_EMAIL_FROM_NAME", cls.sender_name),
            discord_webhook_url=os.environ.get("DISCORD_WEBHOOK_URL", ""),
            reports_per_hour=_int("REPORTS_PER_HOUR", cls.reports_per_hour),
            dedupe_hours=_int("REPORT_DEDUPE_HOURS", cls.dedupe_hours),
            max_attachment_mb=_int("REPORT_MAX_ATTACHMENT_MB", cls.max_attachment_mb),
        )

    @property
    def email_enabled(self) -> bool:
        return bool(self.brevo_api_key and self.recipient)

    @property
    def discord_enabled(self) -> bool:
        return bool(self.discord_webhook_url)
