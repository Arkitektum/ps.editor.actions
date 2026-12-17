"""Generate product specification artefacts from Geonorge and OGC API inputs."""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


from geonorge.psdata import build_placeholder_psdata, fetch_psdata  # noqa: E402
from md.feature_types import (  # noqa: E402
    render_feature_types_by_package,
    render_feature_types_to_markdown,
)
from md.product_specification import (  # noqa: E402
    IncludeResource,
    build_context,
    render_product_specification,
    render_template,
)
from catalogue_overrides import apply_overrides, load_overrides  # noqa: E402
from geopackage.feature_types import load_feature_types_from_geopackage  # noqa: E402
from odcs.writer import write_odcs  # noqa: E402
from postgis.feature_types import load_feature_types_from_postgis  # noqa: E402
from postgis.writer import write_postgis_ddl  # noqa: E402
from pygeoapi_config.gpkg import write_pygeoapi_gpkg_config  # noqa: E402
from pygeoapi_config.postgis import write_pygeoapi_postgis_config  # noqa: E402
from geopackage.writer import (  # noqa: E402
    _fetch_geonorge_codelist,
    _memoize_resolver,
    write_geopackage,
)
from ogc_api.feature_types import load_feature_types  # noqa: E402
from puml.feature_types import (  # noqa: E402
    group_feature_types_by_package,
    render_feature_types_per_package,
    render_feature_types_to_puml,
    render_overview_diagram,
)
from xmi.diagram_svg import render_diagram_svg  # noqa: E402
from xmi.diagrams import EaDiagram, load_diagrams_from_xmi, select_main_diagram  # noqa: E402
from xmi.feature_catalog import load_feature_types_from_xmi  # noqa: E402


def _normalize_slug(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    return slug


def _derive_slug(metadata_id: str, psdata: dict[str, Any], override: str | None) -> str:
    if override:
        slug = _normalize_slug(override)
        if slug:
            return slug

    identification = psdata.get("identificationSection")
    if isinstance(identification, dict):
        title = identification.get("title")
        if isinstance(title, str):
            slug = _normalize_slug(title)
            if slug:
                return slug

    fallback = _normalize_slug(metadata_id)
    if fallback:
        return fallback

    return "produktspesifikasjon"


def _write_text_file(path: Path, content: str) -> None:
    if not content.endswith("\n"):
        content = f"{content}\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _default_template_path() -> Path:
    return PROJECT_ROOT / "data" / "template" / "ps.md.hbs"


def _format_json_block(data: Any) -> str:
    serialized = json.dumps(data, indent=2, ensure_ascii=False)
    return f"```json\n{serialized}\n```"


_SCOPE_CATALOG_TEMPLATE = """### Datamodell
{{incl_datamodell}}
{{incl_kilde}}

{{incl_featuretypes_xmi_uml}}

{{incl_featuretypes_xmi_table}}

{{incl_featuretypes_uml}}

{{incl_featuretypes_table}}
"""

_PNG_PLACEHOLDER = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4nGNgYAAAAAMAASsJ"
    "TYQAAAAASUVORK5CYII="
)


def _write_placeholder_png(path: Path) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(base64.b64decode(_PNG_PLACEHOLDER))


def _build_scope_entries(
    scopes: Sequence[Mapping[str, Any]],
    existing_section: list[Any],
) -> list[dict[str, Any]]:
    """Build one scope entry per config scope, inheriting level/extent from existing data."""
    # Extract level and extent from the first existing entry as defaults
    default_level = "dataset"
    default_extent: dict[str, Any] | None = None
    if existing_section and isinstance(existing_section[0], Mapping):
        spec = existing_section[0].get("specificationScope")
        if isinstance(spec, Mapping):
            lvl = spec.get("level")
            if isinstance(lvl, str) and lvl.strip():
                default_level = lvl.strip()
            ext = spec.get("extent")
            if isinstance(ext, Mapping):
                default_extent = dict(ext)

    entries: list[dict[str, Any]] = []
    for index, scope in enumerate(scopes, start=1):
        name = scope.get("name")
        scope_name = name.strip() if isinstance(name, str) and name.strip() else f"Scope {index}"
        description = scope.get("description")
        desc_text = description.strip() if isinstance(description, str) and description.strip() else ""

        spec_scope: dict[str, Any] = {
            "scopeIdentification": scope_name,
            "level": default_level,
        }
        if default_extent:
            spec_scope["extent"] = default_extent
        if desc_text:
            spec_scope["levelDescription"] = desc_text

        entries.append({"specificationScope": spec_scope})

    return entries


def _format_scope_png_link(scope_name: str, relative_path: Path) -> str:
    alt_text = f"Datamodell {scope_name}".strip()
    href = relative_path.as_posix()
    return (
        f'<a href="{href}" title="Klikk for stor visning">'
        f'<img src="{href}" alt="{alt_text}" style="max-width: 100%; height: auto;" />'
        "</a>"
    )


def _format_png_embed(scope_name: str, png_name: str) -> str:
    alt_text = f"Datamodell {scope_name}".strip()
    return (
        f'<a href="{png_name}" title="Klikk for stor visning">'
        f'<img src="{png_name}" alt="{alt_text}" style="max-width: 100%; height: auto;" />'
        "</a>"
    )


def _parse_feature_type_filter(values: Sequence[str] | None) -> list[str]:
    if not values:
        return []
    normalized: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        parts = [part.strip() for part in value.split(",")]
        normalized.extend(part for part in parts if part)
    return normalized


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


def _parse_scopes(scopes_value: str | None) -> list[dict[str, Any]]:
    if not scopes_value:
        return []

    data: Any = None
    path = Path(scopes_value)
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    else:
        data = yaml.safe_load(scopes_value)

    if isinstance(data, Mapping) and "scopes" in data:
        data = data["scopes"]

    if isinstance(data, (str, bytes)) or not isinstance(data, Sequence):
        raise ValueError("Scopes must be a list of mappings or a mapping containing a scopes list.")

    scopes: list[dict[str, Any]] = []
    for entry in data:
        if isinstance(entry, Mapping):
            scopes.append(dict(entry))
    return scopes


def _normalize_scope_generator(value: str | None) -> str:
    if not value:
        return ""
    normalized = value.strip().lower().replace("-", "_")
    if normalized in {"xmi", "xmi_model"}:
        return "xmi"
    if normalized in {"ogc", "ogc_api", "ogc_feature_api"}:
        return "ogc"
    if normalized in {"geopackage", "gpkg"}:
        return "geopackage"
    if normalized in {"postgis", "postgresql", "sql"}:
        return "postgis"
    if normalized in {"custom", "feature_types", "featuretypes", "model"}:
        return "custom"
    return ""


def _load_feature_types_from_file(source: str, scope_name: str) -> list[dict[str, Any]]:
    """Read an edited data model (feature_types.json) from a repo-local file.

    The web editor commits the model to inputs/<slug>/<scope>.feature_types.json and the
    scope's url points at it. The file is the authoritative source for a "custom" scope —
    no external fetch. Encoding falls back utf-8 -> cp1252 -> latin-1.
    """
    candidate = Path(source)
    path = candidate if candidate.is_file() else _repo_root() / source
    if not path.is_file():
        raise FileNotFoundError(
            f"Scope '{scope_name}': data model '{source}' not found in the repository ({path})."
        )
    raw = path.read_bytes()
    for encoding in ("utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError(
            f"Scope '{scope_name}': data model '{source}' must be a JSON array of object types."
        )
    return drop_type_definitions(data)


def drop_type_definitions(data: list[Any]) -> list[Any]:
    """Drop the editor's datatype/codelist definition entries (``kind`` = "datatype" /
    "codelist") from an edited data model. Every attribute that uses such a type carries a
    copy of its content, which is what the generators read — the definitions themselves
    are not feature types."""
    return [
        entry
        for entry in data
        if not (isinstance(entry, dict) and entry.get("kind") in ("datatype", "codelist"))
    ]


# PostGIS-skjemaet for en produktspesifikasjon ligger i repoet, relativt til roten.
_POSTGIS_SCHEMA_REPO_PATH = "inputs/{slug}/postgis.schema.sql"


def _repo_root() -> Path:
    """Root of the checked-out repository: GITHUB_WORKSPACE in Actions, else cwd."""
    workspace = os.environ.get("GITHUB_WORKSPACE", "").strip()
    return Path(workspace) if workspace else Path.cwd()


def _repo_file_url(relative_path: str) -> str:
    """Link to a file in the repository on GitHub, or the bare path outside Actions."""
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not repository:
        return relative_path
    server = os.environ.get("GITHUB_SERVER_URL", "").strip().rstrip("/") or "https://github.com"
    ref = os.environ.get("GITHUB_SHA", "").strip() or "HEAD"
    return f"{server}/{repository}/blob/{ref}/{relative_path}"


def _resolve_postgis_schema_source(product_slug: str | None, scope_name: str) -> tuple[Path, str]:
    """Locate a product specification's PostGIS schema in the repository.

    Returns the local path to read and the URL to show as the source.
    """
    if not product_slug:
        raise ValueError(
            f"Scope '{scope_name}' has no source, and the PostGIS schema cannot be "
            "located in the repository without a product specification slug."
        )
    relative = _POSTGIS_SCHEMA_REPO_PATH.format(slug=product_slug)
    path = _repo_root() / relative
    if not path.is_file():
        raise FileNotFoundError(
            f"Scope '{scope_name}': PostGIS schema '{relative}' not found in the repository ({path})."
        )
    return path, _repo_file_url(relative)


def _scope_str(scope: Mapping[str, Any], key: str) -> str | None:
    """An optional, non-empty string field of a scope (None otherwise)."""
    value = scope.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _scope_bool(scope: Mapping[str, Any], key: str) -> bool:
    """An optional yes/no field of a scope; the workflow's line parser gives strings."""
    value = scope.get(key)
    if isinstance(value, str):
        return value.strip().strip("'\"").lower() in ("true", "yes", "ja", "1")
    return value is True


def _scope_outputs(scope: Mapping[str, Any]) -> set[str] | None:
    """The deliverables chosen for one scope ("outputs"), or None when the scope has
    no choice of its own and the product-wide flags apply.

    A list or a comma-separated string (as written by the workflow's line parser);
    an empty value means no deliverables for this scope.
    """
    if "outputs" not in scope:
        return None
    value = scope.get("outputs")
    if value is None:
        return None
    items = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)):
        return None
    return {str(item).strip().lower() for item in items if str(item).strip()}


def _scope_source(scope: Mapping[str, Any]) -> str:
    """A scope's data model path or URL: "source", falling back to the older "url"."""
    for key in ("source", "url"):
        value = scope.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _scope_slug(scope: Mapping[str, Any], index: int) -> str:
    """The directory name of a scope under the spec directory (same rule as the workflow)."""
    name = scope.get("name")
    scope_name = name.strip() if isinstance(name, str) and name.strip() else f"Scope {index}"
    return _normalize_slug(scope_name) or f"scope_{index}"


_SCOPE_OVERRIDES_SUFFIX = "_feature_catalogue.overrides.json"


def _is_scope_dir(path: Path) -> bool:
    """A directory written by an earlier run for one scope (datakilde)."""
    name = path.name
    return any(
        (path / candidate).is_file()
        for candidate in (
            "objektkatalog.md",
            f"{name}_feature_catalogue.json",
            f"{name}{_SCOPE_OVERRIDES_SUFFIX}",
        )
    )


def _remove_stale_scope_dirs(spec_dir: Path, current_slugs: set[str]) -> list[Path]:
    """Remove generated files for scopes that are no longer in the config.

    A scope's files live in ``<spec_dir>/<scope-slug>/``. When a scope is renamed or
    removed, the old directory would otherwise linger, and its GeoPackage, schemas and
    object catalogue would still be listed under Leveranse. The user's own description
    overrides (``*_feature_catalogue.overrides.json``) are kept so no edits are lost.
    Returns the removed scope directories.
    """
    if not spec_dir.is_dir():
        return []
    removed: list[Path] = []
    for child in sorted(spec_dir.iterdir()):
        if not child.is_dir() or child.name in current_slugs or not _is_scope_dir(child):
            continue
        for path in sorted(child.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            if path.is_dir():
                if not any(path.iterdir()):
                    path.rmdir()
            elif not path.name.endswith(_SCOPE_OVERRIDES_SUFFIX):
                path.unlink()
        if not any(child.iterdir()):
            child.rmdir()
        removed.append(child)
    return removed


def load_scope_feature_types(
    scope: Mapping[str, Any],
    index: int,
    *,
    spec_dir: Path,
    feature_type_filter: Sequence[str] | None = None,
    xmi_username: str | None = None,
    xmi_password: str | None = None,
    ogc_username: str | None = None,
    ogc_password: str | None = None,
    geopackage_username: str | None = None,
    geopackage_password: str | None = None,
    product_slug: str | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Read one scope's data model from its source and return (feature types, source).

    The feature types are filtered and have the user's description overrides
    (``<scope>_feature_catalogue.overrides.json`` under ``spec_dir/<scope>``) applied,
    exactly as they are written to ``<scope>_feature_catalogue.json``. Used both by the
    full generation and by ``read_datamodel.py``, which only reads the data model.
    """
    name = scope.get("name")
    scope_name = name.strip() if isinstance(name, str) and name.strip() else f"Scope {index}"
    # "source" is a path or URL to the data model; "url" is its older name.
    source = _scope_source(scope)
    generator = _normalize_scope_generator(scope.get("generator"))
    if not generator:
        raise ValueError(
            f"Scope '{scope_name}' has unsupported generator '{scope.get('generator')}'."
        )
    if not source and generator != "postgis":
        raise ValueError(f"Scope '{scope_name}' is missing a source (path or URL).")

    if generator == "xmi":
        # "package"/"package_name": use only one package when the XMI file holds
        # several (set by ps.editor.web when a package is picked in the search).
        feature_types = load_feature_types_from_xmi(
            source,
            username=xmi_username or "sosi",
            password=xmi_password or "sosi",
            package=_scope_str(scope, "package"),
            package_name=_scope_str(scope, "package_name"),
        )
    elif generator == "postgis":
        # A DDL script (.sql), read rather than executed. Without a source it is
        # taken from the repository, inputs/<slug>/postgis.schema.sql. "schema"
        # picks one database schema when the script defines several.
        schema_path: str | Path = source
        if not source:
            schema_path, source = _resolve_postgis_schema_source(product_slug, scope_name)
        schema_name = scope.get("schema")
        feature_types = load_feature_types_from_postgis(
            schema_path,
            schema=schema_name.strip() if isinstance(schema_name, str) and schema_name.strip() else None,
        )
    elif generator == "geopackage":
        feature_types = load_feature_types_from_geopackage(
            source, username=geopackage_username, password=geopackage_password
        )
    elif generator == "custom":
        # En redigert datamodell lastet opp fra web-editoren. Fila ER modellen —
        # ingen ekstern henting, ingen overlay (JSON-en er autoritativ).
        feature_types = _load_feature_types_from_file(source, scope_name)
    else:
        feature_types = load_feature_types(
            source, username=ogc_username, password=ogc_password
        )

    feature_types = _filter_feature_types(feature_types, feature_type_filter)
    # Brukerredigeringer (f.eks. manglende beskrivelser) ligger i en egen,
    # committet overlay-fil og flettes oppå den friskt hentede katalogen — før
    # ALLE leveranser (json/gpkg/md/uml) bygges — så de overlever regenerering.
    # "custom" redigeres i sin helhet i web-editoren, så beskrivelses-overlayen
    # gjelder ikke der (JSON-fila er allerede autoritativ).
    if generator != "custom":
        scope_slug = _scope_slug(scope, index)
        overrides = load_overrides(
            spec_dir / scope_slug / f"{scope_slug}{_SCOPE_OVERRIDES_SUFFIX}"
        )
        if overrides:
            feature_types = apply_overrides(feature_types, overrides)
    return feature_types, source


def _build_scope_catalogues(
    *,
    context: Mapping[str, Any],
    scopes: Sequence[Mapping[str, Any]],
    spec_dir: Path,
    product_title: str,
    feature_type_filter: Sequence[str] | None,
    xmi_username: str | None,
    xmi_password: str | None,
    ogc_username: str | None = None,
    ogc_password: str | None = None,
    geopackage_username: str | None = None,
    geopackage_password: str | None = None,
    write_gpkg: bool = False,
    write_odcs: bool = False,
    write_postgis: bool = False,
    postgis_schema: str | None = None,
    write_pygeoapi_postgis: bool = False,
    write_pygeoapi_gpkg: bool = False,
    psdata: Any = None,
    product_slug: str | None = None,
) -> str:
    for stale in _remove_stale_scope_dirs(
        spec_dir, {_scope_slug(scope, index) for index, scope in enumerate(scopes, start=1)}
    ):
        print(f"[paths] removed_stale_scope={stale}")
    if not scopes:
        return ""

    sections: list[str] = []
    for index, scope in enumerate(scopes, start=1):
        name = scope.get("name")
        scope_name = name.strip() if isinstance(name, str) and name.strip() else f"Scope {index}"
        description = scope.get("description")
        generator = _normalize_scope_generator(scope.get("generator"))
        feature_types, source = load_scope_feature_types(
            scope,
            index,
            spec_dir=spec_dir,
            feature_type_filter=feature_type_filter,
            xmi_username=xmi_username,
            xmi_password=xmi_password,
            ogc_username=ogc_username,
            ogc_password=ogc_password,
            geopackage_username=geopackage_username,
            geopackage_password=geopackage_password,
            product_slug=product_slug,
        )
        scope_slug = _scope_slug(scope, index)
        scope_dir = spec_dir / scope_slug

        # EA's own diagrams (XMI only, opt-in with "ea_diagrams"); empty → the
        # generated PlantUML diagrams are used.
        ea_diagrams: list[EaDiagram] = []
        if generator == "xmi" and _scope_bool(scope, "ea_diagrams"):
            ea_diagrams = _load_ea_diagrams(
                source,
                username=xmi_username or "sosi",
                password=xmi_password or "sosi",
                package=_scope_str(scope, "package"),
                package_name=_scope_str(scope, "package_name"),
            )
        scope_title = f"{product_title} - {scope_name}".strip(" -")
        # Each scope may choose its own deliverables (e.g. no GeoPackage for a
        # source that already is an OGC API); otherwise the product-wide flags apply.
        chosen = _scope_outputs(scope)
        assets = _build_feature_catalogue_assets(
            feature_types,
            slug=scope_slug,
            spec_dir=scope_dir,
            product_title=scope_title,
            create_png=True,
            write_gpkg=write_gpkg if chosen is None else "geopackage" in chosen,
            write_odcs_output=write_odcs if chosen is None else "odcs" in chosen,
            write_postgis=write_postgis if chosen is None else "postgis" in chosen,
            postgis_schema=postgis_schema,
            write_pygeoapi_postgis=(
                write_pygeoapi_postgis if chosen is None else "pygeoapi" in chosen
            ),
            write_pygeoapi_gpkg=(
                write_pygeoapi_gpkg if chosen is None else "pygeoapi" in chosen
            ),
            psdata=psdata,
        )
        if assets.get("geopackage_path"):
            print(f"[paths] scope_geopackage={assets['geopackage_path']}")
        if assets.get("odcs_path"):
            print(f"[paths] scope_odcs={assets['odcs_path']}")
        if assets.get("postgis_path"):
            print(f"[paths] scope_postgis={assets['postgis_path']}")
        if assets.get("pygeoapi_postgis_path"):
            print(f"[paths] scope_pygeoapi_postgis={assets['pygeoapi_postgis_path']}")
        if assets.get("pygeoapi_gpkg_path"):
            print(f"[paths] scope_pygeoapi_gpkg={assets['pygeoapi_gpkg_path']}")

        scope_includes: list[IncludeResource] = []
        ea_files = _write_ea_diagrams(
            ea_diagrams,
            scope_dir,
            scope_slug,
            fetch_image=_objektkatalog_fetcher() if ea_diagrams else None,
            render_missing=RENDER_EA_DIAGRAMS_FROM_XMI,
        )
        uml_placeholder = (
            "incl_featuretypes_xmi_uml" if generator == "xmi" else "incl_featuretypes_uml"
        )
        table_placeholder = (
            "incl_featuretypes_xmi_table" if generator == "xmi" else "incl_featuretypes_table"
        )
        # Several packages: diagram, tables and code lists package by package, so
        # the table placeholder stays empty. One package: all diagrams, then the tables.
        by_package = _build_package_catalogue_markdown(
            feature_types, assets, ea_files, scope_name
        )
        if by_package:
            diagrams_markdown = by_package
        elif ea_files:
            diagrams_markdown = _build_ea_diagrams_markdown(ea_files, scope_name)
        else:
            diagrams_markdown = _build_diagrams_markdown(assets, scope_name)
        if not by_package and assets["markdown_content"].strip():
            scope_includes.append(
                IncludeResource(table_placeholder, assets["markdown_content"].strip()),
            )
        if diagrams_markdown:
            scope_includes.append(IncludeResource(uml_placeholder, diagrams_markdown))

        kilde_markdown = _format_source_reference(source, generator)
        if kilde_markdown:
            scope_includes.append(IncludeResource("incl_kilde", kilde_markdown))

        scope_context = dict(context)
        if isinstance(description, str) and description.strip():
            scope_context["scope"] = description.strip()

        scope_markdown = render_product_specification(
            _SCOPE_CATALOG_TEMPLATE,
            scope_context,
            resources=scope_includes,
        ).rstrip()
        if scope_markdown:
            scope_path = scope_dir / "objektkatalog.md"
            _write_text_file(scope_path, scope_markdown)
            relative = Path(scope_slug) / "objektkatalog.html"
            # Prefer the overview diagram on the main spec page when the
            # model has multiple packages — it's the compact, navigable view.
            # Fall back to the combined main diagram otherwise.
            overview_uml_path = assets.get("overview_uml_path")
            main_diagram = select_main_diagram(diagram for diagram, _ in ea_files)
            if main_diagram is not None:
                front_png = next(name for diagram, name in ea_files if diagram is main_diagram)
            elif isinstance(overview_uml_path, Path):
                front_png = overview_uml_path.with_suffix(".png").name
            else:
                front_png = f"{scope_slug}_feature_catalogue.png"
            png_relative = Path(scope_slug) / front_png
            sections.append(f"### Datamodell - {scope_name}")
            sections.append("")
            sections.append(_format_scope_png_link(scope_name, png_relative))
            sections.append("")
            sections.append(
                f"➡️ [Se full datamodell for omfang \"{scope_name}\" "
                f"(diagram per pakke og objektkatalog)]({relative.as_posix()})"
            )

    if not sections:
        return ""
    return "\n\n".join(section for section in sections if section is not None).rstrip()


def _build_feature_catalogue_assets(
    feature_types: list[dict[str, Any]],
    *,
    slug: str,
    spec_dir: Path,
    prefix: str = "",
    product_title: str = "",
    create_png: bool = False,
    write_gpkg: bool = False,
    write_odcs_output: bool = False,
    write_postgis: bool = False,
    postgis_schema: str | None = None,
    write_pygeoapi_postgis: bool = False,
    write_pygeoapi_gpkg: bool = False,
    psdata: Any = None,
) -> dict[str, Any]:
    suffix = f"{prefix}_" if prefix else ""
    base_name = f"{slug}_{suffix}feature_catalogue"

    json_path = spec_dir / f"{base_name}.json"
    _write_text_file(json_path, json.dumps(feature_types, indent=2, ensure_ascii=False))

    # Optional GeoPackage output: an empty .gpkg materialising the data model
    # (structure only) with the Schema and Related Tables extensions. Named by the
    # scope alone ({scope}.gpkg) so it matches the ShapeChange XSD/JSON deliverables
    # for the same scope -- a single, consistent per-datakilde naming convention.
    # One cache for both writers, so each external code list is fetched once.
    codelist_resolver = _memoize_resolver(_fetch_geonorge_codelist)

    geopackage_path: Path | None = None
    if write_gpkg and feature_types:
        gpkg_base = f"{slug}_{prefix}" if prefix else slug
        geopackage_path = spec_dir / f"{gpkg_base}.gpkg"
        # Materialiser eksterne SOSI-kodelister som enum-constraints ved å slå dem
        # opp i Geonorge-registeret (best effort: nettverksfeil → URL i beskrivelsen).
        write_geopackage(
            feature_types,
            geopackage_path,
            identifier=product_title or slug,
            codelist_resolver=codelist_resolver,
        )

    # Optional PostGIS output: a DDL script ({scope}.postgis.sql) that creates an
    # empty PostGIS schema for the data model, named like the GeoPackage.
    postgis_path: Path | None = None
    if write_postgis and feature_types:
        postgis_base = f"{slug}_{prefix}" if prefix else slug
        postgis_path = spec_dir / f"{postgis_base}.postgis.sql"
        write_postgis_ddl(
            feature_types,
            postgis_path,
            schema=postgis_schema,
            codelist_resolver=codelist_resolver,
        )

    # Optional pygeoapi output for PostGIS: a configuration ({scope}.pygeoapi-postgis.yml) that serves
    # the tables of the PostGIS script above as OGC API - Features collections.
    # Same schema as the script; the database is named after the slug.
    pygeoapi_postgis_path: Path | None = None
    if write_pygeoapi_postgis and feature_types:
        pygeoapi_postgis_base = f"{slug}_{prefix}" if prefix else slug
        pygeoapi_postgis_path = spec_dir / f"{pygeoapi_postgis_base}.pygeoapi-postgis.yml"
        write_pygeoapi_postgis_config(
            feature_types,
            pygeoapi_postgis_path,
            psdata=psdata,
            dbname=slug,
            schema=postgis_schema,
        )

    # Optional pygeoapi output for the GeoPackage ({scope}.pygeoapi-gpkg.yml): the
    # same collections served by the SQLiteGPKG provider from the {scope}.gpkg above.
    pygeoapi_gpkg_path: Path | None = None
    if write_pygeoapi_gpkg and feature_types:
        pygeoapi_gpkg_base = f"{slug}_{prefix}" if prefix else slug
        pygeoapi_gpkg_path = spec_dir / f"{pygeoapi_gpkg_base}.pygeoapi-gpkg.yml"
        write_pygeoapi_gpkg_config(
            feature_types,
            pygeoapi_gpkg_path,
            psdata=psdata,
            data=f"./{pygeoapi_gpkg_base}.gpkg",
        )

    # Optional ODCS (Open Data Contract Standard v3.1.0) output: a machine-readable
    # data contract (schema + code lists) named {scope}.odcs.yaml, alongside the other
    # per-datakilde deliverables.
    odcs_path: Path | None = None
    if write_odcs_output and feature_types:
        odcs_base = f"{slug}_{prefix}" if prefix else slug
        odcs_path = spec_dir / f"{odcs_base}.odcs.yaml"
        write_odcs(
            feature_types,
            odcs_path,
            identifier=product_title or slug,
            psdata=psdata,
        )

    markdown_path = spec_dir / f"{base_name}.md"
    if feature_types:
        markdown_content = render_feature_types_to_markdown(
            feature_types,
            include_codelists=True,
        )
        _write_text_file(markdown_path, markdown_content)
    else:
        markdown_content = ""
        markdown_path.parent.mkdir(parents=True, exist_ok=True)
        markdown_path.touch(exist_ok=True)

    uml_path = spec_dir / f"{base_name}.puml"
    package_uml_paths: dict[str, Path] = {}
    overview_uml_path: Path | None = None
    if feature_types:
        title = f"{product_title} - Objekttyper" if product_title else None
        uml_content = render_feature_types_to_puml(
            feature_types,
            title=title,
            package="Objekttyper",
            include_notes=False,
            include_descriptions=False,
        )
        _write_text_file(uml_path, uml_content)

        # Auto-split: when the model contains 2+ packages, also emit one
        # diagram per package and a high-level overview diagram. This keeps
        # large models (e.g. FKB Bygning) readable without sacrificing the
        # combined diagram.
        packages = [pkg for pkg in group_feature_types_by_package(feature_types) if pkg]
        if len(packages) >= 2:
            per_package = render_feature_types_per_package(
                feature_types,
                title_prefix=product_title or "",
                include_notes=False,
                include_descriptions=False,
            )
            for pkg_name, pkg_uml in per_package.items():
                if not pkg_name:
                    continue
                pkg_slug = _slugify_package_name(pkg_name)
                pkg_path = spec_dir / f"{base_name}_{pkg_slug}.puml"
                _write_text_file(pkg_path, pkg_uml)
                package_uml_paths[pkg_name] = pkg_path
                if create_png:
                    _write_placeholder_png(pkg_path.with_suffix(".png"))

            overview_title = (
                f"{product_title} - Oversikt" if product_title else "Oversikt"
            )
            overview_content = render_overview_diagram(
                feature_types, title=overview_title
            )
            overview_uml_path = spec_dir / f"{base_name}_overview.puml"
            _write_text_file(overview_uml_path, overview_content)
            if create_png:
                _write_placeholder_png(overview_uml_path.with_suffix(".png"))
    else:
        uml_content = ""
        uml_path.parent.mkdir(parents=True, exist_ok=True)
        uml_path.touch(exist_ok=True)

    png_path = spec_dir / f"{base_name}.png"
    if create_png:
        _write_placeholder_png(png_path)

    return {
        "json_path": json_path,
        "markdown_path": markdown_path,
        "markdown_content": markdown_content,
        "uml_path": uml_path,
        "uml_content": uml_content,
        "png_path": png_path if create_png else None,
        "package_uml_paths": package_uml_paths,
        "overview_uml_path": overview_uml_path,
        "geopackage_path": geopackage_path,
        "odcs_path": odcs_path,
        "postgis_path": postgis_path,
        "pygeoapi_postgis_path": pygeoapi_postgis_path,
        "pygeoapi_gpkg_path": pygeoapi_gpkg_path,
    }


def _slugify_package_name(name: str) -> str:
    """Convert a package name to a filesystem-safe slug for filenames."""
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")
    return slug or "pakke"


_SOURCE_KIND_LABELS: dict[str, str] = {
    "xmi": "SOSI UML XMI-fil",
    "ogc": "OGC API - Features",
    "geopackage": "GeoPackage",
    "postgis": "PostGIS-skjema (SQL)",
}


def _format_source_reference(url: str, generator: str) -> str:
    """Build a markdown line describing the data model source.

    The label is derived from the ``generator`` (xmi/ogc) and refined when the
    URL points at a known schema format such as XSD or JSON Schema.
    """
    if not isinstance(url, str) or not url.strip():
        return ""
    url = url.strip()
    label = _SOURCE_KIND_LABELS.get(generator, "Datamodell")

    # URL-suffiks-forfining gjelder ikke GeoPackage: kilde-URL-en er ofte en
    # Atom-feed som ender på «.xml», og skal ikke feilmerkes som XMI.
    if generator not in ("geopackage", "postgis"):
        lower = url.lower().split("?", 1)[0]
        if lower.endswith(".xsd"):
            label = "GML-skjema (XSD)"
        elif lower.endswith(".json") or lower.endswith(".schema.json"):
            label = "JSON Schema"
        elif lower.endswith(".xml"):
            label = "SOSI UML XMI-fil"

    return f"**Kilde:** [{label}]({url})"


_EA_DIAGRAM_INFIX = "_diagram_"

# EA's own diagrams are opt-in per XMI scope ("ea_diagrams: true"): the PNGs that
# objektkatalogen has are used instead of the generated PlantUML diagrams. Drawing
# the remaining diagrams as SVG from the XMI layout (xmi/diagram_svg.py) is not good
# enough yet and stays off; with no PNG at all the scope keeps PlantUML. Old EA
# diagram images are always removed by _write_ea_diagrams on the next run.
RENDER_EA_DIAGRAMS_FROM_XMI = False


def _load_ea_diagrams(source: str, **kwargs: Any) -> list[EaDiagram]:
    """EA diagrams in the scope's XMI file. Best effort: a failure keeps PlantUML."""
    try:
        return load_diagrams_from_xmi(source, **kwargs)
    except Exception as exc:  # noqa: BLE001 - diagrams must never stop generation
        print(f"::warning::Kunne ikke lese EA-diagrammer fra {source}: {exc}")
        return []


OBJEKTKATALOG_DIAGRAM_URL = "https://objektkatalog.geonorge.no/diagramimages/{guid}.png"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

DiagramImageFetcher = Callable[[EaDiagram], "bytes | None"]


def _objektkatalog_fetcher(timeout: float = 20.0) -> DiagramImageFetcher:
    """Fetch EA's own PNG of a diagram from objektkatalog.geonorge.no, if it has one.

    Objektkatalogen only has images for some diagrams; a missing one (404) is normal.
    If the site cannot be reached at all, later diagrams are not tried.
    """
    state = {"reachable": True}

    def fetch(diagram: EaDiagram) -> bytes | None:
        if not state["reachable"] or not diagram.guid:
            return None
        try:
            import requests

            response = requests.get(OBJEKTKATALOG_DIAGRAM_URL.format(guid=diagram.guid), timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - fall back to our own rendering
            state["reachable"] = False
            print(f"::warning::Objektkatalogen svarer ikke ({exc}); tegner EA-diagrammene selv.")
            return None
        if response.status_code != 200 or not response.content.startswith(_PNG_SIGNATURE):
            return None
        return response.content

    return fetch


def _write_ea_diagrams(
    diagrams: Sequence[EaDiagram],
    scope_dir: Path,
    scope_slug: str,
    fetch_image: DiagramImageFetcher | None = None,
    render_missing: bool = True,
) -> list[tuple[EaDiagram, str]]:
    """Write one image per EA diagram; returns (diagram, file name) in model order.

    EA's own PNG from objektkatalogen is used when it exists (``fetch_image``); other
    diagrams are drawn as SVG from the layout in the XMI file, or skipped when
    ``render_missing`` is false. Images from an earlier run are removed first, so a
    renamed or deleted EA diagram does not linger.
    """
    prefix = f"{scope_slug}{_EA_DIAGRAM_INFIX}"
    if scope_dir.is_dir():
        for suffix in ("svg", "png"):
            for stale in scope_dir.glob(f"{prefix}*.{suffix}"):
                stale.unlink()
    written: list[tuple[EaDiagram, str]] = []
    used: set[str] = set()
    from_catalogue = 0
    for diagram in diagrams:
        png = fetch_image(diagram) if fetch_image is not None else None
        suffix = "png" if png else "svg"
        base = f"{prefix}{_slugify_package_name(diagram.name)}"
        name, n = f"{base}.{suffix}", 2
        while name in used:
            name, n = f"{base}_{n}.{suffix}", n + 1
        if png:
            scope_dir.mkdir(parents=True, exist_ok=True)
            (scope_dir / name).write_bytes(png)
            from_catalogue += 1
        elif not render_missing:
            continue
        else:
            try:
                svg = render_diagram_svg(diagram)
            except Exception as exc:  # noqa: BLE001 - one odd diagram must not stop generation
                print(f"::warning::Kunne ikke tegne EA-diagrammet «{diagram.name}»: {exc}")
                continue
            _write_text_file(scope_dir / name, svg)
        used.add(name)
        written.append((diagram, name))
    if diagrams:
        print(
            f"[ea-diagrams] {scope_slug}: {from_catalogue} fra objektkatalogen, "
            f"{len(written) - from_catalogue} tegnet fra XMI, "
            f"{len(diagrams) - len(written)} uten bilde"
        )
        if not written:
            print(
                f"::notice::{scope_slug}: ingen EA-diagrammer i objektkatalogen; "
                "bruker PlantUML-diagrammene."
            )
    return written


def _build_ea_diagrams_markdown(files: Sequence[tuple[EaDiagram, str]], scope_name: str) -> str:
    """One section per EA diagram: its name, its EA documentation and the SVG."""
    sections: list[str] = []
    for diagram, name in files:
        sections.append(f"#### {diagram.name}")
        sections.append("")
        if diagram.documentation:
            sections.append(diagram.documentation)
            sections.append("")
        sections.append(_format_png_embed(f"{scope_name} - {diagram.name}", name))
        sections.append("")
    return "\n".join(sections).strip()


def _build_package_catalogue_markdown(
    feature_types: Sequence[Mapping[str, Any]],
    assets: Mapping[str, Any],
    ea_files: Sequence[tuple[EaDiagram, str]],
    scope_name: str,
) -> str:
    """Diagram, object type tables and code lists package by package.

    Only for models with two or more packages; returns "" otherwise, and the caller
    keeps the diagrams-then-tables layout. With PlantUML the overview comes first and
    the combined diagram last. With EA's own diagrams each diagram goes under the
    package it belongs to; diagrams of other packages (e.g. «Hoveddiagram» in the
    outer package) come first.
    """
    tables = render_feature_types_by_package(feature_types, heading_level=5)
    named = [package for package in tables if package]
    package_uml_paths = assets.get("package_uml_paths") or {}
    packages = sorted(set(named) | {name for name in package_uml_paths if name})
    if len(packages) < 2:
        return ""

    sections: list[str] = []
    ea_by_package: dict[str, list[tuple[EaDiagram, str]]] = {}
    if ea_files:
        leading: list[tuple[EaDiagram, str]] = []
        for diagram, name in ea_files:
            if diagram.package_name in packages:
                ea_by_package.setdefault(diagram.package_name, []).append((diagram, name))
            else:
                leading.append((diagram, name))
        if leading:
            sections.append(_build_ea_diagrams_markdown(leading, scope_name))
    else:
        overview_uml_path = assets.get("overview_uml_path")
        if isinstance(overview_uml_path, Path):
            sections.append("#### Oversikt")
            sections.append(
                _format_png_embed(
                    f"{scope_name} - oversikt", overview_uml_path.with_suffix(".png").name
                )
            )

    if tables.get(""):
        sections.append("#### Objekttyper uten pakke")
        sections.append(tables[""])

    for package in packages:
        sections.append(f"#### Pakke: {package}")
        if ea_files:
            for diagram, name in ea_by_package.get(package, []):
                sections.append(f"##### {diagram.name}")
                if diagram.documentation:
                    sections.append(diagram.documentation)
                sections.append(_format_png_embed(f"{scope_name} - {diagram.name}", name))
        else:
            pkg_uml_path = package_uml_paths.get(package)
            if isinstance(pkg_uml_path, Path):
                sections.append(
                    _format_png_embed(
                        f"{scope_name} - {package}", pkg_uml_path.with_suffix(".png").name
                    )
                )
        if tables.get(package):
            sections.append(tables[package])

    main_png = assets.get("png_path")
    if not ea_files and isinstance(main_png, Path):
        sections.append("#### Komplett diagram")
        sections.append(_format_png_embed(scope_name, main_png.name))

    return "\n\n".join(section for section in sections if section).strip()


def _select_front_page_uml(assets: Mapping[str, Any]) -> str:
    """Choose which PlantUML source to embed on the main spec front page.

    For multi-package models the overview diagram is preferred (compact, good
    for navigation). For single-package models the combined diagram is used.
    Returns the stripped PUML source or empty string when nothing is available.
    """
    overview_uml_path = assets.get("overview_uml_path")
    if isinstance(overview_uml_path, Path) and overview_uml_path.exists():
        return overview_uml_path.read_text(encoding="utf-8").strip()
    uml_content = str(assets.get("uml_content") or "").strip()
    return uml_content


def _build_diagrams_markdown(assets: Mapping[str, Any], scope_name: str) -> str:
    """The combined diagram of a single-package model (or its PlantUML source).

    Models with several packages are laid out by ``_build_package_catalogue_markdown``.
    """
    main_png = assets.get("png_path")
    if isinstance(main_png, Path):
        return _format_png_embed(scope_name, main_png.name)
    # No PNG path available — fall back to embedding the puml source.
    uml_content = str(assets.get("uml_content") or "").strip()
    return f"```plantuml\n{uml_content}\n```" if uml_content else ""


def generate_product_specification(
    metadata_id: str,
    ogc_feature_api: str | None,
    *,
    output_dir: Path,
    slug_override: str | None,
    template_path: Path,
    updated: str | None,
    created: str | None = None,
    xmi_model: str | Path | None = None,
    xmi_username: str | None = None,
    xmi_password: str | None = None,
    ogc_username: str | None = None,
    ogc_password: str | None = None,
    geopackage_username: str | None = None,
    geopackage_password: str | None = None,
    geopackage_output: bool = False,
    odcs_output: bool = False,
    postgis_output: bool = False,
    postgis_schema: str | None = None,
    pygeoapi_postgis_output: bool = False,
    pygeoapi_gpkg_output: bool = False,
    feature_type_filter: Sequence[str] | None = None,
    scopes: Sequence[Mapping[str, Any]] | None = None,
    render_spec_markdown: bool = True,
    spec_url: str | None = None,
    dataset_title: str | None = None,
    dataset_abstract: str | None = None,
    dataset_organization: str | None = None,
) -> dict[str, Path | None]:
    if metadata_id:
        psdata = fetch_psdata(metadata_id)
    else:
        # Datasettet er ikke registrert i kartkatalogen ennå: bygg psdata fra de
        # midlertidige opplysningene i config. Kobles til Geonorge senere ved å
        # sette metadataId.
        if not (dataset_title or slug_override):
            raise ValueError(
                "Mangler metadataId: oppgi dataset_title (og gjerne product_slug) "
                "for et datasett som ikke er registrert i kartkatalogen."
            )
        psdata = build_placeholder_psdata(
            title=dataset_title or slug_override,
            abstract=dataset_abstract,
            organization=dataset_organization,
        )
    if spec_url:
        psdata["specificationUrl"] = spec_url
    if scopes:
        scope_section = psdata.get("scopeSection")
        if not isinstance(scope_section, list):
            scope_section = []
        config_entries = _build_scope_entries(scopes, scope_section)
        psdata["scopeSection"] = list(scope_section) + config_entries
    ogc_feature_types: list[dict[str, Any]] = []
    if ogc_feature_api:
        ogc_feature_types = load_feature_types(
            ogc_feature_api, username=ogc_username, password=ogc_password
        )
        ogc_feature_types = _filter_feature_types(
            ogc_feature_types, feature_type_filter
        )

    xmi_feature_types: list[dict[str, Any]] = []
    if xmi_model:
        xmi_feature_types = load_feature_types_from_xmi(
            xmi_model,
            username=xmi_username or "sosi",
            password=xmi_password or "sosi",
        )
        xmi_feature_types = _filter_feature_types(
            xmi_feature_types, feature_type_filter
        )

    slug = _derive_slug(metadata_id, psdata, slug_override)
    spec_dir = output_dir / slug

    psdata_filename = f"psdata_{slug}.json"
    psdata_path = spec_dir / psdata_filename
    _write_text_file(psdata_path, json.dumps(psdata, indent=2, ensure_ascii=False))

    identification = psdata.get("identificationSection")
    product_title = ""
    if isinstance(identification, dict):
        title_value = identification.get("title")
        if isinstance(title_value, str):
            product_title = title_value.strip()

    ogc_assets = None
    if ogc_feature_api:
        ogc_assets = _build_feature_catalogue_assets(
            ogc_feature_types,
            slug=slug,
            spec_dir=spec_dir,
            prefix="",
            product_title=product_title,
            write_gpkg=geopackage_output,
            write_odcs_output=odcs_output,
            write_postgis=postgis_output,
            postgis_schema=postgis_schema,
            write_pygeoapi_postgis=pygeoapi_postgis_output,
            write_pygeoapi_gpkg=pygeoapi_gpkg_output,
            psdata=psdata,
        )

    xmi_assets = None
    if xmi_model:
        xmi_assets = _build_feature_catalogue_assets(
            xmi_feature_types,
            slug=slug,
            spec_dir=spec_dir,
            prefix="xmi",
            product_title=product_title,
            write_gpkg=geopackage_output,
            write_odcs_output=odcs_output,
            write_postgis=postgis_output,
            postgis_schema=postgis_schema,
            write_pygeoapi_postgis=pygeoapi_postgis_output,
            write_pygeoapi_gpkg=pygeoapi_gpkg_output,
            psdata=psdata,
        )

    includes: list[IncludeResource] = [
        IncludeResource("incl_psdata_json", _format_json_block(psdata)),
    ]
    if ogc_assets:
        ogc_markdown = ogc_assets["markdown_content"]
        if ogc_markdown.strip():
            includes.append(
                IncludeResource("incl_featuretypes_table", ogc_markdown.strip()),
            )
        ogc_uml_for_front = _select_front_page_uml(ogc_assets)
        if ogc_uml_for_front:
            includes.append(
                IncludeResource(
                    "incl_featuretypes_uml",
                    f"```plantuml\n{ogc_uml_for_front}\n```",
                ),
            )

    if xmi_assets:
        xmi_markdown = xmi_assets["markdown_content"]
        if xmi_markdown.strip():
            includes.append(
                IncludeResource("incl_featuretypes_xmi_table", xmi_markdown.strip()),
            )
        xmi_uml_for_front = _select_front_page_uml(xmi_assets)
        if xmi_uml_for_front:
            includes.append(
                IncludeResource(
                    "incl_featuretypes_xmi_uml",
                    f"```plantuml\n{xmi_uml_for_front}\n```",
                ),
            )

    context = build_context(psdata, updated=updated, created=created)
    scope_links = _build_scope_catalogues(
        context=context,
        scopes=scopes or [],
        spec_dir=spec_dir,
        product_title=product_title,
        feature_type_filter=feature_type_filter,
        xmi_username=xmi_username,
        xmi_password=xmi_password,
        ogc_username=ogc_username,
        ogc_password=ogc_password,
        geopackage_username=geopackage_username,
        geopackage_password=geopackage_password,
        write_gpkg=geopackage_output,
        write_odcs=odcs_output,
        write_postgis=postgis_output,
        postgis_schema=postgis_schema,
        write_pygeoapi_postgis=pygeoapi_postgis_output,
        write_pygeoapi_gpkg=pygeoapi_gpkg_output,
        psdata=psdata,
    )
    if scope_links:
        scope_links_path = spec_dir / "scope_catalogues.md"
        _write_text_file(scope_links_path, scope_links)
        includes.append(IncludeResource("incl_scope_catalogues", scope_links))

    spec_markdown_path = spec_dir / "index.md"
    if render_spec_markdown:
        spec_markdown = render_template(
            template_path,
            psdata_path,
            includes=includes,
            updated=updated,
            created=created,
        )
        _write_text_file(spec_markdown_path, spec_markdown)

    result: dict[str, Path | None] = {
        "directory": spec_dir,
        "psdata": psdata_path,
        "feature_catalogue_json": ogc_assets["json_path"] if ogc_assets else None,
        "feature_catalogue_markdown": ogc_assets["markdown_path"] if ogc_assets else None,
        "feature_catalogue_uml": ogc_assets["uml_path"] if ogc_assets else None,
        "feature_catalogue_geopackage": ogc_assets["geopackage_path"] if ogc_assets else None,
        "feature_catalogue_postgis": ogc_assets["postgis_path"] if ogc_assets else None,
        "feature_catalogue_pygeoapi_postgis": ogc_assets["pygeoapi_postgis_path"] if ogc_assets else None,
        "feature_catalogue_pygeoapi_gpkg": ogc_assets["pygeoapi_gpkg_path"] if ogc_assets else None,
        "spec_markdown": spec_markdown_path,
        "xmi_feature_catalogue_json": xmi_assets["json_path"] if xmi_assets else None,
        "xmi_feature_catalogue_markdown": xmi_assets["markdown_path"] if xmi_assets else None,
        "xmi_feature_catalogue_uml": xmi_assets["uml_path"] if xmi_assets else None,
        "xmi_feature_catalogue_geopackage": xmi_assets["geopackage_path"] if xmi_assets else None,
        "xmi_feature_catalogue_postgis": xmi_assets["postgis_path"] if xmi_assets else None,
        "xmi_feature_catalogue_pygeoapi_postgis": xmi_assets["pygeoapi_postgis_path"] if xmi_assets else None,
        "xmi_feature_catalogue_pygeoapi_gpkg": xmi_assets["pygeoapi_gpkg_path"] if xmi_assets else None,
    }

    return result


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate product specification artefacts from Geonorge and OGC API sources.",
    )
    parser.add_argument(
        "metadata_id",
        help=(
            "Metadata UUID registered in Geonorge. Pass an empty string for a dataset "
            "that is not registered yet and supply --dataset-title instead."
        ),
    )
    parser.add_argument(
        "--dataset-title",
        help="Temporary dataset title, used when metadata_id is empty.",
    )
    parser.add_argument(
        "--dataset-abstract",
        help="Temporary dataset abstract, used when metadata_id is empty.",
    )
    parser.add_argument(
        "--dataset-organization",
        help="Temporary owner organisation, used when metadata_id is empty.",
    )
    parser.add_argument(
        "ogc_feature_api",
        nargs="?",
        help=(
            "Optional URL to the OGC API - Features collections endpoint providing feature "
            "type metadata. Omit to skip OGC feature catalogue generation or when using "
            "--xmi-model instead."
        ),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("produktspesifikasjon"),
        help="Directory where the product specification folder should be created.",
    )
    parser.add_argument(
        "--slug",
        dest="slug_override",
        help="Optional explicit slug to use for the product specification directory.",
    )
    parser.add_argument(
        "--template",
        type=Path,
        help="Path to the Handlebars-style template used for rendering the specification.",
    )
    parser.add_argument(
        "--updated",
        help="Optional override for the 'updated' metadata field in the rendered specification.",
    )
    parser.add_argument(
        "--created",
        help="Date the product specification was created (YYYY-MM-DD), shown under 'Om spesifikasjonen'.",
    )
    parser.add_argument(
        "--xmi-model",
        help="Optional path or URL to a SOSI UML XMI feature catalogue. When provided the OGC API input is ignored.",
    )
    parser.add_argument(
        "--xmi-username",
        default="sosi",
        help="Optional username used when downloading the XMI file (default: sosi).",
    )
    parser.add_argument(
        "--xmi-password",
        default="sosi",
        help="Optional password used when downloading the XMI file (default: sosi).",
    )
    parser.add_argument(
        "--ogc-username",
        help="Optional username used with HTTP Basic auth when fetching from the OGC API.",
    )
    parser.add_argument(
        "--ogc-password",
        help="Optional password used with HTTP Basic auth when fetching from the OGC API.",
    )
    parser.add_argument(
        "--geopackage-username",
        help=(
            "Optional username used with HTTP Basic auth when downloading a "
            "GeoPackage (e.g. an access-restricted Geonorge download)."
        ),
    )
    parser.add_argument(
        "--geopackage-password",
        help=(
            "Optional password used with HTTP Basic auth when downloading a "
            "GeoPackage (e.g. an access-restricted Geonorge download)."
        ),
    )
    parser.add_argument(
        "--geopackage-output",
        action="store_true",
        help=(
            "Also write an empty GeoPackage (.gpkg) materialising the data model "
            "structure (with the Schema and Related Tables extensions) alongside the "
            "feature catalogue."
        ),
    )
    parser.add_argument(
        "--odcs-output",
        action="store_true",
        help=(
            "Also write an ODCS (Open Data Contract Standard v3.1.0) data contract "
            "(.odcs.yaml) from the data model alongside the feature catalogue."
        ),
    )
    parser.add_argument(
        "--postgis-output",
        action="store_true",
        help=(
            "Also write a PostGIS DDL script (.postgis.sql) that creates an empty "
            "PostGIS schema for the data model alongside the feature catalogue."
        ),
    )
    parser.add_argument(
        "--postgis-schema",
        help=(
            "Database schema for the PostGIS DDL script. Omit to create the tables "
            "in the search path (normally 'public')."
        ),
    )
    parser.add_argument(
        "--pygeoapi-postgis-output",
        action="store_true",
        help=(
            "Also write a pygeoapi configuration (.pygeoapi-postgis.yml) that serves the "
            "PostGIS tables of the data model as OGC API - Features collections."
        ),
    )
    parser.add_argument(
        "--pygeoapi-gpkg-output",
        action="store_true",
        help=(
            "Also write a pygeoapi configuration (.pygeoapi-gpkg.yml) that serves the "
            "GeoPackage tables of the data model with the SQLiteGPKG provider."
        ),
    )
    parser.add_argument(
        "--skip-spec-markdown",
        action="store_true",
        help="Skip rendering the final product specification Markdown document.",
    )
    parser.add_argument(
        "--feature-type-filter",
        action="append",
        help=(
            "Optional feature type name filter (exact match, case-insensitive). "
            "Use multiple times or provide a comma-separated list."
        ),
    )
    parser.add_argument(
        "--scopes",
        help=(
            "Optional YAML/JSON list of scope definitions or a path to a file containing "
            "a scopes list."
        ),
    )
    parser.add_argument(
        "--spec-url",
        help="URL to this version of the product specification.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    feature_type_filter = _parse_feature_type_filter(args.feature_type_filter)
    scopes = _parse_scopes(args.scopes)

    template_path = args.template or _default_template_path()
    if not template_path.exists():
        print(f"Template '{template_path}' not found.", file=sys.stderr)
        return 1

    output_dir = args.output_dir
    if not output_dir.is_absolute():
        output_dir = Path.cwd() / output_dir

    if not args.ogc_feature_api and not args.xmi_model:
        print(
            "No OGC API or XMI source supplied; generating psdata and empty feature catalogue artefacts.",
        )

    try:
        paths = generate_product_specification(
            args.metadata_id,
            args.ogc_feature_api,
            output_dir=output_dir,
            slug_override=args.slug_override,
            template_path=template_path,
            updated=args.updated,
            created=args.created,
            xmi_model=args.xmi_model,
            xmi_username=args.xmi_username,
            xmi_password=args.xmi_password,
            ogc_username=args.ogc_username,
            ogc_password=args.ogc_password,
            geopackage_username=args.geopackage_username,
            geopackage_password=args.geopackage_password,
            geopackage_output=args.geopackage_output,
            odcs_output=args.odcs_output,
            postgis_output=args.postgis_output,
            postgis_schema=args.postgis_schema,
            pygeoapi_postgis_output=args.pygeoapi_postgis_output,
            pygeoapi_gpkg_output=args.pygeoapi_gpkg_output,
            feature_type_filter=feature_type_filter,
            scopes=scopes,
            render_spec_markdown=not args.skip_spec_markdown,
            spec_url=args.spec_url,
            dataset_title=args.dataset_title,
            dataset_abstract=args.dataset_abstract,
            dataset_organization=args.dataset_organization,
        )
    except Exception as error:  # pragma: no cover - defensive logging
        print(f"Failed to generate product specification: {error}", file=sys.stderr)
        return 1

    print(f"Product specification directory: {paths['directory']}")
    print(f"Wrote psdata JSON: {paths['psdata']}")
    if paths.get("feature_catalogue_json"):
        print(f"Wrote feature catalogue JSON: {paths['feature_catalogue_json']}")
        if paths["feature_catalogue_markdown"] and paths["feature_catalogue_markdown"].exists():
            print(f"Wrote feature catalogue Markdown: {paths['feature_catalogue_markdown']}")
        elif paths["feature_catalogue_markdown"]:
            print(
                "No feature catalogue Markdown generated "
                f"(reserved path: {paths['feature_catalogue_markdown']})",
            )
        if paths["feature_catalogue_uml"] and paths["feature_catalogue_uml"].exists():
            print(f"Wrote feature catalogue PlantUML: {paths['feature_catalogue_uml']}")
        elif paths["feature_catalogue_uml"]:
            print(
                "No feature catalogue PlantUML generated "
                f"(reserved path: {paths['feature_catalogue_uml']})",
            )
    else:
        print("Skipped OGC feature catalogue artefacts (no OGC API provided).")
    if args.skip_spec_markdown:
        print(
            "Skipped rendering product specification Markdown "
            f"(reserved path: {paths['spec_markdown']})",
        )
    else:
        print(f"Rendered product specification: {paths['spec_markdown']}")

    xmi_json_path = paths.get("xmi_feature_catalogue_json")
    if xmi_json_path:
        print(f"Wrote XMI feature catalogue JSON: {xmi_json_path}")
        xmi_markdown_path = paths.get("xmi_feature_catalogue_markdown")
        if xmi_markdown_path and xmi_markdown_path.exists():
            print(f"Wrote XMI feature catalogue Markdown: {xmi_markdown_path}")
        if xmi_markdown_path and not xmi_markdown_path.exists():
            print(f"No XMI feature catalogue Markdown generated (reserved path: {xmi_markdown_path})")
        xmi_uml_path = paths.get("xmi_feature_catalogue_uml")
        if xmi_uml_path and xmi_uml_path.exists():
            print(f"Wrote XMI feature catalogue PlantUML: {xmi_uml_path}")
        if xmi_uml_path and not xmi_uml_path.exists():
            print(f"No XMI feature catalogue PlantUML generated (reserved path: {xmi_uml_path})")

    print(f"[paths] directory={paths['directory']}")
    print(f"[paths] psdata={paths['psdata']}")
    print(f"[paths] feature_catalogue_json={paths.get('feature_catalogue_json') or ''}")
    print(f"[paths] feature_catalogue_markdown={paths.get('feature_catalogue_markdown') or ''}")
    print(f"[paths] feature_catalogue_uml={paths.get('feature_catalogue_uml') or ''}")
    print(f"[paths] feature_catalogue_geopackage={paths.get('feature_catalogue_geopackage') or ''}")
    print(f"[paths] xmi_feature_catalogue_geopackage={paths.get('xmi_feature_catalogue_geopackage') or ''}")
    print(f"[paths] feature_catalogue_postgis={paths.get('feature_catalogue_postgis') or ''}")
    print(f"[paths] xmi_feature_catalogue_postgis={paths.get('xmi_feature_catalogue_postgis') or ''}")
    print(f"[paths] feature_catalogue_pygeoapi_postgis={paths.get('feature_catalogue_pygeoapi_postgis') or ''}")
    print(f"[paths] xmi_feature_catalogue_pygeoapi_postgis={paths.get('xmi_feature_catalogue_pygeoapi_postgis') or ''}")
    print(f"[paths] feature_catalogue_pygeoapi_gpkg={paths.get('feature_catalogue_pygeoapi_gpkg') or ''}")
    print(f"[paths] xmi_feature_catalogue_pygeoapi_gpkg={paths.get('xmi_feature_catalogue_pygeoapi_gpkg') or ''}")
    print(f"[paths] xmi_feature_catalogue_json={paths.get('xmi_feature_catalogue_json') or ''}")
    print(f"[paths] xmi_feature_catalogue_markdown={paths.get('xmi_feature_catalogue_markdown') or ''}")
    print(f"[paths] xmi_feature_catalogue_uml={paths.get('xmi_feature_catalogue_uml') or ''}")
    print(f"[paths] spec_markdown={paths['spec_markdown']}")

    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entrypoint
    raise SystemExit(main())
