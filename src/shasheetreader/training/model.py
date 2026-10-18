"""The classifier model Audiveris actually uses, and how to swap it safely.

Audiveris prefers `~/.config/AudiverisLtd/audiveris/train/basic-classifier.zip` over the model
bundled in its jar, with no way to ask which is in use — so an experiment left behind silently
changes every later run, including evaluations. Everything here is about making that visible and
reversible: install a candidate, measure it, and roll back unless it wins (spec §12.1).
"""

from __future__ import annotations

import hashlib
import os
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

MODEL_NAME = "basic-classifier.zip"
SAMPLES_NAME = "samples.zip"


def train_folder() -> Path:
    """Where Audiveris keeps a user-trained model and the global sample repository."""
    override = os.environ.get("AUDIVERIS_TRAIN_FOLDER")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "AudiverisLtd" / "audiveris" / "train"


def model_path(folder: Path | None = None) -> Path:
    return (folder or train_folder()) / MODEL_NAME


@dataclass(frozen=True)
class ModelState:
    path: Path
    installed: bool  # False means Audiveris is using the model shipped in its jar
    digest: str = ""
    modified: str = ""

    def describe(self) -> str:
        if not self.installed:
            return "shipped model (nothing installed in the train folder)"
        return f"user model {self.digest[:12]} from {self.modified}"


def current_model(folder: Path | None = None) -> ModelState:
    path = model_path(folder)
    if not path.exists():
        return ModelState(path, installed=False)
    stat = path.stat()
    return ModelState(
        path=path,
        installed=True,
        digest=hashlib.sha256(path.read_bytes()).hexdigest(),
        modified=datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds"),
    )


def archive_model(dest_dir: Path, folder: Path | None = None) -> Path | None:
    """Copy the installed model aside so it can be restored. None if nothing is installed."""
    state = current_model(folder)
    if not state.installed:
        return None
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    dest = dest_dir / f"{stamp}-{MODEL_NAME}"
    shutil.copy2(state.path, dest)
    return dest


def install_model(model: Path, folder: Path | None = None) -> Path:
    target = model_path(folder)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(model, target)
    return target


def uninstall_model(folder: Path | None = None) -> bool:
    """Go back to the model shipped with Audiveris. True if something was removed."""
    path = model_path(folder)
    if path.exists():
        path.unlink()
        return True
    return False


def install_samples(repository: Path, folder: Path | None = None) -> Path:
    """Put a merged sample repository where the trainer reads it from."""
    target = (folder or train_folder()) / SAMPLES_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(repository, target)
    return target
