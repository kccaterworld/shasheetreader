// Error reports from scores opened in this browser while no computer is on (lib/local.ts). The
// page's own score reader (web/browser.py) makes the report a server would send; the page can't
// hold the email or Discord keys, so it sends the report to a function in the Supabase project
// (deploy/send-report/index.ts), which emails it with the score and pings Discord.
import { configured, project, publishableKey } from './supabase.ts';

/** Whether this page was built with somewhere to send reports. */
export const canReport = configured;

/** Shown when a report carried the user's score (spec §9.2, as a server's notice for a PDF). */
export const NOTICE = 'Including your score in the error report — it will be sent to the developer.';

/** A report as web/browser.py makes it: its fields, and its files zipped in base64. */
export interface Outgoing {
  report: Record<string, unknown>;
  bundle: string | null;
}

/** `emailed`: the score went with it. Not sent when the limits held it back, or on a failure. */
export interface Sent {
  sent: boolean;
  emailed: boolean;
  report_id: string | null;
}

const NOT_SENT: Sent = { sent: false, emailed: false, report_id: null };

/** Send one report. Never throws: a report that can't go must not get in the user's way. */
export async function send(
  outgoing: Outgoing,
  where = project,
  key = publishableKey,
  post: typeof fetch = fetch,
  ms = 20_000,
): Promise<Sent> {
  if (!where || !key) return NOT_SENT;
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), ms);
  try {
    const response = await post(`${where}/functions/v1/send-report`, {
      method: 'POST',
      headers: { apikey: key, 'Content-Type': 'application/json' },
      body: JSON.stringify(outgoing),
      signal: stop.signal,
    });
    if (!response.ok) return NOT_SENT;
    const answer = (await response.json()) as Partial<Sent>;
    return { sent: answer.sent === true, emailed: answer.emailed === true, report_id: answer.report_id ?? null };
  } catch {
    return NOT_SENT;
  } finally {
    clearTimeout(timer);
  }
}

/** The report for a reader that wouldn't start in this browser, which no Python can make. Its
 * fields are reporting/report.py's ErrorReport, as the relay expects. */
export function readerFailed(message: string, browser: string): Outgoing {
  const id = [...crypto.getRandomValues(new Uint8Array(4))].map((b) => b.toString(16).padStart(2, '0')).join('');
  return {
    report: {
      trigger: 'crash',
      error_type: 'ReaderStartError',
      stage: 'browser-start',
      detail: message.slice(0, 2000),
      stack_trace: '',
      warnings: [],
      timings: {},
      pages: null,
      user: { note: '', measure: null, voice: '' },
      versions: { reader: 'browser', browser: browser.slice(0, 300) },
      report_id: id,
      created: new Date().toISOString().slice(0, 19) + '+00:00',
    },
    bundle: null,
  };
}
