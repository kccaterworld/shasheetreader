// "Ask for it to be switched on": while no computer that reads scores is on, a press tells the
// owner over Discord. The page can't hold the Discord webhook (anyone could read it from the page
// and post anything), so it calls a function in the Supabase project that keeps shared links
// (deploy/switch-on.sql). The function holds the webhook, sends a fixed message, and sends at
// most one every 15 minutes however often it is called.

import { configured, project, publishableKey } from './supabase.ts';

/** Whether this page was built with somewhere to ask. */
export const canAsk = configured;

/** What the visitor is waiting for: a shared link, or reading a scan or video. */
export type Wanted = 'link' | 'upload';

/** `sent`: this press sent the message. Otherwise someone asked shortly before, at `at`. */
export interface Asked {
  sent: boolean;
  at: Date | null;
}

export async function ask(
  wanted: Wanted,
  where = project,
  key = publishableKey,
  send: typeof fetch = fetch,
): Promise<Asked> {
  const response = await send(`${where}/rest/v1/rpc/ask_to_switch_on`, {
    method: 'POST',
    headers: { apikey: key, 'Content-Type': 'application/json' },
    body: JSON.stringify({ wanted }),
    cache: 'no-store',
  });
  if (!response.ok) throw new Error(`asking to switch on: ${response.status}`);
  const answer = (await response.json()) as { sent?: unknown; asked_ms?: unknown };
  const ms = typeof answer.asked_ms === 'number' && answer.asked_ms > 0 ? answer.asked_ms : null;
  return { sent: answer.sent === true, at: ms === null ? null : new Date(ms) };
}
