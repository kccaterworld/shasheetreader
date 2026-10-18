# Scanned scores

Drop scanned or photocopied choir PDFs here, one folder per piece or just the PDFs. They are
gitignored: scans are usually someone else's copyright, and they would also distort the dev/test
numbers, which assume ground truth.

There is no MIDI or MusicXML to score against, so judge a run with:

```bash
uv run --group eval python eval/run_engines.py --corpus eval/corpus/scans --out eval/runs/scans-1
uv run --group eval python eval/scan_report.py eval/runs/scans-1
```

That reports survival, time, memory, structure found, and the share of measures whose voices do
not fill the bar — which is wrong whatever the correct notes are.

To make a scan *measurable*, open the PDF in MuseScore, correct it by hand, save as MusicXML next
to the PDF with the same stem, and it joins the scored corpus like any other piece.
