"""The musical-core pipeline on a small closed-SATB score with a repeat and a piano."""

import zipfile
from pathlib import Path

import mido
import pytest

from shasheetreader.pipeline import Order, convert_musicxml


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
