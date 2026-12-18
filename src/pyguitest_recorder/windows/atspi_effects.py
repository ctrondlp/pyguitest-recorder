"""A live log of AT-SPI effects, for naming native-Wayland clicks.

The one thing a screen coordinate cannot do on native Wayland is name the
widget under it: a toolkit does not tell a client where it is on screen, so
`element_at` is refused there (its own capability guard says so). What the
toolkit *does* publish is the effect of an interaction -- the tab that became
selected, the list item that was chosen, the control that took focus -- as an
AT-SPI event whose source *is* that widget, with no coordinate involved.

This listens for those effects as they happen and keeps a short timestamped
log. The resolver, asked to name a click it could not place by coordinate,
reads the log for the effect that fired just after the press: its source is
the widget. A plain push button is the one common control this cannot name --
Qt publishes no observable event for its click -- which stays a coordinate.

It is a gi.Atspi client of its own, independent of the resolver's pyguitest
session, and runs its event loop in a daemon thread so it neither needs nor
disturbs the main thread's synchronous AT-SPI queries. That loop runs on the
**default** `GMainContext`, because that is where libatspi dispatches (a
private one received nothing -- see `start`), which means the worker thread
takes ownership of the default context while a recording is running.

For the recorder's own process that is uncontended: nothing else there runs
a GLib loop. **Embedding this inside an application that has its own GLib or
GTK main loop is not a supported configuration**, and the ownership is why:
whichever thread acquires the default context first keeps it, so a host that
starts a recording before entering its own loop would find that loop unable
to acquire the context, and GLib callbacks -- GTK's included, which must run
on the thread their objects were created on -- dispatching on this worker
instead. A host whose loop is already running keeps ownership and dispatches
these listeners itself, which works, but the recorder does not coordinate
with a host loop and should not be asked to.

Started and stopped by the recorder around a recording; absent (and
harmless) everywhere else.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Any

__all__ = ["AtspiEffect", "AtspiEffectLog"]

# The effects whose source is the widget that reacted. `state-changed:selected`
# fires on the chosen item, `selection-changed`/`active-descendant` on the
# container, `focus:`/`state-changed:focused` on whatever took focus. Pressed
# is included for the toolkits that do emit it on a button; most do not.
_EVENTS = (
    "object:state-changed:selected",
    "object:selection-changed",
    "object:active-descendant-changed",
    "object:state-changed:focused",
    "focus:",
    "object:state-changed:pressed",
)
# Toplevel roles: where the ancestry walk stops, and the sources `nearest`
# refuses (a window that took focus names no widget). A page tab is NOT one --
# it is a perfectly good click target, so it must not be excluded here. The
# same five as pyguitest's `Role.WINDOW_ROLES`: `alert` is what GTK3's
# GtkMessageDialog and Qt's QMessageBox publish, `file chooser` what
# GtkFileChooserDialog does (measured live on seven desktops), and without
# them an effect inside a message box or a Save dialog was walked straight
# through to the application and tied to no window at all.
_WINDOW_ROLES = frozenset({"frame", "window", "dialog", "alert", "file chooser"})

_GUARD_INTERVAL_MS = 25
"""How often the startup guard re-checks, in milliseconds.

The guard covers the window between `_run` attaching it and `MainLoop.run()`
being entered -- microseconds in practice -- so the interval only decides how
soon a stop that lands inside that window is noticed. Small enough that the
timed join in `stop` never waits on it, large enough that it cannot busy-spin
the way an idle source returning SOURCE_CONTINUE would."""


@dataclass(frozen=True)
class AtspiEffect:
    """One observed effect: the widget that reacted, and when."""

    at: float
    """`time.monotonic()` when the effect fired -- the same clock every
    capture backend stamps its events with (the wayland backend rebases the
    kernel's CLOCK_REALTIME stamps onto it at capture), so a press timestamp
    and this are directly comparable."""

    name: str
    role: str
    pid: int | None
    toplevel: str
    """The name of the window-role ancestor, used to tie the effect to the
    window a click landed in -- the one match available when the window
    backend (kdotool, COSMIC) publishes no pid to match on."""

    selectable: bool = False
    """Whether this effect was a *selection* state change rather than a focus
    or press one. A selection effect's source is selectable by construction --
    it was just selected -- so the resolver carries this onto the `ElementRef`
    it builds, which is what lets the generator emit `.select()` for a native
    Wayland page tab, list item, tree item or table row named from the log.
    False for the focus and press effects in `_EVENTS`, which say nothing about
    selectability; the default keeps older constructors (the tests') working."""

    source: Any = field(default=None, compare=False, repr=False)
    """The accessible this effect came from, kept so the window ancestry can
    be resolved later instead of in the listener callback.

    Measured on GNOME (2026-12-18): walking it per delivered event made a
    desktop-wide AT-SPI query from the same process take 10.8s against 1.2s
    with no log running, and skipping only that walk brought it to 2.4s --
    so the ancestry was ~8.3s of the ~9.5s overhead, paid for events that are
    almost all discarded. `nearest` resolves it for the handful that match on
    time, name and role, which is the only place it is read.

    Excluded from `compare` and `repr`: the effects the tests build pass
    `toplevel` directly and compare as before, and an accessible proxy in a
    repr would say nothing useful."""

    selected_at: float | None = None
    """When the selection this effect's `selectable` came from fired, where
    that was a *different*, later effect on the same widget -- `nearest`'s
    fold, which carries a row's selection onto its earlier focus effect. None
    where the effect is its own evidence (a selection effect, or none at all).

    Kept because the two halves answer to different bounds: the focus effect
    is this press's by its own stamp, while a selection that fired after the
    user's next input belongs to that input. Only the resolver's
    `effect_selection_stands` reads it."""


class AtspiEffectLog:
    """Collect AT-SPI effects on a private event loop; query by time + window."""

    def __init__(self, maxlen: int = 256) -> None:
        """Keep the last `maxlen` effects; nothing runs until `start`.

        The ring is a memory bound, not an attribution window. Every reader
        asks about a span that is already closed -- the live resolver about
        the moments after a press, the normalizer about a click the next input
        action has just bounded -- and consumes the evidence then, so what the
        ring has to hold is the effects of the interaction in flight, not the
        session's. The one span still open at the end of a recording is the
        trailing click's; a burst of more effects than this inside its span
        would evict the earliest, and that is the residual the bound accepts.
        """
        self._effects: deque[AtspiEffect] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._loop: Any = None
        self._context: Any = None
        self._listeners: list[Any] = []
        self._stopping = threading.Event()
        """Set by `stop`, checked by the worker before it enters the loop.

        The idle source `stop` attaches cannot carry this alone now that the
        loop runs on the *shared* default context: any other dispatcher of
        that context -- a second effect log, a host application's own loop,
        pyguitest's dogtail calls -- can consume the source before this
        worker reaches `run()`, and the callback removes it. `run()` then
        re-arms the loop with no shutdown source left, the timed join
        expires, and the worker outlives the `stop()` that was supposed to
        end it. With a private context only this worker could dispatch that
        source, so the ordering could not arise; it can now."""

    def start(self) -> bool:
        """Begin listening. Returns False if AT-SPI cannot be started.

        False means "no effect naming", never an exception: a missing gi, or a
        session with no accessibility bus for `Atspi.init()` to reach, must
        leave clicks on coordinates rather than take down `Recorder` startup
        (which calls this with no try/except around it).

        Atspi is imported and initialised here, on the caller's (main)
        thread, and the loop runs on the **default** main context, which is
        where libatspi dispatches events -- whoever initialised it and
        whatever was thread-default at the time.

        This used to create a private `MainContext`, push it thread-default
        around `Atspi.init()` and run the loop on that, on the premise that
        Atspi binds dispatch to whatever is thread-default when it first
        initialises. **Measured false, 2026-12-17, on KWin and COSMIC
        alike**: with the a11y bus carrying 95-96 `StateChanged` signals per
        run (confirmed by `dbus-monitor` on the bus itself), a
        listener-only process built that way heard **nothing**, while a
        listener whose loop ran on the default context heard every one --
        after **4-6 ms**. The private context was dispatching nothing, and
        effects only ever arrived in a process where some *other* Atspi
        user (pyguitest's own resolver calls, in the recorder's case)
        pumped the default context incidentally. That is why a click's
        effect could appear hundreds of milliseconds late, or not at all
        inside `_EFFECT_WINDOW`: the delay was the next pump, not the
        toolkit.
        """
        try:
            import gi  # noqa: PLC0415

            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi, GLib  # noqa: PLC0415
        except (ImportError, ValueError):
            return False
        self._context = GLib.MainContext.default()
        try:
            Atspi.init()
            for event_type in _EVENTS:
                listener = Atspi.EventListener.new(self._on_event)
                listener.register(event_type)
                # Kept as (listener, event_type) pairs so `stop` can
                # deregister exactly what was registered.
                self._listeners.append((listener, event_type))
        except Exception:  # noqa: BLE001 - a dead a11y bus degrades, not raises
            self._listeners.clear()
            return False
        # The loop is created HERE, before the worker starts, so `stop` always
        # has it: created inside the worker instead, a stop() racing a slow
        # thread start found `_loop` still None, quit nothing, timed out the
        # join and left the loop -- and the registered listeners -- running
        # for the life of the process. Reachable in practice: Recorder.start()
        # stops this immediately when the capture backend fails to start.
        self._loop = GLib.MainLoop.new(self._context, False)
        # Cleared here, because `stop()` sets it and nothing else unsets it:
        # a second `start()` on the same instance would otherwise register
        # every listener, return True, and then have `_run` see the flag
        # still set and return without ever running the loop -- a log that
        # looks started, holds its listeners, and dispatches nothing. The
        # flag only exists to close the window between `start()` and the
        # worker reaching its loop, so a fresh start is exactly where it
        # stops meaning anything. (Restarting worked before the default-
        # context fix introduced the flag, so this is a regression it
        # brought with it, not a pre-existing limit.)
        self._stopping.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        """Stop the event loop, release the listeners, stop appending."""
        self._stopping.set()
        loop, context = self._loop, self._context
        if loop is not None and context is not None:
            from gi.repository import GLib  # noqa: PLC0415

            # Quit via an idle source attached to the loop's context as
            # well as setting `_stopping`: a bare loop.quit() that lands
            # before run() begins is lost (run re-arms the loop), while the
            # source fires as soon as *someone* dispatches that context. The
            # two cover different orderings and neither covers both -- the
            # source can be consumed by another dispatcher before this
            # worker starts, which is what `_stopping` is for, and
            # `_stopping` alone cannot interrupt a loop already running.
            source = GLib.Idle()
            source.set_callback(lambda *_a: loop.quit() or GLib.SOURCE_REMOVE)
            source.attach(context)
        if self._thread is not None:
            self._thread.join(timeout=3)
        for listener, event_type in self._listeners:
            with contextlib.suppress(Exception):
                listener.deregister(event_type)
        self._listeners.clear()

    def nearest(
        self,
        after: float,
        within: float,
        toplevel: str,
        before: float | None = None,
    ) -> AtspiEffect | None:
        """The earliest effect in [after, after+within] from window `toplevel`.

        Inclusive at both ends: an effect stamped in the press's own instant
        is still its effect. Earliest rather than latest: the first thing to
        react to a press is what the press did; later effects are its
        consequences. `toplevel` ties it to the clicked window by the window's
        own title, since the window backend may publish no pid to match on.

        `before` is an *exclusive* upper bound on top of the window -- the
        user's next input, for a caller that knows it. Exclusive because an
        effect stamped exactly at the next press is that press's reaction by
        the rule the whole attribution runs on, and the live gate
        (`effect_attribution_stands`) applies it strictly; expressed as a
        narrower `within`, the inclusive end above would have admitted that
        one effect and handed back the name the gate had just removed.
        """
        with self._lock:
            candidates = [
                e
                for e in self._effects
                if after <= e.at <= after + within
                and (before is None or e.at < before)
                and e.name
                and e.role not in _WINDOW_ROLES
            ]
        # The window ancestry is resolved HERE rather than in the listener,
        # and outside the lock. See `AtspiEffect.source` for the measurement:
        # walking it per delivered event cost ~8.3s of a 9.5s slowdown on a
        # concurrent AT-SPI query, for events that are almost all discarded.
        # The cheap predicates above have already thrown most of them out, so
        # only a handful of walks happen -- and never while holding the lock
        # the listener needs to append.
        candidates = [e for e in candidates if self._toplevel_of(e) == toplevel]
        if not candidates:
            return None
        earliest = min(candidates, key=lambda e: e.at)
        # A click on a selectable row publishes two near-simultaneous effects
        # on the *same* widget: it takes focus (`selectable=False`) and it
        # becomes selected (`selectable=True`), in that order -- measured on
        # KWin/Qt, a list item's focus effect led its selection effect by a few
        # milliseconds. Earliest-wins alone would name the row from the focus
        # effect and lose that it was *selected*, so the generator would emit a
        # `.click()` where a `.select()` belongs. So keep earliest for identity
        # but, when that same widget also produced a selection effect inside the
        # window, carry the selection: same source, and selection is the
        # meaningful half of the reaction. A press that only ever took focus
        # (a push button) keeps `selectable=False` and stays a click.
        # The selection's own stamp is carried with it: the fold is the one
        # place where `selectable` comes from a *later* effect than the one
        # being returned, and a caller holding this against the user's next
        # input has to be able to tell the two apart.
        selections = [
            e.at
            for e in candidates
            if e.selectable and e.name == earliest.name and e.role == earliest.role
        ]
        if not earliest.selectable and selections:
            return replace(earliest, selectable=True, selected_at=min(selections))
        return earliest

    # -- listener thread ----------------------------------------------------
    def _run(self) -> None:
        # Never enter the loop if stop() already ran: see `_stopping`. Checked
        # here rather than only in stop() because the thread may not have been
        # scheduled yet when stop() returned.
        if self._stopping.is_set():
            return
        # And again *inside* the loop, because the check above is not the end
        # of it: between it and `run()` below, stop() can set the flag while
        # another dispatcher of the shared default context consumes stop()'s
        # own idle source, which removes it -- `run()` then re-arms a loop
        # with nothing left to end it and the timed join expires. This source
        # fires on the loop's first dispatch, whoever drives it, so the
        # ordering has nowhere left to hide.
        from gi.repository import GLib  # noqa: PLC0415

        # A timeout rather than an idle source, because the callback now
        # declines to retire until the loop is running (see
        # `_quit_if_stopping`): an idle returning SOURCE_CONTINUE would spin
        # as fast as whatever dispatches the context, where a timeout costs
        # one wake-up per interval and closes the same window.
        armed = GLib.Timeout(_GUARD_INTERVAL_MS)
        armed.set_callback(self._quit_if_stopping)
        armed.attach(self._context)
        # Runs the loop over the *default* context, which is where libatspi
        # dispatches (see `start`). Nothing is pushed thread-default here:
        # `MainLoop.run()` acquires the default context for this thread, and
        # that is exactly the acquisition the events need.
        #
        # The ownership this takes is real and is documented at module level
        # rather than papered over here: in the recorder's own process
        # nothing else runs a GLib loop, so the acquisition is uncontended;
        # inside a host application with its own loop it is not, and that
        # configuration is unsupported. The earlier wording here claimed an
        # embedder "has a loop of its own pumping the same events", which is
        # only true once that loop is already running -- it says nothing
        # about a host that starts a recording first and enters its loop
        # afterwards.
        self._loop.run()

    def _quit_if_stopping(self, *_args: Any) -> Any:
        """Quit the loop if `stop` ran before it started; see `_run`.

        **Stays attached until the loop is actually running.** A GLib source
        belongs to its context, not to the worker that attached it, so any
        other dispatcher of the shared default context can run this callback
        before the worker reaches `run()`. Removing itself then would retire
        the guard inside the very window it exists to cover: `stop()` sets
        the flag, that same dispatcher consumes `stop()`'s own idle source,
        and the worker goes on to enter a loop with no shutdown source left
        -- the timed join expires and the worker outlives the stop. So it
        reports "keep me" while the loop is not yet running, and retires
        only once `stop()` has a running loop it can quit directly, or once
        stopping has been handled here.
        """
        from gi.repository import GLib  # noqa: PLC0415

        if self._stopping.is_set():
            if self._loop is not None:
                self._loop.quit()
            return GLib.SOURCE_REMOVE
        loop = self._loop
        if loop is not None and loop.is_running():
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def _on_event(self, event: Any) -> None:
        widget = self._widget_of(event)
        if widget is None:
            return
        try:
            name = widget.get_name() or ""
            role = widget.get_role_name() or ""
            pid = widget.get_process_id()
        except Exception:  # noqa: BLE001 - a reaped accessible is no effect
            return
        with self._lock:
            self._effects.append(
                AtspiEffect(
                    # time.monotonic, the pipeline's one clock -- press
                    # timestamps arrive rebased onto it, see AtspiEffect.at.
                    at=time.monotonic(),
                    name=name,
                    role=role,
                    pid=pid,
                    toplevel="",
                    source=widget,
                    selectable=self._is_selection(getattr(event, "type", "")),
                )
            )

    @staticmethod
    def _is_selection(etype: str) -> bool:
        """Whether `etype` is a selection state change, not a focus or press one.

        The three selection events in `_EVENTS`, matched the way `_widget_of`
        already branches on them. A source named from one of these was just
        selected, so the element is selectable by construction; `focus:`,
        `state-changed:focused` and `state-changed:pressed` say nothing about
        selectability and are left to the `selectable=False` default.
        """
        return (
            "selection-changed" in etype
            or "active-descendant" in etype
            or "state-changed:selected" in etype
        )

    @staticmethod
    def _widget_of(event: Any) -> Any:
        """The widget an event is really about, which is not always its source.

        Measured on the Qt AT-SPI bridge (KDE Plasma 6): a container, not the
        chosen widget, is the source of the two selection events -- a page-tab
        list for `selection-changed`, the list/tree for `active-descendant`.
        The widget the user actually acted on is the selected child, and
        naming *that* is the whole point. For `state-changed:selected` the
        source already is the item (so only when it became selected), and for
        focus the source is what took focus. Everything is `getattr`/try
        guarded: an AT-SPI shape this does not expect yields nothing and the
        click stays a coordinate, never an error.
        """
        src = getattr(event, "source", None)
        if src is None:
            return None
        etype = getattr(event, "type", "")
        try:
            if "active-descendant" in etype:
                return getattr(event, "any_data", None)
            if "selection-changed" in etype:
                if src.get_n_selected_children() > 0:
                    return src.get_selected_child(0)
                return None
            if "state-changed:selected" in etype:
                return src if getattr(event, "detail1", 0) == 1 else None
        except Exception:  # noqa: BLE001 - a selection iface that will not answer
            return None
        return src  # focus:, state-changed:focused, state-changed:pressed

    def _toplevel_of(self, effect: AtspiEffect) -> str:
        """`effect`'s window name, walking its ancestry on first use.

        An effect recorded by the listener carries its source and an empty
        `toplevel`; one built by a caller (the tests, and anything replaying
        a stored log) carries the name and no source. Both answer here, and
        the walked answer is remembered on the effect so a second candidate
        pass over the same effect is free.

        Memoised by assignment through `object.__setattr__`, since the
        dataclass is frozen: the effects live in a deque, never in a set or
        a dict, so nothing is keyed on the value being written.
        """
        if effect.toplevel or effect.source is None:
            return effect.toplevel
        name = self._toplevel_name(effect.source)
        object.__setattr__(effect, "toplevel", name)
        return name

    @staticmethod
    def _toplevel_name(src: Any) -> str:
        """The name of the window this accessible belongs to, or ''.

        Two shapes of tree, because one bridge does not label its toplevel a
        window. The usual one -- `frame`/`window`/`dialog` (etc.) ancestor --
        is matched directly. The other was measured on the Qt AT-SPI bridge
        under KWin/Wayland: the toplevel that carries the window title is
        published as a **`filler`**, not a `frame`, so the window-role check
        never fires and the title sits one level below `application`
        (desktop frame -> application -> **toplevel** -> widgets). Keying on
        the tree's *shape* -- the accessible whose parent is the
        `application` -- finds the title whatever role the bridge gave it,
        and is the same node a normal `frame` would be, so a window-role tree
        still resolves identically.

        Bounded: a cycle or a pathological tree must not hang the listener.
        """
        node = src
        prev = None
        for _ in range(24):
            try:
                role = node.get_role_name()
                if role in _WINDOW_ROLES:
                    return node.get_name() or ""
                # The toplevel is the application's direct child; return it
                # even when the bridge did not give it a window role.
                if role == "application" and prev is not None:
                    return prev.get_name() or ""
                parent = node.get_parent()
            except Exception:  # noqa: BLE001
                return ""
            if parent is None:
                return ""
            prev = node
            node = parent
        return ""
