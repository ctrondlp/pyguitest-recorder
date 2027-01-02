"""The canonical event model.

Raw X11 events are never written to Python directly. They are normalized into
the types here first, and the generator only ever sees these. That indirection
is what lets the same recording target a changed pyguitest API, or a capture
backend that is not X11, without re-recording anything.

Two distinctions in this module carry real weight.

`Origin` separates what was *observed* from what the analyzer *inferred* and
what a user *edited in*. Deleting an observed click and deleting an inferred
wait mean different things to an editor, and a diagnostic bundle needs to say
which of the two a failing script came from.

`Target` is why a recording can outlive the coordinates it was made at. Every
pointer event resolves, at record time, to the window and -- where AT-SPI can
answer -- the accessible element under the pointer. The generator prefers the
element, falls back to a window-relative coordinate, and only then emits an
absolute one.
"""

from __future__ import annotations

import fnmatch
import math
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from enum import Enum
from types import UnionType
from typing import Any, ClassVar, Union, get_args, get_origin, get_type_hints

__all__ = [
    "Origin",
    "ElementRef",
    "WindowRef",
    "Target",
    "Event",
    "MouseMove",
    "Click",
    "Drag",
    "Scroll",
    "KeyStroke",
    "TextInput",
    "HotKey",
    "Assertion",
    "describe_assertion",
    "CHECKS",
    "WindowActivate",
    "WaitForWindow",
    "WaitForElement",
    "WaitForIdle",
    "Sync",
    "Pause",
    "Comment",
    "EVENT_TYPES",
    "event_from_dict",
    "windows_of",
    "excluded",
]


class Origin(Enum):
    """Where an event came from, which decides what editing it means."""

    OBSERVED = "observed"
    """Captured from the input backend; deleting it changes what was recorded."""

    INFERRED = "inferred"
    """Added by the analyzer, such as a synchronization point."""

    MANUAL = "manual"
    """Added or edited by hand in the recorder UI."""


@dataclass(kw_only=True, frozen=True)
class ElementRef:
    """An accessible element identified at record time.

    `path` is the chain of (role, name) pairs from the application root, kept
    so an ambiguous name can be disambiguated by ancestry rather than by
    index. `extents` is the element rectangle when AT-SPI could be trusted for
    it, and is a fallback locator only -- see the module docstring.
    """

    role: str
    name: str = ""
    description: str = ""
    path: tuple[tuple[str, str], ...] = ()
    extents: tuple[int, int, int, int] | None = None
    pid: int | None = None
    """Which process published this element, for cross-checking it against the
    window under the same point. The accessibility bus is scoped to the login
    session rather than to one X display, so the two can disagree."""
    actions: tuple[str, ...] | None = None
    """The AT-SPI actions this element offered when recorded, e.g. ('click',).

    Some toolkits (KDE's QML-based Kickoff menu, at least) publish plain
    labels with no Action interface at all -- `Element.click()` has no
    coordinate path that works without them on a non-GNOME Wayland
    compositor, so a locator built from one would fail every time at replay.
    Checked before the element path is offered for a click; not used to
    gate other locators, which do not need the element to be actionable.

    `None` rather than `()` means "not captured" -- a session saved before
    this field existed -- and is treated as unknown, not as no actions, so
    `--regenerate` on an old `.json` does not downgrade elements that were
    working fine to coordinates just because this was never recorded."""
    expanded: bool | None = None
    """Whether this element was open when recorded, from pyguitest's own
    `Element.expanded` -- a tree row, a notebook, a similar disclosure
    control. `None` means the same two things `actions is None` does: an
    element that cannot be expanded at all, or one recorded before this
    field existed. Both get the same safe answer here, the way they do
    there -- `expandable` below reads False either way, so an old session
    simply keeps whatever a double click rendered as before this existed,
    rather than being guessed into an expand() or collapse() nothing here
    actually observed."""
    selectable: bool | None = None
    """Whether AT-SPI offered `Element.select()`, from pyguitest's own
    `Element.selectable` -- not inferred from `actions`, unlike `clickable`.

    This used to be `any(a.lower() == "select" for a in self.actions)`, on
    the strength of a Windows 11 measurement: a radio button and a tree item
    each published `select` there. GTK does not agree: a page tab measured
    live on the probe window in pyguitest-recorder published `actions=[]` --
    no Action interface entries at all -- while pyguitest's own
    `Element.selectable` correctly read True and `.select()` worked, because
    GTK exposes the Selection interface directly rather than naming it as an
    action. The old check was blind to that everywhere on this platform,
    silently falling every page tab, tree row and list row back to a
    coordinate on GTK while claiming to have fixed exactly that. Same
    fallback as `expanded`: `None` covers both "not selectable" and
    "recorded before this field existed", and an old session keeps whatever
    it used to render."""
    former_titles: tuple[str, ...] = field(default=(), compare=False)
    """What else the window in `path` may have been called at the time.

    `path` is read after the event, so a click that renames its own window is
    recorded inside the new name, which the window does not have until that
    click is replayed. Set only where the window was first seen under that
    name after the event was captured."""

    @property
    def addressable(self) -> bool:
        """Whether this element can be located by name at replay time."""
        return bool(self.name)

    _CLICK_ACTIONS = frozenset(
        {"click", "press", "invoke", "toggle", "do default action"}
    )
    """Every action name a `click()` call is known to act through, across both
    backends. Not one vocabulary: AT-SPI's `Element.click()` matches `click`
    or `press` in the element's own actions; UIA's tries `invoke`, `toggle`
    and `do default action`, in that order, and raises outright if none of
    the three is there -- no coordinate fallback the way AT-SPI has one.

    This used to check only `("click", "press")`, on the strength of a GTK
    measurement (a Save button and a radio both publish `click`) with no
    Windows counterpart. Measured live on the win32 probe window in this
    repository: every interactive UIA control -- a push button, a checkbox,
    a menu item -- publishes `invoke` and/or `do default action` and *never*
    `click` or `press`, so `clickable` read False for literally every
    element on that platform and every recorded click fell to a coordinate,
    the one locator guaranteed to break when the window moves. Found by
    recording a real session against the win32 probe window and reading the
    script it generated, the same way the `selectable` gap was found on
    GTK.

    Unioning both vocabularies here rather than branching on the recording's
    own platform is safe because `actions` is always populated by whichever
    single backend recorded the session, never a mix -- and, checked against
    pyguitest's `AtspiBackend.Element.click()` directly, AT-SPI never
    constructs `invoke`/`toggle`/`do default action` as action-interface
    names; those three are UIA's own synthetic vocabulary. A GTK control
    publishing one of them under some future toolkit version would be a new
    finding to measure, not a risk already sitting in this union."""

    @property
    def clickable(self) -> bool:
        """Whether the element's own actions give `Element.click()` a route.

        `actions is None` (unknown -- see its docstring) counts as
        clickable, the same optimism this locator always had before
        `actions` existed.
        """
        if self.actions is None:
            return True
        return any(a.lower() in self._CLICK_ACTIONS for a in self.actions)

    @property
    def expandable(self) -> bool:
        """Whether `Element.expand()`/`collapse()` can act on this element.

        `expanded` is the only source for this -- pyguitest's own property
        already answers None for anything that is not a disclosure control,
        so there is no second, looser signal (an action name, say) worth
        checking the way `clickable` and `selectable` check `actions`.
        """
        return self.expanded is not None


@dataclass(kw_only=True, frozen=True)
class WindowRef:
    """A toplevel window as it looked when an event was captured.

    Deliberately not a pyguitest `Window`: that object's identity is a live
    backend handle scoped to one session, which cannot survive being written
    to a file. What survives is the properties a replay can search by.

    `title` is recorded but is the *weakest* of these. Titles drift while the
    window stays put -- GNOME Text Editor renames itself the moment it has
    content -- so `title_stable` records whether this window's title was seen
    to change during the recording, and the generator demotes an unstable
    title in favour of `app_id`.
    """

    title: str = ""
    app_id: str = ""
    pid: int | None = None
    geometry: tuple[int, int, int, int] | None = None
    title_stable: bool = True
    app_id_ambiguous: bool = False
    """Whether another window open at the same moment shared this app_id.

    A single process can own several toplevels at once -- a desktop shell's
    own desktop, panels, and popups, seen live all sharing app_id
    "plasmashell" on KDE -- and `app_id` alone cannot then tell them apart.
    Set when this window was first seen, from a live window list, not
    inferred from anything recorded later.
    """

    @property
    def addressable(self) -> bool:
        """Whether this window can be found again by a stable property."""
        trustworthy_app_id = bool(self.app_id) and not self.app_id_ambiguous
        return trustworthy_app_id or bool(self.title)


@dataclass(kw_only=True, frozen=True)
class Target:
    """What an action was aimed at: a point, and what was under it.

    `x` and `y` are always screen-absolute, because that is what the capture
    backend reports and what a diagnostic needs. Everything else here exists
    so the generator does not have to emit them.
    """

    x: int
    y: int
    screen: int = 0
    window: WindowRef | None = None
    element: ElementRef | None = None
    reason: str | None = None
    """Why `element` is None despite one being under the point, when that is so.

    The resolver finds an accessible element at many points it then declines to
    name -- one from another process, one that bottomed out at the toplevel, one
    that did not cover the point. It records that in its footer warnings; this
    carries the same fact per-click so the generator can say, on the coordinate
    line it has to emit, why it could not name the target. None when an element
    was named, or when nothing accessible was under the point at all.
    """

    @property
    def relative(self) -> tuple[int, int] | None:
        """The point relative to the target window's origin, if geometry is known."""
        if self.window is None or self.window.geometry is None:
            return None
        wx, wy, _, _ = self.window.geometry
        return self.x - wx, self.y - wy


@dataclass(kw_only=True)
class Event:
    """One canonical event. Subclasses add the fields their kind needs.

    `timestamp` is seconds since the recording started; `delay` is seconds
    since the previous event, kept separately because an editor that reorders
    or deletes events must be able to rewrite one without recomputing the
    other from wall-clock times that no longer apply.
    """

    kind: ClassVar[str] = "event"

    timestamp: float = 0.0
    delay: float = 0.0
    origin: Origin = Origin.OBSERVED
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-safe dict, tagged with the event kind."""
        data = asdict(self)
        data["origin"] = self.origin.value
        data["kind"] = self.kind
        return data


@dataclass(kw_only=True)
class MouseMove(Event):
    """Pointer motion that was judged meaningful on its own."""

    kind: ClassVar[str] = "mouse_move"

    target: Target

    dwell: float = 0.0
    """Seconds the pointer rested here, when this move *is* a hover.

    Zero for motion recorded in its own right (`record_motion`), which is a
    position and nothing more. Non-zero says the pointer arrived and stayed,
    long enough for the interface to treat it as an input -- a submenu
    opening being the case this was built for -- so a replay has to stay
    there too, not just pass through the coordinate.
    """


@dataclass(kw_only=True)
class Click(Event):
    """A press/release pair, possibly repeated into a double or triple click."""

    kind: ClassVar[str] = "click"

    target: Target
    button: int = 1
    count: int = 1


@dataclass(kw_only=True)
class Drag(Event):
    """A press, motion and release, recorded as one gesture.

    `route` is what the pointer travelled through between the two ends, and it
    is the gesture: a press, a glide and a release between the same two points
    is a different thing to drag -- a straight one. Empty unless motion was
    being recorded in its own right (`record_motion`), which is the setting
    whose own description names a drag as the case it exists for.
    """

    kind: ClassVar[str] = "drag"

    start: Target
    end: Target
    button: int = 1
    route: tuple[Target, ...] = ()


@dataclass(kw_only=True)
class Scroll(Event):
    """Wheel movement in detents, in pyguitest's sign convention.

    `dy` positive is up and `dx` positive is right, matching
    `Session.scroll`. Backends that report the opposite convert on capture,
    not here.
    """

    kind: ClassVar[str] = "scroll"

    target: Target
    dx: int = 0
    dy: int = 0


@dataclass(kw_only=True)
class KeyStroke(Event):
    """A single key tapped, named in pyguitest's key vocabulary."""

    kind: ClassVar[str] = "key_stroke"

    key: str
    target: Target | None = None


@dataclass(kw_only=True)
class TextInput(Event):
    """A run of printable keystrokes coalesced into one string."""

    kind: ClassVar[str] = "text_input"

    text: str
    target: Target | None = None
    sensitive: bool = False
    prior_text: str | None = None
    """What the field held when this run began, where that could be read.

    The one fact that decides whether replacing a field's value is the same
    act as typing into it. A field that was empty ends up holding exactly what
    was typed either way, so `Element.set_text` -- which needs no caret, no
    rectangle and no key handling -- is an exact rendering of the run. A field
    that already held something does not: the keys went in wherever the caret
    was, and a whole-value replacement both loses the text that was there and
    silently ignores where in it the person was typing.

    `None` means "not read", and is treated as the empty case the way
    `ElementRef.actions` being None is treated as unknown: a recording made
    before this field existed renders exactly as it did, and so does a
    sensitive run, where reading the field's own contents is the one thing
    that would put the secret into the recording.

    Read at the *start* of the run, which is the value the generator needs,
    rather than at the end, which would have to wait for an application that
    may be several keystrokes behind. The first character can race that read
    and arrive inside it, so a value that is a prefix of `text` reads as the
    empty case -- see the generator's `_replaces_the_value`.
    """


@dataclass(kw_only=True)
class HotKey(Event):
    """A modifier combination, as an ordered list of key names."""

    kind: ClassVar[str] = "hotkey"

    keys: tuple[str, ...]
    target: Target | None = None


CHECKS = ("text", "checked", "showing", "window", "nothing")
"""What an `Assertion` can check, decided by what was under the pointer.

`text` and `checked` compare against a value read at record time; `showing`
only requires the element to be there, which is all that can be asked of a
button. `window` is the fallback when no element could be named but a window
could, and `nothing` records that a check was asked for at a point nothing
could be identified at -- kept rather than dropped, because a check the
recorder silently discarded is worse than one it admits it could not make.
"""


@dataclass(kw_only=True)
class Assertion(Event):
    """A check the person recording asked for, on what was under the pointer.

    This is the one event type the user creates deliberately rather than by
    interacting with the application, and it is what separates a replayable
    script from a test: a recording of actions alone passes as long as nothing
    raises, whatever the application actually did.

    `expected` is what the element read at the moment the check was recorded,
    which is the value the generated script will require. `sensitive` marks a
    password field, whose contents are redacted exactly as typed input is.
    """

    kind: ClassVar[str] = "assertion"

    check: str
    target: Target
    expected: str | bool | None = None
    sensitive: bool = False


def describe_assertion(assertion: Assertion, *, redact_sensitive: bool = True) -> str:
    """Plain-language description of one check.

    Shared by the generator's own "Check: ..." comments and live console
    feedback while recording, so the two always say the same thing rather
    than risking drift between two independent copies of this wording.
    `redact_sensitive` defaults on because a live terminal is exactly the
    kind of place a password's actual value should not appear -- the
    generator passes its own `redact_sensitive` option through instead.
    """
    element = assertion.target.element
    if assertion.check == "text":
        if element is None:
            return "a text check had no element to make it against"
        if assertion.sensitive and redact_sensitive:
            return f"{element.name!r} matches the recorded value"
        return f"{element.name!r} reads {assertion.expected!r}"
    if assertion.check == "checked":
        if element is None:
            return "a checked check had no element to make it against"
        word = "is checked" if assertion.expected else "is not checked"
        return f"{element.name!r} {word}"
    if assertion.check == "showing":
        if element is None:
            return "a showing check had no element to make it against"
        return f"{element.name!r} is showing"
    if assertion.check == "window":
        window = assertion.target.window
        if window is None or not window.title:
            return "a window check had no window to make it against"
        return f"the {window.title!r} window is open"
    if assertion.check == "nothing":
        x, y = assertion.target.x, assertion.target.y
        return (
            f"a check was recorded at ({x}, {y}), where neither an element "
            "nor a window could be identified; nothing was generated for it"
        )
    return f"an unrecognized check {assertion.check!r} was recorded"


@dataclass(kw_only=True)
class WindowActivate(Event):
    """Focus moved to another toplevel."""

    kind: ClassVar[str] = "window_activate"

    window: WindowRef


@dataclass(kw_only=True)
class WaitForWindow(Event):
    """Block until a window appears. Inferred from a window mapping after an action."""

    kind: ClassVar[str] = "wait_for_window"

    window: WindowRef
    timeout: float = 10.0
    origin: Origin = Origin.INFERRED


@dataclass(kw_only=True)
class WaitForElement(Event):
    """Block until an element appears. Inferred from a new element after an action."""

    kind: ClassVar[str] = "wait_for_element"

    element: ElementRef
    timeout: float = 10.0
    origin: Origin = Origin.INFERRED


@dataclass(kw_only=True)
class WaitForIdle(Event):
    """Block until a process stops burning CPU. Inferred from a busy gap.

    `window` is what the generator actually renders, because the pid observed
    while recording is meaningless at replay time -- the application will have
    been started again, with a different one. `Window.pid` gives the live
    equivalent, so the window is the durable half and `pid` is kept only as a
    record of what was seen.
    """

    kind: ClassVar[str] = "wait_for_idle"

    window: WindowRef | None = None
    pid: int | None = None
    timeout: float = 30.0
    origin: Origin = Origin.INFERRED


@dataclass(kw_only=True)
class Sync(Event):
    """Round-trip the input stream so injected events are known to have landed."""

    kind: ClassVar[str] = "sync"

    origin: Origin = Origin.INFERRED


@dataclass(kw_only=True)
class Pause(Event):
    """An explicit sleep. The fallback when nothing better can be inferred."""

    kind: ClassVar[str] = "pause"

    seconds: float = 0.0


@dataclass(kw_only=True)
class Comment(Event):
    """A comment line in the generated source. Carries no action."""

    kind: ClassVar[str] = "comment"

    text: str = ""
    origin: Origin = Origin.MANUAL


def windows_of(event: Event) -> tuple[WindowRef, ...]:
    """Every window an event is attributed to, in the order it names them.

    One for most events, two or more for a drag -- its endpoints *and*
    every waypoint of its recorded route, because the route's Targets
    carry window attributions of their own (`_record_route` resolves a
    window per point). Zero for events with no window attribution at all
    -- a bare coordinate click where hit-testing found nothing, a Pause, a
    Sync. Exists so a policy about windows (`excluded` is the one it was
    written for) does not have to know which field each event kind keeps
    its attribution in -- and the route matters to exactly that caller: a
    drag between two public windows whose path crossed an excluded one
    used to pass the check on its endpoints alone, writing the private
    window's title into session.json and its waypoints into the generated
    script as `via=[...]`.
    """
    found: list[WindowRef] = []
    targets = [
        getattr(event, "target", None),
        getattr(event, "start", None),
        getattr(event, "end", None),
        *getattr(event, "route", ()),
    ]
    for target in targets:
        if isinstance(target, Target) and target.window is not None:
            found.append(target.window)
    window = getattr(event, "window", None)
    if isinstance(window, WindowRef):
        found.append(window)
    return tuple(found)


def excluded(event: Event, patterns: tuple[str, ...]) -> bool:
    """Whether an event landed in a window the user asked to keep out.

    True when any window the event is attributed to has a title or app_id
    matching any pattern -- case-insensitive globs, so `*Bitwarden*` matches
    a vault's full window title and `signal` matches that app_id exactly.
    Matching either property is deliberate: titles are what a person sees
    and app_ids are what survives a title that drifts (see WindowRef).

    An event with no window attribution never matches: exclusion is a
    promise about windows that were identified, and a desktop where
    hit-testing fails is already recording bare coordinates (see
    `window_context`), which name nothing to exclude by. For a drag, any
    window the gesture touched is enough -- either endpoint or any
    waypoint of its recorded route: half a gesture into a private window
    is still a gesture into it, and a path dragged *across* one carries
    that window's title in its route all the same.
    """
    if not patterns:
        return False
    for window in windows_of(event):
        names = [n.lower() for n in (window.title, window.app_id) if n]
        for pattern in patterns:
            wanted = pattern.lower()
            if any(fnmatch.fnmatchcase(name, wanted) for name in names):
                return True
    return False


EVENT_TYPES: dict[str, type[Event]] = {
    cls.kind: cls
    for cls in (
        MouseMove,
        Click,
        Drag,
        Scroll,
        KeyStroke,
        TextInput,
        HotKey,
        Assertion,
        WindowActivate,
        WaitForWindow,
        WaitForElement,
        WaitForIdle,
        Sync,
        Pause,
        Comment,
    )
}


def _rebuild(cls: type, data: Any) -> Any:
    """Rebuild one nested context object, or a sequence of them, from its form.

    A sequence is rebuilt element-wise and handed back as a tuple, which is how
    a gesture's recorded route comes back: it is a list of points of the same
    kind as any single one.
    """
    if data is None:
        return None
    if isinstance(data, (list, tuple)):
        return tuple(_rebuild(cls, item) for item in data)
    if cls is Target:
        return Target(
            x=data["x"],
            y=data["y"],
            screen=data.get("screen", 0),
            window=_rebuild(WindowRef, data.get("window")),
            element=_rebuild(ElementRef, data.get("element")),
            reason=data.get("reason"),
        )
    if cls is WindowRef:
        geometry = data.get("geometry")
        return WindowRef(
            title=data.get("title", ""),
            app_id=data.get("app_id", ""),
            pid=data.get("pid"),
            geometry=tuple(geometry) if geometry else None,
            title_stable=data.get("title_stable", True),
            app_id_ambiguous=data.get("app_id_ambiguous", False),
        )
    extents = data.get("extents")
    raw_actions = data.get("actions")
    return ElementRef(
        role=data["role"],
        name=data.get("name", ""),
        description=data.get("description", ""),
        path=tuple(tuple(step) for step in data.get("path", ())),
        extents=tuple(extents) if extents else None,
        pid=data.get("pid"),
        actions=tuple(raw_actions) if raw_actions is not None else None,
        expanded=data.get("expanded"),
        selectable=data.get("selectable"),
        former_titles=tuple(data.get("former_titles", ())),
    )


_CONTEXT_FIELDS = {
    "target": Target,
    "start": Target,
    "end": Target,
    "route": Target,
    "window": WindowRef,
    "element": ElementRef,
}


def _require_timestamp(payload: dict[str, Any], whole: dict[str, Any]) -> None:
    """Refuse a persisted event whose timestamp is missing or unusable.

    `Event.timestamp` defaults to 0.0 for one built in memory, which quietly
    read a *missing* timestamp as "the recording began here" -- over the field
    `Recording.add` orders by and `Recording.from_dict` sorts a loaded file
    with. A hand-edited string reached that sort and raised `TypeError` from
    comparing a float to a str, outside the `ValueError` contract `from_dict`
    documents and `main()` catches, and a `NaN` sorted into an order nothing
    can explain, since it compares false to everything including itself. Both
    are failures of exactly the kind `--regenerate` invites, so both are named
    here rather than left to whatever breaks three frames further down.

    `whole` is the entry as it was written, for a message that quotes the file
    rather than the copy this has had `kind` popped out of it.
    """
    if "timestamp" not in payload:
        raise ValueError(f"event entry has no 'timestamp': {whole!r}")
    stamp = payload["timestamp"]
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        raise ValueError(
            f"'timestamp' is not a number: {stamp!r} ({type(stamp).__name__})"
        )
    # `math.isfinite` converts an int to a float first, so a JSON integer too
    # large for one (`10**1000` is valid JSON) raised OverflowError from here --
    # outside the ValueError this function and `--regenerate` promise. Such a
    # value is unusable for the same reason inf is: nothing downstream can
    # order or subtract it.
    try:
        finite = math.isfinite(stamp)
    except OverflowError:
        finite = False
    if not finite:
        shown = repr(stamp)
        if len(shown) > 40:
            shown = f"{shown[:37]}..."
        raise ValueError(f"'timestamp' is not a finite number: {shown}")


def _keys(value: Any) -> tuple[str, ...]:
    """One chord's key names as a tuple, or `ValueError` naming the field.

    Read rather than trusted to `tuple(...)`, which is what this used to be:
    that call sat outside the error translation in `event_from_dict`, so
    `"keys": 5` and `"keys": null` raised a bare `TypeError` -- past the
    `ValueError` `--regenerate` promises and past `main()`'s `except
    ValueError` -- while `"keys": "ctrl+c"` and `"keys": {"ctrl": 1}` were
    *accepted* and silently became the six one-character keys
    `("c", "t", "r", "l", "+", "c")` and the single key `("ctrl",)`. A string
    is iterable and a mapping iterates its keys, which is the same trap
    `recording.py`'s `_list` and `_text` exist for on the fields next to this
    one.
    """
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"'keys' is not a list (got {type(value).__name__})")
    if any(not isinstance(name, str) for name in value):
        raise ValueError(f"'keys' holds something that is not a key name: {value!r}")
    if not value or not all(name.strip() for name in value):
        raise ValueError(f"'keys' has to name at least one key, got {value!r}")
    return tuple(value)


def _whole_count(value: Any) -> Any:
    """`count` as a whole number, or `ValueError` naming it.

    A count is not a coordinate, and the tolerance `_check_fields` documents
    for coordinates does not carry: the generator repeats the call it renders
    once per count (`["gui.click()"] * event.count`), so a float reaching it
    raised `TypeError: can't multiply sequence by non-int` -- past the
    `ValueError` `--regenerate` promises, naming neither the field nor the
    event. JSON has one number type, so a file round-tripped through a tool
    that writes numbers back arrives with `1.0` where the recorder wrote `1`;
    that is the integer it says, and a fractional one is not a number of times
    to write a call out at all.
    """
    if not isinstance(value, float):
        return value
    if not value.is_integer():
        raise ValueError(f"'count' is not a whole number of times: {value!r}")
    return int(value)


def event_from_dict(data: dict[str, Any]) -> Event:
    """Rebuild an event from its serialized form, by its `kind` tag.

    A recording is user-editable JSON -- `--regenerate` exists precisely so
    one can be hand-trimmed and re-rendered -- so a malformed entry here must
    fail with a message that names what is wrong, not a bare `KeyError`/
    `TypeError` from three calls of indirection down in `_rebuild`.

    `timestamp` is checked before anything is constructed, and it is the one
    field required to *be there*: it is what `Recording.add` orders the event
    list by and what `Recording.from_dict` sorts a loaded file with, so a
    missing, non-numeric or non-finite one is not a value this model can hold
    an opinion about. `to_dict` always writes it, so nothing this recorder
    produced is affected; a file that lost it is one a person has edited.
    """
    if not isinstance(data, dict):
        raise ValueError(f"event entry is not an object: {data!r}")
    payload = dict(data)
    kind = payload.pop("kind", None)
    if kind is None:
        raise ValueError(f"event entry has no 'kind': {data!r}")
    cls = EVENT_TYPES.get(kind)
    if cls is None:
        raise ValueError(
            f"unknown event kind {kind!r}; this recorder understands "
            f"{sorted(EVENT_TYPES)}"
        )
    # Persisted, so it has to be checkable -- see `_require_timestamp` for what
    # a missing, non-numeric or non-finite one used to do to a loaded file.
    _require_timestamp(payload, data)
    try:
        payload["origin"] = Origin(payload.get("origin", Origin.OBSERVED.value))
        for name, context in _CONTEXT_FIELDS.items():
            if name in payload:
                payload[name] = _rebuild(context, payload[name])
        if "keys" in payload:
            payload["keys"] = _keys(payload["keys"])
        if isinstance(payload.get("key"), str) and not payload["key"].strip():
            raise ValueError("'key' is empty, which names no key")
        if "count" in payload:
            payload["count"] = _whole_count(payload["count"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"malformed {kind!r} event ({exc})") from exc
    known = {f.name for f in fields(cls)}
    try:
        event = cls(**{k: v for k, v in payload.items() if k in known})
    except TypeError as exc:
        raise ValueError(f"malformed {kind!r} event ({exc})") from exc
    _check_fields(event, kind)
    return event


def _check_fields(obj: Any, where: str) -> None:
    """Refuse a loaded object whose fields are not the types they declare.

    Not tidiness: the generator writes numbers into the script as *code*,
    unquoted -- `gui.double_click({button})`, `gui.move_mouse({x}, {y})` -- so
    a hand-edited recording whose `button` was the string
    `"1); import os; os.system('...'); ("` produced a script that ran it. The
    strings are safe already (they go out through `_literal`), and so is every
    number that is a number; what this refuses is a field that is neither what
    it says nor anything a recording writes. An `int` field accepts a finite
    float too, since coordinates arrive as floats on some platforms and a float
    formats as a number all the same.

    Recurses into the nested context objects, which is where the coordinates
    and the window and element fields live.
    """
    hints = get_type_hints(type(obj))
    for field_ in fields(obj):
        value = getattr(obj, field_.name)
        hint = hints[field_.name]
        if not _conforms(value, hint):
            shown = repr(value)
            if len(shown) > 60:
                shown = f"{shown[:57]}..."
            raise ValueError(
                f"malformed {where!r} event: {field_.name!r} is {shown}, which is "
                f"not {_type_name(hint)}"
            )
        for item in value if isinstance(value, tuple) else (value,):
            if is_dataclass(item) and not isinstance(item, type):
                _check_fields(item, where)


def _is_number(value: Any) -> bool:
    """A real, finite number -- never a bool, which is an int to Python."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _conforms(value: Any, hint: Any) -> bool:
    """Whether `value` is what the annotation `hint` says, as JSON can carry it."""
    origin = get_origin(hint)
    if origin in (Union, UnionType):
        return any(_conforms(value, arg) for arg in get_args(hint))
    if origin is tuple:
        if not isinstance(value, tuple):
            return False
        args = get_args(hint)
        if len(args) == 2 and args[1] is Ellipsis:
            return all(_conforms(item, args[0]) for item in value)
        return len(value) == len(args) and all(
            _conforms(item, arg) for item, arg in zip(value, args, strict=True)
        )
    if hint is type(None):
        return value is None
    if hint is bool:
        return isinstance(value, bool)
    if hint in (int, float):
        return _is_number(value)
    if hint is str:
        return isinstance(value, str)
    if isinstance(hint, type):
        return isinstance(value, hint)
    return True


def _type_name(hint: Any) -> str:
    """An annotation as a reader would write it, for the error message."""
    return getattr(hint, "__name__", None) or str(hint).replace("typing.", "")
