"""Error reporting: bundling, throttling, Brevo email, and the metadata-only Discord ping."""

import base64
import json
import random
import zipfile
from pathlib import Path

import pytest

from shasheetreader.omr.base import OmrFailedError, OmrResult, OmrWarning, WarningKind
from shasheetreader.reporting import transport
from shasheetreader.reporting.channels import BREVO_URL
from shasheetreader.reporting.config import ReportingConfig
from shasheetreader.reporting.report import ErrorReport, UserNote, build_bundle
from shasheetreader.reporting.service import (
    Reporter,
    report_for_exception,
    report_for_result,
    report_for_user,
)
from shasheetreader.reporting.throttle import ReportThrottle
from shasheetreader.reporting.transport import HttpResponse, UrllibHttp

CONFIG = ReportingConfig(
    brevo_api_key="key", recipient="dev@example.com", discord_webhook_url="https://discord/hook"
)


class FakeHttp:
    """Records posts; `status` can be changed to simulate a channel being down."""

    def __init__(self, status: int = 201):
        self.status = status
        self.posts: list[tuple[str, dict, dict]] = []

    def post_json(self, url, payload, headers):
        self.posts.append((url, payload, headers))
        return HttpResponse(self.status, "{}")

    def to(self, url_part: str) -> list[dict]:
        return [p for u, p, _ in self.posts if url_part in u]


@pytest.fixture
def result(tmp_path: Path) -> OmrResult:
    mxl = tmp_path / "score.musicxml"
    mxl.write_text("<score-partwise/>")
    log = tmp_path / "audiveris.log"
    log.write_text("WARN something")
    return OmrResult(
        musicxml=mxl,
        raw_outputs=[],
        log=log,
        pages=3,
        seconds=42.0,
        warnings=[
            OmrWarning(WarningKind.NOTES_DISCARDED, "5 notes dropped from overfull measures"),
            OmrWarning(WarningKind.MEASURE_DURATION_REPAIRED, "8 measures padded"),
        ],
    )


@pytest.fixture
def pdf(tmp_path: Path) -> Path:
    path = tmp_path / "score.pdf"
    path.write_bytes(b"%PDF-1.4 fake")
    return path


def test_signature_ignores_volatile_detail():
    a = ErrorReport("crash", "OmrFailedError", "omr", detail="Measure{#12P3} at /tmp/abc/x.pdf")
    b = ErrorReport("crash", "OmrFailedError", "omr", detail="Measure{#99P7} at /tmp/zzz/y.pdf")
    different = ErrorReport("crash", "OmrFailedError", "midi", detail="Measure{#12P3}")
    assert a.signature == b.signature
    assert a.signature != different.signature
    assert a.report_id != b.report_id


def test_bundle_contains_report_json_and_files(tmp_path, pdf, result):
    report = report_for_result(result)
    bundle = build_bundle(
        report,
        {
            "score.pdf": pdf,
            "score.musicxml": result.musicxml,
            "logs/omr.log": result.log,
            "absent.txt": tmp_path / "nope",
        },  # fmt: skip
        tmp_path / "b.zip",
    )
    with zipfile.ZipFile(bundle) as z:
        names = set(z.namelist())
        body = json.loads(z.read("report.json"))
    assert names == {"report.json", "summary.txt", "score.pdf", "score.musicxml", "logs/omr.log"}
    assert body["trigger"] == "auto"
    assert body["error_type"] == "notes_discarded"  # the repaired measure is not a trigger
    assert body["pages"] == 3 and body["signature"] == report.signature


def test_email_and_discord_are_both_sent(tmp_path, pdf, result):
    http = FakeHttp()
    outcome = Reporter(CONFIG, http=http).send(report_for_result(result), {"score.pdf": pdf})
    assert outcome.emailed and outcome.pinged and not outcome.problems

    (email,) = http.to(BREVO_URL)
    assert email["subject"].startswith("[choral-report] ")
    assert email["to"] == [{"email": "dev@example.com"}]
    attachment = email["attachment"][0]
    with zipfile.ZipFile(tmp_path / "sent.zip", "w"):
        pass
    (tmp_path / "sent.zip").write_bytes(base64.b64decode(attachment["content"]))
    with zipfile.ZipFile(tmp_path / "sent.zip") as z:
        assert "score.pdf" in z.namelist()


def test_discord_ping_carries_no_content(result, pdf):
    http = FakeHttp()
    user = UserNote(note="bass line is wrong in the fugue", measure=42, voice="Bass")
    report = report_for_user(user, result)
    Reporter(CONFIG, http=http).send(report, {"score.pdf": pdf})
    (ping,) = http.to("discord")
    assert set(ping) == {"content"}
    assert report.report_id in ping["content"] and "fugue" not in ping["content"]
    assert "attachment" not in ping


def test_user_note_reaches_the_email_body(result):
    report = report_for_user(UserNote(note="wrong notes", measure=7, voice="Alto"))
    assert "wrong notes" in report.summary() and "measure 7" in report.summary()


def test_duplicate_auto_reports_are_deduped(pdf, result):
    http = FakeHttp()
    reporter = Reporter(CONFIG, http=http)
    first = reporter.send(report_for_result(result), {"score.pdf": pdf})
    second = reporter.send(report_for_result(result), {"score.pdf": pdf})
    assert first.emailed and not second.emailed
    assert second.suppressed and "duplicate" in second.suppressed
    assert len(http.to(BREVO_URL)) == 1


def test_user_reports_are_never_deduped(pdf):
    http = FakeHttp()
    reporter = Reporter(CONFIG, http=http)
    for _ in range(3):
        assert reporter.send(report_for_user(UserNote(note="bad")), {"score.pdf": pdf}).emailed
    assert len(http.to(BREVO_URL)) == 3


def test_hourly_cap_applies_to_user_reports(pdf):
    http = FakeHttp()
    reporter = Reporter(CONFIG, http=http, throttle=ReportThrottle(per_hour=2, dedupe_hours=24))
    outcomes = [reporter.send(report_for_user(UserNote()), {"score.pdf": pdf}) for _ in range(4)]
    assert [o.emailed for o in outcomes] == [True, True, False, False]
    assert "hourly limit" in outcomes[-1].suppressed


def test_failed_send_is_not_recorded_so_it_can_retry(pdf, result):
    http = FakeHttp(status=500)
    reporter = Reporter(CONFIG, http=http)
    first = reporter.send(report_for_result(result), {"score.pdf": pdf})
    assert not first.sent and any("brevo 500" in p for p in first.problems)
    http.status = 201
    assert reporter.send(report_for_result(result), {"score.pdf": pdf}).emailed


def test_oversized_bundle_is_sent_without_attachments(tmp_path, result):
    """A huge score is exactly the kind that fails, so the report must still go out."""
    big = tmp_path / "big.pdf"
    big.write_bytes(random.randbytes(2_000_000))  # incompressible
    cfg = ReportingConfig(brevo_api_key="k", recipient="dev@example.com", max_attachment_mb=1)
    http = FakeHttp()
    outcome = Reporter(cfg, http=http).send(report_for_result(result), {"score.pdf": big})
    assert outcome.emailed
    assert any("attachments dropped" in p and "limit 1 MB" in p for p in outcome.problems)
    (email,) = http.to(BREVO_URL)
    sent = tmp_path / "sent.zip"
    sent.write_bytes(base64.b64decode(email["attachment"][0]["content"]))
    with zipfile.ZipFile(sent) as z:
        assert z.namelist() == ["report.json", "summary.txt"]
    assert "attachments omitted" in email["textContent"]


def test_unconfigured_reporter_does_not_send(pdf, result):
    http = FakeHttp()
    outcome = Reporter(ReportingConfig(), http=http).send(report_for_result(result), {})
    assert not outcome.sent and outcome.suppressed == "reporting is not configured"
    assert http.posts == []


def test_exception_report_keeps_the_stack_trace(pdf):
    try:
        raise OmrFailedError("Audiveris exited 1", log=pdf)
    except OmrFailedError as exc:
        report = report_for_exception(exc, stage="omr", pages=2, seconds=12.5)
    assert report.error_type == "OmrFailedError" and report.detail == "Audiveris exited 1"
    assert "OmrFailedError" in report.stack_trace and report.timings == {"omr": 12.5}


def test_config_from_env(monkeypatch):
    monkeypatch.setenv("BREVO_API_KEY", "abc")
    monkeypatch.setenv("REPORT_EMAIL_TO", "me@example.com")
    monkeypatch.setenv("REPORTS_PER_HOUR", "7")
    monkeypatch.setenv("REPORT_DEDUPE_HOURS", "not-a-number")
    cfg = ReportingConfig.from_env()
    assert cfg.email_enabled and not cfg.discord_enabled
    assert cfg.reports_per_hour == 7
    assert cfg.dedupe_hours == 24  # bad value falls back to the default


def test_every_request_names_itself(monkeypatch):
    """Discord's Cloudflare answers Python's default User-Agent with 403 "error code: 1010"."""
    sent = []

    class Answer:
        status = 204

        def read(self):
            return b""

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(request, timeout):
        sent.append(request)
        return Answer()

    monkeypatch.setattr(transport.urllib.request, "urlopen", urlopen)
    http = UrllibHttp()
    assert http.post_json("https://discord.example/hook", {"content": "hi"}, {}).ok
    assert http.send("GET", "https://supabase.example/rest", headers={"apikey": "k"}).ok
    for request in sent:
        assert request.get_header("User-agent") == transport.USER_AGENT
    assert sent[1].get_header("Apikey") == "k"


def test_the_page_relay_samples_match_this_reporter():
    """deploy/send-report/index.ts copies ErrorReport's signature and summary; its tests check
    them against samples.json, and this checks samples.json against the real thing."""
    relay = Path(__file__).parents[1] / "deploy/send-report"
    samples = json.loads((relay / "samples.json").read_text())
    for sample in samples:
        fields = dict(sample["report"])
        report = ErrorReport(**{**fields, "user": UserNote(**fields["user"])})
        assert (report.signature, report.summary()) == (sample["signature"], sample["summary"])
