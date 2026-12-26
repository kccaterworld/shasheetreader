"""MusicXML -> internal score model (spec §3 step 3, §5).

Reads one MusicXML file (or an .mxl zip) and produces a Score with exact `Fraction` timing. The
normalizer trusts MusicXML's structure but checks what it can: measures that disagree with the
time signature are reported, ties are tracked, and tuplets become proper `Fraction` ratios so
their duration adds up exactly.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from shasheetreader.core.model import (
    Direction,
    Event,
    EventKind,
    Measure,
    Part,
    Pitch,
    Score,
    Staff,
)

# Tempo words to BPM (spec §5: a metronome mark wins, then a word, then 100). Choral editions
# use German as often as Italian; modifiers ("sehr", "leicht", "ziemlich") are ignored.
TEMPO_WORDS = {
    "grave": 40, "largo": 50, "lento": 55, "larghetto": 60, "adagio": 70,
    "andante": 76, "andantino": 80, "moderato": 100, "allegretto": 112,
    "allegro": 130, "vivace": 150, "presto": 170, "prestissimo": 200,
    "langsam": 60, "getragen": 56, "gehalten": 66, "ruhig": 66, "innig": 66,
    "mäßig": 92, "massig": 92, "maessig": 92, "bewegt": 112, "munter": 126, "frisch": 126,
    "lebhaft": 132, "schnell": 152, "rasch": 152,
    "slowly": 60, "slow": 60, "moderately": 96, "lively": 132, "fast": 150, "quickly": 150,
}  # fmt: skip


@dataclass
class NormalizeReport:
    """What normalization observed, for the Score's warnings and the diagnostics CLI."""

    measure_mismatches: list[tuple[int, Fraction, Fraction]]  # (number, actual, expected)
    unresolved_ties: int
    pickup_quarter_length: Fraction | None


# The largest score read: a long choral work's MusicXML is a few MB, an opera's tens.
MAX_MUSICXML_BYTES = 64 * 1024 * 1024


class MusicXmlError(ValueError):
    """A file that is not MusicXML this can read; `user_message` is safe to show on the site."""

    def __init__(self, user_message: str):
        super().__init__(user_message)
        self.user_message = user_message


def read_musicxml(path: Path) -> ET.Element:
    """Open .musicxml, .xml or compressed .mxl and return the score-partwise root."""
    return parse_musicxml(musicxml_bytes(path))


def musicxml_bytes(path: Path) -> bytes:
    """The score's MusicXML text, unpacked from a compressed .mxl."""
    if path.suffix.lower() != ".mxl":
        if path.stat().st_size > MAX_MUSICXML_BYTES:
            raise MusicXmlError("This MusicXML file is too large to read.")
        return path.read_bytes()
    try:
        with zipfile.ZipFile(path) as z:
            name = _mxl_score(z)
            if z.getinfo(name).file_size > MAX_MUSICXML_BYTES:
                raise MusicXmlError("This MusicXML file is too large to read.")
            return z.read(name)
    except (zipfile.BadZipFile, KeyError, StopIteration) as exc:
        raise MusicXmlError("This .mxl file is damaged or is not compressed MusicXML.") from exc


def _mxl_score(z: zipfile.ZipFile) -> str:
    """The score inside an .mxl: the rootfile its META-INF/container.xml names, else the first
    file outside META-INF."""
    try:
        if z.getinfo("META-INF/container.xml").file_size > 1024 * 1024:
            raise KeyError("an outsized container.xml")
        container = ET.fromstring(z.read("META-INF/container.xml"))
        for element in container.iter():
            if element.tag.rsplit("}", 1)[-1] == "rootfile" and element.get("full-path"):
                return element.get("full-path") or ""
    except (KeyError, ET.ParseError):
        pass
    return next(n for n in z.namelist() if not n.startswith("META-INF") and not n.endswith("/"))


def parse_musicxml(data: bytes) -> ET.Element:
    """The score-partwise root of MusicXML text.

    Uploads are untrusted: a document that declares its own entities is refused, since no
    MusicXML needs them and they are how XML is made to expand without end.
    """
    if b"<!ENTITY" in data:
        raise MusicXmlError("This file is not MusicXML that can be read.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise MusicXmlError("This file is not MusicXML that can be read.") from exc
    if root.tag == "score-timewise":
        raise MusicXmlError(
            "This MusicXML is written measure by measure (timewise). Please export it again "
            "as ordinary MusicXML."
        )
    if root.tag != "score-partwise":
        raise MusicXmlError("This file is XML, but not a MusicXML score.")
    return root


def normalize(path: Path) -> tuple[Score, NormalizeReport]:
    root = read_musicxml(path)
    score = Score(source=str(path))
    _read_metadata(root, score)
    _read_parts(root, score)

    report = NormalizeReport([], 0, None)
    part_els = [el for el in root.findall("part") if score.part(el.get("id") or "")]
    # Pass 1: where every measure starts, agreed across all parts. Pass 2: the notes.
    score.measures = _measure_geometry(part_els, report)
    for part_el in part_els:
        _normalize_part(part_el, part_el.get("id") or "", score, report)
    return score, report


def _read_metadata(root: ET.Element, score: Score) -> None:
    """Title and composer: `<work-title>`, then the title printed on page 1, then
    `<movement-title>`.

    Engraving software fills in `<work-title>` or marks its title credit. Audiveris does
    neither and often puts a subtitle, "A Cappella" or a lyric into `<movement-title>`, while
    the real title is the largest text on page 1.
    """
    score.title = (
        root.findtext("work/work-title") or _printed_title(root)
        or root.findtext("movement-title") or ""
    ).strip()  # fmt: skip
    for creator in root.findall("identification/creator"):
        name = _BY_PREFIX.sub("", " ".join((creator.text or "").split()))
        if (creator.get("type") or "").lower() == "composer" and not _CREDIT_LABEL.search(name):
            score.composer = name
            break


# "Music and Lyrics by", "Arranged by": a label printed beside the name, not the name.
_CREDIT_LABEL = re.compile(r"(^|\s)by:?$|^[^A-Za-zÀ-ÿ]*$", re.IGNORECASE)
_BY_PREFIX = re.compile(r"^(?:[A-Za-z.]+\s+){0,3}by:?\s+(?=\S)", re.IGNORECASE)


def _printed_title(root: ET.Element) -> str:
    """The page-1 credit marked as the title, else the one in the largest type (topmost wins)."""
    largest: tuple[float, float, str] | None = None
    for credit in root.findall("credit"):
        if credit.get("page", "1") != "1":
            continue
        words = [w for w in credit.findall("credit-words") if (w.text or "").strip()]
        text = " ".join(" ".join((w.text or "").split()) for w in words)
        if not text or not re.search(r"[^\W\d_]{2}", text):
            continue
        if "title" in {(t.text or "").strip().lower() for t in credit.findall("credit-type")}:
            return text
        try:
            size = float(words[0].get("font-size") or "")
            y = float(words[0].get("default-y") or 0)
        except ValueError:
            continue
        if largest is None or (size, y) > largest[:2]:
            largest = (size, y, text)
    return largest[2] if largest else ""


def _read_parts(root: ET.Element, score: Score) -> list[Part]:
    for score_part in root.findall("part-list/score-part"):
        part = Part(
            part_id=score_part.get("id") or "",
            name=(score_part.findtext("part-name") or "").strip(),
            abbreviation=(score_part.findtext("part-abbreviation") or "").strip(),
        )
        score.parts.append(part)
    return score.parts


@dataclass
class _BarScan:
    """One part's view of one measure, before the parts are reconciled."""

    number: int
    implicit: bool
    beats: int
    beat_type: int
    key: int
    content: Fraction  # how long the longest voice in this part actually runs
    element: ET.Element

    @property
    def signature_length(self) -> Fraction:
        return Fraction(self.beats * 4, self.beat_type)


def _scan_part(part_el: ET.Element) -> list[_BarScan]:
    divisions, beats, beat_type, key = 1, 4, 4, 0
    scans = []
    for measure_el in part_el.findall("measure"):
        attrs = measure_el.find("attributes")
        if attrs is not None:
            divisions = int(attrs.findtext("divisions") or divisions)
            time_sig = attrs.find("time")
            if time_sig is not None:
                beats = int(time_sig.findtext("beats") or beats)
                beat_type = int(time_sig.findtext("beat-type") or beat_type)
            fifths = attrs.findtext("key/fifths")
            if fifths:
                key = int(fifths)
        scans.append(
            _BarScan(
                number=_measure_number(measure_el.get("number", "")),
                implicit=measure_el.get("implicit") == "yes",
                beats=beats,
                beat_type=beat_type,
                key=key,
                content=_content_length(measure_el, divisions),
                element=measure_el,
            )
        )
    return scans


def _measure_geometry(part_els: list[ET.Element], report: NormalizeReport) -> list[Measure]:
    """Measure starts and lengths shared by every part.

    A measure short in every part lasts only as long as its longest voice: that is an unmarked
    pickup, or the split bars either side of a repeat, which the OMR repairs deliberately leave
    short, and advancing by the signature there would shift every later note. An overfull
    measure is the opposite case — extra notes the engine invented — so it keeps the length
    its time signature gives and the overflow simply overlaps the next bar.
    Measures are matched across parts by position, since Audiveris can repeat a number.
    """
    per_part = [_scan_part(el) for el in part_els]
    count = max((len(scans) for scans in per_part), default=0)
    measures: list[Measure] = []
    cursor = Fraction(0)
    for i in range(count):
        scans = [scans[i] for scans in per_part if i < len(scans)]
        first = scans[0]
        expected = first.signature_length
        content = max(scan.content for scan in scans)
        # Short in every part is real (a pickup, half a bar beside a repeat); overfull is an
        # OMR error (extra notes), so there the time signature decides where the next bar starts.
        length = content if 0 < content < expected else expected
        is_pickup = first.implicit or (i == 0 and length < expected)
        measure = Measure(number=first.number, start=cursor, length=length,
                          beats=first.beats, beat_type=first.beat_type, key_fifths=first.key,
                          is_pickup=is_pickup)  # fmt: skip
        _apply_barlines(first.element, measure)
        if is_pickup and i == 0:
            report.pickup_quarter_length = length
        elif length != expected:
            report.measure_mismatches.append((first.number, length, expected))
        measures.append(measure)
        cursor += length
    return measures


def _content_length(measure_el: ET.Element, divisions: int) -> Fraction:
    """The furthest any voice reaches in a measure, following `<backup>` and `<forward>`."""
    for child in measure_el:  # a divisions change at the top of this measure applies to it
        if child.tag == "attributes" and child.findtext("divisions"):
            divisions = int(child.findtext("divisions"))
    cursor = furthest = Fraction(0)
    for child in measure_el:
        if child.tag == "note" and child.find("chord") is None:
            cursor += _duration_quarters(child, divisions)
        elif child.tag == "backup":
            cursor -= _duration_quarters(child, divisions)
        elif child.tag == "forward":
            cursor += _duration_quarters(child, divisions)
        furthest = max(furthest, cursor)
    return furthest


def _normalize_part(
    part_el: ET.Element, part_id: str, score: Score, report: NormalizeReport
) -> None:
    divisions = 1  # MusicXML's duration unit; redefined per `<attributes>` block
    # Open ties, keyed by (staff, voice, midi, step, octave): the next matching note starts tied.
    open_ties: dict[tuple[str, str, int, str, int], bool] = {}
    staves_seen: set[str] = set()
    # Staves the current system leaves out, by number ("*": all of them), as Audiveris marks
    # them with <staff-details print-object="no"> at the system's start.
    left_out: dict[str, bool] = {}
    part = score.part(part_id)

    for index, measure_el in enumerate(part_el.findall("measure")):
        if index >= len(score.measures):
            break
        measure = score.measures[index]

        # Walk the measure; `<backup>` and `<forward>` move the cursor between voices. A measure
        # may hold several `<attributes>` (one restated, one its own): each counts from there.
        bar_cursor = Fraction(0)
        last_onset = Fraction(0)  # where the most recent non-chord note began
        printed = False
        for child in measure_el:
            if child.tag == "print" and "yes" in (child.get("new-system"), child.get("new-page")):
                left_out.clear()
            elif child.tag == "attributes":
                divisions = int(child.findtext("divisions") or divisions)
                for details in child.findall("staff-details"):
                    if shown := details.get("print-object"):
                        left_out[details.get("number", "*")] = shown == "no"
                for clef in child.findall("clef"):
                    staff_id = f"{part_id}#{clef.get('number', '1')}"
                    if staff_id in staves_seen:
                        continue
                    staves_seen.add(staff_id)
                    score.staves.append(
                        Staff(staff_id=staff_id, part_id=part_id,
                              clef_sign=clef.findtext("sign") or "G",
                              clef_octave_change=int(clef.findtext("clef-octave-change") or 0))
                    )  # fmt: skip
                    if part and staff_id not in part.staff_ids:
                        part.staff_ids.append(staff_id)
            elif child.tag == "backup":
                bar_cursor -= _duration_quarters(child, divisions)
            elif child.tag == "forward":
                bar_cursor += _duration_quarters(child, divisions)
            elif child.tag == "note":
                printed = printed or child.get("print-object") != "no"
                is_chord = child.find("chord") is not None
                # A chord member starts with the note before it and adds no time of its own.
                beat = last_onset if is_chord else bar_cursor
                event = _read_note(child, part_id, measure, measure.start + beat, beat,
                                   divisions, open_ties)  # fmt: skip
                score.events.append(event)
                if not is_chord:
                    last_onset = bar_cursor
                    bar_cursor += event.duration
            elif child.tag == "direction":
                for words in child.findall("direction-type/words"):
                    if text := " ".join((words.text or "").split()):
                        score.directions.append(Direction(part_id, index, text))
                tempo = _find_tempo(child)
                if tempo and score.tempo_source == "default":
                    score.tempo_bpm, score.tempo_source = tempo
                jump = _jump(child)
                if jump and not any(w.startswith("unexpanded_jump") for w in score.warnings):
                    score.warnings.append(
                        f"unexpanded_jump: '{jump}' in measure {measure.number} is not followed;"
                        " that part plays in written order"
                    )
        staves = max(1, len(part.staff_ids)) if part else 1
        hidden = left_out.get("*", False) or sum(left_out.values()) >= staves
        if part and (hidden or not printed):
            part.unprinted.add(index)

    report.unresolved_ties += sum(1 for still_open in open_ties.values() if still_open)


def _measure_number(raw: str) -> int:
    """MusicXML measure numbers can be 'X4', '2a' etc.; keep the digits, else 0."""
    import re as _re

    match = _re.search(r"\d+", raw)
    return int(match.group()) if match else 0


def _duration_quarters(el: ET.Element, divisions: int) -> Fraction:
    """A raw `<duration>` is in divisions; divide by `divisions` to get quarter notes."""
    text = el.findtext("duration")
    if text is None:
        return Fraction(0)
    return Fraction(int(text), divisions)


def _tuplet_ratio(note_el: ET.Element) -> Fraction:
    """`<time-modification>` says 3 notes play in the time of 2, etc. Returns actual/notated."""
    mod = note_el.find("time-modification")
    if mod is None:
        return Fraction(1)
    actual = int(mod.findtext("actual-notes") or 1)
    normal = int(mod.findtext("normal-notes") or 1)
    return Fraction(normal, actual)


def _read_note(
    note_el: ET.Element,
    part_id: str,
    measure: Measure,
    onset: Fraction,
    beat: Fraction,
    divisions: int,
    open_ties: dict,
) -> Event:
    """Build one Event at `onset`; the caller decides where chord members start."""
    is_grace = note_el.find("grace") is not None
    is_rest = note_el.find("rest") is not None
    duration = Fraction(0) if is_grace else _duration_quarters(note_el, divisions)
    # The duration is already in actual time, so the tuplet ratio is informational only.
    staff = note_el.findtext("staff") or "1"
    voice = note_el.findtext("voice") or "1"

    pitch = None
    if not is_rest:
        step_el = note_el.find("pitch")
        if step_el is not None:
            pitch = Pitch(
                step=step_el.findtext("step") or "C",
                octave=int(step_el.findtext("octave") or 4),
                alter=int(step_el.findtext("alter") or 0),
            )
    kind = EventKind.REST if is_rest else (EventKind.GRACE if is_grace else EventKind.NOTE)

    tied_from_previous = tied_to_next = False
    key = None
    if pitch is not None:
        key = (staff, voice, pitch.midi, pitch.step, pitch.octave)
        for tie in note_el.findall("tie"):
            kind_attr = tie.get("type")
            if kind_attr == "start":
                tied_to_next = True
                open_ties[key] = True
            elif kind_attr == "stop":
                tied_from_previous = open_ties.pop(key, False)

    lyric = note_el.findtext("lyric/text")

    return Event(
        kind=kind,
        onset=onset,
        duration=duration,
        part_id=part_id,
        staff_id=f"{part_id}#{staff}",
        voice_id=f"{part_id}#{voice}",
        measure=measure.number,
        pitch=pitch,
        beat=beat,
        tied_from_previous=tied_from_previous,
        tied_to_next=tied_to_next,
        in_tuplet=_tuplet_ratio(note_el) != 1,
        lyric=lyric,
    )


def _apply_barlines(measure_el: ET.Element, measure: Measure) -> None:
    for bar in measure_el.findall("barline"):
        repeat = bar.find("repeat")
        if repeat is not None:
            if repeat.get("direction") == "forward":
                measure.repeat_start = True
            elif repeat.get("direction") == "backward":
                measure.repeat_end = True
                times = repeat.get("times")
                if times and times.isdigit():
                    measure.repeat_times = int(times)
        ending = bar.find("ending")
        if ending is not None:
            number = ending.get("number", "")
            voltas = tuple(int(n) for n in re.findall(r"\d+", number))
            measure.endings = measure.endings + voltas


_JUMP_WORDS = re.compile(
    r"\b(d\.?\s?c\.?|d\.?\s?s\.?|da capo|dal segno|to coda|al fine)\b", re.IGNORECASE
)


def _jump(direction_el: ET.Element) -> str | None:
    """D.C., D.S. and Coda marks, which `performance.expand` does not follow yet."""
    sound = direction_el.find("sound")
    if sound is not None:
        for attr in ("dacapo", "dalsegno", "tocoda"):
            if sound.get(attr):
                return attr
    for words in direction_el.findall("direction-type/words"):
        match = _JUMP_WORDS.search(words.text or "")
        if match:
            return match.group(0)
    return None


# A metronome mark outside this range is a misreading, not a tempo anyone rehearses at.
MIN_BPM, MAX_BPM = 30, 300
# Characters OCR mistakes for digits; only replaced inside a run that holds a real digit.
_DIGIT_LOOKALIKES = str.maketrans("lI|!OoSZz", "111100522")
_NUMBERISH = re.compile(r"[\dlI|!OoSZz]+(?:\.\d+)?")
_BEAT_QUARTERS = {"whole": 4.0, "half": 2.0, "quarter": 1.0, "eighth": 0.5, "16th": 0.25}


def _printed_bpm(metronome: ET.Element) -> float | None:
    """A metronome mark's number in quarter notes per minute. Audiveris turns an OCR'd "l20"
    into tempo 20, so the printed text is read again with digit lookalikes repaired."""
    for run in _NUMBERISH.findall(metronome.findtext("per-minute") or ""):
        if any(c.isdigit() for c in run):
            unit = _BEAT_QUARTERS.get((metronome.findtext("beat-unit") or "").strip(), 1.0)
            dots = len(metronome.findall("beat-unit-dot"))
            return float(run.translate(_DIGIT_LOOKALIKES)) * unit * (2 - 0.5**dots)
    return None


def _find_tempo(direction_el: ET.Element) -> tuple[float, str] | None:
    """Prefer a metronome mark, else an Italian word (spec §5 timing)."""
    metronome = direction_el.find("direction-type/metronome")
    sound = direction_el.find("sound")
    candidates = [_printed_bpm(metronome) if metronome is not None else None]
    try:
        candidates.append(float(sound.get("tempo") or "") if sound is not None else None)
    except ValueError:
        pass
    for bpm in candidates:
        if bpm is not None and MIN_BPM <= bpm <= MAX_BPM:
            return bpm, "metronome"
    for words_el in direction_el.findall("direction-type/words"):
        tokens = re.findall(r"[^\W\d_]+", (words_el.text or "").lower())
        if len(tokens) > 4:  # a long phrase is a lyric misread as a direction, not a tempo
            continue
        for token in tokens:
            if token in TEMPO_WORDS:
                return float(TEMPO_WORDS[token]), f"word:{token}"
    return None
