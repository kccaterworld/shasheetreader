"""How well a score is likely to have been read: a grade and a sentence, for the library.

There is no ground truth for an upload, so the grade comes from what eval/RESULTS.md found
decides accuracy, not from guessing at the result:

- what was read: a digital score (MusicXML, MIDI) is not read from a picture at all; a typeset
  PDF reads best (notes right about nine times in ten, words less often); a scan loses with its
  resolution; a score video reads worst;
- for a scan, how far apart its staff lines are in its own pixels (`scan_spacing`), since
  resolution is the largest single factor and cannot be recovered after scanning;
- pages the engine failed on, whose music is missing.

Repaired bar lengths are left out on purpose: they do not predict accuracy (see
`omr.base.REPORTABLE`).
"""

from __future__ import annotations

from dataclasses import dataclass

from shasheetreader.omr.base import OmrResult, WarningKind

GRADES = ("digital", "good", "fair", "poor")
# Staff lines closer than this on a scan, in its own pixels, read poorly. On the Mutopia dev
# pieces scanned at 150 and 200 DPI, half the notes or fewer were right at 8 pixels (median F1
# 0.24) and most at 10-11 (0.81), about as many as on an ordinary scan. See eval/RESULTS.md,
# "Rating a score".
FAIR_SPACING = 10


@dataclass(frozen=True)
class Quality:
    grade: str  # one of GRADES
    note: str  # one or two plain sentences for whoever opens the score

    def as_dict(self) -> dict:
        return {"grade": self.grade, "note": self.note}


def rate(omr: OmrResult | None) -> Quality:
    """The grade of a reading; None for a score that was not read from pages (MusicXML, MIDI)."""
    if omr is None:
        return Quality(
            "digital", "Made in notation software, not read from a picture: nothing was misread."
        )
    kinds = {w.kind for w in omr.warnings}
    scanned = {w.page for w in omr.warnings if w.kind is WarningKind.SCANNED_PAGES}
    failed = {w.page for w in omr.warnings if w.kind is WarningKind.PAGE_FAILED}
    spacing = omr.scan_spacing
    if WarningKind.VIDEO in kinds:
        grade = "poor"
        note = (
            "Read from a score video, whose pictures are small and blurred: "
            "expect wrong notes, rhythms and words."
        )
    elif scanned and len(scanned) * 2 >= max(omr.pages, 1):
        apart = None if spacing is None else round(spacing)  # whole pixels, as the note says
        if apart is not None and apart < FAIR_SPACING:
            grade = "poor"
            note = (
                f"Read from a low-resolution scan (staff lines {apart} pixels apart; "
                "a good scan has 20 or more): expect wrong notes, rhythms and words."
            )
        else:
            grade, note = "fair", "Read from a scan: expect some wrong notes and words."
    else:
        grade = "good"
        note = "Read from a typeset PDF: the notes are usually right, but check the words."
    if failed:
        grade = GRADES[min(GRADES.index(grade) + 1, len(GRADES) - 1)]
        n = len(failed)
        note += (
            f" {n} page{'' if n == 1 else 's'} could not be read, so "
            f"{'its' if n == 1 else 'their'} music is missing."
        )
    return Quality(grade, note)
