# Hosting on your own computers

A plan, not built yet. The page lives on GitHub Pages, and the reading is done by whichever of
your computers is on: the PC at home, the laptop on the go. Each computer is reachable from the
internet through Tailscale Funnel.

## How it would work

- **One fixed address for the page.** The page lives at one address on GitHub Pages. It knows
  each computer's Funnel address (`https://<name>.<tailnet>.ts.net`). When it opens, it asks them
  in order, PC first, and uses the first that answers. If none answers, it says the reader is
  offline right now.
- **One computer at a time.** A score being read, or open in the player, lives in that computer's
  memory, so switching computers loses it, just as a restart does. Shared links survive the
  switch, because Supabase holds them. Give every computer the same `.env`.
- **On the go, the laptop's connection carries everything.** Every upload and download goes
  through it, so a phone hotspot will be slow for score videos.

## What has to be built

- **The page:**
  - the list of computers;
  - finding the one that's on, and sending every request there;
  - the offline message;
  - a workflow that publishes the built page. Pages from a private repository needs a paid
    GitHub plan, so the free way is publishing the built page to a separate public repository.
- **The server:**
  - accept requests from the Pages address (CORS);
  - send the MusicXML download as an attachment (the MIDI and zip downloads already are).

  Every computer runs the same code.

## Things to know

- **Funnel's limits:**
  - only ports 443, 8443 and 10000;
  - only `ts.net` names (the Pages site can still have a custom domain);
  - a bandwidth cap that Tailscale doesn't publish.
- **Visitor addresses:** checked on 2026-12-26. Funnel replaces `X-Forwarded-For` with the
  visitor's own public address, and a forged header is replaced too. So the per-address limits
  work, with `FORWARDED_HOPS=1`, which `deploy/self-host.sh` sets.
- **Strangers' PDFs run on your computer.** Set `MAX_UPLOAD_MB`, which is unlimited by default.
- **Each computer needs the full setup:** the repository, Audiveris, ffmpeg and the `.env` file.
- **Tailscale Services** (generally available since February 2026) give one name served by
  several machines, switching to whichever is up. It isn't confirmed that Funnel can make a
  Service public, so the plan doesn't rely on it.
- **Shared computers:** if a computer belongs to a school or employer, check that running a
  public server on it is allowed.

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

When no computer answers, the page still accepts MusicXML and MIDI files. For PDFs and videos it
says the reader is offline.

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

## Testing one computer first

The test answers three questions: can the computer be reached from the internet, how fast are
uploads, and do visitor addresses arrive.

### 1. Tailscale, without Windows admin rights

Run Tailscale inside WSL instead of Windows. There are two ways.

**A. Installed in WSL.** This needs your WSL password, which belongs to your Linux account, not
Windows admin. If you've forgotten it, reset it from Windows with `wsl -u root passwd kemal`.

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --hostname=shasheet-pc   # prints a link: sign in with your Tailscale account
```

In the later steps the Funnel command is `sudo tailscale funnel 8000`.

**B. Nothing installed.** This uses userspace mode and needs no password at all. Tailscale runs
only while its terminal is open.

```bash
mkdir -p ~/.local/tailscale && cd ~/.local/tailscale
tgz=$(curl -fsSL "https://pkgs.tailscale.com/stable/?mode=json" \
  | python3 -c "import sys, json; print(json.load(sys.stdin)['Tarballs']['amd64'])")
curl -fsSL "https://pkgs.tailscale.com/stable/$tgz" | tar xz --strip-components=1
./tailscaled --tun=userspace-networking --statedir="$HOME/.local/tailscale/state" \
  --socket="$HOME/.local/tailscale/tailscaled.sock"
```

Leave that running. In a second terminal:

```bash
alias ts='~/.local/tailscale/tailscale --socket="$HOME/.local/tailscale/tailscaled.sock"'
ts up --hostname=shasheet-pc               # prints a link: sign in with your Tailscale account
```

In the later steps the Funnel command is `ts funnel 8000`. Way B is untested on this computer; if
`tailscaled` refuses to start without root, use way A.

### 2. Turn on HTTPS for your tailnet

On the Tailscale website's DNS page (https://login.tailscale.com/admin/dns), turn on MagicDNS and
HTTPS certificates. This is your Tailscale account, not this computer's admin rights.

### 3. Let your Linux user open Funnels

Run this once per computer, in a WSL terminal. It's the only step that needs your password:

```bash
sudo tailscale set --operator=$USER
```

### 4. Go public

```bash
deploy/self-host.sh          # or: deploy/self-host.sh 8001, if port 8000 is taken
```

The script does the rest:

- builds the page;
- starts the server with a 500 MB upload limit (set `MAX_UPLOAD_MB` to change it);
- opens the Funnel at `https://shasheet-pc.<tailnet>.ts.net`.

The computer is public only while the script runs. Ctrl+C closes the Funnel and stops the
server.

### 5. Check

- **It's public:** open the address on your phone with Wi-Fi off, and the upload page appears.
- **Speed:** upload a score video over mobile data and time it. The first player loads slowly
  because Verovio (3.5 MB) comes through the Funnel too; with Pages, it would come from GitHub.
- **Visitor addresses:** already checked; see "Things to know".
- **Sharing:** make a share link and open it on another device. Links made during the test point
  at the test address, not the future Pages address.

### 6. The laptop

Follow the same steps with `--hostname=shasheet-laptop`; it gets its own address.

### 7. What to report back

- The N from the server log.
- How the upload speed felt.
- Whether the phone reached the page.

The Pages side gets built after that.

## Sources

- [Tailscale Funnel](https://tailscale.com/kb/1223/tailscale-funnel)
- [tailscale funnel command](https://tailscale.com/docs/reference/tailscale-cli/funnel)
- [Funnel limits and ports (SSD Nodes)](https://www.ssdnodes.com/learn/tailscale-funnel-limits-and-ports)
- [Tailscale Services](https://tailscale.com/docs/features/tailscale-services) and
  [their general availability](https://tailscale.com/blog/services-ga)
- [GitHub Pages limits](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits)
