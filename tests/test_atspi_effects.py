"""The AT-SPI effect log's query logic, without a bus.

The listener half needs a live accessibility bus and is exercised by the live
Wayland validation (docs/developers/status.md); the `nearest` matcher is pure
and is pinned here by populating the log directly.
"""

from __future__ import annotations

import time
import warnings

import pytest

from pyguitest_recorder.windows import atspi_effects
from pyguitest_recorder.windows.atspi_effects import AtspiEffect, AtspiEffectLog


def _put(log, **kw):
    base = {
        "at": 1000.0,
        "name": "Save",
        "role": "push button",
        "pid": 77,
        "toplevel": "Target",
    }
    base.update(kw)
    log._effects.append(AtspiEffect(**base))


def test_nearest_binds_an_effect_just_after_the_press():
    log = AtspiEffectLog()
    _put(log, at=1000.3, name="Choosers", role="page tab")
    got = log.nearest(after=1000.2, within=0.6, toplevel="Target")
    assert got is not None and got.name == "Choosers"


def test_nearest_matches_by_pid_where_the_toplevel_is_empty():
    # The titleless-popup fallback: a Qt menu on Wayland GNOME hit-tests to
    # a WindowRef with no title, so the title key could never tie its
    # effects back. Pid matching never crosses applications (titles can),
    # and an empty toplevel with no pid matches nothing at all.
    log = AtspiEffectLog()
    _put(log, at=1000.3, name="Do Thing", role="menu item", pid=42)
    got = log.nearest(after=1000.2, within=0.6, toplevel="", pid=42)
    assert got is not None and got.name == "Do Thing"
    assert log.nearest(after=1000.2, within=0.6, toplevel="", pid=7) is None
    assert log.nearest(after=1000.2, within=0.6, toplevel="") is None


def test_a_matching_title_wins_before_pid_is_consulted():
    # Title first: it ties the effect to the one window, where a pid reaches
    # every window of the app. Only a title that matches NOTHING falls back.
    log = AtspiEffectLog()
    _put(log, at=1000.3, name="Right", role="push button", toplevel="Target", pid=42)
    _put(
        log, at=1000.25, name="Other", role="push button", toplevel="Elsewhere", pid=42
    )
    got = log.nearest(after=1000.2, within=0.6, toplevel="Target", pid=42)
    assert got is not None and got.name == "Right"


def test_menu_open_before_reads_the_pids_most_recent_effect():
    # The application's last pre-press effect decides: a menu's gained effect
    # (or a hover selection inside it) means the popup predates the press,
    # and an ordinary widget's means no menu was up -- an open menu grabs its
    # application's input, so nothing else of its fires in between.
    log = AtspiEffectLog()
    _put(log, at=1000.0, name="Actions", role="menu")
    assert log.menu_open_before(1000.4, pid=77)
    _put(log, at=1000.2, name="Save", role="push button")
    assert not log.menu_open_before(1000.4, pid=77)


def test_menu_open_before_is_strictly_before_and_pid_scoped():
    log = AtspiEffectLog()
    # The press's own instant belongs to its reactions, not to the past.
    _put(log, at=1000.4, name="Actions", role="menu")
    assert not log.menu_open_before(1000.4, pid=77)
    # Another application's open menu says nothing about this pid's, and no
    # pid at all is no evidence -- the caller keeps the hit test's answer.
    _put(log, at=1000.1, name="Other Menu", role="menu", pid=42)
    assert not log.menu_open_before(1000.4, pid=77)
    assert not log.menu_open_before(1000.4, pid=None)
    assert log.menu_open_before(1000.4, pid=42)


def test_menu_open_evidence_survives_ring_eviction():
    # The ring is a memory bound, not the attribution record: a menu left
    # open while OTHER applications log maxlen effects has its opening
    # effect evicted, and the ring scan then finds nothing of this pid's --
    # which is no evidence, not evidence of no menu. The identified trail
    # (`_menu_seen`) answers instead. The call order here is production's:
    # the opener's attribution identified the menu effect (noting it), the
    # flood evicted it, the chooser's `nearest` identifies its own
    # post-press item first, and only then does the gate ask about the
    # moment before the press -- a newest-wins record would by then hold
    # the post-press answer.
    log = AtspiEffectLog()
    _put(log, at=1000.0, name="Actions", role="menu")
    # The opener's own span query is what identifies (and notes) it.
    assert log.nearest(after=999.9, within=0.6, toplevel="Target") is not None
    for i in range(300):  # maxlen 256: the menu effect is evicted
        _put(log, at=1001.0 + i * 0.001, name="Noise", role="push button", pid=42)
    _put(log, at=1002.0, name="Do Thing", role="menu item", selectable=True)
    assert log.nearest(after=1001.9, within=0.6, toplevel="Target") is not None
    assert log.menu_open_before(1001.9, pid=77)
    # Dismissal: once the application reacts with something that is not a
    # menu, later presses are not under one.
    _put(log, at=1003.0, name="Save", role="push button")
    assert log.nearest(after=1002.9, within=0.6, toplevel="Target") is not None
    assert not log.menu_open_before(1003.5, pid=77)


def test_a_stale_title_falls_back_to_pid():
    # The retitle shape, measured live: the very click being named changed
    # the window's title (a menu action; a Save clearing the dirty marker),
    # so the recorded title matches no effect's live ancestry ever again.
    log = AtspiEffectLog()
    _put(log, at=1000.3, name="Do Thing", role="menu item", toplevel="Doc-DONE", pid=42)
    got = log.nearest(after=1000.2, within=0.6, toplevel="Doc", pid=42)
    assert got is not None and got.name == "Do Thing"
    assert log.nearest(after=1000.2, within=0.6, toplevel="Doc", pid=7) is None
    # Strictly pid-verified: a lagging pump stamps effects at delivery, so
    # another application's backlog can land inside this press's window and
    # only the pid tells the two apart. With no pid at all (a pid-less
    # window backend whose tree recovery also failed), the rescue stays off
    # and the click keeps its coordinate.
    assert log.nearest(after=1000.2, within=0.6, toplevel="Doc", pid=None) is None


def test_the_stale_title_rescue_takes_menu_effects_only():
    # The narrowing that keeps the window scoping honest: the same app's
    # OTHER window can fire an unrelated focus/selection inside the press's
    # span, and a blanket pid rescue would hand its name to this click. A
    # list item is exactly that hazard; a menu effect cannot plausibly be
    # the other window's.
    log = AtspiEffectLog()
    _put(log, at=1000.3, name="Elsewhere", role="list item", toplevel="Other", pid=42)
    assert log.nearest(after=1000.2, within=0.6, toplevel="Target", pid=42) is None


def test_nearest_takes_the_earliest_in_the_window():
    # The first reaction to the press is the target; later effects are its
    # consequences (a tab selected, then its first child focused).
    log = AtspiEffectLog()
    _put(log, at=1000.5, name="Child", role="entry")
    _put(log, at=1000.2, name="Choosers", role="page tab")
    got = log.nearest(after=1000.0, within=0.6, toplevel="Target")
    assert got is not None and got.name == "Choosers"


def test_nearest_prefers_selection_over_an_earlier_focus_on_the_same_widget():
    # Measured on KWin/Qt: clicking a list item publishes a focus effect
    # (selectable=False) a few ms ahead of the selection effect
    # (selectable=True) on the *same* widget. Earliest-wins alone would take the
    # focus one and lose the selection, so the generator would emit `.click()`
    # for a row that should `.select()`. `nearest` keeps earliest for identity
    # but carries the selection when the same widget produced one in the window.
    log = AtspiEffectLog()
    _put(log, at=1000.20, name="Cherry", role="list item", selectable=False)
    _put(log, at=1000.21, name="Cherry", role="list item", selectable=True)
    got = log.nearest(after=1000.0, within=0.6, toplevel="Target")
    assert got is not None
    assert (got.name, got.role) == ("Cherry", "list item")
    assert got.selectable is True
    # Its stamp stays the earliest one -- identity, not the selection's time.
    assert got.at == 1000.20


def test_nearest_does_not_borrow_selectability_from_a_different_widget():
    # A selection on some *other* widget in the window must not make the chosen
    # widget look selectable -- the two are unrelated reactions.
    log = AtspiEffectLog()
    _put(log, at=1000.20, name="Save", role="push button", selectable=False)
    _put(log, at=1000.25, name="Choosers", role="page tab", selectable=True)
    got = log.nearest(after=1000.0, within=0.6, toplevel="Target")
    assert got is not None and got.name == "Save"
    assert got.selectable is False


def test_nearest_ignores_effects_before_the_press():
    log = AtspiEffectLog()
    _put(log, at=999.0, name="Earlier")
    assert log.nearest(after=1000.0, within=0.6, toplevel="Target") is None


def test_nearest_ignores_effects_past_the_window():
    log = AtspiEffectLog()
    _put(log, at=1002.0, name="Later")
    assert log.nearest(after=1000.0, within=0.6, toplevel="Target") is None


def test_nearest_is_scoped_to_the_toplevel():
    log = AtspiEffectLog()
    _put(log, at=1000.3, toplevel="Other")
    assert log.nearest(after=1000.0, within=0.6, toplevel="Target") is None


def test_nearest_skips_a_window_role_source():
    # A frame/dialog that took focus names no widget; it is not a click target.
    log = AtspiEffectLog()
    _put(log, at=1000.3, name="Target", role="frame")
    assert log.nearest(after=1000.0, within=0.6, toplevel="Target") is None


def test_nearest_skips_a_message_box_or_file_dialog_that_took_focus():
    # The two toplevel roles GTK and Qt publish besides frame/window/dialog
    # (pyguitest 0.21.0's `Role.WINDOW_ROLES`): a Save dialog taking focus
    # is no more a click target than a frame is.
    for role in ("alert", "file chooser"):
        log = AtspiEffectLog()
        _put(log, at=1000.3, name="Target", role=role)
        assert log.nearest(after=1000.0, within=0.6, toplevel="Target") is None, role


class _Node:
    """The slice of `Atspi.Accessible` `_toplevel_name` walks."""

    def __init__(self, role, name, parent=None):
        self._role, self._name, self._parent = role, name, parent

    def get_role_name(self):
        return self._role

    def get_name(self):
        return self._name

    def get_parent(self):
        return self._parent


def test_an_effect_in_a_file_dialog_is_tied_to_the_dialog():
    # Before `file chooser` and `alert` counted as toplevels the walk went
    # straight through a Save dialog to the application and named no
    # window, so `nearest(toplevel="Save")` never matched the effect.
    from pyguitest_recorder.windows.atspi_effects import AtspiEffectLog as Log

    app = _Node("application", "census")
    for role in ("file chooser", "alert"):
        dialog = _Node(role, "Save", parent=app)
        button = _Node("push button", "Cancel", parent=_Node("panel", "", dialog))
        assert Log._toplevel_name(button) == "Save", role
    unknown = _Node("push button", "Cancel", parent=_Node("panel", "", app))
    assert Log._toplevel_name(unknown) == ""


def test_toplevel_is_found_when_the_bridge_labels_it_filler():
    # Measured on the Qt AT-SPI bridge under KWin/Wayland: the toplevel that
    # carries the window title is published as `filler`, not `frame`, one
    # level below `application` -- so the window-role walk returned "" and
    # `nearest(toplevel=<kdotool title>)` never matched a real selection.
    # Keying on the tree shape (the application's child) finds it anyway.
    from pyguitest_recorder.windows.atspi_effects import AtspiEffectLog as Log

    app = _Node("application", "list_probe.py")
    toplevel = _Node("filler", "PGT List Probe", parent=app)
    lst = _Node("list", "Fruit", parent=toplevel)
    item = _Node("list item", "Cherry", parent=lst)
    assert Log._toplevel_name(item) == "PGT List Probe"


def test_a_frame_toplevel_still_resolves_the_same():
    # The window-role shortcut is unchanged: a normal `frame` toplevel
    # resolves exactly as before, so no non-Wayland tree shifts.
    from pyguitest_recorder.windows.atspi_effects import AtspiEffectLog as Log

    app = _Node("application", "app")
    frame = _Node("frame", "Main Window", parent=app)
    button = _Node("push button", "Go", parent=frame)
    assert Log._toplevel_name(button) == "Main Window"


def test_nearest_skips_a_nameless_source():
    log = AtspiEffectLog()
    _put(log, at=1000.3, name="", role="list item")
    assert log.nearest(after=1000.0, within=0.6, toplevel="Target") is None


class _FakeAccessible:
    """The slice of `Atspi.Accessible` `_on_event` reads off a reacted widget."""

    def __init__(self, name, role, pid=77):
        self._name, self._role, self._pid = name, role, pid

    def get_name(self):
        return self._name

    def get_role_name(self):
        return self._role

    def get_process_id(self):
        return self._pid

    def get_parent(self):
        return None


class _FakeAtspiEvent:
    """A `Atspi.Event` stand-in with the fields `_widget_of` branches on."""

    def __init__(self, etype, source, any_data=None, detail1=1):
        self.type = etype
        self.source = source
        self.any_data = any_data
        self.detail1 = detail1


def test_on_event_marks_a_selection_effect_selectable():
    # A source named from a selection state change was just selected, so the
    # effect is flagged selectable -- which the resolver carries onto the ref.
    log = AtspiEffectLog()
    tab = _FakeAccessible("Choosers", "page tab")
    log._on_event(_FakeAtspiEvent("object:state-changed:selected", tab, detail1=1))
    assert len(log._effects) == 1
    assert log._effects[0].selectable is True


def test_on_event_leaves_a_focus_effect_not_selectable():
    # A focus (or press) effect says nothing about selectability, so it keeps
    # the selectable=False default rather than claiming the element selects.
    log = AtspiEffectLog()
    field = _FakeAccessible("Name", "entry")
    log._on_event(_FakeAtspiEvent("object:state-changed:focused", field))
    assert len(log._effects) == 1
    assert log._effects[0].selectable is False


def test_on_event_discards_a_state_loss():
    # A state LOST is never the reaction that names a press. Measured live
    # on GNOME/Qt: choosing from a menu defocuses the menu's opener in the
    # press's own instant, and that defocus (detail1=0, source 'Actions')
    # outran the chosen item's own focus in the earliest-wins pick -- the
    # click was named as its menu's OPENER and the replay re-opened the
    # menu instead of choosing from it.
    log = AtspiEffectLog()
    opener = _FakeAccessible("Actions", "menu item")
    log._on_event(_FakeAtspiEvent("object:state-changed:focused", opener, detail1=0))
    log._on_event(_FakeAtspiEvent("object:state-changed:pressed", opener, detail1=0))
    assert not log._effects


def test_start_degrades_to_false_when_atspi_cannot_initialise(monkeypatch):
    """A dead accessibility bus must leave clicks on coordinates, not raise.

    `Recorder.start` calls `AtspiEffectLog.start` with no try/except around it,
    so an `Atspi.init()` that throws (a session with no a11y bus) has to come
    back as a quiet False -- the whole effect-log is best-effort naming.
    """
    pytest.importorskip("gi")
    import gi

    try:
        with warnings.catch_warnings():
            # PyGObject 3.56 deprecates a name its own import still reads.
            warnings.simplefilter("ignore", DeprecationWarning)
            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi
    except (ImportError, ValueError):
        pytest.skip("Atspi typelib not available")

    monkeypatch.setattr(Atspi, "init", lambda: (_ for _ in ()).throw(RuntimeError()))
    log = AtspiEffectLog()
    assert log.start() is False
    assert log._thread is None


def test_stop_before_the_worker_starts_keeps_the_worker_from_pumping():
    """A stop that lands before the worker is scheduled still ends it.

    `stop()` sets `_stopping` and joins; the worker checks that flag before
    its first slice as well as between them, because the thread may not have
    run at all by the time `stop()` returned. A worker that missed the flag
    would pump the default context for the life of the process, holding its
    listeners -- reachable in practice, since `Recorder.start()` stops this
    immediately when the capture backend fails to start.

    Drives the ordering directly rather than through GLib: `stop()` first,
    then the worker's own body, which must return without iterating.
    """
    log = AtspiEffectLog()

    class _Context:
        def __init__(self):
            self.iterations = 0

        def iteration(self, _may_block):  # pragma: no cover - must not run
            self.iterations += 1

    context = _Context()
    log._context = context
    log.stop()
    log._run()
    assert context.iterations == 0, "the worker pumped after stop() had run"
    assert log._stopping.is_set()


def test_the_worker_declines_to_pump_a_context_it_was_never_given():
    """No context means nothing to pump, and the worker says so by returning.

    `start()` always sets one, so this is only reachable by driving the
    worker directly -- which the tests here do. It is pinned because the
    alternative is silent and expensive: every slice raising AttributeError
    into the pump's own except clause, retried a hundred times a second for
    as long as the process lives.
    """
    log = AtspiEffectLog()
    assert log._context is None
    log._run()  # returns, rather than spinning on a context that is not there


def test_a_context_that_can_never_be_iterated_stops_being_retried():
    """A permanently broken context costs a bounded number of slices, not a run.

    The pump swallows a failed iteration on purpose -- a reaped accessible
    caught mid-dispatch is ordinary, and a pump that died on one would leave
    the rest of the recording unnamed with nothing to explain it. The bound
    is what keeps that from becoming a hundred wake-ups a second for the life
    of the recording.
    """
    log = AtspiEffectLog()

    class _Context:
        def __init__(self):
            self.iterations = 0

        def iteration(self, _may_block):
            self.iterations += 1
            raise RuntimeError("this context cannot be iterated")

    context = _Context()
    log._context = context
    log._run()
    assert context.iterations == atspi_effects._PUMP_FAILURE_LIMIT + 1, (
        "the pump retried a context that can never work more than its own bound"
    )


def test_one_failed_slice_does_not_end_the_pump():
    """The transient case: a slice that raises is retried, not fatal.

    The counter resets on any slice that succeeds, so it counts a broken
    context rather than a busy one -- an effect arriving after a bad dispatch
    still reaches the log.
    """
    log = AtspiEffectLog()
    calls = []

    class _Context:
        def iteration(self, _may_block):
            calls.append(len(calls))
            if len(calls) == 1:
                raise RuntimeError("one bad dispatch")
            if len(calls) >= 3:
                log._stopping.set()

    log._context = _Context()
    log._run()
    assert len(calls) >= 3, "the pump gave up after a single failed slice"


def test_the_listener_records_the_source_and_reads_nothing_off_it():
    """The fix's own site: `_on_event` must not touch the accessible at all.

    First the ancestry walk moved to `nearest` (its cost was ~8.3s of a
    measured 9.5s slowdown), and then the three identity reads followed it:
    name, role and pid are three synchronous AT-SPI round trips, paid per
    delivered event for every focus and selection change on the desktop,
    under the dispatch lock the consuming thread needs -- the remaining
    bulk of the overhead (the log still doubled a concurrent desktop-wide
    query, 2.4s against 1.2s). An effect the listener records carries only
    its source, stamp and selection kind; `_identify`/`_toplevel_of` fill
    the rest for the handful of candidates a click actually consults.
    """

    class _Widget:
        reads = 0

        def get_name(self):  # pragma: no cover - a read here is the defect
            type(self).reads += 1
            return "Confirm"

        def get_role_name(self):  # pragma: no cover - ditto
            type(self).reads += 1
            return "push button"

        def get_process_id(self):  # pragma: no cover - ditto
            type(self).reads += 1
            return 99

        def get_parent(self):  # pragma: no cover - a walk here is the defect
            raise AssertionError("the listener climbed the ancestry")

    widget = _Widget()
    log = AtspiEffectLog()
    log._on_event(type("E", (), {"source": widget, "type": "focus:"})())

    assert len(log._effects) == 1
    effect = log._effects[0]
    assert _Widget.reads == 0, (
        f"the listener made {_Widget.reads} synchronous read(s) off the "
        f"accessible -- identity belongs to `nearest`'s candidates"
    )
    assert not effect.identified
    assert effect.name == "" and effect.role == "" and effect.pid is None
    assert effect.toplevel == "", "the listener resolved the window ancestry"
    assert effect.source is widget, "the source was not kept for later"


def test_identity_is_read_once_per_candidate_in_nearest():
    """`_identify` fills name/role/pid lazily, once, like `_toplevel_of`."""

    class _Widget:
        reads = 0

        def __init__(self):
            self._parent = None

        def get_name(self):
            type(self).reads += 1
            return "Confirm"

        def get_role_name(self):
            type(self).reads += 1
            return "push button"

        def get_process_id(self):
            type(self).reads += 1
            return 99

        def get_parent(self):
            return self._parent

    widget = _Widget()
    log = AtspiEffectLog()
    log._on_event(type("E", (), {"source": widget, "type": "focus:"})())
    # Pinned before any window is asked: `_on_event` stamps the real
    # monotonic clock, and a host ~16.5 minutes after boot reads inside
    # [990.0, 990.6] -- the out-of-window probe below then flaked once,
    # unreproducibly, by actually being in the window.
    effect = log._effects[0]
    object.__setattr__(effect, "at", 1000.0)
    object.__setattr__(effect, "toplevel", "App")
    # Out of the asked window: identity is never read at all.
    assert log.nearest(after=990.0, within=0.6, toplevel="App") is None
    assert _Widget.reads == 0
    # In the window: read once, remembered, and a second ask costs nothing.
    assert log.nearest(after=1000.0, within=0.6, toplevel="App") is not None
    first = _Widget.reads
    assert first == 3
    assert log.nearest(after=1000.0, within=0.6, toplevel="App") is not None
    assert _Widget.reads == first


def test_a_source_that_stopped_answering_is_not_retried():
    """A reaped accessible names nothing, once -- and stays that way."""

    class _Gone:
        reads = 0

        def get_name(self):
            type(self).reads += 1
            raise RuntimeError("reaped")

        def get_role_name(self):  # pragma: no cover - never reached
            return ""

        def get_process_id(self):  # pragma: no cover - never reached
            return None

    log = AtspiEffectLog()
    log._on_event(type("E", (), {"source": _Gone(), "type": "focus:"})())
    effect = log._effects[0]
    object.__setattr__(effect, "at", 1000.0)
    assert log.nearest(after=1000.0, within=0.6, toplevel="App") is None
    assert _Gone.reads == 1
    assert log.nearest(after=1000.0, within=0.6, toplevel="App") is None
    assert _Gone.reads == 1, "a failed identity read was retried"


def test_the_window_ancestry_is_walked_only_for_a_candidate():
    """The listener must not pay for the ancestry of every event it sees.

    Measured on GNOME: walking it per delivered event made a concurrent
    desktop-wide AT-SPI query take 10.8s against 1.2s with no log running,
    and skipping only that walk brought it to 2.4s. `nearest` filters on
    time, name and role first, so only the few survivors are walked.
    """

    class _Node:
        """An accessible whose ancestry costs something to climb."""

        def __init__(self, name, walks):
            self._name = name
            self._walks = walks

        def get_role_name(self):
            self._walks.append(self._name)
            return "frame"

        def get_name(self):
            return self._name

        def get_parent(self):  # pragma: no cover - the role stops the walk
            return None

    walks = []
    log = AtspiEffectLog()
    # Three effects in the window, one of which the cheap predicates reject.
    log._effects.append(
        AtspiEffect(
            at=1.0,
            name="Wanted",
            role="push button",
            pid=1,
            toplevel="",
            source=_Node("Main", walks),
        )
    )
    log._effects.append(
        AtspiEffect(
            at=1.1,
            name="",
            role="push button",
            pid=1,
            toplevel="",
            source=_Node("Nameless", walks),
        )
    )
    log._effects.append(
        AtspiEffect(
            at=99.0,
            name="Later",
            role="push button",
            pid=1,
            toplevel="",
            source=_Node("OutOfWindow", walks),
        )
    )

    found = log.nearest(after=1.0, within=0.5, toplevel="Main")
    assert found is not None and found.name == "Wanted"
    assert walks == ["Main"], (
        f"walked {walks} -- an effect outside the window, or one the cheap "
        f"predicates reject, had its ancestry climbed"
    )
    # And the answer is remembered rather than re-walked.
    assert log.nearest(after=1.0, within=0.5, toplevel="Main") is not None
    assert walks == ["Main"], "the second pass walked the ancestry again"


def _stub_glib(monkeypatch=None):
    """Install stand-in `gi`/`gi.repository` modules; return the fake GLib.

    The worker-path tests below exercise ordering, not AT-SPI. Both `_run`
    and `_quit_if_stopping` import `gi.repository` unconditionally once past
    the early return, so without stubs those tests FAIL -- not skip --
    wherever the bindings are absent, which is every CI job here: they
    install `.[x11,dev]` and `.[dev]`, neither of which requests AT-SPI. And
    a skipped test is not a resolution (AGENTS.md), so the assertions stay
    live on a machine with no typelib.

    `monkeypatch` is optional only so the reader can see the stubbing from
    each test; pass it and the modules are removed again afterwards.
    """
    import sys
    import types

    class _Source:
        """Stands in for a GLib source: remembers what it was given."""

        def __init__(self, interval=None):
            self.interval = interval
            self.callback = None
            self.attached = None

        def set_callback(self, callback):
            self.callback = callback

        def attach(self, context):
            self.attached = context

    class _MainContext:
        @staticmethod
        def default():
            return object()

    class _MainLoop:
        @staticmethod
        def new(context, is_running):  # noqa: ARG004 - mirrors GLib's
            return object()

    class _GLib:
        SOURCE_REMOVE = False
        SOURCE_CONTINUE = True
        MainContext = _MainContext
        MainLoop = _MainLoop
        Timeout = _Source
        Idle = _Source

    class _Listener:
        def register(self, event_type):
            pass

    class _EventListener:
        @staticmethod
        def new(callback):  # noqa: ARG004 - signature mirrors Atspi's
            return _Listener()

    class _Atspi:
        EventListener = _EventListener

        @staticmethod
        def init():
            return 0

    gi_module = types.ModuleType("gi")
    gi_module.require_version = lambda name, version: None
    repository = types.ModuleType("gi.repository")
    repository.Atspi = _Atspi
    repository.GLib = _GLib
    gi_module.repository = repository
    if monkeypatch is not None:
        monkeypatch.setitem(sys.modules, "gi", gi_module)
        monkeypatch.setitem(sys.modules, "gi.repository", repository)
    else:
        sys.modules["gi"] = gi_module
        sys.modules["gi.repository"] = repository
    return _GLib


def test_a_restarted_log_does_not_inherit_the_previous_stop(monkeypatch):
    """`stop()` sets `_stopping`; a second `start()` has to clear it.

    Nothing else unsets the flag, so a reused instance would register every
    listener, return True, and then have `_run` see the flag still set and
    return without entering the loop -- a log that looks started, holds its
    listeners and dispatches nothing. Restarting worked before the
    default-context fix introduced the flag, so this pins a regression that
    change brought with it.

    Driven through the flag and the worker rather than through Atspi: a real
    `start()` needs a live accessibility bus, and what is being pinned is the
    ordering, not the bus.
    """
    _stub_glib(monkeypatch)
    log = AtspiEffectLog()

    class _Context:
        def __init__(self):
            self.iterations = 0

        def iteration(self, _may_block):
            self.iterations += 1
            # One slice is all this needs to prove the worker got going.
            log._stopping.set()

    log._context = _Context()
    log.stop()
    assert log._stopping.is_set()

    # What `start()` does to the flag before the worker begins pumping.
    log._stopping.clear()
    restarted = _Context()
    log._context = restarted
    log._run()
    assert restarted.iterations == 1, "a restarted worker never pumped"


def test_start_clears_the_flag_itself(monkeypatch):
    """Not just the clear the test above performs by hand: `start()` must do it.

    Pinning the behaviour in `_run`'s terms alone would pass while `start()`
    left the flag set, which is exactly the defect. So this drives the real
    `start()` through `_stub_glib`'s stand-ins -- no accessibility bus is
    needed to watch one assignment's ordering -- with a worker thread that
    never launches, since a real one would enter a real main loop.
    """
    import threading

    _stub_glib(monkeypatch)

    class _Thread:
        def __init__(self, target=None, args=(), daemon=None):
            # `args` because `start()` hands the worker the listener list its
            # own generation registered -- see `_run`.
            pass

        def start(self):
            # Deliberately not run: the worker would enter a real main loop.
            # The flag's state at the moment the worker would have begun is
            # the whole subject.
            pass

    monkeypatch.setattr(threading, "Thread", _Thread)

    log = AtspiEffectLog()
    log._stopping.set()
    assert log.start() is True
    assert not log._stopping.is_set(), "start() left the previous stop standing"


def test_a_stop_landing_mid_run_ends_the_pump_at_the_next_slice():
    """A stop that arrives while the worker is pumping ends it promptly.

    This is what replaced an ordering the `MainLoop` version needed a guard
    source for: a stop landing between the worker's flag check and `run()`
    was lost, because the source meant to quit the loop could be consumed by
    any other dispatcher of the shared default context first, after which the
    loop re-armed with nothing left to end it. A pump that returns to the
    flag every `_PUMP_INTERVAL` has nowhere for that ordering to hide -- the
    worker is never inside a loop that has to be quit from outside.
    """
    log = AtspiEffectLog()

    class _Context:
        def __init__(self):
            self.iterations = 0

        def iteration(self, _may_block):
            self.iterations += 1
            if self.iterations == 2:
                # A stop from another thread, landing mid-pump.
                log.stop()

    context = _Context()
    log._context = context
    log._run()
    assert context.iterations == 2, (
        "the pump kept going past the slice its stop landed in"
    )


def test_the_pump_holds_the_dispatch_lock_for_each_slice():
    """The other half of the fix: a slice runs under `dispatch_lock`.

    Releasing the context between slices is what unblocks a synchronous
    libatspi call on the consuming thread; holding this lock while a slice
    dispatches is what stops the two running at once. Interleaving alone was
    not enough -- GNOME aborted with a D-Bus refcount assertion -- so the
    lock being held *during* the iteration is the property, not merely its
    existence.
    """
    import threading

    log = AtspiEffectLog()
    seen = []

    def grab() -> None:
        # From *another* thread, because the lock is reentrant: asking from
        # the pump's own thread succeeds whether or not the slice holds it,
        # so it would pass with the `with` taken out -- which is the defect.
        seen.append(log.dispatch_lock.acquire(blocking=False))
        if seen[-1]:
            log.dispatch_lock.release()

    class _Context:
        def iteration(self, _may_block):
            other = threading.Thread(target=grab)
            other.start()
            other.join(timeout=5)
            log.stop()

    log._context = _Context()
    log._run()
    assert seen == [False], "another thread could dispatch during a pump slice"


def test_a_stopped_log_declines_effects_it_is_still_registered_for():
    """`stop()` promises to stop appending, and `_on_event` is what keeps it.

    Two ways a listener outlives the pump: `stop()` returns with listeners
    registered when it cannot get the dispatch lock, and -- needing no such
    expiry -- a *reader's* synchronous libatspi call pumps the default context
    incidentally, which is the fact this class is built around. So an effect
    can still be delivered to a stopped log, and dropping it has to happen
    here rather than by assuming nobody dispatches. Reported by CodeRabbit
    against the version whose docstring called the retained listeners inert.
    """
    log = AtspiEffectLog()

    class _Widget:
        def get_name(self):
            return "Late"

        def get_role_name(self):
            return "push button"

        def get_process_id(self):
            return 42

    class _Event:
        type = "object:state-changed:focused"
        source = _Widget()

    log._on_event(_Event())
    assert len(log._effects) == 1, "a running log should record the effect"

    log.stop()
    log._on_event(_Event())
    assert len(log._effects) == 1, "a stopped log appended after stop() returned"

    # And a restart starts recording again -- `start()` clears the flag.
    log._stopping.clear()
    log._on_event(_Event())
    assert len(log._effects) == 2, "a restarted log should record again"


def test_a_slice_that_waited_for_the_lock_does_not_dispatch_after_stop():
    """The pump re-checks `_stopping` after acquiring, not only before it.

    The wait for `_dispatch` is unbounded, so a slice blocked behind a reader
    could come out of that wait and dispatch once more -- after `stop()` had
    already returned.

    **The flag has to be set while the worker is already waiting**, which is
    the whole point and is what a first version of this test got wrong: it
    set `_stopping` before `_run()` started, so the loop's *pre*-lock check
    returned immediately and the post-lock one was never reached -- the test
    passed with the fix removed. Caught by CodeRabbit. The lock is therefore
    gated here so the test can block the worker inside `acquire`, flip the
    flag, and only then let it through; the handshake is explicit, with no
    sleep deciding the ordering.
    """
    import threading

    log = AtspiEffectLog()
    dispatched = []
    attempting = threading.Event()
    allowed = threading.Event()
    real = threading.RLock()

    class _GatedLock:
        """An RLock that announces the attempt and waits to be let through."""

        def acquire(self, *args, **kwargs):
            attempting.set()
            allowed.wait(timeout=5)
            return real.acquire(*args, **kwargs)

        def release(self):
            return real.release()

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *_exc):
            self.release()

    class _Context:
        def iteration(self, _may_block):
            dispatched.append(1)

    log._context = _Context()
    log._dispatch = _GatedLock()

    worker = threading.Thread(target=log._run, daemon=True)
    worker.start()
    assert attempting.wait(timeout=5), "the worker never reached the lock"

    # Now it is waiting inside acquire(), exactly where a reader would hold
    # the lock. Stop lands here, then the worker is let through.
    log._stopping.set()
    allowed.set()
    worker.join(timeout=5)
    assert not worker.is_alive(), "the worker did not finish after stop"

    assert dispatched == [], (
        "a slice that was waiting for the lock dispatched after stop() had "
        "returned -- the flag is only checked before the acquire"
    )


def test_the_worker_releases_listeners_stop_had_to_leave_behind():
    """The deferred cleanup has an owner: the worker's own exit path.

    `stop()` leaves the listeners registered when its wait for the dispatch
    lock expires, because deregistering unserialised is the crash this module
    exists to prevent. Something still has to release them -- and it cannot be
    "a later `stop()`", which was the earlier claim: `Recorder._close_context`
    drops its reference to the log the moment `stop()` returns, so no later
    `stop()` is ever made and repeated recordings in one process would
    accumulate registrations. Reported by CodeRabbit.

    Driven through the worker body directly, in the state that path leaves:
    stopping set, listeners still held.
    """
    log = AtspiEffectLog()
    released = []

    class _Listener:
        def deregister(self, event_type):
            released.append(event_type)

    class _Context:
        def iteration(self, _may_block):  # pragma: no cover - stopping already
            raise AssertionError("a stopped worker should not pump")

    log._context = _Context()
    log._listeners = [(_Listener(), "focus:")]
    log._stopping.set()

    log._run()

    assert released == ["focus:"], "the worker left stop()'s listeners registered"
    assert log._listeners == [], "the released listeners were not forgotten"


def test_the_failure_exit_leaves_listeners_to_their_caller():
    """Only a *stop* makes the worker release them.

    The failure-limit exit leaves a log that was never stopped: its listeners
    are still its caller's to release, and deregistering them here would
    silently un-register a log that still reports itself started.
    """
    log = AtspiEffectLog()
    released = []

    class _Listener:
        def deregister(self, event_type):  # pragma: no cover - must not run
            released.append(event_type)

    class _Context:
        def iteration(self, _may_block):
            raise RuntimeError("this context cannot be iterated")

    log._context = _Context()
    log._listeners = [(_Listener(), "focus:")]

    log._run()

    assert released == [], "a failure exit deregistered a log nobody stopped"
    assert len(log._listeners) == 1


def test_the_worker_waits_for_the_reader_rather_than_abandoning_cleanup():
    """The deferred cleanup keeps the job until it actually gets the lock.

    The worker can leave `_pump` through the loop's own stop check without
    ever having contended for `_dispatch`, so arriving at the exit path proves
    nothing about whether a reader still holds it. With both attempts bounded,
    a reader holding the lock through `stop()`'s wait *and* the worker's left
    the listeners registered with no owner left -- `Recorder` drops the log as
    soon as `stop()` returns. Reported by CodeRabbit on PR #84.

    Here the reader holds the lock while the worker exits, and releases it
    only afterwards; the worker must still be the one that deregisters.
    """
    import threading

    log = AtspiEffectLog()
    released = []

    class _Listener:
        def deregister(self, event_type):
            released.append(event_type)

    class _Context:
        def iteration(self, _may_block):  # pragma: no cover - stopping already
            raise AssertionError("a stopped worker should not pump")

    log._context = _Context()
    log._listeners = [(_Listener(), "focus:")]
    log._stopping.set()

    # A reader holds the lock, as a resolve in flight would.
    log._dispatch.acquire()
    done = threading.Event()

    def worker():
        log._run()
        done.set()

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    # The worker is now waiting for the lock rather than giving up on it.
    assert not done.wait(timeout=0.5), "the worker abandoned the cleanup"
    assert released == [], "it deregistered while the reader held the lock"

    log._dispatch.release()
    assert done.wait(timeout=5), "the worker never finished after the release"
    assert released == ["focus:"], "the listeners were never released"
    assert log._listeners == []


def test_a_restart_cannot_strand_the_previous_generation_s_listeners():
    """A `start()` landing mid-shutdown must not cancel the pending cleanup.

    `stop()` sets `_stopping`, and the worker checks it on the way out to
    decide whether to release. But the flag is mutable and `start()` clears
    it, so a restart arriving while the worker was still on its way to that
    check made it read "not stopping" and skip the cleanup entirely -- its
    listeners left registered with nobody to retire them, and live again
    under the new generation's cleared flag. Raised as an architecture
    finding on PR #84.

    Identity is what fixes it: each `start()` hands the worker the list it
    registered, and a later one puts its own list on the instance, so
    "superseded" is a fact no flag can erase.
    """
    log = AtspiEffectLog()
    released = []

    class _Listener:
        def __init__(self, tag):
            self.tag = tag

        def deregister(self, event_type):
            released.append((self.tag, event_type))

    class _Context:
        def iteration(self, _may_block):  # pragma: no cover - stopping already
            raise AssertionError("a finished worker should not pump")

    log._context = _Context()

    # Generation one, as `start()` would have handed it over.
    first = [(_Listener("first"), "focus:")]
    log._listeners = first
    log._stopping.set()

    # The restart lands before the worker reaches its exit check: the flag is
    # cleared and a second generation's listeners take the instance slot.
    log._stopping.clear()
    second = [(_Listener("second"), "focus:")]
    log._listeners = second

    # Now the first worker finally gets there.
    log._run(first)

    assert released == [("first", "focus:")], (
        "the superseded generation was not released, or the wrong one was"
    )
    assert log._listeners is second, "the live generation was replaced"
    assert second[0][0].tag == "second" and log._listeners == second, (
        "the new generation's listeners must be left registered"
    )


def test_a_stop_after_the_failure_limit_exit_still_finds_an_owner(monkeypatch):
    """The one path where neither `stop()` nor the worker can release.

    `_pump` returning at the failure limit leaves `_stopping` clear, so the
    worker's own exit path skips the release by design -- that log was never
    stopped. If a `stop()` then arrives while a reader holds `_dispatch`
    through its bounded wait, the worker is already dead and nothing retries:
    the listeners stay registered after `Recorder._close_context` drops the
    log. `stop()` now hands the job to a thread when no worker is left to owe
    it. Reported on PR #84.

    The reader is a *separate* thread on purpose: `_dispatch` is reentrant, so
    a test holding it on the calling thread would simply be let through and
    would prove nothing.
    """
    import threading

    monkeypatch.setattr(atspi_effects, "_STOP_LOCK_TIMEOUT", 0.05)
    log = AtspiEffectLog()
    released = []

    class _Listener:
        def deregister(self, event_type):
            released.append(event_type)

    log._listeners = [(_Listener(), "focus:")]
    # A worker that has already exited, as the failure limit leaves it.
    dead = threading.Thread(target=lambda: None)
    dead.start()
    dead.join()
    log._thread = dead

    holding, let_go = threading.Event(), threading.Event()

    def reader():
        with log._dispatch:
            holding.set()
            let_go.wait(timeout=10)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    assert holding.wait(timeout=5), "the reader never took the lock"

    log.stop()
    assert released == [], "it deregistered while the reader held the lock"

    # The handed-off owner takes it from there.
    let_go.set()
    for _ in range(200):
        if released:
            break
        time.sleep(0.02)
    assert released == ["focus:"], "nothing retried once the reader released"
    assert log._listeners == []


class _Source:
    """An accessible with a raw role, its states and a parent."""

    def __init__(self, role, parent=None, states=()):
        self._role, self._parent, self._states = role, parent, states

    def get_role_name(self):
        return self._role

    def get_parent(self):
        return self._parent

    def get_state_set(self):
        held = self._states
        return type("States", (), {"contains": lambda _self, state: state in held})()


@pytest.mark.parametrize(
    ("source", "role"),
    [
        (_Source("button"), "push button"),
        (_Source("text", states=("EDITABLE",)), "entry"),
        (_Source("text", states=("EDITABLE", "MULTI_LINE")), "text"),
        (_Source("filler", parent=_Source("application")), "frame"),
        (_Source("filler", parent=_Source("frame")), "filler"),
        (_Source("list item"), "list item"),
    ],
)
def test_an_effects_role_is_spelled_as_pyguitest_reads_it(monkeypatch, source, role):
    monkeypatch.setattr(atspi_effects, "_atspi_state", lambda name: name)
    assert atspi_effects._role_of(source) == role
