"""Re-encode a corpus of scanned (image) PDFs at a higher pixel density.

Audiveris renders a *vector* PDF at whatever DPI we ask for, but an image PDF gives it only the
pixels it has, and accuracy depends on that resolution. A real upload arrives at whatever DPI the
scanner was set to, so the question is whether enlarging it first helps: interpolation adds no
information, but glyphs become bigger relative to the engine's fixed pixel thresholds.

Usage: uv run --group eval python eval/upscale_scans.py --corpus eval/corpus/mutopia-scan-medium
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


def upscale_pdf(source: Path, dest: Path, factor: float, quality: int = 90) -> int:
    doc = pymupdf.open(source)
    out = pymupdf.open()
    for page in doc:
        pixmap = page.get_pixmap()  # the embedded image at its own resolution
        image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
        size = (round(image.width * factor), round(image.height * factor))
        image = image.resize(size, Image.LANCZOS)
        buffer = BytesIO()
        image.convert("L").save(buffer, format="JPEG", quality=quality)
        new_page = out.new_page(width=page.rect.width, height=page.rect.height)
        new_page.insert_image(new_page.rect, stream=buffer.getvalue())
    dest.parent.mkdir(parents=True, exist_ok=True)
    out.save(dest, deflate=True)
    return doc.page_count


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--corpus", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--factor", type=float, default=400 / 300, help="300 DPI -> 400 DPI by default")
    ap.add_argument("--split", choices=["dev", "test"])
    args = ap.parse_args()

    out_root = args.out or args.corpus.with_name(f"{args.corpus.name}-up{args.factor:.2f}")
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
        pages = upscale_pdf(pdf, dest_dir / pdf.name, args.factor)
        for pattern in ("*.mid", "*.musicxml", "*.ly", "meta.json"):
            for found in pdf.parent.glob(pattern):
                shutil.copy2(found, dest_dir / found.name)
        made += 1
        print(f"{piece:8} {pages} page(s) x{args.factor:.2f}")
    print(f"\n{made} score(s) -> {out_root}")


if __name__ == "__main__":
    main()
