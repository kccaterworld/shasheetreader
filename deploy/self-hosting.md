# Hosting on your own computers

The page lives on GitHub Pages, at https://kccaterworld.github.io/shasheetreader/, and the reading
is done by whichever of your computers is on: the PC at home, the laptop on the go. Each computer
is reachable from the internet through Tailscale Funnel, but only while `deploy/self-host.sh` runs
on it.

## How it works

- **One fixed address for the page.** CI builds the page with the list of computers, from the
  repository variable `SERVERS`, and publishes it to GitHub Pages. When the page opens, it asks
  every computer at once whether it's on (`/api/health`, 5 seconds each) and uses the first in the
  list that answers, so the PC wins whenever it's on. Everything after that, uploads, the player,
  downloads, shared links, goes to that computer.
- **When none is on,** the page says the score reader is off right now. It checks again every 30
  seconds and has a Try again button. A shared link opened then waits on that page and opens as
  soon as a computer is back.
- **The page picks a computer once, when it opens.** If that computer goes off while someone is
  using it, their requests fail until they reload; a score being read, or open in the player,
  lives in that computer's memory, so it's lost anyway, just as on a restart. Shared links
  survive, because Supabase holds them. Give every computer the same `.env`.
- **Only the Pages site may use the server from another site.** The server answers pages from
  other sites only for the sites in `ALLOWED_ORIGINS`. `deploy/self-host.sh` sets it to
  `https://<owner>.github.io` from the repository's GitHub address, unless the environment or
  `.env` sets it. Downloads carry their file names, because a browser ignores a page's own name
  for a file from another site.
- **The page itself comes from GitHub,** including the 3.5 MB Verovio engraver, so the computer's
  connection carries only scores. On the go that's still the laptop's connection, so a phone
  hotspot will be slow for score videos.

## Setting it up

1. **Each computer, once:** see [Setting up a computer](#setting-up-a-computer) below.
2. **GitHub, once:** in the repository's Settings:
   - Pages > Build and deployment > Source: **GitHub Actions**;
   - Secrets and variables > Actions > Variables > New repository variable: `SERVERS`, the
     computers' addresses in order of preference, separated by commas, PC first:

     ```
     https://shasheet-pc.<tailnet>.ts.net, https://shasheet-laptop.<tailnet>.ts.net
     ```
3. **Publish:** push to `main`, or run the workflow by hand (Actions > CI > Run workflow, on
   `main`). Once the tests pass, the `pages` job builds the page with those addresses and
   publishes it. Changing `SERVERS` later needs this step again, since the list is built into the
   page.
4. **Serve:** run `deploy/self-host.sh` on whichever computer you're using. The page finds it.

Without `SERVERS`, the `pages` job is skipped, and the page goes nowhere.

To try a Pages build on one machine, build it with `VITE_SERVERS` set and allow the site serving it:

```bash
(cd frontend && VITE_SERVERS=http://127.0.0.1:8001 \
  npx vite build --outDir /tmp/pages/shasheetreader --emptyOutDir)
(cd /tmp/pages && python3 -m http.server 8090) &
ALLOWED_ORIGINS=http://127.0.0.1:8090 uv run shasheetreader-web --port 8001
# then open http://127.0.0.1:8090/shasheetreader/
```

## Things to know

- **Funnel's limits:**
  - only ports 443, 8443 and 10000;
  - only `ts.net` names (the Pages site can still have a custom domain);
  - a bandwidth cap that Tailscale doesn't publish.
- **Visitor addresses:** checked on 2026-12-26. Funnel replaces `X-Forwarded-For` with the
  visitor's own public address, and a forged header is replaced too. So the per-address limits
  work, with `FORWARDED_HOPS=1`, which `deploy/self-host.sh` sets.
- **Strangers' PDFs run on your computer.** `deploy/self-host.sh` limits uploads to 500 MB; set
  `MAX_UPLOAD_MB` to change it. The server's own default is no limit.
- **Each computer needs the full setup:** the repository, Audiveris, ffmpeg and the `.env` file.
- **The computers' addresses are public.** They're built into the page, which anyone can read.
  Only the Funnel is reachable, and only while the script runs.
- **Tailscale Services** (generally available since February 2026) give one name served by
  several machines, switching to whichever is up. It isn't confirmed that Funnel can make a
  Service public, so this doesn't rely on it.
- **Shared computers:** if a computer belongs to a school or employer, check that running a
  public server on it is allowed.

## Setting up a computer

### 1. Tailscale, once per computer

`deploy/self-host.sh` sets this up itself the first time, run in a WSL terminal:

- it installs Tailscale (after asking);
- it signs the computer in under a name you choose; use the name in `SERVERS`, such as
  `shasheet-pc` or `shasheet-laptop`;
- it lets your Linux user open Funnels.

These steps ask for your WSL password, which belongs to your Linux account, not Windows admin. If
you've forgotten it, reset it from Windows with `wsl -u root passwd <your Linux user name>`. In
WSL, Tailscale needs systemd; the script says how to turn it on if it's off.

### 2. Turn on HTTPS, once per tailnet

On the Tailscale website's DNS page (https://login.tailscale.com/admin/dns), turn on MagicDNS and
HTTPS certificates. This is your Tailscale account, not a computer's admin rights. It's done for
yours (2026-12-26), so the laptop can skip it.

### 3. Go public

```bash
deploy/self-host.sh          # or: deploy/self-host.sh 8001, if port 8000 is taken
```

The script does the rest:

- builds the page;
- starts the server with a 500 MB upload limit, allowing the Pages site;
- opens the Funnel at `https://shasheet-pc.<tailnet>.ts.net`.

The computer is public only while the script runs. Ctrl+C closes the Funnel and stops the
server.

### 4. Check

- **The Pages site finds it:** open https://kccaterworld.github.io/shasheetreader/ on your phone
  with Wi-Fi off, and the upload page appears instead of "off right now".
- **The computer on its own:** its Funnel address serves the page too, straight from the computer,
  which is handy for testing it alone. Links shared from there point at that address, not Pages.
- **Speed:** upload a score video over mobile data and time it.
- **Sharing:** make a share link and open it on another device.

## When no computer is on

Everything except reading PDFs and videos could work from the Pages site alone. The part that
turns MusicXML into voices, playback data and MIDI is about 3,300 lines of plain Python
(`core/`, `pipeline.py`, `web/summary.py`), using only the standard library and `mido`. The
player, practice tools and score editor already run in the browser.

| Feature | Without a computer? | How |
| --- | --- | --- |
| Opening MusicXML / .mxl | Yes | the musical part runs in the browser |
| Opening MIDI files | Yes | the MIDI import is the same kind of plain Python |
| Player, practice, pitch check, editor | Already | Verovio and Web Audio |
| Saving corrections | Yes | the score is read again in the browser |
| Downloads (MIDI, zip, MusicXML) | Yes | the files are made in the browser |
| Shared links | Yes, with a change | the share requests move to Supabase's own functions; the secret key stays off the page |
| Problem reports | Partly | through a Supabase function too (they need the Brevo/Discord secrets), or a pre-filled email |
| Reading PDFs and videos | No | Audiveris is a Java program using Tesseract OCR, with no browser version |

Not built yet. With it, when no computer answers, the page would still accept MusicXML and MIDI
files, and say the reader is offline only for PDFs and videos. Today it says so for everything.

There are two ways to move the musical part:

1. **Pyodide (Python compiled to run in browsers): recommended.** The existing Python runs as is,
   so there's still one codebase. It needs one refactor: `pipeline.py` loads the video code
   (numpy, PyMuPDF, ONNX) at the top, and that must load only when needed. Pyodide's package is
   13.9 MB unpacked, loaded only when needed, in the same range as Verovio's 9.5 MB. It runs slower
   than on the server: most scores take under half a second there and the largest 20 seconds, so
   measure the large ones first.
2. **Rewriting it in TypeScript.** Lighter and faster in the browser, but two copies of the same
   logic to keep in step. Each could be checked against the Python on the eval scores.

Once this runs in the browser, MusicXML and MIDI files wouldn't need a computer even when one is
on. The computers would only read scans.

## Sources

- [Tailscale Funnel](https://tailscale.com/kb/1223/tailscale-funnel)
- [tailscale funnel command](https://tailscale.com/docs/reference/tailscale-cli/funnel)
- [Funnel limits and ports (SSD Nodes)](https://www.ssdnodes.com/learn/tailscale-funnel-limits-and-ports)
- [Tailscale Services](https://tailscale.com/docs/features/tailscale-services) and
  [their general availability](https://tailscale.com/blog/services-ga)
- [GitHub Pages limits](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits)
- [Publishing Pages with a custom GitHub Actions workflow](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)
