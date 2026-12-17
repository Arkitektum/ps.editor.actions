"""Load feature type metadata from SOSI UML XMI feature catalogues."""
from __future__ import annotations

import html
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence
from xml.etree import ElementTree as ET

try:  # pragma: no cover - optional dependency for tests
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore[assignment]

HTTPGet = Callable[..., Any]

_NS = {"UML": "omg.org/UML1.3"}

# XMI 2.1 / UML 2.1.1 (Enterprise Architect's modern export). The structural model lives
# under <uml:Model> while stereotypes, tagged values, documentation and attribute types
# are carried in EA's <xmi:Extension> block (unqualified element names).
_XMI2 = "{http://schema.omg.org/spec/XMI/2.1}"
_UML2 = "{http://schema.omg.org/spec/UML/2.1.1}"


def _detect_xmi2(root: ET.Element) -> bool:
    """True for an XMI 2.x / UML2 export, False for legacy XMI 1.1.

    EA 2.1 roots as ``<xmi:XMI xmlns:xmi=".../XMI/2.1" …>`` (namespaced tag), whereas the
    legacy 1.1 export roots as a plain ``<XMI xmi.version="1.1">``.
    """
    if "omg.org/spec/XMI/2" in root.tag or "/XMI/2" in root.tag:
        return True
    version = root.get(_XMI2 + "version") or root.get("version") or ""
    return version.startswith("2")


def _x2(element: ET.Element, local: str) -> str | None:
    """Read an ``xmi:``-namespaced attribute (e.g. ``xmi:idref``) from an EA element."""
    return element.get(_XMI2 + local)


@dataclass
class _UmlAttribute:
    owner_id: str
    name: str
    type_name: str | None
    description: str
    lower: str | None
    upper: str | None
    tags: dict[str, str] = field(default_factory=dict)


@dataclass
class _UmlClass:
    id: str
    name: str
    stereotype: str | None
    tagged_values: dict[str, str]
    abstract: bool = False
    attributes: list[_UmlAttribute] = field(default_factory=list)
    package: str = ""
    # Referenced by this model but defined in another file (an EA stub).
    external: bool = False


def load_feature_types_from_xmi(
    xmi_source: str | Path,
    *,
    username: str = "sosi",
    password: str = "sosi",
    http_get: HTTPGet | None = None,
    include_only_features: Sequence[str] | None = None,
    package: str | None = None,
    package_name: str | None = None,
) -> list[dict[str, Any]]:
    """Return feature type metadata extracted from an Enterprise Architect XMI file.

    Parameters
    ----------
    xmi_source:
        Either a local path to the XMI file or a fully qualified HTTP(S) URL.
    username, password:
        Optional basic-auth credentials used when ``xmi_source`` is fetched
        over HTTP. Defaults to the public ``sosi``/``sosi`` credentials.
    http_get:
        Optional HTTP function compatible with :func:`requests.get`. The callable
        can either accept ``(url, auth=...)`` or only ``(url)``. The return value
        must expose ``status_code``, ``raise_for_status()`` and either ``content``
        or ``text``.
    package, package_name:
        Restrict the result to feature types inside one ``UML:Package`` (and its
        sub-packages). Needed when several packages share one XMI file. ``package``
        is the EA package id (``EAPK_...``, the same id objektkatalog.geonorge.no
        uses); ``package_name`` is a fallback matched on the package name. Raises
        ``ValueError`` when the package is not in the file, rather than silently
        producing an empty or a mixed catalogue.
    """

    text = _load_xmi_text(xmi_source, username=username, password=password, http_get=http_get)
    feature_types = _parse_feature_types(text, package=package, package_name=package_name)
    return _filter_feature_types(feature_types, include_only_features)


def load_defined_class_names(
    xmi_source: str | Path,
    *,
    username: str = "sosi",
    password: str = "sosi",
    http_get: HTTPGet | None = None,
) -> set[str]:
    """Names of every class a model file defines.

    Used to work out which schema owns a type that another model only references.
    Unlike :func:`load_feature_types_from_xmi` this is not limited to feature
    types: data types and code lists matter too, because they are what a
    referencing model inlines when it cannot resolve them.
    """
    text = _load_xmi_text(
        xmi_source, username=username, password=password, http_get=http_get
    )
    root = ET.fromstring(text)
    names: set[str] = set()
    if _detect_xmi2(root):
        extension = root.find(_XMI2 + "Extension")
        container = extension.find("elements") if extension is not None else None
        for element in container.findall("element") if container is not None else []:
            if _x2(element, "type") != "uml:Class":
                continue
            name = (element.get("name") or "").strip()
            if name:
                names.add(name)
        return names
    for class_elem in root.findall(".//UML:Class", _NS):
        name = (class_elem.get("name") or "").strip()
        if name:
            names.add(name)
    return names


def _load_xmi_text(
    source: str | Path,
    *,
    username: str,
    password: str,
    http_get: HTTPGet | None,
) -> str:
    path_candidate = Path(str(source))
    if path_candidate.exists():
        return _read_file(path_candidate)

    source_str = str(source)
    if not source_str.lower().startswith(("http://", "https://")):
        raise FileNotFoundError(f"XMI source '{source}' does not exist.")

    getter = http_get or _default_http_get
    auth = (username, password) if username or password else None

    response = _invoke_getter(getter, source_str, auth=auth)

    status_code = getattr(response, "status_code", None)
    if status_code is not None and int(status_code) >= 400:
        raise RuntimeError(f"Request to '{source}' failed with status code {status_code}.")

    if hasattr(response, "raise_for_status"):
        response.raise_for_status()

    content: bytes | str
    if hasattr(response, "content"):
        content = response.content  # type: ignore[assignment]
    elif hasattr(response, "text"):
        content = response.text  # type: ignore[assignment]
    else:  # pragma: no cover - defensive fallback
        content = response.read()

    if isinstance(content, bytes):
        for encoding in ("utf-8", "cp1252", "latin-1"):
            try:
                return content.decode(encoding)
            except UnicodeDecodeError:
                continue
        return content.decode("utf-8", errors="replace")

    return content


def _default_http_get(url: str, *, auth: tuple[str, str] | None = None) -> Any:
    if requests is None:  # pragma: no cover - defensive: requests should be installed
        raise RuntimeError("The 'requests' library is required to fetch remote XMI files.")
    return requests.get(url, auth=auth, timeout=60)


def _invoke_getter(getter: HTTPGet, url: str, *, auth: tuple[str, str] | None) -> Any:
    try:
        return getter(url, auth=auth)
    except TypeError:
        return getter(url)


def _read_file(path: Path) -> str:
    data = path.read_bytes()
    for encoding in ("utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _class_ids_in_package(
    root: ET.Element, package: str | None, package_name: str | None
) -> set[str]:
    """Ids of every ``UML:Class`` inside the chosen package, nested packages included."""
    packages = root.findall(".//UML:Package", _NS)
    target = None
    if package and package.strip():
        target = next(
            (p for p in packages if _get_identifier(p) == package.strip()), None
        )
    if target is None and package_name and package_name.strip():
        wanted = package_name.strip().lower()
        matches = [p for p in packages if (p.get("name") or "").strip().lower() == wanted]
        if len(matches) > 1:
            raise ValueError(
                f"Package name '{package_name}' is ambiguous in the XMI file "
                f"({len(matches)} packages); set the package id."
            )
        target = matches[0] if matches else None
    if target is None:
        raise ValueError(
            f"Package '{package_name or package}' (id {package or '-'}) was not found "
            "in the XMI file."
        )
    return {
        class_id
        for class_elem in target.findall(".//UML:Class", _NS)
        if (class_id := _get_identifier(class_elem))
    }


def _package_descendants_xmi2(model: ET.Element, target_id: str) -> set[str]:
    """``target_id`` plus every nested ``uml:Package`` id below it.

    EA's extension ``<model package="…">`` points at a class' immediate package only, so
    to match the 1.1 behaviour (a package includes its sub-packages) we expand the chosen
    package to all its descendants via the ``<packagedElement>`` nesting in ``uml:Model``.
    """
    children: dict[str, list[str]] = {}
    for element in model.iter():
        if element.tag.rsplit("}", 1)[-1] != "packagedElement":
            continue
        if _x2(element, "type") != "uml:Package":
            continue
        pid = _x2(element, "id")
        if not pid:
            continue
        for child in element:
            if child.tag.rsplit("}", 1)[-1] != "packagedElement":
                continue
            if _x2(child, "type") != "uml:Package":
                continue
            cid = _x2(child, "id")
            if cid:
                children.setdefault(pid, []).append(cid)

    result: set[str] = set()
    stack = [target_id]
    while stack:
        pid = stack.pop()
        if pid in result:
            continue
        result.add(pid)
        stack.extend(children.get(pid, []))
    return result


def _class_ids_in_package_xmi2(
    root: ET.Element, package: str | None, package_name: str | None
) -> set[str]:
    """Ids of every EA-extension ``uml:Class`` inside the chosen package (XMI 2.1).

    Mirrors :func:`_class_ids_in_package` for the 2.1 layout: the package is matched by
    its ``xmi:id`` (the ``EAPK_…`` id objektkatalog.geonorge.no uses) or, as a fallback,
    by name; a class belongs to it when its extension ``<model package="…">`` resolves to
    the package or one of its sub-packages. Raises ``ValueError`` when the package is not
    in the file, rather than silently producing an empty or a mixed catalogue.
    """
    model = root.find(_UML2 + "Model")
    extension = root.find(_XMI2 + "Extension")
    package_names = _xmi2_package_names(model) if model is not None else {}

    target_id: str | None = None
    if package and package.strip() and package.strip() in package_names:
        target_id = package.strip()
    if target_id is None and package_name and package_name.strip():
        wanted = package_name.strip().lower()
        matches = [
            pid for pid, name in package_names.items() if name.strip().lower() == wanted
        ]
        if len(matches) > 1:
            raise ValueError(
                f"Package name '{package_name}' is ambiguous in the XMI file "
                f"({len(matches)} packages); set the package id."
            )
        target_id = matches[0] if matches else None
    if target_id is None or model is None:
        raise ValueError(
            f"Package '{package_name or package}' (id {package or '-'}) was not found "
            "in the XMI file."
        )

    target_ids = _package_descendants_xmi2(model, target_id)

    ids: set[str] = set()
    container = extension.find("elements") if extension is not None else None
    if container is not None:
        for element in container.findall("element"):
            if _x2(element, "type") != "uml:Class":
                continue
            class_id = _x2(element, "idref")
            model_ref = element.find("model")
            pkg_id = model_ref.get("package") if model_ref is not None else None
            if class_id and pkg_id in target_ids:
                ids.add(class_id)
    return ids


def _parse_feature_types(
    text: str, *, package: str | None = None, package_name: str | None = None
) -> list[dict[str, Any]]:
    root = ET.fromstring(text)
    # Enterprise Architect exports either legacy XMI 1.1 (UML 1.3, <UML:Class …>) or
    # XMI 2.1 (UML 2.1.1, <packagedElement …> + an EA extension block). Both are reduced
    # to the same intermediate model (classes/order/parents/stubs/associations) so the
    # feature-catalogue assembly below is shared. Package narrowing is resolved per format
    # because the two store packages differently (UML:Package nesting vs an EA <model> ref).
    if _detect_xmi2(root):
        classes, order, parents, stubs, associations = _collect_model_xmi2(root)
        allowed_ids = (
            _class_ids_in_package_xmi2(root, package, package_name)
            if (package or package_name)
            else None
        )
    else:
        classes, order, parents, stubs, associations = _collect_model_xmi1(root)
        # Only feature types are narrowed: code lists, data types and supertypes elsewhere
        # in the file stay available so the chosen package's attributes still resolve.
        allowed_ids = (
            _class_ids_in_package(root, package, package_name)
            if (package or package_name)
            else None
        )
    return _assemble_feature_types(
        classes, order, parents, stubs, associations, allowed_ids=allowed_ids
    )


def _collect_model_xmi1(
    root: ET.Element,
) -> tuple[dict[str, _UmlClass], list[str], dict[str, list[str]], dict[str, _UmlClass], dict[str, list[dict[str, Any]]]]:
    extra_tagged = _collect_global_tagged_values(root)
    package_by_class_id = _collect_class_packages(root)
    classes, order = _collect_classes(root, extra_tagged, package_by_class_id)
    parents = _collect_generalizations(root)
    # Stubs are registered alongside the real classes so associations that cross
    # into another model can be resolved. They are not feature types themselves
    # and are filtered out again below.
    stubs = _collect_class_stubs(root)
    classes.update(stubs)
    associations = _collect_associations(root, classes)
    return classes, order, parents, stubs, associations


def _assemble_feature_types(
    classes: dict[str, _UmlClass],
    order: list[str],
    parents: dict[str, list[str]],
    stubs: dict[str, _UmlClass],
    associations: dict[str, list[dict[str, Any]]],
    *,
    allowed_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    # Stubs are deliberately left out: a stub carries no stereotype, so letting one
    # shadow a real class of the same name would stop nested datatypes from being
    # expanded on attributes that reference it.
    classes_by_name = {
        info.name: info for info in classes.values() if not info.external
    }
    codelists = _build_code_lists(
        {
            cid: info
            for cid, info in classes.items()
            if _is_codelist_stereotype(info.stereotype)
        }
    )

    feature_types: list[dict[str, Any]] = []
    for class_id in order:
        info = classes[class_id]
        if not info.stereotype or info.stereotype.lower() != "featuretype":
            continue
        if allowed_ids is not None and class_id not in allowed_ids:
            continue
        feature_types.append(
            _build_feature_type(
                info,
                classes,
                classes_by_name,
                parents,
                codelists,
                associations,
            )
        )

    feature_types.extend(
        _build_external_references(feature_types, stubs, associations)
    )

    return feature_types


def _collect_model_xmi2(
    root: ET.Element,
) -> tuple[dict[str, _UmlClass], list[str], dict[str, list[str]], dict[str, _UmlClass], dict[str, list[dict[str, Any]]]]:
    """Reduce an EA XMI 2.1 export to the same intermediate model as the 1.1 path.

    Classes, stereotypes, tagged values, documentation and attribute types come from EA's
    ``<xmi:Extension>`` block (richer and flatter than the UML2 structural model, where
    attribute types are id-references). Package names and generalizations come from
    ``<uml:Model>``. Stubs (a 1.1 cross-file concept) are not represented, so association
    partners outside this file are simply dropped — matching a self-contained catalogue.
    """
    model = root.find(_UML2 + "Model")
    extension = root.find(_XMI2 + "Extension")

    package_names = _xmi2_package_names(model) if model is not None else {}
    classes, order = _xmi2_classes(extension, package_names) if extension is not None else ({}, [])
    parents = _xmi2_generalizations(model) if model is not None else {}
    associations = _xmi2_associations(extension, classes) if extension is not None else {}
    stubs: dict[str, _UmlClass] = {}
    return classes, order, parents, stubs, associations


def _xmi2_package_names(model: ET.Element) -> dict[str, str]:
    """Map every ``<packagedElement xmi:type="uml:Package">`` id to its name."""
    names: dict[str, str] = {}
    for element in model.iter():
        if element.tag.rsplit("}", 1)[-1] != "packagedElement":
            continue
        if _x2(element, "type") != "uml:Package":
            continue
        pkg_id = _x2(element, "id")
        name = (element.get("name") or "").strip()
        if pkg_id and name:
            names[pkg_id] = name
    return names


def _xmi2_generalizations(model: ET.Element) -> dict[str, list[str]]:
    """Subtype-id -> [supertype-id], read from each class' nested <generalization>.

    In UML2 the ``<generalization>`` is owned by the specific (sub) class and its
    ``general`` attribute points at the general (super) class.
    """
    parents: dict[str, list[str]] = {}
    for element in model.iter():
        if element.tag.rsplit("}", 1)[-1] != "packagedElement":
            continue
        if _x2(element, "type") != "uml:Class":
            continue
        subtype = _x2(element, "id")
        if not subtype:
            continue
        for child in element:
            if child.tag.rsplit("}", 1)[-1] != "generalization":
                continue
            supertype = child.get("general")
            if supertype:
                parents.setdefault(subtype, []).append(supertype)
    return parents


def _xmi2_tags(owner: ET.Element) -> dict[str, str]:
    """Read EA ``<tags><tag name= value=/>`` into a flat dict (notes stripped)."""
    tags: dict[str, str] = {}
    container = owner.find("tags")
    if container is None:
        return tags
    for tag in container.findall("tag"):
        name = tag.get("name")
        if name:
            tags[name] = _strip_tagged_notes(tag.get("value") or "")
    return tags


def _xmi2_attributes(element: ET.Element, owner_id: str) -> list[_UmlAttribute]:
    """Build attributes from an EA extension class' ``<attributes><attribute>`` list.

    The type name is taken directly from ``<properties type="…">`` (a plain name, not an
    id-reference), the description from ``<documentation value="…">`` and the multiplicity
    from ``<bounds lower= upper=/>`` — mirroring what the 1.1 collector extracts.
    """
    attributes: list[_UmlAttribute] = []
    container = element.find("attributes")
    if container is None:
        return attributes
    for attr in container.findall("attribute"):
        name = (attr.get("name") or "").strip()
        props = attr.find("properties")
        type_name = (props.get("type") if props is not None else None) or None
        bounds = attr.find("bounds")
        lower = bounds.get("lower") if bounds is not None else None
        upper = bounds.get("upper") if bounds is not None else None
        documentation = attr.find("documentation")
        description = (
            _clean_text(documentation.get("value")) if documentation is not None else ""
        )
        tags = _xmi2_tags(attr)
        attributes.append(
            _UmlAttribute(
                owner_id=owner_id,
                name=name,
                type_name=type_name,
                description=description,
                lower=lower,
                upper=upper,
                tags=tags,
            )
        )
    return attributes


def _xmi2_classes(
    extension: ET.Element, package_names: Mapping[str, str]
) -> tuple[dict[str, _UmlClass], list[str]]:
    classes: dict[str, _UmlClass] = {}
    order: list[str] = []
    container = extension.find("elements")
    if container is None:
        return classes, order

    for element in container.findall("element"):
        if _x2(element, "type") != "uml:Class":
            continue
        class_id = _x2(element, "idref")
        if not class_id:
            continue
        name = (element.get("name") or "").strip()
        props = element.find("properties")
        stereotype = (props.get("stereotype") if props is not None else None) or None
        documentation = (props.get("documentation") if props is not None else "") or ""
        abstract = (
            (props.get("isAbstract") if props is not None else "false") or "false"
        ).strip().lower() == "true"

        tagged_values = _xmi2_tags(element)
        # Documentation is a <properties> attribute in 2.1, but the 1.1 code reads it as a
        # tagged value named "documentation" (via _build_feature_type / _build_code_lists).
        if documentation:
            tagged_values["documentation"] = _strip_tagged_notes(documentation)

        model = element.find("model")
        pkg_id = model.get("package") if model is not None else None
        package = package_names.get(pkg_id or "", "")

        classes[class_id] = _UmlClass(
            id=class_id,
            name=name,
            stereotype=stereotype,
            tagged_values=tagged_values,
            abstract=abstract,
            attributes=_xmi2_attributes(element, class_id),
            package=package,
        )
        order.append(class_id)

    return classes, order


def _xmi2_associations(
    extension: ET.Element, classes: Mapping[str, _UmlClass]
) -> dict[str, list[dict[str, Any]]]:
    """Associations from EA ``<connectors>``, mirroring the 1.1 navigability rules.

    Each connector has a ``<source>`` and ``<target>`` end carrying an id-reference, an
    optional role name, a ``multiplicity`` and an ``isNavigable`` modifier. When neither
    end is explicitly navigable both directions are emitted (as in the 1.1 collector).
    """
    associations: dict[str, list[dict[str, Any]]] = {}
    container = extension.find("connectors")
    if container is None:
        return associations

    for connector in container.findall("connector"):
        props = connector.find("properties")
        ea_type = (props.get("ea_type") if props is not None else "") or ""
        if ea_type not in ("Association", "Aggregation"):
            continue

        ends: list[tuple[str, str, str, bool | None]] = []
        for tag in ("source", "target"):
            end = connector.find(tag)
            if end is None:
                continue
            end_id = _x2(end, "idref")
            if not end_id:
                continue
            role_elem = end.find("role")
            role = (role_elem.get("name") if role_elem is not None else "") or ""
            type_elem = end.find("type")
            multiplicity = (type_elem.get("multiplicity") if type_elem is not None else "") or ""
            modifiers = end.find("modifiers")
            navigable = _parse_bool(modifiers.get("isNavigable")) if modifiers is not None else None
            ends.append((end_id, role, multiplicity, navigable))

        if len(ends) < 2:
            continue
        explicit_true = any(navigable is True for (_, _, _, navigable) in ends)

        for idx, (near_id, near_role, near_mult, _) in enumerate(ends):
            for other_idx, (far_id, far_role, far_mult, far_nav) in enumerate(ends):
                if idx == other_idx:
                    continue
                if explicit_true and far_nav is not True:
                    continue
                far_info = classes.get(far_id)
                if not far_info:
                    continue

                entry: dict[str, Any] = {"target": far_info.name}
                if far_role:
                    entry["role"] = far_role
                far_lower, far_upper = _split_range(far_mult)
                if far_lower or far_upper:
                    entry["cardinality"] = _format_cardinality(far_lower, far_upper)
                if near_role:
                    entry["sourceRole"] = near_role
                near_lower, near_upper = _split_range(near_mult)
                if near_lower or near_upper:
                    entry["sourceCardinality"] = _format_cardinality(near_lower, near_upper)
                associations.setdefault(near_id, []).append(entry)

    return associations


def _collect_class_stubs(root: ET.Element) -> dict[str, _UmlClass]:
    """Classes referenced by this model but defined in another file.

    Enterprise Architect writes them as ``<EAStub UMLType="Class"/>`` carrying
    only a name and an id -- no stereotype, no attributes, and no pointer to the
    file that owns them.
    """
    stubs: dict[str, _UmlClass] = {}
    for element in root.iter():
        if not element.tag.endswith("EAStub"):
            continue
        if (element.get("UMLType") or "").strip().lower() != "class":
            continue
        stub_id = element.get("xmi.id")
        name = (element.get("name") or "").strip()
        if not stub_id or not name:
            continue
        stubs[stub_id] = _UmlClass(
            id=stub_id, name=name, stereotype=None, tagged_values={}, external=True
        )
    return stubs


def _build_external_references(
    feature_types: Sequence[Mapping[str, Any]],
    stubs: Mapping[str, _UmlClass],
    associations: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    """Emit the stubs that take part in an association with a feature type.

    Association partners and supertypes of a feature type are included. A stub
    that merely appears as the *subtype* of a generalization is an external model specialising ours -- an
    inbound realization, not something this model imports -- and a stub used only
    as an attribute type already shows up as the type text on that attribute.
    """
    known = {
        str(entry.get("name")): entry
        for entry in feature_types
        if isinstance(entry, Mapping) and entry.get("name")
    }

    used: dict[str, list[dict[str, Any]]] = {}

    # The stub owns the navigable end: "Arealplan --> RpOmraade".
    for stub_id, stub in stubs.items():
        # A file can hold both a real class and a stub of the same name, e.g. when
        # the class also appears on a diagram owned by another package. The real
        # definition wins; emitting the stub too would duplicate the box.
        if stub.name in known:
            continue
        entries = [
            dict(entry)
            for entry in associations.get(stub_id, [])
            if str(entry.get("target")) in known
        ]
        if entries:
            used.setdefault(stub.name, []).extend(entries)

    # A feature type points at the stub: the box is needed for the line to land.
    # That holds for a supertype too: a feature type that specialises a class
    # from another model file needs it, or the inheritance is lost downstream.
    stub_names = {stub.name for stub in stubs.values() if stub.name not in known}
    for entry in feature_types:
        relationships = entry.get("relationships")
        if not isinstance(relationships, Mapping):
            continue
        for association in relationships.get("associations") or []:
            target = str(association.get("target") or "")
            if target in stub_names:
                used.setdefault(target, [])
        for supertype in relationships.get("inheritance") or []:
            if str(supertype) in stub_names:
                used.setdefault(str(supertype), [])

    external: list[dict[str, Any]] = []
    for name in sorted(used):
        external.append(
            {
                "name": name,
                "description": "",
                "external": True,
                "attributes": [],
                "relationships": {
                    "inheritance": [],
                    "associations": used[name],
                },
            }
        )
    return external


def _filter_feature_types(
    feature_types: list[dict[str, Any]],
    allowed_names: Sequence[str] | None,
) -> list[dict[str, Any]]:
    if not allowed_names:
        return feature_types
    allowed = {name.strip().lower() for name in allowed_names if name.strip()}
    if not allowed:
        return feature_types
    filtered: list[dict[str, Any]] = []
    for feature_type in feature_types:
        name = feature_type.get("name")
        if isinstance(name, str) and name.strip().lower() in allowed:
            filtered.append(feature_type)
    return filtered


def _collect_classes(
    root: ET.Element,
    extra_tagged: Mapping[str, Mapping[str, str]] | None = None,
    package_by_class_id: Mapping[str, str] | None = None,
) -> tuple[dict[str, _UmlClass], list[str]]:
    classes: dict[str, _UmlClass] = {}
    order: list[str] = []
    extra_tagged = extra_tagged or {}
    package_by_class_id = package_by_class_id or {}

    for class_elem in root.findall(".//UML:Class", _NS):
        class_id = _get_identifier(class_elem)
        if not class_id:
            continue
        name = class_elem.get("name", "").strip()
        stereotype = _extract_stereotype(class_elem)
        tagged_values = _extract_tagged_values(class_elem)
        tagged_values.update(extra_tagged.get(class_id, {}))
        attributes = _collect_attributes(class_elem, class_id, extra_tagged)
        abstract = class_elem.get("isAbstract", "false").lower() == "true"
        info = _UmlClass(
            id=class_id,
            name=name,
            stereotype=stereotype,
            tagged_values=tagged_values,
            abstract=abstract,
            attributes=attributes,
            package=package_by_class_id.get(class_id, ""),
        )
        classes[class_id] = info
        order.append(class_id)

    return classes, order


def _collect_class_packages(root: ET.Element) -> dict[str, str]:
    """Walk the XMI tree and map each class id to its enclosing UML:Package name.

    Walks from each ``UML:Package`` down through any nested
    ``UML:Namespace.ownedElement`` containers to all descendant ``UML:Class``
    elements. Nested packages are not flattened; the *innermost* package name
    wins (so a class inside a sub-package gets the sub-package name).
    """
    mapping: dict[str, str] = {}
    for package in root.findall(".//UML:Package", _NS):
        pkg_name = (package.get("name") or "").strip()
        if not pkg_name:
            continue
        for class_elem in package.findall(".//UML:Class", _NS):
            class_id = _get_identifier(class_elem)
            if not class_id:
                continue
            # Only overwrite when we are deeper than the previous mapping.
            # Since findall returns descendants in document order and we
            # iterate packages outer->inner, the inner package will overwrite
            # the outer one, which is what we want.
            mapping[class_id] = pkg_name
    return mapping


def _collect_attributes(
    class_elem: ET.Element,
    owner_id: str,
    extra_tagged: Mapping[str, Mapping[str, str]] | None = None,
) -> list[_UmlAttribute]:
    attributes: list[_UmlAttribute] = []
    extra_tagged = extra_tagged or {}
    feature_container = class_elem.find("UML:Classifier.feature", _NS)
    if feature_container is None:
        return attributes

    for attr_elem in feature_container.findall("UML:Attribute", _NS):
        tags = _extract_tagged_values(attr_elem)
        attr_id = _get_identifier(attr_elem)
        if attr_id:
            tags.update(extra_tagged.get(attr_id, {}))
        type_name = tags.get("type") or _extract_type_name(attr_elem)
        lower, upper = _extract_bounds(attr_elem, tags)
        description = _clean_text(tags.get("description"))
        attribute = _UmlAttribute(
            owner_id=owner_id,
            name=attr_elem.get("name", "").strip(),
            type_name=type_name,
            description=description,
            lower=lower,
            upper=upper,
            tags=tags,
        )
        attributes.append(attribute)

    return attributes


def _collect_global_tagged_values(root: ET.Element) -> dict[str, dict[str, str]]:
    values: dict[str, dict[str, str]] = {}
    for tagged in root.findall(".//UML:TaggedValue", _NS):
        model_element = tagged.get("modelElement")
        if not model_element:
            continue
        tag = tagged.get("tag")
        if not tag:
            continue
        value = tagged.get("value") or ""
        values.setdefault(model_element, {})[tag] = _strip_tagged_notes(value)
    return values


def _collect_generalizations(root: ET.Element) -> dict[str, list[str]]:
    parents: dict[str, list[str]] = {}
    for generalization in root.findall(".//UML:Generalization", _NS):
        subtype = generalization.get("subtype")
        supertype = generalization.get("supertype")
        if not subtype or not supertype:
            continue
        parents.setdefault(subtype, []).append(supertype)
    return parents


def _collect_associations(root: ET.Element, classes: Mapping[str, _UmlClass]) -> dict[str, list[dict[str, Any]]]:
    associations: dict[str, list[dict[str, Any]]] = {}
    for association in root.findall(".//UML:Association", _NS):
        ends = association.findall("UML:Association.connection/UML:AssociationEnd", _NS)
        if len(ends) < 2:
            continue

        end_infos: list[tuple[ET.Element, str, bool | None]] = []
        explicit_true = False
        for end in ends:
            source_id = end.get("type")
            if not source_id:
                continue
            nav_value = _association_end_is_navigable(end)
            if nav_value is True:
                explicit_true = True
            end_infos.append((end, source_id, nav_value))

        for idx, (end, source_id, _) in enumerate(end_infos):
            for other_idx, (other, target_id, other_nav) in enumerate(end_infos):
                if idx == other_idx:
                    continue
                if explicit_true and other_nav is not True:
                    continue
                target_info = classes.get(target_id)
                if not target_info:
                    continue

                role = other.get("name") or ""
                lower, upper = _extract_association_bounds(other)
                cardinality = _format_cardinality(lower, upper) if (lower or upper) else ""

                entry: dict[str, Any] = {"target": target_info.name}
                if role:
                    entry["role"] = role
                if cardinality:
                    entry["cardinality"] = cardinality
                # The near end as well: only both multiplicities together tell a
                # one-to-many association from a many-to-many one, and the reverse
                # entry is missing when the association is navigable one way only.
                source_role = end.get("name") or ""
                if source_role:
                    entry["sourceRole"] = source_role
                source_lower, source_upper = _extract_association_bounds(end)
                if source_lower or source_upper:
                    entry["sourceCardinality"] = _format_cardinality(source_lower, source_upper)
                associations.setdefault(source_id, []).append(entry)

    return associations


def _build_code_lists(classes: Mapping[str, _UmlClass]) -> dict[str, dict[str, Any]]:
    listings: dict[str, dict[str, Any]] = {}
    for class_info in classes.values():
        values: list[dict[str, str]] = []
        for attribute in class_info.attributes:
            code = attribute.tags.get("code")
            value = code or attribute.name
            # `attribute.description` already holds the cleaned description in both the
            # XMI 1.1 path (from the "description" tagged value) and the XMI 2.1 path
            # (from <documentation>), so it works regardless of export format.
            label = attribute.description or _clean_text(attribute.tags.get("description")) or value
            entry_value = {"value": value, "label": label}
            # A SOSI code carries three things: the value (the <<code>> tagged
            # value), the UML name as its human-readable title, and the
            # description. Without a <<code>> the name IS the value, so there is
            # no separate title to keep.
            if code and attribute.name and attribute.name != value:
                entry_value["title"] = attribute.name
            values.append(entry_value)
        definition = _clean_text(class_info.tagged_values.get("documentation"))
        entry: dict[str, Any] = {}
        # Keep the stereotype: ShapeChange encodes <<codeList>> and <<enumeration>>
        # differently, and it cannot be recovered from the values alone.
        kind = (class_info.stereotype or "").strip().lower()
        if kind in {"codelist", "enumeration"}:
            entry["kind"] = kind
        if values:
            entry["listedValues"] = values
        if definition:
            entry["definition"] = definition
        as_dictionary = class_info.tagged_values.get("asDictionary")
        if as_dictionary:
            entry["asDictionary"] = as_dictionary
        code_list = class_info.tagged_values.get("codeList")
        if code_list:
            entry["codeList"] = code_list
        if entry:
            listings[class_info.name] = entry
    return listings


# SOSI tagged values worth carrying into the feature catalogue JSON. The XMI files
# hold dozens of tags; an allow-list keeps the JSON readable and stable. These are
# the ones Kartverket's ShapeChange add-in passes as addTaggedValues, and SOSI_navn
# is the one that shows up as sc:taggedValue appinfo in the published Geonorge
# application schemas.
RETAINED_TAGGED_VALUES: tuple[str, ...] = ("SOSI_navn", "SOSI_verdi", "NVDB_ID")


def _retained_tagged_values(tags: Mapping[str, str]) -> dict[str, str]:
    retained: dict[str, str] = {}
    for name in RETAINED_TAGGED_VALUES:
        value = _clean_text(tags.get(name))
        if value:
            retained[name] = value
    return retained


def _build_feature_type(
    class_info: _UmlClass,
    classes_by_id: Mapping[str, _UmlClass],
    classes_by_name: Mapping[str, _UmlClass],
    parents: Mapping[str, Sequence[str]],
    codelists: Mapping[str, Mapping[str, Any]],
    associations: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    inherited = _collect_attributes_with_inheritance(class_info.id, classes_by_id, parents)

    attributes: list[dict[str, Any]] = []

    for attribute in inherited:
        converted = _convert_attribute(
            attribute,
            classes_by_id,
            classes_by_name,
            parents,
            codelists,
            visited_types=set(),
        )
        if converted:
            attributes.append(converted)

    description = _clean_text(class_info.tagged_values.get("documentation"))

    parent_names = [classes_by_id[parent].name for parent in parents.get(class_info.id, []) if parent in classes_by_id]
    association_entries = list(associations.get(class_info.id, []))
    relationships: dict[str, Any] = {
        "inheritance": parent_names,
        "associations": association_entries,
    }

    feature_dict: dict[str, Any] = {
        "name": class_info.name,
        "description": description,
        "attributes": attributes,
        "abstract": class_info.abstract,
        "relationships": relationships,
    }

    if class_info.package:
        feature_dict["package"] = class_info.package

    retained = _retained_tagged_values(class_info.tagged_values)
    if retained:
        feature_dict["taggedValues"] = retained

    return feature_dict


def _collect_attributes_with_inheritance(
    class_id: str,
    classes_by_id: Mapping[str, _UmlClass],
    parents: Mapping[str, Sequence[str]],
) -> list[_UmlAttribute]:
    info = classes_by_id.get(class_id)
    if not info:
        return []
    direct_attrs: list[_UmlAttribute] = []
    positions: dict[str, int] = {}
    for attribute in info.attributes:
        key = _attribute_display_name(attribute)
        if not key:
            continue
        if key in positions:
            direct_attrs[positions[key]] = attribute
        else:
            positions[key] = len(direct_attrs)
            direct_attrs.append(attribute)
    return direct_attrs


def _build_inheritance_chain(
    class_id: str,
    parents: Mapping[str, Sequence[str]],
) -> list[str]:
    chain: list[str] = []
    visited: set[str] = set()

    def visit(current: str) -> None:
        if current in visited:
            return
        visited.add(current)
        for parent in parents.get(current, []):
            visit(parent)
        chain.append(current)

    visit(class_id)
    return chain


def _convert_attribute(
    attribute: _UmlAttribute,
    classes_by_id: Mapping[str, _UmlClass],
    classes_by_name: Mapping[str, _UmlClass],
    parents: Mapping[str, Sequence[str]],
    codelists: Mapping[str, Mapping[str, Any]],
    visited_types: set[str],
) -> dict[str, Any]:
    name = _attribute_display_name(attribute)
    if not name:
        return {}

    attr_type = attribute.tags.get("type") or attribute.type_name or "CharacterString"

    entry: dict[str, Any] = {
        "name": name,
        "type": attr_type,
    }

    if attribute.description:
        entry["description"] = attribute.description

    cardinality = _format_cardinality(
        attribute.lower or attribute.tags.get("lowerBound"),
        attribute.upper or attribute.tags.get("upperBound"),
    )
    if cardinality:
        entry["cardinality"] = cardinality

    value_domain = _build_value_domain(attr_type, codelists)
    external_codelist = attribute.tags.get("defaultCodeSpace")
    if external_codelist:
        if value_domain is None:
            value_domain = {}
        else:
            value_domain = dict(value_domain)
        value_domain["codeList"] = external_codelist
    as_dictionary = attribute.tags.get("asDictionary")
    if as_dictionary:
        if value_domain is None:
            value_domain = {}
        else:
            value_domain = dict(value_domain)
        value_domain["asDictionary"] = as_dictionary
    if value_domain:
        entry["valueDomain"] = value_domain

    retained = _retained_tagged_values(attribute.tags)
    if retained:
        entry["taggedValues"] = retained

    data_type = classes_by_name.get(attr_type)
    if data_type and data_type.stereotype and data_type.stereotype.lower() == "datatype" and data_type.id not in visited_types:
        nested_types = set(visited_types)
        nested_types.add(data_type.id)
        nested_attributes = _collect_attributes_with_inheritance(data_type.id, classes_by_id, parents)
        nested_entries: list[dict[str, Any]] = []
        for nested in nested_attributes:
            converted = _convert_attribute(
                nested,
                classes_by_id,
                classes_by_name,
                parents,
                codelists,
                visited_types=nested_types,
            )
            if converted:
                nested_entries.append(converted)
        if nested_entries:
            entry["attributes"] = nested_entries
        # Definisjonen av selve datatypen (ikke egenskapen som bruker den).
        type_description = _clean_text(data_type.tagged_values.get("documentation"))
        if type_description:
            entry["typeDescription"] = type_description

    return entry


def _build_value_domain(
    attr_type: str | None,
    codelists: Mapping[str, Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    if not attr_type:
        return None
    codelist = codelists.get(attr_type)
    if not codelist:
        return None
    if not isinstance(codelist, Mapping):
        return None

    domain: dict[str, Any] = {}
    kind = codelist.get("kind")
    if isinstance(kind, str) and kind.strip():
        domain["kind"] = kind.strip()
    listed_values = codelist.get("listedValues")
    if isinstance(listed_values, Sequence) and not isinstance(listed_values, (str, bytes)):
        domain["listedValues"] = list(listed_values)
    definition = codelist.get("definition")
    if isinstance(definition, str) and definition.strip():
        domain["definition"] = definition.strip()
    as_dictionary = codelist.get("asDictionary")
    if isinstance(as_dictionary, str) and as_dictionary.strip():
        domain["asDictionary"] = as_dictionary.strip()
    code_list = codelist.get("codeList")
    if isinstance(code_list, str) and code_list.strip():
        domain["codeList"] = code_list.strip()

    return domain or None


def _attribute_display_name(attribute: _UmlAttribute) -> str:
    name = attribute.name
    return name.strip() if name else ""


def _format_cardinality(lower: str | None, upper: str | None) -> str:
    lower_value = (lower or "").strip()
    upper_value = (upper or "").strip()

    if not lower_value:
        lower_value = "0"
    if not upper_value:
        upper_value = "1"
    if upper_value in {"-1", "*", "n"}:
        upper_value = "*"

    if lower_value == upper_value:
        return lower_value
    return f"{lower_value}..{upper_value}"


def _extract_stereotype(element: ET.Element) -> str | None:
    stereotype = element.find("UML:ModelElement.stereotype/UML:Stereotype", _NS)
    if stereotype is not None:
        name = stereotype.get("name")
        if name:
            return name
        ref = stereotype.get("xmi.idref")
        if ref:
            return ref
    return None


def _extract_tagged_values(element: ET.Element) -> dict[str, str]:
    values: dict[str, str] = {}
    container = element.find("UML:ModelElement.taggedValue", _NS)
    if container is None:
        return values
    for tagged in container.findall("UML:TaggedValue", _NS):
        tag = tagged.get("tag")
        value = tagged.get("value")
        if tag:
            values[tag] = _strip_tagged_notes(value if value is not None else "")
    return values


def _strip_tagged_notes(value: str) -> str:
    if not value:
        return ""
    if "#NOTES#" in value:
        return value.split("#NOTES#", 1)[0].strip()
    return value.strip()


def _is_codelist_stereotype(stereotype: str | None) -> bool:
    if not stereotype:
        return False
    normalized = stereotype.strip().lower()
    return normalized in {"codelist", "enumeration"}


def _extract_type_name(attribute: ET.Element) -> str | None:
    type_elem = attribute.find("UML:StructuralFeature.type/UML:Classifier", _NS)
    if type_elem is None:
        return None
    for child in type_elem:
        name = child.get("name")
        if name:
            return name
    return None


def _extract_bounds(
    attribute: ET.Element,
    tags: Mapping[str, str],
) -> tuple[str | None, str | None]:
    multiplicity = attribute.find(
        "UML:StructuralFeature.multiplicity/UML:Multiplicity/UML:Multiplicity.range/UML:MultiplicityRange",
        _NS,
    )
    if multiplicity is not None:
        return multiplicity.get("lower"), multiplicity.get("upper")
    return tags.get("lowerBound"), tags.get("upperBound")


def _extract_association_bounds(end: ET.Element) -> tuple[str | None, str | None]:
    multiplicity_attr = end.get("multiplicity")
    if multiplicity_attr:
        return _split_range(multiplicity_attr)

    multiplicity = end.find(
        "UML:AssociationEnd.multiplicity/UML:Multiplicity/UML:Multiplicity.range/UML:MultiplicityRange",
        _NS,
    )
    if multiplicity is not None:
        return multiplicity.get("lower"), multiplicity.get("upper")
    return None, None


def _association_end_is_navigable(end: ET.Element) -> bool | None:
    raw = end.get("isNavigable") or end.get("navigable")
    parsed = _parse_bool(raw)
    if parsed is not None:
        return parsed

    nav_elem = end.find("UML:AssociationEnd.isNavigable", _NS)
    if nav_elem is not None:
        raw = nav_elem.get("xmi.value") or nav_elem.get("value")
        parsed = _parse_bool(raw)
        if parsed is not None:
            return parsed
        bool_expr = nav_elem.find(".//UML:BooleanExpression", _NS)
        if bool_expr is not None:
            raw = bool_expr.get("body") or (bool_expr.text or "")
            parsed = _parse_bool(raw)
            if parsed is not None:
                return parsed

    return None


def _parse_bool(value: str | None) -> bool | None:
    if value is None:
        return None
    text = value.strip().lower()
    if text in {"true", "1", "yes"}:
        return True
    if text in {"false", "0", "no"}:
        return False
    return None


def _get_identifier(element: ET.Element) -> str | None:
    return element.get("xmi.id") or element.get("{http://www.omg.org/XMI}id")


def _clean_text(value: str | None) -> str:
    if not value:
        return ""
    text = html.unescape(value)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(part.strip() for part in text.splitlines()).strip()
    return text


def _split_range(value: str) -> tuple[str | None, str | None]:
    if ".." in value:
        lower, upper = value.split("..", 1)
        return lower or None, upper or None
    return value, value
