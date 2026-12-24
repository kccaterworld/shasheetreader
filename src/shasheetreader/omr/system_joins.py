"""Tell whether two systems Audiveris read one after the other are one system it split.

Audiveris groups a page's staves into systems by the barline or bracket that joins them at the
left. Where that line is faint, broken or leaning, as on a photographed page, it can read one
system as two or more, one after the other, and exports their measures one after the other
too: the lower staves' music then comes after the upper staves' instead of beside it. The staves
of one system are joined at the left by a line running all the way down; two systems never are.
"""

from __future__ import annotations

import numpy as np

# Share of the gap between the staves that a stroke must cross unbroken (in half-interline
# steps). Split systems on the real choir scans scored 1.0, separate systems 0.5 or less; a
# barline running on past one-line percussion staves Audiveris did not see scored 0.77.
JOINED_SHARE = 0.9
_REACH = (-3.0, 1.5)  # interlines left and right of the staves' left end to look for the line
_MIN_STROKE = 0.5  # ink must run at least this many interlines down to count as a stroke
_MAX_WIDTH = 1.5  # interlines: a barline or bracket, not the shadow of a photographed page edge
_DRIFT = 3  # pixels a stroke may move sideways per step: up to about 10 degrees of lean


def joined_at_left(
    dark: np.ndarray, interline: float, x: float, upper_y: float, lower_y: float
) -> bool:
    """Whether a barline or bracket joins two staves across the gap between them.

    dark: the page as a boolean ink mask. x: where the staves next to the gap start, in pixels.
    upper_y: the upper staff's bottom line there; lower_y: the lower staff's top line.
    """
    lo = max(int(x + _REACH[0] * interline), 0)
    hi = min(int(x + _REACH[1] * interline), dark.shape[1])
    ink = dark[int(upper_y) + 3 : int(lower_y) - 2, lo:hi]
    step = max(int(interline / 2), 4)
    if ink.shape[0] < interline or ink.shape[1] == 0:
        return False
    strokes = _vertical(ink, _MIN_STROKE * interline)
    band = strokes.copy()  # a pixel either side, for strokes that lean
    band[:, 1:] |= strokes[:, :-1]
    band[:, :-1] |= strokes[:, 1:]
    steps = range(0, band.shape[0] - step + 1, step)
    reach: np.ndarray | None = None  # columns a stroke from the top of the gap has got to
    missed = 0
    for top in steps:
        here = _narrow(band[top : top + step].mean(axis=0) >= 0.8, _MAX_WIDTH * interline)
        if reach is None:
            reach = here if here.any() else None
            missed += reach is None
            continue
        near = reach.copy()
        for d in range(1, _DRIFT + 1):
            near[d:] |= reach[:-d]
            near[:-d] |= reach[d:]
        if (near & here).any():
            reach = near & here
        else:  # a break in the line: let it carry on from where it was
            reach = near
            missed += 1
    return reach is not None and 1 - missed / len(steps) >= JOINED_SHARE


def _vertical(ink: np.ndarray, length: float) -> np.ndarray:
    """Ink in vertical runs at least length long: strokes, without the lines that cross them."""
    ink = ink.astype(np.int32)
    up, down = np.zeros_like(ink), np.zeros_like(ink)
    up[0], down[-1] = ink[0], ink[-1]
    for y in range(1, len(ink)):
        up[y] = (up[y - 1] + 1) * ink[y]
    for y in range(len(ink) - 2, -1, -1):
        down[y] = (down[y + 1] + 1) * ink[y]
    return up + down - 1 >= length


def _narrow(columns: np.ndarray, width: float) -> np.ndarray:
    """Columns in runs no wider than width."""
    edges = np.flatnonzero(np.diff(np.r_[0, columns.astype(np.int8), 0]))
    out = np.zeros_like(columns)
    for start, stop in zip(edges[::2], edges[1::2], strict=True):
        if stop - start <= width:
            out[start:stop] = True
    return out
