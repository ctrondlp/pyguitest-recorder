#!/usr/bin/env python3
"""Refuse a pyguitest floor that PyPI is not yet serving to everyone.

Every CI job installs this package, so a floor raised ahead of its release
fails them all at the install step. Being able to see the release from here is
not enough: PyPI lets its index be cached for ten minutes, and a CI run started
22 seconds after an upload had jobs that found it and jobs that did not. So the
release has to be older than that cache.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

INDEX = "https://pypi.org/simple/pyguitest/"
CACHE_SECONDS = 600
"""`max-age` in the `Cache-Control` PyPI sends with its index pages."""


def problem(floor: str, files: list[dict[str, str]], now: datetime) -> str | None:
    """Why `floor` cannot be relied on yet, or None if it can."""
    names = (f"pyguitest-{floor}-", f"pyguitest-{floor}.tar.gz")
    uploads = [
        datetime.fromisoformat(entry["upload-time"].replace("Z", "+00:00"))
        for entry in files
        if entry["filename"].startswith(names) and not entry.get("yanked")
    ]
    if not uploads:
        return f"pyguitest {floor} is not on PyPI; release it before pushing this"
    left = CACHE_SECONDS - (now - min(uploads)).total_seconds()
    if left > 0:
        return (
            f"pyguitest {floor} is on PyPI, but cached indexes may still lack it; "
            f"push in {left:.0f} seconds"
        )
    return None


def main() -> int:
    """Print the verdict on the floor in pyproject.toml; 0 if it is usable."""
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    found = re.search(
        r'^\s*"pyguitest>=([0-9.]+)"', pyproject.read_text("utf-8"), re.MULTILINE
    )
    if found is None:
        print("could not read the pyguitest floor from pyproject.toml")
        return 1
    request = urllib.request.Request(
        INDEX, headers={"Accept": "application/vnd.pypi.simple.v1+json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            files = json.load(answer)["files"]
    except OSError as error:
        print(f"could not ask PyPI about pyguitest {found[1]}: {error}")
        return 1
    said = problem(found[1], files, datetime.now(timezone.utc))
    print(said or f"pyguitest {found[1]} is on PyPI and past its index cache")
    return 1 if said else 0


if __name__ == "__main__":
    sys.exit(main())
