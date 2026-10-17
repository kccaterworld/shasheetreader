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
uv run --group eval python eval/run_engines.py --mem 2G        # eval/runs/<timestamp>/
uv run --group eval python eval/score_runs.py eval/runs/<timestamp>
```

After a run, add its timing row to the Performance table in the top-level README:
`uv run --group eval python eval/perf_summary.py eval/runs/<timestamp>`.

Every engine call runs in a `systemd-run --user --scope` with a hard memory cap. WSL here has about 7.7 GB,
and an uncapped engine run once exhausted it and crashed the editor.

## Corpus

- `corpus/synthetic/`: generated from music21's public-domain Bach chorales. Each chorale comes in
  three layouts (open SATB, closed SATB, SATB + piano), with exact ground truth. Regenerable, so not committed.
- `corpus/cpdl/`: CPDL scores downloaded by hand (PDF + MusicXML with the same stem). CPDL blocks
  automated downloads.
- `corpus/user/`: the owner's own choir PDFs (gitignored). Engine metrics only, unless a
  `<stem>.musicxml` ground truth sits next to the PDF.
- `corpus/scans/`: scanned or photocopied scores, kept apart because scan support is a later milestone.

## Metrics (see `mxl_notes.py`)

Staves are matched by top-to-bottom index and measures by sequential index:

- `onset_pitch_f1`: notes matching on (measure, staff, onset, pitch).
- `pitch_only_f1`: per (measure, staff) pitch multisets, which separates pitch errors from rhythm errors.
- `duration_acc`: share of matched notes with the correct duration.
- `voice_acc`: each output (staff, voice) is mapped to its majority ground-truth voice, then the share of
  matched notes in the right voice is measured. Merging two voices into one is penalized.
- `lyric_acc`: share of ground-truth syllables found at the same (staff, measure, onset), regardless of
  voice. Letters only, case-insensitive.
