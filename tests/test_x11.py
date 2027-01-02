"""The XRecord parse path, driven by synthetic X events.

This backend needs a live X server to *capture*, which no test suite here has.
What it does not need one for is everything after the bytes arrive: decoding a
record reply into events, folding the wheel buttons into scrolls, resolving
keysyms under the shift state, and coming apart cleanly. Those are exercised
with real `Xlib.protocol.event` structures and stand-in connections, which is
the difference between this file being written and being known to work.
"""

import contextlib
import struct
import sys
import threading
from types import SimpleNamespace

import pytest

record = pytest.importorskip("Xlib.ext.record", reason="python-xlib is not installed")
from Xlib.protocol import display as pdisplay  # noqa: E402
from Xlib.protocol import event as xevent  # noqa: E402

from pyguitest_recorder.backends import x11 as x11_module  # noqa: E402
from pyguitest_recorder.backends.base import (  # noqa: E402
    CaptureBackend,
    CaptureUnavailable,
)
from pyguitest_recorder.backends.x11 import (  # noqa: E402
    X11CaptureBackend,
    _is_case_pair,
    _Keymap,
    _keysym_names,
    _level3_modifier_mask,
    _printable,
)
from pyguitest_recorder.stopkey import StopKey  # noqa: E402


class FakeProtocolDisplay:
    """Enough of a protocol display for EventField to decode against."""

    event_classes = pdisplay.Display.event_classes

    class info:  # noqa: N801 - mirrors the attribute python-xlib exposes
        """The server's keycode range, as the connection setup reports it."""

        min_keycode = 8
        max_keycode = 255

    def get_resource_class(self, name):
        return None


class FakeConnection:
    """A display connection that answers only what the parse path asks it."""

    def __init__(self, keymap=None, modifier_mapping=None):
        self.display = FakeProtocolDisplay()
        self.keymap = keymap or {}
        self.modifier_mapping = modifier_mapping or [[] for _ in range(8)]
        self.closed = False
        self.disabled = threading.Event()
        self.pending = []
        self.queries = []

    def keycode_to_keysym(self, keycode, index):
        return self.keymap.get((keycode, index), 0)

    def get_keyboard_mapping(self, first, count):
        """The server's mapping *now*, with every call recorded.

        Which is exactly what a lagging pump must not decode an earlier key
        event by.
        """
        self.queries.append(("keyboard", first, count))
        return [
            [self.keymap.get((code, index), 0) for index in range(4)]
            for code in range(first, first + count)
        ]

    def get_modifier_mapping(self):
        self.queries.append(("modifier",))
        return self.modifier_mapping

    def pending_events(self):
        return len(self.pending)

    def next_event(self):
        return self.pending.pop(0)

    def record_disable_context(self, context):
        self.disabled.set()

    def flush(self):
        pass

    def close(self):
        self.closed = True


class FakeReply:
    """One `record_enable_context` reply carrying packed X events."""

    def __init__(self, *events, category=0, swapped=0, header=2):
        self.category = category
        self.client_swapped = swapped
        self.data = bytes([header]) + b"".join(e._binary for e in events)[1:]
        if events:
            # The first byte of a record reply is the element header, and it
            # overlaps the first event's type byte, which is why the real
            # stream is parsed from data[0] onwards rather than data[1:].
            self.data = b"".join(e._binary for e in events)


def press(detail=1, x=300, y=400, state=0):
    return xevent.ButtonPress(
        time=1,
        root=1,
        window=2,
        child=0,
        root_x=x,
        root_y=y,
        event_x=0,
        event_y=0,
        state=state,
        detail=detail,
        same_screen=1,
    )


def release(detail=1, x=300, y=400):
    return xevent.ButtonRelease(
        time=1,
        root=1,
        window=2,
        child=0,
        root_x=x,
        root_y=y,
        event_x=0,
        event_y=0,
        state=0,
        detail=detail,
        same_screen=1,
    )


def key(detail, state=0, kind=xevent.KeyPress):
    return kind(
        time=1,
        root=1,
        window=2,
        child=0,
        root_x=5,
        root_y=6,
        event_x=0,
        event_y=0,
        state=state,
        detail=detail,
        same_screen=1,
    )


def motion(x=7, y=8):
    return xevent.MotionNotify(
        time=1,
        root=1,
        window=2,
        child=0,
        root_x=x,
        root_y=y,
        event_x=0,
        event_y=0,
        state=0,
        detail=0,
        same_screen=1,
    )


def backend(keymap=None, screen=0, level3_mask=None, stop_key=None, numlock_mask=None):
    made = X11CaptureBackend(screen=screen, stop_key=stop_key)
    made._control = FakeConnection(keymap)
    made._pump = FakeConnection(keymap)
    made._keymap = _keymap_of(keymap)
    made._keysyms = _keysym_names({"XK": __import__("Xlib.XK", fromlist=["XK"])})
    made._level3_mask = level3_mask
    made._numlock_mask = numlock_mask
    # `_level_counts` left None: the width-blind layout, as in production
    # against a server with no fetchable XKB map. The width-exercising tests
    # set it themselves; `_group_owns_index` reads it directly.
    return made


# The core keymap index XKB's flattening puts the active group's active level
# at (`XkbGetCoreMap`), measured live on GhostBSD 26.1 / Xorg -- see
# `X11CaptureBackend._level_pair`. Group 1 is 0/1 and 4/5, group 2 base is
# 2/3, and the group rides in state bits 13-14.
_GROUP_STATE = {0: 0x0000, 1: 0x2000, 2: 0x4000}
_LEVEL3_BIT = 1 << 7  # a real ISO_Level3_Shift modifier bit (mod7), as measured


def _keymap_of(keymap):
    """The `_Keymap` a `{(keycode, index): keysym}` table describes."""
    rows = {}
    for (code, index), keysym in (keymap or {}).items():
        row = rows.setdefault(code, [])
        row.extend([0] * (index + 1 - len(row)))
        row[index] = keysym
    return _Keymap(rows)


def change_keyboard_mapping(first, rows):
    """A recorded ChangeKeyboardMapping request, as a client sends it."""
    per = max(len(row) for row in rows)
    body = b"".join(
        keysym.to_bytes(4, sys.byteorder)
        for row in rows
        for keysym in row + [0] * (per - len(row))
    )
    length = (8 + len(body)) // 4
    return (
        bytes([100, len(rows)])
        + length.to_bytes(2, sys.byteorder)
        + bytes([first, per, 0, 0])
        + body
    )


def set_modifier_mapping(modifiers):
    """A recorded SetModifierMapping request: eight rows of keycodes."""
    per = max(1, *(len(codes) for codes in modifiers))
    codes = b"".join(bytes(row + [0] * (per - len(row))) for row in modifiers)
    pad = (-len(codes)) % 4
    length = (4 + len(codes) + pad) // 4
    return bytes([118, per]) + length.to_bytes(2, sys.byteorder) + codes + b"\0" * pad


def requested(data, swapped=0):
    """A record reply carrying client requests rather than server events."""
    reply = FakeReply(category=1, swapped=swapped)
    reply.data = data
    return reply


def notify(request=1, first=0, count=0):
    return xevent.MappingNotify(
        sequence_number=0, request=request, first_keycode=first, count=count
    )


def escape_backend(stop_key=None):
    """A backend whose keycode 9 is Escape, which the stop key is by default."""
    from Xlib import XK

    return backend(keymap={(9, 0): XK.XK_Escape}, stop_key=stop_key)


def drain(made):
    events = []
    while not made._queue.empty():
        events.append(made._queue.get_nowait())
    return events


def test_a_press_and_release_pair_come_through_with_root_coordinates():
    made = backend()
    made._handle(FakeReply(press(), release()))
    got = drain(made)
    assert [e.kind for e in got] == ["button_press", "button_release"]
    assert (got[0].x, got[0].y) == (300, 400)
    assert got[0].button == 1


def test_every_event_packed_into_one_reply_is_parsed():
    made = backend()
    made._handle(FakeReply(motion(), press(), release(), motion()))
    assert [e.kind for e in drain(made)] == [
        "motion",
        "button_press",
        "button_release",
        "motion",
    ]


def test_the_wheel_buttons_become_scrolls_in_pyguitest_signs():
    # X11 reports the wheel as buttons 4-7. dy positive is up and dx positive
    # is right, matching Session.scroll -- the conversion happens here so
    # nothing downstream has to know X11's convention.
    made = backend()
    made._handle(FakeReply(press(4), press(5), press(6), press(7)))
    got = drain(made)
    assert [(e.dx, e.dy) for e in got] == [(0, 1), (0, -1), (-1, 0), (1, 0)]
    assert {e.kind for e in got} == {"scroll"}


def test_a_wheel_release_is_not_a_second_scroll():
    made = backend()
    made._handle(FakeReply(press(4), release(4)))
    assert [e.kind for e in drain(made)] == ["scroll"]


def test_a_key_resolves_to_its_keysym_name_and_the_character_it_typed():
    from Xlib import XK

    made = backend(keymap={(38, 0): XK.XK_a, (38, 1): XK.XK_A})
    made._handle(FakeReply(key(38)))
    got = drain(made)[0]
    assert (got.kind, got.keysym, got.text) == ("key_press", "a", "a")


def test_os_key_autorepeat_is_dropped():
    """A press for a key already held is a repeat, and does not reach the queue.

    Measured on a live Xorg session (Mint/Cinnamon): holding one key for
    two seconds delivered 12 KeyPress events and a single KeyRelease
    through XRecord -- repeats arrive press-only, so the held set is enough
    to recognise them. Everything downstream assumes autorepeat is already
    gone: left in, a held stop key satisfied StopKey's "pressed twice" and
    truncated a recording, and a held chord emitted one HotKey per tick.
    """
    from Xlib import XK

    made = backend(keymap={(38, 0): XK.XK_a, (38, 1): XK.XK_A})
    made._handle(FakeReply(key(38)))  # real press
    for _ in range(5):
        made._handle(FakeReply(key(38)))  # autorepeat
    made._handle(FakeReply(key(38, kind=xevent.KeyRelease)))
    assert [event.kind for event in drain(made)] == ["key_press", "key_release"]


def test_a_press_after_a_release_is_a_real_tap_again():
    """The guard must not swallow deliberate repeated taps."""
    from Xlib import XK

    made = backend(keymap={(38, 0): XK.XK_a, (38, 1): XK.XK_A})
    for _ in range(3):
        made._handle(FakeReply(key(38)))
        made._handle(FakeReply(key(38, kind=xevent.KeyRelease)))
    kinds = [event.kind for event in drain(made)]
    assert kinds == ["key_press", "key_release"] * 3


def test_a_restart_does_not_inherit_the_previous_run_held_keys(monkeypatch):
    """A key down when a run ended must not shadow the next run's first tap.

    `stop()` leaves the backend startable again -- it clears the pump
    thread rather than ending the instance -- so the held set has to be
    separated per run. Left alone, a recording stopped while any key was
    down (the stop chord itself is a key) silently dropped that key's first
    real press next time, as autorepeat for a hold that had already ended.

    The restart here is made to fail at its first connection, which is
    enough: the clear happens before anything is opened, so this pins the
    separation without starting a second pump thread against a fake
    server.
    """
    from Xlib import XK

    made = backend(keymap={(38, 0): XK.XK_a, (38, 1): XK.XK_A})
    made._handle(FakeReply(key(38)))  # a press, never released
    assert [event.kind for event in drain(made)] == ["key_press"]
    assert made._down == {38}

    made.stop()
    monkeypatch.setattr(
        x11_module,
        "_connect",
        lambda xlib, name: (_ for _ in ()).throw(CaptureUnavailable("no server")),
    )
    with pytest.raises(CaptureUnavailable):
        made.start()
    assert made._down == set()


def test_a_restart_delivers_the_new_runs_events_instead_of_ending_at_once(monkeypatch):
    """A second run on the same backend is a recording, not an empty stream.

    `start()`'s docstring has always promised the instance is startable
    again, and three pieces of per-run state said otherwise: `_finished`,
    set when the stop chord completed, made the restarted pump drop
    everything it parsed; and the end-of-stream markers `stop()` and
    `_run`'s finally had put on the reused queue made `events()` return
    before reaching anything the new run captured. The recorder's win32
    backend fixed exactly this class (its `start()` takes a fresh queue and
    resets the rest), and there is nothing different about this one.
    """
    from Xlib import XK

    gates = []

    class Fake(FakeConnection):
        """A connection whose record context can be enabled once per run."""

        def __init__(self):
            super().__init__(keymap={(9, 0): XK.XK_Escape})

        def query_extension(self, name):
            return True

        def record_create_context(self, *args):
            # One gate per run, created before that run's pump starts, so a
            # stop() in the first run cannot let the second run's pump
            # straight back out again.
            gates.append(threading.Event())
            return object()

        def record_enable_context(self, context, callback):
            gates[-1].wait(timeout=5)

        def record_free_context(self, context):
            pass

        def record_disable_context(self, context):
            for gate in gates:
                gate.set()

    monkeypatch.setattr(x11_module, "_connect", lambda xlib, name: Fake())
    made = X11CaptureBackend(stop_key=StopKey())

    made.start()
    made._handle(FakeReply(key(9), key(9, kind=xevent.KeyRelease), key(9)))
    assert made.stop_pressed_at is not None
    assert [e.kind for e in made.events()] == [
        "key_press",
        "key_release",
        "key_press",
    ]
    made.stop()

    made.start()
    assert made.stop_pressed_at is None, (
        "the previous run's stop press is not this one's"
    )
    made._handle(FakeReply(key(9)))
    made.stop()
    assert [e.kind for e in made.events()] == ["key_press"]


def test_two_different_keys_held_at_once_are_both_reported():
    """The held set is per keycode, not a single flag."""
    from Xlib import XK

    made = backend(keymap={(38, 0): XK.XK_a, (39, 0): XK.XK_s})
    made._handle(FakeReply(key(38)))
    made._handle(FakeReply(key(39)))
    made._handle(FakeReply(key(38)))  # repeat of the first
    assert [event.keysym for event in drain(made)] == ["a", "s"]


def test_the_shift_state_picks_the_shifted_keysym():
    from Xlib import XK

    made = backend(keymap={(38, 0): XK.XK_a, (38, 1): XK.XK_A})
    made._handle(FakeReply(key(38, state=1)))
    got = drain(made)[0]
    assert (got.keysym, got.text) == ("A", "A")


def test_a_shifted_character_also_records_the_base_keysym():
    """The keysym that was typed, and the one a chord over it has to name.

    `plus` is right for text and unreplayable as a key name: `uinput`,
    `win32`, `macquartz` and the portal transport all refuse a
    shifted-character keysym, so the base spelling travels beside it for
    the chord path to use. See
    `analyzer/normalize.py`'s `_on_key_press`.
    """
    from Xlib import XK

    made = backend(keymap={(21, 0): XK.XK_equal, (21, 1): XK.XK_plus})
    made._handle(FakeReply(key(21, state=x11_module._SHIFT_MASK)))
    got = drain(made)[0]
    assert (got.keysym, got.text) == ("plus", "+")
    assert got.base_keysym == "equal"


def test_a_key_that_is_its_own_base_records_no_second_spelling():
    # None rather than a copy of `keysym`: the field says "the chord wants a
    # different name than the text did", and for most keys it does not.
    from Xlib import XK

    made = backend(keymap={(38, 0): XK.XK_a, (38, 1): XK.XK_A})
    made._handle(FakeReply(key(38)))
    assert drain(made)[0].base_keysym is None


def test_the_keypad_is_not_renamed_to_its_level_zero_legend():
    """Shift moves the keypad's level, and its unshifted member is another key.

    The guard, and the measurement that makes it one. A keypad keycode carries
    `[KP_Home, KP_7]`, so Shift+KP_7 resolves to `KP_7` -- correct -- while the
    unshifted member of that pair is `KP_Home`: the key's *other legend*, not an
    unshifted spelling of this one. Offered as a base it renamed a recorded
    Ctrl+KP_7 to a key neither pyguitest's uinput backend nor its win32 one has
    a name for at all (there is no `KEY_KP_HOME`, and no virtual key either),
    turning a chord that replayed everywhere into one that replays on X11 alone.
    `KP_Home` names no character, which is exactly what the guard tests -- the
    same rule `_xkb._base_spelling` applies on the other capture path.
    """
    from Xlib import XK

    made = backend(keymap={(79, 0): XK.XK_KP_Home, (79, 1): XK.XK_KP_7})
    made._handle(FakeReply(key(79, state=x11_module._SHIFT_MASK)))
    got = drain(made)[0]
    assert got.keysym == "KP_7"
    assert got.base_keysym is None


@pytest.mark.parametrize(
    ("unshifted", "shifted", "resolved", "base"),
    [
        ("XK_Tab", "XK_ISO_Left_Tab", "ISO_Left_Tab", "Tab"),
        ("XK_Print", "XK_Sys_Req", "Sys_Req", "Print"),
        ("XK_Pause", "XK_Break", "Break", "Pause"),
    ],
)
def test_a_shift_pair_of_named_keys_offers_the_base_it_can_press(
    unshifted, shifted, resolved, base
):
    """The pairs whose members are both keys, and which of them can be pressed.

    Neither member of these three is a character, so the character rule
    declined them and the chord kept `ISO_Left_Tab`/`Sys_Req`/`Break` --
    measured against pyguitest 0.35.0, refused by uinput, win32 and macquartz
    (`Break` by uinput and macquartz, `Sys_Req` by win32 and macquartz). A
    recorded Ctrl+Shift+Tab therefore generated
    `gui.send_keys("^(+({ISO_Left_Tab}))")` and raised on replay anywhere but
    X11 and the portal, for the commonest "previous tab" chord there is.

    What separates these from the keypad is not readable in the keysyms, so it
    is not read there: the base is offered when it is a name every replay
    backend accepts -- `PORTABLE_BASE_KEYS`, held to that claim by
    `tests/test_keysyms.py`. `Tab`, `Print` and `Pause` are; `KP_Home` and
    `KP_Delete` are not, which is `test_the_keypad_is_not_renamed_*` below.
    """
    from Xlib import XK

    made = backend(
        keymap={(23, 0): getattr(XK, unshifted), (23, 1): getattr(XK, shifted)}
    )
    made._handle(FakeReply(key(23, state=x11_module._SHIFT_MASK)))
    got = drain(made)[0]
    assert got.keysym == resolved
    assert got.base_keysym == base


def test_a_shift_pair_whose_base_no_backend_can_press_still_offers_none():
    """The keypad's decimal key, which is the guard's shape without the digit.

    `[KP_Delete, KP_Decimal]` is a real pair on a real keymap, and both
    members are named keys -- so the character rule is no help and the only
    thing that declines it is `KP_Delete` not being pressable: measured,
    pyguitest's uinput, win32 and macquartz backends all refuse that name,
    while `KP_Decimal` is accepted by every one of them. Renaming the key
    would have taken a working chord and broken it on three backends.
    """
    from Xlib import XK

    made = backend(keymap={(91, 0): XK.XK_KP_Delete, (91, 1): XK.XK_KP_Decimal})
    made._handle(FakeReply(key(91, state=x11_module._SHIFT_MASK)))
    got = drain(made)[0]
    assert got.keysym == "KP_Decimal"
    assert got.base_keysym is None


def test_an_altgr_level_base_is_offered_and_is_not_a_portable_name():
    """A stated limit of the X11 path, not a case the base spelling fixes.

    AltGr is level 3 of the *active group*, and the unshifted member of that
    level's pair is the AltGr keysym itself -- `at` here, `asciitilde`'s
    partner. Both names are characters, so the guard offers `at`, which
    pyguitest's uinput and win32 backends both refuse: the chord is no worse
    than the `asciitilde` it replaces, and no better. The limit is a property
    of AltGr levels, not of reading the wrong index -- which is why it stands
    unchanged now that the index is right (4/5, group 1's AltGr pair, not 2/3
    which is a second layout's base).
    """
    from Xlib import XK

    made = backend(
        keymap={
            (10, 0): XK.XK_1,
            (10, 1): XK.XK_exclam,
            (10, 4): XK.XK_at,
            (10, 5): XK.XK_asciitilde,
        },
        level3_mask=_LEVEL3_BIT,
    )
    made._handle(FakeReply(key(10, state=_LEVEL3_BIT | x11_module._SHIFT_MASK)))
    got = drain(made)[0]
    assert (got.keysym, got.base_keysym) == ("asciitilde", "at")


def test_the_base_keysym_reaches_the_raw_diagnostic_log():
    from Xlib import XK

    made = backend(keymap={(21, 0): XK.XK_equal, (21, 1): XK.XK_plus})
    made._handle(FakeReply(key(21, state=x11_module._SHIFT_MASK)))
    assert drain(made)[0].to_dict()["base_keysym"] == "equal"


def test_a_key_with_no_shifted_mapping_falls_back_to_the_unshifted_one():
    from Xlib import XK

    made = backend(keymap={(36, 0): XK.XK_Return})
    made._handle(FakeReply(key(36, state=1)))
    got = drain(made)[0]
    # Return is not printable, so it stays a named key rather than text --
    # which is what keeps `gui.tap_key("Return")` out of `gui.type_text`.
    assert (got.keysym, got.text) == ("Return", "")


def test_altgr_reads_the_level_three_keysym_at_index_four():
    """The AltGr fix, in the shape the live bug had.

    On `us(intl)` keycode 24 is `q Q q Q adiaeresis Adiaeresis` -- level 3
    (AltGr) at index 4. The old code read index 2 for AltGr, which is a copy
    of index 0 on a single layout, so AltGr+q recorded as plain `q` and the
    accented character was dropped. Measured end to end on GhostBSD 26.1 /
    Xorg: before, the generated script typed `q`; after, `ä`.
    """
    from Xlib import XK

    made = backend(
        keymap={
            (24, 0): XK.XK_q,
            (24, 1): XK.XK_Q,
            (24, 2): XK.XK_q,
            (24, 3): XK.XK_Q,
            (24, 4): XK.XK_adiaeresis,
            (24, 5): XK.XK_Adiaeresis,
        },
        level3_mask=_LEVEL3_BIT,
    )
    made._handle(FakeReply(key(24, state=_LEVEL3_BIT)))
    got = drain(made)[0]
    assert (got.keysym, got.text) == ("adiaeresis", "ä")


def test_a_second_layout_group_reads_its_own_base_from_the_state():
    """The group fix: the active group rides in state bits 13-14.

    `us,ru` keycode 24 flattens to `q Q Cyrillic_shorti Cyrillic_SHORTI`, and
    with the Russian group active the event's state carries 0x2000. The old
    code ignored those bits entirely and always read group 1, recording `q`
    for a Cyrillic й; reading the group puts it at index 2. Measured live.
    """
    from Xlib import XK

    made = backend(
        keymap={
            (24, 0): XK.XK_q,
            (24, 1): XK.XK_Q,
            (24, 2): XK.XK_Cyrillic_shorti,
            (24, 3): XK.XK_Cyrillic_SHORTI,
        },
    )
    made._handle(FakeReply(key(24, state=_GROUP_STATE[1])))
    got = drain(made)[0]
    assert got.keysym == "Cyrillic_shorti"


def test_no_level3_bound_reads_the_base_level():
    from Xlib import XK

    # This backend never found a Mode_switch/ISO_Level3_Shift key
    # (level3_mask=None, the default for every layout with no third level),
    # so AltGr is unreachable and the base level is read even if a stray
    # modifier bit is set. The group bits here are still zero.
    made = backend(
        keymap={(10, 0): XK.XK_1, (10, 1): XK.XK_exclam, (10, 4): XK.XK_at},
    )
    made._handle(FakeReply(key(10, state=_LEVEL3_BIT)))
    got = drain(made)[0]
    assert got.keysym == "1"


def test_group_two_altgr_falls_back_to_its_base_level():
    """A secondary layout's AltGr is not placeable, so it reads that group's base.

    Group 2's level-3 index is `width(group 1) + 2`, which the flattened core
    row does not carry, so `_level_pair` returns group 2's base pair (2/3)
    rather than guess. Right group, wrong level -- bounded, not a confident
    wrong character -- and the record-side of the limit pyguitest documents
    for playback.
    """
    from Xlib import XK

    made = backend(
        keymap={
            (24, 0): XK.XK_q,
            (24, 1): XK.XK_Q,
            (24, 2): XK.XK_Cyrillic_shorti,
            (24, 3): XK.XK_Cyrillic_SHORTI,
        },
        level3_mask=_LEVEL3_BIT,
    )
    made._handle(FakeReply(key(24, state=_GROUP_STATE[1] | _LEVEL3_BIT)))
    got = drain(made)[0]
    assert got.keysym == "Cyrillic_shorti"


def test_a_third_group_falls_back_to_the_base_level():
    # A third-or-later group is appended at a width-dependent offset the core
    # row does not carry, so it falls back to group 1's base (0/1). Best
    # effort, documented at `_level_pair`.
    from Xlib import XK

    made = backend(
        keymap={(24, 0): XK.XK_q, (24, 1): XK.XK_Q, (24, 2): XK.XK_a, (24, 6): XK.XK_z},
    )
    made._handle(FakeReply(key(24, state=_GROUP_STATE[2])))
    got = drain(made)[0]
    assert got.keysym == "q"


def test_altgr_on_a_two_level_active_group_records_its_base_not_a_later_group():
    """CodeRabbit: core index 4/5 is group 1's AltGr only if group 1 is 4 wide.

    On `us,de` with `us` (two levels) active, keycode 24 flattens to
    `q Q q Q at section` -- indices 4/5 are *de's* AltGr, not us's. An AltGr
    press us cannot reach produced plain `q`; without the width check the
    recorder read index 4 and recorded `@`, a confident wrong character from a
    different group. The per-key width (us = 2) refuses 4/5 and falls back to
    the base, the record-side of playback's `_active_group_owns`.
    """
    from Xlib import XK

    made = backend(
        keymap={
            (24, 0): XK.XK_q,
            (24, 1): XK.XK_Q,
            (24, 2): XK.XK_q,
            (24, 3): XK.XK_Q,
            (24, 4): XK.XK_at,
            (24, 5): XK.XK_section,
        },
        level3_mask=_LEVEL3_BIT,
    )
    made._level_counts = {(24, 0): 2, (24, 1): 4}
    made._handle(FakeReply(key(24, state=_LEVEL3_BIT)))
    got = drain(made)[0]
    assert got.keysym == "q"


def test_altgr_on_a_four_level_active_group_still_reads_its_own_altgr():
    """The common us(intl) case must not regress when a width is present.

    Group 1 IS four wide here, so the width check admits index 4 and AltGr+q
    still records `ä`. This is the partner of the two-level case above: the
    width is what tells them apart, and the accented-character path that the
    whole AltGr fix exists for stays intact.
    """
    from Xlib import XK

    made = backend(
        keymap={
            (24, 0): XK.XK_q,
            (24, 1): XK.XK_Q,
            (24, 2): XK.XK_q,
            (24, 3): XK.XK_Q,
            (24, 4): XK.XK_adiaeresis,
            (24, 5): XK.XK_Adiaeresis,
        },
        level3_mask=_LEVEL3_BIT,
    )
    made._level_counts = {(24, 0): 4}
    made._handle(FakeReply(key(24, state=_LEVEL3_BIT)))
    got = drain(made)[0]
    assert (got.keysym, got.text) == ("adiaeresis", "ä")


def test_group_owns_index_decides_by_the_per_key_width():
    # Core index 4 is level 2 (needs 3 levels), index 5 is level 3 (needs 4).
    made = backend()
    made._level_counts = {(24, 0): 3}
    assert made._group_owns_index(24, 0, 4) is True  # a 3-wide group owns L2
    assert made._group_owns_index(24, 0, 5) is False  # but not L3
    # Base pairs and any non-active-group index are owned without a width.
    assert made._group_owns_index(24, 0, 0) is True
    assert made._group_owns_index(24, 1, 4) is True
    # Width unknown -- no counts, empty counts, or this key absent -- is owned,
    # so a server with no fetchable XKB map keeps the flattened layout.
    for counts in (None, {}, {(99, 0): 2}):
        made._level_counts = counts
        assert made._group_owns_index(24, 0, 4) is True


def test_the_xkb_map_wire_parse_reads_per_key_widths():
    """`_parse_xkb_map_widths` over a hand-built reply, stride and all.

    Two types -- a two-level with no map entries, and a four-level with two
    map entries *and* a preserve block, the variable part whose stride would
    skew every later offset if it were wrong. Then *two* keys, each carrying a
    real (non-zero) symbol count and pointing at the two types in opposite
    order: the second key is only reached, and its swapped widths only read,
    if the parser advances past the first key's `nSyms * 4` symbols correctly
    -- a one-key fixture would pass even if that stride were dropped. The byte
    layout is `XKBproto.h`'s, shared with pyguitest's parser and live-validated
    there.
    """
    type0 = struct.pack("=BBHBBBB", 0, 0, 0, 2, 0, 0, 0)  # 2 levels, no entries
    type1 = struct.pack("=BBHBBBB", 0, 0, 0, 4, 2, 1, 0)  # 4 levels, 2 entries
    type1 += b"\x00" * (2 * 8)  # two 8-byte map entries
    type1 += b"\x00" * (2 * 4)  # preserve set -> two 4-byte mods descriptors
    # Key 24: group 0 -> type 0 (width 2), group 1 -> type 1 (width 4), two
    # groups, eight keysyms to skip. Key 25: the type indices swapped, four
    # keysyms. The two differ, so a dropped sym stride misreads the second.
    sym0 = struct.pack("=BBBBBBH", 0, 1, 0, 0, 2, 4, 8) + b"\x00" * (8 * 4)
    sym1 = struct.pack("=BBBBBBH", 1, 0, 0, 0, 2, 4, 4) + b"\x00" * (4 * 4)
    widths = x11_module._parse_xkb_map_widths(
        type0 + type1 + sym0 + sym1, n_types=2, first_key_sym=24, n_key_syms=2
    )
    assert widths == {(24, 0): 2, (24, 1): 4, (25, 0): 4, (25, 1): 2}


def test_refresh_level_counts_reads_from_the_control_connection(monkeypatch):
    # The widths come from the control connection -- the one the rows load
    # from -- so a row and its widths are one map instant. `_refresh_level_counts`
    # replaces `_level_counts` with that read.
    made = backend()
    made._xkb = (135, object)  # opcode + GetMap, as `_enable_xkb_extension` returns
    seen = []

    def fake(display, opcode, get_map):
        seen.append((display, opcode, get_map))
        return {(24, 0): 4}

    monkeypatch.setattr(x11_module, "_read_group_widths", fake)
    made._control = "<control-connection>"
    made._refresh_level_counts()
    assert made._level_counts == {(24, 0): 4}
    assert seen == [("<control-connection>", 135, object)]


def test_a_failed_width_read_drops_to_width_blind(monkeypatch):
    # A read that fails after a row change must NOT keep the previous map's
    # widths -- they would authorize an AltGr slot in a row they no longer
    # describe (the `@`-for-`q` bug). None is the honest width-blind state.
    made = backend()
    made._xkb = (135, object)
    made._level_counts = {(24, 0): 4}
    monkeypatch.setattr(x11_module, "_read_group_widths", lambda *a: None)
    made._refresh_level_counts()
    assert made._level_counts is None


def test_no_xkb_leaves_the_widths_width_blind():
    # No XKB on the control connection -> no widths -> the flattened layout.
    made = backend()
    made._xkb = None
    made._level_counts = {(24, 0): 4}
    made._refresh_level_counts()
    assert made._level_counts is None


def test_a_refreshed_width_lets_altgr_reach_the_new_level(monkeypatch):
    """A refresh beside a row load lets a now-four-wide group reach its AltGr.

    Widths start at 2 for keycode 24; a mapping change re-reads them and the
    server now reports 4. After the refresh, AltGr+q resolves `ä`, not the
    refused base -- the widths and the row read together from one connection.
    """
    from Xlib import XK

    made = backend(
        keymap={
            (24, 0): XK.XK_q,
            (24, 1): XK.XK_Q,
            (24, 2): XK.XK_q,
            (24, 3): XK.XK_Q,
            (24, 4): XK.XK_adiaeresis,
            (24, 5): XK.XK_Adiaeresis,
        },
        level3_mask=_LEVEL3_BIT,
    )
    made._level_counts = {(24, 0): 2}
    made._xkb = (135, object)
    monkeypatch.setattr(x11_module, "_read_group_widths", lambda *a: {(24, 0): 4})
    made._refresh_level_counts()
    made._handle(FakeReply(key(24, state=_LEVEL3_BIT)))
    got = drain(made)[0]
    assert got.keysym == "adiaeresis"


def test_capslock_shifts_a_letter_like_a_second_shift():
    from Xlib import XK

    made = backend(keymap={(38, 0): XK.XK_a, (38, 1): XK.XK_A})
    made._handle(FakeReply(key(38, state=x11_module._LOCK_MASK)))
    got = drain(made)[0]
    assert (got.keysym, got.text) == ("A", "A")


def test_shift_cancels_capslock_on_a_letter():
    from Xlib import XK

    made = backend(keymap={(38, 0): XK.XK_a, (38, 1): XK.XK_A})
    state = x11_module._LOCK_MASK | x11_module._SHIFT_MASK
    made._handle(FakeReply(key(38, state=state)))
    got = drain(made)[0]
    # Shift+CapsLock on a letter types lowercase, matching a real keyboard.
    assert (got.keysym, got.text) == ("a", "a")


def test_capslock_does_not_affect_digits_or_punctuation():
    from Xlib import XK

    made = backend(keymap={(10, 0): XK.XK_1, (10, 1): XK.XK_exclam})
    made._handle(FakeReply(key(10, state=x11_module._LOCK_MASK)))
    got = drain(made)[0]
    # Lock has no case pair to latch onto here, so it is simply ignored --
    # a real CapsLock does not turn "1" into "!".
    assert (got.keysym, got.text) == ("1", "1")


_NUMLOCK = 1 << 4  # Mod2, where every X server this was measured on binds it


def _keypad_seven():
    """The keypad 7 as a real X keymap carries it: KP_Home under KP_7."""
    from Xlib import XK

    return {(79, 0): XK.XK_KP_Home, (79, 1): XK.XK_KP_7}


def test_a_pump_that_outlived_the_join_refuses_the_next_recording():
    """CodeRabbit caught this: the stale pump writes into the new queue.

    `stop()` joins the pump for a bounded 2s and clears `self._thread`
    before joining, so a pump the X server never released is forgotten. Its
    `finally` then puts `_SENTINEL` through `self._queue` -- which `start()`
    has replaced -- ending the *next* recording the moment that thread
    returns, under a clean exit. A recording that captures nothing and says
    nothing is the worst available outcome, so starting is refused instead.
    """
    made = backend()
    made._stale_pump = SimpleNamespace(is_alive=lambda: True)
    with pytest.raises(CaptureUnavailable) as caught:
        made.start()
    message = str(caught.value)
    assert "has not exited" in message
    assert "new process" in message


def test_a_stale_pump_that_has_since_finished_is_forgotten(monkeypatch):
    # It wrote its sentinel into the queue it was started with, not the one
    # `start()` is about to make, so there is nothing to refuse. The connect
    # is stubbed out: this must not open the developer's own display.
    monkeypatch.setattr(
        x11_module,
        "_connect",
        lambda xlib, name: (_ for _ in ()).throw(CaptureUnavailable("no server")),
    )
    made = backend()
    made._stale_pump = SimpleNamespace(is_alive=lambda: False)
    with contextlib.suppress(CaptureUnavailable):
        made.start()
    assert made._stale_pump is None


def test_numlock_resolves_the_keypad_to_its_numeric_legend():
    """The defect a live run found, with the application as the oracle.

    Measured on Mint 22.3 (Cinnamon/X11, 2026-12-07): Num Lock on, a bare
    keypad 7 injected through XTEST put `7` in a QLineEdit while this backend
    recorded `KP_Home` -- so the generated script pressed Home where the
    recording had typed a digit. Num Lock is the keypad's Shift and had no
    handling here at all; CapsLock's half of the same core-protocol rule was
    implemented and this half was not.
    """
    made = backend(keymap=_keypad_seven(), numlock_mask=_NUMLOCK)
    made._handle(FakeReply(key(79, state=_NUMLOCK)))
    got = drain(made)[0]
    assert got.keysym == "KP_7"


def test_shift_cancels_numlock_on_the_keypad():
    # The protocol XORs them, exactly as it does Shift and CapsLock: with
    # Num Lock on, Shift returns the other legend.
    made = backend(keymap=_keypad_seven(), numlock_mask=_NUMLOCK)
    made._handle(FakeReply(key(79, state=_NUMLOCK | x11_module._SHIFT_MASK)))
    got = drain(made)[0]
    assert got.keysym == "KP_Home"


def test_numlock_off_leaves_the_keypad_on_its_other_legend():
    # Not a regression guard for the fix so much as the reason the fix needed
    # measuring: `KP_Home` was the right answer all along for this state, and
    # that is what made the wrong one look plausible.
    made = backend(keymap=_keypad_seven(), numlock_mask=_NUMLOCK)
    made._handle(FakeReply(key(79, state=0)))
    got = drain(made)[0]
    assert got.keysym == "KP_Home"


def test_numlock_does_not_touch_a_key_outside_the_keypad():
    # The condition is the shifted member being a keypad keysym, the way
    # CapsLock's is the pair being a case pair. A real Num Lock does not turn
    # "1" into "!" or "a" into "A".
    from Xlib import XK

    for code, pair, expected in (
        (10, {(10, 0): XK.XK_1, (10, 1): XK.XK_exclam}, "1"),
        (38, {(38, 0): XK.XK_a, (38, 1): XK.XK_A}, "a"),
    ):
        made = backend(keymap=pair, numlock_mask=_NUMLOCK)
        made._handle(FakeReply(key(code, state=_NUMLOCK)))
        assert drain(made)[0].keysym == expected


def test_a_keyboard_with_no_numlock_bound_reads_the_keypad_unshifted():
    # `_numlock_mask` is None when nothing is bound to Num_Lock, and the
    # keypad then reads as the keyboard actually produces it.
    made = backend(keymap=_keypad_seven(), numlock_mask=None)
    made._handle(FakeReply(key(79, state=_NUMLOCK)))
    assert drain(made)[0].keysym == "KP_Home"


def test_an_unmapped_keycode_is_reported_rather_than_dropped():
    made = backend()
    made._handle(FakeReply(key(200)))
    assert drain(made)[0].keysym == ""


def test_each_press_is_decoded_by_the_mapping_in_force_when_it_was_made():
    """A remap overtaking a buffered key event does not rename it.

    `xdotool type` types text outside the base layout through one spare
    keycode, remapped to each character in turn. A pump running behind
    used to decode every press through the server's mapping at the time
    it got there -- the *last* character's -- so a fast "ab" could record
    as "bb". The remap requests are recorded in the same ordered stream as
    the presses, and each press is now decoded by the one before it.
    """
    from Xlib import XK

    # The server has already moved on to "b" by the time any of it is read.
    made = backend(keymap={(255, 0): XK.XK_b})
    made._keymap = _Keymap()
    made._handle(requested(change_keyboard_mapping(255, [[XK.XK_a]])))
    made._handle(FakeReply(notify(first=255, count=1), notify(first=255, count=1)))
    made._handle(FakeReply(key(255), key(255, kind=xevent.KeyRelease)))
    made._handle(requested(change_keyboard_mapping(255, [[XK.XK_b]])))
    made._handle(FakeReply(notify(first=255, count=1), key(255)))
    # The release belongs in the stream: xdotool presses and releases the
    # spare keycode for each character, and capture now drops a press of a
    # keycode it already holds down (that shape is autorepeat, not a key).
    # The release is decoded through the same mapping as its press.
    assert [(e.kind, e.text) for e in drain(made)] == [
        ("key_press", "a"),
        ("key_release", "a"),
        ("key_press", "b"),
    ]
    # Every copy of both notifies came from a request already seen, so the
    # server -- which could only answer "b" -- was never asked.
    assert made._control.queries == []


def test_a_remap_the_server_never_confirmed_is_not_applied():
    # A request can fail (BadValue, or MappingBusy for a modifier change),
    # and then no MappingNotify follows it: the next event ends the chance.
    from Xlib import XK

    made = backend(keymap={(38, 0): XK.XK_a})
    made._handle(requested(change_keyboard_mapping(38, [[XK.XK_z]])))
    made._handle(FakeReply(key(38)))
    made._handle(FakeReply(notify(first=38, count=1)))
    assert drain(made)[0].text == "a"


def test_a_remap_with_no_request_behind_it_is_read_back_from_the_server():
    # XKB remaps -- setxkbmap, a desktop's layout switch -- are not core
    # requests, so the notify arrives with nothing staged and the server
    # is the only source of the new mapping.
    from Xlib import XK

    made = backend(keymap={(38, 0): XK.XK_q})
    made._keymap = _keymap_of({(38, 0): XK.XK_a})
    made._handle(FakeReply(notify(first=38, count=1), key(38)))
    assert drain(made)[0].text == "q"
    assert ("keyboard", 38, 1) in made._control.queries


def test_a_byte_swapped_clients_remap_is_read_back_from_the_server():
    from Xlib import XK

    made = backend(keymap={(38, 0): XK.XK_q})
    made._keymap = _keymap_of({(38, 0): XK.XK_a})
    made._handle(requested(change_keyboard_mapping(38, [[XK.XK_z]]), swapped=1))
    made._handle(FakeReply(notify(first=38, count=1), key(38)))
    assert drain(made)[0].text == "q"


def test_a_modifier_remap_mid_recording_moves_altgr():
    # Which modifier bit is AltGr (level 3) is found at start; a remap that
    # binds ISO_Level3_Shift afterwards has to be picked up, or every AltGr
    # press after it reads at the base level. The AltGr keysym sits at index
    # 4, as the real flattening puts a single layout's level 3.
    from Xlib import XK

    XK.load_keysym_group("xkb")
    table = {
        (108, 0): XK.XK_ISO_Level3_Shift,
        (10, 0): XK.XK_1,
        (10, 1): XK.XK_exclam,
        (10, 4): XK.XK_at,
    }
    made = backend(keymap=table)
    modifiers = [[] for _ in range(8)]
    modifiers[5] = [108]
    made._handle(requested(set_modifier_mapping(modifiers)))
    made._handle(FakeReply(notify(request=0), key(10, state=1 << 5)))
    assert drain(made)[0].text == "@"
    assert made._control.queries == []


def test_the_request_parser_ignores_what_it_does_not_record():
    # Garbage, a zero length (BIG-REQUESTS) and a torn record all stage
    # nothing, rather than raising on the pump thread.
    made = backend()
    for data in (b"", b"\x04\x00\x00\x00", b"\x64\x01\x09\x00\x26"):
        made._handle(requested(data))
        assert made._staged is None


def test_a_key_release_is_kept_because_modifiers_need_it():
    from Xlib import XK

    made = backend(keymap={(37, 0): XK.XK_Control_L})
    made._handle(FakeReply(key(37, kind=xevent.KeyRelease)))
    got = drain(made)[0]
    assert (got.kind, got.keysym) == ("key_release", "Control_L")


def test_the_screen_number_is_stamped_on_what_is_captured():
    made = backend(screen=2)
    made._handle(FakeReply(press(), motion()))
    assert {e.screen for e in drain(made)} == {2}


def test_replies_that_are_not_recorded_input_are_ignored():
    made = backend()
    made._handle(FakeReply(press(), category=1))
    made._handle(FakeReply(press(), swapped=1))
    assert drain(made) == []


def test_a_byte_swapped_or_control_reply_does_not_raise():
    made = backend()
    empty = FakeReply()
    empty.data = b"\x00"
    made._handle(empty)
    assert drain(made) == []


def test_printable_rejects_control_characters():
    from Xlib import XK

    assert _printable(XK.XK_a) == "a"
    assert _printable(XK.XK_Return) == ""
    assert _printable(XK.XK_BackSpace) == ""
    assert _printable(XK.XK_Escape) == ""


def test_delete_is_not_the_letter_y_with_a_diaeresis():
    # python-xlib's keysym_to_string(0xFFFF) is chr(0xFF). Live, every press of
    # Delete was recorded as typed text "ÿ" and replayed as type_text of it.
    from Xlib import XK

    assert XK.keysym_to_string(XK.XK_Delete) == "ÿ"  # the library's own answer
    assert _printable(XK.XK_Delete) == ""


def test_only_the_keypad_characters_in_the_miscellaneous_block_are_text():
    # Home, the arrows, Insert, F1-F35, the modifiers, Delete, and the keypad's
    # *navigation* legends: 0xFF00-0xFFFF is keys, not text, whatever a
    # keysym-to-string table says. The one exception is what the keypad types
    # with Num Lock on.
    from Xlib import XK

    text = {k: _printable(k) for k in range(0xFF00, 0x10000) if _printable(k)}
    assert text == {
        XK.XK_KP_Space: " ",
        XK.XK_KP_Multiply: "*",
        XK.XK_KP_Add: "+",
        XK.XK_KP_Separator: ",",
        XK.XK_KP_Subtract: "-",
        XK.XK_KP_Decimal: ".",
        XK.XK_KP_Divide: "/",
        XK.XK_KP_Equal: "=",
        **{XK.XK_KP_0 + digit: str(digit) for digit in range(10)},
    }
    for legend in ("KP_Home", "KP_Left", "KP_Enter", "KP_Tab", "KP_Delete", "KP_Begin"):
        assert _printable(getattr(XK, f"XK_{legend}")) == "", legend


def test_the_keypad_text_is_what_libxkbcommon_answers_for_the_same_keysyms():
    # The Wayland capture path asks libxkbcommon, this one cannot rely on it
    # being installed -- so the table is spelled out, and held to the library's
    # answer wherever the library is there to give one. A keypad key recorded on
    # one path has to mean what it means on the other.
    from pyguitest_recorder.backends._xkb import keysym_text

    if not keysym_text(0x0041):
        pytest.skip("libxkbcommon is not available to compare against")

    def character(keysym):
        text = keysym_text(keysym)
        control = len(text) == 1 and (ord(text) < 0x20 or ord(text) == 0x7F)
        return "" if control else text

    assert {k: _printable(k) for k in range(0xFF00, 0x10000)} == {
        k: character(k) for k in range(0xFF00, 0x10000)
    }


def test_latin1_and_the_unicode_block_are_unaffected_by_that():
    assert _printable(0x00E9) == "é"
    assert _printable(0x0100_00E9) == "é"
    assert _printable(0x0041) == "A"


def test_printable_decodes_the_direct_unicode_keysym_block():
    """ICCCM's 0x01000000+codepoint block.

    `keysym_to_string` never covers it -- confirmed missing live, recording
    `xdotool type` of Chinese text, where every character in this block came
    back empty. `chr('你')` is `0x4f60`, so its keysym is `0x1004f60`.
    """
    assert _printable(0x01004F60) == "你"
    assert _printable(0x0100_0041) == "A"  # low end of the block, sanity check


def test_printable_refuses_a_lone_surrogate_rather_than_crash_later():
    # VITAL -- keep this test. A keysym in 0x0100D800-0x0100DFFF is a valid
    # `chr()` argument -- it does not raise -- but the lone surrogate it
    # produces cannot be UTF-8 encoded, so it must degrade to "" here rather
    # than crash a later write of the recording (JSON, or the generated
    # script) with an unhandled UnicodeEncodeError.
    assert _printable(0x0100D800) == ""
    assert _printable(0x0100DFFF) == ""
    assert _printable(0x0100DC00) == ""  # mid-range, not just the edges


def test_stop_lets_the_pump_thread_out_before_closing_its_connection():
    # The bug this guards: `record_enable_context` blocks in a socket read on
    # the pump connection, so closing that connection first pulls the socket
    # out from under the thread reading it. Disabling the context through the
    # control connection is what makes the call return.
    made = backend()
    made._context = object()
    inside = threading.Event()
    order = []

    def blocking(context, callback):
        inside.set()
        # Only the control connection can end this; that is the whole point.
        made._control.disabled.wait(timeout=5)
        order.append("thread left record_enable_context")

    made._pump.record_enable_context = blocking
    made._thread = threading.Thread(target=made._run, daemon=True)
    made._thread.start()
    assert inside.wait(timeout=5)

    original_close = FakeConnection.close

    def close(self):
        order.append("connection closed")
        original_close(self)

    FakeConnection.close = close
    try:
        made.stop()
    finally:
        FakeConnection.close = original_close
    assert order[0] == "thread left record_enable_context"
    assert "connection closed" in order


class _StartFakeConnection(FakeConnection):
    """Adds the two calls `start()` makes that the shared fake doesn't."""

    def __init__(self, *, create_context_error=None):
        super().__init__()
        self._create_context_error = create_context_error

    def query_extension(self, name):
        return True

    def record_create_context(self, *args):
        if self._create_context_error is not None:
            raise self._create_context_error
        return object()


def test_start_closes_an_already_open_connection_when_the_second_fails(monkeypatch):
    # start() used to only clean up for the "no RECORD extension" case --
    # any other failure after the first connection succeeded (the second
    # connection refused, here) leaked it.
    opened = []

    def fake_connect(xlib, name):
        if opened:
            raise CaptureUnavailable("second connection refused")
        conn = _StartFakeConnection()
        opened.append(conn)
        return conn

    monkeypatch.setattr(x11_module, "_connect", fake_connect)
    made = X11CaptureBackend()
    with pytest.raises(CaptureUnavailable, match="second connection refused"):
        made.start()
    assert len(opened) == 1
    assert opened[0].closed
    assert made._control is None
    assert made._pump is None


def test_start_closes_both_connections_when_creating_the_context_fails(monkeypatch):
    # A failure this late used to leak both connections: nothing after the
    # RECORD-extension check ran through `stop()` on the way out.
    opened = []

    def fake_connect(xlib, name):
        conn = _StartFakeConnection(create_context_error=RuntimeError("no context"))
        opened.append(conn)
        return conn

    monkeypatch.setattr(x11_module, "_connect", fake_connect)
    made = X11CaptureBackend()
    with pytest.raises(RuntimeError, match="no context"):
        made.start()
    # Two opens: control and pump. The widths are read over the control
    # connection (XKB-enabled in place), not a connection of their own, so a
    # late failure leaks neither -- both must end closed.
    assert len(opened) == 2
    assert all(conn.closed for conn in opened)
    assert made._control is None
    assert made._pump is None
    assert made._context is None


def test_start_records_the_remaps_alongside_the_input(monkeypatch):
    # The in-order mapping is only as good as what the context is asked
    # for: the two remap requests, and the MappingNotify that confirms each.
    opened = []

    def fake_connect(xlib, name):
        conn = _StartFakeConnection(create_context_error=RuntimeError("stop here"))
        opened.append(conn)
        return conn

    seen = []

    def create(self, *args):
        seen.append(args)
        raise RuntimeError("stop here")

    monkeypatch.setattr(x11_module, "_connect", fake_connect)
    monkeypatch.setattr(_StartFakeConnection, "record_create_context", create)
    with pytest.raises(RuntimeError, match="stop here"):
        X11CaptureBackend().start()
    ranges = seen[0][2]
    assert {r["core_requests"] for r in ranges} >= {(100, 100), (118, 118)}
    assert any(r["delivered_events"] == (34, 34) for r in ranges)
    assert any(
        r["device_events"] == (x11_module._KEY_PRESS, x11_module._MOTION)
        for r in ranges
    )


def test_holding_the_stop_key_down_does_not_end_the_recording():
    """The consequence the autorepeat guard exists to prevent.

    StopKey ends a run on two consecutive presses of the chord. A held key
    delivers presses only, so before the guard, leaning on Escape -- or
    letting it repeat while a slow consumer caught up -- read as two taps
    and truncated the recording at a moment no one asked for. One hold is
    one press no matter how long it lasts.
    """
    made = escape_backend(StopKey())
    made._handle(FakeReply(key(9)))
    for _ in range(8):
        made._handle(FakeReply(key(9)))
    assert made.stop_pressed_at is None
    assert [e.kind for e in drain(made)] == ["key_press"]
    # Releasing and pressing again is two taps, and still stops the run.
    made._handle(FakeReply(key(9, kind=xevent.KeyRelease)))
    made._handle(FakeReply(key(9)))
    assert made.stop_pressed_at is not None


def test_the_stream_ends_where_the_stop_chord_completed():
    # The reason capture recognises the chord at all: a recording that fell
    # behind live input used to answer the stop key only once it had worked
    # through the backlog in front of it, and while input outpaced consumption
    # that moment never came -- the run could not be stopped. Ending the stream
    # at the press means the recording always ends where it was asked to.
    made = escape_backend(StopKey())
    made._handle(FakeReply(key(9)))
    assert made.stop_pressed_at is None
    # The release between the taps is not decoration: two *taps* is what a
    # person does, and bare press-press is what OS autorepeat looks like --
    # measured on a live Xorg session as 12 presses and one release for a
    # single held key. Capture drops the repeat, so a stop chord written
    # without releases would describe input the server cannot produce.
    made._handle(FakeReply(key(9, kind=xevent.KeyRelease)))
    made._handle(FakeReply(key(9)))
    assert made.stop_pressed_at is not None
    # Both taps reach the consumer first, so the recording still ends at the
    # press the way it always did, and the presses are swallowed there.
    assert [e.kind for e in made.events()] == [
        "key_press",
        "key_release",
        "key_press",
    ]


def test_what_followed_the_stop_chord_in_the_same_reply_is_never_parsed():
    made = escape_backend(StopKey())
    made._handle(FakeReply(key(9), key(9, kind=xevent.KeyRelease), key(9), motion()))
    assert [e.kind for e in made.events()] == [
        "key_press",
        "key_release",
        "key_press",
    ]
    assert drain(made) == []


def test_a_reply_after_the_stop_chord_is_ignored_entirely():
    # Everything captured after the press belongs to the session, not to the
    # recording: handing it on would grow the queue for as long as someone
    # keeps using the desktop after asking the recording to stop.
    made = escape_backend(StopKey())
    made._handle(FakeReply(key(9), key(9, kind=xevent.KeyRelease), key(9)))
    assert [e.kind for e in made.events()] == [
        "key_press",
        "key_release",
        "key_press",
    ]
    made._handle(FakeReply(press(), motion()))
    assert drain(made) == []


def test_a_single_press_is_handed_on_and_capture_keeps_going():
    # One Escape belongs to the application being recorded, so nothing is
    # withheld from the queue while a run might still complete.
    made = escape_backend(StopKey())
    made._handle(FakeReply(key(9), motion()))
    assert made.stop_pressed_at is None
    assert [e.kind for e in drain(made)] == ["key_press", "motion"]


def test_without_a_recogniser_capture_never_ends_the_stream_itself():
    # A backend left to itself still hands over what it captures and waits to be
    # stopped; only the consumer's own view of the stop key ends that recording.
    made = escape_backend()
    made._handle(FakeReply(key(9), key(9, kind=xevent.KeyRelease), key(9)))
    assert made.stop_pressed_at is None
    assert [e.kind for e in drain(made)] == [
        "key_press",
        "key_release",
        "key_press",
    ]


def test_it_is_a_capture_backend():
    # The protocol is runtime-checkable so that a member added to it is checked
    # against every backend without anyone having to remember which they are --
    # the Windows one was missing two when this was written, and nothing on the
    # platform it was written on could see it.
    assert isinstance(backend(), CaptureBackend)


def test_events_yields_what_was_captured_and_stops_at_the_end():
    made = backend()
    made._handle(FakeReply(press()))
    made.stop()
    assert [e.kind for e in made.events()] == ["button_press"]


def test_drain_returns_what_was_already_captured_without_waiting():
    # `events` blocks, so it cannot be used to collect what a run that ended
    # mid-flight is owed: waiting for input would hang instead.
    made = backend()
    made._handle(FakeReply(press(), release()))
    assert [e.kind for e in made.drain()] == ["button_press", "button_release"]


def test_drain_takes_only_what_was_queued_when_it_was_called():
    # A session that keeps being used must not be able to extend the drain:
    # what is owed is what had already arrived, not what arrives next.
    made = backend()
    made._handle(FakeReply(press()))
    assert [e.kind for e in made.drain()] == ["button_press"]
    made._handle(FakeReply(release()))
    assert [e.kind for e in made.drain()] == ["button_release"]


def test_pending_shows_the_queue_without_taking_anything_from_it():
    made = backend()
    made._handle(FakeReply(press()))
    made._handle(FakeReply(release()))
    assert [e.kind for e in made.pending()] == ["button_press", "button_release"]
    # Looked at, not consumed: a reader still gets all of it, in order.
    assert [e.kind for e in made.drain()] == ["button_press", "button_release"]


def test_pending_leaves_out_the_pumps_error_and_the_end_of_stream_marker():
    made = backend()
    made._queue.put(RuntimeError("the X server went away"))
    made._handle(FakeReply(press()))
    made.stop()
    assert [e.kind for e in made.pending()] == ["button_press"]


def test_drain_leaves_the_end_of_stream_marker_for_a_reader():
    # Swallowing the sentinel would leave a later `events` call blocked
    # forever on a queue nothing else will ever fill.
    made = backend()
    made.stop()
    assert list(made.drain()) == []
    assert list(made.events()) == []


def test_drain_skips_the_pumps_own_error_and_keeps_what_is_behind_it():
    # `events` raises the pump's failure, which is right while it is running.
    # At the end of a run there is nothing left to raise it for, and the
    # events queued behind it are the whole reason to drain.
    made = backend()
    made._queue.put(RuntimeError("the X server went away"))
    made._handle(FakeReply(press()))
    assert [e.kind for e in made.drain()] == ["button_press"]


def test_an_error_on_the_pump_thread_surfaces_as_capture_unavailable():
    made = backend()
    made._queue.put(RuntimeError("the X server went away"))
    with pytest.raises(CaptureUnavailable, match="went away"):
        list(made.events())


def keysym_names():
    from Xlib import XK

    return _keysym_names({"XK": XK})


def test_ordinary_keysyms_are_named():
    names = keysym_names()
    assert names.get(0xFFBE) == "F1"
    assert names.get(0xFF0D) == "Return"


def test_multimedia_keysyms_are_named_too():
    # python-xlib loads only the core keysym groups into XK by default, so
    # every media key fell through to its hex value. A laptop whose F-row
    # sends media keys unless Fn is held recorded Ctrl+F1 as
    # `send_keys("^({0x1008ff12})")` -- a name press_key cannot resolve, and
    # one `validate()` cannot catch because it is a string argument.
    assert keysym_names().get(0x1008FF12) == "XF86AudioMute"


def test_a_key_with_several_names_gets_the_one_x11_answers_with():
    names = keysym_names()
    assert names[0xFF7E] == "Mode_switch"  # not `Arabic_switch`
    assert names[0xFF55] == "Prior"  # as Wayland and Windows record it
    assert names[0xFF9A] == "KP_Prior"


def test_level3_mask_finds_iso_level3_shift_on_whichever_mod():
    from Xlib import XK

    XK.load_keysym_group("xkb")  # ISO_Level3_Shift lives there, not in the core set
    xlib = {"XK": XK}
    # keycode 108 as a real AltGr key does: bound under Mod3, not Mod5,
    # which is why this is not hardcoded to Mod5 in the implementation.
    mapping = [[] for _ in range(8)]
    mapping[5] = [108]  # index 5 == Mod3MapIndex
    display = FakeConnection(
        keymap={(108, 0): XK.XK_ISO_Level3_Shift},
        modifier_mapping=mapping,
    )
    assert _level3_modifier_mask(display, xlib) == 1 << 5


def test_level3_mask_accepts_mode_switch_too():
    from Xlib import XK

    xlib = {"XK": XK}
    mapping = [[] for _ in range(8)]
    mapping[7] = [203]  # index 7 == Mod5MapIndex
    display = FakeConnection(
        keymap={(203, 0): XK.XK_Mode_switch}, modifier_mapping=mapping
    )
    assert _level3_modifier_mask(display, xlib) == 1 << 7


def test_level3_mask_is_none_when_nothing_is_bound():
    from Xlib import XK

    xlib = {"XK": XK}
    display = FakeConnection(keymap={})
    assert _level3_modifier_mask(display, xlib) is None


def test_level3_mask_never_looks_at_shift_lock_or_control():
    from Xlib import XK

    xlib = {"XK": XK}
    mapping = [[] for _ in range(8)]
    # Put an actual Mode_switch keycode under Lock -- a nonsensical mapping,
    # but the point is that indices 0-2 are skipped unconditionally, not
    # that a real keyboard would ever do this.
    mapping[1] = [50]
    display = FakeConnection(
        keymap={(50, 0): XK.XK_Mode_switch}, modifier_mapping=mapping
    )
    assert _level3_modifier_mask(display, xlib) is None


def test_is_case_pair_recognizes_a_letters_two_cases():
    from Xlib import XK

    assert _is_case_pair(XK.XK_a, XK.XK_A) is True


def test_is_case_pair_rejects_a_digit_and_its_shifted_symbol():
    from Xlib import XK

    assert _is_case_pair(XK.XK_1, XK.XK_exclam) is False


def test_is_case_pair_rejects_two_identical_keysyms():
    from Xlib import XK

    assert _is_case_pair(XK.XK_a, XK.XK_a) is False


class TestUnavailableReasonNamesItsDisplay:
    """The probe asks the server a recording would use, and says which it asked.

    `unavailable_reason()` used to open the ambient `$DISPLAY`
    unconditionally, while `_choose_xrecord` then built the backend with
    `settings.display` -- so `--display :1` was judged by whether `:0`
    opened, and the cannot-open message named no display at all, sending the
    reader to check a variable the flag had overridden. python-xlib's
    `Display` is replaced with one that refuses, because the refusal path is
    the one that has to carry the name.
    """

    class _Refusing:
        opened: list

        def __init__(self, name=None):
            type(self).opened.append(name)
            raise ConnectionRefusedError("no server here")

    @pytest.fixture
    def opened(self, monkeypatch):
        self._Refusing.opened = []
        monkeypatch.setattr("Xlib.display.Display", self._Refusing)
        return self._Refusing.opened

    def test_an_explicit_display_is_the_one_probed_and_the_one_named(self, opened):
        reason = x11_module.unavailable_reason(":9")
        assert opened == [":9"]
        assert "':9'" in reason
        assert "$DISPLAY" not in reason

    def test_no_display_probes_the_ambient_one_and_names_its_value(
        self, opened, monkeypatch
    ):
        monkeypatch.setenv("DISPLAY", ":5")
        reason = x11_module.unavailable_reason()
        # python-xlib resolves $DISPLAY itself, so the probe passes no name.
        assert opened == [None]
        assert "':5'" in reason
        assert "$DISPLAY" in reason

    def test_an_empty_display_is_the_ambient_one(self, opened, monkeypatch):
        monkeypatch.setenv("DISPLAY", ":5")
        reason = x11_module.unavailable_reason("")
        assert opened == [None]
        assert "':5' ($DISPLAY)" in reason

    def test_an_unset_ambient_display_is_reported_as_unset(self, opened, monkeypatch):
        monkeypatch.delenv("DISPLAY", raising=False)
        reason = x11_module.unavailable_reason()
        assert opened == [None]
        assert "unset" in reason
