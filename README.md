# shasheetreader

Turns choral sheet-music PDFs into per-voice rehearsal tracks (isolated and part-predominant
MIDI, plus in-browser playback). See [the spec](choral_pdf_to_midi_agent_spec.md) for the full
design and [eval/README.md](eval/README.md) for the OMR evaluation setup.

**Status:** Milestone 1 (OMR). Audiveris was chosen over oemer
([eval/RESULTS.md](eval/RESULTS.md)), and post-processing repairs its common errors.

## Accuracy

Mean exact onset+pitch F1 against ground truth (goal: at least 0.85). Details and history are in
[eval/RESULTS.md](eval/RESULTS.md).

| corpus | pieces | F1 |
| --- | --- | --- |
| Mutopia dev (LilyPond engravings) | 21 | 0.890 |
| Mutopia held-out test | 13 | 0.855 |
| Synthetic (Verovio-engraved Bach chorales) | 9 | 0.987 |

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
| 2026-10-17 | test-backend (run via the pipeline's OMR backend) | pdfResolution=400 | 14 / 24 | 25.5 | 21.6–38.2 | 25.8 | 1122 / 1715 | 0.12 |
| 2026-10-17 | dev-dpi400, test-dpi400 | pdfResolution=400 | 37 / 67 | 26.0 | 20.9–35.4 | 26.7 | 1164 / 1770 | 0.10 |
| 2026-10-17 | mutopia-2 | defaults (300 DPI) | 38 / 87 | 14.7 | 11.3–24.1 | 18.1 | 1055 / 1716 | 0.08 |

Machine for these rows: Intel i7-10700K (16 threads), WSL2 with about 7.7 GB of RAM, and each
engine run capped at 2 GB. The free Hugging Face Space (2 vCPU) will be slower; add its numbers
once deployed.

400 DPI is the current setting. It costs about 75% more time per page than 300 DPI, but it is
needed for accuracy: dev F1 rose from 0.48 to 0.56 before any repairs.

## Development

```bash
uv sync --group eval        # Python 3.12 via uv
uv run pytest               # unit tests
uv run ruff check && uv run ruff format --check
```

Audiveris and its OCR languages go in `tools/` and `~/.config/AudiverisLtd/` (see
[eval/README.md](eval/README.md)).
