# Hosting shasheetreader on your computer

shasheetreader's page lives at [https://kccaterworld.github.io/shasheetreader/](https://kccaterworld.github.io/shasheetreader/), but the scores are read on a computer that someone keeps switched on: Kemal's, or yours. This guide sets up your computer from nothing so it can take a turn. While it's hosting, the page sends uploads to your computer, and your computer reads them.

**You need:**

- a computer with an Intel or AMD processor. Audiveris, the program that reads the scores, has no version for ARM processors, such as Snapdragon Windows laptops or a Raspberry Pi;
- Windows 10 or 11, on which you can be administrator once (to install WSL), or Ubuntu Linux 24.04. Other Linux distributions may work (see step 1). The script doesn't support Macs yet (ask Kemal);
- about 3 GB of free space and an hour;
- a free Tailscale account (step 6);
- if the computer belongs to a school or employer, their permission to run a public server on it.

**Ask Kemal for:**

1. **The `.env` file.** It holds the secret keys for shared links and error reports. Keep it to yourself: don't forward it, post it, or add it to git. Doing so will result in your immediate blacklisting from this project.
2. **A place in the page's list of computers.** Once your computer works, send them the address the script prints (step 9). The page doesn't know about your computer until they add it.

Kemal's own computers follow the same steps, except that in step 6 they already have an account, and in step 7 they sign in to that.

## 1. Install Ubuntu (Windows only)

Ubuntu Linux runs inside Windows through WSL. Open PowerShell as administrator (Start menu, type PowerShell, right-click, Run as administrator) and run:

```powershell
wsl --install -d Ubuntu-24.04
```

Restart if it asks. Then open **Ubuntu 24.04** from the Start menu. The first time, it asks you to make a Linux user name and password. Remember the password: the setup asks for it again, and it isn't your Windows password.

Every command from here on goes into this Ubuntu window. To paste into it, right-click.

On a computer that runs Ubuntu itself, skip this step and open a terminal.

Other Linux distributions with glibc 2.34 or newer (Debian 12 or newer, Fedora, Arch, openSUSE) should work too, but only Ubuntu 24.04 has been tried, and the commands below are Ubuntu's. On another distribution, install the same things your distribution's way: in step 2, git, curl, fontconfig, a font such as DejaVu, and the ALSA, X11, Xext, Xi, Xrender and Xtst libraries (on Fedora and Arch, also `dpkg`, which the script uses to unpack Audiveris); in step 3, Node.js 22.12 or newer instead of the NodeSource lines. Ubuntu 22.04 and Debian 12 take the step 2 line with `libasound2` in place of `libasound2t64`.

## 2. Install the basics

```bash
sudo apt update
sudo apt install -y git curl fontconfig fonts-dejavu-core libasound2t64 libx11-6 libxext6 \
  libxi6 libxrender1 libxtst6
```

That's git and curl, plus the libraries that Audiveris, the program that reads the scores, needs.

## 3. Install uv and Node.js

uv installs Python and the server's packages; Node.js builds the page.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
curl -fsSL https://deb.nodesource.com/setup_24.x | sudo -E bash -
sudo apt install -y nodejs
```

Close the Ubuntu window and open it again, so it finds uv. Check that `uv --version` prints a version, and that `node --version` prints v24 or newer.

## 4. Get the code

```bash
cd ~
git clone https://github.com/kccaterworld/shasheetreader.git
cd shasheetreader
```

Clone it into your Linux home folder (`~`), not into a Windows folder under `/mnt/c`, which is much slower. Clone this repository itself, not a fork of it: the script works out from the repository's address which site may use the server.

## 5. Put the `.env` file in place

The file must be called exactly `.env` and sit in the `shasheetreader` folder. If you saved it to
your Windows Downloads folder:

```bash
cp /mnt/c/Users/<your Windows user name>/Downloads/.env ~/shasheetreader/.env
chmod 600 ~/shasheetreader/.env
```

Windows sometimes saves it as `env` or `.env.txt`; rename it to `.env` if so. You can also drag it
in with File Explorer: the folder is under **Linux > Ubuntu-24.04 > home > your Linux user name >
shasheetreader**. Check with `ls -a ~/shasheetreader`, which should list `.env`.

## 6. Make a Tailscale account and turn on HTTPS

Tailscale makes your computer reachable from the internet, through its Funnel, while the script
runs. It needs no changes to your router.

1. Sign up at [https://login.tailscale.com/start](https://login.tailscale.com/start). It's free,
   and you can sign in with Google, Microsoft or GitHub. If it offers to install apps, skip that:
   the script installs Tailscale inside Ubuntu.
2. On the DNS page, [https://login.tailscale.com/admin/dns](https://login.tailscale.com/admin/dns),
   turn on **MagicDNS** and then **HTTPS Certificates**.

This is your own account. Kemal's computers aren't in it, and yours won't be in his.

## 7. Run the script

```bash
cd ~/shasheetreader
deploy/self-host.sh
```

The first time, it sets the computer up and asks before each part:

- it downloads Audiveris and the data it reads text with (about 125 MB);
- it installs Tailscale, which asks for your Linux password;
- it asks for a name for the computer. Pick something like `shasheet-<your name>`. Tailscale
  then prints a link: open it in your browser and log in to your Tailscale account to add the
  computer;
- it installs the page's and the server's packages, which takes a few minutes;
- it builds the page and starts the server.

If Tailscale prints a link asking you to allow Funnel or HTTPS, open it, approve, and wait for the
script to carry on. When it's ready, it prints:

```text
This computer's address, for the page's list of computers: https://shasheet-<name>.<tailnet>.ts.net
Serving until Ctrl+C.
```

Your computer is public only while this runs. Ctrl+C stops the server and makes the computer
private again.

## 8. Check that it works

- On your phone, with Wi-Fi off, open the address the script printed. The upload page should
  appear.
- Upload a short PDF score. It should be read within a minute or two and open in the player. The
  first one takes a little longer while Audiveris sets itself up.

## 9. Send Kemal your address

Send them the address the script printed. Once they have added it, the page at
[https://kccaterworld.github.io/shasheetreader/](https://kccaterworld.github.io/shasheetreader/)
uses your computer whenever the computers before it on the list are off.

## Each time you host

Open Ubuntu and run:

```bash
cd ~/shasheetreader
git pull
deploy/self-host.sh
```

`git pull` keeps your server in step with the page, which changes whenever Kemal publishes a new
version. While the script runs:

- keep the Ubuntu window open, and the computer awake and online. In Windows, set Settings > System > Power to never sleep while plugged in;
- uploads come in through your internet connection, and the reading uses your computer's processor and memory. A long score can take a while, and uploads are limited to 500 MB;
- if another computer on the list is on too, that's fine: the page uses the first one on the list that answers.

Press Ctrl+C when you're done.

## If something goes wrong

- **"Tailscale is installed but not running":** WSL needs systemd turned on. The script prints the two lines to add and what to run.
- **"Something already listens on port 8000":** an earlier run is still going, maybe in another window. Close it, or run `deploy/self-host.sh 8001`.
- **You've forgotten your Linux password:** in Windows PowerShell, run `wsl -u root passwd <your Linux user name>`.
- **Anything else:** send Kemal the last lines the script printed.

## For Kemal: the page and its list of computers

### Adding or removing a computer

- **Before you send someone the `.env`:** it holds the Supabase secret key, which gives full access to the shared links' table and storage, and the Brevo and Discord reporting keys. Send it
  privately, only to people you trust. If someone stops hosting, change those keys and send the
  new `.env` to the others.
- **To add a computer:** in the repository's Settings > Secrets and variables > Actions >
  Variables, edit `SERVERS` and add its address where it belongs in the order, one per line
  (commas work too). The page tries them from the top:

  ```text
  https://shasheet-pc.<your tailnet>.ts.net
  https://shasheet-laptop.<your tailnet>.ts.net
  https://shasheet-<name>.<their tailnet>.ts.net
  ```

  Then rebuild the page: Actions > CI > Run workflow, on `main`. The list is built into the page,
  so a change takes effect only after this.
- **To remove a computer:** delete its line and run the workflow again.

### Setting up the page, once

1. In the repository's Settings > Pages > Build and deployment, set Source to **GitHub Actions**.
2. Create the repository variable `SERVERS`, as above.
3. Push to `main`, or run the workflow by hand. Once the tests pass, the `pages` job builds the
   page with those addresses and publishes it. Without `SERVERS`, the job is skipped.

### How it works

- **One fixed address for the page.** When the page opens, it asks every computer on the list at
  once whether it's on (`/api/health`, 5 seconds each) and uses the first in the list that
  answers. Everything after that, uploads, the player, downloads, shared links, goes to that
  computer.
- **When none is on,** the page says the score reader is off right now. It checks again every 30
  seconds and has a Try again button. A shared link opened then waits on that page and opens as
  soon as a computer is back.
- **The page picks a computer once, when it opens.** If that computer goes off while someone is
  using it, their requests fail until they reload. A score being read, or open in the player,
  lives in that computer's memory, so it's lost anyway, just as on a restart. Shared links
  survive because Supabase holds them, which is why every computer needs the same `.env`.
- **Only the Pages site may use the server from another site.** The server answers pages from
  other sites only if they're listed in `ALLOWED_ORIGINS`. `deploy/self-host.sh` sets it to
  `https://<owner>.github.io` from the repository's GitHub address, unless the environment or
  `.env` sets it. Downloads carry their file names, because a browser ignores a page's own name
  for a file from another site.
- **The page itself comes from GitHub,** including the 3.5 MB Verovio engraver, so a computer's
  connection carries only scores. On the go that's the laptop's connection, so a phone hotspot
  will be slow for score videos.

To try a Pages build on one machine, build it with `VITE_SERVERS` set and allow the site that
serves it:

```bash
(cd frontend && VITE_SERVERS=http://127.0.0.1:8001 \
  npx vite build --outDir /tmp/pages/shasheetreader --emptyOutDir)
(cd /tmp/pages && python3 -m http.server 8090) &
ALLOWED_ORIGINS=http://127.0.0.1:8090 uv run shasheetreader-web --port 8001
# then open http://127.0.0.1:8090/shasheetreader/
```

### Things to know

- **Funnel's limits:**
  - only ports 443, 8443 and 10000;
  - only `ts.net` names (the Pages site can still have a custom domain);
  - a bandwidth cap that Tailscale doesn't publish.
- **Visitor addresses:** checked on 2026-12-26. Funnel replaces `X-Forwarded-For` with the
  visitor's own public address, and a forged header is replaced too. So the per-address limits
  work, with `FORWARDED_HOPS=1`, which `deploy/self-host.sh` sets.
- **Strangers' PDFs run on the host's computer.** `deploy/self-host.sh` limits uploads to 500 MB;
  set `MAX_UPLOAD_MB` to change it. The server's own default is no limit.
- **The computers' addresses are public.** They're built into the page, which anyone can read.
  Only the Funnel is reachable, and only while the script runs.
- **Score videos need no ffmpeg.** The video reader decodes with PyAV, which brings its own.
- **Tailscale Services** (generally available since February 2026) give one name served by
  several machines, switching to whichever is up. It isn't confirmed that Funnel can make a
  Service public, so this doesn't rely on it.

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

- [Install WSL](https://learn.microsoft.com/en-us/windows/wsl/install)
- [Installing uv](https://docs.astral.sh/uv/getting-started/installation/)
- [Node.js from NodeSource](https://github.com/nodesource/distributions)
- [Tailscale Funnel](https://tailscale.com/kb/1223/tailscale-funnel)
- [tailscale funnel command](https://tailscale.com/docs/reference/tailscale-cli/funnel)
- [Funnel limits and ports (SSD Nodes)](https://www.ssdnodes.com/learn/tailscale-funnel-limits-and-ports)
- [Tailscale Services](https://tailscale.com/docs/features/tailscale-services) and
  [their general availability](https://tailscale.com/blog/services-ga)
- [GitHub Pages limits](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits)
- [Publishing Pages with a custom GitHub Actions workflow](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)
