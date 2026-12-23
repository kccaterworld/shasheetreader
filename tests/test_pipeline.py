"""The musical-core pipeline on a small closed-SATB score with a repeat and a piano."""

import re
import zipfile
from pathlib import Path

import mido
import pytest

from shasheetreader.pipeline import Order, analyze, convert_musicxml, export_files


def _note(step, octave, voice, staff=1, duration=4):
    pitch = f"<pitch><step>{step}</step><octave>{octave}</octave></pitch>"
    where = f"<voice>{voice}</voice><staff>{staff}</staff>"
    return f"<note>{pitch}<duration>{duration}</duration>{where}</note>"


def _bar(number, sop, alto, extra="", attrs=""):
    notes_s = "".join(_note(p[0], int(p[1]), 1) for p in sop)
    notes_a = "".join(_note(p[0], int(p[1]), 2) for p in alto)
    return (f'<measure number="{number}">{attrs}{extra}{notes_s}'
            f"<backup><duration>16</duration></backup>{notes_a}</measure>")  # fmt: skip


ATTRS = ("<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type>"
         "</time><clef><sign>G</sign><line>2</line></clef></attributes>")  # fmt: skip
REPEAT_START = '<barline location="left"><repeat direction="forward"/></barline>'
REPEAT_END = '<barline location="right"><repeat direction="backward"/></barline>'


@pytest.fixture
def score_xml(tmp_path: Path) -> Path:
    choir = "".join([
        _bar(1, ["C5"] * 4, ["E4"] * 4, extra=REPEAT_START, attrs=ATTRS),
        _bar(2, ["D5"] * 4, ["F4"] * 4).replace("</measure>", REPEAT_END + "</measure>"),
        _bar(3, ["E5"] * 4, ["G4"] * 4),
    ])  # fmt: skip
    piano = "".join(
        f'<measure number="{i}">{ATTRS if i == 1 else ""}'
        + "".join(_note("C", 3, 1) for _ in range(4))
        + "</measure>"
        for i in (1, 2, 3)
    )
    path = tmp_path / "score.musicxml"
    path.write_text(f"""<?xml version="1.0"?><score-partwise>
<work><work-title>Test Hymn</work-title></work>
<part-list>
  <score-part id="P1"><part-name>Soprano Alto</part-name></score-part>
  <score-part id="P2"><part-name>Piano</part-name></score-part>
</part-list>
<part id="P1">{choir}</part><part id="P2">{piano}</part></score-partwise>""")
    return path


def _notes(path: Path) -> int:
    return sum(1 for m in mido.MidiFile(path) if m.type == "note_on" and m.velocity > 0)


def test_files_zip_and_piano_exclusion(score_xml, tmp_path):
    result = convert_musicxml(score_xml, tmp_path / "out")
    assert [e.voice.name for e in result.exports] == ["Soprano", "Alto"]  # piano left out
    names = set(zipfile.ZipFile(result.zip_path).namelist())
    assert names == {
        "Test_Hymn_Soprano.mid", "Test_Hymn_Soprano_predominant.mid",
        "Test_Hymn_Alto.mid", "Test_Hymn_Alto_predominant.mid",
    }  # fmt: skip
    assert not result.needs_report


def test_performed_order_repeats_and_written_does_not(score_xml, tmp_path):
    performed = convert_musicxml(score_xml, tmp_path / "p", order=Order.PERFORMED)
    written = convert_musicxml(score_xml, tmp_path / "w", order=Order.WRITTEN)
    # Bars 1-2 repeat: 4 + 4 + 4 + 4 + 4 notes performed, 12 written.
    assert _notes(performed.exports[0].isolated) == 20
    assert _notes(written.exports[0].isolated) == 12


def test_tempo_override_is_written(score_xml, tmp_path):
    result = convert_musicxml(score_xml, tmp_path / "out", tempo_bpm=72)
    tempos = [m.tempo for m in mido.MidiFile(result.exports[0].isolated) if m.type == "set_tempo"]
    assert round(mido.tempo2bpm(tempos[0])) == 72


def test_fallback_is_reported(tmp_path):
    """Nothing classifiable: every staff becomes vocal and the result asks to be reported."""
    path = tmp_path / "s.musicxml"
    path.write_text(f"""<?xml version="1.0"?><score-partwise>
<part-list><score-part id="P1"><part-name></part-name></score-part></part-list>
<part id="P1"><measure number="1">{ATTRS}{_note("C", 4, 1, duration=16)}</measure></part>
</score-partwise>""")
    result = convert_musicxml(path, tmp_path / "out")
    assert result.exports and result.needs_report
    assert any("classification_fallback" in w for w in result.warnings)


def test_one_analysis_exports_at_any_tempo(score_xml, tmp_path):
    """The web app re-exports downloads from one analysis; nothing is read twice."""
    analysis = analyze(score_xml)
    slow = export_files(analysis, tmp_path / "slow", tempo_bpm=60)
    fast = export_files(analysis, tmp_path / "fast", Order.WRITTEN, tempo_bpm=120)
    assert slow.tempo_bpm == 60 and fast.tempo_bpm == 120
    assert _notes(slow.exports[0].isolated) == 20 and _notes(fast.exports[0].isolated) == 12


def test_performed_time_signatures_follow_the_repeat(score_xml, tmp_path):
    """A 3/4 bar after a repeated 4/4 section plays after both passes, not after the first."""
    three = "<attributes><time><beats>3</beats><beat-type>4</beat-type></time></attributes>"

    def to_three_four(bar: re.Match) -> str:
        body = bar.group(0).replace("<duration>4</duration>", "<duration>3</duration>")
        body = body.replace("<duration>16</duration>", "<duration>12</duration>")
        return body.replace('<measure number="3">', f'<measure number="3">{three}', 1)

    text = re.sub(r'<measure number="3">.*?</measure>', to_three_four, score_xml.read_text())
    score_xml.write_text(text)
    analysis = analyze(score_xml)
    assert [(m.beats, m.length) for m in analysis.score.measures] == [(4, 4), (4, 4), (3, 3)]
    performed = analysis.measures(Order.PERFORMED)
    assert [m.number for m in performed] == [1, 2, 1, 2, 3]
    assert performed[-1].start == 16  # after four 4/4 bars
    conversion = export_files(analysis, tmp_path / "out")
    at, changes = 0, []
    for message in mido.MidiFile(conversion.exports[0].isolated).tracks[0]:
        at += message.time
        if message.type == "time_signature":
            changes.append((at, message.numerator))
    assert changes[-1] == (int(performed[-1].start * 960), 3)
