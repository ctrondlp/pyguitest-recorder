"""Whether a configured key name is one a recording can ever see.

A stop key that no keyboard sends is a recording nobody can end from the
application being recorded, and it used to be found out that way: `Esc` for
`Escape` was accepted, and then never matched anything.
"""

from __future__ import annotations

import ctypes
import difflib
import sys

from .base import CaptureUnavailable

__all__ = ["key_name_problem"]

_COMMON = {
    "esc": "Escape",
    "enter": "Return",
    "del": "Delete",
    "ins": "Insert",
    "pgup": "Prior",
    "pgdn": "Next",
    "pageup": "Prior",
    "pagedown": "Next",
    "printscreen": "Print",
    "capslock": "Caps_Lock",
    "numlock": "Num_Lock",
    "scrolllock": "Scroll_Lock",
}
"""What people call these keys, where X11 calls them something else."""


def _table_names() -> set[str]:
    """Every name this recorder's own Windows and macOS tables can emit."""
    from .macos import _KEYCODES  # noqa: PLC0415
    from .win32 import _build_keysym_table, _key_vocabulary  # noqa: PLC0415

    vk, _ = _key_vocabulary()
    return {*_KEYCODES.values(), *_build_keysym_table(vk).values(), "KP_Enter"}


def _is_keysym(name: str) -> bool | None:
    """Whether libxkbcommon knows `name`; None where there is no library."""
    try:
        lookup = ctypes.CDLL("libxkbcommon.so.0").xkb_keysym_from_name
    except (OSError, AttributeError):
        return None
    lookup.restype = ctypes.c_uint32
    lookup.argtypes = [ctypes.c_char_p, ctypes.c_int]
    return bool(lookup(name.encode("utf-8"), 0))


def key_name_problem(name: str, backend: str = "auto") -> str | None:
    """Why `name` is not a key name, with the likely one, or None if it is.

    `backend` is the configured one. `xrecord` chosen by name reads an X
    server on any host, so what it can see is X11's vocabulary even where the
    platform's own backend would never send the key.
    """
    if len(name) == 1:
        return None
    try:
        names = _table_names()
    except CaptureUnavailable:
        # No pyguitest to take the names from. That is for `--doctor` to say,
        # and it cannot if the settings are refused first.
        return None
    if name in names:
        return None
    reads_x11 = backend == "xrecord" or sys.platform not in ("win32", "darwin")
    if reads_x11 and _is_keysym(name) is not False:
        # Known to X11, or there is nothing here to ask: no reason to refuse.
        return None
    folded = {known.lower(): known for known in names} | _COMMON
    close = difflib.get_close_matches(name.lower(), folded, n=1)
    hint = f"; did you mean {folded[close[0]]!r}?" if close else ""
    return f"{name!r} is not a key name{hint}"
