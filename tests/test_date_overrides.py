"""Manuelt satte datoer for produktspesifikasjonen (dates.overrides.json)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from date_overrides import load_date_overrides  # noqa: E402
from scripts.assemble_product_spec import assemble_product_specification  # noqa: E402

TEMPLATE = PROJECT_ROOT / "data" / "template" / "ps.md.hbs"


class LoadDateOverridesTests(unittest.TestCase):
    def _load(self, content: str) -> dict[str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dates.overrides.json"
            path.write_text(content, encoding="utf-8")
            return load_date_overrides(path)

    def test_missing_file(self) -> None:
        self.assertEqual(load_date_overrides(Path("/finnes/ikke/dates.overrides.json")), {})

    def test_valid_dates(self) -> None:
        self.assertEqual(
            self._load(json.dumps({"version": 1, "created": "2019-05-01", "updated": "2024-11-15"})),
            {"created": "2019-05-01", "updated": "2024-11-15"},
        )

    def test_only_one_date(self) -> None:
        self.assertEqual(self._load(json.dumps({"version": 1, "updated": "2024-11-15"})), {"updated": "2024-11-15"})

    def test_invalid_and_blank_dates_are_dropped(self) -> None:
        self.assertEqual(
            self._load(json.dumps({"created": "2019-13-40", "updated": "  "})), {}
        )
        self.assertEqual(self._load(json.dumps({"created": "15.11.2024"})), {})

    def test_invalid_json(self) -> None:
        self.assertEqual(self._load("{ikke json"), {})


class AssembleUsesDateOverridesTests(unittest.TestCase):
    def _assemble(self, overrides: dict | None) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            spec = Path(tmp)
            psdata = spec / "psdata_test.json"
            psdata.write_text(json.dumps({"identificationSection": {"title": "Test"}}), encoding="utf-8")
            if overrides is not None:
                (spec / "dates.overrides.json").write_text(json.dumps(overrides), encoding="utf-8")
            out = spec / "index.md"
            assemble_product_specification(
                psdata,
                template_path=TEMPLATE,
                output_path=out,
                feature_catalogue_markdown=None,
                feature_catalogue_uml=None,
                feature_catalogue_png=None,
                xmi_feature_catalogue_markdown=None,
                xmi_feature_catalogue_uml=None,
                xmi_feature_catalogue_png=None,
                updated="2026-03-04",
                created="2025-11-12",
            )
            return out.read_text(encoding="utf-8")

    def test_automatic_dates_without_overrides(self) -> None:
        text = self._assemble(None)
        self.assertIn("**Opprettet dato:** 12.11.2025", text)
        self.assertIn("**Endret dato:** 04.03.2026", text)

    def test_overrides_win(self) -> None:
        text = self._assemble({"version": 1, "created": "2019-05-01", "updated": "2024-11-15"})
        self.assertIn("**Opprettet dato:** 01.05.2019", text)
        self.assertIn("**Endret dato:** 15.11.2024", text)
        self.assertIn('updated: "2024-11-15"', text)

    def test_partial_override(self) -> None:
        text = self._assemble({"version": 1, "created": "2019-05-01"})
        self.assertIn("**Opprettet dato:** 01.05.2019", text)
        self.assertIn("**Endret dato:** 04.03.2026", text)


if __name__ == "__main__":
    unittest.main()
