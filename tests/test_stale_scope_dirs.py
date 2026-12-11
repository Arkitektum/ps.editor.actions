"""Renamed or removed scopes must not leave old deliverables behind."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import scripts.generate_product_spec as product_spec


def _touch(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class StaleScopeDirTests(unittest.TestCase):
    def test_removes_old_scope_but_keeps_current_overrides_and_other_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            spec = Path(tmp) / "spec"
            # Old name of a renamed scope, with generated files, schemas and user overrides.
            old = spec / "omrader"
            _touch(old / "omrader_feature_catalogue.json")
            _touch(old / "omrader_feature_catalogue.gpkg")
            _touch(old / "objektkatalog.md")
            _touch(old / "schema" / "xsd" / "omrader.xsd")
            _touch(old / "omrader_feature_catalogue.overrides.json", "{}")
            # Removed scope without overrides.
            gone = spec / "innlesing"
            _touch(gone / "innlesing_feature_catalogue.json")
            _touch(gone / "innlesing_feature_catalogue.gpkg")
            # Current scope and an unrelated directory are left alone.
            current = spec / "omrader-flater"
            _touch(current / "omrader-flater_feature_catalogue.gpkg")
            _touch(current / "objektkatalog.md")
            other = spec / "bilder"
            _touch(other / "figur.png")
            _touch(spec / "psdata_spec.json")

            removed = product_spec._remove_stale_scope_dirs(spec, {"omrader-flater"})

            self.assertEqual(removed, [gone, old])
            self.assertFalse(gone.exists())
            self.assertEqual(
                sorted(p.name for p in old.rglob("*")),
                ["omrader_feature_catalogue.overrides.json"],
            )
            self.assertTrue((current / "omrader-flater_feature_catalogue.gpkg").is_file())
            self.assertTrue((other / "figur.png").is_file())
            self.assertTrue((spec / "psdata_spec.json").is_file())
            self.assertEqual(list(spec.glob("**/*.gpkg")), [current / "omrader-flater_feature_catalogue.gpkg"])

    def test_missing_spec_dir_is_a_no_op(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(product_spec._remove_stale_scope_dirs(Path(tmp) / "nope", set()), [])

    def test_scope_slug_matches_directory_naming(self) -> None:
        self.assertEqual(product_spec._scope_slug({"name": "Bopliktområder multiflater"}, 1), "bopliktomrader-multiflater")
        self.assertEqual(product_spec._scope_slug({}, 2), "scope-2")


if __name__ == "__main__":
    unittest.main()
