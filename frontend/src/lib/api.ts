import { ApiError } from './errors';
import { fileFor, library } from './library';
import * as local from './local';
import { at, offline } from './server';
import type { Channel, JobStatus, Order, Player, ReportResult, ShareMade } from './types';

export { ApiError } from './errors';
/** Opened in this browser while no computer was on (lib/local.ts), not on a server. */
export const isLocal = local.isLocal;

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url, init);
  } catch {
    throw new ApiError(0, 'The server could not be reached. Check your connection and try again.');
  }
  if (!response.ok) {
    let message = `Something went wrong (${response.status}).`;
    try {
      const body = await response.json();
      if (typeof body.detail === 'string') message = body.detail;
    } catch {
      /* not JSON: keep the generic message */
    }
    throw new ApiError(response.status, message);
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

/** Upload with progress: fetch cannot report upload progress, XMLHttpRequest can. With no
 * computer on, the file opens in this browser instead, if it is one that needs none. */
export function upload(file: File, onProgress: (fraction: number) => void): Promise<JobStatus> {
  if (offline()) return local.open(file);
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const form = new FormData();
    form.append('file', file, file.name);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onerror = () => reject(new ApiError(0, 'The upload failed. Check your connection and try again.'));
    xhr.onload = () => {
      let body: any = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        /* handled below */
      }
      if (xhr.status === 201 && body) resolve(body);
      else reject(new ApiError(xhr.status, body?.detail ?? `The upload failed (${xhr.status}).`));
    };
    xhr.open('POST', at('/api/jobs'));
    xhr.send(form);
  });
}

export const jobStatus = (id: string) =>
  isLocal(id) ? local.status(id) : call<JobStatus>(at(`/api/jobs/${id}`));
export const player = (id: string) => (isLocal(id) ? local.player(id) : call<Player>(at(`/api/jobs/${id}/player`)));
export const deleteJob = (id: string) =>
  isLocal(id) ? local.close(id) : call<void>(at(`/api/jobs/${id}`), { method: 'DELETE' });

export async function musicxml(id: string): Promise<string> {
  if (isLocal(id)) return local.musicxml(id);
  const response = await fetch(scoreUrl(id));
  if (!response.ok) throw new ApiError(response.status, 'The score could not be loaded.');
  return response.text();
}

/** Keep the score as corrected in the editor: the server reads it again and every track,
 * download and new link follows. Returns the player for the corrected score. */
export const saveScore = (id: string, xml: string) =>
  isLocal(id)
    ? local.save(id, xml)
    : call<Player>(at(`/api/jobs/${id}/score.musicxml`), {
        method: 'PUT',
        headers: { 'Content-Type': 'application/vnd.recordare.musicxml+xml' },
        body: xml,
      });

export function report(id: string, note: string, measure: number | null, voice: string): Promise<ReportResult> {
  if (isLocal(id)) return local.report(id, note, measure, voice);
  return call(at(`/api/jobs/${id}/report`), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ note, measure, voice }),
  });
}

/** A link to this score for others; the token, kept in this browser, takes it down. */
export const share = (id: string) => call<ShareMade>(at(`/api/jobs/${id}/share`), { method: 'POST' });
/** Open a shared score: a job of its own, read again in seconds. */
export const openShared = (link: string) => call<JobStatus>(at(`/api/shared/${link}`), { method: 'POST' });
/** A shared link while no computer is on: its score comes from the library function and opens
 * here in the browser. Its corrections stay with this job, as a link's do on a server. */
export async function openSharedHere(link: string): Promise<JobStatus> {
  const shared = await library.shared(link);
  const status = await local.open(fileFor(shared.title || shared.filename.replace(/\.[a-z0-9]+$/i, ''), shared.xml));
  library.hold(status.id, '');
  return status;
}

/** A score from the chorus library, read again as a MusicXML file: on the computer in use, or
 * here in the browser when none is on. Its job holds it, so saved corrections go back to it. */
export async function openFromLibrary(id: string): Promise<JobStatus> {
  const { entry, xml } = await library.open(id);
  const status = await upload(fileFor(entry.title, xml), () => {});
  library.hold(status.id, entry.id);
  return status;
}

/** The owner's look at corrections waiting for them: opened like a library score, but any
 * corrections made to it here aren't sent to the library. */
export async function openPending(change: number): Promise<JobStatus> {
  const { entry, xml } = await library.pendingScore(change);
  const status = await upload(fileFor(`${entry.title} (corrections waiting)`, xml), () => {});
  library.hold(status.id, '');
  library.look(status.id, entry.title);
  return status;
}

export const takeDown = (link: string, token: string) =>
  call<void>(at(`/api/shared/${link}`), {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token }),
  });

/** Tell the server the page is going; a reload within its grace period reclaims the job. */
export function closing(id: string) {
  if (!isLocal(id)) navigator.sendBeacon?.(at(`/api/jobs/${id}/close`)); // a local one waits for the reload
}

/** Download links follow the player: order, tempo and the mixer (spec §8.1). */
export function downloadQuery(order: Order, bpm: number, featured: number, channels: Channel[]): string {
  const q = new URLSearchParams({
    order,
    tempo: String(Math.round(bpm)),
    featured: String(featured),
    vol: channels.map((c) => c.volume.toFixed(2)).join(','),
    pan: channels.map((c) => c.pan.toFixed(2)).join(','),
  });
  return q.toString();
}

export const midiUrl = (id: string, voice: number, kind: 'isolated' | 'predominant', query: string) =>
  at(`/api/jobs/${id}/midi/${voice}/${kind}?${query}`);
export const zipUrl = (id: string, query: string) => at(`/api/jobs/${id}/all.zip?${query}`);
/** The score as last saved, MusicXML. */
export const scoreUrl = (id: string) => at(`/api/jobs/${id}/score.musicxml`);

/** What the player offers to download. */
export type Download = { kind: 'zip' } | { kind: 'midi'; voice: number; part: 'isolated' | 'predominant' } | { kind: 'score' };

/** A download link's click. A server's links download by themselves; a score opened in this
 * browser has its files made here, as the server would make them. */
export function downloadClick(e: MouseEvent, id: string, what: Download, query: string, onError: (message: string) => void) {
  if (!isLocal(id)) return;
  e.preventDefault();
  local
    .download(id, what, query)
    .catch((err) => onError(err instanceof ApiError ? [err.message, err.notice].filter(Boolean).join(' ') : String(err)));
}
