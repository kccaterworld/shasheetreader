"""The page's own score reader (web/browser.py), for when no computer is on: it must open,
correct and download MusicXML and MIDI exactly as the server does, report what the server would
report, and import nothing the browser lacks."""

import base64
import io
import json
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_web import (
    PIANO_ONLY,
    REPORTING,
    SCORE,
    FakeBackend,
    FakeHttp,
    _midi_bytes,
    save,
    upload_musicxml,
    wait,
)

from shasheetreader.reporting.service import Reporter
from shasheetreader.web import browser
from shasheetreader.web.app import create_app
from shasheetreader.web.config import WebConfig
from shasheetreader.web.scores import NO_VOICES, NOT_SUNG_AFTER_EDIT

ROOT = Path(__file__).resolve().parents[1]
OPTIONS = {"order": "written", "tempo": 90, "featured": 1, "vol": "0.8,0.6", "pan": "-0.5,0.5"}


@pytest.fixture
def http():
    """What the server sends: its reports' emails."""
    return FakeHttp()


@pytest.fixture
def client(tmp_path, http):
    """The server, to hold the browser's answers against."""
    config = WebConfig(work_root=tmp_path / "work")
    app = create_app(config, FakeBackend(), Reporter(REPORTING, http=http))
    with TestClient(app) as client:
        yield client


@pytest.fixture(autouse=True)
def _fresh():
    yield
    for job_id in list(browser._jobs):
        browser.close(job_id)


def opened(tmp_path, data: bytes, name: str, job_id: str = "local-1") -> dict:
    upload = tmp_path / f"upload{Path(name).suffix}"
    upload.write_bytes(data)
    return browser.open_file(job_id, name, str(upload))


def server_job(client, data: bytes, name: str) -> str:
    return wait(client, upload_musicxml(client, data, name).json()["id"])["id"]


def test_a_score_opens_as_the_server_reads_it(client, tmp_path):
    job_id = server_job(client, SCORE.encode(), "Test Hymn.musicxml")
    here = opened(tmp_path, SCORE.encode(), "Test Hymn.musicxml")
    assert here["player"] == client.get(f"/api/jobs/{job_id}/player").json()
    assert here["musicxml"] == SCORE
    assert browser.score_name("local-1")["name"] == "Test_Hymn.musicxml"


def test_downloads_are_the_servers_byte_for_byte(client, tmp_path):
    job_id = server_job(client, SCORE.encode(), "Test Hymn.musicxml")
    opened(tmp_path, SCORE.encode(), "Test Hymn.musicxml")
    query = "&".join(f"{k}={v}" for k, v in OPTIONS.items())
    for kind in ("isolated", "predominant"):
        made = browser.midi("local-1", 0, kind, **OPTIONS)
        served = client.get(f"/api/jobs/{job_id}/midi/0/{kind}?{query}")
        assert Path(made["file"]).read_bytes() == served.content
        assert served.headers["content-disposition"].endswith(f'filename="{made["name"]}"')

    made = browser.zip_all("local-1", **OPTIONS)
    served = zipfile.ZipFile(io.BytesIO(client.get(f"/api/jobs/{job_id}/all.zip?{query}").content))
    with zipfile.ZipFile(made["file"]) as here:
        assert here.namelist() == served.namelist()
        assert all(here.read(n) == served.read(n) for n in here.namelist())


def test_midi_opens_as_a_score(tmp_path):
    here = opened(tmp_path, _midi_bytes(), "Hymn.mid")
    assert here["player"]["title"] == "Hymn"
    assert [v["name"] for v in here["player"]["voices"]] == ["Soprano", "Alto"]
    assert "<score-partwise" in here["musicxml"]


@pytest.mark.parametrize(
    ("data", "name", "status", "message"),
    [
        (b"not xml at all", "notes.xml", 400, "This file is not MusicXML that can be read."),
        (b"not midi", "notes.mid", 400, "This file is not a MIDI file that can be read."),
        (b"%PDF-1.7", "hymn.pdf", 400, browser.NOT_HERE),
        (PIANO_ONLY.encode(), "piano.musicxml", 422, NO_VOICES),
    ],
)
def test_a_file_that_cannot_be_played_says_why(tmp_path, data, name, status, message):
    with pytest.raises(browser.UserError) as refused:
        opened(tmp_path, data, name)
    assert (refused.value.status, str(refused.value)) == (status, message)
    assert not browser._jobs and not list(browser._root().iterdir())
    # The user's own file is wrong: not reported, as on a server. No singers is reported.
    assert (refused.value.report is not None) == (status == 422)


def test_corrections_are_read_again_as_the_server_does(client, tmp_path):
    job_id = server_job(client, SCORE.encode(), "Test Hymn.musicxml")
    opened(tmp_path, SCORE.encode(), "Test Hymn.musicxml")
    fixed = SCORE.replace("<step>D</step><octave>5</octave>", "<step>E</step><octave>5</octave>")
    draft = tmp_path / "draft"
    draft.write_text(fixed)
    assert browser.save("local-1", str(draft))["player"] == save(client, job_id, fixed).json()


@pytest.mark.parametrize(
    ("xml", "status", "message"),
    [("not a score", 400, "This file is not MusicXML that can be read."),
     (PIANO_ONLY, 422, NOT_SUNG_AFTER_EDIT)],
)  # fmt: skip
def test_a_correction_that_breaks_the_score_changes_nothing(tmp_path, xml, status, message):
    before = opened(tmp_path, SCORE.encode(), "Test Hymn.musicxml")["player"]
    draft = tmp_path / "draft"
    draft.write_text(xml)
    with pytest.raises(browser.UserError) as refused:
        browser.save("local-1", str(draft))
    assert (refused.value.status, str(refused.value)) == (status, message)
    assert browser.player_payload(browser._jobs["local-1"].analysis, "Test Hymn.musicxml") == before


def test_calls_from_the_page_answer_in_json(tmp_path):
    upload = tmp_path / "upload.musicxml"
    upload.write_text(SCORE)
    args = {"job_id": "local-2", "filename": "Test Hymn.musicxml", "upload": str(upload)}
    assert json.loads(browser.handle("open", json.dumps(args)))["ok"]["player"]["voices"]
    too_fast = {"job_id": "local-2", "voice": 0, "kind": "isolated", "tempo": 500}
    assert json.loads(browser.handle("midi", json.dumps(too_fast))) == {
        "error": {"status": 422, "message": "Tempo must be 20-300 BPM."}
    }
    gone = json.loads(browser.handle("zip", json.dumps({"job_id": "nope"})))
    assert gone["error"]["status"] == 404
    broken = json.loads(browser.handle("midi", json.dumps({"job_id": "local-2"})))
    assert broken["error"]["status"] == 500  # a missing argument: a bug, still answered
    assert json.loads(browser.handle("close", json.dumps({"job_id": "local-2"}))) == {"ok": {}}


def test_it_imports_nothing_the_browser_lacks():
    """Pyodide has the standard library and the mido and packaging wheels, nothing else."""
    code = ("import sys, shasheetreader.web.browser; "
            "print(sorted({m.split('.')[0] for m in sys.modules} & "
            "{'numpy', 'pymupdf', 'fitz', 'fastapi', 'starlette', 'av', 'onnxruntime', 'PIL', "
            "'pydantic', 'dotenv', 'uvicorn', 'multipart'}))")  # fmt: skip
    found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert found.stdout.strip() == "[]"


def test_the_page_carries_every_module_it_imports():
    """The worker's list of Python files (local.worker.ts) covers what web/browser.py imports."""
    code = ("import sys, shasheetreader.web.browser; "
            "print(*sorted(m for m in sys.modules if m.startswith('shasheetreader')))")  # fmt: skip
    found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    worker = (ROOT / "frontend/src/lib/local.worker.ts").read_text()
    patterns = re.findall(r"'\.\./\.\./\.\./src/(shasheetreader/[^']+\.py)'", worker)
    carried = {p for pattern in patterns for p in (ROOT / "src").glob(pattern)}
    for module in found.stdout.split():
        parts = module.split(".")
        path = ROOT / "src" / Path(*parts)
        path = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
        assert path in carried, f"{module} is imported in the browser but not carried by the page"


# Reports: what the server would send, the page sends through the Supabase project.

GUESSED = """<?xml version="1.0"?><score-partwise>
<part-list><score-part id="P1"><part-name></part-name></score-part></part-list>
<part id="P1"><measure number="1"><attributes><divisions>4</divisions><time><beats>4</beats>
<beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes>
<note><pitch><step>C</step><octave>5</octave></pitch><duration>16</duration><type>whole</type></note>
</measure></part></score-partwise>"""

# The fields a report from the page must share with the server's (timings and ids differ).
SAME = ("trigger", "error_type", "stage", "detail", "warnings", "user")


def servers_report(http, after: int = 0, timeout: float = 5.0) -> tuple[dict, set[str]]:
    """The server's latest emailed report: report.json, and the names in its bundle."""
    deadline = time.monotonic() + timeout
    while len(http.emails()) <= after and time.monotonic() < deadline:
        time.sleep(0.02)  # automatic reports go out in the background
    raw = base64.b64decode(http.emails()[-1]["attachment"][0]["content"])
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        return json.loads(bundle.read("report.json")), set(bundle.namelist())


def attached(sent: dict) -> dict[str, bytes]:
    """The files a report from the page carries."""
    if not sent["bundle"]:
        return {}
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(sent["bundle"]))) as bundle:
        return {name: bundle.read(name) for name in bundle.namelist()}


def test_no_singers_is_reported_as_the_server_reports_it(client, http, tmp_path):
    server_job(client, PIANO_ONLY.encode(), "piano.musicxml")
    server, server_files = servers_report(http)
    with pytest.raises(browser.UserError) as refused:
        opened(tmp_path, PIANO_ONLY.encode(), "piano.musicxml")
    sent = refused.value.report
    assert {k: sent["report"][k] for k in SAME} == {k: server[k] for k in SAME}
    assert sent["report"]["versions"]["reader"] == "browser"
    assert set(attached(sent)) == {"score.musicxml"} <= server_files
    assert attached(sent)["score.musicxml"].decode() == PIANO_ONLY


def test_a_reading_that_guessed_the_singers_opens_and_is_reported(client, http, tmp_path):
    server_job(client, GUESSED.encode(), "guess.musicxml")
    server, _ = servers_report(http)
    here = opened(tmp_path, GUESSED.encode(), "guess.musicxml")
    assert here["player"]["voices"]  # it opens all the same
    assert here["report"]["report"]["error_type"] == "classification_fallback"
    assert {k: here["report"]["report"][k] for k in SAME} == {k: server[k] for k in SAME}
    # Opened again after a reload: a server reads a score once, so nothing is sent twice.
    again = tmp_path / "again.musicxml"
    again.write_text(GUESSED)
    assert "report" not in browser.open_file("again", "guess.musicxml", str(again), report=False)
    again.write_text(PIANO_ONLY)
    with pytest.raises(browser.UserError) as refused:
        browser.open_file("again2", "piano.musicxml", str(again), report=False)
    assert refused.value.report is None


def test_report_a_problem_sends_what_the_server_sends(client, http, tmp_path):
    job_id = server_job(client, SCORE.encode(), "Test Hymn.musicxml")
    said = {"note": "the alto is a third low", "measure": 2, "voice": "Alto"}
    assert client.post(f"/api/jobs/{job_id}/report", json=said).json()["sent"]
    server, server_files = servers_report(http)
    opened(tmp_path, SCORE.encode(), "Test Hymn.musicxml")
    sent = browser.report("local-1", **said)["report"]
    assert {k: sent["report"][k] for k in SAME} == {k: server[k] for k in SAME}
    assert set(attached(sent)) == {"score.musicxml"} <= server_files


def test_report_a_problem_carries_corrections_and_stops_at_three(tmp_path):
    opened(tmp_path, SCORE.encode(), "Test Hymn.musicxml")
    fixed = SCORE.replace("<step>D</step><octave>5</octave>", "<step>E</step><octave>5</octave>")
    draft = tmp_path / "draft"
    draft.write_text(fixed)
    browser.save("local-1", str(draft))
    sent = browser.report("local-1", note="better now?")["report"]
    assert sent["report"]["user"]["note"] == (
        "better now?\n\n(Corrected in the editor before this report.)"
    )
    assert attached(sent)["edited.musicxml"].decode() == fixed
    browser.report("local-1")
    browser.report("local-1")
    answer = json.loads(browser.handle("report", json.dumps({"job_id": "local-1"})))
    assert answer == {"error": {"status": 429, "message": browser.ENOUGH_REPORTS}}


def test_a_crash_is_reported_with_the_file(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("the reader tripped at bar 12")

    upload = tmp_path / "upload.musicxml"
    upload.write_text(SCORE)
    monkeypatch.setattr(browser, "read_sung", broken)
    args = {"job_id": "local-3", "filename": "Test Hymn.musicxml", "upload": str(upload)}
    answer = json.loads(browser.handle("open", json.dumps(args)))
    assert answer["error"]["status"] == 500
    report = answer["report"]["report"]
    assert (report["trigger"], report["error_type"], report["stage"]) == (
        "crash", "RuntimeError", "browser-open")  # fmt: skip
    assert "the reader tripped at bar 12" in report["stack_trace"]
    assert attached(answer["report"]) == {"score.musicxml": SCORE.encode()}
    assert not list(browser._root().iterdir())  # and the folder is gone after


def test_a_crash_with_a_score_open_attaches_the_score(tmp_path, monkeypatch):
    opened(tmp_path, SCORE.encode(), "Test Hymn.musicxml")
    monkeypatch.setattr(browser, "write_voice", lambda *a: 1 / 0)
    args = {"job_id": "local-1", "voice": 0, "kind": "isolated"}
    answer = json.loads(browser.handle("midi", json.dumps(args)))
    assert answer["report"]["report"]["error_type"] == "ZeroDivisionError"
    assert set(attached(answer["report"])) == {"score.musicxml"}


def test_a_score_too_big_to_email_is_reported_without_it(tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "MAX_BUNDLE_BYTES", 100)
    with pytest.raises(browser.UserError) as refused:
        opened(tmp_path, PIANO_ONLY.encode(), "piano.musicxml")
    sent = refused.value.report
    assert sent["bundle"] is None
    assert "[attachments omitted:" in sent["report"]["detail"]


def test_a_crash_while_checking_the_file_attaches_it_as_uploaded(tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "check_midi", lambda *a: [][0])
    with pytest.raises(browser.UserError) as refused:
        opened(tmp_path, _midi_bytes(), "Hymn.mid")
    assert refused.value.status == 500
    assert attached(refused.value.report) == {"upload.mid": _midi_bytes()}
