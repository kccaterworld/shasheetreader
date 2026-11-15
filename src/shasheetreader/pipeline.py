"""PDF -> rehearsal MIDI, end to end (spec §3).

Runs each stage in order and collects what each one noticed, so the caller — the CLI now, the
web app later — gets files, warnings for the user, and one answer to "should this be reported?".
The stages stay independent and individually testable; this module only sequences them.
"""

from __future__ import annotations

import time
import zipfile
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from shasheetreader.core.classify import classify
from shasheetreader.core.midi import VoiceExport, export, sanitize
from shasheetreader.core.model import Score
from shasheetreader.core.normalize import NormalizeReport, normalize
from shasheetreader.core.performance import expand
from shasheetreader.core.voices import assign_voices
from shasheetreader.omr.base import OmrBackend, OmrResult

# Score-level warnings that send a report (spec §11.2): the classification fallback means the
# exported tracks may include instruments or miss singers.
REPORTABLE_SCORE_WARNINGS = ("classification_fallback", "no_vocal_parts")


class Order(StrEnum):
    PERFORMED = "performed"  # repeats expanded; the default (spec §3 step 6)
    WRITTEN = "written"


@dataclass
class Conversion:
    score: Score
    omr: OmrResult | None
    normalize_report: NormalizeReport
    exports: list[VoiceExport]
    order: Order
    tempo_bpm: float
    zip_path: Path | None = None
    timings: dict[str, float] = field(default_factory=dict)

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
        return omr_report or score_report or not self.exports


def convert_musicxml(
    musicxml: Path,
    dest: Path,
    order: Order = Order.PERFORMED,
    tempo_bpm: float | None = None,
    omr: OmrResult | None = None,
    timings: dict[str, float] | None = None,
) -> Conversion:
    """Stages 3-7 on recognized MusicXML: normalize, classify, voices, order, export."""
    timings = dict(timings or {})
    start = time.monotonic()
    score, report = normalize(musicxml)
    classify(score)
    assign_voices(score)
    if order is Order.PERFORMED:
        _, events = expand(score)
    else:
        events = score.events
    bpm = tempo_bpm or score.tempo_bpm
    exports = export(score, events, score.measures, dest, tempo_bpm=bpm)
    timings["musical_core"] = time.monotonic() - start
    conversion = Conversion(score, omr, report, exports, order, bpm, timings=timings)
    conversion.zip_path = _zip(conversion, dest)
    return conversion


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
                            timings={"omr": omr.seconds})  # fmt: skip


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
