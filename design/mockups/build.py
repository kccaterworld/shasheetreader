"""Build the player-page style mockups (spec §9.3) as self-contained HTML files.

Each mockup is the same page — template.html — dressed by one stylesheet in themes/. The score
is a real Verovio engraving of Bach's chorale BWV 101.7 (public domain) from the synthetic
corpus, with every staff tagged by voice and every measure by index so the themes can colour
voices and the shared script can move a cursor and highlight warned measures. The note counts,
file names and warning are what the real pipeline produces for this piece.

Usage: uv run --group eval python design/mockups/build.py
"""

from __future__ import annotations

import re
from pathlib import Path

import verovio

HERE = Path(__file__).parent
ROOT = HERE.parents[1]
SOURCE = ROOT / "eval/corpus/synthetic/bwv101_7_open.musicxml"

THEMES = {
    "nocturne": (
        "Nocturne",
        "Concert hall at night: warm black, cream paper, gold.",
        "family=Cormorant+Garamond:ital,wght@0,500;0,600;1,500&family=Inter:wght@400;500;600",
    ),
    "studio": (
        "Studio",
        "A recording console: graphite, neon voices, channel strips.",
        "family=Space+Grotesk:wght@400;500;700&family=JetBrains+Mono:wght@400;600",
    ),
    "folio": (
        "Folio",
        "Editorial print: paper, ink and one vermilion accent.",
        "family=Fraunces:opsz,wght@9..144,400;9..144,600;9..144,800"
        "&family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500",
    ),
    "chorus": (
        "Chorus",
        "Bright and friendly: soft gradients, big touch targets.",
        "family=Outfit:wght@400;500;600;700",
    ),
}

VOICES = [("Soprano", 50), ("Alto", 54), ("Tenor", 51), ("Bass", 52)]
FILE_STEM = "Chorale_BWV1017"


def render_score(page_width: int = 2200, layout: str = "wide") -> str:
    """One engraving; the real app re-flows it with Verovio at the screen's width the same way."""
    tk = verovio.toolkit()  # a fresh toolkit per layout, so element ids differ between the two
    tk.setOptions(
        {
            "pageWidth": page_width,
            "pageHeight": 60000,
            "scale": 38,
            "adjustPageHeight": True,
            "header": "none",
            "footer": "none",
            "breaks": "auto",
            "pageMarginTop": 40,
            "pageMarginBottom": 20,
            "pageMarginLeft": 40,
            "pageMarginRight": 40,
            "lyricSize": 4.2,
            "svgViewBox": True,
            "svgRemoveXlink": True,
        }
    )
    if not tk.loadFile(str(SOURCE)):
        raise SystemExit(f"Verovio cannot read {SOURCE}")
    svg = tk.renderToSVG(1)
    out, measure, staff = [], -1, 0
    for chunk in re.split(r'(<g [^>]*class="(?:measure|staff)"[^>]*>)', svg):
        if chunk.startswith("<g") and 'class="measure"' in chunk:
            measure, staff = measure + 1, 0
            chunk = chunk.replace('class="measure"', f'data-m="{measure}" class="measure"', 1)
        elif chunk.startswith("<g") and 'class="staff"' in chunk:
            staff += 1
            chunk = chunk.replace('class="staff"', f'data-voice="{staff}" class="staff"', 1)
        out.append(chunk)
    svg = re.sub(r"<\?xml[^>]*>\s*", "", "".join(out))
    return svg.replace("<svg ", f'<svg data-layout="{layout}" ', 1)


def voice_rows() -> str:
    rows = []
    for i, (name, notes) in enumerate(VOICES, start=1):
        checked = " checked" if i == 1 else ""
        rows.append(f"""
      <div class="voice{" featured" if i == 1 else ""}" data-v="{i}" style="--vc: var(--v{i})">
        <div class="voice-id">
          <span class="swatch"></span>
          <div class="voice-name"><strong>{name}</strong><small>{notes} notes</small></div>
          <div class="meter" aria-hidden="true"><i></i></div>
        </div>
        <div class="voice-buttons">
          <button class="tog mute" data-mute title="Mute {name}">M</button>
          <button class="tog solo" data-solo title="Solo {name}">S</button>
          <label class="feature" title="Feature {name} in the practice mix">
            <input type="radio" name="feature" value="{i}"{checked}><span>Feature</span>
          </label>
        </div>
        <label class="ctl vol"><span>Volume</span><input type="range" min="0" max="100" value="{100 if i == 1 else 60}" data-vol></label>
        <label class="ctl pan"><span>Pan</span><input type="range" min="-50" max="50" value="{0 if i == 1 else (-25 if i % 2 else 25)}" data-pan></label>
      </div>""")  # noqa: E501
    return "".join(rows)


def download_rows() -> str:
    rows = []
    for i, (name, _) in enumerate(VOICES, start=1):
        rows.append(f"""
        <li style="--vc: var(--v{i})">
          <span class="swatch"></span><span class="dl-name">{name}</span>
          <a href="#" class="dl" download title="{FILE_STEM}_{name}.mid">Alone</a>
          <a href="#" class="dl" download title="{FILE_STEM}_{name}_predominant.mid">Practice mix</a>
        </li>""")  # noqa: E501
    return "".join(rows)


def main() -> None:
    svg = render_score() + render_score(1000, "narrow")
    template = (HERE / "template.html").read_text()
    base = (HERE / "base.css").read_text()
    script = (HERE / "mock.js").read_text()
    for key, (name, blurb, fonts) in THEMES.items():
        css = HERE / "themes" / f"{key}.css"
        if not css.exists():
            continue
        theme = css.read_text()
        others = " ".join(
            f'<a href="{k}.html"{" aria-current=page" if k == key else ""}>{v[0]}</a>'
            for k, v in THEMES.items()
        )
        page = (
            template.replace("{{THEME_NAME}}", name)
            .replace("{{THEME_KEY}}", key)
            .replace("{{THEME_BLURB}}", blurb)
            .replace("{{FONTS}}", f"https://fonts.googleapis.com/css2?{fonts}&display=swap")
            .replace("{{STYLE}}", base + "\n" + theme)
            .replace("{{SWITCHER}}", others)
            .replace("{{VOICES}}", voice_rows())
            .replace("{{DOWNLOADS}}", download_rows())
            .replace("{{FILE_STEM}}", FILE_STEM)
            .replace("{{SCORE}}", svg)
            .replace("{{SCRIPT}}", script)
        )
        (HERE / f"{key}.html").write_text(page)
        print(f"wrote {key}.html ({len(page) // 1024} KB)")


if __name__ == "__main__":
    main()
