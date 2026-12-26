"""The opening tempo mark, read from a typeset PDF's text when the engine loses it."""

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from shasheetreader.omr.printed_tempo import (
    Tempo,
    add_tempo,
    opening_tempo,
    restore_tempo,
    tempo_in_line,
)
from shasheetreader.pipeline import analyze

QUARTER, DOT = "\ueca5", "\uecb7"  # SMuFL's metronome quarter note and dot


@pytest.mark.parametrize(
    ("spans", "expected"),
    [
        ([(QUARTER, "LelandText"), (" = 76", "Edwin-Bold")], ("quarter", 0, 76, 76)),
        ([(f"{QUARTER} {DOT} = 80", "LelandText")], ("quarter", 1, 80, 120)),
        ([("\U0001d15e = 60", "BravuraText")], ("half", 0, 60, 120)),
        ([("\u2669 = ca. 72", "Times")], ("quarter", 0, 72, 72)),
        ([("q", "HelsinkiTextStd"), (" = 138", "Palatino-Roman")], ("quarter", 0, 138, 138)),
        ([("e. = 92", "MaestroTimes")], ("eighth", 1, 92, 69)),
    ],
)
def test_the_mark_is_read_whatever_font_writes_its_note(spans, expected):
    tempo = tempo_in_line(spans)
    assert (tempo.beat_unit, tempo.dots, tempo.per_minute, tempo.quarters_per_minute) == expected


@pytest.mark.parametrize(
    "spans",
    [
        [("q = 138", "Times-Roman")],  # a letter q is only a note in a music font
        [(f"{QUARTER} = 5", "LelandText")],  # no tempo that slow
        [(f"{QUARTER} = 1200", "LelandText")],
        [("Verse 2 = 64 bars", "Times")],
    ],
)
def test_other_text_is_not_a_tempo(spans):
    assert tempo_in_line(spans) is None


def _pdf(path: Path, pages: list[list[tuple[str, float, float]]], staff_at: list[float | None]):
    """A PDF written by hand, as notation programs write one: staves of stroked lines, and text
    whose music characters come from a font named LelandText that maps them to SMuFL code
    points. pages: per page, (text, x, y) items with \\x01 for the quarter note; y from the
    top. staff_at: per page, the top of its first staff (four staves below it), or None."""
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    cmap = (b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
            b"1 begincodespacerange <00> <FF> endcodespacerange\n"
            b"1 beginbfchar <01> <ECA5> endbfchar\nendcmap\nCMapName currentdict /CMap "
            b"defineresource pop end end")  # fmt: skip
    tounicode = add(b"<< /Length %d >>\nstream\n" % len(cmap) + cmap + b"\nendstream")
    music = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /LelandText /FirstChar 1 "
                b"/LastChar 1 /Widths [600] /ToUnicode %d 0 R >>" % tounicode)  # fmt: skip
    text = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []
    pages_obj = len(objects) + 1 + 2 * len(pages)
    for items, staff in zip(pages, staff_at, strict=True):
        ops = [b"0.5 w"]
        if staff is not None:
            for s in range(5):
                for k in range(5):
                    y = 792 - (staff + s * 60 + k * 5)
                    ops.append(b"50 %.1f m 550 %.1f l S" % (y, y))
        for words, x, y in items:
            ops += [b"BT", b"%.1f %.1f Td" % (x, 792 - y)]
            for i, piece in enumerate(words.split("\x01")):
                if i:
                    ops.append(b"/F1 12 Tf <01> Tj")
                if piece:
                    escaped = piece.replace("(", r"\(").replace(")", r"\)").encode("latin-1")
                    ops.append(b"/F2 12 Tf (" + escaped + b") Tj")
            ops.append(b"ET")
        stream = b"\n".join(ops)
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        kids.append(add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                        b"/Resources << /Font << /F1 %d 0 R /F2 %d 0 R >> >> >>"
                        % (pages_obj, content, music, text)))  # fmt: skip
    refs = b" ".join(b"%d 0 R" % k for k in kids)
    assert add(b"<< /Type /Pages /Kids [%s] /Count %d >>" % (refs, len(kids))) == pages_obj
    catalog = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_obj)
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, catalog, xref)  # fmt: skip
    path.write_bytes(bytes(out))
    return path


def test_the_mark_above_the_first_staff_is_the_opening_tempo(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf", [[("My Way", 250, 60), ("\x01 = 76", 60, 110)]], [130])
    assert opening_tempo(pdf) == Tempo("quarter", 0, 76, 1)


def test_a_mark_further_down_is_a_change_not_the_opening(tmp_path):
    pdf = _pdf(tmp_path / "b.pdf", [[("\x01 = 120", 60, 300)]], [130])
    assert opening_tempo(pdf) is None


def test_a_cover_page_is_passed_over(tmp_path):
    pages = [[("Concert programme", 200, 300)], [("\x01 = 88", 60, 110)]]
    pdf = _pdf(tmp_path / "c.pdf", pages, [None, 130])
    assert opening_tempo(pdf) == Tempo("quarter", 0, 88, 2)


def test_a_pdf_without_text_has_no_tempo(tmp_path):
    assert opening_tempo(_pdf(tmp_path / "d.pdf", [[]], [130])) is None
    assert opening_tempo(tmp_path / "missing.pdf") is None


SCORE = """<?xml version="1.0"?>
<score-partwise><part-list><score-part id="P1"><part-name>Soprano</part-name></score-part>
</part-list><part id="P1"><measure number="1"><attributes><divisions>1</divisions>
<time><beats>4</beats><beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef>
</attributes><note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration>
<type>whole</type></note></measure></part></score-partwise>"""


def test_the_tempo_goes_into_a_score_without_one_and_is_played(tmp_path):
    pdf = _pdf(tmp_path / "e.pdf", [[("\x01 = 76", 60, 110)]], [130])
    xml = tmp_path / "score.musicxml"
    xml.write_text(SCORE)
    assert restore_tempo(pdf, xml) == Tempo("quarter", 0, 76, 1)
    measure = ET.parse(xml).getroot().find("part/measure")
    assert [c.tag for c in measure] == ["attributes", "direction", "note"]
    assert measure.find("direction/sound").get("tempo") == "76"
    score = analyze(xml).score
    assert (score.tempo_bpm, score.tempo_source) == (76, "metronome")


def test_a_score_that_has_a_tempo_keeps_its_own(tmp_path):
    pdf = _pdf(tmp_path / "f.pdf", [[("\x01 = 76", 60, 110)]], [130])
    xml = tmp_path / "score.musicxml"
    root = ET.fromstring(SCORE)
    add_tempo(root, Tempo("half", 0, 50, 1))
    ET.ElementTree(root).write(xml)
    assert restore_tempo(pdf, xml) is None
    assert analyze(xml).score.tempo_bpm == 100  # half = 50, as the engine read it


def test_a_dotted_beat_is_written_as_one(tmp_path):
    root = ET.fromstring(SCORE)
    add_tempo(root, Tempo("quarter", 1, 80, 1))
    metronome = root.find(".//metronome")
    assert [c.tag for c in metronome] == ["beat-unit", "beat-unit-dot", "per-minute"]
    assert root.find(".//direction/sound").get("tempo") == "120"
