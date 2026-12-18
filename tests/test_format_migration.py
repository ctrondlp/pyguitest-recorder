"""A saved session from each released format version still loads and renders.

`FORMAT_VERSION` plus the event model's per-field defaults make
`--regenerate` the supported migration path for a recording made by an older
recorder, and that path has been checked by hand per change rather than by
anything kept. By hand stops working the moment a version is behind: a
genuine format-1 file can only be written by code that still writes
format 1, so the fixture has to be captured *before* the writer moves on,
not reconstructed afterwards from what the schema is believed to have been.

There is one released version today, so there is one fixture. That is the
point at which this file is cheap to write and the fixture is still
trustworthy; when `FORMAT_VERSION` becomes 2, add `session-format-2.json`
beside it and this parameterisation picks it up with no further edits.

What each fixture is held to is the whole round trip a user gets from
`--regenerate`: it loads, it renders to Python, and what comes out passes
the generator's own validator. Not a byte comparison against stored output
-- the generator is allowed to improve, and pinning its text here would make
every readability change look like a migration failure.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pyguitest_recorder.generator import generate, validate
from pyguitest_recorder.model import Recording
from pyguitest_recorder.model.recording import FORMAT_VERSION

FIXTURES = Path(__file__).parent / "fixtures"


def _fixtures() -> list[Path]:
    return sorted(FIXTURES.glob("session-format-*.json"))


def test_a_fixture_exists_for_every_released_format_version() -> None:
    """A version with no fixture is a migration path nothing can check."""
    have = {int(path.stem.rsplit("-", 1)[1]) for path in _fixtures()}
    missing = set(range(1, FORMAT_VERSION + 1)) - have
    assert not missing, (
        f"no saved session for format version(s) {sorted(missing)}; capture one "
        f"with the code that still writes that version -- see this module's "
        f"docstring for why it cannot be written later"
    )


@pytest.mark.parametrize("path", _fixtures(), ids=lambda p: p.stem)
def test_an_older_session_still_loads_and_renders(path: Path) -> None:
    recording = Recording.load(path)
    assert recording.events, f"{path.name} carried no events"
    source = generate(recording)
    assert "import pyguitest" in source
    assert validate(source) == []


@pytest.mark.parametrize("path", _fixtures(), ids=lambda p: p.stem)
def test_the_fixture_declares_the_version_its_name_claims(path: Path) -> None:
    """Guards the fixture itself: a mislabelled file would test nothing."""
    declared = json.loads(path.read_text(encoding="utf-8"))["format"]
    assert declared == int(path.stem.rsplit("-", 1)[1])
