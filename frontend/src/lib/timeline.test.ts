// node --test src/lib/*.test.ts (Node runs TypeScript directly by stripping the types)
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  BACKGROUND_VOLUME,
  beatName,
  buildTimeline,
  countIn,
  defaultMix,
  locate,
  span,
  translate,
  whereIs,
} from './timeline.ts';
import type { Measure, Note, Player } from './types.ts';

const bar = (index: number, start: number, length = 4, beats = 4, beat_type = 4, pickup = false): Measure => ({
  index,
  number: index + 1,
  start,
  length,
  beats,
  beat_type,
  pickup,
});
const note = (voice: number, onset: number, measure: number, extra: Partial<Note> = {}): Note => ({
  voice,
  onset,
  duration: 1,
  sound: 1,
  pitch: 60 + voice,
  staff: 0,
  measure,
  ...extra,
});

function player(measures: Measure[], notes: Note[], performed: Player['performed'] = []): Player {
  return {
    title: 't', composer: '', filename: 't.pdf', tempo: { bpm: 100, source: 'default' },
    parts: [], staves: [], measures, performed, voices: [], featured: 0, notes, warnings: [],
    downloads: { zip: 'x', files: 0 }, pages: 1,
  };
}

// Bars 1-2 repeat, then bar 3: performed order 1 2 1 2 3.
const REPEAT = player(
  [bar(0, 0), bar(1, 4), bar(2, 8)],
  [note(0, 0, 0), note(0, 4, 1), note(0, 8, 2), note(1, 6, 1, { sound: 3 }), note(1, 7, 1, { sound: 0, tied: true })],
  [
    { measure: 0, start: 0, pass: 1 },
    { measure: 1, start: 4, pass: 1 },
    { measure: 0, start: 8, pass: 2 },
    { measure: 1, start: 12, pass: 2 },
    { measure: 2, start: 16, pass: 1 },
  ],
);

test('performed order plays the repeat, written order does not', () => {
  const performed = buildTimeline(REPEAT, 'performed');
  const written = buildTimeline(REPEAT, 'written');
  assert.deepEqual(
    performed.notes.filter((n) => n.voice === 0).map((n) => n.start),
    [0, 4, 8, 12, 16],
  );
  assert.equal(performed.total, 20);
  assert.deepEqual(written.notes.filter((n) => n.voice === 0).map((n) => n.start), [0, 4, 8]);
  assert.equal(written.total, 12);
});

test('a tied note sounds once, for the whole tie', () => {
  const written = buildTimeline(REPEAT, 'written');
  const alto = written.notes.filter((n) => n.voice === 1);
  assert.deepEqual(alto.map((n) => [n.start, n.length]), [[6, 3]]);
});

test('clicks: a pickup counts as the end of a bar, compound time counts dotted beats', () => {
  const pickup = buildTimeline(player([bar(0, 0, 1, 4, 4, true), bar(1, 1)], []), 'written');
  assert.deepEqual(pickup.clicks.map((c) => [c.at, c.accent]), [[0, false], [1, true], [2, false], [3, false], [4, false]]);
  const sixEight = buildTimeline(player([bar(0, 0, 3, 6, 8)], []), 'written');
  assert.deepEqual(sixEight.clicks.map((c) => c.at), [0, 1.5]);
  assert.deepEqual(countIn(player([bar(0, 0, 3, 6, 8)], [])), { beats: 2, beat: 1.5 });
});

test('locate finds the bar and how far into it', () => {
  const t = buildTimeline(REPEAT, 'performed');
  const at = locate(t, 13)!;
  assert.equal(at.segment.measure, 1);
  assert.equal(at.fraction, 0.25);
});

test('switching order keeps the musical spot, preferring the nearest pass', () => {
  const performed = buildTimeline(REPEAT, 'performed');
  const written = buildTimeline(REPEAT, 'written');
  assert.equal(translate(performed, written, 13), 5); // second pass of bar 2 -> bar 2
  assert.equal(translate(written, performed, 5), 5); // bar 2 -> its first pass
  assert.equal(translate(performed, written, 17), 9);
});

test('the default mix is the server default', () => {
  const mix = defaultMix(4, 1);
  assert.deepEqual(mix.map((c) => c.volume), [BACKGROUND_VOLUME, 1, BACKGROUND_VOLUME, BACKGROUND_VOLUME]);
  assert.deepEqual(mix.map((c) => c.pan), [-0.5, 0, 0.5, -0.5]);
});

test('a range of bars across a repeat plays the repeat out', () => {
  const performed = buildTimeline(REPEAT, 'performed');
  assert.deepEqual(span(performed, 0, 1), { from: 0, to: 8 });
  assert.deepEqual(span(performed, 1, 2), { from: 4, to: 20 });
  assert.deepEqual(span(buildTimeline(REPEAT, 'written'), 1, 2), { from: 4, to: 12 });
  assert.equal(span(performed, 2, 0), null); // bar 1 is never played after bar 3
});

test('notes are placed by bar and beat, a pickup counting from the end of its bar', () => {
  const p = player([bar(0, 0, 1, 4, 4, true), bar(1, 1)], [note(0, 0, 0), note(0, 2.5, 1)]);
  p.measures[0].number = 0; // a pickup is bar 0, the first full bar is bar 1
  p.measures[1].number = 1;
  assert.deepEqual(whereIs(p, p.notes[0]), { bar: 0, beat: 4 });
  assert.deepEqual(whereIs(p, p.notes[1]), { bar: 1, beat: 2.5 });
  const compound = player([bar(0, 0, 3, 6, 8)], [note(0, 1.5, 0)]);
  assert.deepEqual(whereIs(compound, compound.notes[0]), { bar: 1, beat: 2 }); // 6/8 counts in two
  assert.deepEqual(['2', '2½', '3¼', '1.3'], [2, 2.5, 3.25, 1.3].map(beatName));
});
