"""«Om spesifikasjonen» viser spesifikasjonens egne datoer, ikke datasettets fra Geonorge."""
from __future__ import annotations

import unittest
from pathlib import Path

from md.product_specification import build_context, render_product_specification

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

    def _om_spesifikasjonen(self, context: dict) -> str:
        rendered = render_product_specification(TEMPLATE.read_text(encoding="utf-8"), context)
        return rendered.split("## Om spesifikasjonen", 1)[1].split("## ", 1)[0]

    def test_uses_created_and_updated(self) -> None:
        context = build_context(self.psdata, updated="2026-03-04", created="2025-11-12")
        self.assertEqual(
            context["specificationDate"], {"creation": "2025-11-12", "revision": "2026-03-04"}
        )
        section = self._om_spesifikasjonen(context)
        self.assertIn("**Opprettet dato:** 2025-11-12", section)
        self.assertIn("**Endret dato:** 2026-03-04", section)
        self.assertNotIn("2001-01-01", section)
        self.assertNotIn("2002-02-02", section)

    def test_missing_created_does_not_fall_back_to_geonorge(self) -> None:
        context = build_context(self.psdata, updated="2026-03-04")
        self.assertEqual(context["specificationDate"], {"revision": "2026-03-04"})
        self.assertNotIn("2001-01-01", self._om_spesifikasjonen(context))


if __name__ == "__main__":
    unittest.main()
