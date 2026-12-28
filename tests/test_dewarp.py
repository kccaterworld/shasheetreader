"""Straightening warped scans: staves are traced, bent pages straightened, straight ones kept."""

from pathlib import Path

import numpy as np
import pymupdf
import pytest

from shasheetreader.omr.audiveris import (
    ENLARGE_TO,
    MAX_SHEET_PIXELS,
    PIXEL_HEADROOM,
    prepare_pages,
    scan_pixels,
)
from shasheetreader.omr.dewarp import (
    ink_mask,
    line_spacings,
    render_gray,
    straighten_page,
    trace_staves,
    warp_of,
)
from shasheetreader.omr.scan_spacing import page_spacing

W, H = 1600, 2200
TOPS = [150, 470, 790, 1110, 1430, 1750]  # top lines at the page centre


def bent(x: np.ndarray, top: float) -> np.ndarray:
    """A book-scan bend: the page curls up at both sides, most near the top, and tilts
    differently down the page."""
    u = (x - W / 2) / (W / 2)
    return 34 * u**2 * (1 - top / H) + np.tan(np.radians(1.2 - top / H)) * (x - W / 2)


def tilted(x: np.ndarray, top: float) -> np.ndarray:
    return np.tan(np.radians(0.8)) * (x - W / 2)


def flat(x: np.ndarray, top: float) -> np.ndarray:
    return np.zeros_like(x)


def page(shape=flat, interlines=(20.0,) * 6, seed=0, bars=False) -> np.ndarray:
    """A grey scan of six staves drawn along shape, with note heads, stems and some text, and
    with bars: a bar joining the staves at the left and barlines through each staff."""
    rng = np.random.default_rng(seed)
    img = np.full((H, W), 235, np.uint8)  # paper is never quite white
    x = np.arange(80, W - 80)
    for top, il in zip(TOPS, interlines, strict=True):
        dy = shape(x.astype(float), top)
        for i in range(5):
            y = np.round(top + i * il + dy).astype(int)
            for t in range(3):
                img[y + t - 1, x] = 30
        for hx in rng.integers(120, W - 140, 24):  # note heads with stems on random steps
            step = rng.integers(-2, 11)
            cy = int(round(top + step * il / 2 + shape(np.array([float(hx)]), top)[0]))
            img[cy - 7 : cy + 7, hx : hx + 22] = 30
            img[cy - int(3.5 * il) : cy, hx + 20 : hx + 22] = 30
        for tx in range(120, W - 200, 60):  # a line of lyrics under the staff
            ty = int(top + 6 * il + shape(np.array([float(tx)]), top)[0])
            img[ty : ty + 14, tx : tx + 30] = 60
    if bars:
        img[TOPS[0] : int(TOPS[-1] + 4 * interlines[-1]) + 1, BAR : BAR + 4] = 30
        for top, il in zip(TOPS, interlines, strict=True):
            for bx in (420, 820, 1220, W - 84):
                img[top : int(top + 4 * il) + 1, bx : bx + 3] = 30
    return img


BAR = 76  # the system bar's left edge, just left of the staves


def slanted(img: np.ndarray, left_deg: float, right_deg: float) -> np.ndarray:
    """img as photographed at an angle: vertical strokes lean left_deg at the left edge,
    right_deg at the right, about the page's middle row. Staff lines stay where they are."""
    h, w = img.shape
    cols = np.arange(w, dtype=float)
    lean = np.tan(np.radians(left_deg + (right_deg - left_deg) * cols / (w - 1)))
    out = np.empty_like(img)
    for y in range(h):
        out[y] = np.interp(cols - lean * (y - h / 2), cols, img[y].astype(float), 235, 235)
    return out


def bar_x(img: np.ndarray, row: int) -> float:
    """Middle of the system bar (the leftmost dark run) in a row between staff lines."""
    dark = np.flatnonzero(img[row] < 128)
    run = dark[: np.argmax(np.diff(np.append(dark, dark[-1] + 2)) > 1) + 1]
    return float(run.mean())


def test_line_spacings_finds_both_staff_sizes():
    thickness, interlines = line_spacings(ink_mask(page(interlines=(20, 20, 20, 20, 16, 16))))
    assert thickness == 3
    assert interlines[0] == pytest.approx(20, abs=1)
    assert any(abs(il - 16) <= 1 for il in interlines[1:])


def test_staves_are_traced_along_their_bend():
    staves, interline = trace_staves(ink_mask(page(bent)))
    assert interline == pytest.approx(20, abs=1)
    assert len(staves) == len(TOPS)
    for staff, top in zip(staves, TOPS, strict=True):
        xs = staff.xs[(staff.xs > 120) & (staff.xs < W - 120)]
        truth = top + bent(xs, top)
        assert np.abs(staff.at(xs) - truth).max() < 2.0  # under a tenth of an interline


def test_a_bent_page_is_straightened_keeping_its_rotation():
    """Staves come out straight and parallel. The page's overall tilt stays for Audiveris to
    rotate away: levelling it by shifting columns would leave barlines leaning."""
    img = page(bent)
    straight, report = straighten_page(img)
    assert report.warp_il > 0.5 and report.passes >= 1
    assert report.warp_after < 0.1
    staves, _ = trace_staves(ink_mask(straight))
    assert len(staves) == len(TOPS)
    slopes = []
    for staff in staves:
        xs = staff.xs[(staff.xs > 120) & (staff.xs < W - 120)]
        fit = np.polyfit(xs, staff.at(xs), 1)
        assert np.abs(np.polyval(fit, xs) - staff.at(xs)).max() < 1.5  # straight
        slopes.append(fit[0])
    assert np.ptp(slopes) < 0.001  # parallel: within 0.06 degrees
    assert 0.3 < np.degrees(np.arctan(np.mean(slopes))) < 1.2  # still tilted as a whole
    assert warp_of(staves, W) < 0.1


@pytest.mark.parametrize("shape", [flat, tilted], ids=["straight", "rotated"])
def test_straight_and_rotated_pages_are_left_alone(shape):
    """Audiveris corrects one rotation itself; resampling those pages would only blur them."""
    img = page(shape)
    out, report = straighten_page(img)
    assert out is img
    assert report.passes == 0 and report.warp_il < 0.1
    assert report.staves == len(TOPS)


def test_a_page_without_staves_is_left_alone():
    img = np.full((H, W), 240, np.uint8)
    out, report = straighten_page(img)
    assert out is img and report.staves == 0


def _pdf_with(images: list[np.ndarray | None], path: Path, dpi: int = 200) -> Path:
    """A PDF with one page per entry: an image placed at dpi, or None for vector notation."""
    doc = pymupdf.open()
    for img in images:
        if img is None:
            p = doc.new_page()
            for i in range(30):
                p.draw_line((50, 100 + i * 5), (500, 100 + i * 5))
            continue
        h, w = img.shape
        p = doc.new_page(width=w * 72 / dpi, height=h * 72 / dpi)
        p.insert_image(p.rect, pixmap=pymupdf.Pixmap(pymupdf.csGRAY, w, h, img.tobytes(), 0))
    doc.save(path)
    return path


def test_prepare_pages_replaces_only_bent_scans(tmp_path):
    pdf = _pdf_with([page(bent), page(flat), None], tmp_path / "score.pdf")
    dest = tmp_path / "out" / "score.pdf"
    dest.parent.mkdir()
    done = prepare_pages(pdf, dest, 200, scanned=[1, 2])
    assert done.straightened == [1] and done.shrunk == []
    with pymupdf.open(pdf) as src, pymupdf.open(dest) as out:
        assert out.page_count == 3
        for a, b in zip(src, out, strict=True):
            assert (round(a.rect.width), round(a.rect.height)) == (
                round(b.rect.width),
                round(b.rect.height),
            )
        [info] = out[0].get_image_info()
        assert (info["width"], info["height"]) == (W, H)  # one pixel per pixel at 200 DPI
        assert len(out[2].get_drawings()) == 30  # vector page copied as it was


def test_prepare_pages_enlarges_scans_whose_staff_lines_are_too_close(tmp_path):
    """The engine misreads staff lines under 10 pixels apart; enlarged, it reads them far better."""
    pdf = _pdf_with([page(interlines=(8.0,) * 6), page()], tmp_path / "score.pdf")
    dest = tmp_path / "out.pdf"
    done = prepare_pages(pdf, dest, 200, scanned=[1, 2])
    assert done.enlarged == [1] and done.straightened == []
    factor = min(ENLARGE_TO / 8, (MAX_SHEET_PIXELS * PIXEL_HEADROOM / (W * H)) ** 0.5)
    with pymupdf.open(dest) as out:
        [info] = out[0].get_image_info()
        assert (info["width"], info["height"]) == (round(W * factor), round(H * factor))
        assert info["width"] * info["height"] <= MAX_SHEET_PIXELS
        assert page_spacing(render_gray(out[0], 200 / 72)) == pytest.approx(8 * factor, rel=0.05)
        [info] = out[1].get_image_info()
        assert (info["width"], info["height"]) == (W, H)  # 20 pixels apart already: left alone


def test_a_scan_is_enlarged_from_its_own_pixels_not_a_rendering_of_them(tmp_path):
    """Rendering resamples by a fraction of a pixel and smears the strokes enlarging must keep."""
    img = page(interlines=(8.0,) * 6)
    pdf = _pdf_with([img], tmp_path / "score.pdf", dpi=150)
    with pymupdf.open(pdf) as doc:
        assert np.array_equal(scan_pixels(doc[0]), img)
    # An image on part of a page is rendered, at its own resolution.
    doc = pymupdf.open()
    p = doc.new_page(width=W * 72 / 150 + 200, height=H * 72 / 150 + 200)
    rect = pymupdf.Rect(100, 100, 100 + W * 72 / 150, 100 + H * 72 / 150)
    p.insert_image(rect, pixmap=pymupdf.Pixmap(pymupdf.csGRAY, W, H, img.tobytes(), 0))
    rendered = scan_pixels(p)
    assert rendered.shape[1] == pytest.approx(W + 2 * 100 * 150 / 72, abs=3)


def test_prepare_pages_writes_nothing_when_nothing_changes(tmp_path):
    pdf = _pdf_with([page(tilted), None], tmp_path / "score.pdf")
    dest = tmp_path / "out.pdf"
    done = prepare_pages(pdf, dest, 200, scanned=[1])
    assert not done and not dest.exists()


def test_a_slanted_page_is_squared_up():
    """Audiveris splits a system whose joining bar leans a few degrees into single staves."""
    img = slanted(page(bars=True), 4.0, 1.5)
    top, bottom = TOPS[0] + 30, TOPS[-1] + 50  # rows inside the first and last staff
    assert abs(bar_x(img, top) - bar_x(img, bottom)) > 80  # leaning as photographed
    out, report = straighten_page(img)
    assert report.squared and report.passes == 0  # level staves: only the slant is undone
    assert report.lean_deg == pytest.approx(4.0, abs=0.75)
    assert abs(bar_x(out, top) - bar_x(out, bottom)) < 7  # square now, within 0.25 degrees
    staves, _ = trace_staves(ink_mask(out))
    assert len(staves) == len(TOPS) and warp_of(staves, out.shape[1]) < 0.1


def test_a_slant_near_the_edge_widens_the_page_rather_than_cut_the_music():
    """A photo cropped tight: squared up, the lowest staff's start would land off the page."""
    img = slanted(np.roll(page(bars=True), -36, axis=1), 4.0, 1.5)
    out, report = straighten_page(img)
    assert report.squared and out.shape[1] > W
    bottom = TOPS[-1] + 50
    assert bar_x(out, bottom) >= 2 and out.shape[1] - W < 0.08 * W


def test_a_slight_slant_is_left_alone():
    img = slanted(page(bars=True), 0.8, 0.5)
    out, report = straighten_page(img)
    assert out is img and not report.changed
