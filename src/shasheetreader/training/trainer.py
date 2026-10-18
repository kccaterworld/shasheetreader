"""Run the Java training driver (see java/org/audiveris/omr/classifier/HeadlessTrainer.java).

Audiveris's classifier is a small neural net in pure Java — there is no DL4J and no GPU path in
5.11 — so training is a short CPU job: a few seconds for a few hundred samples.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from shasheetreader.omr.audiveris import find_audiveris

DRIVER_CLASS = "org.audiveris.omr.classifier.HeadlessTrainer"
SOURCE = Path("java/org/audiveris/omr/classifier/HeadlessTrainer.java")
CLASSES = Path("java/out")
EPOCH = re.compile(r"epoch:\s*(\d+)\s+mse:\s*([0-9.]+)")


class JavaMissing(RuntimeError):
    pass


@dataclass
class TrainingRun:
    samples: int
    epochs: int
    final_mse: float | None
    seconds: float
    log: str


def audiveris_jars(executable: Path | None = None) -> Path:
    """The `lib/app` folder of the extracted Audiveris, which holds audiveris.jar."""
    binary = executable or find_audiveris()
    app = binary.resolve().parent.parent / "lib" / "app"
    if not (app / "audiveris.jar").exists():
        raise FileNotFoundError(f"audiveris.jar not found under {app}")
    return app


def compile_driver(repo_root: Path, executable: Path | None = None) -> Path:
    """Compile the driver against audiveris.jar. Needs a JDK; the bundled runtime is a JRE."""
    javac = shutil.which("javac")
    if not javac:
        raise JavaMissing("javac not found: install a JDK (the Audiveris bundle has no compiler)")
    out = repo_root / CLASSES
    out.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        [
            javac,
            "-nowarn",
            "-cp",
            f"{audiveris_jars(executable)}/*",
            "-d",
            str(out),
            str(repo_root / SOURCE),
        ],  # fmt: skip
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"compiling the trainer failed:\n{completed.stderr}")
    return out / "org/audiveris/omr/classifier/HeadlessTrainer.class"


def train(
    repo_root: Path,
    epochs: int = 0,
    heap: str = "2500m",
    timeout_s: float = 3600,
    command_prefix: list[str] | None = None,
) -> TrainingRun:
    """Train on whatever is in the train folder's samples.zip and store the model there.

    Audiveris plots training progress through its Swing app, so a display is needed; under WSL,
    WSLg provides one. `epochs=0` uses Audiveris's own default.
    """
    classes = repo_root / CLASSES
    if not (classes / "org/audiveris/omr/classifier/HeadlessTrainer.class").exists():
        compile_driver(repo_root)
    java = shutil.which("java") or str(find_audiveris().resolve().parent / "java")
    command = [
        *(command_prefix or []), java, f"-Xmx{heap}",
        "-cp", f"{audiveris_jars()}/*:{classes}", DRIVER_CLASS, str(epochs),
    ]  # fmt: skip
    if not os.environ.get("DISPLAY"):
        raise RuntimeError(
            "no DISPLAY: Audiveris draws a training chart, so training needs a display "
            "(WSLg provides one; otherwise run under Xvfb)"
        )
    start = time.monotonic()
    completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout_s)
    log = completed.stdout + completed.stderr
    if completed.returncode != 0:
        raise RuntimeError(f"training failed (exit {completed.returncode}):\n{log[-1500:]}")
    epochs_seen = EPOCH.findall(log)
    samples = int(match.group(1)) if (match := re.search(r"^samples: (\d+)", log, re.M)) else 0
    return TrainingRun(
        samples=samples,
        epochs=len(epochs_seen),
        final_mse=float(epochs_seen[-1][1]) if epochs_seen else None,
        seconds=time.monotonic() - start,
        log=log,
    )
