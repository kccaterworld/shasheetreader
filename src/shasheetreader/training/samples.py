"""Collect labelled symbol samples from transcribed books and merge them into one repository.

Audiveris's `-sample` option writes `<book>-samples.zip` beside a transcribed `.omr` book: every
symbol it recognized, as a labelled bitmap. The labels are Audiveris's *own* reading, so they are
only training material where that reading was right — `trustworthy_pieces` is the gate that keeps
the rest out (spec §12.1).

A repository zip holds `META-INF/container.xml` listing sheet names, plus one folder per sheet.
Every Mutopia sheet is called "score", so merging renames sheets to the piece they came from.
"""

from __future__ import annotations

import json
import re
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path

from shasheetreader.omr.audiveris import find_audiveris

SAMPLE_SUFFIX = "-samples.zip"
#  The eval's own metric: a piece whose notes all match is a piece Audiveris read correctly.
DEFAULT_MIN_F1 = 0.98


@dataclass(frozen=True)
class Harvest:
    book: Path
    samples: Path
    count: int


def harvest(book: Path, timeout_s: float = 900, command_prefix: list[str] | None = None) -> Harvest:
    """Run Audiveris `-sample` on a transcribed book; it writes the zip beside the book."""
    executable = find_audiveris()
    # Audiveris runs with cwd set to the book folder, so the path it is given must be absolute.
    book = book.resolve()
    samples = book.with_name(book.stem + SAMPLE_SUFFIX)
    # Sampling appends to any repository already beside the book, so a second harvest would
    # otherwise duplicate every symbol and weight those pieces more heavily in training.
    samples.unlink(missing_ok=True)
    command = [*(command_prefix or []), str(executable), "-batch", "-sample", "--", str(book)]
    completed = subprocess.run(
        command, capture_output=True, text=True, timeout=timeout_s, cwd=book.parent
    )
    if not samples.exists():
        tail = (completed.stderr or completed.stdout or "")[-500:]
        raise RuntimeError(f"no samples written for {book.name}: {tail}")
    return Harvest(book, samples, count_samples(samples))


def count_samples(repository: Path) -> int:
    with zipfile.ZipFile(repository) as z:
        return sum(
            len(re.findall(r"<sample\b", z.read(name).decode(errors="replace")))
            for name in z.namelist()
            if name.endswith("samples.xml")
        )


def trustworthy_pieces(metrics: Path, min_f1: float = DEFAULT_MIN_F1) -> list[str]:
    """Pieces from an eval run whose output matched ground truth well enough to learn from.

    Training on a misread symbol teaches the misreading, so the bar is high on purpose.
    """
    data = json.loads(metrics.read_text())
    return sorted(
        row["score"]
        for rows in data.values()
        for row in rows
        if (row.get("onset_pitch_f1") or 0) >= min_f1
    )


def _sheet_names(container: bytes) -> list[str]:
    return [sheet.get("name", "") for sheet in ET.fromstring(container).iter("sheet")]


def merge_repositories(sources: dict[str, Path], dest: Path) -> int:
    """Merge per-book sample zips into one repository, renaming sheets by their piece.

    `sources` maps a piece name to its `*-samples.zip`. Returns the number of samples merged.
    """
    container = ET.Element("container")
    sheets = ET.SubElement(container, "sheets")
    total = 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as out:
        for piece, source in sorted(sources.items()):
            with zipfile.ZipFile(source) as z:
                names = _sheet_names(z.read("META-INF/container.xml"))
                hashes = {
                    sheet.get("name"): sheet.get("hash")
                    for sheet in ET.fromstring(z.read("META-INF/container.xml")).iter("sheet")
                }
                for old in names:
                    new = f"{piece}-{old}" if len(names) > 1 else piece
                    ET.SubElement(sheets, "sheet", name=new, hash=hashes.get(old) or "0")
                    for entry in z.namelist():
                        if not entry.startswith(f"{old}/") or entry.endswith("/"):
                            continue
                        body = z.read(entry)
                        if entry.endswith("samples.xml"):
                            renamed = f'sheet-name="{new}"'.encode()
                            body = re.sub(rb'sheet-name="[^"]*"', renamed, body, count=1)
                            total += len(re.findall(rb"<sample\b", body))
                        out.writestr(f"{new}/{entry.split('/', 1)[1]}", body)
        out.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0" ?>\n' + ET.tostring(container, encoding="unicode"),
        )
    return total
