"""The one place that talks to the network, so everything above it is testable without one.

Brevo and Discord are plain JSON POSTs; shared links (web/shares.py) use any method with raw
bytes. Calls block, so run them off the event loop (`asyncio.to_thread`) when FastAPI sends a
report.

Every request names itself: Cloudflare, in front of Discord and Supabase, refuses Python's
default User-Agent ("Python-urllib/3.x") with 403 "error code: 1010".
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Protocol

USER_AGENT = "shasheetreader (+https://github.com/kccaterworld/shasheetreader)"


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: str

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


@dataclass(frozen=True)
class RawResponse:
    status: int  # 0 when the server could not be reached
    body: bytes

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


class Http(Protocol):
    def post_json(self, url: str, payload: dict, headers: dict[str, str]) -> HttpResponse: ...


class UrllibHttp:
    def __init__(self, timeout_s: float = 30.0):
        self.timeout_s = timeout_s

    def post_json(self, url: str, payload: dict, headers: dict[str, str]) -> HttpResponse:
        data = json.dumps(payload).encode()
        request = urllib.request.Request(  # noqa: S310 - fixed https endpoints from config
            url,
            data=data,
            headers={"User-Agent": USER_AGENT, "Content-Type": "application/json", **headers},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                return HttpResponse(response.status, response.read().decode(errors="replace"))
        except urllib.error.HTTPError as exc:
            return HttpResponse(exc.code, exc.read().decode(errors="replace"))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return HttpResponse(0, f"{type(exc).__name__}: {exc}")

    def send(
        self,
        method: str,
        url: str,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> RawResponse:
        request = urllib.request.Request(  # noqa: S310 - the operator's configured https endpoint
            url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})}, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                return RawResponse(response.status, response.read())
        except urllib.error.HTTPError as exc:
            return RawResponse(exc.code, exc.read())
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return RawResponse(0, f"{type(exc).__name__}: {exc}".encode())
