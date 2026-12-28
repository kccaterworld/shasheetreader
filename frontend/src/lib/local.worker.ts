// The page's own score reader, for when no computer is on: the server's Python for MusicXML and
// MIDI (src/shasheetreader/web/browser.py), run by Pyodide in this worker so the page stays
// responsive while a score is read. lib/local.ts talks to it.
import type { PyodideAPI } from 'pyodide';
import type { Outgoing } from './reports';

// The score code the browser runs. tests/test_browser.py checks this covers what browser.py
// imports, so keep each pattern a plain path or a folder's *.py.
const SOURCES = import.meta.glob(
  [
    '../../../src/shasheetreader/__init__.py',
    '../../../src/shasheetreader/pipeline.py',
    '../../../src/shasheetreader/core/*.py',
    '../../../src/shasheetreader/omr/__init__.py',
    '../../../src/shasheetreader/omr/base.py',
    '../../../src/shasheetreader/omr/quality.py',
    '../../../src/shasheetreader/reporting/*.py',
    '../../../src/shasheetreader/web/__init__.py',
    '../../../src/shasheetreader/web/browser.py',
    '../../../src/shasheetreader/web/scores.py',
    '../../../src/shasheetreader/web/summary.py',
  ],
  { query: '?raw', import: 'default', eager: true },
) as Record<string, string>;

export interface Request {
  id: number;
  op: string;
  args: Record<string, unknown>;
  upload?: Uint8Array; // written to args.upload before the call
  python: { index: string; wheels: string[] }; // where Pyodide and the wheels are served
}

// A failure may carry the report a server would have sent about it (web/browser.py).
export type Reply =
  | { id: number; ok: Record<string, unknown>; bytes?: Uint8Array }
  | { id: number; error: { status: number; message: string }; report?: Outgoing };

type Handle = (op: string, args: string) => string;

let ready: Promise<{ py: PyodideAPI; handle: Handle }> | null = null;

async function start({ index, wheels }: Request['python']) {
  const { loadPyodide } = await import(/* @vite-ignore */ `${index}pyodide.mjs`);
  const py: PyodideAPI = await loadPyodide({ indexURL: index });
  for (const wheel of wheels) {
    const response = await fetch(index + wheel);
    if (!response.ok) throw new Error(`${wheel}: ${response.status}`);
    py.unpackArchive(await response.arrayBuffer(), 'zip', { extractDir: '/app' });
  }
  for (const [key, text] of Object.entries(SOURCES)) {
    const file = `/app/${key.slice(key.indexOf('src/') + 4)}`;
    py.FS.mkdirTree(file.slice(0, file.lastIndexOf('/')));
    py.FS.writeFile(file, text);
  }
  py.runPython("import sys; sys.path.insert(0, '/app')");
  const browser = py.pyimport('shasheetreader.web.browser');
  return { py, handle: browser.handle as Handle };
}

self.onmessage = async ({ data }: MessageEvent<Request>) => {
  const { id, op, args, upload } = data;
  const reply = (r: Reply, transfer: Transferable[] = []) => self.postMessage(r, { transfer });
  let reader: Awaited<NonNullable<typeof ready>>;
  try {
    ready ??= start(data.python);
    reader = await ready;
  } catch (e) {
    ready = null; // let the next try start again, after a blink of the connection
    return reply({ id, error: { status: 503, message: `The score reader could not start in this browser (${e}).` } });
  }
  const { py, handle } = reader;
  try {
    if (upload) py.FS.writeFile(String(args.upload), upload);
    const answer = JSON.parse(handle(op, JSON.stringify(args)));
    if (answer.error) return reply({ id, error: answer.error, report: answer.report });
    if (typeof answer.ok.file !== 'string') return reply({ id, ok: answer.ok });
    const bytes = py.FS.readFile(answer.ok.file);
    py.FS.unlink(answer.ok.file);
    reply({ id, ok: answer.ok, bytes }, [bytes.buffer]);
  } catch (e) {
    reply({ id, error: { status: 500, message: `Something went wrong in the browser's score reader (${e}).` } });
  } finally {
    if (upload) {
      try {
        py.FS.unlink(String(args.upload));
      } catch {
        /* the reader took it already */
      }
    }
  }
};
