"""Resolve a screen coordinate into the window and element beneath it.

This is what makes a recording outlive the coordinates it was made at, and it
is the reason the recorder can generate `gui.button("Save").click()` instead
of `gui.move_mouse(180, 90); gui.click()`.

Both halves go through one pyguitest session: `window_at` for the toplevel,
`element_at` for the accessible under the same point. The element side used
to talk to `Atspi.Component` through `gi` directly, because pyguitest had no
way to ask what was at a point -- its whole argument is that elements replace
coordinates. `Capability.ELEMENT_GEOMETRY` closed that gap, and this asks the
question through the public API now, which is also how the recorder inherits
pyguitest's own honesty about when screen coordinates mean anything.

The session is composed per platform, so nothing here is Linux's alone: the
element half is AT-SPI on Linux, UI Automation on Windows and the Accessibility
API on macOS, and what counts as corroboration differs accordingly (see
`DesktopResolver._same_process`). Whether a note's wording names a display, a
bus or a grant follows the same rule -- see `platforms.py` and `_scope_phrase`.

Everything degrades. No accessible tree means coordinates with window context;
no window backend means bare coordinates; and a recording made either way still
generates a working script, just a more fragile one.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, runtime_checkable

from ..model import ElementRef, Target, WindowRef
from ..platforms import (
    foreign_element_reason,
    foreign_focus_reason,
    is_macos,
    is_windows,
)
from .atspi_effects import _MENU_EFFECT_ROLES, AtspiEffectLog

__all__ = ["ContextResolver", "NullResolver", "DesktopResolver", "Observation"]

MAX_ANCESTRY = 8
"""How far up the process tree to look for the terminal the recorder runs in.

Far enough for python -> shell -> terminal with room to spare, short enough
that a deep chain cannot wander into the session's own shell."""

MAX_DEPTH = 24
"""Descent limit, so a malformed accessible tree cannot spin forever."""

_PID_MISS_TTL = 1.0
"""Seconds before an unresolved window is swept for again.

Short, because the thing it caches is an absence that an
application can end at any moment by publishing its frame; long
enough that a burst of hovers and clicks costs one whole-desktop
sweep rather than one apiece. See `_pid_miss_until`."""

WINDOW_ROLES = frozenset({"frame", "window", "dialog", "alert", "file chooser"})
"""Accessible roles that are a toplevel rather than something to click.

The same five pyguitest's `Role.WINDOW_ROLES` counts as windows, spelled
out here because they arrive as plain role strings from a recording that
may have been made on another machine. `alert` (GTK3's GtkMessageDialog,
Qt's QMessageBox) and `file chooser` (GtkFileChooserDialog, and Qt's
QFileDialog on a GTK platform theme) are the two pyguitest 0.21.0 added,
measured live on seven desktops: neither publishes `dialog`, so a Cancel
button in a Save dialog had no toplevel in its path to be scoped by or
told apart from the main window's Cancel.
"""

TRANSIENT_ROLES = frozenset({"dialog", "alert", "file chooser"})
"""The window roles that mean "stacked over something else, and not for long".

The three of `WINDOW_ROLES` a toolkit opens *over* its own window and takes
away again -- GTK3's GtkMessageDialog is `alert`, Qt's QMessageBox too,
GtkFileChooserDialog and Qt's QFileDialog on a GTK theme are `file chooser`,
and an ordinary modal is `dialog`. `frame` and `window` are deliberately not
here: they are the application's own toplevel, which the accessible tree names
for every widget in it, and treating one as transient would make
`_transient_over` refuse clicks into a dialog for as long as its parent was
remembered -- the opposite of the mistake it exists to stop.

**This is an AT-SPI vocabulary, and Windows does not share it.** Measured on
Windows 11, both sides of the question: a standard dialog (`MessageBoxW`)
publishes accessible role `window`, and so does an ordinary main window -- the
role tells them apart on at-spi and cannot here. `DIALOG_CLASSES` is what does
on that platform.
"""

DIALOG_CLASSES = frozenset({"#32770"})
"""Window classes that mean "dialog" where the accessible role does not.

Windows' own dialog class, and the one signal available there: UI Automation
gives a modal the same `window` role it gives a main window (measured on
Windows 11 -- a `MessageBoxW` and this repo's own probe window both resolved
to `('window', <title>)`), while the window *class* is `#32770` for the dialog
and the application's own for the frame. `Window.app_id` carries the class on
that platform, which is the same field `_in_a_frame_host` reads to recognise a
Store app's frame host.

`#32770` is the class of the common dialogs too -- a message box, a file
chooser, a print dialog -- so it covers the dialogs an application gets from
the system. What it does not cover is a framework that builds its own toplevel
(WPF's `HwndWrapper[...]`, WinUI's own classes), which publishes neither the
role nor this class; UI Automation's `IsDialog` property is the signal that
would, and pyguitest does not expose it today.

Nothing matches this on at-spi (an `app_id` there is a WM_CLASS) or on macOS
(a bundle identifier), so the check is inert off Windows rather than
platform-gated.
"""


def _dialog_class(window: Any) -> bool:
    """Whether this window's own class says it is a dialog.

    Reads `app_id` off either a `WindowRef` or a live pyguitest window, which
    both carry it, and answers False for anything without one.
    """
    return (getattr(window, "app_id", "") or "") in DIALOG_CLASSES


MENU_OWNER_ROLES = frozenset({"menu", "combo box"})
"""Roles that open a popup when clicked -- a menu-bar entry, a drop-down.

The popup is a window of its own, stacked over whatever is under it, and it is
not a child of the frame it opened from, so a hit test made from that frame
answers for the widget *underneath* the popup. See `DesktopResolver._popup_at`.
"""

POPUP_ITEM_ROLES = frozenset(
    {"menu item", "check menu item", "radio menu item", "menu"}
)
"""What a popup is made of. `menu` is here because an entry that opens a submenu
is one -- and it is the popup's own container for a combo box."""

_MAX_POPUP_ANCESTRY = 8
"""How far `_revealed_popup_owner` walks up out of a popup before giving up.

A drop-down's item is two levels below the control that owns it and a submenu
item a few more; a walk longer than this is not a popup, and a tree that
somehow loops must not hang a recording."""

POPUP_WAIT_SECONDS = 0.3
"""How long a click on a menu waits for its popup to appear before giving up on
seeing it. A popup is opened by the application, after the click, so a recorder
that consumes the click promptly can get here first."""

POPUP_POLL_SECONDS = 0.05
"""Between looks, while waiting for a popup to appear."""

POPUP_MEMORY_SECONDS = 6.0
"""How long a popup last seen open is still believed to be what a press landed
in, once it has closed. Not a guess about how long a menu stays open -- the
recorder consumes a click some time after it happened, and choosing an item
closes the popup, so by then it is usually gone. What this bounds is how long a
layout can outlive the popup it described: a click on whatever was beneath the
popup, later, must not be answered with a menu item."""

DROP_DOWN_CLOSE_KEYS = frozenset({"Escape", "Return", "KP_Enter", "Tab"})
"""Keys that close an open combo box, so the next press on it opens it again --
see `_past_a_drop_down`. F4 and Alt with an arrow are not among them, since
they also open one: see `drop_down_toggled`."""

SOME_DROP_DOWN = (None, None)
"""What `_open_drop_down` holds when a key opened a list and the focus could
not be read to say whose. No box has it as a key: one with no rectangle is
never named. Matching *any* box, it is deliberately the last resort --
`_focused_drop_down` names the box wherever focus can be read, so that a
list opened by key on one box cannot turn the next press on a different box
into a choice nobody made."""


def _same_drop_down(stored: tuple[Any, Any] | None, key: tuple[Any, Any]) -> bool:
    """Whether the remembered open list belongs to the box `key` names.

    `SOME_DROP_DOWN` matches anything, and only ever means "a list is open
    and the focus read that would have named its box failed" -- see
    `_focused_drop_down`. A concrete identity matches on the pid plus
    rectangle *overlap*, not tuple equality: the box's extents are re-read
    live at each press, a relayout or WPF's slide animation shifts them by a
    pixel between the opening press and the choosing one, and exact equality
    then renamed the user's choice to a second click on the box. A side with
    no rectangle (an extents read that failed) matches on the pid alone,
    because losing the choice is the worse error; two boxes of one process
    are told apart by their rectangles, which never overlap.
    """
    if stored is None:
        return False
    if stored == SOME_DROP_DOWN:
        return True
    if stored[0] != key[0]:
        return False
    ours, theirs = stored[1], key[1]
    if ours is None or theirs is None:
        return True
    return bool(
        ours[0] < theirs[0] + theirs[2]
        and theirs[0] < ours[0] + ours[2]
        and ours[1] < theirs[1] + theirs[3]
        and theirs[1] < ours[1] + ours[3]
    )


BARE_TEXT_ROLES = frozenset({"text", "label"})
"""Roles UI Automation gives the text drawn inside a control -- see
`_past_a_bare_text_leaf`."""

DEFAULT_ACTION_SHIM = "do default action"
"""The action every MSAA-bridged element publishes, whether or not it has one."""

POPUP_DISMISS_KEYS = frozenset({"Escape"})
"""Keys whose whole job is to close an open popup -- see `popup_dismissed_by`.

Escape alone, and deliberately: it cancels a menu in every toolkit, which is
what makes "this key closed the popup" a fact about the key rather than a
guess. Return also closes a menu, by *choosing* from it, and is left out --
the item it chose is named by that keystroke and there is no later click for a
stale layout to mislead, while a Return typed into an entry inside a drop-down
closes nothing. A key not named here is still an observation and still leaves
the layout in play, which is what keeps File, Down, click New working."""

EXTENTS_SLACK = 8
"""Pixels an element may lie outside its window before it is disbelieved.

Client-side decorations put a widget a few pixels past the frame the window
manager reports, which is ordinary. Being *larger than the whole window* is
not, and that is what this catches.
"""

DISCLOSURE_GUTTER = 40
"""Pixels left of a row's own rectangle its disclosure triangle can sit in.

A GTK3 tree row is *opened* by a single click on the triangle in the strip
just left of the row's cell, so that point is outside the rectangle AT-SPI
reports for the row and a plain containment test refuses it. Measured live on
this repository's own GTK3 probe window: the triangle sits about 30px left of
the cell's x, and the cell begins at 83 at the top level and one indent (18px)
further in per level below it.

The strip is a rectangle like any other -- 40px wide, the row's own height,
its right edge on the row's own left -- and `_has_point` reads it the way it
reads every other one here: half-open, so the edge a row ends on belongs to
the row that begins there rather than to both. `generator/python.py` holds the
same width and the same reading, deliberately: the resolver decides that a
click landed on a triangle rather than a cell, and that copy is what tells the
two renders apart again afterwards. See `_in_disclosure_gutter`.
"""

DISCLOSURE_CONTAINERS = frozenset({"tree table", "tree"})
"""Views whose rows AT-SPI hit-tests too coarsely to name.

A point in a GTK3 tree row's disclosure gutter is answered with the *view* --
`tree table` -- rather than the row, so the click it belongs to has no name
and the generated script keeps a coordinate. Only these two roles are refined:
a plain `table` or `list` has no disclosure gutter, and walking one on every
press would be cost for nothing.
"""

_ROW_ROLES = frozenset({"table cell", "tree item", "list item", "table row"})
"""What a tree view's row is published as, across AT-SPI toolkits.

GTK3 answers `table cell` for the rows of a `tree table`; a toolkit that
publishes a real hierarchy answers `tree item`, and a flat view `list item`.
"""

DISCLOSURE_REACH = 400
"""How far right of a view's own edge a disclosure gutter can possibly be.

Every level of a tree indents its rows, so the triangle of a deep row sits
further in than the last one's: about 40px at the top level and 18px more per
level below it. This is the bound that keeps the child read
`_refine_disclosure` makes off the path of a press in the middle of a wide
view, where no row's triangle can be -- 20-odd levels deep, which is further
than a tree anyone drives by hand goes.
"""

DECORATION_SLACK = 40
"""Pixels outside a window's client rect still treated as that window's own.

pyguitest reports only the client rectangle (X11::GUITest's own contract,
kept deliberately thin since not every backend can even see decorations),
but a reparenting window manager draws the titlebar and borders -- where the
close/minimize/shade buttons live -- outside it. A click there falls
through plain bounding-box containment to whatever *other* window's rect
happens to occupy that screen pixel, which is nearly always something: a
decoration sits right at a window's edge. Measured live on xfwm4:
`_NET_FRAME_EXTENTS` of 29px (titlebar) and 5px (borders) for an ordinary
dialog; 40 gives headroom for taller themes without reaching far enough to
swallow a genuinely different window sitting flush against this one.
"""

MOTION_TRUST_SECONDS = 0.25
"""How long a recorded move takes the last window lookup on trust, in seconds.

A pointer crossing one window asks the same question hundreds of times a second
and a lookup costs a round trip per window on the desktop, so a move reuses the
last answer -- but "the point is still inside the rectangle that answer covered"
is not evidence the window is still the one *under* it. A window stacked on top
of the answered one covers the same point, and the moves that entered it would be
attributed to the window beneath for as long as the pointer stayed inside the
first one's rectangle: the whole of a menu or dialog drawn over a bigger window,
which is where a recording spends its time. So the answer expires, and is asked
for afresh at most this often -- a few lookups a second where there were hundreds
-- which bounds how long a stacking change can go unnoticed and how much a
recording pays to notice it.
"""


def _scope_phrase(windows: bool | None = None, macos: bool | None = None) -> str:
    """How to describe the set of windows this recording covers.

    "the recorded display" is an X11 idea; on a native Windows recording there
    is no display to name and the windows are the desktop's own. A Mac is the
    same answer for the same reason, and it is the one place this wording was
    still wrong after Windows was fixed: `AXUIElementCopyElementAtPosition`
    answers about the window server's desktop and `CGWindowList` lists it, with
    no X server anywhere in the question, so a note about "the recorded display"
    sent a Mac reader looking for a display that does not exist. `xrecord` *on*
    a Mac (XQuartz) is the recording there that really is of a display, which is
    why this asks the backend rather than the host.

    `windows` and `macos` are the recording's platform where the caller knows it
    from the capture backend rather than from the host -- see
    `DesktopResolver.windows` and `DesktopResolver.macos`. None asks about this
    machine, which is the right answer for a caller with no backend to ask.
    """
    on_windows = is_windows() if windows is None else windows
    on_macos = is_macos() if macos is None else macos
    if on_windows or on_macos:
        return "in this recording"
    return "on the recorded display"


_FRAME_WINDOW_CLASS = "applicationframewindow"
"""The window class `ApplicationFrameHost.exe` hosts every UWP toplevel in.

Lower case because window classes are compared case-insensitively, and this is
the form `_in_a_frame_host` compares against.
"""


def _missing_capability_hint(macos: bool) -> str:
    """What to add to "no element can be named" on a Mac, and nothing elsewhere.

    The base sentence names the missing capability, which is the whole story on
    Linux and Windows -- an older pyguitest, or a composition that lost the
    element half. On a Mac the likeliest cause is not the package at all: the
    Accessibility grant is per *process*, so a session without it still lists
    windows (that half is ungated) while every element question is refused. A
    reader told only about `ELEMENT_GEOMETRY` would go hunting for a backend
    that is working perfectly, so the note has to name the pane.
    """
    if not macos:
        return ""
    return (
        " -- on a Mac that is usually the Accessibility grant rather than the "
        "package: the window half needs no grant, so windows are still listed, "
        "and no element can be named until the program driving the recorder "
        "(the terminal, or python itself) is ticked in System Settings > "
        "Privacy & Security > Accessibility. `pyguitest --doctor` names it"
    )


def _in_a_frame_host(window: WindowRef) -> bool:
    """Whether this window is one of Windows' UWP frame hosts.

    `Window.app_id` carries the window *class* name on Windows rather than the
    desktop-file id it is on X11 (pyguitest's own win32 backend documents the
    difference), and every Store app's toplevel -- Calculator, the Store build
    of Notepad, anything installed from it -- is an `ApplicationFrameWindow`
    owned by `ApplicationFrameHost.exe`. That split is the one pid mismatch on
    this platform with a documented cause, and the class name is what lets a
    recording tell it from a stranger's element.
    """
    return window.app_id.strip().casefold() == _FRAME_WINDOW_CLASS


def _contains(
    geometry: tuple[int, int, int, int], extents: tuple[int, int, int, int]
) -> bool:
    """Whether an element's rectangle sits inside the window's, within slack.

    An element inside a window cannot be bigger than the window. When it is --
    extents of 1920x1080 reported for a widget in a 310x263 window, seen while
    recording a private X server next to a real desktop -- the two answers are
    describing different screens, and only one of them is the one being
    recorded.

    Shared by `DesktopResolver._fits` and `_fits_answer`, which are the two
    things a caller can want from the same check: "keep it unless it is
    impossible" and "keep it only if this corroborates it".
    """
    wx, wy, width, height = geometry
    ex, ey, ewidth, eheight = extents
    return (
        ex >= wx - EXTENTS_SLACK
        and ey >= wy - EXTENTS_SLACK
        and ex + ewidth <= wx + width + EXTENTS_SLACK
        and ey + eheight <= wy + height + EXTENTS_SLACK
    )


def _has_point(rect: tuple[int, int, int, int], x: int, y: int) -> bool:
    """Whether a rectangle contains a point."""
    left, top, width, height = rect
    return left <= x < left + width and top <= y < top + height


_UNPLACED = -(2**31)
"""The x and y AT-SPI reports for a widget that is not on screen: `G_MININT`."""


def _placed(rect: tuple[int, int, int, int]) -> bool:
    """Whether a rectangle says where a widget is, rather than that it is nowhere.

    Position is the signal and size is not. A closed menu's items report
    `(-2147483648, -2147483648, 1, 1)` in mate-calc and
    `(-2147483648, -2147483648, 233, 25)` in pluma -- the same items, the same
    sentinel, but pluma keeps their size. A test on size alone called nine
    closed items showing, and the popup logic built its bounds from them.
    """
    return rect[0] > _UNPLACED and rect[1] > _UNPLACED and rect[2] > 1 and rect[3] > 1


class _FocusUnreadable(Exception):
    """Keyboard focus was asked about and the question failed.

    Not the same as nothing having focus. What was typed may have gone into a
    password field, so a caller deciding whether to write it down has to treat
    the field as unknown rather than as ordinary.
    """


class _NoPopup:
    """The type of `_NO_POPUP`, so that answer can be told from the others."""


_NO_POPUP = _NoPopup()
"""`DesktopResolver._popup_at`'s answer for "no popup has a claim on this point",
which is a different answer from None ("a popup does, and nothing in it is here")."""


@dataclass(frozen=True)
class _Frozen:
    """A snapshot of one accessible, readable after the real one has gone.

    Everything naming this element needs -- the attributes `_describe_element`
    and `_ancestry` read -- plus the `expandable` that says a `menu item` opens
    a submenu, which `_remember_submenu` decides from before it pays for a live
    read. What UI Automation needs and AT-SPI does not: a closed popup menu's
    items stay in an AT-SPI tree, unplaced, but under UI Automation they are
    destroyed with the popup, so a remembered live item raised on the first
    read and the press that chose it came out as a bare coordinate.
    """

    role: str
    name: str
    description: str = ""
    pid: int | None = None
    actions: tuple[str, ...] = ()
    expanded: bool | None = None
    expandable: bool | None = None
    selectable: bool | None = None
    parent: _Frozen | None = None


def _freeze(element: Any, depth: int = MAX_DEPTH) -> _Frozen | None:
    """`element` and its ancestry as `_Frozen`, or None if it cannot be read."""
    if element is None or depth <= 0:
        return None
    try:
        return _Frozen(
            role=element.role,
            name=element.name or "",
            description=element.description or "",
            pid=element.pid,
            actions=tuple(element.actions or ()),
            expanded=element.expanded,
            # Read leniently, unlike its neighbours: an element that does not
            # publish the property cannot expand, and "not an opener" is a
            # better answer than losing the whole snapshot to the guard below.
            expandable=getattr(element, "expandable", None),
            selectable=element.selectable,
            parent=_freeze(element.parent, depth - 1),
        )
    except Exception:  # noqa: BLE001 - an element going stale mid-read is ordinary
        return None


@dataclass(frozen=True)
class _Lookup:
    """What one window lookup answered, and when, for a recorded move to reuse."""

    screen: int
    window: Any
    """The pyguitest window that was under the point, or None if nothing was.

    A miss is remembered as well as a hit, for the same interval. A pointer
    crossing bare desktop is the common case a hit-only cache did nothing for,
    and a miss is the expensive answer: the whole lookup, and then the same
    lookup again for the settle-and-retry a click gets.
    """

    at: float

    described: WindowRef | None = None
    """The snapshot `_describe` took when this lookup was made, geometry
    included -- what `_recent_window` answers motion from while the lookup
    is fresh. Re-describing per move was a live `session.geometry()` call
    per pointer event, and on KDE that call is a `kdotool` subprocess
    (fork+exec plus KWin's D-Bus scripting round trip, ~50-200ms): 125Hz
    motion generated roughly ten times real-time work, the very fell-N-
    seconds-behind failure the motion cache was added for. The staleness
    this accepts is bounded by the same `MOTION_TRUST_SECONDS` the cache
    already accepts for stacking: a window moved mid-motion is rendered
    against an origin up to a quarter second old, until the next refresh
    reads it again."""


@dataclass(frozen=True)
class _SeenToplevel:
    """A transient toplevel the resolver has looked at, and where it was.

    The memory `_transient_over` reads: a dialog that was over a point a moment
    ago is the one thing that says a later element named at that same point --
    cleanly, by a hit test that agrees with the window under it -- may be the
    wrong answer, because the click that dismissed it is always consumed after
    it has gone.
    """

    name: str
    rect: tuple[int, int, int, int]
    at: float


@dataclass(frozen=True)
class Observation:
    """What was under a point, and what it read at that moment.

    Separate from `Target` because the state here is only ever wanted when a
    check is being recorded. Reading an element's text costs a round trip to
    the application over the accessibility bus, and doing that on every click
    -- for a value nothing would use -- would put that cost in the path of
    every event the recorder sees.
    """

    target: Target
    text: str | None = None
    checked: bool | None = None
    checkable: bool = False


@runtime_checkable
class ContextResolver(Protocol):
    """Answers what a screen coordinate points at."""

    def resolve(
        self,
        x: int,
        y: int,
        screen: int = 0,
        when: float | None = None,
        *,
        spend: bool = True,
    ) -> Target:
        """Return the target at this point, with whatever context is available.

        `when` is the capture-clock timestamp of the event being resolved,
        used only by a resolver that reads a time-stamped side channel (the
        native-Wayland effect log) to name a click; ignored otherwise.

        `spend` says whether this point was *pressed*. It is the one question
        an open popup's remembered layout turns on -- see
        `DesktopResolver._popup_at` -- and the default is the press this method
        was written for. Every caller resolving a point nothing was pressed at
        (a scroll, a typed run's pointer fallback) must pass False, or the menu
        a later click chooses from is forgotten before that click arrives.
        """

    def resolve_window(self, x: int, y: int, screen: int = 0) -> Target:
        """Return the target at this point with no element looked up.

        For events whose element is never read: a pointer move is rendered as a
        coordinate and the origin of the window it was in, and nothing else, so
        the element half of `resolve` is a cost with no buyer -- and it is the
        expensive half, an accessibility hit-test rather than a window list
        lookup. `record_motion` would pay it once per motion event.
        """

    def inspect(self, x: int, y: int, screen: int = 0) -> Observation:
        """Return the target at this point along with what it currently reads."""

    def focused(self) -> Target | None:
        """Return the element holding keyboard focus, where that is knowable.

        Raises `_FocusUnreadable` where it was asked and the read failed.
        """

    def prime(self) -> None:
        """Note what is already open, before any of it has reacted to input."""

    def close(self) -> None:
        """Release anything held open."""

    # -- the effect surface -------------------------------------------------
    #
    # Declared here rather than feature-sniffed: the normalizer used to
    # probe five of these by getattr at seven sites, so one misspelled
    # sniff string or a resolver-side rename silently disabled the
    # deferred-effect pass -- attribute_effect_final gates native-Wayland
    # click naming at three of them -- with no warning anywhere (contrast
    # _can_resolve_elements, which warns on every degradation). And the
    # sniffs could drift out of step, half-applying the pipeline: a
    # resolver implementing attribute_effect_final but not
    # effect_attribution_stands passed some gates and failed others. On the
    # protocol, a resolver that misses one fails its structural check and
    # every type check at once, and the one honest capability question is
    # `names_clicks_from_effects`.

    def names_clicks_from_effects(self) -> bool:
        """Whether an effect log is live behind this resolver.

        The one gate for the deferred-effect pass: False means queueing
        clicks for `attribute_effect_final` is a no-op, so the normalizer
        queues none.
        """

    def resolve_hover(
        self, x: int, y: int, screen: int = 0, when: float | None = None
    ) -> Target:
        """`resolve`, for a place the pointer rested rather than pressed.

        The same answer, except it must not use up an open popup's
        remembered layout -- see `DesktopResolver.resolve_hover`.
        """

    def effect_attribution_stands(self, when: float, until: float | None) -> bool:
        """Whether the name given live for the press at `when` still stands."""

    def effect_selection_stands(self, when: float, until: float | None) -> bool:
        """Whether the selection evidence for the press at `when` still stands."""

    def attribute_effect_final(
        self,
        when: float,
        title: str,
        *,
        until: float | None = None,
        element: ElementRef | None = None,
        pid: int | None = None,
    ) -> ElementRef | None:
        """Name a click from the complete effect log, after capture, or None."""

    def element_text(self, target: Target) -> str | None:
        """What the element `target` names reads right now, or None."""


@dataclass
class NullResolver:
    """Resolves to bare coordinates. The floor every other resolver falls back to."""

    def resolve(
        self,
        x: int,
        y: int,
        screen: int = 0,
        when: float | None = None,  # noqa: ARG002 - protocol arg; this floor has no use for it
        *,
        spend: bool = True,  # noqa: ARG002 - protocol arg; nothing here is spent
    ) -> Target:
        """Return the point with no context attached."""
        return Target(x=x, y=y, screen=screen)

    def resolve_window(self, x: int, y: int, screen: int = 0) -> Target:
        """Return the point with no context attached; this floor has no windows."""
        return Target(x=x, y=y, screen=screen)

    def inspect(self, x: int, y: int, screen: int = 0) -> Observation:
        """Return the bare point; there is nothing here to read a state off."""
        return Observation(target=self.resolve(x, y, screen))

    def focused(self) -> Target | None:
        """Nothing here knows what has focus."""
        return None

    def prime(self) -> None:
        """Nothing here has windows to note."""

    def close(self) -> None:
        """Nothing is held open."""

    def names_clicks_from_effects(self) -> bool:
        """No effect log behind this floor, so nothing to defer clicks for."""
        return False

    def resolve_hover(
        self,
        x: int,
        y: int,
        screen: int = 0,
        when: float | None = None,  # noqa: ARG002 - protocol arg; nothing to read
    ) -> Target:
        """A rest resolves exactly as a press here: a bare point."""
        return Target(x=x, y=y, screen=screen)

    def effect_attribution_stands(
        self,
        when: float,  # noqa: ARG002 - protocol arg
        until: float | None,  # noqa: ARG002 - protocol arg
    ) -> bool:
        """Vacuously true: this floor never named anything to revoke."""
        return True

    def effect_selection_stands(
        self,
        when: float,  # noqa: ARG002 - protocol arg
        until: float | None,  # noqa: ARG002 - protocol arg
    ) -> bool:
        """Vacuously true, for effect_attribution_stands' reason."""
        return True

    def attribute_effect_final(
        self,
        when: float,  # noqa: ARG002 - protocol arg
        title: str,  # noqa: ARG002 - protocol arg
        *,
        until: float | None = None,  # noqa: ARG002 - protocol arg
        element: ElementRef | None = None,  # noqa: ARG002 - protocol arg
        pid: int | None = None,  # noqa: ARG002 - protocol arg
    ) -> ElementRef | None:
        """No effect log, no name to give."""
        return None

    def element_text(self, target: Target) -> str | None:  # noqa: ARG002 - protocol arg
        """Nothing here can read a field."""
        return None


def _overlap(
    one: tuple[int, int, int, int] | None, other: tuple[int, int, int, int]
) -> bool:
    """Whether two rectangles share any area. True where one is unknown."""
    if one is None:
        return True
    ax, ay, awidth, aheight = one
    bx, by, bwidth, bheight = other
    return (
        ax < bx + bwidth
        and bx < ax + awidth
        and ay < by + bheight
        and by < ay + aheight
    )


@dataclass
class _Identity:
    """One live window's identity, held steady while its title moves."""

    app_id: str
    title: str
    """The *first* title this window was seen with -- see `_identify`."""

    titles: set[str] = field(default_factory=set)
    """Every title it has had, which is what the accessible tree knows it by."""

    renames: list[tuple[float, str]] = field(default_factory=list)
    """When each title was first seen after the one before it, oldest first."""

    stable: bool = True
    app_id_ambiguous: bool = False
    """Whether another window open at the moment this was identified shared
    this app_id -- see `_app_id_ambiguous`."""

    pid: int | None = None
    """The process that owned the window when it was first identified.

    What tells a recycled handle from a retitled window -- see `_identify`:
    pyguitest's own `Window` contract says a handle may be reused once a
    window closes, so the cache key alone cannot promise the entry still
    describes the same window. None where the backend publishes no pid
    (COSMIC), where the recycle stays undetectable and the old
    behaviour stands."""


@dataclass
class DesktopResolver:
    """Resolves against the live desktop, through pyguitest and its elements.

    One pyguitest session answers both halves of a click, and the accessibility
    API behind the element half is the one this recording's platform publishes
    to: AT-SPI on Linux, UI Automation on Windows, the Accessibility API on
    macOS. Everything above this class in the file is that shape -- what
    "corroborated" means differs per platform, and the wrong-platform answer is
    a refusal of every good element on the desktop.

    `ignore_pids` keeps the recorder out of its own recording: the recorder's
    window is on the same desktop, appears in the same window list, and would
    otherwise be resolved as the target of every click aimed at its own
    controls.
    """

    session: Any = None
    elements: bool = True
    resolve_windows: bool = True
    """Whether a resolved point may carry a window at all.

    Independent of `session`/`elements`: on most platforms a session composed
    without the window half simply cannot answer `WINDOW_AT_POINT`, so this
    stays a no-op there. macOS composes one backend for both halves, and that
    backend answers window queries regardless -- so with `elements` left on,
    turning `window_context` off changed nothing there until this existed,
    confirmed live: every click still carried a window. See `_window`, the one
    place this is read.
    """
    ignore_pids: set[int] = field(default_factory=set)
    windows: bool | None = None
    """Whether this recording is of a native Windows desktop. None asks the host.

    The recording's platform and not the machine's: Windows can run an X server
    (Xming, VcXsrv, WSLg), where `backend = "xrecord"` records X clients whose
    windows, elements and pids are all X11's to interpret. `Recorder` passes
    the answer its capture backend gives -- see `recorder._windows_desktop` --
    and None keeps every other caller on the host answer this used to read.
    """

    macos: bool | None = None
    """Whether this recording is of a Mac's own desktop. None asks the host.

    The same question as `windows`, asked for the same reason: a Mac runs X
    servers too (XQuartz), where `backend = "xrecord"` records the X clients
    drawn into one of them and nothing else -- no menu bar, no Dock, no native
    application, all of which the Accessibility API would otherwise answer
    about. On a Mac the grant is also what decides how much of this class
    works at all: without Accessibility the window half still answers
    (`WINDOW_LIST` and `WINDOW_AT_POINT` are ungated) while no element can be
    named, which `_can_resolve_elements` reports in macOS's own terms.

    Read through `_on_macos`, which falls back to the host when this is None.
    """

    wayland: bool = False
    """Whether this recording is of a native Wayland desktop (the evdev backend).

    Set by `Recorder` from its capture backend (`_on_wayland`), off everywhere
    else. On native Wayland a toolkit reports its widgets' AT-SPI extents in
    *window* coordinates, so a screen-coordinate hit test (`element_at`) cannot
    be trusted to name the widget under a click -- pyguitest's own documented
    geometry caveat. This turns on a focus-based fallback for clicks the
    coordinate path could not name: a click on a focusable widget leaves it
    holding keyboard focus, and `focused()` names widgets without coordinates
    at all. It only ever *adds* a name where there would otherwise be a bare
    coordinate, and only for this backend, so no other platform changes.
    """

    effects: AtspiEffectLog | None = None
    """A live AT-SPI effect log, set by `Recorder` on native Wayland only.

    What names a click the coordinate path and focus both could not: a tab,
    combo, list item or menu item publishes an AT-SPI event when it is chosen,
    and that event's source is the widget. See `_effect_element_in`. Absent
    everywhere else, so the effect path never runs off native Wayland.
    """

    _identity: dict[Any, _Identity] = field(default_factory=dict, init=False)
    _resolves_elements: bool = field(default=False, init=False)
    _dispatch_depth: int = field(default=0, init=False)
    """How many times this resolver currently holds the effect log's dispatch
    lock -- see `_dispatching` and `_dispatch_released`."""
    _warned: list[str] = field(default_factory=list, init=False)
    _warned_about: set[str] = field(default_factory=set, init=False)
    _scaled: bool = field(default=False, init=False)
    _motion_cache: _Lookup | None = field(default=None, init=False)
    """The last window lookup, for a recorded move to reuse while it is fresh --
    see `_recent_lookup`. Set by `_window`, so a click leaves the motion path a
    warm answer behind it."""
    _menu_owner: Any = field(default=None, init=False)
    """The live menu or drop-down the pointer was last resolved to, whose popup a
    later point may be inside. See `_popup_at`."""
    _transient: list[_SeenToplevel] = field(default_factory=list, init=False)
    """The transient toplevels seen over a point lately -- see `_transient_over`.

    The dialog counterpart of `_popup_layout`, and it exists for the same
    reason that does: by the time a press is consumed, the thing it landed in
    has usually closed. A popup's items can be remembered one by one because
    the resolver watched the popup open; a dialog is an ordinary toplevel that
    nothing was watching, so what is kept is only where it was.
    """
    _popup_layout: list[tuple[Any, tuple[int, int, int, int], str]] | None = field(
        default=None, init=False
    )
    """The popup's items -- live element, rectangle, role -- as last seen open.
    Kept because by the time a press is consumed the popup it landed in has
    usually closed, and a closed item has no rectangle."""
    _popup_seen: float = field(default=0.0, init=False)
    """When `_popup_layout` was last seen open, on `_now`'s clock."""
    _open_drop_down: tuple[Any, Any] | None = field(default=None, init=False)
    """The combo box the last press opened, as its process and rectangle, or
    `SOME_DROP_DOWN` -- see `_past_a_drop_down`. Windows only. Not the element
    itself, because two reads of one control do not compare equal."""
    _spending: bool = field(default=True, init=False)
    """Whether the resolve in progress is a press -- see `resolve_hover`. Carried
    here rather than passed down because `_element` is a seam callers replace,
    and its two-argument shape is part of that."""
    _from_popup: bool = field(default=False, init=False)
    """Whether the element the resolve in progress found came out of an open
    popup. Carried the same way, and for the same reason, as `_spending`; read
    by `_other_toplevel_of`, which must not treat a popup item as belonging to
    the wrong window."""
    _dismissed_dialog: bool = field(default=False, init=False)
    """Whether `_coordinate_element` refused this point because a dialog that
    covered it has since gone -- `_transient_over`'s rejection, which is a
    different kind of `None` from an ordinary coordinate miss.

    Carried the same way as `_from_popup`, and read in `_resolve` so the
    native-Wayland effect/focus fallbacks are *not* run for it: those name a
    press from what the toolkit published, and on a dialog dismissal what the
    parent still publishes is the very button under the gone dialog -- the
    attribution this refusal exists to prevent. An ordinary miss keeps both
    fallbacks; only a dialog dismissal skips them and keeps its coordinate."""
    _click_pid: int | None = field(default=None, init=False)
    """The process of the window the resolve in progress landed in, carried the
    same way as `_spending` so `_live_at` can scope a native-Wayland
    coordinate lookup to it. `element_at` is refused on pure Wayland unscoped,
    but answers when scoped to one already-placed window's process -- the one
    thing that makes a click nameable by coordinate there. None off Wayland and
    where the window backend publishes no pid."""
    _live_window: Any = field(default=None, init=False)
    """The live pyguitest Window the resolve in progress landed in.

    Carried the same way as `_click_pid`, and for `_pid_from_tree` alone:
    the `WindowRef` that leaves `_describe` is the *recording's* identity
    (first title seen, no handle), which is the right thing to replay
    against and the wrong thing to look a live tree up by."""
    _pid_miss_until: dict[Any, float] = field(default_factory=dict, init=False)
    """Backend window handle -> when another tree sweep for it is worth making.

    The companion to `_pid_by_handle`, and the reason is cost. That cache
    holds only successes, so every window the sweep cannot resolve -- no
    frame carrying its caption, two frames carrying it, or a role query that
    could not be read -- was swept for again on *every* call, and `_resolve`
    runs for hovers and `inspect` as well as presses. One sweep is up to
    `len(WINDOW_ROLES)` whole-desktop `session.elements(role=...)` queries
    over AT-SPI, which is the same shape of per-event accessibility cost
    `resolve_keyboard` records at ~1.2 s a key and 225 s of accumulated lag;
    a queue that falls behind makes later text runs fail closed. An
    application that publishes no frame at all on KWin or COSMIC -- Electron,
    say -- would have paid it on every click.

    Expiring rather than permanent, because a miss is not a fact about the
    window: a frame can appear a moment later, as an application finishes
    starting. `_PID_MISS_TTL` is short enough that a window becoming
    resolvable is picked up almost at once, and long enough that a burst of
    events costs one sweep rather than one each."""
    _pid_by_handle: dict[Any, int] = field(default_factory=dict, init=False)
    """Backend window handle -> the pid its accessible frame reports.

    The fallback behind `_click_pid` on a window backend that publishes no
    pid. COSMIC's toplevel protocol is one, and kdotool's was another until
    pyguitest 0.40.0, so a click there was nameable by coordinate on neither.
    AT-SPI's own
    `pid` does not come from the window backend -- it is
    `get_process_id()` on the accessible node -- so the tree can answer where
    the compositor will not. **Measured 2026-12-17 on both**: the frame
    matching the window's caption reported the application's real pid, and
    `element_at` scoped to it then answered at 3 of 3 points inside the
    window where the unscoped call raised CapabilityUnsupported every time.

    Keyed on the **handle**, not the caption, and only ever holding a
    definite answer. Keyed on the caption it would outlive the window that
    earned it: once a pid owned "Example", a click in a *different* window
    that later took that caption would be scoped to the first process and
    the ambiguity check would never run again. A handle names one window for
    its lifetime and a window's pid cannot change, so a hit is safe to keep;
    a different window simply misses and sweeps afresh.

    Misses and failures are deliberately **not** cached. A frame that
    registers after the first lookup must become nameable, and a transient
    read failure must not become a permanent refusal. The sweep it saves is
    the common success case, which is the expensive one worth saving."""
    _bus_pid_of: dict[int, int] = field(default_factory=dict, init=False)
    """A sandboxed application's own pid -> the pid its elements carry.

    A Flatpak application reaches the accessibility bus through an
    `xdg-dbus-proxy`, and the bus answers for whoever holds the connection:
    every element of the application carries the *proxy's* pid, while the
    window belongs to the application's own. Measured on KDE with
    org.gnome.Calculator from Flathub (window 597758, elements 597751), where
    comparing the two refused every widget in it. Learned per application
    from the frame carrying the window's caption, and read through
    `_publishes` and `_bus_pid`.

    Learned only on Wayland sessions, by the gate in `_resolve_unlocked` --
    the CHANGELOG scopes the repair there deliberately ("On X11 nothing has
    changed"): an X11 Flatpak window's `_NET_WM_PID` can be the in-sandbox
    namespace pid, which `_in_flatpak`'s /proc read cannot even recognize,
    so an X11 session keeps the plain pid comparison and a sandboxed
    application's clicks there stay coordinate-named."""
    _bus_pid_miss_until: dict[int, float] = field(default_factory=dict, init=False)
    """Application pid -> when another `_learn_bus_pid` walk is worth making.

    `_pid_miss_until`'s shape, for the same per-event cost -- see
    `_learn_bus_pid`'s docstring."""
    _element_at_scopes: bool = field(default=False, init=False)
    """Whether the session's `element_at` accepts a `pid` scope -- pyguitest
    from the release that added it. Decided once, since the session does not
    change under a resolver."""
    _effect_named: dict[float, float] = field(default_factory=dict, init=False)
    """Press stamp -> stamp of the effect `_effect_element_in` named it from.

    The live path names a press from the earliest effect after it, and at
    that moment nothing says whether the user's *next* press came first: the
    effect may be the next press's reaction, read because the live wait
    outlasted the gap between the two. Kept so `effect_attribution_stands`
    can answer once the next press is known; an entry is consumed by that
    question, so this holds only the presses still awaiting their bound."""
    _pressed_in: dict[float, _Identity] = field(default_factory=dict, init=False)
    """Press stamp -> the window it landed in, for `attribute_effect_final`.

    That pass is given a title and a process, which two windows of one
    application can share."""
    _effect_selected: dict[float, float] = field(default_factory=dict, init=False)
    """Press stamp -> stamp of the *selection* the live name was marked
    selectable by, where one was found.

    The other half of the record above, and a different question: `nearest`
    folds a widget's selection onto its own earlier focus effect, so a name
    can be this press's by the focus effect's stamp while the selection it
    was marked selectable by fired later -- after the user's next input,
    which makes that selection the next input's. Kept apart so
    `effect_selection_stands` can drop the claim of selection without
    costing the press the widget it really did focus. Consumed by that
    question, like the one above and independently of it."""

    def __post_init__(self) -> None:
        """Add this process and its terminal to the ignore set."""
        self.ignore_pids.add(os.getpid())
        self.ignore_pids.update(self._own_terminal_pids())
        self._scaled = self._any_screen_scaled()
        self._bridge_disabled = False
        self._resolves_elements = self.elements and self._can_resolve_elements()
        self._element_at_scopes = self._element_at_takes_pid()

    def _element_at_takes_pid(self) -> bool:
        """Whether `session.element_at` accepts the `pid` scope.

        Older pyguitest has only the two-argument form, which refuses a pure
        Wayland coordinate lookup outright -- so there the click falls to the
        effect log exactly as before, no worse than it was. A probe, not a
        version compare, because the signature is the thing actually depended
        on. No session (a bare resolver, a test double) scopes nothing.
        """
        session = getattr(self, "session", None)
        if session is None:
            return False
        try:
            import inspect as _inspect

            return "pid" in _inspect.signature(session.element_at).parameters
        except Exception:  # noqa: BLE001 - an unintrospectable seam scopes nothing
            return False

    def _on_windows(self) -> bool:
        """Whether this recording is of a native Windows desktop."""
        return is_windows() if self.windows is None else self.windows

    def _on_macos(self) -> bool:
        """Whether this recording is of a Mac's own desktop."""
        return is_macos() if self.macos is None else self.macos

    def _atspi(self) -> bool:
        """Whether this recording's accessible tree is AT-SPI's.

        True on Linux and nowhere else, where the two notes that ask this name
        machinery only Linux has: `org.a11y.Status.IsEnabled` on the
        accessibility bus, and `NO_AT_BRIDGE` in the environment. Windows
        publishes to UI Automation and a Mac to the Accessibility API, and on
        neither is there a bus signal or an environment variable to read --
        saying otherwise is the same failure as naming `$DISPLAY` at a Mac
        reader. See `_warn_if_chromium_invisible` and
        `_warn_if_bridge_disabled`, the two callers.
        """
        return not (self._on_windows() or self._on_macos())

    def _session_type(self) -> str:
        """This recording's platform in the vocabulary `platforms` reads.

        `platforms.is_windows(session_type)` takes the text
        `Environment.session_type` stores -- the `str()` of a pyguitest
        `SessionType` -- and looks for the member name inside it. Built from
        the backend here instead, because the recording whose header this
        wording ends up in has not been written yet at this point, and macOS is
        built the same way so that `foreign_element_reason` and
        `foreign_focus_reason` can answer in that platform's terms.
        """
        if self._on_windows():
            return "WIN32"
        if self._on_macos():
            return "DARWIN"
        return "X11"

    def _own_terminal_pids(self) -> set[int]:
        """The window-owning process the recorder is being driven from, if any.

        `os.getpid()` alone is not the recorder's footprint on the desktop.
        The recorder has no window of its own -- it runs in a terminal, and
        it is that *terminal's* pid the window carries -- so ignoring only
        this process leaves the window it is being driven from looking like
        an ordinary application to record.

        Seen live on KDE: typing into GTK4's Text Editor was attributed to
        the Konsole the recorder was running in, because AT-SPI named a
        focused text field owned by that terminal and `_window_owning` was
        happy to match it. The recording then waited for a window titled
        after that terminal's foreground process -- `pyguitest-recorder`
        while recording, `python3` while replaying -- so it matched nothing
        and the replay aborted on a window the typing never needed.

        Stops at the *first* ancestor that owns a window, which is the
        terminal, rather than ignoring the whole ancestry: walk far enough up
        and a desktop-launched chain reaches the session's own shell, and
        ignoring `plasmashell`/`gnome-shell` would blind the recorder to the
        panels and menus it most needs to see. An ancestry with no
        window-owning process in it -- the recorder driven over SSH, say --
        contributes nothing.

        On Windows the console's own window is found directly too, by asking
        Windows which window hosts this process's console -- see
        `_console_owner_pid` -- and it counts only if that process owns a
        window this session lists, exactly as an ancestor must.
        """
        if self.session is None:
            return set()
        try:
            owners = {window.pid for window in self.session.windows() if window.pid}
        except Exception:  # noqa: BLE001 - no window list is no terminal to find
            return set()
        found: set[int] = set()
        for pid in _ancestor_pids():
            if pid in owners:
                found.add(pid)
                break
        # Asked of Windows as well, because the terminal is not always an
        # ancestor there: a console started from the shell (Win+R `cmd`, a
        # double-clicked script) is handed to Windows Terminal, which is
        # launched by the system rather than by the process that asked for it.
        # Its window then belongs to a process whose parent is `svchost`, so the
        # walk above never meets it -- and the recorder recorded its own console.
        console = _console_owner_pid()
        if console is not None and console in owners:
            found.add(console)
        return found

    def _can_resolve_elements(self) -> bool:
        """Whether this session can name what is under a point, and say so.

        Two questions, both of which have been answered wrongly here before.
        The capability is the version check as well as the feature check: a
        pyguitest without ELEMENT_GEOMETRY does not declare it, so an older
        one degrades to coordinates rather than raising AttributeError at
        the first click.

        The second is liveness. An accessibility bus can be reachable while
        its registry is dead, and every call then answers emptily rather
        than failing -- so this reads the tree once before believing it. A
        childless desktop is *not* a failure: applications register when
        they start, which may well be after a recording begins.
        """
        if self.session is None:
            self._warn(
                "element resolution off: no pyguitest session to ask; clicks "
                "carry coordinates and no element"
            )
            return False
        if "ELEMENT_GEOMETRY" not in {c.name for c in self.session.capabilities}:
            self._warn(
                "element resolution off: this session does not provide "
                "ELEMENT_GEOMETRY, so nothing can say what is under a point"
                + _missing_capability_hint(self._on_macos())
            )
            return False
        try:
            len(self.session.root_element().children)
        except Exception as exc:  # noqa: BLE001 - any failure is the same answer
            self._warn(f"element resolution off: the accessible tree ({exc})")
            return False
        self._warn_if_chromium_invisible()
        self._warn_if_bridge_disabled()
        return True

    def _warn_if_chromium_invisible(self) -> None:
        """Note the one case element resolution stays partly blind.

        Chromium -- and so Electron, VS Code, Slack and the rest -- builds
        no accessible tree at all until something announces that an
        assistive technology is running, which on Linux means
        `org.a11y.Status.IsEnabled`. Element resolution is otherwise
        working here (`_can_resolve_elements` already returned true by the
        time this runs), so a click on a GTK or Qt window resolves fine
        while one on a Chromium window silently finds no element -- which
        without this note reads as a resolver bug rather than the known,
        diagnosable gap it is. See pyguitest's own
        `assistive_technology_enabled` for the measurement this reports.

        Linux only -- see `_atspi`. On Windows and macOS this signal does not
        exist, and a note about a bus that is not on the machine is worse than
        the silence it replaced.
        """
        if not self._atspi():
            return
        try:
            from pyguitest.session import assistive_technology_enabled
        except ImportError:
            return
        if assistive_technology_enabled() is False:
            self._warn(
                "Chromium and Electron windows (VS Code, Slack, and the "
                "rest) will resolve to no element: org.a11y.Status.IsEnabled "
                "is false, so they never register with the accessible tree "
                "at all, even though other windows resolve normally"
            )

    def _warn_if_bridge_disabled(self) -> None:
        """Note that GTK3 and Qt will publish nothing, whatever the bus says.

        `NO_AT_BRIDGE=1` stops GTK3 and Qt registering with the accessibility
        bus at startup, so every window of such an application is absent from
        the tree -- with no error, and with the bus and the tree both
        perfectly healthy. Shells, containers, IDE terminals and tool runners
        export it to silence GTK's "couldn't connect to accessibility bus"
        warning, and an application launched from such a shell to be recorded
        inherits it.

        Worth a note of its own rather than leaving it to
        `_can_resolve_elements`, because that probe cannot see it: the
        desktop's own components registered when the session started, long
        before any of this was in anyone's environment, so the tree has
        children and the probe passes -- while the one application the
        recording is *of* publishes nothing. Found live on a MATE session
        where `--doctor` answered "ready to record, and clicks will be named"
        and a mate-calc launched from that same environment never appeared in
        the tree at all. pyguitest's own `doctor` reports this; this is the
        matching note on the recorder's side, and on every recording made in
        such a session.

        GTK4 ignores the variable, which is what makes the failure look
        selective rather than total, and so harder to recognise.

        Linux only, like `_warn_if_chromium_invisible` -- see `_atspi`. It is a
        GTK and Qt variable read by their AT-SPI bridges, so on Windows and
        macOS there is nothing for it to do.
        """
        if not self._atspi():
            return
        if os.environ.get("NO_AT_BRIDGE", "") not in ("", "0"):
            self._bridge_disabled = True
            self._warn(
                "NO_AT_BRIDGE is set in this environment: any GTK3 or Qt "
                "application that inherits it never registers with the "
                "accessibility bus, so its clicks resolve to coordinates and "
                "no element however healthy the bus looks -- unset it for the "
                "process that launches the application being recorded (GTK4 "
                "ignores it, so the gap looks selective)"
            )

    def _any_screen_scaled(self) -> bool:
        """Whether any screen is scaled, which makes extents incomparable.

        Never asked on a Mac, where the answer is False rather than a
        measurement. `Screen.scale` is pixels over DPI-96 wherever a backend
        reports it, and on macOS that is a property of the panel rather than a
        statement about coordinates -- the live virtual display this was checked
        on answered 0.75. What this method is asking is whether the
        accessibility API's rectangles and the capture backend's coordinates
        are in the same units, and on a Mac they are: AX reports points, the
        event tap reports points, `CGWindowList` reports points. Reading the DPI
        convention as a unit mismatch would switch off every containment check
        (`_covers`, `_fits`, `_fits_answer`) on every Mac for nothing, which is
        the opposite of what they are for.
        """
        if self._on_macos():
            return False
        if self.session is None:
            return False
        try:
            return any(float(screen.scale) != 1.0 for screen in self.session.screens())
        except Exception:  # noqa: BLE001 - no screen info is not a scaled screen
            return False

    @property
    def warnings(self) -> list[str]:
        """Anything that degraded, for the recording's environment block."""
        return list(self._warned)

    @property
    def resolves_elements(self) -> bool:
        """Whether clicks will carry a named element rather than a coordinate."""
        return self._resolves_elements

    @property
    def bridge_disabled(self) -> bool:
        """Whether element resolution works but GTK3 and Qt will publish nothing.

        Not the same question as `resolves_elements`, and the reason both
        exist: the tree is reachable and has the desktop's own components in
        it, so resolution genuinely is available -- while the application
        about to be recorded, launched from this same environment, will not
        be in it. See `_warn_if_bridge_disabled`.
        """
        return self._bridge_disabled

    @contextlib.contextmanager
    def _dispatching(self) -> Iterator[None]:
        """Hold the effect log's dispatch lock, where there is a log to contend with.

        libatspi dispatches this resolver's *synchronous* calls on the default
        `GMainContext`, and on native Wayland `AtspiEffectLog` pumps that same
        context from a worker thread. Two threads inside one D-Bus connection
        is not a thing to interleave: measured 2026-12-19, it cost 15.1s on the
        first AT-SPI call on COSMIC and aborted the process on GNOME
        (`free(): invalid next size`). The lock is how the pump and this take
        turns instead -- see `AtspiEffectLog`'s module docstring.

        **The rule is one per public entry point, not one per call.** Drawn at
        the boundary because the private helpers underneath reach the session
        from two dozen places, and a rule about *calls* could not be audited;
        the lock is reentrant so the entry points may call one another. The
        full set, which is what an audit checks against:

        - `_resolve`, covering `resolve`, `resolve_hover` and the non-Wayland
          half of `resolve_keyboard`, which all reach the tree through it;
        - `resolve_keyboard`'s Wayland branch, which does not;
        - `inspect` and `element_text`, both of which re-read the live tree;
        - `resolve_window`, the per-motion path;
        - `popup_dismissed_by`, which reads the live popup;
        - `focused`, via `_focused_locked` so the whole body is inside it;
        - `prime`, which reads the tree once per open window at start-up;
        - `attribute_effect_final`.

        Counting them is the point: the first version of this fix named five
        and `element_text`/`popup_dismissed_by` were missed, because the audit
        behind it grepped for direct `self.session.` calls and those two reach
        it through helpers.

        `attribute_effect_final` is the one that is easy to miss and was
        missed in the first version of this fix: it runs after capture has
        ended, where the log is still open and still pumping.

        A null context off native Wayland, where no log is created: there is
        no second dispatcher there, so the hot path pays nothing for a problem
        it does not have -- which is also why this is cheap enough to take on
        `resolve_window`, the per-motion path.

        **The depth is tracked so `_dispatch_released` can hand the lock
        back.** One place has to: an entry point that *waits for an effect*
        holds the very lock the pump needs to deliver one, and the lock being
        reentrant is no help -- the pump is another thread. Counted rather
        than assumed, because the entry points call one another and nothing
        here should depend on which one got there first.

        Single-consumer by assumption, like the rest of this class: the
        recorder resolves on one thread and the depth is per-resolver, not
        per-thread.
        """
        effects = self.effects
        if effects is None:
            yield
            return
        lock = effects.dispatch_lock
        lock.acquire()
        self._dispatch_depth += 1
        try:
            yield
        finally:
            self._dispatch_depth -= 1
            # Suppressed, and not because the accounting is expected to be
            # wrong. `KeyboardInterrupt` is delivered between bytecodes, so no
            # pure-Python counter can be perfectly atomic with the lock it
            # describes; `_dispatch_released` closes every window it can, and
            # this makes the residue harmless. The failure being prevented is
            # specific and was reported twice on PR #84: a `RuntimeError:
            # cannot release un-acquired lock` raised *here*, on the way out
            # of an interrupted resolve, replaces the `KeyboardInterrupt` the
            # command line catches -- and the recording that interrupt was
            # trying to save is lost to a lock-accounting error. A leaked hold
            # costs the effect pump its next slices; a replaced exception
            # costs the whole recording.
            with contextlib.suppress(RuntimeError):
                lock.release()

    @contextlib.contextmanager
    def _dispatch_released(self) -> Iterator[None]:
        """Hand the dispatch lock back for the body, then take it again.

        For waiting, and only for waiting. `_effect_element_in` polls the log
        for an effect that has not arrived yet, and the thing that would make
        it arrive is the pump -- which cannot run while this resolver holds
        the lock. Sleeping inside the lock therefore guaranteed the wait could
        only ever time out: every effect it was waiting for was behind the
        lock it was holding. Found by CodeRabbit on the first version of this
        fix, which had the sleep inside the locked region.

        Releases the whole depth and restores it, because an entry point may
        have been reached through another one. A no-op where nothing is held
        or no log exists.

        **The depth is restored one acquisition at a time, and an interrupt
        cannot leave it lying.** `KeyboardInterrupt` can land between two
        `acquire()` calls here, and a version that set the depth back in one
        assignment after the loop left it at zero with some holds already
        retaken: the enclosing `_dispatching()` then released a lock it did
        not own, and the `RuntimeError: cannot release un-acquired lock` that
        raised *replaced* the interrupt. The command line catches
        `KeyboardInterrupt` and not that, so Ctrl-C in this narrow window cost
        the whole recording it was trying to save. Reported by CodeRabbit on
        PR #84.

        So each successful acquisition is counted as it happens, and a second
        interrupt arriving mid-restore does not stop the restore -- the holds
        are put back first and the original interrupt is re-raised after,
        because a caller that asked to stop must still get `KeyboardInterrupt`
        and not a lock-accounting error.
        """
        effects = self.effects
        depth = self._dispatch_depth
        if effects is None or depth == 0:
            yield
            return
        lock = effects.dispatch_lock
        released = 0
        try:
            # The release phase is inside the `try` as well, because an
            # interrupt can land between two `release()` calls just as easily
            # as between two acquisitions -- the first version of this fix
            # guarded only the restore, and a signal arriving after the last
            # release but before the `try` left the depth at zero with the
            # holds already gone. Counted as each one goes, so the depth and
            # `released` always describe what is really owned.
            while released < depth:
                lock.release()
                released += 1
                self._dispatch_depth = depth - released
            yield
        finally:
            interrupt: BaseException | None = None
            while released > 0:
                try:
                    lock.acquire()
                except BaseException as exc:  # noqa: BLE001 - see the docstring
                    # Re-raised below, once every hold is back. Swallowing it
                    # would lose a stop; propagating it now would leave the
                    # depth short of what is actually held.
                    interrupt = interrupt or exc
                    continue
                released -= 1
                self._dispatch_depth = depth - released
            if interrupt is not None:
                raise interrupt

    def resolve(
        self,
        x: int,
        y: int,
        screen: int = 0,
        when: float | None = None,
        *,
        spend: bool = True,
    ) -> Target:
        """Return the window and element under this point.

        The element is required to belong to the same process as the window,
        which is not a formality. The accessibility bus is scoped to the login
        session, not to an X display, so a recorder capturing one display gets
        answers about applications on every other one -- and since both are
        asked about the same numeric coordinate, the wrong answer looks exactly
        like the right one. Observed: a recording made on a private Xvfb
        resolving its clicks onto the editor the recorder was written in.

        `when` is the press's capture timestamp, read only on native Wayland to
        consult the effect log for the widget the press acted on.

        `spend` is whether a press happened here, and this is the entry point
        that serves both kinds -- a press and the non-press pointer lookups
        that have no door of their own (a scroll, a typed run's fallback to
        the pointer). Spending is the default because a press is what this
        answers for; the rest pass False, and get what `resolve_hover` gets:
        the same answer, with an open popup's layout left in play for the
        press that will choose from it. See `_popup_at`.
        """
        return self._resolve(x, y, screen, spend=spend, when=when)

    def resolve_keyboard(
        self, x: int, y: int, screen: int = 0, when: float | None = None
    ) -> Target:
        """The window a keystroke went to, which is not the one under the pointer.

        Keys go to whatever holds focus. Everywhere with a real pointer
        coordinate the window under it is a fair stand-in and is what `resolve`
        answers, so that is unchanged. On native Wayland there is no such
        coordinate -- the pointer is a relative-motion guess, or (0, 0) -- and
        the full `resolve` pays for the wrong thing twice: the hit-test lands
        on the desktop shell, and the element half then asks the accessibility
        tree what has focus, which measured ~1.2s on KWin for every Tab and
        arrow key. A tab-walk recorded 300 of those and fell 225s behind live
        input, which in turn made every later text run fail closed as
        unreadable.

        So on Wayland the answer is the active window alone, one cheap
        compositor query, and no element: the generator reads only the window
        of a keystroke or hotkey, to decide whether to confirm focus first.
        With no active window known, or one the recording ignores, the target
        names no window and the script confirms no focus -- better than
        naming the desktop shell.

        The `ignore_pids` check below is best-effort here, and cannot be
        otherwise: a compositor that publishes no pid for a toplevel -- GNOME,
        and any window backend without a pid capability -- leaves nothing to
        match the recorder's own processes against. `_owner_of` has the same
        problem for a pid-less window list and solves it by asking the focused
        *element*'s pid, which AT-SPI still knows; reading an element is
        exactly the cost this method exists to avoid, so it does not. The
        consequence is narrow and worth the trade: a key typed while the
        recorder's own terminal holds focus is attributed to that window
        rather than dropped, where a click in the same place would be dropped.

        Never spends an open popup, on either path. A keystroke is not a press
        at the pointer -- it is an input the pointer had nothing to do with --
        and the pointer is usually sitting over the very menu being used:
        choosing File, then Down, then clicking New is an ordinary way to work
        a menu, and the arrow key is consumed with the popup still under the
        coordinate it is being resolved at. Spent there, the layout was gone by
        the time the choosing click arrived and the click came out named for
        the toolbar button behind the menu -- confident, plausible and wrong,
        which is the failure `_popup_at` exists to prevent.

        Never spends it, and never keeps it unconditionally either: the one
        key whose job is to cancel a popup is handled before this is called at
        all, by `popup_dismissed_by`.
        """
        if not self.wayland:
            return self._resolve(x, y, screen, spend=False, when=when)
        if self.session is None or not self.resolve_windows:
            return Target(x=x, y=y, screen=screen)
        with self._dispatching():
            active = self._active_window()
            if active is None or active.pid in self.ignore_pids:
                return Target(x=x, y=y, screen=screen)
            return Target(x=x, y=y, screen=screen, window=self._describe(active))

    def resolve_hover(
        self, x: int, y: int, screen: int = 0, when: float | None = None
    ) -> Target:
        """`resolve`, for a place the pointer rested rather than one it pressed.

        The same answer, except that it does not use up an open popup: choosing
        an item from a menu closes it, and a rest is consumed alongside the press
        that ended it, so a rest that spent the popup would leave that press with
        the widget underneath. See `_popup_at`. Optional for a resolver -- the
        normalizer falls back to `resolve` where there is none.
        """
        return self._resolve(x, y, screen, spend=False, when=when)

    def popup_dismissed_by(self, key: str) -> None:
        """Forget a remembered popup if this key is one that closes popups.

        The fourth thing that can happen to an open popup, and the one neither
        `_popup_at`'s rules covered: a press outside dismisses it, a press on
        an item spends it and remembers any submenu, an observation does
        neither -- and a keystroke was filed under the third. That is right for
        every key that *works* a menu (an arrow, a letter typed ahead, a page
        key) and wrong for the one that cancels it. Escape closes a popup in
        every toolkit, so the layout outlived its popup: a click on the widget
        that had been underneath, inside the same rectangle and inside
        `POPUP_MEMORY_SECONDS`, came back named for a menu item that no longer
        existed -- `gui.menu_item("New").click()` for a press on a toolbar
        button, which is the same confident, plausible, wrong attribution
        `_popup_at` exists to prevent, pointing the other way.

        Checked against the popup rather than assumed, because Escape does not
        always close the *whole* thing: on an open submenu it closes that
        submenu and leaves the menu it came from on screen. So the items are
        looked at, and the memory is only dropped when none of them is
        showing; where they are, this is a refresh of what is open now, which
        is what drops a gone submenu's items from the remembered rectangle.
        A recorder consuming promptly sees exactly that distinction, because
        the key is handed over as soon as the next event arrives and nothing
        else has happened yet -- pointer motion alone is enough, and it always
        comes before the next click.

        Called by the normalizer for every named key it resolves, ahead of the
        resolve itself and of the lag gate that can skip it: a single Escape is
        held back by the stop key by default (`stop_key_presses` is 2), so by
        the time it arrives the keyboard question is often no longer being
        asked at all -- and the popup still has to be let go of.

        The residual, which is the same race the other way up: a key consumed
        *before* the toolkit has acted on it finds the popup still showing and
        keeps the layout, so a click under the gone popup can still be named
        from it. That needs the next event to arrive inside the application's
        own close -- around ten milliseconds, since pointer motion is what
        hands a held Escape over -- and the alternative is to remember the
        dismissal and apply it later, which would read a submenu's Escape as
        having closed the menu it came from. Keeping the layout is the side
        that leaves the ordinary ways of working a menu intact.
        """
        if key in DROP_DOWN_CLOSE_KEYS:
            self._open_drop_down = None
        if key not in POPUP_DISMISS_KEYS or self._menu_owner is None:
            return
        # `_visible_items` reads the live popup, so this is an entry point
        # that takes the dispatch lock like the others -- see `_dispatching`.
        with self._dispatching():
            shown = self._visible_items(self._menu_owner)
        if shown:
            self._popup_layout, self._popup_seen = shown, _now()
            return
        self._forget_popup()

    def drop_down_toggled(self) -> None:
        """Note a key that opens a closed combo box and closes an open one.

        With none known to be open it has opened the focused one, so an item
        pressed next is a choice, even where the list lies over its box. Where
        the focus is on something else, the key meant something else.

        Windows only, because the state it arms is: `_past_a_drop_down`, its
        sole reader, runs under `_named_on_windows`. Ungated, every F4 or
        Alt+arrow on a Linux desktop -- live keys in editors and file
        managers -- paid a focused-element read plus an ancestry walk under
        the dispatch lock, the per-key accessibility cost `resolve_keyboard`
        measures at ~1.2 s on KWin, to maintain state nothing there reads.
        """
        if not self._on_windows():
            return
        if self._open_drop_down is not None:
            self._open_drop_down = None
        else:
            self._open_drop_down = self._focused_drop_down()

    def _focused_drop_down(self) -> tuple[Any, Any] | None:
        """The combo box the focus sits in, as `_past_a_drop_down` keys one.

        `(pid, rect)` for the box a readable focus leads to, `None` where
        focus is readable and leads to no combo box -- including `focused()`
        answering None, which is a *readable* "nothing has focus", and
        nothing unfocused can be the box a toggle key just opened -- and
        `SOME_DROP_DOWN` only where the read itself failed: an unread focus
        says nothing either way, and losing a real choice to a transient
        read failure is the error this machine exists to prevent. The
        wildcard is confined to that case because it matches *any* box, and
        armed on lesser evidence it turned the next press on an unrelated
        combo box into a choice nobody made.

        **A combo box has to be in the chain.** A bare `list` or `list item`
        used to satisfy the old boolean version of this walk on its own, so
        a list box that is not part of any combo box did too -- and
        `Alt+Down` is a no-op in one, exactly the "the key meant something
        else" case the caller's docstring excludes. That armed the
        open-drop-down flag with focus in an ordinary list box, nothing
        cleared it, and the next click on a real combo box then resolved to
        the item lying over it. The walk already climbs the chain, so asking
        it for the combo box costs nothing.

        `_MAX_POPUP_ANCESTRY` + 1 steps, not `_MAX_POPUP_ANCESTRY`: the first
        step is the focused element itself, where `_past_a_drop_down`'s walk
        starts at the item's *parent* and spends all of its steps on
        ancestors. Matching the click path's reach is the point -- a combo box
        it would still find, this has to find too, or a list opened by a key
        at that depth is forgotten and the press that chooses from it is read
        as another opener. The bound only began to matter with the combo box
        as the sole affirmative role, since a `list` sits nearer the focus
        than the box that owns it.
        """
        try:
            with self._dispatching():
                element = self.session.focused()
                if element is None:
                    return None
                for _ in range(_MAX_POPUP_ANCESTRY + 1):
                    if element is None:
                        return None
                    if element.role == "combo box":
                        return (element.pid, self._extents(element))
                    element = element.parent
        except Exception:  # noqa: BLE001 - an unread focus is no evidence
            return SOME_DROP_DOWN
        return None

    def _pid_from_tree(self, window: Any) -> int | None:
        """The pid of the accessible frame naming `window`, if exactly one is.

        Only ever consulted where the window backend published none. The
        uniqueness requirement is the whole safety of it: two windows with
        the same caption give two candidate processes, and scoping a
        coordinate lookup to the wrong one would name a widget in the wrong
        application -- a confidently wrong answer, which is worse here than
        the coordinate the caller falls back to. Same reasoning as
        `wait_for_window`'s own same-title collision refusal, and it is not
        hypothetical: a live run met three frames named `TortureTest` at once
        (two leaked by an earlier probe) and this refused all three.

        The caption matched is the window's **live** one, not the pinned
        title the `WindowRef` carries, and both sides are stripped --
        `_identify` strips what it pins, and an accessible caption need not
        be stripped at all, so comparing the two raw misses the frame.

        **Anything unread leaves uniqueness unresolved.** A role query that
        raises could be hiding a second candidate, and a candidate whose name
        or pid cannot be read could be that candidate; treating either as "no
        match" would let an incomplete scan pass for a unique one. Both
        therefore abandon the lookup rather than narrowing it, and nothing is
        cached from an abandoned one.
        """
        if window is None:
            return None
        key = self._identity_key(window)
        cached = self._pid_by_handle.get(key)
        if cached is not None:
            # Re-checked on the way out, not only when it was stored: the set
            # grows after start-up (`_own_terminal_pids`), so a pid cached
            # before an addition must not keep scoping to it.
            return None if cached in self.ignore_pids else cached
        # A recent sweep that resolved nothing stands for `_PID_MISS_TTL`
        # seconds; see `_pid_miss_until` for why repeating it per event is
        # the cost worth avoiding, and why it expires rather than sticks.
        miss_until = self._pid_miss_until.get(key)
        if miss_until is not None:
            if time.monotonic() < miss_until:
                return None
            del self._pid_miss_until[key]
        try:
            title = (window.title or "").strip()
        except Exception:  # noqa: BLE001 - an unreadable window names nothing
            return None
        if not title:
            return None
        if self._caption_ambiguous(title) is not False:
            # Uniqueness in the accessible tree is not uniqueness among the
            # windows. Two toplevels can carry one caption while only one of
            # them publishes a frame, and the sweep would then hand this
            # window the *other* one's process -- cached under this window's
            # handle, so every later lookup is scoped wrong without another
            # sweep to correct it. Same refusal as the two-frame case, for
            # the same reason: a confidently wrong process is worse than the
            # coordinate the caller falls back to. A list that could not be
            # read (None) is held off the same way: "anything unread leaves
            # uniqueness unresolved", and what would be cached here outlives
            # the outage.
            self._pid_miss_until[key] = time.monotonic() + _PID_MISS_TTL
            return None
        pid = self._sweep_pid_for_caption(title)
        if pid is not None and pid in self.ignore_pids:
            # The window-level exclusion cannot catch this one: it tests
            # `window.pid`, which is None on exactly the backends this
            # fallback exists for, so an ignored process reaches here
            # unfiltered -- and a coordinate lookup that succeeds never
            # reaches the focus fallback's own `ignore_pids` check. Scoping
            # to the recorder's own terminal would name the tool in the
            # recording, which is the whole point of the set.
            pid = None
        if pid is None:
            # Every way the sweep can come back empty is held off the same
            # way -- nothing found, two candidates, or a query that could not
            # be read -- because what the hold-off buys is not knowing the
            # answer, it is not paying for the same whole-desktop sweep again
            # on the next event.
            self._pid_miss_until[key] = time.monotonic() + _PID_MISS_TTL
            return None
        self._pid_by_handle[key] = pid
        return pid

    def _sweep_pid_for_caption(self, title: str) -> int | None:
        """The pid of the one accessible window-role node named `title`.

        The sweep behind `_pid_from_tree`, split out so that method stays
        the cache layer and this stays the search; see there for why only a
        unique match is accepted and why anything unread abandons rather
        than narrows.

        None covers all three failures deliberately: no candidate, more than
        one, and a query or node that could not be read. The caller treats
        them alike, holding off the next sweep either way, because none of
        them yields a pid to scope a lookup with.
        """
        found: list[int] = []
        for role in WINDOW_ROLES:
            try:
                candidates = list(self.session.elements(role=role))
            except Exception:  # noqa: BLE001 - see the docstring: unread, not absent
                return None
            for element in candidates:
                try:
                    name = (element.name or "").strip()
                    pid = getattr(element, "pid", None)
                except Exception:  # noqa: BLE001 - a node going stale mid-read
                    return None
                if name == title:
                    if pid is None:
                        # The same invariant as the unread cases above, and
                        # the one this skipped: pyguitest turns a failed
                        # process-id read into None, so a frame carrying the
                        # caption with no pid IS a candidate -- possibly a
                        # second process. Dropping it and calling the rest
                        # unique is how an incomplete scan passes for a
                        # complete one, which is the single thing this
                        # function exists to refuse.
                        return None
                    found.append(pid)
        if len(set(found)) != 1:
            return None
        return found[0]

    def _resolve(
        self, x: int, y: int, screen: int, *, spend: bool, when: float | None = None
    ) -> Target:
        """`_resolve_unlocked`, serialised against the effect log's pump.

        Taken here because this is the one place `resolve`, `resolve_hover`,
        `inspect` and the non-Wayland half of `resolve_keyboard` all reach the
        accessibility tree through, so a caller added later inherits it
        without having to remember.

        Two of those callers hold it across more than this, and not
        redundantly: `inspect` extends it over `_state`, which reads the
        element again *after* this returns, and `resolve_keyboard`'s Wayland
        branch takes it for an active-window read that does not come through
        here at all. The lock is reentrant, so the overlap costs nothing and
        the effect path inside this can take it again.

        See `_dispatching` for what it is protecting against.
        """
        with self._dispatching():
            return self._resolve_unlocked(x, y, screen, spend=spend, when=when)

    def _resolve_unlocked(
        self, x: int, y: int, screen: int, *, spend: bool, when: float | None = None
    ) -> Target:
        """The window and element under a point; see `resolve`."""
        self._spending = spend
        self._from_popup = False
        self._dismissed_dialog = False
        window = self._window(x, y, screen)
        # The window's process scopes a native-Wayland coordinate lookup (see
        # `_live_at`); carried as state because `_element` is a replaceable,
        # two-argument seam. None where the window backend publishes no pid.
        owner = getattr(window, "pid", None) if window is not None else None
        self._click_pid = self._bus_pid(owner)
        if (
            (owner is None or _in_flatpak(owner))
            and owner not in self._bus_pid_of
            and window is not None
            and self.wayland
            # Nothing consumes the pid unless something will actually read
            # it: the element lookup (`_coordinate_element` scopes by it),
            # or the effect log, whose menu rescue is strictly pid-verified
            # -- see `AtspiEffectLog.nearest` -- and on a pid-less window
            # backend (COSMIC's) this recovery is the only pid it can
            # ever be verified against. Without either, a coordinate-only
            # hover would pay for a desktop-wide sweep whose answer is then
            # discarded.
            and (
                (self._element_at_scopes and self._resolves_elements)
                or self.effects is not None
            )
        ):
            # COSMIC publishes no pid, which left every click in such a
            # session unnameable by coordinate. The accessible tree
            # knows it; see `_pid_from_tree` for why only a unique caption
            # match is accepted and why nothing unread is narrowed past. A
            # Flatpak application publishes a pid, but not the one its
            # elements carry -- see `_bus_pid_of`.
            if owner is None:
                self._click_pid = self._pid_from_tree(self._live_window)
            else:
                self._learn_bus_pid(self._live_window)
                self._click_pid = self._bus_pid(owner)
        if (
            window is not None
            and getattr(window, "pid", None) is None
            and self._click_pid is not None
        ):
            # The recovered pid rides the WindowRef out of this resolve: the
            # deferred effect pass gates and verifies on the window's own
            # pid (see `_Deferred.pid`), so a ref recorded pid-less could
            # neither defer nor have its live name revoked at the next
            # press's boundary -- and the recording's session.json carries
            # the truer window either way.
            window = replace(window, pid=self._click_pid)
        element, reason = self._coordinate_element(x, y, window)
        if element is not None:
            return Target(x=x, y=y, screen=screen, window=window, element=element)
        # The coordinate hit-test named nothing usable. On native Wayland that
        # is the norm, not the exception: `element_at` is refused there (a
        # client is not told its screen position), so a press -- never a hover
        # -- is named from what the toolkit *did* publish. The effect log is
        # consulted FIRST because it is causal: it only matches events fired
        # after this press, so it names what the press actually did (a tab
        # selected, an entry focused, an item activated). `focused()` is the
        # last resort, because focus can be stale -- a field focused *before*
        # this press is still "the focused element" after a click on something
        # unfocusable, and naming that field would be wrong; an effect, when
        # one fired, always outranks it. The residual (no effect fired AND the
        # focus is stale) is a documented limitation. The click keeps its own
        # coordinates; only the name is borrowed. Off on every other backend,
        # unchanged there.
        #
        # Never run for a dismissed-dialog refusal: what the parent window
        # publishes after a dismissal -- its focus most of all -- is the very
        # element under the gone dialog, so these fallbacks would hand back
        # exactly the name `_transient_over` just refused. That refusal keeps
        # its coordinate and its reason.
        if self.wayland and spend and not self._dismissed_dialog:
            named = self._effect_element_in(window, when) or self._focus_element_in(
                window
            )
            if named is not None:
                return Target(x=x, y=y, screen=screen, window=window, element=named)
        return Target(x=x, y=y, screen=screen, window=window, reason=reason)

    _EFFECT_WINDOW = 0.6
    """How long after a press an AT-SPI effect may fire and still be its effect,
    for the *live* fast path. Deliberately modest: `_effect_element_in` blocks
    the capture consumer for up to this long on every click that fires no quick
    effect (a push button), so it cannot be widened to chase a slow toolkit
    without stalling recording. The slow case is caught after capture instead --
    see `_EFFECT_WINDOW_FINAL` and `attribute_effect_final`."""
    _EFFECT_WAIT = 0.25
    """How long `_effect_element_in` waits for that effect, since resolution is
    live and the application may not have reacted to the press yet."""
    _EFFECT_WINDOW_FINAL = 2.5
    """How late a *selection* effect may fire and still be a click's, for the
    post-capture pass (`attribute_effect_final`). Far wider than the live
    window because by then the whole log is in hand and there is no consumer to
    block, and it must cover a slow session: the press-to-selection latency on a
    loaded native-Wayland KWin/Qt box was measured at 0.40s, 0.67s and 1.29s
    across three runs -- variable and large enough that no bounded live wait
    could catch it without stalling every button. Scoped to selection effects
    only (see the method) so a late, unrelated focus does not become a wrong
    attribution, and clipped at the user's next input action so a selection
    the *next* click made is never handed back to this one; what remains is a
    selection some agent other than the user's input made in the same window
    inside the span, the residual risk the window length trades against."""

    def _effect_element_in(
        self, window: WindowRef | None, when: float | None
    ) -> ElementRef | None:
        """Name a click from the effect log, if one fired in the press's window.

        Bounded-waits because resolution is live: the press has just happened
        and the toolkit may not have published its reaction yet. Tied to the
        clicked window by the window's own title -- the one key a pid-less
        window backend (COSMIC's) leaves to match on.

        Two documented assumptions. The title is treated as identifying: two
        windows that share one (two instances of an app) could cross-attribute
        an effect, so where no stable window id is available this is
        best-effort rather than exact. A window with no title at all -- the
        popup surface a Qt menu hit-tests to on Wayland GNOME, measured live
        with its menu item's effect sitting named in the log 8ms after the
        press -- falls back to the window's pid, which `nearest` documents:
        within one application only, and never a cross-application match.
        And the press `when` and the effect's
        stamp must be one clock -- both are `time.monotonic`: the effect log
        stamps with it directly, and the capture backend rebases the kernel's
        CLOCK_REALTIME event times onto it at capture (the same clock the
        analyzer's offsets and the lag accounting already assume). A stamp
        that somehow arrived in the wrong domain would simply find no effect
        in the window and degrade to a coordinate, never mis-match to a wrong
        one.
        """
        if self.effects is None or window is None or when is None:
            return None
        title = getattr(window, "title", "") or ""
        # The window's own pid, or the one `_pid_from_tree` recovered for
        # this very resolve where the window backend publishes none
        # (COSMIC) -- either verifies the effect match the same way.
        pid = self._bus_pid(getattr(window, "pid", None)) or self._click_pid
        if not title and not pid:
            return None
        pressed = None
        if self._live_window is not None:
            pressed = self._identity.get(self._identity_key(self._live_window))
        if pressed is not None:
            self._pressed_in[when] = pressed
        # `time.monotonic()` directly, not the module `_now` seam the tests
        # freeze for popup timing: this is a real-wall-clock wait for an effect
        # to arrive, and a frozen clock would spin it forever.
        #
        # Wait until the later of a minimum settle and the end of the match
        # window itself. `nearest` accepts an effect up to `when + _EFFECT_
        # WINDOW`, so an effect that fires late *within* that window is still
        # this press's -- and on a session where capture runs behind live
        # input, resolution starts well after the press, so a fixed `now +
        # _EFFECT_WAIT` can expire before the window does and drop a valid
        # effect inside it. Aligning the wait to the window the match already
        # honours fixes that; a responsive effect still exits the loop the
        # instant it lands, so only a press that fires no quick effect waits the
        # full span. An effect slower than this live window (a loaded Wayland
        # session can take over a second) is not chased here -- that would stall
        # every button click -- but caught after capture by
        # `attribute_effect_final`.
        # Capped at one window from now, whatever `when` says. The term
        # above is an *absolute* stamp on the shared monotonic clock, so a
        # press stamp from some other clock domain -- a capture backend
        # whose rebasing broke, a caller passing a wall-clock time -- can
        # sit arbitrarily far in the future, and the wait then lasts the
        # difference between the two clocks rather than the length of a
        # window. No legitimate wait is longer than `_EFFECT_WINDOW` from
        # now (resolution cannot start before the press), and this is what
        # makes the docstring's claim true: a stamp in the wrong domain
        # finds no effect and degrades to a coordinate, promptly.
        now = time.monotonic()
        deadline = min(
            max(now + self._EFFECT_WAIT, when + self._EFFECT_WINDOW),
            now + self._EFFECT_WINDOW,
        )
        while True:
            effect = self.effects.nearest(
                after=when,
                within=self._EFFECT_WINDOW,
                toplevel=self._every_title(title, pid, pressed),
                pid=pid,
            )
            if effect is not None and effect.pid in self.ignore_pids:
                return None
            if effect is not None:
                # An element named from a *selection* effect is selectable by
                # construction -- it was just selected -- so carry that onto the
                # ref, which is what lets the generator emit `.select()` for a
                # native-Wayland page tab/list/tree/table row instead of falling
                # to an unreliable coordinate click (its `_select_click` declines
                # when `selectable` is unset). A focus or press effect leaves it
                # None, the honest "not known to be selectable". The effect path
                # leaves `path=()`, so the ref is not `within=`-scoped -- the
                # effect log records no ancestry to scope by, only the toplevel
                # title it was already matched on.
                self._effect_named[when] = effect.at
                if effect.selectable:
                    # Where `nearest` folded a later selection onto an
                    # earlier focus effect, the selection's own stamp is
                    # what the bound has to be applied to; a selection
                    # effect returned as itself is its own evidence.
                    self._effect_selected[when] = (
                        effect.selected_at
                        if effect.selected_at is not None
                        else effect.at
                    )
                return ElementRef(
                    role=effect.role,
                    name=effect.name,
                    pid=effect.pid,
                    selectable=True if effect.selectable else None,
                )
            if time.monotonic() >= deadline:
                return None
            # The lock goes back for the sleep. The effect this is waiting
            # for is delivered by the log's pump, and the pump needs the
            # same lock -- so waiting while holding it is waiting for
            # something that cannot happen. See `_dispatch_released`.
            with self._dispatch_released():
                time.sleep(0.03)

    def _every_title(
        self, title: str, pid: int | None, pressed: _Identity | None
    ) -> str | frozenset[str]:
        """The titles an effect in this window may be found under.

        `title` is the first one the window was seen with, and the accessible
        tree only knows the one it has now -- so once an editor had marked its
        document modified, no effect in it matched and every later click there
        fell back to a coordinate.

        `pressed` is the window itself, where the press is known to have landed
        in one. Without it `title` has to single a window out: two documents
        that both began as "Untitled" are not one window with two names, and
        an effect in either would name a click in the other.
        """
        if not title:
            return title
        if pressed is not None and pressed.title == title:
            histories = [pressed.titles]
        else:
            histories = [
                known.titles
                for known in self._identity.values()
                if known.title == title
                and (None in (pid, known.pid) or self._bus_pid(known.pid) == pid)
            ]
        if len(histories) != 1:
            return title
        found = {title, *histories[0]} - {""}
        return title if found == {title} else frozenset(found)

    def names_clicks_from_effects(self) -> bool:
        """Whether an effect log is live behind this resolver.

        The deferred-effect pass's one gate (see the protocol): the
        recorder wires `effects` only on native Wayland, and every effect
        method below answers nothing without it.
        """
        return self.effects is not None

    def effect_attribution_stands(self, when: float, until: float | None) -> bool:
        """Whether the live effect name for the press at `when` survives its bound.

        `_effect_element_in` names a press from the earliest effect after it,
        and waits for one for up to `_EFFECT_WINDOW` -- long enough for the
        user to press again. A plain button pressed at t that fires nothing,
        and a row pressed at t+0.3 whose selection lands at t+0.35, left the
        button named *as the row*, selectable, since the row's selection was
        the earliest effect after t; and a click already marked selectable
        was one the post-capture pass declined to revisit, so nothing ever
        undid it. The same race names a button after the row's *focus* effect
        when the row's selection is slower still.

        The bound that settles it is the next input action's press, `until`,
        which the normalizer learns only when that press is consumed -- so it
        asks here, once, and the answer is whether the effect the name came
        from fired before that press. One that fired at or after it is that
        press's reaction, however near the two are, and the caller drops the
        name; it may then ask `attribute_effect_final` for the span that
        remains. A press this did not name from an effect -- a coordinate
        hit-test, the focus fallback -- stands as a matter of course, and so
        does the last press of a recording, which has no bound.
        """
        at = self._effect_named.pop(when, None)
        if at is None or until is None:
            return True
        return at < until

    def effect_selection_stands(self, when: float, until: float | None) -> bool:
        """Whether the live name's *selection* evidence survives its bound.

        The companion to `effect_attribution_stands`, for the half of a live
        name that can belong to a different action than the rest of it.
        `nearest` folds a widget's selection onto its own earlier focus
        effect -- measured on KWin/Qt, a list item's focus leads its
        selection by a few milliseconds -- so a press can be named from an
        effect that is unambiguously its own while the selection that marked
        the name `selectable` fired after the user's next input. That
        selection is then the next input's: a row clicked at t taking focus,
        and a Down key at t+0.1 selecting it, left the click rendered as
        `.select()` on the row, and nothing revisited it, because a name
        already marked selectable is one the post-capture pass skips.

        False says only that: keep the widget, drop the claim it was
        selected. The caller then has the bounded lookup
        (`attribute_effect_final`) prove the selection inside the span or
        leave the press a plain click on a widget it really did focus --
        which is better than the coordinate that dropping the whole name
        would leave. True for a press with no selection evidence to
        disprove, and for the last press of a recording, which has no bound.
        """
        at = self._effect_selected.pop(when, None)
        if at is None or until is None:
            return True
        return at < until

    def attribute_effect_final(
        self,
        when: float,
        title: str,
        *,
        until: float | None = None,
        element: ElementRef | None = None,
        pid: int | None = None,
    ) -> ElementRef | None:
        """Name a click from the *complete* effect log, after capture.

        The post-capture counterpart of `_effect_element_in`. Called once per
        click the live fast path left on a coordinate, or named from a focus
        effect without learning whether it was selected, when the whole
        recording -- and so the whole effect log -- is in hand, which removes
        the two constraints the live path labours under. There is no consumer
        thread to block, so the match window is `_EFFECT_WINDOW_FINAL` rather
        than the modest live one, wide enough for a selection effect a loaded
        Wayland toolkit published a second or more after the press. And there
        is nothing to wait for: every effect the press could have caused was
        captured before the recording ended, so this reads the log as it
        stands.

        `until` is the press of the user's next input action, where the
        recording holds one; the window is clipped to it, since an effect
        that fired after the next press is that press's reaction and a span
        as wide as this one would otherwise reach the selection a *later*
        click made and hand it to an earlier click on a plain button. None
        -- the last click of a recording -- keeps the full span. Clipped
        *exclusively*, the way the live gate applies the same rule: as a
        narrower `within` it rode on `nearest`'s inclusive end, so an effect
        stamped exactly at the next press was admitted here and handed back
        the very name the gate had removed for being that press's.

        Scoped to *selection* effects on purpose. A click that only ever took
        focus (a push button) must stay a coordinate, not borrow some later,
        unrelated focus in the same window that a window this wide would reach;
        so only a `selectable` match -- the select-role target this exists for
        -- is returned, and a non-selection effect leaves the click as it was.
        `nearest` already folds a widget's selection onto its earlier focus
        effect, so a list-item click whose focus led its selection resolves
        selectable here too.

        With `element` -- the ref the live path named from a focus effect
        alone -- the pass may only *upgrade*, never rename: the selection has
        to belong to that same widget (name and role, the identity `nearest`
        folds on) for the ref to come back marked selectable, and anything
        else leaves the click as the live path named it. The live path read
        the log in the few milliseconds between a row's focus effect and its
        selection effect; this is the second look that gap denied it.

        A menu-role match may override the hit-test name only for a press
        made while the menu was already up (`menu_open_before`): the same
        effect in the span of the press that *opened* the menu is the menu
        opening, and the press keeps the opener the hit test found -- see
        the menu branch below.
        """
        pressed = self._pressed_in.pop(when, None)
        if self.effects is None or (not title and not pid):
            return None
        pid = self._bus_pid(pid)
        # Under the pump's lock like every other accessibility read here, and
        # this one is easy to miss: it runs *after* capture has ended, from
        # `Recorder.run`'s post-capture pass, while the effect log is
        # deliberately still open (see that call site) -- so the pump is still
        # dispatching, and `nearest` resolves a source's window ancestry,
        # which is libatspi work. See `_dispatching`.
        with self._dispatching():
            effect = self.effects.nearest(
                after=when,
                within=self._EFFECT_WINDOW_FINAL,
                toplevel=self._every_title(title, pid, pressed),
                before=until,
                pid=pid,
            )
        if effect is None or effect.pid in self.ignore_pids:
            return None
        if effect.role in _MENU_EFFECT_ROLES and (
            element is None
            or (
                element.role not in _MENU_EFFECT_ROLES
                and element.role != "combo box"
                and not element.selectable
            )
        ):
            # A gained menu effect outranks a geometry name: an open menu
            # overlays whatever the scoped hit-test found beneath it, and
            # the accessible tree carries no stacking to say so. Measured on
            # KDE, where the pid-scoped lookup confidently named the label
            # UNDER the open menu and the replayed script then clicked that
            # label -- no menu, no action. Three names are never overridden:
            # a menu-role element (the live path already chose inside the
            # menu); a combo box, which `_revealed_popup_owner` attributes
            # deliberately -- the opening press chose nothing, and the
            # popup's own first-item effect must not rename it; and a
            # selectable element, because a right-click on an ALREADY
            # selected row changes no state, fires no row effect, and the
            # context menu's own gained effect would otherwise be the
            # earliest and steal the name. (`nearest`'s earliest-effect rule
            # covers the not-yet-selected row, whose own effect precedes its
            # context menu's.) The measured under-menu label is
            # selectable=False and stays overridable.
            #
            # And only for a press made while the menu was ALREADY up --
            # which is the only situation where the hit test can have found
            # the thing under the popup. A press whose menu effects begin
            # after it is that menu's OPENER: a button or a coordinate that
            # right-clicked up a context menu or dropped a menu button's
            # popup, and the menu's gained effect -- or the first item's --
            # landing in its span is the menu opening, not the press
            # choosing from it. Renaming the opener serialized the menu
            # item in its place, and the generator then waited for an item
            # that only exists after the click it was emitted ahead of.
            with self._dispatching():
                menu_was_open = self.effects.menu_open_before(
                    when, effect.pid if effect.pid is not None else pid
                )
            if not menu_was_open:
                return None
            return ElementRef(
                role=effect.role,
                name=effect.name,
                pid=effect.pid,
                selectable=True if effect.selectable else None,
            )
        if not effect.selectable:
            return None
        if element is not None:
            if element.selectable is not None:
                # The live path settled selection; this pass upgrades, it
                # never relitigates. (The gate lived at the caller until the
                # menu branch above needed to see every click.)
                return None
            if effect.name != element.name or effect.role != element.role:
                return None
            return replace(element, selectable=True)
        return ElementRef(
            role=effect.role, name=effect.name, pid=effect.pid, selectable=True
        )

    def _coordinate_element(
        self, x: int, y: int, window: WindowRef | None
    ) -> tuple[ElementRef | None, str | None]:
        """The usable accessible element under a point, or (None, why not).

        The reason is the per-click short form the generator uses to explain
        the bare coordinate it then emits (see `Target.reason`); the checks
        keep their own fuller footer warning as a side effect. A `None`
        element with a `None` reason means the hit-test simply found nothing.

        The last check is the one that has nothing to do with this point's own
        answer: an element the hit test and the window list agree about can
        still be the wrong one, because the window that was really clicked has
        gone. See `_transient_over`.
        """
        element = self._element(x, y) if self._resolves_elements else None
        if element is None:
            return None, None
        if not self._is_widget(element):
            return None, (
                "the accessibility hit-test bottomed out at the window itself, "
                "which names no clickable widget"
            )
        if not self._in_disclosure_gutter(element, x, y) and not self._covers(
            element, x, y
        ):
            return None, (
                "the accessible element under this point did not actually cover it"
            )
        if not self._belongs(element, window):
            return None, self._foreign_reason(element, window)
        self._remember_transient(element, window)
        gone = self._transient_over(element, x, y, window)
        if gone is not None:
            self._dismissed_dialog = True
            return None, (
                f"a dialog ({gone!r}) was over this point a moment before "
                "this click, and the click that dismisses a dialog is consumed "
                "after it has gone -- so what is named here is whatever the "
                "dialog was covering"
            )
        return element, None

    def _focus_element_in(self, window: WindowRef | None) -> ElementRef | None:
        """The focused widget, if it belongs to `window`, for a click fallback.

        The LAST resort, consulted only after the effect log found nothing:
        focus proves window ownership, not click causality. A field focused
        before this press is still "the focused element" after a click on
        something unfocusable, so a no-effect click can inherit that stale
        name -- the documented residual of this fallback. A click that
        genuinely moves focus also fires a focus effect, which the effect log
        names first, so this path mostly serves desktops whose effect stream
        is thin.

        Reuses `focused()`'s own trust checks by going through the same
        `focused` session call and `_belongs`, so an element in another
        session's application -- the accessibility bus is login-session-wide --
        is refused here exactly as it is for typed text. A toplevel role is no
        answer (a desktop that does not publish per-widget focus names its own
        window), and anything the live tree cannot read is no answer.
        """
        if window is None:
            return None
        try:
            element = self.session.focused()
            if element is None or element.role in WINDOW_ROLES:
                return None
            ref = self._describe_element(element)
        except Exception:  # noqa: BLE001 - an unreadable tree is no answer
            return None
        if ref.pid in self.ignore_pids:
            # The recorder's own terminal holds focus between the user's
            # actions; borrowing its widgets would name the tool in the
            # recording. The element's own pid carries the exclusion -- the
            # same rule the typed-text path applies -- and it has to come
            # before any ownership check, which can accept on geometry alone.
            return None
        if window.pid is None:
            # A window backend with no pid capability (COSMIC's
            # toplevel-info) can never answer ownership by process,
            # and native-Wayland extents are window-relative, so `_belongs`
            # falls to geometry and either rejects nothing (its benefit-of-
            # the-doubt when it cannot compare) or accepts on a coordinate
            # coincidence. The element's own ancestry names the toplevel it
            # descends from (the fact the typed-text path already trusts), and
            # that title is the only ownership signal left -- so it decides
            # outright here rather than deferring to a geometry test that
            # cannot.
            #
            # Usable only while the title holds still: `window.title` is the
            # snapshot the lookup took, and a window that renames itself
            # mid-recording (an editor gaining a document name) makes that
            # snapshot a title a sibling window could now hold. An unstable or
            # absent title leaves ownership unestablished, so the click keeps
            # its honest coordinates rather than risk a wrong name.
            title = (getattr(window, "title", "") or "").strip()
            if not title or not getattr(window, "title_stable", True):
                return None
            toplevel = _ancestry_toplevel(ref)
            return ref if toplevel and toplevel == title else None
        return ref if self._belongs(ref, window) else None

    def _foreign_reason(self, element: ElementRef, window: WindowRef | None) -> str:
        """The short per-click form of a `_belongs` rejection, for `Target.reason`.

        Reads the reason off the state `_belongs` itself decided on, in its
        order: no window found at all; a pid missing on either side so
        ownership could not be established and the geometry did not fit; a
        different process; or a different toplevel of the same one. The
        same-process wording is reached only where the pids actually prove it,
        never as a catch-all.
        """
        if window is None:
            return (
                "the accessibility hit-test found an element, but no window was "
                "found under this point for it to belong to"
            )
        if element.pid is None or window.pid is None:
            return (
                "the accessible element under this point could not be confirmed "
                "to belong to the window (a process id was missing) and its "
                "geometry did not fit the window"
            )
        if not self._publishes(element.pid, window.pid):
            return (
                f"the accessible element under this point belonged to another "
                f"process (pid {element.pid}, not the window's pid {window.pid})"
            )
        return (
            "the accessible element under this point belonged to a different "
            "window of the same process"
        )

    def resolve_window(self, x: int, y: int, screen: int = 0) -> Target:
        """Return the toplevel under this point, looking for no element in it.

        The window still has to be right: every coordinate rendered from this
        target is an offset into that window's origin, so skipping the window
        too would turn a window-relative move into a bare screen coordinate.
        What is skipped is the accessibility hit-test -- the half nothing reads
        for a move, and the half that costs a round trip to the application.

        What is skipped *after the first event* is the hit test as well: a
        pointer moving inside one window is the common case by far, so
        `_recent_window` answers from the last lookup while it is fresh
        (`MOTION_TRUST_SECONDS`) and this point is still inside the rectangle
        that lookup covered. The rectangle itself is read again every time, so a
        window that moved is noticed exactly as before; what goes away is a
        window list and a geometry read per window on the desktop, hundreds of
        times a second. Measured live before that: 572 motion events over a
        21-second session left the recorder 4.6s behind the hand making it, with
        the input piling up in the capture queue and the stop key answered only
        once the backlog had been worked through.

        Freshness is what keeps that answer honest. Containment alone cannot say
        whether a window stacked *above* the answered one now covers the point,
        and the moves that entered it would be attributed to the window beneath
        for as long as the pointer stayed inside the first one's rectangle.

        Nor does a move wait out a miss. A click that finds no window sleeps and
        asks again, because a window still animating in is worth waiting for --
        but a pointer move is one of hundreds and the next will ask anyway, so it
        takes the first answer, and a miss is remembered for as long as a hit is.
        Bare desktop is where a pointer spends much of its time, and a lookup
        that finds nothing plus two sleeps of 50ms is a tenth of a second per
        move: a recorder that cannot keep up with a hand on the one stretch of
        screen nothing is drawn.
        """
        if self._recently_missed(screen):
            return Target(x=x, y=y, screen=screen)
        with self._dispatching():
            window = self._recent_window(x, y, screen)
            if window is None:
                window = self._window(x, y, screen, patient=False)
        return Target(x=x, y=y, screen=screen, window=window)

    def _recent_lookup(self, screen: int) -> _Lookup | None:
        """The last window lookup, if it was on this screen and has not expired."""
        lookup = self._motion_cache
        if lookup is None or lookup.screen != screen:
            return None
        if _now() - lookup.at >= MOTION_TRUST_SECONDS:
            return None
        return lookup

    def _recently_missed(self, screen: int) -> bool:
        """Whether a lookup a moment ago found nothing at all on this screen."""
        lookup = self._recent_lookup(screen)
        return lookup is not None and lookup.window is None

    def _recent_window(self, x: int, y: int, screen: int) -> WindowRef | None:
        """The window the last lookup answered, if it is fresh and covers this point.

        A recorded move needs a window for one reason -- the origin its
        coordinate is rendered against -- and a pointer crossing one window
        asks the same question hundreds of times a second. The snapshot the
        lookup was made with answers all of them while it is fresh,
        rectangle included (`_Lookup.described`): re-reading the rectangle
        per move was itself a live `session.geometry()` call, which on
        KDE's kdotool backend is a subprocess per motion event -- the
        recorder fell minutes behind the hand making the recording, with
        the whole backlog held in memory. The origin staleness this trades
        is bounded by the same `MOTION_TRUST_SECONDS` the cache already
        accepts for stacking: containment alone cannot say whether a window
        now covers the answered one either, and both wrongs end at the next
        refresh. The identity was settled the first time this window was
        seen and deliberately does not move at all -- see `_identify`.
        """
        lookup = self._recent_lookup(screen)
        if lookup is None or lookup.window is None:
            return None
        described = lookup.described
        if described is None:
            described = self._describe(lookup.window)
        geometry = described.geometry
        if geometry is None:
            return None
        wx, wy, width, height = geometry
        if wx <= x < wx + width and wy <= y < wy + height:
            return described
        return None

    def inspect(self, x: int, y: int, screen: int = 0) -> Observation:
        """Resolve this point and read the state of whatever is under it.

        The element is looked up a second time rather than kept live from
        `resolve`: what that returns is a snapshot with no handle behind it,
        deliberately, so a recording can be written to a file. The second
        lookup is only reached when a check is being recorded, and it is
        checked against the first -- a tree that changed between the two
        answers is a tree whose reading cannot be attributed to the element
        the check was aimed at, so the state is dropped and the check
        degrades to "this is showing".
        """
        with self._dispatching():
            target = self._resolve(x, y, screen, spend=False)
            if target.element is None:
                return Observation(target=target)
            return self._state(x, y, target)

    def _state(self, x: int, y: int, target: Target) -> Observation:
        """Read text and checked state off the live element under this point."""
        expected = target.element
        try:
            found = self._live_at(x, y, spend=False)
            element = found[0] if found is not None else None
            if isinstance(element, _Frozen):
                # A snapshot is all `_live_at` can offer inside a remembered
                # Windows popup, and it carries no state -- see `_live_item_for`.
                element = self._live_item_for(element)
            if element is None or expected is None:
                return Observation(target=target)
            if element.role != expected.role or (element.name or "") != expected.name:
                self._warn(
                    "recorded a check against an element that changed between "
                    "being named and being read; the check only requires it to "
                    "be showing"
                )
                return Observation(target=target)
            return Observation(
                target=target,
                text=element.text,
                checked=element.checked,
                checkable=bool(element.checkable),
            )
        except Exception:  # noqa: BLE001 - an unreadable state is no state
            return Observation(target=target)

    def element_text(self, target: Target) -> str | None:
        """What the element `target` names reads right now, or None.

        One question, asked once per run of typing: did the field already hold
        something? `TextInput.prior_text` is where the answer goes and
        `_emit_textinput` is what it decides -- whether replacing a field's
        value is the same act as typing into it, which it only is for a field
        that was empty.

        A second live lookup at the target's own point, like `_state`'s, and
        checked against the element that was named there the same way: a tree
        that changed between the two answers cannot have its reading
        attributed to the element the run was attributed to. Unlike `inspect`
        this resolves no window and reads no state beyond the text, because
        the caller has the target already and the answer is wanted on a path
        that runs while somebody is typing.

        None for every uncertainty rather than an empty string: "could not
        read" and "held nothing" are the two answers that must not be
        confused, since one of them is what makes a whole-value replacement
        exact.

        Two routes, because a typed run's target arrives by two routes.
        `_text_under` re-hit-tests the target's own point, which is the right
        question for a run attributed to the field that was last *clicked*.
        But `_text_target` asks keyboard focus first and on purpose -- it is
        what the toolkit itself believes the keys are going into -- and a
        focus-resolved target carries its *window's* origin as its point,
        since focus has no coordinates of its own (see `focused`). A hit test
        there answers for whatever is in the window's top-left corner, so the
        role-and-name guard refuses it and `_text_of_focus` asks the question
        the target was actually built from. Measured: without the second
        route, every run on a desktop that publishes per-widget focus -- which
        is the principled path and the common one -- read as unknown.

        A target whose point *is* its window's origin is asked focus-first for
        that reason: that point is the coordinate `focused` stamps, not a
        place anybody clicked, and a widget sitting in the corner that happens
        to share the field's role and name would otherwise answer for it --
        with an empty string where the real field holds text, the one reading
        `_emit_textinput` must not act on. Both routes still run either way;
        only which is believed first changes.
        """
        expected = target.element
        if not self._resolves_elements or expected is None:
            return None
        geometry = target.window.geometry if target.window is not None else None
        # Both routes below re-read the live tree (`_text_under` hit-tests,
        # `_text_of_focus` asks the bus for focus), so this is an entry point
        # like the rest -- see `_dispatching`.
        with self._dispatching():
            if geometry is not None and (target.x, target.y) == (
                geometry[0],
                geometry[1],
            ):
                focus = self._text_of_focus(expected)
                if focus is not None:
                    return focus
                return self._text_under(target.x, target.y, expected)
            under = self._text_under(target.x, target.y, expected)
            return under if under is not None else self._text_of_focus(expected)

    def _text_under(self, x: int, y: int, expected: ElementRef) -> str | None:
        """`expected`'s text, read off the live element at this point."""
        try:
            found = self._live_at(x, y, spend=False)
            element = found[0] if found is not None else None
            if element is None or isinstance(element, _Frozen):
                # A `_Frozen` snapshot is what a remembered Windows popup
                # answers with, and it carries no text -- see `_live_item_for`.
                return None
            return self._matching_text(element, expected)
        except Exception:  # noqa: BLE001 - an unreadable field is no answer
            return None

    def _text_of_focus(self, expected: ElementRef) -> str | None:
        """`expected`'s text, read off whatever holds keyboard focus."""
        try:
            element = self.session.focused()
            if element is None:
                return None
            return self._matching_text(element, expected)
        except Exception:  # noqa: BLE001 - an unreadable field is no answer
            return None

    def _matching_text(self, element: Any, expected: ElementRef) -> str | None:
        """`element`'s text, but only while it is still the element named.

        The same guard `_state` makes before it reads a check's value, for the
        same reason: a tree that changed between being named and being read is
        one whose reading cannot be attributed to the element the run was
        attributed to -- and here that reading decides how the run is
        rendered.

        The process is part of that identity where both sides state one: role
        and name alone cannot tell the field from another application's
        same-named twin (the accessibility bus is session-scoped, and two
        overlapping windows put foreign elements under this point -- see
        `_mismatch_reason`), and a wrong element that happens to read empty is
        the costly answer here, turning typing into a whole-value `set_text`
        on a field that holds text. Either side missing a pid says nothing,
        the rule `_belongs` follows.
        """
        if element.role != expected.role or (element.name or "") != expected.name:
            return None
        pid = getattr(element, "pid", None)
        if pid is not None and expected.pid is not None and pid != expected.pid:
            return None
        text = element.text
        return text if isinstance(text, str) else None

    def focused(self) -> Target | None:
        """The element holding keyboard focus, or None if it cannot be trusted.

        This is the one question that names the widget typing is going *into*,
        rather than the one the pointer happens to be resting over, and on a
        toolkit whose hit-testing cannot place a widget it is the only question
        that works at all. Measured live: GTK4 publishes per-widget focus
        correctly on a bare X server, while `element_at` there returns the
        frame for every point.

        Two things are checked before the answer is believed.

        A desktop that does not publish per-widget focus answers with a
        *toplevel* instead -- GNOME Shell holds FOCUSED for the whole desktop
        on its own window -- so a window role is treated as "no answer", the
        same test `focus_tracking_works` makes. It is asked per run rather
        than once at startup because it is a fact about this moment: nothing
        has focus yet when a recording begins.

        Then the process. The accessibility bus is scoped to the login session
        and not to one X display, so `focused()` searches the whole desktop
        and will cheerfully name a widget in another session's application --
        and unlike a click, focus carries no coordinate to corroborate it
        against. The owning window is the only evidence there is, so an
        element no window on the recorded display accounts for is refused
        outright rather than guessed at.

        Raises `_FocusUnreadable` where the question was asked and failed. That
        is not "nothing has focus": the field may be a password's, and the
        caller is about to decide whether what was typed can be written down.
        """
        if not self._resolves_elements:
            return None
        from pyguitest.errors import (  # noqa: PLC0415
            CapabilityUnsupported,
            PyGUITestError,
        )

        try:
            return self._read_focus()
        except CapabilityUnsupported:
            # This desktop never answers it, so the run is no more in doubt
            # than any other recorded here.
            return None
        except PyGUITestError as exc:
            # pyguitest's own refusal: the application the keys went to did
            # not answer, or has exited. Asking again would name whatever has
            # focus once it is gone, which is not where they went.
            raise _FocusUnreadable(str(exc)) from exc
        except Exception:  # noqa: BLE001 - asked again just below
            # Usually the element that had focus being reaped between the two
            # reads -- reliably so right after a key like Escape, which closes
            # the very menu that held it. Asking again names whatever has
            # focus now that it is gone.
            pass
        try:
            return self._read_focus()
        except Exception as exc:
            raise _FocusUnreadable(str(exc)) from exc

    def _read_focus(self) -> Target | None:
        """One read of keyboard focus, under the accessibility lock."""
        # Under the pump's lock like every other accessibility read here. The
        # first version of this fix held it for the focus query alone and let
        # `_describe_element` read the live element outside it -- so the
        # collision stayed reachable on the half that reads the most. The
        # whole method is inside it now; see `_dispatching`.
        with self._dispatching():
            return self._focused_locked()

    def _focused_locked(self) -> Target | None:
        """`focused`'s body, with the dispatch lock already held.

        Split out so the lock can span every live read it makes -- the focus
        query, the role check, the element description and the window it is
        corroborated against -- rather than only the first two. See `focused`
        for what any of it means.
        """
        element = self.session.focused()
        role = element.role if element is not None else None
        if element is None or role in WINDOW_ROLES:
            return None
        # Read before anything that can refuse the element, and kept when it
        # is refused: whether focus is in a password field and whether that
        # field can be trusted as a *locator* are separate questions, and
        # every refusal below answers only the second. See `_secret_focus`.
        secret = role == PASSWORD_ROLE
        try:
            ref = self._describe_element(element)
        except Exception:  # noqa: BLE001
            return _secret_focus() if secret else None
        window = self._window_owning(ref)
        if window is None:
            return _secret_focus() if secret else None
        # Focus has no coordinates of its own. The window's own origin is used
        # rather than the pointer's position, so that if anything ever does
        # read a coordinate off this target it gets one inside the right
        # window instead of one pointing into a different one.
        geometry = window.geometry
        x, y = (geometry[0], geometry[1]) if geometry else (0, 0)
        return Target(x=x, y=y, window=window, element=ref)

    def _window_owning(self, element: ElementRef) -> WindowRef | None:
        """The window on the recorded display whose process published `element`."""
        if element.pid is None:
            self._warn(
                "ignored keyboard focus for elements that publish no process "
                "id; nothing else can tie them to the display being recorded, "
                "so typed text falls back to the last field that was clicked"
            )
            return None
        try:
            windows = list(self.session.windows())
        except Exception:  # noqa: BLE001
            return None
        owned = [
            window
            for window in windows
            if self._publishes(element.pid, window.pid)
            and window.pid not in self.ignore_pids
        ]
        if not owned and self.wayland and element.pid not in self.ignore_pids:
            # `self.wayland` guards the title match: pid-less window lists are
            # a Wayland-compositor trait, and on any other backend a focused
            # element from a foreign display whose ancestry happens to carry
            # the same title must stay rejected -- title equality does not say
            # which display owns it.
            # A window backend with no pid capability at all -- COSMIC's
            # toplevel-info -- can never answer ownership by
            # process. The element's own ancestry can: the accessible tree
            # names the toplevel it descends from, the same fact `_best_owner`
            # trusts to pick between one process's windows, so ownership is
            # matched on that title instead. The ignore_pids exclusion is kept
            # by asking the element's pid directly, which AT-SPI still knows.
            #
            # A Flatpak application's window is matched the same way: it
            # publishes a pid, but never the one its elements carry (see
            # `_bus_pid_of`). Two of them sharing the title are two
            # applications this could be, so neither is taken.
            pidless = all(window.pid is None for window in windows)
            proxied = not pidless and _is_bus_proxy(element.pid)
            toplevel = _ancestry_toplevel(element)
            if toplevel:
                owned = [
                    window
                    for window in windows
                    if _window_title(window) == toplevel
                    and (
                        pidless
                        or (
                            proxied
                            and _in_flatpak(window.pid)
                            # One a click has paired already keeps its proxy.
                            and window.pid not in self._bus_pid_of
                        )
                    )
                ]
            # An ignored window counts as one of the two, and is never the answer.
            pids = {window.pid for window in owned}
            if len(pids) > 1 or not pids.isdisjoint(self.ignore_pids):
                owned = []
            elif len(owned) > 1:
                # One pid -- or none published at all -- over two windows
                # sharing the caption is still two places the focus could
                # be, and the title that brought them here cannot split
                # them; the pid set above collapses to one, so the
                # two-applications refusal never fired and `_best_owner`'s
                # title match took the first. The active window can split
                # them -- whatever holds the keyboard is in front -- and
                # where it does not name one of them either, neither is
                # taken, the same rule the process check applies, enforced
                # per window rather than per pid.
                active = self._active_window()
                handle = getattr(active, "handle", None) if active is not None else None
                owned = [
                    window
                    for window in owned
                    if handle is not None and getattr(window, "handle", None) == handle
                ]
        if owned:
            return self._describe(self._best_owner(owned, element))
        self._warn(
            f"ignored keyboard focus in pid {element.pid}, which owns no window "
            f"{_scope_phrase(self._on_windows(), self._on_macos())}; "
            f"{foreign_focus_reason(self._session_type())}"
        )
        return None

    def _best_owner(self, owned: list[Any], element: ElementRef) -> Any:
        """Which of one process's windows the focused element actually sits in.

        A process commonly owns more than one, and taking the first is how a
        recording ends up announcing a window nothing was ever done in: zenity
        owns both its dialog and a window called "zenity", and the run that
        found this generated a `wait_for_window("zenity")` for typing that went
        into the dialog.

        The element's own ancestry settles it -- the accessible tree names the
        toplevel it descends from, which is exactly the question being asked.
        Focus falls back to the active window, since whatever holds the
        keyboard is by definition in front, and to the first match only when
        neither answers.
        """
        toplevel = _ancestry_toplevel(element)
        if toplevel:
            match = next((w for w in owned if _window_title(w) == toplevel), None)
            if match is not None:
                return match
        active = self._active_window()
        if active is not None:
            handle = getattr(active, "handle", None)
            for window in owned:
                if handle is not None and getattr(window, "handle", None) == handle:
                    return window
        return owned[0]

    def _is_widget(self, element: ElementRef) -> bool:
        """Whether the answer is something a script could sensibly click.

        A hit test that bottoms out at the *toplevel* has not found a widget
        -- it has found the only thing in that application whose rectangle
        could be checked. That is what a toolkit reporting its widgets in
        window coordinates looks like from outside: the frame is placed, so
        it passes, and every widget inside it claims points elsewhere on the
        screen, so none of them do. `gui.element(role=Role.FRAME, ...)` is
        never the click that was recorded, and the window is already carried
        separately, so this falls back to a coordinate instead.
        """
        if element.role not in WINDOW_ROLES:
            return True
        self._warn(
            f"ignored accessible answers that bottomed out at the window "
            f"itself ({element.role!r} {element.name!r}); this toolkit does "
            "not place its widgets in screen coordinates",
            about="window itself",
        )
        return False

    def _covers(self, element: ElementRef, x: int, y: int) -> bool:
        """Whether the element AT-SPI named actually contains the point asked about.

        `get_accessible_at_point` is only as good as the extents behind it, and
        a toolkit that reports every widget at the origin makes every widget
        contain every point. Seen live: a GTK4 dialog returning the same
        `label` for all of (10, 10) through (310, 300), extents 252x25. The
        recorder cannot tell that apart from a real answer, and believing it
        generates `gui.element(role=Role.LABEL, name=...).click()` for a click
        that was nowhere near the label -- a script that runs cleanly and does
        the wrong thing.

        Falling back to a coordinate here is a real loss, so the check is only
        applied where it can be trusted: extents must be known, and no screen
        may be scaled, since AT-SPI and the capture backend are then not
        necessarily reporting the same units.
        """
        if self._scaled or element.extents is None:
            return True
        ex, ey, width, height = element.extents
        if ex - EXTENTS_SLACK <= x <= ex + width + EXTENTS_SLACK and (
            ey - EXTENTS_SLACK <= y <= ey + height + EXTENTS_SLACK
        ):
            return True
        self._warn(
            f"ignored accessible elements whose own extents do not contain the "
            f"point they were looked up at ({element.role!r} at {element.extents} "
            f"for ({x}, {y})); this toolkit's hit-testing cannot be trusted",
            about="extents miss the point",
        )
        return False

    def _in_disclosure_gutter(self, element: ElementRef, x: int, y: int) -> bool:
        """Whether this point is the disclosure gutter of an expandable element.

        The one exception `_covers` has: a tree row is opened from a point
        *outside* its own rectangle -- see `DISCLOSURE_GUTTER` -- so plain
        containment refuses the very row whose triangle was clicked, and the
        recording loses the name it had just found. Only an element that can
        actually expand, and only within the gutter's width of its left edge,
        so this cannot rescue a genuinely unrelated point.

        The strip is a rectangle, read with `_has_point` like every other one
        in this file: rows tile, so the line between two of them is the lower
        row's own first line rather than the upper row's last.
        """
        if not element.expandable or element.extents is None:
            return False
        ex, ey, _width, height = element.extents
        return _has_point((ex - DISCLOSURE_GUTTER, ey, DISCLOSURE_GUTTER, height), x, y)

    def _refine_disclosure(self, container: Any, x: int, y: int) -> Any:
        """The expandable row this point is the disclosure gutter of, if any.

        Answers a gap the GTK3 click round trip falls into: the triangle that
        *opens* a tree row is a single click in the strip left of the row's
        cell, and AT-SPI answers the view for that point rather than the row --
        so the recording holds a container with no click action, and the
        generated script is a coordinate, the one locator guaranteed to break
        when the window moves. Measured live: `element_at` on the triangle of
        `Documents` (cell x 83) and of `Reports` (cell x 101, one indent in)
        both answer `tree table 'Folders'`.

        The row is found by its own geometry: an expandable descendant whose
        vertical band holds the point -- `_has_point`, half-open, as in
        `_in_disclosure_gutter` -- and whose rectangle begins to its right.
        Returns `container` unchanged when nothing matches, so a press anywhere
        else in the view resolves exactly as it did before.
        """
        if getattr(container, "role", "") not in DISCLOSURE_CONTAINERS:
            return container
        extents = self._extents(container)
        if extents is None or not _placed(extents):
            return container
        # Only a point within reach of a gutter can be one: a press further
        # right than any row could be indented is some cell's own body, and
        # reading the view's children to be told so is a round trip per press
        # on a wide view for nothing. See `DISCLOSURE_REACH`.
        if not extents[0] <= x < extents[0] + DISCLOSURE_REACH:
            return container
        try:
            rows = self.session.elements(
                within=container,
                predicate=lambda e: (
                    e.role in _ROW_ROLES and getattr(e, "expandable", False)
                ),
            )
        except Exception:  # noqa: BLE001 - a view that closed mid-read is closed
            return container
        for row in rows:
            try:
                rect = self._extents(row)
                if rect is None or not _placed(rect):
                    continue
                rx, ry, _width, height = rect
                # Half-open, via `_has_point`: two tiled rows both hold the
                # point on the edge between them under an inclusive test, and
                # this answers with the first match -- the row *above* the
                # triangle that was actually clicked.
                if _has_point(
                    (rx - DISCLOSURE_GUTTER, ry, DISCLOSURE_GUTTER, height), x, y
                ):
                    return row
            except Exception:  # noqa: BLE001 - a row going stale is ordinary
                continue
        return container

    def _belongs(self, element: ElementRef, window: WindowRef | None) -> bool:
        """Whether an element and the window under the same point agree.

        A pid missing on either side means the question cannot be asked -- no
        `WINDOW_PID`, or a bridge that publishes none -- and refusing every
        element on those desktops would cost far more than the mismatch it
        prevents. So only a real disagreement rejects.

        The exception is a window lookup that ran and found *nothing*. On a
        display with no window under the pointer, an accessible under that same
        point can only have come from somewhere else, and the recorder has just
        been told so. Keeping it is how a click on an empty private display
        ends up naming a widget in the developer's editor.
        """
        if window is None:
            if self.session is None:
                return True
            self._warn(
                f"ignored accessible elements that no window "
                f"{_scope_phrase(self._on_windows(), self._on_macos())} accounts "
                f"for; {foreign_element_reason(self._session_type())}"
            )
            return False
        if window.pid is not None and element.pid is not None:
            return self._same_process(element, window)
        return self._fits(element, window)

    def _bus_pid(self, pid: int | None) -> int | None:
        """The pid the accessible tree knows the process `pid` by.

        `pid` itself, except for a sandboxed application -- see `_bus_pid_of`.
        """
        return None if pid is None else self._bus_pid_of.get(pid, pid)

    def _learn_bus_pid(self, window: Any) -> None:
        """Find the proxy a sandboxed window's elements are published through.

        The proxy whose application has a toplevel with this window's caption,
        if exactly one does. Only proxied applications are looked into, so this
        costs a read of the application list and not the desktop-wide sweep
        `_pid_from_tree` makes: 5 seconds on the KDE box this was measured on.
        Anything unread leaves the question open, for the reason given there.

        A learn that settles nothing stands for `_PID_MISS_TTL` seconds, the
        same miss cache `_pid_from_tree` carries and for the same reason:
        `_bus_pid_of` holds only successes, so a window whose pairing cannot
        settle -- its accessible frame named something other than its
        caption, two proxies matching, the caption shared -- re-ran this walk
        with its live `session.windows()` read on *every* press and hover,
        under the dispatch lock the effect-log pump also needs.
        """
        owner = window.pid
        until = self._bus_pid_miss_until.get(owner)
        if until is not None:
            if time.monotonic() < until:
                return
            del self._bus_pid_miss_until[owner]
        learned = self._learned_bus_pid(window)
        if learned is None:
            self._bus_pid_miss_until[owner] = time.monotonic() + _PID_MISS_TTL
        else:
            self._bus_pid_of[owner] = learned

    def _learned_bus_pid(self, window: Any) -> int | None:
        """One attempt at `_learn_bus_pid`'s question, with no cache."""
        title = _window_title(window)
        # `is not False` on purpose: an unreadable window list (None) must
        # not read as "unique". The pairing learned here is cached for the
        # session in `_bus_pid_of`, and a pairing concluded during a
        # transient windows() failure was kept after the list recovered and
        # rejected it -- a retryable miss (the caller's TTL) is the answer.
        if not title or self._caption_ambiguous(title) is not False:
            return None
        found: set[int] = set()
        try:
            for application in self.session.root_element().children:
                pid = application.pid
                if pid is not None and not _is_bus_proxy(pid):
                    continue
                if any(
                    (child.name or "").strip() == title
                    for child in application.children
                ):
                    if pid is None:
                        return None
                    found.add(pid)
        except Exception:  # noqa: BLE001 - see the docstring: unread, not absent
            return None
        return found.pop() if len(found) == 1 else None

    def _publishes(self, element_pid: int | None, window_pid: int | None) -> bool:
        """Whether an element with one pid can be from a window with the other."""
        return element_pid == window_pid or element_pid == self._bus_pid(window_pid)

    def _same_process(self, element: ElementRef, window: WindowRef) -> bool:
        """Whether the element's process is the window's.

        A real corroboration on Linux, where an element and the window under
        the same point genuinely share a process, so a mismatch means the
        accessibility bus has answered about another login session.

        **Not true on Windows, and not an edge case there.** Every Store app
        splits across two processes: the toplevel is an `ApplicationFrameWindow`
        owned by `ApplicationFrameHost.exe`, and the widgets inside it belong to
        the application. pyguitest documents exactly this on `WINDOW_PID` --
        `GetWindowThreadProcessId` reports the host, and UI Automation reports
        the real process -- so on that platform the two pids differing is the
        *expected* answer for a correctly resolved element.

        Measured on a real recording of Calculator: the window was pid 8824
        (the frame host) and its buttons pid 16672, so this rejected every
        widget in the application. The only element that survived was `Close
        Calculator` on the frame's own title bar, which the host does own --
        which is what made the cause unmistakable.

        So on Windows the pid is not evidence either way, and the question
        falls through to `_windows_mismatch`, which asks the two things that
        can still be answered there: whether this window is one of the frame
        host's -- its class name is `ApplicationFrameWindow`, and
        `Window.app_id` carries the window class on that platform -- and,
        where it is not, whether the element's own rectangle corroborates
        that it belongs.

        Verified rather than assumed is the whole point of that split. A
        mismatch with nothing behind it used to be kept as soon as the
        geometry stopped talking: `_fits` answers True whenever it cannot
        tell -- any scaled screen, or a rectangle the backend never reported
        -- and on a 150% display that is every element from every other
        process on the machine.
        """
        if self._publishes(element.pid, window.pid):
            other = self._other_toplevel_of(element, window)
            if other is not None:
                self._remember_transient_elsewhere(element, other)
                self._warn(
                    f"ignored an accessible element whose own path names "
                    f"toplevel {other!r}, not {window.title!r}: the same "
                    "process owns both, and the accessible tree has no "
                    "stacking order between a process's own windows either"
                )
                return False
            return True
        if self._on_windows():
            return self._windows_mismatch(element, window)
        self._warn(
            f"ignored an accessible element from pid {element.pid} under a "
            f"window owned by pid {window.pid}; "
            f"{self._mismatch_reason(element)}"
        )
        return False

    _TOPLEVEL_ROLES = WINDOW_ROLES
    """Roles `path` uses for a toplevel ancestor -- see `_other_toplevel_of`."""

    def _other_toplevel_of(self, element: ElementRef, window: WindowRef) -> str | None:
        """The differently-titled toplevel `element`'s own ancestry names, if any.

        A pid match is not a window match: one process routinely owns several
        toplevels at once (a dialog and its parent, most commonly), and the
        accessible tree has no more stacking order *between two windows of the
        same application* than it does between two different ones -- so
        `element_at` can answer for a widget in the wrong one of a process's own
        windows exactly as it can for the wrong process's window, and pid
        equality alone cannot catch it, being true either way.

        Found live: mate-calc's Help > About opens a second toplevel
        ('About MATE Calculator') that the window list correctly told apart
        from 'Calculator' -- almost the same size, at the same origin, both
        pid 6700. The click landed on the About dialog by every window-level
        signal, and still resolved to the Calculator's own '=' button,
        because AT-SPI's hit test does not know a dialog is stacked above its
        parent -- only that a point falls inside a rectangle published by
        either one. `path` is the one thing already captured that distinguishes
        them: it carries the (role, name) of the toplevel the element is
        actually nested under, from `_ancestry`, independent of any hit test.

        **An open popup is exempt, and has to be.** A GTK menu is a window of
        its own -- an override-redirect toplevel, which the window list names
        after the process rather than the frame -- while its items stay
        published as descendants of the frame that owns the menu bar. So for
        every item in an open menu the element's path names the parent frame
        and the window under the point names the popup, which is a
        disagreement in form only: they are the same application's menu, seen
        through the two mechanisms that each answer differently about it.
        Rejecting those is a regression this check caused when first written,
        caught the same afternoon -- `gui.menu_item("Open").click()` degraded
        to a bare coordinate, undoing the popup resolution `_popup_at` exists
        to provide.

        Only a real disagreement rejects otherwise, matching every other check
        here: an empty window title, an unstable one, an element with no
        toplevel entry in its path, or a path entry with no name of its own
        answers `None` rather than assuming a mismatch a genuinely quiet
        signal cannot support. `window.title` is anchored to the *first*
        title this window was ever seen with (see `_identify`), while a path
        entry is read live -- so once a window's title has drifted
        (`title_stable` False), the two are no longer comparable at all: a
        click on a GNOME Text Editor button after typing a single character
        would otherwise read the live, marker-bearing path name against the
        anchored one and reject a click that never left its own window.

        Ancestry is walked nearest-to-element first, the same order
        `_best_owner` reads `path` in and for the same reason: a toplevel
        nested under another toplevel (plausible on Qt/KDE, where a dialog
        need not be a sibling the way GTK's are) must be judged by the one
        the element is actually inside, not by whichever one sits closer to
        the application root.
        """
        if self._from_popup or not window.title or not window.title_stable:
            return None
        named = self._path_toplevel(element)
        if named is None or named[1] == window.title:
            return None
        if self._now_called() == named[1]:
            # Renamed between the window list being read and the element.
            return None
        return named[1]

    def _now_called(self) -> str | None:
        """What the window of this lookup is called now, or None."""
        if self._live_window is None:
            return None
        key = self._identity_key(self._live_window)
        try:
            listed = list(self.session.windows())
        except Exception:  # noqa: BLE001 - unread, so nothing is known
            return None
        for window in listed:
            if self._identity_key(window) == key:
                self._identify(window, among=listed)
                return (window.title or "").strip()
        return None

    def former_titles(self, element: ElementRef, when: float) -> tuple[str, ...]:
        """What else `element`'s window may have been called at `when`.

        Empty where the name its path carries had already been seen by then.
        Otherwise the click may be what renamed the window, or may have come
        after the rename, and nothing recorded can tell which.
        """
        named = self._path_toplevel(element)
        if named is None:
            return ()
        for known in self._identity.values():
            if known.pid is not None and not self._publishes(element.pid, known.pid):
                continue
            titles = [title for _, title in known.renames]
            if named[1] not in titles:
                continue
            last = len(titles) - 1 - titles[::-1].index(named[1])
            if known.renames[last][0] <= when:
                return ()
            first = max(
                (i for i, (seen, _) in enumerate(known.renames) if seen <= when),
                default=0,
            )
            others = dict.fromkeys(t for t in titles[first:last] if t and t != named[1])
            return tuple(others)[:_MAX_FORMER_TITLES]
        return ()

    def _path_toplevel(self, element: ElementRef) -> tuple[str, str] | None:
        """The (role, name) of the nearest toplevel `element`'s ancestry names.

        Nearest first, which is what `_other_toplevel_of` and `_best_owner`
        both want and what the former's own docstring argues for: the toplevel
        an element is *inside* is the one that says which window it belongs to.
        The walk stops at the first named toplevel rather than carrying on past
        one that matches, which is the one behaviour this centralising changed
        -- an element whose nearest toplevel is the window under it was
        previously still refused if some *outer* toplevel in its path was named
        differently, so on a toolkit that nests a dialog under its parent frame
        (Qt/KDE, where toplevels need not be the siblings GTK makes them) a
        correctly resolved dialog element was rejected by its own parent's
        name. Only a real disagreement should reject, which is the rule
        everywhere else here.

        An unnamed toplevel entry is skipped rather than answered with: a
        toolkit that publishes an empty name for a frame says nothing about
        which window this is, and the outer entry may still.
        """
        for role, name in reversed(element.path):
            # Stripped the way `_identify` strips `window.title`: the same
            # trailing-whitespace disagreement between backends applies here.
            name = (name or "").strip()
            if role in self._TOPLEVEL_ROLES and name:
                return role, name
        return None

    _TRANSIENT_MEMORY = 2.0
    """How long a transient toplevel is remembered after it was last seen over a
    point, in seconds -- the window `_transient_over` refuses inside.

    Covers the gap between opening a dialog and dismissing it, which is one
    interaction however long the person took over it: the measured case was a
    scripted pair a fraction of a second apart, and a human reading a "Discard
    changes?" takes a second or two. Short on purpose, because the cost of
    being wrong runs the other way too -- a dialog closed by Escape rather than
    by a click leaves a memory nothing will contradict, and every click where
    it was comes out as a coordinate until this expires. A coordinate in the
    same session lands correctly, so that trade is a locator for a wrong name;
    2.5s is what the *effect* log allows one interaction
    (`_EFFECT_WINDOW_FINAL`), and this is deliberately inside it.
    """

    def _remember_transient(
        self, element: ElementRef, window: WindowRef | None
    ) -> None:
        """Note the dialog the resolve in progress is standing inside.

        The free half of the memory: when the window under the point *is* the
        dialog the element descends from, the window's own rectangle is the
        dialog's, already read by `_describe`, and no further question has to be
        asked of the desktop. Called on every resolved element, so a pointer
        resting in a dialog keeps the memory alive for as long as it is there.

        Transient by role *or* by the window's own class -- see
        `DIALOG_CLASSES`, which is the only one of the two that answers on
        Windows.

        Only a *disagreement* between the element's toplevel and the window's
        title stops this, not a missing one. The check is here to confirm that
        the toplevel the element descends from is the window under the point,
        and a window that publishes no title at all says nothing either way --
        the rule `_other_toplevel_of` already follows from the other side.
        Measured on macOS 15.8.1, which is the platform it matters on: a
        dialog's window-list entry carries an **empty** title while the
        element's own toplevel is named (`('dialog', 'alert')`), so requiring
        them to match meant nothing was ever remembered there, however
        correctly the dialog was recognised.
        """
        if window is None or window.geometry is None or self._from_popup:
            return
        named = self._path_toplevel(element)
        if named is None:
            return
        role, name = named
        title = (window.title or "").strip()
        if title and name != title:
            return
        if role not in TRANSIENT_ROLES and not _dialog_class(window):
            return
        self._remember_rect(name, window.geometry)

    def _remember_transient_elsewhere(self, element: ElementRef, other: str) -> None:
        """Note a dialog that answered for a point the window list did not place it at.

        The other half, and the one that catches the measured case. A click
        that *opens* a modal is resolved after the modal has opened over it:
        the window hit test answers the parent (it ran a moment earlier, or the
        window backend has not caught up), the accessible hit test answers a
        widget in the dialog, and `_other_toplevel_of` refuses the pair. That
        refusal is the only time this resolver ever sees the dialog, and the
        click after it -- the one that dismisses the dialog, consumed once it
        has gone -- has nothing left to go on. So the dialog's rectangle is
        asked for here, once, on a path a recording takes about as often as it
        raises a dialog, rather than by listing windows on every click.
        """
        named = self._path_toplevel(element)
        if named is None or named[1] != other:
            return
        found = self._transient_window(other, element)
        if found is None:
            return
        if named[0] not in TRANSIENT_ROLES and not _dialog_class(found):
            return
        rect = self._geometry(found)
        if rect is not None and _placed(rect):
            self._remember_rect(other, rect)

    def _remember_rect(self, name: str, rect: tuple[int, int, int, int]) -> None:
        """Keep one rectangle per toplevel name, newest last."""
        self._transient = [seen for seen in self._transient if seen.name != name]
        self._transient.append(_SeenToplevel(name=name, rect=rect, at=_now()))

    def _transient_window(self, name: str, element: ElementRef) -> Any:
        """The window list's entry for the toplevel called `name`, or None.

        Matched by title, and by pid where both sides publish one -- the same
        pair `_window_owning` matches a focused element's own window by, and
        for the same reason: a title alone cannot tell two instances of an
        application apart, and a pid alone cannot tell one process's windows
        apart.

        The window rather than its rectangle, because the caller needs both:
        the rectangle to remember, and the window's class to decide whether
        there is anything to remember at all (`DIALOG_CLASSES`).
        """
        try:
            windows = list(self.session.windows())
        except Exception:  # noqa: BLE001 - a memory must not fail a recording
            return None
        for window in windows:
            if (getattr(window, "title", "") or "").strip() != name:
                continue
            pid = getattr(window, "pid", None)
            if (
                element.pid is not None
                and pid is not None
                and not self._publishes(element.pid, pid)
            ):
                continue
            return window
        return None

    def _transient_over(
        self, element: ElementRef, x: int, y: int, window: WindowRef | None
    ) -> str | None:
        """The dialog that was over this point, where it is not what was named.

        The structural half of the modal-dialog problem, which no delay can
        fix: a click that dismisses a window is always consumed *after* that
        window has gone -- the application processes the press, the dialog is
        destroyed, and the recorder is reading a stream from another process --
        so by resolve time there is no dialog left in the tree to resolve
        against and the hit test answers with whatever it was covering. Both
        halves then agree, confidently, about the wrong window. Reproduced
        live: "click Confirm, then click OK in the dialog it raises" generated
        a script that opened the dialog twice and never dismissed it, because
        the second click was recorded as another click on `Confirm` -- the
        parent's button at the same point.

        Refusing is enough to fix that replay, and is all this does: the
        coordinate the click falls back to is relative to the parent window,
        the dialog opens in the same place, so a refused click lands on the
        dialog's button where the confidently-named one did not.

        Four things are left alone, each because the disagreement is not real:
        an element whose own nearest toplevel is the *same* dialog remembered
        at this point (still open, still what the click is in -- the loop's
        name check), a point whose window is *itself* a dialog by its class
        (the way "a dialog is there now" is said on Windows, where a modal's
        role is `window` and `_belongs` has already agreed; see
        `DIALOG_CLASSES`), an element whose ancestry names no toplevel at all
        (nothing to disagree with -- the rule the rest of this class follows),
        and a popup item, which `_other_toplevel_of` exempts for the same
        reason.

        An element whose toplevel is a *different* dialog is deliberately not
        exempted: with dialog B opened over dialog A, the click that dismisses
        B hit-tests through to A's button -- a transient toplevel, and still
        the wrong answer. The cost is a click inside a dialog that opened,
        within the memory window, over the rectangle of another one just
        dismissed (a chained wizard): structurally identical from here, so it
        degrades to a coordinate -- which lands in the open dialog at replay
        exactly as the refusal path's own rationale above says.

        An entry past `_TRANSIENT_MEMORY` is not dropped on elapsed time
        alone: it is kept, and its clock reset, for as long as the window
        list still carries that dialog open. A person reading a confirmation
        dialog for longer than the timeout is not a rare case the timeout
        exists to cover -- a hover never reaches here to refresh it on its
        own -- and dropping the memory under a dialog that has not actually
        closed reintroduces the exact defect this class exists to prevent.
        The window-list call this costs is paid only for an entry already
        past the timeout, which keeps the ordinary click -- nothing expiring
        -- free of it, the same discipline `_remember_transient` follows.
        Once the window is confirmed gone (closed by `Escape`, say, where
        nothing else here would have noticed) it expires exactly as before.
        """
        now = _now()
        kept = []
        for seen in self._transient:
            if now - seen.at <= self._TRANSIENT_MEMORY:
                kept.append(seen)
            elif self._transient_window(seen.name, element) is not None:
                kept.append(replace(seen, at=now))
        self._transient = kept
        if self._from_popup or _dialog_class(window):
            return None
        named = self._path_toplevel(element)
        if named is None:
            return None
        for seen in reversed(self._transient):
            if seen.name != named[1] and _has_point(seen.rect, x, y):
                self._warn(
                    "ignored accessible elements under the rectangle a dialog "
                    f"({seen.name!r}) had just been seen at: a click that dismisses a "
                    "dialog is consumed after the dialog has gone, so the hit test "
                    "answers for whatever it was covering -- those clicks carry "
                    "coordinates instead"
                )
                return seen.name
        return None

    def _mismatch_reason(self, element: ElementRef) -> str:
        """Why an element's process is not the one that owns the window under it.

        Two causes that look identical from the pids alone, and are not the same
        problem. The accessibility bus really is scoped to the login session
        rather than the display, so an element can be another session's. But it
        can as easily belong to a window *of this display* that is merely
        underneath the one clicked: the accessible tree carries no stacking
        order, so a hit-test answers for whichever overlapping window has the
        smaller widget there -- pyguitest's `element_at` says as much. Found
        live with two overlapping windows on one private X server, where the
        note blamed another session for an element from the window next door.

        The window list settles it: a process that owns a window here is not
        another session's.
        """
        stacked = self._other_window_of(element)
        if stacked is None:
            return foreign_element_reason(self._session_type())
        return (
            f"that process owns another window "
            f"{_scope_phrase(self._on_windows(), self._on_macos())} "
            f"({stacked.title or stacked.app_id!r}), so this is the hit-test "
            "answering for a window stacked underneath the one clicked -- the "
            "accessible tree has no stacking order"
        )

    def _other_window_of(self, element: ElementRef) -> Any | None:
        """A window on the recorded display owned by the element's process."""
        if element.pid is None or element.pid in self.ignore_pids:
            return None
        try:
            windows = list(self.session.windows())
        except Exception:  # noqa: BLE001 - a diagnostic must not fail a recording
            return None
        return next((w for w in windows if self._publishes(element.pid, w.pid)), None)

    def _windows_mismatch(self, element: ElementRef, window: WindowRef) -> bool:
        """Whether an unequal pid on Windows means "same application", or not.

        Two answers mean that. The window is one of the frame host's, which
        explains the mismatch outright -- a Store app's widgets are published
        by the application while its toplevel belongs to
        `ApplicationFrameHost.exe` -- so the element is kept on the same terms
        `_fits` has always applied, geometry included. Or the element's own
        rectangle corroborates that it sits inside the window, which is the
        evidence this already accepts wherever a pid is missing on either
        side, and is what rejects an element from another desktop.

        A mismatch with neither answer is refused, and the recording says why.
        No amount of "probably fine" survives contact with a desktop that is
        not the one being recorded: the accessibility bus is scoped to the
        login session, not to the display, so an element that is not inside
        this window can only have come from somewhere else.
        """
        if _in_a_frame_host(window):
            return self._fits(element, window)
        if self._fits_answer(element, window) is True:
            return True
        self._warn(
            f"ignored an accessible element from pid {element.pid} under a "
            f"window owned by pid {window.pid}: only an "
            "ApplicationFrameWindow explains a pid mismatch on this platform, "
            "and this element's own geometry does not corroborate it either; "
            f"{foreign_element_reason(self._session_type())}"
        )
        return False

    def _fits(self, element: ElementRef, window: WindowRef) -> bool:
        """Whether the element's rectangle could plausibly be in this window.

        The fallback for when a pid is missing on either side, which is common:
        a bare X server with no window manager publishes no `_NET_WM_PID`, and
        not every accessibility bridge answers `get_process_id`.

        Skipped entirely where the geometry cannot be compared, because AT-SPI
        extents and window geometry are then not reliably in the same units and
        a false rejection costs every named element on the desktop. That one
        answer is what `_fits_answer` and this method share and use the
        opposite way round: see it for what the other caller does with it.
        """
        geometry = window.geometry
        extents = element.extents
        if self._scaled or geometry is None or extents is None:
            return True
        if _contains(geometry, extents):
            return True
        _wx, _wy, width, height = geometry
        _ex, _ey, ewidth, eheight = extents
        self._warn(
            f"ignored accessible elements whose {ewidth}x{eheight} extents do "
            f"not fit the {width}x{height} window under the same point; they "
            "describe a different screen from the one being recorded",
            about="extents do not fit",
        )
        return False

    def _fits_answer(self, element: ElementRef, window: WindowRef) -> bool | None:
        """Whether the element's rectangle is inside the window's, or None.

        None is "the geometry cannot say": any screen scaled, or a rectangle
        missing on either side. It is not collapsed into a bool here because
        the two callers want it differently -- `_fits` keeps the element, since
        refusing on "cannot tell" would cost every named element on a scaled
        desktop, while `_windows_mismatch` refuses it, because a *differing*
        pid is a claim that needs corroboration rather than the benefit of the
        doubt.
        """
        geometry = window.geometry
        extents = element.extents
        if self._scaled or geometry is None or extents is None:
            return None
        return _contains(geometry, extents)

    def _warn(self, message: str, about: str = "") -> None:
        """Record a degradation once, however many events hit it.

        `about` names the degradation where the message quotes the event that
        met it -- a point, a size -- and so differs every time it is hit.
        """
        if (about or message) not in self._warned_about:
            self._warned_about.add(about or message)
            self._warned.append(message)

    def prime(self) -> None:
        """Fix every open window's identity before any input is recorded.

        Identity is otherwise established the first time an event resolves to
        a window, and that is *consume* time, not capture time. A consumer
        that has fallen behind therefore meets the window only after it has
        already reacted to the input being consumed -- so an editor that
        appends a modified-marker to its title on the first keystroke was
        first seen as `*Untitled Document 1 - gedit`, a title that does not
        exist until the recorded typing has happened. Nothing had seen it
        drift, so `_identify` judged it stable, the generator matched on it,
        and the replay raised `WindowNotFound` on its first line against a
        freshly opened copy of the same application. Confirmed live on GNOME
        Shell 51.rc, both the failure and this fix.

        Priming costs one window list -- 2ms measured on that session, and one
        is the whole point: the snapshot is handed down to `_identify` so that
        the ambiguity check does not ask again per window, which would make
        this N+1 lists on a busy desktop and the sentence you are reading
        false. It anchors every window already open to the title it had before
        the recording started, so a title that moves during the recording is
        correctly seen to have moved and the generator reaches for the app id
        instead. A window opened *during* a recording is unaffected: the first
        title anyone sees is genuinely its first.
        """
        if self.session is None:
            return
        # `Recorder.start` starts the effect log *before* it primes, so this
        # runs with the pump already live and takes the lock like any other
        # accessibility work here -- `_identify` reads the tree per window.
        # It is also the first such call of a recording, which is exactly
        # where the unserialised version blocked longest (15.1s on COSMIC).
        with self._dispatching():
            try:
                windows = list(self.session.windows())
            except Exception:  # noqa: BLE001 - priming is an optimisation, not a need
                return
            for window in windows:
                try:
                    # The list just taken, not a fresh one per window:
                    # identifying N windows otherwise cost N+1 window lists,
                    # against the one this docstring claims.
                    self._identify(window, among=windows)
                except Exception:  # noqa: BLE001 - one unreadable window is not fatal
                    continue

    def close(self) -> None:
        """Nothing to release: the session belongs to the caller."""

    # -- windows -------------------------------------------------------------

    def _window(
        self, x: int, y: int, screen: int, *, patient: bool = True
    ) -> WindowRef | None:
        """Find the toplevel under the point, falling back to the active one.

        The fallback is a guess and is checked before it is believed. When the
        hit test comes back empty the click landed on the root, on a window the
        backend cannot see, or on one that has just moved -- and the *focused*
        window is only sometimes the right answer to that. Seen live: a click
        at (760, 500) in a second window resolved, through this fallback, to a
        window occupying (-160, 0, 310, 263), which does not contain the point
        by 610 pixels. Every coordinate under it then came out relative to the
        wrong origin, in a script that validated clean.

        A short, bounded retry on a total miss (neither the hit test nor the
        active-window fallback found anything at all) is new: seen live and
        reproduced repeatedly on KDE, dismissing GNOME Text Editor's own
        in-window "Discard changes?" sheet -- two clicks landing barely a
        moment apart -- came back with no window attribution every single
        time, on a click that a live re-check moments later resolves
        correctly. The window is real and already the active one; only the
        live subprocess round trip queried for it (kdotool, via KWin's
        scripting interface) is what is occasionally too slow to answer in
        time for a fast second click, not the window itself being unfindable.

        `patient` says whether that retry is worth its wait. It is for a click,
        which is one event a recording cannot do without. It is not for a
        pointer move, which is one of hundreds and is asked again by the next --
        see `resolve_window`.
        """
        if self.session is None or not self.resolve_windows:
            return None
        window = self._resolve_window(x, y, screen)
        if window is None and patient:
            for _ in range(2):
                time.sleep(0.05)
                window = self._resolve_window(x, y, screen)
                if window is not None:
                    break
        # Kept for the motion path, which asks the same question once per
        # pointer event -- see `resolve_window`. A click resolving a window
        # leaves exactly the answer the moves after it would have got, and a
        # miss leaves the answer a run of moves over bare desktop would have.
        if window is None or window.pid in self.ignore_pids:
            self._motion_cache = _Lookup(screen, None, _now())
            return None
        described = self._describe(window)
        self._motion_cache = _Lookup(screen, window, _now(), described)
        return described

    def _resolve_window(self, x: int, y: int, screen: int) -> Any:
        """One attempt at the hit-test / decoration / active-window chain."""
        window = self._window_at(x, y, screen)
        window = self._prefer_decoration_owner(window, x, y)
        if window is None:
            window = self._plausible_active(x, y)
        return window

    def _prefer_decoration_owner(self, window: Any, x: int, y: int) -> Any:
        """Swap a plain hit-test match for the active window's own decoration.

        Seen live: closing "Application Finder" by its titlebar X recorded a
        click inside a terminal window sitting behind it, because the X sits
        outside the client rect pyguitest reports and the terminal's own rect
        happened to cover that pixel (see DECORATION_SLACK). The active
        window is almost always the one whose chrome was just clicked -- you
        do not usually reach past the focused window to close some other one
        -- so it is preferred whenever the point falls just outside its rect
        but the plain hit test landed on something else.
        """
        active = self._active_window()
        if active is None or active == window:
            return window
        geometry = self._geometry(active)
        if geometry is None:
            return window
        ax, ay, awidth, aheight = geometry
        if awidth <= 1 or aheight <= 1:
            # A window a pixel wide has no chrome to have been clicked. GTK maps
            # a 1x1 leader window beside every application, and on some window
            # managers that -- untitled, no pid -- is what the active window
            # is. Preferred anyway, its slack put every click within
            # DECORATION_SLACK of the real window's corner onto it, and the
            # File menu of pluma under marco was recorded against a window with
            # neither a title nor a size: found live, and it turned the whole
            # script into absolute coordinates.
            return window
        if ax <= x < ax + awidth and ay <= y < ay + aheight:
            # Inside the active window's own client rect: the plain hit test
            # already agrees, or disagrees for some other reason this slack
            # is not about.
            return window
        if window is not None and not _overlap(self._geometry(window), geometry):
            # A window beside this one, not behind it: nothing of it is
            # covered, so what was clicked is that window's own content. Two
            # tiled windows put a strip of each within the slack of the other.
            return window
        near = (
            ax - DECORATION_SLACK <= x < ax + awidth + DECORATION_SLACK
            and ay - DECORATION_SLACK <= y < ay + aheight + DECORATION_SLACK
        )
        return active if near else window

    def _plausible_active(self, x: int, y: int) -> Any:
        """The focused window, but only if it could be the one under the point."""
        window = self._active_window()
        if window is None:
            return None
        geometry = self._geometry(window)
        if geometry is None:
            # Nothing to check it against; the guess is all there is.
            return window
        wx, wy, width, height = geometry
        if wx <= x < wx + width and wy <= y < wy + height:
            return window
        self._warn(
            "ignored the focused window as a stand-in for points it does not "
            "cover; those clicks carry absolute coordinates instead"
        )
        return None

    def _window_at(self, x: int, y: int, screen: int) -> Any:
        """Hit-test the point, where the backend supports it."""
        try:
            return self.session.window_at(x, y, screen)
        except Exception:  # noqa: BLE001 - any backend failure degrades the same
            return None

    def _active_window(self) -> Any:
        """The focused toplevel, as the fallback for a failed hit-test."""
        try:
            return self.session.active_window()
        except Exception:  # noqa: BLE001
            return None

    def _describe(self, window: Any) -> WindowRef:
        """Snapshot a pyguitest Window under a *stable* identity."""
        # The live window, kept for `_pid_from_tree`: the WindowRef below
        # carries the *pinned first* title and no handle at all, and both
        # matter. A tree lookup keyed on the pinned title finds whichever
        # window owns that caption *now* -- window A retitling to "*Untitled"
        # while B takes "Untitled" would scope A's click to B -- and a cache
        # keyed on the caption outlives the window that earned it.
        self._live_window = window
        identity = self._identify(window)
        return WindowRef(
            title=identity.title,
            app_id=identity.app_id,
            pid=window.pid,
            geometry=self._geometry(window),
            title_stable=identity.stable,
            app_id_ambiguous=identity.app_id_ambiguous,
        )

    def _identify(self, window: Any, among: Any = None) -> _Identity:
        """Follow one live window even as its title changes underneath it.

        Keyed on the window itself, which pyguitest hashes and compares by
        backend handle rather than by title -- exactly because a title can
        change while the window stays put.

        The title recorded is the **first** one seen, and every later mention
        of that window reuses it. That is what stops a drifting title from
        looking like a series of different windows: recording a text editor
        while typing "Hello" produced four `wait_for_window` calls for one
        window, three of which match nothing at replay, and since
        `wait_for_window` answers None rather than raising, the script then
        failed on `None.pid` several lines further down. Seen in the first
        recording anyone made of a real application.

        The first title is also the right one to match on, not merely the
        cheapest: replay follows the same sequence from the same starting
        state, so the title the window had when the recording first touched
        it is the title it will have when the script first looks for it.
        """
        key = self._identity_key(window)
        known = self._identity.get(key)
        if (
            known is not None
            and known.pid is not None
            and window.pid is not None
            and window.pid != known.pid
        ):
            # The handle was recycled, not the window retitled: pyguitest's
            # `Window` docstring says a handle names one window only for
            # that window's lifetime, and both X resource ids and Hyprland's
            # heap addresses genuinely come back. Served as a hit, the dead
            # window's pinned title stuck to an unrelated new window -- a
            # bogus "renamed itself" warning, an unstable marking, and every
            # click recorded under a title the window never had, so the
            # generated wait_for_window matched nothing at replay. A changed
            # pid is proof enough to start the identity over; the pid cache
            # keyed the same way goes with it. Where either side publishes
            # no pid there is no evidence to act on, and the old behaviour
            # stands.
            known = None
            self._identity.pop(key, None)
            self._pid_by_handle.pop(key, None)
        # Stripped, not just read raw: the same window's title has come back
        # with and without a trailing space from different backends on this
        # very desktop (KWin's own live caption, kdotool, and whatever X11
        # property recording reads all agreeing on the visible text and
        # disagreeing on trailing whitespace) -- confirmed live on KDE, where
        # a recorded "Desktop @ QRect(0,0 1920x1080) " never matched the
        # identical-looking window `wait_for_window` found at replay. A
        # meaningless whitespace difference should not decide whether a
        # lookup finds its window, or whether this counts as the title
        # having drifted.
        title = (window.title or "").strip()
        if known is None:
            known = _Identity(
                app_id=window.app_id or "",
                title=title,
                app_id_ambiguous=self._app_id_ambiguous(window, among),
                pid=window.pid,
            )
            known.titles.add(title)
            known.renames.append((_now(), title))
            self._identity[key] = known
            return known
        known.titles.add(title)
        if title != known.renames[-1][1]:
            known.renames.append((_now(), title))
        if known.pid is None and window.pid is not None:
            # A pid learned late still guards every later hit.
            known.pid = window.pid
        if not known.app_id and window.app_id:
            known.app_id = window.app_id
            known.app_id_ambiguous = self._app_id_ambiguous(window, among)
        if title and title != known.title:
            # Warned once per window, not once per title. An editor retitles
            # itself on every keystroke, so naming the new title here put
            # eight near-identical notes in the header of one recording --
            # each unique, so `_warn`'s deduplication could not collapse them.
            if known.stable:
                self._warn(
                    f"the window first seen as {known.title!r} renamed itself "
                    "while it was being recorded; that first title is what the "
                    "script matches on, and an app id would be steadier"
                )
            known.stable = False
        return known

    def _identity_key(self, window: Any) -> Any:
        """Something that names this window for as long as the session lasts.

        The window itself where it can be hashed, since that follows the
        backend handle. A backend whose handle cannot be hashed falls back to
        the old behaviour of keying on what the window says it is, which
        cannot survive a drifting title but is no worse than before.
        """
        try:
            hash(window)
        except TypeError:
            return f"{window.app_id}\x00{window.title}"
        return window

    def _caption_ambiguous(self, title: str) -> bool | None:
        """Whether another open window carries this caption too; None unread.

        The companion to `_app_id_ambiguous`, asked before a caption is used
        to look a *process* up: `_pid_from_tree` accepts a frame whose name
        matches only when exactly one frame carries it, which says nothing
        about how many backend windows do. Where two share the caption and
        only one publishes a frame, the tree looks unambiguous and answers
        the wrong window's process.

        Takes no window, unlike `_app_id_ambiguous`: that one asks whether
        anything *else* shares an attribute, where this counts how many
        windows carry the caption at all -- the window being resolved is one
        of them, so two is already ambiguous. A live list, for the reason
        that helper gives: the question is what else is open right now.

        None where the list cannot be read at all: unreadable is not
        evidence of a second window, but it is not evidence of uniqueness
        either, and both callers *cache* what they conclude -- a process
        under a window handle, a proxy under a pid -- so a conclusion
        reached with no list behind it would outlive the outage. A transient
        windows() failure during a learn cached a proxy pairing the
        recovered list then rejected, and every later click in the twin
        window was attributed through it. Both callers treat None as their
        TTL hold-off: another look later, never a cached guess.
        """
        if self.session is None:
            return None
        try:
            live = self.session.windows()
        except Exception:  # noqa: BLE001 - unreadable is not an answer
            return None
        seen = 0
        for other in live:
            try:
                if (other.title or "").strip() == title:
                    seen += 1
            except Exception:  # noqa: BLE001 - a window that cannot be read
                continue
            if seen > 1:
                return True
        return False

    def _app_id_ambiguous(self, window: Any, among: Any = None) -> bool:
        """Whether another currently open window shares this app_id.

        A single process can own several toplevels sharing one app_id -- a
        desktop shell's own desktop, panels, and popups, seen live all
        reporting "plasmashell" on KDE. When that is true, app_id alone
        cannot tell this window apart from the others, and a script matching
        on it would find whichever one happens to be listed first, silently,
        rather than the one actually meant. A live list is used rather than
        anything cached, because the answer is about what else is open right
        now, not what this window itself reports.

        `among` is that same list, already in hand. Only `prime` passes it,
        and only because it has just taken one: without it priming N windows
        cost N+1 window lists rather than the one its docstring claimed, since
        every `_identify` asked again. It is not a cache -- it is this
        moment's list, which is exactly what the rule above wants.
        """
        if not window.app_id or self.session is None:
            return False
        if among is not None:
            live = among
        else:
            try:
                live = self.session.windows()
            except Exception:  # noqa: BLE001 - fails open, to app_id trusted as before
                return False
        return any(
            other != window
            and other.app_id == window.app_id
            and other.pid not in self.ignore_pids
            for other in live
        )

    def _geometry(self, window: Any) -> tuple[int, int, int, int] | None:
        """Read the window rectangle, where the backend has one."""
        try:
            rect = self.session.geometry(window)
        except Exception:  # noqa: BLE001
            return None
        if not rect:
            return None
        x, y, width, height = (int(v) for v in rect)
        return (x, y, width, height)

    # -- elements ------------------------------------------------------------

    def _element(self, x: int, y: int) -> ElementRef | None:
        """Snapshot the accessible element under this point, if there is one.

        Every read is inside the guard, not just the lookup: the tree can go
        stale between naming an element and describing it -- a menu closing
        under the pointer is enough -- and a half-read element is worth less
        than the coordinate it would replace.
        """
        try:
            found = self._live_at(x, y, spend=self._spending)
            if found is None:
                self._forget_drop_down()
                return None
            element, rect = found
            element = self._refine_disclosure(element, x, y)
            described = self._describe_element(element)
            # A rectangle here means `_popup_at` answered, which is also what
            # tells `_other_toplevel_of` to leave this element alone. So does
            # an owner `_live_at` recovered from a popup it had not seen open,
            # which has no rectangle to give but set the flag itself.
            if rect is not None:
                self._from_popup = True
            # A popup's item read after the popup closed reports a rectangle at
            # the far corner of the screen, which no point is inside; the one it
            # had while it was open is what the press landed in.
            return replace(described, extents=rect) if rect is not None else described
        except Exception:  # noqa: BLE001 - a stale tree raises freely
            self._forget_drop_down()
            return None

    def _forget_drop_down(self) -> None:
        """Take a press that named nothing as having closed an open list.

        Reached two ways, and the second is deliberate rather than the first
        one's reach being sloppy: `_live_at` found nothing, or it found
        something and the read that follows raised. The second discards state
        `_past_a_drop_down` may have *just* set -- an opening press over a
        covered box stores its key, and a `_describe_element` that then raises
        clears it, so the press that chooses from that list is read as another
        opener and names the box instead of the item. The choice is lost from
        the recording.

        That is the lesser of the two errors available here, which is why it
        stands. The read raises when the tree went stale under the pointer,
        and a list closing is exactly what makes it stale, so the state is as
        likely wrong as right. Keeping it instead means a press landing after
        the list has closed is read as a choice, and whatever sits under that
        point is recorded as an item the user picked -- a generated script that
        selects something nobody selected, which is the failure this whole
        drop-down path exists to prevent. Losing a choice degrades to a
        coordinate; inventing one does not degrade at all.
        """
        if self._spending:
            self._open_drop_down = None

    def _live_at(
        self, x: int, y: int, *, spend: bool
    ) -> tuple[Any, tuple[int, int, int, int] | None] | None:
        """The live accessible under this point, an open popup's items included.

        With the rectangle to describe it by where that is not the element's own:
        see `_element`. The single place an element is looked up, so a click and
        a check made on the same point cannot disagree about what is there.
        """
        popup = self._popup_at(x, y, spend=spend)
        if not isinstance(popup, _NoPopup):
            return popup
        # On native Wayland, name the coordinate by scoping `element_at` to the
        # clicked window's process: the unscoped call is refused there (a client
        # is never told its screen position), but a scoped one answers through
        # the window backend that placed the window -- the GNOME Shell
        # extension's geometry on Mutter. A window backend that publishes no pid
        # (COSMIC's toplevel protocol) leaves `_click_pid`
        # None, and the click falls to the effect log as before. Off Wayland,
        # or with no pid or no scope support, the ordinary unscoped call,
        # unchanged.
        if self.wayland and self._element_at_scopes and self._click_pid is not None:
            element = self.session.element_at(x, y, pid=self._click_pid)
        else:
            element = self.session.element_at(x, y)
        if element is None:
            return None
        if self._on_windows():
            return self._named_on_windows(element, x, y, spend=spend), None
        # Not on Windows, where UI Automation hit-tests popups itself and there is
        # nothing to remember: this would be up to `POPUP_WAIT_SECONDS` and a
        # subtree read over UI Automation on every press on a menu, for an answer
        # `_popup_at` never uses there.
        if element.role in MENU_OWNER_ROLES and not self._on_windows():
            if spend:
                # Looked at now, waiting a moment for it: a press is what opens a
                # popup, and this is the last time it can be seen open -- the
                # next press is consumed after the item it chooses has closed it.
                self._menu_owner = element
                self._popup_layout = self._await_popup(element)
                self._popup_seen = _now()
            else:
                # A rest on the entry the popup came from is consumed after the
                # press that opened it, and often after the popup has closed
                # again, so it must not replace what that press remembered with
                # nothing. It only takes over where a popup is really showing --
                # the pointer sliding from one menu-bar entry to the next.
                shown = self._visible_items(element)
                if shown:
                    self._menu_owner = element
                    self._popup_layout, self._popup_seen = shown, _now()
        elif spend and element.role in POPUP_ITEM_ROLES and not self._on_windows():
            owner = self._revealed_popup_owner(element)
            if owner is not None:
                # The popup it opened is still over the point, so the window
                # under it can be that popup rather than the owner's frame --
                # the same disagreement in form `_other_toplevel_of` exempts.
                self._from_popup = True
                return owner, None
        return element, None

    def _named_on_windows(self, element: Any, x: int, y: int, *, spend: bool) -> Any:
        """What UI Automation's answer at this point is to be named as."""
        element = self._past_a_bare_text_leaf(element)
        element = self._past_a_drop_down(element, x, y, spend=spend)
        if spend:
            self._remember_windows_popup(element)
        return element

    def _past_a_bare_text_leaf(self, element: Any) -> Any:
        """The control to name, where the hit test answered with its caption.

        UI Automation publishes a control's own text as an element inside it,
        and the hit test goes all the way down to that text. Its only action is
        "do default action", the shim every MSAA-bridged element carries, and
        invoking it fails or does nothing, so a click named for the text has no
        accessible route on replay.

        Measured on Windows: the cell of a `SysListView32` row, and in WPF and
        modern WinForms the caption of a check box, radio button, tab, list or
        tree item, menu entry and combo box.

        Two parents are taken, and only an immediate one: a list item, whose
        cells are named for themselves, and any control with the text's own
        name that publishes an action of its own. A parent that only shares the
        name, as a window or a group header does, is not what was clicked.

        A real text field is an `entry` on Windows, so nothing editable
        matches.
        """
        shim_only = element.actions == [DEFAULT_ACTION_SHIM]
        if element.role not in BARE_TEXT_ROLES or not shim_only:
            return element
        parent = element.parent
        if parent is None:
            return element
        if parent.role == "list item" or (
            element.name
            and parent.name == element.name
            and any(action != DEFAULT_ACTION_SHIM for action in parent.actions)
        ):
            return parent
        return element

    def _past_a_drop_down(self, element: Any, x: int, y: int, *, spend: bool) -> Any:
        """The combo box to name, where its list opened over the point.

        Resolved after the application has reacted, a press that opens a combo
        box can find the list already covering it: Qt puts the list's first
        item there for as long as it is open, and WPF slides its items over the
        box for a tenth of a second. The recording then chose an item nobody
        chose, from a list the replay had not opened.

        The item leads up to its box, and the box's rectangle holds the point,
        so the box is what was pressed, unless the press before this one opened
        it, which makes this the choice. An item outside the rectangle is
        always a choice, and so is one in a list that is always showing.

        `spend` says whether this is a press. Only a press opens or closes a
        list, so only one changes what is remembered.
        """
        box = element
        shown = None
        if element.role == "list item":
            for _ in range(_MAX_POPUP_ANCESTRY):
                box = box.parent
                if box is None or box.role == "combo box":
                    break
                if box.role == "list":
                    shown = box
        if box is None or box.role != "combo box":
            if spend:
                self._open_drop_down = None
            return element
        rect = self._extents(box)
        if shown is not None and self._always_showing(element, shown, rect):
            if spend:
                self._open_drop_down = None
            return element
        key = (box.pid, rect)
        opened = _same_drop_down(self._open_drop_down, key)
        over_the_box = rect is not None and _has_point(rect, x, y)
        if spend:
            self._open_drop_down = key if over_the_box and not opened else None
        return box if over_the_box and not opened else element

    def _always_showing(
        self, item: Any, shown: Any, box: tuple[int, int, int, int] | None
    ) -> bool:
        """Whether this list is a fixed part of its combo box, not a drop-down.

        A `CBS_SIMPLE` box, such as those in the classic Font dialog, draws its
        list under its entry and counts both in its rectangle. Measured on
        Windows 10: a list of 95 pixels starting 21 below the top of a box of
        120. A drop-down laid over its box can fit inside it too, with one item
        to show, but leaves no row free above itself.
        """
        inner, row = self._extents(shown), self._extents(item)
        if box is None or inner is None or row is None:
            return False
        return inner[1] - box[1] >= row[3] and inner[1] + inner[3] <= box[1] + box[3]

    def _revealed_popup_owner(self, item: Any) -> Any | None:
        """The control a press landed on, where the popup it opened answered.

        A press is resolved when it is *consumed*, which is after the
        application has reacted to it -- so a click that opens a drop-down is
        asked about at a moment when the drop-down is already on screen and
        over the very point that was clicked. GTK positions a combo box's
        popup so that the selected item sits on top of the combo, and
        publishes those items as children of the combo itself, so
        `element_at` answers with the item: smaller than the combo, equally
        covering the point, and no stacking order to tell it apart.

        Found live driving a GTK combo box: the press that opened it recorded
        as `gui.menu_item("Alpha").click()` -- an item nothing had chosen --
        and the replay raised `ValueError: negative coordinates
        (-2147483647, -2147483647)`, because a closed popup's items report the
        unplaced sentinel. Worse, the press that *did* choose an item was
        unnamed too: `_popup_at` only recognises a popup it saw opened, and
        this one never registered an owner, so the whole interaction came out
        wrong.

        Only reached where `_popup_at` had no popup to offer, which is what
        makes this the opening press rather than a choice from a popup already
        known to be open. The owner is the nearest ancestor that is not itself
        part of a popup -- the combo box, for a drop-down -- and naming it is
        both truthful about what was pressed and replayable, where naming the
        item is neither. Remembering the popup on the way past is what lets
        the *next* press be named from it.
        """
        owner = item
        for _ in range(_MAX_POPUP_ANCESTRY):
            try:
                owner = owner.parent
            except Exception:  # noqa: BLE001 - a popup closing mid-walk is ordinary
                return None
            if owner is None:
                return None
            if owner.role not in POPUP_ITEM_ROLES:
                break
        else:
            return None
        if owner.role not in MENU_OWNER_ROLES:
            # A menu bar or a window: the item was chosen from a popup this
            # resolver never saw open, not pressed to open one, so it is the
            # item that names the click.
            return None
        self._menu_owner = owner
        self._popup_layout = self._visible_items(owner)
        self._popup_seen = _now()
        return owner

    def _popup_at(
        self, x: int, y: int, *, spend: bool
    ) -> tuple[Any, tuple[int, int, int, int]] | _NoPopup | None:
        """A popup's item here and its rectangle; None if on none; else `_NO_POPUP`.

        `element_at` cannot see into a popup. The popup is a window of its own,
        stacked over the application, and no descendant of the frame the hit
        test starts from, so the point is answered for the widget *underneath*.
        Found live on MATE with pluma's File menu open: `New` came back as the
        toolbar's `Open` button, the recording said `gui.button("Open").click()`,
        and the script that replays it opens a file dialog instead of making a
        document -- clean, plausible, and wrong, because that button is the same
        process as the window and its rectangle does contain the point, which
        is everything the resolver checks. `Save` came back as the tab beneath it.

        The popup's own items are in the tree, though, and are found by looking
        inside the menu that was opened, so the click is named for what it
        pressed. A menu is opened by a click on something whose role says so, so
        the last such element the pointer resolved to is remembered rather than
        every menu in the application being searched on each click.

        **The popup is usually gone by the time the press is consumed.** Choosing
        an item closes the menu, the recorder handles events after they happen,
        and a closed item has no rectangle -- so the first version of this,
        which looked at the popup as it stood, passed every test and changed
        nothing in a live recording: the press was consumed a moment after the
        popup had closed, and the hit test named the toolbar button again. So
        the popup is looked at while it is open (`_live_at`, right after the
        click that opened it) and its layout kept, and a press is answered from
        that layout when the popup itself has gone.

        A kept layout must not outlive its popup, or a later click on the widget
        that was underneath would be answered with a menu item. It is spent by
        the press that chooses an item -- `spend` -- and by any press outside the
        popup, and it expires after `POPUP_MEMORY_SECONDS`.

        Nothing that is not a press spends it, and that is the whole list rather
        than the hover it was first written for: a rest (consumed alongside the
        press that ended it, so it must not use the popup up first), a check, a
        keystroke while the menu is open, a scroll through a long menu, and the
        pointer fallback a run of typing lands on when focus named no field.
        Each resolves a coordinate the popup happens to be over without
        anything having been pressed there, and each one that spent the layout
        took the choosing click's name with it.

        A keystroke is on that list because of the keys that *work* a menu,
        and one key is not one of those: Escape cancels the popup, and a
        layout kept past that named a later click for an item that had gone.
        That is a fourth case rather than either rule -- not a press, and not
        an observation either -- and it is `popup_dismissed_by`, which the
        normalizer calls because the key is the only thing that knows.

        A press on an entry that opens a submenu is handled either way, and
        which way depends on the role that platform gives such an entry. Over
        UI Automation it is an ordinary `menu item`, so the press spends this
        layout and remembers the submenu in its place (`_remember_submenu`).
        Over AT-SPI it is itself a `menu`, so the layout stands -- the parent's
        entries are still reachable -- and the submenu's items are appended to
        it (`_extend_with_submenu`). Both exist because the choice made from
        the submenu is consumed after *that* has closed.

        Inside the popup but on no item -- a separator, a gap -- is answered
        None, which is a coordinate, and never the hit test: whatever it would
        name is under the popup and is not what was clicked.

        On Windows UI Automation hit-tests a popup that is still open, but the
        same race applies once it has closed, and there the owner is the popup
        itself -- see `_remember_windows_popup`, the only thing that sets one.
        """
        owner = self._menu_owner
        if owner is None:
            return _NO_POPUP
        shown = self._visible_items(owner)
        if shown:
            self._popup_layout, self._popup_seen = shown, _now()
        elif (
            self._popup_layout is not None
            and _now() - self._popup_seen <= POPUP_MEMORY_SECONDS
        ):
            shown = self._popup_layout
        if not shown:
            self._forget_popup()
            return _NO_POPUP
        left = min(rect[0] for _, rect, _ in shown)
        top = min(rect[1] for _, rect, _ in shown)
        right = max(rect[0] + rect[2] for _, rect, _ in shown)
        bottom = max(rect[1] + rect[3] for _, rect, _ in shown)
        if not _has_point((left, top, right - left, bottom - top), x, y):
            # Only a press outside dismisses a popup. A rest outside it -- on the
            # menu-bar entry it came from, typically -- does not, and is consumed
            # after the press that opened the popup and before the one that
            # chooses from it.
            if spend:
                self._forget_popup()
            return _NO_POPUP
        under = [entry for entry in shown if _has_point(entry[1], x, y)]
        if not under:
            return None
        item, rect, role = min(under, key=lambda entry: entry[1][2] * entry[1][3])
        if spend:
            if role in MENU_OWNER_ROLES:
                self._extend_with_submenu(item, shown)
            else:
                self._forget_popup()
                self._remember_submenu(x, y, item)
        return item, rect

    def _visible_items(
        self, owner: Any
    ) -> list[tuple[Any, tuple[int, int, int, int], str]]:
        """The items of a menu's popup that have a rectangle, which means it is open.

        A closed item reports a position at the far corner of the screen (see
        `_placed`), so nothing has to be told when a menu opens or closes: an item
        with a real rectangle is showing.
        """
        try:
            items = self.session.elements(
                within=owner, predicate=lambda e: e.role in POPUP_ITEM_ROLES
            )
        except Exception:  # noqa: BLE001 - a menu that closed mid-read is closed
            return []
        shown = []
        frozen = self._on_windows()
        for item in items:
            try:
                rect = self._extents(item)
                if rect is not None and _placed(rect):
                    # Frozen on Windows: UI Automation destroys a closed
                    # popup's items, so the live one would be unreadable by the
                    # time the press that chose it is described. See `_Frozen`.
                    kept = _freeze(item) if frozen else item
                    if kept is not None:
                        shown.append((kept, rect, item.role))
            except Exception:  # noqa: BLE001 - an item can go stale under the read
                continue
        return shown

    def _await_popup(
        self, owner: Any
    ) -> list[tuple[Any, tuple[int, int, int, int], str]] | None:
        """Look for a menu's popup, waiting a moment for the application to open it.

        Bounded by the clock and not by a count of looks, because a look is a
        round trip per item: a drop-down of hundreds of entries would otherwise
        cost that many times over before giving up on a click that never opened
        anything. It always looks once, and never again after the time is up.
        """
        deadline = time.monotonic() + POPUP_WAIT_SECONDS
        while True:
            shown = self._visible_items(owner)
            if shown:
                return shown
            if time.monotonic() >= deadline:
                return None
            time.sleep(POPUP_POLL_SECONDS)

    def _forget_popup(self) -> None:
        """Stop believing any popup is open."""
        self._menu_owner = None
        self._popup_layout = None

    def _live_item_for(self, described: Any) -> Any:
        """The live item a remembered popup's description stands for, if any.

        `_state` reads `text`, `checked` and `checkable`, which a `_Frozen`
        snapshot deliberately does not carry -- it holds what naming an element
        needs. Every item of a remembered Windows popup is one, so a check made
        inside a menu that was still open raised on the first attribute and the
        observation was dropped to "this is showing", with the live item right
        there to read. Paired by role and name, which is what `_state` checks
        the reading against anyway.
        """
        owner = self._menu_owner
        if owner is None:
            return None
        try:
            items = self.session.elements(
                within=owner,
                predicate=lambda e: (
                    e.role == described.role and (e.name or "") == described.name
                ),
            )
            return next(iter(items), None)
        except Exception:  # noqa: BLE001 - a popup closing mid-read is ordinary
            return None

    def _extend_with_submenu(
        self,
        entry: Any,
        shown: list[tuple[Any, tuple[int, int, int, int], str]],
    ) -> None:
        """Add the submenu this entry has just opened to the kept layout.

        The AT-SPI counterpart of `_remember_submenu`, and it is a separate
        method because the two platforms put a submenu's entry under a
        *different role*. Over UI Automation it is an ordinary `menu item`
        that reports `expandable`, so the press that chose it spends the
        layout and the submenu is remembered in its place. Over AT-SPI the
        entry is itself a `menu` -- `POPUP_ITEM_ROLES`' own comment says so --
        which is in `MENU_OWNER_ROLES`, so it took the branch that spends
        nothing and remembers nothing, and the submenu was never snapshotted
        at all. Measured on Qt and GTK: the submenu leaf was then named for
        whatever lay under the closed submenu, which is the shape
        `_popup_at`'s own opening paragraph describes one level up.

        **Why the existing snapshot does not already cover it.** A submenu's
        items are descendants of the top-level menu, so `_visible_items` would
        find them -- but only once they are placed, and the press being
        described here is the one that opens them. The layout kept a moment
        ago holds the parent's items and the submenu's entry, not the
        submenu's own leaves, and by the time the leaf is chosen the whole
        menu has closed and there is nothing live left to read.

        So the submenu is waited for, through the same `_await_popup` a
        menu-bar press uses, and its items are *appended* rather than read
        afresh from the owner: the parent's entries are still wanted (the
        pointer can slide back up to them), and appending costs no second
        subtree walk. An entry whose submenu never opens -- a disabled one --
        costs `POPUP_WAIT_SECONDS` once and leaves the layout as it was.

        Nothing is done on Windows, where the `menu item`/`expandable` path
        above has it, and where appending to a layout of `_Frozen` snapshots
        would mix the two kinds.
        """
        if self._on_windows():
            return
        opened = self._await_popup(entry)
        if not opened:
            return
        self._popup_layout = shown + opened
        self._popup_seen = _now()

    def _remember_submenu(self, x: int, y: int, item: Any) -> None:
        """Remember the popup a submenu's own entry has just opened.

        An entry that opens a submenu is an ordinary `menu item`, not a menu
        owner, so the press that opened the submenu has just spent the popup it
        was chosen from -- and the press that chooses from the submenu is
        consumed after *that* has closed too, which is the race
        `_remember_windows_popup` exists for, one level down. Without this the
        choice from a submenu was named for whatever lay underneath, on a menu
        item that is a bare coordinate the moment the window moves.

        The snapshot's own `expandable` decides it, before anything live is
        read: over UI Automation a read is a round trip, and every ordinary item
        in a menu would pay it for an answer that is always no.

        The element is then read live, because a `_Frozen` holds what naming an
        item needs and not the parent chain and child list
        `_remember_windows_popup` has to walk. Checked to be the item that was
        chosen -- role and name, the same identity `_state` checks -- so a popup
        that opened *over* the point cannot be remembered in its place.
        """
        if not self._on_windows() or not getattr(item, "expandable", None):
            return
        try:
            live = self.session.element_at(x, y)
            if live is None or live.role != item.role or (live.name or "") != item.name:
                return
        except Exception:  # noqa: BLE001 - a popup closing mid-read is ordinary
            return
        self._remember_windows_popup(live)

    def _remember_windows_popup(self, opener: Any) -> None:
        """On a press that opened a Win32 menu, remember the popup's layout.

        The race `_popup_at` describes is not a Linux one. UI Automation does
        hit-test an open popup, but the press that chooses an item is consumed
        after the item has closed the menu, and then the point answers with
        whatever was underneath. Measured on Windows 11 against a real menu
        bar: a synthetic click on `Actions` then on `Do Thing` recorded the
        second as `page tab 'General'`, the control behind the popup, and the
        replay never chose the item. A person's click is saved by the tenth of
        a second the button is held; one injected by another tool -- a replay
        being recorded, say -- is not.

        The popup is found where UI Automation actually puts it: a `menu`
        named after its menu-bar item, as a child of the application's
        *window* rather than of the item (measured on the same probe; the item
        itself has no children at all). The opener is recognised by being an
        expandable `menu item`, which is what UI Automation makes a menu-bar
        entry. Waited for for `POPUP_WAIT_SECONDS`, as `_await_popup` does,
        since the application opens it after the press.
        """
        try:
            if opener.role != "menu item" or not opener.expandable:
                return
            window = opener
            for _ in range(_MAX_POPUP_ANCESTRY):
                window = window.parent
                if window is None:
                    return
                if window.role in WINDOW_ROLES:
                    break
            else:
                return
            name = opener.name
            deadline = time.monotonic() + POPUP_WAIT_SECONDS
            while True:
                for child in window.children:
                    if child.role != "menu" or child.name != name:
                        continue
                    shown = self._visible_items(child)
                    if shown:
                        self._menu_owner = child
                        self._popup_layout, self._popup_seen = shown, _now()
                        return
                if time.monotonic() >= deadline:
                    return
                time.sleep(POPUP_POLL_SECONDS)
        except Exception:  # noqa: BLE001 - a window closing mid-walk just has no popup
            return

    def _describe_element(self, element: Any) -> ElementRef:
        """Snapshot a live accessible as the durable reference a recording keeps."""
        return ElementRef(
            role=element.role,
            name=element.name or "",
            description=element.description or "",
            path=_ancestry(element),
            extents=self._extents(element),
            pid=element.pid,
            actions=tuple(element.actions or ()),
            expanded=element.expanded,
            selectable=element.selectable,
        )

    def _extents(self, element: Any) -> tuple[int, int, int, int] | None:
        """The element's screen rectangle, where the session serves one."""
        try:
            rect = self.session.extents(element)
        except Exception:  # noqa: BLE001
            return None
        if not rect:
            return None
        x, y, width, height = (int(v) for v in rect)
        return (x, y, width, height)


_MAX_FORMER_TITLES = 4
"""How many earlier titles one lookup may accept. An editor retitles itself on
every keystroke, and the earliest is the one the window most likely had."""

PASSWORD_ROLE = "password text"
"""The role a password field reads back as, in pyguitest's vocabulary."""


def _secret_focus() -> Target:
    """Keyboard focus is in a password field that cannot be used as a locator.

    `focused` refuses an element it cannot tie to a window on the recorded
    display -- one that publishes no process id, one whose process owns no
    window here, one whose description could not be read. Each refusal is
    right about *naming* the field and was wrong about what it threw away
    with it: the role had already been read, and `None` told the normalizer
    nothing was known about where the keys were going. So a password typed
    into a field whose window could not be established was written into the
    script in clear -- a sandboxed application on X11 is the ordinary way to
    get there, since its accessibility bridge and its window belong to
    different processes.

    What comes back carries the role and nothing a script could be built
    from: no name, so it is never taken as the field the text went into, no
    window and no position. It is the same shape as a password entry that
    publishes no accessible name, which the normalizer already withholds.
    The cost is the safe one -- where the focused password field really does
    belong to another display, a run typed here is withheld rather than
    recorded.
    """
    return Target(
        x=0,
        y=0,
        element=ElementRef(role=PASSWORD_ROLE),
        reason=(
            "keyboard focus was in a password field that no window on the "
            "recorded display accounts for, so it names nothing and the text "
            "typed there is withheld"
        ),
    )


_GA_ROOTOWNER = 3
"""`GetAncestor`'s flag for the root of the owner chain -- the visible window a
pseudoconsole belongs to, where the console window itself is hidden."""


def _console_owner_pid() -> int | None:
    r"""The pid of the window that hosts this process's console, on Windows.

    Asked of Windows rather than inferred from the process tree, because the
    two disagree exactly where it matters. Under Windows Terminal -- the default
    on Windows 11 -- `GetConsoleWindow` answers a hidden `PseudoConsoleWindow`,
    and `GetAncestor(..., GA_ROOTOWNER)` from it is the visible
    `CASCADIA_HOSTING_WINDOW_CLASS` window, which is Microsoft's own documented
    route to "the terminal I am running in". Measured on Windows 11 with a
    console started through Explorer: the launching chain was `python` ->
    `cmd.exe` -> `explorer.exe` -> `svchost.exe`, and the window's owner was
    `WindowsTerminal.exe`, in none of it.

    Private DLL handles, so the prototypes set here are not written onto the
    shared `ctypes.windll` objects other code in the process reads. None off
    Windows, when there is no console (a GUI launcher, a service), or when any
    call fails: an unanswerable question is not a reason to stop recording.
    """
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    try:
        kernel32 = ctypes.WinDLL("kernel32")
        user32 = ctypes.WinDLL("user32")
        kernel32.GetConsoleWindow.argtypes = ()
        kernel32.GetConsoleWindow.restype = wintypes.HWND
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        )
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    except (OSError, AttributeError):
        return None
    console = kernel32.GetConsoleWindow()
    if not console:
        return None
    owner = user32.GetAncestor(console, _GA_ROOTOWNER) or console
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(owner, ctypes.byref(pid))
    return int(pid.value) or None


def _parent_pids_windows() -> dict[int, int]:
    r"""Pid -> parent pid, from Toolhelp, on Windows.

    `ps` does not exist there, so the Unix reader below returns nothing and
    the recorder stopped excluding its own terminal -- which is the whole
    point of the walk. Seen in a real Windows recording: the generated script
    waited for a window titled `C:\WINDOWS\system32\cmd.exe -
    pyguitest-recorder -o script3.py --save-session session3.json`, the very
    console the recorder was running in, under a title that only exists while
    a recording is being made and so can never match on replay.

    `CreateToolhelp32Snapshot` is the same route pyguitest's own
    `wait_for_process` takes, and `PROCESSENTRY32W` is declared here rather
    than imported from it because a private name in another package is not an
    interface. `dwSize` is *validated* by the API, so a wrong layout is a
    refusal rather than a wrong answer.
    """
    import ctypes

    loader = getattr(ctypes, "WinDLL", None)
    if loader is None:
        return {}

    class _Entry(ctypes.Structure):
        """`PROCESSENTRY32W`: one row of the snapshot, the exe name last."""

        _fields_ = [
            ("dwSize", ctypes.c_uint32),
            ("cntUsage", ctypes.c_uint32),
            ("th32ProcessID", ctypes.c_uint32),
            # ULONG_PTR, so pointer-width: anything narrower puts every field
            # after it at the wrong offset on 64-bit.
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", ctypes.c_uint32),
            ("cntThreads", ctypes.c_uint32),
            ("th32ParentProcessID", ctypes.c_uint32),
            ("pcPriClassBase", ctypes.c_int32),
            ("dwFlags", ctypes.c_uint32),
            ("szExeFile", ctypes.c_uint16 * 260),
        ]

    try:
        kernel32 = loader("kernel32", use_last_error=True)
    except OSError:
        return {}
    kernel32.CreateToolhelp32Snapshot.argtypes = (ctypes.c_ulong, ctypes.c_ulong)
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    for name in ("Process32FirstW", "Process32NextW"):
        function = getattr(kernel32, name)
        function.argtypes = (ctypes.c_void_p, ctypes.POINTER(_Entry))
        function.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    invalid = (1 << (8 * ctypes.sizeof(ctypes.c_void_p))) - 1
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if not snapshot or snapshot == invalid:
        return {}
    parents: dict[int, int] = {}
    try:
        entry = _Entry()
        entry.dwSize = ctypes.sizeof(_Entry)
        found = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while found:
            parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            found = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return parents


def _ancestor_pids(limit: int = MAX_ANCESTRY) -> list[int]:
    """This process's ancestors, nearest first, up to `limit` of them.

    Read from `ps` rather than `/proc`, in one call: FreeBSD without
    linprocfs has no `/proc` at all, and this runs once at startup where a
    subprocess costs nothing. An unreadable process table is not fatal --
    the caller still ignores this process itself, as it always has.

    Windows has no `ps`, so the call below raised `FileNotFoundError`, was
    swallowed, and left the ancestry empty -- silently turning off the
    terminal exclusion this exists for. `_parent_pids_windows` is that
    platform's answer.
    """
    if is_windows():
        return _walk_parents(_parent_pids_windows(), limit)
    try:
        result = subprocess.run(
            ["ps", "-eo", "pid=,ppid="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    parents: dict[int, int] = {}
    for line in (result.stdout or "").splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0].isdigit() and fields[1].isdigit():
            parents[int(fields[0])] = int(fields[1])
    return _walk_parents(parents, limit)


def _walk_parents(parents: dict[int, int], limit: int) -> list[int]:
    """This process's ancestors out of a pid -> parent map, nearest first.

    Bounded by `limit` and by the walk reaching a root, and by `seen`: a
    process table read while processes are exiting can hand back a cycle,
    and a pid whose parent has been reused can point back down its own
    chain. Neither is a reason to hang at startup.
    """
    chain: list[int] = []
    seen = {os.getpid()}
    pid = os.getpid()
    while len(chain) < limit:
        pid = parents.get(pid, 0)
        if pid <= 1 or pid in seen:
            break
        seen.add(pid)
        chain.append(pid)
    return chain


def _ancestry(element: Any) -> tuple[tuple[str, str], ...]:
    """The (role, name) chain from the application root down to this element.

    Kept so an ambiguous name can be disambiguated by where it sits rather
    than by index, which is the locator that breaks the moment a toolbar
    gains a button.
    """
    path: list[tuple[str, str]] = []
    current = element
    for _ in range(MAX_DEPTH):
        try:
            parent = current.parent
            if parent is None:
                break
            path.append((parent.role, parent.name or ""))
        except Exception:  # noqa: BLE001
            break
        current = parent
    return tuple(reversed(path))


def _in_flatpak(pid: int | None) -> bool:
    """Whether this process runs inside a Flatpak sandbox.

    Asked the way xdg-desktop-portal asks it: Flatpak puts this file at the
    root of every sandbox it builds, and nowhere else. False wherever there is
    no `/proc` to ask, which is every platform Flatpak does not run on.
    """
    return pid is not None and os.path.exists(f"/proc/{pid}/root/.flatpak-info")


def _is_bus_proxy(pid: int | None) -> bool:
    """Whether this process is a sandbox's `xdg-dbus-proxy`."""
    # Guarded like `_in_flatpak` above, not left to f"/proc/None/comm"
    # raising FileNotFoundError: that worked only by accident of formatting,
    # and the title-match fallback really does call this with a pid of None.
    if pid is None:
        return False
    try:
        with open(f"/proc/{pid}/comm", "rb") as comm:
            return comm.read().strip() == b"xdg-dbus-proxy"
    except OSError:
        return False


def _ancestry_toplevel(element: ElementRef) -> str:
    """The name of the nearest toplevel an element's ancestry names, stripped.

    Nearest-to-element first, the order `_best_owner` and `_path_toplevel` both
    read `path` in and for the reason the latter argues: the toplevel an element
    is *inside* is the one that says which window it belongs to.

    Stripped, because every caller compares this against a `WindowRef.title`,
    and that side has already been through `_identify`'s own strip. Unstripped,
    the two disagreed in form only: the measured case is a KDE caption carrying
    a trailing space, where the pid-less ownership match (`_focus_element_in`,
    `_owner_of`) refused a correctly focused widget and the click degraded to a
    bare coordinate, while `_best_owner` fell back to "whichever window came
    first" -- the answer that comparison exists to replace.

    An unnamed nearest toplevel still answers the empty string, which every
    caller reads as "ownership not established" rather than walking further
    out. That is deliberately not `_path_toplevel`'s rule, which skips an
    unnamed entry: this is a question about the window an element belongs to,
    and a toolkit that publishes no name for the frame directly above it has
    not answered it.
    """
    name = next(
        (name for role, name in reversed(element.path) if role in WINDOW_ROLES),
        "",
    )
    return (name or "").strip()


def _window_title(window: Any) -> str:
    """A live window's title, stripped for comparison -- see `_ancestry_toplevel`.

    `session.windows()` hands over the caption as the compositor published it,
    so this is the side `_identify` has not been through yet.
    """
    return (getattr(window, "title", "") or "").strip()


def _now() -> float:
    """The clock a remembered window lookup ages by.

    Monotonic, so an adjusted system clock cannot make an old answer look new. A
    function rather than a call inline so a test can move time without touching
    the `time` module every other thing in the process reads.
    """
    return time.monotonic()
