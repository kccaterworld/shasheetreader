"""Turn typeset corpus PDFs into score videos, and read the pages back out of them.

A score video has no ground truth, but one made from a corpus PDF does. `make` renders each
piece's pages the way publishers' preview videos show them (a page or a two-page spread held
still, a short fade between views, a title card first) and encodes them at a YouTube-like
quality. `pages` then finds the pages in each video with the app's own code and writes them
as the image PDF the app would read, into a corpus `run_engines.py` reads unchanged. It also
checks the page finder: every piece should come back with as many pages as it has.

Usage:
  uv run --group eval python eval/make_videos.py make --profile i4 [--split dev]
  uv run --group eval python eval/make_videos.py pages --profile i4 [--target 20] [--split dev]
      [--plain | --model eval/runs/sr/enlarger-c32b8-v1.onnx] [--whole-page] [--tag name]
"""

from __future__ import annotations

import argparse
import json
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

import av
import numpy as np
import pymupdf
from PIL import Image, ImageChops, ImageDraw, ImageFont

from shasheetreader.video import convert, enlarger
from shasheetreader.video.convert import TARGET_INTERLINE, video_to_pdf
from shasheetreader.video.pages import find_staves

ROOT = Path(__file__).resolve().parent.parent
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
FPS = 30


@dataclass(frozen=True)
class Profile:
    """One kind of score video.

    What decides how well a video reads is how far apart its staff lines are in pixels, not
    its frame size: Mutopia prints many pieces with few, large staves, so at 720p they would
    show twice the staff size of a choir score with eight to sixteen staves a page. Pages are
    therefore rendered at the staff size asked for, and the frame grows to fit them.
    """

    interline: float  # pixels between staff lines: 720p choir previews show 3.3-4.2
    spread: bool  # two pages side by side, as most publishers' previews show them
    background: int  # grey level around the paper
    watermark: bool  # a grey PREVIEW across each page
    playhead: bool  # a blue line sweeping each view
    crf: int = 28  # x264 quality: higher is worse; YouTube's 720p looks like about 28


PROFILES = {
    "i4": Profile(4.0, False, 128, False, False),  # a page at 720p
    "i4-spread": Profile(4.0, True, 0, False, False),
    "i4-marked": Profile(4.0, True, 0, True, True),  # with a watermark and a playhead
    "i3": Profile(3.3, False, 128, False, False),  # the smallest seen
    "i6": Profile(6.0, False, 128, False, False),  # a page at 1080p
    "i8": Profile(8.0, False, 128, False, False),
}
MIN_FRAME = (1280, 720)

VIEW_S = 3.0  # how long each view is held
FADE_S = 0.5


def _interline_pt(doc: pymupdf.Document) -> float:
    """Points between staff lines, measured on the first pages."""
    zoom = 4.0
    found = []
    for page in list(doc)[:3]:
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY)
        gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
        staves = find_staves(gray)
        if staves.count:
            found.append(staves.interline / zoom)
    if not found:
        raise ValueError("no staves found")
    return float(np.median(found))


def _page_images(pdf: Path, interline: float) -> list[Image.Image]:
    """Each page rendered with its staff lines `interline` pixels apart, as a video shows it."""
    out = []
    with pymupdf.open(pdf) as doc:
        zoom = interline / _interline_pt(doc)
        for page in doc:
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csRGB,
                                  alpha=False)  # fmt: skip
            out.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
    return out


def _frame_size(pages: list[Image.Image], profile: Profile) -> tuple[int, int]:
    across = 2 if profile.spread else 1
    w = max(MIN_FRAME[0], max(p.width for p in pages) * across + 40)
    h = max(MIN_FRAME[1], max(p.height for p in pages) + 20)
    return w + w % 2, h + h % 2


def _watermarked(page: Image.Image) -> Image.Image:
    """A grey "PREVIEW" across the page, over the paper but under the black of the notes."""
    font = ImageFont.truetype(str(FONT), page.height // 7)
    mark = Image.new("L", (page.height, page.height // 5), 0)
    ImageDraw.Draw(mark).text((mark.width // 2, mark.height // 2), "PREVIEW", fill=255,
                              font=font, anchor="mm")  # fmt: skip
    mark = mark.rotate(40, expand=True)
    darker = ImageChops.darker(page, Image.new("RGB", page.size, (195, 195, 195)))
    alpha = Image.new("L", page.size, 0)
    alpha.paste(mark, ((page.width - mark.width) // 2, (page.height - mark.height) // 2))
    return Image.composite(darker, page, alpha)


def _views(pages: list[Image.Image], profile: Profile, size: tuple[int, int]) -> list[np.ndarray]:
    """The frames held still, one per view."""
    groups = (
        [pages[i : i + 2] for i in range(0, len(pages), 2)] if profile.spread else
        [[p] for p in pages]
    )  # fmt: skip
    out = []
    for group in groups:
        frame = Image.new("RGB", size, (profile.background,) * 3)
        page_w = group[0].width
        left = (size[0] - page_w * (2 if profile.spread else 1)) // 2
        top = (size[1] - group[0].height) // 2
        for i, page in enumerate(group):
            frame.paste(_watermarked(page) if profile.watermark else page,
                        (left + i * page_w, top))  # fmt: skip
        out.append(np.asarray(frame))
    return out


def _title_card(size: tuple[int, int], title: str) -> np.ndarray:
    card = Image.new("RGB", size, (30, 50, 100))
    font = ImageFont.truetype(str(FONT), size[1] // 12)
    ImageDraw.Draw(card).text((size[0] // 2, size[1] // 2), title[:40],
                              fill=(255, 255, 255), font=font, anchor="mm")  # fmt: skip
    return np.asarray(card)


def write_video(views: list[np.ndarray], path: Path, profile: Profile, title: str) -> None:
    held, fade = round(VIEW_S * FPS), round(FADE_S * FPS)
    height, width = views[0].shape[:2]
    shots = [_title_card((width, height), title), *views]
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("libx264", rate=FPS)
        stream.codec_context.width, stream.codec_context.height = width, height
        stream.codec_context.pix_fmt = "yuv420p"
        stream.codec_context.options = {"crf": str(profile.crf), "preset": "veryfast"}

        def put(rgb: np.ndarray) -> None:
            frame = av.VideoFrame.from_ndarray(np.ascontiguousarray(rgb), format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)

        for n, shot in enumerate(shots):
            if n:
                before = shots[n - 1].astype(np.float32)
                for k in range(1, fade + 1):
                    put((before + (shot - before) * (k / (fade + 1))).astype(np.uint8))
            for k in range(held):
                frame = shot
                if profile.playhead and n:
                    frame = shot.copy()
                    x = width // 6 + (width * 2 // 3) * k // held
                    frame[:, x : x + 2] = (40, 110, 230)
                put(frame)
        for packet in stream.encode():
            container.mux(packet)


def _pieces(corpus: Path, split: str | None) -> list[Path]:
    split_file = corpus / "split.json"
    wanted = None
    if split and split_file.exists():
        wanted = set(json.loads(split_file.read_text())[split])
    return sorted(
        p for p in corpus.glob("*/score.pdf")
        if wanted is None or (p.parent.name.isdigit() and int(p.parent.name) in wanted)
    )  # fmt: skip


def _copy_truth(source: Path, dest: Path) -> None:
    for extra in ("*.mid", "*.musicxml", "*.ly", "meta.json"):
        for found in source.glob(extra):
            shutil.copy2(found, dest / found.name)


def make(args: argparse.Namespace) -> None:
    profile = PROFILES[args.profile]
    out_root = ROOT / f"eval/corpus/mutopia-video-{args.profile}"
    out_root.mkdir(parents=True, exist_ok=True)
    shutil.copy2(args.corpus / "split.json", out_root / "split.json")
    for pdf in _pieces(args.corpus, args.split):
        dest = out_root / pdf.parent.name
        dest.mkdir(exist_ok=True)
        try:
            pages = _page_images(pdf, profile.interline)
        except ValueError as exc:
            print(f"{pdf.parent.name:6} skipped: {exc}")
            continue
        views = _views(pages, profile, _frame_size(pages, profile))
        write_video(views, dest / "score.mp4", profile, pdf.parent.name)
        (dest / "pages.txt").write_text(f"{len(pages)}\n")
        _copy_truth(pdf.parent, dest)
        size = (dest / "score.mp4").stat().st_size
        h, w = views[0].shape[:2]
        print(f"{pdf.parent.name:6} {len(pages)} pages, {w}x{h} -> {size // 1024} KB")


def pages(args: argparse.Namespace) -> None:
    videos = ROOT / f"eval/corpus/mutopia-video-{args.profile}"
    target = f"-t{args.target:g}" if args.target != TARGET_INTERLINE else ""
    plain = "-plain" if args.plain else ""
    tag = f"-{args.tag}" if args.tag else ""
    out_root = videos.with_name(videos.name + target + plain + tag + "-pdf")
    out_root.mkdir(parents=True, exist_ok=True)
    shutil.copy2(videos / "split.json", out_root / "split.json")
    if args.model:  # another trained enlarger than the app's
        enlarger.MODEL = args.model.resolve()
    if args.whole_page:  # the enlarger's page everywhere, not only around the staves
        app_enlarge = convert.enlarge
        convert.enlarge = lambda page, interline, target, model, boxes=(): app_enlarge(
            page, interline, target, model
        )
    wrong = 0
    for video in _pieces_videos(videos, args.split):
        dest = out_root / video.parent.name
        dest.mkdir(exist_ok=True)
        start = time.monotonic()
        result = video_to_pdf(video, dest / "score.pdf", target=args.target,
                              model=not args.plain)  # fmt: skip
        expected = int((video.parent / "pages.txt").read_text())
        wrong += len(result.pages) != expected
        _copy_truth(video.parent, dest)
        flag = "" if len(result.pages) == expected else f"  <- expected {expected}"
        print(f"{video.parent.name:6} {len(result.pages)} pages, staff lines "
              f"{result.interline:.2f} px apart, x{max(result.factors):.1f}, "
              f"{time.monotonic() - start:.1f}s{flag}")  # fmt: skip
    print(f"\n{wrong} piece(s) with the wrong page count -> {out_root}")


def _pieces_videos(videos: Path, split: str | None) -> list[Path]:
    wanted = None
    if split:
        wanted = set(json.loads((videos / "split.json").read_text())[split])
    return sorted(
        p for p in videos.glob("*/score.mp4")
        if wanted is None or (p.parent.name.isdigit() and int(p.parent.name) in wanted)
    )  # fmt: skip


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("step", choices=["make", "pages"])
    ap.add_argument("--profile", choices=list(PROFILES), default="i4")
    ap.add_argument("--corpus", type=Path, default=ROOT / "eval/corpus/mutopia")
    ap.add_argument("--split", choices=["dev", "test"])
    ap.add_argument("--target", type=float, default=TARGET_INTERLINE,
                    help="pixels between staff lines after enlarging")  # fmt: skip
    ap.add_argument("--plain", action="store_true",
                    help="enlarge by interpolation only, without the trained enlarger")  # fmt: skip
    ap.add_argument("--model", type=Path, help="an enlarger .onnx to use instead of the app's")
    ap.add_argument("--whole-page", action="store_true",
                    help="use the enlarger over the whole page, not just the staves")  # fmt: skip
    ap.add_argument("--tag", help="added to the PDFs' folder name, to tell experiments apart")
    args = ap.parse_args()
    (make if args.step == "make" else pages)(args)


if __name__ == "__main__":
    main()
