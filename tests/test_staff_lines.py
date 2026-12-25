"""One singer's line from a staff two singers share; two staves read apart, stacked."""

from xml.etree import ElementTree as ET

from shasheetreader.omr.staff_lines import attacks, keep_line, stack, two_lines


def _measure(body: str) -> ET.Element:
    return ET.fromstring(f'<measure number="1">{body}</measure>')


def _note(step, octave, duration=2, voice=1, chord=False, lyric=None):
    return (
        f"<note>{'<chord/>' if chord else ''}<pitch><step>{step}</step><octave>{octave}</octave>"
        f"</pitch><duration>{duration}</duration><voice>{voice}</voice>"
        f"{f'<lyric><text>{lyric}</text></lyric>' if lyric else ''}</note>"
    )


def _line(m: ET.Element) -> list[tuple[str, str]]:
    """Each kept note's pitch, and each forward's length, in order."""
    out = []
    for el in m:
        if el.tag == "note":
            out.append(("note", el.findtext("pitch/step") + el.findtext("pitch/octave")))
        elif el.tag in ("forward", "backup"):
            out.append((el.tag, el.findtext("duration")))
    return out


def test_shared_stems_give_the_top_and_bottom_notes():
    m = _measure(
        _note("D", 5, lyric="la") + _note("B", 4, chord=True) + _note("C", 5)  # then unison
    )
    upper, lower = keep_line(m, upper=True), keep_line(m, upper=False)
    assert _line(upper) == [("note", "D5"), ("note", "C5")]
    assert _line(lower) == [("note", "B4"), ("note", "C5")]
    # The lower note takes the chord's lyric and stops being a chord member.
    first = lower.find("note")
    assert first.find("chord") is None and first.findtext("lyric/text") == "la"


def test_voices_of_their_own_give_the_higher_and_lower_voice():
    m = _measure(
        _note("D", 5, duration=4)
        + "<backup><duration>4</duration></backup>"
        + _note("G", 4, voice=2)
        + _note("A", 4, voice=2)
    )
    assert _line(keep_line(m, upper=True)) == [
        ("note", "D5"),
        ("backup", "4"),
        ("forward", "2"),
        ("forward", "2"),
    ]
    assert _line(keep_line(m, upper=False)) == [
        ("forward", "4"),
        ("backup", "4"),
        ("note", "G4"),
        ("note", "A4"),
    ]


def test_a_voice_of_rests_is_the_lower_singer_resting():
    rest = "<note><rest/><duration>4</duration><voice>2</voice></note>"
    m = _measure(_note("D", 5, duration=4) + "<backup><duration>4</duration></backup>" + rest)
    lower = keep_line(m, upper=False)
    assert [el.tag for el in lower] == ["forward", "backup", "note"]
    assert lower.find("note/rest") is not None


def test_attacks_count_pitches_starting_together_across_voices():
    m = _measure(
        _note("D", 5) + _note("B", 4, chord=True) + _note("C", 5)
        + "<backup><duration>4</duration></backup>" + _note("G", 4, duration=4, voice=2)
    )  # fmt: skip
    assert attacks([m]) == (2, 1)  # D5+B4+G4 together, then C5 alone


def test_two_lines_need_a_share_of_the_attacks_and_a_few_of_them():
    assert two_lines(total=16, together=4)
    assert not two_lines(total=100, together=10)  # a singer's own staff dividing now and then
    assert not two_lines(total=8, together=2)  # a stray note over one misread bar


def test_two_staves_read_as_two_parts_stack_into_one():
    """A piano's hands read apart: the left hand follows the right after a backup, as staff 2,
    in voices of its own, its clef the part's second."""
    right = _measure(
        "<attributes><divisions>2</divisions><clef><sign>G</sign></clef></attributes>"
        + _note("E", 5) + _note("C", 5, chord=True) + _note("D", 5)
        + "<barline><bar-style>light-heavy</bar-style></barline>"
    )  # fmt: skip
    left = _measure(
        "<attributes><divisions>2</divisions><clef><sign>F</sign></clef></attributes>"
        + _note("C", 3, duration=4)
        + "<barline><bar-style>light-heavy</bar-style></barline>"
    )  # fmt: skip
    m = stack(right, left)
    assert _line(m) == [("note", "E5"), ("note", "C5"), ("note", "D5"), ("backup", "4"),
                        ("note", "C3")]  # fmt: skip
    notes = m.findall("note")
    assert [n.findtext("staff") for n in notes] == ["1", "1", "1", "2"]
    assert [n.findtext("voice") for n in notes] == ["1", "1", "1", "5"]
    attributes = m.findall("attributes")
    assert len(attributes) == 1 and attributes[0].findtext("staves") == "2"
    assert [(c.get("number"), c.findtext("sign")) for c in attributes[0].findall("clef")] == [
        ("1", "G"),
        ("2", "F"),
    ]
    assert len(m.findall("barline")) == 1
