"""Tests for reading only the data model of one scope (read_datamodel.py)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.read_datamodel import main, read_datamodel  # noqa: E402

_SCOPES = [
    {"name": "Innsyn", "url": "https://example.invalid/ogc", "generator": "ogc_feature_api"},
    {"name": "Datafangst", "url": "https://example.invalid/ogc2", "generator": "ogc_feature_api"},
]


def _model(name: str) -> list[dict]:
    return [
        {
            "name": name,
            "description": "",
            "attributes": [{"name": "navn", "type": "string", "cardinality": "1"}],
        }
    ]


class ReadDatamodelTests(unittest.TestCase):
    def test_writes_only_the_chosen_scope_catalogue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "produktspesifikasjon"
            with patch(
                "scripts.generate_product_spec.load_feature_types",
                side_effect=lambda url, **_: _model("B" if url.endswith("2") else "A"),
            ) as loader:
                path = read_datamodel(
                    _SCOPES, "datafangst", slug="Min spesifikasjon", output_dir=out
                )

            self.assertEqual(
                path, out / "min-spesifikasjon" / "datafangst" / "datafangst_feature_catalogue.json"
            )
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))[0]["name"], "B")
            loader.assert_called_once()
            # Ingen andre leveranser (markdown, UML, …) og ingen andre scopes.
            self.assertEqual(sorted(p.name for p in path.parent.iterdir()), [path.name])
            self.assertFalse((out / "min-spesifikasjon" / "innsyn").exists())

    def test_applies_description_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            scope_dir = out / "spec" / "innsyn"
            scope_dir.mkdir(parents=True)
            (scope_dir / "innsyn_feature_catalogue.overrides.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "featureTypes": {
                            "A": {
                                "description": "Redigert",
                                "attributes": {"navn": {"description": "Navnet"}},
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            with patch(
                "scripts.generate_product_spec.load_feature_types",
                return_value=_model("A"),
            ):
                path = read_datamodel(_SCOPES, "innsyn", slug="spec", output_dir=out)

            [ft] = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(ft["description"], "Redigert")
            self.assertEqual(ft["attributes"][0]["description"], "Navnet")

    def test_unknown_scope_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "innsyn, datafangst"):
                read_datamodel(_SCOPES, "ukjent", slug="spec", output_dir=Path(tmp))

    def test_cli_prints_the_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch(
                "scripts.generate_product_spec.load_feature_types",
                return_value=_model("A"),
            ), patch("builtins.print") as printed:
                code = main(
                    [
                        "--scopes", json.dumps(_SCOPES),
                        "--scope", "innsyn",
                        "--slug", "spec",
                        "--output-dir", tmp,
                    ]
                )
            self.assertEqual(code, 0)
            printed.assert_called_with(
                f"[paths] feature_catalogue_json={Path(tmp) / 'spec' / 'innsyn' / 'innsyn_feature_catalogue.json'}"
            )


if __name__ == "__main__":
    unittest.main()
