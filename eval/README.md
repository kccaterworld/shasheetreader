# OMR engine evaluation (Milestone 1)

Measures OMR accuracy on choral PDFs with known-correct MusicXML. Audiveris was chosen over oemer;
see [RESULTS.md](RESULTS.md), which also records what it took to run oemer, in case a newer
version is worth re-testing.

## Setup

Python tooling (from repo root):

```bash
uv sync --group eval
```

### Audiveris 5.11.0

The .deb bundles its own Java runtime. Extract it instead of installing system-wide:

```bash
mkdir -p tools/downloads/audiveris tools/audiveris
curl -sSLf -o tools/downloads/audiveris/audiveris.deb \
  https://github.com/Audiveris/audiveris/releases/download/5.11.0/Audiveris-5.11.0-ubuntu24.04-x86_64.deb
dpkg-deb -x tools/downloads/audiveris/audiveris.deb tools/audiveris
```

Audiveris ships with no OCR languages. Without them, staff labels and lyrics are not read at all.
Install Tesseract data from the regular `tessdata` repo:

```bash
D=~/.config/AudiverisLtd/audiveris/tessdata; mkdir -p $D
for l in eng lat deu; do
  curl -sSLf -o $D/$l.traineddata https://github.com/tesseract-ocr/tessdata/raw/main/$l.traineddata
done
```

## Running

```bash
uv run --group eval python eval/make_synthetic.py --count 3   # eval/corpus/synthetic/
uv run --group eval python eval/fetch_mutopia.py --download    # eval/corpus/mutopia/
uv run --group eval python eval/run_engines.py --mem 2G        # eval/runs/<timestamp>/
uv run --group eval python eval/score_runs.py eval/runs/<timestamp>
```

`run_engines.py` calls the same `AudiverisBackend` the web pipeline uses, so a run exercises the
engine settings, the post-processing repairs and the warning list exactly as a real upload would.
`--split dev|test` restricts the corpus, `--constant K=V` overrides an engine setting, and `--mem`
sets the memory cap.

Each piece gets a folder under `eval/runs/<id>/audiveris/<piece>/`:

| file | what it is |
| --- | --- |
| `score.corrected.musicxml` | post-processed MusicXML — the only file scored |
| `score.mxl` | Audiveris's raw export, before repairs |
| `score.omr` | Audiveris book: staves, clefs, interline, binarized pages |
| `audiveris.log` | engine stdout/stderr, parsed for warnings |
| `run.json` | exit code, wall seconds, peak MB, pages, warnings, repair summary |

Re-running the repairs on existing engine output takes seconds, no engine needed:
`uv run --group eval python eval/repostprocess.py eval/runs/<id>` rewrites every
`score.corrected.musicxml` in place, then score the run again.

After a run, add its timing row to the Performance table in the top-level README:
`uv run --group eval python eval/perf_summary.py eval/runs/<timestamp>`.

Every engine call runs in a `systemd-run --user --scope` with a hard memory cap. WSL here has about 7.7 GB,
and an uncapped engine run once exhausted it and crashed the editor.

## Looking into a bad score

```bash
uv run --group eval python eval/error_breakdown.py eval/runs/<id> --split dev   # pitch/timing/missing
uv run --group eval python eval/diagnose.py eval/runs/<id>/audiveris/<piece>    # where time drifts
```

## Corpus

- `corpus/synthetic/`: generated from music21's public-domain Bach chorales. Each chorale comes in
  three layouts (open SATB, closed SATB, SATB + piano), with exact ground truth. Regenerable, so not committed.
- `corpus/mutopia/`: 38 LilyPond-engraved choral pieces from Mutopia (`fetch_mutopia.py`). Ground
  truth is LilyPond's own MIDI, so scoring compares whole-piece note events, not measures or voices.
  `split.json` fixes the dev/test split (`sha1(id) % 3 == 0` is test; never tune on test) and lists
  pieces out of scope. Pieces whose `.ly` uses `unfoldRepeats` get no ground truth: their MIDI
  plays repeats the engraving only marks.
- `corpus/cpdl/`: CPDL scores downloaded by hand (PDF + MusicXML with the same stem). CPDL blocks
  automated downloads.
- `corpus/user/`: the owner's own choir PDFs (gitignored). Engine metrics only, unless a
  `<stem>.musicxml` ground truth sits next to the PDF.
- `corpus/scans/`: scanned or photocopied scores, kept apart because scan support is a later milestone.
- `corpus/mutopia-video-<profile>/`: Mutopia pieces made into score videos (`make_videos.py make`),
  page by page or as spreads, at a set staff size in pixels, with fades, a title card and, in
  `i4-marked`, a watermark and a playhead. `make_videos.py pages` finds the pages in them with the
  app's own code and writes `corpus/mutopia-video-<profile>[-t<target>][-plain][-<tag>]-pdf/`, which
  `run_engines.py` reads like any corpus; it also checks that every piece comes back with all its
  pages. `--plain` enlarges by interpolation only, without the trained enlarger. Regenerable, so
  not committed.
- `corpus/sr-sources/`, `corpus/sr-pairs/`: training data for the app's enlarger
  (`src/shasheetreader/video/enlarger.onnx`). `make_sr_data.py sources` engraves Bach chorales
  with Verovio and fetches Mutopia vocal pieces, none of them eval pieces; `make_sr_data.py pairs`
  makes each page small, H.264-compressed and sometimes watermarked, beside the same page sharp
  at five times the size. `train_sr.py` trains on them (`uv run --group eval --group sr`, a GPU
  helps) and exports the ONNX model the app runs on the CPU. Regenerable, so not committed.

## Metrics (see `mxl_notes.py`)

Staves are matched by top-to-bottom index and measures by sequential index:

- `onset_pitch_f1`: notes matching on (measure, staff, onset, pitch).
- `pitch_only_f1`: per (measure, staff) pitch multisets, which separates pitch errors from rhythm errors.
- `duration_acc`: share of matched notes with the correct duration.
- `voice_acc`: each output (staff, voice) is mapped to its majority ground-truth voice, then the share of
  matched notes in the right voice is measured. Merging two voices into one is penalized.
- `lyric_acc`: share of ground-truth syllables found at the same (staff, measure, onset), regardless of
  voice. Letters only, case-insensitive.
