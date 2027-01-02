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
session, and pumps its events in a daemon thread. That pump drives the
**default** `GMainContext`, because that is where libatspi dispatches (a
private one received nothing -- see `start`).

**It pumps that context in slices and holds it for none of them, which is the
whole reason this is safe.** The default context is not this log's to own:
libatspi dispatches *synchronous* calls on it too, and in the recorder's
process those are made constantly, from the consuming thread, by the
resolver's pyguitest session. An earlier version ran a `GLib.MainLoop` over
the context, which acquires it for the worker thread and keeps it for the
life of the recording -- and the cost of that was measured across the fleet
on 2026-12-19, on a two-click recording of a GTK window:

| session | with the loop | with this pump |
|---|---|---|
| Pop!_OS COSMIC | first AT-SPI call blocked **15.1s** | 0.02s |
| Debian GNOME | `free(): invalid next size` -> **SIGABRT** | no crash |
| Debian GNOME | 2.5-12.8s behind, SIGINT ignored 1 run in 3 | 0.0s behind |
| KaOS niri | 2.1-12.7s behind, 1 of 2 clicks kept | both kept |

So the premise the loop rested on -- "nothing else in this process runs a
GLib loop, so the acquisition is uncontended" -- was wrong in the way that
matters: the contention is not between *loops*, it is for the context, and a
synchronous libatspi call needs it exactly as much as a loop does. Two
threads reaching for it at once cost seconds on a good day and corrupted
D-Bus message refcounts on a bad one.

`dispatch_lock` is the other half, and the pump is only safe with it: the
resolver takes the same lock around its own AT-SPI work, so no two threads
ever dispatch libatspi at the same time. The lock is reentrant because the
resolver's locked entry points call one another.

Embedding this inside an application that has its own GLib or GTK main loop
is still not something the recorder coordinates with -- a host loop will
dispatch these listeners itself, which works -- but it no longer *takes* the
context away from one.

Started and stopped by the recorder around a recording; absent (and
harmless) everywhere else.
"""

from __future__ import annotations

import bisect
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

_MENU_EFFECT_ROLES = frozenset(
    {"menu", "menu item", "check menu item", "radio menu item"}
)
"""The effects the stale-title pid rescue in `nearest` may accept.

A menu is open exactly where the user is clicking, and menu clicks are the
ones that retitle the window out from under their own attribution -- while
any other role could as easily be the same application's second window
reacting to something else inside the press's span. See `nearest`."""

_PUMP_INTERVAL = 0.01
"""Seconds between pumps of the default context, in the worker thread.

What it buys is latency on an effect: nothing dispatches libatspi's events
until something iterates that context, so this is how long an effect can wait
before it is logged. 10ms against an `_EFFECT_WINDOW` of 0.6s leaves the
attribution window two orders of magnitude of headroom, and the figure is
what a correctly dispatched effect was measured arriving in anyway (10-11ms,
KDE, 2026-12-17).

The floor on it is cost: the worker wakes this often for one non-blocking
iteration, and only while a native-Wayland recording is running. The ceiling
is `stop`, which waits on `_stopping` rather than on this, so shutdown does
not pay it."""

_STOP_LOCK_TIMEOUT = 3.0
"""Seconds `stop` waits for the dispatch lock before releasing listeners anyway.

Matched to the thread join beside it, and chosen for the same reason: both
bound a wait on something that has already been told to end. The holder is
either a pump slice (one non-blocking iteration) or a resolve on the
consuming thread, and neither should take anywhere near this long -- see
`stop` for why the expiry still goes ahead."""

_PUMP_FAILURE_LIMIT = 100
"""Consecutive failed pump slices before the worker gives up.

At `_PUMP_INTERVAL` that is about a second of them: long enough that no
transient -- a reaped accessible caught mid-dispatch -- reaches it, short
enough that a context which cannot be iterated at all stops being retried a
hundred times a second for the rest of the recording. Reset by any slice that
succeeds, so it counts a broken context and not a busy one."""


def _role_of(source: Any) -> str:
    """The role of `source`, spelled the way pyguitest reads one back.

    The rest of a recording gets its roles from pyguitest, which settles the
    differences between toolkit versions: `button` is `push button`, a
    single-line `text` is an `entry`, and GTK 4.22's toplevels, published as
    `filler`, are frames. Read raw, a click named from its effect carried a
    role no other click had, and a window's own focus was taken for a widget.
    """
    from pyguitest.roles import Role, canonical_role  # noqa: PLC0415

    role = canonical_role(source.get_role_name() or "")
    if role == Role.TEXT:
        states = source.get_state_set()
        editable = states.contains(_atspi_state("EDITABLE"))
        if editable and not states.contains(_atspi_state("MULTI_LINE")):
            return Role.ENTRY
    elif role == Role.FILLER:
        parent = source.get_parent()
        if parent is not None and parent.get_role_name() == "application":
            return Role.FRAME
    return role


def _atspi_state(name: str) -> Any:
    """One `Atspi.StateType`, from the module `start` has already imported."""
    from gi.repository import Atspi  # noqa: PLC0415

    return getattr(Atspi.StateType, name)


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
    backend (COSMIC's) publishes no pid to match on."""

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

    identified: bool = field(default=True, compare=False)
    """Whether `name`/`role`/`pid` have been read off the source yet.

    The listener records an effect with its source and *no* identity --
    reading those three is three synchronous AT-SPI round trips, and paying
    them per delivered event, for every focus and selection change from
    every application on the desktop, while holding the dispatch lock the
    consuming thread needs, was the bulk of what remained after the
    ancestry walk moved to `nearest` (measured 2026-12-18: the log still
    doubled a concurrent desktop-wide query, 2.4s against 1.2s). `nearest`
    fills them through `_identify` for the handful of candidates its time
    filter admits, exactly as `_toplevel_of` fills `toplevel`. True for an
    effect built with its identity in hand -- the tests', and anything
    replaying a stored log."""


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
        self._menu_seen: dict[int, list[tuple[float, bool]]] = {}
        """Per pid, stamp-ordered: each *identified* effect's stamp and
        whether it was menu-role -- the record `menu_open_before` falls back
        on when the ring has evicted the evidence. Kept outside the ring
        because the ring is a memory bound and this is not: a menu left open
        while other applications log `maxlen` effects has its opening effect
        evicted, while the question "was this pid's menu up at that press"
        is still being asked. A trail rather than a newest-wins cell, since
        the queries are historical -- `nearest` identifies (and so notes) a
        press's own post-press reactions before the gate asks about the
        moment before the press, and a single cell would by then hold the
        newer answer. Written only on the consuming thread (identification
        happens in the query scans, never in the listener), so it needs no
        lock. Bounded per pid by `_MENU_TRAIL`, evicting the OLDEST -- every
        query concerns a press whose span was just read, so what it needs is
        the newest entry before that press, which old-end eviction never
        touches. Dismissal needs no event of its own: the menu closing emits
        nothing gain-only, but the next thing the application reacts to is
        not a menu, and that newer non-menu entry answers later queries."""
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._context: Any = None
        self._listeners: list[Any] = []
        self._dispatch = threading.RLock()
        """Serialises libatspi dispatch between this log and its reader.

        Held by the worker around each pump slice and by the resolver around
        its own AT-SPI work, so the two never dispatch at once -- see the
        module docstring for what happened when they could. Reentrant because
        the resolver's locked entry points call one another (`resolve` ->
        `nearest` -> the ancestry walk).

        Owned here rather than by the resolver because the log is the thing
        whose absence makes the lock unnecessary: off native Wayland no log
        is created, so there is no second dispatcher and nothing to pay."""
        self._stopping = threading.Event()
        """Set by `stop`; the worker checks it before and between pump slices.

        It is the whole shutdown mechanism now. While a `MainLoop` ran over
        the shared default context this flag needed an idle source beside it
        and still raced -- any other dispatcher of that context could consume
        the source before the worker reached `run()`, after which the loop
        re-armed with nothing left to quit it and the worker outlived its own
        `stop`. A pump that returns to this check every `_PUMP_INTERVAL`
        has no such window: there is no loop to be stuck inside."""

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
        previous = self._thread
        if previous is not None and previous.is_alive():
            # A superseded worker can still be parked inside `_pump`'s
            # unbounded wait for the dispatch lock, behind a long resolve --
            # the very case whose `stop()` returned on a timed-out join.
            # Clearing `_stopping` below while it waits would resurrect it
            # under this new generation: its post-acquire re-check would
            # read "not stopping", it would pump forever, its exit-path
            # cleanup (the release `stop()` deferred to it) would never
            # run, and every effect would be appended twice through the
            # shared `_on_event`. The capture backends refuse a start over
            # a live pump for the same reason (win32, x11); here a bounded
            # wait gives the reader a chance to finish first, and a worker
            # that outlives it means no effect naming this recording --
            # clicks stay coordinates, which is the degradation `start`
            # already promises over an error.
            previous.join(timeout=_STOP_LOCK_TIMEOUT)
            if previous.is_alive():
                return False
        try:
            import gi  # noqa: PLC0415

            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi, GLib  # noqa: PLC0415
        except (ImportError, ValueError):
            return False
        self._context = GLib.MainContext.default()
        # A list of this start's own, handed to the worker below rather than
        # read back off the instance. That is what ties a deferred cleanup to
        # the generation that created it: a later `start()` replaces
        # `self._listeners` with a list of its own, so the worker still
        # releases exactly what it registered and can neither strand those
        # listeners nor deregister a newer generation's. See `_run`.
        listeners: list[Any] = []
        try:
            Atspi.init()
            for event_type in _EVENTS:
                listener = Atspi.EventListener.new(self._on_event)
                listener.register(event_type)
                # Kept as (listener, event_type) pairs so `stop` can
                # deregister exactly what was registered.
                listeners.append((listener, event_type))
        except Exception:  # noqa: BLE001 - a dead a11y bus degrades, not raises
            for listener, event_type in listeners:
                with contextlib.suppress(Exception):
                    listener.deregister(event_type)
            return False
        self._listeners = listeners
        # Cleared here, because `stop()` sets it and nothing else unsets it:
        # a second `start()` on the same instance would otherwise register
        # every listener, return True, and then have `_run` see the flag
        # still set and return without ever pumping -- a log that looks
        # started, holds its listeners, and dispatches nothing.
        self._stopping.clear()
        self._thread = threading.Thread(
            target=self._run, args=(listeners,), daemon=True
        )
        self._thread.start()
        return True

    @property
    def dispatch_lock(self) -> threading.RLock:
        """The lock a reader must hold around its own AT-SPI calls.

        See `_dispatch`. Exposed because the resolver is the reader and holds
        no reference to this class otherwise; it takes this around the work
        that reaches libatspi, which is what keeps the pump off the context
        while a synchronous call is in flight.
        """
        return self._dispatch

    def stop(self) -> None:
        """Stop the pump, release the listeners, stop appending.

        Setting the flag is the whole of ending the pump: the worker checks it
        between slices and is never blocked inside a loop that has to be quit
        from outside, so there is no ordering here for a start/stop race to
        hide in. The join is bounded for the one case it cannot rule out -- a
        slice waiting on `_dispatch` behind a long synchronous call -- and a
        worker that outlives it is sleeping on `_stopping`, holding nothing.

        **The deregistration takes `_dispatch`**, because a join that timed
        out leaves the worker possibly mid-slice, and tearing listeners down
        while a slice is dispatching them is the same two-threads-in-one-
        D-Bus-connection the lock exists to prevent -- the shape that aborted
        GNOME.

        Bounded, because the lock can also be held by the *reader* -- a
        resolve in flight on the consuming thread -- and this runs on the way
        out of a recording, where blocking indefinitely would hang the exit.

        **If that wait expires the listeners are left for the worker to
        release**, rather than deregistered without the lock. Tearing them
        down unserialised is the exact concurrent native access this whole
        change exists to prevent, so doing it anyway would trade a hang for
        the crash.

        The worker is the owner because it is the other contender for the
        lock: whatever was holding it finishes, the worker's next slice sees
        `_stopping` and exits, and its own exit path releases the listeners
        (see `_run`). An earlier version of this said "a later `stop()` can
        still release them", which was no owner at all --
        `Recorder._close_context` drops its reference to the log the moment
        `stop()` returns, so no later `stop()` exists to make, and repeated
        recordings in one process would accumulate registrations. Found by
        CodeRabbit.

        What is left behind is **not** inert, which an earlier version of
        this docstring claimed: a reader's own synchronous libatspi call
        pumps the default context incidentally -- the fact this whole class
        is built around -- so a retained listener can still be delivered with
        no pump running at all. `_on_event` therefore checks `_stopping`
        itself, which is what actually keeps the promise in this method's
        first line.
        """
        self._stopping.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        # The generation current at the moment of the stop, which is the one
        # this call is about; the worker owns its own if they ever differ.
        mine = self._listeners
        if self._release_listeners(mine):
            return
        worker = self._thread
        if worker is not None and worker.is_alive():
            # The worker is still on its way to its own exit path and will
            # release them there, waiting out the reader for as long as it
            # takes. Nothing to arrange.
            return
        # No worker left to owe it: either none was ever started, or it exited
        # at the failure limit without `_stopping` set, so its own exit path
        # skipped the release. `Recorder._close_context` drops this log as
        # soon as this returns, so this is the last moment anything can hold
        # the job -- hence a thread whose only purpose is to wait the reader
        # out and deregister. Reported on PR #84.
        threading.Thread(
            target=self._release_listeners,
            args=(mine,),
            kwargs={"timeout": None},
            daemon=True,
        ).start()

    def _release_listeners(
        self,
        listeners: list[Any] | None = None,
        timeout: float | None = -1.0,
    ) -> bool:
        """Deregister every listener, under the dispatch lock. False if it waited out.

        Called from two places and idempotent between them, because either can
        be the one that gets there: `stop()` after its join, and the worker's
        own exit path. Clearing `_listeners` is what makes the second call a
        no-op.

        The lock is required rather than best-effort -- deregistering while a
        slice dispatches is the concurrent native access this module exists to
        prevent -- so a wait that expires leaves the listeners alone and says
        so in its return value.

        **The two callers want different waits, which is what `timeout` is
        for.** `stop()` is a public call on somebody's shutdown path and must
        stay bounded. The worker is a daemon thread nothing is waiting on by
        then, so it passes `None` and waits as long as the reader needs: one
        of the two has to be willing to, or a recording whose reader held the
        lock through both bounded attempts would leave its listeners
        registered with no owner left to retire them.
        """
        mine = self._listeners if listeners is None else listeners
        if not mine:
            # Already released, by whichever of the two owners got there
            # first. Emptying the list is what makes the second call a no-op,
            # and checking it before the lock keeps that cheap.
            return True
        # `-1.0` means "the bounded default", read from the module constant at
        # call time rather than bound into the signature, so the bound is the
        # one the constant currently states. `None` means "wait as long as it
        # takes", which only the owner that nothing is waiting on passes.
        wait = _STOP_LOCK_TIMEOUT if timeout == -1.0 else timeout
        if not self._dispatch.acquire(timeout=-1 if wait is None else wait):
            return False
        try:
            for listener, event_type in mine:
                with contextlib.suppress(Exception):
                    listener.deregister(event_type)
            mine.clear()
        finally:
            self._dispatch.release()
        return True

    def nearest(
        self,
        after: float,
        within: float,
        toplevel: str | frozenset[str],
        before: float | None = None,
        pid: int | None = None,
    ) -> AtspiEffect | None:
        """The earliest effect in [after, after+within] from window `toplevel`.

        Inclusive at both ends: an effect stamped in the press's own instant
        is still its effect. Earliest rather than latest: the first thing to
        react to a press is what the press did; later effects are its
        consequences. `toplevel` ties it to the clicked window by the window's
        own title, since the window backend may publish no pid to match on --
        or by any of several, for a window that has renamed itself.

        `pid` is the fallback where the title key cannot work, measured live
        in two shapes on Wayland GNOME. A popup surface: a Qt menu hit-tests
        to a WindowRef with an empty title and no geometry, so there is no
        title to ask with -- while the clicked menu item sat in the log,
        correctly named and ancestored, 8ms after the press. And a retitle:
        the very click being named changed the window's title (a menu action
        did here; a Save clearing the dirty marker is the everyday case), so
        the recorded title matched no effect's *live* ancestry ever again.
        So: `toplevel`, when given, is asked first and wins outright; only a
        title that matches nothing falls back to the effect's own pid -- and
        then only for MENU-role effects. The narrowing is what keeps the
        guard this log's window scoping exists for: the same application's
        *other* window can fire an unrelated focus or selection inside this
        press's short span, and a blanket pid rescue would hand its name to
        this click -- but a menu effect cannot plausibly be the other
        window's, because a menu is open exactly where the user is clicking,
        and menu clicks are the ones that retitle. The rescue is also
        strictly pid-verified -- a lagging pump stamps effects at delivery,
        so another application's backlog can land inside this press's
        window, and only the pid tells the two apart; where the window
        backend publishes none, the resolver recovers one from the
        accessible tree before asking here. The empty-`toplevel` branch
        (the popup surface) keeps the unrestricted-role pid match: there
        was never a title to honor, and the click provably landed inside
        the popup. Pid matching cannot cross applications at all (titles
        can) and costs no ancestry walk. No pid and no matching title means
        no match.

        `before` is an *exclusive* upper bound on top of the window -- the
        user's next input, for a caller that knows it. Exclusive because an
        effect stamped exactly at the next press is that press's reaction by
        the rule the whole attribution runs on, and the live gate
        (`effect_attribution_stands`) applies it strictly; expressed as a
        narrower `within`, the inclusive end above would have admitted that
        one effect and handed back the name the gate had just removed.
        """
        with self._lock:
            window_slice = [
                e
                for e in self._effects
                if after <= e.at <= after + within and (before is None or e.at < before)
            ]
        # Identity is resolved HERE, outside the ring's lock and only for
        # the effects the time filter admitted -- see
        # `AtspiEffect.identified` for the measurement. The name/role
        # predicates then run over real values.
        for effect in window_slice:
            self._identify(effect)
            self._note_menu_state(effect)
        candidates = [e for e in window_slice if e.name and e.role not in _WINDOW_ROLES]
        # The window ancestry is resolved HERE rather than in the listener,
        # and outside the lock. See `AtspiEffect.source` for the measurement:
        # walking it per delivered event cost ~8.3s of a 9.5s slowdown on a
        # concurrent AT-SPI query, for events that are almost all discarded.
        # The cheap predicates above have already thrown most of them out, so
        # only a handful of walks happen -- and never while holding the lock
        # the listener needs to append. The pid path walks nothing at all.
        if toplevel:
            wanted = {toplevel} if isinstance(toplevel, str) else toplevel
            titled = [e for e in candidates if self._toplevel_of(e).strip() in wanted]
            if not titled and pid is not None:
                # The menu rescue, and only PID-VERIFIED: an unverified one
                # would let a lagging pump hand application B's delayed
                # menu effect to a click in application A -- delivery
                # stamps the effect, so a backlog from B lands inside A's
                # press window. Where the window backend publishes no pid
                # (KWin, COSMIC), the resolver recovers one from the
                # accessible tree before asking here, see
                # `_effect_element_in`; with no pid at all the rescue
                # stays off and the click keeps its coordinate.
                titled = [
                    e
                    for e in candidates
                    if e.role in _MENU_EFFECT_ROLES and e.pid == pid
                ]
            candidates = titled
        elif pid is not None:
            candidates = [e for e in candidates if e.pid == pid]
        else:
            return None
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

    def menu_open_before(self, at: float, pid: int | None) -> bool:
        """Whether `pid` already had a menu up when the press at `at` landed.

        The question the final pass's menu override turns on: a press made
        while a menu is open chose from it -- the hit test names whatever
        sits *under* the popup, and the menu effect is the causal truth --
        while a press whose menu effects only begin after it is that menu's
        OPENER, and renaming it to the menu it opened puts the menu's
        locator into the script before the click that makes the menu exist.

        Answered from this application's most recent effect before `at`,
        newest first: an open menu grabs its application's input, so a menu
        that was up has the menu's own gained effect -- or the hover
        selections inside it -- as the last thing this pid logged, and an
        application whose last pre-press effect is an ordinary widget's had
        no menu up. Strictly before, since effects at the press's own
        instant are its reactions. Pid-verified for `nearest`'s reason: the
        ring holds every application's effects, and only the pid tells a
        backlogged neighbour's apart. No pid means no evidence, and the
        caller keeps the hit test's answer -- failing toward the name the
        press demonstrably landed on. A source reaped before it could be
        identified answers for no pid and is skipped the same way.

        A ring that holds nothing of this pid's before `at` is not evidence
        either way -- the ring is a memory bound, and a menu left open while
        other applications logged `maxlen` effects has had its opening
        effect EVICTED. `_menu_seen` is the record that survives that: every
        identified effect updates it, so the opener click's own attribution
        (which identified the menu's gained effect inside its span) has
        already written the answer this scan can no longer reach.
        """
        if pid is None:
            return False
        with self._lock:
            earlier = [e for e in self._effects if e.at < at]
        # Identity resolved outside the ring's lock, exactly as `nearest`
        # does, and lazily: the scan usually ends on the previous action's
        # effects, which its own attribution already identified.
        for effect in reversed(earlier):
            self._identify(effect)
            self._note_menu_state(effect)
            if effect.pid != pid:
                continue
            return effect.role in _MENU_EFFECT_ROLES
        trail = self._menu_seen.get(pid, [])
        # The newest entry STRICTLY before `at`: entries at the press's own
        # instant are its reactions. (at, False) sorts at-or-below every
        # same-stamp entry, so bisecting on it excludes them all.
        pos = bisect.bisect_left(trail, (at, False))
        return trail[pos - 1][1] if pos else False

    _MENU_TRAIL = 64
    """Per-pid cap on `_menu_seen` entries, oldest evicted. Far more than a
    press's gate ever looks back across: the entries newer than a queried
    press are only that press's own just-identified reactions, and the
    answer is the newest entry before it."""

    def _note_menu_state(self, effect: AtspiEffect) -> None:
        """Record one identified effect into `_menu_seen`, in stamp order.

        Idempotent per effect -- the ring scans re-walk and re-note the same
        effects every query, and the exact (stamp, state) pair is already on
        record the second time. Unidentified or pid-less effects say
        nothing.
        """
        if not effect.identified or effect.pid is None:
            return
        trail = self._menu_seen.setdefault(effect.pid, [])
        entry = (effect.at, effect.role in _MENU_EFFECT_ROLES)
        pos = bisect.bisect_left(trail, entry)
        if pos < len(trail) and trail[pos] == entry:
            return
        trail.insert(pos, entry)
        if len(trail) > self._MENU_TRAIL:
            del trail[0]

    # -- listener thread ----------------------------------------------------
    def _run(self, listeners: list[Any] | None = None) -> None:
        """Pump the default context in slices until `stop`.

        One non-blocking iteration per slice, under `_dispatch`, then back to
        `_stopping`. Three properties matter, in the order they were paid for:

        - **The context is released between slices**, so a synchronous
          libatspi call on the consuming thread can acquire it. A `MainLoop`
          here held it for the whole recording and that call waited seconds
          for it (15.1s on COSMIC) -- see the module docstring's table.
        - **Nothing dispatches libatspi concurrently**, because the reader
          takes the same lock. Interleaving alone was not enough: GNOME died
          with `free(): invalid next size` and a `dbus_message_unref`
          refcount assertion, which is two threads inside the same D-Bus
          connection, not two threads taking turns.
        - **`may_block=False`**, because a blocking iteration would sit in
          `poll()` holding both the lock and the context, which is the
          original bug with extra steps. The wait that keeps this from
          spinning is `_stopping.wait` below, which holds neither.

        Checked before the first slice as well as between them: the thread
        may not have been scheduled when `stop()` returned.
        """
        if self._context is None:
            # `start()` always sets one, so this is a caller that drove the
            # worker directly. Returning is the only honest answer -- there
            # is nothing to pump -- and the alternative is what it replaced:
            # an AttributeError per slice, swallowed below, forever.
            return
        try:
            self._pump(self._listeners if listeners is None else listeners)
        finally:
            # The worker owns the cleanup `stop()` could not do. Where
            # `stop()`'s own wait for the lock expired, it returned with the
            # listeners still registered and nothing else will ever be asked
            # to release them -- `Recorder._close_context` drops the log as
            # soon as `stop()` returns. The contender for that lock was
            # whatever this thread was behind, so by the time this thread is
            # leaving, that holder is done and the lock is free.
            #
            # Only on a stop: the failure-limit exit leaves a log that was
            # never stopped, whose listeners are still its caller's to
            # release. Idempotent with `stop()`'s call either way.
            # Superseded counts as finished, not only stopped. The flag is
            # mutable and `start()` clears it, so a restart landing while this
            # thread was on its way here used to make it read "not stopping"
            # and skip the cleanup altogether -- leaving its listeners
            # registered with nobody left to retire them, and live again under
            # the new generation's cleared flag. Identity cannot be cleared:
            # a later `start()` puts its own list on the instance, so
            # `self._listeners is not mine` is a fact about which generation
            # is current. Raised as an architecture finding on PR #84.
            mine = self._listeners if listeners is None else listeners
            if self._stopping.is_set() or self._listeners is not mine:
                # Unbounded on purpose, unlike `stop()`'s own attempt. The
                # worker can leave `_pump` through the loop's own stop check
                # without ever having contended for `_dispatch`, so arriving
                # here proves nothing about whether a reader still holds it --
                # an earlier version assumed it did and left the listeners
                # registered whenever both bounded attempts expired, with
                # nothing holding the job afterwards (`Recorder` drops the log
                # the moment `stop()` returns). Reported by CodeRabbit on
                # PR #84.
                #
                # This thread is a daemon with nothing waiting on it by now --
                # `stop()`'s join has already returned or timed out -- so it
                # is the one place that can afford to wait for the reader to
                # finish, which is what makes it an owner rather than a second
                # guess.
                self._release_listeners(mine, timeout=None)

    def _pump(self, mine: list[Any]) -> None:
        """The slice loop itself; see `_run` for what it is and is not allowed.

        `mine` is this worker's own generation token -- the listener list
        `start()` registered it with. The flag alone cannot end a
        superseded worker, because it is mutable and a later `start()`
        clears it; the identity check cannot be cleared (`start()` puts a
        *new* list on the instance), so `self._listeners is not mine` ends
        this worker however the flag has moved -- the same fact `_run`'s
        exit path already turns on.
        """
        failures = 0
        while not (self._stopping.is_set() or self._listeners is not mine):
            try:
                with self._dispatch:
                    # Re-checked *after* acquiring, because the wait for the
                    # lock is unbounded: a slice that blocked here while a
                    # resolve held the lock would otherwise come out of that
                    # wait and dispatch once more, after `stop()` had already
                    # returned -- or, superseded and with the flag cleared by
                    # a restart, come out of it and pump forever under the
                    # new generation.
                    if self._stopping.is_set() or self._listeners is not mine:
                        return
                    self._context.iteration(False)
            except Exception:  # noqa: BLE001 - see below
                # A pump that dies on one bad dispatch takes every later
                # effect with it and says nothing, so the recording would
                # stop naming clicks halfway through with nothing to explain
                # it -- and a reaped accessible mid-dispatch is ordinary. So
                # a failure is retried on the next slice.
                #
                # Bounded, because the other kind of failure does not
                # recover: a context that cannot be iterated at all would
                # otherwise be retried a hundred times a second for the life
                # of the recording. A second of them is far longer than any
                # transient needs and costs nothing to allow.
                #
                # Giving up raises no note, and that is a deliberate limit
                # rather than an oversight: this class has no channel to the
                # recording's notes, and the outcome is already visible where
                # it matters. Effects simply stop arriving, so clicks fall
                # back to coordinates -- which the generated script shows
                # directly and the targeting summary counts ("0% named an
                # element"). A reader who cares has the answer; what they do
                # not get is the *reason*, and a recording is worth more than
                # a thread spinning to preserve one.
                failures += 1
                if failures > _PUMP_FAILURE_LIMIT:
                    return
            else:
                failures = 0
            self._stopping.wait(_PUMP_INTERVAL)

    def _on_event(self, event: Any) -> None:
        # `stop()` promises to stop appending, and nothing used to enforce it.
        # A listener outlives this object's pump in two ways: `stop()` can
        # return with listeners still registered when it cannot get the
        # dispatch lock, and -- the case that does not need that at all -- a
        # *reader's* synchronous libatspi call pumps the default context
        # incidentally, which is the whole reason the loop had to move onto
        # that context in the first place. So a stopped log declines the
        # effect here rather than relying on nobody dispatching it. `start()`
        # clears the flag, so a restarted log appends again.
        if self._stopping.is_set():
            return
        widget = self._widget_of(event)
        if widget is None:
            return
        # Identity (name/role/pid) is NOT read here -- see
        # `AtspiEffect.identified`: three synchronous round trips per
        # delivered event, paid under the dispatch lock for events the time
        # filter almost always discards, were the remaining bulk of the
        # log's measured overhead. `nearest` reads them for the handful of
        # candidates a click actually consults.
        with self._lock:
            self._effects.append(
                AtspiEffect(
                    # time.monotonic, the pipeline's one clock -- press
                    # timestamps arrive rebased onto it, see AtspiEffect.at.
                    at=time.monotonic(),
                    name="",
                    role="",
                    pid=None,
                    toplevel="",
                    source=widget,
                    selectable=self._is_selection(getattr(event, "type", "")),
                    identified=False,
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
            if "state-changed:" in etype:
                # Gained only, for every state. `selected` always filtered
                # detail1, but `focused` and `pressed` fell through to the
                # bare return below, so a state LOST was logged as an effect
                # -- and a loss is never the reaction that names a press.
                # Measured live on GNOME/Qt: choosing from a menu defocuses
                # the menu's opener in the press's own instant, and that
                # defocus (detail1=0, source 'Actions') outran the chosen
                # item's own focus in the earliest-wins pick, so the click
                # was named as its menu's opener and the replay re-opened
                # the menu instead of choosing from it. The default is 1:
                # only an explicit loss is a loss, and an event shape with
                # no detail at all keeps the behavior it always had.
                return src if getattr(event, "detail1", 1) != 0 else None
        except Exception:  # noqa: BLE001 - a selection iface that will not answer
            return None
        return src  # focus: -- gain-only by definition, it carries no detail

    def _identify(self, effect: AtspiEffect) -> None:
        """Fill `name`/`role`/`pid` from the source, once -- see `identified`.

        The same deferral and the same memoisation as `_toplevel_of`:
        assignment through `object.__setattr__` on the frozen dataclass,
        safe because the effects live in a deque and nothing keys on the
        fields being written. A source that no longer answers -- reaped
        between the event and the click that asks -- is remembered as
        identified with an empty name, which the caller's own `e.name`
        filter discards; retrying it next pass would fail the same way.
        """
        if effect.identified or effect.source is None:
            return
        try:
            name = effect.source.get_name() or ""
            role = _role_of(effect.source)
            pid = effect.source.get_process_id()
        except Exception:  # noqa: BLE001 - a reaped accessible names nothing
            # All three reset together: a partial read (a name without its
            # role) would otherwise slip past the window-role filter, where
            # the eager version dropped the whole event.
            name, role, pid = "", "", None
        object.__setattr__(effect, "name", name)
        object.__setattr__(effect, "role", role)
        object.__setattr__(effect, "pid", pid)
        object.__setattr__(effect, "identified", True)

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
