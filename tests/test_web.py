"""The web API end to end, with a fake OMR engine: queue, progress, downloads, reports, cleanup."""

import base64
import io
import threading
import time
import zipfile
from pathlib import Path

import mido
import pymupdf
import pytest
from fastapi.testclient import TestClient
from videos import frame, page_image, title_card, write_video

from shasheetreader.core.midi import FEATURED_VELOCITY
from shasheetreader.omr.base import (
    OmrCancelledError,
    OmrResult,
    OmrTimeoutError,
    OmrWarning,
    WarningKind,
)
from shasheetreader.pipeline import analyze
from shasheetreader.reporting.config import ReportingConfig
from shasheetreader.reporting.service import PDF_NOTICE, Reporter
from shasheetreader.reporting.transport import HttpResponse
from shasheetreader.web.app import create_app
from shasheetreader.web.config import WebConfig
from shasheetreader.web.jobs import (
    JOB_MARKER,
    NO_VOICES,
    JobQueue,
    ReportSender,
    Stage,
    State,
    _JobProgress,
)
from shasheetreader.web.ratelimit import RateLimiter, client_ip
from shasheetreader.web.summary import user_warnings

ATTRS = ("<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type>"
         "</time><clef><sign>G</sign><line>2</line></clef></attributes>")  # fmt: skip


def _note(step, octave, voice, duration=4, lyric="", tie=""):
    ties = "".join(f'<tie type="{t}"/>' for t in tie.split()) if tie else ""
    words = f"<lyric><text>{lyric}</text></lyric>" if lyric else ""
    return (f"<note><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
            f"<duration>{duration}</duration>{ties}<voice>{voice}</voice><staff>1</staff>"
            f"{words}</note>")  # fmt: skip


def _choir_bar(number, top, low, attrs="", extra=""):
    return (f'<measure number="{number}">{attrs}{extra}{top}<backup><duration>16</duration>'
            f"</backup>{low}</measure>")  # fmt: skip


REPEAT_START = '<barline location="left"><repeat direction="forward"/></barline>'
REPEAT_END = '<barline location="right"><repeat direction="backward"/></barline>'
CHOIR = "".join([
    _choir_bar(1, _note("C", 5, 1, 8, "Glo-", "start") + _note("C", 5, 1, 8, tie="stop"),
               _note("E", 4, 2, 16), ATTRS, REPEAT_START),
    _choir_bar(2, _note("D", 5, 1, 16, "ri-"), _note("F", 4, 2, 16)).replace(
        "</measure>", REPEAT_END + "</measure>"),
    _choir_bar(3, _note("E", 5, 1, 16, "a"), _note("G", 4, 2, 16)),
])  # fmt: skip
PIANO = "".join(
    f'<measure number="{i}">{ATTRS if i == 1 else ""}{_note("C", 3, 1, 16)}</measure>'
    for i in (1, 2, 3)
)
SCORE = f"""<?xml version="1.0"?><score-partwise>
<work><work-title>Test Hymn</work-title></work>
<part-list><score-part id="P1"><part-name>Soprano Alto</part-name></score-part>
<score-part id="P2"><part-name>Piano</part-name></score-part></part-list>
<part id="P1">{CHOIR}</part><part id="P2">{PIANO}</part></score-partwise>"""
PIANO_ONLY = f"""<?xml version="1.0"?><score-partwise>
<part-list><score-part id="P2"><part-name>Piano</part-name></score-part></part-list>
<part id="P2">{PIANO}</part></score-partwise>"""


class FakeBackend:
    """Stands in for Audiveris: reports pages, can wait for a release, fail, or warn."""

    name = "fake"

    def __init__(self, xml=SCORE, pages=2, fail=None, warnings=(), hold=False):
        self.xml, self.pages, self.fail, self.warnings = xml, pages, fail, list(warnings)
        self.release = threading.Event()
        if not hold:
            self.release.set()
        self.started = threading.Event()
        self.seen_cancel = False

    def recognize(self, pdf, workdir, progress=None):
        workdir.mkdir(parents=True, exist_ok=True)
        progress.pages(0, self.pages)
        self.started.set()
        progress.pages(1, self.pages)
        while not self.release.wait(0.01):
            if progress.cancelled():
                self.seen_cancel = True
                raise OmrCancelledError("cancelled")
        if self.fail:
            raise self.fail
        progress.pages(self.pages, self.pages)
        out = workdir / "score.corrected.musicxml"
        out.write_text(self.xml)
        log = workdir / "audiveris.log"
        log.write_text("INFO done\n")
        return OmrResult(out, [], log, self.pages, 1.5, list(self.warnings))


class FakeHttp:
    def __init__(self):
        self.posts = []

    def post_json(self, url, payload, headers):
        self.posts.append((url, payload))
        return HttpResponse(201, "{}")

    def emails(self) -> list[dict]:
        return [p for u, p in self.posts if "brevo" in u]


REPORTING = ReportingConfig(brevo_api_key="key", recipient="dev@example.com",
                            discord_webhook_url="https://discord.example/hook")  # fmt: skip


def _pdf_bytes(pages: int = 2) -> bytes:
    doc = pymupdf.open()
    for n in range(pages):
        doc.new_page().insert_text((72, 72), f"page {n + 1}")
    return doc.tobytes()


@pytest.fixture
def make(tmp_path):
    """make(backend=..., shares=..., **config) -> (client, http); the app runs its worker for
    real."""
    clients = []

    def build(backend=None, reporting=REPORTING, shares=None, **cfg):
        http = FakeHttp()
        config = WebConfig(work_root=tmp_path / "work", **cfg)
        app = create_app(config, backend or FakeBackend(), Reporter(reporting, http=http), shares)
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return client, http

    yield build
    for client in clients:
        client.__exit__(None, None, None)


def upload(client, data: bytes | None = None, name="hymn.pdf"):
    files = {"file": (name, data if data is not None else _pdf_bytes(), "application/pdf")}
    return client.post("/api/jobs", files=files)


def wait(client, job_id, until=("done", "failed", "cancelled"), timeout=10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = client.get(f"/api/jobs/{job_id}").json()
        if status["state"] in until:
            return status
        time.sleep(0.02)
    raise AssertionError(f"job stuck: {status}")


def _wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition never became true"
        time.sleep(0.02)


# --- upload, queue, progress ------------------------------------------------------------------


def test_upload_reads_the_score_and_serves_the_player(make):
    client, http = make()
    created = upload(client)
    assert created.status_code == 201
    status = wait(client, created.json()["id"])
    assert status["state"] == "done" and status["error"] is None
    assert status["pages"] == {"done": 2, "total": 2}
    assert status["report"] is None and http.posts == []  # nothing reportable

    player = client.get(f"/api/jobs/{status['id']}/player").json()
    assert player["title"] == "Test Hymn" and player["filename"] == "hymn.pdf"
    assert [v["name"] for v in player["voices"]] == ["Soprano", "Alto"]  # piano left out
    assert player["quality"]["grade"] == "good"  # a typeset PDF, every page read
    assert [p["kind"] for p in player["parts"]] == ["vocal", "accompaniment"]
    assert [p["measure"] for p in player["performed"]] == [0, 1, 0, 1, 2]
    assert player["voices"][0]["mix"] == {"volume": 1.0, "pan": 0.0}
    xml = client.get(f"/api/jobs/{status['id']}/score.musicxml")
    assert xml.status_code == 200 and b"Test Hymn" in xml.content
    assert xml.headers["content-disposition"].endswith('filename="Test_Hymn.musicxml"')


def test_player_notes_carry_lyrics_and_sound_ties_once(make):
    client, _ = make()
    job = wait(client, upload(client).json()["id"])
    notes = client.get(f"/api/jobs/{job['id']}/player").json()["notes"]
    soprano = [n for n in notes if n["voice"] == 0]
    first, tied = soprano[0], soprano[1]
    assert first["lyric"] == "Glo-" and first["sound"] == 4.0 and first["duration"] == 2.0
    assert tied["tied"] and tied["sound"] == 0.0 and tied["onset"] == 2.0
    assert [n["measure"] for n in soprano] == [0, 0, 1, 2]


def test_not_a_pdf_is_refused_at_upload(make, tmp_path):
    client, _ = make()
    response = upload(client, b"hello, not a score", name="notes.pdf")
    assert response.status_code == 400
    assert "could not be opened as a PDF" in response.json()["detail"]
    assert not [p for p in (tmp_path / "work").iterdir()]  # no folder left behind


def test_uploads_are_limited_per_address(make):
    client, _ = make(uploads_per_hour=2)
    assert upload(client).status_code == 201
    assert upload(client).status_code == 201
    third = upload(client)
    assert third.status_code == 429 and int(third.headers["retry-after"]) > 0


def test_upload_size_limit(make):
    client, _ = make(max_upload_mb=0.001)
    assert upload(client).status_code == 413


class PageCounter(FakeBackend):
    """The fake engine, noting how many pages the PDF it was given has."""

    def recognize(self, pdf, workdir, progress=None):
        with pymupdf.open(pdf) as doc:
            self.pages_seen = doc.page_count
        return super().recognize(pdf, workdir, progress)


def _video_bytes(tmp_path, shots) -> bytes:
    return write_video(tmp_path / "upload.mp4", shots).read_bytes()


def upload_video(client, data: bytes, name="Ave verum.mp4"):
    return client.post("/api/jobs", files={"file": (name, data, "video/mp4")})


def test_a_video_is_read_from_the_pages_it_shows(make, tmp_path):
    backend = PageCounter()
    client, http = make(backend)
    shots = [(title_card(), 1.5), (frame(page_image(1)), 2.0), (frame(page_image(2)), 2.0)]
    created = upload_video(client, _video_bytes(tmp_path, shots))
    assert created.status_code == 201
    assert created.json()["video"] == {"watched": 0, "total": None, "sharpened": None}
    status = wait(client, created.json()["id"])
    assert status["state"] == "done" and http.posts == []
    assert backend.pages_seen == 2 and status["pages"]["total"] == 2
    assert status["video"]["total"] == pytest.approx(5.5, abs=0.6)
    assert status["video"]["sharpened"] == {"done": 1, "total": 2}  # as the second began
    assert not list((tmp_path / "work").glob("*/video.mp4"))  # gone once its pages were found
    player = client.get(f"/api/jobs/{status['id']}/player").json()
    notes = [(w["severity"], w["message"]) for w in player["warnings"] if w["kind"] == "video"]
    assert ("info", "Read 2 pages from a 360p video.") in notes
    small = [text for severity, text in notes if severity == "warn"]
    assert len(small) == 1 and "staff lines are 4.0 pixels apart" in small[0]
    assert not any(w["kind"] == "scanned_pages" for w in player["warnings"])


def test_a_video_too_long_or_not_a_video_is_refused_at_upload(make, tmp_path):
    client, _ = make(max_video_minutes=0.05)
    long = upload_video(client, _video_bytes(tmp_path, [(frame(page_image(1)), 4.0)]))
    assert long.status_code == 400 and "can be read" in long.json()["detail"]
    fake = upload_video(client, b"not a video at all")
    assert fake.status_code == 400
    assert fake.json()["detail"] == "This file is not a video that can be read."
    assert not list((tmp_path / "work").iterdir())


def test_a_video_without_music_fails_plainly_and_is_not_reported(make, tmp_path):
    client, http = make()
    created = upload_video(client, _video_bytes(tmp_path, [(title_card(), 2.0)]))
    status = wait(client, created.json()["id"])
    assert status["state"] == "failed"
    assert status["error"] == "No sheet music was found in this video."
    assert status["report"] is None and http.posts == []


def upload_musicxml(client, data: bytes, name="Test Hymn.musicxml"):
    return client.post("/api/jobs", files={"file": (name, data, "application/xml")})


def test_musicxml_is_played_as_written_without_the_engine(make):
    backend = FakeBackend(fail=OmrTimeoutError("the engine must not run"))
    client, http = make(backend)
    created = upload_musicxml(client, SCORE.encode())
    assert created.status_code == 201 and created.json()["source"] == "musicxml"
    status = wait(client, created.json()["id"])
    assert status["state"] == "done" and status["pages"]["total"] is None
    assert not backend.started.is_set() and http.posts == []
    assert client.get(f"/api/jobs/{status['id']}/score.musicxml").text == SCORE
    player = client.get(f"/api/jobs/{status['id']}/player").json()
    assert player["title"] == "Test Hymn" and player["voices"]
    assert player["quality"]["grade"] == "digital"


def test_musicxml_does_not_wait_behind_a_scan(make):
    backend = FakeBackend(hold=True)
    client, _ = make(backend)
    scan = upload(client).json()["id"]
    assert backend.started.wait(5)
    score = upload_musicxml(client, SCORE.encode()).json()
    assert score["position"] in (0, 1)  # first in its own lane, not behind the scan
    assert wait(client, score["id"])["state"] == "done"
    assert client.get(f"/api/jobs/{scan}").json()["state"] == "running"
    backend.release.set()
    assert wait(client, scan)["state"] == "done"


def test_compressed_musicxml_is_unpacked_for_the_player(make):
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as z:
        z.writestr("META-INF/container.xml", '<container><rootfiles>'
                   '<rootfile full-path="hymn/score.xml"/></rootfiles></container>')  # fmt: skip
        z.writestr("cover.png", b"not the score")
        z.writestr("hymn/score.xml", SCORE)
    client, _ = make()
    status = wait(client, upload_musicxml(client, packed.getvalue(), "hymn.mxl").json()["id"])
    assert status["state"] == "done"
    assert client.get(f"/api/jobs/{status['id']}/score.musicxml").text == SCORE


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"<html><body>hello</body></html>", "This file is XML, but not a MusicXML score."),
        (b"not xml at all", "This file is not MusicXML that can be read."),
        (
            b'<!DOCTYPE s [<!ENTITY a "aaaa">]><score-partwise>&a;</score-partwise>',
            "This file is not MusicXML that can be read.",
        ),
        (
            b"<score-timewise/>",
            "This MusicXML is written measure by measure (timewise). "
            "Please export it again as ordinary MusicXML.",
        ),
        (
            b"<score-partwise><part-list/></score-partwise>",
            "This MusicXML file has no music in it.",
        ),
    ],
)
def test_musicxml_that_cannot_be_read_is_refused_at_upload(make, data, message):
    client, _ = make()
    refused = upload_musicxml(client, data, name="notes.xml")
    assert refused.status_code == 400 and refused.json()["detail"] == message


def _midi_bytes() -> bytes:
    """Two named tracks, a bar of quarters each: soprano over alto."""
    midi = mido.MidiFile(ticks_per_beat=480)
    for name, pitches in [("Soprano", [72, 74, 76, 77]), ("Alto", [65, 65, 67, 69])]:
        track = mido.MidiTrack([mido.MetaMessage("track_name", name=name)])
        for pitch in pitches:
            track.append(mido.Message("note_on", note=pitch, velocity=80, time=0))
            track.append(mido.Message("note_off", note=pitch, velocity=0, time=480))
        midi.tracks.append(track)
    out = io.BytesIO()
    midi.save(file=out)
    return out.getvalue()


def test_midi_is_written_out_as_a_score_and_played_without_the_engine(make):
    backend = FakeBackend(fail=OmrTimeoutError("the engine must not run"))
    client, http = make(backend)
    created = client.post("/api/jobs", files={"file": ("Hymn.mid", _midi_bytes(), "audio/midi")})
    assert created.status_code == 201 and created.json()["source"] == "midi"
    status = wait(client, created.json()["id"])
    assert status["state"] == "done" and not backend.started.is_set() and http.posts == []
    assert "<score-partwise" in client.get(f"/api/jobs/{status['id']}/score.musicxml").text
    player = client.get(f"/api/jobs/{status['id']}/player").json()
    assert player["title"] == "Hymn"
    assert [v["name"] for v in player["voices"]] == ["Soprano", "Alto"]


def test_a_file_named_midi_that_is_not_is_refused_at_upload(make):
    client, _ = make()
    refused = client.post("/api/jobs", files={"file": ("notes.mid", b"not midi", "audio/midi")})
    assert refused.status_code == 400
    assert refused.json()["detail"] == "This file is not a MIDI file that can be read."


# --- corrections from the score editor ---------------------------------------------------------


MUSICXML_TYPE = {"Content-Type": "application/vnd.recordare.musicxml+xml"}


def save(client, job_id, xml: str):
    return client.put(f"/api/jobs/{job_id}/score.musicxml", content=xml.encode(),
                      headers=MUSICXML_TYPE)  # fmt: skip


def _soprano_pitches(player: dict) -> list[int]:
    return [n["pitch"] for n in player["notes"] if n["voice"] == 0 and n["sound"] > 0]


def test_a_corrected_score_is_read_again_and_played_from_then_on(make):
    client, _ = make()
    job_id = wait(client, upload(client).json()["id"])["id"]
    assert _soprano_pitches(client.get(f"/api/jobs/{job_id}/player").json()) == [72, 74, 76]
    fixed = SCORE.replace("<step>D</step><octave>5</octave>", "<step>E</step><octave>5</octave>")

    saved = save(client, job_id, fixed)
    assert saved.status_code == 200 and _soprano_pitches(saved.json()) == [72, 76, 76]
    assert client.get(f"/api/jobs/{job_id}/player").json() == saved.json()
    assert client.get(f"/api/jobs/{job_id}/score.musicxml").text == fixed
    soprano = _midi(client.get(f"/api/jobs/{job_id}/midi/0/isolated?order=written"))
    assert [m.note for m in soprano if m.type == "note_on" and m.velocity] == [72, 76, 76]


def test_renaming_a_part_decides_who_sings_it(make):
    client, _ = make()
    job_id = wait(client, upload(client).json()["id"])["id"]
    saved = save(client, job_id, SCORE.replace("Soprano Alto", "Tenor Bass")).json()
    assert [v["name"] for v in saved["voices"]] == ["Tenor", "Bass"]


@pytest.mark.parametrize(
    ("xml", "code", "message"),
    [
        ("not a score", 400, "This file is not MusicXML that can be read."),
        (PIANO_ONLY, 422, "After these changes no part is sung, so they were not saved. "
                          "Check the part names."),
    ],
)  # fmt: skip
def test_a_correction_that_breaks_the_score_is_refused_and_changes_nothing(
    make, xml, code, message
):
    client, _ = make()
    job_id = wait(client, upload(client).json()["id"])["id"]
    before = client.get(f"/api/jobs/{job_id}/player").json()
    refused = save(client, job_id, xml)
    assert refused.status_code == code and refused.json()["detail"] == message
    assert client.get(f"/api/jobs/{job_id}/player").json() == before
    assert client.get(f"/api/jobs/{job_id}/score.musicxml").text == SCORE
    assert not list((client.app.state.cfg.work_root / job_id).glob("edited-*"))


def test_corrections_wait_for_the_reading_and_are_limited_per_address(make):
    backend = FakeBackend(hold=True)
    client, _ = make(backend, edits_per_hour=1)
    job_id = upload(client).json()["id"]
    backend.started.wait(5)
    assert save(client, job_id, SCORE).status_code == 409
    backend.release.set()
    wait(client, job_id)
    assert save(client, job_id, SCORE).status_code == 200
    assert save(client, job_id, SCORE).status_code == 429
    assert save(client, "nope", SCORE).status_code == 404


def test_only_the_latest_correction_is_kept_and_reports_carry_it(make):
    client, http = make()
    job_id = wait(client, upload(client).json()["id"])["id"]
    save(client, job_id, SCORE.replace("Test Hymn", "First Try"))
    save(client, job_id, SCORE.replace("Test Hymn", "Second Try"))
    edited = (client.app.state.cfg.work_root / job_id).glob("edited-*")
    assert [p.name for p in edited] == ["edited-2.musicxml"]
    body = {"note": "fixed the alto", "measure": None, "voice": ""}
    assert client.post(f"/api/jobs/{job_id}/report", json=body).json()["sent"]
    bundle = _bundle(http.emails()[-1])
    assert b"Second Try" in bundle.read("edited.musicxml")
    assert "recognized.musicxml" in bundle.namelist()
    assert b"Corrected in the editor" in bundle.read("report.json")


def test_queue_runs_one_job_at_a_time_and_shows_position(make):
    backend = FakeBackend(hold=True)
    client, _ = make(backend)
    first = upload(client).json()["id"]
    assert backend.started.wait(5)
    second = upload(client).json()
    assert second["position"] == 1 and second["state"] == "queued"
    running = client.get(f"/api/jobs/{first}").json()
    assert running["state"] == "running" and running["stage"] == "recognizing"
    assert running["pages"] == {"done": 1, "total": 2} and running["position"] == 0
    assert running["seconds_per_page"] >= 0  # one page read: the pace so far
    assert second["seconds_per_page"] is None
    assert client.get("/api/health").json()["busy"]
    backend.release.set()
    assert wait(client, first)["state"] == "done"
    assert wait(client, second["id"])["state"] == "done"


def test_the_player_waits_for_the_job(make):
    backend = FakeBackend(hold=True)
    client, _ = make(backend)
    job_id = upload(client).json()["id"]
    assert client.get(f"/api/jobs/{job_id}/player").status_code == 409
    backend.release.set()


def test_unknown_job_is_404(make):
    client, _ = make()
    assert client.get("/api/jobs/nope").status_code == 404


# --- downloads --------------------------------------------------------------------------------


def _midi(response) -> mido.MidiFile:
    return mido.MidiFile(file=io.BytesIO(response.content))


def _attacks(midi: mido.MidiFile) -> int:
    return sum(1 for m in midi if m.type == "note_on" and m.velocity > 0)


def test_downloads_follow_order_tempo_and_mix(make):
    client, _ = make()
    job_id = wait(client, upload(client).json()["id"])["id"]
    base = f"/api/jobs/{job_id}/midi"

    isolated = client.get(f"{base}/0/isolated")
    assert isolated.status_code == 200
    assert 'filename="Test_Hymn_Soprano.mid"' in isolated.headers["content-disposition"]
    assert _attacks(_midi(isolated)) == 5  # 2 + 1 repeated, + 1; the tie sounds once
    assert _attacks(_midi(client.get(f"{base}/0/isolated?order=written"))) == 3

    slow = _midi(client.get(f"{base}/0/isolated?tempo=63"))
    [tempo] = [m.tempo for m in slow if m.type == "set_tempo"]
    assert round(mido.tempo2bpm(tempo)) == 63

    # The player features the alto, soprano turned down; the soprano's file trades places.
    mixed = _midi(client.get(f"{base}/0/predominant?featured=1&vol=0.3,0.9&pan=-1,0.2"))
    velocities = {}
    for track in mixed.tracks[1:]:
        name = next(m.name for m in track if m.type == "track_name")
        velocities[name] = {m.velocity for m in track if m.type == "note_on" and m.velocity}
    assert velocities == {"Soprano": {round(0.9 * FEATURED_VELOCITY)},
                          "Alto": {round(0.3 * FEATURED_VELOCITY)}}  # fmt: skip


def test_download_all_is_a_zip_of_every_file(make):
    client, _ = make()
    job_id = wait(client, upload(client).json()["id"])["id"]
    response = client.get(f"/api/jobs/{job_id}/all.zip?tempo=90")
    assert response.status_code == 200
    names = set(zipfile.ZipFile(io.BytesIO(response.content)).namelist())
    assert names == {"Test_Hymn_Soprano.mid", "Test_Hymn_Soprano_predominant.mid",
                     "Test_Hymn_Alto.mid", "Test_Hymn_Alto_predominant.mid"}  # fmt: skip


@pytest.mark.parametrize(
    "query",
    ["tempo=5", "tempo=nan", "featured=7", "vol=1", "vol=1,x", "pan=0,2", "order=backwards"],
)
def test_bad_download_options_are_refused(make, query):
    client, _ = make()
    job_id = wait(client, upload(client).json()["id"])["id"]
    assert client.get(f"/api/jobs/{job_id}/midi/0/predominant?{query}").status_code == 422


def test_download_leaves_no_scratch_files(make, tmp_path):
    client, _ = make()
    job_id = wait(client, upload(client).json()["id"])["id"]
    client.get(f"/api/jobs/{job_id}/all.zip")
    client.get(f"/api/jobs/{job_id}/midi/1/predominant")
    assert list((tmp_path / "work" / job_id / "downloads").iterdir()) == []


# --- failures and reports ---------------------------------------------------------------------


def _bundle(email: dict) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(base64.b64decode(email["attachment"][0]["content"])))


def test_engine_failure_is_explained_and_reported_with_the_pdf(make):
    client, http = make(FakeBackend(fail=OmrTimeoutError("Audiveris exceeded 900 s")))
    status = wait(client, upload(client).json()["id"])
    assert status["state"] == "failed"
    assert status["error"] == "The score took too long to read. Try a shorter PDF."
    assert status["report"]["notice"] == PDF_NOTICE
    _wait_for(lambda: client.get(f"/api/jobs/{status['id']}").json()["report"]["state"] == "sent")
    [email] = http.emails()
    assert "OmrTimeoutError" in email["subject"]
    assert "score.pdf" in _bundle(email).namelist()


def test_reportable_warning_finishes_and_reports(make):
    warning = OmrWarning(WarningKind.NOTES_DISCARDED, "2 notes dropped from overfull measures")
    client, http = make(FakeBackend(warnings=[warning]))
    status = wait(client, upload(client).json()["id"])
    assert status["state"] == "done" and status["report"]["notice"] == PDF_NOTICE
    _wait_for(lambda: len(http.emails()) == 1)
    names = _bundle(http.emails()[0]).namelist()
    assert {"score.pdf", "recognized.musicxml", "audiveris.log", "report.json"} <= set(names)
    player = client.get(f"/api/jobs/{status['id']}/player").json()
    assert "notes_discarded" in [w["kind"] for w in player["warnings"]]


def test_a_score_without_a_title_is_named_after_the_file(make):
    client, _ = make(FakeBackend(xml=SCORE.replace("<work-title>Test Hymn</work-title>", "")))
    job_id = wait(client, upload(client, name="Ave_verum-corpus.pdf").json()["id"])["id"]
    player = client.get(f"/api/jobs/{job_id}/player").json()
    assert player["title"] == "Ave verum corpus"
    assert player["voices"][0]["files"]["isolated"] == "Ave_verum_corpus_Soprano.mid"


def test_no_singers_fails_plainly_and_reports(make):
    client, http = make(FakeBackend(xml=PIANO_ONLY))
    status = wait(client, upload(client).json()["id"])
    assert status["state"] == "failed" and status["error"] == NO_VOICES
    _wait_for(lambda: len(http.emails()) == 1)
    assert "no_vocal_parts" in http.emails()[0]["subject"]


def test_without_reporting_no_notice_is_shown(make):
    client, http = make(FakeBackend(fail=OmrTimeoutError("slow")), reporting=ReportingConfig())
    status = wait(client, upload(client).json()["id"])
    assert status["report"]["notice"] is None
    _wait_for(lambda: client.get(f"/api/jobs/{status['id']}").json()["report"]["state"]
              == "not_sent")  # fmt: skip
    assert http.posts == []


def test_user_report_sends_note_and_pdf_and_is_capped(make):
    client, http = make(user_reports_per_job=1)
    job_id = wait(client, upload(client).json()["id"])["id"]
    body = {"note": "alto is an octave low", "measure": 2, "voice": "Alto"}
    response = client.post(f"/api/jobs/{job_id}/report", json=body).json()
    assert response["sent"] and response["notice"] == PDF_NOTICE
    [email] = http.emails()
    assert "user_reported" in email["subject"]
    bundle = _bundle(email)
    assert "score.pdf" in bundle.namelist()
    assert b"octave low" in bundle.read("report.json")
    assert client.post(f"/api/jobs/{job_id}/report", json=body).status_code == 429


def test_user_report_waits_for_the_job(make):
    backend = FakeBackend(hold=True)
    client, _ = make(backend)
    job_id = upload(client).json()["id"]
    assert client.post(f"/api/jobs/{job_id}/report", json={}).status_code == 409
    backend.release.set()


# --- cancelling and cleanup -------------------------------------------------------------------


def test_deleting_a_running_job_stops_the_engine_and_its_files(make, tmp_path):
    backend = FakeBackend(hold=True)
    client, _ = make(backend)
    job_id = upload(client).json()["id"]
    assert backend.started.wait(5)
    assert client.delete(f"/api/jobs/{job_id}").status_code == 204
    _wait_for(lambda: backend.seen_cancel)
    _wait_for(lambda: client.app.state.queue.sweep()
              or client.get(f"/api/jobs/{job_id}").status_code == 404)  # fmt: skip
    assert not (tmp_path / "work" / job_id).exists()


def test_deleting_a_queued_job_drops_it_from_the_queue(make):
    backend = FakeBackend(hold=True)
    client, _ = make(backend)
    upload(client)
    assert backend.started.wait(5)
    waiting = upload(client).json()["id"]
    third = upload(client).json()["id"]
    assert client.get(f"/api/jobs/{third}").json()["position"] == 2
    client.delete(f"/api/jobs/{waiting}")
    assert client.get(f"/api/jobs/{third}").json()["position"] == 1
    backend.release.set()


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def queue(tmp_path):
    clock = Clock()
    cfg = WebConfig(work_root=tmp_path / "work", session_minutes=60, abandon_seconds=300,
                    close_grace_seconds=30)  # fmt: skip
    cfg.work_root.mkdir()
    sender = ReportSender(Reporter(ReportingConfig(), http=FakeHttp()))
    q = JobQueue(cfg, FakeBackend(), sender, clock=clock)
    q.clock_ = clock
    yield q
    sender.shutdown()


def test_the_reading_pace_is_measured_from_the_first_page(queue):
    job = _job(queue)
    progress = _JobProgress(job, queue.clock)
    progress.pages(0, 10)
    assert job.seconds_per_page(queue.clock()) is None  # no page read yet
    queue.clock_.now += 90
    progress.pages(2, 10)
    assert job.seconds_per_page(queue.clock()) == 45


def _job(queue, pdf=True):
    job = queue.create("1.2.3.4", "x.pdf")
    if pdf:
        job.pdf.write_bytes(_pdf_bytes())
    queue.submit(job)
    return job


def test_a_finished_session_is_deleted_when_idle(queue):
    job = _job(queue)
    queue.run(job)  # in this thread: no worker started
    assert job.state is State.DONE
    queue.clock_.now += 59 * 60
    queue.sweep()
    assert queue.get(job.id, touch=False) is not None
    queue.clock_.now += 2 * 60
    queue.sweep()
    assert queue.get(job.id) is None and not job.workdir.exists()


def test_an_abandoned_queued_job_is_cancelled(queue):
    job = _job(queue)
    queue.clock_.now += 301
    queue.sweep()
    assert job.state is State.CANCELLED and queue.position(job) == 0
    queue.sweep()
    assert queue.get(job.id) is None


def test_a_closed_page_can_be_reloaded_within_the_grace(queue):
    job = _job(queue)
    queue.run(job)
    queue.close(job.id)
    queue.clock_.now += 10
    assert queue.get(job.id) is not None  # the reloaded page asks again: claimed back
    queue.clock_.now += 60
    queue.sweep()
    assert queue.get(job.id, touch=False) is not None
    queue.close(job.id)
    queue.clock_.now += 31
    queue.sweep()
    assert queue.get(job.id) is None


def test_start_deletes_only_this_servers_leftovers(queue, tmp_path):
    ours = queue.cfg.work_root / "old-job"
    ours.mkdir()
    (ours / JOB_MARKER).touch()
    theirs = queue.cfg.work_root / "something-else"
    theirs.mkdir()
    queue.start(sweep_every_s=3600)
    queue.stop()
    assert not ours.exists() and theirs.exists()


# --- helpers ----------------------------------------------------------------------------------


def test_rate_limiter_slides():
    clock = Clock()
    limiter = RateLimiter(2, clock=clock)
    assert limiter.check("a") == 0 and limiter.check("a") == 0
    assert limiter.check("a") > 0 and limiter.check("b") == 0
    clock.now += 3600
    assert limiter.check("a") == 0


@pytest.mark.parametrize(
    ("peer", "header", "hops", "expected"),
    [
        ("10.0.0.1", None, 0, "10.0.0.1"),
        ("10.0.0.1", "6.6.6.6", 0, "10.0.0.1"),  # untrusted header ignored
        ("10.0.0.1", "6.6.6.6, 5.5.5.5", 1, "5.5.5.5"),  # the proxy's entry, not the client's
        ("10.0.0.1", "5.5.5.5, 172.16.0.2", 2, "5.5.5.5"),
        ("10.0.0.1", "5.5.5.5", 2, "10.0.0.1"),  # fewer entries than proxies: don't guess
    ],
)
def test_client_ip(peer, header, hops, expected):
    assert client_ip(peer, header, hops) == expected


def test_static_frontend_is_served(make, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("<!doctype html><title>player</title>")
    client, _ = make(static_dir=site)
    assert "player" in client.get("/").text
    assert client.get("/api/health").json()["ok"]


def test_a_new_frontend_is_seen_at_once_and_its_assets_are_kept(make, tmp_path):
    """After a deploy, a page must not start from a cached index naming assets now gone."""
    site = tmp_path / "site"
    (site / "assets").mkdir(parents=True)
    (site / "index.html").write_text("<!doctype html><title>player</title>")
    (site / "assets" / "verovio-module-B1SODt6C.js").write_text("export {}")
    client, _ = make(static_dir=site)
    index = client.get("/")
    assert index.headers["cache-control"] == "no-cache"
    again = client.get("/", headers={"if-none-match": index.headers["etag"]})
    assert again.status_code == 304 and again.headers["cache-control"] == "no-cache"
    asset = client.get("/assets/verovio-module-B1SODt6C.js")
    assert "immutable" in asset.headers["cache-control"]
    assert client.get("/assets/verovio-module-gone.js").status_code == 404


PAGES = "https://someone.github.io"


def test_a_page_on_another_site_may_use_the_api_only_when_allowed(make):
    """The GitHub Pages front calls the server from its own origin; no other site may."""
    client, _ = make(allowed_origins=(PAGES,))
    ask = {"origin": PAGES, "access-control-request-method": "PUT",
           "access-control-request-headers": "content-type"}  # fmt: skip
    preflight = client.options("/api/jobs/abc/score.musicxml", headers=ask)
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == PAGES
    assert "PUT" in preflight.headers["access-control-allow-methods"]
    assert "access-control-allow-credentials" not in preflight.headers
    health = client.get("/api/health", headers={"origin": PAGES})
    assert health.headers["access-control-allow-origin"] == PAGES

    other = client.get("/api/health", headers={"origin": "https://elsewhere.example"})
    assert other.status_code == 200 and "access-control-allow-origin" not in other.headers
    refused = client.options("/api/health", headers={**ask, "origin": "https://elsewhere.example"})
    assert "access-control-allow-origin" not in refused.headers


def test_no_other_site_is_allowed_by_default(make):
    client, _ = make()
    health = client.get("/api/health", headers={"origin": PAGES})
    assert "access-control-allow-origin" not in health.headers


def test_report_files_name_what_the_diagnostics_cli_reads(queue):
    job = _job(queue)
    queue.run(job)
    files = job.report_files()
    assert files["score.pdf"] == job.pdf and files["recognized.musicxml"].exists()
    assert Path(files["audiveris.log"]).exists()


def test_split_line_warning_is_said_once(tmp_path):
    """Both halves of a split carry the same note; the player shows it once, naming both."""
    chord = _note("E", 4, 1) + _note("C", 4, 1).replace("<note>", "<note><chord/>")
    bars = "".join(
        f'<measure number="{i}">{ATTRS if i == 1 else ""}{chord * 4}</measure>' for i in (1, 2, 3)
    )
    path = tmp_path / "split.musicxml"
    path.write_text(
        '<?xml version="1.0"?><score-partwise><part-list><score-part id="P1">'
        f'<part-name>Alto</part-name></score-part></part-list><part id="P1">{bars}</part>'
        "</score-partwise>"
    )
    voices = [w["message"] for w in user_warnings(analyze(path)) if w["kind"] == "voice"]
    assert voices == [
        "Alto 1 and Alto 2 were printed as one line with chords at 12 of 12 notes; its upper "
        "and lower notes were split apart."
    ]


def test_pages_without_music_are_named_not_reported(make):
    skipped = [OmrWarning(WarningKind.PAGES_SKIPPED, "no music found", page=p) for p in (1, 2)]
    client, http = make(FakeBackend(warnings=skipped))
    status = wait(client, upload(client).json()["id"])
    assert status["state"] == "done" and status["report"] is None and http.posts == []
    player = client.get(f"/api/jobs/{status['id']}/player").json()
    [note] = [w for w in player["warnings"] if w["kind"] == "pages_skipped"]
    assert note["message"].startswith("No music was found on pages 1 and 2, so they were left out")


def test_a_page_the_engine_failed_on_is_named_and_reported(make):
    failed = OmrWarning(WarningKind.PAGE_FAILED, "the engine failed on it", page=7)
    client, http = make(FakeBackend(warnings=[failed]))
    status = wait(client, upload(client).json()["id"])
    assert status["state"] == "done" and status["report"]["notice"] == PDF_NOTICE
    player = client.get(f"/api/jobs/{status['id']}/player").json()
    [note] = [w for w in player["warnings"] if w["kind"] == "page_failed"]
    assert note["severity"] == "warn"
    assert note["message"].startswith("Page 7 could not be read")


def test_finding_the_pages_in_a_video_stops_when_cancelled(queue, tmp_path):
    job = queue.create("1.2.3.4", "v.mp4")
    job.video = write_video(job.workdir / "video.mp4", [(frame(page_image(1)), 2.0)])
    job.cancel.set()
    queue.run(job)
    assert job.state is State.CANCELLED and job.stage is Stage.FINDING_PAGES


def test_allowed_origins_are_read_as_a_browser_sends_them(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://a.github.io/, https://b.example  http://c:8090")
    assert WebConfig.from_env().allowed_origins == (
        "https://a.github.io",
        "https://b.example",
        "http://c:8090",
    )
    monkeypatch.delenv("ALLOWED_ORIGINS")
    assert WebConfig.from_env().allowed_origins == ()
