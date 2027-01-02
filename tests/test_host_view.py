"""`--as-platform` has to take effect, or its gate check passes vacuously."""

import sys
from unittest import mock

import pytest

from _host_view import HostView
from pyguitest_recorder import platforms, recorder
from pyguitest_recorder.backends import _keynames
from pyguitest_recorder.config import settings


@pytest.mark.parametrize("module", [_keynames, platforms, recorder, settings])
def test_the_package_sees_the_platform_the_run_asked_for(module, pytestconfig):
    asked = pytestconfig.getoption("--as-platform")
    assert module.sys.platform == (asked or sys.platform)


def test_a_patch_through_the_view_is_undone_and_never_reaches_the_host():
    host = sys.platform
    view = HostView("pinned")
    with mock.patch.object(view, "platform", "patched"):
        assert view.platform == "patched"
        assert sys.platform == host
    assert view.platform == "pinned"
    assert sys.platform == host


def test_a_test_that_patches_the_real_platform_wins(monkeypatch):
    view = HostView("pinned")
    monkeypatch.setattr(sys, "platform", "patched")
    assert view.platform == "patched"
    assert view.version_info is sys.version_info
