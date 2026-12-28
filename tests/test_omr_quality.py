"""A score's quality rating (omr/quality.py) and the staff spacing of scans it rests on."""

from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image

from shasheetreader.omr.base import OmrResult, OmrWarning, WarningKind
from shasheetreader.omr.quality import rate
from shasheetreader.omr.scan_spacing import page_spacing, scan_spacing


def _read(pages=4, scanned=(), failed=(), video=False, spacing=None) -> OmrResult:
    warnings = [OmrWarning(WarningKind.SCANNED_PAGES, "scanned", page=p) for p in scanned]
    warnings += [OmrWarning(WarningKind.PAGE_FAILED, "failed", page=p) for p in failed]
    if video:
        warnings.append(OmrWarning(WarningKind.VIDEO, "Read 4 pages from a 720p video."))
    return OmrResult(Path("x.musicxml"), [], Path("x.log"), pages, 1.0, warnings, spacing)


def test_a_digital_score_was_not_read_from_a_picture():
    assert rate(None).grade == "digital"


def test_a_typeset_pdf_is_good_and_says_to_check_the_words():
    quality = rate(_read(scanned=[1]))  # a scanned cover among typeset pages
    assert quality.grade == "good"
    assert "check the words" in quality.note


def test_a_scan_is_rated_by_how_far_apart_its_staff_lines_are():
    assert rate(_read(scanned=[1, 2, 3, 4], spacing=21.0)).grade == "fair"
    assert rate(_read(scanned=[1, 2, 3, 4])).grade == "fair"  # spacing not measured
    poor = rate(_read(scanned=[1, 2, 3, 4], spacing=9.0))
    assert poor.grade == "poor"
    assert "staff lines 9 pixels apart" in poor.note
    assert rate(_read(scanned=[1, 2, 3, 4], spacing=10.2)).grade == "fair"
    assert rate(_read(scanned=[1, 2, 3, 4], spacing=9.6)).grade == "fair"  # "10 pixels apart"
    assert rate(_read(scanned=[1, 2, 3, 4], spacing=9.4)).grade == "poor"  # "9 pixels apart"


def test_a_video_reads_poorly():
    assert rate(_read(video=True, spacing=4.0)).grade == "poor"


def test_pages_not_read_lower_the_grade_and_are_counted():
    one = rate(_read(failed=[2]))
    assert one.grade == "fair"
    assert one.note.endswith("1 page could not be read, so its music is missing.")
    two = rate(_read(scanned=[1, 2, 3, 4], spacing=9.0, failed=[2, 3]))
    assert two.grade == "poor"
    assert "2 pages could not be read, so their music is missing." in two.note


def _staves(spacing: int, size=(1400, 1000), tilt_px=0, seed=1) -> np.ndarray:
    """A page of staves `spacing` pixels apart, some notes and text, tilted and grainy."""
    rng = np.random.default_rng(seed)
    h, w = size
    page = np.full(size, 245, np.float32)
    top = 80
    while top + 4 * spacing < h - 80:
        for line in range(5):
            for x in range(60, w - 60):
                y = top + line * spacing + round(tilt_px * x / w)
                page[y : y + max(1, spacing // 8), x] = 20
        for x in rng.integers(80, w - 80, 25):  # noteheads
            y = top + int(rng.integers(0, 4 * spacing))
            page[y : y + spacing, x : x + int(spacing * 1.3)] = 30
        top += 10 * spacing
    page += rng.normal(0, 8, size)
    return page.clip(0, 255).astype(np.uint8)


def test_staff_spacing_is_measured_on_crooked_grainy_scans():
    for spacing in (8, 11, 16, 22):
        assert abs(page_spacing(_staves(spacing, tilt_px=12)) - spacing) < 0.6


def test_a_page_without_staves_has_no_spacing():
    rng = np.random.default_rng(3)
    blank = np.full((1400, 1000), 245, np.uint8)
    assert page_spacing(blank) is None
    assert page_spacing((rng.random((1400, 1000)) * 255).astype(np.uint8)) is None


def test_a_scanned_pdf_gives_the_median_over_its_pages(tmp_path):
    pdf = tmp_path / "scan.pdf"
    with pymupdf.open() as doc:
        for spacing in (10, 10, 11):
            image = Image.fromarray(_staves(spacing))
            data = tmp_path / f"{spacing}.png"
            image.save(data)
            page = doc.new_page(width=500, height=700)
            page.insert_image(page.rect, filename=str(data))
        doc.save(pdf)
    assert abs(scan_spacing(pdf, [1, 2, 3]) - 10) < 0.6
    assert scan_spacing(pdf, []) is None
