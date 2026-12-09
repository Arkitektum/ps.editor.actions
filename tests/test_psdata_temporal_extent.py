"""Tidsmessig utstrekning vises bare når Geonorge-metadata oppgir gyldighetsperiode."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from geonorge.psdata import build_psdata  # noqa: E402

BASE = {
    "NorwegianTitle": "Testprodukt",
    # Publiserings-/oppdateringsdato skal ikke gi tidsmessig utstrekning.
    "DatePublished": "2001-01-01T00:00:00",
    "DateUpdated": "2002-02-02T00:00:00",
}


def _temporal(metadata: dict) -> object:
    extent = build_psdata("", metadata)["identificationSection"].get("extent") or {}
    return extent.get("temporalElement")


class TemporalExtentTests(unittest.TestCase):
    def test_absent_without_valid_dates(self) -> None:
        self.assertIsNone(_temporal(BASE))

    def test_both_valid_dates(self) -> None:
        metadata = {
            **BASE,
            "DateMetadataValidFrom": "2020-01-01T00:00:00",
            "DateMetadataValidTo": "2030-12-31T00:00:00",
        }
        self.assertEqual(
            _temporal(metadata),
            {"timePeriod": {"beginPosition": "2020-01-01", "endPosition": "2030-12-31"}},
        )

    def test_only_valid_from(self) -> None:
        metadata = {**BASE, "DateMetadataValidFrom": "2020-01-01T00:00:00"}
        self.assertEqual(_temporal(metadata), {"timePeriod": {"beginPosition": "2020-01-01"}})

    def test_only_valid_to(self) -> None:
        metadata = {**BASE, "DateMetadataValidTo": "2030-12-31"}
        self.assertEqual(_temporal(metadata), {"timePeriod": {"endPosition": "2030-12-31"}})


if __name__ == "__main__":
    unittest.main()
