"""Training pairs for the score-video enlarger: pages as a video shows them, and as printed.

Each source page is rendered twice. Small, the way a 720p or 1080p video shows a whole page:
staff lines 3-6.5 pixels apart, H.264-compressed, sometimes under a grey watermark. Large and
sharp, at exactly five times that size and without the watermark. The enlarger learns to turn
the first into the second.

No source is an eval piece. They are Verovio engravings of music21's Bach chorales other than
the synthetic corpus's, in five music fonts and three layouts, and Mutopia songs for voice
(public domain or Creative Commons; each keeps its listing entry beside it).

Usage:
  uv run --group eval python eval/make_sr_data.py sources [--chorales 150] [--mutopia 60]
  uv run --group eval python eval/make_sr_data.py pairs [--pages-per-piece 4]
"""

from __future__ import annotations

import argparse
import io
import json
import random
import urllib.parse
from multiprocessing import Pool
from pathlib import Path

import av
import cairosvg
import numpy as np
import pymupdf
import verovio
from fetch_mutopia import BASE, _get, parse_listing
from make_synthetic import LAYOUTS, SATB
from music21 import corpus, metadata
from PIL import Image, ImageDraw, ImageFont

from shasheetreader.video.frames import gray_without_colour
from shasheetreader.video.pages import find_staves

ROOT = Path(__file__).resolve().parent
SOURCES = ROOT / "corpus/sr-sources"
PAIRS = ROOT / "corpus/sr-pairs"
SCALE = 5
FONTS = ["Leipzig", "Bravura", "Gootville", "Leland", "Petaluma"]
MARK_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
]
MARK_WORDS = ["PREVIEW", "Preview Only", "SAMPLE", "PREVIEW ONLY"]


# --- sources --------------------------------------------------------------------------------


def verovio_pdf(score, font: str, scale: int) -> bytes:
    """A music21 score engraved by Verovio. MuPDF draws Verovio's SVG blank, so cairosvg makes
    the PDF."""
    tk = verovio.toolkit()
    tk.setOptions({"pageWidth": 2100, "pageHeight": 2970, "scale": scale, "footer": "none",
                   "font": font})  # fmt: skip
    if not tk.loadData(score.write("musicxml").read_text()):
        raise RuntimeError("Verovio could not load the score")
    out = pymupdf.open()
    for page in range(1, tk.getPageCount() + 1):
        svg = tk.renderToSVG(page).encode()
        out.insert_pdf(pymupdf.open("pdf", cairosvg.svg2pdf(bytestring=svg)))
    return out.tobytes()


def chorale_sources(count: int, rng: random.Random) -> None:
    held_out = {p.stem.rsplit("_", 1)[0] for p in (ROOT / "corpus/synthetic").glob("*.pdf")}
    dest = SOURCES / "verovio"
    dest.mkdir(parents=True, exist_ok=True)
    made = 0
    for path in corpus.getComposer("bach"):
        if made == count:
            break
        stem = path.stem.replace(".", "_")
        if path.suffix not in (".mxl", ".xml") or stem in held_out:
            continue
        if (dest / f"{stem}.pdf").exists():
            made += 1
            continue
        src = corpus.parse(path)
        if [p.partName for p in src.parts] != SATB:
            continue
        layout = rng.choice(list(LAYOUTS))
        score = LAYOUTS[layout](src)
        score.metadata = metadata.Metadata(title=f"Chorale {path.stem}", composer="J. S. Bach")
        font, scale = rng.choice(FONTS), rng.randint(28, 50)
        try:
            (dest / f"{stem}.pdf").write_bytes(verovio_pdf(score, font, scale))
        except Exception as exc:  # noqa: BLE001 - a chorale Verovio cannot set is skipped
            print(f"{stem}: skipped ({exc})")
            continue
        made += 1
        print(f"{stem}: {layout}, {font}, scale {scale}")


def mutopia_sources(count: int, rng: random.Random) -> None:
    """Songs from Mutopia's listing for voice: LilyPond engravings with lyrics, like the choir
    pieces, none of which are left for training (the eval corpus has every single-file one)."""
    taken = {int(p.name) for p in (ROOT / "corpus/mutopia").iterdir() if p.name.isdigit()}
    pieces, start = [], 0
    while len(pieces) < 2 * count:
        query = urllib.parse.urlencode({"startat": start, "Instrument": "Voice"})
        page = _get(f"{BASE}make-table.cgi?{query}").decode("utf-8", "replace")
        pieces += [p for p in parse_listing(page) if p["id"] not in taken]
        if f"startat={start + 10}" not in page:
            break
        start += 10
    rng.shuffle(pieces)
    dest = SOURCES / "mutopia"
    dest.mkdir(parents=True, exist_ok=True)
    for piece in pieces[:count]:
        pdf = dest / f"{piece['id']}.pdf"
        if not pdf.exists():
            pdf.write_bytes(_get(piece["pdf"]))
            (dest / f"{piece['id']}.json").write_text(json.dumps(piece, indent=1))
        print(f"{piece['id']}: {piece['composer']} - {piece['title']} ({piece['license']})")


# --- pairs ----------------------------------------------------------------------------------


def _render(page: pymupdf.Page, zoom: float) -> np.ndarray:
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).copy()


def _interline_pt(page: pymupdf.Page) -> float | None:
    staves = find_staves(_render(page, 4.0))
    return staves.interline / 4.0 if staves.count else None


def _watermark(image: np.ndarray, rng: random.Random) -> np.ndarray:
    """A grey word across the page as preview videos print it: over the paper and the faint
    staff lines, which vanish into it, but under the notes, which stay black."""
    h, w = image.shape
    font = ImageFont.truetype(rng.choice(MARK_FONTS), max(8, int(h / rng.uniform(6, 10))))
    word = rng.choice(MARK_WORDS)
    mark = Image.new("L", (int(w * 1.4), max(12, h // 4)), 0)
    ImageDraw.Draw(mark).text((mark.width // 2, mark.height // 2), word, fill=255, font=font,
                              anchor="mm")  # fmt: skip
    mark = mark.rotate(rng.uniform(25, 55), expand=True)
    opacity = rng.uniform(0.6, 1.0)
    alpha = Image.new("L", (w, h), 0)
    alpha.paste(mark.point(lambda v: int(v * opacity)),
                ((w - mark.width) // 2, (h - mark.height) // 2))  # fmt: skip
    level = rng.randint(150, 215)
    a = np.asarray(alpha, np.float32) / 255
    return (image * (1 - a) + np.minimum(image, level) * a).astype(np.uint8)


def _h264(image: np.ndarray, crf: int) -> np.ndarray:
    """The image as one frame of an H.264 video and back, grey levels as the app reads them."""
    h, w = image.shape
    ph, pw = h + h % 2, w + w % 2
    padded = np.full((ph, pw), 255, np.uint8)
    padded[:h, :w] = image
    rgb = np.repeat(padded[..., None], 3, axis=2)
    buf = io.BytesIO()
    with av.open(buf, mode="w", format="mp4") as out:
        stream = out.add_stream("libx264", rate=30)
        stream.codec_context.width, stream.codec_context.height = pw, ph
        stream.codec_context.pix_fmt = "yuv420p"
        stream.codec_context.options = {"crf": str(crf), "preset": "veryfast"}
        for packet in stream.encode(av.VideoFrame.from_ndarray(rgb, format="rgb24")):
            out.mux(packet)
        for packet in stream.encode():
            out.mux(packet)
    buf.seek(0)
    with av.open(buf) as src:
        frame = next(src.decode(video=0))
        return gray_without_colour(frame.to_ndarray(format="rgb24"))[:h, :w]


def _staff_size(rng: random.Random) -> float:
    """Pixels between staff lines: mostly what 720p previews show, some 1080p."""
    return rng.uniform(3.0, 4.6) if rng.random() < 0.7 else rng.uniform(4.6, 6.5)


def make_pair(job: tuple[Path, int, int, Path]) -> str:
    pdf, number, seed, dest = job
    rng = random.Random(seed)
    with pymupdf.open(pdf) as doc:
        page = doc[number]
        interline = _interline_pt(page)
        if interline is None:
            return f"{pdf.name} p{number + 1}: no staves"
        zoom = _staff_size(rng) / interline
        small = _render(page, zoom)
        large = _render(page, zoom * SCALE)
    # Both renders start at the page's top left; rounding can leave either a pixel over.
    h = min(small.shape[0], large.shape[0] // SCALE)
    w = min(small.shape[1], large.shape[1] // SCALE)
    small, large = small[:h, :w], large[: h * SCALE, : w * SCALE]
    if rng.random() < 0.4:
        small = _watermark(small, rng)
    small = _h264(small, rng.randint(22, 34))
    name = f"{pdf.parent.name}-{pdf.stem}-p{number + 1}"
    Image.fromarray(small).save(dest / f"{name}.png")
    np.save(dest / f"{name}.npy", large)
    return f"{name}: {w}x{h}, staff lines {zoom * interline:.2f} px apart"


def pairs(per_piece: int, workers: int) -> None:
    rng = random.Random(7)
    PAIRS.mkdir(parents=True, exist_ok=True)
    jobs = []
    for pdf in sorted(SOURCES.glob("*/*.pdf")):
        with pymupdf.open(pdf) as doc:
            numbers = list(range(doc.page_count))
        rng.shuffle(numbers)
        jobs += [(pdf, n, rng.randrange(1 << 30), PAIRS) for n in numbers[:per_piece]]
    with Pool(workers) as pool:
        for line in pool.imap_unordered(make_pair, jobs):
            print(line, flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("step", choices=["sources", "pairs"])
    ap.add_argument("--chorales", type=int, default=150)
    ap.add_argument("--mutopia", type=int, default=60)
    ap.add_argument("--pages-per-piece", type=int, default=4)
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()
    if args.step == "sources":
        rng = random.Random(11)
        mutopia_sources(args.mutopia, rng)
        chorale_sources(args.chorales, rng)
    else:
        pairs(args.pages_per_piece, args.workers)


if __name__ == "__main__":
    main()
