"""Fetch report bundles from the developer's mailbox over IMAP (spec §12 `pull`).

Gmail works with an app password and `imap.gmail.com`; credentials stay in the local environment
and are never part of the deployed service. Reports are found by the subject prefix the server
sends (spec §11.4), so unrelated mail is never touched.
"""

from __future__ import annotations

import email
import imaplib
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from email.message import Message
from typing import Protocol

REPORT_ID = re.compile(r"\[choral-report\]\s+([0-9a-f]{4,})\s")


@dataclass(frozen=True)
class MailboxConfig:
    host: str = "imap.gmail.com"
    port: int = 993
    user: str = ""
    password: str = ""
    folder: str = "chorus bot"
    subject_prefix: str = "[choral-report]"

    @classmethod
    def from_env(cls) -> MailboxConfig:
        return cls(
            host=os.environ.get("IMAP_HOST", cls.host),
            port=int(os.environ.get("IMAP_PORT", cls.port)),
            user=os.environ.get("IMAP_USER", ""),
            password=os.environ.get("IMAP_PASSWORD", ""),
            folder=os.environ.get("IMAP_FOLDER", cls.folder),
        )

    @property
    def configured(self) -> bool:
        return bool(self.user and self.password)


@dataclass(frozen=True)
class FetchedBundle:
    uid: str
    subject: str
    filename: str
    raw: bytes

    @property
    def report_id(self) -> str:
        match = REPORT_ID.search(self.subject)
        return match.group(1) if match else self.filename.removeprefix("report-")[:8]


class Mailbox(Protocol):
    """What `pull` needs; the real one is IMAP, tests use a fake."""

    def search(self, subject_prefix: str) -> list[str]: ...
    def fetch(self, uid: str) -> Message: ...


class ImapMailbox:
    def __init__(self, connection: imaplib.IMAP4, folder: str):
        self.connection = connection
        self.connection.select(folder)

    def search(self, subject_prefix: str) -> list[str]:
        status, data = self.connection.uid("SEARCH", None, "HEADER", "Subject", subject_prefix)
        if status != "OK":
            raise RuntimeError(f"IMAP search failed: {status}")
        return data[0].split() if data and data[0] else []

    def fetch(self, uid: str) -> Message:
        status, data = self.connection.uid("FETCH", uid, "(RFC822)")
        if status != "OK" or not data or not isinstance(data[0], tuple):
            raise RuntimeError(f"IMAP fetch of {uid!r} failed: {status}")
        return email.message_from_bytes(data[0][1])


@contextmanager
def connect(cfg: MailboxConfig) -> Iterator[ImapMailbox]:
    if not cfg.configured:
        raise RuntimeError("set IMAP_USER and IMAP_PASSWORD to pull reports")
    connection = imaplib.IMAP4_SSL(cfg.host, cfg.port)
    try:
        connection.login(cfg.user, cfg.password)
        yield ImapMailbox(connection, cfg.folder)
    finally:
        try:
            connection.logout()
        except Exception:  # noqa: BLE001 - logout failures don't matter, the data is already read
            pass


def bundles_in(message: Message) -> Iterator[tuple[str, bytes]]:
    """Every .zip attachment in one message."""
    for part in message.walk():
        name = part.get_filename() or ""
        if name.endswith(".zip"):
            payload = part.get_payload(decode=True)
            if payload:
                yield name, payload


def fetch_bundles(
    mailbox: Mailbox, subject_prefix: str, skip: set[str] | None = None, limit: int | None = None
) -> Iterator[FetchedBundle]:
    """Newest first. `skip` holds report ids already stored, so a pull is cheap to repeat."""
    skip = skip or set()
    count = 0
    for uid in reversed(mailbox.search(subject_prefix)):
        uid_str = uid.decode() if isinstance(uid, bytes) else str(uid)
        message = mailbox.fetch(uid_str)
        header = email.header.decode_header(message["Subject"] or "")
        subject = str(email.header.make_header(header))
        for filename, raw in bundles_in(message):
            bundle = FetchedBundle(uid_str, subject, filename, raw)
            if bundle.report_id in skip:
                continue
            yield bundle
            count += 1
            if limit and count >= limit:
                return
