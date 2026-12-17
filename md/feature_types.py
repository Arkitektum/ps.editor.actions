"""Render feature type metadata to Markdown."""
from __future__ import annotations

import argparse
import json
import re
from collections.abc import Mapping, Sequence
from html import escape, unescape
from pathlib import Path
from typing import Any

__all__ = [
    "render_feature_types_to_markdown",
    "render_feature_types_by_package",
    "collect_codelists",
    "_gather_feature_types_from_file",
    "_render_markdown_section",
    "main",
]

_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_HTML_BREAK_RE = re.compile(r"&lt;br\s*/?&gt;", re.IGNORECASE)
_URL_RE = re.compile(r"(https?://[^\s<>()]+)", re.IGNORECASE)
_TRAILING_PUNCTUATION = ".,:;!?)]"
# Bruddpunkter i camelCase- og snake_case-navn, slik at lange egenskaps- og
# typenavn brekker ved ordgrensene i stedet for aa gjoere tabellen for bred.
_WORD_BOUNDARY_RE = re.compile(r"(?<=[a-zæøå0-9])(?=[A-ZÆØÅ])|(?<=_)(?=[^_])")


def render_feature_types_to_markdown(
    feature_types: Sequence[Mapping[str, Any]],
    *,
    heading_level: int = 4,
    include_descriptions: bool = True,
    include_codelists: bool = False,
    link_codelists: bool | None = None,
) -> str:
    """Convert feature type metadata into Markdown tables.

    ``link_codelists`` lenker kodeliste-typer i tabellen til kodelistens
    overskrift. Standard er aa lenke naar kodelistene rendres i samme dokument.
    """
    if link_codelists is None:
        link_codelists = include_codelists

    if not isinstance(feature_types, Sequence) or isinstance(feature_types, (str, bytes)):
        raise TypeError("feature_types must be a sequence of mappings")

    heading_level = max(1, int(heading_level))
    by_name = _index_by_name(feature_types)
    output = _render_feature_type_tables(
        feature_types,
        by_name,
        heading_level=heading_level,
        include_descriptions=include_descriptions,
        link_codelists=link_codelists,
    )
    if not include_codelists:
        return output

    codelists_body = _render_codelists_section(feature_types, heading_level=heading_level)
    if not codelists_body:
        return output

    title_level = max(1, heading_level - 1)
    codelists_heading = "#" * title_level + " Kodelister"
    if output:
        return f"{output}\n\n{codelists_heading}\n\n{codelists_body}"
    return f"{codelists_heading}\n\n{codelists_body}"


def render_feature_types_by_package(
    feature_types: Sequence[Mapping[str, Any]],
    *,
    heading_level: int = 5,
    include_descriptions: bool = True,
    include_codelists: bool = True,
) -> dict[str, str]:
    """Tabellene og kodelistene for hver pakke, nøklet på pakkenavn.

    Pakkene kommer i alfabetisk rekkefølge (samme som diagrammene per pakke), med
    objekttyper uten pakke under nøkkelen ``""`` først. Arvede egenskaper slås opp i
    hele modellen. En kodeliste har ingen pakke i dataene, så den vises i den første
    pakken der en objekttype bruker den. Pakker uten innhold er utelatt.
    """
    if not isinstance(feature_types, Sequence) or isinstance(feature_types, (str, bytes)):
        raise TypeError("feature_types must be a sequence of mappings")
    heading_level = max(1, int(heading_level))
    by_name = _index_by_name(feature_types)

    groups: dict[str, list[Mapping[str, Any]]] = {}
    for feature_type in feature_types:
        package = str(feature_type.get("package", "") or "").strip()
        groups.setdefault(package, []).append(feature_type)

    shown_codelists: set[str] = set()
    sections: dict[str, str] = {}
    for package in sorted(groups):
        members = groups[package]
        parts: list[str] = []
        tables = _render_feature_type_tables(
            members,
            by_name,
            heading_level=heading_level,
            include_descriptions=include_descriptions,
            link_codelists=include_codelists,
        )
        if tables:
            parts.append(tables)
        if include_codelists:
            codelists = _render_codelists_section(
                members, heading_level=heading_level, skip=shown_codelists
            )
            if codelists:
                parts.append(codelists)
        if parts:
            sections[package] = "\n\n".join(parts)
    return sections


def _index_by_name(
    feature_types: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    by_name: dict[str, Mapping[str, Any]] = {}
    for feature_type in feature_types:
        if not isinstance(feature_type, Mapping):
            raise TypeError("Each feature type entry must be a mapping")
        type_name = str(feature_type.get("name", "")).strip()
        if type_name and type_name not in by_name:
            by_name[type_name] = feature_type
    return by_name


def _render_feature_type_tables(
    feature_types: Sequence[Mapping[str, Any]],
    by_name: Mapping[str, Mapping[str, Any]],
    *,
    heading_level: int,
    include_descriptions: bool,
    link_codelists: bool,
) -> str:
    heading_prefix = "#" * heading_level
    sections: list[str] = []
    for feature_type in feature_types:
        if _is_external(feature_type):
            continue

        name = str(feature_type.get("name", "Unnamed feature type")).strip() or "Unnamed feature type"
        if feature_type.get("abstract") is True:
            name = f"{name} (abstrakt)"
        section_lines: list[str] = [f"{heading_prefix} {name}"]

        paragraphs: list[str] = []
        description = feature_type.get("description")
        if include_descriptions and isinstance(description, str):
            normalized = _normalize_text(description)
            if normalized:
                paragraphs.append(normalized)

        geometry_obj = feature_type.get("geometry")
        geometry_description = _format_geometry_metadata(geometry_obj)
        if geometry_description and include_descriptions:
            paragraphs.append(geometry_description)

        if paragraphs:
            section_lines.append("")
            section_lines.append(_linkify_html(paragraphs[0]))
            for paragraph in paragraphs[1:]:
                section_lines.append("")
                section_lines.append(_linkify_html(paragraph))

        own_attributes, inherited_groups = _effective_attribute_groups(feature_type, by_name)

        flattened = _flatten_attributes(own_attributes)
        flattened = _inject_geometry_rows(
            flattened,
            geometry_obj if isinstance(geometry_obj, Mapping) else None,
            include_descriptions=include_descriptions,
        )

        geometry_attribute = _build_geometry_attribute(
            feature_type.get("geometry"),
        )
        if geometry_attribute and not any(
            entry.get("name") == "geometry" for entry in flattened
        ):
            flattened.insert(0, geometry_attribute)

        groups: list[tuple[str | None, list[dict[str, Any]]]] = [(None, flattened)]
        for owner, attributes in inherited_groups:
            groups.append(
                (
                    owner,
                    _inject_geometry_rows(
                        _flatten_attributes(attributes),
                        None,
                        include_descriptions=include_descriptions,
                    ),
                )
            )

        section_lines.append("")
        section_lines.extend(
            _build_table(
                groups,
                include_descriptions=include_descriptions,
                link_codelists=link_codelists,
            )
        )

        relationship_lines = _build_relationships(feature_type.get("relationships"))
        if relationship_lines:
            section_lines.append("")
            section_lines.append("Relasjoner")
            section_lines.extend(relationship_lines)

        sections.append("\n".join(section_lines))

    return "\n\n".join(sections)


def _attribute_list(value: Any) -> list[Mapping[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [entry for entry in value if isinstance(entry, Mapping)]


def _effective_attribute_groups(
    feature_type: Mapping[str, Any],
    by_name: Mapping[str, Mapping[str, Any]],
) -> tuple[list[Mapping[str, Any]], list[tuple[str, list[Mapping[str, Any]]]]]:
    """Egne attributter, og de arvede gruppert per supertype.

    Supertypene hentes via `relationships.inheritance`, naermeste foerst, slik
    objektkatalogen paa Geonorge viser dem. En egenskap som er redefinert lenger
    ned i hierarkiet skjuler supertypens versjon.
    """
    own = _attribute_list(feature_type.get("attributes"))
    seen_names = {str(attr.get("name", "")).strip() for attr in own}
    groups: list[tuple[str, list[Mapping[str, Any]]]] = []

    visited = {str(feature_type.get("name", "")).strip()}
    queue = list(_supertype_names(feature_type))
    while queue:
        parent_name = queue.pop(0)
        if parent_name in visited:
            continue
        visited.add(parent_name)
        parent = by_name.get(parent_name)
        if parent is None:
            continue
        inherited: list[Mapping[str, Any]] = []
        for attribute in _attribute_list(parent.get("attributes")):
            name = str(attribute.get("name", "")).strip()
            if name and name in seen_names:
                continue
            seen_names.add(name)
            inherited.append(attribute)
        if inherited:
            groups.append((parent_name, inherited))
        queue.extend(_supertype_names(parent))

    return own, groups


def _supertype_names(feature_type: Mapping[str, Any]) -> list[str]:
    relationships = feature_type.get("relationships")
    if not isinstance(relationships, Mapping):
        return []
    inheritance = relationships.get("inheritance")
    if not isinstance(inheritance, Sequence) or isinstance(inheritance, (str, bytes)):
        return []
    return [str(entry).strip() for entry in inheritance if str(entry).strip()]


def _is_external(feature_type: Any) -> bool:
    """Klasser som bare refereres, og er definert i en annen modellfil.

    De har verken attributter eller beskrivelse, saa de hoerer ikke hjemme i
    objektkatalogen. De tegnes derimot i diagrammet, slik at relasjoner paa tvers
    av filer har noe aa feste seg i.
    """
    return isinstance(feature_type, Mapping) and feature_type.get("external") is True


def _collect_codelists(
    feature_types: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    ordered: list[str] = []
    codelists: dict[str, dict[str, Any]] = {}

    for feature_type in feature_types:
        if not isinstance(feature_type, Mapping):
            continue
        attributes_obj = feature_type.get("attributes")
        if not isinstance(attributes_obj, Sequence) or isinstance(attributes_obj, (str, bytes)):
            continue
        flattened = _flatten_attributes(
            [attr for attr in attributes_obj if isinstance(attr, Mapping)]
        )
        for attr in flattened:
            value_domain = attr.get("valueDomain")
            if not isinstance(value_domain, Mapping):
                continue
            name = str(attr.get("type", "")).strip()
            if not name:
                continue
            entry = codelists.get(name)
            if entry is None:
                entry = {
                    "name": name,
                    "codeList": None,
                    "listedValues": [],
                    "hasValueDomain": True,
                }
                codelists[name] = entry
                ordered.append(name)
            else:
                entry["hasValueDomain"] = True

            kind = value_domain.get("kind")
            if isinstance(kind, str) and kind.strip() and not entry.get("kind"):
                # <<codeList>> vs <<enumeration>>; consumed by the ShapeChange
                # SCXML writer, which cannot infer it from the values.
                entry["kind"] = kind.strip()

            definition = value_domain.get("definition")
            if isinstance(definition, str) and definition.strip() and not entry.get("definition"):
                entry["definition"] = definition.strip()

            as_dictionary = value_domain.get("asDictionary")
            if isinstance(as_dictionary, str) and as_dictionary.strip() and not entry.get("asDictionary"):
                entry["asDictionary"] = as_dictionary.strip()

            code_list = value_domain.get("codeList")
            if isinstance(code_list, str) and code_list.strip():
                entry["codeList"] = code_list.strip()

            listed_values = value_domain.get("listedValues")
            if isinstance(listed_values, Sequence) and not isinstance(listed_values, (str, bytes)):
                entry["listedValues"] = _merge_listed_values(
                    entry.get("listedValues"), listed_values
                )

    return [codelists[name] for name in ordered]


def _merge_listed_values(
    existing: Any,
    incoming: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    merged: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _merged_entry(entry: Mapping[str, Any]) -> dict[str, str]:
        merged_entry = {
            "value": str(entry.get("value", "")).strip(),
            "label": str(entry.get("label", "")).strip(),
        }
        # The code's human-readable title, when the model keeps it apart from
        # the value. The ShapeChange writer turns it into an SCXML alias.
        title = str(entry.get("title", "")).strip()
        if title:
            merged_entry["title"] = title
        return merged_entry

    if isinstance(existing, Sequence) and not isinstance(existing, (str, bytes)):
        for entry in existing:
            if not isinstance(entry, Mapping):
                continue
            merged_entry = _merged_entry(entry)
            key = (merged_entry["value"], merged_entry["label"])
            if key in seen:
                continue
            seen.add(key)
            merged.append(merged_entry)

    for entry in incoming:
        if not isinstance(entry, Mapping):
            continue
        merged_entry = _merged_entry(entry)
        key = (merged_entry["value"], merged_entry["label"])
        if not key[0] and not key[1]:
            continue
        if key in seen:
            continue
        seen.add(key)
        merged.append(merged_entry)

    return merged


def _render_codelists_section(
    feature_types: Sequence[Mapping[str, Any]],
    *,
    heading_level: int,
    skip: set[str] | None = None,
) -> str:
    """Kodelistene ``feature_types`` bruker. Navnene i ``skip`` utelates, og de som
    rendres legges til der, så en kodeliste bare vises én gang på tvers av kall."""
    codelists = _collect_codelists(feature_types)
    if skip is not None:
        codelists = [entry for entry in codelists if entry.get("name") not in skip]
        skip.update(str(entry.get("name")) for entry in codelists)
    if not codelists:
        return ""

    heading_prefix = "#" * max(1, heading_level)
    lines: list[str] = []

    for entry in codelists:
        name = entry.get("name", "").strip()
        if not name:
            continue
        listed_values = entry.get("listedValues") or []
        code_list = entry.get("codeList")
        definition = entry.get("definition")
        as_dictionary = entry.get("asDictionary")

        stereotype = "Enumeration" if _is_enumeration(entry.get("kind"), listed_values) else "CodeList"
        # Anker inne i overskriften, ikke {#id}: det fungerer baade paa Pages og
        # naar markdown-filen vises paa GitHub.
        lines.append(
            f'{heading_prefix} <a id="{_codelist_anchor(name)}"></a>«{stereotype}» {name}'
        )

        if isinstance(definition, str) and definition.strip():
            lines.append("")
            lines.append(f"**Definisjon:** {_escape_html(definition)}")

        if (
            (isinstance(code_list, str) and code_list)
            or (isinstance(as_dictionary, str) and as_dictionary.strip())
        ):
            lines.append("")
            lines.append("Profilparametre i tagged values")
            lines.append("")
            lines.extend(_render_profile_parameters_table(code_list, as_dictionary))

        if listed_values:
            lines.append("")
            lines.append("Koder")
            lines.append("")
            lines.extend(_render_codelist_values_table(listed_values))
        elif not (
            isinstance(definition, str) and definition.strip()
        ) and not (
            (isinstance(code_list, str) and code_list)
            or (isinstance(as_dictionary, str) and as_dictionary.strip())
        ):
            lines.append("")
            lines.append("(ingen)")

        lines.append("")

    while lines and not lines[-1].strip():
        lines.pop()

    return "\n".join(lines)


def _render_profile_parameters_table(
    code_list: str | None,
    as_dictionary: str | None,
) -> list[str]:
    code_list_html = _escape_html(code_list) if isinstance(code_list, str) else ""
    as_dictionary_value = (
        _escape_html(as_dictionary) if isinstance(as_dictionary, str) else ""
    )
    lines = [
        '<table class="feature-attribute-table">',
        "  <colgroup>",
        '    <col style="width: 35%;" />',
        '    <col style="width: 65%;" />',
        "  </colgroup>",
        "  <tbody>",
    ]
    if as_dictionary_value:
        lines.extend(
            [
                "    <tr>",
                '      <th scope="row">asDictionary</th>',
                f"      <td>{as_dictionary_value}</td>",
                "    </tr>",
            ]
        )
    if code_list_html:
        lines.extend(
            [
                "    <tr>",
                '      <th scope="row">codeList</th>',
                f"      <td>{code_list_html}</td>",
                "    </tr>",
            ]
        )
    lines.extend(
        [
            "  </tbody>",
            "</table>",
        ]
    )
    return lines


def _render_codelist_values_table(values: Sequence[Mapping[str, Any]]) -> list[str]:
    lines = [
        '<table class="code-list-table">',
        "  <thead>",
        "    <tr>",
        "      <th>Kodenavn:</th>",
        "      <th>Definisjon:</th>",
        "      <th>Kodeverdi:</th>",
        "    </tr>",
        "  </thead>",
        "  <tbody>",
    ]

    for entry in values:
        if not isinstance(entry, Mapping):
            continue
        value = str(entry.get("value", "")).strip()
        label = str(entry.get("label", "")).strip()

        if not value and not label:
            continue

        definition = ""
        if label and label != value:
            definition = label

        kodenavn = value
        kodeverdi = ""
        if value.isdigit():
            kodenavn = ""
            kodeverdi = value

        lines.append("    <tr>")
        lines.append(f"      <td>{_escape_html(kodenavn)}</td>")
        lines.append(f"      <td>{_escape_html(definition)}</td>")
        lines.append(f"      <td>{_escape_html(kodeverdi)}</td>")
        lines.append("    </tr>")

    lines.extend(
        [
            "  </tbody>",
            "</table>",
        ]
    )
    return lines


def _normalize_text(value: str) -> str:
    text = unescape(value)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _BR_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    text = text.strip()
    text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)
    return text.replace("\n", "<br />")


def _format_geometry_metadata(geometry: Any) -> str:
    if not isinstance(geometry, Mapping) or not geometry:
        return ""

    lines: list[str] = ["Geometri:"]

    item_type = str(geometry.get("itemType", "")).strip()
    geometry_type = str(geometry.get("type", "")).strip()

    if item_type:
        lines.append(f"Elementtype: {item_type}")

    if geometry_type and (not item_type or geometry_type != item_type):
        lines.append(f"Type: {geometry_type}")

    storage_crs_values = _normalize_sequence(geometry.get("storageCrs"))
    if storage_crs_values:
        lines.append("Lagrings-CRS:")
        lines.extend(f"• {value}" for value in storage_crs_values)

    crs_values = _normalize_sequence(geometry.get("crs"))
    if crs_values:
        lines.append("Koordinatreferansesystem (crs):")
        lines.extend(f"• {value}" for value in crs_values)

    if len(lines) == 1:
        return ""

    return "<br />".join(lines)


def _normalize_sequence(value: Any) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []

    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        normalized: list[str] = []
        for item in value:
            item_text = str(item).strip()
            if item_text:
                normalized.append(item_text)
        return normalized

    if value is None:
        return []

    text = str(value).strip()
    return [text] if text else []


def _inject_geometry_rows(
    attributes: list[dict[str, Any]],
    geometry: Mapping[str, Any] | None,
    *,
    include_descriptions: bool,
) -> list[dict[str, Any]]:
    if not attributes:
        attributes = []
    else:
        attributes = [dict(entry) for entry in attributes]

    metadata_description = (
        _format_geometry_metadata(geometry)
        if include_descriptions and geometry is not None
        else ""
    )

    primary_index: int | None = None
    for index, entry in enumerate(attributes):
        type_value = str(entry.get("type", "")).strip()
        if type_value.lower().startswith("geometry"):
            entry["type"] = _normalize_geometry_type(type_value)

            if not include_descriptions:
                entry["description"] = ""
            elif metadata_description:
                existing = entry.get("description")
                if isinstance(existing, str) and existing.strip():
                    entry["description"] = f"{existing}\n\n{metadata_description}"
                else:
                    entry["description"] = metadata_description

            if entry.get("ogcRole") == "primary-geometry":
                entry["name"] = "geometry"
                entry["label"] = "geometry"
                if metadata_description:
                    entry["description"] = metadata_description
                if primary_index is None:
                    primary_index = index
        elif not include_descriptions:
            entry["description"] = ""

    if primary_index is not None:
        primary_entry = attributes.pop(primary_index)
        attributes.insert(0, primary_entry)

    return attributes


def _normalize_geometry_type(type_value: str) -> str:
    normalized = type_value.lower()
    if normalized.startswith("geometry"):
        return "geometry-any"
    return type_value


def _format_listed_values(value_domain: Any) -> str:
    if not isinstance(value_domain, Mapping):
        return ""

    bullets: list[str] = []

    code_list = value_domain.get("codeList")
    if isinstance(code_list, str):
        code_list = code_list.strip()
        if code_list:
            bullets.append(f"Kodeliste: {code_list}")

    listed_values = value_domain.get("listedValues")
    if not isinstance(listed_values, Sequence) or isinstance(listed_values, (str, bytes)):
        return "<br />".join(f"- {bullet}" for bullet in bullets) if bullets else ""

    for entry in listed_values:
        if not isinstance(entry, Mapping):
            continue
        value = str(entry.get("value", "")).strip()
        label = str(entry.get("label", "")).strip()
        if not value and not label:
            continue
        if value and label and label != value:
            bullets.append(f"{value} – {label}")
        else:
            bullets.append(value or label)

    if not bullets:
        return ""

    return "<br />".join(f"- {bullet}" for bullet in bullets)


def _flatten_attributes(
    attributes: Sequence[Mapping[str, Any]] | None,
    *,
    prefix: str = "",
    depth: int = 0,
) -> list[dict[str, Any]]:
    flattened: list[dict[str, Any]] = []
    if not attributes:
        return flattened

    for attribute in attributes:
        if not isinstance(attribute, Mapping):
            continue

        name = str(attribute.get("name", "")).strip()
        full_name = f"{prefix}.{name}" if prefix and name else prefix or name
        full_name = full_name or ""

        entry: dict[str, Any] = {
            "name": full_name,
            "type": str(attribute.get("type", "")).strip(),
            "description": attribute.get("description"),
            "ogcRole": attribute.get("ogcRole"),
            "cardinality": attribute.get("cardinality"),
            # The table shows the leaf name indented by depth, as the Geonorge
            # object catalogue does; "name" keeps the dotted path.
            "label": name,
            "depth": depth,
        }
        value_domain = attribute.get("valueDomain")
        if isinstance(value_domain, Mapping):
            entry["valueDomain"] = value_domain
        uom = unit_of_measure(attribute)
        if uom:
            entry["uom"] = uom
        flattened.append(entry)

        nested = attribute.get("attributes")
        if isinstance(nested, Sequence) and not isinstance(nested, (str, bytes)) and nested:
            entry["isDataType"] = True
            flattened.extend(
                _flatten_attributes(
                    [item for item in nested if isinstance(item, Mapping)],
                    prefix=full_name or prefix,
                    depth=depth + 1,
                )
            )

    return flattened


def _build_geometry_attribute(geometry: Any) -> dict[str, Any] | None:
    if not isinstance(geometry, Mapping) or not geometry:
        return None

    type_value = "geometry"

    format_value = geometry.get("format")
    if isinstance(format_value, str) and format_value.strip():
        type_value = format_value.strip()

    geometry_type = geometry.get("type")
    if isinstance(geometry_type, str) and geometry_type.strip():
        candidate = geometry_type.strip()
        if candidate.lower() not in {"feature", "unknown"}:
            type_value = candidate
        elif type_value == "geometry":
            type_value = "geometry"

    types_value = geometry.get("types")
    geometry_types: list[str] = []
    if isinstance(types_value, Sequence) and not isinstance(types_value, (str, bytes)):
        for entry in types_value:
            entry_text = str(entry).strip()
            if entry_text:
                geometry_types.append(entry_text)
    if geometry_types and type_value.lower() in {"feature", "geometry"}:
        type_value = " | ".join(geometry_types)

    description_parts: list[str] = []
    if geometry_types and " | ".join(geometry_types) != type_value:
        description_parts.append(f"Typer: {', '.join(geometry_types)}")

    item_type = geometry.get("itemType")
    if isinstance(item_type, str) and item_type.strip():
        description_parts.append(f"Elementtype: {item_type.strip()}")

    description: str | None = None
    if description_parts:
        description = "<br />".join(description_parts)

    attribute: dict[str, Any] = {
        "name": "geometry",
        "type": type_value,
        "description": description,
    }

    ogc_role = geometry.get("ogcRole")
    if ogc_role is not None:
        attribute["ogcRole"] = ogc_role

    return attribute


def _is_enumeration(kind: Any, listed_values: Any) -> bool:
    """Stereotypen fra modellen avgjoer. Bare uten den gjetter vi ut fra om
    verdiene er listet opp i modellen."""
    kind_text = str(kind or "").strip().lower()
    if kind_text:
        return kind_text == "enumeration"
    return bool(listed_values)


# UCUM-symboler (taggedValues.uom fra datamodell-editoren) -> visningsform.
_UOM_DISPLAY = {"m2": "m²", "km2": "km²", "cm2": "cm²", "m3": "m³", "har": "ha"}


def unit_of_measure(attribute: Mapping[str, Any]) -> str:
    """Måleenhet for en målestørrelse (Length/Area …), fra ``taggedValues.uom``, klar
    til visning (``m2`` -> ``m²``). Tom streng når enhet mangler."""
    tags = attribute.get("taggedValues")
    if not isinstance(tags, Mapping):
        return ""
    raw = str(tags.get("uom") or "").strip()
    return _UOM_DISPLAY.get(raw, raw)


def _type_kind(entry: Mapping[str, Any]) -> str:
    value_domain = entry.get("valueDomain")
    if isinstance(value_domain, Mapping):
        if _is_enumeration(value_domain.get("kind"), value_domain.get("listedValues")):
            return "enumerering"
        return "kodeliste"
    if entry.get("isDataType"):
        return "datatype"
    return ""


def _build_table(
    groups: Sequence[tuple[str | None, list[dict[str, Any]]]],
    *,
    include_descriptions: bool,
    link_codelists: bool = False,
) -> list[str]:
    """Alle egenskaper for en objekttype i én tabell, som i Geonorges objektkatalog.

    ``groups`` er objekttypens egne egenskaper (eier ``None``) etterfulgt av de
    arvede, gruppert per supertype. Hver supertype faar en egen overskriftsrad.
    """
    if not any(rows for _, rows in groups):
        return ["Egenskaper", "", "(ingen)"]

    lines = [
        "Egenskaper",
        "",
        '<table class="feature-attribute-table">',
        "  <thead>",
        "    <tr>",
        "      <th>Egenskap</th>",
        "      <th>Beskrivelse</th>",
        "      <th>Type</th>",
        "      <th>Multiplisitet</th>",
        "    </tr>",
        "  </thead>",
        "  <tbody>",
    ]

    for owner, rows in groups:
        if not rows:
            continue
        if owner:
            lines.append('    <tr class="inherited-from">')
            lines.append(
                f'      <th colspan="4" scope="rowgroup">Arvet fra {_escape_html(owner)}</th>'
            )
            lines.append("    </tr>")

        for entry in rows:
            label = str(entry.get("label") or entry.get("name") or "").strip()
            depth = entry.get("depth") if isinstance(entry.get("depth"), int) else 0
            name_cell = "- " * depth + _with_word_breaks(_escape_html(label))

            description_cell = ""
            description_value = entry.get("description")
            if include_descriptions and isinstance(description_value, str):
                description_cell = _escape_html(
                    _normalize_text(description_value), preserve_breaks=True
                )
            ogc_role = entry.get("ogcRole")
            if ogc_role is not None and str(ogc_role).strip():
                role_text = f"OGC-rolle: {_escape_html(str(ogc_role))}"
                description_cell = (
                    f"{description_cell}<br />{role_text}" if description_cell else role_text
                )

            type_name = str(entry.get("type", "")).strip()
            type_cell = _with_word_breaks(_escape_html(type_name))
            kind = _type_kind(entry)
            if type_cell and link_codelists and kind in {"kodeliste", "enumerering"}:
                type_cell = f'<a href="#{_codelist_anchor(type_name)}">{type_cell}</a>'
            if type_cell and kind:
                type_cell = f"{type_cell}<br />({kind})"
            if type_cell and entry.get("uom"):
                type_cell = f"{type_cell}<br />(enhet: {_escape_html(str(entry['uom']))})"

            cardinality_value = entry.get("cardinality")
            cardinality_text = "" if cardinality_value is None else str(cardinality_value)

            lines.append("    <tr>")
            lines.append(f"      <td>{name_cell}</td>")
            lines.append(f"      <td>{description_cell}</td>")
            lines.append(f"      <td>{type_cell}</td>")
            lines.append(f"      <td>{_escape_html(cardinality_text)}</td>")
            lines.append("    </tr>")

    lines.extend(["  </tbody>", "</table>"])
    return lines


def _with_word_breaks(text: str) -> str:
    return _WORD_BOUNDARY_RE.sub("<wbr />", text)


def _codelist_anchor(name: str) -> str:
    slug = re.sub(r"[^\w-]+", "-", name.strip().lower()).strip("-")
    return f"kodeliste-{slug}"


def _build_relationships(relationships: Any) -> list[str]:
    if not isinstance(relationships, Mapping):
        return []

    lines: list[str] = []

    inheritance = relationships.get("inheritance")
    if isinstance(inheritance, Sequence) and not isinstance(inheritance, (str, bytes)):
        inherited = [str(entry).strip() for entry in inheritance if str(entry).strip()]
        if inherited:
            lines.append("")
            lines.append("**Arv**")
            lines.append(", ".join(inherited))

    associations = relationships.get("associations")
    if isinstance(associations, Sequence) and not isinstance(associations, (str, bytes)):
        assoc_lines: list[str] = []
        for assoc in associations:
            if not isinstance(assoc, Mapping):
                continue
            target = str(assoc.get("target", "")).strip()
            role = str(assoc.get("role", "")).strip()
            cardinality = str(assoc.get("cardinality", "")).strip()
            if not target:
                continue
            parts = [target]
            if role:
                parts.append(f"rolle: {role}")
            if cardinality:
                parts.append(f"kardinalitet: {cardinality}")
            assoc_lines.append(" – ".join(parts))
        if assoc_lines:
            lines.append("")
            lines.append("**Assosiasjoner**")
            lines.extend(assoc_lines)

    return lines


def _escape_html(value: Any, *, preserve_breaks: bool = False) -> str:
    text = str(value) if value is not None else ""
    text = text.strip()
    if not text:
        return ""

    escaped = escape(text, quote=False)
    if preserve_breaks:
        escaped = _HTML_BREAK_RE.sub("<br />", escaped)
    return _linkify_html(escaped)


def _linkify_html(text: str) -> str:
    if not text:
        return ""

    def replace(match: re.Match[str]) -> str:
        url = match.group(0)
        suffix = ""
        while url and url[-1] in _TRAILING_PUNCTUATION:
            suffix = url[-1] + suffix
            url = url[:-1]
        if not url:
            return match.group(0)
        return f'<a href="{url}">{url}</a>{suffix}'

    return _URL_RE.sub(replace, text)


def _gather_feature_types_from_file(path: Path) -> list[Mapping[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, Sequence) or isinstance(data, (str, bytes)):
        raise TypeError(f"Expected a sequence of feature types in {path}")

    feature_types: list[Mapping[str, Any]] = []
    for entry in data:
        if not isinstance(entry, Mapping):
            raise TypeError(f"Each feature type entry in {path} must be a mapping")
        feature_types.append(entry)

    return feature_types


def _render_markdown_section(
    display_name: str,
    feature_types: Sequence[Mapping[str, Any]],
) -> str:
    section_heading = "### Objekttyper"
    body = render_feature_types_to_markdown(
        feature_types, heading_level=4, include_codelists=False, link_codelists=True
    )
    codelists_body = _render_codelists_section(feature_types, heading_level=4)

    parts: list[str] = [section_heading]
    if body:
        parts.extend(["", body])
    if codelists_body:
        parts.extend(["", "### Kodelister", "", codelists_body])
    return "\n".join(parts)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render feature type metadata to Markdown")
    parser.add_argument(
        "inputs",
        nargs="*",
        type=Path,
        help="Input JSON files containing feature types",
    )
    parser.add_argument(
        "-f",
        "--feature-types",
        metavar="PATH",
        nargs="+",
        type=Path,
        help=(
            "Explicit feature type JSON files to include. "
            "When provided, files given positionally are also used."
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Output Markdown file. Defaults to stdout",
    )
    parser.add_argument(
        "--no-description",
        dest="include_descriptions",
        action="store_false",
        help="Omit descriptions from the rendered Markdown",
    )
    parser.set_defaults(include_descriptions=True)

    args = parser.parse_args(argv)

    explicit_inputs: list[Path] = []
    if args.feature_types:
        explicit_inputs.extend(args.feature_types)
    if args.inputs:
        explicit_inputs.extend(args.inputs)

    input_paths: list[Path]
    if explicit_inputs:
        missing = [str(path) for path in explicit_inputs if not path.exists()]
        if missing:
            raise FileNotFoundError(
                f"Input file(s) not found: {', '.join(missing)}"
            )
        input_paths = [path for path in explicit_inputs if path.exists()]
    else:
        discovered: set[Path] = set()
        for root in {Path.cwd(), Path("src")}:
            if not root.exists():
                continue
            for path in root.rglob("*_feature_catalogue.json"):
                discovered.add(path)
        input_paths = sorted(discovered)

    if not input_paths:
        raise FileNotFoundError("No feature type JSON files found")

    sections: list[str] = []
    for path in input_paths:
        feature_types = _gather_feature_types_from_file(path)
        stem = path.stem
        prefix = stem.split("_feature_catalogue", 1)[0]
        display_name = prefix.replace("_", " ").strip() or stem
        display_name = display_name.upper()
        section = _render_markdown_section(
            display_name,
            feature_types,
        )
        sections.append(section)

    output = "\n\n".join(sections)

    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    else:
        print(output)

    return 0


# The value-domain collector is shared with the ShapeChange SCXML writer: both
# need one deduplicated code list per attribute type, merged across feature
# types. Exposed publicly so it is reused rather than reimplemented.
collect_codelists = _collect_codelists


if __name__ == "__main__":
    raise SystemExit(main())
