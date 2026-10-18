from xml.etree import ElementTree as ET

import pytest
from PIL import Image, ImageDraw

from shasheetreader.omr.audiveris_clefs import (
    ClefSighting,
    apply_octave_clefs,
    has_octave_eight,
    ink_depth_below,
    ink_mass_below,
    is_tenor_name,
    line_y_at,
    octave_staves,
)

IL = 16  # interline in px


def _page_with_clef(tail_below: float, eight: bool) -> tuple[Image.Image, int]:
    """White page with a staff and a vertical 'clef' stroke reaching tail_below interlines down."""
    img = Image.new("L", (200, 300), 255)
    d = ImageDraw.Draw(img)
    top = 60
    for i in range(5):
        d.line([(20, top + i * IL), (180, top + i * IL)], fill=0)
    bottom = top + 4 * IL
    d.line([(50, top - 2 * IL), (50, bottom + int(tail_below * IL))], fill=0, width=3)
    if eight:  # small separate mark just under the tail
        y = bottom + int(tail_below * IL) + 3
        d.ellipse([44, y, 56, y + IL], outline=0, width=2)
    return img, bottom


def test_plain_clef_tail_is_shallow():
    img, bottom = _page_with_clef(tail_below=1.5, eight=False)
    assert ink_depth_below(img, (40, 28, 20, 120), bottom, IL) < 2.0


def test_eight_under_clef_extends_ink_depth():
    img, bottom = _page_with_clef(tail_below=1.5, eight=True)
    assert ink_depth_below(img, (40, 28, 20, 120), bottom, IL) >= 2.0


def test_lyrics_far_below_are_not_counted():
    img, bottom = _page_with_clef(tail_below=1.5, eight=False)
    ImageDraw.Draw(img).rectangle([40, bottom + 3 * IL, 60, bottom + 3 * IL + 8], fill=0)
    assert ink_depth_below(img, (40, 28, 20, 120), bottom, IL) < 2.0


def test_mass_finds_the_eight_where_depth_is_blurred_away():
    """Scanning softens the "8"'s edges, so the ink trail stops short of the 2.0 threshold."""
    plain, bottom = _page_with_clef(tail_below=1.5, eight=False)
    octave, _ = _page_with_clef(tail_below=1.5, eight=True)
    clef = (40, 28, 20, 120)
    assert ink_mass_below(plain, clef, bottom, IL) == 0.0
    assert ink_mass_below(octave, clef, bottom, IL) > 0.02


def test_line_height_follows_a_skewed_staff():
    """A scanned staff line slopes; measuring from its lowest end starts below the clef."""
    line = [(100.0, 500.0), (1100.0, 534.0)]  # 0.7 degrees over a page, as a scan produces
    assert line_y_at(line, 100) == 500.0
    assert line_y_at(line, 600) == pytest.approx(517.0)
    assert line_y_at(line, 1100) == 534.0
    assert line_y_at(line, 50) == 500.0  # clamped outside the recorded span
    assert line_y_at(line, 2000) == 534.0
    assert line_y_at([(5.0, 42.0)], 999) == 42.0


def test_line_height_is_flat_for_a_typeset_staff():
    assert line_y_at([(396.0, 511.5), (3140.0, 511.5)], 1000) == 511.5


def test_borderline_depth_needs_ink_where_an_eight_would_be():
    assert has_octave_eight(depth=2.5, mass=0.0)  # deep ink is conclusive on its own
    assert has_octave_eight(depth=1.9, mass=0.05)  # blurred "8", confirmed by its ink
    assert not has_octave_eight(depth=1.9, mass=0.0)  # a long tail and nothing under it
    assert not has_octave_eight(depth=1.4, mass=0.9)  # ink below, but no "8" reaching up to it


@pytest.mark.parametrize("name", ["Tenor", "T.", "T1", "Tenor I, II", "Ten. 2", "Tenöre", "T"])
def test_tenor_names(name):
    assert is_tenor_name(name)


@pytest.mark.parametrize("name", ["Tenor Bass", "Soprano", "S.", "", None, "Voice", "Alto"])
def test_non_tenor_names(name):
    assert not is_tenor_name(name)


def _s(system, has_eight, part=0, staff=1):
    return ClefSighting(system, part, staff, has_eight)


def test_majority_vote_per_staff_across_systems():
    mapping = [[0, 1], [0, 1], [0, 1]]
    sightings = [_s(0, True), _s(1, True), _s(2, False), _s(0, False, part=1), _s(1, True, part=1)]
    assert octave_staves(sightings, mapping, {}) == {(0, 1)}


def test_tenor_label_decides_even_without_printed_eight():
    sightings = [_s(0, False), _s(1, False)]
    assert octave_staves(sightings, [[0], [0]], {0: "Tenor"}) == {(0, 1)}


def test_votes_follow_collation_mapping():
    # Physical part 1 on system 1 is canonical part 0.
    sightings = [_s(0, True, part=0), _s(1, True, part=1)]
    assert octave_staves(sightings, [[0, 1], [1, 0]], {}) == {(0, 1)}


def test_apply_lowers_only_target_staff_and_marks_clef():
    score = ET.fromstring(
        """<score-partwise><part id="P1"><measure number="1">
        <attributes><staves>2</staves>
          <clef number="1"><sign>G</sign><line>2</line></clef>
          <clef number="2"><sign>F</sign><line>4</line></clef></attributes>
        <note><pitch><step>C</step><octave>4</octave></pitch><staff>1</staff></note>
        <note><rest/><staff>1</staff></note>
        <note><pitch><step>C</step><octave>3</octave></pitch><staff>2</staff></note>
        </measure></part></score-partwise>"""
    )
    assert apply_octave_clefs(score, {(0, 1)}) == 1
    octaves = [o.text for o in score.iter("octave")]
    assert octaves == ["3", "3"]
    clefs = score.findall(".//clef")
    assert clefs[0].findtext("clef-octave-change") == "-1"
    assert clefs[1].find("clef-octave-change") is None
