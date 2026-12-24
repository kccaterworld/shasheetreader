"""Staff labels from a typeset PDF's text (omr/printed_labels.py)."""

import pymupdf

from shasheetreader.omr.printed_labels import PrintedText, Span, Word, staff_labels

IL = 20.0
# Two one-staff parts and a piano of two staves, their staves starting at x = 200.
SPANS = [Span(200, 100, 180), Span(200, 300, 380), Span(200, 500, 780)]


def _word(x0, y_middle, text, width=60, height=16):
    return Word(x0, y_middle - height / 2, x0 + width, y_middle + height / 2, text)


def test_labels_are_the_words_left_of_each_part():
    words = [
        _word(40, 140, "Soprano"), _word(110, 140, "1"),  # one line: "Soprano 1"
        _word(60, 330, "Soprano"), _word(70, 350, "Alto"),  # two lines on one staff
        _word(80, 640, "Piano"),  # centred on a grand staff
    ]  # fmt: skip
    assert staff_labels(words, SPANS, IL) == ["Soprano 1", "Soprano Alto", "Piano"]


def test_music_and_numbers_are_not_labels():
    words = [
        _word(150, 80, "12", width=20),  # a measure number over the system: a line of its own
        _word(205, 140, "cresc."),  # starts inside the staff: an expression, not a label
        _word(40, 340, "Alto"),
    ]
    assert staff_labels(words, SPANS, IL) == [None, "Alto", None]


def test_a_word_between_two_parts_goes_to_the_nearer():
    close = [Span(200, 100, 180), Span(200, 220, 300)]  # both reach the gap between them
    assert staff_labels([_word(40, 198, "Tenor")], close, IL) == ["Tenor", None]
    far = [_word(40, 240, "Tenor")]  # level with neither, beyond the reach of both
    assert staff_labels(far, SPANS[:2], IL) == [None, None]


def test_words_come_in_the_pages_coordinates_as_shown(tmp_path):
    """A page stored on its side and turned by /Rotate is read by Audiveris as shown."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    for i in range(30):  # vector notation, so the page is not taken for a scan
        page.draw_line((100, 100 + 4 * i), (500, 100 + 4 * i))
    page.insert_text((50, 120), "S.", fontsize=12)
    page.insert_text((50, 300), "Soprano", fontsize=12)
    flat = tmp_path / "flat.pdf"
    doc.save(flat)
    page.set_rotation(90)  # shown 800 wide and 600 high, turned clockwise
    turned = tmp_path / "turned.pdf"
    doc.save(turned)

    with PrintedText() as text:
        upright = text.words(str(flat), "1", 600)
        shown = text.words(str(turned), "1", 1600)  # a sheet of 2 pixels a point
    assert [w.text for w in upright] == ["S.", "Soprano"]
    assert 50 <= upright[0].x0 < 55 and 105 < upright[0].middle < 120
    # Shown, the stored line runs down the page: "Soprano" is margin text now, and "S." sits
    # near the right edge, 50 points down.
    [label] = shown
    assert label.text == "S."
    assert 2 * 670 < label.x0 < 2 * 700 and 2 * 50 <= label.y0 < 2 * 55


def test_scans_and_missing_files_have_no_words(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 60, 80), False)
    pix.clear_with(255)
    page.insert_image(page.rect, pixmap=pix)
    page.insert_text((50, 120), "Soprano", fontsize=12)  # someone's OCR layer
    scan = tmp_path / "scan.pdf"
    doc.save(scan)
    with PrintedText() as text:
        assert text.words(str(scan), "1", 600) == []
        assert text.words(str(tmp_path / "gone.pdf"), "1", 600) == []
        assert text.words(str(scan), "2", 600) == []
