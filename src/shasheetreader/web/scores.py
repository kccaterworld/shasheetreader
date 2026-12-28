"""What a score job does with MusicXML and MIDI, apart from HTTP: the upload's check, reading a
score again after corrections, and the downloads with the player's options (spec §8.1, §9).

The server's API uses it, and so does the page's own copy of it (`web/browser.py`), which runs
in the browser when no computer is on. So it imports nothing beyond the standard library and the
musical core, which is what the browser has: no FastAPI, numpy, PyMuPDF or video code.
"""

from __future__ import annotations

from pathlib import Path

from shasheetreader.core.midi import Channel, Mix, file_names, write_isolated, write_predominant
from shasheetreader.core.midi_import import midi_to_musicxml
from shasheetreader.core.normalize import MusicXmlError, musicxml_bytes, parse_musicxml
from shasheetreader.omr.base import OmrResult
from shasheetreader.pipeline import Analysis, Order, analyze, title_from_filename

MIN_TEMPO, MAX_TEMPO = 20.0, 300.0
MAX_VOLUME = 1.5  # a little above the featured level, for a quiet voice the user wants louder

NO_VOICES = "No singing parts were found in this score."
NOT_SUNG_AFTER_EDIT = (
    "After these changes no part is sung, so they were not saved. Check the part names."
)


class NoVoicesError(Exception):
    """The score was read but nothing in it is sung (or nothing was recognized at all).

    `analysis` is that reading, when there is one, for the report that asks why."""

    def __init__(self, message: str = "", analysis: Analysis | None = None) -> None:
        super().__init__(message)
        self.analysis = analysis


class OptionError(ValueError):
    """A download's options are out of range; the message says which."""


MUSICXML_SUFFIXES = (".musicxml", ".xml", ".mxl")
MIDI_SUFFIXES = (".mid", ".midi")


def is_musicxml(path: Path) -> bool:
    return path.suffix.lower() in MUSICXML_SUFFIXES


def is_midi(path: Path) -> bool:
    return path.suffix.lower() in MIDI_SUFFIXES


def musicxml_of(path: Path) -> bytes:
    """A MusicXML file's score, as plain MusicXML (unpacked if it came compressed), refused when
    it has no music in it. The file itself is left alone."""
    data = musicxml_bytes(path)
    if parse_musicxml(data).find("part/measure") is None:
        raise MusicXmlError("This MusicXML file has no music in it.")
    return data


def check_musicxml(upload: Path, dest: Path) -> Path:
    """Upload-time check of MusicXML: a score with music in it. Written to `dest` as plain
    MusicXML, unpacked if it came compressed, for the pipeline and the page's engraver."""
    dest.write_bytes(musicxml_of(upload))
    upload.unlink()
    return dest


def check_midi(upload: Path, dest: Path) -> Path:
    """Upload-time reading of MIDI: written out as MusicXML, which the job then reads like
    any MusicXML upload."""
    dest.write_bytes(midi_to_musicxml(upload.read_bytes()))
    upload.unlink()
    return dest


def read_sung(musicxml: Path, filename: str, omr: OmrResult | None = None) -> Analysis:
    """Stages 3-6 on a score; NoVoicesError when nothing in it is sung."""
    analysis = analyze(musicxml, omr, fallback_title=title_from_filename(filename))
    if not analysis.score.voices:
        raise NoVoicesError(", ".join(analysis.score.warnings) or "no sung notes", analysis)
    return analysis


def check_edit(data: bytes) -> None:
    """A corrected score from the editor is a score with bars, else MusicXmlError."""
    if parse_musicxml(data).find("part/measure") is None:
        raise MusicXmlError("This score has no measures.")


def numbers(raw: str | None, count: int, low: float, high: float, name: str) -> list[float]:
    """ "1,0.5,0.5" -> one value per voice, each within [low, high]; [] when not given."""
    if raw is None:
        return []
    try:
        values = [float(v) for v in raw.split(",")]
    except ValueError as exc:
        raise OptionError(f"{name} must be numbers separated by commas.") from exc
    if len(values) != count:
        raise OptionError(f"{name} needs one value per voice ({count}).")
    if not all(low <= v <= high for v in values):
        raise OptionError(f"{name} values must be between {low:g} and {high:g}.")
    return values


def download_options(
    analysis: Analysis,
    order: str,
    tempo: float | None,
    featured: int | None,
    vol: str | None,
    pan: str | None,
) -> tuple[Order, float, Mix]:
    """The player's order, tempo and mixer, as a download's query gives them."""
    voices = analysis.score.voices
    bpm = tempo or analysis.score.tempo_bpm
    if not MIN_TEMPO <= bpm <= MAX_TEMPO:
        raise OptionError(f"Tempo must be {MIN_TEMPO:g}-{MAX_TEMPO:g} BPM.")
    mix = Mix.default(voices)
    if featured is not None:
        if not 0 <= featured < len(voices):
            raise OptionError("No such voice to feature.")
        mix = Mix.default(voices, featured=voices[featured].voice_id)
    if vol is not None or pan is not None:
        volumes = numbers(vol, len(voices), 0.0, MAX_VOLUME, "vol")
        pans = numbers(pan, len(voices), -1.0, 1.0, "pan")
        for i, voice in enumerate(voices):
            old = mix.channels[voice.voice_id]
            mix.channels[voice.voice_id] = Channel(
                volumes[i] if volumes else old.volume, pans[i] if pans else old.pan
            )
    return Order(order), bpm, mix


def write_voice(
    analysis: Analysis, voice: int, kind: str, order: Order, bpm: float, mix: Mix, folder: Path
) -> Path:
    """One voice's file into `folder`: alone ("isolated") or its practice mix ("predominant")."""
    target = analysis.score.voices[voice]
    path = folder / file_names(analysis.score, target)[0 if kind == "isolated" else 1]
    events, measures = analysis.events(order), analysis.measures(order)
    if kind == "isolated":
        own = [e for e in events if e.voice_id == target.voice_id]
        write_isolated(path, target, own, measures, bpm)
    else:
        write_predominant(path, analysis.score, target, events, measures, bpm, mix)
    return path
