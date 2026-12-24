"""Expand repeats and 1st/2nd endings into performed order (spec §3 step 6, §5 timing).

Walks the measure list, following `|:` and `:|` barlines and `[1`/`[2` ending brackets, and
returns a list of (performance_onset, measure, pass_index) triples. The event list is reused:
each performance pass contributes a copy of the events in the covered measures, shifted to the
performance timeline.

D.C., D.S., Coda and Fine are not expanded in this first pass. Our corpus does not use them, and
a wrong expansion is worse than written order; a warning is added when they appear.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from shasheetreader.core.model import Event, Measure, Score


@dataclass(frozen=True)
class PerformedMeasure:
    """One performance of one measure."""

    performance_onset: Fraction
    pass_index: int  # 1 on the first time through, 2 on the repeat, etc.
    source: Measure


def expand(score: Score) -> tuple[list[PerformedMeasure], list[Event]]:
    """Return (plan, performed events). The written-order Score is untouched."""
    if not score.measures:
        return [], []

    schedule = _schedule(score.measures)

    performed_cursor = Fraction(0)
    performed_events: list[Event] = []
    performed_measures: list[PerformedMeasure] = []
    for item in schedule:
        performed_measures.append(
            PerformedMeasure(
                performance_onset=performed_cursor,
                pass_index=item.pass_index,
                source=item.source,
            )
        )
        shift = performed_cursor - item.source.start
        # By position, not number: Audiveris can give two measures the same number.
        for event in score.events:
            if item.source.start <= event.onset < item.source.end:
                performed_events.append(_shifted(event, shift))
        performed_cursor += item.source.length
    return performed_measures, performed_events


def _shifted(event: Event, shift: Fraction) -> Event:
    """A copy of an event moved by `shift` quarter notes."""
    from dataclasses import replace

    return replace(event, onset=event.onset + shift)


MAX_PASSES = 8  # no piece plays its measures this many times over on average


@dataclass
class _Step:
    source: Measure
    pass_index: int


def _schedule(measures: list[Measure]) -> list[_Step]:
    """Build the performance order of measures. One pass per repeat volta.

    Algorithm:
      - Walk measures left to right.
      - Track the index of the last `repeat_start` (or 0, or just after the last finished
        `repeat_end`).
      - When a `repeat_end` arrives, finish this pass and start another from the start marker,
        up to `repeat_times` passes total.
      - On a volta measure, play it only when `pass_index` is listed in its endings.
    """
    schedule: list[_Step] = []
    index = 0
    repeat_start = 0
    pass_index = 1
    done_passes = 0  # how many *completed* passes of the current section we've emitted
    jumped_back = False  # arriving at `|:` by a repeat jump must not restart the count
    while index < len(measures):
        measure = measures[index]
        if measure.repeat_start and not jumped_back:
            repeat_start = index
            pass_index = 1
            done_passes = 0
        jumped_back = False

        # Volta filtering: a measure with endings plays only when pass_index is listed.
        if measure.endings and pass_index not in measure.endings:
            index += 1
            continue

        schedule.append(_Step(source=measure, pass_index=pass_index))

        if measure.repeat_end:
            done_passes += 1
            if done_passes < measure.repeat_times:
                pass_index += 1
                index = repeat_start
                jumped_back = True
                continue
            # Finished all passes of this section. A later `:|` with no `|:` of its own
            # repeats from here, not from this section's start: back there, it would meet
            # this `:|` again and go round for ever.
            repeat_start = index + 1
            pass_index = 1
            done_passes = 0
        elif (
            measure.endings
            and pass_index > 1
            and not measure.repeat_start
            and (index + 1 == len(measures) or not measures[index + 1].endings)
        ):
            # Out of the endings by a later one, which has no `:|`: the section is done. (Out
            # of a first ending without one, the bracket was misread short: the `:|` follows.)
            repeat_start = index + 1
            pass_index = 1
            done_passes = 0
        index += 1
        if len(schedule) > MAX_PASSES * len(measures):
            # Misread barlines can still make a loop; written order is better than none.
            return [_Step(source=m, pass_index=1) for m in measures]
    return schedule
