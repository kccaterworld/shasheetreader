"""Score videos: finding the pages a video shows, and reading them as a PDF."""

from pathlib import Path

import numpy as np
import pymupdf
import pytest
from PIL import Image, ImageFilter
from videos import frame, page_image, title_card, write_video

from shasheetreader.omr.base import OmrResult, OmrWarning, WarningKind
from shasheetreader.pipeline import convert_video
from shasheetreader.video import enlarger
from shasheetreader.video.convert import DPI, enlarge, video_to_pdf
from shasheetreader.video.frames import VideoError, gray_without_colour, is_video
from shasheetreader.video.pages import find_pages, find_staves, same_page, split_spread


def test_colour_is_paper_and_grey_stays():
    rgb = np.array([[[40, 110, 230], [110, 110, 110], [250, 248, 240]]], np.uint8)
    assert gray_without_colour(rgb).tolist() == [[255, 110, 247]]
    assert is_video(Path("a.MP4")) and not is_video(Path("a.pdf"))


def test_staves_are_found_with_their_spacing():
    staves = find_staves(page_image(1))
    assert (staves.count, staves.interline) == (6, 4.0)
    assert staves.boxes[:2] == ((20, 36, 10, 229), (70, 86, 10, 229))
    assert find_staves(page_image(1, interline=3)).interline == 3.0
    # Words and notes without staff lines are not music.
    text = np.full((340, 240), 255, np.uint8)
    for y in range(30, 300, 14):
        text[y : y + 6, 20:220:3] = 0
    assert find_staves(text).count == 0


def test_a_page_shown_again_is_kept_once_in_first_showing_order(tmp_path):
    a, b = page_image(1), page_image(2)
    sweep = [frame(b, playhead=x) for x in range(220, 420, 20)]
    video = write_video(tmp_path / "v.mp4", [
        (title_card(), 1.5), (frame(a), 2.0), (sweep, 2.0), (frame(a), 2.0), (frame(b), 1.5),
    ])  # fmt: skip
    found = find_pages(video)
    assert len(found.pages) == 2
    first, second = found.pages
    assert same_page(first.image, a) and same_page(second.image, b)
    assert not same_page(a, b)
    assert len(first.shown) == 2 and len(second.shown) == 2
    assert first.shown[0][0] < second.shown[0][0] < first.shown[1][0]
    # The moving playhead is gone from the page kept.
    assert (np.abs(second.image.astype(int) - b) > 60).mean() < 0.01
    assert not found.blurred


def test_a_spread_is_two_pages_and_a_wide_page_is_one(tmp_path):
    a, b = page_image(1), page_image(2)
    assert [p.shape[1] for p in split_spread(np.hstack([a, b]))] == [240, 240]
    # Two pages with background between them.
    gap = np.full((340, 30), 0, np.uint8)
    assert len(split_spread(np.hstack([a, gap, b]))) == 2
    # A landscape page: its staff lines cross the middle, and they are grey, not black.
    wide = page_image(3, staves=4, w=480, h=330)
    assert len(split_spread(wide)) == 1
    video = write_video(tmp_path / "v.mp4", [(frame(a, b, background=0), 2.0)])
    assert len(find_pages(video).pages) == 2


def test_out_of_focus_pages_are_noted_not_read(tmp_path):
    soft = np.asarray(Image.fromarray(page_image(1)).filter(ImageFilter.GaussianBlur(3)))
    video = write_video(tmp_path / "v.mp4", [(frame(page_image(2)), 2.0), (frame(soft), 3.0)])
    found = find_pages(video)
    assert len(found.pages) == 1
    assert len(found.blurred) == 1 and found.blurred[0][0] > 1.5
    only_soft = write_video(tmp_path / "soft.mp4", [(frame(soft), 2.0)])
    with pytest.raises(VideoError, match="blurs"):
        video_to_pdf(only_soft, tmp_path / "soft.pdf")


def test_pages_are_enlarged_and_placed_one_pixel_to_one(tmp_path):
    video = write_video(
        tmp_path / "v.mp4", [(frame(page_image(1)), 2.0), (frame(page_image(2)), 2.0)]
    )
    result = video_to_pdf(video, tmp_path / "out.pdf")
    assert len(result.pages) == 2 and result.interline == 4.0
    assert result.factors == [pytest.approx(5.0, abs=0.05)] * 2
    assert "Read 2 pages from a 360p video." in result.warnings
    assert any("staff lines are 4.0 pixels apart" in w for w in result.warnings)
    with pymupdf.open(result.pdf) as doc:
        assert doc.page_count == 2
        page = doc[0]
        (info,) = page.get_images()
        width, height = info[2], info[3]
        assert page.rect.width == pytest.approx(width * 72 / DPI)
        assert page.rect.height == pytest.approx(height * 72 / DPI)


def test_enlarging_whitens_paper_and_keeps_within_the_pixel_limit():
    grey = np.where(page_image(1) < 255, page_image(1), 230).astype(np.uint8)
    big = enlarge(grey, 4.0)
    assert big.shape == (340 * 5, 240 * 5)
    assert np.percentile(big, 75) == 255 and big.min() == 0
    huge = np.full((3000, 2000), 255, np.uint8)
    huge[::40] = 0
    assert enlarge(huge, 2.5).size <= 18_000_000


def test_a_file_that_is_not_a_video_says_so(tmp_path):
    fake = tmp_path / "score.mp4"
    fake.write_text("not a video")
    with pytest.raises(VideoError) as info:
        find_pages(fake)
    assert info.value.user_message == "This file is not a video that can be read."


SCORE = """<?xml version="1.0"?><score-partwise><part-list>
<score-part id="P1"><part-name>Soprano</part-name></score-part></part-list>
<part id="P1"><measure number="1"><attributes><divisions>1</divisions><time><beats>4</beats>
<beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes>
<note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration></note>
</measure></part></score-partwise>"""


class PdfReader:
    """Stands in for the OMR engine: keeps the PDF it was given and says it looks scanned."""

    def recognize(self, pdf, workdir):
        self.pdf = pdf
        workdir.mkdir(parents=True, exist_ok=True)
        out = workdir / "score.corrected.musicxml"
        out.write_text(SCORE)
        warnings = [OmrWarning(WarningKind.SCANNED_PAGES, "page looks scanned", page=1)]
        return OmrResult(out, [], workdir / "log", 1, 1.0, warnings)


def test_a_video_is_read_as_the_pdf_of_its_pages(tmp_path):
    video = write_video(tmp_path / "Ave verum.mp4", [(frame(page_image(1)), 2.0)])
    reader = PdfReader()
    result = convert_video(video, tmp_path / "work", reader)
    assert reader.pdf == tmp_path / "work/video/Ave verum.pdf"
    assert result.warnings[0] == "video: Read 1 page from a 360p video."
    assert not any("scanned" in w for w in result.warnings)
    assert result.score.title == "Ave verum"
    assert [e.voice.name for e in result.exports] == ["Soprano"]


@pytest.mark.skipif(not enlarger.available(), reason="no trained enlarger")
def test_the_trained_enlarger_gives_sharper_print_than_interpolation():
    small = np.asarray(Image.fromarray(page_image(4)).filter(ImageFilter.GaussianBlur(0.6)))
    plain, trained = enlarge(small, 4.0, model=False), enlarge(small, 4.0)
    assert trained.shape == plain.shape == (340 * 5, 240 * 5)

    def grey(img):  # neither paper nor print: the blur around every mark
        return ((img > 40) & (img < 215)).mean()

    assert grey(trained) < 0.6 * grey(plain)


@pytest.mark.skipif(not enlarger.available(), reason="no trained enlarger")
def test_the_trained_enlarger_draws_only_the_staves_and_leaves_text_interpolated():
    small = page_image(5, staves=3)  # staves at rows 20, 120 and 220, four pixels apart
    small[64:72, 30:200:4] = 40  # a line of words halfway between the first two
    staves = find_staves(small)
    blend = enlarge(small, 4.0, boxes=staves.boxes)
    plain, trained = enlarge(small, 4.0, model=False), enlarge(small, 4.0)
    assert (blend[300:400] == plain[300:400]).all()  # the words, x5
    assert (blend[600:620, 100:1100] == trained[600:620, 100:1100]).all()  # the second staff
