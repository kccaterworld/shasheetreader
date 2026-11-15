"""Score the exported rehearsal MIDI itself against the ground-truth MIDI.

`score_runs.py` measures the OMR stage (corrected MusicXML read by music21). This measures what
a user actually downloads: the musical core runs on each piece's corrected MusicXML in written
order (LilyPond's MIDI does not unfold repeats either), and every isolated file's notes are
pooled and compared on onset + pitch.

Usage: uv run --group eval python eval/e2e_midi.py eval/runs/<run> [more runs ...]
"""

from __future__ import annotations

import json
import statistics
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

import mido
from mxl_notes import compare_events, midi_events

from shasheetreader.pipeline import Order, convert_musicxml


def exported_events(files: list[Path]) -> list[tuple[Fraction, int, Fraction]]:
    events = []
    for path in files:
        midi = mido.MidiFile(path)
        for track in midi.tracks:
            now, open_notes = 0, {}
            for msg in track:
                now += msg.time
                if msg.type == "note_on" and msg.velocity > 0:
                    open_notes.setdefault(msg.note, []).append(now)
                elif msg.type in ("note_off", "note_on") and open_notes.get(msg.note):
                    start = open_notes[msg.note].pop(0)
                    q = midi.ticks_per_beat
                    events.append((Fraction(start, q), msg.note, Fraction(now - start, q)))
    return sorted(events)


def _singers(exports):
    """Exports grouped by singer: a divisi pair is one group."""
    groups: dict[str, list] = {}
    for e in exports:
        groups.setdefault(e.voice.divisi_of or e.voice.voice_id, []).append(e)
    return list(groups.values())


def _once(events):
    """Drop the second copy of a note both divisi lines sing at the same time."""
    seen, out = set(), []
    for onset, pitch, duration in events:
        if (onset, pitch) not in seen:
            seen.add((onset, pitch))
            out.append((onset, pitch, duration))
    return out


def main() -> None:
    rows = []
    for run in map(Path, sys.argv[1:]):
        for piece in sorted((run / "audiveris").iterdir()):
            info = json.loads((piece / "run.json").read_text())
            truth, xml = info.get("ground_truth"), piece / "score.corrected.musicxml"
            if not truth or not truth.endswith(".mid") or not xml.exists():
                continue
            with tempfile.TemporaryDirectory() as tmp:
                result = convert_musicxml(xml, Path(tmp), order=Order.WRITTEN)
                ours = []
                for group in _singers(result.exports):
                    # Spec §7 copies a divisi's unison into both lines; the choir sings it once.
                    pooled = exported_events([e.isolated for e in group])
                    ours += _once(pooled) if len(group) > 1 else pooled
                voices = [v.name for v in result.score.voices]
            f1 = compare_events(midi_events(Path(truth)), ours)["onset_pitch"]["f1"]
            rows.append((run.name, piece.name, f1, voices))
    for run in dict.fromkeys(r[0] for r in rows):
        scores = [r[2] for r in rows if r[0] == run]
        mean = statistics.mean(scores)
        print(f"{run:16} n={len(scores):2}  exported-MIDI onset+pitch F1 {mean:.3f}")
    print("\nlowest pieces:")
    for _run, name, f1, voices in sorted(rows, key=lambda r: r[2])[:6]:
        print(f"  {name:12} {f1:.3f}  {', '.join(voices)}")


if __name__ == "__main__":
    main()
