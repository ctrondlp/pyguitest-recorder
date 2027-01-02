"""The key-name vocabulary a capture table has to speak to be replayable.

A recorded key name is only worth writing into a script if the pyguitest that
replays it can press it -- and `press_key` is backed by six name-resolving
backends whose tables agree on less than they look like they do. The x11
backend resolves an X11 keysym name, uinput derives an evdev `KEY_*` code from
it, win32 a virtual key, macquartz a Carbon keycode, the portal transport a
short table of named keys plus any single character, and eiinput asks the
session's keymap. A name any one of them refuses is a script that raises on
that platform and runs cleanly everywhere else.

So this is the cross-repo contract test for the two name tables this
repository writes keysyms from: the fixed US evdev table the Wayland backend
falls back to without libxkbcommon (`backends/_evdev_keysyms`), and the
Windows hook's own (`backends/win32`). pyguitest is a hard dependency, so the
contract is checked against its real tables rather than restated here.

Five of the six are asserted here and one is not, which is a measurement
rather than an omission. x11, uinput, win32, macquartz and the portal
transport each resolve a name through a static table this process can read,
and each is asked through *its own resolver* rather than through a copy of its
rule -- a copy is what went stale once already, see
`test_every_name_resolves_to_an_evdev_key_code`. eiinput resolves against the
live session's keymap, which no unit test has.

Where a backend refuses a name the refusal is held in a set and compared by
equality, never described in prose. Both reasons for that are on the record
here: a prose count of uinput's refusals was already wrong by five when it was
checked, and the portal's forty went unnoticed for as long as nothing asked
it. A set that is compared cannot drift; a sentence can.

- `_UNPRESSABLE_ON_PORTAL` -- **empty**, and the whole point of this round.
  It held forty names until the portal's name table was extended: the
  keypad, every punctuation
  keysym and `F13`-`F24`. The portal hands the compositor a keysym, so it
  could always have pressed those keys and merely had no name for them --
  accepting the bare character `=` while refusing the name `equal` that
  `Session.press_key` documents, on the one transport a generated Wayland
  script is told to use.
- `_UNPRESSABLE_ON_UINPUT` -- fourteen, and genuinely unfixable by renaming:
  the codes sit outside the range the virtual device declares.
- `_UNPRESSABLE_ON_MACQUARTZ` -- twelve, because a Mac keyboard has no such
  keys. (This file said "exactly seven" until it was measured.)

Three things make this file worth having rather than obvious. The evdev
table's *fallback* names are the ones that bit: a code absent from it is
recorded under its kernel name, so a keypad press came out as `KP7` and a
Print Screen as `SYSRQ` -- names only uinput accepts, and not the one the
generated Wayland header recommends (eiinput). The win32 table is the
reference vocabulary both tables are held to, because it was written against
pyguitest's own `VK` table and already spells every one of these the
portable way. And the name list below is literal rather than read out of the
table, so the parity checks still run where evdev is absent --
`test_the_evdev_table_emits_exactly_these_names` is what keeps the literal
list honest, and it needs evdev, which is why CI has a `tests (evdev)` job
installing the `wayland` extra. Before that job existed this file's evdev half
ran in no workflow at all.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pyguitest.backends.base import MEDIA_KEYS

from pyguitest_recorder.backends.base import RawEvent

_EVDEV_NAMES = (
    *"abcdefghijklmnopqrstuvwxyz",
    *"0123456789",
    "minus",
    "equal",
    "bracketleft",
    "bracketright",
    "backslash",
    "semicolon",
    "apostrophe",
    "grave",
    "comma",
    "period",
    "slash",
    "space",
    "Return",
    "Tab",
    "BackSpace",
    "Delete",
    "Escape",
    "Insert",
    "Left",
    "Right",
    "Up",
    "Down",
    "Home",
    "End",
    "Prior",
    "Next",
    "Control_L",
    "Control_R",
    "Shift_L",
    "Shift_R",
    "Alt_L",
    "Alt_R",
    "Super_L",
    "Super_R",
    "Caps_Lock",
    *[f"F{n}" for n in range(1, 13)],
    *[f"KP_{n}" for n in range(10)],
    "KP_Add",
    "KP_Subtract",
    "KP_Multiply",
    "KP_Divide",
    "KP_Decimal",
    "KP_Enter",
    "Num_Lock",
    "Scroll_Lock",
    "Print",
    "Pause",
    "Menu",
    *MEDIA_KEYS,
)
"""Every keysym the fixed US evdev table can emit from its own entries.

Not its fallback, which is a kernel key name by construction and replayable
nowhere but uinput -- a key this table does not cover is recorded honestly
rather than named portably, and that is the limit, not the contract.
"""

_UNPRESSABLE_ON_PORTAL = ()
"""Recorded names the portal transport refuses. Empty, and asserted to stay so.

It was forty before the portal's name table grew to cover them: the whole
keypad, every punctuation keysym and `F13`-`F24`. The portal resolves a keysym
directly, so it could always have *pressed* those keys -- it simply had no
name for them, while
accepting the bare character `=` and refusing the name `equal` that
`Session.press_key` documents. `send_keys` suffered worse than `press_key`,
since `resolve_char_key` hands it a character's key *name*: `^(-)` and `{.}`
raised on the one transport a generated Wayland script is told to use.

Empty rather than absent, and compared by equality: this is the backend whose
gap went unnoticed precisely because nothing asserted it, so "nothing is
refused" has to be a failing test rather than an assumption.
"""

_UNPRESSABLE_ON_UINPUT = (
    *[f"F{n}" for n in range(13, 25)],
    "Cancel",
    "Help",
)
"""Recorded names uinput refuses, listed because no spelling fixes them.

The Windows hook's table names every virtual key Windows gives it, and
Windows has keys Linux's *virtual* keyboard does not offer. pyguitest's
uinput device declares the keyboard range alone -- `KEY_ESC` (1) through
`KEY_COMPOSE` (127), minus `KEY_POWER` -- and 0.35.0 refuses a code outside
it by name rather than writing one the kernel silently discards. Every name
here resolves to a real evdev code above that range: `KEY_F13` is 183,
`KEY_F24` 194, `KEY_HELP` 138, `KEY_CANCEL` 223. There is no second spelling
to reach for, the way `Print`/`SYSRQ` and `Menu`/`COMPOSE` had one -- the
code exists and the device does not carry it -- so the honest form of this
contract is a named limit rather than a passing test, which is the shape
`_UNPRESSABLE_ON_MACQUARTZ` below uses for the same reason.

**`F15` is the one to know about.** It is this package's own canonical
keep-awake key -- the example `recorder._injected_note` and
`TestInjectedInputIsReported` are both written around -- so a Windows
recording that catches a keep-awake tool pressing it emits
`gui.tap_key("F15")`, and that raises `CapabilityUnsupported` when the script
is replayed through uinput. The way out is a transport that takes keysyms
(portal, eiinput), which is what pyguitest's own refusal message names --
and, measured, `F13`-`F24` really do resolve on the portal, so this limit is
**uinput's alone** rather than a property of the name.

Nothing is suppressed on the recording side on account of this: a key that
was pressed is still recorded under the name every other backend accepts.
What the set buys is that the limit cannot silently grow -- a name added to
either capture table that lands outside the declared range fails the test
above rather than reaching a user as a traceback.
"""

_UNPRESSABLE_ON_MACQUARTZ = (
    "Cancel",
    "F21",
    "F22",
    "F23",
    "F24",
    *MEDIA_KEYS,
    "Insert",
    "KP_Separator",
    "Menu",
    "Num_Lock",
    "Pause",
    "Print",
    "Scroll_Lock",
)
"""Recorded names macquartz refuses: keys a Mac keyboard does not have.

A correct refusal rather than a gap, unlike the portal's was -- there is no
Carbon keycode for Num Lock because there is no Num Lock -- and every
alternative spelling (`SYSRQ`, `NUMLOCK`, `COMPOSE`) is refused there *and* by
the other backends. A recording made on a PC and replayed on a Mac is naming
keys the hardware lacks, which is a fact about the two keyboards rather than
something a spelling can fix.

Twelve, measured. This file previously said "exactly seven" and named seven;
the five it missed are `Insert` and `F21`-`F24`. That is the same failure as
the uinput one above -- a count asserted in prose with nothing executing it --
so the set is compared by equality here instead of described.
"""


def _win32_table_names() -> tuple[str, ...]:
    """Every keysym the Windows hook's table can emit, or skip if it cannot build.

    Built from the module's own table rather than listed here, so the two
    cannot drift: a name added there is checked here on the next run without
    anyone remembering to. Needs `pyguitest.backends.win32` for the `VK`
    codes the table is keyed by -- absent from any pyguitest released before
    its own Windows support, which is a skip rather than a failure.
    """
    pytest.importorskip(
        "pyguitest.backends.win32",
        reason="this pyguitest has no Windows backend to key the table by",
    )
    from pyguitest.backends.win32 import VK

    from pyguitest_recorder.backends.win32 import _build_keysym_table

    names = set(_build_keysym_table(VK).values())
    # The two `_KeyVocabulary.name` resolves itself rather than from the
    # table: Windows gives the main Enter and the keypad's one virtual key,
    # and only the scan code's extended bit tells them apart.
    names.update({"Return", "KP_Enter"})
    return tuple(sorted(names))


def _every_recorded_name() -> tuple[str, ...]:
    """Both tables' vocabularies, which every replay backend has to accept."""
    return tuple(sorted({*_EVDEV_NAMES, *_win32_table_names()}))


def test_a_substituted_base_spelling_is_a_name_this_file_already_checks():
    """`PORTABLE_BASE_KEYS` borrows this file's authority; it does not add one.

    The base spelling rewrites a *shifted* keysym into the unshifted name of
    the same physical key, and for a pair of named keys -- Shift+Tab's
    `ISO_Left_Tab`, Shift+Print's `Sys_Req` -- the rule for whether that is
    sound is "is the base a name every replay backend can press". The answer
    lives here, in the parity checks below, and the only way for the capture
    paths to use it without keeping a second hand-maintained copy of pyguitest's
    tables is for every name they may substitute to be a name those checks
    already cover.

    So this is a containment check and nothing more: a name added to
    `PORTABLE_BASE_KEYS` that is not in the recorded vocabulary fails here,
    before it can reach a generated chord. What the name actually resolves to
    on each of the five backends is `TestReplayVocabulary`'s question.
    """
    from pyguitest_recorder.backends.base import PORTABLE_BASE_KEYS

    unchecked = sorted(set(PORTABLE_BASE_KEYS) - set(_every_recorded_name()))
    assert not unchecked, (
        f"the capture paths may rewrite a shifted key to {unchecked}, which no "
        "parity check in this file holds to pyguitest's name tables; add the "
        "name to a capture table (so `_every_recorded_name` covers it) or stop "
        "substituting it"
    )


class TestEvdevTable:
    """The fixed US table, which is what a Wayland recording falls back to."""

    @staticmethod
    def _table():
        try:
            from evdev import ecodes

            from pyguitest_recorder.backends._evdev_keysyms import (
                _KEYSYMS,
                keysym_and_text,
            )
        except Exception as exc:  # noqa: BLE001 - FreeBSD ships a partial evdev
            pytest.skip(f"evdev is not usable here: {exc}")
        return ecodes, _KEYSYMS, keysym_and_text

    def test_the_keypad_is_named_in_the_portable_spelling(self):
        # `KP7`/`KPPLUS` are what the fallback produced, and only uinput
        # accepts them -- so a keypad press recorded on Wayland generated a
        # `tap_key` that raised on x11, win32, macquartz and eiinput alike.
        e, _, keysym_and_text = self._table()
        assert keysym_and_text(e.KEY_KP7, False)[0] == "KP_7"
        assert keysym_and_text(e.KEY_KPPLUS, False)[0] == "KP_Add"
        assert keysym_and_text(e.KEY_KPDOT, False)[0] == "KP_Decimal"
        assert keysym_and_text(e.KEY_KPSLASH, False)[0] == "KP_Divide"
        assert keysym_and_text(e.KEY_KPASTERISK, False)[0] == "KP_Multiply"
        assert keysym_and_text(e.KEY_KPMINUS, False)[0] == "KP_Subtract"

    def test_the_keypad_enter_is_its_own_key_not_the_main_one(self):
        # The main Enter and the keypad's are separate physical keys and
        # separate keysyms, which every replay backend can tell apart (the
        # Mac most of all, where they are different keycodes). Recording
        # both as `Return` threw that away.
        e, _, keysym_and_text = self._table()
        assert keysym_and_text(e.KEY_ENTER, False)[0] == "Return"
        assert keysym_and_text(e.KEY_KPENTER, False)[0] == "KP_Enter"

    def test_the_lock_and_system_keys_are_named_in_the_portable_spelling(self):
        e, _, keysym_and_text = self._table()
        assert keysym_and_text(e.KEY_NUMLOCK, False)[0] == "Num_Lock"
        assert keysym_and_text(e.KEY_SCROLLLOCK, False)[0] == "Scroll_Lock"
        assert keysym_and_text(e.KEY_PAUSE, False)[0] == "Pause"
        # Print Screen is `SYSRQ` to the kernel and `Print` to X11, and the
        # distinction is not cosmetic: `KEY_PRINT` is a *printer* key, which
        # is why pyguitest's own uinput table maps `print` to SYSRQ.
        assert keysym_and_text(e.KEY_SYSRQ, False)[0] == "Print"
        # The context-menu key, which the kernel calls COMPOSE.
        assert keysym_and_text(e.KEY_COMPOSE, False)[0] == "Menu"

    def test_no_keypad_key_claims_text_because_its_text_depends_on_num_lock(self):
        # The table has two text columns, unshifted and shifted, and neither
        # can express "7 with Num Lock on, Home without it". Claiming the
        # digit would record a cursor move as typing; claiming nothing keeps
        # these on the key path, where `KP_7` replays as the key that was
        # pressed. (A replay whose Num Lock is off presses Home -- the state
        # travels with the keyboard, not the recording.)
        e, _, keysym_and_text = self._table()
        for code in (
            e.KEY_KP0,
            e.KEY_KP7,
            e.KEY_KPDOT,
            e.KEY_KPPLUS,
            e.KEY_KPENTER,
            e.KEY_NUMLOCK,
            e.KEY_SYSRQ,
            e.KEY_COMPOSE,
        ):
            for shifted in (False, True):
                assert keysym_and_text(code, shifted)[1] == ""

    def test_an_unmapped_code_is_unnamed_not_a_kernel_spelling(self):
        # The kernel-name fallback this replaces was the exact failure this
        # file exists to prevent: a raw evdev name (`VOLUMEUP`, `MUTE`) is a
        # name only uinput can press, and being non-empty it skipped the
        # normalizer's unnamed-key guard, so the generated tap_key raised
        # `unknown key name` at replay on every other backend -- eiinput,
        # the transport the generated Wayland header recommends, included.
        # "" is RawEvent.keysym's contract for the gap, and the guard turns
        # it into an explanatory comment; a key worth replaying earns a
        # `_KEYSYMS` entry by passing this file's every-resolver checks.
        e, _, keysym_and_text = self._table()
        keysym, text = keysym_and_text(e.KEY_KBDILLUMUP, False)
        assert (keysym, text) == ("", "")

    def test_the_evdev_table_emits_exactly_these_names(self):
        """`_EVDEV_NAMES` is the table's real vocabulary, not a stale copy.

        The parity checks below read that literal list so they can run
        without evdev installed; this is what fails if the table grows a name
        nothing then checks against pyguitest.
        """
        _, table, _ = self._table()
        assert {entry[0] for entry in table.values()} == set(_EVDEV_NAMES)


class TestReplayVocabulary:
    """Every recorded name, against the tables pyguitest resolves it with."""

    def test_every_name_resolves_to_an_x11_keysym(self):
        from pyguitest.backends import x11 as pyguitest_x11

        bundle = pyguitest_x11._xlib()
        if bundle is None:
            pytest.skip("python-xlib is not installed; pyguitest cannot resolve names")
        # The same call `X11Backend._keysym_keycode` makes, with the same
        # keysym groups loaded -- `_xlib()` is what loads them.
        backend = pyguitest_x11.X11Backend.__new__(pyguitest_x11.X11Backend)
        backend._XK = bundle[1]
        backend._refresh_keymap = lambda: None
        backend._display = SimpleNamespace(keysym_to_keycode=lambda keysym: keysym)
        refused = []
        for name in _every_recorded_name():
            try:
                backend._keycode(name)
            except ValueError:
                refused.append(name)
        assert not refused, (
            f"pyguitest's X11 backend cannot name {refused}; a recording that "
            "writes one of these generates a tap_key/send_keys that raises"
        )

    def test_every_name_resolves_to_a_windows_virtual_key(self):
        win32 = pytest.importorskip(
            "pyguitest.backends.win32",
            reason="this pyguitest has no Windows backend",
        )
        refused = []
        for name in _every_recorded_name():
            try:
                win32.virtual_key_code(name)
            except ValueError:
                refused.append(name)
        assert not refused, (
            f"pyguitest's Windows backend cannot name {refused}; these are the "
            "names that made a recorded chord raise at replay on Windows"
        )

    def test_every_name_resolves_to_an_evdev_key_code(self):
        """Asked of pyguitest's own resolver, never of a copy of its rule.

        The first version of this check restated the rule instead of calling
        it -- `KEY_<_KEYSYM_NAMES.get(lower, upper)>` and a `hasattr` -- and
        went stale the moment the rule grew a second half. pyguitest 0.35.0,
        the floor this generator pins, added one: the virtual device declares
        the keyboard range alone, so a code outside it is refused by name
        rather than written for the kernel to drop. Fourteen of the names
        below passed the copy and raise against the real call. The resolver
        needs no device for either half, so there is nothing to mock and no
        reason not to ask it.
        """
        try:
            from evdev import ecodes
        except Exception:  # noqa: BLE001 - FreeBSD's package raises KeyError
            pytest.skip("evdev is not installed, or does not import")
        uinput = pytest.importorskip(
            "pyguitest.backends.uinput",
            reason="this pyguitest has no uinput backend",
        )
        from pyguitest import CapabilityUnsupported

        # The resolution half of the backend, with no device behind it:
        # `_keycode` reads `self._ecodes` and nothing else, which is the shape
        # `_declares_key` documents so that it answers for an injected device
        # too.
        backend = uinput.UinputBackend.__new__(uinput.UinputBackend)
        backend._ecodes = ecodes
        refused = set()
        for name in _every_recorded_name():
            try:
                backend._keycode(name)
            except (ValueError, CapabilityUnsupported):
                refused.add(name)
        known = set(_UNPRESSABLE_ON_UINPUT)
        assert refused == known, (
            "the names pyguitest's uinput backend refuses are not the ones "
            f"this repository knows about: unexpected {sorted(refused - known)}, "
            f"no longer refused {sorted(known - refused)}. A new refusal is a "
            "recorded name that raises at replay on uinput; see "
            "`_UNPRESSABLE_ON_UINPUT` before adding to it."
        )

    def test_every_name_resolves_on_the_portal_transport(self):
        """The check whose absence let forty refusals sit there unnoticed.

        The portal is the transport the generated Wayland header recommends,
        and it was the backend nothing in either repository asked. It accepted
        the single character `=` and refused the name `equal`, so it looked
        like it handled punctuation while refusing a quarter of the vocabulary
        `Session.press_key` documents -- including every name `send_keys`
        builds a chord from, since `resolve_char_key` hands it a key *name*.

        Its resolver is a module function with no session behind it, so there
        was even less to arrange here than for uinput. The only reason this
        test did not exist is that nobody wrote it.
        """
        portal = pytest.importorskip(
            "pyguitest.backends.portal",
            reason="this pyguitest has no portal backend",
        )
        refused = set()
        for name in _every_recorded_name():
            try:
                portal._keysym_for_name(name)
            except ValueError:
                refused.add(name)
        known = set(_UNPRESSABLE_ON_PORTAL)
        assert refused == known, (
            "the names the portal transport refuses are not the ones this "
            f"repository knows about: unexpected {sorted(refused - known)}, "
            f"no longer refused {sorted(known - refused)}. The portal takes a "
            "keysym directly, so a refusal here is a missing *name* and is "
            "fixable in `portal._NAMED_KEYSYMS` -- fix it there rather than "
            "widening this set, and never by changing what the generator emits."
        )

    def test_every_name_resolves_to_a_carbon_keycode(self):
        """macquartz, whose refusals are real and whose count was still wrong.

        A Mac keyboard has no Num Lock, so refusing `Num_Lock` is correct and
        no spelling improves it -- unlike the portal's gap. Asserted all the
        same, and by equality: this module's docstring said "exactly seven" and
        named seven, where the measured answer is twelve. A count nothing
        executes is a count that rots.
        """
        macquartz = pytest.importorskip(
            "pyguitest.backends.macquartz",
            reason="this pyguitest has no macquartz backend",
        )
        from pyguitest import CapabilityUnsupported

        # Name resolution only: `_keycode` reads the module's two static
        # tables and touches no Quartz API, which is what lets this run off a
        # Mac at all.
        backend = macquartz.MacquartzBackend.__new__(macquartz.MacquartzBackend)
        refused = set()
        for name in _every_recorded_name():
            try:
                backend._keycode(name)
            except (ValueError, CapabilityUnsupported):
                refused.add(name)
        known = set(_UNPRESSABLE_ON_MACQUARTZ)
        assert refused == known, (
            "the names pyguitest's macquartz backend refuses are not the ones "
            f"this repository knows about: unexpected {sorted(refused - known)}, "
            f"no longer refused {sorted(known - refused)}."
        )


def test_a_raw_event_with_one_spelling_logs_no_second_one():
    """The diagnostic log gains a key rather than changing one.

    `base_keysym` is None for every backend that does not fill it in and for
    every key that is not a shifted character, so a raw log written since
    this field existed reads the same as one written before it -- and the
    `keysym` half, which the analyzer's fusion pass reads out of that log, is
    untouched either way.
    """
    logged = RawEvent(kind="key_press", timestamp=1.0, keysym="Return").to_dict()
    assert logged["keysym"] == "Return"
    assert logged["base_keysym"] is None


def test_every_recorded_name_survives_the_send_keys_grammar():
    """A chord is a string `send_keys` parses, not a name handed to a backend.

    The resolvers above all accept `Pause`; the grammar read `{Pause}` as its
    own wait and refused it. So each name goes through the real parser, and
    the backend has to be asked for the key that was recorded.
    """
    from pyguitest import Session, detect
    from pyguitest.backends.base import GUIBackend
    from pyguitest.capabilities import Capability, CapabilitySet

    from pyguitest_recorder.generator.python import _hotkey_string

    class Keyboard(GUIBackend):
        name = "keyboard"
        capabilities = CapabilitySet({Capability.KEY_EVENT})

        def __init__(self):
            self.pressed = []

        def press_key(self, key):
            self.pressed.append(key)

        def release_key(self, key):
            pass

    for name in _every_recorded_name():
        backend = Keyboard()
        Session(backend, detect()).send_keys(_hotkey_string(("ctrl", name)))
        assert [key.lower() for key in backend.pressed[1:]] == [name.lower()], name
