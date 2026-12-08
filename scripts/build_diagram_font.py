"""Bygg fontutdraget som EA-diagrammene (xmi/diagrams.py) bygger inn i SVG-ene.

Engangsverktøy — resultatet ligger i ``xmi/fonts/`` og trengs ikke ved kjøring. Kjør
på nytt bare hvis tegnsettet eller kildefonten skal endres:

    uv run --with fonttools --with brotli python scripts/build_diagram_font.py \
        --source-dir /usr/share/fonts/truetype/crosextra

Kilden er Carlito (metrisk kompatibel med Calibri, som Enterprise Architect bruker),
f.eks. Ubuntu-pakken ``fonts-crosextra-carlito``. Carlito er lisensiert under SIL OFL
1.1 med «Reserved Font Name "Carlito"». Et utdrag er en endret versjon, så det får et
eget familienavn (``PsDiagramSans``) og lisensen følger med (``xmi/fonts/OFL.txt``).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont

FAMILY = "PsDiagramSans"
STYLES = {
    # stil → (Carlito-fil, CSS font-weight, CSS font-style)
    "Regular": ("Carlito-Regular.ttf", "normal", "normal"),
    "Bold": ("Carlito-Bold.ttf", "bold", "normal"),
    "Italic": ("Carlito-Italic.ttf", "normal", "italic"),
    "BoldItalic": ("Carlito-BoldItalic.ttf", "bold", "italic"),
}
# Basic Latin, Latin-1, Latin Extended-A (samisk, tysk, polsk …), typografiske tegn,
# guillemets («»), tankestrek, ellipse, piler og ≤/≥ som brukes i SOSI-modeller.
UNICODES = (
    list(range(0x20, 0x7F))
    + list(range(0xA0, 0x180))
    + [0x2013, 0x2014, 0x2018, 0x2019, 0x201A, 0x201C, 0x201D, 0x201E,
       0x2022, 0x2026, 0x2190, 0x2192, 0x2264, 0x2265]
)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "xmi" / "fonts"


def _rename(font: TTFont, style: str) -> None:
    """Bytt familienavnet (OFL: reservert navn kan ikke brukes på endrede versjoner)."""
    name = font["name"]
    full = FAMILY if style == "Regular" else f"{FAMILY} {style}"
    ps = f"{FAMILY}-{style}"
    sub = {"Regular": "Regular", "Bold": "Bold", "Italic": "Italic", "BoldItalic": "Bold Italic"}[style]
    for rec in list(name.names):
        if rec.nameID in (1, 16):
            name.setName(FAMILY, rec.nameID, rec.platformID, rec.platEncID, rec.langID)
        elif rec.nameID in (2, 17):
            name.setName(sub, rec.nameID, rec.platformID, rec.platEncID, rec.langID)
        elif rec.nameID == 4:
            name.setName(full, 4, rec.platformID, rec.platEncID, rec.langID)
        elif rec.nameID == 6:
            name.setName(ps, 6, rec.platformID, rec.platEncID, rec.langID)
        elif rec.nameID == 3:
            name.setName(f"{ps};subset", 3, rec.platformID, rec.platEncID, rec.langID)


def _metrics(font: TTFont) -> dict[str, int]:
    cmap = font.getBestCmap()
    hmtx = font["hmtx"]
    return {
        chr(cp): hmtx[cmap[cp]][0]
        for cp in UNICODES
        if cp in cmap
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--source-dir", type=Path, required=True)
    args = parser.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    options = subset.Options()
    options.flavor = "woff2"
    options.layout_features = ["kern"]
    options.hinting = False
    options.desubroutinize = True
    options.name_IDs = ["*"]
    options.name_languages = ["*"]

    metrics: dict[str, object] = {"family": FAMILY, "styles": {}}
    copyright_line = ""
    for style, (filename, weight, css_style) in STYLES.items():
        font = TTFont(args.source_dir / filename)
        copyright_line = copyright_line or font["name"].getDebugName(0) or ""
        sub = subset.Subsetter(options)
        sub.populate(unicodes=UNICODES)
        sub.subset(font)
        _rename(font, style)
        out = OUT / f"{FAMILY}-{style}.woff2"
        font.flavor = "woff2"
        font.save(out)
        metrics["styles"][style] = {  # type: ignore[index]
            "file": out.name,
            "weight": weight,
            "style": css_style,
            "unitsPerEm": font["head"].unitsPerEm,
            "ascender": font["hhea"].ascent,
            "descender": font["hhea"].descent,
            "advances": _metrics(font),
        }
        print(f"{out.relative_to(ROOT)}: {out.stat().st_size} bytes")

    (OUT / "metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    print(f"{(OUT / 'metrics.json').relative_to(ROOT)}")
    print(f"Kildefontens copyright: {copyright_line}")


if __name__ == "__main__":
    main()
