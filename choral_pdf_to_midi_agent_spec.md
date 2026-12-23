# Choral PDF-to-MIDI Rehearsal Tracks

## Project Vision and Technical Specification

**Document purpose:** Give a coding agent (such as Codex or Claude Code) a concrete project brief, architecture, implementation roadmap, and acceptance criteria for building a public website that reads choral sheet music from PDF files and produces per-voice rehearsal tracks (MIDI files plus in-browser playback).

**Status:** Revised 2026-10-14 after a full decision review with the project owner. Where this document conflicts with earlier drafts, this document wins.

---

## 1. Project Goal

Build a public, visually impressive web application where a singer or choir director uploads a PDF of printed choral sheet music and gets **rehearsal learning tracks** for each vocal part (for example, soprano, alto, tenor, and bass).

For each detected voice the site provides:

- An **isolated MIDI** file containing only that voice.
- A **part-predominant MIDI** file containing the full choir, with that voice emphasized and the others quieter.
- **In-browser playback** of the recognized score, with per-voice mute/solo/volume, a tempo slider, a metronome/count-in, and lyrics shown under the notes.

The application must:

- Read notation from PDF sheet music. Digitally typeset PDFs come first; scanned PDFs are a later milestone.
- Recognize notes, rests, pitches, rhythms, accidentals, ties, lyrics, and relevant timing information.
- Identify which staves belong to vocal parts and exclude piano accompaniment and other non-vocal parts **automatically**.
- Separate multiple voices printed on a single staff, including voices that overlap in time.
- Preserve simultaneous notes and independent rhythmic lines.
- Export MIDI with correct pitch, onset, duration, and tempo.
- Run fully automatically: there is no confirmation step and no in-browser editing. When the result is uncertain, export the best guess and show a visible warning.
- Report errors to the developer (email with the PDF attached, plus a Discord ping) so problems can be fixed centrally.
- Never treat a staff as equivalent to a voice or an instrument part without evidence.

The project prioritizes correct output and transparent warnings for users, and reproducible diagnostics for the developer. It does not pretend every score parses perfectly; when something is wrong, it tells the user and reports the problem to the developer.

## 2. Core Challenges and Design Principles

### 2.1 Optical music recognition is only the first stage

Recognizing the symbols in a score is different from determining which singer should sing each note. Use an existing optical music recognition (OMR) engine rather than training a complete OMR model from scratch. A training pipeline for fine-tuning the chosen engine is part of the project (see §10).

Evaluate at least:

- **Audiveris**: open-source OMR (Java) that exports MusicXML. Runs as an external process.
  - Project and handbook: <https://audiveris.github.io/audiveris/>
- **Oemer**: deep-learning OMR (Python/PyTorch) that converts score images to MusicXML.
  - Repository: <https://github.com/BreezeWhite/oemer>
- **music21**: a Python toolkit for inspecting, manipulating, and exporting musical data. It does not recognize images.
  - Documentation: <https://music21.org/music21docs/>

Before choosing an engine, test both Audiveris and Oemer on representative scores: the project owner's real choir PDFs plus public-domain choral scores from CPDL/IMSLP that come with MusicXML ground truth. Record recognition accuracy, supported notation, runtime, memory use, installation complexity, and whether voice, part, and lyric information survives conversion.

Keep the OMR backend behind an interface so it can be replaced or supplemented later.

### 2.2 Separate visual structure from musical structure

Do not treat these concepts as interchangeable:

- **Staff:** A set of five lines in the printed score.
- **Voice:** An independent musical line, such as soprano or alto.
- **Part:** A score-level part or instrument assignment, such as choir or piano.
- **Instrument:** The sound-producing entity represented by a part.
- **System:** A horizontal grouping of staves covering the same passage of music.
- **Measure:** A rhythmic unit of notation.

A single staff can contain multiple voices. One part can span multiple staves. Several vocal parts can share a staff, and a single instrument part such as piano can use a grand staff.

Represent these concepts separately in the internal model.

### 2.3 Voice separation is a sequence problem

Do not classify notes solely by pitch height or assume that one voice always occupies a fixed pitch range. Voices can cross, share pitches, leap, rest, or move in parallel.

Use **rule-based evidence scoring** that combines:

- Existing voice identifiers in MusicXML.
- Stem direction and notehead grouping.
- Beams, flags, and rhythmic grouping.
- Rests and rhythmic continuity.
- Pitch movement and musical continuity.
- Staff, part, bracket, brace, and label relationships.

Each signal contributes evidence; none is an infallible rule. Every inferred assignment carries a confidence score and a short explanation of the evidence behind it.

### 2.4 Automatic, with honest warnings and developer-side recovery

There is no user correction UI. The pipeline must:

- Always produce output when it can (best guess).
- Attach confidence and warnings to uncertain results, and show them visibly to the user in the export summary and highlighted in the player.
- Detect likely errors automatically and report them to the developer with enough data to reproduce them (§11).
- Let users click **Report error** when the result is wrong.

Recovery happens on the developer side: a local diagnostics CLI pulls reports, replays them, and turns them into regression tests, heuristic tuning, agent-ready fix briefs, and training data (§12).

---

## 3. Processing Pipeline

Implement the backend as independent stages with explicit inputs and outputs, each testable on its own.

1. **PDF ingestion**
   - Open the PDF and inspect its page count and page dimensions.
   - Determine whether pages contain embedded images, vector notation, or a mixture.
   - Render pages to images at a configurable, sufficiently high resolution when the OMR engine needs it.
   - Preserve page numbering and the mapping between rendered images and source pages.

2. **Optical music recognition**
   - Run the selected OMR backend to produce MusicXML.
   - Preserve source-page and measure information when possible.
   - Capture engine warnings and logs. Engine warnings are an auto-report trigger (§11).

3. **Score normalization**
   - Parse MusicXML into the internal score model.
   - Normalize pitches, durations, onset times, ties, accidentals, key signatures, time signatures, tempo markings, and lyrics.
   - Keep part, staff, and voice identifiers separate.
   - Keep source identifiers and measure boundaries.
   - Validate measure durations against time signatures. A mismatch is repaired and warned about; see §11.2 for why it is not a report trigger.

4. **Part and staff classification (automatic)**
   - Identify vocal parts from explicit labels, instrument metadata, lyrics, staff grouping, and consistency across systems.
   - Identify piano accompaniment and other non-vocal parts.
   - Track staves across systems, including when labels appear only on the first system.
   - **Fallback:** if staves cannot be classified, treat every staff as vocal, show a warning, and auto-report with the PDF.

5. **Voice extraction and separation**
   - Prefer explicit MusicXML voice assignments when they are reliable.
   - Separate multiple voices within the same staff using rule-based evidence scoring (§2.3, §7).
   - Detect divisi and produce separate full-length tracks (§7).
   - Preserve simultaneous and overlapping notes.
   - Low-confidence assignments get a best guess plus a visible warning. These are not auto-reported.

6. **Performance order**
   - Expand repeats, 1st/2nd endings, D.C., D.S., and Coda into performed order by default.
   - Keep written order available; the user toggles between the two in the player and export.

7. **Export**
   - For each voice, generate an isolated MIDI and a part-predominant MIDI.
   - Build the player payload: re-engraved MusicXML for Verovio, voice colors, lyrics, warnings, and measure timing.
   - Package everything as a "Download all" zip, with individual file links too.

8. **Error detection and reporting**
   - Collect crashes, auto-detected issues, and user reports, then send them (§11).

---

## 4. Input and Scope

### 4.1 Initial target

- Input: **PDF only.**
- Digitally typeset PDFs (Sibelius, Finale, MuseScore, Dorico, publisher PDFs).
- Voicings, all required in the first release:
  - SATB in open score (one voice per staff).
  - SATB in closed score (S+A on treble staff, T+B on bass staff).
  - Divisi / SSAATTBB.
  - SSA, TTBB, solos over the choir, unison passages.
- Piano accompaniment that must be excluded.
- Standard treble, bass, and octave-treble (tenor) clefs.
- Ordinary key signatures, time signatures, rests, accidentals, ties, tuplets, common rhythms, lyrics.
- Repeats, endings, D.C./D.S./Coda.

### 4.2 Deferred

- Scanned PDFs (deskewing, denoising, contrast). This is a later milestone, and the architecture must allow it.
- Handwritten notation, heavily damaged scans, early or unusual historical notation, tablature, and percussion.

### 4.3 Ambiguous scores

Some scores do not make the intended voice assignment visually or semantically unambiguous. In these cases:

- Keep the recognized notes and the available evidence.
- Export the best-guess assignment.
- Show a visible warning that names the affected voices and measures.
- Do not claim perfect extraction.

---

## 5. Internal Data Model

Use a structured internal representation; never process pixels during MIDI export.

### Score

- Source file and metadata (title, composer if recognized).
- Pages and systems.
- Parts, staves, measures, events.
- Key signatures, time signatures, tempo markings, repeat/jump structure.

### Part

- Stable identifier, display name.
- Classification: vocal, accompaniment, or unknown, plus classification confidence and evidence.
- Associated staff identifiers.
- Source metadata.

### Staff

- Stable identifier, associated part.
- Clef and staff metadata.
- Per-system geometric location when available.

### Voice

- Stable identifier, display name (Soprano, Alto, S1, S2, …).
- Associated part and/or staff.
- Assignment method, confidence, and warnings.
- Divisi relationship (for example, S1 and S2 derived from Soprano).

### Musical event

- Event identifier.
- Kind: note, rest, chord member, grace note, and so on. Do not force non-notes into a note type.
- Pitch as a MIDI note number plus notated spelling.
- Onset and duration as **exact `fractions.Fraction` quarter-note values**.
- Measure and beat position.
- Part, staff, and voice identifiers.
- Tie, accidental, tuplet, and lyric syllable information.
- Source location (page and bounding box) where available.
- Recognition and assignment confidence, warnings.

A simplified sketch (not a complete implementation):

```python
from dataclasses import dataclass
from fractions import Fraction
from typing import Optional

@dataclass
class NoteEvent:
    pitch: int                 # MIDI pitch number
    onset: Fraction            # Absolute onset in quarter notes (written order)
    duration: Fraction         # Duration in quarter notes
    part_id: str
    staff_id: str
    voice_id: str
    measure_number: int
    lyric: Optional[str] = None
    source_page: Optional[int] = None
    confidence: Optional[float] = None
```

### Timing requirements

- Canonical unit: **quarter notes as exact `Fraction`s**. Convert to integer ticks only at MIDI export, at a documented resolution (for example 960 PPQ).
- Account for divisions, tuplets, dotted notes, ties, pickups, changing time signatures, and measure boundaries.
- Preserve simultaneous events.
- Performance-order expansion (§3 step 6) maps written-order onsets to performed onsets. Keep both.
- Tempo, in order of preference: notated metronome mark, then a mapping from Italian tempo terms (for example Andante ≈ 76), then 100 BPM. The user's tempo slider overrides it for playback and export.

---

## 6. Staff Classification and Piano Exclusion

The application must not export piano notes as vocal parts. Classification is fully automatic; there is no confirmation screen.

Use this evidence, in roughly this order:

1. Explicit labels such as "Piano," "Soprano," "Alto," "Tenor," "Bass," "Choir," "S," "A," "T," "B," "S1," "S2," and their common abbreviations and translations.
2. Instrument and part metadata from MusicXML.
3. Presence of lyrics (strong vocal evidence).
4. Brackets, braces, staff groupings, and layout relationships.
5. Consistency with labels and assignments from earlier systems.

Do not assume every grand staff is piano or every treble staff is vocal.

**Fallback:** if classification fails, treat **all** staves as vocal, name them generically where needed, show a warning, and auto-report with the PDF (§11).

---

## 7. Multiple Voices on a Single Staff and Divisi

This is a central requirement.

### Required behavior

- Handle two or more voices on one staff (closed SATB).
- Preserve different rhythms and overlapping notes.
- Do not collapse a staff into one monophonic melody.
- Do not use fixed pitch ranges as the only separation method.
- Preserve voice identity across measures and systems.
- Allow voices to cross or sing the same pitch (a unison note goes to both voices).
- Support voice-specific rests and simultaneous notes.
- Preserve independent durations and ties.

### Strategy (rule-based evidence scoring)

1. Check whether the OMR output contains reliable voice identifiers.
2. If it does, use them as initial assignments.
3. Check consistency within measures and across systems.
4. When IDs are missing or suspect, score candidate assignments using stem geometry, beams, rhythmic grouping, rests, and pitch continuity.
5. Attach confidence and an explanation to each inferred assignment.
6. Below a confidence threshold, export the best guess and record a visible warning.

Do not implement a simplistic "up-stem notes are soprano, down-stem notes are alto" rule.

Keep the voice separator modular, independent of the OMR backend and the MIDI writer, so it can be tuned with the diagnostics CLI (§12).

### Divisi

- When a part splits (for example Soprano into S1/S2), produce **separate full-length tracks** S1 and S2.
- Outside the divisi passages, both tracks contain the unison line.

---

## 8. Output Requirements

### 8.1 MIDI files

For each voice, two files. For SATB:

- `song_soprano.mid` and `song_soprano_predominant.mid`
- `song_alto.mid` and `song_alto_predominant.mid`
- …and so on.

Names come from the sanitized score title and voice name.

Each file must:

- Use the **Piano** General MIDI program (0) for all voices.
- Preserve pitch, onset, duration, and overlaps; rests are implicit in event timing.
- Handle tied notes without repeated attacks.
- Include tempo and time-signature meta events.
- Follow the order the user selected (performed order by default, or written).
- Use the tempo the user selected (detected by default, or the slider value).
- Use a consistent, documented tick resolution.
- Open correctly in common MIDI software.
- **Not** contain lyrics. Lyrics appear only in the web player.

Isolated files contain only that voice's notes. Predominant files contain all vocal voices, one track/channel per voice. Defaults: the featured voice at full volume and centered; other voices at about 40% volume, panned off-center. The user can adjust these per voice in the player, and the download uses the current mix.

Export by voice identity, not by staff count. A voice spread over multiple staves becomes one file. Multiple voices on one staff become separate files.

### 8.2 Downloads

- "Download all" zip containing every isolated and predominant file.
- Individual per-file download links.

### 8.3 Export summary (shown to the user)

- Files available.
- Number of notes per voice.
- Warnings that may affect correctness: low-confidence voice assignments by measure, classification fallback, measure-duration problems.

---

## 9. Web Application

### 9.1 Architecture

- **Backend:** Python + FastAPI. Runs the pipeline in a single worker job queue (one OMR job at a time) and exposes job status and progress.
- **Frontend:** JavaScript/TypeScript is allowed here only. Pick the framework that gives the best result with Verovio and Web Audio playback (for example SvelteKit or React + Vite) and record the choice in the README. Build it as static assets served by FastAPI.
- **Hosting:** Hugging Face Spaces (free Docker Space). The container includes Python, the OMR engine and its runtime (Java for Audiveris), and the built frontend.
- **Persistence:** none. No accounts. Uploads and outputs live only for the session and are deleted afterwards. Nothing is stored server-side except in-flight error reports.

### 9.2 User flow

1. Landing page with upload (drag-and-drop PDF).
2. Queue position and stage-by-stage progress (rendering, recognizing, analyzing, exporting).
3. Player page:
   - **Re-engraved score rendered with Verovio** from the recognized MusicXML, with voices color-coded and a moving playback cursor.
   - Per-voice mute, solo, and volume (and pan for the predominant mix).
   - Tempo slider (changes playback and export tempo).
   - Metronome click and count-in.
   - Lyrics under the notes.
   - Toggle between performed order and written order.
   - Visible warnings, with affected measures highlighted.
   - Downloads (§8.2).
   - **Report error** button (optional note, measure, voice).
4. When an error report is sent (automatic or user-initiated), show a notice: **"Including your PDF in the error report — it will be sent to the developer."**

Measure-range looping is out of scope for v1.

### 9.3 Visual design

The site must be visually impressive. The style is not chosen yet: build **3–4 static HTML mockups** of the player page in different palettes and styles in `design/mockups/` for the owner to pick from, then implement the chosen one.

### 9.4 Limits and abuse protection

All limits are configurable via environment variables:

- One OMR job at a time, with a visible queue.
- Per-IP upload rate limit (default 20/hour).
- Error-report throttle (default 50/hour) with deduplication of identical errors (same type and signature within 24 h).
- No page-count or file-size limit has been chosen. Revisit if the free tier struggles.

---

## 10. Technology and Dependency Strategy

- **Language:** Python (backend, CLI, training). JS/TS for the frontend only.
- **Tooling:** `uv` (dependencies + lockfile), `pytest`, `ruff`.
- **OMR:** Audiveris and/or Oemer, chosen by evaluation (§14 Milestone 1). Run Audiveris as an external process via its CLI; do not couple to its internal APIs.
- **Interchange format:** MusicXML.
- **Score manipulation:** `music21` where it helps, or a focused parser.
- **MIDI writing:** a mature library such as `mido`. Do not hand-write the MIDI format.
- **PDF rendering:** a reliable library (for example PyMuPDF) or the OMR engine's own import.
- **Frontend rendering/playback:** Verovio (score), Web Audio / Tone.js-style scheduling (playback).
- **Training:** PyTorch (or the winning engine's own training tooling) on the owner's local NVIDIA GPU under WSL.
- **Source control and deploy:** private GitHub repo. A GitHub Action runs tests on push and deploys `main` to the Hugging Face Space.
- **Secrets:** stored in GitHub/HF secrets, never in the repo (Brevo API key, report destination address, Discord webhook URL, HF token).

Do not add large dependencies without documenting why. Pin versions and document platform-specific installation steps.

---

## 11. Error Handling and Reporting

### 11.1 Error categories

The backend must distinguish:

- Invalid or unreadable PDF.
- PDF rendering failure.
- OMR installation or execution failure.
- MusicXML parsing failure.
- Missing or malformed score structure.
- Unclassifiable staves (fallback used).
- Measure-duration mismatch.
- OMR engine warnings.
- Low-confidence voice assignment (warning only, not reported).
- MIDI export failure.

For each, show the user a plain-language explanation, and never claim a file was produced unless it was.

### 11.2 Report triggers

A report is sent when:

- The user clicks **Report error**.
- The backend or OMR engine crashes or fails.
- An auto-detected issue occurs. The current list (`REPORTABLE` in `omr/base.py`; extend it as implementation reveals new failure signatures): unclassifiable staves, failed part collation, a missing clef, a repaired time signature, notes discarded from an overfull measure, and OMR engine export errors.

A measure whose duration had to be **repaired** is warning-only, not a report trigger. Measured on the Mutopia test split, it fires on 11 of 14 pieces and carries no accuracy signal — the piece scoring F1 1.000 had 8 padded measures, the worst piece (0.293) had 3. Reporting it would mean emailing nearly every upload. Discarding notes from an overfull measure *is* reported, since data is lost.

Low-confidence voice assignments are **not** reported; the user sees them as warnings.

### 11.3 Report channels

- **Email via Brevo** (free tier) to a destination address configured as a secret, with these attachments:
  - The original PDF.
  - Recognized MusicXML (raw and normalized).
  - Logs, engine output, a validation report, and a machine-readable report JSON (error type, signature, stage, stack trace, warnings, versions, timings, and the user's note, measure, and voice if given).
- **Discord webhook ping** with **metadata only** (error type, stage, timestamp, report ID, no files) every time an email is sent.
- No daily digest. No server-side storage of uploads.

### 11.4 Report email format

Use a stable, machine-parseable format (a fixed subject prefix such as `[choral-report] <id> <type>`, plus a JSON attachment) so the diagnostics CLI can find and parse reports reliably.

---

## 12. Local Diagnostics CLI

A CLI that the developer runs locally to understand failures and improve the system.
Implemented as `shasheetreader-reports` (`src/shasheetreader/diagnostics/`); see the README
for the commands and the environment variables.

Capabilities:

- **pull:** connect to the mailbox (IMAP or Gmail API, credentials in local config only), find report emails, and download and unpack bundles into a local reports directory.
- **list / show:** list reports and show one in detail (error, stage, warnings, user note).
- **replay:** re-run the current pipeline on a report's PDF and diff the result against the original run.
- **stats:** aggregate failure types and signatures across reports.
- **promote:** pair a report's PDF with a hand-corrected MusicXML (made in MuseScore) and add it to the regression corpus.
- **bench:** run the heuristics (classification, voice separation) over the regression corpus and report accuracy, so rule changes can be tuned and compared.
- **brief:** produce a detailed, self-contained Markdown fix brief for a report or failure cluster (reproduction steps, inputs, expected vs. actual, relevant logs) that can be handed to Claude Code or a similar agent.
- **export-training:** export corrected cases in the format the training pipeline consumes.

### 12.1 OMR training pipeline

Built now, targeting whichever engine wins the evaluation (Audiveris's trainable glyph classifier or Oemer's segmentation models).

- **Synthetic data:** render choral MusicXML corpora (CPDL, OpenScore, etc.) to images with Verovio and/or MuseScore, with augmentation (fonts, spacing, noise), using the MusicXML as perfect labels.
- **Hand-corrected error cases** from the diagnostics CLI.
- **Existing OMR datasets** (check licenses before use).
- Runs locally. **Correction after implementation:** Audiveris 5.11 replaced DL4J with a small
  pure-Java neural net, so retraining its classifier is a CPU job of a few seconds and the GPU is
  not used. The owner's GPU would only matter if a deep-learning engine were trained instead
  (a replacement for Audiveris, or a future segmentation model).
- Promote a trained model only if it beats the current model on the held-out evaluation corpus.

---

## 13. Testing and Evaluation

Keep a small, version-controlled test corpus, using only scores we have permission to use. For each score, keep a known-correct MusicXML file or verified event/voice annotations.

Test these categories separately:

1. One voice per staff (open SATB).
2. Multiple voices sharing a staff (closed SATB).
3. Divisi.
4. SSA/TTBB/solo/unison layouts.
5. Simultaneous and overlapping notes.
6. Piano accompaniment beneath or alongside vocal staves.
7. Voice crossings and shared pitches.
8. Rests and independent rhythms.
9. Ties, dotted notes, tuplets, accidentals, and key changes.
10. Repeats, endings, D.C./D.S./Coda (both orders).
11. Multiple systems and pages.
12. Labels that appear only on the first system.
13. Unlabeled or ambiguous parts (fallback path).
14. Scanned PDFs (later milestone).

Measure at least:

- **Note detection/pitch accuracy.**
- **Rhythm accuracy** (onsets and durations).
- **Voice assignment accuracy.**
- **Part exclusion accuracy** (piano absent).
- **Export correctness** (each MIDI contains the expected events and timing).
- **Lyric recognition accuracy.**
- **Warning precision:** do warnings point at real problems?

Do not rely on whether the MIDI sounds plausible. A wrong voice assignment can sound plausible while making the output useless for rehearsal.

---

## 14. Implementation Roadmap

Implement in milestones. Each milestone must be runnable and tested before moving on.

### Milestone 1: OMR evaluation and integration

- Build an evaluation harness that runs Audiveris and Oemer on a corpus (owner's PDFs plus CPDL/IMSLP scores with MusicXML ground truth).
- Record accuracy metrics, runtime, memory use, installation complexity, and what survives (voices, parts, lyrics).
- Choose the engine and integrate it behind an OMR backend interface: PDF in, MusicXML plus logs and warnings out, with clean error handling.

### Milestone 2: Error reporting, diagnostics CLI, training pipeline

- Report bundle format, Brevo email sender, Discord ping, throttle and dedupe.
- Diagnostics CLI (§12).
- Training pipeline (§12.1) for the chosen engine.

### Milestone 3: Musical core

**Status (2026-11-15): done**, in `src/shasheetreader/core/` and `pipeline.py`, with the CLI
`shasheetreader`. Exported MIDI scores dev 0.908 / test 0.847 against ground truth, the same as
the recognized notes. Not yet done: D.C./D.S./Coda expansion (warned about), and re-scoring
voice assignments from stem and beam geometry when the engine's voice numbers look wrong
(§7 strategy step 4); today the engine's numbers are trusted, with artifact voices absorbed.

- MusicXML → internal model (exact `Fraction` timing).
- Automatic part/staff classification with fallback.
- Rule-based voice separation, divisi handling, performance-order expansion.
- Isolated and predominant MIDI export.
- Tests for overlaps, ties, timing, divisi, repeats, and piano exclusion.

### Milestone 4: Web application

**Status (2026-12-23): built.** Backend in `src/shasheetreader/web/` (`shasheetreader-web`),
the Svelte + Vite + TypeScript frontend in `frontend/` (Studio style, Verovio, Web Audio), the
`Dockerfile` for the Space and `.github/workflows/ci.yml` for CI and deploy. Not yet done: creating
the Space and its secrets, and checking `FORWARDED_HOPS` against Hugging Face's proxy chain.

- Style mockups (§9.3), then implement the chosen style.
- FastAPI backend with job queue, progress, rate limits, and session cleanup.
- Frontend: upload, progress, Verovio player, mixer, tempo, metronome, lyrics, warnings, downloads, Report error.
- Docker image for the Hugging Face Space; a GitHub Action for CI and deploy.

### Milestone 5: Robustness

- Scanned-PDF preprocessing.
- Expand the test corpus from reported errors.
- Document supported and unsupported notation.

---

## 15. Acceptance Criteria

For a supported test score, the application must:

- Accept a PDF upload on the website and produce structured musical data.
- Automatically identify vocal parts and exclude piano accompaniment, or fall back to treating all staves as vocal with a warning and a report.
- Produce isolated and predominant MIDI for every detected voice, including divisi tracks.
- Separate multiple voices sharing one staff.
- Preserve simultaneous notes, overlapping durations, pitches, onsets, durations, and ties to the extent the recognized score represents them correctly.
- Play the score in the browser with mute/solo/volume, tempo, metronome/count-in, and lyrics.
- Show warnings for low-confidence results.
- Send reports (email with attachments plus a Discord ping) for crashes, auto-detected issues, and user reports, and tell the user when their PDF is included.
- Never claim complete accuracy when assignments remain uncertain.
- Include automated tests demonstrating these behaviors.

---

## 16. Coding-Agent Instructions

1. Start by summarizing the repository structure and existing functionality.
2. Propose a short implementation plan tied to the milestones above.
3. Keep ingestion, OMR, normalization, classification, voice separation, ordering, export, and reporting in separate modules.
4. Write automated tests for every important musical rule.
5. Use real sample MusicXML and PDF files where licensing permits.
6. Do not fabricate OMR capabilities. Verify actual output and document limitations.
7. Do not implement voice separation using pitch range alone, or assume one staff equals one voice.
8. Make failures reproducible: every error report must contain enough to replay it.
9. Never commit secrets.
10. Do not claim a milestone is complete until its tests pass and its output has been inspected.
11. At the end of each milestone, report what works, what remains incomplete, which tests were run, and known limitations.

If requirements conflict, prioritize correct musical event extraction, explicit voice identity, piano exclusion, and honest warnings over broad but unreliable automatic support.
