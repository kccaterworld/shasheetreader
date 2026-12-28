# OMR engine evaluation: results

Run `full-1`, 2026-10-15. Corpus: 9 synthetic typeset PDFs (3 Bach chorales × open SATB / closed
SATB / SATB + piano; 1–2 pages each), with exact MusicXML ground truth. Each engine call was capped
at 2 GB of RAM. Engines: Audiveris 5.11.0 and oemer 0.1.8 (low-memory wrapper). Full tables are in
`runs/full-1/report.md` (gitignored; regenerate with the commands in README.md).

## Summary

| | Audiveris (+ our part collation) | oemer |
| --- | --- | --- |
| Onset+pitch F1 | **0.987** | 0.077 |
| Pitch-only F1 | **0.993** | 0.117 |
| Duration accuracy (matched notes) | **0.999** | 0.909 |
| Voice accuracy (matched notes) | **0.995** | 0.890 |
| Lyric accuracy | **0.894** | 0 (no text recognition) |
| Staves recovered | **all 9 files correct** | none: always 1–2 staves named "Piano" |
| Staff labels read | yes (needed for piano detection) | no |
| Mean time per page | **16.5 s** | 403 s |
| Peak RAM | **1.3 GB** | 1.7 GB (only with our wrapper; >2 GB stock) |
| Failures | 0 / 9 | 1 / 9 (bwv10_7_open, page 2) |

## Decision

**Use Audiveris.** Oemer flattens every score into a single "Piano" part, joining the staves into
one long sequence, so it loses which staff and part each note belongs to. Voice extraction depends
on exactly that information, and oemer is also about 25× slower.

## Findings that shape the pipeline

1. **Part collation is ours to do.** Audiveris links a staff on a later system to a part only when
   the OCR'd names match exactly, so "S." never joins "Soprano" and the raw export gets twice as
   many parts. Raw F1 on open/piano layouts was 0.25–0.6. `shasheetreader.omr.audiveris_collation`
   re-links parts using the `.omr` book (system layouts plus fuzzy name/abbreviation matching).
   With it, F1 is 0.95–1.00.
2. **OCR languages must be installed** (eng/deu/lat here). Without them, Audiveris reads no labels
   or lyrics at all.
3. **Lyrics in closed score attach to the lower voice** (alto/bass). Normalization must give a
   shared staff's lyrics to every voice singing at that onset.
4. **Closed score sometimes gains a stray third voice** per staff. Voice separation must merge or
   reassign these.
5. **One closed-score file lost a measure** (bwv101_7_closed: 14 of 15). Still to investigate;
   measure-duration validation should flag cases like this.

## Real engravings: Mutopia corpus (run `mutopia-1`, Audiveris only)

There are 14 free-licensed LilyPond-engraved choral scores from the Mutopia Project
(`corpus/mutopia/<id>/`, licenses in each `meta.json`), fetched with `fetch_mutopia.py`. The ground
truth is LilyPond's MIDI, which has no measures, voices or lyrics, so only whole-piece notes are scored:
exact (onset, pitch) F1, plus pitch-sequence F1, which tolerates timing drift. Two pieces whose MIDI
unfolds repeats (Psalm 23, Tantum ergo) are scored for crashes and structure only.

After collation and the octave-clef fix (raw-export pitch-seq F1 in brackets where the clef fix changed it):

| id | piece (layout) | onset+pitch F1 | pitch-seq F1 | bad measures* |
| --- | --- | --- | --- | --- |
| 1900 | Bach (SATB open, tenor 8vb) | 0.996 | 0.996 (0.721) | – |
| 637 | Neumark (SATB closed) | 0.993 | 0.993 | 0/46 |
| 985 | Bruch (SATB closed) | 0.289 | 0.968 | 9/28 |
| 1828 | Spohr (TTBB) | 0.202 | 0.869 (0.500) | 5/30 |
| 1704 | Schreck (SATB closed) | 0.808 | 0.808 | 2/42 |
| 622 | Silcher (TTTB) | 0.544 | 0.789 (0.427) | – |
| 1708 | Mozart (TTBB) | 0.644 | 0.766 (0.451) | – |
| 1709 | Brahms (SATB closed) | 0.118 | 0.729 | 11/32 |
| 621 | Reger (SATB closed) | 0.435 | 0.723 | 5/24 |
| 1707 | Mendelssohn (SATB closed) | 0.183 | 0.549 | 19/56 |
| 799 | Cornelius (TTBB) | 0.166 | 0.498 (0.071) | 5/46 |
| 796 | Janequin (Renaissance, 20 pp) | 0.025 | 0.284 (0.249) | – |

\* Inner measures whose voices don't fill the time signature in Audiveris's output (– = not computed).

All 14 ran without crashing, at 18–250 s and at most 1.6 GB. After the collation fix, part
collation succeeded on all 14 (Psalm 23: 19 raw parts → 5).

What the failures come from:

1. **Octave-treble (tenor) clefs are read as plain treble,** which put every tenor note +12 semitones
   off. **Fixed** in `shasheetreader.omr.audiveris_clefs`. It measures how far ink extends below the
   bottom staff line under each G clef in Audiveris's binarized page. Plain clefs reached at most
   1.6 interlines, clefs with an "8" at least 2.44, so the threshold is 2.0. Detections are combined
   by a per-staff majority vote across systems, and a "Tenor"/"T." label decides on its own. On
   both corpora it found all 6 octave-clef staves on every system, with no false positives on 300+
   plain treble clefs. Mutopia mean pitch-seq F1 went 0.60 → 0.75 and onset+pitch F1 0.34 → 0.45;
   1900 (Bach, open SATB) went 0.72 → 0.996.
2. **Rhythm misreads cause timing drift** (now the largest remaining error source). Pitches are mostly right (985 has a pitch-seq F1 of 0.97), but lost or added time
   shifts every later onset. Misread measures strongly match measures whose contents don't fill
   the time signature (0 bad measures in the 0.99 piece; 9–19 in the worst ones), so the planned
   measure-duration validation is a good trigger for error reports.
3. **No part names on most LilyPond scores** (Audiveris falls back to "Voice"). Classification
   must work from layout and clefs when labels are missing.
4. **Multiple verses of lyrics** are common, and the pipeline will need to handle them.
5. **Early-music engraving** (Janequin) fails badly. That matches the spec's v1 scope, which leaves it out.
6. **Collation had to align measures by number,** because Audiveris sometimes omits a measure from a part
   instead of padding it.

## Accuracy push to ≥ 85% exact onset+pitch F1 (2026-10-17)

Corpus: all 38 single-file Mutopia choir pieces, with a deterministic split in
`corpus/mutopia/split.json` (`sha1(id) % 3 == 0` → test). That gives 21 scorable dev pieces, 13
scorable test pieces, and Janequin marked out of scope (early-music notation). The target metric is
mean exact onset+pitch F1.

| step | dev | test |
| --- | --- | --- |
| Baseline (300 DPI, collation + octave clefs) | 0.481 | 0.443 |
| Render PDFs at 400 DPI (`ImageLoading.pdfResolution=400`) | 0.564 | – |
| + repair misread time signatures (9/8 → 6/8) | 0.564 | – |
| + pad short measures with invisible rests | 0.737 | – |
| + shared-notehead dot repair | 0.759 | – |
| + voice-rhythm repair from a complete partner voice, trim overfull measures | 0.818 | – |
| + infer a missing time signature (missed common-time "C") | 0.832 | – |
| + pad a short first measure unless every part treats it as a pickup | 0.866 | – |
| + partner voices from other staves as a fallback | 0.871 | 0.777 |
| + leave measures short in every part beside repeats/double bars alone | **0.890** | **0.855** |

The synthetic corpus stayed at 0.987 throughout. `ClefBuilder.maxPartGap=1.2` fixed missed bass
clefs at 300 DPI but added nothing at 400 DPI, so it isn't used.

What the repairs do (all in `src/shasheetreader/omr/`, applied by `audiveris_postprocess.py`):
a measure lasts as long as its time signature, so misreads stay inside the measure where they
happen instead of shifting everything after it. Voices on a staff, and to a lesser degree across
staves, share rhythm, so a voice that comes out too short or too long is repaired from a
complete voice's note at the same onset.

Honesty notes:

- Five test pieces (621, 637, 985, 1707, 1900) were looked at during the earlier clef work,
  though not their rhythm errors.
- The last row's fix was prompted by a test piece (1900, whose repeat completion got padded). The
  rule is generic and also raised dev from 0.871 to 0.890, but the test set is no longer fully
  untouched. A fresh held-out set of non-LilyPond engravings is the next real check.
- Still weak: 632 (0.29 on the test set, still unexplained) and 855 (0.68). On dev, 733 (0.68)
  and 798 (0.56) remain low.

## Pipeline integration check (2026-10-17)

`run_engines.py` now calls `AudiverisBackend` instead of invoking Audiveris itself, so the eval
and the web pipeline share one code path. Re-running the held-out test split through the backend
(`eval/runs/test-backend`) reproduced the earlier score exactly: 13 scored, mean onset+pitch F1
0.855, pitch-sequence F1 0.939, worst 632 at 0.293 — identical to `test-dpi400`.

Reporting, measured on that run: 12 of 14 pieces set `needs_report`, and 11 of them only because
measures were repaired. That warning does not predict accuracy — 1900 scores 1.000 with 8 padded
measures, while the worst piece (632, 0.293) has 3. Notes trimmed and engine export errors do
track real breakage: only 1553 has them, and it is the one piece whose output is unusable.

So `measure_duration_repaired` was made warning-only, and trimming an overfull measure became its
own kind, `notes_discarded`, which is reportable. Re-counted over the same 14 pieces, 1 piece
(1553) now sends a report instead of 12.

## The musical core, end to end (2026-11-15)

`eval/e2e_midi.py` runs normalization, classification, voice separation and MIDI export on each
piece's corrected MusicXML (written order, as LilyPond's MIDI is), pools the notes of every
exported file, and scores them against the ground-truth MIDI:

| | OMR stage (music21 reading) | exported MIDI |
| --- | --- | --- |
| dev | 0.890 | **0.908** |
| test | 0.855 | **0.847** |

What it took, measured on the 37 Audiveris outputs rather than assumed:

- **Measure placement.** The first version advanced every bar by its time signature, which put
  20 of 37 pieces out of step with music21. An unmarked pickup (Audiveris rarely writes
  `implicit="yes"`) or a half bar beside a repeat is short in *every* part, and there the
  content is right; an *overfull* bar is extra notes the engine invented, and there the time
  signature is right. Scored against the true MIDI, that rule beats music21's own reading on dev
  (0.908 vs 0.890; 733 goes 0.676 -> 0.936). On test it trails by 0.008, all from 632, whose
  two staves disagree about the length of the pickup, and 730, where Audiveris turned a slur
  between equal notes into a tie (we hold the note, as the MusicXML says; music21 mishandles
  the tie across voices and lands on the right answer by accident).
- **Chord notes.** The first normalizer gave chord members zero duration, and the MIDI writer
  skips zero-length notes, so every chord note after the first would have been silent.
- **Artifact voices.** Almost every closed-SATB staff came back as two real voices plus one or
  two of 1-20 notes. Those notes now go to the main voice that is resting at that moment.
- **Divisi.** In-voice chords are rare (at most 8 per voice), so a voice splits into two
  full-length lines only when chords are at least 10% of its onsets. The one piece that crosses
  that line, Brahms's *In stiller Nacht* (1709), really does divide: the true MIDI has five
  notes sounding at every one of those onsets, the basses splitting in octaves. It is exported
  as Soprano, Alto 1, Alto 2, Tenor, Bass 1, Bass 2. Because spec §7 copies unison passages into
  both divisi lines, the pooled eval counts each such note once. (Since 2026-12-23 the altos
  are one line: their staff rarely sounds three pitches at once, so it holds two singers. See
  "Real scans" below.)
- **Names.** Mutopia labels every staff "Voice"; four singers over generic staves are named
  Soprano, Alto, Tenor, Bass top-down, and names are kept unique since they become file names.
- **Tempo.** No piece had a metronome mark that survived OMR; the words were German as often as
  Italian ("Langsam", "Leicht bewegt", "Sehr mäßig") and often punctuated ("Adagio.").

Known limits: D.C., D.S. and Coda are not followed (a warning says so and that stretch plays in
written order); voice assignment trusts Audiveris's voice numbers and does not yet re-score
them from stems and beams.

## Scanned scores: the degradation study (2026-10-18)

Real scans have no ground truth, so `eval/degrade_scans.py` renders corpus PDFs to bitmaps and
damages them like a photocopier (300 DPI, up to 0.8 degrees of skew, Gaussian blur, additive
grain, off-white paper, JPEG 70) while keeping the LilyPond MIDI. The dev split, typeset against
degraded:

| | typeset | scanned (medium) |
| --- | --- | --- |
| mean onset+pitch F1 | 0.890 | **0.768** (0.803 after the fix below) |
| median change per piece | – | −0.033 |
| notes exactly right | 91.9% | 77.5% |
| wrong pitch | 5.2% | **15.4%** |
| wrong timing | 2.5% | 3.4% |
| missing | 0.4% | 3.7% |
| time per page | 26.0 s | 31.0 s |

The mean is misleading: **the median piece loses almost nothing (−0.033)**, and 16 of 21 stay
within 0.09. The drop is carried by five pieces that collapse — 1708 (−0.704), 622 (−0.443),
732 (−0.346), 1702 (−0.331), 986 (−0.282).

Four of those five are the *same bug*: octave-treble clef detection fails on a degraded page.
1708 lowers 190 notes when typeset and none when scanned; 622 lowers 100 and then none. Their
errors are almost purely pitch (1708: 180 of 269 wrong notes; 622: 86 of 93), which is the
signature of a tenor part left an octave high. `ink_depth_below` in `audiveris_clefs.py` measures
ink under the bottom staff line, and scan grain plus skew defeats that measurement.

So scan support is mostly not a general robustness problem at this quality level — it is one
heuristic that needs to survive noise. Engine export errors also appear on scans (1708, 986) that
were absent when typeset.

### The fix: corroborate a borderline clef depth

Measured over the dev split's 171 system-start G clefs:

| | typeset | scanned |
| --- | --- | --- |
| plain clefs, 95th percentile depth | 1.57 | 1.64 |
| octave clefs, median depth | 2.57 | 2.33 |
| octave clefs, minimum depth | 1.52 | 1.60 |

Scanning pulls genuine octave clefs to about 1.9 — under the 2.0 threshold — while plain clefs
stay near 1.6, so the two classes nearly touch. Rather than simply lowering the threshold into
that gap, a borderline depth (1.6–2.0) now has to be confirmed by ink *mass* in the band 1.75–2.9
interlines below the staff, where a plain clef's tail cannot reach and lyrics are not yet. Blur
moves ink about but does not delete it, so mass survives scanning better than following a
connected trail downwards. Deep ink alone is still conclusive.

Candidate rules, scored by whether the scan decision matches the typeset decision over 9 octave
staves: the old rule missed 2, `depth >= 1.75` matched all 9, and the rule chosen (deep, **or**
borderline with mass) matched all 9 as well while leaving the confident path untouched. No rule
produced a false positive, and none changed any typeset decision.

Result: dev scans 0.768 -> **0.803**, with 622 going 0.398 -> 0.853 and 1708 0.233 -> 0.531.
Typeset dev stayed at 0.890 and the held-out typeset test split at 0.855, both unchanged.

### What the held-out split then exposed

Running the degraded **test** split showed the dev fix had treated a symptom. Octave clefs there
measured depths of 0.24-1.20 — below even a plain clef's 1.5, so the ink was not being found at
all. A scanned staff line slopes: 34 px across the page at 0.72 degrees, or 1.6 interlines. The
code took `max(y)` over the line's points — its lowest end, at the far side of the page — as the
staff bottom, so the search began *below* the clef. `line_y_at` now interpolates the line's
height at the clef's own x, and scan detection matches typeset on every piece checked
(1539, 801, 1900, 1703, 621).

That corrected the detection but moved the score little: held-out scans 0.582 -> 0.621, dev scans
unchanged at 0.803, both typeset splits unchanged. The remaining damage is engine-level. On 1539,
of the 142 notes at a correct onset only 48 have a correct pitch; the rest are off by one or two
semitones, which is Audiveris reading note heads a step off their staff line. No post-processing
can repair that.

### What the damage actually is

An ablation on the held-out split, same corpus, one factor removed at a time:

| condition | test F1 |
| --- | --- |
| none (typeset vector PDF, rendered at 400 DPI) | 0.855 |
| perfect rasterization, 300 DPI, no damage | 0.767 |
| medium scan damage, 400 DPI | 0.704 |
| medium scan damage, 300 DPI | 0.621 |
| medium scan damage, 300 DPI, page perfectly straight | 0.616 |
| medium scan damage, 300 DPI, upscaled to 400 before OMR | 0.596 |

Three things follow.

**Skew costs essentially nothing** (0.005), so deskewing is not the scan fix it appeared to be —
which is worth knowing, because it is the first preprocessing step the spec lists for scans.

**Resolution is the biggest single factor.** Rasterizing at 300 DPI with no damage at all already
costs 0.088, and the same damage at 400 DPI instead of 300 recovers 0.083 of the loss. Audiveris
renders a vector PDF at whatever DPI it is told, but an image PDF gives it only the pixels it has.

**Resolution cannot be recovered after the fact.** Enlarging a 300 DPI scan to 400 DPI with
Lanczos before OMR scores 0.596 — *worse* than leaving it at 300 (0.621), and well short of
scanning at 400 in the first place (0.704). It is not uniformly bad: it helps 7 of 13 pieces, and
621 jumps 0.556 -> 0.915, matching its native-400 score of 0.921. But two pieces collapse (637
0.959 -> 0.347, 985 0.546 -> 0.357) because the re-encoded page loses a measure, and one missing
measure shifts every onset after it, which onset+pitch F1 punishes completely. Their
pitch-sequence F1 stays high, which is the signature of a shift rather than a misreading. So
upscaling is not safe as an automatic pipeline step; the advice to users is to scan at 400 DPI.

An earlier version of this experiment reported 0.154. That was a bug, not a result:
`page.get_pixmap()` renders at 72 DPI by default, so the "upscaled" pages were 795x1123 instead of
3307x4677. `upscale_scans.py` now reads the embedded image directly and refuses to produce
something smaller than its input.

**It is bimodal per piece, not a gradual blur.** Rasterized cleanly at 300 DPI, 11 of 13 pieces
lose about 0.02 and two collapse: 1539 (0.885 -> 0.226) and 621 (0.918 -> 0.530). 621 then
recovers to 0.921 with full scan damage at 400 DPI, while 1539 stays near 0.22 at every
resolution tried, so its PDF rasterizes badly for some other reason. The octave-clef decision is
identical across all four conditions for every piece, so these swings are engine-side, not ours.

1708 keeps a large gap to its typeset 0.938: on the scan Audiveris emits export errors and finds
32 measures instead of 38, which is an engine failure, not this heuristic.

Not yet measured: the `light` and `heavy` profiles and real scans (no ground truth; use
`eval/scan_report.py`).

## Real choir PDFs: smoke test (run `real-1`, 2026-11-15)

Twenty arrangements a choir actually rehearses from (kept out of git, in `real-pdfs/`): 11 typeset
PDFs and 9 page-image PDFs, 310 pages. There is no ground truth, so `eval/real_report.py` checks
what can be checked without one: did OMR finish, which parts became singers, how many notes each
got, how many measures don't add up, and a few SUSPICIOUS flags (a near-empty singer, very few
notes per page, more lines than SSAATTBB).

| outcome | pieces |
| --- | --- |
| clean: plausible singers, few or no bad measures | 9 (cant-help-falling-in-love, cant-take-my-eyes-off-you, lover-girl, my-girl, my-way, river, silver-bells, the-longest-time, viva-la-vida) |
| finished but suspicious | 5 |
| OMR failed: page image too large for Audiveris (fixed since; see below) | 5 |
| OMR failed: out of memory (61 pages, 3 GB cap) | 1 |

**Every typeset PDF that finished came out usable, with one misclassification (white-winter-hymnal,
below).** Singers were named from the part labels
(Solo, Soprano 1/2, Alto 1/2, Tenor, Baritone, Bass), drum kits and beatbox parts went to
accompaniment, and bad measures stayed under 1-2% of the total.

Failures and flags, by cause:

- **Screenshots claiming 72 DPI (5 failures). Fixed.** Phone screenshots saved as PDF get one
  point per pixel, so a 1170-pixel-wide page "is" 16 inches wide. Audiveris renders every PDF page
  at our 400 DPI, which makes 55-123 Mpx, over its 20 Mpx limit; it removes the sheet and the
  whole book fails. viva-la-vida is also a screenshot but declares 216 DPI, so it rendered at a
  sane size and read cleanly. Lowering the resolution for the whole book (run `real-hugepages`)
  read 4 of the 5 but not cant-sleep, whose last three pages hold the same screenshots placed at
  216 DPI: at the 224 DPI that suited its first twelve pages, they rendered with staff lines 8
  pixels apart, too fine for Audiveris. Now only oversized pages are shrunk, to fit the limit at
  400 DPI, and the rest are read as they are (run `real-hugepages-fit`, 2026-12-23): all five
  finish. santa-claus-is-comin-to-town, somebody-that-i-used-to-know and winter-wonderland read
  cleanly (0, 0 and 1 bad measures; santa-claus's "♩ = l20" is now read as 120, not 20 BPM).
  rockin-around-the-christmas-tree's SATB staves are OCR'd as Alto, Bass and Voice, which gives 9
  lines and 20 of 108 bad measures. cant-sleep's divisi labels are OCR'd some 30 ways ("S l",
  "S ll", "SI]", "A II"), so most staves are not recognized as singers and the singers get only a
  few notes per page: the next thing to fix for screenshot PDFs. (Both fixed since: see "Real
  scans" below.)
- **61 pages exceeded 3 GB (last-christmas). Fixed.** Two causes. Audiveris's launcher allows
  an 8 GB Java heap, so the heap grows lazily and a capped process is killed instead of
  collecting garbage; starting the bundled Java with a 1.5 GB heap cut a 27-page score from 2.5 to
  1.7 GB at the same speed. But Audiveris also reloads every sheet to export a book, so 61 pages
  still died under 2 GB at the very end. PDFs over 20 pages are now read in even page batches
  (16 + 15 + 15 + 15 here), each in its own process, and joined: run `real-long-batched` finished
  in 1088 s under a 2 GB cap with 9 singers over 122 measures. Still to look at: 128 of 1080
  measures don't add up (12%, against 1-2% for the other typeset pieces).
- **can-you-feel-the-love-tonight** (300 DPI scan, 70 s/page): parts are labelled only "Voice",
  so naming falls back to "Voice 1 1" and so on, split into 11 lines; a third of the measures
  don't add up. The worst read of the set. (Now its solo as one line plus Soprano, Alto, Tenor,
  Bass: see "Real scans" below.)
- **i-want-it-that-way** (277 DPI scan): part collation failed, so only 16 measures and a handful
  of notes survived for most singers. **Fixed:** Audiveris had split the song into 6 movements
  and we used only the first, collated against the systems of all six. Each movement is now
  collated against its own parts and the movements are joined: 90 measures, five parts, 136-310
  notes per singer. Mutopia scores are unchanged.
- **white-winter-hymnal**: the body-percussion staves were classified as singers (one label was
  OCR'd as "Body Pero."), and they dilute the notes-per-page count.
- **god-rest-ye-merry-gentlemen / so-easy-to-fall-in-love**: "Vocal Percussion (solo)" and a
  sparse "Soprano 2" are near-empty but probably correct; the score really does leave them mostly
  silent.

Speed: 20 s/page over the pieces that finished (typeset pages are lighter than Mutopia's), peak
2.5 GB on a 27-page book.

## Real scans: bent and slanted pages, lost labels (runs `real-dewarp`, `real-straighten`, 2026-12-23)

Four of the nine page-image PDFs are phone photos or book scans whose pages are not flat. On the
others (screenshots, flatbed scans) the staves bend by 0.07 interlines or less and strokes lean
1 degree or less.

| piece | bend, interlines | lean of barlines, degrees |
| --- | --- | --- |
| i-want-it-that-way | 0.9–3.0 | up to 4.8 |
| rockin-around-the-christmas-tree | 0.6–1.7 | under 1 |
| my-girl | 0.3 | under 1 |
| can-you-feel-the-love-tonight | 0.2 | about 1 |

**Bent pages lose staves and systems.** Audiveris corrects one skew angle per page. Where staff
lines curve, or tilt by different amounts down the page, it loses staves near the bent edge and
splits systems into single staves: i-want found 120 of its 150 staves, and Rockin' lost the top
staff of page 2 and broke page 3 into single staves. `omr/dewarp.py` now traces every staff on
a scanned page (a five-line comb in narrow strips, centred to a fraction of a pixel, chained
across the page) and shifts each pixel column up or down until all staves are straight and
parallel. The page's overall rotation is kept: levelling the staves by shifting columns turns a
rotation into a shear, and the leaning barlines and brackets then broke systems apart (i-want
pages 10 and 12 split into 8 and 6 systems in a first try). A pass is kept only if the page
measures straighter after it. Only pages bent by 0.4 interlines or more are touched: at 0.2-0.3
(can-you-feel, my-girl) straightening found the same staves and systems, and my-girl lost a
measure.

**Slanted pages split systems.** A page photographed at an angle is also slanted: its barlines
and stems are not square to the staff lines, and by more on one side of the page than the other.
Audiveris finds a system by the bar or bracket that joins its staves at the left; on i-want, the
pages whose strokes leaned 3.6-4.8 degrees from square (3, 10, 12) came apart into single staves,
and once those were fixed, page 9 at 2.1 degrees did too. Page 4, at about 1.8 degrees, kept its
systems as it was but lost one when squared. The lean is now measured in five vertical strips (the
lean that lines the ink up into the sharpest columns, refined between candidates) and fitted as a
line across the page, since a photo taken at an angle leans more on one side; past 2 degrees, each
pixel row is shifted sideways until the strokes stand square to the staves, keeping the rotation.
The page is widened by up to 8% when squaring would push the music off its edge (i-want page 7 is
photographed that tight). Of the real PDFs, only i-want's pages lean that far; the rest stay at 1
degree or less.

Results, before (run `real-2`) and after (run `real-straighten`), both post-processed with
the code of the end of the day (so the "before" already has split systems put back together,
below):

| piece | staves / systems found | measures | bad measures | singers (notes) |
| --- | --- | --- | --- | --- |
| i-want-it-that-way | 120 / 43 → 150 / 26 (the score has 150 / 25; page 7 still splits once, and is put back together) | 67 → 57 | 61 of 390 (16%) → 41 of 456 (9%) | Soprano (172), Alto (171), Tenor (184), Baritone (239) and four short "Voice" lines (21-36) → Soprano (207), Alto (224), Tenor (195), Baritone (215) |
| rockin-around-the-christmas-tree | 39 / 20 → 40 / 19 (all of them) | 53 → 53 (the score has 54) | 19 of 153 (12%) → 13 of 153 (8%) | the descant (10), Soprano (161), Alto (164), Tenor (200), Bass (243) → the descant (10), Soprano (163), Alto (164), Tenor (215), Bass (238) |
| my-girl, can-you-feel-the-love-tonight | not straightened (bent 0.2-0.3, leaning 1 degree or less): unchanged | | | |

(An earlier version of this table counted i-want's and Rockin's measures twice:
`repostprocess.py` wrote a second output file for pieces Audiveris split into movements, and
the report read both. Fixed.)

Straightening costs about 3 s per page it changes (43 s for i-want's 13 pages, 15 s for Rockin's
5); a page that needs none is checked in under 1 s. Per page, i-want now takes 34 s against 27 s,
and Rockin' 49 s against 42 s.

**Everything after OMR, on all twenty choir PDFs.** As the pipeline now runs (the four photos
and book scans read straightened, run `real-straighten`; the rest the `real-2` OMR), 16 of 20
give plausible singers, against 12 at the start of the day; a 17th, Rockin', is flagged only
because its descant really is short. The fixes, each checked on every eval output (Mutopia
typeset outputs are unchanged by all of them):

- *Systems Audiveris split in two.* Where the line joining a system's staves at the left is
  faint or leans, Audiveris reads one system as two, one after the other, and exports their
  measures one after the other: the lower staves' music came after the upper staves' instead of
  beside it, and a lone treble staff went to whichever part sits highest. On can-you-feel the
  choir's chords went into the solo, which came out as four lines. `omr/system_joins.py` now
  looks in the page image Audiveris saved for a stroke running down the left edge through the
  gap between two neighbouring systems that are short of the score's fullest; if there is one,
  they are one system, and each part's measures are laid beside the others'. Split systems on
  the real scans scored 1.0 and separate ones 0.5 or less; no Mutopia output has a split.
  can-you-feel went from 64 measures to 58 and its solo is one line (named just "Voice" beside
  the Soprano, Alto, Tenor and Bass found under it); on the unstraightened OMR
  this alone gave Rockin' the 53 measures (of 54) and five singers it reads straightened.
- *Unnamed staves are placed by where they sit.* A system that lost a staff, or one whose labels
  OCR did not read, was mapped top-down, so a missing staff shifted every part below it. Parts
  are now placed by their spacing on the page (a missing staff leaves a gap about twice the
  usual) and clef; movements with no labels are joined by clef. Rockin's two-staff systems no
  longer go to the descant and treble.
- *Measures that share a number.* Audiveris sometimes numbers the first two measures of a page
  alike; collation used to give up ("duplicate measure numbers"). cant-sleep went from 30 parts
  and 245 bad measures of 1949 to 7 parts and 29 of 455.
- *OCR'd section labels.* cant-sleep's "S I", "A II" come back as "Sl", "SI]", "All"; they are
  read as Soprano 1, Soprano 2, Alto 2.
- *Names from any labelled staff.* When the widest system is one Audiveris read no labels on
  (i-want, after straightening, where it also missed a piano brace), parts took its default
  name, "Voice"; they now take a label read on any system. Movement joins no longer match parts
  by that default name, and a piano part whose `<staves>` Audiveris left out joins the piano.
- *Classification.* A label repeated as its abbreviation ("T", "T") is still a section label
  (last-christmas's later batches lost six singers to this); a staff with lyrics between two
  labelled singers is a singer (can-you-feel's "Soprano / Alto", read as "mm"); staves called
  only "Voice", Audiveris's name for an unlabelled staff, do not make a lyric-bearing staff
  accompaniment (the degraded scan of hymn 630 got its tenors and basses back); "Lead" is a
  singer. A "Voice" staff without lyrics below named singers is accompaniment: a piano staff
  whose brace was missed. A syllable or two that OCR hung on it (lyrics on under 5% of its
  notes) does not count: i-want lost four near-empty lines so.
- *Two singers on a staff, written two ways.* Closed-score editions share stems where the
  singers' rhythms agree and give each a voice where they part. Splitting each engine voice's
  chords on its own made three or four lines of two singers (Rockin's tenor/bass staff: Bass 1,
  2a, 2b and 3). When three pitches rarely start together on such a staff (under 10% of
  onsets), it is read as two singers, measure by measure. Rockin' now gives Voice (its descant),
  Soprano, Alto, Tenor, Bass. On the degraded Mutopia scans, hymns read as Soprano 1/2,
  Alto 1/2 or Bass 1/2 are SATB again, and exported-MIDI F1 does not drop (dev-scan-medium
  0.834 -> 0.835, test-scan-medium 0.593 -> 0.596, test-scan-noskew 0.616 -> 0.618). The test
  first counted three pitches *sounding* at once, but a note misread as too long overlaps the
  next ones: hymns 632 and 855, which never have three pitches on a staff in the true MIDI, read
  so at 13-17% of onsets. Counted as attacks, 20 of the 22 staves the test looks at are at 7%
  or less; the other two really divide: Brahms's 1709, whose basses split in octaves (18% in the
  true MIDI), at 19-20%, keeping Bass 1 and 2, and hymn 631's lower staff (10%) at 13%.
- *Closed-score naming.* Two adjacent staves of two singers each, women over men by pitch, are
  named Soprano, Alto, Tenor, Bass even when OCR kept only "Alto" and "Bass" of their labels.

Still open:

- can-you-feel-the-love-tonight: 21% of its measures do not add up (35 of 168): rhythms
  misread on the scan, a beat missing or extra in either of a staff's voices. Its solo is called
  "Voice", since OCR did not read the label "Solo".
- i-want page 7: the first staff dips at the page's bent left edge even after straightening, and
  Audiveris starts it partway through its first measure.

Looked at and found right, though the report flags them:

- last-christmas's "12% bad measures" are the Beatbox staff's (119 of 128), whose percussion
  rhythms Audiveris reads short; the singers have 9 of about 960. Its Solo staff carries two lines
  in places (the lead and an echo, "You gave it away"), so Solo 1 and Solo 2 are right.
- so-easy-to-fall-in-love's Soprano 2 and Alto 2 are almost empty because their staves rest for
  most of the song.
- white-winter-hymnal's body-percussion staves are labelled "Body Perc. — Altos" and so on, and
  classified as singers, but their notes have no pitch, so they give no singer lines.

## New choir scores (run `real-3`, 2026-12-24)

Eighteen more of the choir's PDFs, 587 pages, from a 4-page anthem to Carmina Burana (129 pages)
and the Mozart Requiem (83). Fifteen are images of their pages (scans and the like); three
(dont-worry-be-happy, redeem-the-dream, us-satb) are typeset PDFs. Together they add what the
first twenty lacked: long works read in batches, scores that divide a section over two
staves only in places, soloists over the choir, closed (SA/TB) staves after open ones, and
Italian labels.

**Reading.** Five runs failed at first, and none needs to now:

- *A sheet that crashes the engine.* Audiveris exports nothing from a book in which any sheet
  failed. The book it saved holds every other sheet, read: a crashed sheet is now set aside (as
  Audiveris sets aside a cover) and the rest exported, which takes seconds. A page it crashes
  on is read again on its own at 300 DPI. lift-every-voice (page 10) and music-down-in-my-soul
  (page 8) got their pages back so; ndikhokhele lost page 7, and time two of the three pages it
  crashed on.
- *A batch that fails* loses its own pages, with a warning for each, not the piece. The
  Requiem's first run died in its third batch, on page 37; read again, that batch was read
  around the page and the page itself at 300 DPI. Carmina's sixth batch was killed for memory
  while three engine runs shared the machine; its pages and those after were read again
  afterwards, in the same batches and settings.
- *A relative work folder.* Audiveris runs inside the work folder and read a relative
  `-output` from there, so the CLI given a relative folder put every book a level down and
  reported each read as failed. The folder is now passed as an absolute path.
- *Measures of no length.* Audiveris writes `<divisions>0</divisions>` on some measures; the
  repair now takes the divisions in force.
- *Repeats.* A repeat the engine misread could be unfolded without end, filling memory
  (lift-every-voice's post-processing passed 6 GB); unfolding now stops after 8 passes.
- *Time signatures across batches.* A score prints its time signature once, so batches after
  the first started without one and their measures were read in 4/4; each batch now starts in
  the time in force where the last one ended.

**Collation.** The fixes, each checked on every eval output (exported-MIDI F1 unchanged on all
five synthetic sets: dev-dpi400 0.908, dev-scan-medium 0.835, test-scan-medium 0.596,
test-scan-noskew 0.618, test-scan-clean300 0.735):

- *Closed staves after open ones.* this-land prints sopranos and altos on one staff, tenors and
  basses on another, after an opening on four. Such a staff now gives each singer their line
  (top or bottom note of each chord, or each voice), where it read two lines that start
  together on a quarter or more of its notes (and on four or more); a staff of chords that is
  the piano's right hand is not a pair of singers, since the system must have the piano too.
- *A piano read as two parts.* Where the brace is faint the engine reads the piano's hands as
  two one-staff parts in some systems; they are stacked back into the piano's two staves.
- *A section divided over two staves in places.* The Stabat Mater gives the altos and tenors two
  staves each on some systems and one on most. A staff of two lines may now take two
  neighbouring staves of one line each; where the labels number a section's two staves ("S1"
  and "S2", or OCR's "Sl" and "SI]") or some system shares them, a staff of one line there takes
  both (the section in unison) rather than one half. The halves are named after the section's
  label on the shared staff. A treble clef with an 8 under it (Audiveris read the 8 on every
  tenor staff of the Stabat Mater) tells the tenors' staff from the altos' where spacing does
  not. cant-sleep's undivided soprano and alto staves now give both halves their line (1,255 →
  1,618 notes, same names).
- *Soloists.* A staff labelled for a soloist ("(Solo)", over the sopranos who sing on as
  "(others)") is a part of its own, matched by name, never a section's: "S" abbreviates "Solo"
  as well as "Soprano", and us-satb's sopranos had gone to its solo line (Solo 2,259 notes at
  median G4, Soprano 999 → Solo 721 at B3, Soprano 1,999). A part of its own goes where it
  first appears, not at the bottom.
- *Labels.* A name is matched first as the reference spells it ("S." is the reference's "S.",
  not its "Solo"); OCR's "81", "Sl", "SI", "SI]" and "SZ" read as S1, S1, S1, S2 and S2; a staff
  labelled for another number of its section ("Soprano 2" against "S1") is not that part; where
  the reference system has no labels, those of another system of its layout are used; a
  part of a joined piece is named from a movement that labels it.
- *Movements and batches.* Movements, and the batches of a long PDF, are joined like systems
  but without positions, and Carmina Burana's last pages (a double chorus, a children's choir
  over the choir, soloists) sent each section's music to whichever choir's staff a label or the
  piano pulled it to. A movement's parts were numbered 0, 1, 2 ... as if they were one book's
  logical parts, so a soloist's movement (Solo, Piano) decided where a men's chorus movement
  (T, B) went: the basses onto the piano. A children's choir's staff ("Ragazzi") is now a part
  of its own, as a soloist's is; singers' staves left out between the singers and the piano no
  longer count against a placement; and a label that cannot hold with the clefs in order ("S"
  read on a tenors' staff) gives way to them.
- *Tenors an octave low.* When Audiveris itself recognised a tenor's treble-8 clef, it writes
  sounding pitches; lowering them again put such tenors an octave low. Medians before → after:
  Silver Bells 45 → 57, I Want It That Way 48 → 57, So Easy 46 → 58, The Longest Time 53 → 62.

**Everyone on one staff.** Where the whole choir sings one staff, the score prints only that
staff, marked "All - unis." (this-land, after its solo) or "SATB unison" (redeem-the-dream,
movement II), and the other sections' lines were silent there. Normalize now records the words
over each staff and the measures where a part is not printed (Audiveris marks such a staff
hidden at the system's start; a part the collation fills in now gets invisible rests). Where
the marked staff is the only one printed, the other sections take its top line until another
staff is printed: men an octave below a women's staff, women an octave above a men's. this-land's
tenors and basses gain bars 11-19 (42 → 96 notes each), redeem's sopranos, altos and basses bars
62-69. A "Tutti" or "All" over one staff among others printed, even with rests, is left to
that section, and a soloist keeps their silence: the other markings in these scores (time's "ALL
VOICES", us-satb's "All", stabat-mater's "Tutti") change nothing.

**Naming.** An unlabelled staff below "X 1" is "X 2" (and above "X 2", "X 1"); one under SSA's
sopranos is the altos'; two singers on "Soprano 2" are 2a and 2b; labels in capitals give names
in title case; "Tenore.", "Basso-.", "Sopran", "Alt" and the plurals "Soprani", "Contralti",
"Tenori", "Bassi" are spelt out (the plurals had been read as numbered: "Sopran I"); "(Solo)" is
"Solo".

Before (the code at the start of the day, on the same OMR) and after:

| piece | pages | before | after |
| --- | --- | --- | --- |
| bohemian-rhapsody-ssaa | 14 | Soprano 2a, 2b, "Alto I] 1", "Alto I] 2" | Soprano 1, Soprano 2, Alto 1, Alto 2 |
| dont-worry-be-happy | 6 | the solo's "S." staff read as the sopranos' | Solo (two lines), Soprano, Alto, Tenor, Bass, and the second sopranos and altos where they divide |
| landslide | 10 | "Soprano l", Soprano 2, Alto 1, Alto 2 | Soprano 1, Soprano 2, Alto 1, Alto 2 |
| redeem-the-dream | 74 | seven lines: two sopranos, three altos | Soprano, Alto, Tenor, Bass; all four sing the "SATB unison" |
| rewrite-the-stars | 16 | "Soprano 1 1", "Soprano 1 2"; the altos' staff read as an instrument | Soprano 1, Soprano 2, Alto |
| this-land-is-your-land | 8 | four alto lines | Soprano, Alto, Tenor, Bass; tenors and basses sing the "All - unis." melody |
| tuttarana-ssaa | 7 | the altos sang the second sopranos' notes in 43 bars | descant (72 notes, where it sings), Soprano 1a/1b, 2a/2b, Alto 1 (494), Alto 2 (472) |
| stabat-mater | 54 | twelve lines, three pairs of sopranos, tenors at median 46 (an octave low) | Soprano 1, 2, Solo, Alto 1, 2a, 2b, Tenor 1, 2 (median 56), Bass 1, 2 |
| time | 20 | ten lines, four of them "Voice"; "Alto ll" | Soprano 1, 2a, 2b, Alto 1, Alto 2 (2 pages lost to engine crashes) |
| us-satb | 118 | the sopranos' music in the solo | Solo, Soprano, Alto, Tenor, Bass |
| carmina-burana | 129 | sixteen lines, eight of them "Voice"; tenors at median 53 (an octave low) | Soprano 1, 2, Alto 1, 2, Tenor 1, 2 (median 60), Bass 1, 2 through the whole work; the second choir, the children and the soloists on lines of their own (21 lines) |
| mozart-requiem | 83 | twelve lines, eight of them "Voice", with "Soprano." and "Basso-." | Soprano 1, 2, Alto, Tenor 1, 2, Bass 1, 2 (and 8 notes of "BasSo Solo.") |
| ndikhokhele-bawo | 9 | engine crash; "81", Alto 2 twice | Voice 1, 2 (the descant), Soprano 1, 2, Alto 1, 2 (page 7 lost) |
| lift-every-voice-and-sing | 10 | engine crash; post-processing ran away | Soprano, Alto, Tenor, Bass |
| music-down-in-my-soul | 10 | engine crash | Soprano, Alto, Tenor, Bass |
| goldenhour, schoultz-lift-every-voice, schoultz-star-spangled-banner | 8, 7, 4 | right already | unchanged |

Still open:

- stabat-mater: where a whole section sings one staff in unison but the reference shows its two
  halves, and the spacing says nothing, one half may rest. Its piano is called "puma" (OCR of
  "PIANO").
- carmina-burana: the second choir's lines are mostly called "Voice (n)"; the soprano's and the
  baritone's solos share one "Solo" line; a movement led by an unlabelled baritone solo goes to
  the second choir's lines.
- mozart-requiem: the engine read no labels on the soloists' staves but 8 notes' worth of
  "BasSo Solo.", so they are placed by clef with the choir's.
- ndikhokhele's descant is called "Voice 1/2": no name for it is in the MusicXML.
- music-down-in-my-soul is a scan of a hole-punched copy, the holes on the right ends of some
  staves; what that costs was not measured.

Time and memory, with three engine runs at a time: 69.8 s per page overall, from 20.5 for
redeem-the-dream (a typeset PDF) to 129 for music-down-in-my-soul (a scan); us-satb took
6,816 s, the Requiem 9,380 s, Carmina 11,901 s in two goes, the Stabat Mater 3,810 s. Peak
memory was 1,152 MB at the median and 1,737 MB at most. `real_report.py` passes 13 of the 18
on their face; it flags the other five for lines with few notes (descants, soloists) or more
lines than SSAATTBB (Carmina, the Stabat Mater).

The web app gave the engine 900 s for any PDF, so none of the long works could finish there.
It now allows 120 s a page where that is longer (`OMR_SECONDS_PER_PAGE`; 900 s stays the
floor), and the progress page gives the time left at the score's own pace, measured from its
first page, says up front how long reading will take, and asks the user to keep the page open
when that is over ten minutes.

## Tempo marks from the PDF's text (2026-12-26)

An error report from my-way (27 pages, typeset) showed two things wrong, and one of them was
not in the report. The engine read the opening "♩ = 76" without its note, then crashed
exporting it (`Error visiting MetronomeInter`), so the score had no tempo and played at the
default 100 BPM. The report itself was a false alarm: that crash loses only the mark, and the
one "discarded" note was a drum note in a measure that ran over, shortened, not dropped.

Notation programs write a metronome mark's note as a character of a music text font (SMuFL's
metronome glyphs in MuseScore's Leland Text and Bravura Text; a letter in Finale's Helsinki),
so a typeset PDF's text has the mark exactly. Of the 38 choir PDFs, 8 have one there; the
engine had lost 3 of them (my-way 76, river 93, cant-help-falling-in-love ♩. = 80), all three
playing at 100. When the engine exports no tempo, the mark above the first staff of the first
page of music is now read from the text and written into the score (`omr/printed_tempo.py`).
On the 38 PDFs it finds all 8 marks, each the printed value, and nothing on the other 30 (a
tempo change further down a page is not taken). Scans and videos have no text, so nothing
changes for them.

Two warnings no longer send a report: the metronome export crash, and drums or rests shortened
at a bar line (only sung notes count). Replayed on November's engine output, my-way now
plays at 76 with nothing to report; river still reports two sung notes shortened, and
cant-help a time signature the engine missed, both real. The player's text for shortened
notes now says they were shortened, not left out.

## Score videos (runs `video-i4-*`, 2026-12-26)

A score video shows each page small: at 720p a choir page has staff lines 3.3-4.2 pixels
apart, blurred by scaling and by H.264, where Audiveris wants about 11 or more and reads best
near 25. The app finds the pages in the video, enlarges each, and reads them as an image PDF
(`video/`). To measure it, `eval/make_videos.py` turns the 23 Mutopia dev pieces into videos
the way publishers' previews look, each page held 3 seconds with fades, at x264 quality 28
(about what YouTube's 720p looks like):

- **i4**: one page a view, staff lines 4.0 pixels apart, on grey;
- **i4-marked**: two pages side by side on black, under a grey "PREVIEW" watermark that darkens
  the paper but leaves the notes black (as real previews print it), with a blue playhead
  sweeping each view.

The page finder got every piece's page count right in both. Scores are the exported MIDI's
onset+pitch F1, on the 21 pieces every run finished. Read from their own PDFs (run
`dev-dpi400`), the same 21 pieces score 0.908.

**How large.** Enlarging by interpolation alone, to 14, 20 and 28 pixels between staff lines,
scored 0.284, 0.289 and 0.221: the engine needs the size, but more size of the same blur does
not help. 20 is kept.

**The enlarger.** Interpolation makes the page larger but no sharper. A small network
(`eval/train_sr.py`: 32 channels, 8 residual blocks, 165,000 weights, five times larger, a few
seconds a page on a CPU) was trained on 328 pages made as videos show them, small and
H.264-compressed, 40% under a watermark, against the same page printed sharp
(`eval/make_sr_data.py`). Its sources are Bach chorales engraved by Verovio in five music fonts
and Mutopia songs for voice, none of them eval pieces. It brings noteheads, stems and flags back,
and more than doubles the score: 0.29 to about 0.6-0.7. But it garbles text, and part names
decide who sings what, so the app uses it only around the staves (2.5 interlines above, 2 below,
half an interline at the sides) and keeps the interpolated page for titles, lyrics and labels.

Two versions were trained, differing only in how the training watermark was drawn: v1's greyed
everything under it, notes included; v2's darkens only the paper, as real ones do, and shipped.

| enlarger | i4 | i4-marked |
| --- | --- | --- |
| none (interpolation) | 0.289 | 0.236 |
| v1, whole page | **0.676** | 0.635 |
| v1, around the staves | 0.605 | **0.646** |
| v2, whole page | 0.658 | – |
| v2, around the staves (shipped) | 0.545 | 0.613 |

**Why the scores jump about.** One piece can go from 0.74 to 0.18 between two settings, and
the means move with it. Most of those collapses are not misread notes. In 1702, 638 and 733 the
blended v1 page put every note half a beat late: in each, one part's pickup note was read as a
quarter, not an eighth, so the first bar grew an eighth and everything after moved with it. A
singer would barely notice; the metric counts every later note wrong. The pixels around those
notes are the same blended or not (the blend changes only what lies outside the staves), so this
is the engine's page-wide measurements tipping one way or the other, not the blend itself.
Scored allowing each piece one constant shift, so that such a slip costs only the notes it got
wrong:

| enlarger | i4 | i4-marked |
| --- | --- | --- |
| v1, whole page | 0.709 | **0.720** |
| v1, around the staves | 0.697 | 0.703 |
| v2, whole page | **0.724** | – |
| v2, around the staves (shipped) | 0.666 | 0.688 |

**Six real videos.** The choir's six YouTube score videos (720p, staff lines 3.2-4.0 pixels
apart) were read with v2 and v1 around the staves and v1 over the whole page; there is no ground
truth for them, so what is compared is the parts found. Over the whole page, part names fell
apart: Time's Soprano, Alto and Bass labels came out as "Septimo", "Alle" and "Bam", so only its
Tenor was sung; Bella Ciao's as "Puﬂl", "I‘m-l!" and "PnﬂJ"; White Winter Hymnal's as "Tmnr"
and "Salo". Around the staves, labels are read from the interpolated page, as well as it allows
(Bella Ciao's "Part l", "rm 2" and "Part 3"; Time's Soprano as "Soprmo" and left out, with
either version). On these six v2 did a little better. It read Test Drive's "Soprano 1" and
"Soprano 2", where v1 had "Voice" and "Soon-no l", and gave White Winter Hymnal and Another Day
of Sun four voices named by their place on two staves, where v1 left White Winter Hymnal a lone
"Solo" and Another Day of Sun two parts named "H". v1 did better only on Once Upon a December,
naming its four voices where v2 numbered them.

**Decision.** The enlarger stays around the staves only: over the whole page it scores a little
higher, but a garbled part name sends that voice's notes to the wrong singer or to nobody. v2
stays: v1's lead on the eval (0.03 on i4 and 0.015 on i4-marked, allowing a shift) is no larger
than the engine's swings, the real videos did not bear it out, and v2's training watermark is
drawn as real ones are, from data the committed `make_sr_data.py` makes. Pages are still
enlarged to 20 pixels between staff lines.

Open: the engine's swings are as large as the differences measured here, so a larger eval
should come before more training. Parts that disagree on the length of a pickup might be
settled by the shortest, since blur loses flags far more often than it adds them; not tried.
`make_videos.py pages` takes `--model` and `--whole-page` to repeat these comparisons.

## Rating a score (2026-12-28)

The chorus library now shows how well each score was likely read, so singers know which to check
before rehearsal. The grade comes from what decides accuracy, not from the result, which nothing
can check without the original (`omr/quality.py`): MusicXML and MIDI are **digital**, a typeset
PDF is **good**, a scan is **fair**, and a scan whose staff lines sit under 10 pixels apart, or a
score video, is **poor**. A page the engine fails on lowers the grade a step.

**Staff spacing.** Resolution is what a scan's accuracy follows ("What the damage actually is",
above), and the spacing between staff lines measures it in the units the engine cares about.
`omr/scan_spacing.py` finds it as the period at which darkness repeats down 40 narrow strips of
the page; counting runs of ink failed on blurred scans, whose lines break up (it gave 119 pixels
on Time's phone photos). The median over up to five scanned pages is kept with the result.

**Where fair ends.** Two more damage profiles (`degrade_scans.py`) put the dev split's pieces at
lower resolutions with the "medium" damage, and set the boundary:

| run | DPI | staff spacing (median) | onset+pitch F1 |
| --- | --- | --- | --- |
| `dev-scan-medium` | 300 | 16.0 | 0.803 |
| `dev-scan-medium200` | 200 | 10.7 | 0.737 |
| `dev-scan-medium150` | 150 | 7.9 | 0.301 |

Accuracy holds to about 10 pixels and falls apart below, so fair starts at 10. Of the library's
83 scores this rates 50 good, 27 fair and 6 poor (Time, Viva La Vida, goldenhour, Can't Sleep,
Winter Wonderland, and Ndikhokhele Bawo, which lost a page).

**What good means.** Five typeset choir PDFs with their MuseScore originals as ground truth (run
`musescore-1`; `eval/corpus/real/musescore/`, not committed) scored 0.934 onset+pitch F1
(0.868-0.994) but only 0.630 lyric accuracy (0.504-0.741). `eval/singer_report.py` scores each
singer: the notes are mostly right, but in River from bar 14 and God Rest Ye from bar 68 a bar
read a beat long shifts everything after it, and words per singer ranged from 0.07 to 0.88.
Hence good's note: "the notes are usually right, but check the words".

**Enlarging poor scans.** A 150 DPI scan holds less detail than the engine needs, but the engine
also reads the detail it has far worse at that size. Enlarged before reading
(`upscale_scans.py --spacing 20`) to 20 pixels between staff lines:

| scans | as scanned | resized (Lanczos, paper made white) | the video enlarger |
| --- | --- | --- | --- |
| 150 DPI (7.9) | 0.301 | 0.697 | 0.661 |
| 200 DPI (10.7) | 0.737 | 0.715 | 0.715 |

The video enlarger was trained on blur from video compression, not scan damage, and did no
better than resizing; at 200 DPI the pages were too large for it to run at all, so both columns
are the same resize. The reader now enlarges any scanned page whose staff lines sit under 10
pixels apart to 20 apart, by resizing, before reading it (`omr/audiveris.py`, `scan_image`).
Through the reader itself, the 150 DPI scans first scored 0.523 (run `dev-scan-medium150-auto`):
the reader rendered each page at its image's resolution and enlarged that, and the rendering,
two pixels taller than the image, resampled it enough to smear flags, beams and dots. Pitches
held (pitch sequence F1 0.87 on piece 629) while rhythm fell apart (durations 0.99 to 0.30). A
page that is one upright image filling the page is now enlarged from the image's own pixels, and
the reader scores 0.689 (run `dev-scan-medium150-auto2`), the same as the enlarged copies on
every piece but one. The grade still says poor: enlarging recovers what the engine missed, not
what the scan lost.

Not fixed: Time's pages 13 and 19 crash the engine (a NullPointerException in `StackRhythm`)
at any size, and reading them a system at a time rescued only the top systems, badly.

## Training Audiveris's classifier (2026-10-18)

Findings from building the training pipeline, since the spec assumed otherwise:

- Audiveris 5.11 has **no DL4J and no GPU path**. Its shape classifier is a small neural net in
  plain Java (`PoorManAlgebra`, `res/basic-classifier.zip` in the jar). Training 667 samples for
  20 epochs takes about 4 seconds on CPU.
- `-batch -sample <book.omr>` exports labelled symbols headless, as `<book>-samples.zip`. It
  *appends* to any repository already beside the book, so harvesting must delete it first.
- Training itself is not headless: `BasicClassifier.train()` plots progress through Audiveris's
  Swing application, so a display is needed. `java/.../HeadlessTrainer.java` starts Audiveris's
  own Trainer application and trains inside it; under WSL, WSLg supplies the display.
- A trained model lands in `~/.config/AudiverisLtd/audiveris/train/basic-classifier.zip`, which
  Audiveris silently prefers over the shipped one for **every** later run, evaluations included.
  That is why `shasheetreader-train run` archives, measures and rolls back automatically.
- The repository Audiveris trains on is larger than what we contribute: 124 harvested samples
  became 667, the rest being its own font-generated samples.

Scale, measured on the held-out run: only 2 of 14 pieces clear the F1 0.98 gate, giving 124
samples. That is far too few to beat a model trained on Audiveris's full repository, so the first
real candidate should come from the synthetic corpus, where pages score about 0.99 and can be
generated in bulk.

## Running oemer 0.1.8 (for any future re-test)

- Use its own venv (its dependencies conflict with ours), pinning `onnxruntime==1.19.2` (newer versions
  reject its model: "pads must not contain negative values") and `opencv-python<5` (OpenCV 5
  changed the `HoughLinesP` output shape, which crashes `oemer.bbox.find_lines`).
- Stock oemer needs more than 2 GB per page because it hard-codes inference `batch_size=16`. Calling
  `oemer.ete.main()` after patching `ete.inference` to `batch_size=2`, and creating onnxruntime
  sessions with `enable_cpu_mem_arena=False`, cut the peak to about 1.6 GB. Render DPI does not
  matter: pages are resized to about 3.7 MP internally.

## Caveats

- Engraving coverage so far: Verovio (synthetic) and LilyPond (Mutopia). Sibelius, Finale,
  MuseScore and Dorico PDFs, divisi, solos and tuplets are still untested. CPDL hosts many of
  these but blocks automated downloads.
- Audiveris is AGPL-3.0. Running it unmodified as a subprocess is fine. If we ever patch it (for
  example, its part collation), the modified source must be offered to users of the web service.
