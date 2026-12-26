"""Reading a video: frames sampled at a steady pace, as grey levels with colour taken out."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import av
import numpy as np

SAMPLE_EVERY_S = 0.5  # pages stay up for seconds; a page turn or a fade lasts about this long
# A pixel this far from grey (its largest RGB channel minus its smallest) is a playhead, a bar
# highlight or a coloured note being played, not print: it is read as paper.
COLOUR = 60
VIDEO_SUFFIXES = (".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi")


class VideoError(Exception):
    """A video that cannot be read, with a message for the user."""

    def __init__(self, user_message: str, detail: str = "") -> None:
        super().__init__(detail or user_message)
        self.user_message = user_message
        self.detail = detail


@dataclass(frozen=True)
class VideoInfo:
    width: int
    height: int
    seconds: float


@dataclass
class Sample:
    time: float  # seconds from the start
    gray: np.ndarray  # uint8, height x width


def is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_SUFFIXES


def _open(path: Path) -> av.container.InputContainer:
    try:
        container = av.open(str(path))
    except (av.error.FFmpegError, OSError) as exc:
        raise VideoError("This file is not a video that can be read.", str(exc)) from exc
    if not container.streams.video:
        container.close()
        raise VideoError("This file has no picture in it, only sound.")
    return container


def probe(path: Path) -> VideoInfo:
    with _open(path) as container:
        stream = container.streams.video[0]
        if container.duration:
            seconds = container.duration / av.time_base
        elif stream.duration and stream.time_base:
            seconds = float(stream.duration * stream.time_base)
        else:
            seconds = 0.0
        return VideoInfo(stream.codec_context.width, stream.codec_context.height, seconds)


def gray_without_colour(rgb: np.ndarray) -> np.ndarray:
    """Luminance, with every strongly coloured pixel made white."""
    channels = rgb.astype(np.int16)
    gray = (77 * channels[..., 0] + 150 * channels[..., 1] + 29 * channels[..., 2]) >> 8
    colour = channels.max(axis=2) - channels.min(axis=2)
    gray[colour > COLOUR] = 255
    return gray.astype(np.uint8)


def samples(path: Path, every: float = SAMPLE_EVERY_S) -> Iterator[Sample]:
    """One frame per `every` seconds, from the first frame on."""
    with _open(path) as container:
        stream = container.streams.video[0]
        stream.codec_context.thread_type = "AUTO"
        start: float | None = None
        due = 0.0
        try:
            for frame in container.decode(stream):
                if frame.pts is None:
                    continue
                time = float(frame.pts * stream.time_base)
                start = time if start is None else start
                time -= start
                if time + 1e-6 < due:
                    continue
                due = max(due + every, time + every / 2)
                yield Sample(time, gray_without_colour(frame.to_ndarray(format="rgb24")))
        except av.error.FFmpegError as exc:
            message = "This video is damaged and cannot be read to the end."
            raise VideoError(message, str(exc)) from exc
