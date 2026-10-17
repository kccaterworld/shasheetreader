"""Rate limiting and deduplication for reports (spec §9.4).

In-memory on purpose: the Space has no database and restarts lose nothing important — the worst
case after a restart is one duplicate email.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class ReportThrottle:
    per_hour: int = 50
    dedupe_hours: int = 24
    _sent: list[float] = field(default_factory=list)  # timestamps, for the hourly cap
    _seen: dict[str, float] = field(default_factory=dict)  # signature -> last send

    def check(self, signature: str, dedupe: bool = True, now: float | None = None) -> str | None:
        """Return None if the report may be sent, else why it was suppressed.

        `dedupe=False` applies the hourly cap only, for reports a person sent deliberately:
        two users reporting the same piece are two reports, not a duplicate.
        """
        now = time.time() if now is None else now
        self._sent = [t for t in self._sent if now - t < 3600]
        if len(self._sent) >= self.per_hour:
            return f"hourly limit reached ({self.per_hour}/h)"
        last = self._seen.get(signature)
        if dedupe and last is not None and now - last < self.dedupe_hours * 3600:
            hours = (now - last) / 3600
            return f"duplicate of a report sent {hours:.1f}h ago"
        return None

    def record(self, signature: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self._sent.append(now)
        self._seen[signature] = now
