# Player page mockups

Four styles for the player page (spec §9.3), to pick one from before building the frontend.
Open `index.html` in a browser; each mockup also opens on its own and works at phone width.

| file | style |
| --- | --- |
| `nocturne.html` | Concert hall at night: warm black, cream paper, gold |
| `studio.html` | Recording console: graphite, neon voices, channel strips with faders |
| `folio.html` | Editorial print: paper, ink, one vermilion accent |
| `chorus.html` | Bright and friendly: soft gradients, rounded cards, big touch targets |

They all share one page (`template.html`), one behaviour script (`mock.js`) and base styles
(`base.css`); each style is one file in `themes/`. The score is a real Verovio engraving of
Bach's chorale BWV 101.7 (public domain) from the synthetic corpus, rendered twice (wide for
desktop, narrow for phones). The note counts, file names and timing warning are what the
pipeline produces for that piece. There is no audio: the cursor walks the score at the chosen
tempo, with a visual count-in and click. Add `#beat=12` to a URL to park the cursor for
screenshots.

Rebuild after editing any of the sources:

```bash
uv run --group eval python design/mockups/build.py
```
