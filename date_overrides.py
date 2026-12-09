"""Manually set dates for the product specification itself.

By default "Opprettet dato" and "Endret dato" under "Om spesifikasjonen" are
derived from the git history (see the Generate workflow in the template). The
web app lets the user override either of them -- e.g. when the specification
existed before it was moved into the repository. The overrides are committed
as a separate file next to psdata (``dates.overrides.json``) because psdata is
regenerated from Geonorge on every run.

Overrides file shape (v1)::

    {
      "version": 1,
      "created": "2019-05-01",
      "updated": "2024-11-15"
    }

Missing, blank or invalid dates mean "use the automatic date".
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date
from pathlib import Path

__all__ = ["DATE_OVERRIDES_FILENAME", "load_date_overrides"]

DATE_OVERRIDES_FILENAME = "dates.overrides.json"

_FIELDS = ("created", "updated")


def _valid_date(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    try:
        return date.fromisoformat(text).isoformat() if len(text) == 10 else None
    except ValueError:
        return None


def load_date_overrides(path: str | Path) -> dict[str, str]:
    """Read ``{"created": …, "updated": …}`` (ISO dates) from an overrides file.

    Returns only valid dates; ``{}`` when the file is missing or unreadable -- a bad
    overrides file must never fail the generation.
    """
    file = Path(path)
    if not file.exists():
        return {}
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, Mapping):
        return {}
    return {key: text for key in _FIELDS if (text := _valid_date(data.get(key)))}
