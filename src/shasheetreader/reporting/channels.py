"""Brevo email with attachments, and the metadata-only Discord ping (spec §11.3)."""

from __future__ import annotations

import base64
from pathlib import Path

from shasheetreader.reporting.config import ReportingConfig
from shasheetreader.reporting.report import ErrorReport
from shasheetreader.reporting.transport import Http, HttpResponse

BREVO_URL = "https://api.brevo.com/v3/smtp/email"


class AttachmentTooLarge(Exception):
    pass


def send_email(cfg: ReportingConfig, report: ErrorReport, bundle: Path, http: Http) -> HttpResponse:
    """POST the report to Brevo with the bundle attached."""
    raw = bundle.read_bytes()
    limit = cfg.max_attachment_mb * 1024 * 1024
    if len(raw) > limit:
        raise AttachmentTooLarge(
            f"bundle is {len(raw) / 1e6:.1f} MB, limit {cfg.max_attachment_mb} MB"
        )
    payload = {
        "sender": {"email": cfg.sender_email, "name": cfg.sender_name},
        "to": [{"email": cfg.recipient}],
        "subject": f"{cfg.subject_prefix} {report.subject}",
        "textContent": report.summary(),
        "attachment": [
            {"name": f"report-{report.report_id}.zip", "content": base64.b64encode(raw).decode()}
        ],
    }
    return http.post_json(BREVO_URL, payload, {"api-key": cfg.brevo_api_key})


def ping_discord(cfg: ReportingConfig, report: ErrorReport, http: Http) -> HttpResponse:
    """Metadata only: no PDF, no MusicXML, no user text (spec §11.3)."""
    fields = {
        "report": report.report_id,
        "signature": report.signature,
        "trigger": report.trigger,
        "stage": report.stage,
        "error": report.error_type,
        "at": report.created,
    }
    content = "**error report sent** — " + " · ".join(f"{k}: `{v}`" for k, v in fields.items())
    return http.post_json(cfg.discord_webhook_url, {"content": content}, {})
