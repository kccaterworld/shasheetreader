"""Straighten warped scans before recognition.

A page photographed, or scanned from a bound book, bends: its staff lines curve, and tilt by
different amounts down the page. Audiveris corrects one skew angle per page, so on such pages
it loses staves near the bent edge, splits a system's staves into separate systems and misplaces
notes. Here every staff is traced across the page and each pixel column is shifted up or down
so that all staves come out straight and parallel; the page is then read as that image.

A page photographed at an angle is also slanted: its barlines and stems are not square to the
staff lines, by more on one side of the page than the other. Audiveris finds a system by the
bar or bracket that joins its staves at the left, and splits a system whose bar leans a few
degrees into single staves. So the vertical strokes are measured too, and each pixel row is
shifted sideways until they stand square to the staves.

Only pages that bend or slant are touched. A page that is merely rotated is left to Audiveris,
which handles that well, so typeset PDFs and plain crooked scans read as before.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pymupdf

# A page is straightened when, after the best single rotation, a staff still strays this many
# interlines from a straight line somewhere. Straight scans and rotated ones measure under 0.07.
# Photos bent by 0.2-0.3 read no better straightened (same staves and systems found); those at
# 0.6 and more get back lost staves and systems.
WARP_THRESHOLD_IL = 0.4
PASSES = 3  # tracing a straightened page again catches the steep ends the first pass missed
DONE_IL = 0.1  # straight enough: stop
# A page is squared up when its barlines and stems lean this far from square to the staves
# somewhere. On photographed pages Audiveris kept systems together at up to 1.8 degrees and
# split them from 2.1; squared, those pages read whole.
LEAN_THRESHOLD_DEG = 2.0
_LEAN_STEP = 0.25  # degrees between candidate leans
_LEAN_DEGREES = np.arange(-8, 8.01, _LEAN_STEP)
_LEANS = np.tan(np.radians(_LEAN_DEGREES))  # candidate leans, dx/dy
_LEAN_STRIPS = 5
_MAX_WIDEN = 0.08  # of the page width, to keep squared music on the page (sheets have 10% room)

_LINE_MIN = 0.35  # a staff line covers at least this share of a strip's width...
_SCORE_MIN = 0.3  # ...and its five lines are this much darker than the four gaps between
_DENSITY_MIN = 0.5  # a traced staff is found in at least half the strips it spans


@dataclass
class Staff:
    """One staff's top line as a curve: y at sample columns xs (sorted), spacing interline."""

    xs: np.ndarray
    ys: np.ndarray
    interline: float

    def __post_init__(self) -> None:
        n = min(len(self.xs), 8)  # the slope at each end, to carry the curve past it
        self._ends = [
            (float(xs[0] if i == 0 else xs[-1]), float(ys[0] if i == 0 else ys[-1]),
             float(np.polyfit(xs, ys, 1)[0]) if n > 1 and np.ptp(xs) > 0 else 0.0)
            for i, (xs, ys) in enumerate(((self.xs[:n], self.ys[:n]),
                                          (self.xs[-n:], self.ys[-n:])))
        ]  # fmt: skip

    @property
    def lo(self) -> float:
        return float(self.xs[0])

    @property
    def hi(self) -> float:
        return float(self.xs[-1])

    def at(self, x: np.ndarray) -> np.ndarray:
        """y of the top line at x; beyond the traced span, carried on at the end's slope."""
        (x0, y0, s0), (x1, y1, s1) = self._ends
        y = np.interp(x, self.xs, self.ys)
        y = np.where(x < x0, y0 + s0 * (x - x0), y)
        return np.where(x > x1, y1 + s1 * (x - x1), y)


@dataclass
class PageWarp:
    staves: int  # staves traced on the original page
    interline: float
    warp_il: float  # worst departure from one rotation, in interlines
    passes: int  # straightening passes applied (0: page left as is)
    warp_after: float  # what is left after them
    lean_deg: float = 0.0  # worst lean of the vertical strokes from square to the staves
    squared: bool = False  # whether the rows were shifted to square them up

    @property
    def changed(self) -> bool:
        return bool(self.passes or self.squared)


def render_gray(page: pymupdf.Page, zoom: float) -> np.ndarray:
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY,
                          alpha=False)  # fmt: skip
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, : pix.width]


def ink_mask(img: np.ndarray, block: int = 32) -> np.ndarray:
    """Dark pixels, judged against the paper around them (photos are unevenly lit)."""
    h, w = img.shape
    hb, wb = -(-h // block), -(-w // block)
    padded = np.full((hb * block, wb * block), 255, np.uint8)
    padded[:h, :w] = img
    tiles = padded.reshape(hb, block, wb, block).transpose(0, 2, 1, 3).reshape(hb, wb, -1)
    k = int(0.95 * (block * block - 1))
    paper = np.partition(tiles, k, axis=2)[:, :, k]  # the 95th percentile, kept in uint8
    # A tile filled by a beam or a black box takes the brightest paper next to it.
    edge = np.pad(paper, 1, mode="edge")
    paper = np.max([edge[i : i + hb, j : j + wb] for i in range(3) for j in range(3)], axis=0)
    # Ink is darker than 60% of the paper; whole-number thresholds keep full-page arrays small.
    limit = np.ceil(0.6 * np.maximum(paper, 64)).astype(np.uint8)
    return img < np.repeat(np.repeat(limit, block, 0), block, 1)[:h, :w]


def line_spacings(ink: np.ndarray, step: int = 7) -> tuple[int, list[float]]:
    """Staff-line thickness and the interlines in use, the commonest first.

    Read from vertical runs: the commonest dark run is a staff line, and the distance from one
    thin dark run to the next peaks at each staff size (choir staves and a smaller piano
    reduction give two peaks).
    """
    h = ink.shape[0]
    cols = np.zeros((h + 2, -(-ink.shape[1] // step)), np.int8)
    cols[1:-1] = ink[:, ::step]
    d = np.diff(cols, axis=0)
    columns = []
    for c in range(d.shape[1]):
        starts, ends = np.flatnonzero(d[:, c] == 1), np.flatnonzero(d[:, c] == -1)
        columns.append((starts, ends - starts))
    black = np.bincount(np.concatenate([runs for _, runs in columns]), minlength=2)
    thickness = int(np.argmax(black[1:]) + 1)
    thin = max(2 * thickness, 3)  # line-like runs only: not note heads, beams or text
    periods = [np.diff(starts[runs <= thin]) for starts, runs in columns]
    period = np.bincount(np.concatenate(periods), minlength=200)[:200].astype(float)
    period[: max(3 * thickness, 6)] = 0
    smooth = np.convolve(period, [1, 2, 1], mode="same")
    main = int(np.argmax(smooth))
    found = [float(main)]
    for p in np.argsort(-smooth):
        if smooth[p] < 0.2 * smooth[main]:
            break
        if 0.6 * main <= p <= 1.4 * main and all(abs(p - f) > 0.1 * main for f in found):
            if smooth[p] >= max(smooth[p - 1], smooth[p + 1]):
                found.append(float(p))
    return thickness, found[:3]


def _strip_staves(ink: np.ndarray, thickness: int, interline: float, width: int):
    """Per strip: its centre x and the top line's centre y of each staff seen in it."""
    h, w = ink.shape
    lines = np.round(np.arange(5) * interline).astype(int)
    gaps = np.round((np.arange(4) + 0.5) * interline).astype(int)
    n = h - lines[-1] - 1
    if n <= 0:
        return []
    tol = thickness // 2 + 1
    out = []
    for x0 in range(0, w - width + 1, max(1, width // 2)):  # half-overlapping strips
        prof = ink[:, x0 : x0 + width].mean(axis=1)
        widened = prof.copy()
        for k in range(1, tol + 1):  # forgive a pixel or two of spacing error per line
            widened[k:] = np.maximum(widened[k:], prof[:-k])
            widened[:-k] = np.maximum(widened[:-k], prof[k:])
        on = np.stack([widened[o : o + n] for o in lines])
        off = np.stack([prof[o : o + n] for o in gaps])
        score = np.where(on.min(axis=0) > _LINE_MIN, on.mean(axis=0) - off.mean(axis=0), 0)
        ys, free = [], np.ones(n, bool)
        reach = int(2 * interline)
        for y in np.argsort(-score):
            if score[y] < _SCORE_MIN:
                break
            if free[y]:
                ys.append(_centre(prof, y + lines, thickness + tol) - lines.mean())
                free[max(0, y - reach) : y + reach] = False
        out.append((x0 + width / 2, sorted(ys)))
    return out


def _centre(prof: np.ndarray, rows: np.ndarray, reach: int) -> float:
    """The mean centre row of the lines found near rows, to a fraction of a pixel.

    The comb only places a staff to the nearest pixel, give or take its tolerance, and that
    noise would read as bending. Each line's ink centroid, averaged over the five lines (the
    median, so a note head on one line does not pull), pins it down.
    """
    centres = []
    for r in rows:
        lo, hi = max(0, r - reach), min(len(prof), r + reach + 1)
        weights = prof[lo:hi]
        total = weights.sum()
        centres.append(float(weights @ np.arange(lo, hi) / total) if total else float(r))
    offsets = np.array(centres) - rows
    return float(rows.mean() + np.median(offsets))


def _link(strips, interline: float, max_gap: int = 8) -> list[list[tuple[int, float, float]]]:
    """Chain strip detections left to right into staff traces of (strip, x, y)."""
    chains: list[list[tuple[int, float, float]]] = []
    for k, (x, ys) in enumerate(strips):
        candidates = []
        for ci, chain in enumerate(chains):
            kk, xx, yy = chain[-1]
            if k - kk > max_gap:
                continue
            slope = 0.0
            if len(chain) >= 3:
                (_, x1, y1), (_, x2, y2) = chain[-3], chain[-1]
                slope = (y2 - y1) / (x2 - x1)
            pred = yy + slope * (x - xx)
            for y in ys:
                dist = abs(y - pred)
                if dist < interline * (0.4 + 0.02 * (k - kk)):
                    candidates.append((dist, ci, y))
        taken_chains, taken_ys = set(), set()
        for _, ci, y in sorted(candidates):
            if ci not in taken_chains and y not in taken_ys:
                chains[ci].append((k, x, y))
                taken_chains.add(ci)
                taken_ys.add(y)
        chains += [[(k, x, y)] for y in ys if y not in taken_ys]
    return _join_broken(chains, interline)


def _join_broken(chains, interline: float):
    """Join pieces of one staff that a gap (a chord, a text box) broke apart."""
    chains = sorted(chains, key=lambda c: c[0][0])
    i = 0
    while i < len(chains):
        a = chains[i]
        joined = False
        if len(a) >= 3:
            xa = np.array([c[1] for c in a[-12:]], float)
            ya = np.array([c[2] for c in a[-12:]], float)
            fit = np.polyfit(xa, ya, 1)
            for j in range(len(chains)):
                b = chains[j]
                if j == i or len(b) < 3 or not 0 < b[0][0] - a[-1][0] <= 40:
                    continue
                xb = np.array([c[1] for c in b[:6]], float)
                yb = np.array([c[2] for c in b[:6]], float)
                if np.median(np.abs(np.polyval(fit, xb) - yb)) < 0.35 * interline:
                    chains[i] = a + b
                    del chains[j]
                    joined = True
                    break
        i = 0 if joined else i + 1  # after a join, look again from the start
    return chains


def _fit(chain, interline: float, page_width: int, step: float) -> Staff | None:
    """A staff curve from one chain, or None for a chain too short or sparse to trust."""
    if len(chain) < 6:
        return None
    xs = np.array([c[1] for c in chain], float)
    ys = np.array([c[2] for c in chain], float)
    if xs[-1] - xs[0] < 0.2 * page_width:
        return None
    keep = np.ones(len(xs), bool)
    for _ in range(3):  # drop strips where the comb caught something else
        coef = np.polyfit(xs[keep], ys[keep], min(3, max(1, int(keep.sum()) // 8)))
        good = np.abs(ys - np.polyval(coef, xs)) < max(0.2 * interline, 2.5)
        if good.sum() < 6 or (good == keep).all():
            break
        keep = good
    xs, ys = xs[keep], ys[keep]
    if len(xs) / ((xs[-1] - xs[0]) / step + 1) < _DENSITY_MIN:
        return None
    k = min(7, len(ys))  # smooth the detections without flattening a curl
    pad = np.pad(ys, k // 2, mode="edge")
    ys = np.convolve(pad, np.ones(k) / k, mode="valid")
    return Staff(xs, ys, interline)


def trace_staves(ink: np.ndarray) -> tuple[list[Staff], float]:
    """Every staff on the page, top to bottom, and the main interline."""
    thickness, interlines = line_spacings(ink)
    w = ink.shape[1]
    staves = []
    width = max(12, int(round(0.6 * interlines[0])))  # narrow: a steep line stays sharp
    step = max(1, width // 2)
    for il in interlines:
        strips = _strip_staves(ink, thickness, il, width)
        staves += [s for c in _link(strips, il) if (s := _fit(c, il, w, step)) is not None]
    return _untangle(staves, w), interlines[0]


def _untangle(staves: list[Staff], w: int) -> list[Staff]:
    """Order staves top to bottom and drop any that would cross or crowd a better one."""
    staves = sorted(staves, key=lambda s: s.at(np.array([w / 2]))[0])
    xs = np.linspace(0, w - 1, 64)
    while len(staves) > 1:
        ys = np.stack([s.at(xs) for s in staves])
        room = np.array([4.8 * s.interline for s in staves[:-1]])  # a staff and a little gap
        clash = np.flatnonzero(np.diff(ys, axis=0).min(axis=1) < room)
        if not len(clash):
            break
        a, b = clash[0], clash[0] + 1
        del staves[a if len(staves[a].xs) < len(staves[b].xs) else b]
    return staves


def _spans(staves: list[Staff], w: int):
    """Per staff with a usable span: sample columns inside it, offsets from its middle, and
    its height there relative to the middle."""
    xs = np.linspace(0, w - 1, 48)
    for s in staves:
        inside = xs[(xs >= s.lo) & (xs <= s.hi)]
        if len(inside) >= 2:
            mid = (s.lo + s.hi) / 2
            yield s, inside - mid, s.at(inside) - s.at(np.array([mid]))[0]


def common_slope(staves: list[Staff], w: int) -> float:
    """The one rotation that best fits all staves (dy/dx)."""
    spans = list(_spans(staves, w))
    if not spans:
        return 0.0
    dx = np.concatenate([d for _, d, _ in spans])
    dy = np.concatenate([y for _, _, y in spans])
    return float(dx @ dy / (dx @ dx)) if dx @ dx else 0.0


def warp_of(staves: list[Staff], w: int) -> float:
    """How far, in interlines, the staves stray from one common rotation."""
    slope = common_slope(staves, w)
    out = 0.0
    for s, dx, dy in _spans(staves, w):
        spread = np.subtract(*np.percentile(dy - slope * dx, [95, 5]))  # not max-min: noise
        out = max(out, float(spread) / s.interline)
    return out


def _displacements(
    staves: list[Staff], xs: np.ndarray, slope: float
) -> tuple[np.ndarray, np.ndarray]:
    """Where each staff's middle line should be and where it is now, at each x in xs.

    Each staff becomes a straight line at the page's common slope through its own height at
    the centre. The rotation is kept for Audiveris to undo: shifting columns up and down can
    level staff lines but not the barlines and brackets that tie staves into systems, which
    would be left leaning.

    Beyond a staff's traced span it follows the nearest staff traced there, offset to meet it
    at the span's end, so the correction carries on smoothly where one trace stops.
    """
    mids = np.array([2 * s.interline for s in staves])
    now = np.stack([s.at(xs) for s in staves]) + mids[:, None]
    traced = np.stack([(xs >= s.lo) & (xs <= s.hi) for s in staves])
    for i, s in enumerate(staves):
        for edge, outside in ((s.lo, xs < s.lo), (s.hi, xs > s.hi)):
            guides = [
                j for j in sorted(range(len(staves)), key=lambda j: abs(j - i))
                if j != i and staves[j].lo <= edge <= staves[j].hi
            ]  # fmt: skip
            here = np.array([edge])
            for j in guides:
                use = outside & traced[j] & ~traced[i]
                if not use.any():
                    continue
                gap = (s.at(here) + mids[i] - staves[j].at(here) - mids[j])[0]
                now[i, use] = now[j, use] + gap
                outside = outside & ~use  # nearer guides win; further ones fill the rest
    centre = len(xs) // 2
    target = now[:, centre : centre + 1] + slope * (xs - xs[centre])[None, :]
    return target, now


def _source_rows(rows: np.ndarray, target: np.ndarray, now: np.ndarray) -> np.ndarray:
    """For output rows of one column: the input row each comes from."""
    lo, hi = now[0] - target[0], now[-1] - target[-1]
    dst = np.concatenate(([-1e6], target, [1e6]))
    src = np.concatenate(([-1e6 + lo], now, [1e6 + hi]))
    return np.interp(rows, dst, src)


def straighten(
    img: np.ndarray, maps: list[tuple[np.ndarray, np.ndarray, np.ndarray]]
) -> np.ndarray:
    """Resample img once through the given passes' maps (first pass first)."""
    h, w = img.shape
    rows = np.arange(h, dtype=float)
    cols = np.arange(w, dtype=float)
    out = np.empty_like(img)
    # Each pass's map at every column, interpolated between its sample columns.
    full = []
    for xs, target, now in maps:
        full.append(tuple(np.stack([np.interp(cols, xs, r) for r in a]) for a in (target, now)))
    for x in range(w):
        y = rows
        for target, now in reversed(full):
            y = _source_rows(y, target[:, x], now[:, x])
        out[:, x] = np.clip(np.round(np.interp(y, rows, img[:, x].astype(np.float32))), 0, 255)
    return out


def straighten_page(img: np.ndarray) -> tuple[np.ndarray, PageWarp]:
    """img with its staves straightened and its strokes squared up where needed, and what was
    found. img itself comes back when nothing needed doing.

    A pass is kept only if the page measures straighter after it, so a wrong trace can at
    worst leave the page as it was.
    """
    w = img.shape[1]
    staves, interline = trace_staves(ink_mask(img))
    warp = warp_of(staves, w)
    report = PageWarp(len(staves), interline, warp, 0, warp)
    if len(staves) < 2:
        return img, report
    current = img
    if warp >= WARP_THRESHOLD_IL:
        current, staves = _straighten_staves(img, staves, report)
    current, report.lean_deg, report.squared = square_up(current, staves)
    return current, report


def _straighten_staves(
    img: np.ndarray, staves: list[Staff], report: PageWarp
) -> tuple[np.ndarray, list[Staff]]:
    """The straightening passes: the page and its staves as they come out of them."""
    w = img.shape[1]
    xs = np.arange(0, w, 8, dtype=float)
    maps: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
    current = img
    for _ in range(PASSES):
        target, now = _displacements(staves, xs, common_slope(staves, w))
        if np.any(np.diff(now, axis=0) <= 0) or np.any(np.diff(target, axis=0) <= 0):
            break  # the traces cross somewhere: a wrong trace would tear the page
        trial = straighten(img, [*maps, (xs, target, now)])
        traced = trace_staves(ink_mask(trial))[0]
        left = warp_of(traced, w)
        if left >= report.warp_after or len(traced) < 2:
            break
        maps.append((xs, target, now))
        current, staves = trial, traced
        report.passes, report.warp_after = report.passes + 1, left
        if left < DONE_IL:
            break
    return current, staves


def stroke_lean(ink: np.ndarray, seed: int = 0) -> tuple[float, float] | None:
    """Lean of the vertical strokes (dx/dy) as a + b*x across the page, or None if too few.

    In each of a few vertical strips, the lean that lines the ink up into the sharpest columns
    is the strips' barlines and stems. Fitting a line through the strips catches a page that
    leans more on one side than the other, as a photo taken at an angle does.
    """
    w = ink.shape[1]
    rng = np.random.default_rng(seed)
    centres, leans, weights = [], [], []
    for k in range(_LEAN_STRIPS):
        c0, c1 = k * w // _LEAN_STRIPS, (k + 1) * w // _LEAN_STRIPS
        ys, xs = np.nonzero(ink[::2, c0:c1])  # every other row is plenty
        if len(xs) < 2000:
            continue
        ys = 2 * ys - ys.mean() * 2
        xs = xs + rng.random(len(xs)) - 0.5  # dithered: rounding would favour a lean of 0
        sharpness = []
        for lean in _LEANS:
            cols = np.round(xs - lean * ys).astype(int)
            ok = (cols >= 0) & (cols < c1 - c0)
            prof = np.bincount(cols[ok], minlength=c1 - c0).astype(float)
            sharpness.append(prof @ prof / max(int(ok.sum()), 1))
        sharp = np.array(sharpness)
        best = int(np.argmax(sharp))
        if best in (0, len(_LEANS) - 1):
            continue  # at the end of the range: no clear lean here
        # The peak between candidates, from a parabola through the best one and its neighbours.
        before, peak, after = sharp[best - 1 : best + 2]
        bend = before - 2 * peak + after
        between = 0.5 * (before - after) / bend if bend < 0 else 0.0
        centres.append((c0 + c1) / 2)
        leans.append(float(np.tan(np.radians(_LEAN_DEGREES[best] + between * _LEAN_STEP))))
        weights.append(float(sharp[best] / np.median(sharp) - 1))  # how clear the peak is
    if len(leans) < 3 or sum(weights) <= 0:
        return None
    b, a = np.polyfit(centres, leans, 1, w=np.sqrt(np.maximum(weights, 1e-6)))
    return float(a), float(b)


def square_up(img: np.ndarray, staves: list[Staff]) -> tuple[np.ndarray, float, bool]:
    """img with each row shifted sideways so its strokes stand square to the staves.

    Square, not upright: a page that is only rotated keeps its rotation, for Audiveris. Returns
    the image (img itself if left alone), the worst lean found in degrees, and whether it
    changed. The page comes back wider when the music needs the room, up to 8%.
    """
    h, w = img.shape
    fit = stroke_lean(ink_mask(img))
    if fit is None or len(staves) < 2:
        return img, 0.0, False
    a, b = fit
    square = -common_slope(staves, w)  # perpendicular to the staff lines
    lo, hi = min(s.lo for s in staves), max(s.hi for s in staves)
    off = [a + b * x - square for x in (lo, hi)]  # the lean is linear in x: worst at an end
    worst = float(np.degrees(np.arctan(max(off, key=abs))))
    if abs(worst) < LEAN_THRESHOLD_DEG:
        return img, worst, False
    # Shifts grow away from the middle of the staves, which stay put. The music, from a
    # bracket left of each staff to its right end, must stay on the page: the page is widened
    # for it if need be, a little. Dark photo borders beyond the music may go.
    il = float(np.median([st.interline for st in staves]))
    mids = [(st.lo + st.hi) / 2 for st in staves]
    top = min(float(st.at(np.array([m]))[0]) for st, m in zip(staves, mids, strict=True))
    bottom = max(
        float(st.at(np.array([m]))[0]) + 4 * st.interline
        for st, m in zip(staves, mids, strict=True)
    )
    centre = (top + bottom) / 2
    landed = []  # where the music at a staff's ends goes, at its top and bottom line
    for st in staves:
        for x in (st.lo - 2 * il, st.hi):
            y = float(st.at(np.array([x]))[0])
            for row in (y, y + 4 * st.interline):
                landed.append(x - (a + b * x - square) * (row - centre))
    over_left, over_right = -min(landed), max(landed) - (w - 1)
    left = int(np.ceil(over_left + il)) if over_left > 0 else 0
    right = int(np.ceil(over_right + il)) if over_right > 0 else 0
    if left + right > _MAX_WIDEN * w:
        return img, worst, False
    out = np.full((h, w + left + right), 255, np.uint8)
    cols = np.arange(-left, w + right, dtype=float)  # output columns, in the input's coordinates
    lean_off = a + b * cols - square
    source = np.arange(w, dtype=float)
    for y in range(h):
        src = cols + lean_off * (y - centre)
        out[y] = np.round(np.interp(src, source, img[y].astype(np.float32), left=255, right=255))
    return out, worst, True
