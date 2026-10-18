"""Turn reports into permanent test data: the regression corpus and training exports (spec §12).

`promote` pairs a report's PDF with a hand-corrected MusicXML (made in MuseScore) and writes it
into `eval/corpus/regression/`, where the eval harness picks it up like any other corpus piece:
the ground truth sits next to the PDF with the same stem.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from shasheetreader.diagnostics.store import StoredReport

REGRESSION_DIR = Path("eval/corpus/regression")


@dataclass(frozen=True)
class PromotedCase:
    directory: Path
    pdf: Path
    ground_truth: Path


def promote(report: StoredReport, corrected: Path, corpus: Path, name: str = "") -> PromotedCase:
    """Copy the report's PDF and the hand-corrected MusicXML into the regression corpus."""
    if report.pdf is None:
        raise ValueError(f"report {report.report_id} has no PDF to promote")
    if not corrected.exists():
        raise FileNotFoundError(corrected)
    directory = corpus / (name or report.report_id)
    directory.mkdir(parents=True, exist_ok=True)
    pdf = directory / "score.pdf"
    ground_truth = directory / "score.musicxml"
    shutil.copy2(report.pdf, pdf)
    shutil.copy2(corrected, ground_truth)
    (directory / "meta.json").write_text(
        json.dumps(
            {
                "report_id": report.report_id,
                "signature": report.signature,
                "error_type": report.error_type,
                "stage": report.stage,
                "reported": report.created,
                "user_note": report.user_note,
                "promoted_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "source": "hand-corrected in MuseScore from a user error report",
            },
            indent=2,
        )
    )
    return PromotedCase(directory, pdf, ground_truth)


def export_training(corpus: Path, dest: Path) -> Path:
    """Write a manifest the training pipeline consumes: one JSON line per (PDF, ground truth).

    Only pairs with real ground truth are exported; a PDF without corrected MusicXML teaches
    nothing.
    """
    dest.mkdir(parents=True, exist_ok=True)
    manifest = dest / "manifest.jsonl"
    lines = []
    for pdf in sorted(corpus.rglob("*.pdf")):
        truth = pdf.with_suffix(".musicxml")
        if not truth.exists():
            continue
        meta_path = pdf.parent / "meta.json"
        meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        lines.append(
            json.dumps(
                {
                    "id": pdf.parent.name,
                    "pdf": str(pdf.resolve()),
                    "musicxml": str(truth.resolve()),
                    "source": meta.get("source", "corpus"),
                    "report_id": meta.get("report_id"),
                }
            )
        )
    manifest.write_text("\n".join(lines) + ("\n" if lines else ""))
    return manifest
