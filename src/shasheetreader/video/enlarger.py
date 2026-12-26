"""The trained enlarger: a page as a video shows it, five times larger and sharp again.

A video shows a whole page with staff lines 3-6 pixels apart, blurred by scaling and by H.264.
Plain interpolation makes that larger but no sharper, and the OMR engine misreads the blur. The
enlarger is a small network trained (eval/train_sr.py) on pages rendered both ways, so it has
learnt what notation looks like underneath: noteheads, stems and flags come back crisp, and a
grey watermark fades out.
"""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np

MODEL = Path(__file__).with_name("enlarger.onnx")
SCALE = 5

_lock = threading.Lock()
_session = None


def available() -> bool:
    return MODEL.exists()


def _model():
    global _session
    with _lock:
        if _session is None:
            import onnxruntime  # imported late: only videos need it

            options = onnxruntime.SessionOptions()
            options.log_severity_level = 3
            _session = onnxruntime.InferenceSession(
                str(MODEL), options, providers=["CPUExecutionProvider"]
            )
        return _session


def enlarge5(page: np.ndarray) -> np.ndarray:
    """The page (uint8 grey levels) five times larger."""
    x = (page.astype(np.float32) / 255)[None, None]
    y = _model().run(None, {"page": x})[0][0, 0]
    return (y.clip(0, 1) * 255 + 0.5).astype(np.uint8)
