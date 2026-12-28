"""Add scores to the chorus library from this computer: one file, or every score in a folder.

Usage:
    shasheetreader-library scores/                     # every PDF, video, MusicXML and MIDI in it
    shasheetreader-library "Ave Maria.pdf" --tag Christmas
    shasheetreader-library scores/ --dry-run           # read them, and show what would be added

Each file is read as the page reads it (PDFs and score videos by Audiveris, on this computer), so
the library finds the same score whichever way it came. Settings come from .env: SUPABASE_URL,
SUPABASE_PUBLISHABLE_KEY, LIBRARY_ADMIN_CODE (the owner's: scores go in without a ping), and
LIBRARY_CODE if the library has one.

Problems are reported as the server reports them, by email and Discord (BREVO_API_KEY,
REPORT_EMAIL_TO, DISCORD_WEBHOOK_URL in .env): a reading that fails, or one with warnings worth a
look (that score is still added). A file that isn't a readable PDF, video or MusicXML isn't
reported. --no-reports turns this off; a dry run sends nothing.

Tags come from --tag, the folders a file sits in below the folder given, and the score itself:
its voicing (SATB, SSAA...) from its title or the names of its parts, Christmas from its title,
Classical from its composer or a title like Requiem. Files added before, by their contents, are
remembered and not read again. --again reads them anyway, and with the owner's code the new
reading takes the old one's place in the library, keeping its title, credits and tags; a score
corrected by hand in the library is left as it is.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from shasheetreader.core.midi_import import midi_to_musicxml
from shasheetreader.core.model import Score
from shasheetreader.core.normalize import MusicXmlError
from shasheetreader.omr.base import InvalidPdfError, OmrBackend, OmrError, OmrResult
from shasheetreader.omr.quality import rate
from shasheetreader.pipeline import Analysis, analyze, title_from_filename
from shasheetreader.reporting.report import ErrorReport
from shasheetreader.reporting.service import (
    Reporter,
    ReportOutcome,
    report_for_analysis,
    report_for_exception,
)
from shasheetreader.reporting.transport import RawResponse, UrllibHttp
from shasheetreader.video.frames import VideoError
from shasheetreader.web.scores import NO_VOICES, is_midi, is_musicxml, musicxml_of

PDF_SUFFIXES = (".pdf",)
VIDEO_SUFFIXES = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi")
SOURCES = {"pdf": "PDF", "video": "video", "musicxml": "MusicXML", "midi": "MIDI"}
MAX_TAG = 40  # the library's
MAX_TAGS = 20
RETRIES = 13  # an hour of the library's add limit, five minutes at a time
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "shasheetreader"


class Sender(Protocol):
    def send(
        self, method: str, url: str, data: bytes | None = None, headers: dict | None = None
    ) -> RawResponse: ...


class LibraryError(Exception):
    """The library refused, or couldn't be reached: the message says why, to show as it is."""


class NotSung(Exception):
    """Read, but nothing in it is sung: the page wouldn't add it either."""

    def __init__(self, analysis: Analysis):
        super().__init__(NO_VOICES)
        self.analysis = analysis


# The file's own fault, as the server sees it: said, not reported.
FILE_ERRORS = (InvalidPdfError, VideoError, MusicXmlError)
Report = Callable[[ErrorReport, dict[str, Path]], ReportOutcome]


# --- Which files ----------------------------------------------------------------------------


def kind(path: Path) -> str | None:
    """What a file is read as, as the library names it; None for a file that isn't a score."""
    suffix = path.suffix.lower()
    if suffix in PDF_SUFFIXES:
        return "pdf"
    if suffix in VIDEO_SUFFIXES:
        return "video"
    if is_musicxml(path):
        return "musicxml"
    if is_midi(path):
        return "midi"
    return None


@dataclass(frozen=True)
class Found:
    path: Path
    source: str
    folders: tuple[str, ...]  # the folders it sits in, below the folder it was found in


def find_scores(paths: Iterable[Path]) -> list[Found]:
    """Every score among the paths, folders searched all the way down, each once, in order.
    Hidden files and folders are left out."""
    found: dict[Path, Found] = {}
    for given in paths:
        if given.is_dir():
            for path in sorted(given.rglob("*"), key=lambda p: str(p).lower()):
                relative = path.relative_to(given)
                if any(part.startswith(".") for part in relative.parts):
                    continue
                source = kind(path) if path.is_file() else None
                if source:
                    found.setdefault(path.resolve(), Found(path, source, relative.parts[:-1]))
        elif given.is_file() and (source := kind(given)):
            found.setdefault(given.resolve(), Found(given, source, ()))
        elif given.is_file():
            raise LibraryError(f"{given} isn't a score this can read (PDF, video, MusicXML, MIDI).")
        else:
            raise LibraryError(f"{given} doesn't exist.")
    return list(found.values())


# --- Reading ----------------------------------------------------------------------------------


class Pages:
    """Says how far a long reading has got, about every tenth of the way."""

    def __init__(self, say: Callable[[str], None], name: str):
        self.say, self.name, self.last = say, name, -1

    def pages(self, done: int, total: int) -> None:
        step = max(1, -(-total // 10))
        if total and done // step != self.last and done < total:
            self.last = done // step
            self.say(f"  {self.name}: page {done + 1} of {total}")

    def cancelled(self) -> bool:
        return False


def read(
    found: Found,
    backend: Callable[[], OmrBackend],
    say: Callable[[str], None],
    work: Path,
    files: dict[str, Path],
) -> tuple[bytes, OmrResult | None]:
    """The score as the page would have it: what the server makes of the same upload, with the
    engine's reading. `files` gathers what a report would attach, as they are made, so a reading
    that fails still has them."""
    path = found.path
    if found.source == "musicxml":
        files["score.musicxml"] = path
        return musicxml_of(path), None
    if found.source == "midi":
        files[f"score{path.suffix.lower()}"] = path
        return midi_to_musicxml(path.read_bytes()), None
    pdf, video = path, None
    if found.source == "video":
        from shasheetreader.video.convert import video_to_pdf  # ONNX: only when needed

        pdf = work / "video.pdf"
        say(f"  {path.name}: finding the pages in the video")
        video = video_to_pdf(path, pdf)
        say(f"  {path.name}: {len(video.pages)} pages found")
    files["score.pdf"] = pdf
    omr = backend().recognize(pdf, work / "omr", Pages(say, path.name))
    if video:
        video.annotate(omr)  # its warnings say it came from a video
    files["recognized.musicxml"] = omr.musicxml
    files["audiveris.log"] = omr.log
    for raw in omr.raw_outputs:
        if raw.suffix == ".mxl":
            files[f"engine-{raw.parent.name}-{raw.name}"] = raw
    return omr.musicxml.read_bytes(), omr


# --- Tags -------------------------------------------------------------------------------------

VOICING = re.compile(r"\b(SSAATTBB|SATB|SSAA|TTBB|SSA|SAB|TTB)\b")
SECTION = re.compile(r"^(soprano|alto|tenor|baritone|bass)\b", re.I)
BESIDE = re.compile(r"^(solo|\(solo\)|lead|descant|body perc)", re.I)  # beside the choir
CHRISTMAS = re.compile(
    r"\b(christmas|xmas|no[eë]l|nowell|carol|santa|sleigh|jingle|mistletoe|silent night|holy night"
    r"|bethlehem|betelehemu|manger|deck the hall|joy to the world|winter wonderland|silver bells"
    r"|faithful|herald angels|god rest ye|drummer boy|rudolph|frosty|nativity)\b",
    re.I,
)
SACRED_FORMS = re.compile(
    r"\b(requiem|stabat mater|magnificat|missa|kyrie|agnus dei|te deum|carmina burana)\b", re.I
)
COMPOSERS = re.compile(
    r"\b(bach|handel|händel|haydn|mozart|beethoven|schubert|mendelssohn|brahms|faur[eé]|verdi"
    r"|vivaldi|pergolesi|palestrina|purcell|monteverdi|byrd|tallis|victoria|bruckner|dvo[rř][aá]k"
    r"|rachmaninoff|rachmaninov|elgar|holst|vaughan williams|britten|poulenc|durufl[eé]|orff"
    r"|rossini|puccini|saint-sa[eë]ns|gounod|charpentier|buxtehude|schütz|allegri|bizet)\b",
    re.I,
)


def voicing(title: str, score: Score) -> str | None:
    """SATB and the like: said in the title, or every choir part's name a section's. A part with
    no clear name leaves it unsaid rather than guessed."""
    if said := VOICING.search(title):
        return said.group(1)
    choir = [p.name for p in score.vocal_parts() if not BESIDE.match(p.name)]
    if not choir or not all(SECTION.match(name) for name in choir):
        return None
    sections = ["B" if n.lower().startswith("bar") else n[0].upper() for n in choir]
    have, count = set(sections), sections.count
    if have >= {"S", "A", "T", "B"}:
        return "SATB"
    if have == {"S", "A"}:
        return "SSAA" if len(choir) >= 4 else "SSA" if count("S") == 2 and count("A") == 1 else None
    if have == {"T", "B"}:
        return "TTBB" if len(choir) >= 4 else "TTB" if count("T") == 2 and count("B") == 1 else None
    if have == {"S", "A", "B"} and len(choir) == 3:
        return "SAB"
    return None


def auto_tags(title: str, score: Score) -> list[str]:
    """What the score itself says it is."""
    tags = []
    if found := voicing(title, score):
        tags.append(found)
    if CHRISTMAS.search(title):
        tags.append("Christmas")
    if SACRED_FORMS.search(title) or COMPOSERS.search(score.composer or ""):
        tags.append("Classical")
    return tags


def clean_tag(text: str) -> str:
    return " ".join(text.replace("_", " ").split())[:MAX_TAG].strip()


def tags_for(found: Found, extra: list[str], folder_tags: bool) -> list[str]:
    """The tags every reading of this file gets: --tag, then its folders."""
    tags = list(extra)
    if folder_tags:
        tags += [clean_tag(folder) for folder in found.folders]
    return tags


def merged(have: list[str], more: Iterable[str], known: dict[str, str]) -> list[str]:
    """`have`, and each of `more` it hasn't, spelled as the library spells it already."""
    out = list(have)
    for tag in more:
        tag = known.get(tag.lower(), clean_tag(tag))
        if tag and tag.lower() not in {t.lower() for t in out}:
            out.append(tag)
    return out[:MAX_TAGS]


# --- The library ------------------------------------------------------------------------------


@dataclass
class Library:
    """The chorus library's function, as the page calls it."""

    url: str
    key: str
    owner_code: str = ""
    chorus_code: str = ""
    http: Sender = field(default_factory=lambda: UrllibHttp(timeout_s=120))
    sleep: Callable[[float], None] = time.sleep
    say: Callable[[str], None] = print

    def call(self, method: str, query: str = "", body: dict | None = None):
        headers = {"apikey": self.key}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if self.owner_code:
            headers["x-library-admin"] = urllib.parse.quote(self.owner_code)
        if self.chorus_code:
            headers["x-library-code"] = urllib.parse.quote(self.chorus_code)
        data = None if body is None else json.dumps(body).encode()
        where = f"{self.url.rstrip('/')}/functions/v1/library{query}"
        for attempt in range(RETRIES):
            response = self.http.send(method, where, data, headers)
            if response.ok:
                return json.loads(response.body) if response.body else None
            busy = response.status in (0, 429, 502, 503, 504)
            if busy and attempt < RETRIES - 1:
                wait = 300 if response.status == 429 else 30
                why = refusal(response) if response.status else "The library couldn't be reached."
                self.say(f"  {why.rstrip('.')}. Trying again in {wait // 60 or wait} "
                         f"{'minutes' if wait >= 60 else 'seconds'}.")  # fmt: skip
                self.sleep(wait)
                continue
            raise LibraryError(refusal(response))
        raise LibraryError("The library couldn't be reached.")

    def scores(self) -> list[dict]:
        return self.call("GET")["scores"]

    def add(
        self, xml: bytes, filename: str, source: str, title: str, quality: dict | None = None
    ) -> tuple[dict, bool]:
        data = base64.b64encode(gzip.compress(xml, 6)).decode()
        sent = {"filename": filename, "source": source, "title": title, "data": data}
        if quality:
            sent["quality"] = quality
        answer = self.call("POST", "", sent)
        return answer["entry"], answer["added"]

    def reread(self, entry_id: str, xml: bytes, quality: dict) -> dict:
        """Put a new reading of a score in the old one's place (the owner only)."""
        data = base64.b64encode(gzip.compress(xml, 6)).decode()
        sent = {"reread": True, "data": data, "quality": quality}
        return self.call("PATCH", f"?id={urllib.parse.quote(entry_id)}", sent)["entry"]

    def tag(self, entry: dict, tags: list[str]) -> dict:
        """Add each tag the score lacks; none is taken away. Only the owner adds tags directly
        (anyone else asks, with a reason), so without the owner's code there are none."""
        if not self.owner_code:
            return entry
        for tag in tags:
            if tag.lower() not in {t.lower() for t in entry.get("tags", [])}:
                entry = self.call("POST", f"?tag={urllib.parse.quote(entry['id'])}", {"tag": tag})[
                    "entry"
                ]
        return entry


def refusal(response: RawResponse) -> str:
    try:
        message = json.loads(response.body).get("error")
    except (ValueError, AttributeError):
        message = None
    return message or f"The library said {response.status}."


# --- Remembering what went in -----------------------------------------------------------------


class Done:
    """Files added before, by a digest of their bytes: their library entry. A file renamed or
    moved is still known; a file changed is read again."""

    def __init__(self, path: Path):
        self.path, self.lock = path, threading.Lock()
        try:
            self.entries: dict[str, str] = json.loads(path.read_text())
        except (OSError, ValueError):
            self.entries = {}

    @staticmethod
    def digest(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def get(self, digest: str) -> str | None:
        return self.entries.get(digest)

    def keep(self, digest: str, entry_id: str) -> None:
        with self.lock:
            self.entries[digest] = entry_id
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.entries, indent=1))
            tmp.replace(self.path)


# --- Running ----------------------------------------------------------------------------------


@dataclass
class Upload:
    library: Library | None  # None for a dry run with no library to ask
    backend: Callable[[], OmrBackend]
    done: Done
    tags: list[str] = field(default_factory=list)
    folder_tags: bool = True
    auto: bool = True
    again: bool = False
    dry_run: bool = False
    title: str | None = None
    say: Callable[[str], None] = print
    report: Report | None = None  # None: problems are only said
    known: dict[str, str] = field(default_factory=dict)  # tag, lower case -> as the library has it
    entries: dict[str, dict] = field(default_factory=dict)  # id -> entry, as listed at the start

    def start(self) -> None:
        if self.library is None:
            return
        for entry in self.library.scores():
            self.entries[entry["id"]] = entry
            for tag in entry.get("tags", []):
                self.known.setdefault(tag.lower(), tag)

    def one(self, found: Found, n: int, of: int) -> str:
        """Read one file and add it. What became of it: added, reread, there or failed."""
        name = found.path.name
        given = tags_for(found, self.tags, self.folder_tags)
        digest = Done.digest(found.path)
        earlier = self.entries.get(self.done.get(digest) or "")
        if earlier and self.again and earlier.get("corrected"):
            self.say(f"[{n}/{of}] {name}: corrected by hand in the library, so not read again")
            return "there"
        if earlier and not self.again:
            entry = earlier
            if self.dry_run or not given:
                self.say(f"[{n}/{of}] {name}: in the library already as “{entry['title']}”")
                return "there"
            tagged = self.library.tag(entry, merged(entry.get("tags", []), given, self.known))
            self.say(f"[{n}/{of}] {name}: in the library already as “{tagged['title']}”"
                     f"{shown(tagged)}")  # fmt: skip
            return "there"

        self.say(f"[{n}/{of}] {name}: reading ({SOURCES[found.source]})")
        # Read again: the new reading replaces the old, which only the owner may do.
        replace = earlier if earlier and self.library and self.library.owner_code else None
        with tempfile.TemporaryDirectory(prefix="shasheetreader-") as work:
            return self.read_and_add(found, Path(work), digest, given, replace)

    def read_and_add(
        self, found: Found, work: Path, digest: str, given: list[str], replace: dict | None = None
    ) -> str:
        """Read, as a server job does, report as it would, then add, or put the reading in the
        place of the `replace` entry's. Never raises."""
        name, files = found.path.name, {}
        try:
            xml, omr = read(found, self.backend, self.say, work, files)
            score = work / "score.musicxml"
            score.write_bytes(xml)
            timings = {"omr": omr.seconds} if omr else {}
            analysis = analyze(score, omr, timings, fallback_title=title_from_filename(name))
            if not analysis.score.voices:
                raise NotSung(analysis)
            if analysis.needs_report:
                self.reported(name, report_for_analysis(analysis), files)
            title = self.title or analysis.score.title or title_from_filename(name)
            tags = merged([], given + (auto_tags(title, analysis.score) if self.auto else []),
                          self.known)  # fmt: skip
            quality = rate(omr)
            self.say(f"  reading: {quality.grade}. {quality.note}")
            if self.dry_run and replace:
                self.say(f"  would read “{replace['title']}” again")
                return "reread"
            if self.dry_run:
                self.say(f"  would add “{title}”{shown({'tags': tags})}")
                return "added"
            if replace:
                entry = self.library.reread(replace["id"], xml, quality.as_dict())
                entry = self.library.tag(entry, merged(entry.get("tags", []), tags, self.known))
                self.entries[entry["id"]] = entry
                self.say(f"  read again: “{entry['title']}”{shown(entry)}")
                return "reread"
            entry, added = self.library.add(xml, name, found.source, title, quality.as_dict())
            entry = self.library.tag(entry, merged(entry.get("tags", []), tags, self.known))
            self.done.keep(digest, entry["id"])
            self.entries[entry["id"]] = entry
            if added:
                self.say(f"  added “{entry['title']}”{shown(entry)}")
                return "added"
            self.say(f"  in the library already as “{entry['title']}”{shown(entry)}")
            return "there"
        except LibraryError as exc:  # the library's refusal: nothing wrong with the reading
            self.say(f"  failed: {exc}")
            return "failed"
        except FILE_ERRORS as exc:
            self.say(f"  failed: {exc.user_message}")
            return "failed"
        except NotSung as exc:
            self.say(f"  failed: {exc}")
            self.reported(name, report_for_analysis(exc.analysis), files)
            return "failed"
        except Exception as exc:  # noqa: BLE001 - one file that fails mustn't stop the rest
            message = getattr(exc, "user_message", None) or str(exc) or type(exc).__name__
            self.say(f"  failed: {message}")
            stage = "omr" if isinstance(exc, OmrError) else "library_upload"
            if log := getattr(exc, "log", None):
                files["audiveris.log"] = log
            self.reported(name, report_for_exception(exc, stage), files)
            return "failed"

    def reported(self, name: str, report: ErrorReport, files: dict[str, Path]) -> None:
        """Send a report as the server would, saying which file it was about. It must never
        stop the upload."""
        if self.report is None or self.dry_run:
            return
        # Beside the warnings, not in the detail: the same fault in two files is one fault.
        report.warnings.insert(0, f"file: {name} (added by shasheetreader-library)")
        try:
            outcome = self.report(report, {k: v for k, v in files.items() if v.exists()})
        except Exception as exc:  # noqa: BLE001 - Reporter.send catches; belt and braces
            self.say(f"  report not sent: {exc}")
            return
        if outcome.sent:
            how = " and ".join(w for w, done in (("email", outcome.emailed),
                                                 ("Discord", outcome.pinged)) if done)  # fmt: skip
            self.say(f"  reported ({report.error_type}) by {how}")
        else:
            self.say(f"  not reported: {outcome.suppressed or '; '.join(outcome.problems)}")


def shown(entry: dict) -> str:
    tags = entry.get("tags") or []
    return f" · tags: {', '.join(tags)}" if tags else ""


def run(upload: Upload, found: list[Found], jobs: int = 1) -> dict[str, int]:
    upload.start()
    counts = {"added": 0, "reread": 0, "there": 0, "failed": 0}
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for what in pool.map(lambda nf: upload.one(nf[1], nf[0], len(found)),
                             enumerate(found, start=1)):  # fmt: skip
            counts[what] += 1
    return counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="shasheetreader-library",
        description=__doc__.splitlines()[0],
        epilog="Settings come from .env; see the module's notes for the tags it adds.",
    )
    ap.add_argument("paths", type=Path, nargs="+", help="score files, or folders of them")
    ap.add_argument("--tag", action="append", default=[], help="a tag for every score (repeat)")
    ap.add_argument("--title", help="the title, for one file (else from the score or its name)")
    ap.add_argument("--no-folder-tags", action="store_true", help="don't tag scores by folder")
    ap.add_argument("--no-auto-tags", action="store_true", help="don't tag from what scores show")
    ap.add_argument("--again", action="store_true", help="read files added before again")
    ap.add_argument("--dry-run", action="store_true", help="read and show, but add or send nothing")
    ap.add_argument("--no-reports", action="store_true", help="don't email or ping about problems")
    ap.add_argument("--jobs", type=int, default=1, help="files read at once (default 1)")
    args = ap.parse_args(argv)

    try:
        found = find_scores(args.paths)
    except LibraryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not found:
        print("No scores found (PDF, video, MusicXML, MIDI).", file=sys.stderr)
        return 2
    if args.title and len(found) > 1:
        print("error: --title is for one file only.", file=sys.stderr)
        return 2

    from dotenv import find_dotenv, load_dotenv

    # The .env above the folder it's run in, then the repository's: the first one found wins.
    load_dotenv(find_dotenv(usecwd=True))
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    env = {k: os.environ.get(k, "").strip() for k in (
        "SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "LIBRARY_ADMIN_CODE", "LIBRARY_CODE",
        "OMR_TIMEOUT_SECONDS", "OMR_SECONDS_PER_PAGE")}  # fmt: skip

    library = None
    if env["SUPABASE_URL"] and env["SUPABASE_PUBLISHABLE_KEY"]:
        library = Library(env["SUPABASE_URL"], env["SUPABASE_PUBLISHABLE_KEY"],
                          env["LIBRARY_ADMIN_CODE"], env["LIBRARY_CODE"])  # fmt: skip
    elif not args.dry_run:
        print("error: set SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY in .env.", file=sys.stderr)
        return 2
    if library and not env["LIBRARY_ADMIN_CODE"] and not args.dry_run:
        print(
            "Note: without LIBRARY_ADMIN_CODE in .env, each new score pings the owner, and "
            "no tags are added."
        )

    def backend() -> OmrBackend:
        from shasheetreader.omr.audiveris import AudiverisBackend

        return AudiverisBackend(
            timeout_s=float(env["OMR_TIMEOUT_SECONDS"] or 900),
            seconds_per_page=float(env["OMR_SECONDS_PER_PAGE"] or 120),
        )

    lock, report = threading.Lock(), None
    if not args.no_reports and not args.dry_run:
        reporter, sending = Reporter(), threading.Lock()
        if reporter.cfg.email_enabled or reporter.cfg.discord_enabled:

            def report(found: ErrorReport, files: dict[str, Path]) -> ReportOutcome:
                with sending:  # the throttle is shared
                    return reporter.send(found, files)

        else:
            print("Note: problems won't be reported: set BREVO_API_KEY and REPORT_EMAIL_TO, or "
                  "DISCORD_WEBHOOK_URL, in .env.")  # fmt: skip

    def say(line: str) -> None:
        with lock:
            print(line, flush=True)

    upload = Upload(
        library=library,
        backend=backend,
        done=Done(CACHE / "library-uploads.json"),
        tags=[clean_tag(t) for t in args.tag if clean_tag(t)],
        folder_tags=not args.no_folder_tags,
        auto=not args.no_auto_tags,
        again=args.again,
        dry_run=args.dry_run,
        title=args.title,
        say=say,
        report=report,
    )
    if library:
        library.say = say
    try:
        counts = run(upload, found, args.jobs)
    except LibraryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    reread = f"read again {counts['reread']}, " if counts["reread"] else ""
    print(f"{'Would add' if args.dry_run else 'Added'} {counts['added']}, {reread}"
          f"in the library already {counts['there']}, failed {counts['failed']}.")  # fmt: skip
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
