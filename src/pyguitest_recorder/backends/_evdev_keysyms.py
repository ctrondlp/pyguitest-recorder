"""Translate Linux evdev key codes to the X keysym vocabulary the pipeline uses.

Every other capture backend already speaks X keysym names (`Return`,
`Control_L`, `a`) -- XRecord natively, win32 and macOS by their own tables --
because that is what survives unchanged to `Session.press_key` at replay. The
evdev backend reads kernel key codes instead, so it needs the same translation
its siblings do.

This is a fixed US-layout table, which is the known limitation it shares with
pyguitest's own uinput *replay* path (its `KeymapWarning`): a key code only
means a character under an assumed layout, and real layout resolution would
need xkbcommon. Codes absent from the table fall back to their evdev name as
the keysym and empty text, so an unmapped key is recorded honestly rather than
dropped.

That fallback is honest and it is not replayable, which is why the table has
to cover every key an ordinary keyboard has rather than only the keys that
type something. An evdev name is a name only uinput accepts -- `KP7`,
`KPPLUS`, `NUMLOCK`, `SYSRQ`, `COMPOSE` are all refused by pyguitest's
`x11`, `win32`, `macquartz` and portal backends, and by `eiinput`, which
is the transport the generated Wayland header itself recommends -- so a
keypad or lock key that fell through here produced a script that raised
everywhere but the one backend. The spellings are X11's, matching this
recorder's own win32 capture table key for key, because that is the
vocabulary `Session.press_key`
documents, and the one `x11`, `uinput`, `win32` and `macquartz` all
resolve. Not the portal transport, which takes single characters and a
short table of named keys and refuses every `KP_*` name measured -- a
limit of that transport rather than of a spelling, since no name for the
keypad is accepted there at all.
"""

from __future__ import annotations

import functools

from evdev import ecodes as _e

__all__ = ["keysym_and_text"]

# evdev code -> (X keysym name, unshifted char, shifted char). "" char = a
# non-text key (Return, arrows, modifiers): keysym only, no typed character.
_KEYSYMS: dict[int, tuple[str, str, str]] = {
    # letters
    **{
        getattr(_e, f"KEY_{c.upper()}"): (c, c, c.upper())
        for c in "abcdefghijklmnopqrstuvwxyz"
    },
    # number row
    _e.KEY_1: ("1", "1", "!"),
    _e.KEY_2: ("2", "2", "@"),
    _e.KEY_3: ("3", "3", "#"),
    _e.KEY_4: ("4", "4", "$"),
    _e.KEY_5: ("5", "5", "%"),
    _e.KEY_6: ("6", "6", "^"),
    _e.KEY_7: ("7", "7", "&"),
    _e.KEY_8: ("8", "8", "*"),
    _e.KEY_9: ("9", "9", "("),
    _e.KEY_0: ("0", "0", ")"),
    # punctuation
    _e.KEY_MINUS: ("minus", "-", "_"),
    _e.KEY_EQUAL: ("equal", "=", "+"),
    _e.KEY_LEFTBRACE: ("bracketleft", "[", "{"),
    _e.KEY_RIGHTBRACE: ("bracketright", "]", "}"),
    _e.KEY_BACKSLASH: ("backslash", "\\", "|"),
    _e.KEY_SEMICOLON: ("semicolon", ";", ":"),
    _e.KEY_APOSTROPHE: ("apostrophe", "'", '"'),
    _e.KEY_GRAVE: ("grave", "`", "~"),
    _e.KEY_COMMA: ("comma", ",", "<"),
    _e.KEY_DOT: ("period", ".", ">"),
    _e.KEY_SLASH: ("slash", "/", "?"),
    _e.KEY_SPACE: ("space", " ", " "),
    # whitespace / editing -- keysym only
    _e.KEY_ENTER: ("Return", "", ""),
    _e.KEY_TAB: ("Tab", "", ""),
    _e.KEY_BACKSPACE: ("BackSpace", "", ""),
    _e.KEY_DELETE: ("Delete", "", ""),
    _e.KEY_ESC: ("Escape", "", ""),
    _e.KEY_INSERT: ("Insert", "", ""),
    # navigation
    _e.KEY_LEFT: ("Left", "", ""),
    _e.KEY_RIGHT: ("Right", "", ""),
    _e.KEY_UP: ("Up", "", ""),
    _e.KEY_DOWN: ("Down", "", ""),
    _e.KEY_HOME: ("Home", "", ""),
    _e.KEY_END: ("End", "", ""),
    _e.KEY_PAGEUP: ("Prior", "", ""),
    _e.KEY_PAGEDOWN: ("Next", "", ""),
    # modifiers
    _e.KEY_LEFTCTRL: ("Control_L", "", ""),
    _e.KEY_RIGHTCTRL: ("Control_R", "", ""),
    _e.KEY_LEFTSHIFT: ("Shift_L", "", ""),
    _e.KEY_RIGHTSHIFT: ("Shift_R", "", ""),
    _e.KEY_LEFTALT: ("Alt_L", "", ""),
    _e.KEY_RIGHTALT: ("Alt_R", "", ""),
    _e.KEY_LEFTMETA: ("Super_L", "", ""),
    _e.KEY_RIGHTMETA: ("Super_R", "", ""),
    _e.KEY_CAPSLOCK: ("Caps_Lock", "", ""),
    # function keys
    **{getattr(_e, f"KEY_F{n}"): (f"F{n}", "", "") for n in range(1, 13)},
    # The keypad, in X11's own spelling -- `KP_7`, not the kernel's `KP7`.
    # Both halves of that matter. The name is what a script presses, and
    # only uinput accepts a kernel name: the keypad used to fall through to
    # the fallback below, so a Wayland recording generated `tap_key("KP7")`
    # and `send_keys("^({KPPLUS})")`, which x11, win32, macquartz and
    # eiinput all refuse -- including eiinput, the transport the generated
    # Wayland header itself recommends. The text is empty because this table
    # cannot say what a keypad key types: that depends on Num Lock, which is
    # the keyboard's state rather than the key's, and claiming the digit
    # would record a cursor move as typing. With no text these stay on the
    # key path, where the name is what replays.
    **{getattr(_e, f"KEY_KP{n}"): (f"KP_{n}", "", "") for n in range(10)},
    _e.KEY_KPENTER: ("KP_Enter", "", ""),
    _e.KEY_KPDOT: ("KP_Decimal", "", ""),
    _e.KEY_KPPLUS: ("KP_Add", "", ""),
    _e.KEY_KPMINUS: ("KP_Subtract", "", ""),
    _e.KEY_KPASTERISK: ("KP_Multiply", "", ""),
    _e.KEY_KPSLASH: ("KP_Divide", "", ""),
    # Locks and system keys, where the kernel's name and X11's differ by
    # more than case. `SYSRQ` is Print Screen and `KEY_PRINT` is a printer
    # key, which is why pyguitest's own uinput table resolves the `Print`
    # keysym to SYSRQ; `COMPOSE` is the context-menu key next to the right
    # Ctrl, which X11 calls `Menu`.
    _e.KEY_NUMLOCK: ("Num_Lock", "", ""),
    _e.KEY_SCROLLLOCK: ("Scroll_Lock", "", ""),
    _e.KEY_SYSRQ: ("Print", "", ""),
    _e.KEY_PAUSE: ("Pause", "", ""),
    _e.KEY_COMPOSE: ("Menu", "", ""),
}


@functools.cache
def _table() -> dict[int, tuple[str, str, str]]:
    """`_KEYSYMS` and the media keys, whose names are pyguitest's own.

    Built on first use, so that importing this module does not import
    pyguitest.
    """
    from pyguitest.backends.base import MEDIA_KEYS  # noqa: PLC0415

    media = {
        getattr(_e, f"KEY_{kernel}"): (keysym, "", "")
        for keysym, (_, kernel, _, _) in MEDIA_KEYS.items()
    }
    return {**_KEYSYMS, **media}


def keysym_and_text(code: int, shifted: bool) -> tuple[str, str]:
    """Return (X keysym name, typed character) for an evdev key code.

    `shifted` selects the shifted character and has no effect on the keysym
    name. An unmapped code yields no name and no text -- "" is the spelling
    `RawEvent.keysym`'s contract gives the gap (the vocabulary
    `Session.press_key` accepts, or nothing), and the one the normalizer's
    unnamed-key guard turns into an explanatory comment. The raw kernel
    name this used to hand back (`MUTE`, `code_248`) was non-empty, so it
    sailed past that guard and the generated `gui.tap_key('MUTE')` raised
    `unknown key name` at replay on every backend but uinput -- including
    eiinput, the very transport the generated Wayland header recommends.
    A key worth replaying earns a portable entry in `_KEYSYMS` instead,
    by passing `test_keysyms.py`'s every-resolver check.
    """
    entry = _table().get(code)
    if entry is None:
        return ("", "")
    keysym, lo, hi = entry
    return keysym, (hi if shifted else lo)
