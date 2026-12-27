"""AudiverisBackend error handling and warnings, using a fake Audiveris executable."""

import sys
import textwrap
import time
from pathlib import Path
from xml.etree import ElementTree as ET

import pymupdf
import pytest

from shasheetreader.omr import audiveris
from shasheetreader.omr.audiveris import (
    MAX_SHEET_PIXELS,
    AudiverisBackend,
    _repair_warnings,
    fit_scale,
    inspect_pdf,
    launch_command,
    page_batches,
)
from shasheetreader.omr.audiveris_collation import CollationError
from shasheetreader.omr.audiveris_postprocess import PostprocessReport
from shasheetreader.omr.base import (
    InvalidPdfError,
    OmrCancelledError,
    OmrFailedError,
    OmrNotInstalledError,
    OmrOutOfMemoryError,
    OmrTimeoutError,
    WarningKind,
)

MUSICXML = """<?xml version="1.0"?>
<score-partwise><part-list><score-part id="P1"><part-name>Soprano</part-name></score-part>
</part-list><part id="P1"><measure number="1"><attributes><divisions>1</divisions></attributes>
<note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration></note>
</measure></part></score-partwise>"""


@pytest.fixture
def pdf(tmp_path: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    for i in range(30):  # vector drawing, like typeset notation
        page.draw_line((50, 100 + i * 5), (500, 100 + i * 5))
    path = tmp_path / "score.pdf"
    doc.save(path)
    return path


def fake_audiveris(tmp_path: Path, body: str) -> Path:
    """An executable that receives Audiveris's arguments; `out` is the -output folder."""
    script = tmp_path / "fake_audiveris"
    script.write_text(
        f"#!{sys.executable}\n"
        "import sys, time, zipfile\n"
        "from pathlib import Path\n"
        "out = Path(sys.argv[sys.argv.index('-output') + 1])\n" + textwrap.dedent(body)
    )
    script.chmod(0o755)
    return script


WRITE_MXL = f"""
with zipfile.ZipFile(out / 'score.mxl', 'w') as z:
    z.writestr('score.xml', {MUSICXML!r})
"""


def test_not_a_pdf_is_rejected(tmp_path):
    bad = tmp_path / "notes.pdf"
    bad.write_text("hello")
    with pytest.raises(InvalidPdfError):
        inspect_pdf(bad)


def test_vector_pdf_is_not_flagged_as_scan(pdf):
    assert inspect_pdf(pdf).scanned_pages == []


def test_missing_executable(pdf, tmp_path):
    backend = AudiverisBackend(executable=tmp_path / "nope")
    with pytest.raises(OmrNotInstalledError):
        backend.recognize(pdf, tmp_path / "work")


def test_engine_crash(pdf, tmp_path):
    backend = AudiverisBackend(executable=fake_audiveris(tmp_path, "sys.exit(1)"))
    with pytest.raises(OmrFailedError) as info:
        backend.recognize(pdf, tmp_path / "work")
    assert info.value.log is not None and info.value.log.exists()


def test_out_of_memory(pdf, tmp_path):
    body = "print('java.lang.OutOfMemoryError: Java heap space'); sys.exit(1)"
    backend = AudiverisBackend(executable=fake_audiveris(tmp_path, body))
    with pytest.raises(OmrOutOfMemoryError):
        backend.recognize(pdf, tmp_path / "work")


def test_timeout(pdf, tmp_path):
    backend = AudiverisBackend(executable=fake_audiveris(tmp_path, "time.sleep(5)"), timeout_s=0.5)
    with pytest.raises(OmrTimeoutError):
        backend.recognize(pdf, tmp_path / "work")


def test_a_long_pdf_gets_time_by_its_pages(pdf, tmp_path):
    """The limit is timeout_s at least, and seconds_per_page for each page where that is more:
    one limit for every PDF either stops long works or waits on a hang."""
    web = AudiverisBackend(timeout_s=900, seconds_per_page=120)
    assert (web.limit_s(3), web.limit_s(118)) == (900, 14160)
    body = "time.sleep(1.5)\n" + WRITE_MXL
    exe = fake_audiveris(tmp_path, body)
    slow = AudiverisBackend(executable=exe, timeout_s=0.5, seconds_per_page=10)
    assert slow.recognize(pdf, tmp_path / "work").musicxml.exists()
    short = AudiverisBackend(executable=exe, timeout_s=0.5, seconds_per_page=0.8)
    with pytest.raises(OmrTimeoutError, match="exceeded 1 s"):
        short.recognize(pdf, tmp_path / "work2")


def test_success_without_book_falls_back_and_reports(pdf, tmp_path):
    body = (
        "print('WARN  [score]   ClefBuilder 658  | Staff#2 no recognized header clef.')\n"
        "print('WARN  [score]   ScaleBuilder 300  | No reliable beam height found')\n" + WRITE_MXL
    )
    result = AudiverisBackend(executable=fake_audiveris(tmp_path, body)).recognize(
        pdf, tmp_path / "work"
    )
    assert result.musicxml.read_text().startswith("<?xml")
    kinds = {w.kind for w in result.warnings}
    assert WarningKind.MISSING_CLEF in kinds
    assert WarningKind.ENGINE_WARNING in kinds
    assert WarningKind.COLLATION_FAILED in kinds  # no .omr book was written
    assert result.needs_report
    assert result.pages == 1


def test_exit_zero_without_output_is_a_failure(pdf, tmp_path):
    backend = AudiverisBackend(executable=fake_audiveris(tmp_path, "pass"))
    with pytest.raises(OmrFailedError):
        backend.recognize(pdf, tmp_path / "work")


def _report(**kw) -> PostprocessReport:
    base = dict(
        raw_parts=4, parts=4, octave_staves=[], notes_lowered=0, time_signature_fixes=[],
        rhythm_notes_fixed=0, measures_padded=0, notes_trimmed=0,
    )  # fmt: skip
    return PostprocessReport(**(base | kw))


def test_padding_warns_but_does_not_report():
    """Padding short measures is routine on real scores and does not predict accuracy."""
    warnings = _repair_warnings(_report(measures_padded=8, rhythm_notes_fixed=3))
    assert [w.kind for w in warnings] == [WarningKind.MEASURE_DURATION_REPAIRED]
    assert not any(w.reportable for w in warnings)


def test_discarded_notes_are_reported_separately():
    warnings = _repair_warnings(_report(measures_padded=2, notes_trimmed=5))
    kinds = [w.kind for w in warnings]
    assert kinds == [WarningKind.MEASURE_DURATION_REPAIRED, WarningKind.NOTES_DISCARDED]
    assert [w.reportable for w in warnings] == [False, True]


def test_a_work_folder_given_relative_is_read(pdf, tmp_path, monkeypatch):
    """Audiveris runs inside the work folder: a relative -output would nest its book there."""
    monkeypatch.chdir(tmp_path)
    backend = AudiverisBackend(executable=fake_audiveris(tmp_path, WRITE_MXL))
    result = backend.recognize(pdf, Path("work"))
    assert result.musicxml.read_text().startswith("<?xml")


def test_constants_and_prefix_are_passed(pdf, tmp_path):
    body = "Path(out / 'args.txt').write_text(' '.join(sys.argv[1:]))\n" + WRITE_MXL
    exe = fake_audiveris(tmp_path, body)
    backend = AudiverisBackend(executable=exe, command_prefix=["env"])
    backend.recognize(pdf, tmp_path / "work")
    args = (tmp_path / "work" / "args.txt").read_text()
    assert "org.audiveris.omr.image.ImageLoading.pdfResolution=400" in args
    assert args.split(" -- ")[-1] == str(pdf.resolve())


# The fake engine records the PDF it was given and each page's size, in points.
RECORD_PAGES = (
    "import pymupdf\n"
    "given = Path(sys.argv[-1])\n"
    "sizes = [(round(p.rect.width), round(p.rect.height)) for p in pymupdf.open(given)]\n"
    "Path(out / 'given.txt').write_text(f'{given}\\n{sizes}\\n' + ' '.join(sys.argv[1:]))\n"
) + WRITE_MXL


def test_huge_pages_are_shrunk_to_what_the_engine_accepts(tmp_path):
    """Screenshots on 16 x 21 inch pages, then the same pixels placed at 216 DPI (5.4 x 7.1):
    only the big pages shrink, and every page is still read at 400 DPI."""
    doc = pymupdf.open()
    for _ in range(2):
        doc.new_page(width=16.2 * 72, height=21.3 * 72)
    doc.new_page(width=5.4 * 72, height=7.1 * 72)
    pdf = tmp_path / "screenshots.pdf"
    doc.save(pdf)
    result = AudiverisBackend(executable=fake_audiveris(tmp_path, RECORD_PAGES)).recognize(
        pdf, tmp_path / "work"
    )
    given, sizes, args = (tmp_path / "work" / "given.txt").read_text().split("\n")
    assert Path(given).name == pdf.name and Path(given) != pdf.resolve()
    big, small = eval(sizes)[0], eval(sizes)[2]
    assert big[0] * big[1] / 72**2 * 400**2 <= MAX_SHEET_PIXELS
    assert abs(big[0] / big[1] - 16.2 / 21.3) < 0.01
    assert small == (round(5.4 * 72), round(7.1 * 72))
    assert "pdfResolution=400" in args
    [note] = [w for w in result.warnings if "shrunk" in w.message]
    assert note.message.startswith("2 of 3 pages")
    assert not note.reportable  # a note for the developer, not a failure


def test_pages_that_fit_are_read_as_given(pdf, tmp_path):
    AudiverisBackend(executable=fake_audiveris(tmp_path, RECORD_PAGES)).recognize(
        pdf, tmp_path / "work"
    )
    given = (tmp_path / "work" / "given.txt").read_text().split("\n")[0]
    assert Path(given) == pdf.resolve()


@pytest.mark.parametrize(
    ("sq_in", "expected"),
    [(8.5 * 11, 1.0), (0, 1.0), (22.6 * 34.2, 0.382), (16.2 * 21.3, 0.571)],
)
def test_fit_scale(sq_in, expected):
    assert fit_scale(sq_in, 400) == pytest.approx(expected, abs=0.001)


def _fake_install(tmp_path):
    root = tmp_path / "audiveris"
    (root / "bin").mkdir(parents=True)
    (root / "lib/app").mkdir(parents=True)
    (root / "lib/runtime/bin").mkdir(parents=True)
    exe = root / "bin/Audiveris"
    exe.write_text("#!/bin/sh\n")
    (root / "lib/runtime/bin/java").write_text("")
    (root / "lib/app/Audiveris.cfg").write_text(
        "[Application]\napp.classpath=$APPDIR/audiveris.jar\napp.classpath=$APPDIR/dep.jar\n"
        "app.mainclass=Audiveris\n\n[JavaOptions]\njava-options=-Xms512m\n"
        "java-options=-Xmx8G\njava-options=-Dfile.encoding=UTF-8\n"
    )
    return root, exe


def test_launch_command_caps_the_packaged_heap(tmp_path):
    root, exe = _fake_install(tmp_path)
    cmd = launch_command(exe, 1536)
    app = str((root / "lib/app").resolve())
    assert cmd[0] == str((root / "lib/runtime/bin/java").resolve())
    assert "-Xmx8G" not in cmd
    assert cmd[1:] == [
        "-Xms512m",
        "-Dfile.encoding=UTF-8",
        "-Xmx1536m",
        "-cp",
        f"{app}/audiveris.jar:{app}/dep.jar",
        "Audiveris",
    ]


def test_launch_command_without_heap_or_package_runs_the_executable(tmp_path):
    _, exe = _fake_install(tmp_path)
    assert launch_command(exe, None) == [str(exe)]
    script = tmp_path / "audiveris.sh"
    script.write_text("#!/bin/sh\n")
    assert launch_command(script, 1536) == [str(script)]


def test_heap_comes_from_the_environment(monkeypatch):
    from shasheetreader.omr.audiveris import DEFAULT_HEAP_MB, heap_from_env

    monkeypatch.delenv("AUDIVERIS_HEAP_MB", raising=False)
    assert heap_from_env() == DEFAULT_HEAP_MB
    monkeypatch.setenv("AUDIVERIS_HEAP_MB", "2048")
    assert heap_from_env() == 2048
    monkeypatch.setenv("AUDIVERIS_HEAP_MB", "0")
    assert heap_from_env() is None


def _pdf(tmp_path: Path, pages: int) -> Path:
    doc = pymupdf.open()
    for n in range(pages):
        doc.new_page().insert_text((72, 72), f"page {n + 1}")
    path = tmp_path / "long.pdf"
    doc.save(path)
    return path


class Recorder:
    def __init__(self, cancel_after: int | None = None):
        self.calls: list[tuple[int, int]] = []
        self.cancel_after = cancel_after

    def pages(self, done: int, total: int) -> None:
        self.calls.append((done, total))

    def cancelled(self) -> bool:
        return self.cancel_after is not None and len(self.calls) > self.cancel_after


# Logs one finished page at a time, like Audiveris does, then writes the export.
PAGES_THEN_MXL = (
    "import pymupdf\n"
    "for n in range(pymupdf.open(sys.argv[-1]).page_count):\n"
    "    time.sleep(0.3)\n"
    "    print(f'INFO  [score#{n + 1}]            StepMonitoring 98   | PAGE', flush=True)\n"
    + WRITE_MXL
)


def test_progress_counts_finished_pages_across_batches(tmp_path):
    pdf = _pdf(tmp_path, 5)
    backend = AudiverisBackend(executable=fake_audiveris(tmp_path, PAGES_THEN_MXL), batch_pages=3)
    recorder = Recorder()
    backend.recognize(pdf, tmp_path / "work", recorder)
    done = [d for d, _ in recorder.calls]
    assert recorder.calls[0] == (0, 5) and recorder.calls[-1] == (5, 5)
    assert done == sorted(done)  # never goes backwards between batches
    assert {t for _, t in recorder.calls} == {5}
    assert {0, 3, 5} <= set(done)  # each batch ends on its own last page
    assert set(done) - {0, 3, 5}  # and pages are seen while it runs


def test_cancel_stops_the_engine(pdf, tmp_path):
    backend = AudiverisBackend(executable=fake_audiveris(tmp_path, "time.sleep(30)"))
    began = time.monotonic()
    with pytest.raises(OmrCancelledError):
        backend.recognize(pdf, tmp_path / "work", Recorder(cancel_after=1))
    assert time.monotonic() - began < 5


def test_timeout_stops_what_the_engine_started(pdf, tmp_path):
    """A wrapper or launcher's children must not outlive the job."""
    body = (
        "import subprocess\n"
        "child = subprocess.Popen(['sleep', '30'])\n"
        "(out / 'child.pid').write_text(str(child.pid))\n"
        "time.sleep(30)\n"
    )
    backend = AudiverisBackend(executable=fake_audiveris(tmp_path, body), timeout_s=1)
    with pytest.raises(OmrTimeoutError):
        backend.recognize(pdf, tmp_path / "work")
    pid = int((tmp_path / "work" / "child.pid").read_text())
    for _ in range(40):
        if not _alive(pid):
            break
        time.sleep(0.05)
    assert not _alive(pid)


def _alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        # Gone before the open, or between the open and the read (ESRCH).
        return False
    return stat.split(")")[-1].split()[0] != "Z"  # a zombie is dead, just not yet reaped


@pytest.mark.parametrize(
    ("pages", "size", "expected"),
    [
        (1, 20, [(1, 1)]),
        (20, 20, [(1, 20)]),
        (21, 20, [(1, 11), (12, 21)]),
        (61, 20, [(1, 16), (17, 31), (32, 46), (47, 61)]),
    ],
)
def test_page_batches_are_even(pages, size, expected):
    assert page_batches(pages, size) == expected


def test_long_pdf_is_read_in_batches_and_joined(tmp_path):
    doc = pymupdf.open()
    for n in range(5):
        page = doc.new_page()
        page.insert_text((72, 72), f"page {n + 1}")
    pdf = tmp_path / "long.pdf"
    doc.save(pdf)
    # Each batch "recognizes" one measure whose pitch tells how many pages it was given.
    body = (
        "import pymupdf\n"
        "pages = pymupdf.open(sys.argv[-1]).page_count\n"
        f"xml = {MUSICXML!r}.replace('<step>C</step>', '<step>' + 'XCDEF'[pages] + '</step>')\n"
        "print('WARN  [score]   Foo 1  | something odd')\n"
        "with zipfile.ZipFile(out / 'score.mxl', 'w') as z:\n"
        "    z.writestr('score.xml', xml)\n"
    )
    backend = AudiverisBackend(executable=fake_audiveris(tmp_path, body), batch_pages=2)
    result = backend.recognize(pdf, tmp_path / "work")

    assert result.pages == 5
    measures = ET.parse(result.musicxml).getroot().findall("part/measure")
    assert [m.get("number") for m in measures] == ["1", "2", "3"]
    assert [m.findtext("note/pitch/step") for m in measures] == ["D", "D", "C"]  # 2 + 2 + 1 pages
    messages = [w.message for w in result.warnings]
    assert "pages 1-2: something odd" in messages
    assert any("3 batches" in m for m in messages)
    assert result.log.read_text().count("===== pages") == 3


def test_a_batch_the_engine_cannot_read_loses_its_pages_not_the_piece(tmp_path):
    doc = pymupdf.open()
    for n in range(5):
        doc.new_page().insert_text((72, 72), f"page {n + 1}")
    pdf = tmp_path / "long.pdf"
    doc.save(pdf)
    # The engine fails outright on the batch that starts at page 3.
    body = (
        "import pymupdf\n"
        "doc = pymupdf.open(sys.argv[-1])\n"
        "if 'page 3' in doc[0].get_text():\n"
        "    sys.exit(1)\n"
        f"xml = {MUSICXML!r}\n"
        "xml = xml.replace('<step>C</step>', '<step>' + 'XCDEF'[doc.page_count] + '</step>')\n"
        "with zipfile.ZipFile(out / 'score.mxl', 'w') as z:\n"
        "    z.writestr('score.xml', xml)\n"
    )
    backend = AudiverisBackend(executable=fake_audiveris(tmp_path, body), batch_pages=2)
    result = backend.recognize(pdf, tmp_path / "work")

    measures = ET.parse(result.musicxml).getroot().findall("part/measure")
    assert [m.findtext("note/pitch/step") for m in measures] == ["D", "C"]  # pages 1-2, then 5
    failed = [w.page for w in result.warnings if w.kind is WarningKind.PAGE_FAILED]
    assert failed == [3, 4]
    assert result.needs_report

    nothing = AudiverisBackend(executable=fake_audiveris(tmp_path, "sys.exit(1)\n"), batch_pages=2)
    with pytest.raises(OmrFailedError):
        nothing.recognize(pdf, tmp_path / "none")


# Audiveris exports nothing from a book in which any sheet failed, as a cover does, but the book
# it saved exports. This fake fails each PDF's last page, then exports when given its book.
LAST_PAGE_FAILS = (
    "import pymupdf\n"
    "if '-transcribe' in sys.argv:\n"
    "    n = pymupdf.open(sys.argv[-1]).page_count\n"
    "    print(f'WARN  [score#{n}]                      Book 2044 | Error processing stub "
    "org.audiveris.omr.step.StepException: No regularly spaced lines found')\n"
    "    (out / 'score.omr').write_bytes(b'book')\n"
    "    sys.exit(1)\n"
    "assert '-export' in sys.argv and sys.argv[-1].endswith('score.omr')\n" + WRITE_MXL
)


def _no_collation(mxls, omr, dest, time=None):
    raise CollationError("not a real book")


@pytest.mark.parametrize(("pages", "batch", "skipped"), [(3, 20, [3]), (4, 2, [2, 4])])
def test_a_page_without_music_is_left_out_not_fatal(tmp_path, monkeypatch, pages, batch, skipped):
    monkeypatch.setattr(audiveris, "postprocess", _no_collation)
    exe = fake_audiveris(tmp_path, LAST_PAGE_FAILS)
    result = AudiverisBackend(executable=exe, batch_pages=batch).recognize(
        _pdf(tmp_path, pages), tmp_path / "work"
    )
    assert result.musicxml.exists()
    assert [w.page for w in result.warnings if w.kind is WarningKind.PAGES_SKIPPED] == skipped


# Audiveris crashes on page 2 and marks cover page 1 invalid. Exporting the book reads any sheet
# it left half-read again, and crashes again, so the export succeeds only once page 2 is set aside.
# Read alone at 300 DPI, page 2 passes if RETRY_PASSES is set. Each piece's one note tells which
# it is: D for page 2, E for the pages after it.
COVER_AND_CRASH = f"MUSICXML = {MUSICXML!r}\n" + textwrap.dedent(
    r"""
    import os, pymupdf, re

    def write(step):
        with zipfile.ZipFile(out / "score.mxl", "w") as z:
            z.writestr("score.xml", MUSICXML.replace("<step>C</step>", f"<step>{step}</step>"))

    def book(xml):
        with zipfile.ZipFile(out / "score.omr", "w") as z:
            z.writestr("book.xml", xml)

    def crash(n):
        print(f"WARN  [score#{n}]  Book 2044 | Error processing stub java.lang.Exception")

    if "-transcribe" in sys.argv and any(a.endswith("Resolution=300") for a in sys.argv):
        assert pymupdf.open(sys.argv[-1]).page_count == 1
        if not os.environ.get("RETRY_PASSES"):
            crash(1)
            book('<book><sheet number="1"><steps>LOAD</steps><page id="1"/></sheet></book>')
            sys.exit(1)
        (out / "score.omr").write_bytes(b"book")
        write("D")
    elif "-transcribe" in sys.argv:
        print("WARN  [score#1]  Book 2044 | Error processing stub StepException: "
              "No regularly spaced lines found")
        crash(2)
        n = pymupdf.open(sys.argv[-1]).page_count
        sheets = ['<sheet number="1" invalid="true"><steps>LOAD BINARY</steps></sheet>',
                  '<sheet number="2" version="5.11.0"><steps>LOAD CHORDS</steps>'
                  '<page id="1" movement-start="true"/></sheet>']
        sheets += [f'<sheet number="{k}"><steps>LOAD PAGE</steps><page id="1"/></sheet>'
                   for k in range(3, n + 1)]
        refs = "".join(f'<page sheet-number="{k}" sheet-page-id="1"/>' for k in range(2, n + 1))
        book(f"<book>{''.join(sheets)}<score>{refs}</score></book>")
        sys.exit(1)
    else:
        with zipfile.ZipFile(sys.argv[-1]) as z:
            xml = z.read("book.xml").decode()
        for n, attrs, steps in re.findall(r'<sheet number="(\d+)"([^>]*)><steps>([^<]*)', xml):
            if "invalid" not in attrs and not steps.endswith("PAGE"):
                crash(n)
                sys.exit(1)
        assert 'sheet-number="2"' not in xml and 'sheet-number="3"' in xml
        write("E")
    """
)


@pytest.mark.parametrize("passes", [True, False])
def test_a_page_the_engine_crashes_on_is_read_again_or_left_out(tmp_path, monkeypatch, passes):
    monkeypatch.setattr(audiveris, "postprocess", _no_collation)
    if passes:
        monkeypatch.setenv("RETRY_PASSES", "1")
    exe = fake_audiveris(tmp_path, COVER_AND_CRASH)
    result = AudiverisBackend(executable=exe).recognize(_pdf(tmp_path, 4), tmp_path / "work")
    steps = [n.text for n in ET.parse(result.musicxml).getroot().iter("step")]
    assert steps == (["D", "E"] if passes else ["E"])
    by_kind = {kind: [w.page for w in result.warnings if w.kind is kind] for kind in WarningKind}
    assert by_kind[WarningKind.PAGES_SKIPPED] == [1]
    assert by_kind[WarningKind.PAGE_FAILED] == ([] if passes else [2])
    again = [w for w in result.warnings if "read again at 300 DPI" in w.message]
    assert [w.page for w in again] == ([2] if passes else [])


def test_a_tempo_mark_the_engine_could_not_export_is_not_reported():
    """Audiveris crashes on a metronome mark whose note it could not read; only the mark is
    lost, and the PDF's text gives it back."""
    log = (
        "WARN  [score]           PartwiseBuilder 1614 | Error visiting "
        "MetronomeInter#2822{<invalid-internals>} in {Page#1.1}\n"
        "WARN  [score]           PartwiseBuilder 1614 | Error visiting "
        "SlurInter#12{} in {Page#3.1}\n"
    )
    warnings = audiveris._log_warnings(log)
    assert [(w.kind, w.reportable) for w in warnings] == [
        (WarningKind.ENGINE_WARNING, False),
        (WarningKind.ENGINE_EXPORT_ERROR, True),
    ]


def test_the_printed_tempo_is_restored_when_the_engine_exports_none(tmp_path):
    from test_printed_tempo import _pdf

    pdf = _pdf(tmp_path / "score.pdf", [[("\x01 = 76", 60, 110)]], [130])
    result = AudiverisBackend(executable=fake_audiveris(tmp_path, WRITE_MXL)).recognize(
        pdf, tmp_path / "work"
    )
    root = ET.parse(result.musicxml).getroot()
    assert root.findtext(".//metronome/per-minute") == "76"
    restored = [w for w in result.warnings if "read from the PDF's text" in w.message]
    assert len(restored) == 1 and not restored[0].reportable and restored[0].page == 1
