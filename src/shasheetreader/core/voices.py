"""Group vocal events into singing lines, one Voice per MIDI pair (spec §7).

Measured on the 37 Audiveris outputs in the eval runs, three things drive the rules here:

1. Nearly every closed-SATB staff comes back as two real voices plus one or two "artifact"
   voices of 1-20 notes — notes the engine could not attach. Those are not singers. Each
   artifact note is handed to the main voice that is silent at that moment (a voice sings one
   note at a time), or failing that the nearest in pitch.
2. Chords inside one voice are rare (at most 8 per voice). A voice is split into two full-length
   lines only when chords are a real share of it: mostly chords means two singers sharing stems
   (closed SATB), some chords means divisi (S1/S2). Outside the chords both lines carry the
   unison note, as spec §7 requires. A handful of chords stays as chords, with a warning.
   Scans and closed-score editions mix the two notations on one staff: chords where the
   singers' rhythms agree, a voice each where they part. When three pitches rarely start
   together there, the staff is two singers, read measure by measure, not each voice split
   apart.
3. Mutopia and many editions label every staff "Voice". With four lines over vocal parts that
   have no singer names, the lines are named Soprano, Alto, Tenor, Bass from the top down.

Explicit MusicXML voice IDs are trusted as the starting assignment (spec §7 strategy, step 1).
"""

from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from dataclasses import replace
from fractions import Fraction

from shasheetreader.core.model import Event, Part, PartKind, Score, Voice

ARTIFACT_SHARE = 0.25  # a voice under a quarter of its part's biggest voice is an artifact
DIVISI_MIN_CHORDS = 4
DIVISI_MIN_SHARE = 0.10  # of a voice's onsets that are chords, to split it into two lines
SHARED_STEM_SHARE = 0.5  # above this, the two lines are two singers, not a divisi
SATB = ("Soprano", "Alto", "Tenor", "Bass")
GENERIC_NAMES = {"", "voice", "voices", "choir", "chor", "chorus", "coro", "vox", "singers"}
_NAMED = re.compile(r"(sopran|alt|ten|bass|bar|mezzo|contralto)", re.IGNORECASE)
_WOMEN = re.compile(r"(sopran|alt|mezzo|contralto)", re.IGNORECASE)
_MEN = re.compile(r"(ten|bass|bar)", re.IGNORECASE)


def assign_voices(score: Score) -> None:
    """Fill `score.voices` and rewrite vocal events' `voice_id`s to the final lines."""
    vocal = [p for p in score.parts if p.kind is PartKind.VOCAL]
    voices: list[Voice] = []
    all_lines: list[tuple[Part, _Line]] = []
    for part in vocal:
        events = [e for e in score.events if e.part_id == part.part_id and e.is_sounding]
        if not events:
            continue
        main, absorbed = _absorb_artifacts(events)
        lines = []
        if _two_singers(part, main, events):
            lines = _two_singer_lines(main, events)
        else:
            for voice_id in main:
                lines.extend(_split_chords(voice_id, [e for e in events if e.voice_id == voice_id]))
        # Highest first, so names and numbering follow the score from the top down.
        lines.sort(key=lambda line: -line.median)
        for line in lines:
            voice = Voice(
                voice_id=line.voice_id,
                name="",
                part_id=part.part_id,
                staff_ids=sorted({e.staff_id for e in line.events}),
                method=line.method,
                confidence=line.confidence,
                divisi_of=None,
                warnings=list(line.warnings),
            )
            if absorbed.get(line.source_id):
                voice.notes.append(
                    f"took {absorbed[line.source_id]} notes the engine left in a separate voice"
                )
            voices.append(voice)
            line.voice = voice
            for event in line.events:
                event.voice_id = line.voice_id
            all_lines.append((part, line))

    # Events of the vocal parts are now exactly the lines' events (splits made copies).
    vocal_ids = {p.part_id for p in vocal}
    kept = [e for e in score.events if e.part_id not in vocal_ids or not e.is_sounding]
    for _, line in all_lines:
        kept.extend(line.events)
    score.events = sorted(kept, key=lambda e: (e.onset, e.part_id, e.voice_id))
    _name_lines(score, vocal, all_lines)
    score.voices = voices
    _sing_in_unison(score)


# Words over one staff that the whole choir sings: "All - unis.", "SATB unison", "Tutti".
_EVERYONE = re.compile(r"\b(all|tutti|satb|everyone|full choir)\b", re.IGNORECASE)
_SOLOIST = re.compile(r"\bsol(o|i|ist)", re.IGNORECASE)


def _sing_in_unison(score: Score) -> None:
    """Where the whole choir sings one staff, the score prints only that staff, marked "All -
    unis." or "SATB unison", and leaves the others out of the system. The other sections take
    its top line there, from the marking until another staff is printed: men an octave below a
    women's staff, women an octave above a men's. Where another staff is printed, even one of
    rests, the words are that section's ("Tutti" after its soloist), and nobody else's. A
    soloist's line, and one not named for a section, keep their silence."""
    vocal = score.vocal_parts()
    copies: list[Event] = []
    for direction in score.directions:
        others = [p for p in vocal if p.part_id != direction.part_id]
        own = [v for v in score.voices if v.part_id == direction.part_id]
        if not (own and others and _EVERYONE.search(direction.text)):
            continue
        start = stop = direction.measure
        while stop < len(score.measures) and all(stop in p.unprinted for p in others):
            stop += 1
        if stop == start:
            continue
        begin, end = score.measures[start].start, score.measures[stop - 1].end
        source = own[0]  # the highest line on the staff: the tune
        line = [e for e in score.events if e.voice_id == source.voice_id and e.is_sounding
                and begin <= e.onset < end]  # fmt: skip
        for voice in score.voices:
            shift = _octaves(source.name, voice.name)
            if voice.part_id == direction.part_id or _SOLOIST.search(voice.name) or shift is None:
                continue
            if any(c.voice_id == voice.voice_id and begin <= c.onset < end for c in copies):
                continue  # already given this stretch by an earlier marking
            copies += [
                replace(e, voice_id=voice.voice_id, part_id=voice.part_id,
                        staff_id=voice.staff_ids[0] if voice.staff_ids else e.staff_id,
                        pitch=replace(e.pitch, octave=e.pitch.octave + shift))
                for e in line if e.pitch
            ]  # fmt: skip
            first, last = score.measures[start].number, score.measures[stop - 1].number
            octave = {-1: " an octave lower", 1: " an octave higher"}.get(shift, "")
            voice.warnings.append(
                f"sings the {source.name} line{octave} in measures {first}-{last}, where the"
                f' score prints one staff for everyone ("{direction.text}")'
            )
    if copies:
        score.events = sorted(score.events + copies, key=lambda e: (e.onset, e.part_id, e.voice_id))


def _octaves(source: str, singer: str) -> int | None:
    """Octaves between where a line is written for source and where singer sings it: men sing
    a women's staff an octave down. None where either is not named for a section."""

    def men(name: str) -> bool | None:
        is_men, is_women = bool(_MEN.search(name)), bool(_WOMEN.search(name))
        return is_men if is_men != is_women else None

    a, b = men(source), men(singer)
    if a is None or b is None:
        return None
    return int(a) - int(b)


class _Line:
    def __init__(self, voice_id, source_id, events, method, confidence, warnings, role=""):
        self.voice_id = voice_id
        self.source_id = source_id
        self.events = events
        self.method = method
        self.confidence = confidence
        self.warnings = warnings
        self.role = role  # "upper"/"lower" when split from chords
        self.voice: Voice | None = None
        pitches = [e.pitch.midi for e in events if e.pitch]
        self.median = statistics.median(pitches) if pitches else 60.0


def _absorb_artifacts(events: list[Event]) -> tuple[list[str], dict[str, int]]:
    """Pick the part's real voices and move every artifact note into one of them."""
    by_voice: dict[str, list[Event]] = defaultdict(list)
    for e in events:
        by_voice[e.voice_id].append(e)
    biggest = max(len(v) for v in by_voice.values())
    main = [vid for vid, evs in by_voice.items() if len(evs) >= ARTIFACT_SHARE * biggest]
    absorbed: dict[str, int] = defaultdict(int)
    for vid, evs in by_voice.items():
        if vid in main:
            continue
        for e in evs:
            target = _best_home(e, main, by_voice)
            e.voice_id = target
            by_voice[target].append(e)
            absorbed[target] += 1
    return main, absorbed


def _best_home(event: Event, main: list[str], by_voice: dict[str, list[Event]]) -> str:
    """The main voice that is silent here, else the one whose nearby notes are closest in pitch."""

    def busy(vid: str) -> bool:
        return any(o.onset <= event.onset < o.end for o in by_voice[vid] if o is not event)

    def distance(vid: str) -> float:
        near = sorted(by_voice[vid], key=lambda o: abs(o.onset - event.onset))[:3]
        if not near:
            return 99.0
        return statistics.mean(abs(o.pitch.midi - event.pitch.midi) for o in near)

    free = [vid for vid in main if not busy(vid)]
    return min(free or main, key=distance)


def _split_chords(voice_id: str, events: list[Event]) -> list[_Line]:
    """One line, or two when chords make up enough of the voice (divisi or shared stems)."""
    by_onset: dict[Fraction, list[Event]] = defaultdict(list)
    for e in events:
        by_onset[e.onset].append(e)
    chords = sum(1 for group in by_onset.values() if len({e.pitch.midi for e in group}) > 1)
    share = chords / len(by_onset) if by_onset else 0.0

    if chords < DIVISI_MIN_CHORDS or share < DIVISI_MIN_SHARE:
        kept = "1 chord kept as a chord" if chords == 1 else f"{chords} chords kept as chords"
        warnings = [f"{kept} in one line"] if chords else []
        return [_Line(voice_id, voice_id, events, "musicxml-voice-id", 0.9, warnings)]

    upper: list[Event] = []
    lower: list[Event] = []
    for group in by_onset.values():
        ordered = sorted(group, key=lambda e: -e.pitch.midi)
        if len({e.pitch.midi for e in ordered}) == 1:
            # Unison: both lines sing it (spec §7 "a unison note goes to both voices").
            upper.append(replace(ordered[0], voice_id=f"{voice_id}:1"))
            lower.append(replace(ordered[0], voice_id=f"{voice_id}:2"))
            continue
        upper.append(replace(ordered[0], voice_id=f"{voice_id}:1"))
        lower.append(replace(ordered[-1], voice_id=f"{voice_id}:2"))
        for middle in ordered[1:-1]:  # a third note goes to whichever line it sits nearer
            target = upper if middle.pitch.midi - ordered[-1].pitch.midi > (
                ordered[0].pitch.midi - middle.pitch.midi) else lower  # fmt: skip
            suffix = ":1" if target is upper else ":2"
            target.append(replace(middle, voice_id=f"{voice_id}{suffix}"))
    method = "shared-stem split" if share >= SHARED_STEM_SHARE else "divisi split"
    confidence = 0.8 if share >= SHARED_STEM_SHARE else 0.7
    note = f"{chords} of {len(by_onset)} onsets were chords; split into two full-length lines"
    return [
        _Line(f"{voice_id}:1", voice_id, upper, method, confidence, [note], role="upper"),
        _Line(f"{voice_id}:2", voice_id, lower, method, confidence, [note], role="lower"),
    ]


def _two_singers(part: Part, main: list[str], events: list[Event]) -> bool:
    """A staff of two singers that the engine wrote partly as chords, partly as two voices.

    Closed-score editions share stems where the two singers' rhythms agree and give each a
    voice where they part; the engine's voices follow the notation, so splitting each voice's
    chords on its own makes three or four lines of two singers. The staff holds two singers
    when three pitches rarely start together. (A real divisi under a soprano starts three.)
    Three that merely sound together say little: on a scan, a note misread as too long
    overlaps the next ones, and pure two-singer hymns read that way at up to 17% of onsets.
    """
    if len(main) < 2 or len(part.staff_ids) != 1:
        return False
    by_voice: dict[str, dict[Fraction, set[int]]] = defaultdict(lambda: defaultdict(set))
    for e in events:
        by_voice[e.voice_id][e.onset].add(e.pitch.midi)
    chordy = any(
        (chords := sum(1 for ps in by_voice[v].values() if len(ps) > 1)) >= DIVISI_MIN_CHORDS
        and chords >= DIVISI_MIN_SHARE * len(by_voice[v])
        for v in main
    )
    if not chordy:
        return False
    starting: dict[Fraction, set[int]] = defaultdict(set)
    for e in events:
        starting[e.onset].add(e.pitch.midi)
    thick = sum(1 for pitches in starting.values() if len(pitches) >= 3)
    return thick < DIVISI_MIN_SHARE * len(starting)


def _two_singer_lines(main: list[str], events: list[Event]) -> list[_Line]:
    """Upper and lower singer of a two-singer staff, read measure by measure.

    Where one voice carries the measure, its chords are both singers (top and bottom note) and
    its single notes are sung by both. Where several voices share it, the highest is the upper
    singer and the lowest the lower; one in between joins the nearer.
    """
    base = main[0]
    by_measure: dict[int, dict[str, list[Event]]] = defaultdict(lambda: defaultdict(list))
    for e in events:
        by_measure[e.measure][e.voice_id].append(e)
    upper: list[Event] = []
    lower: list[Event] = []

    def onset_groups(evs: list[Event]) -> list[list[Event]]:
        groups: dict[Fraction, list[Event]] = defaultdict(list)
        for e in evs:
            groups[e.onset].append(e)
        return [sorted(g, key=lambda e: -e.pitch.midi) for _, g in sorted(groups.items())]

    for measure in sorted(by_measure):
        voices = by_measure[measure]
        present = [v for v in main if voices.get(v)]
        if len(present) == 1:
            for group in onset_groups(voices[present[0]]):
                upper.append(replace(group[0], voice_id=f"{base}:1"))
                lower.append(replace(group[-1], voice_id=f"{base}:2"))
            continue
        mean = {v: statistics.mean(e.pitch.midi for e in voices[v]) for v in present}
        high, low = max(present, key=mean.get), min(present, key=mean.get)
        for v in present:
            to_upper = v == high or (v != low and mean[high] - mean[v] < mean[v] - mean[low])
            for group in onset_groups(voices[v]):
                if to_upper:
                    upper.append(replace(group[0], voice_id=f"{base}:1"))
                else:
                    lower.append(replace(group[-1], voice_id=f"{base}:2"))
    note = f"voices {', '.join(main)} and their chords read as two singers, measure by measure"
    return [
        _Line(f"{base}:1", base, upper, "two-singer staff", 0.75, [note], role="upper"),
        _Line(f"{base}:2", base, lower, "two-singer staff", 0.75, [note], role="lower"),
    ]


def _singers(lines: list[tuple[Part, _Line]]) -> list[list[tuple[Part, _Line]]]:
    """Group lines into singers: a divisi pair is one singer split in two, top-down order."""
    groups: dict[tuple[str, str], list[tuple[Part, _Line]]] = {}
    for part, line in lines:
        key = (part.part_id, line.source_id if line.method == "divisi split" else line.voice_id)
        groups.setdefault(key, []).append((part, line))
    return list(groups.values())


_SECTION_NUMBER = re.compile(r"(Soprano|Mezzo|Alto|Tenor|Baritone|Bass) ([12])")


def _other_number(found: re.Match[str], vocal: list[Part]) -> bool:
    """Whether a part is named for the section's other number ("Soprano 2" for "Soprano 1")."""
    other = f"{found.group(1)} {3 - int(found.group(2))}"
    return any(p.name.strip() == other for p in vocal)


def _from_neighbours(vocal: list[Part], lines: list[tuple[Part, _Line]]) -> dict[str, str]:
    """Names for unlabelled staves beside numbered ones: in SSAA, OCR may keep "Soprano 1" and
    "Alto 2" and lose the two labels between them, which are Soprano 2 and Alto 1.

    A staff right below "X 1" is "X 2", one right above "X 2" is "X 1", when no staff has that
    name and the numbered staff holds one line (one with two holds both numbers).

    Likewise in SSA, "Alto" lost under "Soprano I / Soprano II": a staff right below the
    sopranos, singing lower, with no altos named and nothing but men or nobody below it, is the
    altos'.
    """
    names = [p.name.strip() for p in vocal]
    on = Counter(part.part_id for part, _ in lines)
    median = {
        part.part_id: statistics.median(ln.median for p, ln in lines if p.part_id == part.part_id)
        for part in vocal
        if on[part.part_id]
    }
    out: dict[str, str] = {}
    for i, part in enumerate(vocal):
        if names[i].lower() not in GENERIC_NAMES:
            continue
        for j, number in ((i - 1, "1"), (i + 1, "2")):
            found = _SECTION_NUMBER.fullmatch(names[j]) if 0 <= j < len(names) else None
            other = found and f"{found.group(1)} {3 - int(number)}"
            if found and found.group(2) == number and on[vocal[j].part_id] == 1:
                if other not in names:
                    names[i] = out[part.part_id] = other
                    break
        else:
            above = vocal[i - 1] if i else None
            below = names[i + 1] if i + 1 < len(names) else ""
            if (
                above is not None
                and re.match(r"sopran", names[i - 1], re.IGNORECASE)
                and not any(re.search(r"alt|contralto|mezzo", n, re.IGNORECASE) for n in names)
                and (not below or _MEN.search(below))
                and part.part_id in median
                and above.part_id in median
                and median[part.part_id] < median[above.part_id]
            ):
                names[i] = out[part.part_id] = "Alto"
    return out


def _name_lines(score: Score, vocal: list[Part], lines: list[tuple[Part, _Line]]) -> None:
    """Name every line, guaranteeing unique names (they become MIDI file names).

    Four singers over generically labelled parts become Soprano, Alto, Tenor, Bass; a named
    part keeps its name ("Soprano/Alto" on one staff is split into its two words); a divisi
    singer's lines become "<name> 1" and "<name> 2" ("Voice 3a" and "Voice 3b" when the name
    already ends in a number).
    """
    order = {p.part_id: i for i, p in enumerate(score.parts)}
    singers = sorted(_singers(lines), key=lambda g: (order[g[0][0].part_id], -g[0][1].median))
    generic = all(p.name.strip().lower() in GENERIC_NAMES for p in vocal)
    inferred = {} if generic else _from_neighbours(vocal, lines)

    names: list[str] = []
    if generic and len(singers) == 4:
        names = list(SATB)
    else:
        per_part: dict[str, list[list[tuple[Part, _Line]]]] = defaultdict(list)
        for singer in singers:
            per_part[singer[0][0].part_id].append(singer)
        for singer in singers:
            part = singer[0][0]
            siblings = per_part[part.part_id]
            base = (
                inferred.get(part.part_id)
                or part.name.strip()
                or part.abbreviation.strip()
                or part.part_id
            )
            if base.isupper() and _NAMED.search(base):
                base = base.title()  # "SOPRANO 1", as some editions print it, is Soprano 1
            base = re.sub(r"^\((.+)\)$", r"\1", base)  # "(Solo)", as an edition may bracket it
            words = [w for w in re.split(r"[\s/,&+]+", base) if _NAMED.match(w)]
            both = _SECTION_NUMBER.fullmatch(base)
            if len(siblings) == 1:
                names.append(base)
            elif len(words) == len(siblings):
                names.append(words[siblings.index(singer)])
            elif len(siblings) == 2 and both and not _other_number(both, vocal):
                # "Soprano I" over "Soprano II", read as one of them (see below).
                names.append(f"{both.group(1)} {siblings.index(singer) + 1}")
            else:
                rank = siblings.index(singer) + 1  # "Soprano 2" has 2a and 2b, as a divisi does
                names.append(f"{base}{chr(96 + rank)}" if base[-1:].isdigit() else f"{base} {rank}")
    closed = [] if generic and len(singers) == 4 else _closed_satb(singers, _clefs(score))
    in_closed = {part_id for pair in closed for part_id in pair}
    if generic and len(singers) != 4:
        # E.g. three lines on staves called "Voice": number them top-down, leaving out those
        # named as closed SATB below. A solo staff above them is then just "Voice".
        rest = [i for i, s in enumerate(singers) if s[0][0].part_id not in in_closed]
        for n, i in enumerate(rest, 1):
            names[i] = "Voice" if len(rest) == 1 else f"Voice {n}"

    taken = set(names) | {inferred.get(p.part_id, p.name.strip()) for p in vocal}
    for singer, name in zip(singers, _unique(names), strict=True):
        if len(singer) == 1:
            singer[0][1].voice.name = name
            continue
        # A staff labelled "Soprano I" over "Soprano II" is read as one of them: with no other
        # staff for the other number, its two lines are both.
        both = _SECTION_NUMBER.fullmatch(name)
        if both and f"{both.group(1)} {3 - int(both.group(2))}" in taken:
            both = None
        for rank, (_, line) in enumerate(sorted(singer, key=lambda pl: -pl[1].median), 1):
            # "Alto" splits into "Alto 1" and "Alto 2"; a numbered "Voice 3" into "Voice 3a/3b".
            if both:
                line.voice.name, line.voice.divisi_of = f"{both.group(1)} {rank}", both.group(1)
                continue
            line.voice.name = f"{name}{chr(96 + rank)}" if name[-1:].isdigit() else f"{name} {rank}"
            line.voice.divisi_of = name
    # Closed SATB: each staff's lines, high to low, are Soprano and Alto, Tenor and Bass, whether
    # the staff was read as two singers or as one singer's divisi.
    for upper_id, lower_id in closed:
        for part_id, words in ((upper_id, SATB[:2]), (lower_id, SATB[2:])):
            on_staff = sorted(
                (ln for p, ln in lines if p.part_id == part_id), key=lambda ln: -ln.median
            )
            for line, word in zip(on_staff, words, strict=True):
                line.voice.name, line.voice.divisi_of = word, None
                line.voice.method += " + closed-SATB naming"
    # Numbering a divisi can repeat another singer's name ("Voice" -> "Voice 1" beside a
    # "Voice 1" of its own): names become file names, so they are made unique once more.
    named = [line for singer in singers for _, line in sorted(singer, key=lambda pl: -pl[1].median)]
    for line, name in zip(named, _unique([line.voice.name for line in named]), strict=True):
        line.voice.name = name
    if generic and len(singers) == 4:
        for _, line in lines:
            line.voice.method += " + SATB naming"


def _clefs(score: Score) -> dict[str, tuple[str, int]]:
    """Each part's first staff's clef: sign and octave change."""
    staves = {st.staff_id: st for st in score.staves}
    return {
        p.part_id: (staves[p.staff_ids[0]].clef_sign, staves[p.staff_ids[0]].clef_octave_change)
        for p in score.parts
        if p.staff_ids and p.staff_ids[0] in staves
    }


def _closed_satb(
    singers: list[list[tuple[Part, _Line]]], clefs: dict[str, tuple[str, int]]
) -> list[tuple[str, str]]:
    """Where two staves of two lines each hold women over men: closed SATB.

    Scanned labels often survive only in part ("Alto" for "Soprano Alto"), which would name the
    lines Alto 1/2 and Bass 1/2. A staff named for men cannot be the upper one, nor one named
    for women the lower. A treble staff over a bass staff is women over men, whether each was
    read as two singers or as one singer's divisi. Otherwise the staves must hold two singers
    each, and the pitches rule out SSAA and TTBB (soprano at E4 or above, bass below G3).
    Gives the pair's part ids, when there is just one pair.
    """
    staves: list[tuple[str, list[_Line]]] = []
    for singer in singers:
        part = singer[0][0]
        if staves and staves[-1][0] == part.part_id:
            staves[-1][1].extend(line for _, line in singer)
        else:
            staves.append((part.part_id, [line for _, line in singer]))
    names = {p.part_id: p.name for singer in singers for p, _ in singer}
    singers_on = Counter(singer[0][0].part_id for singer in singers)
    found = []
    for (upper_id, upper), (lower_id, lower) in zip(staves, staves[1:], strict=False):
        treble_over_bass = clefs.get(upper_id) == ("G", 0) and clefs.get(lower_id, ("",))[0] == "F"
        two_singers_each = singers_on[upper_id] == singers_on[lower_id] == 2
        if (
            len(upper) == len(lower) == 2
            and not _MEN.search(names[upper_id])
            and not _WOMEN.search(names[lower_id])
            and (
                treble_over_bass
                or (
                    two_singers_each
                    and max(ln.median for ln in upper) >= 64
                    and min(ln.median for ln in lower) < 55
                )
            )
        ):
            found.append((upper_id, lower_id))
    return found if len(found) == 1 else []


def _unique(names: list[str]) -> list[str]:
    seen: dict[str, int] = defaultdict(int)
    for name in names:
        seen[name] += 1
    counter: dict[str, int] = defaultdict(int)
    out = []
    for name in names:
        if seen[name] > 1:
            counter[name] += 1
            out.append(f"{name} ({counter[name]})")
        else:
            out.append(name)
    return out
