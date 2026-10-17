"""AudiverisBackend error handling and warnings, using a fake Audiveris executable."""

import sys
import textwrap
from pathlib import Path

import pymupdf
import pytest

from shasheetreader.omr.audiveris import AudiverisBackend, _repair_warnings, inspect_pdf
from shasheetreader.omr.audiveris_postprocess import PostprocessReport
from shasheetreader.omr.base import (
    InvalidPdfError,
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


def test_constants_and_prefix_are_passed(pdf, tmp_path):
    body = "Path(out / 'args.txt').write_text(' '.join(sys.argv[1:]))\n" + WRITE_MXL
    exe = fake_audiveris(tmp_path, body)
    backend = AudiverisBackend(executable=exe, command_prefix=["env"])
    backend.recognize(pdf, tmp_path / "work")
    args = (tmp_path / "work" / "args.txt").read_text()
    assert "org.audiveris.omr.image.ImageLoading.pdfResolution=400" in args
    assert args.split(" -- ")[-1] == str(pdf.resolve())
