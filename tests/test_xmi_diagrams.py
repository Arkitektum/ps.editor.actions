"""Tests for reading EA diagrams from XMI and rendering them to SVG."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

import scripts.generate_product_spec as product_spec
from xmi.diagram_svg import _Box, _route, render_diagram_svg, text_width
from xmi.diagrams import DiagramEdge
from xmi.diagrams import load_diagrams_from_xmi, parse_diagrams, select_main_diagram

FIXTURE = Path(__file__).parent / "fixtures" / "diagram_xmi11.xmi"
FIXTURE_XMI21 = Path(__file__).parent / "fixtures" / "simple_feature_catalog_xmi21.xml"
SVG = "{http://www.w3.org/2000/svg}"


def _main():
    diagrams = load_diagrams_from_xmi(FIXTURE)
    return next(d for d in diagrams if d.name == "Hoveddiagram Testmodell")


class DiagramParsingTests(unittest.TestCase):
    def test_reads_every_diagram_with_name_kind_and_owner(self) -> None:
        diagrams = load_diagrams_from_xmi(FIXTURE)
        self.assertEqual([d.name for d in diagrams], ["Hoveddiagram Testmodell", "Annet diagram"])
        main = diagrams[0]
        self.assertEqual(main.kind, "class")
        self.assertEqual(main.package_name, "Testmodell")
        self.assertEqual(main.documentation, "Hovedmodellen.")
        self.assertEqual(main.guid, "D1000000-0000-0000-0000-000000000001")

    def test_package_filter_keeps_only_that_package_s_diagrams(self) -> None:
        diagrams = load_diagrams_from_xmi(FIXTURE, package="EAPK_BBBBBBBB_0000_0000_0000_000000000002")
        self.assertEqual([d.name for d in diagrams], ["Annet diagram"])
        self.assertEqual(load_diagrams_from_xmi(FIXTURE, package_name="Testmodell")[0].name, "Hoveddiagram Testmodell")
        self.assertEqual(load_diagrams_from_xmi(FIXTURE, package="EAPK_UKJENT"), [])

    def test_orphaned_diagram_elements_are_ignored(self) -> None:
        # EA leaves DiagramElements of deleted diagrams directly under XMI.content.
        duids = {n.duid for d in load_diagrams_from_xmi(FIXTURE) for n in d.nodes}
        self.assertNotIn("DEADBEEF", duids)

    def test_boxes_keep_ea_geometry(self) -> None:
        node = next(n for n in _main().nodes if n.name == "Bygningsstatus")
        self.assertEqual((node.left, node.top, node.right, node.bottom), (320, 40, 480, 120))

    def test_class_content_follows_ea_display_rules(self) -> None:
        nodes = {n.name: n for n in _main().nodes}
        building = nodes["Bygning"]
        self.assertEqual(building.stereotype, "FeatureType")
        # Supertype on the diagram is drawn as a box; the other one is named top right.
        self.assertEqual(building.parents, ["SOSI_Objekt"])
        self.assertEqual(building.constraints, ["Høyde over null"])
        # "hemmelig" is hidden on this diagram through the styleex SPL list.
        self.assertEqual([a.name for a in building.attributes], ["status", "bygningsnummer"])

        codelist = nodes["Bygningsstatus"]
        # Tag=1 shows tagged values that have a value; "#NOTES#" is not part of it.
        self.assertEqual(
            codelist.tags,
            [("asDictionary", "true"), ("codeList", "https://register.example/bygningsstatus")],
        )
        enum = nodes["Etasjeplan"]
        self.assertEqual([(a.name, a.initial) for a in enum.attributes], [("hovedetasje", "1"), ("kjeller", "2")])

    def test_notes_stubs_and_packages_from_other_files(self) -> None:
        nodes = {n.subject: n for n in _main().nodes}
        note = nodes["EAID_C1000000_0000_0000_0000_000000000001"]
        self.assertEqual((note.kind, note.text), ("note", "Notat med å og ø."))
        self.assertEqual(nodes["EAID_F1000000_0000_0000_0000_000000000001"].kind, "stub")
        # Drawn as EAID_<guid>, named on the EAStub EAPK_<guid>.
        package = nodes["EAID_E1000000_0000_0000_0000_000000000001"]
        self.assertEqual((package.kind, package.name), ("package", "Generelle typer"))

    def test_element_default_appearance_backs_up_the_diagram_style(self) -> None:
        building = next(n for n in _main().nodes if n.name == "Bygning")
        # The diagram's own white fill wins; border and font colour come from the element.
        self.assertEqual(building.style["BCol"], "16777215")
        self.assertEqual((building.style["LCol"], building.style["LWth"], building.style["BFol"]), ("0", "1", "0"))

    def test_package_prefix_only_with_highlight_foreign(self) -> None:
        main, other = load_diagrams_from_xmi(FIXTURE)
        self.assertEqual(next(n for n in other.nodes if n.name == "Bygningsstatus").qualifier, "Testmodell::")
        self.assertTrue(all(n.qualifier == "" for n in main.nodes))

    def test_package_in_the_same_file_is_drawn_with_its_stereotype(self) -> None:
        other = load_diagrams_from_xmi(FIXTURE)[1]
        package = next(n for n in other.nodes if n.kind == "package")
        self.assertEqual((package.name, package.stereotype), ("Annen pakke", "ApplicationSchema"))

    def test_connector_offsets_and_bends_are_flipped_to_screen_coordinates(self) -> None:
        edges = {e.kind: e for e in _main().edges}
        assoc = edges["association"]
        self.assertEqual((assoc.source, assoc.target), ("D0000001", "D0000003"))
        self.assertEqual(assoc.start_offset, (0.0, 10.0))
        self.assertEqual(assoc.end_offset, (0.0, -40.0))
        self.assertEqual(assoc.waypoints, [(120.0, 150.0)])
        self.assertEqual(assoc.source_end.aggregation, "composite")
        self.assertEqual((assoc.target_end.role, assoc.target_end.multiplicity), ("+etasje", "0..*"))
        self.assertTrue(assoc.target_end.navigable)
        self.assertEqual(edges["generalization"].tree, "LV")
        # Labels dragged in EA: offset from the default spot (y down); HDN=1 hides one.
        self.assertEqual(assoc.label_offsets, {"LRT": (12.0, -17.0)})
        self.assertEqual(assoc.hidden_labels, frozenset({"LRB"}))

    def test_xmi21_yields_no_diagrams(self) -> None:
        self.assertEqual(load_diagrams_from_xmi(FIXTURE_XMI21), [])

    def test_main_diagram_prefers_hoveddiagram(self) -> None:
        diagrams = load_diagrams_from_xmi(FIXTURE)
        self.assertEqual(select_main_diagram(reversed(diagrams)).name, "Hoveddiagram Testmodell")
        self.assertIsNone(select_main_diagram([]))

    def test_main_diagram_comes_from_the_outermost_package(self) -> None:
        diagrams = load_diagrams_from_xmi(FIXTURE)
        main, other = diagrams
        main.package_depth, other.package_depth = 1, 0
        # A sub-package's «Hoveddiagram» loses to any diagram of the outer package.
        self.assertIs(select_main_diagram(diagrams), other)


class DiagramSvgTests(unittest.TestCase):
    def setUp(self) -> None:
        self.svg = render_diagram_svg(_main())
        self.root = ET.fromstring(self.svg)
        self.texts = [t.text for t in self.root.iter(SVG + "text")]

    def test_is_a_standalone_svg_with_embedded_fonts(self) -> None:
        self.assertEqual(self.root.tag, SVG + "svg")
        self.assertEqual(self.root.find(SVG + "title").text, "Hoveddiagram Testmodell")
        style = self.root.find(SVG + "style").text
        self.assertIn("font-family:PsDiagramSans", style)
        self.assertIn("data:font/woff2;base64,", style)
        # Only the styles in use are embedded (no abstract class → no bold italic).
        self.assertEqual(style.count("@font-face"), 3)

    def test_draws_ea_content(self) -> None:
        for expected in (
            "class Hoveddiagram Testmodell",
            "«FeatureType»",
            "Bygning",
            "SOSI_Objekt",
            "bygningsnummer: Integer",  # alphabetical, before "status"
            "status: Bygningsstatus [0..1]",
            "{Høyde over null}",
            "codeList = https://register.example/bygningsstatus",
            "literals",
            "hovedetasje = 1",
            "+etasje",
            "Generelle typer",
        ):
            self.assertIn(expected, self.texts)
        self.assertNotIn("hemmelig: CharacterString [0..*]", self.texts)
        self.assertLess(self.texts.index("bygningsnummer: Integer"), self.texts.index("status: Bygningsstatus [0..1]"))

    def test_class_box_grows_to_fit_its_compartments(self) -> None:
        # Bygning is stored 20 units high; EA grows it so the attributes stay visible.
        rect = next(
            r for r in self.root.iter(SVG + "rect")
            if r.get("x") == "40.0" and r.get("y") == "40.0" and r.get("width") == "200.0"
        )
        self.assertGreater(float(rect.get("height")), 60)

    def test_moved_label_is_drawn_at_its_offset(self) -> None:
        diagram = _main()
        assoc = next(e for e in diagram.edges if e.kind == "association")
        def role_position(svg: str) -> tuple[float, float]:
            text = next(t for t in ET.fromstring(svg).iter(SVG + "text") if t.text == "+etasje")
            return float(text.get("x")), float(text.get("y"))
        moved = role_position(render_diagram_svg(diagram))
        assoc.label_offsets = {}
        default = role_position(render_diagram_svg(diagram))
        self.assertAlmostEqual(moved[0] - default[0], 12.0, places=1)
        self.assertAlmostEqual(moved[1] - default[1], -17.0, places=1)
        self.assertNotIn("0..*", self.texts)  # LRB is hidden

    def test_direct_connector_ignores_stored_bend_points(self) -> None:
        edge = DiagramEdge(kind="generalization", source="a", target="b", mode=1, waypoints=[(-50.0, 50.0)])
        src, dst = _Box(0, 100, 100, 150), _Box(0, 0, 100, 50)
        self.assertEqual(_route(edge, src, dst, (50, 125), (50, 25)), [(50.0, 100.0), (50.0, 50.0)])

    def test_element_colours_and_theme(self) -> None:
        name = next(t for t in self.root.iter(SVG + "text") if t.text == "Bygning")
        self.assertEqual(name.get("fill"), "#000000")  # FontColor=0 on the element
        self.assertIn("linearGradient", self.svg)

    def test_text_width_uses_the_embedded_font_metrics(self) -> None:
        self.assertGreater(text_width("Bygning", bold=True), text_width("Bygning"))
        self.assertAlmostEqual(text_width("ab") , text_width("a") + text_width("b"))


class GenerateIntegrationTests(unittest.TestCase):
    def test_writes_one_svg_per_diagram_and_removes_stale_ones(self) -> None:
        diagrams = load_diagrams_from_xmi(FIXTURE)
        with TemporaryDirectory() as tmp:
            scope_dir = Path(tmp)
            (scope_dir / "plan_diagram_gammelt.svg").write_text("<svg/>", encoding="utf-8")
            (scope_dir / "plan_feature_catalogue.png").write_bytes(b"png")
            files = product_spec._write_ea_diagrams(diagrams, scope_dir, "plan")
            self.assertEqual(
                [name for _, name in files],
                ["plan_diagram_Hoveddiagram_Testmodell.svg", "plan_diagram_Annet_diagram.svg"],
            )
            self.assertFalse((scope_dir / "plan_diagram_gammelt.svg").exists())
            self.assertTrue((scope_dir / "plan_feature_catalogue.png").exists())
            for _, name in files:
                ET.fromstring((scope_dir / name).read_text(encoding="utf-8"))

        markdown = product_spec._build_ea_diagrams_markdown(files, "Plan")
        self.assertIn("#### Hoveddiagram Testmodell", markdown)
        self.assertIn("Hovedmodellen.", markdown)
        self.assertIn('src="plan_diagram_Hoveddiagram_Testmodell.svg"', markdown)

    def test_uses_ea_s_own_image_from_objektkatalogen_when_it_exists(self) -> None:
        diagrams = load_diagrams_from_xmi(FIXTURE)
        png = b"\x89PNG\r\n\x1a\n" + b"ea"
        with TemporaryDirectory() as tmp:
            scope_dir = Path(tmp)
            (scope_dir / "plan_diagram_gammelt.png").write_bytes(b"old")
            files = product_spec._write_ea_diagrams(
                diagrams, scope_dir, "plan",
                fetch_image=lambda d: png if d.name == "Annet diagram" else None,
            )
            self.assertEqual(
                [name for _, name in files],
                ["plan_diagram_Hoveddiagram_Testmodell.svg", "plan_diagram_Annet_diagram.png"],
            )
            self.assertEqual((scope_dir / "plan_diagram_Annet_diagram.png").read_bytes(), png)
            self.assertFalse((scope_dir / "plan_diagram_gammelt.png").exists())

    def test_without_xmi_rendering_only_objektkatalog_images_are_used(self) -> None:
        diagrams = load_diagrams_from_xmi(FIXTURE)
        png = b"\x89PNG\r\n\x1a\n" + b"ea"
        with TemporaryDirectory() as tmp:
            scope_dir = Path(tmp)
            (scope_dir / "plan_diagram_gammelt.svg").write_text("<svg/>", encoding="utf-8")
            files = product_spec._write_ea_diagrams(
                diagrams, scope_dir, "plan",
                fetch_image=lambda d: png if d.name == "Annet diagram" else None,
                render_missing=False,
            )
            self.assertEqual([name for _, name in files], ["plan_diagram_Annet_diagram.png"])
            self.assertEqual(sorted(p.name for p in scope_dir.iterdir()), ["plan_diagram_Annet_diagram.png"])
            # No image at all → nothing written, the scope keeps PlantUML.
            none = product_spec._write_ea_diagrams(
                diagrams, scope_dir, "plan", fetch_image=lambda d: None, render_missing=False
            )
            self.assertEqual(none, [])
            self.assertEqual(list(scope_dir.iterdir()), [])

    def test_scope_bool(self) -> None:
        for value, expected in [("true", True), (" 'true' ", True), (True, True), ("false", False),
                                ("", False), (None, False), (False, False)]:
            with self.subTest(value=value):
                self.assertIs(product_spec._scope_bool({"ea_diagrams": value}, "ea_diagrams"), expected)
        self.assertFalse(product_spec._scope_bool({}, "ea_diagrams"))

    def test_objektkatalog_fetcher(self) -> None:
        diagram = load_diagrams_from_xmi(FIXTURE)[0]
        png = b"\x89PNG\r\n\x1a\n" + b"ea"
        responses = {
            "found": MagicMock(status_code=200, content=png),
            "missing": MagicMock(status_code=404, content=b""),
            "html": MagicMock(status_code=200, content=b"<html>"),
        }
        for case, response in responses.items():
            with self.subTest(case), patch("requests.get", return_value=response) as get:
                result = product_spec._objektkatalog_fetcher()(diagram)
                self.assertEqual(result, png if case == "found" else None)
                get.assert_called_once_with(
                    "https://objektkatalog.geonorge.no/diagramimages/D1000000-0000-0000-0000-000000000001.png",
                    timeout=20.0,
                )
        # Unreachable: give up for the rest of the run instead of timing out per diagram.
        with patch("requests.get", side_effect=OSError("proxy")) as get:
            fetch = product_spec._objektkatalog_fetcher()
            self.assertIsNone(fetch(diagram))
            self.assertIsNone(fetch(diagram))
            self.assertEqual(get.call_count, 1)

    def test_unreadable_xmi_falls_back_to_plantuml(self) -> None:
        self.assertEqual(product_spec._load_ea_diagrams(str(FIXTURE.with_name("finnes_ikke.xmi"))), [])

    def test_parse_accepts_text(self) -> None:
        self.assertEqual(len(parse_diagrams(FIXTURE.read_text(encoding="utf-8"))), 2)


if __name__ == "__main__":
    unittest.main()
