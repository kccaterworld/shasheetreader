"""Training pipeline: sample selection, repository merging, and model install/rollback.

The Java training step itself is exercised by hand (it needs Audiveris and a display); these
cover the parts that decide *what* is learned and *which* model ends up installed.
"""

import json
import re
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

from shasheetreader.training.model import (
    archive_model,
    current_model,
    install_model,
    install_samples,
    model_path,
    uninstall_model,
)
from shasheetreader.training.samples import (
    count_samples,
    merge_repositories,
    trustworthy_pieces,
)

SAMPLE_XML = """<?xml version="1.0" ?>
<samples sheet-name="{sheet}">
  <sample shape="G_CLEF" interline="21" pitch="2" left="175" top="394" id="94"/>
  <sample shape="NOTEHEAD_BLACK" interline="21" pitch="0" left="200" top="400" id="95"/>
</samples>"""


def make_repository(path: Path, sheets: dict[str, str]) -> Path:
    """A sample zip shaped like Audiveris's: a container listing sheets, plus a folder each."""
    container = ["<container>", "  <sheets>"]
    with zipfile.ZipFile(path, "w") as z:
        for sheet, digest in sheets.items():
            container.append(f'    <sheet name="{sheet}" hash="{digest}"/>')
            z.writestr(f"{sheet}/samples.xml", SAMPLE_XML.format(sheet=sheet))
            z.writestr(f"{sheet}/image.xml", "<run-table/>")
        container += ["  </sheets>", "</container>"]
        z.writestr("META-INF/container.xml", "\n".join(container))
    return path


@pytest.fixture
def train_dir(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "train"
    monkeypatch.setenv("AUDIVERIS_TRAIN_FOLDER", str(folder))
    return folder


def test_only_well_read_pieces_are_learned_from(tmp_path):
    """A misread symbol would be taught as correct, so the bar is high."""
    metrics = tmp_path / "metrics.json"
    metrics.write_text(
        json.dumps(
            {
                "audiveris": [
                    {"score": "good", "onset_pitch_f1": 1.0},
                    {"score": "ok", "onset_pitch_f1": 0.99},
                    {"score": "mediocre", "onset_pitch_f1": 0.91},
                    {"score": "failed", "error": "no MusicXML output"},
                ]
            }
        )
    )
    assert trustworthy_pieces(metrics) == ["good", "ok"]
    assert trustworthy_pieces(metrics, min_f1=0.9) == ["good", "mediocre", "ok"]


def test_merge_renames_clashing_sheets(tmp_path):
    """Every Mutopia book's sheet is called "score"; merged, they would collide."""
    first = make_repository(tmp_path / "a.zip", {"score": "111"})
    second = make_repository(tmp_path / "b.zip", {"score": "222"})
    merged = tmp_path / "merged.zip"

    total = merge_repositories({"621-score": first, "730-score": second}, merged)
    assert total == 4

    with zipfile.ZipFile(merged) as z:
        names = set(z.namelist())
        container = ET.fromstring(z.read("META-INF/container.xml"))
        body = z.read("621-score/samples.xml").decode()
    assert {"621-score/samples.xml", "730-score/samples.xml"} <= names
    assert "621-score/image.xml" in names
    sheets = {s.get("name"): s.get("hash") for s in container.iter("sheet")}
    assert sheets == {"621-score": "111", "730-score": "222"}
    assert 'sheet-name="621-score"' in body  # the name inside the file is rewritten too


def test_merge_keeps_multi_sheet_books_apart(tmp_path):
    source = make_repository(tmp_path / "a.zip", {"sheet#1": "1", "sheet#2": "2"})
    merged = tmp_path / "m.zip"
    merge_repositories({"1553": source}, merged)
    with zipfile.ZipFile(merged) as z:
        sheets = {
            s.get("name") for s in ET.fromstring(z.read("META-INF/container.xml")).iter("sheet")
        }
    assert sheets == {"1553-sheet#1", "1553-sheet#2"}


def test_count_samples(tmp_path):
    assert count_samples(make_repository(tmp_path / "a.zip", {"score": "1"})) == 2


def test_model_install_archive_and_rollback(train_dir, tmp_path):
    assert not current_model().installed
    assert current_model().describe().startswith("shipped model")

    old = tmp_path / "old.zip"
    old.write_bytes(b"old-model")
    install_model(old)
    state = current_model()
    assert state.installed and state.digest and model_path().read_bytes() == b"old-model"

    backup = archive_model(tmp_path / "archive")
    assert backup.read_bytes() == b"old-model"

    new = tmp_path / "new.zip"
    new.write_bytes(b"candidate")
    install_model(new)
    assert model_path().read_bytes() == b"candidate"

    # Rolling back a rejected candidate must restore exactly what was there.
    uninstall_model()
    install_model(backup)
    assert model_path().read_bytes() == b"old-model"

    assert uninstall_model() is True
    assert not current_model().installed
    assert uninstall_model() is False


def test_archive_model_without_one_installed(train_dir, tmp_path):
    assert archive_model(tmp_path / "archive") is None


def test_install_samples(train_dir, tmp_path):
    repository = make_repository(tmp_path / "a.zip", {"score": "1"})
    installed = install_samples(repository)
    assert installed == train_dir / "samples.zip" and installed.exists()


def test_harvest_clears_an_earlier_repository(tmp_path, monkeypatch):
    """Sampling appends, so a repeat harvest would duplicate every symbol."""
    from shasheetreader.training import samples as samples_module

    book = tmp_path / "score.omr"
    book.write_bytes(b"book")
    stale = make_repository(tmp_path / "score-samples.zip", {"score": "1"})
    seen = {}

    def fake_run(command, **kwargs):
        seen["existed"] = stale.exists()
        make_repository(stale, {"score": "1"})
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(samples_module, "find_audiveris", lambda: Path("/fake/audiveris"))
    monkeypatch.setattr(samples_module.subprocess, "run", fake_run)
    result = samples_module.harvest(book)
    assert seen["existed"] is False  # the old repository was removed before sampling
    assert result.count == 2


def test_driver_source_matches_the_class_the_wrapper_runs():
    """The Java driver and the Python wrapper must agree on the class name."""
    from shasheetreader.training.trainer import DRIVER_CLASS, SOURCE

    source = Path(__file__).resolve().parents[1] / SOURCE
    text = source.read_text()
    package = re.search(r"package ([\w.]+);", text).group(1)
    name = re.search(r"public class (\w+)", text).group(1)
    assert f"{package}.{name}" == DRIVER_CLASS
