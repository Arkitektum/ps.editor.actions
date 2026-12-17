"""Read one scope's data model and write only its feature catalogue JSON.

The full generation (``generate_product_spec.py``) also fetches Geonorge metadata and
writes Markdown, UML, GeoPackage and other deliverables. The web editor only needs the
data model to edit its descriptions or take it over as its own model, so this script
reads the scope's source and writes ``<output>/<slug>/<scope>/<scope>_feature_catalogue.json``
— the same file, at the same place, as the full generation.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.generate_product_spec import (  # noqa: E402
    _normalize_slug,
    _parse_feature_type_filter,
    _parse_scopes,
    _scope_slug,
    _write_text_file,
    load_scope_feature_types,
)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scopes", required=True, help="YAML/JSON list of scopes from the config.")
    parser.add_argument("--scope", required=True, help="Slug of the scope (datakilde) to read.")
    parser.add_argument("--slug", required=True, help="Product slug (product_slug in the config).")
    parser.add_argument("--output-dir", type=Path, default=Path("produktspesifikasjon"))
    parser.add_argument("--feature-type-filter", action="append")
    parser.add_argument("--xmi-username")
    parser.add_argument("--xmi-password")
    parser.add_argument("--ogc-username")
    parser.add_argument("--ogc-password")
    parser.add_argument("--geopackage-username")
    parser.add_argument("--geopackage-password")
    return parser.parse_args(argv)


def read_datamodel(
    scopes: list[dict],
    scope: str,
    *,
    slug: str,
    output_dir: Path,
    feature_type_filter: list[str] | None = None,
    **credentials: str | None,
) -> Path:
    """Write the feature catalogue JSON for the scope with slug ``scope``; return its path."""
    product_slug = _normalize_slug(slug) or "produktspesifikasjon"
    spec_dir = output_dir / product_slug
    for index, entry in enumerate(scopes, start=1):
        scope_slug = _scope_slug(entry, index)
        if scope_slug != scope:
            continue
        feature_types, _source = load_scope_feature_types(
            entry,
            index,
            spec_dir=spec_dir,
            feature_type_filter=feature_type_filter,
            product_slug=slug,
            **credentials,
        )
        path = spec_dir / scope_slug / f"{scope_slug}_feature_catalogue.json"
        _write_text_file(path, json.dumps(feature_types, indent=2, ensure_ascii=False))
        return path

    known = ", ".join(_scope_slug(entry, i) for i, entry in enumerate(scopes, start=1))
    raise ValueError(f"Scope '{scope}' is not in the config (scopes: {known or 'none'}).")


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        path = read_datamodel(
            _parse_scopes(args.scopes),
            args.scope,
            slug=args.slug,
            output_dir=args.output_dir,
            feature_type_filter=_parse_feature_type_filter(args.feature_type_filter),
            xmi_username=args.xmi_username,
            xmi_password=args.xmi_password,
            ogc_username=args.ogc_username,
            ogc_password=args.ogc_password,
            geopackage_username=args.geopackage_username,
            geopackage_password=args.geopackage_password,
        )
    except Exception as error:  # pragma: no cover - defensive logging
        print(f"Failed to read the data model: {error}", file=sys.stderr)
        return 1
    print(f"[paths] feature_catalogue_json={path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
