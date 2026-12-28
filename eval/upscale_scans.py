"""Re-encode a corpus of scanned (image) PDFs at a higher pixel density.

Audiveris renders a *vector* PDF at whatever DPI we ask for, but an image PDF gives it only the
pixels it has, and accuracy depends on that resolution. A real upload arrives at whatever DPI the
scanner was set to, so the question is whether enlarging it first helps: interpolation adds no
information, but glyphs become bigger relative to the engine's fixed pixel thresholds.

Usage: uv run --group eval python eval/upscale_scans.py --dpi 400 \
           --corpus eval/corpus/mutopia-scan-medium

`--spacing 20` enlarges each page instead until its staff lines are 20 pixels apart, the way the
app enlarges a score video's pages (video/convert.py: paper made white, print black), with
`--method clean` by interpolation and `--method enlarger` with the trained enlarger around the
staves as well. This asks whether a low-resolution scan, whose staff lines are closer than the
engine's minimum, reads better enlarged.
"""

from __future__ import annotations

import argparse
import json
import shutil
from io import BytesIO
from pathlib import Path

import pymupdf
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent


def page_image(doc: pymupdf.Document, page: pymupdf.Page) -> Image.Image:
    """The page's own pixels.

    `page.get_pixmap()` renders at 72 DPI by default, which *shrinks* a scan by a factor of four
    and destroys it, so the embedded image is taken directly whenever there is exactly one.
    """
    images = page.get_images()
    if len(images) == 1:
        raw = doc.extract_image(images[0][0])
        return Image.open(BytesIO(raw["image"]))
    return _rendered(page, dpi=400)


def _rendered(page: pymupdf.Page, dpi: int) -> Image.Image:
    pixmap = page.get_pixmap(dpi=dpi)
    return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)


def upscale_pdf(source: Path, dest: Path, dpi: int, quality: int = 90) -> tuple[int, str]:
    """Re-encode every page's image at `dpi`. Returns the page count and the size change."""
    doc = pymupdf.open(source)
    out = pymupdf.open()
    note = ""
    for page in doc:
        image = page_image(doc, page)
        inches = page.rect.width / 72
        target = (round(dpi * inches), round(dpi * inches * page.rect.height / page.rect.width))
        if target[0] < image.width:
            raise ValueError(
                f"{source.name} page is already {image.width / inches:.0f} DPI; "
                f"upscaling to {dpi} would shrink it"
            )
        note = f"{image.width}x{image.height} -> {target[0]}x{target[1]}"
        image = image.convert("L").resize(target, Image.LANCZOS)
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=quality)
        new_page = out.new_page(width=page.rect.width, height=page.rect.height)
        new_page.insert_image(new_page.rect, stream=buffer.getvalue())
    dest.parent.mkdir(parents=True, exist_ok=True)
    out.save(dest, deflate=True)
    return doc.page_count, note


def enlarge_pdf(source: Path, dest: Path, spacing: float, method: str) -> tuple[int, str]:
    """Each page enlarged until its staff lines are `spacing` pixels apart."""
    import numpy as np

    from shasheetreader.omr.scan_spacing import page_spacing
    from shasheetreader.video import convert
    from shasheetreader.video.pages import find_staves

    doc = pymupdf.open(source)
    images, notes = [], []
    for page in doc:
        grey = np.asarray(page_image(doc, page).convert("L"))
        found = page_spacing(grey) or spacing
        boxes = find_staves(grey).boxes if method == "enlarger" else ()
        convert.MODEL_UP_TO = 99.0  # let the network see a scan, for this experiment
        model = method == "enlarger"
        images.append(convert.enlarge(grey, found, spacing, model=model, boxes=boxes))
        notes.append(f"{found:.1f}")
    convert.write_pdf(images, dest)
    return doc.page_count, f"staff spacing {', '.join(notes)} -> {spacing:g}"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--corpus", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--dpi", type=int, default=400, help="resolution to enlarge pages to")
    ap.add_argument("--split", choices=["dev", "test"])
    ap.add_argument("--spacing", type=float, help="enlarge to this staff spacing instead")
    ap.add_argument("--method", choices=["clean", "enlarger"], default="clean")
    args = ap.parse_args()

    name = f"-{args.method}{args.spacing:g}" if args.spacing else f"-up{args.dpi}"
    out_root = args.out or args.corpus.with_name(f"{args.corpus.name}{name}")
    split_file = args.corpus / "split.json"
    split = json.loads(split_file.read_text()) if split_file.exists() else {}
    wanted = set(split.get(args.split, [])) if args.split else None
    out_root.mkdir(parents=True, exist_ok=True)
    if split_file.exists():
        shutil.copy2(split_file, out_root / "split.json")

    made = 0
    for pdf in sorted(args.corpus.rglob("*.pdf")):
        piece = pdf.parent.name
        if wanted is not None and (not piece.isdigit() or int(piece) not in wanted):
            continue
        dest_dir = out_root / piece
        if args.spacing:
            pages, note = enlarge_pdf(pdf, dest_dir / pdf.name, args.spacing, args.method)
        else:
            pages, note = upscale_pdf(pdf, dest_dir / pdf.name, args.dpi)
        for pattern in ("*.mid", "*.musicxml", "*.ly", "meta.json"):
            for found in pdf.parent.glob(pattern):
                shutil.copy2(found, dest_dir / found.name)
        made += 1
        print(f"{piece:8} {pages} page(s)  {note}")
    print(f"\n{made} score(s) -> {out_root}")


if __name__ == "__main__":
    main()
