# PsDiagramSans

Fontutdrag som bygges inn i SVG-diagrammene fra `xmi/diagrams.py`, slik at diagrammene
ser like ut i alle nettlesere — også når de vises med `<img>`, der en SVG ikke får hente
fonter utenfra.

- **Kilde:** [Carlito](https://github.com/googlefonts/carlito) (metrisk kompatibel med
  Calibri, som Enterprise Architect bruker), fra Ubuntu-pakken `fonts-crosextra-carlito`.
- **Utdrag:** Latin, Latin-1, Latin Extended-A og noen typografiske tegn (`«»–…≤≥→`).
  Uten hinting, med kerning.
- **Navn:** Carlito har «Reserved Font Name» under SIL OFL 1.1, så utdraget heter
  `PsDiagramSans`.
- **Lisens:** SIL Open Font License 1.1, se [OFL.txt](OFL.txt).
- `metrics.json` har tegnbredder per stil og brukes til å måle tekst (linjebryting,
  boksbredder) uten avhengigheter ved kjøring.

Bygges på nytt med `scripts/build_diagram_font.py` (se docstringen der).
