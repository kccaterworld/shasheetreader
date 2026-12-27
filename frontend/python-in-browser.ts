// The page's own score reader, for when no computer is on (deploy/self-hosting.md): Pyodide, the
// Python of the browser, and the two pure-Python packages the score code needs besides its own
// (src/lib/local.worker.ts carries that). All of it is served from the page's own site, so the
// page still asks nothing of anyone else, and it loads only when someone opens a file with no
// computer on.
//
// Pyodide comes from its npm package. mido and packaging are the very wheels uv.lock pins for the
// server, fetched from PyPI at build time and checked against the lock's SHA-256.
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Plugin } from 'vite';

const here = path.dirname(fileURLToPath(import.meta.url));
const pyodide = path.join(here, 'node_modules/pyodide');
const version: string = JSON.parse(fs.readFileSync(path.join(pyodide, 'package.json'), 'utf8')).version;
/** Where the page finds it, beside index.html; the version in the name keeps caches honest. */
export const PYODIDE_DIR = `pyodide-${version}/`;
const PYODIDE_FILES = ['pyodide.mjs', 'pyodide.asm.mjs', 'pyodide.asm.wasm', 'python_stdlib.zip', 'pyodide-lock.json'];
const PACKAGES = ['mido', 'packaging'];
const cache = path.join(here, 'node_modules/.cache/python-wheels');

interface Wheel {
  file: string;
  url: string;
  sha256: string;
}

/** The wheel uv.lock pins for each package: `[[package]] name = "mido" ... wheels = [{ url, hash }]`.
 * None without the lock file: the Docker image builds the page from frontend/ alone, and never
 * publishes this. */
function lockedWheels(): Wheel[] {
  const file = path.join(here, '../uv.lock');
  if (!fs.existsSync(file)) return [];
  const lock = fs.readFileSync(file, 'utf8');
  return PACKAGES.map((name) => {
    const block = lock.split('[[package]]').find((b) => b.includes(`\nname = "${name}"\n`));
    const found = block?.match(/url = "([^"]+\.whl)", hash = "sha256:([0-9a-f]{64})"/);
    if (!found) throw new Error(`uv.lock pins no wheel for ${name}`);
    return { file: found[1].split('/').pop()!, url: found[1], sha256: found[2] };
  });
}

const sha256 = (data: Buffer) => createHash('sha256').update(data).digest('hex');

async function fetchWheel(wheel: Wheel): Promise<Buffer> {
  const saved = path.join(cache, wheel.file);
  if (fs.existsSync(saved)) {
    const data = fs.readFileSync(saved);
    if (sha256(data) === wheel.sha256) return data;
  }
  const response = await fetch(wheel.url);
  if (!response.ok) throw new Error(`${wheel.url}: ${response.status}`);
  const data = Buffer.from(await response.arrayBuffer());
  if (sha256(data) !== wheel.sha256) throw new Error(`${wheel.file} is not the file uv.lock pins`);
  fs.mkdirSync(cache, { recursive: true });
  fs.writeFileSync(saved, data);
  return data;
}

const TYPES: Record<string, string> = {
  '.mjs': 'text/javascript',
  '.wasm': 'application/wasm',
  '.json': 'application/json',
  '.zip': 'application/zip',
  '.whl': 'application/zip',
};

/** `publish`: put it in the build. Only a page built to find its computers (VITE_SERVERS) can
 * ever be without one; a page served by its own computer never needs it. */
export function pythonInBrowser(publish: boolean): Plugin {
  const wheels = lockedWheels();
  if (publish && wheels.length !== PACKAGES.length) throw new Error('The page for GitHub Pages needs ../uv.lock');
  return {
    name: 'python-in-browser',
    config: () => ({
      define: { __PYTHON__: JSON.stringify({ dir: PYODIDE_DIR, wheels: wheels.map((w) => w.file) }) },
    }),
    configureServer(server) {
      server.middlewares.use(async (req, res, next) => {
        const url = (req.url ?? '').split('?')[0];
        if (!url.startsWith(`/${PYODIDE_DIR}`)) return next();
        const name = url.slice(PYODIDE_DIR.length + 1);
        const wheel = wheels.find((w) => w.file === name);
        try {
          const data = wheel
            ? await fetchWheel(wheel)
            : PYODIDE_FILES.includes(name)
              ? fs.readFileSync(path.join(pyodide, name))
              : null;
          if (!data) return next();
          res.setHeader('Content-Type', TYPES[path.extname(name)] ?? 'application/octet-stream');
          res.end(data);
        } catch (e) {
          next(e);
        }
      });
    },
    async generateBundle() {
      if (!publish) return;
      for (const name of PYODIDE_FILES) {
        this.emitFile({ type: 'asset', fileName: PYODIDE_DIR + name, source: fs.readFileSync(path.join(pyodide, name)) });
      }
      for (const wheel of wheels) {
        this.emitFile({ type: 'asset', fileName: PYODIDE_DIR + wheel.file, source: await fetchWheel(wheel) });
      }
    },
  };
}
