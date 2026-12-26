// The playback timeline for one order, in quarter notes.
//
// The server sends notes in written order and the performed plan (which written measure plays
// when). Performed order is built here the way the MIDI export builds it: measure by measure,
// every note whose onset falls in the measure, shifted to where that measure is performed.

import type { Channel, Measure, Note, Order, Player } from './types.ts';

export interface PlayNote {
  index: number; // into Player.notes: the written note this plays
  voice: number;
  start: number; // quarter notes on this order's timeline
  length: number; // sounding length in quarter notes
  pitch: number;
}

export interface Segment {
  start: number; // on this timeline
  length: number;
  measure: number; // index into Player.measures
}

export interface Click {
  at: number;
  accent: boolean; // the first beat of a bar
}

export interface Timeline {
  order: Order;
  notes: PlayNote[]; // sorted by start
  segments: Segment[]; // sorted by start, contiguous
  clicks: Click[];
  total: number;
}

/** Quarter notes per counted beat: the beat unit, or a dotted one in compound time (6/8, 9/8...). */
export function beatLength(m: Measure): number {
  const unit = 4 / m.beat_type;
  return m.beat_type >= 8 && m.beats % 3 === 0 && m.beats > 3 ? unit * 3 : unit;
}

export function buildTimeline(player: Player, order: Order): Timeline {
  const { measures } = player;
  const segments: Segment[] =
    order === 'performed' && player.performed.length
      ? player.performed.map((p) => ({ start: p.start, length: measures[p.measure].length, measure: p.measure }))
      : measures.map((m) => ({ start: m.start, length: m.length, measure: m.index }));

  const byMeasure = new Map<number, number[]>();
  player.notes.forEach((note, i) => {
    if (note.sound <= 0) return; // tie continuations and grace notes do not attack
    const list = byMeasure.get(note.measure) ?? [];
    list.push(i);
    byMeasure.set(note.measure, list);
  });

  const notes: PlayNote[] = [];
  const clicks: Click[] = [];
  for (const seg of segments) {
    const m = measures[seg.measure];
    const shift = seg.start - m.start;
    for (const i of byMeasure.get(seg.measure) ?? []) {
      const n = player.notes[i];
      notes.push({ index: i, voice: n.voice, start: n.onset + shift, length: n.sound, pitch: n.pitch });
    }
    // Clicks fall on the bar's beats. A short bar (pickup, or half a bar beside a repeat) is
    // the end of a bar when it opens the piece and the start of one anywhere else.
    const beat = beatLength(m);
    const full = (4 * m.beats) / m.beat_type;
    const missing = seg === segments[0] && seg.length < full ? full - seg.length : 0;
    for (let b = Math.ceil(missing / beat - 1e-9) * beat - missing; b < seg.length - 1e-9; b += beat) {
      clicks.push({ at: seg.start + b, accent: Math.abs(b + missing) < 1e-9 });
    }
  }
  notes.sort((a, b) => a.start - b.start || a.voice - b.voice);
  const last = segments.at(-1);
  return { order, notes, segments, clicks, total: last ? last.start + last.length : 0 };
}

/** The segment playing at `q` (binary search), and how far through it is (0..1). */
export function locate(t: Timeline, q: number): { segment: Segment; index: number; fraction: number } | null {
  const segs = t.segments;
  if (!segs.length) return null;
  let lo = 0;
  let hi = segs.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (segs[mid].start <= q) lo = mid;
    else hi = mid - 1;
  }
  const segment = segs[lo];
  const fraction = segment.length > 0 ? Math.min(1, Math.max(0, (q - segment.start) / segment.length)) : 0;
  return { segment, index: lo, fraction };
}

/** Where a written measure is played next, at or after `from` (else its first time). */
export function startOfMeasure(t: Timeline, measure: number, from = 0): number | null {
  const hits = t.segments.filter((s) => s.measure === measure);
  if (!hits.length) return null;
  return (hits.find((s) => s.start >= from - 1e-9) ?? hits[0]).start;
}

/**
 * Written measures `first` to `last` as one stretch of this timeline: from `first`'s first
 * pass to the end of `last`'s first pass after it (so a range across a repeat plays it out).
 */
export function span(t: Timeline, first: number, last: number): { from: number; to: number } | null {
  const from = startOfMeasure(t, first, 0);
  if (from === null) return null;
  const end = t.segments.find((s) => s.measure === last && s.start >= from - 1e-9);
  return end ? { from, to: end.start + end.length } : null;
}

/** Where a written note is, as a singer counts it: bar number and beat, from 1. */
export function whereIs(player: Player, note: Note): { bar: number; beat: number } {
  const m = player.measures[note.measure];
  const full = (4 * m.beats) / m.beat_type;
  // A pickup is the end of a bar: its first note is on a late beat.
  const into = note.onset - m.start + (m.pickup && m.length < full ? full - m.length : 0);
  return { bar: m.number, beat: Math.round((into / beatLength(m) + 1) * 100) / 100 };
}

/** A beat as singers say it: 2, 2½, 2¼ (else to one decimal). */
export function beatName(beat: number): string {
  const whole = Math.floor(beat + 0.005);
  const part = beat - whole;
  if (part < 0.01) return String(whole);
  const named = ([[0.25, '¼'], [0.5, '½'], [0.75, '¾']] as const).find(([f]) => Math.abs(part - f) < 0.01);
  return named ? `${whole}${named[1]}` : beat.toFixed(1);
}

/** The count-in: one bar of the opening time signature, in counted beats. */
export function countIn(player: Player): { beats: number; beat: number } {
  const first = player.measures.find((m) => !m.pickup) ?? player.measures[0];
  if (!first) return { beats: 4, beat: 1 };
  const beat = beatLength(first);
  return { beats: Math.max(1, Math.round((4 * first.beats) / first.beat_type / beat)), beat };
}

// The server's default mix (core/midi.py Mix.default): featured voice at full level, centred;
// the rest quieter and panned left/right in turn.
export const BACKGROUND_VOLUME = 60 / 110;

export function defaultMix(count: number, featured: number): Channel[] {
  let background = 0;
  return Array.from({ length: count }, (_, i) => {
    if (i === featured) return { volume: 1, pan: 0, mute: false, solo: false };
    const pan = background++ % 2 === 0 ? -0.5 : 0.5;
    return { volume: BACKGROUND_VOLUME, pan, mute: false, solo: false };
  });
}

export function audible(channels: Channel[], i: number): boolean {
  const soloed = channels.some((c) => c.solo);
  return !channels[i].mute && (!soloed || channels[i].solo);
}

export function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

/** The same musical spot on another timeline: the written measure and how far into it. */
export function translate(from: Timeline, to: Timeline, q: number): number {
  const at = locate(from, q);
  if (!at) return 0;
  const target = startOfMeasure(to, at.segment.measure, 0);
  if (target === null) return 0;
  // In performed order a measure can repeat: prefer the pass nearest the old position.
  const passes = to.segments.filter((s) => s.measure === at.segment.measure);
  const best = passes.reduce((a, b) => (Math.abs(b.start - q) < Math.abs(a.start - q) ? b : a), passes[0]);
  return best.start + at.fraction * best.length;
}
