"""Shared links: made from a finished score, opened as a job of their own, taken down."""

import gzip
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from test_web import REPORTING, SCORE, FakeBackend, FakeHttp, upload, upload_musicxml, wait

from shasheetreader.omr.base import OmrTimeoutError, OmrWarning, WarningKind
from shasheetreader.reporting.service import Reporter
from shasheetreader.reporting.transport import RawResponse
from shasheetreader.web.app import create_app
from shasheetreader.web.config import WebConfig
from shasheetreader.web.shares import BUCKET, TABLE, ShareError, Shares, SupabaseStore


class MemoryStore:
    """A store in a dict, as the Supabase one behaves."""

    def __init__(self):
        self.rows, self.scores, self.down = {}, {}, False

    def _up(self):
        if self.down:
            raise ShareError("down")

    def check(self):
        self._up()

    def put(self, shared, score):
        self._up()
        self.rows[shared.id], self.scores[shared.id] = shared, score

    def get(self, share_id):
        self._up()
        return self.rows.get(share_id)

    def score(self, share_id):
        self._up()
        return self.scores.get(share_id)

    def opened(self, share_id, when):
        from dataclasses import replace

        self.rows[share_id] = replace(self.rows[share_id], opened_at=when)

    def delete(self, share_id):
        self._up()
        self.rows.pop(share_id, None)
        self.scores.pop(share_id, None)

    def stale(self, before, limit=100):
        return [r.id for r in self.rows.values() if r.opened_at < before][:limit]


class Clock:
    def __init__(self):
        self.now = datetime(2027, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.now


@pytest.fixture
def app(tmp_path):
    """app(backend=..., sharing=True, **config) -> (client, store, clock)."""
    clients = []

    def build(backend=None, sharing=True, **cfg):
        store, clock = MemoryStore(), Clock()
        shares = Shares(store, 180, clock) if sharing else None
        config = WebConfig(work_root=tmp_path / "work", **cfg)
        client = TestClient(create_app(config, backend or FakeBackend(),
                                       Reporter(REPORTING, http=FakeHttp()), shares))  # fmt: skip
        client.__enter__()
        clients.append(client)
        return client, store, clock

    yield build
    for client in clients:
        client.__exit__(None, None, None)


def _done(client):
    return wait(client, upload_musicxml(client, SCORE.encode()).json()["id"])


def test_a_score_shared_by_link_opens_for_someone_else(app):
    client, store, _ = app()
    job = _done(client)
    assert job["sharing"] and job["link"] is None
    made = client.post(f"/api/jobs/{job['id']}/share").json()
    assert len(made["id"]) == 16 and made["token"] and made["days"] == 180
    assert gzip.decompress(store.scores[made["id"]]).decode() == SCORE
    assert store.rows[made["id"]].title == "Test Hymn"
    assert store.rows[made["id"]].token_hash != made["token"]  # only its hash is kept
    assert client.get(f"/api/jobs/{job['id']}").json()["link"] == made["id"]

    opened = client.post(f"/api/shared/{made['id']}")
    assert opened.status_code == 201 and opened.json()["source"] == "shared"
    other = wait(client, opened.json()["id"])
    assert other["state"] == "done" and other["link"] == made["id"] and other["id"] != job["id"]
    assert client.get(f"/api/jobs/{other['id']}/score.musicxml").text == SCORE
    assert client.get(f"/api/jobs/{other['id']}/player").json()["title"] == "Test Hymn"


def test_sharing_twice_gives_the_same_link_and_no_second_token(app):
    client, store, _ = app()
    job = _done(client)
    first = client.post(f"/api/jobs/{job['id']}/share").json()
    again = client.post(f"/api/jobs/{job['id']}/share").json()
    assert again == {"id": first["id"], "token": None, "days": 180} and len(store.rows) == 1


def test_a_corrected_score_is_shared_as_corrected_by_a_new_link(app):
    client, store, _ = app()
    job = _done(client)
    first = client.post(f"/api/jobs/{job['id']}/share").json()["id"]
    fixed = SCORE.replace("Test Hymn", "Test Hymn, corrected")
    assert client.put(f"/api/jobs/{job['id']}/score.musicxml", content=fixed).status_code == 200
    assert client.get(f"/api/jobs/{job['id']}").json()["link"] is None
    again = client.post(f"/api/jobs/{job['id']}/share").json()
    assert again["id"] != first and again["token"]
    assert gzip.decompress(store.scores[again["id"]]).decode() == fixed
    assert gzip.decompress(store.scores[first]).decode() == SCORE  # the old link stays as it was


def test_a_link_opens_without_the_engine_and_without_waiting_for_a_scan(app):
    backend = FakeBackend(hold=True)
    client, _, _ = app(backend)
    link = client.post(f"/api/jobs/{_done(client)['id']}/share").json()["id"]
    upload(client)  # a scan that holds the engine
    assert backend.started.wait(5)
    other = client.post(f"/api/shared/{link}").json()
    assert wait(client, other["id"])["state"] == "done"
    backend.release.set()


def test_the_sharers_notes_about_the_reading_come_with_the_link(app):
    warning = OmrWarning(WarningKind.NOTES_DISCARDED, "2 notes dropped from overfull measures")
    client, _, _ = app(FakeBackend(warnings=[warning]))
    job = wait(client, upload(client).json()["id"])
    notes = client.get(f"/api/jobs/{job['id']}/player").json()["warnings"]
    assert notes  # the scan's own notes, which a MusicXML reading alone would not find
    link = client.post(f"/api/jobs/{job['id']}/share").json()["id"]
    other = wait(client, client.post(f"/api/shared/{link}").json()["id"])
    assert client.get(f"/api/jobs/{other['id']}/player").json()["warnings"] == notes


def test_only_the_token_takes_a_link_down(app):
    client, store, _ = app()
    job = _done(client)
    made = client.post(f"/api/jobs/{job['id']}/share").json()
    wrong = client.request("DELETE", f"/api/shared/{made['id']}", json={"token": "guess"})
    assert wrong.status_code == 403 and made["id"] in store.rows
    right = client.request("DELETE", f"/api/shared/{made['id']}", json={"token": made["token"]})
    assert right.status_code == 204 and not store.rows and not store.scores
    assert client.get(f"/api/jobs/{job['id']}").json()["link"] is None  # it can be shared anew
    gone = client.post(f"/api/shared/{made['id']}")
    assert gone.status_code == 404 and "expired or was taken down" in gone.json()["detail"]


def test_a_link_nobody_opens_for_months_expires_and_is_swept(app):
    client, store, clock = app()
    link = client.post(f"/api/jobs/{_done(client)['id']}/share").json()["id"]
    clock.now += timedelta(days=170)
    assert client.post(f"/api/shared/{link}").status_code == 201  # opening keeps it
    clock.now += timedelta(days=179)
    assert client.post(f"/api/shared/{link}").status_code == 201
    clock.now += timedelta(days=181)
    assert client.post(f"/api/shared/{link}").status_code == 404
    shares = client.app.state.shares
    assert shares.sweep(force=True) == 1 and not store.rows and not store.scores


@pytest.mark.parametrize("link", ["short", "a" * 16, "../../etc/passwd", "a" * 15 + "!"])
def test_links_that_do_not_exist_say_so(app, link):
    client, _, _ = app()
    response = client.post(f"/api/shared/{link}")
    assert response.status_code in (404, 405)  # a path with slashes never reaches the route


def test_without_supabase_there_is_no_sharing(app):
    client, _, _ = app(FakeBackend(fail=OmrTimeoutError("unused")), sharing=False)
    job = _done(client)
    assert job["sharing"] is False
    assert client.post(f"/api/jobs/{job['id']}/share").status_code == 404
    assert client.post("/api/shared/" + "a" * 16).status_code == 404


def test_a_store_that_is_down_is_a_plain_message(app):
    client, store, _ = app()
    job = _done(client)
    store.down = True
    response = client.post(f"/api/jobs/{job['id']}/share")
    assert response.status_code == 503 and "not working just now" in response.json()["detail"]
    assert client.get(f"/api/jobs/{job['id']}").json()["link"] is None


def test_links_made_are_limited_per_hour(app):
    client, _, _ = app(shares_per_hour=1)
    assert client.post(f"/api/jobs/{_done(client)['id']}/share").status_code == 200
    assert client.post(f"/api/jobs/{_done(client)['id']}/share").status_code == 429


def test_a_report_from_a_shared_score_names_its_link(app):
    client, _, _ = app()
    link = client.post(f"/api/jobs/{_done(client)['id']}/share").json()["id"]
    other = wait(client, client.post(f"/api/shared/{link}").json()["id"])
    reports = []
    client.app.state.reports.send_now = lambda report, files: reports.append(report) or _Sent()
    client.post(f"/api/jobs/{other['id']}/report", json={"note": "wrong notes"})
    assert reports[0].user.note == f"wrong notes\n\n(Opened from shared link {link}.)"


class _Sent:
    sent, emailed, report_id = True, False, "r1"


# --- Supabase over HTTP ----------------------------------------------------------------------


class FakeSupabase:
    """Answers like Supabase's Storage and Data APIs, and records what it was sent."""

    def __init__(self):
        self.calls, self.objects, self.rows = [], {}, {}

    def send(self, method, url, data=None, headers=None):
        self.calls.append((method, url, headers))
        path = url.removeprefix("https://proj.supabase.co")
        storage = f"/storage/v1/object/{BUCKET}"
        if path.startswith(storage + "/") and method == "POST":
            self.objects[path.rsplit("/", 1)[1]] = data
            return RawResponse(200, b'{"Key":"x"}')
        if path.startswith(storage + "/") and method == "GET":
            name = path.rsplit("/", 1)[1]
            return (
                RawResponse(200, self.objects[name])
                if name in self.objects
                else RawResponse(400, b'{"error":"not_found"}')
            )
        if path == storage and method == "DELETE":
            for name in json.loads(data)["prefixes"]:
                self.objects.pop(name, None)
            return RawResponse(200, b"[]")
        if path.startswith(f"/rest/v1/{TABLE}"):
            return self._rest(method, path, data)
        return RawResponse(200, b"{}")

    def _rest(self, method, path, data):
        query = dict(p.split("=", 1) for p in path.partition("?")[2].split("&") if p)
        if method == "POST":
            row = json.loads(data)
            self.rows[row["id"]] = row
            return RawResponse(201, b"")
        key = query.get("id", "").removeprefix("eq.")
        if method == "GET" and "opened_at" in query:
            return RawResponse(200, json.dumps([{"id": i} for i in self.rows]).encode())
        if method == "GET":
            found = [self.rows[key]] if key in self.rows else []
            return RawResponse(200, json.dumps(found).encode())
        if method == "PATCH":
            self.rows[key].update(json.loads(data))
            return RawResponse(204, b"")
        if method == "DELETE":
            self.rows.pop(key, None)
            return RawResponse(204, b"")
        return RawResponse(405, b"")


def test_supabase_gets_the_secret_key_in_apikey_only():
    http = FakeSupabase()
    store = SupabaseStore("https://proj.supabase.co/", "sb_secret_abc", http)
    shares = Shares(store, 180)
    link, token = shares.make("Hymn", "hymn.pdf", "pdf", [{"text": "x"}], SCORE.encode())
    for _, url, headers in http.calls:
        assert headers["apikey"] == "sb_secret_abc" and "Authorization" not in headers
        assert "sb_secret" not in url
    assert http.rows[link]["token_hash"] != token and http.rows[link]["source"] == "pdf"
    shared, musicxml = shares.open(link)
    assert musicxml.decode() == SCORE and shared.warnings == [{"text": "x"}]
    assert shares.take_down(link, token) is True
    assert not http.rows and not http.objects
    assert shares.open(link) is None


def test_a_legacy_service_role_key_is_also_the_bearer_token():
    http = FakeSupabase()
    SupabaseStore("https://proj.supabase.co", "eyJhbGciOi.x.y", http).check()
    assert all(h["Authorization"] == "Bearer eyJhbGciOi.x.y" for _, _, h in http.calls)


def test_a_failing_supabase_raises_without_the_key_in_the_message():
    class Down:
        def send(self, method, url, data=None, headers=None):
            return RawResponse(401, b'{"message":"Invalid API key"}')

    with pytest.raises(ShareError) as caught:
        SupabaseStore("https://proj.supabase.co", "sb_secret_abc", Down()).check()
    assert "401" in str(caught.value) and "sb_secret_abc" not in str(caught.value)
