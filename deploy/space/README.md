---
title: shasheetreader
emoji: 🎼
colorFrom: green
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
short_description: Choral PDF scores to per-voice rehearsal tracks
---

# shasheetreader

Upload a choral score as a PDF. The site reads the music, finds each singer's line, and gives
you a player with the score, a mixer, and MIDI rehearsal tracks for every voice: your part alone,
or a practice mix with your part in front.

Recognition is automatic and can be wrong; listen through once before you rehearse. For scanned
scores, scan at 400 DPI or more. Uploaded files are deleted when you leave the page. If reading
fails, the PDF may be sent to the developer with an error report, and the page says so when it
happens.

This Space is deployed from its source repository; changes made here are overwritten.

## Credits

- [Audiveris](https://github.com/Audiveris/audiveris) (AGPL-3.0) reads the music. It runs
  unmodified, as a separate program.
- [Tesseract](https://github.com/tesseract-ocr/tessdata) language data (Apache-2.0) reads lyrics
  and labels.
- [Verovio](https://www.verovio.org) (LGPL-3.0) engraves the score in the browser.
- Space Grotesk and JetBrains Mono (SIL Open Font License 1.1).
- The image's build check reads *Das Lied* by L. Spohr from the
  [Mutopia Project](https://www.mutopiaproject.org/cgibin/piece-info.cgi?id=1828) (CC BY 3.0).
