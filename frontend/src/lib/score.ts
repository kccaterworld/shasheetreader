// The engraved score: Verovio renders the recognized MusicXML, and each note is matched to the
// voice our pipeline gave it, so the page can colour, dim and follow voices (spec §9.2).
//
// A Verovio note is matched to ours by (measure index, staff number, onset within the measure,
// MIDI pitch). Onsets are compared within their measure, so the two engines may disagree about
// a measure's length without the rest of the score drifting. A whole layer is coloured when all
// its notes belong to one voice (stems, beams and rests follow); otherwise single notes are.

import type { Player } from './types';

type Toolkit = import('verovio/esm').VerovioToolkit;

const EPS = 1e-3;

export interface MeasureBox {
  x: number;
  y: number;
  w: number;
  h: number;
  left: number; // where the cursor starts: the first note, not the barline or clef
  right: number;
  system: Element | null;
}

let toolkitPromise: Promise<Toolkit> | null = null;

/** Verovio is 8 MB; load it once, only when a player opens. */
export function loadVerovio(): Promise<Toolkit> {
  toolkitPromise ??= (async () => {
    const [{ default: createVerovioModule }, { VerovioToolkit }] = await Promise.all([
      import('verovio/wasm'),
      import('verovio/esm'),
    ]);
    const module = await createVerovioModule();
    return new VerovioToolkit(module);
  })();
  toolkitPromise.catch(() => (toolkitPromise = null)); // a later player may try again
  return toolkitPromise;
}

const fraction = (f: [number, number] | number[]) => f[0] / f[1];

export class ScoreView {
  private tk: Toolkit;
  player: Player;
  /** Verovio note id -> our voice index; filled after the first render. */
  noteVoice = new Map<string, number>();
  /** Our note (index into Player.notes) -> its Verovio note id. */
  noteId = new Map<number, string>();
  /** Verovio note id -> every note of ours it is (a line split in two sings one note twice). */
  notesOf = new Map<string, number[]>();
  /** Pitch-check marks by our note index, painted on every render. */
  marks = new Map<number, string>();
  matched = 0;
  unmatched = 0;
  private width = 0;

  constructor(tk: Toolkit, player: Player) {
    this.tk = tk;
    this.player = player;
  }

  load(xml: string): boolean {
    this.tk.setOptions({
      pageHeight: 60000,
      adjustPageHeight: true,
      breaks: 'auto',
      header: 'none',
      footer: 'none',
      pageMarginTop: 40,
      pageMarginBottom: 30,
      pageMarginLeft: 30,
      pageMarginRight: 30,
      lyricSize: 4.2,
      svgViewBox: true,
      svgRemoveXlink: true,
      svgAdditionalAttribute: ['staff@n', 'layer@n'],
    });
    this.width = 0;
    return this.tk.loadData(xml);
  }

  /** Take an edited score: loading lays it out at the width last drawn, so the next render
   * only draws. Ids, and so the voices found for each note, carry over. */
  reload(xml: string): boolean {
    return this.tk.loadData(xml);
  }

  /** Match against a player read again from a saved score; `reload` it before drawing. */
  reset(player: Player) {
    this.player = player;
    this.noteVoice.clear();
    this.noteId.clear();
    this.notesOf.clear();
    this.matched = this.unmatched = 0;
  }

  /** Notes moved to another line, shown without laying the score out again. Returns the
   * pages to draw again (renderPage). */
  move(moved: { id: string; pname: string; oct: number }[]): number[] {
    const pages = new Set<number>();
    for (const m of moved) {
      this.tk.edit({ action: 'set', param: { elementId: m.id, attribute: 'pname', value: m.pname } });
      this.tk.edit({ action: 'set', param: { elementId: m.id, attribute: 'oct', value: String(m.oct) } });
      const page = this.tk.getPageWithElement(m.id);
      if (page > 0) pages.add(page);
    }
    // The page drawn last keeps its note positions until told (under a millisecond); others
    // place their notes again when drawn.
    if (pages.size) this.tk.redoPagePitchPosLayout();
    return [...pages];
  }

  /** Lay out again what `move` changed in place, for tidy stems and ledger lines; the next
   * render draws it. A third of `reload`'s time: nothing is read again. */
  relayout() {
    this.tk.redoLayout();
  }

  renderPage(page: number): string {
    return this.tk.renderToSVG(page, false);
  }

  /** Engrave for a container `width` px wide; returns the SVG of every page. */
  render(width: number): string {
    const scale = Math.round(Math.max(30, Math.min(42, width / 20)));
    const pageWidth = Math.round((width * 100) / scale);
    if (pageWidth !== this.width) {
      this.tk.setOptions({ scale, pageWidth });
      this.tk.redoLayout();
      this.width = pageWidth;
    }
    const pages: string[] = [];
    for (let p = 1; p <= this.tk.getPageCount(); p++) pages.push(this.tk.renderToSVG(p, false));
    return pages.join('');
  }

  /** Match Verovio's notes to ours, once; ids survive re-layout. Needs the SVG in the page. */
  match(root: HTMLElement) {
    if (this.noteVoice.size || this.unmatched) return;
    const { measures, notes } = this.player;
    // Our notes by (measure, staff, onset in measure, pitch); several voices share a unison.
    const ours = new Map<string, number[]>();
    notes.forEach((n, i) => {
      const key = `${n.measure}|${n.staff}|${(n.onset - measures[n.measure].start).toFixed(3)}|${n.pitch}`;
      const list = ours.get(key) ?? [];
      list.push(i);
      ours.set(key, list);
    });
    const onsets = new Map<string, number>();
    const measureStarts = new Map<string, number>();
    for (const entry of this.tk.renderToTimemap({ includeMeasures: true, useFractions: true })) {
      const q = entry.qfrac ? fraction(entry.qfrac) : (entry.qstamp ?? 0);
      for (const id of entry.on ?? []) onsets.set(id, q);
      if (entry.measureOn) measureStarts.set(entry.measureOn, q);
    }

    const taken = new Map<string, number>(); // unison keys: hand voices out in layer order
    const drawn = new Map<string, string[]>(); // key -> Verovio notes with it, in order
    root.querySelectorAll<SVGGElement>('g.measure').forEach((measureEl, index) => {
      const start = measureStarts.get(measureEl.id);
      measureEl.querySelectorAll<SVGGElement>('g.staff').forEach((staffEl) => {
        const staff = Number(staffEl.dataset.n) - 1;
        staffEl.querySelectorAll<SVGGElement>('g.note').forEach((noteEl) => {
          let onset = onsets.get(noteEl.id);
          if (onset === undefined) {
            // A tied continuation has no attack in the timemap; ask for its own onset.
            const times = this.tk.getTimesForElement(noteEl.id);
            const on = times?.qfracOn?.[0] as unknown as [number, number] | undefined;
            if (!on) return;
            onset = fraction(on);
          }
          if (start === undefined) return;
          const pitch = this.tk.getMIDIValuesForElement(noteEl.id)?.pitch;
          const key = `${index}|${staff}|${(onset - start).toFixed(3)}|${pitch}`;
          const ids = ours.get(key);
          if (!ids) {
            this.unmatched++;
            return;
          }
          const k = taken.get(key) ?? 0;
          taken.set(key, k + 1);
          const ourNote = ids[Math.min(k, ids.length - 1)];
          this.noteVoice.set(noteEl.id, notes[ourNote].voice);
          if (!this.noteId.has(ourNote)) this.noteId.set(ourNote, noteEl.id);
          drawn.set(key, [...(drawn.get(key) ?? []), noteEl.id]);
          this.matched++;
        });
      });
    });
    // One drawn note each, in order; any of ours left over sound the last drawn one.
    for (const [key, drawnIds] of drawn) {
      const ids = ours.get(key)!;
      ids.forEach((ourNote, k) => {
        const id = drawnIds[Math.min(k, drawnIds.length - 1)];
        this.notesOf.set(id, [...(this.notesOf.get(id) ?? []), ourNote]);
      });
    }
  }

  /** Tag layers, chords and notes with data-v so CSS can colour and dim them. */
  paint(root: HTMLElement) {
    this.match(root);
    root.querySelectorAll<SVGGElement>('g.layer').forEach((layer) => {
      const voices = new Set<number>();
      let unknown = false;
      layer.querySelectorAll<SVGGElement>('g.note').forEach((n) => {
        const v = this.noteVoice.get(n.id);
        if (v === undefined) unknown = true;
        else voices.add(v);
      });
      if (voices.size === 1 && !unknown) {
        layer.dataset.v = String([...voices][0]);
        return;
      }
      layer.querySelectorAll<SVGGElement>('g.chord').forEach((chord) => {
        const inChord = new Set([...chord.querySelectorAll('g.note')].map((n) => this.noteVoice.get(n.id)));
        if (inChord.size === 1 && !inChord.has(undefined)) chord.dataset.v = String([...inChord][0]);
      });
      layer.querySelectorAll<SVGGElement>('g.note').forEach((n) => {
        const v = this.noteVoice.get(n.id);
        if (v !== undefined) n.dataset.v = String(v);
      });
    });
    this.paintMarks(root);
  }

  /** Show the pitch check on the notes it judged (and clear what it no longer says). */
  paintMarks(root: HTMLElement) {
    root.querySelectorAll<SVGGElement>('g.note[data-pitch]').forEach((n) => delete n.dataset.pitch);
    for (const [index, mark] of this.marks) {
      const id = this.noteId.get(index);
      const el = id ? root.querySelector<SVGGElement>(`g.note[id="${CSS.escape(id)}"]`) : null;
      if (el) el.dataset.pitch = mark;
    }
  }

  /** Measure boxes in `inner`'s coordinates, by measure index. */
  boxes(inner: HTMLElement): MeasureBox[] {
    const origin = inner.getBoundingClientRect();
    return [...inner.querySelectorAll<SVGGElement>('g.measure')].map((m) => {
      const r = m.getBoundingClientRect();
      const heads = [...m.querySelectorAll('g.note, g.rest')].map((n) => n.getBoundingClientRect().left);
      const x = r.left - origin.left;
      const left = heads.length ? Math.min(...heads) - origin.left - 4 : x;
      return {
        x,
        y: r.top - origin.top,
        w: r.width,
        h: r.height,
        left,
        right: Math.max(left + 4, x + r.width - 6),
        system: m.closest('g.system'),
      };
    });
  }
}
