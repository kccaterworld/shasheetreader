from xml.etree import ElementTree as ET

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
