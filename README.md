# shasheetreader

[![Server status](https://img.shields.io/endpoint?url=https%3A%2F%2Fovmgtjdxlorurfviyoec.supabase.co%2Ffunctions%2Fv1%2Flibrary%3Fstatus)](https://kccaterworld.github.io/shasheetreader/)

Turns choral sheet-music PDFs into per-voice rehearsal tracks (isolated and part-predominant
MIDI, plus in-browser playback). See [the spec](choral_pdf_to_midi_agent_spec.md) for the full
design and [eval/README.md](eval/README.md) for the OMR evaluation setup.

To run:

```bash
uv run shasheetreader score.pdf --out out/          # PDF -> one MIDI pair per voice + a zip
uv run shasheetreader score.pdf --out out/ --written --tempo 84
uv run shasheetreader score.mp4 --out out/          # a video showing the score page by page
uv run shasheetreader score.musicxml --out out/     # skip OMR
uv run shasheetreader-web                           # the web API on http://127.0.0.1:8000
uv run shasheetreader-library scores/ --tag Spring  # add a file or folder to the chorus library
```

**Status:** Milestones 1-3 done: OMR (Audiveris, with post-processing repairs), error reporting
and diagnostics, and the musical core that turns recognized MusicXML into named rehearsal MIDI.
Milestone 4 (web app) is built: the FastAPI backend, the player frontend (four looks), the
Docker image for the Hugging Face Space and the CI/deploy workflow; the Space itself is not set
up yet (see [Deployment](#deployment)).

## Accuracy

Mean exact onset+pitch F1 against ground truth (goal: at least 0.85). Details and history are in
[eval/RESULTS.md](eval/RESULTS.md).

| corpus | pieces | F1 |
| --- | --- | --- |
| Mutopia dev (LilyPond engravings) | 21 | 0.890 |
| Mutopia held-out test | 13 | 0.855 |
| Synthetic (Verovio-engraved Bach chorales) | 9 | 0.987 |
| Mutopia dev, degraded to scan quality | 21 | 0.803 |
| Mutopia test, degraded to scan quality | 13 | 0.621 |

The downloadable MIDI files score the same as the recognized notes they come from (dev 0.908,
test 0.847, from `eval/e2e_midi.py`), so the musical core — normalization, classification, voice
separation, export — adds no measurable error of its own. Accuracy is limited by OMR.

## Performance

> **Keep this table current.** After every evaluation run that changes OMR settings, the
> post-processing, or the machine, add a row with
> `uv run --group eval python eval/perf_summary.py eval/runs/<run-id> [...]`, newest first.
> Old rows stay, so the history shows what each change cost.

The time is Audiveris wall-clock time per PDF, divided by its page count, with one engine process
at a time. Memory is the peak resident size of the Audiveris process. Post-processing is our
repair step on Audiveris's output.

| date | runs | Audiveris settings | pieces / pages | s/page (overall) | s/page (range) | 1-page PDF, median s | peak MB (median / max) | post-process, median s |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-12-28 | dev-scan-medium150-auto2 (the 23 Mutopia dev pieces as 150 DPI scans, staff lines about 8 pixels apart; the reader enlarges each page to 20 pixels between lines before reading, and that time is included) | pdfResolution=400 | 23 / 43 | 35.2 | 23.7–41.2 | 30.3 | 1151 / 1458 | 0.20 |
| 2026-12-26 | video-i4-sr2-dev, video-i4-marked-sr2-dev (the 23 Mutopia dev pieces as 720p score videos, plain and watermarked; pages enlarged by the trained enlarger around the staves, which is not timed here; the first run shared the machine with another engine run) | pdfResolution=400 | 46 / 86 | 29.5 | 14.3–50.1 | 39.9 | 1034 / 1517 | 0.16 |
| 2026-12-24 | real-3 (18 more choir PDFs of 4 to 129 pages, long ones in batches; three engine runs at a time, so times are high; Carmina Burana was killed for memory in one batch and its last 36 pages read again, time included, peak not recorded) | pdfResolution=400 | 18 / 587 | 69.8 | 20.5–129.2 | – | 1152 / 1737 | 1.43 |
| 2026-12-23 | real-straighten (4 photographed or scanned choir PDFs; bent and slanted pages straightened first, and that time is included; can-you-feel ran beside other jobs, so its time and memory are high) | pdfResolution=400 | 4 / 29 | 46.5 | 29.1–85.3 | – | 1446 / 2240 | 1.02 |
| 2026-12-23 | real-hugepages-fit (the 5 screenshot PDFs that were too large; oversized pages shrunk to fit 20 MP) | pdfResolution=400 | 5 / 47 | 32.0 | 26.5–42.1 | – | 1560 / 2075 | 0.58 |
| 2026-12-23 | real-hugepages (same PDFs; resolution lowered for the whole book; 1 still failed) | pdfResolution lowered per book to fit 20 MP | 5 / 47 | 29.4 | 22.9–34.2 | – | 1557 / 1970 | 0.56 |
| 2026-11-15 | real-long-batched (61 pages in 4 batches; peak is the last batch only) | pdfResolution=400; heap 1.5 GB; batches of ≤20 pages | 1 / 61 | 17.8 | 17.8–17.8 | – | 1260 / 1260 | – |
| 2026-11-15 | real-1 (the choir's own PDFs; 6 failed early, about 20 s/page over the rest) | pdfResolution=400 | 20 / 310 | 17.7 | 2.5–69.8 | – | 1502 / 2507 | 0.99 |
| 2026-10-18 | test-scan-medium400 (scans at 400 DPI) | pdfResolution=400 | 14 / 24 | 30.7 | 25.8–42.0 | 30.0 | 1276 / 1866 | 0.11 |
| 2026-10-18 | test-scan-medium (scans at 300 DPI) | pdfResolution=400 | 14 / 24 | 32.9 | 28.7–45.9 | 33.0 | 1364 / 1625 | 0.12 |
| 2026-10-18 | dev-scan-medium (degraded scans) | pdfResolution=400 | 23 / 43 | 31.0 | 25.6–42.8 | 35.1 | 1379 / 1675 | 0.13 |
| 2026-10-17 | test-backend (run via the pipeline's OMR backend) | pdfResolution=400 | 14 / 24 | 25.5 | 21.6–38.2 | 25.8 | 1122 / 1715 | 0.12 |
| 2026-10-17 | dev-dpi400, test-dpi400 | pdfResolution=400 | 37 / 67 | 26.0 | 20.9–35.4 | 26.7 | 1164 / 1770 | 0.10 |
| 2026-10-17 | mutopia-2 | defaults (300 DPI) | 38 / 87 | 14.7 | 11.3–24.1 | 18.1 | 1055 / 1716 | 0.08 |

Machine for these rows: Intel i7-10700K (16 threads), WSL2 with about 7.7 GB of RAM, and each
engine run capped at 2 GB. The free Hugging Face Space (2 vCPU) will be slower; add its numbers
once deployed.

400 DPI is the current setting. It costs about 75% more time per page than 300 DPI, but it is
needed for accuracy: dev F1 rose from 0.48 to 0.56 before any repairs.

Scans are different: a PDF of page images gives the engine only the pixels it already has, and
that resolution is the single biggest factor in how well a scan reads. Scanning at 400 DPI scored
0.704 on the held-out split against 0.621 at 300 DPI, and enlarging a 300 DPI scan afterwards does
not recover it (0.596). **Advise users to scan at 400 DPI or more.** See
[eval/RESULTS.md](eval/RESULTS.md) for the full ablation.

## Development

```bash
uv sync --group eval        # Python 3.12 via uv
uv run pytest               # unit tests
uv run ruff check && uv run ruff format --check
```

Audiveris and its OCR languages go in `tools/` and `~/.config/AudiverisLtd/` (see
[eval/README.md](eval/README.md)).

### Web server

`shasheetreader-web` serves the API under `/api` (interactive docs at `/api/docs`) and, when
`SHASHEETREADER_STATIC` points at a built frontend, the site at `/`. It must run as **one
process**: the job queue lives in memory. One worker reads one scan (PDF or video) at a time;
Audiveris's per-page log lines drive the progress bar. A second worker takes scores that need no
engine (MusicXML, MIDI, shared links), which take seconds, so they never wait behind a scan.
Nothing is kept: a job's folder (PDF, engine output, MIDI) is deleted when its page stops asking
about it, and leftovers are cleared at start. Only a [shared link](#shared-links) keeps a score,
and the [chorus library](#the-chorus-library), which the page keeps itself.

FastAPI, uvicorn and python-multipart (for uploads) are the only dependencies the server adds.

| endpoint | what it does |
| --- | --- |
| `POST /api/jobs` | upload a PDF (form field `file`); refused at once if it is not a readable PDF |
| `GET /api/jobs/{id}` | state, stage, queue position, pages read, error, report notice |
| `GET /api/jobs/{id}/player` | the player's data: voices, measures, performed order, notes, warnings |
| `GET /api/jobs/{id}/score.musicxml` | the recognized score (as corrected, once saved), for Verovio |
| `PUT /api/jobs/{id}/score.musicxml` | keep a score corrected in the editor: read again, and returns the new player data |
| `GET /api/jobs/{id}/midi/{voice}/{isolated\|predominant}` | one file, written on request |
| `GET /api/jobs/{id}/all.zip` | every file |
| `POST /api/jobs/{id}/report` | Report error: `{note, measure, voice}`, sent with the PDF |
| `POST /api/jobs/{id}/close`, `DELETE /api/jobs/{id}` | the page is leaving / delete now |
| `POST /api/jobs/{id}/share` | a shared link to the score: `{id, token, days}` |
| `POST /api/shared/{link}` | open a shared link: a new job, read from its MusicXML |
| `DELETE /api/shared/{link}` | take a link down: `{token}` |

Downloads follow the player: `order=performed|written`, `tempo=<BPM>`, and the mixer as
`featured=<voice index>&vol=1,0.55,…&pan=0,-0.5,…` (one value per voice; volume 1 is the featured
level, pan -1 to 1). A voice's practice file trades places with the featured voice, and every
other voice keeps the level the user set. Each voice has its own MIDI channel.

| variable | default | meaning |
| --- | --- | --- |
| `HOST` / `PORT` | `127.0.0.1` / `8000` | where to listen |
| `SHASHEETREADER_WORK` | `$TMPDIR/shasheetreader-jobs` | job folders; only folders the server marked are deleted |
| `SHASHEETREADER_STATIC` | – | built frontend to serve at `/` |
| `UPLOADS_PER_HOUR` | 20 | per client address |
| `MAX_UPLOAD_MB` | 0 | 0 means no limit (none chosen yet, spec §9.4) |
| `MAX_VIDEO_MINUTES` | 20 | longer score videos are refused at upload |
| `SESSION_MINUTES` | 60 | a finished job nobody has looked at for this long is deleted |
| `ABANDON_SECONDS` | 300 | a queued or running job nobody asks about is cancelled |
| `OMR_TIMEOUT_SECONDS` | 900 | per PDF, across its batches, at least |
| `OMR_SECONDS_PER_PAGE` | 120 | a long PDF's limit instead, per page, where that is longer (118 pages: about 4 hours) |
| `FORWARDED_HOPS` | 0 | trusted proxies; the client address is the Nth from the right of `X-Forwarded-For` |
| `ALLOWED_ORIGINS` | – | other sites whose pages may use the API, such as the GitHub Pages front (`https://owner.github.io`); comma-separated |
| `LOG_FILE` | – | also write the log here, each line with its time; rotated at 1 MB, keeping 5 older files. `deploy/self-host.sh` sets `logs/server.log` |
| `USER_REPORTS_PER_JOB` | 3 | Report error presses per score |
| `EDITS_PER_HOUR` | 120 | corrected scores saved from the editor, per client address |
| `AUDIVERIS_HEAP_MB` / `AUDIVERIS_BATCH_PAGES` | 1536 / 20 | engine memory and long-PDF batches |

A crash, an engine failure, or a reportable warning sends a report in the background with the
PDF; the job's status then carries the notice the user must see (spec §9.2). The notice appears
only when email reporting is configured, since otherwise the PDF goes nowhere.

### Frontend

`frontend/` is **Svelte 5 + Vite + TypeScript**, chosen for the player: Svelte compiles to small
plain-DOM code, which leaves the page's budget to Verovio (score engraving, a 9.5 MB WebAssembly
chunk loaded only when a player opens) and to the Web Audio scheduler. It has four looks, from the
mockups in `design/mockups/` (Nocturne first; Studio, Folio and Chorus), switched in place and
remembered in the browser; fonts are self-hosted, so the site makes no third-party requests.

```bash
cd frontend && npm install
npm run build        # -> frontend/dist; serve it with SHASHEETREADER_STATIC=frontend/dist
VITE_SERVERS="https://pc.example.ts.net, https://laptop.example.ts.net" npm run build
                     # a page that uses the first of these servers that is on (GitHub Pages)
npm run dev          # hot reload on :5173, /api proxied to shasheetreader-web on :8000
npm run check        # svelte-check + tsc
npm test             # unit tests: timeline, pitch check, score editor (Node's own test runner)
```

How the player works: Verovio engraves the recognized MusicXML, and each engraved note is matched
to the pipeline's voices by (measure, staff, onset within the measure, pitch), so voices are
coloured, dimmed and followed by what the pipeline decided, not by staff. A layer whose notes all
belong to one voice is coloured whole (stems, beams, rests); divisi chords are coloured note by
note. Playback schedules a soft synthesized piano ahead of the Web Audio clock, one channel per
voice with its own gain, pan and level meter; performed order is expanded measure by measure from
the server's plan, the same way the MIDI export does.

**Correcting the score.** "Edit score" fixes what recognition got wrong: notes up or down, sharps,
flats and naturals, note letters, lengths (whole to 16th, dotted), deleting notes or adding them
to a rest or a chord, and from any bar the key or time signature; part names too, which decide
who sings each part. `lib/edit.ts` edits the MusicXML itself as a DOM, with undo and redo, and
keeps the bar consistent as it goes: accidentals carry through the bar and keys as they would on
the page, a shorter note leaves rests, a longer one takes them, and tied notes move together.
A moved note is redrawn in place at once (Verovio's own edit); other changes draw the score
again from the MusicXML. Playback follows moved and deleted notes straight away. Saving sends
the whole score (`PUT score.musicxml`); the server reads it again in under a second for most
scores, and from then on every track, download, report and new shared link carries the
correction (an earlier link keeps the score it was made from). Keys: arrows move and step
through notes, A–G set the letter (Shift adds it to the chord), 3–7 the length, `.` a dot,
`+ - =` accidentals, Delete, Ctrl+Z.

### Deployment

The `Dockerfile` builds the Hugging Face Space (free Docker Space, spec §9.1): Ubuntu 24.04 with
its own Python 3.12, Audiveris 5.11 unpacked from its .deb (which bundles its Java runtime), the
eng/lat/deu Tesseract data, the built frontend, and `shasheetreader-web` on port 7860 as uid
1000. Downloads are pinned by SHA-256. The build ends by reading a two-page Mutopia score end to
end, so an image whose engine cannot read music fails to build. `.dockerignore` lets in only what
the Dockerfile copies.

`.github/workflows/ci.yml` runs ruff, pytest, svelte-check, the frontend tests and the build on
every push. On `main`, once they pass, it copies the Space's files (`deploy/space-tree.sh`: only
what the image needs, plus `deploy/space/README.md` as the Space card) into the Space repository
and pushes; the Space then builds the image. Setup, once:

1. Create a Docker Space on Hugging Face.
2. In GitHub, add the repository variable `HF_SPACE` (`owner/name`) and the secret `HF_TOKEN` (a
   token that can write to the Space). Without `HF_SPACE` the deploy job is skipped.
3. In the Space's settings, add the reporting secrets (`BREVO_API_KEY`, `REPORT_EMAIL_TO`,
   `REPORT_EMAIL_FROM`, `REPORT_EMAIL_FROM_NAME`, `DISCORD_WEBHOOK_URL`), the shared-link
   secrets if wanted (`SUPABASE_URL`, `SUPABASE_SECRET_KEY`; see [Shared links](#shared-links)),
   and any limit you want to change (see the table above). The sender must be one Brevo has
   verified.

Each deploy replaces the frontend's files, whose names carry a hash of their content. The server
lets browsers keep those for good but has them check `index.html` every time, and a page left
open across a deploy, which would ask for a lazily loaded file that is gone (Verovio, when its
player opens), loads itself again once to pick up the new version.

The image sets `FORWARDED_HOPS=1`, which is right if Hugging Face's proxy is the only one that
appends to `X-Forwarded-For`. Hugging Face does not document its proxy chain, so the server logs
how many addresses the header carried (a count only) the first time it sees each count: check the
Space's logs after the first upload, and if the count is above one for every visitor, raise
`FORWARDED_HOPS` to match the number of trusted proxies.

**From your own computers, with the page on GitHub Pages.** The same workflow publishes the
page alone to GitHub Pages when the repository variable `SERVERS` lists your computers'
addresses; the reading is then done by whichever of them is on, each one served through Tailscale
Funnel by `deploy/self-host.sh`. The page finds the first in the list that answers. When none
does, MusicXML and MIDI files still open: the server's own Python reads them in the browser,
under Pyodide (`web/browser.py`); only scans, and making shared links, wait for a computer. A
button can then ask you over Discord to switch one on (`deploy/switch-on.sql`), and error reports
still go out through a Supabase function that holds the email and Discord keys
(`deploy/send-report/`). Another function keeps the [chorus library](#the-chorus-library) and
opens shared links (`deploy/library/`). Setup and details:
[deploy/self-hosting.md](deploy/self-hosting.md).

### Error reporting

When recognition loses data or crashes, the server emails the developer a zip (PDF, MusicXML,
logs, `report.json`) via Brevo and pings a Discord webhook with metadata only. Everything is
configured by environment variable; with no key and no recipient, reporting stays off and reports
are only logged. Run locally, `shasheetreader-web` also reads them from a `.env` file in the
repository (gitignored), one `NAME = value` a line.

| variable | default | meaning |
| --- | --- | --- |
| `BREVO_API_KEY` | – | Brevo transactional-email key. Email is off without it. |
| `REPORT_EMAIL_TO` | – | where reports go. Email is off without it. |
| `REPORT_EMAIL_FROM` / `_NAME` | `reports@shasheetreader.invalid` | verified Brevo sender |
| `DISCORD_WEBHOOK_URL` | – | metadata ping. Off without it. |
| `REPORTS_PER_HOUR` | 50 | hard cap across all reports |
| `REPORT_DEDUPE_HOURS` | 24 | same signature is sent once per window; user reports are exempt |
| `REPORT_MAX_ATTACHMENT_MB` | 8 | over this, the report is sent without attachments |

What triggers a report is deliberately narrow: sung notes shortened where a measure ran over, a
failed part collation, a missing clef, a repaired time signature, an engine export error (but not
a tempo mark it could not export, which only loses the mark), or a crash — plus anything a user
reports. Padded measures only warn; see spec §11.2 for the measurements behind that. A typeset
PDF's opening tempo mark is read from its text when the engine exports none (`eval/RESULTS.md`,
"Tempo marks from the PDF's text").

### Shared links

With a Supabase project set up, the player has a **Share** button. It makes a link
(`/#/s/<id>`) that anyone can open to hear, practise and download the score, with no upload and
no wait: the server keeps the score's MusicXML (with any corrections saved in the editor) and
reads it again in seconds. Only the score is kept, compressed, with its title and the notes the sharer's player showed; never the PDF, video
or file it was made from. A link's 16-character id is unguessable and nothing lists them.
Whoever makes a link gets a token, kept in their browser, that takes it down again. A link
nobody opens for `SHARE_DAYS` is removed, and a problem report from a shared score names its link.

Setup, once:

1. Create a project at [supabase.com](https://supabase.com) (the free plan is enough).
2. In its SQL editor, run `deploy/supabase.sql`: one table and one private Storage bucket.
3. Under Project Settings → API Keys, create a **secret** key (`sb_secret_…`), and note the
   project URL (`https://<ref>.supabase.co`).
4. Add `SUPABASE_URL` and `SUPABASE_SECRET_KEY` as Space secrets (or to `.env` locally). At start
   the log says `shared links: ready`, or what is wrong.

The secret key stays on the server; Supabase refuses one from a browser anyway. On the free plan a
project with no requests for a week is paused: links then say sharing is not working until the
project is restored in Supabase's dashboard. To take a link down yourself (a copyright complaint,
say), set its `opened_at` to a past date in the table editor: the link stops at once, and its row
and file go with the next clear-out of old links (at start, and at most hourly while links are
made or opened).

| variable | default | meaning |
| --- | --- | --- |
| `SUPABASE_URL` / `SUPABASE_SECRET_KEY` | – | the project. Sharing is off without both. |
| `SHARE_DAYS` | 180 | a link nobody opens for this long is removed |
| `SHARES_PER_HOUR` | 10 | links made, per client address |
| `LINK_OPENS_PER_HOUR` | 120 | links opened, per client address (a choir may share one address) |

### The chorus library

The page built for GitHub Pages can keep every score read on it in a library in the same
Supabase project, listed under the upload box. Anyone using the page can open a score from it
again, with or without a computer on: it's read again as a MusicXML file, so its tracks are made
fresh each time, and corrections saved in the editor replace the kept score. It lists as a
table of title, composer, arranger, date modified, voicing, reading and tags, sorted by any
column and filtered by tags. Reading rates how well each score was likely read (see
[Reading grades](#reading-grades)), so people know which scores to check before rehearsal. Corrections, new details and removals by anyone but the library's owner wait
for the owner to accept them. Only the score as
read is kept, never the uploaded file, and each score once, found by its digest. The page talks
to a Supabase Edge Function (`deploy/library/index.ts`), which alone reaches the library's private
table and bucket (`deploy/library.sql`). An optional `LIBRARY_CODE` secret limits the library to
people who know the code. Scores carry tags to sort them by: only the owner, with the
`LIBRARY_ADMIN_CODE` secret, adds or removes them; anyone else asks for a tag to be added or
removed, saying why, which pings the owner on Discord. With an optional Discord app, those pings carry Accept and
Reject buttons, and a `/library` command lists, searches, counts and changes the library from
Discord. Each new score pings Discord and emails the owner too. The same function opens shared links while no computer is on. Setup:
[deploy/self-hosting.md](deploy/self-hosting.md#the-chorus-library-once).

#### Adding scores from your computer

`shasheetreader-library` adds a file, or every PDF, score video, MusicXML and MIDI file in a
folder and the folders inside it, as if each had been read on the page. PDFs and videos are read
here, by Audiveris, so it needs the same setup as the server. It reads `SUPABASE_URL`,
`SUPABASE_PUBLISHABLE_KEY`, `LIBRARY_ADMIN_CODE` and `LIBRARY_CODE` from `.env`; with the owner's
code, scores go in straight away and nobody is pinged.

```bash
uv run shasheetreader-library "Ave Maria.pdf" --title "Ave Maria (Biebl)"
uv run shasheetreader-library scores/ --dry-run        # read everything, show what would happen
uv run shasheetreader-library scores/ --tag "Spring 2027" --jobs 2
```

Each score is tagged with every `--tag`, the folders it sits in below the one given (so
`scores/Hadestown/Wait for Me.pdf` gets "Hadestown"; `--no-folder-tags` turns this off), and what
the score shows: its voicing (SATB, SSAA, SSA, TTBB, TTB, SAB) from its title or part names,
"Christmas" from its title, and "Classical" from its composer or a title such as Requiem
(`--no-auto-tags` turns these off). A tag the library already has keeps the library's spelling.
Files added before are remembered by their contents, in
`~/.cache/shasheetreader/library-uploads.json`, and not read again, though new tags are still
added. `--again` reads them anyway; with the owner's code, the new reading takes the old one's
place in the library, keeping its title, credits and tags (a score corrected by hand is left as
it is). Problems are emailed and pinged as the server's are (see
[Error reporting](#error-reporting)): a reading that fails, or one with warnings worth a look,
whose score is still added. `--no-reports` turns that off, and a dry run sends nothing. Each
score goes in with its [reading grade](#reading-grades), which the script prints.

#### Reading grades

Every score read gets a grade for how well it was likely read, from what decides accuracy
rather than from the result, which nothing can check without the original
(`src/shasheetreader/omr/quality.py`; measurements in
[eval/RESULTS.md](eval/RESULTS.md#rating-a-score-2026-12-28)):

| Grade | What was read | What to expect |
| --- | --- | --- |
| Digital | MusicXML or MIDI | Nothing was misread. |
| Good | A typeset PDF (made by notation software) | Notes mostly right; words often wrong. |
| Fair | A scan whose staff lines are 10 or more pixels apart | Some wrong notes and words. |
| Poor | A scan with staff lines closer than that, or a score video | Many wrong notes, rhythms and words. |

A page the engine fails on lowers the grade a step, and the note says how many are missing. A
scanned page with staff lines under 10 pixels apart is enlarged before it is read, which more
than doubles how many of its notes come out right, but it stays poor: a better copy helps more
than anything else, so scan at 300-400 DPI.

### Diagnostics CLI

`shasheetreader-reports` runs locally and turns reports into fixes and test data. Reports live in
`~/.shasheetreader/reports/` (override with `SHASHEETREADER_REPORTS`); mailbox credentials come
from `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD` and `IMAP_FOLDER` and never leave the machine
(for Gmail, use an app password).

```bash
shasheetreader-reports pull              # fetch new bundles over IMAP
shasheetreader-reports list --stage omr  # newest first
shasheetreader-reports stats             # cluster by signature: same signature = same bug
shasheetreader-reports show <id>
shasheetreader-reports replay <id>       # re-run today's code, diff the warnings
shasheetreader-reports brief <id> --replay --out fix.md   # hand fix.md to a coding agent
shasheetreader-reports promote <id> corrected.musicxml    # into eval/corpus/regression/
shasheetreader-reports bench             # score the regression corpus via the eval harness
shasheetreader-reports export-training out/              # manifest.jsonl for training
```

`replay` is the one that matters after a code change: it answers whether a given report would
still happen today.

### Training pipeline

Audiveris 5.11 classifies symbols with a small neural net written in plain Java (`PoorManAlgebra`;
no DL4J, **no GPU path**), so retraining is a few CPU seconds, not a GPU job. It only exposes
training through its Swing Trainer window, so `java/org/audiveris/omr/classifier/HeadlessTrainer.java`
starts that application and trains inside it — a display is required (WSLg provides one). Audiveris
itself is unmodified; the driver is compiled separately against `audiveris.jar`.

```bash
shasheetreader-train status                    # which model Audiveris is using
shasheetreader-train build eval/runs/<id>      # sample well-read books, merge into one repository
shasheetreader-train run eval/runs/<id>        # build, train, re-score, promote only if better
shasheetreader-train rollback                  # back to the model shipped with Audiveris
```

Two safeguards matter. **Labels come from Audiveris's own reading**, so only pieces scoring at
least F1 0.98 in a scored eval run are sampled (`--min-f1`) — training on a misread symbol teaches
the misreading. And a user model in `~/.config/AudiverisLtd/audiveris/train/` silently overrides
the shipped one for *every* later run, including evaluations, so `run` archives the old model into
`models/`, scores the candidate on the held-out split, and rolls back unless it wins by `--margin`.
