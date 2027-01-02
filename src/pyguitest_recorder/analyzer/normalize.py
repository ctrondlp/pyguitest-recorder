"""Turn raw input into canonical events.

This is where "record intent, not input" is actually implemented. A press and
a release are not two events, they are a click; forty motion events between
two clicks are not forty events, they are nothing at all; and a run of
printable keystrokes is one string, not a list of keys.

The normalizer is a streaming state machine rather than a batch pass, because
the recorder UI shows events as they happen and cannot wait for the recording
to end. `feed` returns the events that became final as a result of that input,
which is usually none: a press is not yet a click, and typed characters are
held until something forces them out.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

from ..backends.base import CANONICAL_KEYS, RawEvent
from ..model import (
    Assertion,
    Click,
    Comment,
    Drag,
    ElementRef,
    Event,
    HotKey,
    KeyStroke,
    MouseMove,
    Origin,
    Pause,
    Scroll,
    Target,
    TextInput,
)
from ..windows.resolver import (
    ContextResolver,
    NullResolver,
    Observation,
    _FocusUnreadable,
)

__all__ = [
    "NormalizerOptions",
    "Normalizer",
    "MODIFIERS",
    "check_for",
    "chord_matches",
    "parse_chord",
    "canonical_key",
]

MODIFIERS = {
    "Control_L": "ctrl",
    "Control_R": "ctrl",
    "Alt_L": "alt",
    "Alt_R": "alt",
    "Shift_L": "shift",
    "Shift_R": "shift",
    "Super_L": "meta",
    "Super_R": "meta",
    "Meta_L": "meta",
    "Meta_R": "meta",
    "ISO_Level3_Shift": "altgr",
}
"""X keysym names for modifiers, mapped to send_keys' modifier vocabulary."""


def modifier_of(raw: RawEvent) -> str | None:
    """Which modifier this key is, or None for any other key.

    By its unshifted name where it has one: Alt pressed with Shift already
    down is `Meta_L` on a PC keymap, and Shift+Alt+F is not Shift+Win+F.
    """
    base = MODIFIERS.get(getattr(raw, "base_keysym", "") or "")
    return base or MODIFIERS.get(getattr(raw, "keysym", "") or "")


class HeldModifiers:
    """The modifiers that are down, tracked by physical key.

    Tracked by name alone this went wrong two ways. A modifier whose release
    resolves to another name than its press was never let go, so every key for
    the rest of the recording became a chord. And letting go of one of two
    keys that are the same modifier -- both Shifts, both Ctrls -- read as
    letting go of both.
    """

    def __init__(self) -> None:
        """Nothing is down yet."""
        self._down: dict[int | str, str] = {}

    @property
    def names(self) -> set[str]:
        """The modifiers down now, in send_keys' vocabulary."""
        return set(self._down.values())

    def press(self, raw: RawEvent) -> str | None:
        """Note a key going down. Returns its modifier, None for another key."""
        modifier = modifier_of(raw)
        if modifier is not None:
            self._down[getattr(raw, "keycode", 0) or modifier] = modifier
        return modifier

    def release(self, raw: RawEvent) -> str | None:
        """Note a key coming up. Returns its modifier, None for another key."""
        held = self._down.pop(getattr(raw, "keycode", 0), None)
        if held is not None:
            return held
        modifier = modifier_of(raw)
        if modifier is not None:
            self._down.pop(modifier, None)
        return modifier


# Modifiers that change which character a key produces rather than what the
# keystroke means. Text containing capitals is still text, not a hotkey.
_TEXT_SAFE = frozenset({"shift", "altgr"})

_DROP_DOWN_TOGGLES = ("F4", "alt+Down", "alt+Up")
"""Chords that open and close a combo box on Windows.

Chord specs, matched through `chord_matches` like `check_key` eight lines
below, rather than a hand-rolled keysym/modifier-set comparison: the module
already owns one definition of "this key with exactly these modifiers held",
and a second one quietly diverged from it on everything `chord_matches` also
handles -- base keysyms, and whatever its matching rules grow next."""


_MODIFIER_NAMES = {
    "control": "ctrl",
    "option": "alt",
    "super": "meta",
    "win": "meta",
    "cmd": "meta",
    "command": "meta",
}
"""Other names a configuration file may give a modifier."""

CHORD_MODIFIERS = frozenset(MODIFIERS.values())
"""The modifier names a chord may hold, once `_MODIFIER_NAMES` is applied."""


def canonical_key(name: str) -> str:
    """The one spelling this recorder uses for a key X11 gives two names."""
    return CANONICAL_KEYS.get(name, name)


def parse_chord(spec: str) -> tuple[frozenset[str], str]:
    """Split a key specification like `ctrl+F1` into its modifiers and key.

    The key keeps its case, because X keysym names are case-sensitive and
    `F1` is not `f1`; the modifiers do not, because `Ctrl` and `ctrl` plainly
    mean the same thing to anyone writing a configuration file.
    """
    parts = [part for part in spec.split("+") if part]
    if not parts:
        return (frozenset(), "")
    held = (part.lower() for part in parts[:-1])
    return (
        frozenset(_MODIFIER_NAMES.get(name, name) for name in held),
        canonical_key(parts[-1]),
    )


def chord_matches(spec: str, held: set[str], keysym: str, base: str = "") -> bool:
    """Whether this key, with exactly `held` down, is the chord `spec` names.

    Exactly, not merely including: `ctrl+F1` must not fire on `ctrl+shift+F1`,
    so the combinations around a bound key stay usable in the application
    being recorded. An empty spec matches nothing, which is how a key is
    turned off.

    **`base` is why one keystroke has two spellings to match against.** A
    shifted character resolves to a keysym no chord can name -- Ctrl+Shift+=
    produces `plus`, which `uinput`, `win32`, `macquartz` and the portal
    transport all refuse -- so `RawEvent.base_keysym` carries the spelling
    underneath it and the *generated* chord uses that one. A spec therefore
    has to be matched against both, or recognition and generation disagree
    about the same keystroke: `--check-key ctrl+shift+equal` was configured
    in the spelling the generator emits and compared against the one the
    server produced, so it never fired, while the same press generated
    `^(+({equal}))` perfectly well. Same class as the pyguitest defect where
    a window's focus lookup and its listing used two identities.
    """
    modifiers, key = parse_chord(spec)
    if not key or held != modifiers:
        return False
    return key in (canonical_key(spelling) for spelling in (keysym, base) if spelling)


# AT-SPI roles that receive typed text. Used to decide which element a run of
# typing belongs to.
_TEXT_ROLES = frozenset({"entry", "text", "password text"})

# Roles whose text is a reading rather than an input. Checked against a
# non-empty value only: a toolkit that publishes no text for these reports the
# empty string rather than nothing, and "this label is empty" is a check that
# passes against an application that has stopped drawing altogether.
_READING_ROLES = frozenset(
    {"label", "static", "heading", "table cell", "list item", "tree item"}
)

# Roles whose checked state is the thing worth asserting about them.
_CHECKABLE_ROLES = frozenset(
    {"check box", "radio button", "toggle button", "check menu item", "radio menu item"}
)


@dataclass
class NormalizerOptions:
    """Thresholds that decide how raw input is grouped."""

    motion_threshold: int = 8
    """Pixels of motion below which a press/release pair is a click, not a drag."""

    click_interval: float = 0.5
    """Seconds within which a press and release still count as one click."""

    double_click_interval: float = 0.4
    """Seconds within which consecutive clicks merge into one multi-click."""

    text_idle: float = 1.5
    """Seconds of keyboard silence that end a run of typed text."""

    focus_max_lag: float = 0.25
    """How far behind live input a typed run may start and still trust focus.

    Keyboard focus is read when a run is *consumed*, not when it was typed, and
    the read itself walks the accessible tree -- about 400ms on a busy desktop.
    Behind a backlog the answer is where focus is now, which after a Tab is the
    next field: measured live, an email typed into one field was attributed to
    the password field below it, and the password after it to a third. The
    harm is not the wrong name. A stale answer that names an earlier, ordinary
    field while the user is typing a password writes the password into the
    script in clear. So past this lag the run claims no field and is withheld as
    sensitive, with a note on the event saying why. Zero distrusts every run;
    a huge value restores the old behaviour."""

    focus_stale_lag: float = 3.0
    """How far behind a run may start before focus is distrusted whatever is queued.

    Behind `focus_max_lag` a run is still trusted when nothing that could have
    moved focus is waiting in capture's queue (see `Normalizer.pending`): the
    field focus is in now is then the field it was in when the keys were typed.
    That argument covers input, and only input -- an application that moves its
    own focus, or a window that opens, leaves no trace in the queue -- and the
    longer the recorder has been behind, the more of that has had time to
    happen. Past this lag the run fails closed regardless."""

    pause_threshold: float = 1.0
    """Seconds of inactivity that become an explicit Pause event."""

    record_motion: bool = False
    """Emit every pointer position, not only where the pointer rested.

    Off by default because a position costs a window lookup to consume -- see
    `_window_target`, the half a move is rendered from -- and renders a line of
    its own, which under `motion = "teleport"` is a wall of `gui.move_mouse`
    nobody wants to read. It is for the route itself -- a drag, a drawing, a
    gesture, all of which are *made* of their path -- rather than for what the
    pointer reveals: the rests are recorded as hovers either way, so
    `hover_threshold` below is what anything driven by hovering actually needs.

    A drag is where that promise was not kept: its travel used to be dropped
    outright, leaving an event with two ends and a straight line between them,
    which is a different gesture. See `_record_route`.
    """

    hover_threshold: float = 0.3
    """Seconds the pointer must rest somewhere for that to be a hover.

    A hover is an input, not an accident of moving: it opens submenus, shows
    tooltips, and starts the auto-scroll on a long menu. None of that is a
    click, so without this a recording of it replays as a pointer that
    teleports straight to a coordinate which is only valid *because* of the
    hover that never happened. Found live on MATE: the Applications menu's
    categories open their submenu on hover, so the recorded click on 'Text
    Editor' at (226, 368) landed on bare desktop -- the submenu containing
    it was never opened -- and the replay dismissed the menu instead.

    Above the incidental slowing-down that happens while aiming at a target,
    below a deliberate rest. Set to 0 to disable hover detection entirely.
    """

    sensitive: bool = False
    """Treat all typed text as sensitive, whatever the focused element is."""

    check_key: str = "ctrl+1"
    """Key that records a check on whatever the pointer is over.

    Swallowed like the stop key is, so an application that binds this exact
    combination cannot be recorded pressing it. That is the price of a key
    that works while another application is full screen, which is the only
    time one is needed -- and the reason the default carries a modifier and
    matches exactly, which keeps the neighbouring combinations usable. Empty
    disables checks entirely and the key records normally.

    A bare function key is riskier than it looks here: measured live, a
    laptop's F1 commonly sends a hardware media keysym (`XF86_AudioMute`)
    rather than the literal `F1` this matches against, so the check key
    silently never fires -- every press recorded as an ordinary keystroke
    instead, with nothing to say why. `ctrl+1` avoids that; keyboards do not
    remap plain digits.
    """


@dataclass
class _Pending:
    """A button held down, and where it went down."""

    button: int
    target: Target
    timestamp: float
    moved: bool = False
    last: tuple[int, int] = (0, 0)
    route: list[Target] = field(default_factory=list)
    """Where the pointer went while this button was down, when that is recorded.

    The gesture, not decoration: see `_record_route`.
    """
    keyed: float | None = None
    """The first later input action while this button was down, if any: a
    non-modifier key press, or another button going down.

    The click this press becomes is only queued for the effect pass at the
    release, after that action has already been handled, so it cannot bound
    the click the way `_close_pending_effects` bounds the ones already
    queued. It is remembered here instead and becomes the click's `until`
    when it is deferred: a selection the key -- or the other button -- caused
    is that action's, not this click's.

    Another button counts because buttons can overlap: pressed at 10.0 and
    10.2 and released in the other order, the second click was queued first
    and the first click, bounded by nothing, took the selection the second
    one had caused.
    """


@dataclass
class _Deferred:
    """A click waiting for the post-capture effect pass, and its bounds.

    `when` is the press's own monotonic stamp and `title` the window it landed
    in -- the two keys the effect log is matched on. `until` is the press of
    the *next* input action the recording holds, filled in when that action
    arrives and left None for the last click of a recording: an effect that
    fired after the user's next press is that press's reaction, not this
    one's, however near the two are in time -- see `attribute_pending_effects`.
    """

    click: Click
    when: float
    title: str
    until: float | None = None
    pid: int | None = None
    """The window's pid: the match key where `title` is empty.

    A popup surface (a Qt menu on Wayland GNOME) hit-tests to a WindowRef
    with no title, so the title key alone dropped its clicks from the effect
    pass entirely -- while the effect log held the clicked menu item, named
    and in time, 8ms after the press."""


@dataclass
class _Typed:
    """A run of printable characters not yet flushed."""

    text: str = ""
    target: Target | None = None
    timestamp: float = 0.0
    last: float = 0.0
    sensitive: bool = False
    note: str = ""
    prior_text: str | None = None
    """What the field held when the run opened -- see `TextInput.prior_text`."""


@dataclass
class _Rest:
    """A rest in progress: where it opened, and where the pointer stopped.

    Two positions, because they answer different questions. `where` is the
    sample that opened the still window and stays the anchor the
    `motion_threshold` tolerance is measured from, so a hand trembling over a
    menu row is still one rest rather than a new arrival on every jitter.
    `settled` is the last position still inside that window -- where the pointer
    actually came to a stop -- and it is the one the hover is emitted and
    resolved at. Reporting the rest at the point it *began* puts the pointer up
    to `motion_threshold` from where the interface saw it stop, which on a menu
    row is the width of a row.
    """

    where: tuple[int, int]
    settled: tuple[int, int]
    since: float
    screen: int


def _may_move_focus(raw: RawEvent) -> bool:
    """Whether this input could change which element has keyboard focus.

    Deliberately wide. A press can focus what it lands on; a key with no text
    (Tab, Return, Escape, arrows) or any key held with Ctrl, Alt or Super is a
    command, and commands open dialogs and move between fields. Only a modifier
    that makes text, and a key that is text, are known not to.
    """
    if raw.kind == "button_press":
        return True
    if raw.kind != "key_press":
        return False
    modifier = MODIFIERS.get(raw.keysym)
    if modifier is not None:
        return modifier not in _TEXT_SAFE
    return not raw.text


@dataclass
class Normalizer:
    """Group raw events into canonical ones."""

    options: NormalizerOptions = field(default_factory=NormalizerOptions)
    resolver: ContextResolver = field(default_factory=NullResolver)
    started: float = 0.0
    lag: Callable[[RawEvent], float] | None = None
    """How many seconds behind live input an event is being consumed.

    Supplied by the recorder, which alone knows the clock events were stamped
    with; a replayed or synthetic stream has none and is never "behind"."""
    pending: Callable[[], Sequence[RawEvent] | None] | None = None
    """What capture has delivered that this normalizer has not yet been fed.

    Supplied by the recorder where the backend can show its queue. It lets a run
    that started behind live input be trusted when nothing in that queue moves
    focus. None, or a source that answers None, means "cannot say", and a run
    that started behind is withheld as before."""

    _held: dict[int, _Pending] = field(default_factory=dict, init=False)
    _typed: _Typed = field(default_factory=_Typed, init=False)
    _modifiers: HeldModifiers = field(default_factory=HeldModifiers, init=False)
    _lone_modifier: RawEvent | None = field(default=None, init=False)
    """The modifier press that may yet be a lone tap -- see _on_key_release.

    Set when a modifier goes down with nothing else held, cleared by
    anything that *uses* it (a key, a click, a scroll, a second
    modifier). A press-release pair that survives to the release with
    this still set was a gesture of its own: tapping Super opens
    Start/Activities, tapping Alt focuses the menu bar. Consuming it
    as pure modifier state erased the gesture -- no event, no comment
    -- so the following click replayed against a desktop whose menu
    never opened, clicking whatever sat at that coordinate."""
    _click: Click | None = field(default=None, init=False)
    _click_at: float = field(default=0.0, init=False)
    _pending_effects: list[_Deferred] = field(default_factory=list, init=False)
    """Clicks in a known window whose span the next input action has yet to
    bound. Each carries the press's own `monotonic` stamp and its window title;
    the next action's press settles it (`_close_pending_effects` -> `_settle`),
    and the post-capture `attribute_pending_effects` pass settles whatever is
    left -- the trailing clicks of the recording. Only populated on a resolver
    with the pass; inert without an effect log."""
    _clicked: Target | None = field(default=None, init=False)
    _clicked_by: Click | None = field(default=None, init=False)
    """The click `_clicked` was taken from, so a settle that corrects that
    click's target can correct the fallback with it -- see `_rename`. None
    where the fallback came from a press the click does not hold the target
    of (the second press of a double click), which is a target no
    correction to that click applies to."""
    _maybe_merge_at: float | None = field(default=None, init=False)
    """A press that looked like the second half of a double click.

    Such a press bounds nothing *if* it merges, so the bound is held here
    instead of being applied or dropped: `_close_pending_effects` uses it
    where it is earlier than the action that did close the queue, and the
    merge itself discards it. See `_on_button_press`."""
    _last_input: float | None = field(default=None, init=False)
    _rest: _Rest | None = field(default=None, init=False)
    """The rest the pointer is sitting in, if it is sitting in one.
    Set only by real motion, so a pointer that simply has not moved since a
    click is not mistaken for someone hovering. See `_dwell`."""

    def feed(self, raw: RawEvent) -> list[Event]:
        """Consume one raw event, returning whatever became final.

        Usually nothing: a press is not yet a click, a click is not yet known
        to be single rather than double, and typed characters are held until
        something ends the run. Events come out in recorded order regardless,
        because each carries the timestamp it was captured at.
        """
        out: list[Event] = []
        gap = self._gap(raw)
        if gap is not None:
            # Both happened before this gap, so both come out before the Pause
            # does. A gap long enough to be a Pause is always longer than the
            # double-click window, so nothing that could still have merged is
            # being flushed early.
            out.extend(self._flush_click())
            out.extend(self._flush_text())
            out.append(gap)
        elif raw.kind not in ("button_press", "button_release", "motion"):
            out.extend(self._flush_click())
        if raw.kind in ("button_press", "scroll"):
            # A hover ends where the next pointer action begins, and has to
            # be emitted before it. Keyboard events deliberately do not end
            # one: the pointer is wherever it was left while typing, which
            # is not someone hovering anything.
            out.extend(self._flush_dwell(raw))
        handler = getattr(self, f"_on_{raw.kind}")
        out.extend(handler(raw))
        self._last_input = raw.timestamp
        return out

    def flush(self) -> list[Event]:
        """Emit anything still buffered. Call once when recording stops.

        Includes a hover still in progress when the recording ended: without
        this, a rest with no later event to flush it was dropped outright
        rather than merely reported a little short. `_last_input` -- the
        last raw event actually seen; stop-key presses never reach `feed`,
        so they cannot advance it -- stands in for "now". A rest with
        nothing at all after it reports as zero-length and is correctly
        dropped by `_dwell`'s own threshold check, rather than this
        inventing a duration nothing observed.
        """
        out = self._flush_click()
        if self._rest is not None:
            rest, self._rest = self._rest, None
            until = rest.since if self._last_input is None else self._last_input
            out.extend(self._dwell(rest.settled, rest.since, until, rest.screen))
        out.extend(self._flush_text())
        return out

    def _flush_click(self) -> list[Event]:
        """Emit the buffered click, now that nothing can merge into it."""
        if self._click is None:
            return []
        click, self._click = self._click, None
        return [click]

    # -- pointer -------------------------------------------------------------

    def _on_motion(self, raw: RawEvent) -> list[Event]:
        """Track motion; emit it only when it is meaningful on its own.

        Two ways it can be meaningful. `record_motion` emits every position, for
        a recording that wants the whole path -- and it tracks the rests as
        well, so that somewhere the pointer *rested* is still emitted as the
        hover it was: a recorded path replays a pointer passing *through* the
        points it visited, and a submenu that opened because the pointer stayed
        is not opened by that. Otherwise the pointer is still followed --
        cheaply, position and time only, no resolver -- and only the rests are
        emitted. See `hover_threshold`.

        Both cases resolve a rest fully and a position for its window only:
        naming what was hovered is the entire point of a hover, while the
        element under a move is never read at all -- see `_window_target`.
        """
        for pending in self._held.values():
            if _distance(pending.last, (raw.x, raw.y)) >= self.options.motion_threshold:
                pending.moved = True
            pending.last = (raw.x, raw.y)
        if self._held:
            # Motion under a held button is a drag being dragged, not a rest.
            self._rest = None
            self._record_route(raw)
            return []
        out = self._close_rest(raw)
        if self.options.record_motion:
            out.append(
                MouseMove(timestamp=self._at(raw), target=self._window_target(raw))
            )
        return out

    def _record_route(self, raw: RawEvent) -> None:
        """Keep where a dragged pointer went, which is the gesture itself.

        A drag is press, travel, release -- and the travel used to be thrown
        away, with the event keeping only where it began and where it ended: a
        straight line between them is a *different* gesture from the one made.
        A real recording showed it as a 1.97s hole in the motion stream, which
        is what a drag leaves behind when nothing records its path.

        Only when motion is being recorded in its own right, which is the
        setting whose own description names this case ("the route itself -- a
        drag, a drawing, a gesture"). Each position is resolved for its window
        only: a drag is rendered from coordinates and one origin, and the
        element under the pointer is not what it is drawn from -- see
        `_window_target`.
        """
        if not self.options.record_motion:
            return
        for pending in self._held.values():
            pending.route.append(self._window_target(raw))

    def _close_rest(self, raw: RawEvent) -> list[Event]:
        """End the rest in progress, emitting it if it turned out to be a hover.

        Run on every motion event, whichever way motion is recorded: a rest is
        only known to have been one once the pointer leaves the place it rested
        at, and the event that leaves it is the first event of the next one.
        Emitted ahead of the move that leaves it, because that is the order the
        two happened in.
        """
        here = (raw.x, raw.y)
        if self._rest is None:
            self._rest = _Rest(here, here, raw.timestamp, raw.screen)
            return []
        rest = self._rest
        if _distance(rest.where, here) < self.options.motion_threshold:
            # Still resting. The window stays anchored where it opened and the
            # arrival time deliberately stays the earliest one, so a hand that
            # trembles over a menu entry still reads as one rest rather than
            # restarting the clock on every jitter. Where the pointer *stopped*
            # moves with the pointer, though: that is the position the rest is
            # reported at, and it is where a replay has to park it.
            rest.settled = here
            return []
        self._rest = _Rest(here, here, raw.timestamp, raw.screen)
        return self._dwell(rest.settled, rest.since, raw.timestamp, rest.screen)

    def _flush_dwell(self, raw: RawEvent) -> list[Event]:
        """Emit the hover the pointer was in the middle of, if it was one."""
        if self._rest is None:
            return []
        rest, self._rest = self._rest, None
        if _distance(rest.settled, (raw.x, raw.y)) < self.options.motion_threshold:
            # The action is happening where the pointer already was: whatever
            # renders it will move there itself, so a move saying the same
            # thing would only be noise. Compared against where the pointer
            # came to rest, not where the rest opened -- a click on the point
            # the pointer settled on needs no move, and one on the point the
            # rest happened to open at is a different place.
            return []
        return self._dwell(rest.settled, rest.since, raw.timestamp, rest.screen)

    def _dwell(
        self, settled: tuple[int, int], since: float, until: float, screen: int
    ) -> list[Event]:
        """A MouseMove for a point the pointer rested at long enough to mean it.

        `settled` is where the pointer came to a stop rather than where the rest
        began -- see `_Rest` -- and the element is resolved there, because that
        is the point a replay has to put the pointer on for the interface to see
        what this recording saw. `since` is when the rest began, which is what
        the dwell is measured from, drift included.

        The only place hover detection pays the resolver, and it pays it once
        per hover rather than once per motion event -- which is the whole
        reason the pointer can be followed at all without `record_motion`'s
        cost.
        """
        rested = until - since
        if not self.options.hover_threshold or rested < self.options.hover_threshold:
            return []
        # A rest is asked the same question as a press, with one difference a
        # resolver may care about: it is not the act that chose anything. See
        # `DesktopResolver.resolve_hover`; a resolver with no such
        # distinction answers it the same as `resolve` -- the method is on
        # the protocol, not feature-sniffed, for the protocol's own reason.
        hover = MouseMove(
            timestamp=max(0.0, since - self.started),
            target=self.resolver.resolve_hover(settled[0], settled[1], screen),
            dwell=round(rested, 2),
        )
        # A buffered click always predates this hover: a button press flushes
        # any dwell in progress before it is ever buffered (see feed), so a
        # click still waiting out its double-click window can only be from
        # before the pointer settled here. It comes out ahead of the hover
        # unconditionally -- events carry their own timestamps, but a
        # recording is a list, and emitting the hover first would put the
        # click in the wrong place in it.
        click = self._flush_click()
        # Buffered text is not the same guarantee: feed() deliberately lets a
        # hover sit undisturbed through typing, so a run of text can have
        # started before this hover began (comes out ahead of it, like a
        # click) or during it, after the pointer had already settled (comes
        # out after, since that is when it actually happened). Order by the
        # run's own start time rather than assuming.
        text = self._flush_text()
        if text and text[0].timestamp < hover.timestamp:
            return [*click, *text, hover]
        return [*click, hover, *text]

    def _on_button_press(self, raw: RawEvent) -> list[Event]:
        """Remember the press; a click is only known at release."""
        # A click consumes a forming modifier tap: Super+click is a chord.
        self._lone_modifier = None
        out: list[Event] = self._flush_text()
        target = self._target(raw)
        # A button going down bounds what came before it, the way a key
        # press does: whatever it selects is its own doing, not the earlier
        # action's. Both halves of "before" need saying, because a click
        # lives in two places:
        #
        # - a button still *held* is not queued yet (its click is only
        #   known at its release, which with overlapping buttons can come
        #   after this press), so the bound is remembered on the press and
        #   applied when it is queued;
        # - a click already *queued* is bounded here and now. Left to the
        #   next key or the next release, a press between the two was
        #   skipped: click, press another button, then a key while it is
        #   still down, and the first click's span ran past the second
        #   button's press -- so a row that second button selected could be
        #   handed to the first click.
        #
        # Except for the second press of a double click, which merges into
        # the first and bounds nothing: its effect is the merged click's
        # own. Whether this press is that one is only *predicted* here,
        # from the three things `_mergeable` reads -- button, interval and
        # distance -- and the prediction can be wrong: a press that looks
        # mergeable but is held past the double-click window, or whose
        # click is flushed by an intervening action, never merges after
        # all. So the prediction does not throw the bound away, it holds
        # it: the stamp is kept as provisional and applied by whichever
        # settle comes first, and discarded only when the merge actually
        # happens. Without that, a press at 1.10 that looked mergeable and
        # a key at 1.25 that ruled it out left the first click bounded at
        # 1.25 -- and a row the second press selected at 1.15 came out as
        # the first click's `.select()`.
        for pending in self._held.values():
            if pending.keyed is None:
                pending.keyed = raw.timestamp
        if self._mergeable(raw, target):
            self._maybe_merge_at = raw.timestamp
        else:
            self._close_pending_effects(raw.timestamp)
        self._held[raw.button] = _Pending(
            button=raw.button,
            target=target,
            timestamp=raw.timestamp,
            last=(raw.x, raw.y),
        )
        return out

    def _on_button_release(self, raw: RawEvent) -> list[Event]:
        """Resolve a held button into a click, a drag, or nothing."""
        pending = self._held.pop(raw.button, None)
        if pending is None:
            return []
        held = raw.timestamp - pending.timestamp
        travelled = _distance((pending.target.x, pending.target.y), (raw.x, raw.y))
        if travelled >= self.options.motion_threshold:
            self._close_pending_effects(pending.timestamp)
            return [
                *self._flush_click(),
                Drag(
                    timestamp=self._at(raw),
                    start=pending.target,
                    end=self._target(raw),
                    button=raw.button,
                    route=tuple(pending.route),
                ),
            ]
        # Where the button went down and came up is what decides this, not
        # whether the pointer moved in between. A press and release at one
        # point is a click however far the pointer wandered first: a drag
        # whose ends are the same point cannot be replayed as a drag at all,
        # and `gui.drag((x, y), (x, y))` -- which a real recording produced --
        # moves nothing while looking like it does.
        return self._buffer_click(raw, pending, self._hold_note(held, pending))

    def _hold_note(self, held: float, pending: _Pending) -> str:
        """What to say about a click that was not a plain press and release."""
        if pending.moved:
            return "the pointer left and came back before the button was released"
        # A long hold that never moved is still a click; the hold is kept as
        # a note rather than silently discarded.
        return f"held for {held:.1f}s" if held > self.options.click_interval else ""

    def _buffer_click(self, raw: RawEvent, pending: _Pending, note: str) -> list[Event]:
        """Buffer a click, merging it into the previous one where that applies.

        Nothing is emitted for the first click of a pair: whether it was a
        single or a double is not known until the double-click window closes,
        so the click waits there and is flushed by whatever comes next.
        """
        target = pending.target
        if self._mergeable(raw, target):
            assert self._click is not None
            self._click.count += 1
            self._click_at = raw.timestamp
            # The merge happened, so the press really did bound nothing.
            self._maybe_merge_at = None
            # The fallback is this press's own target, and the merged click
            # still holds the first press's -- so a correction to that
            # click must not be written over it. `_clicked_by` is left
            # unset for exactly that reason; the first press's own
            # correction is the one `_rename` is for.
            self._clicked = target
            self._clicked_by = None
            return []
        # A new click, not the second press of a double: that one merges above
        # and bounds nothing, since its effect is the merged click's own.
        #
        # The typing fallback is handed to this click *after* the settle
        # below, not before: settling the previous click can correct its
        # target, and `_rename` writes that correction into the fallback
        # while the fallback is still the previous click's. Claimed up
        # front, this click's own target was overwritten by its
        # predecessor's correction and a run of typing that followed went
        # to the pointer instead of the field just clicked.
        self._close_pending_effects(pending.timestamp)
        out = self._flush_click()
        self._click = Click(
            timestamp=self._at(raw),
            target=target,
            button=raw.button,
            note=note,
        )
        self._click_at = raw.timestamp
        # Together, and before the deferral: a click whose bound is already
        # known is settled inside `_defer_effect`, and that settle has to be
        # able to correct this click's own fallback.
        self._clicked = target
        self._clicked_by = self._click
        self._defer_effect(self._click, pending.timestamp, until=pending.keyed)
        return out

    def _defer_effect(
        self, click: Click, when: float, *, until: float | None = None
    ) -> None:
        """Queue a click for post-capture effect naming, if it needs one.

        Native Wayland cannot name a click by coordinate, so a selectable
        control clicked there is named from the AT-SPI effect it fired -- but
        that effect can arrive long after the press on a loaded session, too
        late for the live resolver's bounded wait (see
        `DesktopResolver.attribute_effect_final`). A click the live path left on
        a coordinate *inside a known window* is exactly such a candidate; queue
        it, with the press's own stamp and the window title to match on.

        A click the live path *did* name is queued as well, whatever it
        learned. One named from a focus effect alone (`selectable` None) may
        still be *upgraded*: a row publishes its focus a few milliseconds
        ahead of its selection, and the live path polls the log every thirty,
        so a read that lands in that gap names the row without learning it was
        selected -- and a named click that was never revisited kept the
        `.click()` the generator falls back to where a `.select()` belonged.
        And one named from any effect, selectable or not, may yet be *wrong*:
        the live path reads the earliest effect after the press, and the
        user's next press can come first (see
        `DesktopResolver.effect_attribution_stands`), which only the bound
        that arrives later can tell. Skipped for a click in no window and for
        a resolver without the pass at all; a resolver that has it but keeps
        no effect log (every session off native Wayland) answers None for each
        queued click, so the pass is inert there and the queue is only ever a
        list of references to clicks the recording already holds.

        `until` is a bound already known at queueing time: the first
        non-modifier key pressed while the button was still down
        (`_Pending.keyed`). A click that arrives bounded has its whole span in
        hand and is settled at once; every other bound arrives later, through
        `_close_pending_effects`, which settles the clicks still waiting.
        """
        if not self.resolver.names_clicks_from_effects():
            return
        target = click.target
        if target.window is None:
            return
        title = target.window.title
        pid = target.window.pid
        if not title and not pid:
            return
        deferred = _Deferred(click, when, title, until, pid=pid)
        if until is not None:
            self._settle(deferred)
            return
        self._pending_effects.append(deferred)

    def _close_pending_effects(self, at: float) -> None:
        """Bound every open deferred click at the press of the next action.

        An effect that fires after the user's next press is that press's
        reaction, however near the two are: a plain button clicked at t and a
        row clicked at t+0.6 whose selection lands at t+0.9 must leave the
        button a button. Called for the press of a new click or drag, for a
        non-modifier key, and for a *completed* lone-modifier tap (at its
        press stamp -- tapping Alt opens a menu as surely as a key selects a
        row) -- the inputs that can cause an effect -- and not for a scroll,
        a modifier merely going down or the check chord, which cannot, so a
        slow selection is not forfeited to an input that could not have been
        its cause. The last click of a recording keeps the full span.

        A click bounded here is settled here, too, not held for the end of
        the recording. Its span is complete the moment the next press is
        consumed -- the effect log stamps at delivery, so every effect inside
        the span has already been logged -- and the log is a bounded ring:
        held until capture ends, an early click's evidence was evicted by the
        effects of everything that came after it, and a long recording lost
        its first selections' names to the later ones. Settling at the bound
        keeps the queue to the clicks whose next action has not arrived.

        A queued click whose own press is *not before* `at` keeps waiting
        instead. The bound comes from the next click's press, read at its
        release, and two overlapping buttons are released in whichever order
        the user lifts them: pressed at 10.0 and 10.2 and released the other
        way round, the second click was queued first and then bounded at
        10.0 -- an empty span, which cost it the selection it had really
        caused. Its bound arrives from the action after that, and the first
        click's own `_Pending.keyed` already carries the second press.
        """
        # A press that looked like a double click left its stamp here
        # rather than closing the queue; if it is earlier than the action
        # that did, it is the bound -- it was the next input either way.
        if self._maybe_merge_at is not None:
            at = min(at, self._maybe_merge_at)
            self._maybe_merge_at = None
        waiting = []
        for deferred in self._pending_effects:
            if deferred.when >= at:
                waiting.append(deferred)
                continue
            deferred.until = at
            self._settle(deferred)
        self._pending_effects = waiting

    def attribute_pending_effects(self) -> None:
        """Name the deferred Wayland clicks from the finished effect log.

        Called once after capture ends, when every effect a click could have
        caused is already logged. By then the queue holds only the clicks no
        later input bounded -- the trailing ones, with the full span -- since
        `_close_pending_effects` settles each of the others at its bound.
        For each, ask the resolver for a selection effect in its window inside
        the span; where one is found, a coordinate click becomes the named,
        selectable element and a focus-named click is upgraded to selectable,
        so the generator emits `.select()` for either. A click with no
        matching selection is left exactly as the live pass left it.
        """
        if not self.resolver.names_clicks_from_effects():
            self._pending_effects.clear()
            return
        for deferred in self._pending_effects:
            self._settle(deferred)
        self._pending_effects.clear()

    def _settle(self, deferred: _Deferred) -> None:
        """Give one deferred click its final name, now that its span is known.

        Four steps, each conditional. First the live name is checked against
        the bound: a click the live path named from an effect that turns out
        to have fired at or after the next input action loses that name --
        the effect was the next action's reaction -- and goes back to a
        coordinate with the reason on it, which the generator prints beside
        the click. Then the *selection* half of a name that did survive is
        checked on its own, because it can belong to a different action than
        the rest of the name does: a row's selection effect folded onto its
        earlier focus effect may have fired after the next input, and the
        widget is then still this click's while the selection is not. Then a
        click whose element is already known selectable or not is left
        alone: the pass upgrades and names, it never renames. Last, the span
        is read for a selection effect, which names a coordinate click or
        upgrades a focus-named one.
        """
        if not self.resolver.names_clicks_from_effects():
            return
        target = deferred.click.target
        if target.element is not None and not self.resolver.effect_attribution_stands(
            deferred.when, deferred.until
        ):
            target = self._rename(
                deferred,
                replace(
                    target,
                    element=None,
                    reason=(
                        "the widget named for it live reacted only after the next "
                        "input, so that reaction was the next input's"
                    ),
                ),
            )
        # Asked whatever the first answer was, so the resolver's record of
        # this press is consumed either way: a name the bound revoked above
        # leaves nothing for the selection check to act on, and skipping the
        # question left the resolver holding that press's selection stamp
        # for the rest of the recording -- one entry per revoked click, none
        # of them ever asked about again.
        selected = self.resolver.effect_selection_stands(deferred.when, deferred.until)
        if target.element is not None and target.element.selectable and not selected:
            # The widget stands, its selection does not. Dropping the flag
            # rather than the name puts the click back in the state a
            # focus-only live name leaves it in, so the lookup below can
            # prove the selection inside the span or leave a plain click on
            # the widget this press really did reach.
            target = self._rename(
                deferred,
                replace(target, element=replace(target.element, selectable=None)),
            )
        element = target.element
        # No settled-selection early return here any more: the final pass
        # also arbitrates menu overrides now, so it has to see every click
        # -- the untouchability of a live-settled selection is its own rule
        # inside `attribute_effect_final`.
        ref = self.resolver.attribute_effect_final(
            deferred.when,
            deferred.title,
            until=deferred.until,
            element=element,
            pid=deferred.pid,
        )
        if ref is not None:
            self._rename(
                deferred,
                self._dated(replace(target, element=ref, reason=None), deferred.when),
            )

    def _rename(self, deferred: _Deferred, target: Target) -> Target:
        """Give a settled click its corrected target, the fallback included.

        The last-clicked text field is a `Target` of its own
        (`_text_target`'s fallback for a desktop that publishes no
        per-widget focus), taken when the click was buffered. A settle that
        corrects *that* click has to reach it too: a name the bound
        disproved otherwise stayed the target of the very next run of
        typing, which `_on_key_press` starts in the same event that settles
        the click. Only while the fallback is still this click's -- a newer
        click owns it after that, and its target is the right one.
        """
        deferred.click.target = target
        if deferred.click is self._clicked_by:
            self._clicked = target
        return target

    def _mergeable(self, raw: RawEvent, target: Target) -> bool:
        """Whether this click continues the buffered one."""
        if self._click is None or self._click.button != raw.button:
            return False
        if raw.timestamp - self._click_at > self.options.double_click_interval:
            return False
        held = (self._click.target.x, self._click.target.y)
        return _distance(held, (target.x, target.y)) < self.options.motion_threshold

    def _on_scroll(self, raw: RawEvent) -> list[Event]:
        """Emit wheel movement, already in pyguitest's detent convention.

        Resolved without spending an open popup's layout: a wheel inside a
        long menu scrolls it, it does not choose from it, and the press that
        does choose comes afterwards and needs that layout -- see `_target`.
        """
        # A wheel consumes a forming modifier tap: Ctrl+scroll is a zoom.
        self._lone_modifier = None
        out = self._flush_text()
        out.append(
            Scroll(
                timestamp=self._at(raw),
                target=self._target(raw, spend=False),
                dx=raw.dx,
                dy=raw.dy,
            )
        )
        return out

    # -- keyboard ------------------------------------------------------------

    @property
    def _mods(self) -> set[str]:
        """The modifiers held right now."""
        return self._modifiers.names

    def _on_key_press(self, raw: RawEvent) -> list[Event]:
        """Record a check, accumulate text, or emit a hotkey or a named key."""
        if chord_matches(
            self.options.check_key, self._mods, raw.keysym, raw.base_keysym or ""
        ):
            # The chord's own modifier press seeded a lone-tap candidate
            # (`ctrl` went down with nothing else held), and the check must
            # swallow the whole chord: left standing, the candidate matched
            # the modifier's release and the swallowed check replayed as a
            # bare Ctrl -- or, under `check_key="alt+1"`, an Alt tap that
            # opens the application's menu bar.
            self._lone_modifier = None
            return self._check(raw)
        already_held = self._mods
        modifier = self._modifiers.press(raw)
        if modifier is not None:
            # A candidate lone tap only when nothing else is already held: a
            # second modifier joining the first is a chord forming, not a tap.
            self._lone_modifier = raw if not already_held else None
            return []
        # Any real key consumes whatever modifiers are down -- the tap, if
        # one was forming, became a chord instead.
        self._lone_modifier = None
        # A key that does something -- text, a hotkey, an arrow -- can select a
        # row as surely as a click; a modifier going down (above) cannot, and
        # whether it was the start of a chord or of a tap is only known at its
        # release, where `_on_key_release` applies this same bookkeeping for a
        # tap that completed. A button still held is not queued yet (its click
        # is only known at release), so the bound is kept on the press and
        # applied when it is.
        self._close_pending_effects(raw.timestamp)
        for pending in self._held.values():
            if pending.keyed is None:
                pending.keyed = raw.timestamp

        # *After* the action-boundary bookkeeping above, not before it. An
        # unnamed key is still a real keypress: it bounds a preceding click's
        # effect window and marks a held button as keyed. Returning ahead of
        # that let the effect pass attribute a selection this key caused to
        # the click before it.
        if not raw.keysym and not raw.text:
            # The call the macOS backend's `_key` docstring leaves to this
            # function: it sets `keysym` to "" for a virtual keycode its table
            # does not name "rather than invented", and says what that means
            # is the normalizer's call. Nothing made that call, so an unnamed
            # key became `KeyStroke(key="")` and the generator rendered
            # `gui.tap_key("")`, refused at replay on every backend -- or,
            # with a modifier held, `gui.send_keys("^({})")`, which raises
            # `ValueError: empty {} in send_keys`. Either way a recording
            # produced a script that could not run.
            #
            # A comment rather than a silent drop: a script cannot press a key
            # it has no name for, and the person reading it needs to know a
            # keypress was observed there and is not reproduced. The empty
            # `text` half of the condition matters -- a keypad digit arrives
            # with no keysym but *with* its character, and the text path below
            # replays it correctly as typing.
            out = self._flush_text()
            out.append(
                Comment(
                    timestamp=self._at(raw),
                    text=(
                        "a key was pressed here that this recording could not "
                        "name, so it is not replayed -- the capture backend "
                        "reported no key name and no text for it"
                    ),
                    origin=Origin.OBSERVED,
                )
            )
            return out
        active = self._mods - _TEXT_SAFE
        # Shift and AltGr make text, so with a key that *has* text they are not
        # a command. With one that has none -- Left, Home, Tab, Return, F-keys --
        # there is no text for them to be making, and Shift+Left is a different
        # command from Left: it selects. Dropping the Shift recorded a
        # three-character selection as three cursor moves, and the replay's
        # copy and paste then acted on nothing.
        if active or (self._mods and not raw.text):
            out = self._flush_text()
            # Every modifier actually held, not just the ones that decided
            # this was a hotkey at all. Shift and AltGr are excluded from that
            # decision because they make text rather than commands -- but once
            # Ctrl is down, Ctrl+Shift+S is a different shortcut from Ctrl+S,
            # and dropping the Shift turned a recorded "Save As" into "Save":
            # a script that runs cleanly and does the wrong thing.
            #
            # The *base* spelling of the key, where capture recorded one. A
            # chord is a list of keys to press, and a shifted character is
            # not a key: X11 reports Ctrl+Shift+= as the keysym `plus`, which
            # is right for text and which `uinput`, `win32`, `macquartz` and
            # the portal transport all refuse by name --
            # `gui.send_keys("^(+({plus}))")` raised ValueError on every one
            # of them. The base key is `equal`, and Shift is already
            # named in the chord beside it, so pressing the two reproduces
            # both the character and the combination. Only the key half is
            # rewritten; `TextInput` goes on using the shifted keysym's text,
            # which is the half that one is right for.
            keys = (*sorted(self._mods), raw.base_keysym or raw.keysym)
            out.append(
                HotKey(
                    timestamp=self._at(raw),
                    keys=keys,
                    target=self._key_target(raw),
                )
            )
            return out
        if raw.text:
            return self._accumulate(raw)
        out = self._flush_text()
        out.append(
            KeyStroke(
                timestamp=self._at(raw),
                key=raw.keysym,
                target=self._key_target(raw),
            )
        )
        return out

    def _check(self, raw: RawEvent) -> list[Event]:
        """Record a check on whatever the pointer is over, and swallow the key.

        Pending text is flushed first so the check lands *after* the typing it
        was made to verify, which is the shape it is nearly always used in:
        type a value, point at what should have changed, press the key.
        """
        out = self._flush_text()
        observed = self.resolver.inspect(raw.x, raw.y, raw.screen)
        observed = replace(observed, target=self._dated(observed.target, raw.timestamp))
        check, expected = check_for(observed)
        element = observed.target.element
        out.append(
            Assertion(
                timestamp=self._at(raw),
                check=check,
                target=observed.target,
                expected=expected,
                sensitive=element is not None and element.role == "password text",
            )
        )
        return out

    def _on_key_release(self, raw: RawEvent) -> list[Event]:
        """Release a held modifier; other releases carry no meaning here.

        Except the release that completes a *lone tap* -- press and release
        of one modifier with nothing consuming it in between. That is a
        gesture, not modifier state: tapping Super opens Start/Activities,
        tapping Alt focuses the menu bar, and the capture backends record
        the pair faithfully on every platform. This used to discard it with
        no event and no comment (where even an unnameable key leaves one),
        so the click that followed replayed against a desktop whose menu
        never opened, clicking whatever sat at that coordinate. Emitted as
        the KeyStroke it is; `test_keysyms.py`'s every-resolver check
        covers the MODIFIERS names like any other name the generator can
        emit.
        """
        modifier = self._modifiers.release(raw)
        if modifier is not None:
            lone, self._lone_modifier = self._lone_modifier, None
            if lone is not None and lone.keysym == raw.keysym:
                # A completed tap is an action, and gets the same next-action
                # bookkeeping `_on_key_press` gives a real keypress: it
                # bounds earlier clicks' effect spans and marks
                # a held button as keyed. Left out, the menu an Alt tap opens
                # fired its effects into the *preceding* click's still-open
                # span, and final attribution renamed that click to the menu
                # -- emitted into the script before the tap that opens it. At
                # the press timestamp, which is when the gesture's effects can
                # start and the stamp the emitted KeyStroke itself carries. A
                # consumed chord or a check chord never reaches here (`lone`
                # is cleared when either forms), so those stay unbounding.
                self._close_pending_effects(lone.timestamp)
                for pending in self._held.values():
                    if pending.keyed is None:
                        pending.keyed = lone.timestamp
                out = self._flush_text()
                out.append(
                    KeyStroke(
                        timestamp=self._at(lone),
                        key=lone.keysym,
                        target=self._key_target(lone),
                    )
                )
                return out
        return []

    def _accumulate(self, raw: RawEvent) -> list[Event]:
        """Add a printable character to the pending text run."""
        out: list[Event] = []
        idle = raw.timestamp - self._typed.last
        if self._typed.text and idle > self.options.text_idle:
            out = self._flush_text()
        if not self._typed.text:
            behind = self.lag(raw) if self.lag is not None else 0.0
            if behind > self.options.focus_max_lag and self._focus_untrusted(behind):
                # Focus read now is focus after whatever was typed since, so it
                # cannot name the field this started in -- and getting that
                # wrong toward "not a password" leaks one. Fail closed.
                self._typed = _Typed(
                    target=None,
                    timestamp=self._at(raw),
                    sensitive=True,
                    note=(
                        f"typed while the recorder was {behind:.1f}s behind live "
                        "input, so the field this went into could not be read "
                        "reliably; the text is withheld in case it was a password"
                    ),
                )
            else:
                self._typed = self._started_run(raw)
        self._typed.text += raw.text
        self._typed.last = raw.timestamp
        return out

    def _started_run(self, raw: RawEvent) -> _Typed:
        """A new run of typing, attributed to the field focus is in now."""
        try:
            focused = self.resolver.focused()
        except _FocusUnreadable:
            # Fail closed, as for a read that came too late: the field is
            # unknown, and it may have been a password's.
            return _Typed(
                target=None,
                timestamp=self._at(raw),
                sensitive=True,
                note=(
                    "the field this went into could not be read; the text is "
                    "withheld in case it was a password"
                ),
            )
        target = self._text_target(raw, focused)
        sensitive = self.options.sensitive or self._is_secret(target, focused)
        prior = None if sensitive else self._prior_text(target)
        if prior and _MASKS.issuperset(prior):
            # A field that shows masks for what it holds is a password field,
            # whatever role it was given.
            sensitive, prior = True, None
        return _Typed(
            target=None if target is None else self._dated(target, raw.timestamp),
            timestamp=self._at(raw),
            sensitive=sensitive,
            prior_text=prior,
        )

    def _focus_untrusted(self, behind: float) -> bool:
        """Whether a focus read taken `behind` seconds late may name the wrong field.

        Focus moves because input moves it, so a recorder that is late but has
        nothing queued that could move focus reads, now, the field the keys went
        into. Only the queue can say so, and only where the backend shows it: no
        answer is "untrusted", the same as a recorder that is far too late.
        """
        if behind > self.options.focus_stale_lag or self.pending is None:
            return True
        queued = self.pending()
        return queued is None or any(_may_move_focus(raw) for raw in queued)

    def _is_secret(self, target: Target, focused: Target | None) -> bool:
        """Whether this run of typing must never reach the generated script.

        Asked of the focused element as well as the one the text is attributed
        to, because those are different questions and only one of them needs a
        *name*. A field has to be nameable to be used as a locator; it does not
        have to be nameable to be a password.

        That distinction leaked a real password. A GTK password entry commonly
        publishes no accessible name -- its label is a sibling -- so the
        focused field was rejected as a locator, the run was attributed to the
        username box it had been tabbed out of, and a network-share password
        went into the script verbatim.
        """
        if _is_secret(target):
            return True
        return focused is not None and _is_secret(focused)

    def _text_target(self, raw: RawEvent, focused: Target | None) -> Target:
        """Decide which element a run of typing belongs to.

        Keyboard focus is the principled answer and is asked first: it is what
        the toolkit itself believes the keys are going into, so it is right for
        a field reached by Tab, by an accelerator, or by the application
        focusing it on its own -- none of which the other rules see at all. It
        is also the only rule that works on a toolkit whose hit-testing cannot
        place a widget, which GTK4's cannot.

        The pointer is the worst answer: you click a field to focus it and then
        move the mouse away, so by the time the keys arrive the pointer is
        somewhere else entirely. The last clicked text field is a good one, and
        it stays as the fallback for every desktop that publishes no per-widget
        focus -- GNOME Shell holds FOCUSED on its own toplevel for the whole
        session, so this cannot simply be assumed to work.

        Asked once per run rather than per keystroke: it costs a walk of the
        accessible tree, and the answer that matters is where the text started
        going, not where focus drifted to by the last character.
        """
        if focused is not None and _is_text_field(focused.element):
            return focused
        clicked = self._clicked
        if (
            clicked is not None
            and clicked.element is not None
            and clicked.element.role in _TEXT_ROLES
        ):
            return clicked
        # The pointer question, deliberately, where the keystroke paths ask
        # the keyboard one. What made those expensive was asking per key;
        # this is asked once per run, and it is the only one of the two that
        # can come back with an *element* -- which is what decides whether a
        # run is a password and must be withheld. `resolve_keyboard` answers
        # with a window and no element, and `_is_secret` reading no element
        # cannot tell a password field from an ordinary one, so using it here
        # would write passwords into the script in clear wherever `focused()`
        # also failed to name the field. Found in review of this change.
        #
        # Asked without spending an open popup's layout: the pointer is
        # wherever it was left while someone typed, which is an observation
        # of that point and never a press on it. A menu with type-ahead is
        # exactly where the two meet -- see `_target`.
        return self._target(raw, spend=False)

    def _prior_text(self, target: Target) -> str | None:
        """What the field this run is going into holds, before it has anything.

        Read here, as the run opens, and never for a sensitive one: the whole
        point of withholding a password is that it does not reach the
        recording, and reading the field it is being typed into would carry it
        there by the other hand. The caller decides that -- this is only asked
        where it has.

        Costs one accessibility read per run of typing, not per keystroke, and
        only on a desktop whose resolver can read an element at all: a
        resolver that cannot (the floor's) answers None on the protocol
        method and the generator renders exactly what it rendered before
        this existed.
        """
        if not _is_text_field(target.element):
            return None
        text = self.resolver.element_text(target)
        # Narrowed rather than trusted: the return type is whatever the
        # resolver in use produced.
        return text if isinstance(text, str) else None

    def _flush_text(self) -> list[Event]:
        """Emit the pending text run, if there is one."""
        if not self._typed.text:
            return []
        event = TextInput(
            timestamp=self._typed.timestamp,
            text=self._typed.text,
            target=self._typed.target,
            sensitive=self._typed.sensitive,
            note=self._typed.note,
            prior_text=self._typed.prior_text,
        )
        self._typed = _Typed()
        return [event]

    # -- shared --------------------------------------------------------------

    def _gap(self, raw: RawEvent) -> Event | None:
        """Turn a long stretch of inactivity into an explicit Pause.

        Measured against the last *input*, not the last emitted event: clicks
        are buffered for the double-click window, so the emitted-event clock
        runs behind the user and would miss the gap entirely.

        Typing is the awkward case. A gap inside a run of typing is hesitation
        between two characters of one string, not a wait between two actions,
        and it must not become a Pause -- but a gap long enough to *end* the
        run is exactly the "typed a query, waited for results" shape, which is
        one of the most common things there is to synchronize on. So pending
        text suppresses a Pause only while the run would survive it.
        """
        if self._last_input is None:
            return None
        idle = raw.timestamp - self._last_input
        if idle < self.options.pause_threshold:
            return None
        if self._typed.text and idle < self.options.text_idle:
            return None
        return Pause(
            timestamp=self._at(raw) - idle,
            seconds=round(idle, 2),
            origin=Origin.INFERRED,
        )

    def _target(self, raw: RawEvent, *, spend: bool = True) -> Target:
        """Resolve what was under the pointer when this event happened.

        `spend` says whether a press happened here, and it is the one
        question an open popup's remembered layout turns on -- see
        `DesktopResolver._popup_at`. True by default because the two callers
        this was written for are both presses: the press that chooses a menu
        item, and the press that ends a drag. Everything else that arrives
        here is an *observation* of a point nobody pressed, and passes False.

        Why it matters, as a real recording showed it: click "File", then
        wheel-scroll or type ahead inside the open menu, then click "New" --
        and the choosing click came out named as the toolbar widget drawn
        *behind* the menu, because the scroll or the typed run had already
        spent the layout that menu's hit test depends on. A keystroke says
        the same thing through `resolve_keyboard`; these paths have no door
        of their own and had no way to say it at all.
        """
        target = self.resolver.resolve(
            raw.x, raw.y, raw.screen, when=raw.timestamp, spend=spend
        )
        return self._dated(target, raw.timestamp)

    def _dated(self, target: Target, when: float) -> Target:
        """`target`, with the other titles its window may have had at `when`.

        The element is read after the event, so the window name it carries can
        be one this very event brought about. See `ElementRef.former_titles`.
        """
        ask = getattr(self.resolver, "former_titles", None)
        if target.element is None or ask is None:
            return target
        former = ask(target.element, when)
        if not former:
            return target
        element = replace(target.element, former_titles=former)
        return replace(target, element=element)

    def _key_target(self, raw: RawEvent) -> Target:
        """Resolve the window a keyboard event went to.

        A resolver with no `resolve_keyboard` -- the floor, or a test double --
        has no notion that keys and the pointer can disagree, so it gets the
        pointer's answer, as before. See `DesktopResolver.resolve_keyboard`.

        That answer is focus *now*, read when the event is consumed, so a key
        consumed late can be attributed to whatever focus moved on to -- and
        the key itself is one of the things that moves it. The stop key makes
        that routine rather than rare: `stop_key_presses` is 2 by default, so
        every single Escape is held back waiting for a second one and handed
        over up to `stop_key_interval` later. An Escape that closed a dialog
        would then name the dialog's parent, and the generated script would
        focus the parent before replaying it, where the Escape does nothing.
        So past `focus_max_lag` -- the threshold the typed-text gate already
        uses for "this focus read is too late to trust" -- the window is left
        unnamed, and the script confirms no focus rather than the wrong one.
        No further test of the key is needed: a printable key never reaches
        here, it accumulates into a text run, so everything that does is a
        command key (Tab, Return, Escape, an accelerator) -- exactly the kind
        that moves focus.

        The popup question is asked first, and asked whatever the lag gate
        below decides. A keystroke does not *spend* an open popup's remembered
        layout -- see `_target` -- but one of them cancels the popup outright,
        and a layout left behind by a menu Escape closed names a later click
        for an item that is no longer there. The key is the only thing that
        knows, so it is handed over before the resolve: see
        `DesktopResolver.popup_dismissed_by`, which checks it against the live
        popup rather than taking it on trust. Ahead of the gate because the
        default stop key *is* Escape, held back waiting for a second press, so
        the very key that matters most here is the one most likely to arrive
        too late for the gate.
        """
        dismissed: Callable[[str], None] | None = getattr(
            self.resolver, "popup_dismissed_by", None
        )
        if dismissed is not None:
            dismissed(raw.keysym)
        toggled: Callable[[], None] | None = getattr(
            self.resolver, "drop_down_toggled", None
        )
        if toggled is not None and any(
            chord_matches(spec, self._mods, raw.keysym, raw.base_keysym or "")
            for spec in _DROP_DOWN_TOGGLES
        ):
            toggled()
        resolve: Callable[..., Target] | None = getattr(
            self.resolver, "resolve_keyboard", None
        )
        if resolve is None:
            # `spend=False` for the same reason `resolve_keyboard` passes it
            # on the path that exists: a keystroke is not a press, whichever
            # door it came through. No resolver here has both a popup memory
            # and no `resolve_keyboard`, so this is consistency rather than a
            # live bug -- but the rule is about what the event *is*.
            return self._target(raw, spend=False)
        behind = self.lag(raw) if self.lag is not None else 0.0
        if behind > self.options.focus_max_lag:
            return Target(x=raw.x, y=raw.y, screen=raw.screen)
        return resolve(raw.x, raw.y, raw.screen, when=raw.timestamp)

    def _window_target(self, raw: RawEvent) -> Target:
        """Resolve only the window under the pointer, for a recorded move.

        A move is rendered from its coordinates and the origin of the window it
        was in -- the generator reads `target.window` and `target.relative` for
        one and never the element -- so the element half of `_target` is nothing
        but the accessibility hit-test behind it. Under `record_motion` that is
        once per motion event, hundreds of times a second, which is what made a
        live recording consume slower than the hand making it. Hovers and clicks
        still resolve fully: a rest is one call per rest, and naming an element
        is the reason a click is resolved at all.
        """
        return self.resolver.resolve_window(raw.x, raw.y, raw.screen)

    def _at(self, raw: RawEvent) -> float:
        """Seconds since the recording started.

        Inter-event delay is deliberately not computed here. `Recording.add`
        derives it from these timestamps, which keeps one source of truth --
        and an editor that reorders events has to recompute it anyway.
        """
        return max(0.0, raw.timestamp - self.started)


def check_for(observed: Observation) -> tuple[str, str | bool | None]:
    """Decide what a check on this point should assert, and against what.

    The ladder runs most specific first, because the value of a generated
    check is exactly how much it would notice. "This checkbox is ticked" and
    "this field reads 'report'" fail when the application misbehaves; "this
    button is showing" mostly does not, and is the floor rather than the aim.

    A reading role -- a label, a cell -- is only asserted on when it has
    something to say. Toolkits report the empty string for text they do not
    publish, and a check that a label is empty would then pass against an
    application that had stopped drawing entirely. An entry is the opposite
    case: empty is a real state there, and clearing a field is a thing worth
    verifying, so the empty string stands.
    """
    element = observed.target.element
    window = observed.target.window
    if element is None or not element.addressable:
        if window is not None and window.addressable:
            return ("window", window.title)
        return ("nothing", None)
    if element.role in _CHECKABLE_ROLES and observed.checked is not None:
        return ("checked", bool(observed.checked))
    if observed.text is not None:
        if element.role in _TEXT_ROLES:
            return ("text", observed.text)
        if observed.text and element.role in _READING_ROLES:
            return ("text", observed.text)
    return ("showing", None)


def _distance(a: tuple[int, int], b: tuple[int, int]) -> float:
    """Straight-line distance between two points."""
    return float(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5)


def _is_text_field(element: ElementRef | None) -> bool:
    """Whether this element is somewhere a run of typing could have gone.

    A name is required as well as a role: an unnamed field cannot be located
    at replay, so preferring it over the clicked one would trade a locator
    that works for one that does not.
    """
    return element is not None and element.role in _TEXT_ROLES and element.addressable


_MASKS = frozenset("\u2022\u25cf\uf79a")
"""What toolkits show in place of a password's characters.

A bullet from Qt and GTK, a black circle from Windows, and AppKit's own
private character. Not `*`, which ordinary fields hold.
"""


def _is_secret(target: Target) -> bool:
    """Whether the element under the pointer is a password field."""
    return target.element is not None and target.element.role == "password text"
