// Corrections to the recognized score, made on its MusicXML in the browser. Saving sends the
// whole corrected score to the server, which reads it again; until then the edits live here,
// with an undo history.
//
// Every edit keeps the score what a printed page would say: a note moved to another line takes
// the sharp or flat that the key and the bar's earlier accidentals give it, a key change
// re-reads every note it covers, and a note made shorter leaves a rest so the other voices stay
// where they are. Only plain DOM calls are used (no querySelector), so this runs on the
// browser's XML documents and on @xmldom/xmldom's in the tests.

export type Step = 'C' | 'D' | 'E' | 'F' | 'G' | 'A' | 'B';
export type Accidental = 'sharp' | 'flat' | 'natural';
export type NoteType = 'whole' | 'half' | 'quarter' | 'eighth' | '16th';

export const STEPS: Step[] = ['C', 'D', 'E', 'F', 'G', 'A', 'B'];
export const NOTE_TYPES: NoteType[] = ['whole', 'half', 'quarter', 'eighth', '16th'];
const SEMITONES = [0, 2, 4, 5, 7, 9, 11];
const SHARPS: Step[] = ['F', 'C', 'G', 'D', 'A', 'E', 'B']; // the order a key adds them
const QUARTERS: Record<string, number> = {
  breve: 8, whole: 4, half: 2, quarter: 1, eighth: 0.5, '16th': 0.25, '32nd': 0.125, '64th': 0.0625,
}; // prettier-ignore
const WRITTEN: Record<string, number> = {
  sharp: 1, flat: -1, natural: 0, 'double-sharp': 2, 'sharp-sharp': 2, 'flat-flat': -2,
  'natural-sharp': 1, 'natural-flat': -1,
}; // prettier-ignore
// MusicXML's order for a note's and an attributes block's children.
const NOTE_ORDER = [
  'grace', 'cue', 'chord', 'pitch', 'unpitched', 'rest', 'duration', 'tie', 'instrument', 'footnote', 'level',
  'voice', 'type', 'dot', 'accidental', 'time-modification', 'stem', 'notehead', 'notehead-text', 'staff', 'beam',
  'notations', 'lyric', 'play', 'listen',
]; // prettier-ignore
const ATTRIBUTE_ORDER = [
  'footnote', 'level', 'divisions', 'key', 'time', 'staves', 'part-symbol', 'instruments', 'clef', 'staff-details',
  'transpose', 'for-part', 'directive', 'measure-style',
]; // prettier-ignore
const EPS = 1e-6;

/** A diatonic step count: octave × 7 + the step's place, so C4 is 28 and B3 is 27. */
interface Pitch {
  step: Step;
  alter: number;
  octave: number;
}
const diatonic = (p: { step: Step; octave: number }) => p.octave * 7 + STEPS.indexOf(p.step);
const fromDiatonic = (n: number) => ({ step: STEPS[((n % 7) + 7) % 7], octave: Math.floor(n / 7) });
export const midiOf = (p: Pitch) => 12 * (p.octave + 1) + SEMITONES[STEPS.indexOf(p.step)] + p.alter;

/** What the key gives a step: +1 for its sharps, -1 for its flats. */
export function keyAlter(fifths: number, step: Step): number {
  if (fifths > 0) return SHARPS.indexOf(step) < fifths ? 1 : 0;
  if (fifths < 0) return SHARPS.slice().reverse().indexOf(step) < -fifths ? -1 : 0;
  return 0;
}

const KEY_NAMES = ['C♭', 'G♭', 'D♭', 'A♭', 'E♭', 'B♭', 'F', 'C', 'G', 'D', 'A', 'E', 'B', 'F♯', 'C♯'];
const MINOR_NAMES = ['A♭', 'E♭', 'B♭', 'F', 'C', 'G', 'D', 'A', 'E', 'B', 'F♯', 'C♯', 'G♯', 'D♯', 'A♯'];
/** "D major / B minor (2♯)" for a key's fifths. */
export function keyName(fifths: number): string {
  const sign = fifths > 0 ? `${fifths}♯` : fifths < 0 ? `${-fifths}♭` : 'no ♯ or ♭';
  return `${KEY_NAMES[fifths + 7]} major / ${MINOR_NAMES[fifths + 7]} minor (${sign})`;
}

export function pitchName(p: Pitch): string {
  const sign = { [-2]: '𝄫', [-1]: '♭', 0: '', 1: '♯', 2: '𝄪' }[p.alter] ?? '';
  return `${p.step}${sign}${p.octave}`;
}

// --- plain DOM -------------------------------------------------------------------------------

const isElement = (n: Node | null): n is Element => !!n && n.nodeType === 1;

function kids(el: Element, name?: string): Element[] {
  const out: Element[] = [];
  for (let n = el.firstChild; n; n = n.nextSibling) if (isElement(n) && (!name || n.nodeName === name)) out.push(n);
  return out;
}
const kid = (el: Element, name: string): Element | null => kids(el, name)[0] ?? null;
const textOf = (el: Element, name: string): string | null => kid(el, name)?.textContent?.trim() ?? null;
const numberOf = (el: Element, name: string, fallback = 0) => {
  const n = Number(textOf(el, name));
  return Number.isFinite(n) && textOf(el, name) !== null ? n : fallback;
};

/** Put `el` into `parent` where `order` says it goes. */
function place(parent: Element, el: Element, order: string[]) {
  const rank = order.indexOf(el.nodeName);
  const before = kids(parent).find((c) => order.indexOf(c.nodeName) > rank) ?? null;
  parent.insertBefore(el, before);
}

function setChild(parent: Element, name: string, value: string, order: string[]): Element {
  let el = kid(parent, name);
  if (!el) {
    el = parent.ownerDocument!.createElement(name);
    place(parent, el, order);
  }
  el.textContent = value;
  return el;
}

function drop(parent: Element, ...names: string[]) {
  for (const name of names) for (const el of kids(parent, name)) parent.removeChild(el);
}

/** Swap two elements' contents (children and attributes), each staying where it is, so an
 * element other edits point at stays in the score through undo and redo. */
function exchange(a: Element, b: Element) {
  const nodes = (el: Element) => {
    const out: Node[] = [];
    for (let n = el.firstChild; n; n = n.nextSibling) out.push(n);
    return out;
  };
  const attributes = (el: Element) => {
    const out: [string, string][] = [];
    for (let i = 0; i < el.attributes.length; i++) out.push([el.attributes.item(i)!.name, el.attributes.item(i)!.value]);
    return out;
  };
  const [ak, bk, aa, ba] = [nodes(a), nodes(b), attributes(a), attributes(b)];
  for (const n of ak) a.removeChild(n);
  for (const n of bk) a.appendChild(n);
  for (const n of ak) b.appendChild(n);
  for (const [name] of aa) a.removeAttribute(name);
  for (const [name] of ba) b.removeAttribute(name);
  for (const [name, value] of ba) a.setAttribute(name, value);
  for (const [name, value] of aa) b.setAttribute(name, value);
}

function elementsByName(root: Document | Element, name: string): Element[] {
  const list = root.getElementsByTagName(name);
  const out: Element[] = [];
  for (let i = 0; i < list.length; i++) out.push(list.item(i)!);
  return out;
}

// --- reading the score -------------------------------------------------------------------------

interface Placed {
  el: Element;
  start: number; // in the measure's divisions
  staff: number;
  voice: string;
}

/** A measure's notes with their onsets, in document order (chord notes share their head's). */
function placed(measure: Element): Placed[] {
  const out: Placed[] = [];
  let cursor = 0;
  let head = 0; // where the current chord starts
  for (const el of kids(measure)) {
    if (el.nodeName === 'backup') cursor -= numberOf(el, 'duration');
    else if (el.nodeName === 'forward') cursor += numberOf(el, 'duration');
    else if (el.nodeName === 'note') {
      if (!kid(el, 'chord')) {
        head = cursor;
        if (!kid(el, 'grace')) cursor += numberOf(el, 'duration');
      }
      out.push({ el, start: head, staff: numberOf(el, 'staff', 1), voice: textOf(el, 'voice') ?? '1' });
    }
  }
  return out;
}

function pitchOf(note: Element): Pitch | null {
  const p = kid(note, 'pitch');
  if (!p) return null;
  const step = (textOf(p, 'step') ?? 'C').toUpperCase() as Step;
  return { step: STEPS.includes(step) ? step : 'C', alter: numberOf(p, 'alter'), octave: numberOf(p, 'octave', 4) };
}

function writePitch(note: Element, p: Pitch) {
  let el = kid(note, 'pitch');
  if (!el) {
    el = note.ownerDocument!.createElement('pitch');
    place(note, el, NOTE_ORDER);
  }
  const order = ['step', 'alter', 'octave'];
  setChild(el, 'step', p.step, order);
  if (p.alter) setChild(el, 'alter', String(p.alter), order);
  else drop(el, 'alter');
  setChild(el, 'octave', String(p.octave), order);
}

/** The alteration a written accidental fixes; 'other' for one this cannot follow (quarter tones). */
function written(note: Element): number | 'other' | undefined {
  const sign = textOf(note, 'accidental');
  if (sign === null) return undefined;
  return sign in WRITTEN ? WRITTEN[sign] : 'other';
}

const isRest = (note: Element) => !!kid(note, 'rest');
const tieTypes = (note: Element) => kids(note, 'tie').map((t) => t.getAttribute('type'));
const tiedFrom = (note: Element) => tieTypes(note).includes('stop');
const tiedTo = (note: Element) => tieTypes(note).includes('start');

export interface Context {
  divisions: number;
  fifths: number;
  beats: number;
  beatType: number;
  clefs: Map<number, { sign: string; line: number; octave: number }>;
}

function applyAttributes(ctx: Context, attrs: Element) {
  const divisions = numberOf(attrs, 'divisions', 0);
  if (divisions > 0) ctx.divisions = divisions;
  const key = kid(attrs, 'key');
  if (key && textOf(key, 'fifths') !== null) ctx.fifths = numberOf(key, 'fifths');
  const time = kid(attrs, 'time');
  if (time && textOf(time, 'beats') !== null) {
    ctx.beats = numberOf(time, 'beats', 4);
    ctx.beatType = numberOf(time, 'beat-type', 4);
  }
  for (const clef of kids(attrs, 'clef')) {
    const staff = Number(clef.getAttribute('number') || 1);
    ctx.clefs.set(staff, {
      sign: textOf(clef, 'sign') ?? 'G',
      line: numberOf(clef, 'line', 2),
      octave: numberOf(clef, 'clef-octave-change'),
    });
  }
}

/** The first `<attributes>` of a measure, if it comes before any note. */
function leading(measure: Element): Element | null {
  for (const el of kids(measure)) {
    if (el.nodeName === 'attributes') return el;
    if (['note', 'backup', 'forward'].includes(el.nodeName)) return null;
  }
  return null;
}

function leadingOrNew(measure: Element): Element {
  const found = leading(measure);
  if (found) return found;
  const attrs = measure.ownerDocument!.createElement('attributes');
  const first = kids(measure).find(
    (el) => el.nodeName !== 'print' && !(el.nodeName === 'barline' && el.getAttribute('location') === 'left'),
  );
  measure.insertBefore(attrs, first ?? null);
  return attrs;
}

// --- the editor --------------------------------------------------------------------------------

/** What an edit (or an undo) changed, for the drawing and for playback. */
export interface EditResult {
  label: string;
  /** The score must be drawn again from the MusicXML; else only `moved` notes changed place. */
  layout: boolean;
  moved: { id: string; pname: string; oct: number }[];
  /** Note id -> [MIDI before, MIDI after]; null where it does not sound (a rest, or gone). */
  pitches: Map<string, [number | null, number | null]>;
  /** Playback already follows it; otherwise it is heard once the score is saved. */
  audible: boolean;
  measure: number | null;
}

/** What the toolbar shows about a selected note or rest. */
export interface NoteInfo {
  id: string;
  rest: boolean;
  part: string; // the part's id
  partName: string;
  measure: number; // index in the part
  bar: string; // the printed measure number
  staff: number;
  name: string; // E♭4, or "rest"
  type: string;
  dots: number;
  accidental: string | null;
  chord: boolean;
  grace: boolean;
  /** How far this note's line overfills (+) or underfills (-) its bar, in quarter notes. */
  fill: number;
}

interface Change {
  live: Element;
  saved: Element;
}
interface Entry {
  label: string;
  changes: Change[];
  layout: boolean;
  audible: boolean;
  measure: number | null;
}

export class ScoreEditor {
  readonly doc: Document;
  private notes = new Map<string, Element>();
  private undoStack: Entry[] = [];
  private redoStack: Entry[] = [];
  private kept: Map<Element, Element> | null = null;
  private serial = 0;
  private used = new Set<string>();

  constructor(doc: Document) {
    this.doc = doc;
    for (const el of elementsByName(doc, '*')) {
      const id = el.getAttribute('id');
      if (id) this.used.add(id);
    }
    for (const note of elementsByName(doc, 'note')) if (!note.getAttribute('id')) note.setAttribute('id', this.newId());
    this.index();
  }

  get canUndo() {
    return this.undoStack.length > 0;
  }
  get canRedo() {
    return this.redoStack.length > 0;
  }
  /** Edits made and not undone. */
  get count() {
    return this.undoStack.length;
  }

  private newId(): string {
    let id: string;
    do id = `e-${++this.serial}`;
    while (this.used.has(id));
    this.used.add(id);
    return id;
  }

  private index() {
    this.notes.clear();
    for (const note of elementsByName(this.doc, 'note')) {
      const id = note.getAttribute('id');
      if (id) this.notes.set(id, note);
    }
  }

  private parts(): Element[] {
    return kids(this.doc.documentElement, 'part');
  }

  private locate(id: string) {
    const el = this.notes.get(id);
    const measure = el?.parentNode as Element | null;
    const part = measure?.parentNode as Element | null;
    if (!el || !measure || !part) return null;
    const measures = kids(part, 'measure');
    return { el, measure, part, measures, index: measures.indexOf(measure) };
  }

  /** The key, time, divisions and clefs in force at the start of `part`'s measure `index`:
   * with its own leading attributes, or (`own` false) as the bars before it leave them. */
  context(part: Element, index: number, own = true): Context {
    const ctx: Context = { divisions: 1, fifths: 0, beats: 4, beatType: 4, clefs: new Map() };
    const measures = kids(part, 'measure');
    for (let i = 0; i < index && i < measures.length; i++) {
      for (const attrs of kids(measures[i], 'attributes')) applyAttributes(ctx, attrs);
    }
    const first = own && measures[index] ? leading(measures[index]) : null;
    if (first) applyAttributes(ctx, first);
    return ctx;
  }

  /** Copy a measure (or a part's name) before its first change in this edit, for undo. */
  private keep(el: Element) {
    if (this.kept && !this.kept.has(el)) this.kept.set(el, el.cloneNode(true) as Element);
  }

  /** Run one edit: everything it changes is kept first, so it undoes as one step, and an edit
   * that changes nothing (or fails) leaves no trace. */
  private edit(
    label: string,
    how: { layout: boolean; audible: boolean; measure: number | null },
    fn: () => boolean,
  ): EditResult | null {
    const kept = (this.kept = new Map());
    let changed = false;
    try {
      changed = fn();
    } finally {
      this.kept = null;
      if (!changed) for (const [live, saved] of kept) exchange(live, saved);
      this.index();
    }
    if (!changed || !kept.size) return null;
    const entry: Entry = { label, changes: [...kept].map(([live, saved]) => ({ live, saved })), ...how };
    this.undoStack.push(entry);
    this.redoStack = [];
    return this.result(entry, false);
  }

  undo(): EditResult | null {
    const entry = this.undoStack.pop();
    if (!entry) return null;
    this.swap(entry);
    this.redoStack.push(entry);
    return this.result(entry, true);
  }

  redo(): EditResult | null {
    const entry = this.redoStack.pop();
    if (!entry) return null;
    this.swap(entry);
    this.undoStack.push(entry);
    return this.result(entry, true);
  }

  private swap(entry: Entry) {
    for (const c of entry.changes) exchange(c.live, c.saved);
    this.index();
  }

  /** Compare each changed measure as it was (saved) with how it is (live). */
  private result(entry: Entry, replayed: boolean): EditResult {
    const pitches = new Map<string, [number | null, number | null]>();
    const moved: EditResult['moved'] = [];
    const sounding = (root: Element) => {
      const out = new Map<string, { midi: number | null; step: string; octave: number }>();
      const notes = root.nodeName === 'note' ? [root] : elementsByName(root, 'note');
      for (const n of notes) {
        const id = n.getAttribute('id');
        const p = pitchOf(n);
        if (id) out.set(id, { midi: p && !kid(n, 'grace') ? midiOf(p) : null, step: p?.step ?? '', octave: p?.octave ?? 0 });
      }
      return out;
    };
    for (const { live, saved } of entry.changes) {
      const before = sounding(saved);
      const after = sounding(live);
      for (const id of new Set([...before.keys(), ...after.keys()])) {
        const b = before.get(id);
        const a = after.get(id);
        if ((b?.midi ?? null) !== (a?.midi ?? null)) pitches.set(id, [b?.midi ?? null, a?.midi ?? null]);
        if (a && b && a.step && (a.step !== b.step || a.octave !== b.octave)) {
          moved.push({ id, pname: a.step.toLowerCase(), oct: a.octave });
        }
      }
    }
    return {
      label: entry.label,
      layout: entry.layout || replayed,
      moved,
      pitches,
      audible: entry.audible,
      measure: entry.measure,
    };
  }

  // --- accidentals -------------------------------------------------------------------------

  /**
   * Give the notes of a measure the alterations the page implies: a written accidental, else
   * one written earlier in the bar on the same line or space of the same staff, else the key.
   * Only notes `touch` accepts are changed; a note tied from before keeps the pitch it was
   * tied from, and the notes tied on from a changed one follow it.
   */
  private respell(measure: Element, fifths: number, touch: (p: Placed) => boolean) {
    const all = placed(measure).filter((p) => pitchOf(p.el) && !isRest(p.el));
    const order = all.map((p, i) => ({ p, i })).sort((a, b) => a.p.start - b.p.start || a.i - b.i);
    const carried = new Map<string, number>();
    const changed: Element[] = [];
    for (const { p } of order) {
      const pitch = pitchOf(p.el)!;
      const where = `${p.staff}|${pitch.step}${pitch.octave}`;
      const sign = written(p.el);
      if (sign === 'other') continue;
      let alter: number;
      if (sign !== undefined) {
        carried.set(where, sign);
        alter = sign;
      } else if (tiedFrom(p.el)) {
        continue;
      } else alter = carried.get(where) ?? keyAlter(fifths, pitch.step);
      if (touch(p) && alter !== pitch.alter) {
        this.keep(measure);
        writePitch(p.el, { ...pitch, alter });
        changed.push(p.el);
      }
    }
    for (const el of changed) this.followTie(el);
  }

  /** Respell `note` and what comes after it in its bar on the lines it was and is on. */
  private respellAround(note: Element, lines: string[]) {
    const at = this.locate(note.getAttribute('id') ?? '');
    if (!at) return;
    const here = placed(at.measure).find((p) => p.el === note);
    const fifths = this.context(at.part, at.index).fifths;
    this.respell(at.measure, fifths, (p) => {
      if (p.el === note) return true;
      const pitch = pitchOf(p.el)!;
      return !!here && p.staff === here.staff && p.start > here.start && lines.includes(`${pitch.step}${pitch.octave}`);
    });
  }

  /** The note a tie from `note` lands on: the same line, voice and staff, next in time. */
  private continuation(note: Element): Element | null {
    const at = this.locate(note.getAttribute('id') ?? '');
    const pitch = pitchOf(note);
    if (!at || !pitch || !tiedTo(note)) return null;
    const here = placed(at.measure).find((p) => p.el === note)!;
    const same = (p: Placed) => {
      const q = pitchOf(p.el);
      return q && p.voice === here.voice && p.staff === here.staff && q.step === pitch.step && q.octave === pitch.octave && tiedFrom(p.el);
    };
    const later = placed(at.measure).filter((p) => p.start > here.start && same(p));
    if (later.length) return later.sort((a, b) => a.start - b.start)[0].el;
    const next = at.measures[at.index + 1];
    const first = next ? placed(next).filter(same).sort((a, b) => a.start - b.start)[0] : undefined;
    return first?.el ?? null;
  }

  private predecessor(note: Element): Element | null {
    const at = this.locate(note.getAttribute('id') ?? '');
    if (!at || !tiedFrom(note)) return null;
    for (const m of [at.measure, at.measures[at.index - 1]].filter(Boolean)) {
      for (const p of placed(m)) if (p.el !== note && this.continuation(p.el) === note) return p.el;
    }
    return null;
  }

  private followTie(note: Element) {
    let from = note;
    for (let next = this.continuation(from), guard = 0; next && guard < 64; next = this.continuation(from), guard++) {
      const a = pitchOf(from)!;
      const b = pitchOf(next)!;
      if (written(next) !== undefined || b.alter === a.alter) break;
      this.keep(next.parentNode as Element);
      writePitch(next, { ...b, alter: a.alter });
      from = next;
    }
  }

  private tieChain(note: Element): Element[] {
    let first = note;
    for (let p = this.predecessor(first), guard = 0; p && guard < 64; p = this.predecessor(first), guard++) first = p;
    const chain = [first];
    for (let n = this.continuation(first), guard = 0; n && guard < 64; n = this.continuation(n), guard++) chain.push(n);
    return chain;
  }

  // --- the edits ---------------------------------------------------------------------------

  /** Move a note `by` lines and spaces (7: an octave); its tied notes move with it. */
  step(id: string, by: number): EditResult | null {
    const at = this.locate(id);
    if (!at || !pitchOf(at.el) || by === 0) return null;
    return this.edit(by > 0 ? 'Note up' : 'Note down', { layout: false, audible: true, measure: at.index }, () => {
      const chain = this.tieChain(at.el);
      const lines: [Element, string[]][] = [];
      for (const note of chain) {
        const p = pitchOf(note)!;
        const target = diatonic(p) + by;
        if (target < 0 || target > 9 * 7 + 4) return false;
        this.keep(note.parentNode as Element);
        const next = fromDiatonic(target);
        writePitch(note, { ...p, ...next });
        lines.push([note, [`${p.step}${p.octave}`, `${next.step}${next.octave}`]]);
      }
      for (const [note, around] of lines) this.respellAround(note, around);
      return true;
    });
  }

  /** Put a note on the named step, in the octave nearest where it was. */
  setStep(id: string, step: Step): EditResult | null {
    const at = this.locate(id);
    const p = at && pitchOf(at.el);
    if (!p) return null;
    const here = diatonic(p);
    const candidates = [-1, 0, 1].map((o) => diatonic({ step, octave: p.octave + o }));
    const target = candidates.reduce((a, b) => (Math.abs(b - here) < Math.abs(a - here) ? b : a));
    return this.step(id, target - here);
  }

  /** Write a sharp, flat or natural on a note; the same one again takes it off. */
  accidental(id: string, sign: Accidental | null): EditResult | null {
    const at = this.locate(id);
    const p = at && pitchOf(at.el);
    if (!at || !p) return null;
    const current = textOf(at.el, 'accidental');
    const next = sign === null || current === sign ? null : sign;
    if (next === current) return null;
    const label = next ? `${next[0].toUpperCase()}${next.slice(1)}` : 'Accidental removed';
    return this.edit(label, { layout: true, audible: true, measure: at.index }, () => {
      this.keep(at.measure);
      if (next) {
        const el = setChild(at.el, 'accidental', next, NOTE_ORDER);
        for (const name of ['cautionary', 'editorial', 'parentheses', 'bracket']) el.removeAttribute(name);
      } else drop(at.el, 'accidental');
      this.respellAround(at.el, [`${p.step}${p.octave}`]);
      return true;
    });
  }

  /** Take a note out: from its chord, or leaving a rest in its place. */
  remove(id: string): EditResult | null {
    const at = this.locate(id);
    const p = at && pitchOf(at.el);
    if (!at || !p) return null;
    const here = placed(at.measure).find((q) => q.el === at.el)!;
    const line = `${p.step}${p.octave}`;
    return this.edit('Note deleted', { layout: true, audible: true, measure: at.index }, () => {
      this.keep(at.measure);
      this.untie(at.el);
      const group = this.chord(at.el);
      if (group.length > 1) {
        if (group[0] === at.el) {
          const heir = group[1];
          drop(heir, 'chord');
          for (const name of ['beam', 'lyric']) {
            for (const el of kids(at.el, name)) place(heir, el, NOTE_ORDER);
          }
        }
        at.measure.removeChild(at.el);
      } else {
        drop(at.el, 'pitch', 'accidental', 'tie', 'stem', 'notehead', 'lyric');
        for (const notations of kids(at.el, 'notations')) {
          drop(notations, 'tied', 'slur');
          if (!kids(notations).length) at.el.removeChild(notations);
        }
        place(at.el, this.doc.createElement('rest'), NOTE_ORDER);
      }
      // Its accidental no longer carries on to the notes after it on its line.
      const fifths = this.context(at.part, at.index).fifths;
      this.respell(at.measure, fifths, (q) => {
        const r = pitchOf(q.el)!;
        return q.staff === here.staff && q.start > here.start && `${r.step}${r.octave}` === line;
      });
      return true;
    });
  }

  /** Turn a rest into a note on `step`, in the octave nearest the line's last note. */
  restToNote(id: string, step: Step): EditResult | null {
    const at = this.locate(id);
    if (!at || !isRest(at.el)) return null;
    return this.edit('Note added', { layout: true, audible: false, measure: at.index }, () => {
      this.keep(at.measure);
      const ref = this.nearbyPitch(at.el, at.part, at.index);
      const target = [-1, 0, 1]
        .map((o) => diatonic({ step, octave: fromDiatonic(ref).octave + o }))
        .reduce((a, b) => (Math.abs(b - ref) < Math.abs(a - ref) ? b : a));
      const ctx = this.context(at.part, at.index);
      drop(at.el, 'rest');
      if (!kid(at.el, 'type')) this.retype(at.el, numberOf(at.el, 'duration') / ctx.divisions);
      writePitch(at.el, { ...fromDiatonic(target), alter: 0 });
      const here = fromDiatonic(target);
      this.respellAround(at.el, [`${here.step}${here.octave}`]);
      return true;
    });
  }

  /** Add `step` to a note's chord, the nearest such note above it. */
  addToChord(id: string, step: Step): EditResult | null {
    const at = this.locate(id);
    const p = at && pitchOf(at.el);
    if (!at || !p) return null;
    return this.edit('Note added', { layout: true, audible: false, measure: at.index }, () => {
      this.keep(at.measure);
      const group = this.chord(at.el);
      const head = group[0];
      const base = diatonic(p);
      const target = [0, 1, 2]
        .map((o) => diatonic({ step, octave: p.octave + o - 1 }))
        .filter((n) => n > base)
        .sort((a, b) => a - b)[0];
      const note = this.doc.createElement('note');
      note.setAttribute('id', this.newId());
      note.appendChild(this.doc.createElement('chord'));
      for (const name of ['grace', 'duration', 'voice', 'type', 'dot', 'time-modification', 'staff']) {
        for (const el of kids(head, name)) place(note, el.cloneNode(true) as Element, NOTE_ORDER);
      }
      writePitch(note, { ...fromDiatonic(target), alter: 0 });
      at.measure.insertBefore(note, group[group.length - 1].nextSibling);
      this.index();
      const here = fromDiatonic(target);
      this.respellAround(note, [`${here.step}${here.octave}`]);
      return true;
    });
  }

  /**
   * Make a note or rest (with its chord) `type`, dotted `dots` times. Shorter leaves a rest
   * after it; longer takes the time from rests that follow in its line, and the other voices
   * keep their places either way.
   */
  setLength(id: string, type: NoteType, dots: number): EditResult | null {
    const at = this.locate(id);
    if (!at || kid(at.el, 'grace')) return null;
    const group = this.chord(at.el);
    const head = group[0];
    if (textOf(head, 'type') === type && kids(head, 'dot').length === dots && !kid(head, 'rest')?.getAttribute('measure')) {
      return null;
    }
    return this.edit('Length changed', { layout: true, audible: false, measure: at.index }, () => {
      this.keep(at.measure);
      const modification = kid(head, 'time-modification');
      const ratio = modification ? numberOf(modification, 'normal-notes', 1) / numberOf(modification, 'actual-notes', 1) : 1;
      const quarters = QUARTERS[type] * (2 - 2 ** -dots) * ratio;
      let divisions = this.divisionsAt(at.part, at.index);
      const scale = this.scaleFor(divisions, [quarters]);
      if (scale > 1) {
        this.rescale(at.part, at.measures, at.index, scale);
        divisions *= scale;
      }
      const old = numberOf(head, 'duration');
      const length = Math.round(quarters * divisions);
      for (const note of group) {
        setChild(note, 'duration', String(length), NOTE_ORDER);
        setChild(note, 'type', type, NOTE_ORDER);
        drop(note, 'dot');
        for (let i = 0; i < dots; i++) place(note, this.doc.createElement('dot'), NOTE_ORDER);
        kid(note, 'rest')?.removeAttribute('measure');
        const beams = QUARTERS[type] >= 1 ? 0 : Math.round(Math.log2(1 / QUARTERS[type]));
        for (const beam of kids(note, 'beam')) if (Number(beam.getAttribute('number') || 1) > beams) note.removeChild(beam);
      }
      const last = group[group.length - 1];
      if (length < old) this.fillRests(last, old - length, divisions);
      else if (length > old) this.takeTime(last, length - old);
      return true;
    });
  }

  /** The key from bar `index` on, in every part, up to the next key change. */
  setKey(index: number, fifths: number): EditResult | null {
    if (fifths < -7 || fifths > 7) return null;
    return this.edit('Key changed', { layout: true, audible: true, measure: index }, () => {
      let changed = false;
      for (const part of this.parts()) {
        const measures = kids(part, 'measure');
        const measure = measures[index];
        if (!measure || this.context(part, index).fifths === fifths) continue;
        const before = this.context(part, index, false).fifths;
        changed = true;
        this.keep(measure);
        const attrs = leadingOrNew(measure);
        drop(attrs, 'key');
        if (fifths !== before) {
          const key = this.doc.createElement('key');
          const f = this.doc.createElement('fifths');
          f.textContent = String(fifths);
          key.appendChild(f);
          place(attrs, key, ATTRIBUTE_ORDER);
        }
        if (!kids(attrs).length) measure.removeChild(attrs);
        for (let i = index; i < measures.length; i++) {
          if (i > index && leading(measures[i]) && kid(leading(measures[i])!, 'key')) break;
          this.respell(measures[i], fifths, () => true);
        }
      }
      return changed;
    });
  }

  /** The time signature from bar `index` on, in every part. */
  setTime(index: number, beats: number, beatType: number): EditResult | null {
    if (!(beats >= 1 && beats <= 32) || ![1, 2, 4, 8, 16, 32].includes(beatType)) return null;
    return this.edit('Time changed', { layout: true, audible: false, measure: index }, () => {
      let changed = false;
      for (const part of this.parts()) {
        const measures = kids(part, 'measure');
        const measure = measures[index];
        if (!measure) continue;
        const now = this.context(part, index);
        if (now.beats === beats && now.beatType === beatType) continue;
        const before = this.context(part, index, false);
        changed = true;
        this.keep(measure);
        const attrs = leadingOrNew(measure);
        drop(attrs, 'time');
        if (index === 0 || before.beats !== beats || before.beatType !== beatType) {
          const time = this.doc.createElement('time');
          for (const [name, value] of [['beats', beats], ['beat-type', beatType]] as const) {
            const el = this.doc.createElement(name);
            el.textContent = String(value);
            time.appendChild(el);
          }
          place(attrs, time, ATTRIBUTE_ORDER);
        }
        if (!kids(attrs).length) measure.removeChild(attrs);
      }
      return changed;
    });
  }

  /** Name a part; the name decides who sings it once the score is saved. */
  renamePart(partId: string, name: string): EditResult | null {
    const clean = name.replace(/\s+/g, ' ').trim().slice(0, 60);
    const scorePart = elementsByName(this.doc, 'score-part').find((p) => p.getAttribute('id') === partId);
    if (!scorePart || !clean || textOf(scorePart, 'part-name') === clean) return null;
    return this.edit('Part renamed', { layout: true, audible: false, measure: null }, () => {
      this.keep(scorePart);
      const order = ['identification', 'part-link', 'part-name', 'part-name-display', 'part-abbreviation'];
      setChild(scorePart, 'part-name', clean, order);
      drop(scorePart, 'part-name-display', 'part-abbreviation', 'part-abbreviation-display');
      return true;
    });
  }

  // --- helpers for the edits -----------------------------------------------------------------

  /** The note with the rest of its chord, head first. */
  private chord(note: Element): Element[] {
    const measure = note.parentNode as Element;
    const notes = kids(measure, 'note');
    let i = notes.indexOf(note);
    while (i > 0 && kid(notes[i], 'chord')) i--;
    const group = [notes[i]];
    for (let j = i + 1; j < notes.length && kid(notes[j], 'chord'); j++) group.push(notes[j]);
    return group;
  }

  /** Take a note out of its ties, so nothing is left tied to nothing. */
  private untie(note: Element) {
    const ends: [Element | null, string][] = [
      [this.continuation(note), 'stop'],
      [this.predecessor(note), 'start'],
    ];
    for (const [other, type] of ends) {
      if (!other) continue;
      this.keep(other.parentNode as Element);
      for (const tie of kids(other, 'tie')) if (tie.getAttribute('type') === type) other.removeChild(tie);
      for (const notations of kids(other, 'notations')) {
        for (const tied of kids(notations, 'tied')) if (tied.getAttribute('type') === type) notations.removeChild(tied);
      }
    }
  }

  /** A diatonic step to aim new notes at: the line's latest note, else the staff's middle. */
  private nearbyPitch(note: Element, part: Element, index: number): number {
    const measures = kids(part, 'measure');
    const here = placed(measures[index]).find((p) => p.el === note)!;
    for (let i = index; i >= Math.max(0, index - 8); i--) {
      const candidates = placed(measures[i])
        .filter((p) => p.staff === here.staff && p.voice === here.voice && pitchOf(p.el) && (i < index || p.start < here.start))
        .sort((a, b) => b.start - a.start);
      if (candidates.length) return diatonic(pitchOf(candidates[0].el)!);
    }
    const clef = this.context(part, index).clefs.get(here.staff) ?? { sign: 'G', line: 2, octave: 0 };
    const base = { G: diatonic({ step: 'G', octave: 4 }), F: diatonic({ step: 'F', octave: 3 }), C: 28 }[clef.sign] ?? 34;
    return base + (3 - clef.line) * 2 + clef.octave * 7;
  }

  private divisionsAt(part: Element, index: number): number {
    return this.context(part, index).divisions;
  }

  /** The smallest factor that makes every length here a whole number of divisions. */
  private scaleFor(divisions: number, quarters: number[]): number {
    for (let k = 1; k <= 64; k++) {
      if (quarters.every((q) => Math.abs(q * divisions * k - Math.round(q * divisions * k)) < EPS)) return k;
    }
    return 1;
  }

  /** Count a measure in finer divisions: every length in it multiplied by `k`. */
  private rescale(part: Element, measures: Element[], index: number, k: number) {
    const measure = measures[index];
    const divisions = this.divisionsAt(part, index);
    for (const el of kids(measure)) {
      if (['note', 'backup', 'forward'].includes(el.nodeName) && kid(el, 'duration')) {
        setChild(el, 'duration', String(numberOf(el, 'duration') * k), NOTE_ORDER);
      }
    }
    const attrs = leadingOrNew(measure);
    setChild(attrs, 'divisions', String(divisions * k), ATTRIBUTE_ORDER);
    const next = measures[index + 1];
    if (next && !(leading(next) && kid(leading(next)!, 'divisions'))) {
      this.keep(next);
      setChild(leadingOrNew(next), 'divisions', String(divisions), ATTRIBUTE_ORDER);
    }
  }

  /** Rests filling `length` divisions after `after`, in its voice and staff: the longest
   * written values first, each a whole number of divisions. */
  private fillRests(after: Element, length: number, divisions: number) {
    let anchor = after;
    let left = length;
    const sizes = [4, 3, 2, 1.5, 1, 0.75, 0.5, 0.375, 0.25, 0.125].map((q) => q * divisions);
    while (left > 0) {
      const size = sizes.find((d) => Number.isInteger(d) && d <= left) ?? left;
      const rest = this.doc.createElement('note');
      rest.setAttribute('id', this.newId());
      rest.appendChild(this.doc.createElement('rest'));
      setChild(rest, 'duration', String(size), NOTE_ORDER);
      for (const name of ['voice', 'staff']) {
        const value = textOf(after, name);
        if (value !== null) setChild(rest, name, value, NOTE_ORDER);
      }
      this.retype(rest, size / divisions);
      anchor.parentNode!.insertBefore(rest, anchor.nextSibling);
      anchor = rest;
      left -= size;
    }
  }

  /** Lengthen a line by `length` divisions: from the rests after `after`, then past them,
   * moving the next voice's start back so it stays in place. */
  private takeTime(after: Element, length: number) {
    let left = length;
    const voice = textOf(after, 'voice');
    for (let n = after.nextSibling; n && left > 0; ) {
      const next = n.nextSibling;
      if (isElement(n)) {
        if (n.nodeName === 'backup' || n.nodeName === 'forward') break;
        if (n.nodeName === 'note') {
          if (!isRest(n) || kid(n, 'chord') || textOf(n, 'voice') !== voice) break;
          const d = numberOf(n, 'duration');
          if (d <= left) {
            n.parentNode!.removeChild(n);
            left -= d;
          } else {
            const divisions = this.divisionsOf(n);
            setChild(n, 'duration', String(d - left), NOTE_ORDER);
            kid(n, 'rest')?.removeAttribute('measure');
            this.retype(n, (d - left) / divisions);
            left = 0;
          }
        }
      }
      n = next;
    }
    if (left <= 0) return;
    for (let n = after.nextSibling; n; n = n.nextSibling) {
      if (isElement(n) && n.nodeName === 'backup') {
        const d = numberOf(n, 'duration') + left;
        setChild(n, 'duration', String(d), NOTE_ORDER);
        return;
      }
    }
  }

  private divisionsOf(note: Element): number {
    const measure = note.parentNode as Element;
    const part = measure.parentNode as Element;
    return this.divisionsAt(part, kids(part, 'measure').indexOf(measure));
  }

  /** Give a note the written type (and dots) for `quarters`, if one fits exactly. */
  private retype(note: Element, quarters: number) {
    drop(note, 'dot');
    for (const [type, base] of Object.entries(QUARTERS)) {
      for (let dots = 0; dots <= 2; dots++) {
        if (Math.abs(base * (2 - 2 ** -dots) - quarters) < EPS) {
          setChild(note, 'type', type, NOTE_ORDER);
          for (let i = 0; i < dots; i++) place(note, this.doc.createElement('dot'), NOTE_ORDER);
          return;
        }
      }
    }
  }

  // --- what the toolbar shows ----------------------------------------------------------------

  partList(): { id: string; name: string }[] {
    return elementsByName(this.doc, 'score-part').map((p) => ({
      id: p.getAttribute('id') ?? '',
      name: textOf(p, 'part-name') ?? '',
    }));
  }

  info(id: string): NoteInfo | null {
    const at = this.locate(id);
    if (!at) return null;
    const partId = at.part.getAttribute('id') ?? '';
    const p = pitchOf(at.el);
    const here = placed(at.measure).find((q) => q.el === at.el)!;
    return {
      id,
      rest: isRest(at.el),
      part: partId,
      partName: this.partList().find((q) => q.id === partId)?.name ?? '',
      measure: at.index,
      bar: at.measure.getAttribute('number') ?? String(at.index + 1),
      staff: here.staff,
      name: p ? pitchName(p) : 'rest',
      type: textOf(at.el, 'type') ?? '',
      dots: kids(at.el, 'dot').length,
      accidental: textOf(at.el, 'accidental'),
      chord: this.chord(at.el).length > 1,
      grace: !!kid(at.el, 'grace'),
      fill: this.fill(at.measure, at.part, at.index, here),
    };
  }

  /** How much `line`'s notes overfill (+) or underfill (-) their bar, in quarter notes; 0 for a
   * pickup or a bar the line fills. */
  private fill(measure: Element, part: Element, index: number, line: Placed): number {
    if (measure.getAttribute('implicit') === 'yes') return 0;
    const ctx = this.context(part, index);
    let end = 0;
    for (const p of placed(measure)) {
      if (p.voice !== line.voice || kid(p.el, 'grace')) continue;
      end = Math.max(end, p.start + numberOf(p.el, 'duration'));
    }
    const full = (ctx.beats * 4 * ctx.divisions) / ctx.beatType;
    const over = (end - full) / ctx.divisions;
    return Math.abs(over) < EPS ? 0 : over;
  }

  keyAt(index: number): number {
    const part = this.parts()[0];
    return part ? this.context(part, index).fifths : 0;
  }

  timeAt(index: number): { beats: number; beatType: number } {
    const part = this.parts()[0];
    const ctx = part ? this.context(part, index) : { beats: 4, beatType: 4 };
    return { beats: ctx.beats, beatType: ctx.beatType };
  }

  /** The next (or previous) note or chord in the same line, across bar lines. */
  neighbour(id: string, direction: 1 | -1): string | null {
    const at = this.locate(id);
    if (!at) return null;
    const here = placed(at.measure).find((p) => p.el === at.el)!;
    const heads = (m: Element) =>
      placed(m)
        .filter((p) => p.staff === here.staff && p.voice === here.voice && !kid(p.el, 'chord'))
        .sort((a, b) => a.start - b.start);
    const inBar = heads(at.measure).filter((p) => (direction > 0 ? p.start > here.start : p.start < here.start));
    if (inBar.length) return (direction > 0 ? inBar[0] : inBar[inBar.length - 1]).el.getAttribute('id');
    for (let i = at.index + direction; i >= 0 && i < at.measures.length; i += direction) {
      const line = heads(at.measures[i]);
      if (line.length) return (direction > 0 ? line[0] : line[line.length - 1]).el.getAttribute('id');
    }
    return null;
  }

  /** The note (or rest) whose drawing id this is, for a click on the score. */
  has(id: string): boolean {
    return this.notes.has(id);
  }

  /** A note's written pitch as MIDI; null for a rest, a grace note or no such note. */
  midi(id: string): number | null {
    const el = this.notes.get(id);
    const p = el && !kid(el, 'grace') ? pitchOf(el) : null;
    return p ? midiOf(p) : null;
  }

  /** The printed number of bar `index`. */
  barNumber(index: number): string {
    const measure = this.parts()[0] && kids(this.parts()[0], 'measure')[index];
    return measure?.getAttribute('number') || String(index + 1);
  }

  /** Forget the history: the score as it is now is the one saved. */
  clearHistory() {
    this.undoStack = [];
    this.redoStack = [];
  }
}

/** An edit asked for from the toolbar or the keyboard. */
export type EditAction =
  | { kind: 'step'; by: number }
  | { kind: 'letter'; step: Step; add: boolean }
  | { kind: 'accidental'; sign: Accidental | null }
  | { kind: 'length'; type: NoteType; dots: number }
  | { kind: 'delete' }
  | { kind: 'key'; fifths: number }
  | { kind: 'time'; beats: number; beatType: number }
  | { kind: 'rename'; part: string; name: string };

/** Do `action` to the selected note (or rest), or to the selected bar. */
export function perform(editor: ScoreEditor, note: string | null, bar: number | null, action: EditAction): EditResult | null {
  switch (action.kind) {
    case 'key':
      return bar === null ? null : editor.setKey(bar, action.fifths);
    case 'time':
      return bar === null ? null : editor.setTime(bar, action.beats, action.beatType);
    case 'rename':
      return editor.renamePart(action.part, action.name);
  }
  const info = note ? editor.info(note) : null;
  if (!note || !info) return null;
  switch (action.kind) {
    case 'step':
      return info.rest ? null : editor.step(note, action.by);
    case 'letter':
      if (info.rest) return editor.restToNote(note, action.step);
      return action.add ? editor.addToChord(note, action.step) : editor.setStep(note, action.step);
    case 'accidental':
      return info.rest ? null : editor.accidental(note, action.sign);
    case 'length':
      return editor.setLength(note, action.type, action.dots);
    case 'delete':
      return editor.remove(note);
  }
}
