"""Small score videos for tests: drawn pages with thin staff lines, encoded as H.264."""

from pathlib import Path

import av
import numpy as np

FPS = 10
FRAME = (640, 360)  # width, height
BLUE = (30, 50, 100)


def page_image(seed: int, staves: int = 6, interline: int = 4, w: int = 240, h: int = 340):
    """A page of music as a 720p video shows it: thin grey staff lines and small notes."""
    rng = np.random.default_rng(seed)
    img = np.full((h, w), 255, np.uint8)
    for s in range(staves):
        top = 20 + s * (h - 40) // staves
        for k in range(5):
            img[top + k * interline, 10 : w - 10] = 110
        for x in (10, w // 2, w - 11):
            img[top : top + 4 * interline + 1, x] = 0
        for _ in range(10):
            x, y = int(rng.integers(20, w - 20)), top + int(rng.integers(0, 4 * interline + 1))
            img[y - 1 : y + 2, x - 2 : x + 2] = 0
            img[max(0, y - 12) : y, x + 1] = 0
    return img


def frame(*pages, background=128, playhead=None):
    frame = np.full((FRAME[1], FRAME[0], 3), background, np.uint8)
    width = sum(p.shape[1] for p in pages)
    x = (FRAME[0] - width) // 2
    for page in pages:
        top = (FRAME[1] - page.shape[0]) // 2
        frame[top : top + page.shape[0], x : x + page.shape[1]] = page[..., None]
        x += page.shape[1]
    if playhead is not None:
        frame[:, playhead : playhead + 2] = (40, 110, 230)
    return frame


def write_video(path: Path, shots: list[tuple[np.ndarray | list[np.ndarray], float]], fade=0.3):
    """Each shot held for its seconds (a list of frames plays in turn), with a fade between."""
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("libx264", rate=FPS)
        stream.codec_context.width, stream.codec_context.height = FRAME
        stream.codec_context.pix_fmt = "yuv420p"
        stream.codec_context.options = {"crf": "18"}

        def put(rgb):
            for packet in stream.encode(av.VideoFrame.from_ndarray(rgb, format="rgb24")):
                container.mux(packet)

        last = None
        for shot, seconds in shots:
            frames = shot if isinstance(shot, list) else [shot]
            n = round(seconds * FPS)
            if last is not None:
                for k in range(1, round(fade * FPS)):
                    mix = last + (frames[0].astype(float) - last) * k / (fade * FPS)
                    put(mix.astype(np.uint8))
            for i in range(n):
                put(frames[i * len(frames) // n])
            last = frames[-1].astype(float)
        for packet in stream.encode():
            container.mux(packet)
    return path


def title_card():
    return np.broadcast_to(np.array(BLUE, np.uint8), (FRAME[1], FRAME[0], 3)).copy()
