// node --test src/lib/*.test.ts
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { alignOffset, check, downsample, noteName, pitchTrack, type Expected } from './pitch.ts';

const RATE = 48000;

/** A sung note: a fundamental with harmonics, 5.5 Hz vibrato, a soft start and end. */
function sing(take: Float32Array, midi: number, start: number, end: number, detune = 0) {
  const hz = 440 * 2 ** ((midi - 69 + detune / 100) / 12);
  let phase = 0;
  const a = Math.floor(start * RATE);
  const b = Math.min(take.length, Math.floor(end * RATE));
  for (let i = a; i < b; i++) {
    const t = (i - a) / RATE;
    const vibrato = 1 + 0.006 * Math.sin(2 * Math.PI * 5.5 * t);
    phase += (2 * Math.PI * hz * vibrato) / RATE;
    const env = Math.min(1, t / 0.04, (b - i) / RATE / 0.04);
    take[i] += 0.3 * env * (Math.sin(phase) + 0.5 * Math.sin(2 * phase) + 0.25 * Math.sin(3 * phase));
  }
}

function noise(take: Float32Array, level: number) {
  let seed = 7;
  for (let i = 0; i < take.length; i++) {
    seed = (seed * 1103515245 + 12345) % 2 ** 31;
    take[i] += level * (seed / 2 ** 31 - 0.5);
  }
}

// A tenor's phrase: half a second a note, from one second into the take.
const melody = [55, 57, 59, 60, 62, 60, 59, 57];
const expected: Expected[] = melody.map((pitch, i) => ({ index: i, pitch, start: 1 + i * 0.5, end: 1.5 + i * 0.5 }));

test('a steady tone is found at its pitch', () => {
  const take = new Float32Array(RATE);
  sing(take, 57, 0, 1);
  const frames = pitchTrack(take, RATE);
  assert.ok(frames.length > 80);
  for (const f of frames) assert.ok(Math.abs(f.hz - 220) < 220 * 0.01, `${f.hz}`);
});

test('downsampling keeps the pitch and divides the rate', () => {
  const take = new Float32Array(RATE / 2);
  sing(take, 69, 0, 0.5);
  const { samples, rate } = downsample(take, RATE);
  assert.equal(rate, 16000);
  assert.equal(samples.length, take.length / 3);
});

test('a late singer is lined up, and each note is judged', () => {
  const take = new Float32Array(RATE * 6);
  melody.forEach((pitch, i) => {
    if (i === 5) return; // a note left out
    const detune = i === 3 ? 70 : i === 6 ? -60 : 8; // one sharp, one flat, the rest near enough
    sing(take, pitch, 1.2 + i * 0.5, 1.68 + i * 0.5, detune);
  });
  noise(take, 0.01);
  const { verdicts, offset } = check(take, RATE, expected);
  assert.ok(Math.abs(offset - 0.2) <= 0.03, `offset ${offset}`);
  assert.deepEqual(
    verdicts.map((v) => v.status),
    ['good', 'good', 'good', 'sharp', 'good', 'missed', 'flat', 'good'],
  );
  const sharp = verdicts[3];
  assert.ok(sharp.cents !== null && Math.abs(sharp.cents - 70) <= 10, `${sharp.cents}`);
  assert.equal(Math.round(sharp.sung!), 61); // a C sung near C♯
});

test('a voice an octave above the written part is in tune, and says so', () => {
  const take = new Float32Array(RATE * 6);
  melody.forEach((pitch, i) => sing(take, pitch + 12, 1 + i * 0.5, 1.48 + i * 0.5));
  const { verdicts } = check(take, RATE, expected);
  assert.ok(verdicts.every((v) => v.status === 'good' && v.octave === 1));
});

test('notes after the take stopped are not judged', () => {
  const take = new Float32Array(RATE * 2.6); // stopped during the fourth note
  melody.forEach((pitch, i) => sing(take, pitch, 1 + i * 0.5, 1.48 + i * 0.5));
  const { verdicts } = check(take, RATE, expected);
  assert.equal(verdicts.length, 3);
});

test('silence is not a pitch, and lines nothing up', () => {
  const take = new Float32Array(RATE * 3);
  noise(take, 0.002);
  assert.equal(pitchTrack(take, RATE).length, 0);
  assert.equal(alignOffset([], expected), 0);
});

test('notes are named as singers read them', () => {
  assert.equal(noteName(60), 'C4');
  assert.equal(noteName(70), 'B♭4');
  assert.equal(noteName(61.4), 'C♯4');
});
