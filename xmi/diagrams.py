"""Read Enterprise Architect diagrams (with EA's own layout) from SOSI XMI files.

EA writes every diagram into the XMI export together with the position of each element
and the route of each connector. Rendering those coordinates (see
:mod:`xmi.diagram_svg`) gives the same diagram the modeller drew in EA — unlike the
PlantUML diagrams, which Graphviz lays out from scratch.

Supported: legacy XMI 1.1 / UML 1.3, which is what the SOSI model register
(sosi.geonorge.no) publishes. An XMI 2.1 file yields no diagrams, and callers fall back
to the generated PlantUML diagrams.

Layout facts of the XMI 1.1 export (verified against Plan-5.0 / Regplanforslag-5.0):

* ``<UML:Diagram owner="EAPK_…">`` holds ``<UML:DiagramElement geometry=… subject=…
  style=…>`` children. EA also leaves orphaned ``DiagramElement`` s directly under
  ``XMI.content`` (leftovers of deleted diagrams); only those inside a diagram are used.
* Boxes: ``geometry="Left=..;Top=..;Right=..;Bottom=..;"`` in diagram units, y down.
* Connectors: ``SX/SY`` and ``EX/EY`` are offsets of the start/end point from the centre
  of the source/target box, and ``Path=x:y$x:y$`` holds the bend points — both with the
  **y axis negated**. ``style`` carries ``SOID``/``EOID``: the ``DUID`` of the source and
  target box on this diagram.
* A package from another file is drawn with subject ``EAID_<guid>`` while its name sits
  on an ``<EAStub xmi.id="EAPK_<guid>">``.
"""
from __future__ import annotations

import html
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping
from xml.etree import ElementTree as ET

from .feature_catalog import (
    HTTPGet,
    _collect_global_tagged_values,
    _detect_xmi2,
    _extract_stereotype,
    _extract_tagged_values,
    _get_identifier,
    _load_xmi_text,
)

__all__ = [
    "AssociationEnd",
    "DiagramEdge",
    "DiagramNode",
    "EaDiagram",
    "NodeAttribute",
    "load_diagrams_from_xmi",
    "parse_diagrams",
    "select_main_diagram",
]

_U = "{omg.org/UML1.3}"

# Tagged values EA writes on every element; not shown in a «tags» compartment.
_EA_INTERNAL_TAGS = frozenset(
    {
        "documentation", "isSpecification", "ea_stype", "ea_ntype", "version", "package",
        "date_created", "date_modified", "gentype", "tagged", "package_name", "phase",
        "author", "complexity", "product_name", "status", "stereotype", "tpos",
        "ea_localid", "ea_eleType", "style", "$ea_xref_property", "$ea_attsclassified",
        "persistence", "parent", "batchsave", "batchload", "ea_guid",
    }
)


@dataclass
class NodeAttribute:
    name: str
    type_name: str = ""
    lower: str = "1"
    upper: str = "1"
    initial: str = ""
    visibility: str = "public"


@dataclass
class DiagramNode:
    """One box on a diagram, with the content EA would show in it."""

    subject: str
    kind: str  # class | stub | note | text | package | boundary
    left: float
    top: float
    right: float
    bottom: float
    duid: str = ""
    seqno: int = 0
    style: dict[str, str] = field(default_factory=dict)
    name: str = ""
    # "Pakke::" prefix when the class lives in another package than the diagram.
    qualifier: str = ""
    stereotype: str = ""
    abstract: bool = False
    # Supertypes that are not on the diagram themselves (EA prints them top right).
    parents: list[str] = field(default_factory=list)
    attributes: list[NodeAttribute] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)
    tags: list[tuple[str, str]] = field(default_factory=list)
    text: str = ""

    @property
    def cx(self) -> float:
        return (self.left + self.right) / 2

    @property
    def cy(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def is_enumeration(self) -> bool:
        return self.stereotype.lower() == "enumeration"

    @property
    def is_codelist(self) -> bool:
        return self.stereotype.lower() == "codelist"


@dataclass
class AssociationEnd:
    role: str = ""
    multiplicity: str = ""
    navigable: bool = False
    aggregation: str = "none"  # none | aggregate | composite


@dataclass
class DiagramEdge:
    kind: str  # association | generalization | realization | dependency | notelink
    source: str  # DUID of the source node
    target: str  # DUID of the target node
    start_offset: tuple[float, float] = (0.0, 0.0)  # screen coordinates (y down)
    end_offset: tuple[float, float] = (0.0, 0.0)
    waypoints: list[tuple[float, float]] = field(default_factory=list)
    edge: int = 0  # side of the source box EA leaves from: 1 top, 2 right, 3 bottom, 4 left
    mode: int = 3  # 1 direct, 2 auto-routed (orthogonal), 3 custom
    tree: str = ""  # EA tree style: V, LV (vertical) or H, LH (horizontal)
    name: str = ""
    source_end: AssociationEnd = field(default_factory=AssociationEnd)
    target_end: AssociationEnd = field(default_factory=AssociationEnd)
    # Labels the modeller hid: LLT/LLB (source role/multiplicity), LRT/LRB (target), LMT (name).
    hidden_labels: frozenset[str] = frozenset()
    # Labels the modeller dragged: label → (dx, dy) from EA's default spot, y down.
    label_offsets: dict[str, tuple[float, float]] = field(default_factory=dict)


@dataclass
class EaDiagram:
    id: str
    name: str
    kind: str  # class | package | … (EA diagramType without "Diagram", lower case)
    package_id: str
    package_name: str = ""
    # Nesting depth of the owning package (0 = outermost package in the file).
    package_depth: int = 0
    documentation: str = ""
    nodes: list[DiagramNode] = field(default_factory=list)
    edges: list[DiagramEdge] = field(default_factory=list)
    hide_parents: bool = False

    @property
    def guid(self) -> str:
        """The diagram GUID as used by objektkatalog.geonorge.no (``diagramimages/{guid}.png``)."""
        return self.id.removeprefix("EAID_").replace("_", "-")


def load_diagrams_from_xmi(
    xmi_source: str | Path,
    *,
    username: str = "sosi",
    password: str = "sosi",
    http_get: HTTPGet | None = None,
    package: str | None = None,
    package_name: str | None = None,
) -> list[EaDiagram]:
    """Diagrams in an EA XMI file (path or URL), optionally limited to one package.

    ``package``/``package_name`` work as in
    :func:`xmi.feature_catalog.load_feature_types_from_xmi`: only diagrams owned by
    that package or one of its sub-packages are returned.
    """
    text = _load_xmi_text(xmi_source, username=username, password=password, http_get=http_get)
    return parse_diagrams(text, package=package, package_name=package_name)


def parse_diagrams(
    text: str, *, package: str | None = None, package_name: str | None = None
) -> list[EaDiagram]:
    root = ET.fromstring(text)
    if _detect_xmi2(root):
        return []
    return _Xmi1Reader(root).diagrams(package=package, package_name=package_name)


def select_main_diagram(diagrams: Iterable[EaDiagram]) -> EaDiagram | None:
    """The diagram to show first: the SOSI «Hoveddiagram», else an overview, else the first.

    Only class diagrams qualify while there is one, and only those of the outermost
    package that has any — a sub-package's «Hoveddiagram» shows just a part of the model.
    """
    items = list(diagrams)
    classes = [d for d in items if d.kind == "class"] or items
    if classes:
        top = min(d.package_depth for d in classes)
        classes = [d for d in classes if d.package_depth == top]
    for prefix in ("hoveddiagram", "oversikt"):
        for diagram in classes:
            if diagram.name.strip().lower().startswith(prefix):
                return diagram
    return classes[0] if classes else None


# ── XMI 1.1 ────────────────────────────────────────────────────────────────


def _kv(value: str | None, sep: str = ";") -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (value or "").split(sep):
        if "=" in part:
            key, val = part.split("=", 1)
            out[key.strip()] = val.strip()
    return out


def _num(value: str | None) -> float:
    try:
        return float(value) if value not in (None, "") else 0.0
    except ValueError:
        return 0.0


def _unescape(value: str | None) -> str:
    # EA double-escapes markup in text (``&amp;#229;``); ElementTree undoes one level.
    return html.unescape(html.unescape(value or "")).replace("\r\n", "\n").strip()


@dataclass
class _DiagramContext:
    package: str  # id of the package that owns the diagram
    on_diagram: set[str]  # subjects of every box on the diagram
    hide_parents: bool
    style: Mapping[str, str]  # the diagram's EAStyle
    suppressed: Mapping[str, set[str]]  # element GUID prefix → hidden attribute GUID prefixes


def _guid_prefix(value: str) -> str:
    """First six hex digits of an EA GUID (``{A7C8442E-…}``) or id (``EAID_A7C8442E_…``)."""
    digits = "".join(ch for ch in value.removeprefix("EAID_") if ch.isalnum())
    return digits[:6].upper()


def _suppressed_features(spl: str) -> dict[str, set[str]]:
    """Attributes hidden on one diagram («Feature Visibility» › custom selection).

    EA stores them in the diagram's ``styleex`` as
    ``SPL=S_<element>=<attr>,<attr>:S_<element>=…`` where each id is the first six
    hex digits of the element's / attribute's GUID.
    """
    hidden: dict[str, set[str]] = {}
    for group in spl.split(":"):
        key, sep, values = group.partition("=")
        if sep and key.startswith("S_"):
            hidden[key[2:].upper()] = {v.strip().upper() for v in values.split(",") if v.strip()}
    return hidden


# Visibility → (element style flag, diagram EAStyle flag). "0" hides that visibility.
_VISIBILITY_FLAGS = {
    "public": ("AttPub", "ShowPublic"),
    "private": ("AttPri", "ShowPrivate"),
    "protected": ("AttPro", "ShowProtected"),
    "package": ("AttPkg", ""),
}


def _attribute_visible(
    visibility: str, element_style: Mapping[str, str], diagram_style: Mapping[str, str]
) -> bool:
    """EA lets a diagram, or one element on it, hide attributes by visibility."""
    if diagram_style.get("HideAtts") == "1":
        return False
    element_flag, diagram_flag = _VISIBILITY_FLAGS.get(visibility, ("AttPub", "ShowPublic"))
    if element_style.get(element_flag) == "0":
        return False
    return not (diagram_flag and diagram_style.get(diagram_flag) == "0")


# Element default appearance (tag "style") → the diagram object style key it backs up.
_ELEMENT_DEFAULTS = {"BackColor": "BCol", "BorderColor": "LCol", "BorderWidth": "LWth", "FontColor": "BFol"}


def _apply_element_defaults(style: dict[str, str], element_style: str) -> None:
    """EA uses the diagram's own colours first, then the element's default appearance."""
    defaults = _kv(element_style)
    for source, target in _ELEMENT_DEFAULTS.items():
        if style.get(target, "-1") == "-1" and defaults.get(source, "-1") != "-1":
            style[target] = defaults[source]


_LABELS = ("LLB", "LLT", "LMT", "LMB", "LRT", "LRB")


def _own_tags(element: ET.Element) -> dict[str, str]:
    return {
        tag.get("tag", ""): tag.get("value") or ""
        for tag in element.findall(f"{_U}ModelElement.taggedValue/{_U}TaggedValue")
    }


class _Xmi1Reader:
    def __init__(self, root: ET.Element) -> None:
        self.root = root
        self.by_id: dict[str, ET.Element] = {}
        self.stub_names: dict[str, str] = {}
        self.stub_types: dict[str, str] = {}
        for element in root.iter():
            ident = _get_identifier(element)
            if not ident:
                continue
            self.by_id.setdefault(ident, element)
            if element.tag == "EAStub":
                self.stub_names[ident] = (element.get("name") or "").strip()
                self.stub_types[ident] = (element.get("UMLType") or "").strip().lower()
        self.package_names: dict[str, str] = {}
        self.package_depths: dict[str, int] = {}
        self._index_packages(root, 0)
        self.global_tags = _collect_global_tagged_values(root)
        self.supertypes: dict[str, list[str]] = {}
        for gen in root.iter(f"{_U}Generalization"):
            sub, sup = gen.get("subtype"), gen.get("supertype")
            if sub and sup:
                self.supertypes.setdefault(sub, []).append(sup)

    # -- packages --------------------------------------------------------

    def _index_packages(self, element: ET.Element, depth: int) -> None:
        for child in element:
            if child.tag == f"{_U}Package":
                pid = _get_identifier(child)
                if pid:
                    self.package_names[pid] = (child.get("name") or "").strip()
                    self.package_depths[pid] = depth
                self._index_packages(child, depth + 1)
            else:
                self._index_packages(child, depth)

    def _package_subtree(self, package: str | None, package_name: str | None) -> set[str] | None:
        if not (package and package.strip()) and not (package_name and package_name.strip()):
            return None
        packages = list(self.root.iter(f"{_U}Package"))
        target = None
        if package and package.strip():
            target = next((p for p in packages if _get_identifier(p) == package.strip()), None)
        if target is None and package_name and package_name.strip():
            wanted = package_name.strip().lower()
            matches = [p for p in packages if (p.get("name") or "").strip().lower() == wanted]
            target = matches[0] if len(matches) == 1 else None
        if target is None:
            return set()
        ids = {_get_identifier(target) or ""}
        ids.update(_get_identifier(p) or "" for p in target.iter(f"{_U}Package"))
        return ids - {""}

    def name_of(self, ident: str) -> str:
        element = self.by_id.get(ident)
        if element is not None and element.get("name"):
            return (element.get("name") or "").strip()
        if ident in self.stub_names:
            return self.stub_names[ident]
        # Package from another file: drawn as EAID_<guid>, named on EAStub EAPK_<guid>.
        if ident.startswith("EAID_"):
            return self.stub_names.get("EAPK_" + ident[5:], "")
        return ""

    def stereotype_of(self, uml: ET.Element, tags: Mapping[str, str]) -> str:
        """Stereotype name; packages refer to it by ``xmi.idref`` instead of naming it."""
        value = _extract_stereotype(uml) or ""
        referenced = self.by_id.get(value) if value else None
        if referenced is not None:
            value = (referenced.get("name") or "").strip()
        return value or tags.get("stereotype", "")

    # -- diagrams --------------------------------------------------------

    def diagrams(self, *, package: str | None, package_name: str | None) -> list[EaDiagram]:
        allowed = self._package_subtree(package, package_name)
        out: list[EaDiagram] = []
        for diagram in self.root.iter(f"{_U}Diagram"):
            owner = diagram.get("owner") or ""
            if allowed is not None and owner not in allowed:
                continue
            parsed = self._diagram(diagram)
            if parsed.nodes:
                out.append(parsed)
        return out

    def _diagram(self, diagram: ET.Element) -> EaDiagram:
        tags = _own_tags(diagram)
        ea_style = _kv(tags.get("EAStyle"))
        kind = (diagram.get("diagramType") or "ClassDiagram").removesuffix("Diagram").lower()
        owner = diagram.get("owner") or ""
        result = EaDiagram(
            id=_get_identifier(diagram) or "",
            name=(diagram.get("name") or "").strip(),
            kind=kind or "class",
            package_id=owner,
            package_name=self.package_names.get(owner, ""),
            package_depth=self.package_depths.get(owner, 0),
            documentation=_unescape(tags.get("documentation")),
            hide_parents=ea_style.get("HideParents") == "1",
        )
        elements = diagram.findall(f"{_U}Diagram.element/{_U}DiagramElement")
        boxes: list[tuple[ET.Element, dict[str, str]]] = []
        lines: list[tuple[ET.Element, dict[str, str]]] = []
        for element in elements:
            geometry = _kv(element.get("geometry"))
            (boxes if "Left" in geometry else lines).append((element, geometry))

        context = _DiagramContext(
            package=owner,
            on_diagram={el.get("subject") or "" for el, _ in boxes},
            hide_parents=result.hide_parents,
            style=ea_style,
            suppressed=_suppressed_features(_kv(tags.get("styleex")).get("SPL", "")),
        )
        for element, geometry in boxes:
            node = self._node(element, geometry, context)
            if node is not None:
                result.nodes.append(node)
        known = {node.duid for node in result.nodes if node.duid}
        for element, geometry in lines:
            edge = self._edge(element, geometry)
            if edge is not None and edge.source in known and edge.target in known:
                result.edges.append(edge)
        return result

    def _node(
        self,
        element: ET.Element,
        geometry: Mapping[str, str],
        context: "_DiagramContext",
    ) -> DiagramNode | None:
        subject = element.get("subject") or ""
        style = _kv(element.get("style"))
        try:
            seqno = int(element.get("seqno") or 0)
        except ValueError:
            seqno = 0
        node = DiagramNode(
            subject=subject,
            kind="",
            left=_num(geometry.get("Left")),
            top=_num(geometry.get("Top")),
            right=_num(geometry.get("Right")),
            bottom=_num(geometry.get("Bottom")),
            duid=style.get("DUID", ""),
            seqno=seqno,
            style=style,
        )
        uml = self.by_id.get(subject)
        if uml is not None:
            _apply_element_defaults(node.style, _own_tags(uml).get("style", ""))
        if uml is None and subject.startswith("EAID_"):
            # A package in this file is drawn as EAID_<guid> but defined as EAPK_<guid>.
            package = self.by_id.get("EAPK_" + subject[5:])
            if package is not None and package.tag == f"{_U}Package":
                uml = package
        if uml is None or uml.tag == "EAStub":
            name = self.name_of(subject)
            stub_type = self.stub_types.get(subject) or self.stub_types.get(
                "EAPK_" + subject.removeprefix("EAID_"), ""
            )
            if not name:
                return None
            node.kind = "package" if stub_type == "package" else "stub"
            node.name = name
            return node

        tag = uml.tag.removeprefix(_U)
        tags = _own_tags(uml)
        ea_type = (tags.get("ea_type") or tags.get("ea_stype") or "").lower()
        if tag == "Comment":
            node.kind = "text" if ea_type == "text" else "note"
            node.text = _unescape(tags.get("documentation"))
            return node
        if tag == "ClassifierRole":
            node.name = (uml.get("name") or "").strip()
            node.kind = "boundary" if ea_type == "boundary" else "package" if ea_type == "package" else "stub"
            return node
        if tag == "Package":
            node.kind = "package"
            node.name = (uml.get("name") or "").strip()
            node.stereotype = self.stereotype_of(uml, tags)
            return node
        if tag != "Class":
            return None

        node.kind = "class"
        node.name = (uml.get("name") or "").strip()
        node.stereotype = self.stereotype_of(uml, tags)
        node.abstract = (uml.get("isAbstract") or "").lower() == "true"
        namespace = uml.get("namespace") or ""
        # «Highlight References to Elements in Other Packages» (EAStyle HighlightForeign)
        # is what makes EA write "Pakke::Klasse".
        if (
            context.style.get("HighlightForeign") == "1"
            and namespace and context.package and namespace != context.package
        ):
            pkg = self.package_names.get(namespace) or self.name_of(namespace)
            node.qualifier = f"{pkg}::" if pkg else ""
        if not context.hide_parents:
            node.parents = [
                self.name_of(sup)
                for sup in self.supertypes.get(subject, [])
                if sup not in context.on_diagram and self.name_of(sup)
            ]
        hidden = context.suppressed.get(_guid_prefix(subject), set())
        node.attributes = [
            attr for attr, guid in self._attributes(uml)
            if _attribute_visible(attr.visibility, style, context.style)
            and _guid_prefix(guid) not in hidden
        ]
        if style.get("Constraint") == "1":
            node.constraints = [
                (c.get("name") or "").strip()
                for c in uml.findall(f"{_U}ModelElement.constraint/{_U}Constraint")
                if (c.get("name") or "").strip()
            ]
        if style.get("Tag") == "1":
            values = dict(_extract_tagged_values(uml))
            values.update(self.global_tags.get(subject, {}))
            node.tags = [
                (key, _unescape(value))
                for key, value in values.items()
                if key not in _EA_INTERNAL_TAGS and _unescape(value)
            ]
        return node

    def _attributes(self, uml: ET.Element) -> list[tuple[NodeAttribute, str]]:
        """Attributes with their EA GUID (``ea_guid``), used for per-diagram hiding."""
        attributes: list[tuple[NodeAttribute, str]] = []
        for attr in uml.findall(f"{_U}Classifier.feature/{_U}Attribute"):
            tags = _own_tags(attr)
            initial = attr.find(f"{_U}Attribute.initialValue/{_U}Expression")
            attributes.append((
                NodeAttribute(
                    name=(attr.get("name") or "").strip(),
                    type_name=(tags.get("type") or "").strip().removeprefix("<undefined>"),
                    lower=(tags.get("lowerBound") or "1").strip(),
                    upper=(tags.get("upperBound") or "1").strip(),
                    initial=_unescape(initial.get("body")) if initial is not None else "",
                    visibility=(attr.get("visibility") or "public").strip().lower(),
                ),
                tags.get("ea_guid") or "",
            ))
        return attributes

    def _edge(self, element: ET.Element, geometry: Mapping[str, str]) -> DiagramEdge | None:
        uml = self.by_id.get(element.get("subject") or "")
        if uml is None:
            return None
        style = _kv(element.get("style"))
        if style.get("Hidden") == "1":
            return None
        tag = uml.tag.removeprefix(_U)
        tags = _own_tags(uml)
        ea_type = (tags.get("ea_type") or "").lower()
        if tag == "Generalization":
            kind = "generalization"
        elif tag == "Association":
            kind = "association"
        elif tag in ("Dependency", "Abstraction"):
            kind = "realization" if ea_type == "realisation" else "dependency"
        elif tag == "EANoteLink" or ea_type == "notelink":
            kind = "notelink"
        else:
            return None

        # Path points and end offsets are stored with the y axis pointing up.
        waypoints = []
        for point in (geometry.get("Path") or "").split("$"):
            if ":" in point:
                x, y = point.split(":")[:2]
                waypoints.append((_num(x), -_num(y)))
        edge = DiagramEdge(
            kind=kind,
            source=style.get("SOID", ""),
            target=style.get("EOID", ""),
            start_offset=(_num(geometry.get("SX")), -_num(geometry.get("SY"))),
            end_offset=(_num(geometry.get("EX")), -_num(geometry.get("EY"))),
            waypoints=waypoints,
            edge=int(_num(geometry.get("EDGE"))),
            mode=int(_num(style.get("Mode")) or 3),
            tree=style.get("TREE", ""),
            name=(uml.get("name") or "").strip() if kind == "association" else "",
        )
        # Each label is stored as LRT=CX=54:CY=14:OX=12:OY=-17:HDN=0:… (LL = source end,
        # LR = target end, LM = middle; T = role/name, B = multiplicity).
        labels = {name: _kv(geometry.get(name), ":") for name in _LABELS}
        edge.hidden_labels = frozenset(name for name, v in labels.items() if v.get("HDN") == "1")
        edge.label_offsets = {
            name: (_num(v.get("OX")), _num(v.get("OY")))
            for name, v in labels.items()
            if _num(v.get("OX")) or _num(v.get("OY"))
        }
        if kind == "association":
            ends = uml.findall(f"{_U}Association.connection/{_U}AssociationEnd")
            if len(ends) == 2:
                edge.source_end, edge.target_end = (self._end(end) for end in ends)
        return edge

    @staticmethod
    def _end(end: ET.Element) -> AssociationEnd:
        role = (end.get("name") or "").strip()
        return AssociationEnd(
            role=f"+{role}" if role else "",
            multiplicity=(end.get("multiplicity") or "").strip(),
            navigable=(end.get("isNavigable") or "").lower() == "true",
            aggregation=(end.get("aggregation") or "none").strip().lower(),
        )
