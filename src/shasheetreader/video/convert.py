"""A score video as an image PDF, its pages enlarged to the size the OMR engine reads.

A video shows a whole page in 720 or 1080 rows, so staff lines are 3-6 pixels apart, where
Audiveris refuses anything under 11 and reads best at about 20 or more. Enlarging adds no
detail, but it is the only way to get the page read at all.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image, ImageFilter

from shasheetreader.omr.audiveris import (
    DEFAULT_CONSTANTS,
    MAX_SHEET_PIXELS,
    PDF_RESOLUTION,
    PIXEL_HEADROOM,
)
from shasheetreader.omr.base import OmrResult, OmrWarning, WarningKind
from shasheetreader.video import enlarger
from shasheetreader.video.frames import VideoError, VideoInfo, probe
from shasheetreader.video.pages import Page, find_pages

# Pixels between staff lines after enlarging: about what a 300 DPI scan has. Of 14, 20 and 28,
# 20 read Mutopia pieces made into videos best (eval/RESULTS.md, "Score videos").
TARGET_INTERLINE = 20.0
MAX_FACTOR = 8.0
SMALL_INTERLINE = 6.0  # under this, the user is told to expect mistakes
MODEL_UP_TO = 7.0  # staff lines closer than this go through the trained enlarger
# Its output is 25 times the page's pixels: a whole page from a 1080p frame is under a million.
MODEL_MAX_PIXELS = 2_500_000
# It draws notes far better than interpolation but garbles text, and part names decide who
# sings what. So it is used only around the staves, in interlines: above, below and at the
# sides; lyrics, titles and part names keep the interpolated page.
MUSIC_ABOVE, MUSIC_BELOW, MUSIC_SIDE = 2.5, 2.0, 0.5
DPI = int(DEFAULT_CONSTANTS[PDF_RESOLUTION])


@dataclass
class VideoPdf:
    pdf: Path
    info: VideoInfo
    pages: list[Page]
    factors: list[float]  # how much each page was enlarged
    blurred: list[tuple[float, float]] = field(default_factory=list)

    @property
    def interline(self) -> float:
        """Pixels between staff lines as the video shows them, the median over its pages."""
        return float(np.median([p.staves.interline for p in self.pages]))

    @property
    def warnings(self) -> list[str]:
        """Sentences for the user: what was found first, then what will read badly."""
        n = len(self.pages)
        out = [f"Read {n} page{'' if n == 1 else 's'} from a {self.info.height}p video."]
        if self.interline < SMALL_INTERLINE:
            out.append(
                f"The music in this video is small: its staff lines are {self.interline:.1f} "
                "pixels apart, against about 25 in a good scan. The pages were enlarged, but "
                "expect wrong notes and rhythms. A higher-resolution copy of the video reads "
                "better."
            )
        for start, end in _joined(self.blurred):
            out.append(
                f"The video blurs the music from {_clock(start)} to {_clock(end)}, "
                "so those pages could not be read."
            )
        return out

    def annotate(self, omr: OmrResult) -> None:
        """Make the engine's result say it came from this video: these warnings go first, and
        "page looks scanned" goes from every page, since every page of a video is an image."""
        omr.warnings = [w for w in omr.warnings if w.kind != WarningKind.SCANNED_PAGES]
        omr.warnings[:0] = [OmrWarning(WarningKind.VIDEO, text) for text in self.warnings]
        omr.scan_spacing = round(self.interline, 1)  # as the video shows it, before enlarging


def _joined(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Spans that touch or nearly do, as one."""
    out: list[tuple[float, float]] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1] + 1.0:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def _clock(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole // 60}:{whole % 60:02d}"


def enlarge(
    page: np.ndarray,
    interline: float,
    target: float = TARGET_INTERLINE,
    model: bool = True,
    boxes: tuple[tuple[int, int, int, int], ...] = (),
) -> np.ndarray:
    """The page enlarged so its staff lines are about `target` pixels apart, paper made white
    and print black, within the engine's pixel limit.

    Small music goes through the trained enlarger, when there is one, within the staff `boxes`
    (top line, bottom line, first and last column) or everywhere without them; `model=False`
    only interpolates."""
    h, w = page.shape
    factor = min(MAX_FACTOR, max(1.0, target / interline))
    factor = min(factor, (MAX_SHEET_PIXELS * PIXEL_HEADROOM / (w * h)) ** 0.5)
    size = (round(w * factor), round(h * factor))
    plain = _levels(page, size)
    small = interline < MODEL_UP_TO and w * h <= MODEL_MAX_PIXELS
    if not (model and factor > 1 and small and enlarger.available()):
        return _grey(plain)
    sharp = _levels(enlarger.enlarge5(page), size)
    if not boxes:
        return _grey(sharp)
    music = _music(boxes, page.shape, interline, size)
    return _grey(sharp * music + plain * (1 - music))


def _grey(image: np.ndarray) -> np.ndarray:
    return np.rint(image).astype(np.uint8)


def _levels(image: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """The image resized, with its darkest print stretched to black and its paper to white."""
    big = np.asarray(Image.fromarray(image).resize(size, Image.LANCZOS), dtype=np.float32)
    ink, paper = np.percentile(big, 0.5), np.percentile(big, 75)
    if paper - ink < 32:
        return big.clip(0, 255)
    return ((big - ink) * (255 / (paper - ink))).clip(0, 255)


def _music(
    boxes: tuple[tuple[int, int, int, int], ...],
    shape: tuple[int, int],
    interline: float,
    size: tuple[int, int],
) -> np.ndarray:
    """1 over the staves and the notes around them, 0 elsewhere, softened between, at `size`."""
    mask = np.zeros(shape, np.uint8)
    for top, bottom, left, right in boxes:
        y0, y1 = round(top - MUSIC_ABOVE * interline), round(bottom + MUSIC_BELOW * interline)
        x0, x1 = round(left - MUSIC_SIDE * interline), round(right + MUSIC_SIDE * interline)
        mask[max(0, y0) : y1 + 1, max(0, x0) : x1 + 1] = 255
    big = Image.fromarray(mask).resize(size, Image.BILINEAR)
    soft = big.filter(ImageFilter.GaussianBlur(interline * size[0] / shape[1] / 4))
    return np.asarray(soft, dtype=np.float32) / 255


def write_pdf(images: list[np.ndarray], pdf: Path) -> None:
    """One page per image, sized so the engine renders exactly one image pixel per pixel."""
    pdf.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        for image in images:
            h, w = image.shape
            pix = pymupdf.Pixmap(pymupdf.csGRAY, w, h, np.ascontiguousarray(image).tobytes(), 0)
            page = doc.new_page(width=w * 72 / DPI, height=h * 72 / DPI)
            page.insert_image(page.rect, pixmap=pix)
        doc.save(pdf, deflate=True)


def video_to_pdf(
    video: Path,
    pdf: Path,
    progress: Callable[[float, float], None] | None = None,
    target: float = TARGET_INTERLINE,
    model: bool = True,
    sharpening: Callable[[int, int], None] | None = None,
) -> VideoPdf:
    """Find the pages in a score video and write them to pdf, ready to read. `progress` hears
    the seconds of video watched, then `sharpening` the pages enlarged so far, of all."""
    info = probe(video)
    found = find_pages(video, progress)
    if not found.pages:
        if found.blurred:
            raise VideoError("The video blurs its music, so there is nothing sharp to read.")
        raise VideoError("No sheet music was found in this video.")
    images = []
    for done, page in enumerate(found.pages):
        if sharpening:
            sharpening(done, len(found.pages))
        staves = page.staves
        images.append(enlarge(page.image, staves.interline, target, model, staves.boxes))
    write_pdf(images, pdf)
    factors = [i.shape[0] / p.image.shape[0] for i, p in zip(images, found.pages, strict=True)]
    return VideoPdf(pdf, info, found.pages, factors, found.blurred)
