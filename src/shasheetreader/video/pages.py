"""The pages a score video shows: its still views, the paper in each, and every page once.

A score video holds a page (or a two-page spread) still while the music it shows is sung, then
turns. Each still stretch is one view: the median of its frames, which leaves out anything that
moves over the page, like a playhead. The paper is cut out of the view, a spread is split at its
gutter, views without staves (title cards, logos, the end screen) are dropped, and a page the
video shows again, at a repeat or a D.S., is kept only the first time: the printed repeat signs
already say to sing it twice.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

from shasheetreader.video.frames import SAMPLE_EVERY_S, Sample, probe, samples

# A view ends when more than CUT of a small copy's pixels change by more than DIFF grey levels,
# from the previous sample or from the view's first. A page turn changes 1-40% of them, even
# between pages laid out alike; compression noise and a moving playhead stay under 0.4%.
CUT = 0.004
DIFF = 48
SMALL_WIDTH = 640
MIN_VIEW_S = 1.0  # shorter stretches are fades, slides and animations
MAX_KEPT = 9  # frames a view keeps for its median

PAPER = 200  # brighter than this is paper
INK = 100  # darker than this is print; a grey watermark lies between the two
# Share of print that may differ between two showings of one page. In the six real videos,
# showings of one page differ by 0.1% at most and different pages by 17% or more, even pages
# laid out alike under the same watermark.
SAME_PAGE = 0.05
SIGNATURE_INK = 120


@dataclass
class View:
    start: float
    end: float
    image: np.ndarray  # uint8, the median of the view's frames


@dataclass(frozen=True)
class Staves:
    count: int
    interline: float  # pixels from one staff line to the next; 0 without staves
    # Each staff's (top line row, bottom line row, first column, last column), top down.
    boxes: tuple[tuple[int, int, int, int], ...] = ()


@dataclass
class Page:
    image: np.ndarray  # uint8 grey levels, the page as the video shows it
    staves: Staves
    shown: list[tuple[float, float]] = field(default_factory=list)  # (start, end) seconds


def _small(gray: np.ndarray) -> np.ndarray:
    """A copy about SMALL_WIDTH wide, each pixel the mean of a block."""
    k = max(1, gray.shape[1] // SMALL_WIDTH)
    h, w = gray.shape[0] // k * k, gray.shape[1] // k * k
    blocks = gray[:h, :w].reshape(h // k, k, w // k, k)
    return blocks.mean(axis=(1, 3)).astype(np.int16)


def _changed(a: np.ndarray, b: np.ndarray) -> float:
    return float((np.abs(a - b) > DIFF).mean())


class _Run:
    """The samples of one still stretch, a bounded spread of them kept for the median."""

    def __init__(self, sample: Sample, small: np.ndarray) -> None:
        self.start = self.last = sample.time
        self.first = self.prev = small
        self.kept = [sample.gray]
        self.seen = 1
        self.stride = 1

    def add(self, sample: Sample, small: np.ndarray) -> None:
        self.last, self.prev = sample.time, small
        if self.seen % self.stride == 0:
            self.kept.append(sample.gray)
            if len(self.kept) > MAX_KEPT:
                self.kept, self.stride = self.kept[::2], self.stride * 2
        self.seen += 1

    def view(self, every: float) -> View | None:
        end = self.last + every
        if end - self.start < MIN_VIEW_S:
            return None
        # The first frame can still carry the end of a fade in.
        frames = self.kept[1:] if len(self.kept) >= 3 else self.kept
        image = frames[0] if len(frames) == 1 else np.median(np.stack(frames), axis=0)
        return View(self.start, end, image.astype(np.uint8))


def views(stream: Iterable[Sample], every: float = SAMPLE_EVERY_S) -> Iterator[View]:
    """The still stretches of a stream of samples, in order."""
    run: _Run | None = None
    for sample in stream:
        small = _small(sample.gray)
        if run is not None and max(_changed(small, run.prev), _changed(small, run.first)) <= CUT:
            run.add(sample, small)
            continue
        if run is not None and (view := run.view(every)):
            yield view
        run = _Run(sample, small)
    if run is not None and (view := run.view(every)):
        yield view


def paper_box(image: np.ndarray) -> tuple[int, int, int, int] | None:
    """(left, top, right, bottom) of the paper in a view, or None when there is none."""
    bright = image > PAPER
    rows, cols = bright.mean(axis=1), bright.mean(axis=0)
    if rows.max() < 0.2:
        return None
    ys = np.flatnonzero(rows > rows.max() / 2)
    xs = np.flatnonzero(cols > cols.max() / 2)
    return int(xs[0]), int(ys[0]), int(xs[-1]) + 1, int(ys[-1]) + 1


def split_spread(paper: np.ndarray) -> list[np.ndarray]:
    """Two pages side by side become two pages; anything else stays whole.

    The two pages of a spread are the same size, so the gutter is at the middle: a column with
    no print on it, or only the background between two pages. A single wide page, like a
    landscape one, has its staff lines running across the middle instead. A page with nothing
    on the far side of the gutter (a blank or a cover) still splits there, and is dropped later
    for having no staves.
    """
    h, w = paper.shape
    if w < 1.1 * h:
        return [paper]
    mid, reach = w // 2, max(2, w * 3 // 100)
    middle = paper[:, mid - reach : mid + reach + 1]
    on_paper = middle[:, (middle > PAPER).mean(axis=0) >= 0.05]  # not the gap between pages
    if on_paper.size and ((on_paper < PAPER).mean(axis=1) > 0.9).sum() >= 3:
        return [paper]
    # Staff lines this small are grey, lighter than INK, so any mark darker than paper counts.
    empty = ((paper < PAPER).mean(axis=0) < 0.01) | ((paper > PAPER).mean(axis=0) < 0.05)
    gutter = [x for x in range(mid - reach, mid + reach + 1) if empty[x]]
    if not gutter:
        return [paper]
    cut = min(gutter, key=lambda x: abs(x - mid))
    return [_trim(paper[:, :cut]), _trim(paper[:, cut:])]


def _trim(page: np.ndarray) -> np.ndarray:
    """The page without background beside it."""
    box = paper_box(page)
    if box is None:
        return page
    left, top, right, bottom = box
    return page[top:bottom, left:right]


def blurred(paper: np.ndarray) -> bool:
    """Whether print is there but out of focus, as on preview videos that blur later pages.

    Sharp print has steep edges, paper to ink within a pixel or two, while blur only leaves
    gentle slopes. A blank page has neither and is not blurred.
    """
    if (paper < 230).mean() < 0.02:
        return False
    steps = np.abs(np.diff(paper.astype(np.int16), axis=1))
    return (steps > 80).sum() < 0.1 * max(1, (steps > 20).sum())


def find_staves(page: np.ndarray) -> Staves:
    """Staves on a page, from rows of print running across most of it.

    A staff line darkens nearly every column of its row, while text, notes and a watermark darken
    a few. Five such rows evenly spaced make a staff.
    """
    h, w = page.shape
    if h < 20 or w < 20:
        return Staves(0, 0.0)
    band = page[:, w // 5 : w - w // 5].astype(np.int16)
    paper = np.percentile(band, 90)
    cover = (band < paper - 40).mean(axis=1)
    lines = []
    for r in range(2, h - 2):
        here = cover[r]
        if here >= 0.45 and here >= cover[r - 1] and here > cover[r + 1]:
            if here - cover[r - 2 : r + 3].min() > 0.2:
                lines.append(r)
    staves = []
    i = 0
    while i + 4 < len(lines):
        group = lines[i : i + 5]
        gaps = np.diff(group)
        if gaps.min() >= 2 and gaps.max() <= 1.35 * gaps.min() + 1 and gaps.max() < h / 20:
            staves.append(group)
            i += 5
        else:
            i += 1
    if not staves:
        return Staves(0, 0.0)
    interline = float(np.median([(g[-1] - g[0]) / 4 for g in staves]))
    dark = page.astype(np.int16) < paper - 40
    boxes = tuple((g[0], g[-1], *_extent(dark[g], interline)) for g in staves)
    return Staves(len(staves), interline, boxes)


def _extent(lines: np.ndarray, interline: float) -> tuple[int, int]:
    """First and last column of a staff, from its five line rows: the longest stretch where most
    of them are dark, across gaps of up to two interlines that the video's blur leaves."""
    columns = np.flatnonzero(lines.sum(axis=0) >= 3)
    if not len(columns):
        return 0, lines.shape[1] - 1
    breaks = np.flatnonzero(np.diff(columns) > 2 * interline + 1)
    starts = np.concatenate(([0], breaks + 1))
    ends = np.concatenate((breaks, [len(columns) - 1]))
    best = int(np.argmax(columns[ends] - columns[starts]))
    return int(columns[starts[best]]), int(columns[ends[best]])


def _signature(page: np.ndarray, width: int = 240) -> np.ndarray:
    """The print that tells pages apart: dark print but staff lines and other long rules, which
    pages laid out alike share, and a grey watermark, which every page of a video may share."""
    height = max(1, round(page.shape[0] * width / page.shape[1]))
    small = np.asarray(Image.fromarray(page).resize((width, height), Image.BILINEAR))
    ink = small < SIGNATURE_INK
    return ink & ~_in_long_rows(ink, width // 20)


def _in_long_rows(mask: np.ndarray, length: int) -> np.ndarray:
    """Pixels of the mask in a horizontal run at least `length` long."""
    w = mask.shape[1]
    if w < length:
        return np.zeros_like(mask)
    starts = mask[:, : w - length + 1].copy()
    for k in range(1, length):
        starts &= mask[:, k : w - length + 1 + k]
    out = np.zeros_like(mask)
    for k in range(length):
        out[:, k : w - length + 1 + k] |= starts
    return out


def _grow(mask: np.ndarray) -> np.ndarray:
    """The mask and every pixel next to it."""
    out = mask.copy()
    out[1:] |= mask[:-1]
    out[:-1] |= mask[1:]
    out[:, 1:] |= out[:, :-1].copy()
    out[:, :-1] |= out[:, 1:].copy()
    return out


def same_page(a: np.ndarray, b: np.ndarray) -> bool:
    """Whether two pages from one video are the same page: nearly all print matches."""
    (ha, wa), (hb, wb) = a.shape, b.shape
    if abs(ha - hb) > 0.03 * max(ha, hb) or abs(wa - wb) > 0.03 * max(wa, wb):
        return False
    sa, sb = _signature(a), _signature(b)
    if sa.shape != sb.shape:
        sb = _signature(b, width=sa.shape[1])[: sa.shape[0]]
        sa = sa[: sb.shape[0]]
    ink = int(sa.sum() + sb.sum())
    if ink == 0:
        return True
    missed = int((sa & ~_grow(sb)).sum() + (sb & ~_grow(sa)).sum())
    return missed / ink < SAME_PAGE


@dataclass
class Found:
    pages: list[Page]
    blurred: list[tuple[float, float]]  # (start, end) of views whose pages are out of focus


def find_pages(video: Path, progress: Callable[[float, float], None] | None = None) -> Found:
    """Every page the video shows, once each, in the order it first shows them.

    `progress(seconds_read, seconds_total)` is called as the video is read.
    """
    total = probe(video).seconds

    def watched() -> Iterator[Sample]:
        for sample in samples(video):
            if progress:
                progress(sample.time, total)
            yield sample

    found = Found([], [])
    for view in views(watched()):
        box = paper_box(view.image)
        if box is None:
            continue
        left, top, right, bottom = box
        paper = view.image[top:bottom, left:right]
        for image in split_spread(paper):
            staves = find_staves(image)
            if not staves.count:
                continue
            for page in found.pages:
                if same_page(page.image, image):
                    page.shown.append((view.start, view.end))
                    break
            else:
                found.pages.append(Page(image, staves, [(view.start, view.end)]))
        if blurred(paper):
            found.blurred.append((view.start, view.end))
    return found
