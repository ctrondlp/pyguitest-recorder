"""The AT-SPI effect log's query logic, without a bus.

The listener half needs a live accessibility bus and is exercised by the live
Wayland validation (docs/developers/status.md); the `nearest` matcher is pure
and is pinned here by populating the log directly.
"""

from __future__ import annotations

import pytest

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


def test_start_degrades_to_false_when_atspi_cannot_initialise(monkeypatch):
    """A dead accessibility bus must leave clicks on coordinates, not raise.

    `Recorder.start` calls `AtspiEffectLog.start` with no try/except around it,
    so an `Atspi.init()` that throws (a session with no a11y bus) has to come
    back as a quiet False -- the whole effect-log is best-effort naming.
    """
    pytest.importorskip("gi")
    import gi

    try:
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
    except (ImportError, ValueError):
        pytest.skip("Atspi typelib not available")

    monkeypatch.setattr(Atspi, "init", lambda: (_ for _ in ()).throw(RuntimeError()))
    log = AtspiEffectLog()
    assert log.start() is False
    assert log._thread is None


def test_stop_before_the_worker_starts_keeps_the_worker_out_of_the_loop():
    """The shared-context ordering CodeRabbit found, pinned.

    The loop now runs on the *default* main context, so the idle source
    `stop` attaches can be consumed by any other dispatcher of that context
    -- another effect log, a host loop, pyguitest's own dogtail calls --
    before this worker reaches `run()`. The callback removes the source, and
    `run()` then re-arms the loop with no shutdown source left: the timed
    join expires and the worker outlives the stop that was meant to end it.
    With the old private context only this worker could dispatch the source,
    so the ordering could not arise.

    `_stopping` is what closes it. This drives the ordering directly rather
    than through GLib: `stop()` first, then the worker's own body, which must
    decline to enter the loop. A loop that was entered would block here
    forever on a real context, so the assertion is that `_run` returns at
    all, plus the loop never being told to run.
    """
    log = AtspiEffectLog()

    class _Loop:
        def __init__(self):
            self.ran = False

        def run(self):  # pragma: no cover - a pass means this never runs
            self.ran = True

        def quit(self):
            pass

    loop = _Loop()
    log._loop = loop
    log._context = None  # stop() skips the source when there is no context
    log.stop()
    log._run()
    assert not loop.ran, "the worker entered the loop after stop() had run"
    assert log._stopping.is_set()


def test_the_listener_records_the_source_instead_of_walking_it():
    """The fix's own site: `_on_event` must not climb the ancestry.

    The test below pins that `nearest` walks lazily; this pins that the
    listener does not walk at all, which is where the cost was. An effect it
    records carries an empty `toplevel` and its source, for `_toplevel_of` to
    resolve if anything ever asks.
    """

    class _Widget:
        role_reads = 0

        def get_name(self):
            return "Confirm"

        def get_role_name(self):
            type(self).role_reads += 1
            return "push button"

        def get_process_id(self):
            return 99

        def get_parent(self):  # pragma: no cover - a walk here is the defect
            raise AssertionError("the listener climbed the ancestry")

    widget = _Widget()
    log = AtspiEffectLog()
    log._on_event(type("E", (), {"source": widget, "type": "focus:"})())

    assert len(log._effects) == 1
    effect = log._effects[0]
    assert effect.name == "Confirm"
    assert effect.toplevel == "", "the listener resolved the window ancestry"
    assert effect.source is widget, "the source was not kept for later"
    assert _Widget.role_reads == 1, (
        f"the widget's role was read {_Widget.role_reads} times -- more than "
        f"the effect's own field needs, so something walked"
    )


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

    class _Loop:
        def __init__(self):
            self.ran = False

        def run(self):
            self.ran = True

        def quit(self):
            pass

        def is_running(self):
            return self.ran

    log._loop = _Loop()
    log._context = None
    log.stop()
    assert log._stopping.is_set()

    # What `start()` does to the flag before handing the worker its loop.
    log._stopping.clear()
    restarted = _Loop()
    log._loop = restarted
    log._run()
    assert restarted.ran, "a restarted worker declined to enter its loop"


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
        def __init__(self, target=None, daemon=None):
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


def test_a_stop_landing_between_the_check_and_the_loop_still_quits(monkeypatch):
    """The residual ordering: stop() after the guard, before `run()`.

    `_run`'s flag check cannot cover it on its own -- stop() can set the flag
    while another dispatcher of the shared default context consumes stop()'s
    idle source, which removes it, and `run()` then re-arms a loop with
    nothing to end it. The worker therefore arms its own check inside the
    loop; this drives that callback directly, in the state the race leaves.
    """
    glib = _stub_glib(monkeypatch)
    log = AtspiEffectLog()

    class _Loop:
        def __init__(self, running=False):
            self.quits = 0
            self.running = running

        def quit(self):
            self.quits += 1

        def is_running(self):
            return self.running

    loop = _Loop()
    log._loop = loop
    log._stopping.set()
    assert log._quit_if_stopping() == glib.SOURCE_REMOVE
    assert loop.quits == 1, "the in-loop check did not end a stopped loop"

    # And it must not quit a loop nobody asked to stop.
    other = AtspiEffectLog()
    other._loop = _Loop()
    other._quit_if_stopping()
    assert other._loop.quits == 0

    # The guard belongs to the context, not to the worker that attached it,
    # so any other dispatcher can run it before `run()` is entered. Retiring
    # then would empty the very window it covers, so while the loop is not
    # running it reports "keep me" -- and retires once the loop is running,
    # because stop() can quit a running loop directly.
    waiting = AtspiEffectLog()
    waiting._loop = _Loop(running=False)
    assert waiting._quit_if_stopping() == glib.SOURCE_CONTINUE, (
        "the guard retired while the loop was not yet running"
    )
    entered = AtspiEffectLog()
    entered._loop = _Loop(running=True)
    assert entered._quit_if_stopping() == glib.SOURCE_REMOVE
