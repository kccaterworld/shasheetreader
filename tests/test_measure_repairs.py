from xml.etree import ElementTree as ET

from shasheetreader.omr.audiveris_postprocess import (
    carry_time,
    last_time,
    repair_zero_divisions,
)
from shasheetreader.omr.measure_padding import pad_short_measures
from shasheetreader.omr.timesig_repair import repair_time_signatures


def _part(measure_durations: list[list[int]], beats="3", beat_type="4", divisions=1):
    """A one-part score; each measure holds notes with the given durations (in divisions)."""
    score = ET.Element("score-partwise")
    part = ET.SubElement(score, "part", id="P1")
    for i, durations in enumerate(measure_durations):
        m = ET.SubElement(part, "measure", number=str(i + 1))
        if i == 0:
            attrs = ET.SubElement(m, "attributes")
            ET.SubElement(attrs, "divisions").text = str(divisions)
            time = ET.SubElement(attrs, "time")
            ET.SubElement(time, "beats").text = beats
            ET.SubElement(time, "beat-type").text = beat_type
        for d in durations:
            n = ET.SubElement(m, "note")
            ET.SubElement(n, "pitch")
            ET.SubElement(n, "duration").text = str(d)
            ET.SubElement(n, "voice").text = "1"
    return score


def _total(m: ET.Element) -> int:
    return sum(int(n.findtext("duration")) for n in m.findall("note"))


def test_short_inner_measure_is_padded_with_invisible_rest():
    score = _part([[1], [1, 1, 1], [1, 1], [1, 1, 1], [2]])  # pickup, ok, short, ok, final
    assert pad_short_measures(score) == 1
    measures = score.findall("part/measure")
    assert [_total(m) for m in measures] == [1, 3, 3, 3, 2]
    rest = measures[2].findall("note")[-1]
    assert rest.get("print-object") == "no"
    assert rest.find("rest") is not None
    assert rest.findtext("voice") == "1"


def test_pickup_final_and_full_measures_are_untouched():
    score = _part([[1], [1, 1, 1], [3], [2]])
    assert pad_short_measures(score) == 0


def test_misread_time_signature_is_corrected_from_measure_contents():
    # Written 9/8 but every measure holds 6/8 worth (3 quarters, 6 eighths at divisions=2).
    score = _part([[6]] * 6, beats="9", beat_type="8", divisions=2)
    fixes = repair_time_signatures(score)
    assert [(f.old, f.new) for f in fixes] == [("9/8", "6/8")]
    assert score.find(".//time/beats").text == "6"


def test_time_signature_kept_when_measures_disagree():
    score = _part([[3], [3], [2], [1], [3], [3]], beats="3", beat_type="4")
    assert repair_time_signatures(score) == []


def test_voice_that_lost_a_shared_dot_gets_partners_duration():
    # 3/4, divisions=2. Voice 1: dotted quarter (3) + eighth + quarter = 6 (full).
    # Voice 2 shares the first notehead but was read as a plain quarter (2): 5, one eighth short.
    from shasheetreader.omr.rhythm_repair import repair_voice_rhythms

    m = ET.fromstring(
        """<measure number="2">
        <note><pitch><step>D</step><octave>4</octave></pitch><duration>3</duration>
          <voice>1</voice><type>quarter</type><dot/></note>
        <note><pitch><step>E</step><octave>4</octave></pitch><duration>1</duration>
          <voice>1</voice><type>eighth</type></note>
        <note><pitch><step>F</step><octave>4</octave></pitch><duration>2</duration>
          <voice>1</voice><type>quarter</type></note>
        <backup><duration>6</duration></backup>
        <note><pitch><step>D</step><octave>4</octave></pitch><duration>2</duration>
          <voice>2</voice><type>quarter</type></note>
        <note><pitch><step>C</step><octave>4</octave></pitch><duration>1</duration>
          <voice>2</voice><type>eighth</type></note>
        <note><pitch><step>B</step><octave>3</octave></pitch><duration>2</duration>
          <voice>2</voice><type>quarter</type></note>
        </measure>"""
    )
    score = _part([[6]], divisions=2)  # measure 1 carries divisions and the 3/4 time signature
    score.find("part").append(m)
    assert repair_voice_rhythms(score) == 1
    shared = m.findall("note")[3]
    assert shared.findtext("duration") == "3"
    assert shared.find("dot") is not None


def test_overfull_inner_measure_trims_last_note_to_the_bar_line():
    from shasheetreader.omr.measure_padding import trim_overfull_measures

    score = _part([[3], [2, 2], [3]])  # 3/4: middle measure runs one beat over
    assert trim_overfull_measures(score) == 1
    assert [_total(m) for m in score.findall("part/measure")] == [3, 3, 3]


def test_an_overfull_drum_measure_is_trimmed_but_not_counted():
    """Nobody sings a drum: trimming one says nothing about the sung notes."""
    from shasheetreader.omr.measure_padding import trim_overfull_measures

    score = _part([[3], [2, 2], [3]])
    last = score.findall("part/measure")[1].findall("note")[-1]
    last.remove(last.find("pitch"))
    last.insert(0, ET.Element("unpitched"))
    assert trim_overfull_measures(score) == 0
    assert [_total(m) for m in score.findall("part/measure")] == [3, 3, 3]


def test_missing_time_signature_is_inferred_from_measures():
    score = _part([[4]] * 6)
    attrs = score.find(".//attributes")
    attrs.remove(attrs.find("time"))
    fixes = repair_time_signatures(score)
    assert [(f.old, f.new) for f in fixes] == [("none", "4/4")]
    assert [el.tag for el in attrs] == ["divisions", "time"]


def test_short_first_measure_is_padded_when_another_part_fills_it():
    score = _part([[3], [3], [3]])
    full_first = _part([[1, 1, 1], [3], [3]]).find("part")
    full_first.set("id", "P2")
    score.append(full_first)
    short_first = _part([[1, 1], [3], [3]]).find("part")
    short_first.set("id", "P3")
    score.append(short_first)
    assert pad_short_measures(score) == 1
    assert _total(score.findall("part")[2].find("measure")) == 3


def test_first_measure_short_everywhere_is_a_pickup():
    score = _part([[1], [3], [3]])
    other = _part([[1], [3], [3]]).find("part")
    other.set("id", "P2")
    score.append(other)
    assert pad_short_measures(score) == 0


def test_measure_short_everywhere_before_a_repeat_is_left_alone():
    score = _part([[1], [3], [2], [1, 2], [3]])  # pickup, full, completes pickup :|, ...
    m3 = score.findall("part/measure")[2]
    bl = ET.SubElement(m3, "barline", location="right")
    ET.SubElement(bl, "repeat", direction="backward")
    assert pad_short_measures(score) == 0


def test_zero_divisions_are_rescaled_to_quarters():
    """Audiveris writes <divisions>0</divisions> when its shortest note is a half: half notes
    last 1 and wholes 2. A 4/4 bar of two halves becomes 2 + 2 quarters at 1 division."""
    score = ET.fromstring(
        "<score-partwise><part id='P1'><measure number='1'><attributes><divisions>0</divisions>"
        "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        "<note><pitch><step>B</step><octave>4</octave></pitch><duration>1</duration>"
        "<type>half</type></note>"
        "<note><pitch><step>G</step><octave>4</octave></pitch><duration>1</duration>"
        "<type>half</type></note>"
        "<backup><duration>2</duration></backup>"
        "<note><pitch><step>G</step><octave>3</octave></pitch><duration>2</duration>"
        "<type>whole</type></note></measure></part></score-partwise>"
    )
    assert repair_zero_divisions(score) == 1
    assert score.findtext(".//divisions") == "1"
    assert [d.text for d in score.iter("duration")] == ["2", "2", "4", "4"]


def test_pages_that_continue_a_piece_keep_its_time_signature():
    """A score prints its time signature once: pages read apart from the first start without
    one, and the repair would guess it and report a correction. The one in force is carried."""
    earlier = _part([[3], [3], [3]])
    assert last_time(earlier) == ("3", "4")

    def later():
        score = _part([[3], [3], [3], [3], [3]])
        for attrs in score.iter("attributes"):
            attrs.remove(attrs.find("time"))
        return score

    guessed = later()
    assert [f.old for f in repair_time_signatures(guessed)] == ["none"]
    carried = later()
    carry_time(carried, last_time(earlier))
    assert repair_time_signatures(carried) == []
    assert carried.findtext(".//time/beats") == "3"
