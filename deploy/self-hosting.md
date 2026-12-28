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

This is your own account. Kemal's computers aren't in it, and yours won't be in theirs.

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

After the first setup, you can use the interactive control console instead:

```bash
deploy/self-host-console.sh
```

It runs the same `self-host.sh` in the background and lets you control it from the original
terminal:

```text
start    start the server and Funnel
stop     close Funnel and stop the server
pause    close Funnel but leave the server running locally
restart  stop and start everything again
status   show whether the server and Funnel are running
logs     print a command for watching output in another terminal
quit     stop everything and leave the console
```

`pause` makes the computer private while leaving the server warm for a quick `start`. The first
time setup still needs `deploy/self-host.sh` in a terminal because it may ask questions and for
your Linux password.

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
deploy/self-host-console.sh
```

`git pull` keeps your server in step with the page, which changes whenever Kemal publishes a new
version. At the `shasheetreader>` prompt, type `start` to begin hosting. While it runs:

- keep the Ubuntu window open, and the computer awake and online. In Windows, set Settings > System > Power to never sleep while plugged in;
- uploads come in through your internet connection, and the reading uses your computer's processor and memory. A long score can take a while, and uploads are limited to 500 MB;
- if another computer on the list is on too, that's fine: the page uses the first one on the list that answers.

Type `stop` when you're done, or `quit` to stop everything and leave the console. Ctrl+C also
stops everything.

The server's messages are also kept in `logs/server.log` in the `shasheetreader` folder, so you
can look back after closing the window. Older ones are in `server.log.1` to `server.log.5`, and
the oldest are deleted as new ones come. These files hold links to people's scores: don't
post them anywhere public. To keep no log file, add a line `LOG_FILE=` to `.env`.

To watch output in another terminal, type `logs` in the control console and run the suggested
`tail -F` command. The console output is in `logs/self-host-console.log`; the server's application
log remains in `logs/server.log`.

## If something goes wrong

- **"Tailscale is installed but not running":** WSL needs systemd turned on. The script prints the two lines to add and what to run.
- **"Something already listens on port 8000":** an earlier run is still going, maybe in another window. Close it, or run `deploy/self-host.sh 8001`.
- **You've forgotten your Linux password:** in Windows PowerShell, run `wsl -u root passwd <your Linux user name>`.
- **Lots of 404s for files like `/.env` or `/wp-config.php`:** these are bots that try every
  new site on the internet for leaked passwords. The server answers only with the page and
  its API, so they find nothing. You can ignore them.
- **Anything else:** send Kemal the last lines the script printed, or the lines in
  `logs/server.log` from around the time it went wrong.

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
- **The README's status badge** says whether any computer is on ("online (1 of 3)", or
  "offline"). The library's Supabase function asks each computer for `/api/health`, at most once
  a minute, and shields.io draws the answer; the addresses never appear in the README. In
  Supabase, Edge Functions > Secrets, add `LIBRARY_SERVERS` with the same addresses as `SERVERS`,
  separated by spaces or commas, and change it whenever you change `SERVERS`. Until it is set,
  the badge says "not set up". The badge can lag a few minutes behind: shields.io keeps each
  answer for five.

### Setting up the page, once

1. In the repository's Settings > Pages > Build and deployment, set Source to **GitHub Actions**.
2. Create the repository variable `SERVERS`, as above.
3. Push to `main`, or run the workflow by hand. Once the tests pass, the `pages` job builds the
   page with those addresses and publishes it. Without `SERVERS`, the job is skipped.

### The "Ask for it to be switched on" button, once

When no computer is on, the page can offer a button that sends you a Discord message asking you to
switch one on. The page is public, so it can't hold the Discord webhook: anyone could read it there
and post anything to your channel. The webhook stays in the Supabase project instead, and the page
calls a function there that sends a fixed message, at most one every 15 minutes however often
it's pressed. Until this is set up, the page shows no button.

1. In the Supabase dashboard, open the SQL editor and put the webhook in the Vault. It can be the
   reporting one from `.env`, or one for a channel of its own:

   ```sql
   select vault.create_secret('https://discord.com/api/webhooks/...', 'switch_on_webhook');
   ```

2. Optional, so that Discord notifies you whatever the channel's notification settings are: turn
   on Developer Mode (Discord Settings > Advanced), right-click your name, Copy User ID, and run:

   ```sql
   select vault.create_secret('<your user id>', 'switch_on_discord_user');
   ```

3. Paste [`switch-on.sql`](switch-on.sql) into the SQL editor and run it.
4. In Project Settings > API Keys, copy the **publishable** key (`sb_publishable_...`), never the
   secret one. Then add two repository variables, as for `SERVERS`: `SUPABASE_URL`, the same
   address as in `.env`, and `SUPABASE_PUBLISHABLE_KEY`.
5. Run the workflow, and the button appears on the page when no computer is on.

The publishable key is public by design. With it, the page can call this one function and nothing
else: the shared links' table and storage have row-level security with no policies, so the key
can't reach them. To change the webhook later, edit `switch_on_webhook` in Project Settings >
Vault. A Supabase project on the free plan pauses after a week without use; then the button says
the request didn't go through.

### Error reports while no computer is on, once

When no computer is on, scores opened in the browser can still send error reports, as a computer
would: a crash, a score in which nothing is sung, a reading that had to guess which parts are sung,
and the Report a problem button. The page can't hold the Brevo or Discord keys, so it sends each
report to a function in the Supabase project (an Edge Function), which holds them and sends the
same email and Discord ping a computer sends. Until this is set up, the page sends nothing and
says so.

It needs the two repository variables from the button above (`SUPABASE_URL` and
`SUPABASE_PUBLISHABLE_KEY`). Then, in the Supabase dashboard:

1. Open the SQL editor, paste [`send-report.sql`](send-report.sql), and run it. It sets the
   limits below.
2. Open Edge Functions, and deploy a new function with the editor. Name it `send-report`
   exactly, replace the example code with the whole of
   [`send-report/index.ts`](send-report/index.ts), and deploy it.
3. In the function's settings, turn off **Verify JWT** (JWT verification) and save. The page
   calls it with the publishable key, which isn't a JWT; the function checks the key itself.
4. In Edge Functions > Secrets, add five secrets with the same names and values as in `.env`:
   `BREVO_API_KEY`, `REPORT_EMAIL_TO`, `REPORT_EMAIL_FROM`, `REPORT_EMAIL_FROM_NAME` and
   `DISCORD_WEBHOOK_URL`.

Nothing on GitHub changes: the page already knows where to send. To see whether reports go
through, open the function's Logs in the dashboard; a failure to email or ping is logged there.

Anyone can call the function, since the page is public, so it trusts nothing it's sent:

- **Limits** (`send-report.sql`): the same failure once a day, at most 20 reports an hour in all,
  and at most 5 an hour from one visitor, counted by a hash of their address. A user's own report
  is never taken for a duplicate.
- **Only scores:** it takes the report's own fields, each up to a set size, and only files named
  as the page names them (`score.musicxml`, `edited.musicxml`, or the file being opened) that look
  like MusicXML or MIDI, up to 6 MB zipped. It builds the email's zip itself.
- **The same email:** the subject, `report.json` and `summary.txt` are what a computer sends, so
  the diagnostics CLI reads both alike. `report.json` says `"reader": "browser"`, and the
  Discord ping ends "from the page, with no computer on". `samples.json` and the tests on both
  sides keep the function's summary and signature the same as `reporting/report.py`'s.

If you change a Brevo or Discord key, change it in the function's secrets too.

### The chorus library, once

The page can keep every score read on it in a library in the Supabase project. It keeps the
score as read, in MusicXML, never the PDF, video or file that was uploaded. The library is listed
under the upload box, and anyone using the page can open a score from it again, with or without a
computer on. It's read again as a MusicXML file, so its tracks are made fresh each time.
Corrections saved in the editor replace the kept score once you accept them. The same function also opens shared
links while no computer is on. Until this is set up, the page shows no library.

It needs the two repository variables from the button above (`SUPABASE_URL` and
`SUPABASE_PUBLISHABLE_KEY`), and the shared links' table from `supabase.sql`. Then, in the
Supabase dashboard:

1. Open the SQL editor, paste [`library.sql`](library.sql), and run it.
2. Open Edge Functions, and deploy a new function with the editor. Name it `library` exactly,
   replace the example code with the whole of [`library/index.ts`](library/index.ts), and deploy
   it.
3. In the function's settings, turn off **Verify JWT** and save, as for `send-report`.
4. Recommended: in Edge Functions > Secrets, add `LIBRARY_CODE`, a code for the chorus. The
   library then opens only for people who type the code, once on each device; capitals and extra
   spaces don't matter. Pick a few words rather than one, since anyone can try codes. Without a
   code, anyone who finds the page can open the library's scores, add to it, and send changes
   for you to accept.
5. Add the secret `LIBRARY_ADMIN_CODE`, a code only you know. Signed in with it, you change
   scores and tags straight away, and accept or reject what others send; everyone else's
   corrections, renames, removals and tag changes wait for you. Make it long:
   anyone can try codes.
6. Optional: to hear of new scores and of what waits for you, the function uses the secrets
   already set for `send-report`. With `DISCORD_WEBHOOK_URL`, it pings Discord for each new
   score, each change sent and each request to remove a tag. With `BREVO_API_KEY` and `REPORT_EMAIL_TO`, it also emails you each new score
   (to send those elsewhere, add `LIBRARY_EMAIL_TO`). To be mentioned in the Discord pings, add
   `DISCORD_USER_ID`, your Discord user ID (Discord > Settings > Advanced > Developer Mode on,
   then right-click your name > Copy User ID).
7. If `.env` sets `SHARE_DAYS`, add it as a secret too, so a link expires at the same time
   whichever way it's opened.

Nothing on GitHub changes. To change a code later, change the secret; everyone types the new
one once.

**After an update to the library,** run `library.sql` again first, then paste the new
`library/index.ts` into the function and deploy it. The SQL is safe to run again and keeps every
score. In that order, because a new function may read columns the old table doesn't have.

How the library behaves:

- **One copy of each score.** A score read again is found by its digest (the SHA-256 of the
  MusicXML as first read), even after corrections. If the library has that score corrected, the
  new reading isn't kept, and the player offers to open the corrected one instead.
- **The list** is a table: title, composer, arranger, when it last changed, voicing, reading and tags.
  Click a column's name to sort by it, and again to turn it round. The search box looks in
  titles, composers, arrangers, file names and tags. **Tags** opens a menu of every tag: **+**
  shows only scores with it, **−** hides them. Voicing is the tags that name one (SATB, SSA,
  TTBB, SATB divisi, Solo, Unison, 3-part and the like), so it's set by tagging.
- **Reading** is each score's grade for how well it was likely read (Digital, Good, Fair,
  Poor; see the README's Reading grades). The page sends it with each score it keeps. Hover over
  a grade to see why it got it. Scores kept before grades existed show none until read again;
  the owner can rate them with a `PATCH ?id=<id>` of `{"quality": {"grade": "fair", "note":
  "..."}}`. Rerun `deploy/library.sql` before deploying the function that keeps grades.
- **Composer and arranger** come from a MusicXML file's own credits when it's added. Scans and
  videos start blank, since what the reader makes of a printed credit isn't reliable. Change
  them with **Edit details** in a score's ⋮ menu.
- **Changes wait for the owner.** Corrections saved in the editor, new details (title, composer,
  arranger), or removing a score (saying why), from anyone not signed in as the owner, are kept aside: everyone keeps
  getting the score as it was. Each pings Discord with a change number, and waits at the top of
  the library, under **Waiting for you**, seen only by the owner: **Look** opens corrections in
  the player, **Accept** makes the change, **Reject** drops it. One person saving corrections to
  a score again and again is one change, the newest; so are their new details. Limits: 200 changes
  waiting in all, 30 sent an hour (the secret `LIBRARY_CHANGES_PER_HOUR` changes it), and 10
  from each visitor.
- **Corrections:** the last one accepted wins.
- **Only MusicXML,** gzipped, up to 6 MB compressed and 64 MB unpacked.
- **Limits:** 2,000 scores in all, and 60 new ones an hour. Add the secrets `LIBRARY_MAX_SCORES`
  and `LIBRARY_ADDS_PER_HOUR` to change them. A score takes tens to hundreds of KB, so 2,000 fit
  in the free plan's 1 GB of storage.
- **Removing** a score, once the owner does it or accepts it, removes it for everyone, with no
  undo.
- **Without the code,** a visitor sees the box asking for it, and scores they read aren't kept.
- **Tags** sort the library. Visitors can request an existing or new tag under **Ask for
  tags** in a score's ⋮ menu, saying why (several tags can be asked for at once, between commas);
  the reason is required. The request waits at the top of the library, seen only by the owner,
  who adds or keeps the tag. Tag removal works the same way. Both requests ping Discord if it is
  set up, and a failed ping does not lose the request. Limits: 30 requests an hour in all (the
  secret `LIBRARY_REQUESTS_PER_HOUR` changes it), and 5 from each visitor. Removing a score removes
  its requests.
- **Signing in as the owner:** choose **Owner sign-in** under the library and type
  `LIBRARY_ADMIN_CODE`, or type it in the owner's code box where tags are asked for: those tags
  go on at once, without asking. The code is kept for that tab only: a new tab, or the same one
  after the browser closes, asks for it again. The owner edits a score's tags freely, and the
  owner's code also opens the library without the chorus code.
- **New scores** are announced by Discord and email (step 6) with their title and file name,
  only the first time a score is read; one read again is found, not added. Scores added while
  signed in as the owner aren't announced. A failed ping or email doesn't lose the score.

### Answering from Discord (optional)

With a Discord app of your own, the pings for changes and tag requests come with **Accept** and
**Reject** buttons, and a `/library` command answers and changes the library from Discord. Only
your Discord account (`DISCORD_USER_ID`) is obeyed; anyone else gets "Only the library's owner
can do that." Set up the chorus library first, with `DISCORD_USER_ID`.

1. Open the [Discord Developer Portal](https://discord.com/developers/applications), choose
   **New Application**, and name it (say, Chorus library).
2. On **General Information**, copy the **Public Key**. In Supabase, Edge Functions > Secrets, add
   it as `DISCORD_PUBLIC_KEY`.
3. On **Bot**, choose **Reset Token**, copy the token, and add it as the secret
   `DISCORD_BOT_TOKEN`. Keep it secret: it's the bot's password. Turn off **Public Bot**, so only
   you can add it to a server. It needs no privileged intents.
4. On **Installation**, tick **Guild Install** only (not User Install: the bot posts in your
   server's channel, and the command is a server one). Under **Default Install Settings**, give
   Guild Install the scopes `applications.commands` and `bot`, and the permissions **View
   Channels** and **Send Messages**. Open the **Install Link**, and add the bot to your server.
5. In Discord, turn on Developer Mode (Settings > Advanced), right-click the channel the pings
   should go to, choose **Copy Channel ID**, and add it as the secret `DISCORD_CHANNEL_ID`. If the
   channel is private, let the bot see it.
6. Deploy the newest `library/index.ts` (run `library.sql` again first, as after any update).
7. Back on **General Information**, set **Interactions Endpoint URL** to your project's
   `https://<project>.supabase.co/functions/v1/library` and save. Discord checks it straight away.
8. Set it up once. From the repository folder, with `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY` and
   `LIBRARY_ADMIN_CODE` in `.env`:

   ```bash
   uv run python - setup <<'EOF'
   import sys, urllib.error, urllib.parse, urllib.request
   from dotenv import dotenv_values
   env = dotenv_values(".env")
   url = env["SUPABASE_URL"].strip().rstrip("/") + "/functions/v1/library?discord=" + sys.argv[1]
   headers = {"apikey": env["SUPABASE_PUBLISHABLE_KEY"].strip(), "User-Agent": "shasheetreader",
              "x-library-admin": urllib.parse.quote(env["LIBRARY_ADMIN_CODE"].strip())}
   try:
       print(urllib.request.urlopen(urllib.request.Request(url, method="POST", headers=headers)).read().decode())
   except urllib.error.HTTPError as e:
       print(e.code, e.read().decode())
   EOF
   ```

   It answers `{"registered":["library"],"application":"…","connected":true}`: Discord knows the
   command, and the bot connected once, as Discord asks of a bot before it may post. Run it again
   after an update that changes the commands.

If Discord says the interactions endpoint URL "could not be verified", run the same with `check`
in place of `setup`. It says which Discord secrets are set (never their values) and whether the
function can check Discord's signatures; `DISCORD_PUBLIC_KEY` is the app's **Public Key**, not
its Application ID or the bot's token. Secrets take effect on the function's next request, with
no redeploy; then save the URL in Discord again.

From then on the bot sends the library's pings, with their buttons; without it, the webhook
sends them, without buttons. Error reports still go through the webhook. The command, which only
server admins see, has these parts; replies are seen only by you:

| Command | Does |
| --- | --- |
| `/library pending` | Lists what waits: changes (`c12`) and tags asked to be removed (`t7`) |
| `/library accept item` / `reject item` | Answers one; pick it from the list as you type |
| `/library find words` | Scores with those words in their title or tags |
| `/library list [tag]` | Every score, A to Z, or those with a tag |
| `/library recent` | The scores added last |
| `/library tags` | Every tag, and how many scores have it |
| `/library stats` | Scores, sources, corrections, tags, what waits, storage, shared links |
| `/library rename score title` | Renames a score, straight away |
| `/library tag score [add] [remove]` | Adds or removes a tag, straight away |
| `/library remove score` | Removes a score, once you confirm |

Scores and tags are suggested as you type. A button pressed or a command sent twice finds the
change dealt with already, and says so.

### How it works

- **One fixed address for the page.** When the page opens, it asks every computer on the list at
  once whether it's on (`/api/health`, 5 seconds each) and uses the first in the list that
  answers. Everything after that, uploads, the player, downloads, shared links, goes to that
  computer.
- **When none is on,** MusicXML and MIDI files still open, read in the browser (see [When no
  computer is on](#when-no-computer-is-on)); PDFs and videos wait. The page checks again every 30
  seconds and has a Check again button. A shared link opened then waits on a page saying the
  score reader is off, and opens as soon as a computer is back. Both can ask you to switch a
  computer on (see the button above).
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

The page still opens MusicXML and MIDI files: it reads them in the browser, with the server's own
Python running under Pyodide (Python compiled for browsers). Reading scans and making shared
links need a computer.

| Feature | Without a computer |
| --- | --- |
| Opening MusicXML, .mxl and MIDI files | Yes, read in the browser |
| Player, practice, pitch check, editor | Yes |
| Saving corrections | Yes, read again in the browser |
| Downloads (MIDI, zip, MusicXML) | Yes, made in the browser: the same files a computer makes |
| Reading PDFs and videos | No: Audiveris is a Java program with no browser version |
| The chorus library | Yes, once [set up](#the-chorus-library-once): listed, opened and read in the browser, scans read earlier included |
| Opening shared links | Yes, once the [library](#the-chorus-library-once) is set up: its function hands the page the score |
| Making shared links | No: a computer makes them, with the project's secret key |
| Problem reports | Yes, once [set up](#error-reports-while-no-computer-is-on-once): a Supabase function holds the keys and sends them |
| Asking for a computer to be switched on | Yes, once [set up](#the-ask-for-it-to-be-switched-on-button-once): Supabase sends the Discord message |

- **On the page:** the upload page says the score reader is off, offers MusicXML and MIDI, and
  keeps looking for a computer. Once one answers, new files go to it; a score already open in the
  browser stays there. A score opened in the browser says so in the player, without the Share
  button.
- **Nothing is uploaded,** except the score as read, to the chorus library if it's set up, and an
  error report if something goes wrong. In that case the score goes with the report, and the page
  says so, as it does with a computer. The file itself stays in the browser tab. A reload
  finds it again, from the tab's session storage, if it fits there (a few MB), and sends no report
  again.
- **What loads:** Pyodide, and the two packages the score code needs besides the standard library
  (`mido` and `packaging`, the very wheels `uv.lock` pins, checked against its SHA-256). They're
  served from the Pages site itself, under `pyodide-<version>/`, so the page still asks nothing of
  anyone else. Only the Pages build carries them (`frontend/python-in-browser.ts`), and they load
  only when someone opens a file with no computer on: about 6.5 MB, once, then from the browser's
  cache.
- **The same code:** a worker (`frontend/src/lib/local.worker.ts`) runs
  `src/shasheetreader/web/browser.py`, which does what the server does for these files through
  the same module (`web/scores.py`). `tests/test_browser.py` checks that both give the same player
  and byte-identical downloads, and that the browser's code imports nothing the browser lacks.
- **Speed:** about half as fast as on a computer. The first file takes about 3 seconds once the
  6.5 MB have arrived, most of it starting Pyodide. After that, a chorale opens in a tenth of a
  second and a 9-voice, 120-bar score in about 3 seconds; a whole book such as Carmina Burana (1,500 bars, 21 voices)
  takes about 3 minutes.

Later, MusicXML and MIDI files could open in the browser even with a computer on, leaving the
computers only scans.

## Sources

- [Pyodide](https://pyodide.org/)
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
