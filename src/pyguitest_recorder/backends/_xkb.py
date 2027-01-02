"""Decode evdev key codes under the session's real keyboard layout.

The evdev backend reads kernel key *codes*, which mean a character only under
a layout: code 44 is `z` on a US keyboard and `y` on a German one, and `;` on
US is `ö` on German. `_evdev_keysyms`'s fixed US table is wrong for every
other layout, so where libxkbcommon is present this translates through it
instead -- the same library every Wayland compositor already uses, which
produces both the X keysym name the pipeline wants (`Return`, `odiaeresis`)
and the UTF-8 character the normalizer coalesces.

Bound through `ctypes` against `libxkbcommon.so.0`, not the `xkbcommon` PyPI
package: the library is a core part of every Linux desktop, while the package
is a cffi build that needs the `-devel` headers. So this adds a capability
where the runtime library exists and silently falls back to the US table
where it does not, with no build-time dependency either way.

The layout comes from libxkbcommon's own `XKB_DEFAULT_LAYOUT`/`_VARIANT`/
`_MODEL`/`_OPTIONS` resolution (a NULL rule-names set), which is what a
Wayland session exports; reading the compositor's active keymap over
`wl_keyboard` is a later refinement. `xkb_state` is stateful and single
-threaded -- only the backend's reader thread touches it.
"""

from __future__ import annotations

import ctypes
from collections.abc import Iterable
from typing import Any

from .base import CANONICAL_KEYS, PORTABLE_BASE_KEYS

__all__ = ["XkbTranslator", "keysym_text"]

_XKB_KEY_UP = 0
_XKB_KEY_DOWN = 1
_EVDEV_OFFSET = 8  # xkb keycode = evdev code + 8

_BASE_LEVEL = 0
"""The shift level a key sits at with nothing held -- see `XkbTranslator.key`."""

_XKB_LAYOUT_INVALID = 0xFFFFFFFF
"""What `xkb_state_key_get_layout` answers for a key with no layout at all."""


class _RuleNames(ctypes.Structure):
    _fields_ = [
        ("rules", ctypes.c_char_p),
        ("model", ctypes.c_char_p),
        ("layout", ctypes.c_char_p),
        ("variant", ctypes.c_char_p),
        ("options", ctypes.c_char_p),
    ]


def _bind() -> Any:
    """Load libxkbcommon and declare the functions used, or raise OSError.

    A library old enough to be missing one of these symbols is reported the
    same way an absent one is. `ctypes` raises `AttributeError` for a symbol
    the object does not export, which is neither what this function documents
    nor what `XkbTranslator.create` catches -- so the documented clean
    fallback used to be a crash instead. Measured on Fedora 19, whose
    `libxkbcommon.so.0` has no `xkb_state_key_get_utf8`: importing a module
    that merely *asks* whether a translator can be built raised through, and
    took a whole test session's collection down with it.
    """
    lib = ctypes.CDLL("libxkbcommon.so.0")
    try:
        _declare(lib)
    except AttributeError as exc:
        raise OSError(f"libxkbcommon.so.0 is too old: {exc}") from exc
    return lib


def _declare(lib: Any) -> None:
    """Declare every function used; AttributeError if the library lacks one."""
    lib.xkb_context_new.restype = ctypes.c_void_p
    lib.xkb_context_new.argtypes = [ctypes.c_int]
    lib.xkb_keymap_new_from_names.restype = ctypes.c_void_p
    lib.xkb_keymap_new_from_names.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    lib.xkb_state_new.restype = ctypes.c_void_p
    lib.xkb_state_new.argtypes = [ctypes.c_void_p]
    lib.xkb_state_update_key.restype = ctypes.c_int
    lib.xkb_state_update_key.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int]
    lib.xkb_state_key_get_one_sym.restype = ctypes.c_uint32
    lib.xkb_state_key_get_one_sym.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.xkb_state_led_name_is_active.restype = ctypes.c_int
    lib.xkb_state_led_name_is_active.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.xkb_keysym_get_name.restype = ctypes.c_int
    lib.xkb_keysym_get_name.argtypes = [
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_size_t,
    ]
    lib.xkb_state_key_get_utf8.restype = ctypes.c_int
    lib.xkb_state_key_get_utf8.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_size_t,
    ]
    for unref in ("xkb_state_unref", "xkb_keymap_unref", "xkb_context_unref"):
        getattr(lib, unref).argtypes = [ctypes.c_void_p]


def _declare_levels(lib: Any) -> bool:
    """Declare the two calls the base-level lookup needs. False if either is absent.

    Deliberately not part of `_declare`, which is the set a translator cannot
    work without: a library that lacks one of those can read no text and is
    rightly refused outright (see `_bind`). These two are different. Without
    them every keysym and every character still decodes exactly as before --
    only the base spelling is unavailable -- and giving up layout-aware
    decoding over that would trade a capability the recording needs for one
    the chord path merely prefers. So a missing symbol answers False here and
    `key` reports no second spelling, which is the same thing it reports for
    the many keys that have none.
    """
    try:
        lib.xkb_state_key_get_layout.restype = ctypes.c_uint32
        lib.xkb_state_key_get_layout.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.xkb_keymap_key_get_syms_by_level.restype = ctypes.c_int
        lib.xkb_keymap_key_get_syms_by_level.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.POINTER(ctypes.c_uint32)),
        ]
    except AttributeError:
        return False
    return True


_DEAD_KEYSYM_FIRST = 0xFE50
_DEAD_KEYSYM_LAST = 0xFE93
"""X11's dead-key block, deliberately left without text -- see `keysym_text`.

0xFE93 rather than the 0xFE6F the diacritics themselves end at, because the
block is not contiguous and two later runs are dead keys too: `dead_a`
through `dead_greek` (0xFE80-0xFE8C), the universal syllable-entry vowels,
and `dead_lowline` through `dead_longsolidusoverlay` (0xFE90-0xFE93), the
German T3 additions. Stopping at 0xFE7F left all twelve to libxkbcommon,
against this guard's own stated intent. One range rather than three, since
nothing between 0xFE50 and 0xFE93 produces a character under any layout --
0xFE70-0xFE7F is the AccessX/Pointer_* control block, which has none either.
"""

# Tri-state: None before the first attempt, False once the library or the
# symbol has been found absent, otherwise the bound function.
_keysym_to_utf8: Any = None


def keysym_text(keysym: int) -> str:
    """The character an X keysym produces, through libxkbcommon's own table.

    Bound separately from `_bind`, and deliberately not through it: this is
    `xkb_keysym_to_utf8`, a stateless call needing no context, keymap or
    state, and it is far older API than `xkb_state_key_get_utf8` -- so a
    library too old for the translator (Fedora 19, see `_bind`) can still
    answer this. Measured on exactly that box, which is the oldest in the
    fleet: `xkb_state_key_get_utf8` is absent and `XkbTranslator.create()`
    correctly returns None, while `xkb_keysym_to_utf8` is present and
    `_printable(0x06c6)` answers 'ф'. Had this been bound through `_bind`
    instead, that box would have fallen back to python-xlib and recorded a
    Cyrillic layout as key names again -- which is the whole failure this
    function exists to remove. Returns "" when the library is absent, the symbol is
    missing, or the keysym names no character, so every caller can treat an
    empty string as "not a character" and nothing has to know which.

    Exists because `Xlib.XK.keysym_to_string` covers only Latin-1 plus eight
    named control keys -- its own source says so, and says the other blocks
    "will have to wait". Everything in the legacy blocks therefore came back
    None: Latin-2/3/4/5, Cyrillic, Greek, Hebrew, Arabic and Thai. On the
    X11 backend that meant no keystroke on a non-US layout produced text at
    all, so typing Cyrillic recorded as a run of bare key *names* that
    generated `tap_key("Cyrillic_pe")` calls -- which replay refuses off
    X11, and which bypass redaction entirely, since only a `TextInput`
    carries the sensitive flag. A password typed on such a layout was
    spelled out, one key name at a time.

    The dead-key block is excluded on purpose. X11 delivers `dead_acute`
    then `e` and the *application* composes the result, so a recording that
    keeps them as two key events replays correctly against that same
    composition, where turning the dead key into text would both lose the
    accent and claim a character the keypress did not produce.
    """
    global _keysym_to_utf8
    if _DEAD_KEYSYM_FIRST <= keysym <= _DEAD_KEYSYM_LAST:
        return ""
    if _keysym_to_utf8 is None:
        try:
            lib = ctypes.CDLL("libxkbcommon.so.0")
            func = lib.xkb_keysym_to_utf8
            func.restype = ctypes.c_int
            func.argtypes = [ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t]
            _keysym_to_utf8 = func
        except (OSError, AttributeError):
            _keysym_to_utf8 = False
    if not _keysym_to_utf8:
        return ""
    buf = ctypes.create_string_buffer(8)
    # Returns the byte count *including* the NUL, so 1 means "no character";
    # anything less than 1 is an error or a buffer too small for this keysym.
    written = _keysym_to_utf8(keysym, buf, len(buf))
    if written <= 1:
        return ""
    return buf.value.decode("utf-8", "replace")


def _is_character(keysym: int) -> bool:
    """Whether this keysym is a character rather than a key.

    Asked through `keysym_text`, so a library with no keysym table answers no
    for everything and the base-spelling guard that reads this simply never
    fires. Control characters are not characters here, for the reason
    `XkbTranslator.key` drops them from its own text: `Return` reports a
    carriage return, which is a command rather than something typed.
    """
    text = keysym_text(keysym)
    if not text:
        return False
    return not (len(text) == 1 and (ord(text) < 0x20 or ord(text) == 0x7F))


_LOCKS = {"Num_Lock": b"Num Lock", "Caps_Lock": b"Caps Lock"}
"""Each lock's keysym, and what XKB calls the light that shows it."""


class XkbTranslator:
    """Translate (evdev code, pressed) to (X keysym name, typed text, base name)."""

    def __init__(self, layout: str | None = None) -> None:
        """Build a keymap from `layout`, or from the session's XKB env if None.

        Raises OSError if libxkbcommon is absent and ValueError if the keymap
        cannot be built, so `create` can turn either into a clean fallback.
        """
        self._lib = _bind()
        self._levels = _declare_levels(self._lib)
        self._ctx = self._lib.xkb_context_new(0)
        if not self._ctx:
            raise ValueError("xkb_context_new failed")
        names = None
        if layout is not None:
            self._names = _RuleNames(None, None, layout.encode(), None, None)
            names = ctypes.byref(self._names)
        self._uncounted: dict[str, int] = {}
        """Locks with a press that was not counted, and the key each is on."""
        self._keymap = self._lib.xkb_keymap_new_from_names(self._ctx, names, 0)
        if not self._keymap:
            raise ValueError("xkb_keymap_new_from_names failed")
        self._state = self._lib.xkb_state_new(self._keymap)
        if not self._state:
            raise ValueError("xkb_state_new failed")

    @classmethod
    def create(cls, layout: str | None = None) -> XkbTranslator | None:
        """A translator, or None where libxkbcommon or the keymap is unavailable."""
        try:
            return cls(layout)
        except (OSError, ValueError):
            return None

    def key(
        self, evdev_code: int, pressed: bool, *, lock_already_read: bool = False
    ) -> tuple[str, str, str]:
        """Return (keysym name, text, base keysym name) for a key event.

        Queried against the current modifier state and only then does the
        state advance, so a letter pressed while Shift is held reads shifted.
        A release carries no text. Modifier keys pass through like any other
        (their keysym is `Shift_L` etc.) so the caller still sees them.

        The third name is the key's *base* spelling -- what this physical key
        is called with nothing held -- and it is empty wherever there is no
        second name worth carrying. It exists because the first two names
        answer different questions and a chord needs the other one: Shift+=
        resolves to the keysym `plus`, which is right for the text and is a
        name `uinput`, `win32`, `macquartz` and the portal transport all
        refuse, so a recorded Ctrl+Shift+= generated a `send_keys` that raised
        on every one of them. `equal` with `shift` named beside it presses the
        same combination on the first three. The portal is unimproved rather
        than fixed: it takes single characters and a short table of named keys,
        so it refuses `equal` as well -- measured, along with the whole keypad
        and every punctuation keysym either capture table emits. See
        `_base_spelling` for when a base is offered, and `RawEvent.base_keysym`
        for what the caller does with it.

        `lock_already_read` is for a press older than the lights the locks were
        set from: a lock key is then named but does not turn its lock round.
        """
        kc = evdev_code + _EVDEV_OFFSET
        sym = self._lib.xkb_state_key_get_one_sym(self._state, kc)
        if sym == 0:
            # NoSymbol: the active keymap has nothing on this code (a key the
            # layout does not map, a vendor extra). The US table's name -- an
            # honest evdev-derived one -- beats emitting "0x0". No base
            # spelling either: that name is already an unshifted one.
            from ._evdev_keysyms import keysym_and_text  # noqa: PLC0415

            keysym, _ = keysym_and_text(evdev_code, False)
            self._lib.xkb_state_update_key(
                self._state, kc, _XKB_KEY_DOWN if pressed else _XKB_KEY_UP
            )
            return keysym, "", ""
        keysym = self._name(sym)
        # Both reads happen before the state advances, which is what makes
        # them describe the press rather than what follows it.
        base = self._base_spelling(kc, sym, keysym)
        text = ""
        if pressed:
            text_buf = ctypes.create_string_buffer(16)
            n = self._lib.xkb_state_key_get_utf8(self._state, kc, text_buf, 16)
            if n > 0:
                text = text_buf.value.decode("utf-8", "replace")
        if pressed and lock_already_read and keysym in _LOCKS:
            self._uncounted[keysym] = evdev_code
        else:
            self._lib.xkb_state_update_key(
                self._state, kc, _XKB_KEY_DOWN if pressed else _XKB_KEY_UP
            )
        # A control key's "text" is a control character, not something typed;
        # the normalizer wants printable text only, so drop C0/C1 and DEL.
        if text and (len(text) == 1 and (ord(text) < 0x20 or ord(text) == 0x7F)):
            text = ""
        return keysym, text, base

    def toggle_locks(self, evdev_codes: Iterable[int]) -> None:
        """Press and release these lock keys, to match a keyboard already locked.

        Through the keymap's own key handling rather than by setting a modifier
        mask, so a layout that puts something else on Caps Lock gets what that
        key does there instead of a lock it does not have.
        """
        for code in evdev_codes:
            for direction in (_XKB_KEY_DOWN, _XKB_KEY_UP):
                self._lib.xkb_state_update_key(
                    self._state, code + _EVDEV_OFFSET, direction
                )

    def match_light(self, lock: str, lit: bool) -> None:
        """Follow a lock's light, where a press of that lock was not counted.

        Only then: the other locks are kept by their own presses, which
        arrive before the light does.
        """
        if lock not in self._uncounted:
            return
        active = self._lib.xkb_state_led_name_is_active(self._state, _LOCKS[lock])
        if active >= 0 and bool(active) != lit:
            self.toggle_locks([self._uncounted[lock]])

    def _name(self, keysym: int) -> str:
        """One keysym's X11 name, or "" where the library has none."""
        buf = ctypes.create_string_buffer(64)
        self._lib.xkb_keysym_get_name(keysym, buf, 64)
        name = buf.value.decode("ascii", "replace")
        if name.startswith("0x"):
            # The library's spelling of "no name". A number is not a key any
            # replay can press; empty is how `RawEvent.keysym` says unnamed.
            return ""
        return CANONICAL_KEYS.get(name, name)

    def _base_spelling(self, kc: int, sym: int, keysym: str) -> str:
        """This key's unshifted name, where offering one is sound. "" otherwise.

        Level 0 of the layout the key was pressed in -- the xkb analogue of
        the x11 backend's "index 0 of the active group", and a more portable
        answer than that one for AltGr: X11 switches *group* for the third
        level, so its base there is the AltGr keysym itself (`at`), while xkb
        keeps one layout and answers `q`, which is the name every replay
        backend accepts.

        Offered where both the resolved keysym and the base one name a
        character, which is not fussiness -- it is what keeps a key whose
        level was chosen by something other than Shift or AltGr from being
        renamed to a different key. Num Lock is the case that proves it:
        measured here, the keypad 7 with Num Lock on resolves to `KP_7` and
        types '7', while level 0 of that key is `KP_Home` -- its other
        legend, not an unshifted spelling of this one. Carried as a base it
        would have renamed a recorded Ctrl+KP_7 to a key uinput and win32
        have no name for at all. `KP_Home` names no character; `equal`, `2`
        and `q` do.

        And offered for a pair of *named* keys where the base is one every
        replay backend accepts -- `PORTABLE_BASE_KEYS`. Shift+Tab is the case
        that needs it: measured on a 'us' keymap it resolves to
        `ISO_Left_Tab`, a name pyguitest's uinput, win32 and macquartz
        backends all refuse, where `Tab` with `shift` named beside it presses
        the same combination everywhere. Nothing in the keysyms separates that
        pair from the keypad's, so what separates them is whether the base can
        be pressed at all.

        The level lookup is therefore paid on every key rather than on
        characters alone -- two in-process libxkbcommon calls beside the three
        `key` already makes.

        The known limit of the character rule is a layout whose extra levels
        are reached by a modifier this pipeline does not name -- Neo's
        `ISO_Level5_Shift`, which `MODIFIERS` has no entry for. There the
        base is a character too, so it is offered, and the chord then names
        the base key without the level modifier that reached it. The
        alternative is the level-5 keysym, which no scancode backend can
        press either; neither answer replays, and this one at least presses
        the right physical key.
        """
        if not self._levels:
            return ""
        base_sym = self._base_keysym(kc)
        if base_sym in (0, sym):
            return ""
        base = self._name(base_sym)
        if base == keysym:
            return ""
        if _is_character(sym) and _is_character(base_sym):
            return base
        return base if base in PORTABLE_BASE_KEYS else ""

    def _base_keysym(self, kc: int) -> int:
        """The keysym at level 0 of this key's active layout, or 0 if unanswerable.

        Zero for every way the question can fail -- a key with no layout, a
        level the keymap leaves empty, a library whose answer is a null
        pointer -- because the caller treats "no base keysym" and "the base
        keysym is this same key" identically, and neither is an error worth
        failing a recording over.
        """
        layout = self._lib.xkb_state_key_get_layout(self._state, kc)
        if layout == _XKB_LAYOUT_INVALID:
            return 0
        syms = ctypes.POINTER(ctypes.c_uint32)()
        count = self._lib.xkb_keymap_key_get_syms_by_level(
            self._keymap, kc, layout, _BASE_LEVEL, ctypes.byref(syms)
        )
        if count < 1 or not syms:
            return 0
        return int(syms[0])

    def close(self) -> None:
        """Release the keymap, state and context."""
        for ptr, unref in (
            (self._state, "xkb_state_unref"),
            (self._keymap, "xkb_keymap_unref"),
            (self._ctx, "xkb_context_unref"),
        ):
            if ptr:
                getattr(self._lib, unref)(ptr)
        self._state = self._keymap = self._ctx = None
