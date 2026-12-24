"""Telling a system Audiveris split in two from two systems, by the line joining their staves."""

import numpy as np

from shasheetreader.omr.system_joins import joined_at_left

IL = 20  # interline, pixels
LEFT = 100  # where the staves start


def page(staff_tops, height=1000, width=1200):
    dark = np.zeros((height, width), dtype=bool)
    for top in staff_tops:
        for k in range(5):
            dark[top + k * IL : top + k * IL + 2, LEFT:1100] = True
    return dark


def stroke(dark, top, bottom, x, width=3, lean_deg=0.0):
    for y in range(top, bottom):
        at = int(round(x + (bottom - y) * np.tan(np.radians(lean_deg))))
        dark[y, at : at + width] = True


def gap(dark, upper_top, lower_top, x=LEFT):
    return joined_at_left(dark, IL, x, upper_top + 4 * IL, lower_top)


def test_a_barline_through_the_gap_joins_two_staves():
    dark = page([100, 260, 500])
    stroke(dark, 100, 340, LEFT)  # the system's barline, over the first two staves only
    stroke(dark, 95, 345, LEFT - 25, width=8)  # and its bracket
    assert gap(dark, 100, 260)
    assert not gap(dark, 260, 500)


def test_a_leaning_barline_still_joins():
    dark = page([100, 260])
    stroke(dark, 100, 340, LEFT, lean_deg=4)
    assert gap(dark, 100, 260)


def test_a_line_that_stops_short_does_not_join():
    dark = page([100, 300])
    stroke(dark, 100, 240, LEFT)  # runs on past the staff, as past unseen percussion lines
    assert not gap(dark, 100, 300)


def test_the_shadow_of_a_page_edge_does_not_join():
    dark = page([100, 260])
    dark[:, LEFT - 50 : LEFT - 5] = True
    assert not gap(dark, 100, 260)


def test_staff_lines_crossing_the_gap_are_not_a_stroke():
    """Where Audiveris lost the left end of a bent staff, its lines dip into the gap."""
    dark = page([100, 260])
    for k in range(4):
        dark[200 + k * 12 : 202 + k * 12, LEFT - 40 : LEFT + 40] = True
    assert not gap(dark, 100, 260)
