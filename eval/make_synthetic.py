"""Build a typeset PDF corpus with exact MusicXML ground truth from music21's Bach chorales.

Each chorale yields three layouts:
  open    - S, A, T, B on four staves
  closed  - S+A on a treble staff, T+B on a bass staff (two voices per staff)
  piano   - open SATB plus a piano reduction on a braced grand staff

The ground-truth MusicXML is written first, then rendered to PDF by Verovio, so the PDF and
the ground truth always describe the same music.

Usage: uv run --group eval python eval/make_synthetic.py [--count N] [--out DIR]
"""

from __future__ import annotations

import argparse
import copy
from pathlib import Path

import cairosvg
import pymupdf
import verovio
from music21 import clef, corpus, layout, metadata, stream

SATB = ["Soprano", "Alto", "Tenor", "Bass"]


def pick_chorales(count: int) -> list[str]:
    picked = []
    for path in corpus.getComposer("bach"):
        if len(picked) == count:
            break
        if path.suffix not in (".mxl", ".xml"):
            continue
        score = corpus.parse(path)
        if [p.partName for p in score.parts] == SATB:
            picked.append(path.stem)
    return picked


def open_layout(src: stream.Score) -> stream.Score:
    score = stream.Score()
    for part in src.parts:
        score.insert(0, copy.deepcopy(part))
    return score


def _voice_from(measure: stream.Measure, voice_id: str, stem: str, keep_lyrics: bool):
    v = stream.Voice(id=voice_id)
    for el in measure.notesAndRests:
        el = copy.deepcopy(el)
        if el.isNote or el.isChord:
            el.stemDirection = stem
            if not keep_lyrics:
                el.lyrics = []
        v.insert(el.offset, el)
    return v


def _merge_two(upper: stream.Part, lower: stream.Part, name: str, staff_clef) -> stream.Part:
    part = stream.Part()
    part.partName = name
    for i, (mu, ml) in enumerate(
        zip(
            upper.getElementsByClass(stream.Measure),
            lower.getElementsByClass(stream.Measure),
            strict=True,
        )
    ):
        m = stream.Measure(number=mu.number)
        m.paddingLeft = mu.paddingLeft
        if i == 0:
            m.insert(0, staff_clef)
        for attr in ("keySignature", "timeSignature"):
            if getattr(mu, attr) is not None:
                m.insert(0, copy.deepcopy(getattr(mu, attr)))
        m.insert(0, _voice_from(mu, "1", "up", keep_lyrics=True))
        m.insert(0, _voice_from(ml, "2", "down", keep_lyrics=False))
        m.leftBarline = copy.deepcopy(mu.leftBarline)
        m.rightBarline = copy.deepcopy(mu.rightBarline)
        part.append(m)
    return part


def closed_layout(src: stream.Score) -> stream.Score:
    s, a, t, b = src.parts
    score = stream.Score()
    score.insert(0, _merge_two(s, a, "Soprano Alto", clef.TrebleClef()))
    score.insert(0, _merge_two(t, b, "Tenor Bass", clef.BassClef()))
    return score


def _reduction(parts: list[stream.Part], staff_clef) -> stream.PartStaff:
    chords = stream.Score([copy.deepcopy(p) for p in parts]).chordify()
    staff = stream.PartStaff()
    for i, m in enumerate(chords.getElementsByClass(stream.Measure)):
        m = copy.deepcopy(m)
        for n in m.recurse().notes:
            n.lyrics = []
        if i == 0:
            for c in m.getElementsByClass(clef.Clef):
                m.remove(c)
            m.insert(0, staff_clef)
        staff.append(m)
    return staff


def piano_layout(src: stream.Score) -> stream.Score:
    score = open_layout(src)
    s, a, t, b = src.parts
    rh = _reduction([s, a], clef.TrebleClef())
    lh = _reduction([t, b], clef.BassClef())
    rh.partName = "Piano"
    score.insert(0, rh)
    score.insert(0, lh)
    score.insert(0, layout.StaffGroup([rh, lh], name="Piano", symbol="brace"))
    return score


def render_pdf(musicxml: Path, pdf: Path) -> int:
    # MuPDF draws Verovio's SVG as blank pages, so cairosvg does the SVG -> PDF step.
    tk = verovio.toolkit()
    tk.setOptions({"pageWidth": 2100, "pageHeight": 2970, "scale": 40, "footer": "none"})
    if not tk.loadFile(str(musicxml)):
        raise RuntimeError(f"Verovio could not load {musicxml}")
    out = pymupdf.open()
    for page in range(1, tk.getPageCount() + 1):
        out.insert_pdf(
            pymupdf.open("pdf", cairosvg.svg2pdf(bytestring=tk.renderToSVG(page).encode()))
        )
    out.save(pdf)
    return out.page_count


LAYOUTS = {"open": open_layout, "closed": closed_layout, "piano": piano_layout}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--count", type=int, default=3)
    ap.add_argument("--out", type=Path, default=Path("eval/corpus/synthetic"))
    args = ap.parse_args()

    for name in pick_chorales(args.count):
        src = corpus.parse(f"bach/{name}")
        for layout_name, build in LAYOUTS.items():
            stem = args.out / f"{name.replace('.', '_')}_{layout_name}"
            stem.parent.mkdir(parents=True, exist_ok=True)
            gt = stem.with_suffix(".musicxml")
            score = build(src)
            score.metadata = metadata.Metadata(
                title=f"Chorale {name.upper()}", composer="J. S. Bach"
            )
            score.write("musicxml", fp=gt)
            pages = render_pdf(gt, stem.with_suffix(".pdf"))
            print(f"{stem.name}: {pages} page(s)")


if __name__ == "__main__":
    main()
