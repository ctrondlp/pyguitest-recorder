"""The XRecord parse path, driven by synthetic X events.

This backend needs a live X server to *capture*, which no test suite here has.
What it does not need one for is everything after the bytes arrive: decoding a
record reply into events, folding the wheel buttons into scrolls, resolving
keysyms under the shift state, and coming apart cleanly. Those are exercised
with real `Xlib.protocol.event` structures and stand-in connections, which is
the difference between this file being written and being known to work.
"""

import contextlib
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
    _group_switch_mask,
    _is_case_pair,
    _Keymap,
    _keysym_names,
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


def backend(keymap=None, screen=0, group_mask=None, stop_key=None, numlock_mask=None):
    made = X11CaptureBackend(screen=screen, stop_key=stop_key)
    made._control = FakeConnection(keymap)
    made._pump = FakeConnection(keymap)
    made._keymap = _keymap_of(keymap)
    made._keysyms = _keysym_names({"XK": __import__("Xlib.XK", fromlist=["XK"])})
    made._group_mask = group_mask
    made._numlock_mask = numlock_mask
    return made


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


def test_an_altgr_group_base_is_offered_and_is_not_a_portable_name():
    """A stated limit of the X11 path, not a case the base spelling fixes.

    X11 reaches the third level by switching keyboard *group*, so the unshifted
    member of the group the press was made in is the AltGr keysym itself -- `at`
    for a German AltGr+q, `asciitilde`'s partner here. Both names are
    characters, so the guard offers it, and `at` is a name pyguitest's uinput
    and win32 backends both refuse: the chord is no worse than the `asciitilde`
    it replaces, and no better.

    Closing it means reading group 1's unshifted keysym -- the physical key's
    plain legend, `q`, which is what `_xkb._base_spelling` answers for the same
    press because xkb models AltGr as a level of one layout rather than a second
    group. That is a change to *which* group is read, not a loosening of this
    guard, and it is not made here. Asserted so the limit is visible rather than
    mistaken for the fix working.
    """
    from Xlib import XK

    made = backend(
        keymap={
            (10, 0): XK.XK_1,
            (10, 1): XK.XK_exclam,
            (10, 2): XK.XK_at,
            (10, 3): XK.XK_asciitilde,
        },
        group_mask=1 << 4,
    )
    made._handle(FakeReply(key(10, state=(1 << 4) | x11_module._SHIFT_MASK)))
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


def test_altgr_picks_the_group_2_keysym():
    from Xlib import XK

    # keycode 10 as a German "1" key: group 1 is 1/!, group 2 (AltGr) is a
    # currency sign with no shifted form of its own.
    made = backend(
        keymap={(10, 0): XK.XK_1, (10, 1): XK.XK_exclam, (10, 2): XK.XK_at},
        group_mask=1 << 4,  # Mod2, arbitrarily -- any Mod bit but the fixed ones
    )
    made._handle(FakeReply(key(10, state=1 << 4)))
    got = drain(made)[0]
    assert (got.keysym, got.text) == ("at", "@")


def test_no_group_switch_bound_always_reads_group_1():
    from Xlib import XK

    # Same keymap as above, but this backend never found a Mode_switch/
    # ISO_Level3_Shift key (group_mask=None, the default for every layout
    # with no third level) -- group 2 must stay unreachable even if the
    # state bit that would have selected it happens to be set for some
    # other reason.
    made = backend(
        keymap={(10, 0): XK.XK_1, (10, 1): XK.XK_exclam, (10, 2): XK.XK_at},
    )
    made._handle(FakeReply(key(10, state=1 << 4)))
    got = drain(made)[0]
    assert got.keysym == "1"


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
    assert drain(made)[0].keysym == "0x0"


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
    # Which modifier bit selects group 2 is found at start; a remap that
    # binds ISO_Level3_Shift afterwards has to be picked up, or every AltGr
    # press after it reads as group 1.
    from Xlib import XK

    XK.load_keysym_group("xkb")
    table = {
        (108, 0): XK.XK_ISO_Level3_Shift,
        (10, 0): XK.XK_1,
        (10, 1): XK.XK_exclam,
        (10, 2): XK.XK_at,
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


def test_no_keysym_in_the_miscellaneous_block_is_a_character():
    # Home, the arrows, Insert, F1-F35, the keypad, the modifiers, Delete: all of
    # 0xFF00-0xFFFF is keys, not text, whatever a keysym-to-string table says.
    assert [k for k in range(0xFF00, 0x10000) if _printable(k)] == []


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
    assert keysym_names().get(0x1008FF12) == "XF86_AudioMute"


def test_group_switch_mask_finds_iso_level3_shift_on_whichever_mod():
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
    assert _group_switch_mask(display, xlib) == 1 << 5


def test_group_switch_mask_accepts_mode_switch_too():
    from Xlib import XK

    xlib = {"XK": XK}
    mapping = [[] for _ in range(8)]
    mapping[7] = [203]  # index 7 == Mod5MapIndex
    display = FakeConnection(
        keymap={(203, 0): XK.XK_Mode_switch}, modifier_mapping=mapping
    )
    assert _group_switch_mask(display, xlib) == 1 << 7


def test_group_switch_mask_is_none_when_nothing_is_bound():
    from Xlib import XK

    xlib = {"XK": XK}
    display = FakeConnection(keymap={})
    assert _group_switch_mask(display, xlib) is None


def test_group_switch_mask_never_looks_at_shift_lock_or_control():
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
    assert _group_switch_mask(display, xlib) is None


def test_is_case_pair_recognizes_a_letters_two_cases():
    from Xlib import XK

    assert _is_case_pair(XK.XK_a, XK.XK_A) is True


def test_is_case_pair_rejects_a_digit_and_its_shifted_symbol():
    from Xlib import XK

    assert _is_case_pair(XK.XK_1, XK.XK_exclam) is False


def test_is_case_pair_rejects_two_identical_keysyms():
    from Xlib import XK

    assert _is_case_pair(XK.XK_a, XK.XK_a) is False
