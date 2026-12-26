import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DOMParser, XMLSerializer } from '@xmldom/xmldom';
import { ScoreEditor, keyAlter, keyName } from './edit.ts';

// A note: "E4", "F#4" (written sharp), "Fn4" (written natural), "r" (rest); then /length in
// divisions, then options.
type Spec = { p: string; d?: number; voice?: number; chord?: boolean; tie?: 'start' | 'stop'; lyric?: string; type?: string };

function note(n: Spec): string {
  const d = n.d ?? 1;
  const voice = `<voice>${n.voice ?? 1}</voice>`;
  const type = `<type>${n.type ?? 'quarter'}</type>`;
  if (n.p === 'r') return `<note><rest/><duration>${d}</duration>${voice}${type}</note>`;
  const [, step, sign, octave] = /^([A-G])([#bn]?)(\d)$/.exec(n.p)!;
  const alter = sign === '#' ? 1 : sign === 'b' ? -1 : 0;
  const accidental = sign ? `<accidental>${{ '#': 'sharp', b: 'flat', n: 'natural' }[sign]}</accidental>` : '';
  return (
    `<note>${n.chord ? '<chord/>' : ''}<pitch><step>${step}</step>${alter ? `<alter>${alter}</alter>` : ''}` +
    `<octave>${octave}</octave></pitch><duration>${d}</duration>${n.tie ? `<tie type="${n.tie}"/>` : ''}` +
    `${voice}${type}${accidental}<staff>1</staff>${n.lyric ? `<lyric><text>${n.lyric}</text></lyric>` : ''}</note>`
  );
}

const ATTRS = (fifths = 0, divisions = 1) =>
  `<attributes><divisions>${divisions}</divisions><key><fifths>${fifths}</fifths></key>` +
  `<time><beats>4</beats><beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes>`;

/** A score of one or more parts, each a list of bars (each bar: its inner XML). */
function score(...parts: string[][]): string {
  const list = parts.map((_, i) => `<score-part id="P${i + 1}"><part-name>Part ${i + 1}</part-name><part-abbreviation>P.</part-abbreviation></score-part>`);
  const body = parts.map(
    (bars, i) => `<part id="P${i + 1}">${bars.map((b, j) => `<measure number="${j + 1}">${b}</measure>`).join('')}</part>`,
  );
  return `<?xml version="1.0"?><score-partwise version="4.0"><part-list>${list.join('')}</part-list>${body.join('')}</score-partwise>`;
}

const bar = (...notes: Spec[]) => notes.map(note).join('');
const open = (xml: string) => new ScoreEditor(new DOMParser().parseFromString(xml, 'text/xml') as unknown as Document);
const text = (e: ScoreEditor) => new XMLSerializer().serializeToString(e.doc as never);

/** Every note as "id:pitch" (with ♯/♭ from its alter) or "id:r", with lengths: E4/1. */
function notes(e: ScoreEditor): string[] {
  const out: string[] = [];
  const list = e.doc.getElementsByTagName('note');
  for (let i = 0; i < list.length; i++) {
    const n = list.item(i)!;
    const get = (name: string) => n.getElementsByTagName(name).item(0)?.textContent ?? '';
    const alter = Number(get('alter') || 0);
    const pitch = get('step') ? `${get('step')}${['♭', '', '♯'][alter + 1]}${get('octave')}` : 'r';
    out.push(`${pitch}/${get('duration')}${n.getElementsByTagName('chord').length ? '+' : ''}`);
  }
  return out;
}

const ids = (e: ScoreEditor) => {
  const list = e.doc.getElementsByTagName('note');
  return Array.from({ length: list.length }, (_, i) => list.item(i)!.getAttribute('id')!);
};

test('every note gets an id the drawing keeps, without clashing with ids already there', () => {
  const e = open(score([ATTRS() + bar({ p: 'C4' }, { p: 'D4' }).replace('<note>', '<note id="e-1">')]));
  assert.deepEqual(ids(e), ['e-1', 'e-2']);
});

test('a key gives its sharps and flats', () => {
  assert.equal(keyAlter(2, 'C'), 1);
  assert.equal(keyAlter(2, 'G'), 0);
  assert.equal(keyAlter(-3, 'A'), -1);
  assert.equal(keyAlter(-3, 'D'), 0);
  assert.equal(keyName(-1), 'F major / D minor (1♭)');
});

test('a note moved to another line takes what the key gives it', () => {
  const e = open(score([ATTRS(1) + bar({ p: 'E4' }, { p: 'G4' }, { p: 'A4' }, { p: 'B4' })]));
  const [first] = ids(e);
  const moved = e.step(first, 1)!;
  assert.deepEqual(notes(e)[0], 'F♯4/1');
  assert.equal(moved.layout, false);
  assert.ok(moved.audible);
  assert.deepEqual(moved.moved, [{ id: first, pname: 'f', oct: 4 }]);
  assert.deepEqual(moved.pitches.get(first), [64, 66]);
  e.step(first, -7);
  assert.equal(notes(e)[0], 'F♯3/1');
});

test('a written accidental moves with its note and carries on in the bar', () => {
  // F♯ written, then an F the sharp carries to; moving the first off F frees the second.
  const e = open(score([ATTRS() + bar({ p: 'F#4' }, { p: 'F4' }, { p: 'G4' }, { p: 'A4' })]));
  const [first, second] = ids(e);
  assert.equal(notes(e)[1], 'F4/1'); // as the engine wrote it
  e.accidental(second, 'sharp');
  e.accidental(second, 'sharp'); // the same sign again takes it off: the carried sharp is back
  assert.equal(notes(e)[1], 'F♯4/1');
  const result = e.step(first, 1)!;
  assert.deepEqual(notes(e).slice(0, 2), ['G♯4/1', 'F4/1']);
  assert.deepEqual(result.pitches.get(second), [66, 65]);
});

test('sharps, flats and naturals are written on a note and taken off again', () => {
  const e = open(score([ATTRS(-1) + bar({ p: 'B4' }, { p: 'B4' }, { p: 'C5' }, { p: 'D5' })]));
  const [first, second] = ids(e);
  assert.deepEqual(notes(e).slice(0, 2), ['B4/1', 'B4/1']); // as the engine wrote them
  e.accidental(first, 'natural');
  assert.deepEqual(notes(e).slice(0, 2), ['B4/1', 'B4/1']); // a natural carries on
  e.accidental(first, 'flat');
  assert.deepEqual(notes(e).slice(0, 2), ['B♭4/1', 'B♭4/1']);
  assert.equal(e.info(first)!.accidental, 'flat');
  e.accidental(first, null);
  assert.deepEqual(notes(e).slice(0, 2), ['B♭4/1', 'B♭4/1']); // the key's flat
  assert.equal(e.info(first)!.accidental, null);
  assert.equal(e.info(second)!.name, 'B♭4');
});

test('a key change re-reads every note it covers, in every part, until the next change', () => {
  const xml = score(
    [ATTRS() + bar({ p: 'F4' }, { p: 'C5' }, { p: 'G4' }, { p: 'A4' }), bar({ p: 'F4' }, { p: 'Fn4' }, { p: 'C5' }, { p: 'D5' })],
    [ATTRS() + bar({ p: 'C4', d: 4, type: 'whole' }), bar({ p: 'F3', d: 4, type: 'whole' })],
  );
  const e = open(xml);
  const result = e.setKey(1, 2)!;
  assert.deepEqual(notes(e), ['F4/1', 'C5/1', 'G4/1', 'A4/1', 'F♯4/1', 'F4/1', 'C♯5/1', 'D5/1', 'C4/4', 'F♯3/4']);
  assert.equal(e.keyAt(1), 2);
  assert.equal(e.keyAt(0), 0);
  assert.ok(result.audible && result.layout);
  assert.equal(e.doc.getElementsByTagName('key').length, 4); // bar 2 of each part has its own
  assert.equal(e.setKey(1, 2), null); // nothing to change
  e.setKey(1, 0); // back to the key in force: the change goes
  assert.equal(e.doc.getElementsByTagName('key').length, 2);
  assert.deepEqual(notes(e).slice(4, 8), ['F4/1', 'F4/1', 'C5/1', 'D5/1']);
});

test('a tied note moves with the note it is tied from, across the bar line', () => {
  const e = open(score([ATTRS(1) + bar({ p: 'C4', d: 3, type: 'half' }, { p: 'E4', tie: 'start' }), bar({ p: 'E4', tie: 'stop' }, { p: 'r', d: 3 })]));
  const tied = ids(e)[1];
  e.step(tied, 1);
  assert.deepEqual(notes(e), ['C4/3', 'F♯4/1', 'F♯4/1', 'r/3']);
});

test('a deleted note leaves a rest, or leaves its chord', () => {
  const e = open(score([ATTRS() + bar({ p: 'C4', lyric: 'Glo' }, { p: 'E4', chord: true }, { p: 'D4' }, { p: 'E4' }, { p: 'F4' })]));
  const [head, , third] = ids(e);
  e.remove(head);
  assert.deepEqual(notes(e), ['E4/1', 'D4/1', 'E4/1', 'F4/1']);
  assert.equal(e.doc.getElementsByTagName('lyric').length, 1); // the syllable stays with the chord
  e.remove(third);
  assert.deepEqual(notes(e), ['E4/1', 'r/1', 'E4/1', 'F4/1']);
  assert.ok(e.info(third)!.rest);
});

test('a rest becomes a note near the line it is in, and a note gains a chord note above', () => {
  const e = open(score([ATTRS() + bar({ p: 'A4' }, { p: 'r' }, { p: 'r', d: 2, type: 'half' })]));
  const [first, rest] = ids(e);
  e.restToNote(rest, 'C');
  assert.equal(notes(e)[1], 'C5/1'); // the C nearest the A before it
  e.addToChord(first, 'E');
  assert.deepEqual(notes(e).slice(0, 3), ['A4/1', 'E5/1+', 'C5/1']);
  const added = ids(e)[1];
  assert.equal(e.info(added)!.chord, true);
  assert.equal(e.info(added)!.type, 'quarter');
});

test('a shorter note leaves a rest, so the bar and the other voices stay as they were', () => {
  const xml = score([ATTRS(0, 2) + bar({ p: 'C5', d: 4, type: 'half' }, { p: 'D5', d: 4, type: 'half' }) + '<backup><duration>8</duration></backup>' + bar({ p: 'C4', d: 8, voice: 2, type: 'whole' })]);
  const e = open(xml);
  const first = ids(e)[0];
  e.setLength(first, 'quarter', 0);
  assert.deepEqual(notes(e), ['C5/2', 'r/2', 'D5/4', 'C4/8']);
  assert.equal(e.info(first)!.fill, 0);
  e.setLength(first, 'half', 0); // longer again: it takes the rest's time back
  assert.deepEqual(notes(e), ['C5/4', 'D5/4', 'C4/8']);
  e.setLength(first, 'half', 1); // longer than the bar: the line overfills, the alto stays put
  assert.equal(e.info(first)!.fill, 1);
  assert.equal(e.doc.getElementsByTagName('backup').item(0)!.textContent!.trim(), '10');
});

test('a length the divisions cannot count makes the bar count finer, and only that bar', () => {
  const e = open(score([ATTRS() + bar({ p: 'C5' }, { p: 'D5' }, { p: 'E5' }, { p: 'F5' }), bar({ p: 'G5', d: 4, type: 'whole' })]));
  e.setLength(ids(e)[0], '16th', 0);
  assert.deepEqual(notes(e), ['C5/1', 'r/3', 'D5/4', 'E5/4', 'F5/4', 'G5/4']); // a dotted eighth rest
  const divisions = e.doc.getElementsByTagName('divisions');
  assert.deepEqual([0, 1].map((i) => divisions.item(i)!.textContent), ['4', '1']);
  assert.equal(e.info(ids(e)[0])!.fill, 0);
});

test('a time signature is set from a bar on, and setting the one in force takes it off', () => {
  const e = open(score([ATTRS() + bar({ p: 'C4', d: 4, type: 'whole' }), bar({ p: 'D4', d: 4, type: 'whole' })]));
  e.setTime(1, 3, 4);
  assert.deepEqual(e.timeAt(1), { beats: 3, beatType: 4 });
  assert.deepEqual(e.timeAt(0), { beats: 4, beatType: 4 });
  e.setTime(1, 4, 4);
  assert.equal(e.doc.getElementsByTagName('time').length, 1);
});

test('a part is renamed, and its old abbreviation goes with the old name', () => {
  const e = open(score([ATTRS() + bar({ p: 'C4', d: 4, type: 'whole' })]));
  e.renamePart('P1', '  Soprano  ');
  assert.deepEqual(e.partList(), [{ id: 'P1', name: 'Soprano' }]);
  assert.equal(e.doc.getElementsByTagName('part-abbreviation').length, 0);
  assert.equal(e.renamePart('P1', 'Soprano'), null);
});

test('undo takes every edit back exactly, and redo puts it back', () => {
  const xml = score(
    [ATTRS() + bar({ p: 'C5' }, { p: 'D5' }, { p: 'E5' }, { p: 'r' }), bar({ p: 'F5', d: 4, type: 'whole' })],
    [ATTRS() + bar({ p: 'C4', d: 4, type: 'whole' }), bar({ p: 'F3', d: 4, type: 'whole' })],
  );
  const e = open(xml);
  const original = text(e);
  const [c, d, , rest] = ids(e);
  e.step(c, 2);
  e.accidental(d, 'flat');
  e.setKey(1, -3);
  e.setLength(d, 'eighth', 0);
  e.restToNote(rest, 'G');
  e.renamePart('P2', 'Bass');
  e.setTime(1, 2, 2);
  e.remove(c);
  const edited = text(e);
  assert.equal(e.count, 8);
  while (e.canUndo) assert.ok(e.undo()!.layout);
  assert.equal(text(e), original);
  while (e.canRedo) e.redo();
  assert.equal(text(e), edited);
});

test('an edit that cannot be made changes nothing and is not kept', () => {
  const e = open(score([ATTRS() + bar({ p: 'C0', d: 4, type: 'whole' })]));
  const before = text(e);
  assert.equal(e.step(ids(e)[0], -1), null);
  assert.equal(e.setKey(0, 9), null);
  assert.equal(e.remove('nope'), null);
  assert.equal(text(e), before);
  assert.equal(e.canUndo, false);
});

test('left and right go along the line, across bar lines', () => {
  const e = open(score([ATTRS() + bar({ p: 'C5', d: 2, type: 'half' }, { p: 'E5', chord: true, d: 2, type: 'half' }, { p: 'D5', d: 2, type: 'half' }), bar({ p: 'E5', d: 4, type: 'whole' })]));
  const [c, , d, e5] = ids(e);
  assert.equal(e.neighbour(c, 1), d);
  assert.equal(e.neighbour(d, 1), e5);
  assert.equal(e.neighbour(e5, -1), d);
  assert.equal(e.neighbour(c, -1), null);
});
