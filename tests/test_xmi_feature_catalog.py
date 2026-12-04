"""Tests for the SOSI XMI feature catalogue loader."""
from __future__ import annotations

import json
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory

from xmi.feature_catalog import load_feature_types_from_xmi

FIXTURE = Path(__file__).parent / "fixtures" / "simple_feature_catalog.xmi"
FIXTURE_XMI21 = Path(__file__).parent / "fixtures" / "simple_feature_catalog_xmi21.xml"


class XmiFeatureCatalogTests(unittest.TestCase):
    def test_loads_feature_types_from_fixture(self) -> None:
        feature_types = load_feature_types_from_xmi(FIXTURE)
        self.assertEqual(len(feature_types), 1)

        feature = feature_types[0]
        self.assertEqual(feature["name"], "SampleFeature")
        self.assertEqual(feature["description"], "Fixture description")
        self.assertFalse(feature["abstract"])

        attributes = {entry["name"]: entry for entry in feature["attributes"]}
        self.assertIn("STATUS", attributes)
        self.assertIn("DETAILS", attributes)

        # Geometry in a SOSI UML model is an ordinary attribute with a real name,
        # type and multiplicity, and a feature type may have several of them
        # (a position and an area, say). It is therefore left in 'attributes'
        # rather than lifted into the separate 'geometry' slot, which belongs to
        # the OGC API and GeoPackage loaders where geometry is a distinct,
        # unnamed storage concept.
        self.assertNotIn("geometry", feature)
        geometry = attributes["GEOM"]
        self.assertEqual(geometry["type"], "GM_Surface")
        self.assertEqual(geometry["cardinality"], "1")
        self.assertEqual(geometry["taggedValues"], {"SOSI_navn": "GEOM"})

        status = attributes["STATUS"]
        self.assertEqual(status["cardinality"], "0..*")
        listed_values = status["valueDomain"]["listedValues"]
        # A SOSI code is three things: the <<code>> tagged value is what an
        # instance carries, the UML name is its title, and the description
        # explains it. All three are kept apart so ShapeChange can encode them.
        self.assertEqual(
            listed_values,
            [
                {"value": "active", "label": "Active state", "title": "ACTIVE"},
                {"value": "retired", "label": "Retired state", "title": "RETIRED"},
            ],
        )

        details = attributes["DETAILS"]
        self.assertIn("attributes", details)
        nested_attributes = {entry["name"]: entry for entry in details["attributes"]}
        self.assertEqual(nested_attributes["CHILD_NAME"]["type"], "CharacterString")
        self.assertNotIn("BASE_ATTR", nested_attributes)
        relationships = feature["relationships"]
        self.assertEqual(relationships["inheritance"], [])
        self.assertEqual(relationships["associations"], [])

    def test_downloads_remote_catalog_and_saves_json(self) -> None:
        from xmi import feature_catalog as fc

        url = (
            "https://sosi.geonorge.no/svn/SOSI/SOSI%20Del%203/Statens%20kartverk/"
            "AdministrativeEnheter_FylkerOgKommuner-20240101.xml"
        )

        if fc.requests is None:
            self.skipTest("requests is required for integration test")

        out_path = Path(__file__).resolve().parent.parent / "feature_catalogue.json"
        feature_types = load_feature_types_from_xmi(url)
        # Without an explicit encoding this writes the locale codepage on Windows,
        # which leaves feature_catalogue.json as cp1252 and makes every consumer
        # that reads it as UTF-8 fail.
        out_path.write_text(
            json.dumps(feature_types, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        saved = json.loads(out_path.read_text(encoding="utf-8"))

        self.assertIsInstance(saved, list)
        self.assertGreater(len(saved), 0)
        self.assertIn("name", saved[0])
        self.assertIn("attributes", saved[0])
        self.assertIn("relationships", saved[0])
        self.assertIn("associations", saved[0]["relationships"])
        self.assertIsInstance(saved[0]["relationships"]["associations"], list)


class Xmi21FeatureCatalogTests(unittest.TestCase):
    """Enterprise Architect's XMI 2.1 / UML 2.1.1 export (e.g. NVDB Datakatalogen).

    Elements, stereotypes, tagged values, documentation and attribute types live in the
    EA ``<xmi:Extension>`` block; package names and generalizations in ``<uml:Model>``.
    The loader must reduce all of this to the same feature-catalogue shape as XMI 1.1.
    """

    def test_loads_feature_types_from_xmi21_fixture(self) -> None:
        feature_types = load_feature_types_from_xmi(FIXTURE_XMI21)
        self.assertEqual(len(feature_types), 1)

        feature = feature_types[0]
        self.assertEqual(feature["name"], "SampleFeature")
        self.assertEqual(feature["description"], "Fixture description")
        self.assertFalse(feature["abstract"])
        # Package name is resolved from the uml:Model <packagedElement> id, not the id.
        self.assertEqual(feature["package"], "SamplePackage")
        self.assertEqual(feature["taggedValues"], {"SOSI_navn": "SAMPLE"})

        attributes = {entry["name"]: entry for entry in feature["attributes"]}

        # Geometry stays an ordinary GM_ attribute (as in the 1.1 path).
        self.assertNotIn("geometry", feature)
        geometry = attributes["GEOM"]
        self.assertEqual(geometry["type"], "GM_Surface")
        self.assertEqual(geometry["cardinality"], "1")
        self.assertEqual(geometry["taggedValues"], {"SOSI_navn": "GEOM"})

        # Codelist value domain: labels come from <documentation>, and asDictionary /
        # codeList tagged values are carried through.
        status = attributes["STATUS"]
        self.assertEqual(status["cardinality"], "0..*")
        value_domain = status["valueDomain"]
        self.assertEqual(value_domain["kind"], "codelist")
        self.assertEqual(value_domain["asDictionary"], "false")
        self.assertEqual(value_domain["codeList"], "https://example.org/codes/status")
        self.assertEqual(
            value_domain["listedValues"],
            [
                {"value": "ACTIVE", "label": "Active state"},
                {"value": "RETIRED", "label": "Retired state"},
            ],
        )

        # Nested datatype expansion; the inherited BASE_ATTR is intentionally not inlined.
        details = attributes["DETAILS"]
        nested = {entry["name"]: entry for entry in details["attributes"]}
        self.assertEqual(nested["CHILD_NAME"]["type"], "CharacterString")
        self.assertNotIn("BASE_ATTR", nested)

        # Association from the EA <connectors> block, respecting navigability.
        relationships = feature["relationships"]
        self.assertEqual(relationships["inheritance"], [])
        self.assertEqual(
            relationships["associations"],
            [
                {
                    "target": "BaseType",
                    "role": "base",
                    "cardinality": "0..1",
                    "sourceCardinality": "1",
                }
            ],
        )

    def test_package_filter_on_xmi21(self) -> None:
        # The per-scope package filter must work on 2.1 too: this is the real failure
        # mode (a 2.1 export with a package id raised "package not found" because the
        # filter only understood the 1.1 <UML:Package> layout). The package is matched by
        # its EA id (uml:Model xmi:id) and, as a fallback, by name; an unknown package
        # raises ValueError rather than silently yielding an empty catalogue.
        by_id = load_feature_types_from_xmi(FIXTURE_XMI21, package="PKG1")
        self.assertEqual([f["name"] for f in by_id], ["SampleFeature"])

        by_name = load_feature_types_from_xmi(FIXTURE_XMI21, package_name="SamplePackage")
        self.assertEqual([f["name"] for f in by_name], ["SampleFeature"])

        with self.assertRaises(ValueError):
            load_feature_types_from_xmi(FIXTURE_XMI21, package="EAPK_NOPE")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
