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
    "solo", "solist", "soli", "lead", "descant",
    "company", "co", "ensemble", "tutti",  # a show's chorus: "Company", "Co."
}  # fmt: skip
# Words for a singer that an instrument can have too ("Violin Solo", "Descant Recorder").
WEAK_VOCAL_WORDS = {"solo", "solist", "soli", "lead", "descant"}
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
    "guitar", "guitars", "gtr", "keyboard", "keyboards", "synth", "recorder", "recorders",
    "vc", "vlc", "tambourine",
    "sheet",  # a show's "Lead Sheet": the piano part, with chord symbols
}  # fmt: skip
# What Audiveris names a part it read no label for: no evidence of a singer on its own.
_ENGINE_DEFAULT = {"voice", "voices"}
NAMED_SINGER = 0.85  # confidence of a vocal name without lyrics; lyrics alone give 0.6
STRAY_LYRICS = 0.05  # lyrics on fewer of a staff's notes than this are not its own
# A labelled staff with lyrics under this share of its notes, beside named singers, is an
# instrument that caught some of theirs: a cello read 0.09, horns "in Es" 0.04 at most. Roles
# in a show ("Hermes", "F. 2") and singers OCR misnamed ("Scprano.") read 0.18 and more.
OWN_LYRICS = 0.10
# "S1", "A.II", "Ten.3", etc. — a vocal-section stub plus an index. "B2" also matches.
_SECTION = re.compile(r"^(s|a|t|b|sop|alt|ten|bas)\.?\s*(i{1,3}|iv|\d+)\.?$", re.IGNORECASE)
# OCR reads the strokes of a roman numeral as l, |, ], [ or !: "Sl" is S I, "All" is A II and
# "SI]" is S II. Only after a single section letter, and never a lowercase i, so that names such
# as "Bill" or "Ali" stay names.
_OCR_SECTION = re.compile(r"^([SATBsatb])\.?\s*([Il|!\[\]]{1,3})$")
# OCR reads a 2 after a section letter as Z: "SZ" is S2.
_OCR_TWO = re.compile(r"^([SATBsatb])\.?\s*[Zz]$")
_SECTION_WORD = {"s": "Soprano", "a": "Alto", "t": "Tenor", "b": "Bass"}
_INITIAL = re.compile(r"^([SATBsatb])\.?$")
# A section's word as editions print it, Italian and German too, spelt as singers here read it.
_SPELLED = {
    "soprano": "Soprano", "sopran": "Soprano", "soprani": "Soprano", "mezzo": "Mezzo",
    "alto": "Alto", "alt": "Alto", "alti": "Alto", "contralto": "Alto", "contralti": "Alto",
    "tenor": "Tenor", "tenore": "Tenor", "tenori": "Tenor", "baritone": "Baritone",
    "bariton": "Baritone", "baritono": "Baritone", "baritoni": "Baritone", "bass": "Bass",
    "basso": "Bass", "bassi": "Bass",
}  # fmt: skip
_WORDS = "|".join(sorted(_SPELLED, key=len, reverse=True))
# "Soprano II", "Alto 1": a section's full word and its number, either way of writing it.
_NUMBERED_SECTION = re.compile(rf"^({_WORDS})\.?\s*(i{{1,3}}|iv|\d+)\.?$", re.IGNORECASE)
# "Tenore.", "Basso-.": the word alone, with what OCR or the edition left after it.
_SECTION_WORD_ONLY = re.compile(rf"^({_WORDS})[\s.\-:,]*$", re.IGNORECASE)
_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4}
# After the full word, OCR's l, |, ] and the like can only be a numeral: "Soprano l".
_OCR_NUMBERED = re.compile(
    r"^(soprano|mezzo|alto|tenor|baritone|bass)\.?\s+([Il|!\[\]]{1,3})$", re.IGNORECASE
)


def repaired_section(name: str) -> str | None:
    """ "Soprano 2" for an OCR-garbled section label such as "SI]" or "SZ"; None for any other
    name."""
    cleaned = re.sub(r"\s+", " ", (name or "").strip())
    if found := _OCR_TWO.match(cleaned):
        return f"{_SECTION_WORD[found.group(1).lower()]} 2"
    found = _OCR_SECTION.match(cleaned)
    if not found or _SECTION.match(cleaned):
        return None  # not a section label, or one that already reads fine ("S II")
    return f"{_SECTION_WORD[found.group(1).lower()]} {len(found.group(2))}"


def section_name(name: str) -> str | None:
    """The section a label names, spelt out: "Soprano 2" for "S2", "S. II" or OCR's "SI]",
    "Alto" for "A", "Soprano 1" for "Soprano I" or OCR's "Soprano l". None for any other name.

    Singers see these names, and a score often labels its first system in full and the rest by
    initials, so OCR that misses the first leaves "S" beside "Alto". Numbers are written one
    way, so "Soprano I" and "Alto 2" in one score do not look like different schemes.
    """
    cleaned = re.sub(r"\s+", " ", (name or "").strip())
    if repaired := repaired_section(cleaned):
        return repaired
    if found := _INITIAL.match(cleaned):
        return _SECTION_WORD[found.group(1).lower()]
    if (found := _OCR_NUMBERED.match(cleaned)) and not _NUMBERED_SECTION.match(cleaned):
        return f"{found.group(1).capitalize()} {len(found.group(2))}"
    if found := _SECTION_WORD_ONLY.match(cleaned):  # first: "Soprani" is not "Sopran I"
        return _SPELLED[found.group(1).lower()]
    if found := _SECTION.match(cleaned):
        word = _SECTION_WORD[found.group(1)[0].lower()]
    elif found := _NUMBERED_SECTION.match(cleaned):
        word = _SPELLED[found.group(1).lower()]
    else:
        return None
    index = found.group(2).lower()
    return f"{word} {_ROMAN.get(index) or int(index)}"


def classify(score: Score) -> None:
    """Classify every part in place. Runs rounds, so one part's label can disambiguate another."""
    for part in score.parts:
        written, full = part.name, section_name(part.name)
        if full:
            part.name = full
        _initial_class(part, score)
        if full and full != written:
            part.evidence.append(f"name read as '{written}'")

    # A vocal name is what makes a part a labelled singer; lyrics are often printed only under the
    # top line of a hymn, so a named Alto without lyrics counts as much as a Soprano with them.
    named = [i for i, p in enumerate(score.parts) if _named_singer(p)]
    specific = [i for i in named if _vocal_name(score.parts[i]) not in _ENGINE_DEFAULT]
    if named:
        # A score with named singers: a bare, instrument-named or unknown staff is accompaniment.
        for i, part in enumerate(score.parts):
            if part.kind is PartKind.UNKNOWN:
                part.kind = PartKind.ACCOMPANIMENT
                part.confidence = 0.65
                part.evidence.append("the score has labelled singers, so this is not one")
            elif part.kind is PartKind.VOCAL and not _named_singer(part):
                if not specific:
                    # Staves the engine merely calls "Voice" name no singer, so they cover none:
                    # "I" with lyrics under a "Voice" staff is the tenors and basses.
                    continue
                if named[0] < i < named[-1]:
                    # Accompaniment sits above or below a choir, not inside it: this is a singer
                    # whose label OCR lost (a two-line "Soprano / Alto" read as "mm").
                    part.evidence.append("has lyrics between labelled singers")
                    continue
                below = score.parts[i + 1] if i + 1 < len(score.parts) else None
                if (
                    i == named[-1] + 1
                    and len(part.staff_ids) == 1
                    and below is not None
                    and _named_instrument(below)
                    and len(below.staff_ids) >= 2
                ):
                    # Between the singers and the piano: the lowest singers, whose label OCR
                    # lost, with few lyrics of their own when the words are printed once
                    # between the staves (they go to the staff above).
                    part.evidence.append("has lyrics between the singers and the piano")
                    continue
                if _own_label(part) and _lyric_share(part, score) >= OWN_LYRICS:
                    # A show names its singers by role ("Hermes", "Eur.", "Fate 1") and a
                    # chorus by section; a labelled staff with lyrics of its own is a role.
                    part.evidence.append("labelled, with lyrics of its own")
                    continue
                # A lyric-only guess next to named singers is almost certainly a lyric that got
                # attached to an accompaniment staff by mistake.
                part.kind = PartKind.ACCOMPANIMENT
                part.confidence = 0.55
                part.evidence.append("named singers already cover the voices; downgraded")
            elif (
                specific
                and _vocal_name(part) in _ENGINE_DEFAULT
                and _lyric_share(part, score) < STRAY_LYRICS
                and i > specific[-1]
            ):
                # Audiveris exports a staff it read no label for as "Voice". Below a Soprano and
                # an Alto, one without lyrics is a stray staff: a piano staff whose brace was
                # missed, say. Above them it may be a descant. A syllable or two OCR hung on
                # it from the singers' words is not lyrics of its own.
                part.kind = PartKind.ACCOMPANIMENT
                part.confidence = 0.55
                part.evidence.append("only the engine's default name and no lyrics, beside singers")

    for part in score.vocal_parts():
        if part.name.strip() and not re.search(r"[^\W\d_]", part.name):
            # No letter ("81" for a smudged "S1", "_" for "Alto") is OCR noise, not a label:
            # the singer is named as Audiveris names a staff it read no label for.
            part.evidence.append(f"name read as '{part.name}'")
            part.name = "Voice"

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


def _labels(part: Part) -> list[str]:
    """Name and abbreviation, each once: an abbreviation that repeats the name ("T", "T") is
    still one label."""
    return list(dict.fromkeys(t for t in (part.name.strip(), part.abbreviation.strip()) if t))


def _vocal_name(part: Part) -> str | None:
    return next(
        (hit for label in _labels(part) if (hit := _vocal_hit(_tokens(label), label))), None
    )


def _own_label(part: Part) -> bool:
    """A label of the score's own ("Hermes", "W 5"): a letter, and not the engine's "Voice"."""
    name = part.name.strip()
    return bool(re.search(r"[^\W\d_]", name)) and name.lower() not in _ENGINE_DEFAULT


def _has_lyrics(part: Part, score: Score) -> bool:
    return any(e.lyric for e in score.events if e.part_id == part.part_id)


def _lyric_share(part: Part, score: Score) -> float:
    notes = [e for e in score.events if e.part_id == part.part_id and e.is_sounding]
    return sum(1 for e in notes if e.lyric) / len(notes) if notes else 0.0


def _initial_class(part: Part, score: Score) -> None:
    text = " ".join(_labels(part))
    reasons: list[str] = []

    instrument_hit = _instrument_hit(_tokens(text), text)
    vocal_hit = _vocal_name(part)

    if instrument_hit and (not vocal_hit or vocal_hit in WEAK_VOCAL_WORDS):
        reasons.append(f"name matches '{instrument_hit}'")
        part.kind = PartKind.ACCOMPANIMENT
        part.confidence = 0.9
        part.evidence = reasons
        return

    has_lyrics = _has_lyrics(part, score)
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
