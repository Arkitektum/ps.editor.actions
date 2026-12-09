"""Assemble a product specification Markdown document from prepared artefacts."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Iterable


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


from contact_overrides import (  # noqa: E402
    CONTACT_OVERRIDES_FILENAME,
    format_contact,
    load_contact_override,
    resolve_specification_contact,
)
from date_overrides import DATE_OVERRIDES_FILENAME, load_date_overrides  # noqa: E402
from md.product_specification import IncludeResource, render_template  # noqa: E402


def _default_template_path() -> Path:
    return PROJECT_ROOT / "data" / "template" / "ps.md.hbs"


def _format_json_block(data: Any) -> str:
    serialized = json.dumps(data, indent=2, ensure_ascii=False)
    return f"```json\n{serialized}\n```"


def _format_image_markdown(image_path: Path, output_path: Path) -> str:
    try:
        relative = Path(os.path.relpath(image_path, output_path.parent))
    except ValueError:
        relative = image_path

    alt_text = image_path.stem.replace("_", " ").strip().capitalize() or image_path.stem
    href = relative.as_posix()
    return (
        f'<a href="{href}" title="Klikk for stor visning">'
        f'<img src="{href}" alt="{alt_text}" '
        f'style="max-width: 100%; height: auto;" />'
        "</a>"
    )


def _read_text(path: Path) -> str:
    if not path or not path.exists():
        return ""
    return path.read_text(encoding="utf-8").strip()



def _build_diagram_content(
    png_path: Path | None,
    uml_path: Path | None,
    output_path: Path,
) -> str:
    if png_path and png_path.exists():
        return _format_image_markdown(png_path, output_path)

    if uml_path and uml_path.exists():
        uml_text = _read_text(uml_path)
        if uml_text:
            return f"```plantuml\n{uml_text}\n```"

    # If a PNG path was provided but the file is missing, fall back silently to any
    # available PlantUML text instead of failing the assembly.
    return ""


def _collect_neighbor_includes(
    directory: Path,
    *,
    skip_paths: Iterable[Path],
) -> list[IncludeResource]:
    """Import Markdown snippets located alongside the artefacts."""

    normalized_skip = {path.resolve() for path in skip_paths if path}
    includes: list[IncludeResource] = []
    for path in sorted(directory.glob("*.md")):
        if path.resolve() in normalized_skip:
            continue
        text = _read_text(path)
        if not text:
            continue
        placeholder = f"incl_{path.stem}"
        includes.append(IncludeResource(placeholder, text))
    return includes


# Output-filer som legges inn i Leveranse-tabellen (deliverySection) med raw-lenke til
# repoet. (glob-mønster relativt til spec-katalogen, visningsnavn, format.)
_DELIVERABLE_PATTERNS: list[tuple[str, str, str]] = [
    ("**/*.gpkg", "GeoPackage", "GPKG"),
    ("**/*.postgis.sql", "PostGIS-skript", "SQL"),
    ("**/schema/xsd/**/*.xsd", "GML/XSD-skjema", "XSD"),
    ("**/schema/jsonschema/**/*.json", "JSON Schema", "JSON Schema"),
]


def _output_delivery_entry(name: str, url: str, fmt: str) -> dict[str, Any]:
    return {
        "delivery": {
            "deliveryMedium": {
                "deliveryMediumName": name,
                "deliveryService": {
                    "serviceEndpoint": url,
                    "serviceProperty": {"type": "Fil", "value": "Nedlasting"},
                },
            },
            "deliveryFormat": [{"formatName": fmt}],
        }
    }


def _build_output_file_deliveries(
    spec_dir: Path, repo_root: Path, raw_base: str
) -> list[dict[str, Any]]:
    """Scan the spec directory for generated deliverable files (GeoPackage, PostGIS + schema)
    and turn each into a deliverySection entry linking to the file in the repo."""
    base = raw_base.rstrip("/")
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for pattern, name_base, fmt in _DELIVERABLE_PATTERNS:
        for path in sorted(spec_dir.glob(pattern)):
            if not path.is_file():
                continue
            rel = os.path.relpath(path.resolve(), repo_root.resolve()).replace(os.sep, "/")
            if rel.startswith("..") or rel in seen:
                continue
            seen.add(rel)
            url = f"{base}/{rel}"
            entries.append(_output_delivery_entry(f"{name_base}: {path.stem}", url, fmt))
    return entries


def _augment_delivery_section(
    psdata_path: Path, spec_dir: Path, repo_root: Path, raw_base: str
) -> None:
    """Append generated output-file deliveries to the psdata deliverySection (in place)."""
    extra = _build_output_file_deliveries(spec_dir, repo_root, raw_base)
    if not extra:
        return
    psdata = json.loads(psdata_path.read_text(encoding="utf-8"))
    existing = psdata.get("deliverySection")
    deliveries = list(existing) if isinstance(existing, list) else []
    deliveries.extend(extra)
    psdata["deliverySection"] = deliveries
    psdata_path.write_text(json.dumps(psdata, indent=2, ensure_ascii=False), encoding="utf-8")


def _write_specification_contact(psdata_path: Path) -> None:
    """Set ``specificationContact`` (Kontaktinformasjon under "Om spesifikasjonen").

    Uses the manually entered contact from ``contact.overrides.json`` next to psdata
    when it exists, otherwise the first contact from the Geonorge metadata.
    """
    psdata = json.loads(psdata_path.read_text(encoding="utf-8"))
    override = load_contact_override(psdata_path.parent / CONTACT_OVERRIDES_FILENAME)
    contact = resolve_specification_contact(psdata, override)
    psdata["specificationContact"] = format_contact(contact)
    psdata_path.write_text(json.dumps(psdata, indent=2, ensure_ascii=False), encoding="utf-8")


# Hvor mye av hvert kapittel som fylles automatisk. Kobling kapittel → psdata-seksjoner
# speiler malen data/template/ps.md.hbs. Datamodell-kapittelet telles fra feature_catalogue
# .json (objektkatalog), ikke psdata. Frontend leser dette som `chapterAutofill`.
_CHAPTER_PSDATA_PATHS: dict[str, list[str]] = {
    "om_spesifikasjonen": ["language", "contact"],
    "om_produktet": [
        "identificationSection.abstract",
        "identificationSection.keyword",
        "identificationSection.topicCategory",
        "identificationSection.spatialRepresentationType",
        "identificationSection.spatialResolution",
        "identificationSection.restriction",
        "identificationSection.extent",
        "identificationSection.contact",
    ],
    "formaal": ["identificationSection.purpose.summary"],
    "bruksomraade": ["identificationSection.purpose.useCase.summary"],
    "omfang": ["scopeSection"],
    "datainnhold_og_struktur": ["dataContentAndStructureSection"],
    "referansesystem": ["referenceSystemSection"],
    "datakvalitet": ["dataQualitySection"],
    "datafangst_og_produksjon": ["dataCaptureAndProductionSection"],
    "vedlikehold": ["maintenanceSection"],
    "presentasjon": ["portrayal"],
    "leveranse": ["deliverySection"],
    "metadata": ["metadataSection"],
    "tilleggsinformasjon": [
        "identificationSection.supplementalInformation",
        "additionalReferences",
    ],
}


def _count_words(value: Any) -> int:
    """Rekursivt ord-antall i alle tekst-verdier. Tall/boolske (id-er, koder, koordinater)
    teller ikke som «ord»."""
    if isinstance(value, str):
        return len(value.split())
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)):
        return 0
    if isinstance(value, dict):
        return sum(_count_words(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return sum(_count_words(v) for v in value)
    return 0


def _resolve_path(obj: Any, dotted: str) -> Any:
    cur = obj
    for key in dotted.split("."):
        if isinstance(cur, dict):
            cur = cur.get(key)
        else:
            return None
    return cur


def _write_chapter_autofill(psdata_path: Path, spec_dir: Path) -> None:
    """Beregn og skriv `chapterAutofill` (ord-antall per kapittel fra Geonorge-metadata +
    datamodell) inn i psdata, så editoren kan vise hvilke kapitler som allerede er fylt."""
    psdata = json.loads(psdata_path.read_text(encoding="utf-8"))
    counts: dict[str, int] = {}
    for chapter, paths in _CHAPTER_PSDATA_PATHS.items():
        counts[chapter] = sum(_count_words(_resolve_path(psdata, p)) for p in paths)

    # Datamodell/objektkatalog: fra feature_catalogue.json per datakilde (scope).
    fc_words = 0
    for fc in sorted(spec_dir.glob("**/*_feature_catalogue.json")):
        try:
            fc_words += _count_words(json.loads(fc.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    if fc_words:
        counts["datamodell"] = counts.get("datamodell", 0) + fc_words

    psdata["chapterAutofill"] = counts
    psdata_path.write_text(
        json.dumps(psdata, indent=2, ensure_ascii=False), encoding="utf-8"
    )


_HEADING_RE = re.compile(r"^(#{1,6})\s+.+$")


def _strip_empty_headings(markdown: str) -> str:
    """Remove heading sections where the body is empty after templating."""

    def _prune_sections(lines: list[str]) -> list[str]:
        pruned: list[str] = []
        i = 0

        while i < len(lines):
            match = _HEADING_RE.match(lines[i])
            if not match:
                pruned.append(lines[i])
                i += 1
                continue

            heading_level = len(match.group(1))
            heading_line = lines[i]
            i += 1

            section_lines: list[str] = []
            while i < len(lines):
                next_match = _HEADING_RE.match(lines[i])
                if next_match and len(next_match.group(1)) <= heading_level:
                    break
                section_lines.append(lines[i])
                i += 1

            nested_pruned = _prune_sections(section_lines)

            if any(line.strip() for line in nested_pruned):
                pruned.append(heading_line)
                pruned.extend(nested_pruned)

        return pruned

    lines = markdown.splitlines()
    pruned_lines = _prune_sections(lines)

    rebuilt = "\n".join(pruned_lines)
    if markdown.endswith("\n"):
        rebuilt = f"{rebuilt}\n"
    return rebuilt


def assemble_product_specification(
    psdata_path: Path,
    *,
    template_path: Path,
    output_path: Path,
    feature_catalogue_markdown: Path | None,
    feature_catalogue_uml: Path | None,
    feature_catalogue_png: Path | None,
    xmi_feature_catalogue_markdown: Path | None,
    xmi_feature_catalogue_uml: Path | None,
    xmi_feature_catalogue_png: Path | None,
    updated: str | None,
    created: str | None = None,
    strip_empty_headings: bool = True,
    repo_raw_base: str | None = None,
    repo_root: Path | None = None,
) -> Path:
    # Berik Leveranse-tabellen med raw-lenker til de genererte filene (GeoPackage/skjema)
    # før templaten rendres. Kjøres i assemble fordi ShapeChange-skjemaene først finnes nå.
    if repo_raw_base:
        _augment_delivery_section(
            psdata_path,
            psdata_path.parent,
            repo_root or Path.cwd(),
            repo_raw_base,
        )

    # Ord-antall per kapittel (Geonorge-metadata + datamodell) inn i psdata, så editoren
    # viser hvilke kapitler som allerede er fylt fra eksisterende info.
    _write_chapter_autofill(psdata_path, psdata_path.parent)

    # Kontaktperson for spesifikasjonen: manuell overstyring fra web-editoren, ellers
    # første kontakt fra Geonorge-metadata.
    _write_specification_contact(psdata_path)

    # Opprettet/endret dato: manuell overstyring fra web-editoren («Om spesifikasjonen»)
    # vinner over de automatiske datoene fra git-historikken.
    date_overrides = load_date_overrides(psdata_path.parent / DATE_OVERRIDES_FILENAME)
    created = date_overrides.get("created") or created
    updated = date_overrides.get("updated") or updated

    psdata = json.loads(psdata_path.read_text(encoding="utf-8"))

    includes: list[IncludeResource] = [
        IncludeResource("incl_psdata_json", _format_json_block(psdata)),
    ]

    table_content = _read_text(feature_catalogue_markdown) if feature_catalogue_markdown else ""
    if table_content:
        includes.append(
            IncludeResource("incl_featuretypes_table", table_content),
        )

    diagram_content = _build_diagram_content(
        feature_catalogue_png,
        feature_catalogue_uml,
        output_path,
    )
    if diagram_content:
        includes.append(IncludeResource("incl_featuretypes_uml", diagram_content))

    xmi_table_content = (
        _read_text(xmi_feature_catalogue_markdown) if xmi_feature_catalogue_markdown else ""
    )
    if xmi_table_content:
        includes.append(
            IncludeResource("incl_featuretypes_xmi_table", xmi_table_content),
        )

    xmi_diagram_content = _build_diagram_content(
        xmi_feature_catalogue_png,
        xmi_feature_catalogue_uml,
        output_path,
    )
    if xmi_diagram_content:
        includes.append(IncludeResource("incl_featuretypes_xmi_uml", xmi_diagram_content))

    skip_files = [output_path]
    if feature_catalogue_markdown:
        skip_files.append(feature_catalogue_markdown)
    neighbor_includes = _collect_neighbor_includes(
        psdata_path.parent,
        skip_paths=skip_files,
    )
    existing_placeholders = {resource.placeholder for resource in includes}
    for resource in neighbor_includes:
        if resource.placeholder in existing_placeholders:
            continue
        includes.append(resource)

    rendered = render_template(
        template_path,
        psdata_path,
        includes=includes,
        updated=updated,
        created=created,
    )

    if strip_empty_headings:
        rendered = _strip_empty_headings(rendered)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(rendered, encoding="utf-8")
    return output_path


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Assemble a product specification Markdown document from prepared artefacts.",
    )
    parser.add_argument(
        "psdata",
        type=Path,
        help="Path to the psdata JSON file produced by the preparation step.",
    )
    parser.add_argument(
        "-o",
        "--output",
        required=True,
        type=Path,
        help="Output path for the rendered product specification Markdown file.",
    )
    parser.add_argument(
        "-t",
        "--template",
        type=Path,
        help="Optional override for the Handlebars-style template.",
    )
    parser.add_argument(
        "--feature-catalogue-markdown",
        type=Path,
        help="Path to the feature catalogue Markdown table.",
    )
    parser.add_argument(
        "--feature-catalogue-uml",
        type=Path,
        help="Path to the feature catalogue PlantUML source (optional, not embedded).",
    )
    parser.add_argument(
        "--feature-catalogue-png",
        type=Path,
        help="Optional path to the rendered PlantUML PNG diagram.",
    )
    parser.add_argument(
        "--xmi-feature-catalogue-markdown",
        type=Path,
        help="Optional path to the XMI feature catalogue Markdown table.",
    )
    parser.add_argument(
        "--xmi-feature-catalogue-uml",
        type=Path,
        help="Optional path to the XMI feature catalogue PlantUML source.",
    )
    parser.add_argument(
        "--xmi-feature-catalogue-png",
        type=Path,
        help="Optional path to the rendered XMI PlantUML PNG diagram.",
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
        "--keep-empty-headings",
        action="store_true",
        help="Preserve headings even if their sections are empty after templating.",
    )
    parser.add_argument(
        "--repo-raw-base",
        help=(
            "Raw base URL of the repo (e.g. https://raw.githubusercontent.com/{owner}/"
            "{repo}/{ref}). When set, generated output files (GeoPackage/schema) are added "
            "to the delivery section as links."
        ),
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        help="Repository root used to compute file paths for --repo-raw-base (default: cwd).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    template_path = args.template or _default_template_path()
    if not template_path.exists():
        print(f"Template '{template_path}' not found.", file=sys.stderr)
        return 1

    try:
        output = assemble_product_specification(
            args.psdata,
            template_path=template_path,
            output_path=args.output,
            feature_catalogue_markdown=args.feature_catalogue_markdown,
            feature_catalogue_uml=args.feature_catalogue_uml,
            feature_catalogue_png=args.feature_catalogue_png,
            xmi_feature_catalogue_markdown=args.xmi_feature_catalogue_markdown,
            xmi_feature_catalogue_uml=args.xmi_feature_catalogue_uml,
            xmi_feature_catalogue_png=args.xmi_feature_catalogue_png,
            updated=args.updated,
            created=args.created,
            strip_empty_headings=not args.keep_empty_headings,
            repo_raw_base=args.repo_raw_base,
            repo_root=args.repo_root,
        )
    except Exception as error:  # pragma: no cover - defensive logging
        print(f"Failed to assemble product specification: {error}", file=sys.stderr)
        return 1

    print(f"Assembled product specification: {output}")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entrypoint
    raise SystemExit(main())
