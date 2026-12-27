// Scores opened in this browser while no computer is on: MusicXML and MIDI files, read by the
// server's own Python running here (lib/local.worker.ts, src/shasheetreader/web/browser.py). They
// answer api.ts's calls as a server's job would, so the player, practice and editor work as ever.
// Sharing needs a computer. What a server would report, the reader reports too, and the page
// sends it on (lib/reports.ts). Each score is also kept in this tab's session storage, so a
// reload finds it again, as a server keeps a job through a reload.
import { ApiError } from './errors';
import type { Download } from './api';
import { canReport, NOTICE, type Outgoing, readerFailed, send as sendReport } from './reports';
import type { JobStatus, Player, ReportResult } from './types';
import type { Reply, Request } from './local.worker';

// Where Pyodide and the wheels are served, beside index.html (python-in-browser.ts).
declare const __PYTHON__: { dir: string; wheels: string[] };

interface Score {
  filename: string;
  source: 'musicxml' | 'midi';
  xml: string; // as last saved
  player: Player;
  notice?: string | null; // a report about the reading carried the score
}

const PREFIX = 'here-';
const scores = new Map<string, Score>();
const stored = (id: string) => `shasheetreader:score:${id}`;

export const isLocal = (id: string) => id.startsWith(PREFIX);

let worker: Worker | null = null;
let next = 1;
const waiting = new Map<number, { resolve: (r: Reply) => void }>();

function ask(op: string, args: Record<string, unknown>, upload?: Uint8Array) {
  if (!worker) {
    worker = new Worker(new URL('./local.worker.ts', import.meta.url), { type: 'module' });
    worker.onmessage = ({ data }: MessageEvent<Reply>) => {
      waiting.get(data.id)?.resolve(data);
      waiting.delete(data.id);
    };
  }
  const id = next++;
  const python = { index: new URL(__PYTHON__.dir, document.baseURI).href, wheels: __PYTHON__.wheels };
  const request: Request = { id, op, args, upload, python };
  return new Promise<Extract<Reply, { ok: unknown }>>((resolve, reject) => {
    waiting.set(id, {
      resolve: async (r) => {
        if (!('error' in r)) return resolve(r);
        reject(new ApiError(r.error.status, r.error.message, await reported(r)));
      },
    });
    worker!.postMessage(request, upload ? [upload.buffer] : []);
  });
}

let startReported = false;

/** Send what the reader reported about a failure; the notice to show if it carried the score. A
 * reader that won't start can't report itself, so the page does, once. */
async function reported(r: Extract<Reply, { error: unknown }>): Promise<string | null> {
  if (!canReport) return null;
  if (r.report) return (await sendReport(r.report)).emailed ? NOTICE : null;
  if (r.error.status === 503 && !startReported) {
    startReported = true;
    void sendReport(readerFailed(r.error.message, navigator.userAgent));
  }
  return null;
}

/** Start the score reader before it is needed: a first file then opens seconds sooner. */
export function warm() {
  ask('ready', {}).catch(() => {}); // an error shows when a file is opened
}

function remember(id: string) {
  const { filename, source, xml } = scores.get(id)!;
  try {
    sessionStorage.setItem(stored(id), JSON.stringify({ filename, source, xml }));
  } catch {
    /* too large for this browser's storage: the score lasts until the page is reloaded */
  }
}

const bytes = (text: string) => new TextEncoder().encode(text);
const suffix = (name: string) => name.match(/\.[a-z0-9]+$/i)?.[0].toLowerCase() ?? '';

/** Read a file. `report` is off when opening a score again after a reload: it was reported, if
 * need be, the first time, as a server reads a score once. */
async function read(id: string, filename: string, data: Uint8Array, as: string, report = true) {
  const r = await ask('open', { job_id: id, filename, upload: `/tmp/${id}${as}`, report }, data);
  const { player, musicxml, report: outgoing } = r.ok as { player: Player; musicxml: string; report?: Outgoing };
  const notice = outgoing && canReport && (await sendReport(outgoing)).emailed ? NOTICE : null;
  return { player, musicxml, notice };
}

/** Open a MusicXML or MIDI file here, as POST /api/jobs would on a server. */
export async function open(file: File): Promise<JobStatus> {
  const id = PREFIX + crypto.randomUUID().slice(0, 13);
  const { player, musicxml, notice } = await read(id, file.name, new Uint8Array(await file.arrayBuffer()), suffix(file.name));
  scores.set(id, { filename: file.name, source: /\.midi?$/i.test(file.name) ? 'midi' : 'musicxml', xml: musicxml, player, notice });
  remember(id);
  return statusOf(id);
}

/** The score, opened again from session storage after a reload if need be. */
async function score(id: string): Promise<Score> {
  const known = scores.get(id);
  if (known) return known;
  const saved = sessionStorage.getItem(stored(id));
  if (!saved) throw new ApiError(404, 'This score is no longer here. Please open it again.');
  const { filename, source, xml } = JSON.parse(saved);
  const { player } = await read(id, filename, bytes(xml), '.musicxml', false);
  scores.set(id, { filename, source, xml, player });
  return scores.get(id)!;
}

function statusOf(id: string): JobStatus {
  const { filename, source, notice } = scores.get(id)!;
  return {
    id, filename, source, state: 'done', stage: null, position: 0,
    pages: { done: 0, total: null }, video: null, seconds_per_page: null,
    error: null, report: notice ? { state: 'sent', notice } : null, sharing: false, link: null,
  }; // prettier-ignore
}

export const status = async (id: string) => (await score(id), statusOf(id));
export const player = async (id: string) => (await score(id)).player;
export const musicxml = async (id: string) => (await score(id)).xml;

/** The editor's corrections, read again here, as PUT score.musicxml would on a server. */
export async function save(id: string, xml: string): Promise<Player> {
  const known = await score(id);
  const r = await ask('save', { job_id: id, upload: `/tmp/${id}-edit.musicxml` }, bytes(xml));
  known.xml = xml;
  known.player = (r.ok as { player: Player }).player;
  remember(id);
  return known.player;
}

/** Report a problem, as POST report would on a server: the note, bar and voice, with the score. */
export async function report(id: string, note: string, measure: number | null, voice: string): Promise<ReportResult> {
  await score(id);
  const r = await ask('report', { job_id: id, note, measure, voice });
  const sent = await sendReport((r.ok as { report: Outgoing }).report);
  return { sent: sent.sent, notice: sent.emailed ? NOTICE : null, report_id: sent.report_id };
}

export async function close(id: string): Promise<void> {
  scores.delete(id);
  sessionStorage.removeItem(stored(id));
  if (worker) await ask('close', { job_id: id }).catch(() => {});
}

/** Make a download here, with the player's options (api.downloadQuery), and save it. */
export async function download(id: string, what: Download, query: string) {
  const known = await score(id);
  if (what.kind === 'score') {
    const { name } = (await ask('score_name', { job_id: id })).ok as { name: string };
    return saveFile(new Blob([known.xml], { type: 'application/vnd.recordare.musicxml+xml' }), name);
  }
  const q = new URLSearchParams(query);
  const number = (key: string) => (q.has(key) ? Number(q.get(key)) : undefined);
  const options = { order: q.get('order') ?? 'performed', tempo: number('tempo'), featured: number('featured'),
                    vol: q.get('vol') ?? undefined, pan: q.get('pan') ?? undefined }; // prettier-ignore
  const r =
    what.kind === 'zip'
      ? await ask('zip', { job_id: id, ...options })
      : await ask('midi', { job_id: id, voice: what.voice, kind: what.part, ...options });
  const { name, type } = r.ok as { name: string; type: string };
  saveFile(new Blob([r.bytes as Uint8Array<ArrayBuffer>], { type }), name);
}

function saveFile(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const a = Object.assign(document.createElement('a'), { href: url, download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}
