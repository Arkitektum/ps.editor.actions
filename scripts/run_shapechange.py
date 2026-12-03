"""Prepare ShapeChange input and evaluate its output.

ShapeChange itself is a 112 MB Java distribution, so it is executed by the
calling workflow -- the same split this repository already uses for PlantUML.
This script owns the two lightweight Python halves:

``--mode generate``
    Turn a feature catalogue (JSON, or an XMI file read through
    ``xmi.feature_catalog``) into a ShapeChange SCXML model plus a matching
    configuration document.

``--mode check``
    Read the XML log ShapeChange wrote and fail the job when it contains
    errors. ShapeChange only exits non-zero on a fatal abort, so the log is the
    authoritative result.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


from shapechange.config import (  # noqa: E402
    JSON_SCHEMA_TARGET_CLASS,
    XML_SCHEMA_TARGET_CLASS,
    write_config,
)
from shapechange.ldproxy_provider import (  # noqa: E402
    apply_geopackage_provider,
    discover_gpkg_name,
)
from shapechange.log_report import (  # noqa: E402
    format_github_annotations,
    read_log_report,
)
from shapechange.scxml import write_scxml  # noqa: E402
from shapechange.sosi import (  # noqa: E402
    SOSI_JSON_ENCODING_RULE,
    SOSI_TAGGED_VALUES,
    SOSI_XSD_ENCODING_RULE,
)
from xmi.feature_catalog import (  # noqa: E402
    load_defined_class_names,
    load_feature_types_from_xmi,
)

MODEL_FILENAME = "model.scxml"
CONFIG_FILENAME = "shapechange-config.xml"
LOG_FILENAME = "log.xml"
XSD_DIRNAME = "xsd"
JSON_DIRNAME = "jsonschema"
LDPROXY_DIRNAME = "ldproxy"


def _paths_for(output_dir: Path) -> dict[str, Path]:
    return {
        "output_directory": output_dir,
        "scxml_model": output_dir / MODEL_FILENAME,
        "shapechange_config": output_dir / CONFIG_FILENAME,
        "shapechange_log": output_dir / LOG_FILENAME,
        "xsd_directory": output_dir / XSD_DIRNAME,
        "json_schema_directory": output_dir / JSON_DIRNAME,
        "ldproxy_directory": output_dir / LDPROXY_DIRNAME,
    }


def _print_paths(paths: dict[str, Path]) -> None:
    for key in (
        "output_directory",
        "scxml_model",
        "shapechange_config",
        "shapechange_log",
        "xsd_directory",
        "json_schema_directory",
        "ldproxy_directory",
    ):
        print(f"[paths] {key}={paths[key]}")


def _read_feature_catalogue(path: Path) -> Any:
    if not path.exists():
        raise FileNotFoundError(f"Feature catalogue '{path}' does not exist.")
    # Feature catalogues written on Windows may not be UTF-8, so fall back the
    # same way the XMI loader does rather than failing the whole run.
    raw = path.read_bytes()
    for encoding in ("utf-8", "cp1252", "latin-1"):
        try:
            return json.loads(raw.decode(encoding))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    raise ValueError(f"Feature catalogue '{path}' is not readable JSON.")


def _feature_types_from_data(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        raise ValueError("The feature catalogue must be a JSON list of feature types.")
    # The web editor stores datatype/codelist definitions as entries with "kind"; the
    # attributes using them carry a copy of their content, so skip the definitions.
    return [
        entry
        for entry in data
        if isinstance(entry, dict) and entry.get("kind") not in ("datatype", "codelist")
    ]


def _load_feature_types(args: argparse.Namespace) -> list[dict[str, Any]]:
    if args.feature_catalogue:
        data = _read_feature_catalogue(Path(args.feature_catalogue))
    elif args.xmi_model:
        data = load_feature_types_from_xmi(
            args.xmi_model,
            username=args.xmi_username or "sosi",
            password=args.xmi_password or "sosi",
        )
    else:
        raise ValueError(
            "Provide either --feature-catalogue or --xmi-model to build a model."
        )

    return _feature_types_from_data(data)


def _derive_schema_name(args: argparse.Namespace) -> str:
    if args.schema_name and args.schema_name.strip():
        return args.schema_name.strip()
    source = args.feature_catalogue or args.xmi_model or ""
    stem = Path(str(source)).stem.strip()
    return stem or "Applikasjonsskjema"


def _parse_referenced_schemas(value: str | None) -> list[dict[str, Any]]:
    """Read the referenced-schemas declaration (inline YAML/JSON or a file path)."""
    if not value or not value.strip():
        return []

    path = Path(value)
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else yaml.safe_load(value)
    if isinstance(data, Mapping) and "referenced-schemas" in data:
        data = data["referenced-schemas"]
    if isinstance(data, (str, bytes)) or not isinstance(data, Sequence):
        raise ValueError(
            "referenced-schemas must be a list of mappings, or a mapping containing one."
        )

    schemas: list[dict[str, Any]] = []
    for entry in data:
        if not isinstance(entry, Mapping):
            continue
        name = str(entry.get("name") or "").strip()
        namespace = str(entry.get("target-namespace") or "").strip()
        if not name or not namespace:
            raise ValueError(
                "Each referenced schema needs both 'name' and 'target-namespace'."
            )
        stem = "".join(char for char in name if char.isalnum()) or "Skjema"
        xsd_document = str(entry.get("xsd-document") or "").strip() or f"{stem}.xsd"
        schemas.append(
            {
                "name": name,
                "targetNamespace": namespace,
                "xmlnsPrefix": str(entry.get("xmlns-prefix") or "").strip() or stem.lower()[:6],
                "version": str(entry.get("version") or "").strip() or "1.0",
                "xsdDocument": xsd_document,
                # Where the schema is published. Without it the <import> is
                # written without a schemaLocation.
                "location": str(entry.get("location") or "").strip() or xsd_document,
                "xmiModel": str(entry.get("xmi-model") or "").strip(),
                "types": set(),
            }
        )
    return schemas


def _resolve_referenced_types(
    schemas: Sequence[dict[str, Any]], args: argparse.Namespace
) -> None:
    """Fill in which type names each referenced schema owns.

    The names come from the referenced model file itself. An EA stub records only
    a name, so there is no way to derive this from the referencing model alone.
    """
    for schema in schemas:
        source = schema.get("xmiModel")
        if not source:
            raise ValueError(
                f"Referenced schema '{schema['name']}' needs 'xmi-model' so its "
                "type names can be read."
            )
        schema["types"] = load_defined_class_names(
            source,
            username=args.xmi_username or "sosi",
            password=args.xmi_password or "sosi",
        )


def _parse_targets(value: str) -> list[str]:
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def _generate(args: argparse.Namespace) -> int:
    output_dir = Path(args.output_dir).resolve()
    paths = _paths_for(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    feature_types = _load_feature_types(args)
    if not feature_types:
        print(
            "No feature types found in the input; ShapeChange would produce an "
            "empty schema.",
            file=sys.stderr,
        )
        return 1

    schema_name = _derive_schema_name(args)
    referenced = _parse_referenced_schemas(args.referenced_schemas)
    if referenced:
        _resolve_referenced_types(referenced, args)
    targets = _parse_targets(args.targets)

    write_scxml(
        feature_types,
        paths["scxml_model"],
        schema_name=schema_name,
        target_namespace=args.target_namespace,
        xmlns_prefix=args.xmlns_prefix,
        schema_version=args.schema_version,
        xsd_document=args.xsd_document,
        json_document=args.json_document,
        as_dictionary=args.codelist_as_dictionary,
        referenced_schemas=referenced,
    )

    write_config(
        paths["shapechange_config"],
        model_path=paths["scxml_model"],
        log_path=paths["shapechange_log"],
        xsd_directory=paths["xsd_directory"],
        json_directory=paths["json_schema_directory"],
        ldproxy_directory=paths["ldproxy_directory"],
        app_schema_name=schema_name,
        targets=targets,
        xsd_encoding_rule=args.xsd_encoding_rule,
        json_schema_version=args.json_schema_version,
        json_base_uri=args.json_base_uri or "",
        json_encoding_rule=args.json_encoding_rule,
        entity_type_name=args.entity_type_name,
        xml_schema_target_class=args.xml_schema_target_class,
        json_schema_target_class=args.json_schema_target_class,
        bundled_includes=args.bundled_includes,
        represent_tagged_values=_parse_targets(args.represent_tagged_values),
        referenced_schemas=referenced,
    )

    print(f"Application schema: {schema_name}")
    for schema in referenced:
        print(
            f"Referenced schema: {schema['name']} <{schema['targetNamespace']}> "
            f"({len(schema['types'])} typer definert)"
        )
    print(f"XSD encoding rule: {args.xsd_encoding_rule}")
    print(f"JSON encoding rule: {args.json_encoding_rule}")
    print(f"Target namespace: {args.target_namespace}")
    print(f"Feature types: {len(feature_types)}")
    print(f"Targets: {', '.join(targets)}")
    print(f"Wrote ShapeChange model: {paths['scxml_model']}")
    print(f"Wrote ShapeChange configuration: {paths['shapechange_config']}")
    _print_paths(paths)
    return 0


def _write_github_output(values: dict[str, str]) -> None:
    """Append step outputs so the calling workflow can gate on the verdict."""
    target = os.environ.get("GITHUB_OUTPUT")
    if not target:
        return
    with open(target, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")


def _write_job_summary(report: LogReport) -> None:
    """Render errors and warnings into the run's Summary page.

    Inline ``::error::``/``::warning::`` annotations scroll away with the log;
    the job summary keeps the full ShapeChange verdict -- both errors and
    warnings -- on one persistent page.
    """
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if not target:
        return

    lines: list[str] = ["## ShapeChange", ""]
    lines.append(
        f"**{len(report.errors)} feil, {len(report.warnings)} advarsler.**"
    )
    lines.append("")

    if report.results:
        lines.append("### Produserte skjemaer")
        for result in report.results:
            label = result.label or result.href
            lines.append(f"- `{result.target}` {label}")
        lines.append("")

    if report.errors:
        lines.append("### Feil")
        for error in report.errors:
            lines.append(f"- {error.format()}")
        lines.append("")

    if report.warnings:
        lines.append("### Advarsler")
        for warning in report.warnings:
            lines.append(f"- {warning.format()}")
        lines.append("")

    with open(target, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _check(args: argparse.Namespace) -> int:
    output_dir = Path(args.output_dir).resolve()
    paths = _paths_for(output_dir)
    report = read_log_report(paths["shapechange_log"])

    for line in format_github_annotations(report):
        print(line)

    for result in report.results:
        label = result.label or result.href
        print(f"ShapeChange produced [{result.target}] {label}")

    print(
        f"ShapeChange finished with {len(report.errors)} error(s) and "
        f"{len(report.warnings)} warning(s)."
    )
    _print_paths(paths)

    _write_job_summary(report)
    _write_github_output(
        {
            "error-count": str(len(report.errors)),
            "warning-count": str(len(report.warnings)),
            "has-errors": "true" if report.errors else "false",
        }
    )

    if not report.ok:
        print("ShapeChange reported errors; see the log for details.", file=sys.stderr)
        if str(args.fail_on_error).lower() != "false":
            return 1
        # fail-on-error disabled: surface the errors but let the workflow keep
        # going so the schemas ShapeChange did produce are still committed.
        print(
            "Continuing despite ShapeChange errors (fail-on-error is disabled).",
            file=sys.stderr,
        )
    return 0


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Generate a ShapeChange SCXML model and configuration, or evaluate a "
            "ShapeChange run's log."
        ),
    )
    parser.add_argument(
        "--mode",
        choices=("generate", "check", "ldproxy-provider"),
        default="generate",
        help=(
            "'generate' writes the model and configuration; 'check' evaluates the log; "
            "'ldproxy-provider' rewrites the generated ldproxy provider's connectionInfo "
            "for the chosen dialect (post-JAR)."
        ),
    )
    parser.add_argument(
        "--ldproxy-provider",
        choices=("postgis", "geopackage"),
        default="postgis",
        help=(
            "In 'ldproxy-provider' mode: 'postgis' keeps the ShapeChange PGIS provider; "
            "'geopackage' rewrites connectionInfo to the GPKG dialect pointing at the "
            "generated GeoPackage."
        ),
    )
    parser.add_argument(
        "--gpkg-name",
        help="Filename of the GeoPackage to reference from a geopackage ldproxy provider.",
    )
    parser.add_argument(
        "--output-dir",
        default="shapechange",
        help="Directory holding the model, configuration, log and generated schemas.",
    )
    parser.add_argument(
        "--fail-on-error",
        default="true",
        choices=("true", "false"),
        help=(
            "In 'check' mode, exit non-zero when ShapeChange reported errors "
            "(default). Set 'false' to surface errors/warnings but let the "
            "workflow keep the schemas ShapeChange produced."
        ),
    )
    parser.add_argument(
        "--feature-catalogue",
        help="Path to a feature catalogue JSON file (as produced by the prepare action).",
    )
    parser.add_argument(
        "--xmi-model",
        help=(
            "Path or URL to a SOSI UML XMI feature catalogue. It is read by this "
            "repository's XMI loader; ShapeChange cannot read XMI 1.1 itself."
        ),
    )
    parser.add_argument("--xmi-username", help="Username used when downloading the XMI file.")
    parser.add_argument("--xmi-password", help="Password used when downloading the XMI file.")
    parser.add_argument(
        "--target-namespace",
        default="",
        help="Target namespace of the application schema. Required in 'generate' mode.",
    )
    parser.add_argument(
        "--xmlns-prefix",
        default="app",
        help="Namespace prefix (the 'xmlns' tagged value) of the application schema.",
    )
    parser.add_argument("--schema-version", default="1.0", help="Application schema version.")
    parser.add_argument(
        "--schema-name",
        help="Name of the application schema package. Defaults to the input file stem.",
    )
    parser.add_argument(
        "--xsd-document",
        help="File name of the generated XML Schema document. Defaults to <SchemaName>.xsd.",
    )
    parser.add_argument(
        "--json-document",
        help="File name of the generated JSON Schema document. Defaults to <SchemaName>.json.",
    )
    parser.add_argument(
        "--targets",
        default="xsd,json",
        help="Comma-separated list of ShapeChange targets to enable: xsd, json, ldproxy.",
    )
    parser.add_argument(
        "--xsd-encoding-rule",
        default=SOSI_XSD_ENCODING_RULE,
        help=(
            "ShapeChange XML Schema encoding rule. 'sosi' (default) is Kartverket's "
            "SOSI profile, defined in the generated configuration. Built-in "
            "alternatives include iso19136_2007, gml33 and iso19139_2007."
        ),
    )
    parser.add_argument(
        "--json-schema-version",
        default="2019-09",
        choices=("2020-12", "2019-09", "draft-07", "OpenApi30"),
        help="JSON Schema version produced by the JSON Schema target.",
    )
    parser.add_argument(
        "--json-base-uri",
        help="Base URI used when constructing '$id' values in the JSON Schema output.",
    )
    parser.add_argument(
        "--json-encoding-rule",
        default=SOSI_JSON_ENCODING_RULE,
        help=(
            "ShapeChange JSON Schema encoding rule. 'sosiJson' (default) is defined "
            "in the generated configuration and omits rule-json-cls-name-as-anchor, "
            "which produces $anchor values that are invalid for non-ASCII class "
            "names. Built-in alternatives are defaultGeoJson and defaultPlainJson."
        ),
    )
    parser.add_argument(
        "--referenced-schemas",
        help=(
            "YAML/JSON list (or a path to one) of application schemas this model "
            "references but does not define. Each entry needs 'name', "
            "'target-namespace' and 'xmi-model'; 'xmlns-prefix', 'version', "
            "'xsd-document' and 'location' are optional. ShapeChange then derives "
            "an <import> for each instead of copying the borrowed types into this "
            "schema."
        ),
    )
    parser.add_argument(
        "--represent-tagged-values",
        default=",".join(SOSI_TAGGED_VALUES),
        help=(
            "Comma-separated tagged values to emit as sc:taggedValue appinfo in the "
            "XSD. Requires an encoding rule with rule-xsd-all-tagged-values."
        ),
    )
    parser.add_argument(
        "--codelist-as-dictionary",
        default="model",
        choices=("model", "true", "false"),
        help=(
            "Controls the 'asDictionary' tagged value on code lists, which decides "
            "whether ShapeChange encodes them as gml:CodeType ('true') or as a union "
            "of an enumeration and an 'other:' pattern ('false' -- the form used by "
            "the published Geonorge schemas). 'model' (default) keeps whatever the "
            "source model says."
        ),
    )
    parser.add_argument(
        "--entity-type-name",
        default="@type",
        help="Name of the entity type member in the JSON Schema output.",
    )
    parser.add_argument(
        "--xml-schema-target-class",
        default=XML_SCHEMA_TARGET_CLASS,
        help="Java class of the XML Schema target (changed in ShapeChange 4.0.0).",
    )
    parser.add_argument(
        "--json-schema-target-class",
        default=JSON_SCHEMA_TARGET_CLASS,
        help="Java class of the JSON Schema target (changed in ShapeChange 4.0.0).",
    )
    parser.add_argument(
        "--bundled-includes",
        action="store_true",
        help=(
            "Reference the standard rules and map entries bundled with the "
            "ShapeChange distribution instead of the copies on shapechange.net. "
            "Requires running the jar from the distribution root."
        ),
    )
    return parser.parse_args(argv)


def _ldproxy_provider(args: argparse.Namespace) -> int:
    """Rewrite the generated ldproxy provider for the selected dialect (post-JAR)."""
    if args.ldproxy_provider != "geopackage":
        return 0  # postgis: keep ShapeChange's PGIS provider as-is

    ldproxy_dir = Path(args.output_dir).resolve() / LDPROXY_DIRNAME
    if not ldproxy_dir.is_dir():
        print(
            f"No ldproxy output at {ldproxy_dir}; nothing to rewrite.", file=sys.stderr
        )
        return 0

    gpkg_name = (args.gpkg_name or "").strip() or (
        discover_gpkg_name(ldproxy_dir) or ""
    )
    if not gpkg_name:
        print(
            "Could not determine the GeoPackage filename for the ldproxy provider; "
            "pass --gpkg-name (no single .gpkg found next to the ldproxy output).",
            file=sys.stderr,
        )
        return 1

    changed = apply_geopackage_provider(ldproxy_dir, gpkg_name)
    if not changed:
        print(f"No ldproxy provider found under {ldproxy_dir}.", file=sys.stderr)
        return 0
    for provider in changed:
        print(f"Rewrote ldproxy provider to GPKG dialect ({gpkg_name}): {provider}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)

    if args.mode == "check":
        return _check(args)

    if args.mode == "ldproxy-provider":
        return _ldproxy_provider(args)

    if not args.target_namespace or not args.target_namespace.strip():
        print(
            "--target-namespace is required: no feature catalogue source carries one, "
            "and ShapeChange selects application schemas by that tagged value.",
            file=sys.stderr,
        )
        return 1

    try:
        return _generate(args)
    except Exception as error:  # pragma: no cover - defensive logging
        print(f"Failed to prepare ShapeChange input: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover - CLI entrypoint
    raise SystemExit(main())
