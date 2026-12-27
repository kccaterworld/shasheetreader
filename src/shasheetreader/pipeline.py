"""PDF -> rehearsal MIDI, end to end (spec §3).

Runs each stage in order and collects what each one noticed, so the caller — the CLI now, the
web app later — gets files, warnings for the user, and one answer to "should this be reported?".
The stages stay independent and individually testable; this module only sequences them.

`analyze` runs stages 3-6 once; `export_files` writes MIDI from that analysis at any tempo, order
or mix, so the web app can re-export a download without reading the score again.
"""

from __future__ import annotations

import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path

from shasheetreader.core.classify import classify
from shasheetreader.core.midi import Mix, VoiceExport, export, sanitize
from shasheetreader.core.model import Event, Measure, Score
from shasheetreader.core.normalize import NormalizeReport, normalize
from shasheetreader.core.performance import PerformedMeasure, expand
from shasheetreader.core.voices import assign_voices
from shasheetreader.omr.base import OmrBackend, OmrResult

# Score-level warnings that send a report (spec §11.2): the classification fallback means the
# exported tracks may include instruments or miss singers.
REPORTABLE_SCORE_WARNINGS = ("classification_fallback", "no_vocal_parts")


class Order(StrEnum):
    PERFORMED = "performed"  # repeats expanded; the default (spec §3 step 6)
    WRITTEN = "written"


@dataclass
class Analysis:
    """Stages 3-6 on recognized MusicXML, done once: the score and both orders of it."""

    score: Score
    normalize_report: NormalizeReport
    omr: OmrResult | None
    plan: list[PerformedMeasure]  # performed order: which written measure plays when
    performed_events: list[Event]
    timings: dict[str, float] = field(default_factory=dict)

    def events(self, order: Order) -> list[Event]:
        return self.performed_events if order is Order.PERFORMED else self.score.events

    def measures(self, order: Order) -> list[Measure]:
        """Measures on the order's timeline, so time-signature changes land where they play."""
        if order is Order.WRITTEN:
            return self.score.measures
        return [replace(p.source, start=p.performance_onset) for p in self.plan]

    @property
    def warnings(self) -> list[str]:
        """Everything worth showing the user, plain strings, most important first."""
        out = list(self.score.warnings)
        if self.omr:
            out += [
                f"{w.kind}: {w.message}" for w in self.omr.warnings if w.kind != "engine_warning"
            ]
        if self.normalize_report.measure_mismatches:
            out.append(
                f"measure_duration: {len(self.normalize_report.measure_mismatches)} measures do "
                "not fill their time signature"
            )
        for voice in self.score.voices:
            out += [f"{voice.name}: {w}" for w in voice.warnings]
        return out

    @property
    def needs_report(self) -> bool:
        omr_report = bool(self.omr and self.omr.needs_report)
        score_report = any(w.startswith(REPORTABLE_SCORE_WARNINGS) for w in self.score.warnings)
        return omr_report or score_report or not self.score.voices


@dataclass
class Conversion:
    """One export of an analysis: the files written, at one order, tempo and mix."""

    analysis: Analysis
    exports: list[VoiceExport]
    order: Order
    tempo_bpm: float
    zip_path: Path | None = None

    @property
    def score(self) -> Score:
        return self.analysis.score

    @property
    def omr(self) -> OmrResult | None:
        return self.analysis.omr

    @property
    def normalize_report(self) -> NormalizeReport:
        return self.analysis.normalize_report

    @property
    def timings(self) -> dict[str, float]:
        return self.analysis.timings

    @property
    def warnings(self) -> list[str]:
        return self.analysis.warnings

    @property
    def needs_report(self) -> bool:
        return self.analysis.needs_report or not self.exports


def title_from_filename(name: str) -> str:
    """ "Ave_verum-corpus (SATB).pdf" -> "Ave verum corpus (SATB)": for scores with no title."""
    return " ".join(Path(name).stem.replace("_", " ").replace("-", " ").split())


def analyze(
    musicxml: Path,
    omr: OmrResult | None = None,
    timings: dict[str, float] | None = None,
    fallback_title: str = "",
) -> Analysis:
    """Stages 3-6: normalize, classify, voices, performed order.

    OMR often misses the title; `fallback_title` (the upload's name) then names the files.
    """
    timings = dict(timings or {})
    start = time.monotonic()
    score, report = normalize(musicxml)
    score.title = score.title or fallback_title
    classify(score)
    assign_voices(score)
    plan, performed = expand(score)
    timings["analysis"] = time.monotonic() - start
    return Analysis(score, report, omr, plan, performed, timings)


def export_files(
    analysis: Analysis,
    dest: Path,
    order: Order = Order.PERFORMED,
    tempo_bpm: float | None = None,
    mix: Mix | None = None,
) -> Conversion:
    """Stage 7: every voice's MIDI pair and the "Download all" zip, into `dest`."""
    start = time.monotonic()
    bpm = tempo_bpm or analysis.score.tempo_bpm
    exports = export(analysis.score, analysis.events(order), analysis.measures(order), dest,
                     tempo_bpm=bpm, mix=mix)  # fmt: skip
    conversion = Conversion(analysis, exports, order, bpm)
    conversion.zip_path = _zip(conversion, dest)
    analysis.timings["export"] = time.monotonic() - start
    return conversion


def convert_musicxml(
    musicxml: Path,
    dest: Path,
    order: Order = Order.PERFORMED,
    tempo_bpm: float | None = None,
    omr: OmrResult | None = None,
    timings: dict[str, float] | None = None,
    fallback_title: str = "",
) -> Conversion:
    """Stages 3-7 on recognized MusicXML."""
    analysis = analyze(musicxml, omr, timings, fallback_title)
    return export_files(analysis, dest, order, tempo_bpm)


def convert_pdf(
    pdf: Path,
    workdir: Path,
    backend: OmrBackend,
    order: Order = Order.PERFORMED,
    tempo_bpm: float | None = None,
) -> Conversion:
    """The whole pipeline. OMR errors propagate as OmrError for the caller to report."""
    omr = backend.recognize(pdf, workdir / "omr")
    return convert_musicxml(omr.musicxml, workdir / "midi", order, tempo_bpm, omr=omr,
                            timings={"omr": omr.seconds},
                            fallback_title=title_from_filename(pdf.name))  # fmt: skip


def convert_video(
    video: Path,
    workdir: Path,
    backend: OmrBackend,
    order: Order = Order.PERFORMED,
    tempo_bpm: float | None = None,
    progress: Callable[[float, float], None] | None = None,
) -> Conversion:
    """The pages a score video shows, read as a PDF of them. `progress(seconds_watched,
    seconds_total)` follows the finding of pages. VideoError and OmrError propagate."""
    # Here, not at the top: the video reader brings numpy, PyMuPDF and ONNX, which the page's own
    # copy of this module, running in the browser for MusicXML and MIDI, has none of.
    from shasheetreader.video.convert import video_to_pdf

    found = video_to_pdf(video, workdir / "video" / f"{video.stem}.pdf", progress)
    omr = backend.recognize(found.pdf, workdir / "omr")
    found.annotate(omr)
    return convert_musicxml(omr.musicxml, workdir / "midi", order, tempo_bpm, omr=omr,
                            timings={"omr": omr.seconds},
                            fallback_title=title_from_filename(video.name))  # fmt: skip


def _zip(conversion: Conversion, dest: Path) -> Path | None:
    """ "Download all" (spec §8.2): every isolated and predominant file in one archive."""
    if not conversion.exports:
        return None
    name = sanitize(conversion.score.title or "score")
    path = dest / f"{name}_all.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for e in conversion.exports:
            z.write(e.isolated, e.isolated.name)
            z.write(e.predominant, e.predominant.name)
    return path
