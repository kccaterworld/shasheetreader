"""The page's own score reader (web/browser.py), for when no computer is on: it must open,
correct and download MusicXML and MIDI exactly as the server does, and import nothing the
browser lacks."""

import io
import json
import re
import subprocess
import sys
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
def client(tmp_path):
    """The server, to hold the browser's answers against."""
    config = WebConfig(work_root=tmp_path / "work")
    app = create_app(config, FakeBackend(), Reporter(REPORTING, http=FakeHttp()))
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
