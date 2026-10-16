"""Fetch free-licensed choral scores (LilyPond-engraved PDF + .ly + MIDI) from the Mutopia Project.

  list      crawl the Mutopia listing for an instrument and write a candidate manifest
  download  fetch the files for chosen manifest ids into eval/corpus/mutopia/<id>/

Only single-file pieces are considered (multi-movement works ship as zips). Every piece keeps
its license and attribution in meta.json; Mutopia licenses are Public Domain, CC BY or CC BY-SA.

Usage:
  uv run --group eval python eval/fetch_mutopia.py list [--instrument Choir]
  uv run --group eval python eval/fetch_mutopia.py download ID [ID ...]
"""

from __future__ import annotations

import argparse
import html
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://www.mutopiaproject.org/cgibin/"
ROOT = Path(__file__).resolve().parent
MANIFEST = ROOT / "corpus/mutopia/candidates.json"
USER_AGENT = "shasheetreader-eval/0.1 (choral OMR test corpus; polite single-threaded crawl)"


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read()
    time.sleep(1.0)  # be gentle with a volunteer-run site
    return data


def _cells(row: str) -> list[str]:
    return [
        html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
        for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
    ]


def parse_listing(page: str) -> list[dict]:
    pieces = []
    for block in re.split(r'<table class="table-bordered result-table">', page)[1:]:
        rows = re.findall(r"<tr>(.*?)</tr>", block, re.S)
        if len(rows) < 3:
            continue
        title, composer, opus, poet = (_cells(rows[0]) + [""] * 4)[:4]
        instruments, date, style = (_cells(rows[1]) + [""] * 3)[:3]
        source, license_, *_ = _cells(rows[2]) + ["", ""]
        mid = re.search(r"piece-info\.cgi\?id=(\d+)", block)
        links = dict.fromkeys(("pdf", "ly", "mid"))
        for href in re.findall(r'href="(https://www\.mutopiaproject\.org/ftp/[^"]+)"', block):
            if href.endswith("-a4.pdf"):
                links["pdf"] = href
            elif href.endswith(".ly"):
                links["ly"] = href
            elif href.endswith(".mid"):
                links["mid"] = href
        if not (mid and all(links.values())):
            continue  # zipped multi-file piece or missing a format
        pieces.append(
            {
                "id": int(mid.group(1)),
                "title": title,
                "composer": composer.removeprefix("by ").strip(),
                "opus": opus,
                "lyricist": poet,
                "instruments": instruments.removeprefix("for ").strip(),
                "style": style,
                "source": source,
                "license": license_,
                "info": f"{BASE}piece-info.cgi?id={mid.group(1)}",
                **links,
            }
        )
    return pieces


def cmd_list(instrument: str) -> None:
    pieces, start = [], 0
    while True:
        query = urllib.parse.urlencode({"startat": start, "Instrument": instrument})
        page = _get(f"{BASE}make-table.cgi?{query}").decode("utf-8", "replace")
        found = parse_listing(page)
        pieces.extend(found)
        if f"startat={start + 10}" not in page:
            break
        start += 10
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    existing = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else []
    by_id = {p["id"]: p for p in existing} | {p["id"]: p for p in pieces}
    MANIFEST.write_text(json.dumps(sorted(by_id.values(), key=lambda p: p["id"]), indent=1))
    print(f"{len(pieces)} single-file pieces for {instrument!r}; manifest has {len(by_id)}")
    for p in pieces:
        print(f"{p['id']:5}  {p['instruments'][:34]:34}  {p['license'][:28]:28}  "
              f"{p['composer'][:22]:22}  {p['title'][:40]}")  # fmt: skip


def cmd_download(ids: list[int]) -> None:
    pieces = {p["id"]: p for p in json.loads(MANIFEST.read_text())}
    for pid in ids:
        p = pieces[pid]
        dest = ROOT / "corpus/mutopia" / str(pid)
        dest.mkdir(parents=True, exist_ok=True)
        for kind in ("pdf", "ly", "mid"):
            target = dest / f"score.{kind}"
            if not target.exists():
                target.write_bytes(_get(p[kind]))
        (dest / "meta.json").write_text(json.dumps(p, indent=1, ensure_ascii=False))
        print(f"{pid}: {p['composer']} - {p['title']} ({p['license']})")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("--instrument", default="Choir")
    dl = sub.add_parser("download")
    dl.add_argument("ids", nargs="+", type=int)
    args = ap.parse_args()
    if args.cmd == "list":
        cmd_list(args.instrument)
    else:
        cmd_download(args.ids)


if __name__ == "__main__":
    main()
