// Pitch check of a recorded take against the notes the singer meant to sing.
//
// The take is brought down to about 16 kHz (a voice's fundamental is under 1.2 kHz), and its
// pitch is found every 10 ms with the McLeod method (pitchy). The singer's lag behind the
// track, and the latency of the microphone and headphones, are found together: the offset at
// which the most sung frames agree with the expected notes. Each note is then judged by the
// middle of it, where a singer has settled, not by its scooped start or trailing end.

import { PitchDetector } from 'pitchy';

export interface Frame {
  t: number; // seconds from the start of the take
  hz: number;
}

export interface Expected {
  index: number; // into Player.notes, to mark the score
  pitch: number; // MIDI
  start: number; // seconds from the start of the take
  end: number;
}

export type Status = 'good' | 'sharp' | 'flat' | 'missed';

export interface Verdict {
  index: number;
  pitch: number;
  status: Status;
  cents: number | null; // how far off, after any octave; positive is sharp
  sung: number | null; // MIDI, fractional, as sung (octave included)
  octave: number; // octaves away from the written pitch (0, or ±1 for a voice an octave off)
}

export const IN_TUNE = 35; // cents either way: a choir's "in tune", not a tuner's
const HOP = 0.01;
const LOWEST = 55; // Hz: below a bass's low A
const HIGHEST = 1400; // Hz: above a soprano's high F
const CLARITY = 0.85;

export const cents = (hz: number, midi: number) => 1200 * Math.log2(hz / (440 * 2 ** ((midi - 69) / 12)));
const midiOf = (hz: number) => 69 + 12 * Math.log2(hz / 440);

/** Every other sample but one in `factor`, after a low-pass so nothing folds back down. */
export function downsample(samples: Float32Array, rate: number, target = 16000): { samples: Float32Array; rate: number } {
  const factor = Math.max(1, Math.floor(rate / target));
  if (factor === 1) return { samples, rate };
  // Two passes of a one-pole low-pass at about a third of the new Nyquist: gentle but enough.
  const cutoff = rate / factor / 3;
  const a = Math.exp((-2 * Math.PI * cutoff) / rate);
  const filtered = new Float32Array(samples.length);
  let y1 = 0;
  let y2 = 0;
  for (let i = 0; i < samples.length; i++) {
    y1 = (1 - a) * samples[i] + a * y1;
    y2 = (1 - a) * y1 + a * y2;
    filtered[i] = y2;
  }
  const out = new Float32Array(Math.floor(samples.length / factor));
  for (let i = 0; i < out.length; i++) out[i] = filtered[i * factor];
  return { samples: out, rate: rate / factor };
}

/** The sung pitch every 10 ms, where there is one: loud enough, clear enough, in range. */
export function pitchTrack(raw: Float32Array, rawRate: number): Frame[] {
  const { samples, rate } = downsample(raw, rawRate);
  let size = 512;
  while (size < 0.05 * rate) size *= 2; // two periods of a bass's low notes
  const hop = Math.max(1, Math.round(HOP * rate));
  const detector = PitchDetector.forFloat32Array(size);
  detector.minVolumeDecibels = -45;

  // Quiet frames are breath and room: anything well under the take's own loud level.
  const levels: number[] = [];
  for (let at = 0; at + size <= samples.length; at += hop) levels.push(rms(samples, at, size));
  const loud = [...levels].sort((a, b) => a - b)[Math.floor(levels.length * 0.95)] ?? 0;
  const floor = Math.max(0.003, loud * 0.12);

  const frames: Frame[] = [];
  const window = new Float32Array(size);
  for (let k = 0, at = 0; at + size <= samples.length; k++, at += hop) {
    if (levels[k] < floor) continue;
    window.set(samples.subarray(at, at + size));
    const [hz, clarity] = detector.findPitch(window, rate);
    if (clarity >= CLARITY && hz >= LOWEST && hz <= HIGHEST) frames.push({ t: (at + size / 2) / rate, hz });
  }
  return frames;
}

function rms(samples: Float32Array, at: number, size: number): number {
  let sum = 0;
  for (let i = at; i < at + size; i++) sum += samples[i] * samples[i];
  return Math.sqrt(sum / size);
}

/** Distance in cents from the nearest octave of `midi`, and which octave that is. */
function folded(hz: number, midi: number): { cents: number; octave: number } {
  const c = cents(hz, midi);
  const octave = Math.round(c / 1200);
  return { cents: c - octave * 1200, octave };
}

/** Seconds to add to the expected times so they line up with the singing (lag + latency). */
export function alignOffset(frames: Frame[], expected: Expected[], earliest = -0.25, latest = 0.8): number {
  if (!frames.length || !expected.length) return 0;
  let best = 0;
  let bestScore = -1;
  for (let offset = earliest; offset <= latest + 1e-9; offset += HOP) {
    let score = 0;
    let n = 0;
    for (const f of frames) {
      const t = f.t - offset;
      while (n < expected.length && expected[n].end <= t) n++;
      if (n >= expected.length) break;
      const e = expected[n];
      if (t >= e.start && Math.abs(folded(f.hz, e.pitch).cents) <= 100) score++;
    }
    // Ties go to the offset nearest zero: a singer on time should not be moved.
    if (score > bestScore || (score === bestScore && Math.abs(offset) < Math.abs(best))) {
      best = offset;
      bestScore = score;
    }
  }
  return Math.round(best * 100) / 100;
}

const median = (values: number[]) => {
  const s = [...values].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};

/** A verdict for each expected note that the take lasted long enough to hear. */
export function judge(frames: Frame[], expected: Expected[], offset: number, takeEnd = Infinity): Verdict[] {
  const verdicts: Verdict[] = [];
  let f = 0;
  for (const e of expected) {
    const length = e.end - e.start;
    // The middle of the note: skip the scoop in and the fall away, more of a long note.
    const from = e.start + offset + Math.min(0.1, length * 0.25);
    if (from >= takeEnd - 0.05) break; // the take stopped before this note
    const to = Math.min(e.end + offset - Math.min(0.06, length * 0.15), takeEnd); // a cut-off note: what there is
    while (f < frames.length && frames[f].t < from) f++;
    const inside: Frame[] = [];
    for (let k = f; k < frames.length && frames[k].t <= to; k++) inside.push(frames[k]);
    const slots = Math.max(1, Math.floor((to - from) / HOP));
    // Heard: a few frames, or most of a very short window.
    if (inside.length < Math.min(3, slots) || inside.length < slots * 0.3) {
      verdicts.push({ index: e.index, pitch: e.pitch, status: 'missed', cents: null, sung: null, octave: 0 });
      continue;
    }
    // The octave most frames sit in; a voice an octave off the written part is still in tune.
    const octaves = inside.map((fr) => folded(fr.hz, e.pitch).octave);
    const octave = Math.round(median(octaves));
    const c = median(inside.map((fr) => cents(fr.hz, e.pitch) - octave * 1200));
    const sung = midiOf(median(inside.map((fr) => fr.hz)));
    const status: Status = Math.abs(c) <= IN_TUNE ? 'good' : c > 0 ? 'sharp' : 'flat';
    verdicts.push({ index: e.index, pitch: e.pitch, status, cents: Math.round(c), sung, octave });
  }
  return verdicts;
}

/** Track, align and judge a take: the whole check. */
export function check(samples: Float32Array, rate: number, expected: Expected[]): { verdicts: Verdict[]; offset: number } {
  const frames = pitchTrack(samples, rate);
  const offset = alignOffset(frames, expected);
  return { verdicts: judge(frames, expected, offset, samples.length / rate), offset };
}

const NAMES = ['C', 'C♯', 'D', 'E♭', 'E', 'F', 'F♯', 'G', 'A♭', 'A', 'B♭', 'B'];

/** A pitch's name with its octave, as singers read it: 60 is C4. */
export function noteName(midi: number): string {
  const m = Math.round(midi);
  return `${NAMES[((m % 12) + 12) % 12]}${Math.floor(m / 12) - 1}`;
}
