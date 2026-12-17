"""Objektkatalogen viser diagram, tabeller og kodelister pakke for pakke."""
from __future__ import annotations

from pathlib import Path
import unittest

from md.feature_types import render_feature_types_by_package
import scripts.generate_product_spec as product_spec
from xmi.diagrams import EaDiagram


def _codelist_attr(name: str, codelist: str) -> dict:
    return {
        "name": name,
        "type": codelist,
        "valueDomain": {"listedValues": [{"value": "a", "label": "A"}]},
    }


FEATURE_TYPES = [
    {
        "name": "Bygning",
        "package": "Bygg",
        "attributes": [_codelist_attr("status", "Status"), _codelist_attr("type", "Bygningstype")],
        "relationships": {"inheritance": ["Felles"]},
    },
    {
        "name": "Veg",
        "package": "Anlegg",
        "attributes": [_codelist_attr("status", "Status")],
    },
    {
        "name": "Felles",
        "package": "Anlegg",
        "abstract": True,
        "attributes": [{"name": "felles", "type": "CharacterString"}],
    },
]


def _order(text: str, *needles: str) -> list[int]:
    positions = [text.index(needle) for needle in needles]
    return positions


class RenderByPackageTests(unittest.TestCase):
    def test_tables_and_codelists_are_grouped_per_package(self) -> None:
        sections = render_feature_types_by_package(FEATURE_TYPES)
        self.assertEqual(list(sections), ["Anlegg", "Bygg"])
        self.assertIn("##### Veg", sections["Anlegg"])
        self.assertIn("##### Felles (abstrakt)", sections["Anlegg"])
        self.assertNotIn("Bygning", sections["Anlegg"])
        # Status is used in both packages, so it is shown once, in the first one.
        self.assertIn("» Status", sections["Anlegg"])
        self.assertNotIn("» Status", sections["Bygg"])
        self.assertIn("» Bygningstype", sections["Bygg"])
        # Inherited attributes are looked up across packages.
        self.assertIn("felles", sections["Bygg"])


class PackageCatalogueTests(unittest.TestCase):
    def test_plantuml_package_by_package_with_combined_diagram_last(self) -> None:
        assets = {
            "overview_uml_path": Path("s_feature_catalogue_overview.puml"),
            "package_uml_paths": {
                "Bygg": Path("s_feature_catalogue_Bygg.puml"),
                "Anlegg": Path("s_feature_catalogue_Anlegg.puml"),
            },
            "png_path": Path("s_feature_catalogue.png"),
        }
        text = product_spec._build_package_catalogue_markdown(FEATURE_TYPES, assets, [], "S")
        positions = _order(
            text,
            "#### Oversikt",
            "s_feature_catalogue_overview.png",
            "#### Pakke: Anlegg",
            "s_feature_catalogue_Anlegg.png",
            "##### Veg",
            "» Status",
            "#### Pakke: Bygg",
            "s_feature_catalogue_Bygg.png",
            "##### Bygning",
            "» Bygningstype",
            "#### Komplett diagram",
            'src="s_feature_catalogue.png"',
        )
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("### Kodelister", text)

    def test_ea_diagrams_go_under_their_package(self) -> None:
        main = EaDiagram("EAID_1", "Hoveddiagram", "class", "p0", package_name="Modell")
        bygg = EaDiagram("EAID_2", "Bygningsdiagram", "class", "p1", package_name="Bygg")
        files = [(main, "s_diagram_Hoveddiagram.png"), (bygg, "s_diagram_Bygningsdiagram.png")]
        text = product_spec._build_package_catalogue_markdown(FEATURE_TYPES, {}, files, "S")
        positions = _order(
            text,
            "#### Hoveddiagram",
            "#### Pakke: Anlegg",
            "#### Pakke: Bygg",
            "##### Bygningsdiagram",
            "##### Bygning",
        )
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("Komplett diagram", text)

    def test_single_package_keeps_the_old_layout(self) -> None:
        single = [dict(ft, package="Bygg") for ft in FEATURE_TYPES]
        self.assertEqual(
            product_spec._build_package_catalogue_markdown(single, {}, [], "S"), ""
        )


if __name__ == "__main__":
    unittest.main()
