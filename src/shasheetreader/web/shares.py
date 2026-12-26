"""Shared links: a finished score kept in the operator's Supabase project, opened by its link.

Only the score is kept (its MusicXML, compressed), with its title and the notes from reading
it; never the PDF, video or file that was uploaded. A link's id is unguessable and is the only
way to it: nothing lists them. Whoever makes a link gets a token that takes it down again. A
link nobody has opened for `days` is removed.

The project needs a private Storage bucket and one table (deploy/supabase.sql). The server
reaches them with the project's secret key, which never leaves it: Supabase refuses a secret
key from a browser anyway.
"""

from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import quote

from shasheetreader.reporting.transport import RawResponse, UrllibHttp

log = logging.getLogger(__name__)

BUCKET = "shared-scores"
TABLE = "shared_scores"
MAX_SCORE_BYTES = 8 << 20  # compressed; a long choral score is well under 1 MB
SWEEP_EVERY = timedelta(hours=1)
_ID = re.compile(r"[A-Za-z0-9_-]{16}")


class ShareError(Exception):
    """The store could not be reached, or refused; the user sees `user_message`."""

    def __init__(
        self, detail: str, user_message: str = "Shared links are not working just now. Please "
        "try again later."
    ):  # fmt: skip
        super().__init__(detail)
        self.user_message = user_message


@dataclass(frozen=True)
class Shared:
    id: str
    title: str
    filename: str
    source: str  # what the sharer uploaded: "pdf", "video", "musicxml" or "midi"
    warnings: list[dict]  # as the sharer's player listed them
    token_hash: str
    opened_at: datetime


def valid_id(share_id: str) -> bool:
    return bool(_ID.fullmatch(share_id))


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class ShareStore(Protocol):
    """Where links live. `score` holds the compressed MusicXML."""

    def check(self) -> None: ...
    def put(self, shared: Shared, score: bytes) -> None: ...
    def get(self, share_id: str) -> Shared | None: ...
    def score(self, share_id: str) -> bytes | None: ...
    def opened(self, share_id: str, when: datetime) -> None: ...
    def delete(self, share_id: str) -> None: ...
    def stale(self, before: datetime, limit: int = 100) -> list[str]: ...


class Shares:
    """Making, opening and taking down links, over any store."""

    def __init__(
        self,
        store: ShareStore,
        days: float = 180,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.store, self.days, self.clock = store, days, clock
        self._swept: datetime | None = None
        self._sweeping = threading.Lock()

    def make(
        self, title: str, filename: str, source: str, warnings: list[dict], musicxml: bytes
    ) -> tuple[str, str]:
        """A new link to this score: (id, the token that takes it down)."""
        score = gzip.compress(musicxml, 6)
        if len(score) > MAX_SCORE_BYTES:
            raise ShareError("score too large", "This score is too large to share.")
        token = secrets.token_urlsafe(24)
        shared = Shared(
            id=secrets.token_urlsafe(12),  # 16 characters
            title=title[:300],
            filename=filename[:200],
            source=source,
            warnings=warnings,
            token_hash=_hash(token),
            opened_at=self.clock(),
        )
        self.store.put(shared, score)
        return shared.id, token

    def open(self, share_id: str) -> tuple[Shared, bytes] | None:
        """The link's score as MusicXML, or None when there is no such link (any more)."""
        if not valid_id(share_id):
            return None
        shared = self.store.get(share_id)
        if shared is None or self._expired(shared):
            return None
        score = self.store.score(share_id)
        if score is None:
            return None
        try:
            musicxml = gzip.decompress(score)
        except (OSError, EOFError) as exc:
            raise ShareError(f"stored score {share_id} cannot be unpacked: {exc}") from exc
        self.store.opened(share_id, self.clock())
        return shared, musicxml

    def take_down(self, share_id: str, token: str) -> bool | None:
        """True when removed, False for the wrong token, None when there is no such link."""
        shared = self.store.get(share_id) if valid_id(share_id) else None
        if shared is None:
            return None
        if not hmac.compare_digest(shared.token_hash, _hash(token)):
            return False
        self.store.delete(share_id)
        return True

    def sweep(self, force: bool = False) -> int:
        """Remove links nobody has opened for `days`; at most once an hour unless `force`."""
        now = self.clock()
        if not self._sweeping.acquire(blocking=False):
            return 0
        try:
            if not force and self._swept and now - self._swept < SWEEP_EVERY:
                return 0
            self._swept = now
            gone = self.store.stale(now - timedelta(days=self.days))
            for share_id in gone:
                self.store.delete(share_id)
            if gone:
                log.info("removed %d shared link(s) nobody had opened for %g days",
                         len(gone), self.days)  # fmt: skip
            return len(gone)
        except ShareError as exc:
            log.warning("could not remove old shared links: %s", exc)
            return 0
        finally:
            self._sweeping.release()

    def _expired(self, shared: Shared) -> bool:
        return self.clock() - shared.opened_at > timedelta(days=self.days)


class Send(Protocol):
    def send(
        self,
        method: str,
        url: str,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> RawResponse: ...


class SupabaseStore:
    """The table and bucket in deploy/supabase.sql, over Supabase's HTTP APIs."""

    def __init__(self, url: str, secret_key: str, http: Send | None = None):
        self.url = url.rstrip("/")
        self.http = http or UrllibHttp(timeout_s=20)
        # New secret keys (sb_secret_...) go in apikey only; they are not JWTs. A legacy
        # service_role key is a JWT, which Storage also wants as the bearer token.
        self.headers = {"apikey": secret_key, "User-Agent": "shasheetreader"}
        if secret_key.startswith("eyJ"):
            self.headers["Authorization"] = f"Bearer {secret_key}"

    def check(self) -> None:
        self._call("GET", f"/storage/v1/bucket/{BUCKET}")
        self._call("GET", f"/rest/v1/{TABLE}?select=id&limit=1")

    def put(self, shared: Shared, score: bytes) -> None:
        self._call("POST", self._object(shared.id), score,
                   {"Content-Type": "application/gzip", "x-upsert": "false"})  # fmt: skip
        row = {
            "id": shared.id,
            "title": shared.title,
            "filename": shared.filename,
            "source": shared.source,
            "warnings": shared.warnings,
            "token_hash": shared.token_hash,
            "opened_at": shared.opened_at.isoformat(),
        }
        try:
            self._json("POST", f"/rest/v1/{TABLE}", row, {"Prefer": "return=minimal"})
        except ShareError:
            self._remove_score(shared.id)
            raise

    def get(self, share_id: str) -> Shared | None:
        rows = json.loads(self._call(
            "GET", f"/rest/v1/{TABLE}?id=eq.{share_id}"
            "&select=id,title,filename,source,warnings,token_hash,opened_at"
        ))  # fmt: skip
        if not rows:
            return None
        row = rows[0]
        return Shared(
            id=row["id"],
            title=row["title"],
            filename=row["filename"],
            source=row["source"],
            warnings=row["warnings"] or [],
            token_hash=row["token_hash"],
            opened_at=datetime.fromisoformat(row["opened_at"]),
        )

    def score(self, share_id: str) -> bytes | None:
        response = self.http.send("GET", self.url + self._object(share_id), None, self.headers)
        if response.status in (400, 404):  # Storage answers 400 for a missing object
            return None
        return self._checked("GET", self._object(share_id), response)

    def opened(self, share_id: str, when: datetime) -> None:
        self._json("PATCH", f"/rest/v1/{TABLE}?id=eq.{share_id}",
                   {"opened_at": when.isoformat()}, {"Prefer": "return=minimal"})  # fmt: skip

    def delete(self, share_id: str) -> None:
        """The score first: a row without one reads as gone, a score without a row is lost."""
        self._remove_score(share_id, strict=True)
        self._call("DELETE", f"/rest/v1/{TABLE}?id=eq.{share_id}")

    def stale(self, before: datetime, limit: int = 100) -> list[str]:
        rows = json.loads(self._call(
            "GET", f"/rest/v1/{TABLE}?opened_at=lt.{quote(before.isoformat())}"
            f"&select=id&order=opened_at.asc&limit={limit}"
        ))  # fmt: skip
        return [row["id"] for row in rows]

    # --- HTTP -------------------------------------------------------------------------------

    @staticmethod
    def _object(share_id: str) -> str:
        return f"/storage/v1/object/{BUCKET}/{share_id}.musicxml.gz"

    def _remove_score(self, share_id: str, strict: bool = False) -> None:
        try:
            self._json("DELETE", f"/storage/v1/object/{BUCKET}",
                       {"prefixes": [f"{share_id}.musicxml.gz"]})  # fmt: skip
        except ShareError:
            if strict:
                raise
            log.warning("could not remove the stored score of link %s", share_id)

    def _json(self, method: str, path: str, body: object, headers: dict | None = None) -> bytes:
        return self._call(method, path, json.dumps(body).encode(),
                          {"Content-Type": "application/json", **(headers or {})})  # fmt: skip

    def _call(
        self, method: str, path: str, data: bytes | None = None, headers: dict | None = None
    ) -> bytes:
        headers = {**self.headers, **(headers or {})}
        response = self.http.send(method, self.url + path, data, headers)
        return self._checked(method, path, response)

    @staticmethod
    def _checked(method: str, path: str, response: RawResponse) -> bytes:
        if not response.ok:
            # The path names no secret; the key is only ever in the headers.
            excerpt = response.body[:300].decode(errors="replace")
            raise ShareError(f"{method} {path.split('?')[0]}: {response.status} {excerpt}")
        return response.body
