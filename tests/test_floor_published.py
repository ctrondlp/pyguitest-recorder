"""The gate's answer to "can every CI runner install the floor yet?"."""

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).parents[1] / "scripts" / "check-floor-published.py"
_NOW = datetime(2027, 1, 2, 4, 16, 32, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def check():
    spec = importlib.util.spec_from_file_location("check_floor_published", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wheel(version, age, **more):
    uploaded = (_NOW - timedelta(seconds=age)).isoformat().replace("+00:00", "Z")
    name = f"pyguitest-{version}-py3-none-any.whl"
    return {"filename": name, "upload-time": uploaded, **more}


@pytest.mark.parametrize(
    ("files", "said"),
    [
        ([], "not on PyPI"),
        ([_wheel("0.40.0", 9000)], "not on PyPI"),
        ([_wheel("0.41.01", 9000)], "not on PyPI"),
        ([_wheel("0.41.0", 9000, yanked=True)], "not on PyPI"),
        ([_wheel("0.41.0", 22)], "push in 578 seconds"),
    ],
)
def test_a_floor_some_runner_cannot_install_is_refused(check, files, said):
    assert said in check.problem("0.41.0", files, _NOW)


def test_a_floor_older_than_the_index_cache_is_accepted(check):
    assert check.problem("0.41.0", [_wheel("0.41.0", 601)], _NOW) is None
