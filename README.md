# shasheetreader

Turns choral sheet-music PDFs into per-voice rehearsal tracks (isolated and part-predominant
MIDI, plus in-browser playback). See [the spec](choral_pdf_to_midi_agent_spec.md) for the full
design and [eval/README.md](eval/README.md) for the OMR evaluation setup.

**Status:** Milestones 1-3 done: OMR (Audiveris, with post-processing repairs), error reporting
and diagnostics, and the musical core that turns recognized MusicXML into named rehearsal MIDI.
Next is the web app (Milestone 4).

```bash
uv run shasheetreader score.pdf --out out/          # PDF -> one MIDI pair per voice + a zip
uv run shasheetreader score.pdf --out out/ --written --tempo 84
uv run shasheetreader score.musicxml --out out/     # skip OMR
```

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

### Error reporting

When recognition loses data or crashes, the server emails the developer a zip (PDF, MusicXML,
logs, `report.json`) via Brevo and pings a Discord webhook with metadata only. Everything is
configured by environment variable; with no key and no recipient, reporting stays off and reports
are only logged.

| variable | default | meaning |
| --- | --- | --- |
| `BREVO_API_KEY` | – | Brevo transactional-email key. Email is off without it. |
| `REPORT_EMAIL_TO` | – | where reports go. Email is off without it. |
| `REPORT_EMAIL_FROM` / `_NAME` | `reports@shasheetreader.invalid` | verified Brevo sender |
| `DISCORD_WEBHOOK_URL` | – | metadata ping. Off without it. |
| `REPORTS_PER_HOUR` | 50 | hard cap across all reports |
| `REPORT_DEDUPE_HOURS` | 24 | same signature is sent once per window; user reports are exempt |
| `REPORT_MAX_ATTACHMENT_MB` | 8 | over this, the report is sent without attachments |

What triggers a report is deliberately narrow: notes discarded from an overfull measure, a failed
part collation, a missing clef, a repaired time signature, an engine export error, or a crash —
plus anything a user reports. Padded measures only warn; see spec §11.2 for the measurements
behind that.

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
