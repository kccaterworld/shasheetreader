"""shasheetreader-library: files found, read as the page reads them, tagged, and added."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import urllib.parse
from pathlib import Path

import pytest
from videos import frame, page_image, title_card, write_video

from shasheetreader.core.model import Part, PartKind, Score
from shasheetreader.library_upload import (
    Done,
    Library,
    LibraryError,
    Upload,
    auto_tags,
    find_scores,
    main,
    run,
    voicing,
)
from shasheetreader.omr.base import OmrError, OmrResult, OmrWarning, WarningKind
from shasheetreader.reporting.service import ReportOutcome
from shasheetreader.reporting.transport import RawResponse

NOTE = (
    "<note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration>"
    "<type>whole</type><lyric><text>Ah</text></lyric></note>"
)
ATTRS = (
    "<attributes><divisions>1</divisions><time><beats>4</beats><beat-type>4</beat-type></time>"
    "<clef><sign>G</sign><line>2</line></clef></attributes>"
)


def choir(title: str, *names: str, composer: str = "") -> str:
    """A one-bar score with a sung part for each name."""
    credit = f'<identification><creator type="composer">{composer}</creator></identification>'
    parts = "".join(
        f'<score-part id="P{i}"><part-name>{n}</part-name></score-part>'
        for i, n in enumerate(names)
    )
    music = "".join(
        f'<part id="P{i}"><measure number="1">{ATTRS}{NOTE}</measure></part>'
        for i in range(len(names))
    )
    head = f'<?xml version="1.0"?><score-partwise><work><work-title>{title}</work-title></work>'
    credits = credit if composer else ""
    return f"{head}{credits}<part-list>{parts}</part-list>{music}</score-partwise>"


SATB = choir("Ave Verum", "Soprano", "Alto", "Tenor", "Bass")


class FakeLibrary:
    """The library function, in memory: lists, adds (once per score), and takes tags."""

    def __init__(self, tags=("Hadestown",), busy=0, refuse=None):
        self.entries = [{"id": "existingAAAAAAAA", "title": "Old", "tags": list(tags)}]
        self.digests = {}
        self.calls = []
        self.busy, self.refuse = busy, refuse

    def send(self, method, url, data=None, headers=None):
        parsed = urllib.parse.urlparse(url)
        body = json.loads(data) if data else None
        self.calls.append((method, parsed.query, body, headers))
        if self.busy:
            self.busy -= 1
            return RawResponse(429, b'{"error":"Many scores were added this hour."}')
        if self.refuse:
            return RawResponse(413, json.dumps({"error": self.refuse}).encode())
        if method == "GET":
            return RawResponse(200, json.dumps({"scores": self.entries, "owner": True}).encode())
        if method == "POST" and not parsed.query:
            xml = gzip.decompress(base64.b64decode(body["data"]))
            digest = hashlib.sha256(xml).hexdigest()
            if digest in self.digests:
                return RawResponse(
                    200, json.dumps({"entry": self.digests[digest], "added": False}).encode()
                )
            entry = {"id": f"new{len(self.entries):013d}", "tags": [], "xml": xml.decode()}
            entry |= {k: body[k] for k in ("title", "filename", "source")}
            self.entries.append(entry)
            self.digests[digest] = entry
            return RawResponse(201, json.dumps({"entry": entry, "added": True}).encode())
        if method == "PATCH" and body.get("reread"):
            entry = next(e for e in self.entries if e["id"] == parsed.query[3:])
            if entry.get("corrected"):
                return RawResponse(409, b'{"error":"This score was corrected by hand."}')
            entry["xml"] = gzip.decompress(base64.b64decode(body["data"])).decode()
            entry["quality"] = body["quality"]
            return RawResponse(200, json.dumps({"entry": entry}).encode())
        if method == "POST" and parsed.query.startswith("tag="):
            entry = next(e for e in self.entries if e["id"] == parsed.query[4:])
            entry["tags"].append(body["tag"])
            return RawResponse(200, json.dumps({"entry": entry, "added": True}).encode())
        return RawResponse(404, b'{"error":"no"}')

    def adds(self):
        return [c for c in self.calls if c[0] == "POST" and not c[1]]


class FakeBackend:
    name = "fake"

    def __init__(self, xml=SATB, fail=None, warnings=()):
        self.xml, self.fail, self.warnings, self.read = xml, fail, list(warnings), []

    def recognize(self, pdf, workdir, progress=None):
        self.read.append(pdf.name)
        if self.fail:
            raise self.fail
        progress.pages(0, 3)
        progress.pages(1, 3)
        workdir.mkdir(parents=True, exist_ok=True)
        out = workdir / "score.musicxml"
        out.write_text(self.xml)
        (workdir / "log").write_text("engine log")
        return OmrResult(out, [], workdir / "log", 3, 1.0, list(self.warnings))


class Reports:
    """The reporter: what it was sent, and the attachments as they were when it was."""

    def __init__(self, sent=True):
        self.sent, self.reports = sent, []

    def __call__(self, report, files):
        self.reports.append((report, {name: path.read_bytes() for name, path in files.items()}))
        if self.sent:
            return ReportOutcome(report.report_id, report.signature, emailed=True, pinged=True)
        return ReportOutcome(report.report_id, report.signature, suppressed="sent within the hour")


def setup(tmp_path, fake=None, backend=None, **options):
    fake = fake or FakeLibrary()
    said, slept = [], []
    library = Library("https://ref.supabase.co/", "sb_publishable_x", "Owner Code", http=fake,
                      sleep=slept.append, say=said.append)  # fmt: skip
    backend = backend or FakeBackend()
    upload = Upload(
        library, lambda: backend, Done(tmp_path / "cache" / "done.json"), say=said.append, **options
    )
    return upload, fake, backend, said, slept


def test_finds_scores_in_folders_all_the_way_down(tmp_path):
    (tmp_path / "Hadestown" / "Act 1").mkdir(parents=True)
    (tmp_path / ".hidden").mkdir()
    for name in ["Hadestown/Act 1/Wait.pdf", "Hadestown/Way Down.MXL", "carol.mid", "notes.txt",
                 ".hidden/secret.pdf", "Hadestown/.DS_Store", "clip.mp4"]:  # fmt: skip
        (tmp_path / name).write_bytes(b"x")
    found = find_scores([tmp_path, tmp_path / "carol.mid"])
    assert [(f.path.name, f.source, f.folders) for f in found] == [
        ("carol.mid", "midi", ()),
        ("clip.mp4", "video", ()),
        ("Wait.pdf", "pdf", ("Hadestown", "Act 1")),
        ("Way Down.MXL", "musicxml", ("Hadestown",)),
    ]
    assert find_scores([tmp_path / "carol.mid"])[0].folders == ()
    with pytest.raises(LibraryError, match="isn't a score"):
        find_scores([tmp_path / "notes.txt"])
    with pytest.raises(LibraryError, match="doesn't exist"):
        find_scores([tmp_path / "nothing.pdf"])


def _score(*names: str, composer: str = "") -> Score:
    score = Score(composer=composer)
    score.parts = [Part(part_id=f"P{i}", name=n, kind=PartKind.VOCAL) for i, n in enumerate(names)]
    return score


@pytest.mark.parametrize(
    ("title", "names", "expected"),
    [
        ("Redeem the Dream SATB", ["Voice"], "SATB"),
        ("Song", ["Soprano", "Alto", "Tenor", "Bass"], "SATB"),
        ("Song", ["Solo", "Soprano", "Alto", "Tenor", "Baritone"], "SATB"),
        ("Song", ["Soprano 1", "Soprano 2", "Alto 1", "Alto 2"], "SSAA"),
        ("Song", ["Soprano 1", "Soprano 2", "Alto"], "SSA"),
        ("Song", ["Tenor 1", "Tenor 2", "Bass"], "TTB"),
        ("Song", ["Soprano", "Alto", "Bass"], "SAB"),
        ("Song", ["Alto", "Bass"], None),  # two staves of four: not said
        ("Song", ["Soprano", "Voice", "Alto"], None),  # a label the reader lost
        ("Song", [], None),
    ],
)
def test_voicing_is_said_or_read_from_clear_part_names(title, names, expected):
    assert voicing(title, _score(*names)) == expected


def test_auto_tags_from_the_title_and_composer():
    assert auto_tags("Silent Night", _score("Soprano", "Alto", "Tenor", "Bass")) == [
        "SATB",
        "Christmas",
    ]
    assert auto_tags("Requiem", _score("Voice")) == ["Classical"]
    assert auto_tags("Ave verum corpus", _score("Voice", composer="W. A. Mozart")) == ["Classical"]
    assert auto_tags("Bohemian Rhapsody", _score("Voice", composer="Freddie Mercury")) == []


def test_a_folder_is_read_tagged_and_added_with_the_owners_code(tmp_path):
    folder = tmp_path / "scores" / "hadestown"
    folder.mkdir(parents=True)
    (folder / "Ave.musicxml").write_text(SATB)
    upload, fake, backend, said, _ = setup(tmp_path, tags=["Spring Concert"])
    counts = run(upload, find_scores([tmp_path / "scores"]))
    assert counts == {"added": 1, "reread": 0, "there": 0, "failed": 0}
    [(method, query, body, headers)] = fake.adds()
    assert [body["filename"], body["source"], body["title"]] == [
        "Ave.musicxml",
        "musicxml",
        "Ave Verum",
    ]
    assert gzip.decompress(base64.b64decode(body["data"])).decode() == SATB  # as the page sends it
    assert body["quality"]["grade"] == "digital"  # not read from a picture
    assert headers["x-library-admin"] == "Owner%20Code" and headers["apikey"] == "sb_publishable_x"
    entry = fake.entries[-1]
    # --tag, the folder spelled as the library has it already, then what the score shows.
    assert entry["tags"] == ["Spring Concert", "Hadestown", "SATB"]
    assert said[-1] == "  added “Ave Verum” · tags: Spring Concert, Hadestown, SATB"
    assert backend.read == []  # MusicXML needs no reading
    assert (folder / "Ave.musicxml").exists()  # the file is left alone


def test_a_file_added_before_is_not_read_again(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4")
    upload, fake, backend, said, _ = setup(tmp_path)
    assert run(upload, find_scores([tmp_path / "a.pdf"]))["added"] == 1
    assert backend.read == ["a.pdf"]
    assert any("page 1 of 3" in line for line in said)

    again, fake2, backend2, said2, _ = setup(tmp_path, fake=fake, tags=["Fall"])
    assert run(again, find_scores([tmp_path / "a.pdf"])) == {
        "added": 0,
        "reread": 0,
        "there": 1,
        "failed": 0,
    }
    assert backend2.read == [] and len(fake.adds()) == 1
    assert said2[-1] == "[1/1] a.pdf: in the library already as “Ave Verum” · tags: SATB, Fall"


def test_again_puts_the_new_reading_in_the_old_ones_place(tmp_path):
    """A newer reader reads better: the owner's --again replaces the score, keeping its entry."""
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4")
    upload, fake, _, _, _ = setup(tmp_path)
    run(upload, find_scores([tmp_path / "a.pdf"]))
    entry = fake.entries[-1]
    entry["title"] = "Ave Verum (SATB)"  # renamed in the library since
    better = SATB.replace("<step>C</step>", "<step>D</step>")
    forced, _, backend, said, _ = setup(
        tmp_path, fake=fake, backend=FakeBackend(better), again=True
    )
    counts = run(forced, find_scores([tmp_path / "a.pdf"]))
    assert counts == {"added": 0, "reread": 1, "there": 0, "failed": 0}
    assert backend.read == ["a.pdf"] and len(fake.adds()) == 1  # no second copy
    [(_, query, body, headers)] = [c for c in fake.calls if c[0] == "PATCH"]
    assert query == f"id={entry['id']}" and body["reread"] is True and "title" not in body
    assert headers["x-library-admin"] == "Owner%20Code"
    assert entry["xml"] == better and entry["quality"]["grade"] == "good"
    assert said[-1] == "  read again: “Ave Verum (SATB)” · tags: SATB"

    dry, _, _, said, _ = setup(tmp_path, fake=fake, again=True, dry_run=True)
    assert run(dry, find_scores([tmp_path / "a.pdf"]))["reread"] == 1
    assert said[-1] == "  would read “Ave Verum (SATB)” again"
    assert len([c for c in fake.calls if c[0] == "PATCH"]) == 1  # a dry run sends nothing

    entry["corrected"] = True  # corrected by hand: never read over
    kept, _, backend, said, _ = setup(tmp_path, fake=fake, again=True)
    assert run(kept, find_scores([tmp_path / "a.pdf"]))["there"] == 1
    assert backend.read == [] and entry["xml"] == better
    assert said[-1] == "[1/1] a.pdf: corrected by hand in the library, so not read again"


def test_a_dry_run_reads_and_says_but_sends_nothing(tmp_path):
    (tmp_path / "Silent Night.musicxml").write_text(
        choir("Silent Night", "Soprano", "Alto", "Tenor", "Bass")
    )
    upload, fake, _, said, _ = setup(tmp_path, dry_run=True)
    assert run(upload, find_scores([tmp_path]))["added"] == 1
    assert fake.adds() == [] and [c[0] for c in fake.calls] == ["GET"]
    assert said[-1] == "  would add “Silent Night” · tags: SATB, Christmas"
    offline = Upload(None, FakeBackend, Done(tmp_path / "d.json"), dry_run=True, say=said.append)
    assert run(offline, find_scores([tmp_path]))["added"] == 1


def test_busy_waits_refusals_say_why_and_failures_dont_stop_the_rest(tmp_path):
    (tmp_path / "a.musicxml").write_text(SATB)
    (tmp_path / "b.pdf").write_bytes(b"%PDF-1.4")
    (tmp_path / "c.musicxml").write_text("<score-partwise><part-list/></score-partwise>")
    backend = FakeBackend(fail=OmrError("engine died"))
    upload, fake, _, said, slept = setup(tmp_path, fake=FakeLibrary(busy=1), backend=backend)
    counts = run(upload, find_scores([tmp_path]))
    assert counts == {"added": 1, "reread": 0, "there": 0, "failed": 2}
    assert slept == [300]
    assert "  Many scores were added this hour. Trying again in 5 minutes." in said
    assert "  failed: Something went wrong while reading the score." in said  # not the detail
    assert "  failed: This MusicXML file has no music in it." in said

    refused, _, _, said2, _ = setup(
        tmp_path / "x", fake=FakeLibrary(refuse="This score is too large for the library.")
    )
    with pytest.raises(LibraryError, match="too large"):
        run(refused, find_scores([tmp_path / "a.musicxml"]))  # the listing at the start


def test_the_command_checks_its_arguments_before_anything_else(tmp_path, capsys):
    (tmp_path / "a.mid").write_bytes(b"MThd")
    (tmp_path / "b.mid").write_bytes(b"MThd")
    assert main([str(tmp_path), "--title", "One"]) == 2
    assert "--title is for one file only" in capsys.readouterr().err
    assert main([str(tmp_path / "none.pdf")]) == 2
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main([str(empty)]) == 2
    assert "No scores found" in capsys.readouterr().err


def test_done_files_are_remembered_by_contents(tmp_path):
    done = Done(tmp_path / "cache" / "done.json")
    file = tmp_path / "a.pdf"
    file.write_bytes(b"%PDF one")
    done.keep(Done.digest(file), "entry1")
    moved = tmp_path / "renamed.pdf"
    moved.write_bytes(b"%PDF one")
    assert Done(tmp_path / "cache" / "done.json").get(Done.digest(moved)) == "entry1"
    assert done.get(Done.digest(Path(__file__))) is None


def test_problems_are_reported_as_the_server_reports_them(tmp_path):
    (tmp_path / "a crash.pdf").write_bytes(b"%PDF crash")
    (tmp_path / "b hum.musicxml").write_text(
        choir("Hum", "Piano").replace("<lyric><text>Ah</text></lyric>", "")
    )
    (tmp_path / "c empty.musicxml").write_text("<score-partwise><part-list/></score-partwise>")
    reports = Reports()
    crash = FakeBackend(fail=OmrError("engine died at page 2"))
    upload, fake, _, said, _ = setup(tmp_path, backend=crash, report=reports)
    assert run(upload, find_scores([tmp_path])) == {
        "added": 0,
        "reread": 0,
        "there": 0,
        "failed": 3,
    }

    [(crashed, files), (unsung, _)] = reports.reports  # the empty file is its own fault
    assert (crashed.trigger, crashed.error_type, crashed.stage) == ("crash", "OmrError", "omr")
    assert crashed.detail == "engine died at page 2"
    assert crashed.warnings[0] == "file: a crash.pdf (added by shasheetreader-library)"
    assert files == {"score.pdf": b"%PDF crash"}
    assert (unsung.trigger, unsung.error_type) == ("auto", "no_vocal_parts")
    assert "  failed: No singing parts were found in this score." in said
    assert "  reported (OmrError) by email and Discord" in said
    assert fake.adds() == []


def test_a_reading_with_warnings_is_reported_and_still_added(tmp_path):
    (tmp_path / "Ave.pdf").write_bytes(b"%PDF ave")
    warned = FakeBackend(warnings=[OmrWarning(WarningKind.MISSING_CLEF, "no clef on staff 2")])
    reports = Reports(sent=False)
    upload, fake, _, said, _ = setup(tmp_path, backend=warned, report=reports)
    assert run(upload, find_scores([tmp_path]))["added"] == 1
    [(report, files)] = reports.reports
    assert (report.trigger, report.error_type) == ("auto", "missing_clef")
    assert sorted(files) == ["audiveris.log", "recognized.musicxml", "score.pdf"]
    assert files["recognized.musicxml"] == SATB.encode()
    assert "  not reported: sent within the hour" in said
    assert len(fake.adds()) == 1

    # A dry run says what it found, and sends nothing anywhere.
    again, _, _, _, _ = setup(tmp_path / "dry", backend=warned, report=reports, dry_run=True)
    run(again, find_scores([tmp_path]))
    assert len(reports.reports) == 1


def test_a_video_is_read_from_the_pages_it_shows(tmp_path):
    shots = [(title_card(), 1.5), (frame(page_image(1)), 2.0), (frame(page_image(2)), 2.0)]
    write_video(tmp_path / "Ave verum.mp4", shots)
    reports = Reports()
    upload, fake, backend, said, _ = setup(tmp_path, report=reports)
    assert run(upload, find_scores([tmp_path]))["added"] == 1
    assert backend.read == ["video.pdf"]
    assert "  Ave verum.mp4: 2 pages found" in said
    [(method, query, body, headers)] = fake.adds()
    assert (body["filename"], body["source"]) == ("Ave verum.mp4", "video")
    assert body["quality"]["grade"] == "poor"  # videos read worst
    assert "  reading: poor. Read from a score video" in "\n".join(said)
    assert reports.reports == []  # a clear video, read cleanly: nothing to report

    (tmp_path / "Ave verum.mp4").unlink()
    write_video(tmp_path / "blank.mp4", [(title_card(), 2.0)])
    upload, _, _, said, _ = setup(tmp_path / "x", report=reports)
    assert run(upload, find_scores([tmp_path / "blank.mp4"]))["failed"] == 1
    assert reports.reports == []  # no music in it: the file's fault, said and not reported
    assert said[-1].startswith("  failed: ")


def test_without_the_owners_code_scores_go_in_untagged(tmp_path):
    (tmp_path / "Hadestown").mkdir()
    (tmp_path / "Hadestown" / "Ave.musicxml").write_text(SATB)
    upload, fake, _, said, _ = setup(tmp_path)
    upload.library.owner_code = ""
    assert run(upload, find_scores([tmp_path]))["added"] == 1
    assert [c[1] for c in fake.calls] == ["", ""]  # listed and added; no ?tag=
    assert "x-library-admin" not in fake.calls[-1][3]
    assert said[-1] == "  added “Ave Verum”"
