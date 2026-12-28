// The chorus library: every score read on the page, kept in the Supabase project as MusicXML to
// open again (deploy/library/index.ts). Opening one reads it again as a MusicXML file, on the
// computer that is on or here in the browser, so its tracks are made fresh each time. A score
// corrected in the editor is kept corrected. Changes to a score, corrections, a new title or
// removing it, wait for the owner unless the owner makes them. Tags sort it: anyone adds one, and
// only the owner, with their code, removes them. The same function opens shared links while no
// computer is on.
import { configured, project, publishableKey } from './supabase.ts';
import type { Grade, Quality } from './types.ts';

/** What a score in the library was read from. */
export type Kind = 'pdf' | 'video' | 'musicxml' | 'midi';
const KINDS: string[] = ['pdf', 'video', 'musicxml', 'midi'] satisfies Kind[];

export const KIND_NAMES: Record<Kind, string> = { pdf: 'PDF scan', video: 'Video scan', musicxml: 'MusicXML', midi: 'MIDI' };

/** Grades, best first (src/shasheetreader/omr/quality.py), as people see them. */
export const GRADES: Grade[] = ['digital', 'good', 'fair', 'poor'];
export const GRADE_NAMES: Record<Grade, string> = { digital: 'Digital', good: 'Good', fair: 'Fair', poor: 'Poor' };

/**
 * Every tag in use, with how many scores have it, most used first: all of them, so a tag only
 * just added (one asked for and accepted, say) is offered like the rest. Narrowed to those
 * containing `typed`, and without those in `have`, the tags the score has already.
 */
/** Tags as typed: several at once, between commas or semicolons, spaces tidied, each once. */
export function tagsFrom(text: string): string[] {
  const seen = new Set<string>();
  const tags: string[] = [];
  for (const part of text.split(/[,;]/)) {
    const tag = part.trim().replace(/\s+/g, ' ');
    if (tag && !seen.has(tag.toLocaleLowerCase())) {
      seen.add(tag.toLocaleLowerCase());
      tags.push(tag);
    }
  }
  return tags;
}

export function tagChoices(entries: { tags: string[] }[], typed = '', have: string[] = []): [string, number][] {
  const fold = (s: string) => s.toLocaleLowerCase();
  const counts = new Map<string, number>();
  for (const e of entries) for (const t of e.tags) counts.set(t, (counts.get(t) ?? 0) + 1);
  const want = fold(typed.trim());
  const owned = new Set(have.map(fold));
  return [...counts]
    .filter(([t]) => !owned.has(fold(t)) && (!want || fold(t).includes(want)))
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], undefined, { sensitivity: 'base' }));
}

export interface Entry {
  id: string;
  title: string;
  composer: string; // '' when nobody has said
  arranger: string;
  filename: string;
  source: Kind;
  corrected: boolean; // saved from the editor since it was read
  tags: string[];
  quality: Grade | ''; // how well it was likely read; '' when kept before scores were rated
  quality_note: string; // why, in a sentence or two
  added_at: string;
  updated_at: string;
}

/** A tag someone asked to have removed, and why, waiting for the owner. */
export interface TagRequest {
  id: number;
  score_id: string;
  kind: 'add' | 'remove';
  tag: string;
  reason: string;
  requested_at: string;
}

export interface PendingTag {
  score_id: string;
  kind: 'add' | 'remove';
  tag: string;
}

/** The library as listed: the owner also gets the requests waiting for them. */
export interface Listing {
  scores: Entry[];
  owner: boolean;
  requests: TagRequest[];
  changes: Change[];
  pending_tags: PendingTag[];
}

/** A change to a score by anyone but the owner, waiting for the owner to accept or reject. */
export interface Change {
  id: number;
  score_id: string;
  kind: 'correct' | 'rename' | 'remove'; // 'rename': new details, the title among them or not
  title: string | null; // for new details, each null where unchanged; '' clears a composer
  composer: string | null;
  arranger: string | null;
  reason: string; // why, for a removal
  requested_at: string;
}

export type Details = Pick<Entry, 'title' | 'composer' | 'arranger'>;

/** An entry as the function sent it, filled in where a function from before left fields out. */
const entry = (e: Entry): Entry => ({
  ...e,
  composer: e.composer ?? '',
  arranger: e.arranger ?? '',
  tags: e.tags ?? [],
  quality: e.quality ?? '',
  quality_note: e.quality_note ?? '',
});

/** A change sent: made (the owner's), or `pending`, waiting for the owner, the entry as it was. */
export interface Changed {
  entry: Entry;
  pending: boolean;
}

/** What became of corrections saved in the editor, for the library: none to keep; kept; waiting
 * for the owner; or not kept, and why. */
export type Saving = { saved: 'no' } | { saved: 'yes' } | { saved: 'pending' } | { saved: 'failed'; message: string };

export interface SharedScore {
  title: string;
  filename: string;
  source: string;
  xml: string;
}

/** `needsCode`: the library is only for those with the chorus code, and this one had none, or
 * the wrong one. `needsOwner`: only the owner may do this, or the owner's code was wrong.
 * `status` 0: the library could not be reached. */
export class LibraryError extends Error {
  readonly status: number;
  readonly needsCode: boolean;
  readonly needsOwner: boolean;
  constructor(status: number, message: string, need: string | null = null) {
    super(message);
    this.status = status;
    this.needsCode = need === 'code';
    this.needsOwner = need === 'owner';
  }
}

/** What happened to a score just read: kept; already kept and corrected since, so this reading
 * isn't (it would undo the corrections); not one to keep here; or not kept, and why. */
export type Keeping =
  | { kept: 'yes'; entry: Entry }
  | { kept: 'corrected'; entry: Entry }
  | { kept: 'no' }
  | { kept: 'failed'; message: string };

/** Where a browser keeps things; none under Node, or when the browser refuses. */
export interface Store {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

function storage(kind: 'localStorage' | 'sessionStorage'): Store | null {
  try {
    return (globalThis as unknown as Record<string, Store | undefined>)[kind] ?? null;
  } catch {
    return null; // storage turned off
  }
}

const CODE = 'shasheetreader:library-code';
const OWNER = 'shasheetreader:library-owner';
const HELD = (jobId: string) => `shasheetreader:library-of:${jobId}`;
const LOOK = (jobId: string) => `shasheetreader:library-look:${jobId}`;
const UNREACHABLE = 'The chorus library could not be reached. Check your connection and try again.';

export class Library {
  readonly where: string;
  readonly key: string;
  private readonly request: typeof fetch;
  private readonly codes: Store | null;
  private readonly jobs: Store | null;
  private readonly ms: number;

  constructor(
    where: string,
    key: string,
    request: typeof fetch = (input, init) => fetch(input, init),
    codes: Store | null = storage('localStorage'),
    jobs: Store | null = storage('sessionStorage'),
    ms = 30_000,
  ) {
    this.where = where;
    this.key = key;
    this.request = request;
    this.codes = codes;
    this.jobs = jobs;
    this.ms = ms;
    // The owner's code was once kept in this browser for good: it now lasts a tab, this one.
    try {
      const kept = codes?.getItem(OWNER);
      if (kept) {
        if (!jobs?.getItem(OWNER)) jobs?.setItem(OWNER, kept);
        codes?.removeItem(OWNER);
      }
    } catch {
      /* storage refused: nothing kept to move */
    }
  }

  /** Whether this page was built with a library to use. */
  get available(): boolean {
    return this.where !== '' && this.key !== '';
  }

  /** The chorus code, kept in this browser once it has been typed. */
  get code(): string {
    try {
      return this.codes?.getItem(CODE) ?? '';
    } catch {
      return '';
    }
  }
  set code(value: string) {
    this.remember(CODE, value);
  }

  /** The owner's code, with which they set tags and skip asking. Kept for this tab only: typed
   * once a tab, never kept in a new tab or once the tab or browser is closed. */
  get ownerCode(): string {
    try {
      return this.jobs?.getItem(OWNER) ?? '';
    } catch {
      return '';
    }
  }
  set ownerCode(value: string) {
    this.remember(OWNER, value, this.jobs);
  }

  private remember(key: string, value: string, store = this.codes) {
    try {
      if (value.trim()) store?.setItem(key, value.trim());
      else store?.removeItem(key);
    } catch {
      /* not kept: asked for again next time */
    }
  }

  private async call<T>(method: string, query = '', body?: unknown): Promise<T> {
    if (!this.available) throw new LibraryError(503, 'This page has no chorus library.');
    const headers: Record<string, string> = { apikey: this.key };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    // Headers carry Latin-1 only, and a code may be in any language.
    if (this.code) headers['x-library-code'] = encodeURIComponent(this.code);
    if (this.ownerCode) headers['x-library-admin'] = encodeURIComponent(this.ownerCode);
    const stop = new AbortController();
    const timer = setTimeout(() => stop.abort(), this.ms);
    try {
      const response = await this.request(`${this.where}/functions/v1/library${query}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: stop.signal,
      });
      if (response.status === 204) return undefined as T;
      let answer: { error?: unknown; need?: unknown } | null = null;
      try {
        answer = await response.json();
      } catch {
        /* not JSON: a gateway's own page */
      }
      if (!response.ok) {
        const message = typeof answer?.error === 'string' ? answer.error : `Something went wrong in the chorus library (${response.status}).`;
        throw new LibraryError(response.status, message, typeof answer?.need === 'string' ? answer.need : null);
      }
      return answer as T;
    } catch (e) {
      if (e instanceof LibraryError) throw e;
      throw new LibraryError(0, UNREACHABLE);
    } finally {
      clearTimeout(timer);
    }
  }

  /** Every score, most recently changed first; for the owner, the tag requests too. */
  async list(): Promise<Listing> {
    const r = await this.call<Partial<Listing> & { scores: Entry[] }>('GET');
    return {
      scores: r.scores.map(entry),
      owner: r.owner === true,
      requests: r.requests ?? [],
      changes: r.changes ?? [],
      pending_tags: r.pending_tags ?? [],
    };
  }

  /** Anyone's: add a tag to a score. `added` is false when it had it already. */
  addTag(id: string, tag: string): Promise<{ entry: Entry; added: boolean }> {
    return this.call('POST', `?tag=${encodeURIComponent(id)}`, { tag });
  }

  askTag(id: string, tag: string, reason: string): Promise<{ requested: boolean; already: boolean }> {
    return this.call('POST', `?request=${encodeURIComponent(id)}`, { tag, reason });
  }

  /** Ask the owner to remove a tag, saying why. `already`: someone asked before. */
  askRemoval(id: string, tag: string, reason: string): Promise<{ requested: boolean; already: boolean }> {
    return this.call('POST', `?removal=${encodeURIComponent(id)}`, { tag, reason });
  }

  /** The owner's: a score's tags, as they should be. */
  async setTags(id: string, tags: string[]): Promise<Entry> {
    return (await this.call<{ entry: Entry }>('PATCH', `?id=${encodeURIComponent(id)}`, { tags })).entry;
  }

  /** The owner's: remove the tag a request names. */
  async approve(request: number): Promise<Entry> {
    return (await this.call<{ entry: Entry }>('POST', `?approve=${request}`)).entry;
  }

  /** The owner's: keep the tag, turning the request down. */
  dismiss(request: number): Promise<void> {
    return this.call('DELETE', `?request=${request}`);
  }

  async open(id: string): Promise<{ entry: Entry; xml: string }> {
    const { entry, data } = await this.call<{ entry: Entry; data: string }>('GET', `?id=${encodeURIComponent(id)}`);
    return { entry, xml: await unpack(data) };
  }

  /** Keep a score. The same score read before comes back as it is kept, with `added` false. */
  async add(xml: string, filename: string, source: Kind, title: string, quality?: Quality): Promise<{ entry: Entry; added: boolean }> {
    return this.call('POST', '', { filename, source, title, data: await pack(xml), ...(quality ? { quality } : {}) });
  }

  /** A score's title, composer and arranger: the owner's straight away; anyone else's wait for
   * the owner, who is asked only for what differs. A blank composer or arranger clears it. */
  async details(id: string, details: Details): Promise<Changed> {
    const r = await this.call<{ entry: Entry; pending?: boolean }>('PATCH', `?id=${encodeURIComponent(id)}`, details);
    return { entry: entry(r.entry), pending: r.pending === true };
  }

  /** Keep corrections: the corrected score takes the place of the one kept, once the owner
   * accepts them, or straight away when the owner sends them. `hold` makes the owner review
   * their own correction too. */
  async correct(id: string, xml: string, hold = false): Promise<Changed> {
    const body: Record<string, unknown> = { data: await pack(xml) };
    if (hold) body.hold = true;
    const r = await this.call<{ entry: Entry; pending?: boolean }>('PATCH', `?id=${encodeURIComponent(id)}`, body);
    return { entry: r.entry, pending: r.pending === true };
  }

  /** The owner's goes straight away; anyone else's asks the owner, saying why. */
  async remove(id: string, reason?: string): Promise<{ pending: boolean }> {
    const r = await this.call<{ pending?: boolean } | undefined>('DELETE', `?id=${encodeURIComponent(id)}`, reason === undefined ? undefined : { reason });
    return { pending: r?.pending === true };
  }

  /** The owner's: corrections waiting, to look at before accepting them. */
  async pendingScore(change: number): Promise<{ change: Change; entry: Entry; xml: string }> {
    const r = await this.call<{ change: Change; entry: Entry; data: string }>('GET', `?change=${change}`);
    return { change: r.change, entry: r.entry, xml: await unpack(r.data) };
  }

  /** The owner's: make a change waiting. The score as it is now; null when it was removed. */
  async accept(change: number): Promise<Entry | null> {
    return (await this.call<{ entry: Entry | null }>('POST', `?accept=${change}`)).entry;
  }

  /** The owner's: turn a change down. */
  reject(change: number): Promise<void> {
    return this.call('DELETE', `?change=${change}`);
  }

  /** A shared link's score, opened without a computer. */
  async shared(link: string): Promise<SharedScore> {
    const r = await this.call<Omit<SharedScore, 'xml'> & { data: string }>('GET', `?shared=${encodeURIComponent(link)}`);
    return { title: r.title, filename: r.filename, source: r.source, xml: await unpack(r.data) };
  }

  // --- Which library score a job holds, for this tab's life, as the job lasts ----------------

  /** Its id; '' for a job whose corrections the library doesn't take; null when not known. */
  heldBy(jobId: string): string | null {
    try {
      return this.jobs?.getItem(HELD(jobId)) ?? null;
    } catch {
      return null;
    }
  }

  hold(jobId: string, entryId: string) {
    try {
      this.jobs?.setItem(HELD(jobId), entryId);
    } catch {
      /* storage full or off: the job is kept again on a reload, and found by its digest */
    }
  }

  /** A job the owner opened to look at corrections waiting: the score's title, or null. */
  lookingAt(jobId: string): string | null {
    try {
      return this.jobs?.getItem(LOOK(jobId)) ?? null;
    } catch {
      return null;
    }
  }

  look(jobId: string, title: string) {
    try {
      this.jobs?.setItem(LOOK(jobId), title);
    } catch {
      /* storage off: the player just doesn't say so */
    }
  }

  /** Keep a score just read, once per job. A score opened from the library or a shared link is
   * held already, or isn't one to keep. Never throws. */
  async keep(jobId: string, source: string, filename: string, title: string, xml: string, quality?: Quality): Promise<Keeping> {
    if (!this.available || !KINDS.includes(source) || this.heldBy(jobId) !== null) return { kept: 'no' };
    try {
      const { entry, added } = await this.add(xml, filename, source as Kind, title, quality);
      if (!added && entry.corrected) {
        this.hold(jobId, '');
        return { kept: 'corrected', entry };
      }
      this.hold(jobId, entry.id);
      return { kept: 'yes', entry };
    } catch (e) {
      // Without the chorus code, the library isn't this visitor's: nothing to say.
      if (e instanceof LibraryError && e.needsCode) return { kept: 'no' };
      return { kept: 'failed', message: e instanceof Error ? e.message : String(e) };
    }
  }

  /** Corrections just saved: sent to the library too, if the job holds a score there. Never
   * throws. */
  async saved(jobId: string, xml: string, hold = false): Promise<Saving> {
    const id = this.heldBy(jobId);
    if (!this.available || !id) return { saved: 'no' };
    try {
      return (await this.correct(id, xml, hold)).pending ? { saved: 'pending' } : { saved: 'yes' };
    } catch (e) {
      return { saved: 'failed', message: e instanceof Error ? e.message : String(e) };
    }
  }
}

/** The library this page was built with, if any (lib/supabase.ts). */
export const library = new Library(configured ? project : '', configured ? publishableKey : '');

/** A score from the library as a file to open: MusicXML, named for its title. */
export function fileFor(title: string, xml: string): File {
  const name = title.replace(/[\\/:*?"<>|\u0000-\u001f]+/g, '-').trim().slice(0, 150) || 'score';
  return new File([xml], `${name}.musicxml`, { type: 'application/vnd.recordare.musicxml+xml' });
}

// --- Scores travel gzipped, in base64 -----------------------------------------------------------

export async function pack(text: string): Promise<string> {
  const stream = new Blob([text]).stream().pipeThrough(new CompressionStream('gzip'));
  const bytes = new Uint8Array(await new Response(stream).arrayBuffer());
  let binary = '';
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(binary);
}

export async function unpack(data: string): Promise<string> {
  const binary = atob(data);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
  return new Response(stream).text();
}
