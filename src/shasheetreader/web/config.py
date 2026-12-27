"""Web server settings, all from environment variables (spec §9.4).

Every limit has a default that suits the free Hugging Face Space; none needs setting locally.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


def _number(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _origins(raw: str) -> tuple[str, ...]:
    """Origins such as "https://a.github.io, https://b.example/", each as a browser sends it."""
    return tuple(o.strip().rstrip("/") for o in raw.replace(",", " ").split() if o.strip())


@dataclass(frozen=True)
class WebConfig:
    # Where each job's PDF and outputs live while its session lasts. Only folders this server
    # created (marked with JOB_MARKER) are ever deleted from it.
    work_root: Path = Path(tempfile.gettempdir()) / "shasheetreader-jobs"
    uploads_per_hour: int = 20  # per client IP
    # A finished job nobody has looked at for this long is deleted, PDF and all.
    session_minutes: float = 60
    # A queued or running job whose page stopped asking about it is cancelled: the user left.
    # Background tabs poll as rarely as once a minute, so this must be well above that.
    abandon_seconds: float = 300
    # After the page says it is closing, a reload has this long to claim the job back.
    close_grace_seconds: float = 30
    omr_timeout_seconds: float = 900  # at least, for any PDF
    # A long PDF gets this long per page instead: the engine takes 20-130 s a page.
    omr_seconds_per_page: float = 120
    max_upload_mb: float = 0  # 0: no limit (spec §9.4 has chosen none yet)
    # A score video longer than this is refused: finding its pages takes about a fifth of its
    # length at 720p, and a piece is rarely over ten minutes.
    max_video_minutes: float = 20
    # Trusted proxies in front of the server. 0 uses the socket's address; N takes the Nth
    # address from the right of X-Forwarded-For, which the outermost trusted proxy wrote.
    forwarded_hops: int = 0
    user_reports_per_job: int = 3
    static_dir: Path | None = None  # the built frontend, served at /
    # Shared links (web/shares.py), on when both are set: the operator's Supabase project.
    supabase_url: str = ""
    supabase_secret_key: str = field(default="", repr=False)
    share_days: float = 180  # a link nobody opens for this long is removed
    shares_per_hour: int = 10  # links made, per client IP
    # Links opened, per client IP: a whole choir may open one link from one church's wifi.
    link_opens_per_hour: int = 120
    # Corrected scores saved from the editor, per client IP: each is read again on the server.
    edits_per_hour: int = 120
    # Pages on other sites allowed to use this API from a browser (CORS), such as the GitHub Pages
    # front: "https://owner.github.io". None by default: only the page this server serves.
    allowed_origins: tuple[str, ...] = ()

    @classmethod
    def from_env(cls) -> WebConfig:
        static = os.environ.get("SHASHEETREADER_STATIC", "").strip()
        return cls(
            work_root=Path(os.environ.get("SHASHEETREADER_WORK", "").strip() or cls.work_root),
            uploads_per_hour=int(_number("UPLOADS_PER_HOUR", cls.uploads_per_hour)),
            session_minutes=_number("SESSION_MINUTES", cls.session_minutes),
            abandon_seconds=_number("ABANDON_SECONDS", cls.abandon_seconds),
            omr_timeout_seconds=_number("OMR_TIMEOUT_SECONDS", cls.omr_timeout_seconds),
            omr_seconds_per_page=_number("OMR_SECONDS_PER_PAGE", cls.omr_seconds_per_page),
            max_upload_mb=_number("MAX_UPLOAD_MB", cls.max_upload_mb),
            max_video_minutes=_number("MAX_VIDEO_MINUTES", cls.max_video_minutes),
            forwarded_hops=int(_number("FORWARDED_HOPS", cls.forwarded_hops)),
            user_reports_per_job=int(_number("USER_REPORTS_PER_JOB", cls.user_reports_per_job)),
            static_dir=Path(static) if static else None,
            supabase_url=os.environ.get("SUPABASE_URL", "").strip(),
            supabase_secret_key=os.environ.get("SUPABASE_SECRET_KEY", "").strip(),
            share_days=_number("SHARE_DAYS", cls.share_days),
            shares_per_hour=int(_number("SHARES_PER_HOUR", cls.shares_per_hour)),
            link_opens_per_hour=int(_number("LINK_OPENS_PER_HOUR", cls.link_opens_per_hour)),
            edits_per_hour=int(_number("EDITS_PER_HOUR", cls.edits_per_hour)),
            allowed_origins=_origins(os.environ.get("ALLOWED_ORIGINS", "")),
        )

    @property
    def sharing(self) -> bool:
        return bool(self.supabase_url and self.supabase_secret_key)
