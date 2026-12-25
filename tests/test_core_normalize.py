"""MusicXML -> Score, with the structural details the spec requires:
exact Fraction timing, pickup handling, ties, tuplets, repeats, lyrics."""

import textwrap
from fractions import Fraction
from pathlib import Path

import pytest

from shasheetreader.core.normalize import normalize


def _write(tmp: Path, body: str) -> Path:
    path = tmp / "score.musicxml"
    path.write_text(
        '<?xml version="1.0"?>\n<score-partwise>\n' + textwrap.dedent(body) + "\n</score-partwise>"
    )
    return path


HEAD = """\
<work><work-title>Test</work-title></work>
<identification><creator type="composer">Test Composer</creator></identification>
<part-list><score-part id="P1"><part-name>Voice</part-name></score-part></part-list>
"""


def _attributes(divisions=4, beats=4, beat_type=4):
    return (
        f"<attributes><divisions>{divisions}</divisions>"
        f"<time><beats>{beats}</beats><beat-type>{beat_type}</beat-type></time>"
        '<clef number="1"><sign>G</sign><line>2</line></clef></attributes>'
    )


def _note(
    step, octave, duration, voice=1, tie=None, chord=False, lyric=None, grace=False, tuplet=None
):
    chord_el = "<chord/>" if chord else ""
    grace_el = "<grace/>" if grace else ""
    duration_el = f"<duration>{duration}</duration>" if duration is not None else ""
    tie_el = ""
    if tie == "start":
        tie_el = '<tie type="start"/><notations><tied type="start"/></notations>'
    elif tie == "stop":
        tie_el = '<tie type="stop"/><notations><tied type="stop"/></notations>'
    lyric_el = f"<lyric><syllabic>single</syllabic><text>{lyric}</text></lyric>" if lyric else ""
    tuplet_el = ""
    if tuplet:
        actual, normal = tuplet
        tuplet_el = (
            f"<time-modification><actual-notes>{actual}</actual-notes>"
            f"<normal-notes>{normal}</normal-notes></time-modification>"
        )
    return (
        f"<note>{chord_el}{grace_el}<pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        f"{duration_el}<voice>{voice}</voice><staff>1</staff>{tuplet_el}{tie_el}{lyric_el}</note>"
    )


def test_metadata_and_divisions(tmp_path):
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes(divisions=4)}
    {_note("C", 4, 4)}{_note("D", 4, 4)}{_note("E", 4, 4)}{_note("F", 4, 4)}
  </measure>
</part>""",
    )
    score, _ = normalize(path)
    assert score.title == "Test" and score.composer == "Test Composer"
    assert len(score.events) == 4
    # Divisions=4 means a quarter note has duration 4, so each event is exactly 1 quarter.
    assert [e.duration for e in score.events] == [Fraction(1)] * 4
    assert [e.pitch.name for e in score.events] == ["C4", "D4", "E4", "F4"]


def test_fraction_timing_is_exact(tmp_path):
    """Divisions that would round in float arithmetic stay exact as Fractions."""
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes(divisions=3, beats=4, beat_type=4)}
    {_note("C", 4, 1)}{_note("D", 4, 1)}{_note("E", 4, 1)}
  </measure>
</part>""",
    )
    score, _ = normalize(path)
    assert [e.onset for e in score.events] == [Fraction(0), Fraction(1, 3), Fraction(2, 3)]
    assert sum(e.duration for e in score.events) == Fraction(1)


def test_tuplets_add_up(tmp_path):
    """A triplet of eighths covers one quarter, exactly."""
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes(divisions=6)}
    {_note("C", 4, 2, tuplet=(3, 2))}
    {_note("D", 4, 2, tuplet=(3, 2))}
    {_note("E", 4, 2, tuplet=(3, 2))}
    {_note("F", 4, 18)}
  </measure>
</part>""",
    )
    score, _ = normalize(path)
    triplet = [e for e in score.events if e.in_tuplet]
    assert len(triplet) == 3
    assert sum(e.duration for e in triplet) == Fraction(1)
    assert all(e.in_tuplet for e in triplet)
    # The quarter after the triplet starts on beat 1 (0-indexed), not somewhere mid-beat.
    assert score.events[3].onset == Fraction(1)


def test_tied_notes_are_flagged(tmp_path):
    """A tied note across a bar line is one note held, not two attacks (spec §8.1)."""
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes()}
    {_note("C", 4, 16, tie="start")}
  </measure>
  <measure number="2">
    {_note("C", 4, 16, tie="stop")}
  </measure>
</part>""",
    )
    score, _ = normalize(path)
    assert score.events[0].tied_to_next and not score.events[0].tied_from_previous
    assert score.events[1].tied_from_previous and not score.events[1].tied_to_next


def test_pickup_advances_by_actual_length_not_time_signature(tmp_path):
    """A 1/2-beat pickup must not consume a full 3/4 bar from the timeline (spec §5)."""
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="0" implicit="yes">
    <attributes><divisions>4</divisions>
      <time><beats>3</beats><beat-type>4</beat-type></time>
      <clef number="1"><sign>G</sign><line>2</line></clef>
    </attributes>
    {_note("G", 4, 2)}
  </measure>
  <measure number="1">
    {_note("C", 5, 4)}{_note("D", 5, 4)}{_note("E", 5, 4)}
  </measure>
</part>""",
    )
    score, report = normalize(path)
    assert report.pickup_quarter_length == Fraction(1, 2)
    assert score.measures[0].is_pickup and score.measures[0].length == Fraction(1, 2)
    assert score.measures[1].start == Fraction(1, 2)
    assert score.events[1].onset == Fraction(1, 2)  # the first downbeat of measure 1


def test_chord_members_share_an_onset(tmp_path):
    """A chord is several notes at one onset; members must not be silenced in MIDI."""
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes()}
    {_note("C", 4, 16)}
    {_note("E", 4, 16, chord=True)}
    {_note("G", 4, 16, chord=True)}
  </measure>
</part>""",
    )
    score, _ = normalize(path)
    assert len(score.events) == 3
    assert {e.onset for e in score.events} == {Fraction(0)}
    # Every chord member sounds for its full length; only the cursor ignores it.
    assert [e.duration for e in score.events] == [Fraction(4)] * 3


def test_lyrics_are_attached(tmp_path):
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes()}
    {_note("C", 4, 16, lyric="A")}
  </measure>
</part>""",
    )
    score, _ = normalize(path)
    assert score.events[0].lyric == "A"


def test_repeat_barlines(tmp_path):
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes()}
    <barline location="left"><bar-style>heavy-light</bar-style>
      <repeat direction="forward"/></barline>
    {_note("C", 4, 16)}
    <barline location="right"><bar-style>light-heavy</bar-style>
      <repeat direction="backward"/></barline>
  </measure>
</part>""",
    )
    score, _ = normalize(path)
    m = score.measures[0]
    assert m.repeat_start and m.repeat_end


def test_short_middle_measure_is_reported_and_followed(tmp_path):
    """A half bar beside a repeat is left short by the repairs; later bars must not shift."""
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes()}
    {_note("C", 4, 16)}
  </measure>
  <measure number="2">
    {_note("D", 4, 8)}
  </measure>
  <measure number="3">
    {_note("E", 4, 16)}
  </measure>
</part>""",
    )
    score, report = normalize(path)
    assert report.measure_mismatches == [(2, Fraction(2), Fraction(4))]
    assert [m.start for m in score.measures] == [Fraction(0), Fraction(4), Fraction(6)]
    assert score.events[2].onset == Fraction(6)


def test_unmarked_pickup_is_detected(tmp_path):
    """Audiveris rarely writes implicit="yes"; a short first bar is still a pickup."""
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes()}
    {_note("G", 4, 4)}
  </measure>
  <measure number="2">
    {_note("C", 5, 16)}
  </measure>
</part>""",
    )
    score, report = normalize(path)
    assert score.measures[0].is_pickup and report.pickup_quarter_length == Fraction(1)
    assert report.measure_mismatches == []
    assert score.events[1].onset == Fraction(1)


def test_parts_agree_on_the_longest_voice(tmp_path):
    """Measure geometry is shared: one part's short bar must not desynchronise the other."""
    two_parts = HEAD.replace(
        "</part-list>",
        '<score-part id="P2"><part-name>Bass</part-name></score-part></part-list>',
    )
    path = _write(
        tmp_path,
        two_parts
        + f"""
<part id="P1">
  <measure number="1">{_attributes()}{_note("C", 5, 16)}</measure>
  <measure number="2">{_note("D", 5, 8)}</measure>
  <measure number="3">{_note("E", 5, 16)}</measure>
</part>
<part id="P2">
  <measure number="1">{_attributes()}{_note("C", 3, 16)}</measure>
  <measure number="2">{_note("D", 3, 16)}</measure>
  <measure number="3">{_note("E", 3, 16)}</measure>
</part>""",
    )
    score, report = normalize(path)
    assert score.measures[2].start == Fraction(8)  # P2's full bar 2 sets the length
    bar3 = [e for e in score.events if e.measure == 3]
    assert {e.onset for e in bar3} == {Fraction(8)}
    assert report.measure_mismatches == []


def test_words_and_staves_left_out_are_recorded(tmp_path):
    """A measure the collation filled for a staff the system leaves out has only an invisible
    rest: nothing of the part was printed there. Audiveris marks such a staff hidden at the
    system's start, until the next system."""
    parts = HEAD.replace(
        "</part-list>",
        '<score-part id="P2"><part-name>Bass</part-name></score-part>'
        '<score-part id="P3"><part-name>Tenor</part-name></score-part></part-list>',
    )
    hidden = '<note print-object="no"><rest measure="yes"/><duration>16</duration></note>'
    shown = '<note><rest measure="yes"/><duration>16</duration></note>'
    words = "<direction><direction-type><words>All  -  unis.</words></direction-type></direction>"
    system = '<print new-system="yes"/>'
    hide = '<attributes><staff-details print-object="no"/></attributes>'
    path = _write(
        tmp_path,
        parts
        + f"""
<part id="P1">
  <measure number="1">{_attributes()}{_note("C", 5, 16)}</measure>
  <measure number="2">{words}{_note("D", 5, 16)}</measure>
  <measure number="3">{_note("E", 5, 16)}</measure>
</part>
<part id="P2">
  <measure number="1">{_attributes()}{hidden}</measure>
  <measure number="2">{shown}</measure>
  <measure number="3">{_note("E", 3, 16)}</measure>
</part>
<part id="P3">
  <measure number="1">{_attributes()}{system}{hide}{shown}</measure>
  <measure number="2">{shown}</measure>
  <measure number="3">{system}{_note("G", 3, 16)}</measure>
</part>""",
    )
    score, _ = normalize(path)
    assert [(d.part_id, d.measure, d.text) for d in score.directions] == [("P1", 1, "All - unis.")]
    assert score.part("P1").unprinted == set()
    assert score.part("P2").unprinted == {0}
    assert score.part("P3").unprinted == {0, 1}


def test_italian_tempo(tmp_path):
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes()}
    <direction><direction-type><words>Andante</words></direction-type></direction>
    {_note("C", 4, 16)}
  </measure>
</part>""",
    )
    score, _ = normalize(path)
    assert score.tempo_bpm == 76.0 and score.tempo_source == "word:andante"


@pytest.mark.parametrize("words,bpm", [
    ("Adagio.", 70), ("Langsam", 60), ("Leicht bewegt", 112), ("Sehr mäßig", 92),
])  # fmt: skip
def test_tempo_words_with_modifiers_and_punctuation(tmp_path, words, bpm):
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes()}
    <direction><direction-type><words>{words}</words></direction-type></direction>
    {_note("C", 4, 16)}
  </measure>
</part>""",
    )
    score, _ = normalize(path)
    assert score.tempo_bpm == bpm


def _tempo_of(tmp_path, direction):
    body = f"""
<part id="P1">
  <measure number="1">{_attributes()}{direction}{_note("C", 4, 16)}</measure>
</part>"""
    score, _ = normalize(_write(tmp_path, HEAD + body))
    return score.tempo_bpm, score.tempo_source


def _metronome(unit, per_minute, sound=None, dot=False):
    sound_el = f'<sound tempo="{sound}"/>' if sound is not None else ""
    dot_el = "<beat-unit-dot/>" if dot else ""
    return (
        f"<direction><direction-type><metronome><beat-unit>{unit}</beat-unit>{dot_el}"
        f"<per-minute>{per_minute}</per-minute></metronome></direction-type>{sound_el}</direction>"
    )


@pytest.mark.parametrize("direction,bpm,source", [
    (_metronome("quarter", "l20", sound=20), 120, "metronome"),  # OCR read 120 as "l20"
    (_metronome("quarter", "c. 96", sound=96), 96, "metronome"),
    (_metronome("half", "60"), 120, "metronome"),
    (_metronome("quarter", "60", dot=True), 90, "metronome"),
    (_metronome("quarter", "5", sound=5), 100, "default"),  # implausible: ignored
    ('<direction><direction-type><words>x</words></direction-type><sound tempo="84"/></direction>',
     84, "metronome"),
])  # fmt: skip
def test_metronome_marks(tmp_path, direction, bpm, source):
    assert _tempo_of(tmp_path, direction) == (bpm, source)


def test_long_phrases_are_not_tempo_words(tmp_path):
    """Lyrics Audiveris misfiles as directions must not set the tempo."""
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes()}
    <direction><direction-type><words>nur er qui cket mich langsam</words></direction-type>
    </direction>
    {_note("C", 4, 16)}
  </measure>
</part>""",
    )
    score, _ = normalize(path)
    assert score.tempo_source == "default"


def test_mxl_zip_is_read(tmp_path):
    """An .mxl is just a zip wrapping the MusicXML; opening it should work."""
    import zipfile

    src = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes()}
    {_note("C", 4, 16)}
  </measure>
</part>""",
    )
    archive = tmp_path / "score.mxl"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("score.xml", src.read_text())
    score, _ = normalize(archive)
    assert len(score.events) == 1 and score.events[0].pitch.midi == 60


def test_non_numeric_measure_number_falls_back_to_zero(tmp_path):
    """Audiveris sometimes emits measures numbered 'X4' or '2a'; the normalizer must survive."""
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="X4">{_attributes()}
    {_note("C", 4, 16)}
  </measure>
</part>""",
    )
    score, _ = normalize(path)
    assert score.measures[0].number == 4


def _credit(page, size, y, text, kind=""):
    kind_el = f"<credit-type>{kind}</credit-type>" if kind else ""
    return (
        f'<credit page="{page}">{kind_el}<credit-words default-x="600" default-y="{y}" '
        f'font-size="{size}">{text}</credit-words></credit>'
    )


AUDIVERIS_HEAD = (
    "<movement-title>hum-ba hum-ba hum-ba</movement-title>"
    '<identification><creator type="lyricist">Arranged by</creator>'
    '<creator type="composer">Music and Lyrics by</creator>'
    '<creator type="composer">Words and Music by: JOHNNY  MARKS</creator></identification>'
    + _credit(1, 14, 1518, "For SATB a cappella*")
    + _credit(1, 31, 1561, "Rockin’ Around the Christmas Tree")
    + _credit(1, 8, 910, "j")
    + _credit(1, 40, 120, "12")
    + _credit(2, 45, 1336, "hum-ba hum-ba hum-ba")
    + '<part-list><score-part id="P1"><part-name>Voice</part-name></score-part></part-list>'
)


def _one_bar(head):
    return (
        head
        + f'<part id="P1"><measure number="1">{_attributes()}{_note("C", 4, 16)}</measure></part>'
    )


def test_title_is_the_largest_text_on_page_one(tmp_path):
    # Audiveris writes a page-2 lyric as the movement title and the "Music and Lyrics by"
    # label as a composer; the printed title is the biggest words on page 1.
    score, _ = normalize(_write(tmp_path, _one_bar(AUDIVERIS_HEAD)))
    assert score.title == "Rockin’ Around the Christmas Tree"
    assert score.composer == "JOHNNY MARKS"


def test_marked_title_credit_and_work_title_win(tmp_path):
    marked = AUDIVERIS_HEAD.replace(
        _credit(1, 14, 1518, "For SATB a cappella*"),
        _credit(1, 14, 1518, "Marked Title", kind="title"),
    )
    assert normalize(_write(tmp_path, _one_bar(marked)))[0].title == "Marked Title"
    named = "<work><work-title>Work</work-title></work>" + marked
    assert normalize(_write(tmp_path, _one_bar(named)))[0].title == "Work"


def test_movement_title_without_credits(tmp_path):
    head = (
        "<movement-title>Only Movement</movement-title>"
        '<part-list><score-part id="P1"><part-name>Voice</part-name></score-part></part-list>'
    )
    assert normalize(_write(tmp_path, _one_bar(head)))[0].title == "Only Movement"


def test_every_attributes_block_of_a_measure_counts(tmp_path):
    """A measure can open with restated attributes and then its own: river's bass measures
    came as (time, clef) then (divisions 4). Reading only the first block kept the divisions of
    8 from before and halved every note."""
    path = _write(
        tmp_path,
        HEAD
        + f"""
<part id="P1">
  <measure number="1">{_attributes(divisions=8)}
    {_note("C", 4, 32)}
  </measure>
  <measure number="2">
    <attributes><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
    <attributes><divisions>4</divisions></attributes>
    {_note("D", 4, 8)}{_note("E", 4, 8)}
  </measure>
</part>""",
    )
    score, _ = normalize(path)
    assert [(e.onset, e.duration) for e in score.events] == [(0, 4), (4, 2), (6, 2)]
