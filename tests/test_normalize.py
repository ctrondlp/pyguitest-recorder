"""Grouping raw X events into the events somebody meant.

Most of the file is boundaries, because that is all this stage is: two clicks
inside the double-click interval are one gesture and outside it are two, a
text run split by an idle gap is two runs, and a held modifier turns a
keystroke into a hotkey. Every threshold here decides which side of that line
a real recording falls on.
"""

import pytest

from conftest import FakeResolver
from pyguitest_recorder.analyzer import Normalizer, NormalizerOptions
from pyguitest_recorder.backends.base import RawEvent
from pyguitest_recorder.model import (
    Click,
    Comment,
    Drag,
    ElementRef,
    HotKey,
    KeyStroke,
    MouseMove,
    Origin,
    Pause,
    Scroll,
    Target,
    TextInput,
)
from pyguitest_recorder.windows.resolver import _FocusUnreadable


def drain(normalizer, raws):
    out = []
    for raw in raws:
        out.extend(normalizer.feed(raw))
    out.extend(normalizer.flush())
    return out


def test_a_check_key_named_in_the_base_spelling_is_recognised():
    """Cross-applied from the pyguitest PR review: two spellings, one key.

    A shifted character resolves to a keysym no chord can name -- Ctrl+Shift+=
    produces `plus`, which four of the five replay transports refuse -- so the
    *generated* chord uses `base_keysym` instead. A check key configured in
    that same spelling was compared against the resolved one and never fired,
    while the identical press generated `^(+({equal}))` perfectly well:
    recognition and generation disagreeing about one keystroke, which is the
    class the pyguitest round found between a window's focus lookup and its
    listing.
    """
    from pyguitest_recorder.analyzer.normalize import chord_matches

    held = {"ctrl", "shift"}
    assert chord_matches("ctrl+shift+equal", held, "plus", "equal")
    # And the resolved spelling still matches, for anyone who named it that way.
    assert chord_matches("ctrl+shift+plus", held, "plus", "equal")


def test_a_chord_still_requires_exactly_its_own_modifiers():
    # The guard the extra spelling must not relax.
    from pyguitest_recorder.analyzer.normalize import chord_matches

    assert not chord_matches("ctrl+equal", {"ctrl", "shift"}, "plus", "equal")
    assert not chord_matches("ctrl+shift+equal", {"ctrl"}, "plus", "equal")


def test_an_unrelated_key_matches_neither_spelling():
    from pyguitest_recorder.analyzer.normalize import chord_matches

    assert not chord_matches("ctrl+shift+equal", {"ctrl", "shift"}, "minus", "")


def test_press_and_release_become_one_click(press, release):
    events = drain(Normalizer(), [press(1.0), release(1.05)])
    assert len(events) == 1
    assert isinstance(events[0], Click)
    assert events[0].count == 1


def test_two_fast_clicks_merge_into_a_double(press, release):
    events = drain(
        Normalizer(), [press(1.0), release(1.02), press(1.10), release(1.12)]
    )
    assert len(events) == 1
    assert events[0].count == 2


def test_two_slow_clicks_stay_separate(press, release):
    events = drain(Normalizer(), [press(1.0), release(1.02), press(3.0), release(3.02)])
    clicks = [e for e in events if isinstance(e, Click)]
    assert [c.count for c in clicks] == [1, 1]


def test_clicks_far_apart_do_not_merge(press, release):
    events = drain(
        Normalizer(),
        [
            press(1.0, x=10, y=10),
            release(1.01, x=10, y=10),
            press(1.05, x=400, y=400),
            release(1.06, x=400, y=400),
        ],
    )
    clicks = [e for e in events if isinstance(e, Click)]
    assert len(clicks) == 2


def test_motion_threshold_moves_the_click_versus_drag_boundary(press, release):
    # A press and release 5px apart is well inside the default 8px tolerance
    # and reads as a click. Nothing in the suite ever varies this threshold,
    # so a regression that hard-coded the default instead of reading the
    # option would pass every other test here.
    events = drain(
        Normalizer(),
        [press(1.0, x=100, y=100), release(1.05, x=105, y=100)],
    )
    assert [type(e).__name__ for e in events] == ["Click"]
    events = drain(
        Normalizer(options=NormalizerOptions(motion_threshold=3)),
        [press(1.0, x=100, y=100), release(1.05, x=105, y=100)],
    )
    assert [type(e).__name__ for e in events] == ["Drag"]


def test_click_interval_gates_whether_a_long_hold_is_noted(press, release):
    # click_interval decides nothing about click-vs-drag -- only whether a
    # held-but-not-moved click is worth a note. A 0.3s hold is unremarkable
    # at the 0.5s default and silently passes; lowering the option must make
    # the same hold worth flagging, or the setting does nothing at all.
    events = drain(Normalizer(), [press(1.0, x=100, y=100), release(1.3, x=100, y=100)])
    assert events[0].note == ""
    events = drain(
        Normalizer(options=NormalizerOptions(click_interval=0.1)),
        [press(1.0, x=100, y=100), release(1.3, x=100, y=100)],
    )
    assert "held for 0.3s" in events[0].note


def test_double_click_interval_widens_the_merge_window(press, release):
    # Two clicks 0.6s apart stay separate under the 0.4s default -- the
    # boundary `test_two_slow_clicks_stay_separate` already checks. Widening
    # `double_click_interval` past that gap must turn the same pair into one
    # double click, or the option is only read for its default value.
    raws = [press(1.0), release(1.02), press(1.6), release(1.62)]
    events = drain(Normalizer(), raws)
    clicks = [e for e in events if isinstance(e, Click)]
    assert [c.count for c in clicks] == [1, 1]
    events = drain(
        Normalizer(options=NormalizerOptions(double_click_interval=1.0)), raws
    )
    clicks = [e for e in events if isinstance(e, Click)]
    assert [c.count for c in clicks] == [2]


def test_press_move_release_is_a_drag(press, release):
    motion = RawEvent(kind="motion", timestamp=1.05, x=300, y=300)
    events = drain(
        Normalizer(), [press(1.0, x=10, y=10), motion, release(1.1, x=300, y=300)]
    )
    assert len(events) == 1
    assert isinstance(events[0], Drag)
    assert (events[0].start.x, events[0].end.x) == (10, 300)


def test_a_drag_records_the_route_it_was_dragged_along(press, release):
    # The path *is* the gesture: a press, a glide and a release between the
    # same two points is a straight drag, which is a different thing to have
    # done. The route used to be dropped outright, and a real recording showed
    # exactly what that leaves -- a 1.97s hole in the motion stream with the
    # drag's two endpoints sitting either side of it.
    events = drain(
        Normalizer(options=NormalizerOptions(record_motion=True)),
        [
            press(1.0, x=10, y=10),
            motion(1.05, 60, 40),
            motion(1.10, 120, 70),
            release(1.15, x=200, y=90),
        ],
    )
    (drag,) = [event for event in events if isinstance(event, Drag)]
    assert [(point.x, point.y) for point in drag.route] == [(60, 40), (120, 70)]


def test_a_drag_records_no_route_unless_motion_is_recorded_in_its_own_right(
    press, release
):
    events = drain(
        Normalizer(),
        [press(1.0, x=10, y=10), motion(1.05, 60, 40), release(1.1, x=200, y=90)],
    )
    (drag,) = [event for event in events if isinstance(event, Drag)]
    assert drag.route == ()


def test_the_drag_route_is_resolved_for_its_window_only(window):
    # A drag is rendered from coordinates and one origin, so the element under
    # the pointer is asked for no more than it is for a recorded move.
    element = ElementRef(role="push button", name="Save")
    resolver = FakeResolver(window=window, elements=[((0, 0, 400, 400), element)])
    events = drain(
        Normalizer(options=NormalizerOptions(record_motion=True), resolver=resolver),
        [
            RawEvent(kind="button_press", timestamp=1.0, x=10, y=10, button=1),
            motion(1.05, 60, 40),
            RawEvent(kind="button_release", timestamp=1.1, x=200, y=90, button=1),
        ],
    )
    (drag,) = [event for event in events if isinstance(event, Drag)]
    assert drag.route
    assert all(point.element is None for point in drag.route)
    assert drag.route[0].window is window


def test_printable_keys_coalesce_into_one_string(key):
    events = drain(
        Normalizer(),
        [key(1.0, "h", "h"), key(1.1, "i", "i"), key(1.2, "exclam", "!")],
    )
    assert len(events) == 1
    assert isinstance(events[0], TextInput)
    assert events[0].text == "hi!"


def test_idle_gap_splits_a_text_run(key):
    options = NormalizerOptions(text_idle=0.5, pause_threshold=100.0)
    events = drain(
        Normalizer(options=options), [key(1.0, "a", "a"), key(5.0, "b", "b")]
    )
    texts = [e.text for e in events if isinstance(e, TextInput)]
    assert texts == ["a", "b"]


def test_named_key_becomes_a_keystroke_and_flushes_text(key):
    events = drain(Normalizer(), [key(1.0, "a", "a"), key(1.1, "Return")])
    assert isinstance(events[0], TextInput)
    assert isinstance(events[1], KeyStroke)
    assert events[1].key == "Return"


def test_modifier_plus_key_is_a_hotkey(key):
    events = drain(
        Normalizer(),
        [
            key(1.0, "Control_L"),
            key(1.05, "s"),
            key(1.1, "Control_L", kind="key_release"),
        ],
    )
    assert len(events) == 1
    assert isinstance(events[0], HotKey)
    assert events[0].keys == ("ctrl", "s")


def test_shift_does_not_make_text_a_hotkey(key):
    events = drain(
        Normalizer(),
        [
            key(1.0, "Shift_L"),
            key(1.05, "A", "A"),
            key(1.1, "Shift_L", kind="key_release"),
        ],
    )
    assert len(events) == 1
    assert isinstance(events[0], TextInput)
    assert events[0].text == "A"


def _shifted_equal(t, keysym="plus", text="+", base_keysym="equal"):
    """The `=` key with Shift held, as the X11 backend captures it.

    Two names for one press: `plus` is the character, `equal` is the key.
    See `RawEvent.base_keysym`.
    """
    return RawEvent(
        kind="key_press",
        timestamp=t,
        keysym=keysym,
        text=text,
        base_keysym=base_keysym,
    )


def test_a_chord_over_a_shifted_character_names_the_base_key(key):
    # Ctrl+Shift+= records the keysym `plus`, which is right for text and
    # unreplayable as a key name: `uinput`, `win32`, `macquartz` and the
    # portal transport all refuse a shifted-character keysym, so
    # `gui.send_keys("^(+({plus}))")` raised ValueError on all four.
    # Shift is already named in the chord, so the base key plus that
    # modifier presses the same combination the user did.
    events = drain(
        Normalizer(),
        [
            key(1.0, "Control_L"),
            key(1.05, "Shift_L"),
            _shifted_equal(1.1),
            key(1.2, "Shift_L", kind="key_release"),
            key(1.3, "Control_L", kind="key_release"),
        ],
    )
    assert [type(e).__name__ for e in events] == ["HotKey"]
    assert events[0].keys == ("ctrl", "shift", "equal")


def test_a_chord_over_shift_tab_names_the_tab_and_not_the_x11_only_keysym(key):
    """The pair that is two *keys* rather than two characters, through to a chord.

    Capture answers `ISO_Left_Tab` for Shift+Tab, which is correct for X11 and
    which pyguitest's uinput, win32 and macquartz backends all refuse -- so
    Ctrl+Shift+Tab, "previous tab" in every browser and editor, generated
    `gui.send_keys("^(+({ISO_Left_Tab}))")` and raised on replay on three of
    the five backends that resolve a name. See `PORTABLE_BASE_KEYS` for why
    this pair is offered a base where the keypad's is not.
    """
    events = drain(
        Normalizer(),
        [
            key(1.0, "Control_L"),
            key(1.05, "Shift_L"),
            RawEvent(
                kind="key_press",
                timestamp=1.1,
                keysym="ISO_Left_Tab",
                base_keysym="Tab",
            ),
            key(1.2, "Shift_L", kind="key_release"),
            key(1.3, "Control_L", kind="key_release"),
        ],
    )
    assert [type(e).__name__ for e in events] == ["HotKey"]
    assert events[0].keys == ("ctrl", "shift", "Tab")


def test_a_chord_over_a_key_with_one_spelling_is_unchanged(key):
    # The field is None for every key that is not a shifted character, and
    # for every backend that does not fill it in at all.
    events = drain(
        Normalizer(),
        [
            key(1.0, "Control_L"),
            key(1.05, "s"),
            key(1.1, "Control_L", kind="key_release"),
        ],
    )
    assert events[0].keys == ("ctrl", "s")


def test_typed_text_still_comes_from_the_shifted_keysym(key):
    # The text path is the one the shifted keysym is right for, and it is
    # deliberately untouched: `+` is what the key typed.
    events = drain(
        Normalizer(),
        [
            key(1.0, "Shift_L"),
            _shifted_equal(1.05),
            key(1.1, "Shift_L", kind="key_release"),
        ],
    )
    assert [type(e).__name__ for e in events] == ["TextInput"]
    assert events[0].text == "+"


def test_scroll_passes_through_in_detents():
    raw = RawEvent(kind="scroll", timestamp=1.0, x=5, y=5, dy=1)
    events = drain(Normalizer(), [raw])
    assert isinstance(events[0], Scroll)
    assert events[0].dy == 1


class _SpendRecordingResolver(FakeResolver):
    """Records, per point lookup, whether the caller claimed a press there.

    An open popup's remembered layout turns on that one question -- see
    `DesktopResolver._popup_at`. A fake has no layout to forget, so what these
    tests pin is the flag the analyzer passed, which is the half of the
    contract this module owns.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.spends = []

    def resolve(self, x, y, screen=0, when=None, *, spend=True):
        self.spends.append(spend)
        return super().resolve(x, y, screen, when, spend=spend)


class TestWhatSpendsAnOpenPopupsLayout:
    """A press chooses from a menu; an observation only looks at one.

    The failure this draws the line against, in full: click "File", then
    wheel-scroll or type ahead inside the open menu, then click "New" -- and
    the choosing click came out attributed to the toolbar widget drawn
    *behind* the menu, because the scroll or the typed run had already spent
    the layout the popup's own hit test depends on. A keystroke already says
    so through `resolve_keyboard`; these two reach the resolver through
    `_target`, which had no way to say it at all.
    """

    def test_a_scroll_does_not_spend_it(self):
        resolver = _SpendRecordingResolver()
        raw = RawEvent(kind="scroll", timestamp=1.0, x=5, y=5, dy=1)
        drain(Normalizer(resolver=resolver), [raw])
        assert resolver.spends == [False]

    def test_a_typed_runs_pointer_fallback_does_not_spend_it(self, key):
        # Nothing focused and nothing clicked, so `_text_target` falls all the
        # way back to the pointer: where the pointer happens to be while
        # someone types is an observation, never a press.
        resolver = _SpendRecordingResolver()
        drain(Normalizer(resolver=resolver), [key(1.0, "a", "a")])
        assert resolver.spends == [False]

    def test_a_press_still_spends_it(self, press, release):
        # The other half of the invariant, and the reason the default stays
        # True: a press on an item is what chooses from the menu, and a press
        # outside one is what dismisses it.
        resolver = _SpendRecordingResolver()
        drain(Normalizer(resolver=resolver), [press(1.0), release(1.05)])
        assert resolver.spends == [True]

    def test_both_ends_of_a_drag_still_spend_it(self, press, release):
        resolver = _SpendRecordingResolver()
        drain(
            Normalizer(resolver=resolver),
            [press(1.0, x=100, y=100), release(1.2, x=400, y=400)],
        )
        assert resolver.spends == [True, True]


class _DismissRecordingResolver(FakeResolver):
    """Records the keys the analyzer offered the popup memory, in order.

    The resolver's own half -- whether a key really closed the popup -- is
    `DesktopResolver.popup_dismissed_by`'s and is tested there. What this file
    owns is that every named key is offered at all, including the ones whose
    target the lag gate declines to resolve.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.offered = []
        self.toggles = 0

    def popup_dismissed_by(self, key):
        self.offered.append(key)

    def drop_down_toggled(self):
        self.toggles += 1

    def resolve_keyboard(self, x, y, screen=0, when=None):
        return Target(x=x, y=y, screen=screen, window=self.window)


class TestWhatTellsThePopupMemoryAKeyClosedIt:
    """A keystroke does not spend an open popup -- but one of them cancels it.

    See `DesktopResolver.popup_dismissed_by`. The analyzer is the only thing
    that knows which key was pressed, so every named key it resolves is
    offered and the resolver decides.
    """

    def test_a_keystroke_is_offered_to_the_popup_memory(self, key, window):
        resolver = _DismissRecordingResolver(window=window)
        drain(Normalizer(resolver=resolver), [key(1.0, "Escape")])
        assert resolver.offered == ["Escape"]

    def test_a_hotkey_is_offered_too(self, key, window):
        resolver = _DismissRecordingResolver(window=window)
        drain(
            Normalizer(resolver=resolver),
            [key(1.0, "Control_L"), key(1.1, "Escape")],
        )
        assert resolver.offered == ["Escape"]

    def test_a_key_the_lag_gate_declines_to_resolve_is_still_offered(self, key, window):
        # The case that makes the order matter: the default stop key is Escape
        # held twice, so a single Escape is handed over late and `_key_target`
        # returns before it asks the resolver anything. The popup still has to
        # be let go of.
        resolver = _DismissRecordingResolver(window=window)
        events = drain(
            Normalizer(resolver=resolver, lag=lambda raw: 1.5), [key(1.0, "Escape")]
        )
        assert events[0].target.window is None
        assert resolver.offered == ["Escape"]

    def test_typed_text_is_not_offered(self, key, window):
        # A printable key accumulates into a run and never reaches the keyboard
        # question, which is also the right answer: typing ahead inside a menu
        # closes nothing.
        resolver = _DismissRecordingResolver(window=window)
        drain(Normalizer(resolver=resolver), [key(1.0, "a", "a")])
        assert resolver.offered == []

    @pytest.mark.parametrize(
        ("held", "pressed", "toggles"),
        [
            (None, "F4", 1),
            ("Alt_L", "Down", 1),
            ("Alt_L", "Up", 1),
            # Closes the window.
            ("Alt_L", "F4", 0),
            (None, "Down", 0),
            (None, "Return", 0),
        ],
    )
    def test_a_key_that_opens_a_combo_box_is_said(
        self, key, window, held, pressed, toggles
    ):
        resolver = _DismissRecordingResolver(window=window)
        keys = [key(1.0, held)] if held else []
        drain(Normalizer(resolver=resolver), [*keys, key(1.1, pressed)])
        assert resolver.toggles == toggles

    def test_a_resolver_without_the_question_is_not_asked_it(self, key, window):
        # The floor, and every other test double: nothing to tell, and the
        # keystroke path has to go on working without it.
        resolver = FakeResolver(window=window)
        assert not hasattr(resolver, "popup_dismissed_by")
        events = drain(Normalizer(resolver=resolver), [key(1.0, "Escape")])
        assert events[0].target.window is window


def test_motion_is_dropped_unless_asked_for():
    motion = RawEvent(kind="motion", timestamp=1.0, x=5, y=5)
    assert drain(Normalizer(), [motion]) == []
    options = NormalizerOptions(record_motion=True)
    assert len(drain(Normalizer(options=options), [motion])) == 1


def test_long_gap_becomes_a_pause(press, release):
    options = NormalizerOptions(pause_threshold=1.0)
    events = drain(
        Normalizer(options=options),
        [press(1.0), release(1.02), press(5.0), release(5.02)],
    )
    pauses = [e for e in events if isinstance(e, Pause)]
    assert len(pauses) == 1
    assert pauses[0].seconds == pytest.approx(3.98, abs=0.01)


def test_password_field_marks_text_sensitive(key):
    secret = ElementRef(role="password text", name="Password")
    resolver = FakeResolver(elements=[((0, 0, 1000, 1000), secret)])
    events = drain(Normalizer(resolver=resolver), [key(1.0, "a", "a")])
    assert events[0].sensitive is True


def test_sensitive_option_marks_everything(key):
    options = NormalizerOptions(sensitive=True)
    events = drain(Normalizer(options=options), [key(1.0, "a", "a")])
    assert events[0].sensitive is True


class ReadingResolver(FakeResolver):
    """A resolver that can also read a field's text, as the desktop one can.

    `FakeResolver` deliberately cannot: the read is an optional method, the
    way `resolve_hover` is, so a resolver without it leaves `prior_text` unset
    and the generator renders what it always rendered.
    """

    def __init__(self, *args, field_text=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.field_text = field_text
        self.reads = 0

    def element_text(self, target):
        self.reads += 1
        return self.field_text


def test_what_a_field_held_is_read_once_as_the_run_opens(key):
    # Which decides whether the generator may replace the field's value or
    # must type into it -- and one read per run, not per keystroke.
    field = ElementRef(role="entry", name="Body")
    resolver = ReadingResolver(
        elements=[((0, 0, 1000, 1000), field)], field_text="Hello"
    )
    events = drain(
        Normalizer(resolver=resolver),
        [key(1.0, "a", "a"), key(1.1, "b", "b"), key(1.2, "c", "c")],
    )
    assert events[0].prior_text == "Hello"
    assert resolver.reads == 1


def test_an_empty_field_is_read_as_empty_not_as_unknown(key):
    # "" and None are the two answers that must not be confused: one of them
    # is what makes replacing the value an exact rendering of the run.
    field = ElementRef(role="entry", name="Body")
    resolver = ReadingResolver(elements=[((0, 0, 1000, 1000), field)], field_text="")
    events = drain(Normalizer(resolver=resolver), [key(1.0, "a", "a")])
    assert events[0].prior_text == ""


@pytest.mark.parametrize("held", ["\u2022", "\u25cf\u25cf", "\uf79a" * 4])
def test_a_field_that_shows_masks_is_a_password_field(key, held):
    # Qt's password field on macOS, before pyguitest knew it for one.
    field = ElementRef(role="entry", name="PIN")
    resolver = ReadingResolver(elements=[((0, 0, 1000, 1000), field)], field_text=held)
    events = drain(Normalizer(resolver=resolver), [key(1.0, "a", "a")])
    assert events[0].sensitive
    assert events[0].prior_text is None


def test_a_list_marker_in_a_field_is_not_a_mask(key):
    field = ElementRef(role="entry", name="Body")
    resolver = ReadingResolver(
        elements=[((0, 0, 1000, 1000), field)], field_text="\u2022 milk"
    )
    events = drain(Normalizer(resolver=resolver), [key(1.0, "a", "a")])
    assert not events[0].sensitive


def test_a_password_field_is_never_read(key):
    # The run is withheld from the script; reading the field it is being typed
    # into would carry the secret into the recording by the other hand.
    secret = ElementRef(role="password text", name="Password")
    resolver = ReadingResolver(
        elements=[((0, 0, 1000, 1000), secret)], field_text="hunter2"
    )
    events = drain(Normalizer(resolver=resolver), [key(1.0, "a", "a")])
    assert events[0].sensitive is True
    assert events[0].prior_text is None
    assert resolver.reads == 0


def test_nothing_is_read_under_the_sensitive_option_either(key):
    field = ElementRef(role="entry", name="Body")
    resolver = ReadingResolver(
        elements=[((0, 0, 1000, 1000), field)], field_text="Hello"
    )
    options = NormalizerOptions(sensitive=True)
    events = drain(Normalizer(resolver=resolver, options=options), [key(1.0, "a", "a")])
    assert events[0].prior_text is None
    assert resolver.reads == 0


def test_text_with_no_field_under_it_is_not_read(key):
    # Nothing to read, and the read is scoped to a text field deliberately:
    # the answer only means anything for one.
    resolver = ReadingResolver(field_text="Hello")
    events = drain(Normalizer(resolver=resolver), [key(1.0, "a", "a")])
    assert events[0].prior_text is None
    assert resolver.reads == 0


def test_a_resolver_that_cannot_read_leaves_it_unknown(key):
    field = ElementRef(role="entry", name="Body")
    resolver = FakeResolver(elements=[((0, 0, 1000, 1000), field)])
    events = drain(Normalizer(resolver=resolver), [key(1.0, "a", "a")])
    assert events[0].prior_text is None


def test_each_run_reads_the_field_again(key):
    # Two runs into the same field are two questions: the first run is itself
    # what the field holds by the time the second one starts.
    field = ElementRef(role="entry", name="Body")
    resolver = ReadingResolver(
        elements=[((0, 0, 1000, 1000), field)], field_text="Hello"
    )
    options = NormalizerOptions(text_idle=0.5)
    events = drain(
        Normalizer(resolver=resolver, options=options),
        [key(1.0, "a", "a"), key(5.0, "b", "b")],
    )
    typed = [event for event in events if isinstance(event, TextInput)]
    assert len(typed) == 2
    assert resolver.reads == 2


def test_click_carries_the_element_under_it(press, release, save_button):
    resolver = FakeResolver(elements=[((150, 150, 100, 100), save_button)])
    events = drain(Normalizer(resolver=resolver), [press(1.0), release(1.02)])
    assert events[0].target.element == save_button


class _DeferringResolver:
    """A native-Wayland resolver stand-in.

    Names no click by coordinate (or names every click `live`, the ref the
    live effect path would have produced), and answers the post-capture effect
    pass with a fixed ref for one window -- recording each call's bounds, so a
    test can see what span the normalizer asked about.
    """

    def __init__(self, window, ref=None, live=None):
        self.window = window
        self.ref = ref
        self.live = live
        self.calls = []

    def resolve(self, x, y, screen=0, when=None, *, spend=True):
        return Target(x=x, y=y, screen=screen, window=self.window, element=self.live)

    def resolve_window(self, x, y, screen=0):
        return Target(x=x, y=y, screen=screen, window=self.window)

    def names_clicks_from_effects(self):
        return True

    def effect_attribution_stands(self, when, until):
        return True

    def effect_selection_stands(self, when, until):
        return True

    def attribute_effect_final(
        self, when, title, *, until=None, element=None, pid=None
    ):
        self.calls.append((when, until, element))
        return self.ref if (self.ref and title == self.window.title) else None

    def resolve_hover(self, x, y, screen=0, when=None):
        return self.resolve(x, y, screen, when, spend=False)

    def element_text(self, target):
        return None

    def close(self):
        pass


def test_a_deferred_wayland_click_is_named_by_the_post_capture_pass(
    press, release, window
):
    # The live pass could not name the click (Wayland has no coordinate->element),
    # so it was deferred; after capture the effect log names it, and the click
    # becomes the selectable element -- which is what emits `.select()`.
    ref = ElementRef(role="list item", name="Cherry", selectable=True)
    normalizer = Normalizer(resolver=_DeferringResolver(window, ref))
    (click,) = [
        e
        for e in drain(normalizer, [press(1.0), release(1.02)])
        if isinstance(e, Click)
    ]
    assert click.target.element is None  # live pass left it a coordinate
    normalizer.attribute_pending_effects()
    assert click.target.element is not None
    assert (click.target.element.name, click.target.element.selectable) == (
        "Cherry",
        True,
    )


def test_a_deferred_wayland_click_with_no_selection_stays_a_coordinate(
    press, release, window
):
    # A push-button click fires no selection effect; the post-capture pass finds
    # nothing and leaves the click exactly as the live pass produced it.
    normalizer = Normalizer(resolver=_DeferringResolver(window, ref=None))
    (click,) = [
        e
        for e in drain(normalizer, [press(1.0), release(1.02)])
        if isinstance(e, Click)
    ]
    normalizer.attribute_pending_effects()
    assert click.target.element is None


def _clicks(events):
    return [e for e in events if isinstance(e, Click)]


def test_a_deferred_click_is_bounded_by_the_next_click(press, release, window):
    # A button clicked at 1.0 and a row clicked at 1.6: the row's selection
    # lands after 1.6, and the post-capture span is 2.5s wide, so without a
    # boundary the button click would reach the row's selection and be named
    # a row. The first click's span must end at the second press; the last
    # click of the recording keeps the full span.
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    raws = [press(1.0, x=200, y=200), release(1.02, x=200, y=200)]
    raws += [press(1.6, x=500, y=500), release(1.62, x=500, y=500)]
    assert len(_clicks(drain(normalizer, raws))) == 2
    normalizer.attribute_pending_effects()
    assert [(when, until) for when, until, _ in resolver.calls] == [
        (1.0, 1.6),
        (1.6, None),
    ]


def test_a_second_press_of_a_double_click_bounds_nothing(press, release, window):
    # The second press merges into the first click, so it is not a next action
    # and must not close the span: the double click's own effect may land after
    # its second press.
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    raws = [press(1.0), release(1.02), press(1.1), release(1.12)]
    (click,) = _clicks(drain(normalizer, raws))
    assert click.count == 2
    normalizer.attribute_pending_effects()
    assert [(when, until) for when, until, _ in resolver.calls] == [(1.0, None)]


def test_a_key_press_bounds_a_deferred_click_but_a_modifier_or_scroll_does_not(
    press, release, key, window
):
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    raws = [
        press(1.0),
        release(1.02),
        RawEvent(kind="scroll", timestamp=1.3, x=200, y=200, dy=1),
        key(1.5, "Control_L"),
        key(1.9, "Down"),
    ]
    drain(normalizer, raws)
    normalizer.attribute_pending_effects()
    assert [(when, until) for when, until, _ in resolver.calls] == [(1.0, 1.9)]


def test_a_key_pressed_while_the_button_is_held_bounds_that_click(
    press, release, key, window
):
    # The click is only queued at release, after the key has been handled, so
    # `_close_pending_effects` at the key press finds nothing to bound. Without
    # the bound a selection the key caused -- Down at 1.3 moving a list's
    # selection -- would be read as the click's, and a plain button press would
    # come out `.select()`ed. The span must end at the key, not at the release
    # or the next click.
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    raws = [press(1.0), key(1.3, "Down"), key(1.4, "Down"), release(1.5)]
    raws += [press(3.0, x=500, y=500), release(3.02, x=500, y=500)]
    assert len(_clicks(drain(normalizer, raws))) == 2
    normalizer.attribute_pending_effects()
    assert [(when, until) for when, until, _ in resolver.calls] == [
        (1.0, 1.3),
        (3.0, None),
    ]


def test_a_modifier_pressed_while_the_button_is_held_bounds_nothing(
    press, release, key, window
):
    # Shift-click: the modifier goes down during the hold and selects nothing on
    # its own, so the click keeps its full span to the next action.
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    raws = [press(1.0), key(1.1, "Shift_L"), release(1.2)]
    drain(normalizer, raws)
    normalizer.attribute_pending_effects()
    assert [(when, until) for when, until, _ in resolver.calls] == [(1.0, None)]


def test_a_completed_lone_tap_bounds_the_deferred_click_before_it(
    press, release, key, window
):
    # A modifier going down bounds nothing (the test above), but a completed
    # tap is an action the same as any emitted KeyStroke: tapping Alt opens
    # the application's menu, and left unbounded the earlier click's span
    # reached the menu's gained effects and final attribution renamed a plain
    # button to the menu its OWN Alt tap opened -- emitted into the script
    # before the tap. Bounded at the tap's press, the stamp its KeyStroke
    # carries.
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    raws = [
        press(1.0),
        release(1.02),
        key(1.5, "Alt_L"),
        key(1.6, "Alt_L", kind="key_release"),
    ]
    events = drain(normalizer, raws)
    assert any(isinstance(e, KeyStroke) and e.key == "Alt_L" for e in events)
    normalizer.attribute_pending_effects()
    assert [(when, until) for when, until, _ in resolver.calls] == [(1.0, 1.5)]


def test_a_lone_tap_during_a_hold_marks_the_held_click_keyed(
    press, release, key, window
):
    # The `_Pending.keyed` half of the same rule: the click is only queued at
    # its release, after the tap has been handled, so `_close_pending_effects`
    # at the tap finds nothing to bound -- the stamp has to be kept on the
    # held press and applied when the click is queued, exactly as a real
    # key's is.
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    raws = [
        press(1.0),
        key(1.3, "Alt_L"),
        key(1.35, "Alt_L", kind="key_release"),
        release(1.5),
    ]
    drain(normalizer, raws)
    normalizer.attribute_pending_effects()
    assert [(when, until) for when, until, _ in resolver.calls] == [(1.0, 1.3)]


def test_a_drag_bounds_the_deferred_click_before_it(press, release, window):
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    raws = [
        press(1.0, x=200, y=200),
        release(1.02, x=200, y=200),
        press(2.0, x=300, y=300),
        release(2.5, x=600, y=600),
    ]
    kinds = [type(e).__name__ for e in drain(normalizer, raws)]
    assert kinds == ["Click", "Drag"]
    normalizer.attribute_pending_effects()
    assert [(when, until) for when, until, _ in resolver.calls] == [(1.0, 2.0)]


def test_a_focus_named_click_is_offered_to_the_pass_for_upgrade(press, release, window):
    # The live path named the row from its focus effect, a few milliseconds
    # before its selection effect was logged, so it does not know the row was
    # selected (`selectable` None) and the generator would emit `.click()`.
    # The pass is handed that element and may upgrade it.
    focused = ElementRef(role="list item", name="Cherry", selectable=None)
    upgraded = ElementRef(role="list item", name="Cherry", selectable=True)
    resolver = _DeferringResolver(window, ref=upgraded, live=focused)
    normalizer = Normalizer(resolver=resolver)
    (click,) = _clicks(drain(normalizer, [press(1.0), release(1.02)]))
    assert click.target.element.selectable is None
    normalizer.attribute_pending_effects()
    assert resolver.calls == [(1.0, None, focused)]
    assert click.target.element.selectable is True


def test_two_overlapping_buttons_are_bounded_in_press_order(press, release, window):
    # Left down at 1.0, right down at 1.2, right released first. The right
    # click is queued first, and the left one's release then bounded it at
    # 1.0 -- an empty span, which cost it the selection it really caused --
    # while the left click, bounded by nothing, kept a span wide enough to
    # take that selection for itself. Each press bounds the button already
    # held, and a bound before a click's own press leaves it waiting.
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    raws = [
        press(1.0, button=1),
        press(1.2, x=500, y=500, button=3),
        release(1.3, x=500, y=500, button=3),
        release(1.5, button=1),
    ]
    drain(normalizer, raws)
    assert [(when, until) for when, until, _ in resolver.calls] == [(1.0, 1.2)]
    normalizer.attribute_pending_effects()
    assert [(when, until) for when, until, _ in resolver.calls] == [
        (1.0, 1.2),
        (1.2, None),
    ]


def test_a_press_between_a_click_and_a_key_bounds_that_click(
    press, release, key, window
):
    # Click, then press another button, then a key while that button is
    # still down. The bound came from the key, so the first click's span ran
    # past the second button's press -- and a row the second button selected
    # could be handed to the first click. A press bounds what is already
    # queued, not only what is still held.
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    raws = [
        press(1.0),
        release(1.02),
        press(1.5, x=500, y=500, button=3),
        key(1.8, "Down"),
        release(1.9, x=500, y=500, button=3),
    ]
    drain(normalizer, raws)
    normalizer.attribute_pending_effects()
    assert [(when, until) for when, until, _ in resolver.calls] == [
        (1.0, 1.5),
        (1.5, 1.8),
    ]


def test_a_press_that_looked_mergeable_still_bounds_once_the_merge_is_off(
    press, release, key, window
):
    # The prediction at the press can be wrong. Click at 1.0/1.02, press
    # the same spot at 1.10 -- which looks like a double click, so it
    # bounds nothing -- and then a key at 1.25 rules the merge out. The
    # first click was bounded at the *key*, so a row the second press
    # selected at 1.15 could still come out as the first click's
    # `.select()`. The provisional stamp is what the settle uses instead.
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    raws = [press(1.0), release(1.02), press(1.10), key(1.25, "Down"), release(1.30)]
    drain(normalizer, raws)
    normalizer.attribute_pending_effects()
    spans = [(when, until) for when, until, _ in resolver.calls]
    assert spans[0] == (1.0, 1.10), spans


def test_the_second_press_of_a_double_click_still_bounds_nothing(
    press, release, window
):
    # The exemption the rule above needs: the two presses are one click, so
    # the second must not close the first's span -- its effect is the merged
    # click's own. A third, distant click is what finally bounds it.
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    raws = [
        press(1.0),
        release(1.02),
        press(1.1),
        release(1.12),
        press(3.0, x=500, y=500),
        release(3.02, x=500, y=500),
    ]
    drain(normalizer, raws)
    assert [(when, until) for when, until, _ in resolver.calls] == [(1.0, 3.0)]


def test_a_merged_press_keeps_its_own_typing_fallback(press, release, key, window):
    # The same-button shape, which is the one that catches the assignment
    # order: press, release, press again *within* the double-click time and
    # distance, then release outside the time -- so the merge is ruled out
    # at that release, which is also where the first click is settled. The
    # fake tells the two presses apart by their stamps rather than by their
    # position, since the position is the same by construction.
    entry = ElementRef(role="text", name="Filename", selectable=None)
    row = ElementRef(role="list item", name="Cherry", selectable=True)

    class _ByStamp(_RevokingResolver):
        """The first press names a row, the second the entry it really hit."""

        def focused(self):
            return None

        def resolve(self, x, y, screen=0, when=None, *, spend=True):
            # Keyed on the position as well as the stamp: a key event
            # resolves at (0, 0), and a fake that named the entry there
            # too would answer the pointer fallback with the same element
            # as the click -- so the test could not tell the two apart.
            if (x, y) != (200, 200):
                return Target(x=x, y=y, screen=screen, window=self.window)
            here = row if when is not None and when <= 1.05 else entry
            return Target(x=x, y=y, screen=screen, window=self.window, element=here)

    resolver = _ByStamp(window, ref=None, live=entry, disowned={1.0})
    normalizer = Normalizer(resolver=resolver)
    events = drain(
        normalizer,
        [
            press(1.0),
            release(1.02),
            press(1.10),
            release(1.80),
            key(1.9, "a", text="a"),
        ],
    )
    events += normalizer.flush()
    clicks = _clicks(events)
    assert clicks[0].target.element is None, "the first name was not revoked"
    (typed,) = [e for e in events if isinstance(e, TextInput)]
    assert typed.target.element is not None
    assert typed.target.element.name == "Filename"


def test_a_merge_does_not_let_the_first_press_correct_the_fallback(
    press, release, key, window
):
    # The merge branch: the fallback is the *second* press's target, while
    # the merged click still holds the first press's. A late upgrade to the
    # first press's element is a correction to that click -- and it was
    # written over the fallback, so typing went to the row the first press
    # named instead of the entry the second press actually hit, five pixels
    # away and inside the merge tolerance.
    row = ElementRef(role="list item", name="Cherry", selectable=None)
    upgraded = ElementRef(role="list item", name="Cherry", selectable=True)
    entry = ElementRef(role="text", name="Filename", selectable=None)

    class _ByPoint(_DeferringResolver):
        """(200, 200) is the row; (205, 200), five pixels on, is the entry."""

        def focused(self):
            return None

        def resolve(self, x, y, screen=0, when=None, *, spend=True):
            here = {(200, 200): row, (205, 200): entry}.get((x, y))
            return Target(x=x, y=y, screen=screen, window=self.window, element=here)

    resolver = _ByPoint(window, ref=upgraded, live=row)
    normalizer = Normalizer(resolver=resolver)
    events = drain(
        normalizer,
        [
            press(1.0),
            release(1.02),
            press(1.10, x=205),
            release(1.12, x=205),
            key(1.5, "a", text="a"),
        ],
    )
    events += normalizer.flush()
    (click,) = _clicks(events)
    assert click.count == 2, "the two presses did not merge"
    assert click.target.element is not None
    assert click.target.element.selectable is True, "the upgrade did not happen"
    (typed,) = [e for e in events if isinstance(e, TextInput)]
    assert typed.target.element is not None
    assert typed.target.element.name == "Filename"


def test_a_new_click_keeps_its_own_typing_fallback(press, release, key, window):
    # Settling the previous click can correct its target, and that
    # correction is written into the typing fallback -- which the new click
    # had already claimed, so the correction overwrote the new click's own
    # target and the typing that followed went to the pointer instead of the
    # field just clicked. The fallback and its owner move together now.
    entry = ElementRef(role="text", name="Filename", selectable=None)
    row = ElementRef(role="list item", name="Cherry", selectable=True)

    class _NoFocus(_RevokingResolver):
        """Both clicks are named live; the first one's name is disproved.

        The first click has to *have* a name for settlement to correct, and
        the second has to be the entry -- otherwise the fallback the typing
        reads is empty either way and the ordering this test is about makes
        no difference.
        """

        def focused(self):
            return None

        def resolve(self, x, y, screen=0, when=None, *, spend=True):
            here = entry if (x, y) == (500, 500) else row
            return Target(x=x, y=y, screen=screen, window=self.window, element=here)

    resolver = _NoFocus(window, ref=None, live=entry, disowned={1.0})
    normalizer = Normalizer(resolver=resolver)
    events = drain(
        normalizer,
        [
            press(1.0),
            release(1.02),
            press(1.5, x=500, y=500),
            release(1.52, x=500, y=500),
            key(1.8, "a", text="a"),
        ],
    )
    events += normalizer.flush()
    (typed,) = [e for e in events if isinstance(e, TextInput)]
    assert typed.target.element is not None
    assert typed.target.element.name == "Filename"


class _UnprovenSelectionResolver(_DeferringResolver):
    """A resolver whose live name is selectable on evidence the bound rejects.

    `effect_attribution_stands` keeps the name -- the widget's own focus
    effect fired inside the span -- while `effect_selection_stands` rejects
    the selection that marked it selectable, which is what a row focused by
    a click and selected by the *next* key looks like.
    """

    def effect_attribution_stands(self, when, until):
        return True

    def effect_selection_stands(self, when, until):
        return False


def test_a_selection_the_bound_disproves_leaves_the_widget_a_plain_click(
    press, release, key, window
):
    # The click focused the row; the Down key that followed selected it. The
    # fold that carries a widget's selection onto its own earlier focus
    # effect marked the live name selectable, and a name already selectable
    # is one the pass skips -- so the click came out `.select()`ed on the
    # strength of the key's reaction. The widget is still the one this press
    # reached, so it keeps it; only the claim that it was selected goes, and
    # the bounded lookup is then free to prove it inside the span.
    row = ElementRef(role="list item", name="Cherry", selectable=True)
    resolver = _UnprovenSelectionResolver(window, ref=None, live=row)
    normalizer = Normalizer(resolver=resolver)
    (click,) = _clicks(drain(normalizer, [press(1.0), release(1.02), key(1.3, "Down")]))
    assert click.target.element is not None
    assert (click.target.element.name, click.target.element.role) == (
        "Cherry",
        "list item",
    )
    assert click.target.element.selectable is None
    assert [(when, until) for when, until, _ in resolver.calls] == [(1.0, 1.3)]


class _CountingResolver(_DeferringResolver):
    """Records which of the two settle questions it was asked, per press."""

    def __init__(self, window, ref=None, live=None, stands=True):
        super().__init__(window, ref=ref, live=live)
        self.stands = stands
        self.asked_name = []
        self.asked_selection = []

    def effect_attribution_stands(self, when, until):
        self.asked_name.append(when)
        return self.stands

    def effect_selection_stands(self, when, until):
        self.asked_selection.append(when)
        return True


def test_a_revoked_name_still_consumes_its_selection_record(press, release, window):
    # The resolver keeps one record per named press for each question, and
    # a question never asked is a record never consumed: a click whose name
    # the bound revoked short-circuited the selection check, so its
    # selection stamp stayed in the resolver's map for the rest of the
    # recording -- one entry per revocation, growing all session. Both
    # questions are asked now, whatever the first one answers.
    row = ElementRef(role="list item", name="Cherry", selectable=True)
    resolver = _CountingResolver(window, ref=None, live=row, stands=False)
    normalizer = Normalizer(resolver=resolver)
    raws = [press(1.0), release(1.02), press(1.5, x=500, y=500)]
    raws += [release(1.52, x=500, y=500)]
    drain(normalizer, raws)
    assert resolver.asked_name == [1.0]
    assert resolver.asked_selection == [1.0], "the selection record was left behind"


def test_a_revoked_click_name_is_dropped_from_the_typing_fallback(
    press, release, key, window
):
    # The last clicked text field is what names a run of typing on a desktop
    # that publishes no per-widget focus. The live pass named this click as
    # an entry; the bound then disproved that name -- and the fallback still
    # held the old target, so the typing that started in the very same event
    # was attributed to the field the settle had just rejected. Corrected
    # with the click, the run falls back to the pointer instead.
    entry = ElementRef(role="text", name="Filename", selectable=None)

    class _NoFocus(_RevokingResolver):
        """A desktop that publishes no per-widget focus -- GNOME Shell's.

        The live name is the click's own point only, so the pointer question
        a corrected fallback falls through to answers with no element, the
        way a native-Wayland hit test does.
        """

        def focused(self):
            return None

        def resolve(self, x, y, screen=0, when=None, *, spend=True):
            here = self.live if (x, y) == (200, 200) else None
            return Target(x=x, y=y, screen=screen, window=self.window, element=here)

    resolver = _NoFocus(window, ref=None, live=entry, disowned={1.0})
    normalizer = Normalizer(resolver=resolver)
    events = drain(normalizer, [press(1.0), release(1.02), key(1.3, "a", text="a")])
    events += normalizer.flush()
    (click,) = _clicks(events)
    assert click.target.element is None
    (typed,) = [e for e in events if isinstance(e, TextInput)]
    assert typed.target.element is None
    assert (typed.target.x, typed.target.y) == (0, 0)


def test_a_click_already_known_selectable_or_not_is_left_as_named(
    press, release, window
):
    # The live path settled both: a selection effect named a selectable row,
    # and a hit-tested push button is known not selectable. The final pass is
    # still consulted -- it arbitrates menu overrides now, so it has to see
    # every click -- but with nothing to say (ref=None) the click stays
    # exactly what the live pass made it; the untouchability of a settled
    # selection is `attribute_effect_final`'s own rule.
    for live in (
        ElementRef(role="list item", name="Cherry", selectable=True),
        ElementRef(role="push button", name="Save", selectable=False),
    ):
        resolver = _DeferringResolver(window, ref=None, live=live)
        normalizer = Normalizer(resolver=resolver)
        events = drain(normalizer, [press(1.0), release(1.02)])
        normalizer.attribute_pending_effects()
        assert len(resolver.calls) == 1
        (click,) = [e for e in events if isinstance(e, Click)]
        assert click.target.element == live


def test_a_click_is_settled_as_soon_as_the_next_action_bounds_it(
    press, release, key, window
):
    # The effect log is a bounded ring. A click whose span is closed by the
    # next action has all its evidence in hand at that moment, so it is
    # attributed right then -- not held to the end of the recording, by which
    # time a long session has pushed its effects out of the ring. Only the
    # trailing click, whose span nothing has closed yet, waits for the final
    # pass.
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    raws = [
        press(1.0),
        release(1.02),
        press(1.6, x=500, y=500),
        release(1.62, x=500, y=500),
    ]
    drain(normalizer, raws)
    assert [(when, until) for when, until, _ in resolver.calls] == [(1.0, 1.6)]
    normalizer.attribute_pending_effects()
    assert [(when, until) for when, until, _ in resolver.calls] == [
        (1.0, 1.6),
        (1.6, None),
    ]
    # A key bounds and settles just the same.
    resolver = _DeferringResolver(window, ref=None)
    normalizer = Normalizer(resolver=resolver)
    drain(normalizer, [press(1.0), release(1.02), key(1.9, "Down")])
    assert [(when, until) for when, until, _ in resolver.calls] == [(1.0, 1.9)]


class _RevokingResolver(_DeferringResolver):
    """A `_DeferringResolver` that can also disown a live effect name.

    `effect_attribution_stands` answers False for the presses in `disowned`,
    standing in for a resolver whose live effect fired at or after the bound
    the normalizer later learned, and records every ask.
    """

    def __init__(self, window, ref=None, live=None, disowned=()):
        super().__init__(window, ref=ref, live=live)
        self.disowned = set(disowned)
        self.asked = []

    def effect_attribution_stands(self, when, until):
        self.asked.append((when, until))
        return when not in self.disowned


def test_a_live_effect_name_the_bound_disproves_is_revoked(press, release, window):
    # The live pass named the first click from a selection effect that fired
    # 0.35 s after the press -- but the next press came at 0.3 s, so the row
    # selected because of the SECOND action, and the first click, a button,
    # would have been rendered as `.select()` on that row. Once the bound is
    # known the resolver disowns the name and the click goes back to its honest
    # coordinates, saying why. The second click's own live name stands.
    row = ElementRef(role="list item", name="Cherry", selectable=True)
    resolver = _RevokingResolver(window, ref=None, live=row, disowned={1.0})
    normalizer = Normalizer(resolver=resolver)
    raws = [
        press(1.0),
        release(1.02),
        press(1.3, x=500, y=500),
        release(1.32, x=500, y=500),
    ]
    first, second = _clicks(drain(normalizer, raws))
    assert first.target.element is None
    assert "reacted only after the next input" in first.target.reason
    assert second.target.element == row
    normalizer.attribute_pending_effects()
    assert second.target.element == row
    assert resolver.asked == [(1.0, 1.3), (1.3, None)]
    # Stripped of its live name, the first click was still offered to the
    # effect pass over its own span, in case another effect inside it is its.
    assert resolver.calls[0] == (1.0, 1.3, None)


def test_a_revoked_click_takes_the_effect_the_pass_finds_inside_its_span(
    press, release, window
):
    # Disowning the live name is not the end of it: the pass is asked again over
    # the bounded span and may find the effect that really was this click's.
    wrong = ElementRef(role="list item", name="Cherry", selectable=True)
    right = ElementRef(role="list item", name="Apple", selectable=True)
    resolver = _RevokingResolver(window, ref=right, live=wrong, disowned={1.0})
    normalizer = Normalizer(resolver=resolver)
    raws = [
        press(1.0),
        release(1.02),
        press(1.3, x=500, y=500),
        release(1.32, x=500, y=500),
    ]
    first, _ = _clicks(drain(normalizer, raws))
    assert first.target.element == right
    assert first.target.reason is None


def test_a_live_name_the_resolver_stands_by_is_kept(press, release, window):
    # The ordinary case: the effect fired before the next input, the resolver
    # stands by the name, and the click is exactly what the live pass made it.
    row = ElementRef(role="list item", name="Cherry", selectable=True)
    resolver = _RevokingResolver(window, ref=None, live=row)
    normalizer = Normalizer(resolver=resolver)
    raws = [
        press(1.0),
        release(1.02),
        press(1.3, x=500, y=500),
        release(1.32, x=500, y=500),
    ]
    first, _ = _clicks(drain(normalizer, raws))
    assert first.target.element == row
    assert first.target.reason is None
    assert resolver.asked == [(1.0, 1.3)]
    # The final pass is consulted (it arbitrates menu overrides), but a
    # settled selection is untouchable inside it -- the name stands.
    assert len(resolver.calls) == 1


def test_pause_is_emitted_after_the_click_that_preceded_it(press, release):
    options = NormalizerOptions(pause_threshold=1.0)
    events = drain(
        Normalizer(options=options),
        [press(1.0), release(1.02), press(5.0), release(5.02)],
    )
    kinds = [type(e).__name__ for e in events]
    assert kinds == ["Click", "Pause", "Click"]
    # The gap starts the instant the click ended, so the timestamps may be
    # equal; what matters is that the pause never precedes the click.
    assert events[0].timestamp <= events[1].timestamp < events[2].timestamp
    assert events[1].origin is Origin.INFERRED


def test_typing_is_anchored_to_the_last_clicked_field(press, release, key):
    field = ElementRef(role="entry", name="Document")
    resolver = FakeResolver(elements=[((150, 150, 100, 100), field)])
    normalizer = Normalizer(resolver=resolver)
    # Click the field at (200, 200), then type with the pointer moved away.
    events = drain(
        normalizer,
        [
            press(1.0, x=200, y=200),
            release(1.02, x=200, y=200),
            RawEvent(kind="motion", timestamp=1.1, x=900, y=900),
            key(1.2, "h", "h"),
        ],
    )
    typed = [e for e in events if isinstance(e, TextInput)][0]
    assert typed.target.element == field


def test_typing_after_clicking_a_button_is_not_anchored_to_it(press, release, key):
    button = ElementRef(role="push button", name="Save")
    resolver = FakeResolver(elements=[((150, 150, 100, 100), button)])
    events = drain(
        Normalizer(resolver=resolver),
        [press(1.0, x=200, y=200), release(1.02, x=200, y=200), key(1.2, "h", "h")],
    )
    typed = [e for e in events if isinstance(e, TextInput)][0]
    assert typed.target.element is None


def test_a_wait_after_typing_is_detected(key):
    # It was not: pending text suppressed gap detection outright, so "type a
    # query, wait for results, click one" -- the shape the analyzer most wants
    # to see -- produced no Pause and therefore nothing to synchronize on.
    normalizer = Normalizer(started=0.0)
    out = []
    for raw in (
        key(1.0, "h", "h"),
        key(1.1, "i", "i"),
        RawEvent(kind="button_press", timestamp=4.0, x=5, y=5, button=1),
        RawEvent(kind="button_release", timestamp=4.05, x=5, y=5, button=1),
    ):
        out.extend(normalizer.feed(raw))
    out.extend(normalizer.flush())
    kinds = [type(e).__name__ for e in out]
    assert kinds == ["TextInput", "Pause", "Click"]
    # The text comes out before the pause that followed it, not after.
    assert out[0].text == "hi"
    assert out[1].seconds == 2.9


def test_hesitation_inside_a_word_is_not_a_pause(key):
    normalizer = Normalizer(
        options=NormalizerOptions(pause_threshold=1.0, text_idle=1.5), started=0.0
    )
    out = []
    for raw in (key(1.0, "h", "h"), key(2.2, "i", "i")):
        out.extend(normalizer.feed(raw))
    out.extend(normalizer.flush())
    assert [type(e).__name__ for e in out] == ["TextInput"]
    assert out[0].text == "hi"


# -- checks ------------------------------------------------------------------


def check_chord(key, t=1.0):
    """The default check key, ctrl+1, as the two presses it really is."""
    return [key(t, "Control_L"), key(t + 0.05, "1")]


def observed(role, name, text=None, checked=None, window=None):
    """A resolver whose one element covers everywhere, in a known state."""
    return FakeResolver(
        window=window,
        elements=[((0, 0, 10000, 10000), ElementRef(role=role, name=name))],
        text=text,
        checked=checked,
    )


def test_the_check_key_records_a_check_instead_of_a_keystroke(key):
    resolver = observed("label", "Status", text="Saved")
    events = drain(Normalizer(resolver=resolver), check_chord(key))
    assert [type(e).__name__ for e in events] == ["Assertion"]
    assert events[0].check == "text"
    assert events[0].expected == "Saved"


def test_the_check_chords_own_modifier_is_not_also_a_tap(key):
    # The chord's Ctrl press seeded a lone-tap candidate, and the matched
    # check returned before the candidate was cleared -- so releasing Ctrl
    # emitted a KeyStroke the replay then tapped into the application: a
    # bare Ctrl under the default check key, or a menu-bar-opening Alt
    # under check_key="alt+1". The chord is the recorder's own, and
    # NormalizerOptions.check_key promises all of it is swallowed --
    # releases included.
    events = drain(
        Normalizer(resolver=observed("label", "Status", text="Saved")),
        [
            key(1.0, "Control_L"),
            key(1.05, "1"),
            key(1.1, "1", kind="key_release"),
            key(1.2, "Control_L", kind="key_release"),
        ],
    )
    assert [type(e).__name__ for e in events] == ["Assertion"]


def test_the_check_key_can_be_switched_off(key):
    # With no check key the combination belongs to the application again, and
    # has to record as the hotkey it is rather than disappearing.
    normalizer = Normalizer(options=NormalizerOptions(check_key=""))
    events = drain(normalizer, check_chord(key))
    assert [type(e).__name__ for e in events] == ["HotKey"]
    assert events[0].keys == ("ctrl", "1")


def test_the_check_key_needs_its_modifier(key):
    # A bare 1 belongs to the application; only the exact combination fires.
    events = drain(
        Normalizer(resolver=observed("label", "Status", text="Saved")),
        [key(1.0, "1")],
    )
    assert [type(e).__name__ for e in events] == ["KeyStroke"]


def test_a_larger_combination_is_not_the_check_key(key):
    # Exact matching keeps ctrl+shift+1 usable in the application being
    # recorded, rather than swallowing everything built on ctrl+1.
    events = drain(
        Normalizer(resolver=observed("label", "Status", text="Saved")),
        [key(1.0, "Control_L"), key(1.05, "Shift_L"), key(1.1, "1")],
    )
    assert [type(e).__name__ for e in events] == ["HotKey"]


def test_a_check_lands_after_the_typing_it_verifies(key):
    # The shape this is used in: type a value, point at what should have
    # changed, press the key. A check emitted before the pending text would
    # replay as a check of the state before the typing happened.
    resolver = observed("entry", "Filename", text="report.txt")
    events = drain(
        Normalizer(resolver=resolver),
        [key(1.0, "h", "h"), key(1.1, "i", "i"), *check_chord(key, 1.2)],
    )
    assert [type(e).__name__ for e in events] == ["TextInput", "Assertion"]


def test_a_password_field_check_is_marked_sensitive(key):
    resolver = observed("password text", "Password", text="hunter2")
    events = drain(Normalizer(resolver=resolver), check_chord(key))
    assert events[0].sensitive is True


def test_a_checkbox_is_checked_rather_than_read(key):
    resolver = observed("check box", "Read only", text="", checked=True)
    events = drain(Normalizer(resolver=resolver), check_chord(key))
    assert (events[0].check, events[0].expected) == ("checked", True)


def test_a_button_can_only_be_checked_for_being_there(key):
    resolver = observed("push button", "Save", text="Save")
    events = drain(Normalizer(resolver=resolver), check_chord(key))
    assert events[0].check == "showing"


def test_an_empty_label_is_not_asserted_on(key):
    # A toolkit that publishes no text reports the empty string, and "this
    # label is empty" passes against an application that stopped drawing.
    resolver = observed("label", "Status", text="")
    events = drain(Normalizer(resolver=resolver), check_chord(key))
    assert events[0].check == "showing"


def test_an_empty_entry_is_asserted_on(key):
    # The opposite case: clearing a field is a real state worth verifying.
    resolver = observed("entry", "Filename", text="")
    events = drain(Normalizer(resolver=resolver), check_chord(key))
    assert (events[0].check, events[0].expected) == ("text", "")


def test_a_check_with_no_element_falls_back_to_the_window(key, window):
    resolver = FakeResolver(window=window)
    events = drain(Normalizer(resolver=resolver), check_chord(key))
    assert (events[0].check, events[0].expected) == ("window", "Example")


def test_a_check_on_nothing_is_recorded_rather_than_dropped(key):
    # Silently discarding it would leave a script that looks like it verifies
    # something; the generator turns this into a warning in the header.
    events = drain(Normalizer(resolver=FakeResolver()), check_chord(key))
    assert events[0].check == "nothing"


# -- typed text goes where focus is ------------------------------------------


def test_typing_follows_keyboard_focus_when_the_desktop_publishes_it(key, window):
    # The case no other rule sees: the field was reached by Tab, so nothing
    # was ever clicked and the pointer is wherever it was left.
    focus = Target(
        x=0,
        y=0,
        window=window,
        element=ElementRef(role="entry", name="Search"),
    )
    resolver = FakeResolver(window=window, focus=focus)
    events = drain(Normalizer(resolver=resolver), [key(1.0, "h", "h")])
    typed = [e for e in events if isinstance(e, TextInput)][0]
    assert typed.target.element.name == "Search"


def test_focus_beats_the_last_clicked_field(key, window):
    # Clicking one field and then tabbing to the next is ordinary, and the
    # clicked one is then the wrong answer.
    clicked = ElementRef(role="entry", name="First")
    focus = Target(
        x=0, y=0, window=window, element=ElementRef(role="entry", name="Second")
    )
    resolver = FakeResolver(
        window=window, elements=[((0, 0, 500, 500), clicked)], focus=focus
    )
    normalizer = Normalizer(resolver=resolver)
    events = drain(
        normalizer,
        [
            RawEvent(kind="button_press", timestamp=1.0, x=10, y=10, button=1),
            RawEvent(kind="button_release", timestamp=1.02, x=10, y=10, button=1),
            key(2.0, "h", "h"),
        ],
    )
    typed = [e for e in events if isinstance(e, TextInput)][0]
    assert typed.target.element.name == "Second"


def test_focus_on_something_that_does_not_take_text_is_ignored(key, window):
    # A button can hold focus while typing goes to the field behind it; only
    # a text role is evidence about where the characters went.
    clicked = ElementRef(role="entry", name="Name")
    focus = Target(
        x=0, y=0, window=window, element=ElementRef(role="push button", name="Save")
    )
    resolver = FakeResolver(
        window=window, elements=[((0, 0, 500, 500), clicked)], focus=focus
    )
    events = drain(
        Normalizer(resolver=resolver),
        [
            RawEvent(kind="button_press", timestamp=1.0, x=10, y=10, button=1),
            RawEvent(kind="button_release", timestamp=1.02, x=10, y=10, button=1),
            key(2.0, "h", "h"),
        ],
    )
    typed = [e for e in events if isinstance(e, TextInput)][0]
    assert typed.target.element.name == "Name"


def test_an_unnamed_focused_field_does_not_displace_a_named_clicked_one(key, window):
    # An unnamed element cannot be located at replay, so preferring it would
    # trade a locator that works for one that does not.
    clicked = ElementRef(role="entry", name="Name")
    focus = Target(x=0, y=0, window=window, element=ElementRef(role="entry", name=""))
    resolver = FakeResolver(
        window=window, elements=[((0, 0, 500, 500), clicked)], focus=focus
    )
    events = drain(
        Normalizer(resolver=resolver),
        [
            RawEvent(kind="button_press", timestamp=1.0, x=10, y=10, button=1),
            RawEvent(kind="button_release", timestamp=1.02, x=10, y=10, button=1),
            key(2.0, "h", "h"),
        ],
    )
    typed = [e for e in events if isinstance(e, TextInput)][0]
    assert typed.target.element.name == "Name"


def test_focus_is_asked_once_per_run_not_once_per_character(key, window):
    # It costs a walk of the accessible tree, and the answer that matters is
    # where the text started going.
    focus = Target(
        x=0, y=0, window=window, element=ElementRef(role="entry", name="Search")
    )

    class Counting(FakeResolver):
        calls = 0

        def focused(self):
            Counting.calls += 1
            return self.focus

    resolver = Counting(window=window, focus=focus)
    drain(
        Normalizer(resolver=resolver),
        [key(1.0, "h", "h"), key(1.1, "i", "i"), key(1.2, "!", "!")],
    )
    assert Counting.calls == 1


class KeyboardAwareResolver(FakeResolver):
    """A resolver that knows keys and the pointer can disagree."""

    def __init__(self, keyboard_window, **kwargs):
        super().__init__(**kwargs)
        self.keyboard_window = keyboard_window
        self.keyboard_calls = 0
        self.pointer_calls = 0

    def resolve(self, x, y, screen=0, when=None, *, spend=True):
        self.pointer_calls += 1
        return super().resolve(x, y, screen, when)

    def resolve_keyboard(self, x, y, screen=0, when=None):
        self.keyboard_calls += 1
        return Target(x=x, y=y, screen=screen, window=self.keyboard_window)


def test_keystrokes_and_hotkeys_are_resolved_as_keyboard_events(key, window):
    # Keys go to the focused window, which is not where the pointer rests; a
    # resolver that can tell them apart is asked the keyboard question.
    pointer = window
    focused = type(window)(title="Typing", app_id="org.example.Edit", pid=5)
    resolver = KeyboardAwareResolver(focused, window=pointer)
    events = drain(
        Normalizer(resolver=resolver),
        [
            key(1.0, "Tab"),
            key(1.2, "Control_L", kind="key_press"),
            key(1.3, "s", "s"),
        ],
    )
    keyed = [e for e in events if isinstance(e, (KeyStroke, HotKey))]
    assert len(keyed) == 2
    assert all(e.target.window.title == "Typing" for e in keyed)
    assert resolver.pointer_calls == 0


def test_typed_text_keeps_the_pointer_question_so_its_element_survives(key, window):
    # The keystroke paths ask the keyboard question; this one must not. Only
    # the pointer answer can carry an *element*, and the element is what says
    # whether a run is a password. It is asked once per run, so it never cost
    # what the per-keystroke resolves did.
    focused = type(window)(title="Typing", app_id="org.example.Edit", pid=5)
    resolver = KeyboardAwareResolver(focused, window=window)
    events = drain(Normalizer(resolver=resolver), [key(1.0, "h", "h")])
    typed = [e for e in events if isinstance(e, TextInput)][0]
    assert typed.target.window is window
    assert (resolver.pointer_calls, resolver.keyboard_calls) == (1, 0)


def test_a_password_the_keyboard_question_cannot_see_is_still_withheld(key, window):
    # The regression review caught. With the text fallback asking the keyboard
    # question the target came back window-only, `_is_secret` saw no element,
    # and a password typed into a field `focused()` could not name went into
    # the generated script in clear.
    secret = ElementRef(role="password text", name="")
    resolver = KeyboardAwareResolver(
        type(window)(title="Typing", app_id="org.example.Edit", pid=5),
        window=window,
        elements=[((0, 0, 1000, 1000), secret)],
    )
    events = drain(Normalizer(resolver=resolver), [key(1.0, "p", "p")])
    typed = [e for e in events if isinstance(e, TextInput)][0]
    assert typed.sensitive is True


def test_a_key_consumed_late_is_not_attributed_to_focus_now(key, window):
    # A single Escape is held back waiting for a second one, so it is resolved
    # after it has already closed whatever it closed. Naming focus-now would
    # make the script focus the dialog's parent and replay an Escape there,
    # where it does nothing.
    focused = type(window)(title="Parent", app_id="org.example.Edit", pid=5)
    resolver = KeyboardAwareResolver(focused, window=window)
    events = drain(
        Normalizer(resolver=resolver, lag=lambda raw: 1.5), [key(1.0, "Escape")]
    )
    keyed = [e for e in events if isinstance(e, KeyStroke)][0]
    assert keyed.target.window is None
    assert resolver.keyboard_calls == 0


def test_a_key_consumed_promptly_still_names_the_active_window(key, window):
    focused = type(window)(title="Typing", app_id="org.example.Edit", pid=5)
    resolver = KeyboardAwareResolver(focused, window=window)
    events = drain(
        Normalizer(resolver=resolver, lag=lambda raw: 0.0), [key(1.0, "Escape")]
    )
    assert events[0].target.window.title == "Typing"


def test_a_resolver_without_a_keyboard_question_gets_the_pointer_one(key, window):
    # The floor, and every test double: keys keep resolving by pointer.
    resolver = FakeResolver(window=window)
    assert not hasattr(resolver, "resolve_keyboard")
    events = drain(Normalizer(resolver=resolver), [key(1.0, "Tab")])
    assert events[0].target.window is window


# -- the stop key ------------------------------------------------------------


def stop_recorder(**overrides):
    """A Recorder with capture and context switched off, for the key logic."""
    from pyguitest_recorder.config import Settings
    from pyguitest_recorder.recorder import Recorder

    settings = Settings(window_context=False, element_context=False, **overrides)
    return Recorder(settings=settings)


def feed_stop(recorder, raws):
    """Push raw events through the stop sequence, collecting what got through."""
    passed, stopped = [], False
    for raw in raws:
        ready, stop = recorder._stop_sequence(raw)
        passed.extend(ready)
        if stop:
            stopped = True
            break
    return [r.keysym for r in passed], stopped


def test_two_escapes_in_a_row_stop_the_recording(key):
    keysyms, stopped = feed_stop(
        stop_recorder(),
        [
            key(1.0, "Escape"),
            key(1.05, "Escape", kind="key_release"),
            key(1.1, "Escape"),
        ],
    )
    assert stopped
    assert keysyms == []


def test_one_escape_is_the_applications_and_is_recorded(key):
    # Closing a dialog has to stay recordable while Escape also stops the
    # recording, so a press that does not complete a run is handed on.
    keysyms, stopped = feed_stop(
        stop_recorder(),
        [
            key(1.0, "Escape"),
            key(1.05, "Escape", kind="key_release"),
            key(2.0, "a", "a"),
        ],
    )
    assert not stopped
    assert keysyms == ["Escape", "Escape", "a"]


def test_two_slow_escapes_are_two_ordinary_presses(key):
    keysyms, stopped = feed_stop(
        stop_recorder(stop_key_interval=0.5),
        [key(1.0, "Escape"), key(5.0, "Escape"), key(6.0, "a", "a")],
    )
    assert not stopped
    assert keysyms == ["Escape", "Escape", "a"]


def test_a_single_press_key_still_stops_on_one(key):
    # `Pause` was the old default and suits a keyboard that has one.
    keysyms, stopped = feed_stop(
        stop_recorder(stop_key="Pause", stop_key_presses=1), [key(1.0, "Pause")]
    )
    assert stopped and keysyms == []


def test_the_stop_key_can_carry_a_modifier(key):
    recorder = stop_recorder(stop_key="ctrl+Escape", stop_key_presses=1)
    keysyms, stopped = feed_stop(recorder, [key(1.0, "Escape")])
    assert not stopped and keysyms == ["Escape"]
    keysyms, stopped = feed_stop(recorder, [key(2.0, "Control_L"), key(2.1, "Escape")])
    assert stopped


def test_stop_presses_that_did_not_stop_are_counted(key):
    # Pressing Escape once when two are needed does nothing visible, so the
    # natural next move is to press it again -- and the first press is by then
    # a keystroke in the script. The CLI says so rather than leaving it to be
    # discovered in the generated file.
    recorder = stop_recorder()
    feed_stop(
        recorder,
        [
            key(1.0, "Escape"),
            key(1.05, "Escape", kind="key_release"),
            key(3.0, "a", "a"),
        ],
    )
    assert recorder.unstopped_presses == 1


def test_a_clean_stop_counts_nothing(key):
    recorder = stop_recorder()
    feed_stop(recorder, [key(1.0, "Escape"), key(1.1, "Escape")])
    assert recorder.unstopped_presses == 0


def test_shift_is_kept_in_a_combination_that_has_another_modifier(key):
    # Shift and AltGr decide only whether this is a hotkey at all, because
    # they make text rather than commands. Once Ctrl is down they are part of
    # the combination: Ctrl+Shift+S is a different shortcut from Ctrl+S, and
    # dropping the Shift turned a recorded "Save As" into "Save".
    events = drain(
        Normalizer(),
        [
            key(1.0, "Control_L"),
            key(1.05, "Shift_L"),
            key(1.1, "S"),
            key(1.2, "Shift_L", kind="key_release"),
            key(1.3, "Control_L", kind="key_release"),
        ],
    )
    assert [type(e).__name__ for e in events] == ["HotKey"]
    assert events[0].keys == ("ctrl", "shift", "S")


def test_a_lone_super_tap_is_a_keystroke_not_silence(key):
    # Tapping the Super/Windows key opens Start or the GNOME Activities
    # overview, and the capture backends record the press-release pair
    # faithfully on every platform -- but the normalizer consumed it as pure
    # modifier state, with no event and no comment (where even an unnameable
    # key leaves one). The click that followed then replayed against a
    # desktop whose menu never opened, clicking whatever sat at that
    # coordinate.
    events = drain(
        Normalizer(),
        [
            key(1.0, "Super_L"),
            key(1.1, "Super_L", kind="key_release"),
        ],
    )
    assert [type(e).__name__ for e in events] == ["KeyStroke"]
    assert events[0].key == "Super_L"


def test_a_modifier_used_by_a_chord_is_not_also_a_tap(key):
    events = drain(
        Normalizer(),
        [
            key(1.0, "Super_L"),
            key(1.05, "e"),
            key(1.1, "Super_L", kind="key_release"),
        ],
    )
    assert [type(e).__name__ for e in events] == ["HotKey"]


def test_a_modifier_consumed_by_a_click_is_not_a_tap(key, press, release):
    events = drain(
        Normalizer(),
        [
            key(1.0, "Control_L"),
            press(1.05),
            release(1.1),
            key(1.2, "Control_L", kind="key_release"),
        ],
    )
    assert not any(isinstance(e, KeyStroke) for e in events)


def test_two_modifiers_down_together_are_a_forming_chord_not_taps(key):
    events = drain(
        Normalizer(),
        [
            key(1.0, "Control_L"),
            key(1.05, "Super_L"),
            key(1.1, "Super_L", kind="key_release"),
            key(1.15, "Control_L", kind="key_release"),
        ],
    )
    assert not any(isinstance(e, KeyStroke) for e in events)


def test_shift_alone_is_still_text_not_a_hotkey(key):
    events = drain(
        Normalizer(),
        [
            key(1.0, "Shift_L"),
            key(1.05, "A", "A"),
            key(1.1, "Shift_L", kind="key_release"),
        ],
    )
    assert [type(e).__name__ for e in events] == ["TextInput"]


def test_a_press_and_release_at_one_point_is_a_click_not_a_drag(press, release):
    # Where the button went down and came up decides this, not whether the
    # pointer moved in between. A real recording produced
    # `gui.drag((x, y), (x, y))`, which moves nothing while looking like it
    # does -- the user had dragged out and come back.
    motion = RawEvent(kind="motion", timestamp=1.05, x=400, y=400)
    events = drain(
        Normalizer(),
        [press(1.0, x=100, y=100), motion, release(1.2, x=100, y=100)],
    )
    assert [type(e).__name__ for e in events] == ["Click"]
    assert "left and came back" in events[0].note


def test_a_press_and_release_at_different_points_is_still_a_drag(press, release):
    motion = RawEvent(kind="motion", timestamp=1.05, x=250, y=250)
    events = drain(
        Normalizer(),
        [press(1.0, x=100, y=100), motion, release(1.2, x=400, y=400)],
    )
    assert [type(e).__name__ for e in events] == ["Drag"]


def test_an_unnamed_password_field_still_makes_the_run_secret(press, release, key):
    # The leak this exists to stop. A GTK password entry commonly publishes no
    # accessible name -- its label is a sibling -- so it was rejected as a
    # locator and the run was attributed to the username box it had been
    # tabbed out of. A real network-share password went into a script verbatim.
    username = ElementRef(role="entry", name="Username")
    secret = Target(x=0, y=0, element=ElementRef(role="password text", name=""))
    resolver = FakeResolver(elements=[((0, 0, 500, 500), username)], focus=secret)
    events = drain(
        Normalizer(resolver=resolver),
        [
            press(1.0, x=10, y=10),
            release(1.02, x=10, y=10),
            key(2.0, "Tab"),
            key(2.1, "p", "p"),
        ],
    )
    typed = [e for e in events if isinstance(e, TextInput)][0]
    assert typed.sensitive is True


def test_a_named_password_field_is_still_secret_and_still_the_target(key):
    named = Target(x=0, y=0, element=ElementRef(role="password text", name="Password"))
    events = drain(Normalizer(resolver=FakeResolver(focus=named)), [key(1.0, "p", "p")])
    typed = [e for e in events if isinstance(e, TextInput)][0]
    assert typed.sensitive is True
    assert typed.target.element.name == "Password"


def test_focus_on_an_ordinary_field_is_not_secret(key):
    plain = Target(x=0, y=0, element=ElementRef(role="entry", name="Search"))
    events = drain(Normalizer(resolver=FakeResolver(focus=plain)), [key(1.0, "p", "p")])
    assert [e for e in events if isinstance(e, TextInput)][0].sensitive is False


def motion(t, x, y):
    return RawEvent(kind="motion", timestamp=t, x=x, y=y)


def test_a_hover_becomes_a_mouse_move_carrying_how_long_it_lasted():
    # Found live on MATE: the Applications menu opens a category's submenu on
    # hover, so a recording of "hover Accessories, click Text Editor" that
    # kept only the click replayed as a click on bare desktop.
    events = drain(Normalizer(), [motion(1.0, 65, 47), motion(1.9, 400, 400)])
    assert len(events) == 1
    assert isinstance(events[0], MouseMove)
    assert (events[0].target.x, events[0].target.y) == (65, 47)
    assert events[0].dwell == pytest.approx(0.9)


def test_a_recorded_move_resolves_its_window_and_not_its_element(window):
    # The element under a move is never read: it is rendered as a coordinate
    # plus its window's origin. Resolving one anyway is an accessibility
    # hit-test per motion event, which is what made `record_motion` expensive
    # enough to consume slower than the hand making the recording.
    element = ElementRef(role="push button", name="Save")
    resolver = FakeResolver(window=window, elements=[((0, 0, 100, 100), element)])
    events = drain(
        Normalizer(options=NormalizerOptions(record_motion=True), resolver=resolver),
        [motion(1.0, 65, 47)],
    )
    assert [type(e).__name__ for e in events] == ["MouseMove"]
    assert events[0].target.window is window
    assert events[0].target.element is None


def test_a_recorded_move_that_rests_is_still_recorded_as_a_hover(window):
    # Found live on a 21-second session: `record_motion` recorded 572 positions
    # and not one rest, because the whole-path branch returned before any rest
    # bookkeeping. So a menu that opened because the pointer *stayed* on it was
    # recorded as a pointer passing through -- which is not what opens it at
    # replay, and is the one thing a hover is for.
    element = ElementRef(role="push button", name="Save")
    resolver = FakeResolver(window=window, elements=[((0, 0, 100, 100), element)])
    events = drain(
        Normalizer(options=NormalizerOptions(record_motion=True), resolver=resolver),
        [motion(1.0, 65, 47), motion(1.7, 400, 400)],
    )
    hovers = [e for e in events if e.dwell]
    assert len(hovers) == 1
    assert (hovers[0].target.x, hovers[0].target.y) == (65, 47)
    assert hovers[0].dwell == pytest.approx(0.7)
    # A rest is resolved fully, element and all, and there is one per rest
    # rather than one per motion event -- which is what keeps this affordable.
    assert hovers[0].target.element == element
    # The move that ended the rest follows it, as a plain position.
    assert events[-1].target.x == 400
    assert not events[-1].dwell


def test_a_recorded_move_that_never_rests_is_never_a_hover():
    events = drain(
        Normalizer(options=NormalizerOptions(record_motion=True)),
        [motion(1.0, 10, 10), motion(1.05, 200, 200), motion(1.1, 400, 400)],
    )
    assert [type(e).__name__ for e in events] == ["MouseMove"] * 3
    assert not [e for e in events if e.dwell]


def test_recorded_motion_respects_hover_detection_being_switched_off(window):
    events = drain(
        Normalizer(
            options=NormalizerOptions(record_motion=True, hover_threshold=0),
            resolver=FakeResolver(window=window),
        ),
        [motion(1.0, 65, 47), motion(1.9, 400, 400)],
    )
    assert not [e for e in events if e.dwell]


def test_passing_through_a_point_is_not_a_hover():
    events = drain(Normalizer(), [motion(1.0, 65, 47), motion(1.1, 400, 400)])
    assert events == []


def test_jitter_does_not_restart_the_clock():
    # A hand resting on a menu entry still moves a pixel or two. That is one
    # rest, not a series of arrivals that never lasts long enough to count.
    events = drain(
        Normalizer(),
        [
            motion(1.0, 65, 47),
            motion(1.3, 66, 48),
            motion(1.6, 67, 47),
            motion(2.0, 400, 400),
        ],
    )
    assert len(events) == 1
    assert events[0].dwell == pytest.approx(1.0)
    # ...and reported where the pointer came to a stop, not where the window
    # opened: (67, 47), the last position still inside the tolerance.
    assert (events[0].target.x, events[0].target.y) == (67, 47)


def test_a_hover_is_reported_where_the_pointer_stopped_not_where_it_arrived():
    # Read off a live recording of MATE's Applications menu: the rest that
    # opens the submenu holding "Text Editor" is spent drifting from y=41 to
    # y=48, and the hover came out at (91, 41) -- the sample that opened the
    # window, 7px above where the pointer stopped. A replay parked there for
    # the dwell sits a third of a row away from the row the hand had settled
    # on, and on a menu row that is the difference between one row and the
    # next.
    events = drain(
        Normalizer(),
        [motion(1.0, 91, 41), motion(1.14, 91, 48), motion(1.72, 400, 400)],
    )
    assert len(events) == 1
    assert isinstance(events[0], MouseMove)
    assert (events[0].target.x, events[0].target.y) == (91, 48)
    # The clock still starts when the rest did: the drift is part of the wait
    # the interface saw, and jitter must not restart it.
    assert events[0].dwell == pytest.approx(0.72)


def test_a_hover_names_the_element_under_where_the_pointer_stopped(window):
    # The element is named so a replay can find it again, so it has to be the
    # one under the pointer where it stopped -- not under the point the rest
    # happened to open at, which can be a different row of the same menu.
    settled = ElementRef(role="menu item", name="Text Editor")
    resolver = FakeResolver(window=window, elements=[((85, 45, 40, 20), settled)])
    events = drain(
        Normalizer(resolver=resolver),
        [motion(1.0, 91, 41), motion(1.14, 91, 48), motion(1.72, 400, 400)],
    )
    assert events[0].target.element == settled


def test_a_press_on_the_point_a_rest_opened_at_still_needs_a_move(press, release):
    # The pointer drifted off that point while it rested, so a press there is
    # somewhere the pointer is not: dropping the hover move would click at
    # wherever the rest left the pointer instead.
    events = drain(
        Normalizer(),
        [motion(1.0, 200, 200), motion(1.05, 206, 206), press(1.8), release(1.85)],
    )
    assert [type(e).__name__ for e in events] == ["MouseMove", "Click"]


def test_a_click_where_the_pointer_already_rested_adds_no_move(press, release):
    # Whatever renders the click moves there itself; a move saying the same
    # thing would only be noise.
    events = drain(Normalizer(), [motion(1.0, 200, 200), press(1.8), release(1.85)])
    assert [type(e).__name__ for e in events] == ["Click"]


def test_a_hover_before_a_click_elsewhere_comes_out_first(press, release):
    # Ordering: the click is buffered for its double-click window, so the
    # hover must not overtake it in the recording.
    events = drain(
        Normalizer(),
        [
            press(1.0, x=47, y=16),
            release(1.05, x=47, y=16),
            motion(1.4, 65, 47),
            motion(2.3, 226, 368),
            press(2.5, x=226, y=368),
            release(2.55, x=226, y=368),
        ],
    )
    assert [type(e).__name__ for e in events] == ["Click", "MouseMove", "Click"]


def test_typing_before_a_hover_still_comes_out_first(key):
    # The text run starts and ends before the pointer ever settles, so it
    # keeps predating the hover the way a click does.
    events = drain(
        Normalizer(),
        [
            key(1.0, "h", "h"),
            key(1.1, "i", "i"),
            motion(2.0, 65, 47),
            motion(2.9, 400, 400),
        ],
    )
    assert [type(e).__name__ for e in events] == ["TextInput", "MouseMove"]


def test_typing_during_a_hover_comes_out_after_it(key):
    # The pointer settles first (the hover begins at t=1.0) and only then
    # does typing start, into whatever was already focused -- feed()
    # deliberately does not end a hover on a keyboard event, so the text run
    # is still open when the hover is finally flushed by the later motion.
    # The hover began first and must be emitted first.
    events = drain(
        Normalizer(),
        [
            motion(1.0, 65, 47),
            key(1.5, "h", "h"),
            key(1.6, "i", "i"),
            motion(2.4, 400, 400),
        ],
    )
    assert [type(e).__name__ for e in events] == ["MouseMove", "TextInput"]
    hover, typed = events
    assert hover.dwell == pytest.approx(1.4)
    assert typed.text == "hi"


def test_typing_during_a_hover_the_recording_ended_inside_still_comes_out_after(key):
    # The same ordering as the flushed-by-motion case above, except nothing
    # follows the typing: flush() has to run the hover through _dwell before
    # letting the buffered text out, or the run that started at 1.5 lands
    # ahead of the hover that began at 1.0.
    events = drain(
        Normalizer(),
        [motion(1.0, 65, 47), key(1.5, "h", "h"), key(1.6, "i", "i")],
    )
    assert [type(e).__name__ for e in events] == ["MouseMove", "TextInput"]
    hover, typed = events
    assert hover.dwell == pytest.approx(0.6)
    assert typed.text == "hi"


def test_a_hover_open_at_the_end_of_the_recording_is_not_dropped():
    # No further motion after the pointer settles: only flush() can still
    # emit this hover, since nothing else will ever flush it. Flushed through
    # the same reporting rule as any other rest, so it lands on the last
    # position the pointer was seen at (65, 48), not the one the window opened
    # at, with the dwell still measured from where the rest began.
    events = drain(
        Normalizer(), [motion(1.0, 65, 47), motion(1.4, 66, 47), motion(1.8, 65, 48)]
    )
    assert len(events) == 1
    assert isinstance(events[0], MouseMove)
    assert (events[0].target.x, events[0].target.y) == (65, 48)
    assert events[0].dwell == pytest.approx(0.8)


def test_a_short_rest_at_the_end_of_the_recording_stays_dropped():
    # Nothing after the single motion event that started the rest, so
    # flush() has no later timestamp to measure it against and must not
    # invent one.
    events = drain(Normalizer(), [motion(1.0, 65, 47)])
    assert events == []


def test_motion_under_a_held_button_is_a_drag_not_a_hover(press, release):
    events = drain(
        Normalizer(),
        [
            press(1.0, x=10, y=10),
            motion(1.3, 10, 10),
            motion(1.9, 300, 300),
            release(2.2, x=300, y=300),
        ],
    )
    assert [type(e).__name__ for e in events] == ["Drag"]


def test_hover_detection_can_be_switched_off():
    options = NormalizerOptions(hover_threshold=0)
    events = drain(
        Normalizer(options=options), [motion(1.0, 65, 47), motion(1.9, 400, 400)]
    )
    assert events == []


def test_hover_threshold_custom_value_gates_short_rests():
    # Both existing hover tests only ever exercise the 0.3s default or the
    # 0 = off case, so a threshold hard-coded at 0.3 instead of read from
    # the option would still pass all of them. A rest just under a raised
    # threshold must be silently dropped; one just over it must still be
    # reported, the same as the default does at its own boundary.
    options = NormalizerOptions(hover_threshold=0.6)
    short = drain(
        Normalizer(options=options), [motion(1.0, 65, 47), motion(1.5, 400, 400)]
    )
    assert short == []
    long = drain(
        Normalizer(options=options), [motion(1.0, 65, 47), motion(1.7, 400, 400)]
    )
    assert len(long) == 1
    assert long[0].dwell == pytest.approx(0.7)


class TestShiftWithAKeyThatHasNoText:
    """Shift+Left selects. Left does not. Dropping the Shift lost the selection."""

    @staticmethod
    def _hold_shift_and_press(key, *names):
        events = [key(1.0, "Shift_L")]
        for i, name in enumerate(names):
            events.append(key(1.1 + i * 0.1, name))
        events.append(key(2.0, "Shift_L", kind="key_release"))
        return events

    def test_shift_left_is_a_hotkey_not_a_plain_cursor_move(self, key):
        events = drain(Normalizer(), self._hold_shift_and_press(key, "Left"))
        assert [type(e).__name__ for e in events] == ["HotKey"]
        assert events[0].keys == ("shift", "Left")

    def test_shift_held_across_three_presses_is_three_selecting_moves(self, key):
        events = drain(
            Normalizer(), self._hold_shift_and_press(key, "Left", "Left", "Left")
        )
        assert [e.keys for e in events] == [("shift", "Left")] * 3

    def test_the_other_keys_without_text_too(self, key):
        for name in ("Home", "End", "Tab", "Return", "F10", "Delete", "Up"):
            events = drain(Normalizer(), self._hold_shift_and_press(key, name))
            assert [e.keys for e in events] == [("shift", name)], name

    def test_shift_with_a_letter_is_still_text(self, key):
        # Unchanged: Shift+a is "A", typed, not a command.
        events = drain(
            Normalizer(),
            [
                key(1.0, "Shift_L"),
                key(1.1, "A", "A"),
                key(1.2, "Shift_L", kind="key_release"),
            ],
        )
        assert [type(e).__name__ for e in events] == ["TextInput"]
        assert events[0].text == "A"

    def test_a_named_key_with_no_modifier_is_still_a_keystroke(self, key):
        events = drain(Normalizer(), [key(1.0, "Left")])
        assert [type(e).__name__ for e in events] == ["KeyStroke"]

    def test_ctrl_shift_is_still_one_hotkey_with_both(self, key):
        events = drain(
            Normalizer(),
            [key(1.0, "Control_L"), key(1.05, "Shift_L"), key(1.1, "Left")],
        )
        assert events[0].keys == ("ctrl", "shift", "Left")


class TestTypingStartedBehindLiveInput:
    """Focus is read when a run is consumed, so behind a backlog it is stale.

    Found live on a GNOME Wayland desktop: a driver typed Name, Tab, Email, Tab,
    Password at machine speed while each focus read took ~400ms. The recorder fell
    1.1s behind, and by the time it read focus for the email the Tab had already
    moved it: the email was attributed to the password field (and withheld), the
    Tab after it to the first field. The dangerous direction is the mirror image --
    a stale read naming an ordinary field while a password is being typed -- so
    past `focus_max_lag` a run fails closed.
    """

    @staticmethod
    def _ordinary():
        return Target(x=0, y=0, element=ElementRef(role="entry", name="Email"))

    def _typed(self, key, lag, **options):
        resolver = FakeResolver(focus=self._ordinary())
        normalizer = Normalizer(
            options=NormalizerOptions(**options),
            resolver=resolver,
            lag=lambda raw: lag,
        )
        events = drain(normalizer, [key(1.0, "p", "p"), key(1.05, "w", "w")])
        return [e for e in events if isinstance(e, TextInput)][0], resolver

    def test_a_run_that_starts_behind_claims_no_field_and_is_withheld(self, key):
        typed, _ = self._typed(key, lag=1.1)
        # The focus read says "Email", an ordinary field: trusting it would have
        # written a password into the script in clear.
        assert typed.sensitive is True
        assert typed.target is None
        assert "1.1s behind" in typed.note
        assert typed.text == "pw"

    def test_a_run_whose_field_could_not_be_read_is_withheld(self, key):
        resolver = FakeResolver(focus=self._ordinary())

        def unreadable():
            raise _FocusUnreadable("the tree went stale")

        resolver.focused = unreadable
        events = drain(Normalizer(resolver=resolver), [key(1.0, "p", "p")])
        typed = [e for e in events if isinstance(e, TextInput)][0]
        assert typed.sensitive is True and typed.target is None
        assert "could not be read" in typed.note

    def test_a_stale_run_does_not_pay_for_a_focus_read(self, key):
        _, resolver = self._typed(key, lag=1.1)
        assert resolver.focus_calls == 0

    def test_a_run_that_keeps_up_is_attributed_to_the_focused_field(self, key):
        typed, resolver = self._typed(key, lag=0.05)
        assert typed.sensitive is False
        assert typed.target.element.name == "Email"
        assert typed.note == ""
        assert resolver.focus_calls == 1

    def test_the_threshold_is_exclusive(self, key):
        at, _ = self._typed(key, lag=0.25)
        over, _ = self._typed(key, lag=0.2501)
        assert at.sensitive is False
        assert over.sensitive is True

    def test_the_threshold_is_an_option(self, key):
        tolerant, _ = self._typed(key, lag=5.0, focus_max_lag=10.0)
        strict, _ = self._typed(key, lag=0.01, focus_max_lag=0.0)
        assert tolerant.sensitive is False
        assert strict.sensitive is True

    def test_no_lag_source_means_never_behind(self, key):
        # A saved recording being re-rendered, or a synthetic stream in a test:
        # there is no live input to be behind.
        resolver = FakeResolver(focus=self._ordinary())
        events = drain(Normalizer(resolver=resolver), [key(1.0, "p", "p")])
        typed = [e for e in events if isinstance(e, TextInput)][0]
        assert typed.sensitive is False and typed.target is not None

    def test_only_where_a_run_starts_decides_it(self, key):
        # Lag measured per run, not per character: a run that began promptly is
        # not retroactively withheld because later characters were consumed late.
        lags = iter([0.0, 9.0, 9.0])
        resolver = FakeResolver(focus=self._ordinary())
        normalizer = Normalizer(resolver=resolver, lag=lambda raw: next(lags))
        events = drain(normalizer, [key(1.0, "a", "a"), key(1.05, "b", "b")])
        typed = [e for e in events if isinstance(e, TextInput)][0]
        assert typed.text == "ab" and typed.sensitive is False

    def test_a_second_run_after_an_idle_gap_is_judged_afresh(self, key):
        lags = iter([9.0, 0.0])
        resolver = FakeResolver(focus=self._ordinary())
        normalizer = Normalizer(resolver=resolver, lag=lambda raw: next(lags))
        events = drain(normalizer, [key(1.0, "a", "a"), key(9.0, "b", "b")])
        runs = [e for e in events if isinstance(e, TextInput)]
        assert [r.sensitive for r in runs] == [True, False]


class TestTypingBehindLiveInputWithAnEmptyQueue:
    """Late, but nothing waiting can have moved focus, so the read still holds.

    Measured live: resolving a click or a Tab costs 0.2-0.8s, so typing that
    starts straight after one is nearly always past `focus_max_lag`. Failing
    closed every time withheld ordinary text as `SECRET_n` and made which text
    that happened to depend on how fast the machine was. The queue says what
    the late read cannot: whether anything that moves focus came after.
    """

    @staticmethod
    def _typed(key, queued, lag=0.8, **options):
        resolver = FakeResolver(
            focus=Target(x=0, y=0, element=ElementRef(role="entry", name="Email"))
        )
        normalizer = Normalizer(
            options=NormalizerOptions(**options),
            resolver=resolver,
            lag=lambda raw: lag,
            pending=queued,
        )
        events = drain(normalizer, [key(1.0, "p", "p"), key(1.05, "w", "w")])
        return [e for e in events if isinstance(e, TextInput)][0], resolver

    def test_an_empty_queue_keeps_the_focus_read(self, key):
        typed, resolver = self._typed(key, lambda: [])
        assert typed.sensitive is False
        assert typed.target.element.name == "Email"
        assert resolver.focus_calls == 1

    def test_more_text_waiting_does_not_move_focus(self, key):
        queued = [key(1.1, "q", "q"), key(1.15, "Shift_L"), key(1.2, "R", "R")]
        typed, _ = self._typed(key, lambda: queued)
        assert typed.sensitive is False

    @pytest.mark.parametrize(
        "keysym", ["Tab", "Return", "Escape", "Down", "Control_L", "Alt_L", "Super_L"]
    )
    def test_a_command_waiting_behind_it_could_have_moved_focus(self, key, keysym):
        typed, resolver = self._typed(key, lambda: [key(1.1, keysym)])
        assert typed.sensitive is True
        assert typed.target is None
        assert "0.8s behind" in typed.note
        assert resolver.focus_calls == 0

    def test_a_click_waiting_behind_it_could_have_moved_focus(self, key, press):
        typed, _ = self._typed(key, lambda: [press(1.1)])
        assert typed.sensitive is True

    def test_releases_do_not_move_focus(self, key, release):
        queued = [release(1.1), key(1.2, "Tab", kind="key_release")]
        typed, _ = self._typed(key, lambda: queued)
        assert typed.sensitive is False

    def test_a_source_that_cannot_say_fails_closed(self, key):
        typed, _ = self._typed(key, lambda: None)
        assert typed.sensitive is True

    def test_no_source_at_all_fails_closed(self, key):
        typed, _ = self._typed(key, None)
        assert typed.sensitive is True

    def test_far_enough_behind_fails_closed_whatever_is_queued(self, key):
        typed, _ = self._typed(key, lambda: [], lag=3.5)
        assert typed.sensitive is True

    def test_the_staleness_limit_is_an_option(self, key):
        loose, _ = self._typed(key, lambda: [], lag=3.5, focus_stale_lag=10.0)
        tight, _ = self._typed(key, lambda: [], lag=0.5, focus_stale_lag=0.4)
        assert loose.sensitive is False
        assert tight.sensitive is True

    def test_a_run_that_keeps_up_never_asks_the_queue(self, key):
        def boom():
            raise AssertionError("asked the queue for a run that was on time")

        typed, _ = self._typed(key, boom, lag=0.05)
        assert typed.sensitive is False


class TestAKeyWithNoNameAndNoText:
    """The call `MacosCaptureBackend._key` leaves to the normalizer.

    That backend sets `keysym` to "" for a virtual keycode its table does not
    name -- the keypad, the ISO section key, the JIS keys -- "rather than
    invented", and says what an unnamed key means is the normalizer's call.
    Nothing made the call, so the key became `KeyStroke(key="")` and the
    generator rendered an unrunnable script.
    """

    def _events(self, *raws):
        normalizer = Normalizer()
        out = []
        for raw in raws:
            out += normalizer.feed(raw)
        return out

    def test_it_becomes_a_comment_rather_than_an_unnameable_keystroke(self):
        events = self._events(
            RawEvent(kind="key_press", timestamp=1.0, keysym="", text="")
        )
        assert [type(event) for event in events] == [Comment]
        assert "could not" in events[0].text
        assert events[0].origin is Origin.OBSERVED

    def test_a_modifier_held_over_it_emits_no_hotkey(self):
        # The worse half of the old behaviour: a hotkey whose last key was ""
        # rendered as `send_keys("^({})")`, which raises ValueError rather
        # than merely failing to find a key.
        events = self._events(
            RawEvent(kind="key_press", timestamp=1.0, keysym="Control_L"),
            RawEvent(kind="key_press", timestamp=1.2, keysym="", text=""),
        )
        assert not [event for event in events if isinstance(event, HotKey)]
        assert [type(event) for event in events] == [Comment]

    def test_a_keypad_digit_still_types_through_its_text(self):
        # The condition is deliberately "no name *and* no text": a keypad
        # digit arrives unnamed but carries its character, and that replays
        # correctly as typing.
        events = self._events(
            RawEvent(kind="key_press", timestamp=1.0, keysym="", text="5"),
            RawEvent(kind="key_press", timestamp=9.0, keysym="Return"),
        )
        typed = [event for event in events if isinstance(event, TextInput)]
        assert [event.text for event in typed] == ["5"]
        assert not [event for event in events if isinstance(event, Comment)]


def _key(kind, at, keysym, keycode, base=None, text=""):
    return RawEvent(
        kind=f"key_{kind}",
        timestamp=at,
        keysym=keysym,
        keycode=keycode,
        base_keysym=base,
        text=text,
    )


def test_a_modifier_released_under_another_name_is_let_go():
    """Shift then Alt, Shift up first: the press is `Meta_L`, the release `Alt_L`."""
    events = drain(
        Normalizer(),
        [
            _key("press", 1.0, "Shift_L", 50),
            _key("press", 1.1, "Meta_L", 64, base="Alt_L"),
            _key("release", 1.2, "Shift_L", 50),
            _key("release", 1.3, "Alt_L", 64),
            _key("press", 2.0, "a", 38, text="a"),
        ],
    )
    assert [type(e) for e in events] == [TextInput]


def test_alt_pressed_under_shift_is_alt():
    events = drain(
        Normalizer(),
        [
            _key("press", 1.0, "Shift_L", 50),
            _key("press", 1.1, "Meta_L", 64, base="Alt_L"),
            _key("press", 1.2, "F", 41, base="f", text="F"),
        ],
    )
    assert events[0].keys == ("alt", "shift", "f")


def test_one_of_two_shifts_released_leaves_the_other_held():
    events = drain(
        Normalizer(),
        [
            _key("press", 1.0, "Control_L", 37),
            _key("press", 1.1, "Control_R", 105),
            _key("release", 1.2, "Control_L", 37),
            _key("press", 1.3, "s", 39, text="s"),
        ],
    )
    assert events[0].keys == ("ctrl", "s")


def test_a_backend_that_gives_no_keycode_still_releases_by_name():
    events = drain(
        Normalizer(),
        [
            _key("press", 1.0, "Control_L", 0),
            _key("press", 1.1, "s", 0),
            _key("release", 1.2, "Control_L", 0),
            _key("press", 2.0, "a", 0, text="a"),
        ],
    )
    assert [type(e) for e in events] == [HotKey, TextInput]


def test_both_names_of_page_up_match_the_same_chord():
    from pyguitest_recorder.analyzer.normalize import chord_matches, parse_chord

    for spec in ("ctrl+Page_Up", "ctrl+Prior", "Control+Prior"):
        assert chord_matches(spec, {"ctrl"}, "Prior")
        assert chord_matches(spec, {"ctrl"}, "Page_Up")
    assert parse_chord("super+a") == (frozenset({"meta"}), "a")
