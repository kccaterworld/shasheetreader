"""Decide which parts are vocal and which are piano/instruments (spec §6).

Fully automatic: there is no confirm screen. Evidence runs in rounds so a strong signal in one
part affects the next: if any part is a labelled singer, an unlabelled accompaniment staff is
not promoted to "vocal" just because Audiveris sprinkled a lyric on it.

Fallback (spec §6): if no part can be classified vocal, every part becomes vocal and a warning
is added, which triggers an auto-report with the PDF — a scan Audiveris misread must not
silently drop every singer.
"""

from __future__ import annotations

import re

from shasheetreader.core.model import Part, PartKind, Score

VOCAL_WORDS = {
    "soprano", "sopran", "sopranos", "sopranino", "sopraan",
    "mezzo",
    "alto", "alt", "altos", "contralto", "alti",
    "tenor", "ten", "tenore", "tenors", "tenori", "tenöre",
    "bass", "basso", "bassi", "basses", "baritone", "bar",
    "choir", "chor", "chorus", "coro", "voice", "voices", "vox", "cantus",
    "solo", "solist", "soli",
}  # fmt: skip
# Short, ambiguous labels: valid only when they are the whole name, not inside "Trumpet in B".
VOCAL_INITIALS = {"s", "a", "t", "b"}
INSTRUMENT_WORDS = {
    "piano", "pf", "pfte", "klavier", "cembalo", "harpsichord", "organ", "orgel",
    "accompaniment", "accomp", "continuo", "bc", "cont",
    "violin", "violins", "violino", "violini", "viola", "viole", "violas",
    "violoncello", "cello", "cellos", "violoncelli", "contrabasso", "contrebasse",
    "bass", "basse", "basses",  # context-filtered: only when alone, see _is_vocal_name
    "flute", "flutes", "flauto", "flauti", "flöte", "oboe", "oboi", "oboes",
    "clarinet", "clarinets", "clarinetto", "klarinette",
    "bassoon", "fagott", "fagotto", "fagotti",
    "horn", "corno", "corni", "trompet", "tromba", "trombe", "trumpet", "trombone",
    "tromboni", "trombones", "tuba", "percussion", "timpani", "drums", "harpa", "harp",
}  # fmt: skip
NAMED_SINGER = 0.85  # confidence of a vocal name without lyrics; lyrics alone give 0.6
# "S1", "A.II", "Ten.3", etc. — a vocal-section stub plus an index. "B2" also matches.
_SECTION = re.compile(r"^(s|a|t|b|sop|alt|ten|bas)\.?\s*(i{1,3}|iv|\d+)$", re.IGNORECASE)
# OCR reads the strokes of a roman numeral as l, |, ], [ or !: "Sl" is S I, "All" is A II and
# "SI]" is S II. Only after a single section letter, and never a lowercase i, so that names such
# as "Bill" or "Ali" stay names.
_OCR_SECTION = re.compile(r"^([SATBsatb])\.?\s*([Il|!\[\]]{1,3})$")
_SECTION_WORD = {"s": "Soprano", "a": "Alto", "t": "Tenor", "b": "Bass"}


def repaired_section(name: str) -> str | None:
    """ "Soprano 2" for an OCR-garbled section label such as "SI]"; None for any other name."""
    cleaned = re.sub(r"\s+", " ", (name or "").strip())
    found = _OCR_SECTION.match(cleaned)
    if not found or _SECTION.match(cleaned):
        return None  # not a section label, or one that already reads fine ("S II")
    return f"{_SECTION_WORD[found.group(1).lower()]} {len(found.group(2))}"


def classify(score: Score) -> None:
    """Classify every part in place. Runs rounds, so one part's label can disambiguate another."""
    for part in score.parts:
        garbled, repaired = part.name, repaired_section(part.name)
        if repaired:
            part.name = repaired
        _initial_class(part, score)
        if repaired:
            part.evidence.append(f"name read as '{garbled}'")

    # A vocal name is what makes a part a labelled singer; lyrics are often printed only under the
    # top line of a hymn, so a named Alto without lyrics counts as much as a Soprano with them.
    any_singer = any(_named_singer(p) for p in score.parts)
    if any_singer:
        # A score with named singers: a bare, instrument-named or unknown staff is accompaniment.
        for part in score.parts:
            if part.kind is PartKind.UNKNOWN:
                part.kind = PartKind.ACCOMPANIMENT
                part.confidence = 0.65
                part.evidence.append("the score has labelled singers, so this is not one")
            elif part.kind is PartKind.VOCAL and not _named_singer(part):
                # A lyric-only guess next to named singers is almost certainly a lyric that got
                # attached to an accompaniment staff by mistake.
                part.kind = PartKind.ACCOMPANIMENT
                part.confidence = 0.55
                part.evidence.append("named singers already cover the voices; downgraded")

    if not score.vocal_parts() and score.parts:
        # Spec §6 fallback is for staves that could not be classified. A part named after an
        # instrument *was* classified, so it stays out; everything else becomes vocal.
        uncertain = [p for p in score.parts if not _named_instrument(p)]
        for part in uncertain:
            part.kind = PartKind.VOCAL
            part.confidence = 0.0
            part.evidence.append("fallback: no part had enough evidence to classify")
        if uncertain:
            score.warnings.append("classification_fallback: unclassified parts treated as vocal")
        else:
            score.warnings.append("no_vocal_parts: every part is a named instrument")


def _named_singer(part: Part) -> bool:
    return part.kind is PartKind.VOCAL and (part.confidence or 0) >= NAMED_SINGER


def _named_instrument(part: Part) -> bool:
    return part.kind is PartKind.ACCOMPANIMENT and (part.confidence or 0) >= 0.9


def _initial_class(part: Part, score: Score) -> None:
    text = f"{part.name} {part.abbreviation}".strip()
    tokens = _tokens(text)
    reasons: list[str] = []

    instrument_hit = _instrument_hit(tokens, text)
    vocal_hit = _vocal_hit(tokens, text)

    if instrument_hit and not vocal_hit:
        reasons.append(f"name matches '{instrument_hit}'")
        part.kind = PartKind.ACCOMPANIMENT
        part.confidence = 0.9
        part.evidence = reasons
        return

    has_lyrics = any(e.lyric for e in score.events if e.part_id == part.part_id)
    if vocal_hit:
        reasons.append(f"name matches '{vocal_hit}'")
    if has_lyrics:
        reasons.append("has lyrics")

    two_staves = len(part.staff_ids) >= 2
    if vocal_hit:
        part.kind = PartKind.VOCAL
        part.confidence = 0.9 if has_lyrics else NAMED_SINGER
    elif has_lyrics and not two_staves:
        part.kind = PartKind.VOCAL
        part.confidence = 0.6  # lyrics alone are a weak signal; the second round may revisit
    elif two_staves:
        reasons.append("two staves and no vocal name")
        part.kind = PartKind.ACCOMPANIMENT
        part.confidence = 0.6
    else:
        part.kind = PartKind.UNKNOWN
        part.confidence = 0.2
        if not reasons:
            reasons.append("no name, lyric or staff-count evidence")
    part.evidence = reasons


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[A-Za-zÀ-ÿ]+", text) if t]


def _instrument_hit(tokens: list[str], text: str) -> str | None:
    for token in tokens:
        lowered = token.lower()
        if lowered in INSTRUMENT_WORDS:
            return lowered
    return None


def _vocal_hit(tokens: list[str], text: str) -> str | None:
    """A full vocal word, or a bare section label like 'S1'."""
    for token in tokens:
        lowered = token.lower()
        if lowered in VOCAL_WORDS:
            return lowered
    if len(tokens) == 1 and tokens[0].lower() in VOCAL_INITIALS:
        return tokens[0].lower()
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if _SECTION.match(cleaned):
        return cleaned.lower()
    return None
