"""How far apart a scan's staff lines are, in the scan's own pixels.

This is the single best predictor of how well a scanned page reads: the engine wants staff lines
11 or more pixels apart and reads best near 25, and resolution cannot be recovered after the
fact (eval/RESULTS.md, "What the damage actually is"). A typeset PDF has no such limit, since it
is rendered at whatever resolution the engine asks for.

Measured as the period at which darkness repeats down narrow vertical strips of the page: five
evenly spaced lines dominate that, the strips are narrow enough that a crooked page's lines stay
level in each, and counting runs of ink instead fails on blurred scans, whose lines break up.

A page whose lines are too close is enlarged before reading (`enlarged`): resolution lost is not
recovered, but the engine reads the same detail far better at a size it was made for.
"""

from __future__ import annotations

import io
import statistics
from pathlib import Path

PAGES_SAMPLED = 5
STRIPS = 40  # narrow enough that a crooked page's lines stay level within one
MIN_SPACING, MAX_SPACING = 4, 80


def page_spacing(image) -> float | None:
    """Staff spacing of one page image (a 2-D array of grey levels), None without staves."""
    import numpy as np

    h, w = image.shape
    if h < 100 or w < 100:
        return None
    dark = 1.0 - image.astype(np.float32) / 255
    width = max(4, w // STRIPS)
    found = []
    for x in np.linspace(w * 0.15, w * 0.85 - width, STRIPS // 2).astype(int):
        profile = dark[:, x : x + width].mean(axis=1)
        profile = profile - profile.mean()
        if not profile.any():
            continue
        spectrum = np.fft.rfft(profile, n=2 * h)
        corr = np.fft.irfft(spectrum * np.conj(spectrum))[: MAX_SPACING + 2]
        if corr[0] <= 0:
            continue
        corr = corr / corr[0]
        lags = np.arange(MIN_SPACING, MAX_SPACING + 1)
        peaks = [
            lag for lag in lags
            if corr[lag] > corr[lag - 1] and corr[lag] >= corr[lag + 1] and corr[lag] > 0.25
        ]  # fmt: skip
        if peaks:
            lag = peaks[0]  # the first repeat: one staff line to the next
            a, b, c = corr[lag - 1], corr[lag], corr[lag + 1]
            bend = a - 2 * b + c
            found.append(lag + (0.5 * (a - c) / bend if bend else 0.0))
    # A page of staves repeats in most strips; text or a picture rarely agrees with itself.
    if len(found) < STRIPS // 6:
        return None
    middle = float(np.median(found))
    agree = [f for f in found if abs(f - middle) <= 0.15 * middle]
    return float(np.mean(agree)) if len(agree) >= len(found) / 2 else None


def scan_spacing(pdf: Path, pages: list[int]) -> float | None:
    """Median staff spacing over a few of the given 1-based scanned pages."""
    import numpy as np
    import pymupdf
    from PIL import Image

    if not pages:
        return None
    step = max(1, len(pages) // PAGES_SAMPLED)
    found = []
    with pymupdf.open(pdf) as doc:
        for number in pages[::step][:PAGES_SAMPLED]:
            images = doc[number - 1].get_images()
            if not images:
                continue
            biggest = max(images, key=lambda i: i[2] * i[3])
            try:
                data = doc.extract_image(biggest[0])["image"]
                grey = np.asarray(Image.open(io.BytesIO(data)).convert("L"))
            except Exception:  # noqa: BLE001 - an odd image is skipped, not fatal
                continue
            if (spacing := page_spacing(grey)) is not None:
                found.append(spacing)
    return round(statistics.median(found), 1) if found else None


def levels(image, size: tuple[int, int]):
    """image resized to size (width, height), with its darkest print stretched to black and its
    paper to white, as float32."""
    import numpy as np
    from PIL import Image

    big = np.asarray(Image.fromarray(image).resize(size, Image.LANCZOS), dtype=np.float32)
    ink, paper = np.percentile(big, 0.5), np.percentile(big, 75)
    if paper - ink < 32:
        return big.clip(0, 255)
    return ((big - ink) * (255 / (paper - ink))).clip(0, 255)


def enlarged(image, factor: float):
    """A grey page enlarged by factor and cleaned up as `levels` does, as uint8."""
    import numpy as np

    h, w = image.shape
    return np.rint(levels(image, (round(w * factor), round(h * factor)))).astype(np.uint8)
