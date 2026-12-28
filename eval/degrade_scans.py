"""Turn typeset corpus PDFs into scan-like ones, keeping their ground truth.

Scanning a page costs accuracy, but a real scan has no MIDI to score against. Rendering a PDF we
*do* have truth for and damaging it the way a scanner does gives a measurable drop: run the eval
on the degraded corpus and compare with the typeset numbers.

The damage is what a photocopied choir score actually suffers: the page is rendered to a bitmap,
rotated slightly, blurred, speckled with noise, laid on off-white paper and saved as JPEG.

Usage: uv run --group eval python eval/degrade_scans.py [--profile medium] [--split dev]
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import pymupdf
from PIL import Image, ImageChops, ImageEnhance, ImageFilter

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Profile:
    """One scanner's worth of damage."""

    dpi: int
    skew_deg: float  # maximum rotation, per page, either way
    blur: float  # Gaussian radius in pixels
    noise: int  # standard deviation of per-pixel noise
    paper: int  # brightness of the "white", 255 is clean
    jpeg_quality: int


PROFILES = {
    # A good flatbed scan of a clean original.
    "light": Profile(dpi=300, skew_deg=0.3, blur=0.3, noise=4, paper=250, jpeg_quality=85),
    # A typical choir-folder photocopy: slightly crooked, grainy, grey paper.
    "medium": Profile(dpi=300, skew_deg=0.8, blur=0.6, noise=9, paper=240, jpeg_quality=70),
    # A phone photo or a third-generation copy.
    "heavy": Profile(dpi=200, skew_deg=1.5, blur=0.9, noise=15, paper=228, jpeg_quality=55),
    # "medium" with the page held straight: isolates what skew alone costs.
    "medium-noskew": Profile(dpi=300, skew_deg=0.0, blur=0.6, noise=9, paper=240, jpeg_quality=70),
    # Undamaged rasterizations: isolate what turning a vector PDF into pixels costs, by
    # resolution. Audiveris renders a vector PDF at 400 DPI but can only use what an image has.
    "clean300": Profile(dpi=300, skew_deg=0.0, blur=0.0, noise=0, paper=255, jpeg_quality=95),
    "clean400": Profile(dpi=400, skew_deg=0.0, blur=0.0, noise=0, paper=255, jpeg_quality=95),
    # A real scan done at a higher setting: the same damage, more pixels to carry it.
    "medium400": Profile(dpi=400, skew_deg=0.8, blur=0.8, noise=9, paper=240, jpeg_quality=70),
    # Low-resolution scans, as many choir PDFs are: staff lines 8-11 pixels apart, where the
    # engine wants 11 or more. They measure how a score's quality rating should fall with it.
    "medium200": Profile(dpi=200, skew_deg=0.8, blur=0.4, noise=9, paper=240, jpeg_quality=70),
    "medium150": Profile(dpi=150, skew_deg=0.8, blur=0.3, noise=9, paper=240, jpeg_quality=70),
}


def degrade_page(pixmap: pymupdf.Pixmap, profile: Profile, rng: random.Random) -> bytes:
    image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples).convert("L")

    if profile.skew_deg:
        angle = rng.uniform(-profile.skew_deg, profile.skew_deg)
        image = image.rotate(angle, resample=Image.BICUBIC, fillcolor=profile.paper, expand=False)
    if profile.blur:
        image = image.filter(ImageFilter.GaussianBlur(profile.blur))
    if profile.paper < 255:
        # Darken the white without touching the black, like paper that is not quite white.
        image = ImageEnhance.Brightness(image).enhance(profile.paper / 255)
    if profile.noise:
        # Add grain around zero. Blending toward the noise image instead would just grey the
        # page out, which is not what a scanner does.
        grain = Image.effect_noise(image.size, profile.noise).convert("L")
        image = ImageChops.add(image, grain, scale=1.0, offset=-128)

    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=profile.jpeg_quality)
    return buffer.getvalue()


def degrade_pdf(source: Path, dest: Path, profile: Profile, seed: int) -> int:
    """Write a PDF of scanned-looking page images. Returns the page count."""
    rng = random.Random(seed)
    doc = pymupdf.open(source)
    out = pymupdf.open()
    for page in doc:
        pixmap = page.get_pixmap(dpi=profile.dpi)
        jpeg = degrade_page(pixmap, profile, rng)
        # Keep the page the same physical size, so the staff size in millimetres is unchanged.
        new_page = out.new_page(width=page.rect.width, height=page.rect.height)
        new_page.insert_image(new_page.rect, stream=jpeg)
    dest.parent.mkdir(parents=True, exist_ok=True)
    out.save(dest, deflate=True)
    return doc.page_count


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--corpus", type=Path, default=ROOT / "eval/corpus/mutopia")
    ap.add_argument("--out", type=Path, default=None, help="default: corpus-scan-<profile>")
    ap.add_argument("--profile", choices=list(PROFILES), default="medium")
    ap.add_argument("--split", choices=["dev", "test"], help="only this split")
    args = ap.parse_args()

    profile = PROFILES[args.profile]
    out_root = args.out or args.corpus.with_name(f"{args.corpus.name}-scan-{args.profile}")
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
        pages = degrade_pdf(
            pdf, dest_dir / pdf.name, profile, seed=int(piece) if piece.isdigit() else 0
        )
        # Ground truth and the .ly travel with it, so scoring works unchanged.
        for extra in ("*.mid", "*.musicxml", "*.ly", "meta.json"):
            for found in pdf.parent.glob(extra):
                shutil.copy2(found, dest_dir / found.name)
        made += 1
        print(f"{piece:8} {pages} page(s) -> {dest_dir / pdf.name}")
    print(f"\n{made} score(s) degraded with the '{args.profile}' profile -> {out_root}")


if __name__ == "__main__":
    main()
