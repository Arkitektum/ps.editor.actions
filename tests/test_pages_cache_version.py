"""Lokale lenker og bilder på den publiserte nettsiden får byggets versjon."""

import importlib.util
import sys
import zipfile
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build_github_pages.py"
_spec = importlib.util.spec_from_file_location("build_github_pages", _SCRIPT)
pages = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = pages
_spec.loader.exec_module(pages)


def test_versioned_url_only_touches_local_urls():
    assert pages._versioned_url("diagram.png", "7-1") == "diagram.png?v=7-1"
    assert pages._versioned_url("../", "7-1") == "../?v=7-1"
    assert pages._versioned_url("objektkatalog.html#bygg", "7") == "objektkatalog.html?v=7#bygg"
    assert pages._versioned_url("a.png?x=1", "7") == "a.png?x=1&amp;v=7"
    for url in ("#innhold", "https://cdn.example/x.css", "//cdn.example/x", "data:image/png;base64,AA", "mailto:a@example.test"):
        assert pages._versioned_url(url, "7") == url


def test_build_site_versions_local_links_but_not_zip(tmp_path):
    source = tmp_path / "src"
    spec = source / "plan"
    (spec / "katalog").mkdir(parents=True)
    (spec / "diagram.png").write_bytes(b"png")
    (spec / "index.md").write_text(
        "---\ntitle: Plan\n---\n# Plan\n\n![Diagram](diagram.png)\n\n[Katalog](katalog/objektkatalog.html)\n",
        encoding="utf-8",
    )
    (spec / "katalog" / "objektkatalog.md").write_text("# Katalog\n", encoding="utf-8")

    site = tmp_path / "site"
    pages.build_site(source, site, version="42-1")

    page = (site / "plan" / "index.html").read_text(encoding="utf-8")
    assert 'src="diagram.png?v=42-1"' in page
    assert 'href="katalog/objektkatalog.html?v=42-1"' in page
    assert 'href="plan.zip?v=42-1"' in page
    assert 'href="#innhold"' in page
    assert "designsystemet-css@1.6.0/dist/src/index.css\"" in page

    index = (site / "index.html").read_text(encoding="utf-8")
    assert 'href="plan/?v=42-1"' in index

    katalog = (site / "plan" / "katalog" / "objektkatalog.html").read_text(encoding="utf-8")
    assert "../plan.zip?v=42-1" in katalog

    with zipfile.ZipFile(site / "plan" / "plan.zip") as zf:
        assert "?v=" not in zf.read("index.html").decode("utf-8")
