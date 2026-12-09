"""«Om spesifikasjonen» viser spesifikasjonens egne datoer, ikke datasettets fra Geonorge."""
from __future__ import annotations

import unittest
from pathlib import Path

from md.product_specification import (
    _format_date,
    _stringify,
    build_context,
    render_product_specification,
)

TEMPLATE = Path(__file__).resolve().parents[1] / "data" / "template" / "ps.md.hbs"


class SpecificationDateTests(unittest.TestCase):
    def setUp(self) -> None:
        # Datasettets datoer fra Geonorge — skal IKKE havne under «Om spesifikasjonen».
        self.psdata = {
            "identificationSection": {
                "title": "Testdatasett",
                "date": {"creation": "2001-01-01", "revision": "2002-02-02"},
            }
        }

    def _render(self, context: dict) -> str:
        return render_product_specification(TEMPLATE.read_text(encoding="utf-8"), context)

    def _om_spesifikasjonen(self, context: dict) -> str:
        return self._render(context).split("## Om spesifikasjonen", 1)[1].split("## ", 1)[0]

    def test_uses_created_and_updated(self) -> None:
        context = build_context(self.psdata, updated="2026-03-04", created="2025-11-12")
        self.assertEqual(
            context["specificationDate"], {"creation": "2025-11-12", "revision": "2026-03-04"}
        )
        section = self._om_spesifikasjonen(context)
        self.assertIn("**Opprettet dato:** 12.11.2025", section)
        self.assertIn("**Endret dato:** 04.03.2026", section)
        self.assertNotIn("01.01.2001", section)
        self.assertNotIn("02.02.2002", section)

    def test_missing_created_does_not_fall_back_to_geonorge(self) -> None:
        context = build_context(self.psdata, updated="2026-03-04")
        self.assertEqual(context["specificationDate"], {"revision": "2026-03-04"})
        self.assertNotIn("01.01.2001", self._om_spesifikasjonen(context))

    def test_front_matter_keeps_iso_date(self) -> None:
        # build_github_pages leser `updated` fra front matter som ISO-dato.
        context = build_context(self.psdata, updated="2026-03-04", created="2025-11-12")
        front_matter = self._render(context).split("---", 2)[1]
        self.assertIn('updated: "2026-03-04"', front_matter)


class FormatDateTests(unittest.TestCase):
    def test_formats_plain_iso_dates(self) -> None:
        self.assertEqual(_format_date("2026-12-09"), "09.12.2026")
        self.assertEqual(_stringify({"metadataDate": "2026-12-09"}), "**Metadatadato**: 09.12.2026")

    def test_leaves_other_text_alone(self) -> None:
        for text in (
            "https://example.invalid/2026-12-09/fil.xsd",
            "Oppdatert 2026-12-09 etter revisjon",
            "2026-13-45",
            "12345",
        ):
            self.assertEqual(_format_date(text), text)


if __name__ == "__main__":
    unittest.main()
