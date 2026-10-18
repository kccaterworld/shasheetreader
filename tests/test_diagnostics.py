"""Diagnostics CLI: unpacking pulled bundles, listing, clustering, briefs, promotion.

The end-to-end test goes the whole way a real failure travels: a server-side report is built and
"emailed" through a fake Brevo, the bundle is carried in a fake IMAP message, pulled into the
store, and turned into a fix brief.
"""

import base64
import email
import json
import zipfile
from email.message import EmailMessage
from pathlib import Path

import pytest

from shasheetreader.diagnostics import mailbox as mail
from shasheetreader.diagnostics.brief import brief_for
from shasheetreader.diagnostics.cli import main
from shasheetreader.diagnostics.corpus import export_training, promote
from shasheetreader.diagnostics.replay import Replay, replay
from shasheetreader.diagnostics.stats import clusters
from shasheetreader.diagnostics.store import ReportStore
from shasheetreader.omr.base import (
    OmrFailedError,
    OmrResult,
    OmrWarning,
    WarningKind,
)
from shasheetreader.reporting.config import ReportingConfig
from shasheetreader.reporting.report import ErrorReport, UserNote, build_bundle
from shasheetreader.reporting.service import Reporter, report_for_user
from shasheetreader.reporting.transport import HttpResponse

CONFIG = ReportingConfig(brevo_api_key="k", recipient="dev@example.com")


class FakeHttp:
    def __init__(self):
        self.posts = []

    def post_json(self, url, payload, headers):
        self.posts.append((url, payload, headers))
        return HttpResponse(201, "{}")


class FakeMailbox:
    """Holds whole RFC822 messages, like IMAP does."""

    def __init__(self, messages: dict[str, bytes]):
        self.messages = messages

    def search(self, subject_prefix):
        return [
            uid
            for uid, raw in self.messages.items()
            if subject_prefix in email.message_from_bytes(raw)["Subject"]
        ]

    def fetch(self, uid):
        return email.message_from_bytes(self.messages[uid])


def email_with(subject: str, bundle: bytes, name="report.zip") -> bytes:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = "reports@example.com"
    message.set_content("see attachment")
    message.add_attachment(bundle, maintype="application", subtype="zip", filename=name)
    return message.as_bytes()


@pytest.fixture
def pdf(tmp_path: Path) -> Path:
    path = tmp_path / "score.pdf"
    path.write_bytes(b"%PDF-1.4 fake")
    return path


@pytest.fixture
def store(tmp_path: Path) -> ReportStore:
    return ReportStore(tmp_path / "reports")


def stored(store: ReportStore, report: ErrorReport, files: dict[str, Path], tmp_path: Path):
    bundle = build_bundle(report, files, tmp_path / f"{report.report_id}.zip")
    return store.save_bundle(bundle.read_bytes())


def crash_report(detail="Audiveris exited 1") -> ErrorReport:
    return ErrorReport(
        trigger="crash",
        error_type="OmrFailedError",
        stage="omr",
        detail=detail,
        stack_trace="Traceback ...\nOmrFailedError: " + detail,
        warnings=["engine_warning: Staff#2 no recognized header clef."],
        pages=4,
    )


def test_pull_unpacks_a_bundle_from_the_mailbox(store, tmp_path, pdf):
    report = crash_report()
    bundle = build_bundle(report, {"score.pdf": pdf}, tmp_path / "b.zip").read_bytes()
    box = FakeMailbox(
        {
            "7": email_with(f"[choral-report] {report.report_id} OmrFailedError", bundle),
            "8": email_with("your invoice is ready", b"not-a-report"),
        }
    )
    fetched = list(mail.fetch_bundles(box, "[choral-report]"))
    assert [f.report_id for f in fetched] == [report.report_id]

    saved = store.save_bundle(fetched[0].raw, {"uid": fetched[0].uid})
    assert saved.pdf.read_bytes() == pdf.read_bytes()
    assert saved.error_type == "OmrFailedError" and saved.stage == "omr"
    assert json.loads((saved.directory / "pulled.json").read_text())["uid"] == "7"


def test_pull_skips_reports_already_stored(store, tmp_path, pdf):
    report = crash_report()
    bundle = build_bundle(report, {"score.pdf": pdf}, tmp_path / "b.zip").read_bytes()
    box = FakeMailbox({"7": email_with(f"[choral-report] {report.report_id} x", bundle)})
    store.save_bundle(bundle)
    assert list(mail.fetch_bundles(box, "[choral-report]", skip={report.report_id})) == []


def test_bundle_cannot_write_outside_the_report_folder(store, tmp_path):
    """Attachments arrive by email; a crafted zip must not escape the store."""
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("report.json", json.dumps({"report_id": "abcd1234"}))
        z.writestr("../../pwned.txt", "no")
    saved = store.save_bundle(evil.read_bytes())
    assert not (store.root.parent / "pwned.txt").exists()
    assert saved.report_id == "abcd1234"


def test_list_and_stats_cluster_by_signature(store, tmp_path, pdf, capsys):
    same_bug = [crash_report("Measure{#3P1} broke"), crash_report("Measure{#91P4} broke")]
    other = crash_report("Dimension out of range")
    for report in [*same_bug, other]:
        stored(store, report, {"score.pdf": pdf}, tmp_path)

    found = clusters(store.all())
    assert [c.count for c in found] == [2, 1]
    assert set(found[0].report_ids) == {r.report_id for r in same_bug}

    assert main(["--reports", str(store.root), "stats"]) == 0
    out = capsys.readouterr().out
    assert "3 report(s)" in out and "clusters" in out


def test_list_filters_by_stage(store, tmp_path, pdf, capsys):
    stored(store, crash_report(), {"score.pdf": pdf}, tmp_path)
    assert main(["--reports", str(store.root), "list", "--stage", "midi"]) == 0
    assert "no reports" in capsys.readouterr().out
    assert main(["--reports", str(store.root), "list", "--stage", "omr"]) == 0
    assert "OmrFailedError" in capsys.readouterr().out


def test_brief_is_self_contained(store, tmp_path, pdf):
    report = ErrorReport(
        trigger="user",
        error_type="user_reported",
        stage="omr",
        warnings=["notes_discarded: 5 notes dropped from overfull measures"],
        user=UserNote(note="tenors are an octave too high", measure=12, voice="Tenor"),
        pages=2,
    )
    log = tmp_path / "audiveris.log"
    log.write_text("\n".join(f"line {i}" for i in range(100)))
    saved = stored(store, report, {"score.pdf": pdf, "audiveris.log": log}, tmp_path)

    text = brief_for(saved, Replay(saved.report_id, True, 31.0, warnings_then=["notes_discarded"]))
    assert "tenors are an octave too high" in text and "m12" in text
    assert "shasheetreader-omr" in text and str(saved.pdf) in text
    assert "src/shasheetreader/omr/" in text  # points an agent at the code
    assert "line 99" in text and "line 59" not in text  # log tail only
    assert "no longer raised: `notes_discarded`" in text


def test_replay_reports_a_fixed_warning(store, tmp_path, pdf):
    report = crash_report()
    report.warnings = ["notes_discarded: 5 notes dropped", "engine_warning: noisy"]
    saved = stored(store, report, {"score.pdf": pdf}, tmp_path)

    class CleanBackend:
        name = "fake"

        def recognize(self, pdf_path, workdir):
            return OmrResult(
                musicxml=pdf_path, raw_outputs=[], log=pdf_path, pages=1, seconds=1.0,
                warnings=[OmrWarning(WarningKind.MEASURE_DURATION_REPAIRED, "2 padded")],
            )  # fmt: skip

    outcome = replay(saved, tmp_path / "work", backend=CleanBackend())
    assert outcome.ok and not outcome.still_reports
    assert outcome.fixed == ["engine_warning", "notes_discarded"]
    assert outcome.new == ["measure_duration_repaired"]


def test_replay_without_a_pdf_says_so(store, tmp_path):
    saved = stored(store, crash_report(), {}, tmp_path)
    outcome = replay(saved, tmp_path / "work")
    assert not outcome.ok and "no PDF" in outcome.error


def test_promote_and_export_training(store, tmp_path, pdf):
    saved = stored(store, crash_report(), {"score.pdf": pdf}, tmp_path)
    corrected = tmp_path / "fixed.musicxml"
    corrected.write_text("<score-partwise/>")
    corpus = tmp_path / "regression"

    case = promote(saved, corrected, corpus)
    assert case.pdf.name == "score.pdf" and case.ground_truth.name == "score.musicxml"
    meta = json.loads((case.directory / "meta.json").read_text())
    assert meta["report_id"] == saved.report_id

    (corpus / "no-truth").mkdir()
    (corpus / "no-truth" / "score.pdf").write_bytes(b"%PDF")
    manifest = export_training(corpus, tmp_path / "training")
    lines = [json.loads(line) for line in manifest.read_text().splitlines()]
    assert len(lines) == 1 and lines[0]["report_id"] == saved.report_id


def test_report_travels_from_server_to_brief(store, tmp_path, pdf):
    """End to end: a user report is emailed, pulled from the mailbox, and briefed."""
    http = FakeHttp()
    result = OmrResult(
        musicxml=pdf, raw_outputs=[], log=pdf, pages=1, seconds=9.0,
        warnings=[OmrWarning(WarningKind.NOTES_DISCARDED, "5 notes dropped")],
    )  # fmt: skip
    report = report_for_user(UserNote(note="alto enters too early", measure=5), result)
    assert Reporter(CONFIG, http=http).send(report, {"score.pdf": pdf}).emailed

    (_, payload, _) = http.posts[0]
    assert payload["subject"].startswith("[choral-report] ")
    bundle = base64.b64decode(payload["attachment"][0]["content"])
    box = FakeMailbox({"1": email_with(payload["subject"], bundle)})

    (fetched,) = list(mail.fetch_bundles(box, "[choral-report]"))
    assert fetched.report_id == report.report_id
    saved = store.save_bundle(fetched.raw)
    assert "alto enters too early" in brief_for(saved)
    assert saved.pdf.read_bytes() == pdf.read_bytes()


def test_unconfigured_pull_exits_with_a_message(store, capsys, monkeypatch):
    monkeypatch.delenv("IMAP_USER", raising=False)
    monkeypatch.delenv("IMAP_PASSWORD", raising=False)
    assert main(["--reports", str(store.root), "pull"]) == 2
    assert "IMAP_USER" in capsys.readouterr().err


def test_show_missing_report_is_an_error(store, capsys):
    assert main(["--reports", str(store.root), "show", "nope"]) == 1
    assert "no report nope" in capsys.readouterr().err


def test_omr_error_detail_survives_into_the_report():
    exc = OmrFailedError("engine exited 1", log=Path("/tmp/x.log"))
    assert exc.user_message and exc.detail == "engine exited 1"
