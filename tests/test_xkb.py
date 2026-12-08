"""Layout-aware key decoding through libxkbcommon (ctypes).

Runs wherever `libxkbcommon.so.0` loads -- a core Linux desktop library -- and
skips where it does not (CI without it, non-Linux). The German cases are the
point: a fixed US table gets them wrong, and this is what makes a non-US
keyboard record the characters actually typed.
"""

from __future__ import annotations

from unittest import mock

import pytest

from pyguitest_recorder.backends._xkb import XkbTranslator

# evdev key codes (xkb keycode = these + 8), named to keep the tests readable.
KEY_A, KEY_2, KEY_Y, KEY_Z = 30, 3, 21, 44
KEY_LEFTSHIFT, KEY_SEMICOLON, KEY_ENTER, KEY_TAB = 42, 39, 28, 15
KEY_EQUAL, KEY_Q, KEY_RIGHTALT, KEY_LEFT = 13, 16, 100, 105
KEY_NUMLOCK, KEY_KP7 = 69, 71

us = pytest.mark.skipif(
    XkbTranslator.create("us") is None, reason="libxkbcommon.so.0 not loadable"
)


@us
class TestUsLayout:
    def setup_method(self):
        self.x = XkbTranslator.create("us")

    def teardown_method(self):
        self.x.close()

    def test_letter_is_itself(self):
        assert self.x.key(KEY_A, True) == ("a", "a", "")

    def test_release_carries_no_text(self):
        self.x.key(KEY_A, True)
        assert self.x.key(KEY_A, False) == ("a", "", "")

    def test_held_shift_uppercases_the_following_letter(self):
        assert self.x.key(KEY_LEFTSHIFT, True) == ("Shift_L", "", "")
        assert self.x.key(KEY_A, True) == ("A", "A", "a")
        self.x.key(KEY_A, False)
        self.x.key(KEY_LEFTSHIFT, False)
        assert self.x.key(KEY_A, True) == ("a", "a", "")  # shift released -> lower

    def test_shift_two_is_at(self):
        self.x.key(KEY_LEFTSHIFT, True)
        assert self.x.key(KEY_2, True) == ("at", "@", "2")

    def test_a_named_key_has_no_typed_text(self):
        assert self.x.key(KEY_ENTER, True) == ("Return", "", "")
        assert self.x.key(KEY_TAB, True) == ("Tab", "", "")

    def test_a_shifted_character_reports_the_key_beneath_it(self):
        """The third name, and the whole reason there is one.

        Measured on this box before the base lookup existed:
        `key(KEY_EQUAL, True)` with Shift held answered `('plus', '+')`.
        `plus` is the right answer for the text and the wrong one for a
        chord -- `uinput`, `win32`, `macquartz` and the portal transport all
        refuse a shifted-character keysym by name, so a recorded Ctrl+Shift+=
        generated `gui.send_keys("^(+({plus}))")`, which raised on all four.
        Shift is already named in the chord beside `equal`, so the two
        together press what was pressed -- on the three that accept `equal`;
        the portal refuses punctuation names on both sides of the swap.
        """
        self.x.key(KEY_LEFTSHIFT, True)
        assert self.x.key(KEY_EQUAL, True) == ("plus", "+", "equal")

    def test_a_key_that_is_only_ever_itself_reports_no_base(self):
        assert self.x.key(KEY_LEFT, True) == ("Left", "", "")

    def test_shift_tab_reports_the_tab_beneath_it(self):
        """A shift pair of *named* keys, where the base is one replay accepts.

        Measured on this box: Shift+Tab resolves to `ISO_Left_Tab`, which
        pyguitest's uinput, win32 and macquartz backends all refuse by name --
        so the commonest "previous tab" chord there is generated
        `gui.send_keys("^(+({ISO_Left_Tab}))")` and raised on replay
        everywhere but X11 and the portal. `Tab` with `shift` named beside it
        presses the same combination on all five. Neither keysym is a
        character, so the character rule cannot reach this; what reaches it is
        `PORTABLE_BASE_KEYS`, and the keypad's level-0 legends are
        deliberately not in it -- see
        `test_the_keypad_is_not_renamed_to_its_level_zero_legend`.
        """
        self.x.key(KEY_LEFTSHIFT, True)
        assert self.x.key(KEY_TAB, True) == ("ISO_Left_Tab", "", "Tab")

    def test_the_keypad_is_not_renamed_to_its_level_zero_legend(self):
        """Num Lock moves the level too, and its level 0 is a different key.

        The hazard that makes this a guard rather than a plain level-0
        lookup. Measured here: with Num Lock on, the keypad 7 resolves to
        `KP_7` and types '7', while level 0 of the same key is `KP_Home` --
        the key's *other* legend, not an unshifted spelling of this one.
        Offered as a base it would have renamed a recorded Ctrl+KP_7 to
        `KP_Home`, which uinput and win32 both refuse (there is no
        `KEY_KP_HOME` and no `VK_` for it) -- turning a chord that replayed
        everywhere into one that replays on X11 alone. `KP_Home` names no
        character, which is what the guard tests.
        """
        self.x.key(KEY_NUMLOCK, True)
        self.x.key(KEY_NUMLOCK, False)
        assert self.x.key(KEY_KP7, True) == ("KP_7", "7", "")


@pytest.mark.skipif(
    XkbTranslator.create("de") is None, reason="no libxkbcommon / no 'de' layout data"
)
class TestGermanLayout:
    def setup_method(self):
        self.x = XkbTranslator.create("de")

    def teardown_method(self):
        self.x.close()

    def test_qwertz_swaps_y_and_z(self):
        # The whole reason a fixed US table is wrong: these two keys trade.
        assert self.x.key(KEY_Y, True)[1] == "z"
        assert self.x.key(KEY_Z, True)[1] == "y"

    def test_us_semicolon_key_is_o_umlaut(self):
        keysym, text, _ = self.x.key(KEY_SEMICOLON, True)
        assert text == "ö"
        assert keysym == "odiaeresis"

    def test_an_altgr_character_reports_the_key_beneath_it(self):
        """AltGr is a level on xkb, and its level 0 is the plain key.

        Where X11 treats AltGr as a keyboard *group* -- so the x11 backend's
        base is that group's own unshifted keysym, `at` -- xkb treats it as a
        third level of one layout, whose level 0 is `q`. The xkb answer is the
        more portable of the two: `at` is a name uinput and win32 both refuse,
        while `q` with `altgr` already named in the chord presses the same
        combination. Measured on a 'de' keymap: AltGr+q resolves to `at` and
        types '@'.
        """
        self.x.key(KEY_RIGHTALT, True)
        assert self.x.key(KEY_Q, True) == ("at", "@", "q")


def test_create_returns_none_for_a_nonexistent_layout():
    # A keymap that cannot be built is a clean fallback, not a crash.
    assert XkbTranslator.create("this-is-not-a-layout") is None


def test_a_library_too_old_for_a_symbol_is_a_clean_fallback(monkeypatch):
    # Found on Fedora 19, whose libxkbcommon.so.0 exports no
    # `xkb_state_key_get_utf8`. ctypes raises AttributeError for a symbol the
    # object does not export -- which `create` did not catch, so merely asking
    # whether a translator could be built raised through. The module-level
    # `skipif` in this very file does that at import time, so the failure
    # arrived as a collection error that took the whole session down rather
    # than as the documented None.
    import ctypes as _ctypes

    from pyguitest_recorder.backends import _xkb

    class OldLibrary:
        """Exports everything except the one symbol an old build lacks."""

        def __getattr__(self, name):
            if name == "xkb_state_key_get_utf8":
                raise AttributeError(
                    "/lib64/libxkbcommon.so.0: undefined symbol: xkb_state_key_get_utf8"
                )
            return mock.Mock()

    monkeypatch.setattr(_ctypes, "CDLL", lambda name: OldLibrary())

    with pytest.raises(OSError, match="too old"):
        _xkb._bind()
    assert XkbTranslator.create("us") is None


def test_a_library_lacking_the_level_calls_reports_no_base_spelling():
    """The two level calls are optional, unlike everything in `_declare`.

    A library too old for `xkb_state_key_get_utf8` loses the translator
    altogether, which is right: without it nothing here can read text. A
    library too old for the *level* calls can still decode every keysym and
    every character, and losing layout-aware decoding over a missing base
    spelling would trade a working capability for a cosmetic one. So they
    bind separately and a missing one means "no second spelling" -- never a
    crash, and never a guessed name.
    """
    from pyguitest_recorder.backends import _xkb

    class OldLibrary:
        """Exports the level lookup but not the layout one, as an old build may."""

        def __getattr__(self, name):
            if name == "xkb_state_key_get_layout":
                raise AttributeError(
                    "/lib64/libxkbcommon.so.0: undefined symbol: "
                    "xkb_state_key_get_layout"
                )
            return mock.Mock()

    assert _xkb._declare_levels(OldLibrary()) is False
    assert _xkb._declare_levels(mock.Mock()) is True


@us
def test_a_translator_without_the_level_calls_still_decodes():
    # The same degradation from the caller's side: the keysym and the text
    # are exactly what they were, and the base spelling is simply absent.
    x = XkbTranslator.create("us")
    try:
        x._levels = False
        x.key(KEY_LEFTSHIFT, True)
        assert x.key(KEY_EQUAL, True) == ("plus", "+", "")
    finally:
        x.close()


class TestKeysymText:
    """`keysym_text`: libxkbcommon's own table, for the blocks python-xlib skips.

    `Xlib.XK.keysym_to_string` covers Latin-1 plus eight named control keys
    and returns None for everything else -- its own source says the other
    blocks "will have to wait" -- so a keystroke on a Cyrillic, Greek,
    Hebrew, Arabic or Thai layout carried no text at all, was recorded as a
    bare key *name*, and walked straight past redaction, since only a
    `TextInput` carries the sensitive flag.
    """

    def test_a_cyrillic_keysym_answers_its_character(self):
        from pyguitest_recorder.backends._xkb import keysym_text

        if not keysym_text(0x61):  # no libxkbcommon on this box
            pytest.skip("libxkbcommon is absent or has no keysym table")
        assert keysym_text(0x6C6) == "ф"  # Cyrillic_ef

    def test_a_keysym_naming_no_character_is_empty(self):
        from pyguitest_recorder.backends._xkb import keysym_text

        assert keysym_text(0xFFE1) == ""  # Shift_L

    @pytest.mark.parametrize(
        "keysym",
        [
            0xFE50,  # dead_grave, the block's first
            0xFE6F,  # dead_currency, where the diacritics end
            0xFE80,  # dead_a, the universal syllable-entry vowels
            0xFE8C,  # dead_greek, where those end
            0xFE90,  # dead_lowline, the German T3 additions
            0xFE93,  # dead_longsolidusoverlay, where those end
        ],
    )
    def test_every_dead_key_is_left_without_text(self, keysym):
        # X11 delivers `dead_acute` then `e` and the *application* composes
        # the result, so a recording that keeps them as two key events
        # replays correctly against that same composition. Turning a dead key
        # into text would both lose the accent and claim a character the
        # keypress did not produce. The block is not contiguous, which an
        # earlier range missed: it ran to 0xFE7F and left the last twelve
        # keysyms to whatever libxkbcommon says about them.
        from pyguitest_recorder.backends._xkb import keysym_text

        assert keysym_text(keysym) == ""

    def test_a_missing_library_is_empty_rather_than_an_error(self, monkeypatch):
        # Every caller treats "" as "not a character", so nothing has to know
        # whether the library was there.
        from pyguitest_recorder.backends import _xkb

        monkeypatch.setattr(_xkb, "_keysym_to_utf8", None)
        monkeypatch.setattr(
            _xkb.ctypes, "CDLL", mock.Mock(side_effect=OSError("no such library"))
        )
        assert _xkb.keysym_text(0x61) == ""
        assert _xkb._keysym_to_utf8 is False
