"""Run the suite with this package believing it is on another platform.

`pytest --as-platform win32` is for the test that holds only on the host its
author has: an X11-only stop key was asserted to be accepted everywhere, passed
every local check, and failed on the Windows and macOS runners.

Only the package's own view of `sys.platform` changes. The standard library,
pytest and the tests' `skipif` marks still see the real host, because changing
it for them breaks `pathlib` and `subprocess` rather than testing anything
here. So this finds a wrong assumption about a platform branch; it cannot find
one about a real Windows or macOS API, which stays the CI runners' job.
"""

import importlib
import pkgutil
import sys

_HOST = sys.platform


class HostView:
    """The `sys` module, with `platform` pinned until a test patches it."""

    def __init__(self, platform):
        # In the instance's own dict, so `mock.patch` and `monkeypatch` put it
        # back by assignment instead of deleting the real `sys.platform`.
        self.__dict__["platform"] = platform

    def __getattribute__(self, name):
        # A test that patched the real `sys.platform` has chosen for itself.
        if name == "platform" and sys.platform != _HOST:
            return sys.platform
        return object.__getattribute__(self, name)

    def __getattr__(self, name):
        return getattr(sys, name)

    def __setattr__(self, name, value):
        if name == "platform":
            self.__dict__[name] = value
        else:
            setattr(sys, name, value)

    def __delattr__(self, name):
        delattr(sys, name)


def pin(platform):
    """Give every module of the package that holds `sys` one shared view."""
    import pyguitest_recorder

    view = HostView(platform)
    prefix = f"{pyguitest_recorder.__name__}."
    for found in pkgutil.walk_packages(pyguitest_recorder.__path__, prefix):
        if found.name.endswith(".__main__"):
            continue
        module = importlib.import_module(found.name)
        if getattr(module, "sys", None) is sys:
            module.sys = view
