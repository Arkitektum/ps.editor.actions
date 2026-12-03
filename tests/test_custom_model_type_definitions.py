"""The web editor stores datatype/codelist definitions as entries with "kind" in
feature_types.json. They are not feature types: the generators read the copies carried by
the attributes that use them."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = PROJECT_ROOT / "scripts"
for p in (PROJECT_ROOT, SCRIPTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import scripts.generate_product_spec as product_spec  # noqa: E402
import run_shapechange  # noqa: E402

MODEL = [
    {
        "name": "Bygning",
        "description": "En bygning.",
        "attributes": [
            {
                "name": "adresse",
                "type": "Adresse",
                "cardinality": "1",
                "description": "Adressen.",
                "typeDescription": "En adresse.",
                "attributes": [{"name": "gate", "type": "CharacterString", "cardinality": "1"}],
            }
        ],
    },
    {
        "kind": "datatype",
        "name": "Adresse",
        "description": "En adresse.",
        "attributes": [{"name": "gate", "type": "CharacterString", "cardinality": "1"}],
    },
    {"kind": "codelist", "name": "Bruk", "description": "Bruk.", "valueDomain": {"listedValues": []}},
]


class TypeDefinitionEntriesTest(unittest.TestCase):
    def test_custom_model_loader_drops_definitions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "m.feature_types.json"
            path.write_text(json.dumps(MODEL), encoding="utf-8")
            loaded = product_spec._load_feature_types_from_file(str(path), "test")
        self.assertEqual([ft["name"] for ft in loaded], ["Bygning"])
        self.assertEqual(loaded[0]["attributes"][0]["attributes"][0]["name"], "gate")

    def test_shapechange_loader_drops_definitions(self) -> None:
        loaded = run_shapechange._feature_types_from_data(MODEL)
        self.assertEqual([ft["name"] for ft in loaded], ["Bygning"])


if __name__ == "__main__":
    unittest.main()
