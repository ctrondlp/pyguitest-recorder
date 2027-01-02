"""Render canonical events as pyguitest source.

Everything emitted here is checked against the installed pyguitest: the
generator asks `pyguitest.Session` whether a method exists before it will
emit a call to it, and `validate` compiles the finished file, checking `gui.*`
calls against `Session` and attribute reads on an element against `Element` --
the two surfaces a generated script calls through. A recorder whose output
does not import is worse than no recorder, and the failure mode is silent --
a plausible-looking script that names a function the library does not have.

Three emission rules carry the design.

*Elements lead, coordinates follow.* A click on a widget AT-SPI could name
becomes `gui.button("Save").click()`, not a coordinate -- and where the
element offers a selection rather than an activation, as a page tab, a list
row, a table row or cell and a tree item do (`_SELECT_ROLES`; a radio button
does *not*, see the test that pins it), it becomes
`gui.element(role=Role.TREE_ITEM, name="Q1").select()` instead. Only an element
that offered neither falls to a coordinate: KDE's QML-based Kickoff menu
publishes labels with no click or press action, where `Element.click()` would
fail at replay on every compositor without GNOME's ponytail daemon. Coordinates
are the last resort otherwise, in the order window-relative then absolute,
because a coordinate is the one locator guaranteed to break when the window
moves.

*Scripts declare what they need.* Every generated file opens with
`gui.require(...)` naming the capabilities it uses. A recording made on X11
and replayed on Wayland should fail on the first line with a typed exception,
not halfway through with a click that went nowhere.

*Waits are synchronization, not sleeps.* The analyzer infers wait events; this
module renders them. `gui.wait(...)` appears only where nothing better could
be inferred, and says so in a comment.

*Public API only, and nothing of its own.* Every call in a generated script is
a method or property pyguitest publishes, and the only thing the file defines
is `main`. A private name in the output is a dependency on an implementation
detail, and a helper function written into a script is extensibility in the
wrong repository: the library the script runs against is pyguitest, so that is
where a capability belongs. `tests/test_generator.py` asserts both, because
the generator once wrote private helpers into every script that needed one
(`_HELPER_SOURCE`, removed in 0.2.0).
"""

from __future__ import annotations

import ast
import builtins
import importlib.util
import inspect
import keyword
import math
import re
import shutil
import subprocess
import sys
import textwrap
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, fields, replace
from typing import Any, Literal

from ..model import (
    CHECKS,
    Assertion,
    Click,
    Comment,
    Drag,
    ElementRef,
    Event,
    HotKey,
    KeyStroke,
    MouseMove,
    Pause,
    Recording,
    Scroll,
    Sync,
    Target,
    TextInput,
    WaitForElement,
    WaitForIdle,
    WaitForWindow,
    WindowActivate,
    WindowRef,
    describe_assertion,
)
from ..platforms import element_api, is_macos, plain_name

__all__ = [
    "GeneratorOptions",
    "PythonGenerator",
    "generate",
    "validate",
    "ValidationError",
]

PROFILE = "pyguitest-0.41"
"""The API profile this generator targets, recorded in the output header.

Bumped with the pyguitest whose surface the emitted calls were actually
checked against, not with this package's own version. It is what tells a
reader of a two-year-old generated script which API it was written for, and
what `--regenerate` re-renders against when that API has moved on.

0.15.0 was the release whose `WINDOW_CAPTURE` reaches macOS, so the three
platforms this recorder captures on are the three whose native per-window
capture the library now has. Nothing this generator emits needed it -- a
script generated here still replays under 0.14.0 -- but the header is a claim
about what was checked, and the check was against this, which is the same
claim `pyproject.toml`'s floor makes.

0.16.0 is the first step in a while whose changes reach calls this generator
emits rather than only calls it never writes. Five of them: a Windows
`gui.tap_key(...)` carried no scan code and no extended bit, so `Home`, an
arrow or Right Ctrl arrived as a key no keyboard sends; `expect_checked` read
a selected Windows radio button as unchecked; macOS `double_click()` sent two
single clicks, so a Cocoa application saw no double click at all;
`gui.drag(...)` moved the pointer without posting the drag events a held
button requires; and `find_window`/`wait_for_window` named the window behind
one it shared a title with. Nothing emitted here names a method 0.15.1
lacked, so this is not a step `validate()` could have caught -- an older
install simply gets one of those calls wrong, which is what the floor is for.

0.18 is the release that ships `Session.require_version`, which is what
`GeneratorOptions.require_version` emits -- and the call's own argument is
derived from this constant (`_require_version_line`), so the version a
generated script demands and the profile its header claims are one value,
not two.

0.19 is where `Session.drag()` and `check_region()` were hardened -- a drag
whose glide dies now releases the button rather than leaving it stuck, and a
fractional capture region is covered rather than silently truncated. Nothing
this generator emits names an API 0.18 lacked, so a script generated here
still replays under 0.18; the bump is the "what was checked against" claim,
kept level with `pyproject.toml`'s floor as every bump before it has been.

0.20 is the 0.16.0 shape again rather than the 0.19 one: it reaches a call
this generator emits, and reaches it by fixing what an older install gets
*wrong* rather than what it lacks, so `validate()` could not have caught it.
`gui.focus_window(...)` -- written for every window a recording switches to
-- abandoned its own retry on the first failure: one transient refusal
consumed the whole `attempts` budget, on the single call whose purpose is
out-waiting a window manager that grants focus late. A generated script
replaying under an older pyguitest therefore types into whatever held focus
instead, which is the failure mode the call exists to prevent. 0.20 also
exports `KeymapWarning` from the package root, which is the name
`--quiet-keymap-warning` scripts filter on; emitting the public spelling is
only safe because this floor guarantees it is there.

0.24 is a pairing step and nothing more. Nothing new is emitted and no
replay is fixed by it: the floor moves because `PROFILE` names the pyguitest
a generated script's header claims it was checked against, and that claim
has to be the version `validate()` actually ran under. pyguitest 0.24.0 does
change answers a replayed script can see -- `wait_for_window` picks the last
of several same-titled windows rather than the first, and macOS
`activate_window()` refuses where it used to half-succeed -- so a script
generated here is checked against those answers and says so.

0.25 is the 0.16.0/0.20 shape again rather than the pairing step 0.24 was:
it reaches a call this generator emits, and reaches it by fixing what an
older install gets *wrong* rather than what it lacks, so `validate()` could
not have caught it. The call is `gui.focus_window(...)` once more -- written
for every window a recording switches to -- and the fix is downstream of the
very macOS change 0.24 paired against. 0.24 made macOS `activate_window()`
refuse where it used to half-succeed, but it refused with
`CapabilityUnsupported` -- the one exception `focus_window` reads as "asking
is impossible", so it gives up at once rather than spending its `attempts`
budget. On macOS, then, `focus_window` had quietly lost the retry that is
its entire reason for being: a single focus-stealing-prevention refusal, the
transient contest the loop exists to out-wait, consumed the whole call. 0.25
makes that activation refusal a plain `PyGUITestError`, which falls into the
retry branch, so `focus_window` asks again -- pausing between attempts --
and the "no owning process" case alone keeps the `CapabilityUnsupported`
fast-fail it genuinely wants. A generated script's `focus_window(window)`
therefore behaves differently on macOS under 0.24 than under 0.25, which is
exactly the "an older install gets it wrong rather than lacks it" case the
floor exists for.

0.26 is a pairing step again, the 0.24 shape rather than 0.25's: nothing new
is emitted and no replay is fixed by it, but `PROFILE`'s claim has to stay
the version `validate()` actually ran under. pyguitest 0.26.0 adds
`close_window`, `maximize_window`/`is_window_maximized`, `drag_element`, and
`expect_enabled`/`expect_disabled`/`expect_value` -- none of which this
generator emits -- and makes `focused()`/`focus_tracking_works()` answer
`None`/`False` rather than raise `CapabilityUnsupported` on a session with
no element backend. The resolver already caught that exception broadly
(`DesktopResolver.focused()`'s `except Exception`), so nothing here was
relying on the old behaviour either. A script generated here is checked
against 0.26 and says so; nothing about what it replays changes. The
*patch* floor, though, is 0.26.1 -- see `FLOOR`: a key name this generator
emits was refused on one platform until then, and a minor-line profile
cannot say so.

0.23 is a load-bearing floor rather than a pairing step, and it is the first
one whose reason is a *platform* rather than a call. Nothing new is emitted:
`window_element()` and `Element.focus()` -- both of which this generator
started writing in recorder 0.17.0 -- are present in 0.22.0, so `validate()`
would pass against it. What an older pyguitest gets wrong is the replay.
Measured on one recorded script replayed across seven desktops: under 0.22.0 a
Mac composes no input backend at all from a plain `connect()`, so the script
raises `CapabilityUnsupported` on its first statement; `role="page tab"` and
`role="list item"` match nothing there, so a recorded tab or row click cannot
resolve; and on COSMIC every key that is not typed text is silently dropped,
which loses the Return that commits a `set_text`. 0.23.0 fixes all four. So a
script generated here replays on five of seven desktops under 0.22.0 and on
all seven under 0.23.0 -- which is exactly the "an older install gets it
wrong rather than lacks it" case the floor exists for, the same shape as
0.16.0 and 0.20.

0.21 is both shapes at once. The 0.16.0 one: `Element.click()` -- written
for every click this generator resolved to an element -- now takes a
control's `activate` action as a last resort on any non-text role, where
0.20 fell straight through to a coordinate click. Measured live on GTK4
4.24.1 (pyguitest-torture-test's Containers page): a `GtkExpander` publishes
`activate` and nothing else, so a recorded click on one replayed under 0.20
as a coordinate click -- and where the toolkit publishes no usable position
either, as GTK4 does not under X11, never drove the control at all. The
0.18 one: `Role.SWITCH`, `Role.TREE_TABLE` and `Role.LEVEL_BAR` are
new, and `_ROLE_CONSTANTS` renders those three roles through them rather
than as string literals, which `validate()` would (rightly) report under an
older install -- so emitting them is only safe because this floor
guarantees they are there. The same release also changes what reaches the
resolver at capture time from an application whose AT-SPI screen
rectangles cannot be believed -- GTK4 4.24.1, where every widget reports
(0, 0) under X11 as under Wayland: `extents()` now places such an element
by its window-relative rectangle and the window's real position rather
than answering (0, 0, w, h), and `element_at` asks the application in
window coordinates rather than passing it over, so a click on a GTK4
window resolves to the widget under it where it used to resolve to
nothing. And `Role.ALERT` / `Role.FILE_CHOOSER` are new as window roles
there, which `_WINDOW_ROLES` below mirrors.

0.38 is the first step in a while that buys this generator *nothing* --
its addition is `Session.expect_focused`, which nothing here emits and the
resolver does not read. It moves anyway, and deliberately: the profile is a
claim about which pyguitest `validate()` checked the emitted calls against,
and the suite now runs against 0.38.0, so leaving it at 0.37 would make the
header name a release this output was no longer verified on. A step that
buys nothing is still a step that happened.

0.39 is the other kind -- a requirement, not a pairing step. This generator
renders a recorded Super/Windows chord as send_keys' `#` sigil, and below
0.39.0 that sigil resolved to the `Meta_L` keysym on the x11, eiinput and
xdotool transports -- level 2 of the *Alt* key on a default XKB keymap, so
a recorded Super+E replayed as Alt+E there and as the real Super key
everywhere else. 0.39.0 makes `#` the Super key on every backend
(confirmed on the wire: Super_L keycode 133 against Alt_L 64 on a live
X11 session), which is the one meaning a recording can rely on.

0.40 is a requirement for the same reason, on the `&` sigil. This generator
renders a recorded AltGr chord as `&(...)`, and below 0.40.0 Windows pressed
the right Alt alone for it, which on a layout without a third level is plain
Alt: a menu accelerator in place of the chord that was recorded. 0.40.0
presses Ctrl with it, which is what AltGr is there. The same release has
`expect_window` answer with the focused window when several share a title,
where Sway, Hyprland, KDE and GNOME could hand back the one behind it.

0.41 is a requirement twice over. A chord on the Pause key renders as
`{PAU}`, which does not exist below it. And a horizontal scroll recorded on a
Mac is written with positive `dx` meaning right, which `macquartz` scrolled
left before 0.41.0 -- so an older one replays it backwards with no error.
"""

FLOOR = "0.41.0"
"""The oldest pyguitest a generated script replays correctly on every platform.

What `--require-version` writes into a script (`_require_version_line`), and
the same release `pyproject.toml` pins -- `tests/test_docs.py` holds the two
level. PROFILE names the *minor line* the output was checked against, and a
floor that is only a minor line cannot say "0.26.0 gets one emitted call
wrong": the generator emits `Prior` and `Next` for Page Up/Down, from both
the evdev and win32 keysym tables, and macOS refused both until 0.26.1
taught `macquartz` the X11 spellings. A script generated under 0.26.0 that
asked for "0.26" would therefore have passed its own floor on a Mac and
raised on the first page key. So the floor carries the patch, and it moves
only when a patch release fixes what an emitted call *gets wrong*; a patch
that fixes nothing a script replays leaves it where it is. It always lies on
PROFILE's line, which the test suite also holds -- so when that line
advances with a pyguitest minor, the floor follows to its `.0`, because a
header must not claim a profile its own floor predates. 0.29.0 carries new
emitted API, not only a pairing step: `_ROLE_CONSTANTS` now renders
`Role.POPUP_MENU`, `Role.MENU_BAR` and `Role.TOOL_TIP`, which pyguitest
introduced there, so a generated script that names one of those roles -- a
Qt popup menu, a menu bar, a tooltip resolved under the pointer -- needs
0.29.0 and `validate()` against an older one would reject it.

0.30.0 is a pairing step, not new emitted API: nothing here renders a call
that release introduced. It does change what one emitted construct *does* on
a Mac, which is the kind of thing a floor exists to pin -- an AltGr chord,
which `_sendkeys_modifiers` spells `&(…)`, used to type a literal ampersand
into the application there because `macquartz` had no entry for the sigil and
the character fell through to the literal path. 0.30.0 refuses it instead. A
script generated here and replayed under 0.29.0 on macOS therefore does the
wrong thing silently where this floor does it loudly, which is reason enough
for the step on its own.

0.31.0 is a pairing step and nothing more: its addition is
`Session.keymap_safe`, a read about whether typed text can be trusted to
arrive as written, which a generated script has no reason to make -- it types
what was recorded and asserts on what the application did with it. Nothing
here renders a call that release introduced, and no emitted construct behaves
differently under it, with one exception that is not about what is emitted:
0.31.0 withholds the four window operations only a window manager can carry
out where none is running, having declared them and done nothing before. A
replay on a bare X server with no manager now raises at a move, resize,
maximize or close instead of passing while the window stays put -- louder,
and not a reason the floor had to move, since every session with a manager is
unaffected.

0.32.0 is a pairing step too, and the one release here whose change the
*record* side wants rather than merely tolerates. It adds no call: what moves
is which member of a composite serves the window family on COSMIC and niri,
where a session that also composes `x11` had been answering `windows()` from
the member that cannot see a native Wayland client -- so every window lookup
on those desktops found nothing. The resolver reads windows through exactly
that surface (`window_at`, `windows`), which is where a generated script's
`within=` scope for each element lookup comes from, so a recording made on
either desktop under 0.31.0 could not name its window. Nothing emitted here
renders differently; the floor moves because a script this generator writes
needs a version where that lookup works.

0.33.0 is a pairing step, and a record-side one again rather than something a
generated script replays differently. It adds no call: what moves is that
`element_at` on X11 now names the item in an open popup menu covering a point
where it used to answer the widget drawn behind it -- Qt exposes an open menu
as a descendant of the item that opened it, inside the one frame, so the
frame's own point query could not see into the popup's separate native
window. The resolver reaches `element_at` as a fallback where its own
popup-layout snapshot (`DesktopResolver._popup_at`) did not already name a
coordinate click, so what improves is a recording's fallback naming of a
click over an open popup. Nothing emitted here renders differently, and a
generated script -- which names such a click by role and name and a
coordinate, neither touched by `element_at` -- *does* the same thing on
replay under 0.32.0 and 0.33.0. A script generated with `require_version`
still opens with `gui.require_version(FLOOR)`, which was 0.33.0 at that step
and refused to run under 0.32.0 -- the gate working as the floor intends, not
a change in what the script does -- so the floor moved because `PROFILE`
names the pyguitest the output was checked against, and that check then ran
under 0.33.0.

0.34.0 is a pairing step, and a record-side one in the same vein as 0.32.0 --
a change the record side wants rather than merely tolerates. It adds no call:
what moves is that pyguitest now identifies the compositor of a session that
names no desktop but has a live one -- the shape an SSH-driven capture takes,
with only `WAYLAND_DISPLAY` and the bus address exported -- by asking the
session bus. Before, such a session fell back to a generic composition with
none of the compositor's own backends, so on an SSH-driven KDE or GNOME
recording the members that place and scope windows (`kdotool`, `kwinevents`,
`kscreen`; the GNOME Shell extension) did not join, and the resolver's
`within=` scope and window naming -- which read those members through
`window_at`/`windows` -- had nothing to work from. Nothing emitted here
renders differently, and a generated script replays the same under 0.33.0 and
0.34.0; the floor moved because `PROFILE` names the pyguitest the output was
checked against, and that check then ran under 0.34.0.

0.35.0 breaks that run of pairing steps: it is a requirement of what this
version emits. A tap of the context-menu key is emitted as `Menu`, and
pyguitest's uinput backend held no name for it until 0.35.0 -- the name fell
through to the kernel's `KEY_MENU`, a remote-control "show menu" key, where
the physical key beside the right Ctrl is `KEY_COMPOSE`. So the script
pressed a key no application reads as Menu, and nothing raised.

The same release makes a second class of name refuse honestly rather than
silently do nothing: uinput's virtual device declares the keyboard range
alone, and 0.35.0 refuses a name resolving outside it instead of writing a
code the kernel discards. The names that reach that refusal are `F13`-`F24`,
`Cancel` and `Help` -- which the *Windows* capture table emits, since Windows
has virtual keys for all of them -- and `F15` is the one worth knowing,
because it is the canonical keep-awake key this package's own injected-key
note is written around. (Not the keypad or lock keys: `KP_7` (71),
`Num_Lock` (69) and `Print` (99) are all inside the declared range and always
reached the kernel. Their fix in this version is a *spelling* one, on the
recorder's side -- see `backends/_evdev_keysyms` -- and owes nothing to the
floor.) `tests/test_keysyms.py` holds the fourteen as a named limit.

Record-side besides: 0.35.0 fixes `element_at` over an open menu on macOS and
typing on non-Latin-1 X11 layouts, both paths the resolver reads.

0.36.0, 0.36.1 and 0.37.0 are one step, taken at 0.37.0, and record-side
throughout: nothing this generator emits renders or replays differently under
any of the three, and `locate_image` -- the call 0.36.1 and 0.37.0 are mostly
about -- is one this generator has never emitted. What moves is what the
*record* side can read about the session it is watching.

The reason the step had to be taken is in 0.37.0, and it is `screens()` on
sway. A switched-off output was reported straight through as a zero-sized
screen carrying `scale=None`, and two places here divide by that number.
`DesktopResolver._any_screen_scaled` reads it inside a blanket `except` and
answers "nothing is scaled" on the `TypeError` -- the one safeguard against
the Wayland physical/logical mismatch, inert, exactly as it was on KDE before
pyguitest 0.30.0 gave KWin a `SCREEN_INFO` member at all. And
`Recorder._environment` builds `environment.screens` as a list comprehension
over the same values, so the `TypeError` there costs the recording its whole
screen block, replaced by a "capability probe failed" note. Measured both:
the resolver's is order-dependent, since `any()` short-circuits past a
disabled output that sorts after a scaled one, while the environment block's
is not -- a comprehension visits every screen, so one disabled output loses
the block either way. A recording made on a sway session with any output
switched off therefore carried no record of the session's own geometry, and
believed an unscaled desktop. 0.37.0 leaves disabled outputs out of
`screens()`, which closes both without a change on this side.

0.36.0 and 0.36.1 ride along, and each is a reading the record side wants.
0.36.0 has `x11.screens()` answer every RandR monitor rather than the single
X screen holding them, so a dual-head X11 recording's `environment.screens`
carries the two outputs it was made on instead of one rectangle their
combined size -- which is what the scaled-session opening note reasons over.
0.36.1 and 0.37.0 together give every backend that reports screens an answer
for `desktop_region()`, which is the rectangle `locate_image` maps a match
back through; this generator emits no such call, so that is a pyguitest-side
fix a hand-written script benefits from and a generated one does not reach.
"""

# AT-SPI roles pyguitest gives a dedicated accessor. Anything else is reached
# through the general `element(role=..., name=...)` form.
#
# "button" is the same role as "push button": at-spi2 renamed the enum member
# without changing its integer, so which string a recording carries depends on
# the version it was made against. at-spi2 2.61.1 emits only "button", so
# without this entry the sugar never fired on a current desktop and every
# recorded button came out as the longhand `element()` form. "push button menu"
# is the same button with a menu attached, as some builds of Qt report it.
_SUGAR = {
    "push button": "button",
    "button": "button",
    "push button menu": "button",
    "check box": "checkbox",
    "combo box": "dropdown",
    "menu item": "menu_item",
    "link": "link",
}

# The `gui.*` calls that hand back an Element, so `validate` can check what is
# called on one against the installed `Element` -- see _unknown_api. The sugar
# names come from _SUGAR rather than being listed again: an accessor added there
# is covered the moment it can be emitted. The rest are the other ways a
# pyguitest script gets an Element, which a hand-edited generated file may use.
_ELEMENT_FACTORIES = frozenset(_SUGAR.values()) | {
    "element",
    "text_field",
    "window_element",
    "root_element",
    "element_at",
}

_TEXT_ROLES = frozenset({"entry", "text", "password text"})


def _opening_clicks(recording: Recording) -> set[int]:
    """`id()` of each Click the recording shows opened a window.

    Which is a click that must not go through the accessible action -- see
    `_effective_click_via` for the measurement. The evidence is already in the
    recording by the time this runs: the synchronization analyzer puts a
    `WaitForWindow` after a click whose window appeared, which is the same
    observation ("a new toplevel showed up because of this") read for a
    different purpose.

    The read has to be narrower than the evidence, though, because that
    analyzer mints a `WaitForWindow` in front of the recording's first *touch*
    of any window it has not seen before -- a window that had been open the
    whole time included, since all the wait decides there is where the
    generator's lookup lands. So the wait alone does not say a click opened
    anything, and two things narrow it.

    The search stops at the next *input*, which owns whatever followed it, and
    at anything saying time passed where the pointer was: a pause, or the idle
    wait a pause becomes where the window was already known. Without those, a
    click in one window, a long idle, and then a click into a long-open second
    window credited the first click with opening it, and sent it down the
    pointer route -- past the `select()`, `expand()` and `focus()` rungs that
    are the right rendering for what it actually did.

    And the window that appeared has to belong to the clicked window's
    *process* -- `_opened_in_the_same_process`, which is what this credit is
    about rather than a proxy for it.

    **A pointer move is deliberately not on that list**, though it was for one
    round. It cost more than it bought: measured through the real pipeline, a
    genuine opener is *followed* by a move more often than not -- click
    Confirm, look away while the dialog paints, click OK -- and the hover the
    normalizer emits for that rest is then the only event between the click
    and the dialog's wait, with the pause rule never firing because under a
    second of idle is under `pause_threshold`. Clearing the opener there put
    the measured GTK deadlock back on the commonest shape there is, to reject
    a case the process check already rejects. Under `record_motion` it was
    worse: every position is a `MouseMove`, so the route a click rendered
    through became a property of that setting.

    **The limit, stated because the reset list looks wider than it reaches.**
    Where a long pause is followed directly by the first touch of an unseen
    window, the analyzer does not leave the pause in front of that wait -- it
    *converts* it into the wait (`sync._resolve`'s window rule, which consumes
    the `Pause` and returns a `WaitForWindow` in its place). So nothing stands
    between the click and the wait, and such a click is still credited with
    opening a window that may have been open all along -- where that window is
    another of the same application's. Separating a pause-derived wait for a
    genuinely opening dialog from one for a window the person simply turned to
    differs only by duration, and no threshold was invented for it here.
    `Pause` stays in the list below for the shapes that do reach it -- a
    recording with sync inference off, a hand-edited session, a pause the
    window rule declined -- and
    `test_a_wait_derived_from_the_pause_still_credits_the_click` pins the
    limit so it is a known cost rather than a surprise.
    """
    found: set[int] = set()
    opener: Click | None = None
    for event in recording.events:
        if isinstance(event, Click):
            opener = event
            continue
        if isinstance(event, WaitForWindow):
            if opener is not None and _opened_in_the_same_process(opener, event.window):
                found.add(id(opener))
            # Either way the recording has moved on to another window, so the
            # next wait is not this click's to be credited with either.
            opener = None
            continue
        if isinstance(
            event, (KeyStroke, HotKey, TextInput, Drag, Scroll, Pause, WaitForIdle)
        ):
            opener = None
    return found


_GTK_MENU_OPENER_ROLES = frozenset({"menu", "toggle button"})
"""What a GTK3 menu is opened from: a menu bar's slot, and a `GtkMenuButton`."""

_MENU_WALK_KEYS = frozenset(
    {"Up", "Down", "Left", "Right", "Return", "KP_Enter", "space"}
)
"""Keys whose effect in an open menu depends on which item is selected.

Home and End are not among them: GTK3 goes to the first or last item wherever
the selection was.
"""


def _menu_walk_clicks(recording: Recording) -> set[int]:
    """`id()` of each Click that opened a menu then worked from the keyboard.

    GTK3 opens a menu with nothing selected for a pointer press, and with its
    first item already selected for the accessible action. So Down, Return
    after `click()` chose the *second* item where the recording chose the
    first, and the script exited 0. Measured on Cinnamon under X11 and on
    GNOME and COSMIC under Wayland, for a menu bar and a `GtkMenuButton`; GTK4
    and Qt menus, and combo boxes, answer both routes alike.

    Only the next input counts, and only a key in `_MENU_WALK_KEYS`: a menu
    whose item was clicked, or picked by its mnemonic, does not depend on the
    selection. A `Comment` (the normalizer's stand-in for a key it could not
    name) and an `Assertion` (the check chord) are real keys pressed in
    between, so they end the window exactly as a named key does; recorded
    motion and the wait events do not -- the pointer moving over an open menu
    changes the selection, but the keys after it still read whatever is
    selected, which is the property that decides the route.

    The role test knowingly overmatches: a `GtkMenuButton` publishes `toggle
    button`, the same role as every ordinary toolbar toggle, and the
    recording carries nothing that tells the two apart. For a toggle that
    opens no menu the pointer route this forces is merely the slower correct
    route, where the action route on a real menu chose the wrong item -- the
    asymmetric cost is why the doubt goes to the pointer.
    """
    found: set[int] = set()
    opener: Click | None = None
    for event in recording.events:
        if isinstance(event, Click):
            element = event.target.element
            opener = (
                event
                if event.button == 1
                and event.count == 1
                and element is not None
                and element.role in _GTK_MENU_OPENER_ROLES
                else None
            )
        elif isinstance(event, KeyStroke):
            if opener is not None and event.key in _MENU_WALK_KEYS:
                found.add(id(opener))
            opener = None
        elif isinstance(event, (Assertion, Comment, HotKey, TextInput, Drag, Scroll)):
            opener = None
    return found


def _opened_in_the_same_process(opener: Click, appeared: WindowRef | None) -> bool:
    """Whether this window can be the one the click left a handler running for.

    The credit exists for one measured failure and nothing else: an accessible
    action that opens a modal leaves a nested loop inside its handler, and
    every *later action in that application* then waits behind it -- see
    `_effective_click_via`. A toplevel belonging to another process cannot be
    that loop, and the clicks that follow it are answered over a different
    bridge connection, so the opener there has no reason to leave the ladder.

    Which also happens to be the evidence that separates a genuine opener from
    the recording simply turning to a window that was open all along: a
    dialog is its application's, and the window somebody turns to usually is
    not. Not always -- a second document window of the same application is the
    residual, and the pause and idle rules are what cover that one.

    Unknown is read as yes. A window backend that publishes no pid (COSMIC's
    toplevel protocol) leaves this unanswerable, and the two
    ways of being wrong are not symmetric: a wrong rejection is a script that
    opens a dialog and then silently does nothing, a wrong credit is a
    `click(via="pointer")` where a `select()` would have read better.
    """
    clicked = opener.target.window
    if clicked is None or appeared is None:
        return True
    if clicked.pid is None or appeared.pid is None:
        return True
    return clicked.pid == appeared.pid


def _continued_runs(recording: Recording) -> set[int]:
    """The runs into a field of unknown content that was typed into before.

    What a password field held is never read, so `prior_text` cannot say that
    such a run adds to an earlier one: a password typed around a press of Num
    Lock came back as its last part alone, each part having replaced the one
    before. The recording itself says it. Keystrokes are right whatever
    happened in between, too, because a field emptied by its application takes
    them the same way, and one emptied by hand was emptied by recorded keys.
    """
    found: set[int] = set()
    typed: set[tuple[str, str, tuple[tuple[str, str], ...]]] = set()
    for event in recording.events:
        if not isinstance(event, TextInput):
            continue
        element = event.target.element if event.target else None
        if element is None:
            continue
        field_key = (element.role, element.name, element.path)
        if event.prior_text is None and field_key in typed:
            found.add(id(event))
        typed.add(field_key)
    return found


def _caret_clicks(recording: Recording) -> set[int]:
    """The clicks that placed a caret a later run of typing went in at.

    One pass over the recording, pairing each caret-sensitive `TextInput` with
    the click that focused its field: the nearest preceding `Click` on that
    same field, which is what the person used to put the caret where they
    wanted it. Nothing between the two has to be skipped by kind -- a pause, a
    hover, a wait all leave the caret alone -- so the search is simply
    backwards for the first click on that element, and it stops at a click
    elsewhere, which would have moved the caret out of this field. It stops at
    an earlier run of typing too: that one left the caret after its own text,
    as `set_text` does, so this one goes on from there.

    A run with no such click (one reached by Tab, by an accelerator, or by the
    application focusing the field) pairs with nothing, and needs nothing: the
    keystrokes that moved the focus are already in the script, so whatever
    caret the toolkit leaves is the caret the recording had.
    """
    found: set[int] = set()
    continued = _continued_runs(recording)
    for index, event in enumerate(recording.events):
        if not isinstance(event, TextInput) or _replaces_the_value(event, continued):
            continue
        element = event.target.element if event.target else None
        if element is None:
            continue
        for earlier in reversed(recording.events[:index]):
            if not isinstance(earlier, (Click, TextInput)):
                continue
            clicked = earlier.target.element if earlier.target else None
            if clicked is None or isinstance(earlier, TextInput):
                break
            if (clicked.role, clicked.name, clicked.path) != (
                element.role,
                element.name,
                element.path,
            ):
                break
            found.add(id(earlier))
            break
    return found


def _replaces_the_value(event: TextInput, continued: set[int]) -> bool:
    """Whether setting this field's value is the same act as the run recorded.

    True for a field that was empty when the typing began, where the two end
    with the field holding exactly the same string -- and `Element.set_text` is
    then the better rendering by a distance: it needs no caret, no rectangle
    and no click action, and it replays on a bridge that will not say whether
    an entry can be clicked at all.

    False for a field that already held something. `set_text` would throw that
    text away and pay no attention to where in it the person was typing, so a
    recording of inserting a word into a sentence replayed as a field holding
    the word alone -- generated from a public API, syntactically perfect, and a
    different act from the one recorded. Those runs are emitted as the
    keystrokes they were.

    `None` is the empty case deliberately: a recording made before
    `prior_text` existed, a sensitive run (never read, so the secret cannot
    reach the recording by this hand either), a field whose text the bridge
    would not give up. Every one of them renders exactly as it did before this
    existed, which is also the rendering five platforms' live runs measured --
    unless it is one of the `continued` runs, which `_continued_runs` found to
    add to text typed earlier in the recording.

    The prefix test is the race named on `TextInput.prior_text`: the read
    happens as the run opens and the application may already have taken the
    first character or two, so a field that reads as the beginning of what was
    typed is one that was empty a moment earlier. It costs the pathological
    case of a field holding `Ad` typed into with `Ada`, which renders as a
    replacement -- and buys every ordinary login form keeping the rendering
    that was measured on it.
    """
    if id(event) in continued:
        return False
    prior = event.prior_text
    return prior is None or not prior or event.text.startswith(prior)


# Roles whose click *is* a selection, so `select()` is tried ahead of
# `click()` where the element offers both. Windows publishes `do default
# action` on nearly everything, and a tree row's default action there is a
# double click -- it toggles the row rather than selecting it. Not every
# selectable role: an AT-SPI menu item carries SELECTABLE too, and selecting
# one only highlights it where the recording chose it.
#
# `radio button` is deliberately **not** here, though it was until the
# cross-platform matrix measured it. The two bridges disagree about the
# control: at-spi reports a Qt radio as `selectable=False` with actions
# ("Set Focus", "Toggle"), while UIA reports `selectable=True` with
# ("do default action", "invoke", "select", "toggle"). So this rung only ever
# fired for a *Windows* recording -- and `select()` is the one verb at-spi
# refuses, raising ElementNotActionable mid-script. Measured on the fixture,
# two runs per route per box:
#
#                    Mint/X11   Hyprland   Windows 10
#     select()         0/2        0/2          2/2
#     click()          2/2        2/2          2/2
#     do_action(Toggle) 2/2       2/2          0/2
#
# `click()` is the only verb that works everywhere, and `clickable` is true
# for a radio on both bridges (`toggle` and `invoke` are both in
# `_CLICK_ACTIONS`), so dropping the role here sends both platforms' radios
# down `_click_call` to the one call that ports. A Windows-recorded script
# lost its radio *and* everything after it on every at-spi box before this.
_SELECT_ROLES = frozenset(
    {"page tab", "tree item", "list item", "table row", "table cell"}
)

# Roles that live inside a menu, whose presence is transient on Windows: UIA
# only has a popup's content while the popup is open, and a Win32 menu
# animates open after the click on its opener returns -- so the read-once
# locator the other roles use raced it. Measured on Windows 10 19045, two
# identical replays of one recording: run A clicked 'Do Thing', run B raised
# ElementNotFound on the same line. AT-SPI is unaffected either way (it
# publishes menu content statically, closed or open), and the waiting form
# resolves immediately there -- so the wait costs nothing where the race
# cannot happen.
_MENU_ROLES = frozenset({"menu", "menu item", "check menu item", "radio menu item"})

_MENU_WAIT = 10.0
"""Seconds a generated script waits for a menu's content to appear.

Bounded, unlike `expect_element`'s own default: a menu that never opens
should fail the script in seconds, not hang it."""

# Role value -> the Role enum member name, for readable output.
_ROLE_CONSTANTS = {
    "push button": "PUSH_BUTTON",
    "button": "PUSH_BUTTON",
    "push button menu": "PUSH_BUTTON",
    "toggle button": "TOGGLE_BUTTON",
    "check box": "CHECK_BOX",
    "radio button": "RADIO_BUTTON",
    "link": "LINK",
    "text": "TEXT",
    "entry": "ENTRY",
    "password text": "PASSWORD_TEXT",
    "spin button": "SPIN_BUTTON",
    "combo box": "COMBO_BOX",
    "list": "LIST",
    "list item": "LIST_ITEM",
    "menu": "MENU",
    "menu item": "MENU_ITEM",
    "check menu item": "CHECK_MENU_ITEM",
    "radio menu item": "RADIO_MENU_ITEM",
    "page tab": "PAGE_TAB",
    "table cell": "TABLE_CELL",
    "tree item": "TREE_ITEM",
    "slider": "SLIDER",
    "icon": "ICON",
    "label": "LABEL",
    # pyguitest 0.21.0's three GTK4 roles -- `GtkSwitch`, `GtkColumnView` and
    # `GtkLevelBar`. The floor is what makes naming them safe: `validate()`
    # checks every `Role.X` against the installed pyguitest, and an older
    # one has no such members.
    "switch": "SWITCH",
    "tree table": "TREE_TABLE",
    "level bar": "LEVEL_BAR",
    # pyguitest 0.29.0's additions, named for the same reason and made safe by
    # the same floor: `popup menu` is Qt's spelling for an opened menu (GTK
    # says `menu`), and `menu bar` and `tool tip` are the strings every
    # backend already produced that gained a constant there. A recording
    # resolves any of them as the element under the pointer -- a submenu
    # navigated, a tooltip hovered -- and `validate()` checks each against
    # the installed pyguitest, which the floor holds at 0.29.0.
    "popup menu": "POPUP_MENU",
    "menu bar": "MENU_BAR",
    "tool tip": "TOOL_TIP",
}


_RESERVED = frozenset({"gui", "pyguitest", "os", "re", "time", "Capability", "Role"})
"""Names the generated module binds itself, which a window must not take.

A window titled "gui" would otherwise produce `gui = gui.expect_window(...)`,
rebinding the session over itself. That compiles, passes validation, and then
fails several lines later with an unrelated AttributeError.
"""

_BUTTONS = {2: "middle", 3: "right"}
"""Button numbers named, for the comment explaining a coordinate fallback."""

_SENDKEYS_SPECIAL = frozenset("^%+~#&(){}")
"""Characters send_keys reads as syntax; braced when one is the key itself."""

_UNATTRIBUTED_SETTLE = 0.3
"""Seconds waited before a pointer action whose target resolved to no window
at all.

Reproduced live on KDE: dismissing GNOME Text Editor's own in-window
"Discard changes?" sheet with two clicks close together in time recorded
with zero window attribution both times -- the *recording's* resolver came
up with nothing, and a user's own recorded pause was too short to notice
(under `normalize.py`'s `pause_threshold`), so nothing told the generator
this transition needed a moment. `target.window is None` is the one case a
generated script has *nothing* grounding the point in -- not a window, not
an element -- so it is also the one case worth a small unconditional safety
margin rather than trusting the point is already valid the instant it is
used.
"""

_AWAITS_A_KEY_ACTION = (TextInput, KeyStroke, HotKey, Click, Drag, Scroll)
"""Events that deliver input, and so must not arrive before the window the
keystroke before them opened.

Deliberately not `MouseMove`: positioning the pointer is harmless against a
window that has not appeared, and the click that follows the move is in this
tuple and carries the wait instead. Deliberately not `Pause` or any of the
explicit waits, which are already the gap they stand for.
"""

_KEY_ACTION_CONSUMING_WAITS = (Pause, WaitForIdle)
"""Events that already sleep for the interval a keystroke left behind.

`Pause` *is* a recorded idle, and `WaitForIdle` waits on the application, so
either way the seconds are in the script and the settle below would be a
second helping of the same gap. Deliberately not the waits for a window or an
element: those return as soon as the thing is there, which for a window that
is already open is immediately, so they do not stand for the gap -- the same
reason `_SEPARATES_CLICKS` leaves them out.
"""

_SEPARATES_CLICKS = (
    Pause,
    WaitForIdle,
    Sync,
    TextInput,
    KeyStroke,
    HotKey,
    Drag,
    Scroll,
    WindowActivate,
)
"""Events that genuinely put time between two clicks, for the settle below.

Deliberately a list of what *does* separate rather than "anything that is
not a click". Binding a window does not: `gui.expect_window(...)` for a
window that is already open -- the desktop, a panel -- returns immediately,
and a `WaitForWindow` for one is rendered as that same instant lookup.
Treating it as separation is what left a MATE Applications menu with no
pause at all between the click that opens it and the click meant to pick an
item out of it: the second click landed before the menu had drawn, the menu
took the click as a dismiss, and the application never started. Found live.
A comment is not separation either, for the same reason -- it emits no code.
"""

_HOVER_WAIT_CAP = 2.0
"""Longest wait a recorded hover is replayed as, in seconds.

A hover only has to last until the interface responds to it -- a submenu
opens in a fraction of a second. Past that the pointer was resting because
the person was reading, or thinking, or answering the door, and replaying
that faithfully would only make the script slow.
"""

_WAIT_INTERVAL = 0.5
_IDLE_INTERVAL = 0.2
"""How often a generated wait asks its question, in seconds.

Stated in the file rather than left to pyguitest's defaults, so that the
cadence the numbers beside it were tuned against is visible where they are
and cannot move under them. The two are named per call rather than shared
because they answer different costs: every check an element wait makes is an
accessibility-tree walk, which is reason enough not to tighten it, while
`wait_for_idle` reads a process's CPU and can afford a fifth of a second. Both
values are the defaults of the calls they are written into
(`Session.wait_for_element`, `Session.wait_for_idle`).

Window waits take no interval, because `Session.expect_window` has no such
parameter -- there is no cadence here for this generator to state. Whether the
wait it makes is answered by an event feed or by a poll is pyguitest's own
business, and it depends on two things at once: the backend, and whether the
wait names a title or an `app_id`. A title wait is answered by `WINDOW_EVENTS`
where the desktop offers one -- GNOME Shell, KWin, niri, sway and Windows --
and polls everywhere else, macOS and every X11 session included; an `app_id`
wait, which is what this generator writes on XWayland, polls on all of them.
The feed is the exception rather than the rule, which is why no one number
belongs in the file: where the wait polls, the cadence is pyguitest's default
to choose, and it chooses it per call.
"""

_INPUT_EVENT_DELAY = 0.15
"""Seconds the generated session pauses after each synthesised input event.

`Session`'s own default is `0.0`, and pyguitest documents what that costs for
a script that drives real input -- which is what every script generated here
is. Two separate measurements, both in pyguitest's own docs:

- A pointer click arriving before the move in front of it has been processed.
  `connect()`'s docstring: the application gets the button event before it has
  acted on the motion, the click is simply lost, no exception -- just a control
  that never responds. Found on two driver scripts independently, both of which
  "ran for a long time looking fine because nothing checked that each click
  actually landed", and `event_delay=0.15` turned a high silent-miss rate into
  a clean run. That is this number, and it is what the torture-test drivers
  have carried since.
- A key arriving before the one in front of it has been registered.
  pyguitest's `docs/validation.md`: `gui.send_keys("7*6~")` against mate-calc
  on a plain `connect()` left the entry reading `7x6` with no result -- the
  trailing Enter visibly did nothing -- and the same call evaluated every time
  under `connect(event_delay=0.05)`. Generated scripts emit `send_keys` for
  chords and `tap_key` for single keys, both of which go through the calls that
  charge this.

So the generated `connect()` names it rather than taking the default. The cost
where it is not needed is near zero by `Session`'s own design: only
`move_mouse`, `press_button`, `release_button`, `double_click`, `scroll`,
`glide`, `move_mouse_naturally`, `press_key` and `release_key` charge it. A
drag or a shaped move pays once for the whole gesture, not once per
interpolated point; `type_text` is paced by `key_delay` and does not charge it
at all; and a named element's `click()`, `focus()`, `select()` or an `expect_*`
charge nothing, because no input event is synthesised. `_connect` therefore
emits it only for a script that actually drives one of those paths, which is
also why a fully semantic script's `connect()` is unchanged.
"""

_DROPPED = "dropped"
"""`_emit_named_click`'s third answer: handled, and nothing replays.

Truthy on purpose -- the caller's `if` must still keep the coordinate
fallback from running -- but distinguishable from True, because the
targeting summary counts what is *in* the file and a click that rendered
only a comment is not in it. Two paths answer this: a double-click on a
disclosure triangle, whose pair cancels out, and the action route refusing
a click whose element offers it no action.
"""

_NO_CHECKS = (
    "this script checks nothing: it replays the interaction and passes as long "
    "as nothing raises, which it will do just as happily against an "
    "application that did none of what it was told. Record the run again, "
    "holding the check key over whatever should have changed -- the title bar "
    "that should say Saved, the row that should be gone -- or add a "
    "gui.expect_* call by hand where the result matters"
)
"""The warning for a generated script that verifies nothing.

The distinction a recorder cannot make for anybody, said in the file rather
than left to the README: a recording of actions is a replay, and a replay is
not a test. Everything else this generator warns about is a thing it could not
do; this is the one that is about what the person recording did not ask for --
and the cheapest of the lot to fix, since the check key is one chord during
the next run.

Deliberately no chord named here. `Settings.check_key` holds the default and
the capture side owns it, so a chord written into this constant would be the
copy that goes stale when a recording was made under a configured one.
"""

_PACED_CAPABILITIES = frozenset(
    {"POINTER_MOVE", "POINTER_BUTTON", "POINTER_SCROLL", "KEY_EVENT"}
)
"""The capabilities whose calls charge `event_delay`, so a script that records
one of them is a script `_INPUT_EVENT_DELAY` is for.

Read off the `Session` methods that call `_after_event`, which is the only
thing that spends the delay. `TEXT_ENTRY` is deliberately not here:
`Session.type_text` paces itself with `key_delay` and charges no event delay at
all, so a recording of typing alone would be given a number that does nothing.
`TIMING`, `WINDOW_*`, `ELEMENT_*` and `INPUT_SYNC` are not input at all.
"""

_COORDINATE_CLICK_SETTLE = 0.5
"""Seconds inserted between two coordinate clicks `normalize.py` recorded as
separate, back to back, with nothing rendered in between.

Reproduced live on GhostBSD/MATE: `double_click_interval` (0.4s) is how
close together two clicks have to be for `normalize.py` to merge them into
one double click, but only a gap of `pause_threshold` (1.0s) or more becomes
an explicit `Pause`/`gui.wait(...)`. A real gap in between -- long enough
that two clicks were genuinely separate, too short to be worth a comment --
falls through both and is silently dropped, so the generated script issues
them back to back. Replayed against a real recording of clicking a GNOME
Text Editor window's close button three times, that turned into a
double-click on the *app's own* header bar a fraction of a second later than
intended -- close was never given a chance to register before the pair
after it read as one gesture, and it toggled maximize instead. Fixed here,
not in `normalize.py`: the dropped gap is real but its exact duration is not
worth reconstructing, only that replay must not let two clicks the recording
already decided were separate collapse back into one on replay.
"""

_DISCLOSURE_GUTTER = 40
"""Pixels left of a row's own rectangle its disclosure triangle can sit in.

The generator's copy of the width `windows/resolver.py` measures with, kept
equal deliberately: the resolver is what decides a click landed on a row's
disclosure triangle rather than its cell, and this is what tells the two
renders apart afterwards. The strip is read half-open in both -- `x` below the
cell's own left edge, `y` below the row's own bottom -- so the two also agree
on which row a point on an edge between two rows belongs to. A GTK3 tree row
is *opened* by a single click in that strip -- measured live: the triangle is
about 30px left of the cell's x, a click on the cell body only selects, and a
double click toggles twice and leaves the row as it was.
"""

_KEY_ACTION_SETTLE_FLOOR = 0.15
_KEY_ACTION_SETTLE_CAP = 1.0
"""The window a dropped gap after a keystroke is restored within.

`normalize.py` turns an idle of `pause_threshold` (1.0s) or more into an
explicit `Pause`. Anything shorter is dropped entirely -- and a keystroke is
exactly where that costs a replay, because a chord routinely *opens* something
the next line then types into. `Win+R`, `Ctrl+O`, `Alt+F4`, or an Enter that
submits a dialog all put a window on screen that was not there a moment ago.

Measured on a real Windows 11 recording of `Win+R`, `cmd`, Enter: the recorded
gaps were 0.59s, 0.53s, 0.69s and 0.49s -- every one of them real, every one
under the threshold, so all four were dropped and the script fired the chord,
the text and the Return back to back. Replayed, the Run dialog had not taken
focus before the text arrived, so it stayed open and no console appeared. The
reported symptom was "it acts like it didn't tap Return, or did it too fast",
which is precisely right.

The *recorded* gap is restored rather than a fixed constant, because the
recording already knows it -- `_COORDINATE_CLICK_SETTLE` had to invent 0.5s
only because the gap it stands for is genuinely unknowable by then. The floor
keeps a run of held-down or fast-repeated keys (arrow navigation, a typed
accelerator) from gaining a wait between every pair; the cap keeps a long
think before the next keystroke from becoming a long sleep, which is what
`pause_threshold` is for and what a `Pause` would already have said.
"""

_WAYPOINT_TOLERANCE = 8
"""Pixels a recorded path may sit off the line between its neighbours and still
be dropped as detail, when a route is being replayed as waypoints.

The same number as the analyzer's `motion_threshold`, deliberately: that is
already this codebase's line between "the pointer meant this" and "the pointer
was passing through", drawn at 8px to tell a click from a drag. A recorded path
is mostly samples of travel between two or three real turns, so thinning to it
is what turns hundreds of motion events into a handful of corners.
"""

_NATURAL_MOTION = "move_mouse_naturally"
"""The Session method a shaped move needs, asked of the installed pyguitest.

Not every pyguitest has it -- it is newer than the release this package's floor
names -- so a session without it renders the teleport it would have emitted
anyway, and says so in a warning, rather than emitting a call that imports
cleanly and fails at replay. Same degradation `ELEMENT_GEOMETRY` already gets.
"""

_MODULE_DUNDERS = frozenset({"__name__", "__file__", "__doc__", "__spec__"})
"""Names every module is given without assigning them, for the unbound check."""


class ValidationError(Exception):
    """Generated source that does not compile, or names a function pyguitest lacks."""


@dataclass
class GeneratorOptions:
    """How to render a recording. Mirrors the CLI and configuration file."""

    locators: Literal["element", "relative", "absolute"] = "element"
    """Preferred locator. Each falls back to the next on the way to absolute."""

    motion: Literal["teleport", "natural", "recorded", "verbatim"] = "teleport"
    """How to render a pointer move. Off is the old behaviour, deliberately.

    `teleport` is `gui.move_mouse()`, exactly as recorded: the pointer is never
    anywhere in between. Fine for a click, and wrong for anything that watches
    the pointer on its way -- a hover reveal, a hot corner, a menu that opens
    on the approach. This stays the default because `_move` also positions the
    pointer before a click or a scroll, where the path was incidental: shaping
    those would put a derived 0.25-1.5s in front of every click in the script,
    which is the slowdown `_HOVER_WAIT_CAP` exists to avoid.

    `natural` is `gui.move_mouse_naturally()`, one call carrying the
    recording's own endpoints and a path pyguitest shapes -- the same script
    length as a teleport, and a much better account of the travel. Turn it on
    for a recording whose hover and approach behaviour matters.

    `recorded` goes further and puts the route itself back, as `via=` waypoints
    thinned to the corners that mattered. It is one of the two that can make a
    script long, which is why it is asked for rather than assumed.

    `verbatim` is every position the recording has, each with the wait that
    preceded it -- the only value that replays the *timing* too, since every
    other one drops it and leaves the travel to a shaper or to no clock at all.
    That is what a gesture whose meaning is in when the pointer was where needs:
    a menu row that opens its submenu once the pointer has hovered it, and pops
    down when the pointer leaves for long enough, is decided by those intervals
    and not by the route alone. It is the longest by a wide margin -- a few
    hundred positions per few seconds of motion, so a thousand-line script for
    one menu trip -- and it wants `record_motion` for anything to replay.
    """

    click_via: Literal["auto", "pointer", "action"] = "auto"
    """The route a named element's `click()` is emitted with, or the ladder.

    See `Settings.click_via` for the three routes and what each is for; this
    is the generator's own copy, so a caller building `GeneratorOptions`
    directly gets the same default without reaching for a `Settings`.
    """

    event_delay: float | None = None
    """`event_delay` for the generated `pyguitest.connect(...)`, in seconds.

    `None`, the default, is `_INPUT_EVENT_DELAY` for a script that synthesises
    pointer or key input and nothing at all for one that does not -- see that
    constant for the two measured races the number answers, and
    `_PACED_CAPABILITIES` for what counts as driving input. A number is emitted
    as given, including `0.0`, which is the old output's zero-paced session
    asked for deliberately rather than inherited: `connect()`'s own default.

    Raise it for an application that needs longer to settle between events;
    the generated line is a plain literal, so a script can also just be edited.
    """

    max_waypoints: int = 32
    """Cap on the `via` points under `motion = "recorded"`; 0 or less is no cap.

    A generated script is meant to be one a person would have been willing to
    write, and a hundred-element `via` is not that however accurate it is.

    Set above what thinning actually produces, deliberately. Douglas-Peucker at
    8px turns the worst realistic route measured -- 500 samples of a 180px
    curve -- into 29 points on its own, so this is a backstop and not a budget
    the setting lives inside. It matters because the cap can only ever *lose*
    shape: a 12-point zigzag came out as a straight line at 8, since reaching
    that count means dropping the corners, and a zigzag has nothing else.
    """

    capability_preamble: bool = True
    require_version: bool = False
    """Open the script with `gui.require_version(...)` naming FLOOR.

    Off by default -- a script replayed where it was recorded runs against
    the pyguitest that generated it, and a hard floor would only refuse
    replays that might have worked. On, the first statement in the body is
    the version floor, ahead of the capability preamble: for scripts that
    travel, where an older pyguitest should fail at the first line with both
    versions named rather than mid-run with an AttributeError -- or, worse, a
    refused key name on one platform. The version is FLOOR -- the full
    release, since the oldest pyguitest that replays every emitted call
    correctly has been a patch release -- rather than written here, so the
    two cannot drift.
    """
    comments: bool = True
    function_name: str = "main"
    default_timeout: float = 10.0
    max_timeout: float = 300.0
    """Ceiling on one wait, mirroring the analyzer's own.

    The `Timeouts:` line's `cap` names the ceiling the waits in this file were
    actually cut back to, and the ceiling the analyzer applies is
    `SyncOptions.max_timeout` -- so `cli._generator_options` hands this the same
    value it handed the analyzer rather than letting the header describe a
    default the numbers below it may never have been held to. The value here is
    the analyzer's own default, for a caller who builds these options directly;
    `tests/test_generator.py` holds the two together so it cannot drift.
    """
    factor: float = 1.0
    """Multiplier the analyzer applied, mirroring `SyncOptions.factor`.

    Read the same way `max_timeout` is, and for the same reason: the header's
    `Timeouts:` line describes the numbers below it, and those numbers came
    from `SyncOptions.factor`, not from this dataclass's own default, whenever
    a caller ran the analyzer under a custom one. While this is 1 the line
    reads "rounded up"; away from 1 it names the multiplier instead, since a
    line claiming rounding while the numbers were multiplied is the exact
    "looks like a bug" failure this release's rounding change existed to remove.
    """
    redact_sensitive: bool = True

    sensitive: bool = False
    """Treat every typed run as secret, whatever the element under it said.

    `Settings.sensitive`, read here rather than only by the capture-time
    normalizer, because redaction is a *generation* step: `--sensitive` on a
    `--regenerate` has to withhold the text, and before this field existed it
    silently did nothing. That asymmetry was the dangerous way round -- the
    flag that writes a secret into the script as a literal (`--no-redact`)
    took effect on a regenerate because it lives here, while the two that
    withhold one did not, so the only privacy flag that reached a regenerated
    script was the one that weakens it. A recording whose password field the
    accessibility tree never published as one -- the case
    `_note_unidentified_text` exists for, and the case its own advice sends a
    reader to `--sensitive` for -- could therefore not be scrubbed at all
    without performing the whole interaction again.

    Keyed per event through `_is_secret` rather than consulted at each use,
    so `TextInput.sensitive` (one recognised password field) and this (every
    run) answer one question in one place.
    """

    include_header: bool = True

    header: str = ""
    """Text of the caller's own to open the file with, above the detail."""

    format_output: bool = True
    """Run `ruff format` over the result. Silently skipped when ruff is absent."""

    suppress_keymap_warning: bool = False
    """Silence pyguitest's own `KeymapWarning` at replay.

    uinput text injection depends on the replay machine's keyboard layout
    matching the one it was recorded on -- real signal worth seeing at
    least once, so this defaults off. On, the generated script filters it
    out via the standard `warnings` module.
    """

    suppress_atspi_chatter: bool = False
    """Silence GLib's "dbind" log domain -- AT-SPI's own registry chatter,
    not pyguitest's, e.g. a stray "GetItems ... Object does not exist" about
    an unrelated application's stale accessible object. Confirmed background
    noise on a desktop where the accessibility bus is not scoped to one
    display, not a signal of anything wrong with the replay -- but this
    installs a process-wide GLib log handler with no way to undo it, so it
    defaults off rather than silencing a domain a caller might want to see
    messages from for an unrelated reason.
    """


_Scope = tuple[str, ...]
"""A container to look inside: its role and name, then, for a window that was
renamed around the event, anything else it may be called at that point."""

_ElementKey = tuple[str, str, tuple[tuple[str, str], ...]]
"""An element's (role, name, ancestry path) -- what tells two mentions of the
same widget apart from two different widgets that happen to share a role and
a name.

Known limitation: two genuinely distinct widgets that also share their full
ancestry path -- role and name identical at every level, such as repeated
rows in a list with no per-row identifying name -- are indistinguishable by
this key and collapse onto one `_ElementKey` in `_compute_element_scopes`,
so the second one silently loses its collision warning and `within=`
scoping. Nothing in `ElementRef` currently carries a signal that would tell
them apart without also risking false collisions for a genuinely repeated
reference to the same widget (e.g. `extents`, which changes if the window
moves between two clicks on it). Resolving this needs a stable per-node
identity from the accessibility layer, which pyguitest does not expose
today -- see the PR #3 review thread this was flagged in."""


@dataclass(frozen=True)
class DegradedAim:
    """One pointer action the rendered script aims by coordinates.

    A `TargetingReport` detail line: which action, where, and why it is not
    aimed at an element -- the resolver's own reason where no element could
    be named, and the rendering's where one could (a drag or a scroll
    replays through the pointer whatever it was recorded over, and absolute
    mode renders every point as a screen pair).
    """

    shape: str
    """`"window-relative"` or `"absolute"` -- the coordinate form the
    rendering chose, by `_renders_window_relative`'s rule."""

    kind: str
    """The action's event kind: `"click"`, `"drag"` or `"scroll"`."""

    x: int
    y: int
    """Where it was recorded, in screen coordinates."""

    reason: str


@dataclass(frozen=True)
class TargetingReport:
    """How `render` aimed the finished file's pointer actions.

    The same tally `_targeting_summary` writes into the generated script,
    surfaced for the CLI's run summary: counted from the generator's own
    rendering decisions (the named ladder, `_renders_window_relative`, the
    locator mode) rather than re-derived from the recording's targets --
    a summary that classified those itself was a second copy of the rules
    and disagreed with the file it described: an element-bearing click under
    absolute mode, and every drag and scroll, render as coordinates while a
    target-field census called them named.
    """

    named: int
    window_relative: int
    absolute: int
    degraded: tuple[DegradedAim, ...]
    """Each coordinate-rendered action, in file order. Empty when every
    pointer action was aimed at an element, and when there are none."""


@dataclass
class _State:
    """Mutable bookkeeping for one render pass."""

    lines: list[str] = field(default_factory=list)
    capabilities: set[str] = field(default_factory=set)
    roles: set[str] = field(default_factory=set)
    windows: dict[tuple[str, str, int | None], str] = field(default_factory=dict)
    needs_re: bool = False
    """Whether the body uses `re`, which only an anchored scope pattern does.

    See `_exact_title_pattern`: a window-ish `within=` scope is matched
    exactly rather than as a substring, and that needs a compiled pattern."""
    window_lookups: dict[str, str] = field(default_factory=dict)
    """Each rendered window lookup, and the first variable bound to it.

    Two distinct recorded windows that render the same lookup cannot be told
    apart at replay; see `_window_var`, which warns on the second."""
    geometry_for: str | None = None
    geometry_origin: tuple[int, int] | None = None
    pointer: str | None = None
    natural_motion: bool = False
    """Whether the installed pyguitest has the shaped-move method.

    Computed once per render rather than asked per move: the answer belongs to
    the installed library, and asking imports pyguitest and walks its
    namespace -- which a recording with hundreds of motion events would
    otherwise do hundreds of times.
    """
    via_supported: bool = False
    """Whether the installed pyguitest's `Element.click` accepts a `via=`.

    The `click_via` option writes `click(via=...)`, a keyword an older
    pyguitest does not have. Computed once per render for the same reason
    `natural_motion` is, and used by `_effective_click_via` to degrade a
    chosen route to a plain `click()` -- which `render` has already warned
    about -- rather than emitting a call the installed library would refuse.
    """
    focused_window: str | None = None
    """The window variable the script has most recently focused, so keyboard
    input can confirm focus once per switch rather than before every key.
    See `_focus_before_typing`."""
    bare_click_pending: bool = False
    """Whether the last line emitted was a coordinate click with nothing --
    no wait, no other action -- after it. See _COORDINATE_CLICK_SETTLE."""
    session_type: str = ""
    """The recording's own session type, for naming what that platform has.

    The recording's rather than this machine's: regenerating a Windows
    recording on Linux is ordinary, and a comment in the output naming AT-SPI
    would be describing the wrong desktop. See `platforms.element_api`."""
    key_action_at: float | None = None
    """When the last keystroke or chord was rendered, or None if none was.

    A chord is the one action most likely to have put something new on screen
    that the next line then addresses, and the gap that let it appear is the
    one `normalize.py` drops when it falls under `pause_threshold`. See
    `_KEY_ACTION_SETTLE_FLOOR`.

    A timestamp rather than the flag this used to be, because the wait is owed
    to the *keystroke* while every event's `delay` is the interval to the one
    before it: a click 0.2s after a move that was itself 0.7s after the chord
    read as 0.2s, under the floor, on an interval the recording had spent 0.9s
    on. `_settle_after_key_action` subtracts the two timestamps instead.
    """
    upcoming: Any = None
    """What is rendered after the current event, or None at the end."""

    replayed_until: float | None = None
    """The recording time the script has replayed up to, under `verbatim`.

    None until the first event is rendered -- the recording's own opening gap
    is not something a script should sleep through, and there is no earlier
    statement to measure it from. A hover advances this past its own wait, so
    the position that leaves the rest is not charged for the dwell twice. Only
    `_wait_for_gap` reads it.
    """
    redacted_names: list[str] = field(default_factory=list)
    """The `SECRET_n` variable names standing in for withheld input, in order.

    Names, never values -- the value is what redaction kept out of the script,
    and the generator never holds one here. Named for that, because the field
    is read in the one place a scanner looks hardest: the lines that go into
    the emitted file. As `secrets` it read as a list of credentials being
    written to disk, and CodeQL agreed, reporting every `print` and
    `write_text` of a generated script as clear-text handling of a secret.
    """
    warnings: list[str] = field(default_factory=list)
    element_scopes: dict[_ElementKey, _Scope] = field(default_factory=dict)
    """Ambiguous element identity -> the ancestor that disambiguates it.

    Computed once, over the whole recording, before rendering starts -- see
    `_compute_element_scopes`. Empty for a recording with no colliding
    (role, name) pair, which is the common case and costs nothing extra.
    """
    ambiguous_elements: set[_ElementKey] = field(default_factory=set)
    """Keys that collided and could not be told apart by ancestry.

    They get no scope at all, not even a window one: a scope shared by
    both halves of an unresolved collision would read as though it told
    them apart. The header warning is the whole story for these.
    """

    scope_vars: dict[_Scope, str] = field(default_factory=dict)
    """Ancestor (role, name) -> the variable it was bound to, so two elements
    needing the same scoping container share one lookup rather than
    searching for it twice."""

    opening_clicks: set[int] = field(default_factory=set)
    """`id()` of each Click that opened a window, for its click route.

    Computed over the whole recording before rendering, like `caret_clicks`
    and for the same reason: what decides it arrives *after* the click. See
    `_opening_clicks` and `_effective_click_via`.
    """

    menu_walk_clicks: set[int] = field(default_factory=set)
    """`id()` of each Click that opened a menu the keyboard then walked.

    Computed over the whole recording before rendering, like `opening_clicks`
    and for the same reason. See `_menu_walk_clicks`.
    """

    continued_runs: set[int] = field(default_factory=set)
    """Runs that add to text typed earlier. See `_continued_runs`."""

    caret_clicks: set[int] = field(default_factory=set)
    """`id()` of each Click whose point is what placed a caret.

    Computed over the whole recording before rendering starts, like
    `element_scopes`, because the fact that decides it arrives *after* the
    click: a click into a text field is normally rendered as that field's
    `focus()` -- no coordinate, no rectangle, no click action -- and that is
    lossless only because the typing after it replaces the whole value and
    does not care where the caret landed. Where the typing is emitted as
    keystrokes instead (see `_replaces_the_value`), the caret is the whole
    question and the point is the only thing that reproduces it.

    Identity rather than index because the renderer is handed events, not
    positions, and a recording holds no duplicate event objects.
    """

    checks: int = 0
    """How many checks were rendered as an actual `expect_*` call.

    Not how many `Assertion` events the recording holds: five paths record one
    and emit no call -- a `text`, `checked` or `showing` check whose element
    could not be named, a `window` check on a window with no title, the
    `nothing` check the recorder writes when a check was asked for over
    something it could not identify at all, and a check from a later version
    of this package that this one has no renderer for. Each of those already
    warns on its own, and each leaves the script verifying nothing, so it is
    the call count and not the event count that answers "does this script
    check anything" -- see `_no_checks_warning`.
    """

    aimed_semantic: int = 0
    aimed_relative: int = 0
    aimed_absolute: int = 0
    """How the pointer actions that *act* on something were aimed.

    One count per rendered action rather than per coordinate pair: a drag
    renders two points and a route of several more, and counting those would
    report a file as mostly-coordinates on the strength of one gesture. Only
    clicks, drags and scrolls are tallied -- a motion run is travel between
    the actions rather than an action, and `_move`'s own positioning calls
    belong to the click or scroll that asked for them, which is already
    counted.

    Kept because the proportion is a fact about the finished file that none of
    the per-event comments carry: each of those says why *one* click fell to a
    coordinate, while what decides whether this script survives a layout
    change is how much of it is named at all. See `_targeting_summary`.
    """

    degraded: list[DegradedAim] = field(default_factory=list)
    """One entry per action counted into `aimed_relative`/`aimed_absolute`,
    in file order -- the detail half of `TargetingReport`."""

    waited_scopes: set[_Scope] = field(default_factory=set)
    """The ancestors whose *presence* the script has already waited for.

    A binding in `scope_vars` is not a wait: one made for a click looked the
    container up immediately, and a wait rendered later against the same
    container must still emit its wait even though the variable is reused --
    see `_ancestor_var`. Tracked separately so one wait per container is
    emitted, however many waits are scoped to it."""


@dataclass(frozen=True)
class _MotionRun:
    """Consecutive pointer positions that were really one movement.

    Only ever built from motion recorded in its own right (`record_motion`),
    where a MouseMove with no dwell is a position and nothing else. A MouseMove
    that *is* a hover carries a dwell and is never folded into one of these:
    the rest is the whole point of it, and collapsing a run across it would
    drop the submenu the recording depended on.
    """

    moves: tuple[MouseMove, ...]

    touches_a_rest: bool = False
    """Whether the pointer had settled at either end of this movement.

    The one thing a recording can say about whether a movement was *steering*
    or merely travelling: a run that begins or ends where the pointer came to
    rest was made by someone positioning it, so where it went on the way is
    part of what the recording did. `_emit_motion_run` keeps the route for one
    of these whichever shaping was asked for.
    """

    @property
    def last(self) -> MouseMove:
        """Where the movement ended -- the only position it has to reach."""
        return self.moves[-1]


def _flush_run(
    run: Sequence[MouseMove], *, after_a_rest: bool, before_a_rest: bool
) -> list[Event | _MotionRun]:
    """One movement for a run of positions, or the positions if there is one.

    A single position is not a run: rendering it through the same path as a
    real one would add a call that means nothing.

    `after_a_rest` and `before_a_rest` say whether the event on either side of
    the run was a hover, which is what `_MotionRun.touches_a_rest` is built
    from -- the run is being described by its neighbours, so it has to be told
    about them here rather than left to work them out later.
    """
    if len(run) < 2:
        return list(run)
    return [_MotionRun(tuple(run), touches_a_rest=after_a_rest or before_a_rest)]


def _same_frame(first: Target, second: Target) -> bool:
    """Whether two points share a screen, a window, and a window origin.

    The origin is the one that is not obvious. A relative coordinate is an
    offset into where its window was *at the moment it was captured*, and one
    `via=[...]` renders every point of it against a single `window_x`/`window_y`
    read -- so a window that moved partway through the points would have its
    earlier ones measured from an origin the script no longer has.
    `_ensure_geometry` exists for that same reason within a single event; this
    is the version of it that spans several.
    """
    return (
        first.screen == second.screen
        and first.window == second.window
        and getattr(first.window, "geometry", None)
        == getattr(second.window, "geometry", None)
    )


_VERBATIM_WAIT_FLOOR = 0.001
"""Shortest recorded gap under `motion = "verbatim"` still worth a statement.

A pointer's own sample spacing lands around 6-8ms, so anything at or above a
millisecond is real travel time and is replayed. Below it there is nothing to
replay: `time.sleep` does not deliver sub-millisecond precision, and a
`gui.wait(0.000)` between two moves would be a line of pure noise. Zero would
still be the recorded order of the events, which is what the rest of the
generator already gives without the wait.
"""

_VERBATIM_HOVER_FLOOR = 0.005
"""Least of a hover's wait still worth a statement under `motion = "verbatim"`.

A hover's wait is written to two decimals, so anything under half a hundredth
would read `gui.wait(0.00)`. What is left of a rest that small is what the
script has already replayed through the rest's own positions -- see
`PythonGenerator._unreplayed_dwell` -- and a line that sleeps for nothing is
noise.
"""


def _shaped(motion: str) -> bool:
    """Whether a `motion` value asks for a shaped move at all.

    Only the two shaped values do. `verbatim` deliberately does not: it is the
    recorded positions and nothing else, so there is no path for pyguitest to
    invent between them. An unrecognised value falls back to the recorded
    behaviour rather than silently selecting one of the shaped ones --
    `load_settings` rejects an unknown *key*, but nothing validates a *value*,
    so `motion = "naturl"` reaches here intact.
    """
    return motion in ("natural", "recorded")


def _is_rest(event: Event) -> bool:
    """Whether this event is the pointer coming to rest -- what a dwell says."""
    return isinstance(event, MouseMove) and event.dwell > 0


def _group_motion(
    events: Sequence[Event], options: GeneratorOptions
) -> list[Event | _MotionRun]:
    """Fold runs of dwell-less MouseMoves into one movement each.

    Returns the events untouched unless the setting asks for a shaped move,
    which renders every position it was handed, one `gui.move_mouse` per line
    -- the behaviour every recording got before this option existed. `verbatim`
    takes that path too, and keeps the recorded spacing between those lines;
    see `_wait_for_gap`.

    Otherwise a run of positions becomes a single movement: `natural` keeps
    only where it ended, and `recorded` keeps the route between. Both are
    strictly shorter than the wall of teleports, which is the point -- that
    wall is what `record_motion` costs today.

    Each movement is told whether the pointer had settled on either side of it
    (`_MotionRun.touches_a_rest`). Only a dwell says that: a rest is where the
    pointer stopped, so a run next to one is a move made from or to a place
    the pointer was being *aimed* at. Anything else leaves the flag as it was,
    because only a position moves the pointer -- and the asymmetry is
    deliberate, since keeping a route is faithful and dropping one is a guess.
    """
    if not _shaped(options.motion):
        return list(events)
    grouped: list[Event | _MotionRun] = []
    run: list[MouseMove] = []
    settled = False
    for event in events:
        if _is_rest(event) or not isinstance(event, MouseMove):
            grouped.extend(
                _flush_run(run, after_a_rest=settled, before_a_rest=_is_rest(event))
            )
            run = []
            grouped.append(event)
            settled = _is_rest(event)
            continue
        if run and not _same_frame(run[-1].target, event.target):
            # A window moved under the run, so this position belongs to the
            # next one. What precedes that one is a position, not whatever
            # settled before this one did.
            grouped.extend(_flush_run(run, after_a_rest=settled, before_a_rest=False))
            run = []
            settled = False
        run.append(event)
    grouped.extend(_flush_run(run, after_a_rest=settled, before_a_rest=False))
    return grouped


def _off_line(point: Target, start: Target, end: Target) -> float:
    """How far `point` sits off the *segment* from `start` to `end`.

    The segment, not the infinite line through it, which is what the
    perpendicular-distance formula alone measures. The difference only shows
    where a route doubles back past an endpoint -- and then it is the whole
    answer: `(0, 0) -> (-100, 1) -> (10, 0)` puts the middle point 1px from
    the infinite line and about 100px from the segment, so thinning dropped
    it and `_straight` called the route straight. A recorded overshoot, a
    drag out and back, a pointer swinging past a target and returning: each
    lost its largest movement and replayed as a straight line that never went
    there.

    Projecting onto the segment and clamping to its ends is the standard
    point-to-segment distance; past an endpoint it becomes the distance to
    that endpoint, which is why the reversal above measures ~100 rather
    than 1.
    """
    ax, ay, bx, by, px, py = start.x, start.y, end.x, end.y, point.x, point.y
    dx, dy = bx - ax, by - ay
    squared = dx * dx + dy * dy
    if not squared:
        return math.dist((px, py), (ax, ay))
    along = ((px - ax) * dx + (py - ay) * dy) / squared
    along = max(0.0, min(1.0, along))
    return math.dist((px, py), (ax + along * dx, ay + along * dy))


def _straight(targets: Sequence[Target]) -> bool:
    """Whether a route never turned, within the thinning tolerance.

    A `via` for a route that was a straight line would be claiming a route
    that was not there -- the same mistake, in the other direction, as
    emitting one for a route nobody recorded. Thinning cannot answer this on
    its own: it drops points that sit near the line between their *neighbours*,
    which leaves the two ends of a straight run standing however straight it
    was. The question here is whether the whole route sits near the line
    between its own first and last positions.
    """
    if len(targets) < 3:
        return True
    return all(
        _off_line(target, targets[0], targets[-1]) <= _WAYPOINT_TOLERANCE
        for target in targets[1:-1]
    )


def _simplify(
    points: Sequence[Target], tolerance: float = _WAYPOINT_TOLERANCE
) -> list[Target]:
    """Drop the points a route can do without, keeping the ones it turns on.

    Douglas-Peucker, which is defined by the guarantee this needs: **every
    dropped point is within `tolerance` of the line the kept points draw.** It
    gets that by taking the point of *greatest* deviation from the chord first,
    keeping it if it exceeds the tolerance, and recursing either side of it; a
    span whose worst point is within tolerance is dropped whole.

    The iterative "drop anything within tolerance of its neighbours" loop this
    replaces did not have that guarantee, and looked like it did. It judged
    each point against two neighbours, either of which might already have been
    dropped on an earlier pass, so the chord grew without bound: 500 samples of
    a 180px curve came out as six chords, up to 286px from the path they were
    supposed to be reproducing. There is a test for the property now, which is
    what would have caught it.

    An explicit stack rather than recursion, because a long recording nests
    deeply enough for the recursion limit to be a real ceiling.
    """
    if len(points) < 3:
        return list(points)
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        first, last = stack.pop()
        worst, worst_at = 0.0, first
        for index in range(first + 1, last):
            off = _off_line(points[index], points[first], points[last])
            if off > worst:
                worst, worst_at = off, index
        if worst <= tolerance:
            continue
        keep[worst_at] = True
        stack.append((first, worst_at))
        stack.append((worst_at, last))
    return [point for point, wanted in zip(points, keep, strict=True) if wanted]


def _thin(targets: Sequence[Target], cap: int) -> list[Target]:
    """The waypoints a route needs: its corners, within the tolerance.

    Positions are compared in absolute screen coordinates, which is sound
    because `_group_motion` only ever folds moves sharing one window origin --
    so every point here differs from its relative offset by the same constant
    and the distances are identical either way.

    `cap` (0 or less for no cap) is the backstop for a route that genuinely
    wanders, and it is met by **loosening the tolerance rather than by
    subsampling**. That distinction is the whole of this function's second
    half. Dropping every N-th point of an already-thinned route throws away
    exactly the points `_simplify` just decided were corners: measured on a
    24-sample zigzag, where every point is a corner, a cap of 8 took the
    deviation from 0px to **113px**. Loosening instead keeps the corners and
    smooths the detail between them, so the script gets shorter and the
    deviation grows in the same, predictable direction.
    """
    kept = _simplify(targets)
    if cap <= 0 or len(kept) <= cap:
        return kept
    tolerance = _WAYPOINT_TOLERANCE
    for _ in range(16):  # 8px doubling to ~500k px; a cap of 2 is reached early
        tolerance *= 2
        kept = _simplify(targets, tolerance)
        if len(kept) <= cap:
            return kept
    # Only reachable for a cap smaller than the two endpoints, which
    # `_simplify` always keeps -- so this cannot in practice drop one.
    return kept[:cap]


def _iter_element_refs(recording: Recording) -> Iterator[ElementRef]:
    """Every `ElementRef` an event carries, wherever it is nested.

    Walked generically over each event's own dataclass fields rather than
    naming `target`/`start`/`end`/`element` -- `Drag` alone has two `Target`s
    under different names, and a field-name list here would need updating
    every time an event type gained one, silently under-counting until it
    was.
    """
    for event in recording.events:
        for f in fields(event):
            value = getattr(event, f.name)
            if isinstance(value, Target):
                if value.element is not None:
                    yield value.element
            elif isinstance(value, ElementRef):
                yield value


def _compute_element_scopes(
    recording: Recording,
) -> tuple[dict[_ElementKey, _Scope], list[str], set[_ElementKey]]:
    """Which addressable elements need `within=` to replay correctly.

    Two elements collide when they share a (role, name) pyguitest would
    search for, but not a full identity (role, name, ancestry path) -- the
    same widget mentioned twice, the ordinary case, keys identically and
    never reaches `groups` with more than one member. A real collision (two
    distinct elements, same role and name, different ancestry) does, and
    each such element gets whichever ancestor in its own path is not shared
    by any other member of the group -- see `_disambiguating_ancestor`.

    Returns the scopes, the warnings, and the keys that collided without
    being resolvable -- those get no scope at all, not even the window one
    every other lookup gets, because a scope shared by both halves of an
    unresolved collision would read as though it told them apart.

    A collision `_disambiguating_ancestor` cannot resolve (nothing in the
    path is both named, stable and unshared) is reported as a warning rather
    than left silent: the generated script would otherwise emit the same
    unscoped `gui.element(role=..., name=...)` for two different widgets,
    which matches whichever one pyguitest's search finds first -- exactly
    the "confidently wrong" failure this project exists to avoid.
    """
    groups: dict[tuple[str, str], dict[_ElementKey, ElementRef]] = {}
    for ref in _iter_element_refs(recording):
        if not ref.addressable:
            continue
        key: _ElementKey = (ref.role, ref.name, ref.path)
        groups.setdefault((ref.role, ref.name), {})[key] = ref
    scopes: dict[_ElementKey, _Scope] = {}
    warnings: list[str] = []
    ambiguous: set[_ElementKey] = set()
    for (role, name), members in groups.items():
        if len(members) < 2:
            continue
        unresolved = False
        for key, ref in members.items():
            others = [other for other_key, other in members.items() if other_key != key]
            ancestor = _disambiguating_ancestor(ref, others)
            if ancestor is not None:
                scopes[key] = ancestor
            else:
                unresolved = True
                ambiguous.add(key)
        if unresolved:
            warnings.append(
                f"{len(members)} elements named {name!r} with role {role!r} could "
                "not be told apart by ancestry; the generated script may click "
                "the wrong one"
            )
    return scopes, warnings, ambiguous


# Containers whose accessible name is their current *selection* rather than
# an identity. Qt publishes a tab bar's Name as its selected tab's label and a
# combo box's as its current item, leaving the description empty, so there is
# no stable string to find either by. Measured on a live Qt application: three
# tab bars answered 'Alpha', 'One' and 'Buttons & Toggles', and selecting the
# Displays tab renamed the third to 'Displays'. Bound as a `within=` anchor,
# that yields a script which stops resolving the moment the selection differs
# -- including at replay start, where the application opens on its first tab
# and the recording was made somewhere else entirely.
_SELECTION_NAMED_ROLES = frozenset({"page tab list", "combo box"})

# The ancestors that stand for "the window this element belongs to", used to
# scope every lookup rather than only the colliding ones. An unscoped lookup
# searches the whole accessible tree, which on a real desktop spans every
# running application: measured on GhostBSD, `gui.menu_item("Help")` resolved
# into mate-panel rather than the application under test, and the panel's
# entry is not even on screen, so the replay failed clicking it. A dialog
# beats the frame behind it because it is the nearer of the two. `alert` and
# `file chooser` are what a message box and a file dialog really publish
# (pyguitest 0.21.0's `Role.WINDOW_ROLES`, measured live): without them a
# Save dialog's button was scoped to nothing, or to the frame behind it.
_WINDOW_ROLES = frozenset(
    {"dialog", "frame", "window", "alert", "file chooser", "application"}
)


_SCOPE_ROLES = _WINDOW_ROLES - {"application"}
"""The window-ish roles that can serve as a `within=` scope.

`application` is in `_WINDOW_ROLES` because it *is* a toplevel in the
accessible tree, and it is excluded here because it is not a window:
`_ancestor_lookup` renders a window-ish scope as `gui.window_element(name)`,
which matches a window **title**, while an application's accessible name is
the application's own ("gedit", "Preferences" for none of its windows). The
lookup then searched for a window titled after the program and found either
nothing or, by luck, whichever window happened to carry the name in its
title. Walking past it leaves the element unscoped, which is what every
element with no recorded window ancestor already gets."""


def _window_scope(element: ElementRef) -> tuple[str, str] | None:
    """The nearest named window-ish ancestor of `element`, if it has one.

    Walked from the immediate parent outward, so an element inside a dialog
    is scoped to that dialog rather than to the frame behind it. Returns None
    for an element with no such ancestor recorded -- a bare element from a
    synthesised recording, say -- and the lookup then stays unscoped, which
    is the behaviour every caller had before. An `application` ancestor is
    walked past rather than used: see `_SCOPE_ROLES`.
    """
    for role, name in reversed(element.path):
        if role in _SCOPE_ROLES and name:
            return (role, name)
    return None


def _ambiguous_scope_warnings(recording: Recording) -> list[str]:
    """Say so where a scope name does not identify one container.

    A window-ish scope is emitted as `gui.window_element(name)`, which
    searches the whole desktop by title and ignores the role. Two containers
    that share a name are therefore indistinguishable at replay, and the
    generated script binds whichever pyguitest's search answers with first:

    - two applications each with a frame named "Settings", or each with a
      file chooser titled "Open" -- the variable is cached by (role, name),
      so both recordings' elements take the one binding;
    - a frame and a dialog that share a name, which key separately and then
      render as the same `window_element` call.

    Neither is detectable from the (role, name) pair alone, so this reads the
    recorded ancestry instead: a container is identified by its role and by
    what sits *above* it, and more than one such identity for one name means
    the name does not identify it. `ElementRef.path` runs **root first and
    immediate parent last** -- `_ancestry` builds it by walking upward and
    returns `reversed(path)` -- so what is above an ancestor is the slice
    *before* it, and the slice after it (the part of the path below, toward
    the element) is deliberately not compared: the same container reached
    from two different depths is one container, not two.

    Getting that orientation backwards inverts the whole check, which is
    what the first version of this did: two applications sharing a "Settings"
    frame produced no warning at all, while one dialog reached from two
    depths produced a spurious one.

    Reported as a header warning rather than silently bound, which is the
    rule the unresolved-collision warning beside it already follows -- a
    script that looks like it told two things apart and did not is the
    failure this file exists to avoid.
    """
    containers: dict[str, set[tuple[str, tuple[tuple[str, str], ...]]]] = {}
    for ref in _iter_element_refs(recording):
        for index, (role, name) in enumerate(ref.path):
            if role in _SCOPE_ROLES and name:
                above = tuple(ref.path[:index])
                containers.setdefault(name, set()).add((role, above))
    warnings = []
    for name, identities in sorted(containers.items()):
        if len(identities) < 2:
            continue
        roles = ", ".join(sorted({role for role, _above in identities}))
        warnings.append(
            f"more than one container is named {name!r} in this recording "
            f"(roles: {roles}); a scope is found by name alone, so a lookup "
            f"scoped to it may bind whichever one the replaying desktop "
            f"answers with first"
        )
    return warnings


def _disambiguating_ancestor(
    ref: ElementRef, others: list[ElementRef]
) -> tuple[str, str] | None:
    """The nearest named ancestor of `ref` that none of `others` also has.

    Walked from the immediate parent outward (nearest ancestors disambiguate
    with the least indirection) rather than from the root, and skips any
    ancestor with no name -- a nameless container cannot be found again by
    `gui.element(name=...)` either, so binding one would just move the
    ambiguity rather than resolve it. An ancestor in `_SELECTION_NAMED_ROLES`
    is skipped for the same reason one step on: its name *can* be searched
    for, but it names whatever is selected right now rather than the
    container, so it would not mean the same thing at replay time. A
    candidate is rejected if it appears *anywhere* in another element's path,
    not just at the matching depth -- `_ancestor_var` binds it with an
    unscoped `gui.element(role=, name=)`, which has no notion of depth, so an
    ancestor shared at a different depth would still resolve ambiguously at
    replay time. Returns None when nothing in the whole path is named,
    stable and unshared, which does happen (two identically structured,
    identically named panes -- see docs/troubleshooting.md) and is a real
    limit of ancestry-based disambiguation, not a bug in finding it.
    """
    path = ref.path
    for depth in range(1, len(path) + 1):
        candidate = path[-depth]
        if not candidate[1]:
            continue
        if candidate[0] in _SELECTION_NAMED_ROLES:
            continue
        if all(candidate not in other.path for other in others):
            return candidate
    return None


def _one_line(text: str) -> str:
    r"""`text` with its line breaks turned into spaces, for a `# ...` comment.

    A comment ends at the line's end, so a line break inside one is the end of
    the comment and the start of *code*: a recording's `Comment` or event
    `note` holding `"hi\nimport os; ..."` -- both are free text in a file
    `--regenerate` invites people to edit, or to receive from someone else --
    put an executable line into the generated script. Every string that is
    code goes out through `_literal`; these two are the ones that go out as
    prose, so this is what keeps prose from becoming code. `splitlines` rather
    than splitting on `\n` alone, so a `\r` or any other boundary it knows
    cannot do it either.
    """
    return _UNWRITABLE.sub(
        lambda found: ascii(found.group())[1:-1], " ".join(text.splitlines())
    )


_UNWRITABLE = re.compile("[\x00-\x08\x0e-\x1f\x7f\ud800-\udfff]")
"""Characters a source file cannot hold: Python refuses a NUL anywhere in one,
and half of a surrogate pair cannot be encoded to write it."""


def _literal(value: str | int | float | bool | None) -> str:
    """Render a Python literal.

    Delegated to `ast.unparse` rather than hand-rolled: escaping, quoting and
    the awkward cases (embedded quotes, newlines, non-ASCII) are the standard
    library's problem, and getting them subtly wrong is how a generator emits
    a file that does not parse. `_format` normalizes the quote style
    afterwards where ruff is available.
    """
    return ast.unparse(ast.Constant(value))


_ORIGIN_SUFFIXES = ("_x", "_y")
"""What `_ensure_geometry` appends to a window's variable for its origin."""


def _identifier(base: str, taken: set[str], companions: tuple[str, ...] = ()) -> str:
    """Make a readable, unique Python identifier from a window's identity.

    Reverse-DNS app ids are common and their leading segments carry no
    information, so `org.gnome.TextEditor` binds to `texteditor` rather than
    `org_gnome_texteditor`, which would dominate every line it appears in.

    Two dots are required before that applies, not one. WM_CLASS is often just
    a program name, and a one-dot rule read `check_app.py` as reverse-DNS and
    bound the window to `py` -- seen in a live run the moment X11 started
    reporting an app id at all.
    """
    if base.count(".") >= 2 and " " not in base:
        base = base.rsplit(".", 1)[-1]
    # Normalized the way Python itself normalizes an identifier (NFKC) and
    # *before* anything is decided about it, then kept character by character
    # only where the language accepts that character in a name. Both halves
    # are load-bearing. `str.isalnum` is true for a superscript, a subscript,
    # a vulgar fraction and a circled digit, none of which Python allows, so
    # a window titled `x² calc` was bound to `x²_calc` and the whole script
    # was a SyntaxError -- a recording that produced a file which could not
    # run. And a name Python reads as another name has to be compared as the
    # name it will be: a fullwidth spelling of `gui` is the identifier `gui` to the
    # parser, so it slipped past the reserved-name check below and rebound
    # the session the rest of the script calls.
    normalized = unicodedata.normalize("NFKC", base).lower()
    normalized = unicodedata.normalize("NFKC", normalized)
    cleaned = "".join(c if f"_{c}".isidentifier() else "_" for c in normalized).strip(
        "_"
    )
    while "__" in cleaned:
        cleaned = cleaned.replace("__", "_")
    if not cleaned or not cleaned[0].isidentifier():
        cleaned = f"win_{cleaned}" if cleaned else "win"
    if keyword.iskeyword(cleaned) or keyword.issoftkeyword(cleaned):
        cleaned = f"{cleaned}_window"
    # Cut at a word boundary rather than mid-word: a long title truncated to
    # the character produced `hello_there_draft_text_edito`, which reads as a
    # typo in every line it appears in.
    candidate = cleaned[:28]
    if len(cleaned) > 28 and "_" in candidate[1:]:
        candidate = candidate.rsplit("_", 1)[0]
    suffix = 2
    while {candidate, *(candidate + end for end in companions)} & taken:
        candidate = f"{cleaned[:26]}_{suffix}"
        suffix += 1
    return candidate


class PythonGenerator:
    """Turn a `Recording` into pyguitest source."""

    def __init__(self, options: GeneratorOptions | None = None) -> None:
        """Build a generator with the given options, or the defaults.

        Deliberately no `_session_methods()` snapshot here: an earlier
        version stored one that nothing read, so every construction paid an
        `import pyguitest` plus a `dir(Session)` walk -- and worse, the
        attribute read as the surface emitted calls are checked against,
        inviting a new emission gate to be wired to a construction-time
        snapshot that could disagree with the render-time reads the real
        checks (`render`, `validate`) make.
        """
        self.options = options or GeneratorOptions()
        self.targeting = TargetingReport(
            named=0, window_relative=0, absolute=0, degraded=()
        )
        """How the most recent `render` aimed the file's pointer actions.

        Empty until a render has run; `generate_with_targeting` is the
        public way to get a source and its report in one call."""

    def render(self, recording: Recording) -> str:
        """Return the complete generated module for `recording`."""
        state = _State()
        state.natural_motion = _NATURAL_MOTION in _session_methods()
        state.session_type = recording.environment.session_type
        state.continued_runs = _continued_runs(recording)
        state.caret_clicks = _caret_clicks(recording)
        state.opening_clicks = _opening_clicks(recording)
        state.menu_walk_clicks = _menu_walk_clicks(recording)
        click_keywords = _element_keywords().get("click")
        state.via_supported = click_keywords is not None and "via" in click_keywords
        if self.options.click_via in ("pointer", "action") and not state.via_supported:
            message = (
                f"the installed pyguitest has no via= on Element.click(), so "
                f"every named click under click_via = {self.options.click_via!r} "
                "was rendered as a plain click()"
            )
            if self.options.include_header:
                state.warnings.append(message)
            else:
                state.lines.append(f"# WARNING: {message}")
        if self.options.locators == "element":
            (
                state.element_scopes,
                scope_warnings,
                state.ambiguous_elements,
            ) = _compute_element_scopes(recording)
            state.warnings.extend(scope_warnings)
            state.warnings.extend(_ambiguous_scope_warnings(recording))
        if _shaped(self.options.motion) and not state.natural_motion:
            state.warnings.append(
                f"the installed pyguitest has no {_NATURAL_MOTION}(), so every "
                f"move under motion = {self.options.motion!r} was rendered as a "
                "teleport"
            )
        items = list(_group_motion(recording.events, self.options))
        for item, state.upcoming in zip(items, [*items[1:], None], strict=False):
            if isinstance(item, _MotionRun):
                self._emit_motion_run(item, state)
            else:
                self._emit(item, state)
        if self.options.locators != "element" and state.scope_vars:
            # Checks and inferred waits render `within=` scopes whatever the
            # locator mode (see `_expect` and `_emit_waitforelement`), so
            # the ambiguous-container warning has to follow the scopes
            # rather than the mode: under "absolute"/"relative" an ambiguous
            # `window_element` scope went out with no warning at all. After
            # the loop rather than before it, because only then is it known
            # whether any scope was actually bound -- a coordinate-only
            # script has nothing the warning would be about.
            state.warnings.extend(_ambiguous_scope_warnings(recording))
        if not state.checks:
            # First, not last, and the only warning placed deliberately: every
            # other one is about a single event and arrives in the order the
            # events did, while this is about the finished file. A reader
            # scanning the block should meet "this verifies nothing" before a
            # note about which locator one click fell back to.
            state.warnings.insert(0, _NO_CHECKS)
        source = self._assemble(recording, state)
        self.targeting = TargetingReport(
            named=state.aimed_semantic,
            window_relative=state.aimed_relative,
            absolute=state.aimed_absolute,
            degraded=tuple(state.degraded),
        )
        return _format(source) if self.options.format_output else source

    def _emit_motion_run(self, run: _MotionRun, state: _State) -> None:
        """Render one movement: where it ended, and its route where it needs one.

        Under `natural` a movement is normally the endpoints alone -- pyguitest
        shapes what happens between them, which is a better account of travel
        than a straight line and the same call length as a teleport.

        Not for a movement that began or ended where the pointer had settled,
        though. The route is then part of what the recording *did* rather than
        travel between two places, and a shaped one is a different path. Seen
        live, on MATE: the pointer rested on the Applications menu's first row
        (which is what opens that row's submenu), then travelled right and *down
        the submenu column* to the item it clicked. Collapsed into one leg, the
        shaped path bows across the menu's other rows -- `arc` is a fraction of
        the leg, pyguitest's own default -- each of which opens its own submenu
        on the way past, so the click landed on an item the recording never
        chose and the application the demo was opening never opened. Keeping the
        route costs a `via=[...]` and is the only thing that replays that
        interaction; `recorded` keeps every route that is not straight at all.

        Under `recorded` the route comes back as waypoints, thinned first (see
        `_thin`), so a few hundred motion events become the handful of points
        the movement actually turned on.
        """
        state.capabilities.add("POINTER_MOVE")
        via: list[Target] = []
        if self.options.motion == "recorded" or run.touches_a_rest:
            route = [move.target for move in run.moves[:-1]]
            # Straightness is asked of the whole route, destination included:
            # the recorded samples alone can all be collinear while the move
            # still ended somewhere off that line.
            whole = [*route, run.last.target]
            if not _straight(whole):
                via = _thin(route, self.options.max_waypoints)
        self._move(run.last.target, state, via=via)

    # -- event dispatch ------------------------------------------------------

    def _emit(self, event: Event, state: _State) -> None:
        """Append the lines for one event."""
        handler = getattr(self, f"_emit_{type(event).__name__.lower()}", None)
        if handler is None:
            state.warnings.append(f"no renderer for {type(event).__name__}")
            return
        if self.options.motion == "verbatim":
            # Before the note, not after it: the wait is what the recording did
            # before this event, and the note is about the event itself.
            self._wait_for_gap(event, state)
        else:
            # `verbatim` already replays every gap, so this would double them.
            self._settle_after_key_action(event, state)
        if self.options.comments and event.note:
            state.lines.append(f"# {_one_line(event.note)}")
        if isinstance(event, _SEPARATES_CLICKS):
            state.bare_click_pending = False
        handler(event, state)
        if isinstance(event, (KeyStroke, HotKey)):
            # When, rather than whether: the wait one of these is owed is
            # measured from it, and everything in between carries delays
            # measured from each other. See `_State.key_action_at`.
            state.key_action_at = event.timestamp

    def _settle_after_key_action(self, event: Event, state: _State) -> None:
        """Give back the gap a keystroke was followed by, where one was dropped.

        `normalize.py` only records an idle of `pause_threshold` or more as a
        `Pause`; a shorter one leaves nothing behind but the timestamps, and
        the script then issues both back to back. After a chord
        that opened a window, that is the difference between a replay that
        works and one that types into nothing -- see
        `_KEY_ACTION_SETTLE_FLOOR` for the recording this was measured on.

        Only after a keystroke, and only for a gap the recording actually
        contains. A `Pause` of its own means the gap was already long enough
        to be rendered, so adding to it would sleep twice.

        Only *before an event that delivers input*, too. A `MouseMove` is a
        positioning step and already carries its own settle where nothing
        resolved the window under it, so allowing this one as well produced
        two waits on consecutive lines -- the pause belongs in front of
        whatever actually addresses the new window, which is the click or the
        keystroke after the move, not the move itself.

        The interval is that event's timestamp minus the keystroke's, not the
        `delay` the event carries. A move in between neither takes the wait nor
        cancels it -- it is a step towards the line that does -- and the delay
        it carries is the interval to *it*, which is how a chord 0.9s before a
        click, with a move in between, came out as the 0.2s after the move and
        fell under the floor. An input event ends the question whether or not a
        wait was emitted for it: that click is the line that addressed the new
        window, and the one after it does not need the same pause again.

        A recorded `Pause` or `WaitForIdle` in between settles it the other
        way: the seconds are already in the script, so emitting this one as
        well would sleep through the same interval twice.
        """
        at = state.key_action_at
        if at is None or isinstance(event, MouseMove):
            return
        if isinstance(event, _KEY_ACTION_CONSUMING_WAITS):
            state.key_action_at = None
            return
        if not isinstance(event, _AWAITS_A_KEY_ACTION):
            return
        state.key_action_at = None
        gap = event.timestamp - at
        if gap < _KEY_ACTION_SETTLE_FLOOR:
            return
        state.capabilities.add("TIMING")
        self._comment(
            "the keystroke before this had time to take effect -- long enough"
            " to matter, too short for the recorder to have kept it as a pause",
            state,
        )
        state.lines.append(f"gui.wait({min(gap, _KEY_ACTION_SETTLE_CAP):.2f})")

    def _wait_for_gap(self, event: Event, state: _State) -> None:
        """Sleep for the time the recording spent before this event.

        The half of a recording that `natural` and `recorded` both drop: each
        keeps a path and leaves the clock behind, so the pointer reaches the
        right place at the wrong speed. What an interface saw between two
        positions *is* the interval between them, and for a menu row held open
        by a hover -- or popped down by leaving one for long enough -- that
        interval is the input, not the route.

        Gaps are measured between the events this script replays rather than
        between the recording's events as written, so a hover's own wait covers
        the dwell and the position that leaves the rest is not asked for it
        again. Three decimals rather than the two every other wait here takes:
        these are the millisecond intervals themselves, and 6ms rounded to
        0.01 would be a 50% error on every one of them.
        """
        if state.replayed_until is None:
            state.replayed_until = event.timestamp
            return
        gap = event.timestamp - state.replayed_until
        state.replayed_until = max(state.replayed_until, event.timestamp)
        if gap < _VERBATIM_WAIT_FLOOR:
            return
        state.capabilities.add("TIMING")
        state.lines.append(f"gui.wait({gap:.3f})")

    def _emit_comment(self, event: Comment, state: _State) -> None:
        """Render a standalone comment, wrapped the way every other one is.

        Through `_comment` rather than appending the line itself, for the
        reason that function's own docstring gives: a comment is opaque to
        `ruff format`, so an unwrapped one is the only thing in a generated
        file that can run past the line limit. That stopped being theoretical
        when the normalizer began emitting a `Comment` of its own -- its
        "a key was pressed here that this recording could not name" is 143
        characters, which came out as a single 151-character line in every
        script that held an unnamed key.

        `_one_line` still runs first: `textwrap.wrap` would otherwise be
        handed the line break that makes a comment end and code begin (see
        `_one_line`), and collapsing it here keeps that guarantee ahead of
        the wrapping rather than relying on it.
        """
        self._comment(_one_line(event.text), state)

    def _emit_pause(self, event: Pause, state: _State) -> None:
        """Render an explicit sleep, which is always a last resort."""
        seconds = event.seconds
        hover = state.upcoming
        if (
            self.options.motion != "verbatim"
            and isinstance(hover, MouseMove)
            and hover.dwell
        ):
            # The same idle seconds, recorded twice: as the gap between two
            # actions, and as the rest the pointer took during it. The hover
            # waits once it has put the pointer there, which is the half that
            # does something, so only what it leaves over is waited here.
            # (`verbatim` keeps a clock, which settles this by itself.)
            spent = min(hover.dwell, _HOVER_WAIT_CAP)
            begins = max(event.timestamp, hover.timestamp)
            ends = min(event.timestamp + seconds, hover.timestamp + hover.dwell)
            seconds -= min(spent, max(0.0, ends - begins))
            if seconds < _VERBATIM_HOVER_FLOOR:
                return
        state.capabilities.add("TIMING")
        if self.options.comments:
            state.lines.append("# no state change to synchronize on here")
        state.lines.append(f"gui.wait({seconds:.2f})")
        if self.options.motion == "verbatim":
            # A Pause is timestamped where the idle it stands for *began* (see
            # `_gap`), so `_wait_for_gap` has only carried the clock as far as
            # the idle's start -- while the event that ended that idle sits at
            # the other end of the same seconds. Advancing the clock by the
            # sleep just emitted is what stops the interruption being replayed
            # twice, once as a Pause and again as the gap after it.
            replayed = event.timestamp + event.seconds
            state.replayed_until = max(state.replayed_until or 0.0, replayed)

    def _emit_sync(self, event: Sync, state: _State) -> None:
        """Round-trip the input stream."""
        state.capabilities.add("INPUT_SYNC")
        state.lines.append("gui.sync()")

    def _emit_mousemove(self, event: MouseMove, state: _State) -> None:
        """Render meaningful pointer motion, and the hover if it was one."""
        state.capabilities.add("POINTER_MOVE")
        self._move(event.target, state)
        if not event.dwell:
            return
        # The wait is the point of a hover, not decoration: the interface
        # reacts to the pointer having *stayed*, and a replay that arrives
        # and leaves in the same instant gets no submenu, no tooltip, and
        # then clicks a coordinate that only exists because of them.
        state.capabilities.add("TIMING")
        self._comment(
            "the pointer rested here long enough for the interface to react"
            " -- a hover, not a move on the way somewhere",
            state,
        )
        verbatim = self.options.motion == "verbatim"
        waited = min(event.dwell, _HOVER_WAIT_CAP)
        if verbatim:
            waited = self._unreplayed_dwell(event, waited, state)
        if waited >= _VERBATIM_HOVER_FLOOR or not verbatim:
            state.lines.append(f"gui.wait({waited:.2f})")
        state.bare_click_pending = False

    def _unreplayed_dwell(
        self, event: MouseMove, waited: float, state: _State
    ) -> float:
        """How much of a hover's wait the `verbatim` clock has yet to spend.

        A rest is stamped where it *began* and emitted where it *ended* -- it is
        only known to have been one once the pointer leaves -- so by the time it
        is rendered the script may already have replayed part of it: the
        positions the pointer took inside it, each with the wait that preceded
        it (a hand never rests perfectly still, and `record_motion` records every
        tremor), or a Pause standing for the same idle. Waiting the whole dwell
        on top of that replays a rest at up to twice its length, on the one value
        whose point is replaying the recorded clock. So the wait is whatever is
        left of it, and the clock is brought up to the end of the rest and no
        further: the position that leaves it is then measured from there, and is
        not asked for the same interval again.

        `waited` is already capped (see `_HOVER_WAIT_CAP`); a rest the script has
        replayed past that -- through its own positions, or a Pause, neither of
        which is capped -- is left as it was replayed.
        """
        ends = event.timestamp + waited
        replayed = (
            event.timestamp if state.replayed_until is None else state.replayed_until
        )
        state.replayed_until = max(replayed, ends)
        return ends - replayed

    def _emit_click(self, event: Click, state: _State) -> None:
        """Render a click: the named ladder first, a coordinate only if it declines.

        The two halves are split because the ladder is a sequence of rungs
        that each either render and stop or decline and fall through, while
        this is the one path that is always available -- so keeping them in
        one function made the shape of "elements lead, coordinates follow"
        harder to read than it is, and the ladder's own rungs are listed in
        `_emit_named_click` in the order they are tried.
        """
        handled = self._emit_named_click(event, state)
        if handled:
            # `_DROPPED` is handled too -- the coordinate fallback must not
            # run for it -- but it is not *aimed*: nothing of that click is
            # in the file, so the targeting summary must not count it as a
            # named action (it counted a refused action-route click and a
            # cancelled disclosure pair as "named" before this).
            if handled is True:
                self._tally_aim(event.target, state, kind=event.kind, semantic=True)
            return
        self._tally_aim(event.target, state, kind=event.kind)
        if state.bare_click_pending:
            state.capabilities.add("TIMING")
            self._comment(
                "spaced out from the click before it: whatever that one"
                " opened may not have drawn yet, and two clicks with no gap"
                " can also read as one double-click to the application",
                state,
            )
            state.lines.append(f"gui.wait({_COORDINATE_CLICK_SETTLE:g})")
        state.capabilities.update({"POINTER_MOVE", "POINTER_BUTTON"})
        self._move(event.target, state)
        self._note_caret_click(event, state)
        self._note_button_fallback(event, state)
        self._note_unclickable_fallback(event, state)
        self._note_pointer_fallback(event, state)
        self._note_unresolved_fallback(event, state)
        button = "" if event.button == 1 else str(event.button)
        if event.count == 2:
            state.lines.append(f"gui.double_click({button})")
        else:
            state.lines.extend([f"gui.click({button})"] * event.count)
            self._note_repeat(event, state)
        state.bare_click_pending = True

    def _emit_named_click(self, event: Click, state: _State) -> bool | str:
        """Try each named rendering in turn; True once one has been emitted.

        `_DROPPED` -- truthy, so the coordinate fallback still stands down --
        is the answer for a click that was *consumed* without anything
        reaching the file: a cancelled disclosure pair, or the action route
        refusing a click its element gives it no action for. The caller
        counts a True toward the targeting summary and a `_DROPPED` toward
        nothing, since the summary describes the calls the file holds.

        The ladder, in order: a disclosure gutter, an expand/collapse, a
        double click, a selection, a plain `click()`, a selection again for a
        role that offers one but no click action, and a text field's
        `focus()`. Each rung is a method of its own that explains the control
        it exists for; this is only their order, which matters because
        several of them can apply to the same element and the earlier
        reading is the more specific one.

        Only a left click takes any of them. `Element.click()` accepts no
        button argument, so rendering a recorded right click that way would
        turn a context menu into an ordinary activation -- a script that runs
        cleanly and does the wrong thing, which is the worst outcome here.

        A click that opened a window takes only the rungs that are *not* an
        accessible action -- see the comment on `opening` below, and
        `_effective_click_via` for the measurement.

        A caret-placing click takes none of them either, and that is the whole
        ladder rather than its `focus()` rung alone: every named rendering
        here aims at an element rather than at a point -- `focus()` places no
        caret and a named `click()` lands in the middle of the field -- while
        the thing this click has to reproduce is *where in the text* it was.
        See `_State.caret_clicks`.

        Unless the route is `"action"`: that route must not inject a pointer,
        and the coordinate a caret click falls to is exactly that. The click
        stays on the ladder there -- the `focus()` rung puts the typing into
        the right field with no pointer, which is the best the route offers;
        where in the text the caret lands is the toolkit's choice, the
        fidelity the caller gave up by asking for `action`.
        """
        if event.button != 1:
            return False
        if (
            id(event) in state.caret_clicks
            and self._effective_click_via(state, event) != "action"
        ):
            return False
        # A click that opened a window skips every rung that acts *through* the
        # accessibility layer -- `expand()`, `collapse()`, `select()`,
        # `focus()` -- and not only the plain `click()` whose route
        # `_effective_click_via` changes. The deadlock measured there is a
        # property of the accessible action, not of which action it was: a
        # dialog running its own loop inside the handler leaves every later
        # call in that application unanswered whether the handler was reached
        # through a click, a selection or an expand. `double_click()` is
        # exempt because pyguitest's double click *is* a pointer gesture.
        opening = (
            id(event) in state.opening_clicks or id(event) in state.menu_walk_clicks
        ) and self._effective_click_via(state, event) == "pointer"
        disclosed = (
            not opening
            and event.count in (1, 2)
            and self._disclosure_click(event, state)
        )
        if disclosed:
            state.bare_click_pending = False
            return disclosed
        if not opening and event.count == 2 and self._expand_click(event, state):
            state.bare_click_pending = False
            return True
        if event.count == 2 and self._double_click(event, state):
            state.bare_click_pending = False
            return True
        element = event.target.element
        if (
            not opening
            and element is not None
            and element.role in _SELECT_ROLES
            and self._select_click(event, state)
        ):
            return True
        if not opening and self._focus_click(event, state):
            return True
        call = self._click_call(element, state, event)
        if call is not None:
            self._note_opening_click(event, state)
            state.lines.extend([call] * event.count)
            state.pointer = None
            state.bare_click_pending = False
            self._note_element_repeat(event, state)
            return True
        if not opening and self._select_click(event, state):
            return True
        if self._effective_click_via(state, event) == "action":
            self._note_action_unavailable(event, state)
            state.bare_click_pending = False
            return _DROPPED
        return False

    def _effective_click_via(self, state: _State, event: Click | None = None) -> str:
        """The route the `click_via` option resolves to for this render.

        `"auto"` where the option is unset, unknown, or the installed pyguitest
        has no `via=` keyword to write -- the last is `render`'s degradation,
        which it has already warned about. An unknown value falls back the way
        `motion` does: silently, to the recorded behaviour, rather than
        guessing one of the new routes a typo might have meant.

        **A click the recording shows opened a window is the pointer's, not the
        ladder's.** Measured on Debian 13 GNOME, replaying a generated script
        against the GTK probe window: `button("Confirm").click()` opens the
        modal through the accessible action, and then *nothing else in that
        application answers an action* -- `button("OK", within=...).click()`
        left the dialog open, still open ten seconds later, and the script
        exited 0 having not dismissed it. The cause is the one
        `docs/troubleshooting.md` names for the older, synchronous dispatch: a
        GTK dialog runs its own nested loop inside the handler of the action
        that opened it, so the at-spi bridge in that process never returns from
        that call and every later action waits behind it. Driving the *opening*
        click through the pointer instead leaves no action handler on the
        stack, and the same two clicks then dismiss the dialog: measured both
        routes, both passing, once the opener was a pointer click.

        So only the opener changes, and only under `auto` -- a caller who asked
        for `action` or `pointer` outright gets what they asked for, including
        the deadlock, which is theirs to ask for.

        A click that opened a menu the keyboard then walked goes the same way,
        for the reason in `_menu_walk_clicks` -- where the recording has a
        rectangle for it. Without one (niri places no window) the pointer
        route has no name to write and falls to a coordinate, which is worse
        than an action that opens the right menu.
        """
        via = self.options.click_via
        if via not in ("auto", "pointer", "action"):
            via = "auto"
        if via != "auto" and not state.via_supported:
            return "auto"
        if (
            via == "auto"
            and event is not None
            and state.via_supported
            and (
                id(event) in state.opening_clicks
                or (
                    id(event) in state.menu_walk_clicks
                    and event.target.element is not None
                    and event.target.element.extents is not None
                )
            )
        ):
            return "pointer"
        return via

    def _click_call(
        self, element: ElementRef | None, state: _State, event: Click | None = None
    ) -> str | None:
        """The named element's `click()`, or None where it has to stay a coordinate.

        The route changes not only the keyword written but what the element
        must offer for a named click to be emitted at all. The action route --
        and the default ladder -- needs a click action, so a label with none
        falls to a coordinate exactly as it always has; the pointer route needs
        a rectangle to aim at instead, and does not care whether the element
        publishes an action, so an actionable-less element that used to fall to
        a bare coordinate now keeps its name. The gate is checked before the
        locator is asked for, for the same reason `_element_call`'s is:
        `_element_expr` can emit a disambiguating `within=` line a refused call
        must not leave behind.
        """
        via = self._effective_click_via(state, event)
        if via == "pointer":
            if element is None or element.extents is None:
                return None
            locator = self._element_expr(element, state)
            if locator is None:
                return None
            state.capabilities.update(
                {"ELEMENT_GEOMETRY", "POINTER_MOVE", "POINTER_BUTTON"}
            )
            return f'{locator}.click(via="pointer")'
        action = "click()" if via == "auto" else 'click(via="action")'
        return self._element_call(element, state, action)

    def _select_click(self, event: Click, state: _State) -> bool:
        """Render a single click as `Element.select()`, where that is the act.

        The second named path, for the controls that answer a click with a
        *selection* rather than an activation -- a radio button, a page tab, a
        list row, a tree item. Each offers `select` and not `click`, so
        without this a click on one fell all the way to a coordinate, which is
        the one locator guaranteed to break when the window moves.

        A single click only: `select()` is idempotent, so a repeated click has
        no rendering as one and keeps its coordinates.
        """
        element = event.target.element
        if event.count != 1 or element is None or not element.selectable:
            return False
        call = self._element_locator_call(element, state, "select()")
        if call is None:
            return False
        state.lines.append(call)
        state.pointer = None
        state.bare_click_pending = False
        return True

    def _focus_click(self, event: Click, state: _State) -> bool:
        """Render a click into a text field as `focus()`, where that is what it did.

        Ahead of `_click_call`, which is the whole point and was learned the
        hard way -- see the end of this docstring.

        Qt's AT-SPI bridge publishes `SetFocus` for an entry and nothing else
        -- no `click`, no `press`, and no `activate` for 0.21's last-resort
        rung to take -- so a recorded click into a text field fell all the way
        through the ladder to a bare coordinate.

        That mattered more than one locator usually does, because the
        coordinate it fell to is the single least portable thing this generator
        emits. Measured across six boxes on one window of fixed 980x620 client
        size: `geometry()` answers the *client* rectangle on X11 (Mint,
        GhostBSD) and the *frame* rectangle on GNOME Shell, COSMIC, macOS and
        Windows, which puts the window-relative origin up to 39px apart
        between two platforms showing the identical window. A point recorded
        on X11 therefore landed 8-26px short of the field -- itself only
        21-26px tall, depending on the platform's own metrics -- on all four
        frame-rect platforms, and inside it on the two X11 ones. On Ubuntu it
        did not merely miss: it landed on the check box above and silently
        un-ticked it, so the script reported success having driven the wrong
        control backwards.

        Focusing is what the click was *for*. The text that follows it is
        rendered as `set_text`, which replaces the field's contents wholesale
        and does not care where the caret landed -- so nothing about the
        recording is lost by not reproducing the pointer. And `Element.focus()`
        needs no pointer, no rectangle and no accessible action, only a name:
        the call itself was confirmed to focus the field on all six -- X11,
        XWayland/GNOME, COSMIC, Hyprland, FreeBSD and macOS -- where
        `click(via="pointer")`, the other candidate, drove it on three,
        raising `CapabilityUnsupported` on Hyprland (no ELEMENT_GEOMETRY) and
        `AccessDenied` on GNOME Shell.

        One honest qualification: on COSMIC the *end-to-end* interaction is
        still unreliable, and not because of this call. `focus()` reports the
        field focused and `set_text` lands its text there, both confirmed by
        reading the element back; what goes missing is the Return that commits
        it, which is a keystroke-delivery problem on that compositor and is
        the one platform of the six where this sequence does not finish.

        Dropping the pointer also shortens what the script *demands*: a
        coordinate click is why `POINTER_MOVE`, `POINTER_BUTTON` and
        `WINDOW_GEOMETRY` appeared in a `gui.require(...)` preamble for a
        recording whose every other act was named, and one un-nameable control
        refusing the whole script on line 1 is the capability preamble working
        exactly as designed against an input it should never have been given.

        And this runs *before* `_click_call` rather than after it, because
        the two bridges disagree about an entry the same way they disagree
        about a radio. UIA publishes `do default action` and `invoke` for one,
        so `clickable` is true and a Windows recording rendered
        `...name="Search Field").click()` -- a call at-spi then refuses with
        ElementNotActionable, since a Qt entry there offers no click or press
        and a compositor with no ELEMENT_GEOMETRY has no coordinate fallback
        left either. Measured: the Windows-recorded script drove two of six
        controls on Hyprland and on GNOME, dying at the entry, while the
        at-spi-recorded script -- identical but for this one call -- passed on
        Windows. So the ordering is not a preference between two working
        renderings; `focus()` is the one that works on both bridges, and
        asking `clickable` first only produces a call that happens to suit
        whichever machine recorded it.

        A single click only. A double click in a text field selects a word and
        a triple selects the line; `focus()` reproduces neither, so those keep
        the coordinate they need.
        """
        element = event.target.element
        if event.count != 1 or element is None or element.role not in _TEXT_ROLES:
            return False
        call = self._element_locator_call(element, state, "focus()")
        if call is None:
            return False
        self._comment(
            f"a click into a text field is a focus, so this is {element.name!r}"
            " focused rather than a coordinate clicked -- focus() needs no"
            " rectangle and no published action, and so replays on bridges"
            " that disagree about whether an entry offers a click at all",
            state,
        )
        state.lines.append(call)
        state.pointer = None
        state.bare_click_pending = False
        return True

    def _expand_click(self, event: Click, state: _State) -> bool:
        """Render a double click on a disclosure control as expand()/collapse().

        The third named path, ahead of `_double_click`: a tree row, a
        notebook, anything AT-SPI or UIA marks EXPANDABLE. Measured live on
        a GTK3 GtkTreeView, `.double_click()` -- the fallback this pre-empts
        -- *activates* a row rather than opening it; double-clicking a
        Windows tree row happens to expand it, which is exactly the kind of
        agreement-by-accident that stops holding the moment a script written
        against one platform runs on the other. `.expand()`/`.collapse()`
        names the actual intent and means the same thing everywhere pyguitest
        implements it -- both platforms, as of the floor this package names.

        Rendered as the toggle a double click is, read at replay -- collapse
        if open, expand if not -- rather than as a direction fixed from the
        `expanded` the recording captured. That read is not reliably from
        before the click: an element is described when its press is
        consumed, and on Windows a native tree view has toggled the row by
        then whenever the consumer ran behind the second press -- so the
        same double click on a collapsed row recorded `expanded` True and
        rendered `collapse()`, a no-op on replay that left the next,
        nested row missing. Whether the read lands before or after depends
        only on timing, so no reading of it is safe; replaying the toggle
        itself reproduces the recording from the state it started in.

        Two clicks, one toggle, the same way `_double_click` collapses its
        pair -- toggling twice would put the row back.
        """
        element = event.target.element
        if element is None or not element.expandable:
            return False
        return self._render_toggle(element, state)

    def _disclosure_click(self, event: Click, state: _State) -> bool | str:
        """Render a click on a disclosure gutter as the gesture it was.

        The mouse path onto the same control `_expand_click` handles, and the
        one a GTK3 tree actually answers to. A row there is opened -- and
        closed -- by a *single* click on the triangle in the gutter left of its
        cell, measured live; a double click on that same triangle toggles twice
        and leaves the row as it was, which is why `_expand_click` never fired
        for a row opened by hand on this platform.

        Which is why this runs ahead of `_expand_click`, and why the pair is
        the case that has to be named here rather than there: `normalize.py`
        merges two presses a few pixels and a fraction of a second apart into
        one `Click(count=2)` without asking what either of them landed on, so a
        double click in the gutter arrives as a single event targeting the row.
        Read as the toggle any expandable double click gets, it leaves the row
        open where the recording left it shut -- one toggle for a gesture that
        asked for no change at all.

        Nothing, though, only where the row can be named: a pair with no
        locator leaves the coordinate double click as the render, which replays
        both toggles by position. Dropping the gesture instead would be losing
        it rather than replaying it.

        Without this the single click is answered by the row's cell, which
        renders as `select()` -- a real call that does the wrong thing, leaving
        the row closed -- or by the view itself, which offers no action and
        falls all the way to a coordinate. Which strip is the gutter is decided
        from the element's own rectangle: the point has to be within the row's
        vertical band -- half-open, the way every rectangle is read here -- and
        to the *left* of where the cell begins, the only place the triangle can
        be.
        """
        element = event.target.element
        if (
            event.count not in (1, 2)
            or element is None
            or not element.expandable
            or element.extents is None
        ):
            return False
        ex, ey, _width, height = element.extents
        x, y = event.target.x, event.target.y
        if not (ey <= y < ey + height and ex - _DISCLOSURE_GUTTER <= x < ex):
            return False
        if event.count == 2:
            if not self._has_locator(element):
                return False
            self._comment(
                "two clicks on the triangle toggle twice and leave the row as"
                " it was, so the pair cancels out and nothing is replayed",
                state,
            )
            return _DROPPED
        return self._render_toggle(element, state)

    def _render_toggle(self, element: ElementRef, state: _State) -> bool:
        """Render the replay-decided expand()/collapse() toggle for an element.

        Read at replay -- collapse if open, expand if not -- rather than as a
        direction fixed from the `expanded` the recording captured: that read is
        not reliably from before the click (see `_expand_click`), so replaying
        the toggle itself reproduces the recording from whatever state it
        started in.

        Shared by the two gestures onto a disclosure control that toggle: the
        double click of `_expand_click` and the single gutter click of
        `_disclosure_click`. The third, the gutter's *pair*, is the one that
        renders as nothing at all; see `_disclosure_click`.
        """
        locator = self._element_expr(element, state)
        if locator is None:
            return False
        state.capabilities.add("ELEMENT_ACTION")
        state.lines.extend(
            [
                f"if {locator}.expanded:",
                f"    {locator}.collapse()",
                "else:",
                f"    {locator}.expand()",
            ]
        )
        state.pointer = None
        return True

    def _double_click(self, event: Click, state: _State) -> bool:
        """Render a double click on a named element that stays a double click.

        Two `Element.click()` calls are not a double click: each is a separate
        round trip through the accessibility bus, which is slower than any
        double-click interval -- and the failure is silent: double-clicking a
        folder icon simply does not open the folder. Seen in a real recording
        of a file manager.

        Asked of the element itself -- `Element.double_click`, which the floor
        this package names guarantees, so there is no session spelling left to
        fall back to. The element is located first and its *live* extents drive
        the move, so the locator stays an element -- the point is read at
        replay, not baked in -- while the gesture stays one gesture.

        Every reason to refuse is checked before the locator is asked for, the
        rule `_element_call` states and for the same reason: `_element_expr`
        records the element capability and can emit a disambiguating `within=`
        binding, and a refusal that had already called it left both behind on a
        script that renders the gesture as coordinates -- a `gui.require(...,
        ELEMENT_TREE)` preamble refusing the whole run on an element-less
        desktop, for a capability the file never uses, plus a bound variable
        nothing reads.
        """
        element = event.target.element
        if element is None or element.extents is None:
            # Nothing said this element has a position worth trusting, and a
            # move to a rectangle that does not exist is worse than two clicks.
            return False
        locator = self._element_expr(element, state)
        if locator is None:
            return False
        state.capabilities.update(
            {"ELEMENT_TREE", "ELEMENT_GEOMETRY", "POINTER_MOVE", "POINTER_BUTTON"}
        )
        state.lines.append(f"{locator}.double_click()")
        state.pointer = None
        return True

    def _note_button_fallback(self, event: Click, state: _State) -> None:
        """Explain a coordinate click on an element that could have been named."""
        element = event.target.element
        if (
            not self.options.comments
            or event.button == 1
            or element is None
            or not element.addressable
            or self.options.locators != "element"
        ):
            return
        button = _BUTTONS.get(event.button, f"button {event.button}")
        state.lines.append(
            f"# {element.name!r} was named, but Element.click() takes no button,"
        )
        state.lines.append(f"# so this {button} click has to stay a coordinate")

    def _note_unclickable_fallback(self, event: Click, state: _State) -> None:
        """Explain a coordinate click on an element AT-SPI would not let click."""
        element = event.target.element
        if (
            not self.options.comments
            or event.button != 1
            or element is None
            or not element.addressable
            or element.clickable
            or self.options.locators != "element"
            or self._effective_click_via(state) == "pointer"
        ):
            return
        api = element_api(state.session_type)
        state.lines.append(
            f"# {element.name!r} was named, but offered {api} no click or"
        )
        state.lines.append("# press action, so this has to stay a coordinate")

    def _note_pointer_fallback(self, event: Click, state: _State) -> None:
        """Explain a coordinate click the pointer route could not name.

        Under `click_via = "pointer"` a named element falls to a coordinate
        only when it publishes no rectangle to aim at -- the one thing the
        pointer route needs. `_note_unclickable_fallback`'s account ("no click
        or press action") is the action route's refusal, and would misdescribe
        this one, so the two are told apart by which route is in force.
        """
        element = event.target.element
        if (
            self._effective_click_via(state) != "pointer"
            or not self.options.comments
            or event.button != 1
            or element is None
            or not element.addressable
            or element.extents is not None
            or self.options.locators != "element"
        ):
            return
        state.lines.append(
            f"# {element.name!r} was named, but published no rectangle to aim"
        )
        state.lines.append("# the pointer route at, so this stays a coordinate")

    def _note_unresolved_fallback(self, event: Click, state: _State) -> None:
        """Explain a coordinate click where no element could be named at all.

        The three fallbacks above each speak of a *named* element that could
        not be clicked; this is the opposite case the resolver records on the
        target -- it found an accessible answer under the point but declined to
        name it (one from another process, one that bottomed out at the
        toplevel, one that did not cover the point), leaving a bare coordinate
        click that otherwise carries no explanation at all. The reason is the
        resolver's own, captured at record time (`Target.reason`); without it
        there is nothing to say, so a point that simply had nothing accessible
        under it stays silent as before.
        """
        if (
            not self.options.comments
            or event.target.element is not None
            or event.target.reason is None
            or self.options.locators != "element"
        ):
            return
        self._comment(
            f"no element could be named here: {event.target.reason}, so this"
            " stays a coordinate click",
            state,
        )

    def _note_action_unavailable(self, event: Click, state: _State) -> None:
        """Explain a click the action route left unclicked.

        Under `click_via = "action"` a named element is replayed as its
        accessible action or not at all -- the route exists for a replay that
        must not inject a pointer, so an element with no click action cannot
        fall through to a coordinate the way the ladder does. The click is
        dropped and this says why.
        """
        element = event.target.element
        if (
            self._effective_click_via(state) != "action"
            or not self.options.comments
            or event.button != 1
            or element is None
            or not element.addressable
            or element.clickable
            or self.options.locators != "element"
        ):
            return
        api = element_api(state.session_type)
        state.lines.append(
            f"# {element.name!r} was named, but offered {api} no click or"
        )
        state.lines.append("# press action, so the action route left it unclicked")

    def _note_repeat(self, event: Click, state: _State) -> None:
        """Explain a repeated click beyond a double.

        pyguitest has no primitive past double_click.
        """
        if event.count > 1 and self.options.comments:
            state.lines.insert(
                len(state.lines) - event.count,
                f"# recorded as a {event.count}x click; pyguitest has no"
                " primitive past double_click,",
            )
            state.lines.insert(
                len(state.lines) - event.count,
                "# so this is consecutive clicks and depends on the"
                " toolkit's click interval",
            )

    def _note_element_repeat(self, event: Click, state: _State) -> None:
        """Explain a repeated click on a named element.

        A double click on a named element is normally one gesture (see
        `_double_click`); this is the path left when that declined, which is
        the element carrying no rectangle to move to. A repeat past two has no
        primitive on either path and lands here too.
        """
        if event.count > 1 and self.options.comments:
            if event.count == 2:
                reason = "the element has no rectangle to move to, so"
            else:
                reason = "pyguitest has no primitive past double_click, so"
            word = "double" if event.count == 2 else f"{event.count}x"
            state.lines.insert(
                len(state.lines) - event.count,
                f"# recorded as a {word} click; {reason} this is",
            )
            state.lines.insert(
                len(state.lines) - event.count,
                "# consecutive clicks and depends on the toolkit's"
                " double-click interval",
            )

    # -- checks --------------------------------------------------------------

    def _emit_assertion(self, event: Assertion, state: _State) -> None:
        """Render a check the person recording asked for.

        Dispatched by name the same way events are, so an unknown check from a
        recording made by a later version degrades to a comment rather than
        being dropped without trace.

        The name is checked against the model's own `CHECKS` before anything is
        looked up, because `_check_<name>` is not a namespace of renderers
        alone: `_check_comment(what, state)` labels a check in the words of the
        person who will read it, and a recording asking for `"check":
        "comment"` -- a hand-edited session, which `--regenerate` invites --
        reached it with the `Assertion` itself in place of `what` and printed
        the dataclass repr into the script, the `expected` value and all. A
        sensitive check's value went in with it, in clear, past the redaction
        the rest of this generator applies and with no warning anywhere. An
        allowed name whose renderer is somehow missing is reported the same
        way, so the degrade-to-a-warning path covers both.
        """
        renderer = (
            getattr(self, f"_check_{event.check}", None)
            if event.check in CHECKS
            else None
        )
        if renderer is None:
            state.warnings.append(f"unknown check {event.check!r} was not generated")
            return
        renderer(event, state)

    def _described(self, event: Assertion) -> Assertion:
        """`event` as this generator has decided to treat it, for describing.

        `describe_assertion` reads the event's own `sensitive` flag and
        nothing else, which is right for the live console but wrong here as
        soon as `options.sensitive` makes a run secret that the normalizer
        did not mark. Without this the *call* was redacted to `SECRET_1`
        while the `# Check:` comment beside it still printed the expected
        text in clear -- a leak inside the redaction, and in the one output
        a reader scans first.
        """
        if self._is_secret(event) and not event.sensitive:
            return replace(event, sensitive=True)
        return event

    def _check_text(self, event: Assertion, state: _State) -> None:
        """Render a check that an element still reads what it read when recorded."""
        element = event.target.element
        if element is None:
            state.warnings.append(describe_assertion(self._described(event)))
            return
        if self._is_secret(event) and self.options.redact_sensitive:
            expected = self._secret_name(state)
        else:
            expected = _literal(str(event.expected))
        self._check_comment(
            describe_assertion(
                self._described(event),
                redact_sensitive=self.options.redact_sensitive,
            ),
            state,
        )
        self._expect("expect_text", element, state, f"equals={expected}")

    def _check_checked(self, event: Assertion, state: _State) -> None:
        """Render a check on a checkbox, radio button or toggle."""
        element = event.target.element
        if element is None:
            state.warnings.append(describe_assertion(event))
            return
        self._check_comment(describe_assertion(event), state)
        self._expect(
            "expect_checked", element, state, f"checked={bool(event.expected)}"
        )

    def _check_showing(self, event: Assertion, state: _State) -> None:
        """Render a check that an element is on screen.

        The floor: all that can be asked of a button, whose text is its own
        name and whose state says nothing about whether the application did
        what it was told.
        """
        element = event.target.element
        if element is None:
            state.warnings.append(describe_assertion(event))
            return
        self._check_comment(describe_assertion(event), state)
        self._expect("expect_showing", element, state)

    def _check_window(self, event: Assertion, state: _State) -> None:
        """Render a check that a window is open, where no element could be named."""
        window = event.target.window
        if window is None or not window.title:
            state.warnings.append(describe_assertion(event))
            return
        self._check_comment(describe_assertion(event), state)
        state.capabilities.add("WINDOW_LIST")
        # With the configured timeout, like both window *lookups* -- raising
        # `default_timeout` for a slow application reached every other wait
        # and silently not this one, which took pyguitest's own default.
        wait = self.options.default_timeout
        state.lines.append(
            f"gui.expect_window({_title_pattern(window.title)}, timeout={wait:g})"
        )
        state.checks += 1

    def _check_nothing(self, event: Assertion, state: _State) -> None:
        """Record that a check was asked for where nothing could be identified.

        A warning rather than a comment, so it reaches the header even with
        comments switched off. A check the recorder quietly dropped is worse
        than one it admits it could not make: the script would otherwise look
        like it verifies something it never does.
        """
        state.warnings.append(describe_assertion(event))

    def _expect(
        self, helper: str, element: ElementRef, state: _State, extra: str = ""
    ) -> None:
        """Emit one `expect_` call against a named element.

        Scoped the same way a clicked element is (see `_element_expr`): a
        check on one of two same-named elements needs `within=` exactly as
        much as a click on it would, and is subject to the same collision
        warning when ancestry cannot tell them apart.
        """
        state.capabilities.add("ELEMENT_TREE")
        args = self._role_arg(element.role, state)
        scope = self._scope_for(element, state)
        tail = f", {extra}" if extra else ""
        if scope is not None:
            within = self._ancestor_var(scope, state)
            tail += f", within={within}"
        # With the configured timeout, exactly as `_check_window`'s
        # `expect_window` is: raising `default_timeout` for a slow application
        # reached every window lookup and silently not these element checks,
        # which took pyguitest's own `expect_*` default instead.
        wait = self.options.default_timeout
        state.lines.append(
            f"gui.{helper}({args}, name={_literal(element.name)}{tail}, "
            f"timeout={wait:g})"
        )
        state.checks += 1

    def _check_comment(self, what: str, state: _State) -> None:
        """Label a check in the words of the person who will read it."""
        self._comment(f"Check: {what}", state)

    def _emit_drag(self, event: Drag, state: _State) -> None:
        """Render a drag as pyguitest's own drag primitive.

        A drag that *moves a window* has to be written in screen coordinates.
        Every other point in a generated script is relative to its window,
        because that is what survives the window being somewhere else -- but
        the window here is the thing being dragged, so it travels with the
        pointer and the offset within it barely changes. Both endpoints then
        render against different origins and collapse: a real recording of
        someone dragging a calculator around produced
        `gui.drag((x + 485, y + 49), (x + 485, y + 49))`, which moves nothing
        while looking like it does.
        """
        state.capabilities.update({"POINTER_MOVE", "POINTER_BUTTON", "TIMING"})
        button = "" if event.button == 1 else f", button={event.button}"
        if event.start.screen:
            button += f", screen={event.start.screen}"
        if _dragged_its_own_window(event):
            self._tally_aim(
                None,
                state,
                kind=event.kind,
                anchor=event.start,
                reason=(
                    "this drag moved the window it began in, so its endpoints "
                    "are screen coordinates"
                ),
            )
            self._comment(
                "this drag moved the window it began in, so its endpoints are "
                "screen coordinates rather than offsets into a window that "
                "was moving at the time",
                state,
            )
            start = f"{event.start.x}, {event.start.y}"
            end = f"{event.end.x}, {event.end.y}"
            state.pointer = None
            route, _ = self._drag_route(event, state, screen_coordinates=True)
            state.lines.append(f"gui.drag(({start}), ({end}){button}{route})")
            return
        start = self._point(event.start, state)
        end = self._point(event.end, state)
        route, route_screen = self._drag_route(event, state, screen_coordinates=False)
        # One gesture, classified by its weakest point: a drag whose start
        # survives the window moving still breaks if its end landed on the
        # desktop or its route crossed a frame and got pinned to the screen
        # -- counting it by where it began reported a file as free of screen
        # coordinates while `gui.drag(...)` right here carried them.
        relative = (
            self._renders_window_relative(event.start)
            and self._renders_window_relative(event.end)
            and not route_screen
        )
        if relative:
            self._tally_aim(event.start, state, kind=event.kind)
        else:
            # The anchor is the end that FORCED the classification: a drag
            # can start window-relative and end on bare coordinates, and
            # reporting the start would name the wrong half of the gesture.
            # Both ends surviving means the route alone pinned it.
            anchor = next(
                (
                    t
                    for t in (event.start, event.end)
                    if not self._renders_window_relative(t)
                ),
                event.start,
            )
            route_only = self._renders_window_relative(anchor)
            self._tally_aim(
                None,
                state,
                kind=event.kind,
                anchor=anchor,
                reason=(
                    "the recorded route crossed out of the drag's own window, "
                    "so the whole gesture is written in screen coordinates"
                    if route_only
                    else None
                ),
            )
        state.lines.append(f"gui.drag(({start}), ({end}){button}{route})")
        state.pointer = end

    def _drag_route(
        self, event: Drag, state: _State, *, screen_coordinates: bool
    ) -> tuple[str, bool]:
        """The `via=` argument for a drag's recorded route, and how it aims.

        The second half of the answer is whether the rendered points are raw
        screen pairs, because the drag's own classification in the targeting
        summary has to count the whole gesture: endpoints that survive a
        window move mean nothing if the route between them is pinned to the
        screen. Returned from here rather than re-derived by the caller, so
        the tally and the rendering cannot disagree -- the same reasoning as
        `_renders_window_relative`.

        The route *is* the gesture, and pyguitest's `drag` glides between one
        end and the other: without this a recorded curve replays as a straight
        line, which is a different thing to have dragged. Points come thinned
        to the corners the hand turned on, as a movement's do.

        There are two ways to write one, and which is available decides itself.
        When every point of the route shares a frame with the drag's end, the
        whole list is measured against that window's origin -- one
        `window_x`/`window_y` read serves it -- and reads like the rest of the
        script. When it does not, because the drag crossed into another window
        or a window moved underneath it, there is no single origin to measure
        the list against, so every point is written as a screen coordinate
        instead, exactly as the drag's own two ends are once its window has
        moved. Screen coordinates are less portable and always valid; a route
        without them is a gesture that did not happen.
        """
        one_frame = all(_same_frame(point, event.end) for point in event.route)
        points = list(event.route)
        if not points or _straight([*points, event.end]):
            return "", False
        kept = _thin(points, self.options.max_waypoints)
        rendered = []
        for point in kept:
            if screen_coordinates or not one_frame:
                rendered.append(f"({point.x}, {point.y})")
            else:
                rendered.append(f"({self._point(point, state)})")
        return f", via=[{', '.join(rendered)}]", screen_coordinates or not one_frame

    def _emit_scroll(self, event: Scroll, state: _State) -> None:
        """Render wheel movement in detents, at the point it was recorded at.

        The wheel acts on whatever is under the pointer, so a scroll emitted
        without first putting the pointer back scrolls whichever widget the
        previous action left it over.
        """
        if not event.dx and not event.dy:
            return
        state.capabilities.update({"POINTER_MOVE", "POINTER_SCROLL"})
        self._tally_aim(event.target, state, kind=event.kind)
        self._move(event.target, state)
        parts = []
        if event.dx:
            parts.append(f"dx={event.dx}")
        if event.dy:
            parts.append(f"dy={event.dy}")
        state.lines.append(f"gui.scroll({', '.join(parts)})")

    def _emit_textinput(self, event: TextInput, state: _State) -> None:
        """Render typed text, into a named field where one was identified.

        Two renderings, and which one is right is decided by what the field
        held when the run began rather than by what could be named. See
        `_replaces_the_value`: `set_text` on a field that was empty is an exact
        rendering of the run and the better one -- no caret, no rectangle, no
        key handling, and a locator that survives the window moving -- while on
        a field that already held text it is a different act from the one
        recorded, and the keystrokes themselves are what reproduces it.
        """
        if self._is_secret(event):
            text = self._secret(event, state)
            # Said at the point of use, not only in the binding block at the
            # top: a reader scanning the body should not have to work out why
            # one `type_text` takes a name where every other takes a string.
            # An event that carries its own note says *why* (the recorder was
            # too far behind to know the field), which the password wording
            # here would contradict.
            #
            # So does `options.sensitive`, for the same reason one step over:
            # the flag is the caller declaring every run secret, *not* the
            # accessibility tree reporting a password field -- so claiming
            # the role is a claim nothing here can support, and a reader who
            # goes looking for the password field will not find one.
            if event.note:
                why = "the text itself was never written here"
            elif not event.sensitive:
                why = (
                    "every typed run in this script is withheld (--sensitive), "
                    "so the text itself was never written here"
                )
            else:
                why = (
                    "this went into a password field, so the text itself was "
                    "never written here"
                )
            self._comment(why, state)
        else:
            text = _literal(event.text)
        element = event.target.element if event.target else None
        if (
            self.options.locators == "element"
            and element is not None
            and element.role in _TEXT_ROLES
            and element.name
            and _replaces_the_value(event, state.continued_runs)
        ):
            state.capabilities.update({"ELEMENT_TREE", "ELEMENT_ACTION"})
            # Scoped like every other named lookup. This one was left
            # unscoped when clicks, checks and waits gained `within=`, so a
            # second application with a field of the same name could take
            # the recorded text -- the one place where getting the wrong
            # element types a value into it rather than merely reading it.
            scope = self._scope_for(element, state)
            within = (
                "" if scope is None else f", within={self._ancestor_var(scope, state)}"
            )
            state.lines.append(
                f"gui.text_field({_literal(element.name)}{within}).set_text({text})"
            )
            return
        self._note_caret_typing(event, state)
        self._focus_before_typing(event.target, state)
        state.capabilities.add("TEXT_ENTRY")
        self._note_unidentified_text(event, state)
        state.lines.append(f"gui.type_text({text})")

    def _note_opening_click(self, event: Click, state: _State) -> None:
        """Say why a click that opens a window or menu goes through the pointer.

        Only where this generator *chose* the route: a caller who set
        `click_via` asked for what they got and needs no explanation, while
        this one is the generator overriding its own default ladder for one
        click, which a reader comparing two clicks in the same file would
        otherwise have to guess at.
        """
        if self.options.click_via != "auto" or not state.via_supported:
            return
        if id(event) in state.menu_walk_clicks:
            if self._effective_click_via(state, event) == "pointer":
                self._comment(
                    "through the pointer, not the accessible action: the keys after "
                    "this walk the menu it opens, and GTK selects the first item of a "
                    "menu opened by its action, so they would choose the next one down",
                    state,
                )
            else:
                self._comment(
                    "check which item the keys after this choose: the recording has "
                    "no position for this menu, so its accessible action opens it, "
                    "and GTK 3 then has the first item selected already",
                    state,
                )
            return
        if id(event) not in state.opening_clicks:
            return
        self._comment(
            "through the pointer, not the accessible action: this click opens a "
            "window, and a dialog that runs its own loop inside the action that "
            "opened it leaves every later action in that application unanswered "
            "-- measured, with the dialog still open at the end of the script",
            state,
        )

    def _note_caret_click(self, event: Click, state: _State) -> None:
        """Say why a click this generator could have named is a point instead.

        Emitted after the move it explains rather than before it, like every
        other note on this path: the move renders the window binding and the
        geometry read ahead of itself, so a comment written first ends up
        several lines above the two calls it is about.
        """
        if id(event) not in state.caret_clicks:
            return
        self._comment(
            "kept as a point: the typing after this goes in at the caret this "
            "click placed, which no named call can aim at",
            state,
        )

    def _note_caret_typing(self, event: TextInput, state: _State) -> None:
        """Say that a named field was typed into rather than had its value set.

        The one case where a field this generator *could* have named is typed
        into instead, so the reason is said at the line and kept in the
        warnings: this run went in at a caret, and a replay reproduces it only
        if the caret lands where it did when this was recorded. The click that
        put it there is kept as a coordinate for exactly that reason -- see
        `_caret_clicks` -- and a run reached by Tab or by the application
        focusing the field has whatever caret that leaves, which is the
        toolkit's own convention and not something a recording can set.

        What the field held is deliberately *not* written into the script.
        `prior_text` is desktop content the person did not type during the
        recording -- the rest of a note, somebody else's name in a form -- and
        this comment needs only the fact that there was some: why the line is
        keystrokes rather than a value does not depend on what they were. The
        recording file keeps it, as it keeps a check's expected value, and
        says at save time that it holds what was on screen.
        """
        element = event.target.element if event.target else None
        if (
            element is None
            or not element.name
            or _replaces_the_value(event, state.continued_runs)
        ):
            return
        self._comment(
            f"{element.name!r} already held text when this was recorded, so this "
            "typing went in at a caret rather than replacing the field. Typed "
            "as keystrokes for that reason, not set as a value",
            state,
        )
        warning = (
            f"{element.name!r} already held text when it was typed into, so the "
            "run is emitted as keystrokes at the caret the click before it "
            "placed -- a replay reproduces it only where the field holds the "
            "same text and the click lands in the same place in it. A field "
            "that was empty is set by value instead, which needs neither"
        )
        if warning not in state.warnings:
            state.warnings.append(warning)

    def _note_unidentified_text(self, event: TextInput, state: _State) -> None:
        """Say when typed text went somewhere the recording could not name.

        Password redaction works by *recognising* the field: text is withheld
        only where the element under it published the `password text` role. So
        a password typed into a field the recording never identified is
        written into the script in clear, and nothing about the script says
        so. That happened for real, into a network-share authentication
        dialog reached by Tab from the username field -- the recorder still
        believed it was in the username field, which is not a password field,
        so the password went in verbatim.

        This cannot be fixed by guessing: withholding every unidentified run
        would redact most typing on a toolkit whose hit-testing does not work,
        and guessing from the text itself is worse. What it can do is stop
        being silent, so that `--sensitive` gets used where it matters.

        A *named* field is not this warning's subject, and two paths now reach
        `type_text` with one: a run at a caret (see `_note_caret_typing`) and
        any run under `locators` other than `"element"`. Both used to collect a
        warning saying the field could not be identified, which is the one
        thing that was not true about them -- and a false claim here is worse
        than none, since what this exists to make a reader do is check the file
        for a secret the recorder could not have known about.
        """
        if self._is_secret(event) or not self.options.redact_sensitive:
            return
        element = event.target.element if event.target else None
        if element is not None and element.name:
            return
        warning = (
            "typed text went to a field this recording could not identify, so "
            "it is in this script verbatim. Password fields are only withheld "
            "when they can be recognized -- if any of this was a secret, "
            "re-record with --sensitive and treat this file as credential-"
            "bearing until you have checked it"
        )
        if warning not in state.warnings:
            state.warnings.append(warning)

    def _is_secret(self, event: TextInput | Assertion) -> bool:
        """Whether this event's text is to be treated as a secret.

        Either the normalizer recognised the field it went into (the event's
        own flag, set from the `password text` role) or the caller declared
        every run secret (`options.sensitive`). One predicate for both so a
        new use site cannot honour one and miss the other, which is how
        `--sensitive` came to be inert on `--regenerate`.

        `event.sensitive` directly, not through `getattr`: both types in the
        annotation declare the field, so a default would only swallow a
        rename or a typo -- and swallowing it would answer "not secret" for
        every event, which is the one wrong answer that writes text into the
        script.
        """
        return bool(event.sensitive or self.options.sensitive)

    def _secret(self, event: TextInput, state: _State) -> str:
        """Render sensitive input as an environment lookup, never as a literal."""
        if not self.options.redact_sensitive:
            return _literal(event.text)
        return self._secret_name(state)

    def _secret_name(self, state: _State) -> str:
        """Bind the next environment variable standing in for a redacted value."""
        name = f"SECRET_{len(state.redacted_names) + 1}"
        state.redacted_names.append(name)
        return name

    def _focus_before_typing(self, target: Target | None, state: _State) -> None:
        """Confirm the window about to be typed into actually holds focus.

        Keyboard input is the one thing that goes somewhere invisible when it
        goes wrong: a click lands at a coordinate whether or not the window
        was ready, but a keystroke goes to whatever *does* hold focus, and a
        freshly-opened window can exist -- `expect_window` has already
        returned it -- a moment before the window manager gives it focus.
        Reproduced live twice: typed text landing in the terminal the replay
        script was itself running in.

        So focus is confirmed here, immediately before typing, and nowhere
        else. It deliberately does not happen when a window is merely bound:
        raising a window as a side effect of looking it up is what dismissed
        an open menu by lifting the desktop out from under it, also live.
        Emitted once per switch -- typing two runs into one window without
        leaving it confirms focus once.
        """
        window = target.window if target else None
        if window is None or not window.addressable:
            return
        name = self._window_var(window, state)
        if name == state.focused_window:
            return
        self._focus_window(name, state)

    def _emit_keystroke(self, event: KeyStroke, state: _State) -> None:
        """Render a single key tap."""
        self._focus_before_typing(event.target, state)
        state.capabilities.add("KEY_EVENT")
        state.lines.append(f"gui.tap_key({_literal(event.key)})")

    def _emit_hotkey(self, event: HotKey, state: _State) -> None:
        """Render a modifier combination in send_keys' grammar.

        `KEY_EVENT`, not `TEXT_ENTRY`: send_keys declares no capability of its
        own and reaches the keyboard through `press_key`, so a script that
        required TEXT_ENTRY could pass `require()` on a backend that cannot
        press a modifier at all.
        """
        self._focus_before_typing(event.target, state)
        state.capabilities.add("KEY_EVENT")
        state.lines.append(f"gui.send_keys({_literal(_hotkey_string(event.keys))})")

    def _emit_windowactivate(self, event: WindowActivate, state: _State) -> None:
        """Render raising a window, binding it to a variable first."""
        if not event.window.addressable:
            self._comment(
                f"a window with {_unaddressable_reason(event.window)} was activated",
                state,
            )
            return
        name = self._window_var(event.window, state)
        self._focus_window(name, state)

    def _focus_window(self, name: str, state: _State) -> None:
        """Emit `gui.focus_window(name)` and invalidate what a raise moves.

        One helper for `_emit_windowactivate` and `_focus_before_typing`,
        because the invalidation set is the load-bearing half and used to be
        edited twice: when the next cached-position field joins `_State`
        (as `geometry_origin` and `pointer` each did), a copy that misses it
        reintroduces the documented bug -- a window-relative click after a
        focus switch reusing the origin read before the window moved, or a
        stale pointer suppressing the move a click needed.

        focus_window, not activate_window: it waits for the window to stop
        moving, asks more than once, and confirms the request was honored.
        The two callers are the only places a generated script should do
        that -- where the recording says the person deliberately switched
        windows, and immediately before typing -- rather than on every
        window it happens to bind, which is what dismissed an open menu by
        raising the desktop underneath it.
        """
        state.capabilities.add("WINDOW_ACTIVATE")
        state.lines.append(f"gui.focus_window({name})")
        state.focused_window = name
        # Raising a window can move it, so neither the cached origin nor the
        # pointer position is trustworthy past this line.
        state.geometry_for = None
        state.geometry_origin = None
        state.pointer = None

    def _emit_waitforwindow(self, event: WaitForWindow, state: _State) -> None:
        """Render waiting for a window to appear."""
        if not event.window.addressable:
            self._comment(
                f"waited for a window with {_unaddressable_reason(event.window)}",
                state,
            )
            return
        self._window_var(event.window, state, timeout=event.timeout)

    def _emit_waitforelement(self, event: WaitForElement, state: _State) -> None:
        """Render waiting for an element to appear.

        Scoped like a click on the same element would be (see
        `_element_expr`): waiting for one of two same-named elements needs
        `within=` exactly as much as clicking it does, once it appears.
        """
        state.capabilities.add("ELEMENT_TREE")
        args = self._role_arg(event.element.role, state)
        if event.element.name:
            args += f", name={_literal(event.element.name)}"
            scope = self._scope_for(event.element, state)
            if scope is not None:
                # The timeout goes with it: the container is usually the
                # thing that has yet to appear, so binding it without a wait
                # failed on the line above this one. See `_ancestor_var`.
                within = self._ancestor_var(scope, state, wait=event.timeout)
                args += f", within={within}"
        state.lines.append(
            f"gui.wait_for_element({args}, timeout={event.timeout:g}, "
            f"interval={_WAIT_INTERVAL:g})"
        )
        # Waiting for an element means the window under the pointer just
        # changed, so where the pointer was says nothing about where it is.
        state.pointer = None

    def _emit_waitforidle(self, event: WaitForIdle, state: _State) -> None:
        """Render waiting for the target process to stop burning CPU.

        The pid observed while recording means nothing at replay time, so the
        one this emits comes from the window: `Window.pid`, populated when the
        backend offers `WINDOW_PID`, which the preamble then requires. Without
        a window to hang it on there is no pid to wait on and this degrades to
        a sleep.
        """
        if event.window is None or not event.window.addressable:
            state.capabilities.add("TIMING")
            self._comment("no window to take a pid from, so this is a sleep", state)
            state.lines.append(f"gui.wait({self.options.default_timeout:g})")
            return
        name = self._window_var(event.window, state)
        state.capabilities.add("WINDOW_PID")
        state.lines.append(
            f"gui.wait_for_idle({name}.pid, timeout={event.timeout:g}, "
            f"interval={_IDLE_INTERVAL:g})"
        )

    # -- locators ------------------------------------------------------------

    def _comment(self, text: str, state: _State) -> None:
        """Append an explanatory comment, unless comments are switched off.

        Wrapped, because `ruff format` will not do it: a comment is opaque to
        a formatter, so a long one is the only thing in a generated file that
        can run past the line limit -- and the explanatory ones here, which
        quote window titles, are exactly the long ones.
        """
        if not self.options.comments:
            return
        # 8 for the body indent, 2 for "# ", against the project's own limit.
        state.lines.extend(f"# {line}" for line in textwrap.wrap(text, width=78))

    def _move(self, target: Target, state: _State, via: Sequence[Target] = ()) -> None:
        """Put the pointer at `target`, unless it is already known to be there.

        Tracking the last emitted position is what keeps a click and the
        scroll that follows it at the same place from emitting the same move
        twice, and is why a scroll can afford to always ask for one.

        `via` is the route a movement took, already thinned. It is rendered as
        literal tuples rather than built in a loop because a generated script
        is meant to be one a person would have been willing to write; see
        `motion` on GeneratorOptions.

        The settle wait goes with the move it belongs to: a second action at
        a point the pointer is already on pays for no second wait. That is a
        deliberate decision rather than an oversight -- see
        `test_the_settle_wait_only_fires_once_for_a_stationary_click`, which
        pins it -- and a review suggestion to synchronize every unattributed
        action separately was declined on its strength: whatever is at that
        point has already had its moment, and the alternative charges every
        stationary click for a wait it never asked for.
        """
        point = self._point(target, state)
        if point == state.pointer:
            return
        if target.window is None:
            self._comment(
                "nothing resolved a window for this point when it was "
                "recorded, so whatever is about to receive it gets a moment "
                "to finish appearing first",
                state,
            )
            state.capabilities.add("TIMING")
            state.lines.append(f"gui.wait({_UNATTRIBUTED_SETTLE:g})")
        screen = f", screen={target.screen}" if target.screen else ""
        if not _shaped(self.options.motion) or not state.natural_motion:
            # Either not asked for, or a pyguitest without the shaped call --
            # render() has already warned about the second.
            state.lines.append(f"gui.move_mouse({point}{screen})")
        else:
            rendered = [f"({self._point(waypoint, state)})" for waypoint in via]
            via_arg = f", via=[{', '.join(rendered)}]" if rendered else ""
            state.lines.append(f"gui.move_mouse_naturally({point}{screen}{via_arg})")
        state.pointer = point

    def _element_call(
        self, element: ElementRef | None, state: _State, action: str
    ) -> str | None:
        """Return an element-based call, or None if no element can be named.

        Checked before `_element_expr` is asked for a locator, not after: that
        call can already emit a disambiguating `within=` line as a side
        effect, and an element this is about to refuse for lacking a click
        action should not leave that line behind for a call it never renders.
        """
        if element is not None and not element.clickable:
            return None
        return self._element_locator_call(element, state, action)

    def _element_locator_call(
        self, element: ElementRef | None, state: _State, action: str
    ) -> str | None:
        """A locator plus an action on it, with no actionability gate.

        Separate from `_element_call` because `select()` is gated on
        `selectable` rather than `clickable` -- a tree item offers the first
        and not the second -- and both have to reach the locator without a
        refused call leaving a `within=` line behind.
        """
        locator = self._element_expr(element, state)
        if locator is None:
            return None
        state.capabilities.add("ELEMENT_ACTION")
        return f"{locator}.{action}"

    def _has_locator(self, element: ElementRef) -> bool:
        """Whether the locator options can name this element at all.

        `_element_expr`'s own gate, split out for the one caller that has to
        know the answer *before* anything is rendered: `_disclosure_click`
        consumes a double click on a triangle rather than toggling on it, and
        that is the better render only where the row could have been named.
        Asking `_element_expr` instead would record the element capability and
        can emit a disambiguating `within=` binding, for a call that is never
        rendered.
        """
        return self.options.locators == "element" and element.addressable

    def _scope_for(self, element: ElementRef, state: _State) -> _Scope | None:
        """The `within=` scope for `element`: collision first, window second.

        The one place this is decided, for the three emitters that need the
        same answer -- a click (`_element_expr`), a check (`_expect`) and a
        wait (`_wait_for_element`). A real collision's disambiguating
        ancestor wins, because it is the more specific of the two. Failing
        that, the window-ish ancestor the recording saw, so a lookup cannot
        wander into another application: see `_window_scope`.

        An element whose collision could not be resolved by ancestry is left
        unscoped deliberately, which is why `ambiguous_elements` is consulted
        here: both halves of such a pair would otherwise take the same window
        scope and read as though something had told them apart.
        """
        key: _ElementKey = (element.role, element.name, element.path)
        scope = state.element_scopes.get(key)
        if scope is None and key not in state.ambiguous_elements:
            scope = _window_scope(element)
        if scope is not None and scope[0] in _SCOPE_ROLES and element.former_titles:
            scope = (*scope, *element.former_titles)
        return scope

    def _element_expr(self, element: ElementRef | None, state: _State) -> str | None:
        """Return the expression that finds this element, without an action.

        Split out from `_element_call` because a double click needs the
        element itself rather than a method on it -- see `_double_click`.
        """
        if element is None or not self._has_locator(element):
            return None
        state.capabilities.add("ELEMENT_TREE")
        scope = self._scope_for(element, state)
        if element.role in _MENU_ROLES:
            # The waiting locator, not the read-once one: see _MENU_ROLES.
            args = self._role_arg(element.role, state)
            if scope is None:
                return (
                    f"gui.expect_element({args}, "
                    f"name={_literal(element.name)}, timeout={_MENU_WAIT:g})"
                )
            within = self._ancestor_var(scope, state)
            return (
                f"gui.expect_element({args}, name={_literal(element.name)}, "
                f"within={within}, timeout={_MENU_WAIT:g})"
            )
        if scope is None:
            sugar = _SUGAR.get(element.role)
            if sugar is not None:
                return f"gui.{sugar}({_literal(element.name)})"
            args = self._role_arg(element.role, state)
            return f"gui.element({args}, name={_literal(element.name)})"
        within = self._ancestor_var(scope, state)
        # The sugar is kept where one exists: every `gui.*` element factory
        # takes `within=`, so scoping costs none of the readability. (It
        # once did not, which is why this used to drop to `gui.element`.)
        sugar = _SUGAR.get(element.role)
        if sugar is not None:
            return f"gui.{sugar}({_literal(element.name)}, within={within})"
        args = self._role_arg(element.role, state)
        return f"gui.element({args}, name={_literal(element.name)}, within={within})"

    def _ancestor_var(
        self, ancestor: _Scope, state: _State, wait: float | None = None
    ) -> str:
        """Bind a disambiguating ancestor to a variable, finding it once.

        Cached by (role, name) in `state.scope_vars` so two elements that
        need the same scoping container -- two fields in one dialog, say --
        share a single lookup rather than searching for their shared parent
        twice.

        `wait` is the timeout of the wait this scope is *for*, and it is what
        keeps a scoped wait from failing before it waits. The binding is an
        immediate lookup, emitted on the line above its user -- fine for a
        click, where the container is already on screen, and wrong for
        `wait_for_element`, whose whole premise is that what it waits for is
        not there yet. The container usually *is* the thing that has yet to
        appear (the dialog holding the element), so an unscoped script waited
        and a scoped one raised `WindowNotFound` on the line before the wait.
        Given a timeout, the container is waited for first.

        The cache does not get to skip that. A binding made for a click
        carries no wait of its own, and a wait rendered later against the
        same container used to return the cached variable and emit nothing
        -- silently recreating the exact failure above for any element
        whose dialog had already scoped a click or a check. The variable is
        still reused; the wait is emitted in front of it, once per
        container (`state.waited_scopes`).
        """
        if ancestor in state.scope_vars:
            if wait is not None and ancestor not in state.waited_scopes:
                self._emit_scope_wait(ancestor, wait, state)
            return state.scope_vars[ancestor]
        role, name, *former = ancestor
        state.capabilities.add("ELEMENT_TREE")
        var_name = _identifier(name or role, self._taken_names(state))
        if wait is not None and role in _SCOPE_ROLES and name:
            # `window_element` does not wait -- it is `find_window`'s
            # element-returning sibling and raises the same way -- so the
            # wait is a separate call in front of it: see `_emit_scope_wait`.
            self._emit_scope_wait(ancestor, wait, state)
        elif wait is not None:
            # An ordinary container: one call both waits and hands back the
            # element, so it is the whole binding. Not used for a toplevel,
            # where naming a role is what `_ancestor_lookup`'s docstring
            # measures as non-portable.
            #
            # `expect_element`, not `wait_for_element`: the latter answers
            # None on timeout, and `within=None` means *unscoped* rather
            # than "not found" -- so a scope that never appeared would have
            # silently widened the lookup to the whole tree and bound
            # whichever same-named element it met first, which is the exact
            # failure the scope exists to prevent.
            args = self._role_arg(role, state)
            state.lines.append(
                f"{var_name} = gui.expect_element({args}, "
                f"name={_literal(name)}, timeout={wait:g}, "
                f"interval={_WAIT_INTERVAL:g})"
            )
            state.scope_vars[ancestor] = var_name
            state.waited_scopes.add(ancestor)
            return var_name
        state.lines.append(
            f"{var_name} = {self._ancestor_lookup(role, name, state, former)}"
        )
        state.scope_vars[ancestor] = var_name
        return var_name

    def _emit_scope_wait(self, ancestor: _Scope, wait: float, state: _State) -> None:
        """Emit the wait that makes a scope safe to look up, and record it.

        Two spellings, matching the two kinds of ancestor `_ancestor_lookup`
        distinguishes. A window-ish scope is waited for with
        `expect_window`, given the *anchored* pattern so the wait cannot be
        satisfied by a window the binding it precedes will then refuse: a
        plain string matches as a substring, so waiting for "Recorder
        Check" was satisfied instantly by "Recorder Check Two" while the
        anchored binding went on to raise. Anything else is waited for with
        `expect_element`, the raising sibling, for the reason the binding
        form in `_ancestor_var` gives: `wait_for_element` answers None on
        timeout and `within=None` means *unscoped*, not "not found".
        """
        role, name, *former = ancestor
        if role in _SCOPE_ROLES and name:
            state.capabilities.add("WINDOW_LIST")
            state.needs_re = True
            state.lines.append(
                f"gui.expect_window({_exact_title_pattern(name, *former)}, "
                f"timeout={wait:g})"
            )
        else:
            args = self._role_arg(role, state)
            state.lines.append(
                f"gui.expect_element({args}, name={_literal(name)}, "
                f"timeout={wait:g}, interval={_WAIT_INTERVAL:g})"
            )
        state.waited_scopes.add(ancestor)

    def _ancestor_lookup(
        self, role: str, name: str, state: _State, former: Sequence[str] = ()
    ) -> str:
        """How to find a scoping ancestor, by the kind of thing it is.

        A *toplevel* ancestor is found with `window_element`, not with
        `element(role=..., name=...)`, and this is the single most portable
        line in a generated script -- because the role of a toplevel is the
        one role the three accessibility bridges flatly disagree about. at-spi
        calls a Qt main window a `frame`; UIA's Window control type and AX's
        `AXWindow` are both `window`. So a recording made on Linux, where
        every window-scoped lookup takes the nearest window-ish ancestor as
        its `within=`, emitted `gui.element(role="frame", name="...")` -- and
        that line raised `ElementNotFound` on the second statement of the
        script, before a single control had been driven. Measured on Windows,
        where the whole six-interaction script -- fully named and otherwise
        portable -- failed at the anchor; and confirmed on macOS by asking for
        the anchor directly, since a Mac could not get as far as the anchor
        until `macquartz` joined automatic composition.

        `window_element` is pyguitest's own answer to this ("Scopes an element
        search to one window via `within=`"): it matches a *window* by title
        and hands back its Element, so no role is named and there is nothing
        left to disagree about. Asked three ways on the same fixture window,
        the disagreement is exactly mutual and `window_element` is the only
        spelling that answers on both:

                                      Mint/X11          macOS
            element(role="frame")     Element('frame')  ElementNotFound
            element(role="window")    ElementNotFound   Element('window')
            window_element(title)     Element('frame')  Element('window')

        Anything else -- a real disambiguating ancestor, a dialog's own inner
        pane -- keeps the role-and-name form, which is what tells two
        identically named panes apart. That includes an `application`
        ancestor, which `_disambiguating_ancestor` hands back when two
        same-named elements have nothing nearer to tell them apart than the
        applications that own them: `_SCOPE_ROLES` here and not
        `_WINDOW_ROLES`, for the reason `_SCOPE_ROLES`' own docstring gives
        -- an application's accessible name is the program's, not any
        window's title, so `window_element` went hunting for a window titled
        after the program and raised `WindowNotFound` before the script
        drove anything.
        """
        if role in _SCOPE_ROLES and name:
            state.needs_re = True
            # Waits, because the title may be one the step before has only
            # just asked for: a click that renames its window returns before
            # the accessible name has changed, and the recording leaves no
            # pause there to wait in.
            return (
                f"gui.window_element({_exact_title_pattern(name, *former)}, "
                f"timeout={self.options.default_timeout:g})"
            )
        args = self._role_arg(role, state)
        return f"gui.element({args}, name={_literal(name)})"

    def _role_arg(self, role: str, state: _State) -> str:
        """Render the `role=` argument, as a Role constant where one exists."""
        constant = _ROLE_CONSTANTS.get(role)
        if constant is None:
            return f"role={_literal(role)}"
        state.roles.add(constant)
        return f"role=Role.{constant}"

    def _renders_window_relative(self, target: Target) -> bool:
        """Whether `_point` can offset this target against its own window.

        The condition `_point` applies, asked separately so the tally and the
        rendering cannot disagree about what a point came out as -- a summary
        that counted these itself would be a second copy of this rule, and the
        copy is what goes stale.
        """
        if self.options.locators == "absolute":
            return False
        return (
            target.relative is not None
            and target.window is not None
            and target.window.addressable
        )

    def _tally_aim(
        self,
        target: Target | None,
        state: _State,
        *,
        kind: str,
        semantic: bool = False,
        anchor: Target | None = None,
        reason: str | None = None,
    ) -> None:
        """Record how one pointer action was aimed. See `_State.aimed_semantic`.

        `semantic` is the caller's own answer -- only it knows whether the
        named ladder rendered -- and `screen_coordinates` is implied by
        `_renders_window_relative` for everything else, including the drag
        that moved its own window (no window left to offset against, so it
        renders in screen coordinates and counts as one).

        A coordinate-rendered action also leaves a `DegradedAim` behind for
        the run summary, anchored at `anchor` where the caller names the end
        that forced the classification (a drag's) and at the target itself
        otherwise. `reason` is the caller's own why, where it has a better
        one than the default: the resolver's reason off the target where no
        element could be named, and "replays through the pointer" where one
        could -- a named element on a drag, a scroll, a right click or an
        absolute-mode run does not make the rendered call aim at it.
        """
        if semantic:
            state.aimed_semantic += 1
            return
        if target is not None and self._renders_window_relative(target):
            state.aimed_relative += 1
            shape = "window-relative"
        else:
            state.aimed_absolute += 1
            shape = "absolute"
        at = anchor if anchor is not None else target
        if at is None:  # pragma: no cover - every caller passes one of the two
            return
        if reason is None:
            if at.element is not None:
                named = f" {at.element.name!r}" if at.element.name else ""
                reason = (
                    f"recorded on {at.element.role}{named}, which this "
                    f"{kind} replays through the pointer"
                )
            else:
                reason = at.reason or "no element could be named at that point"
        state.degraded.append(
            DegradedAim(shape=shape, kind=kind, x=at.x, y=at.y, reason=reason)
        )

    def _point(self, target: Target, state: _State) -> str:
        """Render a coordinate pair, window-relative where that is possible."""
        if not self._renders_window_relative(target):
            return f"{target.x}, {target.y}"
        relative = target.relative
        if relative is None or target.window is None:  # pragma: no cover - narrowing
            return f"{target.x}, {target.y}"
        name = self._window_var(target.window, state)
        geometry = target.window.geometry
        origin = (geometry[0], geometry[1]) if geometry else None
        self._ensure_geometry(name, state, origin)
        dx, dy = relative
        return f"{name}_x + {dx}, {name}_y + {dy}"

    def _ensure_geometry(
        self, name: str, state: _State, origin: tuple[int, int] | None
    ) -> None:
        """Read a window's origin, again whenever it could have gone stale.

        Re-read when the window *moved during the recording*, not only when a
        different window is addressed. Every offset below is relative to where
        the window was at the moment that event was captured, so one geometry
        read shared across a move puts every later coordinate out by however
        far it travelled. Seen live: a drag inside a window dragged the window,
        and its origin went from (0, 0) to (-160, 0) halfway through.
        """
        if state.geometry_for == name and state.geometry_origin == origin:
            return
        state.capabilities.add("WINDOW_GEOMETRY")
        if self.options.comments and state.geometry_for is None:
            state.lines.append(
                "# coordinates below are relative to this window's origin"
            )
        elif self.options.comments and state.geometry_for == name:
            state.lines.append("# the window moved, so its origin is read again")
        state.lines.append(f"{name}_x, {name}_y, _, _ = gui.geometry({name})")
        state.geometry_for = name
        state.geometry_origin = origin
        # The pointer expression is written in terms of that origin, so it
        # means something different now.
        state.pointer = None

    def _taken_names(self, state: _State) -> set[str]:
        """Every name a new variable may not use, each window's origin included.

        `_ensure_geometry` binds `<window>_x` and `<window>_y`, so a second
        window titled "Report X" beside one titled "Report" took the variable
        the first one's origin is read into, and was replaced by a number.
        """
        windows = set(state.windows.values())
        origins = {f"{name}{end}" for name in windows for end in _ORIGIN_SUFFIXES}
        return windows | origins | set(state.scope_vars.values()) | _RESERVED

    def _window_var(
        self, window: WindowRef, state: _State, timeout: float | None = None
    ) -> str:
        """Bind a window to a variable, waiting for it the first time it is used.

        Identity and readability want different fields, so they get different
        ones. The *key* is `(app_id, title, pid)`, not `(app_id, title)`
        alone: two terminal windows of one app share an app_id but are
        different windows, and app_id alone collapsed the second one's
        clicks onto the first one's binding. Title is safe to add to the key
        precisely because the resolver already pins it to what the window
        was first seen as and reuses that for every later mention (see
        WindowRef's docstring) -- but title alone is not enough either: two
        windows launched independently (two "Open File" dialogs from
        different processes, say) can be first seen with the identical
        title, and `(app_id, title)` collapsed the second one's clicks onto
        the first one's binding exactly the way app_id alone once did for
        the terminal case above. `pid` is a third field that already
        survives serialization on `WindowRef` (unlike a live handle, which
        deliberately does not, see its docstring) and is stable for a
        window's whole life, so adding it catches every case where the
        collision is between different processes. It does not catch two
        windows of the *same* process sharing both an app_id and a
        first-seen title (two "Open File" dialogs from one running
        instance) -- `WindowRef` has nothing left that distinguishes those,
        by design, and they still collapse to one binding. The *name*
        prefers the title on its own, because it is what a reader
        recognizes: once X11 began reporting app ids, a window called
        "Recorder Check" was binding to `zenity`, which is true and
        unhelpful.
        """
        key = (window.app_id, window.title, window.pid)
        if key in state.windows:
            return state.windows[key]
        state.capabilities.add("WINDOW_LIST")
        readable = window.title or window.app_id
        name = _identifier(
            readable or "window",
            # Scope variables too, not just the other windows: the
            # reservation has to run both ways or whichever is bound second
            # silently reassigns the first. See `_ancestor_var`, which has
            # always reserved these window names.
            self._taken_names(state),
            companions=_ORIGIN_SUFFIXES,
        )
        state.windows[key] = name
        wait = timeout if timeout is not None else self.options.default_timeout
        lookup = self._window_lookup(window, wait, state)
        # Two distinct recorded windows can render the *same* lookup: the key
        # above separates them by pid, which is right for the recording and
        # meaningless at replay, and the lookup matches on title or app id
        # alone. So the script binds two variables to one live window and
        # every interaction with the second goes to the first -- silently,
        # and looking for all the world like two windows were handled. A pid
        # cannot discriminate here (the replayed processes are new ones), so
        # the honest thing is to say so.
        # Keyed on the lookup with its timeout stripped: the timeout is not
        # part of *which* window the call finds, and two windows bound with
        # different timeouts went unwarned because the rendered strings
        # differed.
        identity = _TIMEOUT_ARG.sub(")", lookup)
        first = state.window_lookups.setdefault(identity, name)
        if first != name:
            state.warnings.append(
                f"{name} and {first} are different windows in the recording "
                f"but look the same up ({lookup}), so both will find whichever "
                f"one the replaying desktop answers with"
            )
        state.lines.append(f"{name} = {lookup}")
        return name

    def _window_lookup(self, window: WindowRef, wait: float, state: _State) -> str:
        """Render the call that finds `window` again at replay time.

        `wait_for_window` matches a plain-string title literally, as a
        substring -- see `_title_pattern`. `expect_window` raises
        `WindowNotFound` in place of `wait_for_window`'s `None`, and does
        nothing else: it is "a lookup and nothing else" in its own words, and
        deliberately does not raise, focus or settle the window it hands back.
        (This docstring used to claim it settled focus and geometry; it does
        not, and never has -- `focus_window` is the call that waits for a
        window's geometry to stop moving, which is why the emitted script
        pairs the two.)

        A title seen to drift during the recording is not used at all. Titles
        drift constantly, an editor appending its document name being the
        documented case, and matching on one is the most common reason a
        generated script stops finding its window.

        An *ambiguous* app id is treated as no app id, which is the reason
        `WindowRef.app_id_ambiguous` is recorded: it is set from a live
        window list when the window was first seen, and means another window
        open at that moment shared the id. A desktop shell owning its
        desktop, its panels and its popups under one app_id is the measured
        case. Matching on it picks whichever of them the replaying desktop
        answers with, so a drifting title -- fragile, and said to be -- is
        the better of the two, and this preferred the app id over it.
        """
        trustworthy_app_id = bool(window.app_id) and not window.app_id_ambiguous
        if window.title and (window.title_stable or not trustworthy_app_id):
            if not window.title_stable:
                self._comment(
                    "this window's title changed during recording and it has no"
                    " app id, so this match is fragile",
                    state,
                )
            return (
                f"gui.expect_window({_title_pattern(window.title)}, timeout={wait:g})"
            )
        if not trustworthy_app_id:
            # Neither identity: callers guard on `addressable`, so this is
            # only reachable through a hand-edited recording, or through a
            # window whose only id was shared with another window and whose
            # title was empty.
            self._comment(
                "this window had no title and no app id"
                if not window.app_id
                else "this window had no title, and its app id was shared with "
                "another window open at the time",
                state,
            )
            return "gui.active_window()"
        if window.title:
            self._comment(
                f"title drifted while recording (last seen {window.title!r});"
                " matching on the app id instead",
                state,
            )
        app_id = _literal(window.app_id)
        # An app id is protocol-specific, and a recording made through XWayland
        # has only ever seen the X11 half of it. pyguitest matches an app id
        # exactly and takes several for this reason -- "neither is derivable
        # from the other", as `_app_id_match` puts it -- but a recording can
        # only ever know the one it saw, so the other has to be named by hand.
        # Worth a comment rather than nothing: replayed against the same
        # application running natively this raises WindowNotFound on its first
        # line, which is loud but says nothing about why. Confirmed live on
        # GNOME Shell 51.rc, recording gedit through XWayland (`Gedit`) and
        # replaying against the native Wayland copy (`gedit`).
        if "xwayland" in (state.session_type or "").lower():
            self._comment(
                f"recorded through XWayland, so {app_id} is the X11 WM_CLASS. The "
                "same application run as a native Wayland client reports a "
                "different app id, and this line will not find it. To replay on "
                f'both, name both: app_id=({app_id}, "<the Wayland one>")',
                state,
            )
        return f"gui.expect_window(app_id={app_id}, timeout={wait:g})"

    # -- assembly ------------------------------------------------------------

    def _assemble(self, recording: Recording, state: _State) -> str:
        """Wrap the emitted body in imports, a preamble and an entry point."""
        out: list[str] = []
        if self.options.include_header:
            out.extend(
                _header(
                    recording,
                    state,
                    self.options.header,
                    floor=self.options.default_timeout,
                    cap=self.options.max_timeout,
                    factor=self.options.factor,
                )
            )
        out.extend(_imports(state, self.options))
        out.append("")
        suppression = _warning_suppression(self.options)
        if suppression:
            out.extend(suppression)
            out.append("")
        out.extend(_redacted_bindings(state))
        out.append("")
        out.append(f"def {self.options.function_name}() -> None:")
        out.append('    """Replay the recorded interaction."""')
        out.append(f"    with {_connect(state, self.options)} as gui:")
        body = _collapse_taps(_drop_unused_bindings(state.lines))
        if self.options.capability_preamble and state.capabilities:
            body = _require_lines(state.capabilities) + [""] + body
        if self.options.require_version:
            # First in the body, ahead of the capability preamble: the API
            # floor is the older-machine failure, and it should fire before a
            # capability check that may not even exist on that pyguitest.
            opener = [_require_version_line()]
            if not (self.options.capability_preamble and state.capabilities):
                opener.append("")
            body = opener + body
        out.extend(f"        {line}" if line else "" for line in body)
        if not any(line and not line.startswith("#") for line in body):
            # A body of comments alone (every event turned out unaddressable)
            # is not a statement -- Python needs one after `with`, or this
            # does not even parse.
            out.append("        pass")
        out.append("")
        out.append("")
        out.append('if __name__ == "__main__":')
        out.append(f"    {self.options.function_name}()")
        out.extend(_footer(recording, state, self.options))
        return "\n".join(out) + "\n"


_TIMEOUT_ARG = re.compile(r",\s*timeout=[0-9.]+(?:[eE][+-]?[0-9]+)?\)$")
"""The `timeout=` argument, for comparing two lookups by what they find.

Two windows that render the same lookup cannot be told apart at replay --
see `_window_var` -- and the timeout has nothing to do with which window a
call finds, so it is removed before the comparison.

Anchored to the call's own closing parenthesis, because the pattern runs
over fully rendered source: unanchored, a window literally titled
"Report, timeout=10 Draft" had that substring stripped from *inside its own
quoted literal*, which made it identical to a window titled "Report Draft"
and warned about a collision that does not exist. `_window_lookup` renders
`timeout=` last, with `{:g}` -- whose scientific notation the exponent
branch covers -- so the argument is exactly the one match this can make."""

_TAP = re.compile(r'^gui\.tap_key\(("[^"]*"|\'[^\']*\')\)$')
"""A generated line that taps one named key, for the repeat pass."""

_TAP_RUN = 4
"""Taps of one key below which the literal repetition still reads better.

A double or triple tap is clearer written out; twenty is a wall. The
threshold is deliberately above the double-tap most keys get.
"""


def _collapse_taps(body: list[str]) -> list[str]:
    """Fold a long run of one key's taps into the loop it obviously is.

    Clearing a field by holding Backspace is one thing the person did, and a
    real recording rendered it as twenty consecutive identical lines. The
    recording keeps every tap -- this is a rendering decision, so a recording
    made before this existed picks it up on `--regenerate`.
    """
    out: list[str] = []
    index = 0
    while index < len(body):
        match = _TAP.match(body[index])
        if match is None:
            out.append(body[index])
            index += 1
            continue
        run = 1
        while index + run < len(body) and body[index + run] == body[index]:
            run += 1
        if run < _TAP_RUN:
            out.extend(body[index : index + run])
        else:
            out.append(f"for _ in range({run}):")
            out.append(f"    {body[index]}")
        index += run
    return out


def _dragged_its_own_window(event: Drag) -> bool:
    """Whether this drag moved the very window its coordinates are relative to.

    Recognised by the window being the same one at both ends while its origin
    is not: only the window moving under a held button does that.
    """
    start, end = event.start.window, event.end.window
    if start is None or end is None:
        return False
    if start.geometry is None or end.geometry is None:
        return False
    # Both fields together, as in _window_var: app_id alone is shared by
    # every window of one app, so it cannot rule out a drag that starts in
    # one window of an app and ends in a different window of that same app.
    if (start.app_id, start.title) != (end.app_id, end.title):
        return False
    return start.geometry[:2] != end.geometry[:2]


_BINDING = re.compile(
    r"^(\w+) = (?:gui\.wait_for_window|gui\.active_window|gui\.expect_window)\("
)
"""A generated line that binds a window handle, for the unused-name pass."""


def _drop_unused_bindings(body: list[str]) -> list[str]:
    """Strip the variable off a window lookup nothing goes on to use.

    A window is bound the first time it is mentioned, before the generator can
    know whether anything will want the handle -- and a recording whose clicks
    all resolved to named elements never does. The call still has to happen,
    because it is the synchronization; only the name is surplus. Dropping it
    keeps generated files clean under the reader's own linter.
    """
    out = list(body)
    bindings = {
        match.group(1): index
        for index, line in enumerate(body)
        if (match := _BINDING.match(line))
    }
    for name, index in bindings.items():
        used = re.compile(rf"\b{re.escape(name)}\b")
        if not any(used.search(line) for i, line in enumerate(body) if i != index):
            out[index] = body[index].split(" = ", 1)[1]
    return out


def _require_version_line() -> str:
    """The version-floor opener, derived from FLOOR so the two cannot drift.

    FLOOR is the full "<major>.<minor>.<patch>" release, not PROFILE's
    minor line: a script demands the oldest pyguitest that replays every call
    it emits correctly, and that has been a patch release (see FLOOR). Written
    as the shape rather than an example release, which is what left this
    docstring naming 0.18 two minors after the fact. `Session.require_version`
    treats it as a floor, not a pin, so a newer pyguitest replays the script
    without complaint -- see that method's own docstring for the exact
    comparison.
    """
    return f'gui.require_version("{FLOOR}")'


def _require_lines(capabilities: set[str]) -> list[str]:
    """Render the capability preamble, wrapped to the line limit."""
    names = [f"Capability.{c}" for c in sorted(capabilities)]
    single = f"gui.require({', '.join(names)})"
    if len(single) + 8 <= 88:
        return [single]
    lines = ["gui.require("]
    lines.extend(f"    {name}," for name in names)
    lines.append(")")
    return lines


def _imports(state: _State, options: GeneratorOptions) -> list[str]:
    """Render the import block the generated body actually needs."""
    lines: list[str] = []
    stdlib = (
        (["os"] if state.redacted_names else [])
        + (["re"] if state.needs_re else [])
        + (["warnings"] if options.suppress_keymap_warning else [])
    )
    if stdlib:
        lines.extend(f"import {name}" for name in stdlib)
        lines.append("")
    lines.append("import pyguitest")
    names = []
    if state.capabilities:
        names.append("Capability")
    if state.roles:
        names.append("Role")
    if names:
        lines.append(f"from pyguitest import {', '.join(names)}")
    return lines


def _warning_suppression(options: GeneratorOptions) -> list[str]:
    """Render the module-level statements silencing configured warning noise.

    Two independent, independently-off-by-default switches: `KeymapWarning`
    is pyguitest's own, filtered the ordinary way through the `warnings`
    module; the AT-SPI "dbind" chatter is native GLib log output that never
    goes through Python's warnings machinery at all, so silencing it needs
    GLib's own log handler instead -- best-effort, since not every replay
    target has PyGObject installed.
    """
    lines: list[str] = []
    if options.suppress_keymap_warning:
        lines.extend(
            [
                "# --suppress-keymap-warning: uinput's keyboard-layout caveat is",
                "# silenced below; typed text still depends on the layout matching.",
                # The package root, not `pyguitest.backends.input`: the class
                # is exported from 0.20 (below this package's floor), and the
                # backends path is a private module pyguitest reserves the
                # right to move -- a generated script should not depend on it.
                "from pyguitest import KeymapWarning",
                "",
                'warnings.filterwarnings("ignore", category=KeymapWarning)',
            ]
        )
    if options.suppress_atspi_chatter:
        lines.extend(
            [
                "# --suppress-atspi-chatter: GLib's own AT-SPI/dbind log noise is",
                "# silenced below; unrelated to this script's own correctness.",
                "try:",
                "    from gi.repository import GLib",
                "",
                "    GLib.log_set_handler(",
                '        "dbind",',
                "        GLib.LogLevelFlags.LEVEL_WARNING,",
                "        lambda *a, **k: None,",
                "    )",
                "except Exception:",
                "    pass",
            ]
        )
    return lines


def _timeout_rule(factor: float) -> str:
    """The `Timeouts:` line's own description of how a wait's number was built.

    Two true sentences, chosen by whether there is anything left to multiply
    by: at `factor == 1` nothing was, and the number is the wait itself,
    rounded up; away from 1, `_timeout` in `analyzer/sync.py` multiplies before
    it rounds, so the line has to say so rather than describe a rounding the
    numbers were not actually held to.
    """
    if factor == 1.0:
        return "the wait the recording observed, rounded up"
    return f"{factor:g}x the wait the recording observed, rounded up"


def _redacted_bindings(state: _State) -> list[str]:
    """Render environment lookups standing in for redacted input.

    Named for the redaction, not for what was redacted, and deliberately so:
    this returns `SECRET_n = os.environ["SECRET_n"]` lines, never a value. The
    old name (`_secret_bindings`) said the opposite, and a reader was not the
    only one to believe it -- CodeQL treats a call to a bare function whose
    name holds "secret" as a source of secret data, so every path from here to
    a `print` or a `write_text` of the generated script came back as clear-text
    logging or storage of a secret: six alerts, one per sink, for a function
    whose whole purpose is that the secret is absent. "Redact" is the word that
    scanner itself uses for a value rendered non-sensitive, which is what these
    lines are.

    Renaming this alone did not settle it -- the report moved to the
    `state.secrets` read below, since an attribute named for a secret is a
    source too, so the field was renamed with it. The methods that handle the
    plaintext (`_secret`, `_secret_name`) keep their names, which are accurate:
    reading one yields a bound method, and the string it returns is not tainted
    by the name.
    """
    if not state.redacted_names:
        return []
    lines = [
        "# Redacted: these values were not written into this script. Supply",
        "# them through the environment before replaying.",
    ]
    lines.extend(f'{name} = os.environ["{name}"]' for name in state.redacted_names)
    return lines


def _header(
    recording: Recording,
    state: _State,
    custom: str = "",
    *,
    floor: float,
    cap: float,
    factor: float,
) -> list[str]:
    """Render the module docstring describing where the recording came from.

    A caller's own text leads where there is any -- it is what they wanted the
    file to open with -- but the "Generated by" line and the version block
    still follow it. Provenance is not something setting a header should be
    able to drop by accident; `include_header = false` is how you drop it on
    purpose.

    `floor`, `cap` and `factor` are the three numbers the `Timeouts:` line
    cannot work out for itself, and all three are meant to be the analyzer's
    own: the `min_timeout` the waits in this file were rounded up to, the
    `max_timeout` they were cut back to, and the `factor` they were multiplied
    by before that rounding. The floor comes from `Settings.default_timeout`,
    which the CLI hands the analyzer and the generator both; the cap and factor
    are asked of the analyzer's options in `cli._generator_options`, so a
    caller who ran it under a custom `SyncOptions` reads their own numbers
    rather than the defaults. `factor` decides which of two sentences the line
    uses -- see `_timeout_rule` -- since a line claiming a rounding the numbers
    were not actually held to is the exact "looks like a bug" failure this
    release's rounding change existed to remove; `tests/test_generator.py` checks
    both sentences and holds every number to the analyzer's, rather than
    trusting the prose.
    """
    env = recording.environment
    # Escaped, not rejected: this text is spliced straight into the module's
    # own triple-quoted docstring, and an embedded `"""` (a licence block, a
    # ticket reference, anything pasted from elsewhere) would otherwise close
    # it early -- turning the rest of the intended header into bare
    # top-level string statements and leaving a later closing `"""` to
    # reopen an unterminated string that swallows the remainder of the
    # module. `\"""` inside a triple-quoted string is valid Python and reads
    # as a literal `"""` in the rendered docstring.
    supplied = [_docstring_text(line) for line in custom.strip().splitlines()]
    if supplied:
        lines = [f'"""{supplied[0]}', *supplied[1:], ""]
        lines.append("Generated by pyguitest-recorder. Edit freely.")
    else:
        lines = ['"""Generated by pyguitest-recorder. Edit freely.']
    lines.append("")
    # Both versions, not just pyguitest's: the profile says which API the
    # calls were checked against, and this says which recorder wrote them --
    # which is the question asked first when a generated script turns out to
    # have a bug in its own shape rather than in the application.
    #
    # "Wrote them" is the *running* version, which is what that question is
    # about. It used to be `env.recorder_version`, stamped at capture, so a
    # `--regenerate` -- the workflow recipes.md calls habitual -- produced a
    # file claiming to have been written by whichever recorder had recorded
    # the session, possibly years and several output changes earlier. The
    # capture-time version is a real fact too, and keeps its own line below
    # whenever it differs, beside the other things that describe the
    # recording rather than this file (`Recorded at/on`, `Capture`,
    # `pyguitest`).
    #
    # Imported here rather than at module scope: the package's `__init__`
    # imports this module (for `ValidationError`) before it binds
    # `__version__`, so a top-level import of it would be circular.
    from .. import __version__  # noqa: PLC0415

    parenthetical = ", ".join(p for p in (plain_name(env.compositor), env.desktop) if p)
    detail = [
        f"Recorder:    pyguitest-recorder {__version__}",
    ]
    if env.recorder_version and env.recorder_version != __version__:
        detail.append(
            f"Recorded by: pyguitest-recorder {env.recorder_version} "
            "(regenerated by the version above)"
        )
    detail += [
        f"Recorded at: {env.recorded_at or 'unknown'}",
        f"Profile:     {PROFILE}",
        f"Recorded on: {plain_name(env.session_type) or 'unknown'} "
        f"{('(' + parenthetical + ')') if parenthetical else ''}".rstrip(),
        f"Capture:     {env.capture_backend or 'unknown'}",
        f"pyguitest:   {env.pyguitest_version or 'unknown'}",
        # At the default factor (1) a wait's two numbers do not disagree: the
        # comment above it reports the pause the recording actually took ("the
        # recording waited 12.4s here") and the call beside it allows at least
        # that long, rounded up to the next whole second. Nothing else in the
        # file says what the unit is, and read together without it the pair
        # reads as a bug -- the README's own example was read exactly that way.
        # The floor is the one number a short pause does not explain and the
        # cap is the one a very long pause does not, which is what this line is
        # for. `tests/test_generator.py` holds every number here to the
        # analyzer's, rather than trusting the prose.
        f"Timeouts:    seconds; {_timeout_rule(factor)} "
        f"(floor {floor:g}s, cap {cap:g}s)",
    ]
    # The recording's own fields, escaped for the reason `_docstring_text`
    # gives: they come from a file a person can edit, and they land inside the
    # docstring just as the custom header does.
    lines.extend(_docstring_text(d) for d in detail if d)
    if env.xwayland:
        lines.append("")
        lines.append("Recorded through XWayland: native Wayland clients were invisible")
        lines.append("to the capture backend and are absent from this script.")
    if (env.capture_backend or "").startswith("wayland"):
        # Capture and replay are not the same path on Wayland, and this is the
        # only place a reader finds that out before it bites. See `_connect`
        # for why the transport is named here rather than put in the call.
        lines.append("")
        lines.append("Recorded below the compositor through evdev. Replay does not")
        lines.append("go back that way -- it sends input through pyguitest's own")
        lines.append("backend, and some Wayland sessions drop uinput's pointer")
        lines.append("events before the compositor sees them. If clicks here do")
        lines.append("not land, replay over libei instead:")
        lines.append('    connect(backend=["eiinput", "atspi", "windows"])')
    # Only a pointer to the notes, not the notes themselves. They answer the
    # question a reader asks *second* -- why a script is all coordinates when
    # the whole point of the tool is that it should not be -- and one recording
    # of a text editor produced enough of them to bury the code under forty
    # lines of preamble before the first import.
    count = len(_notes(recording, state))
    if count:
        lines.append("")
        lines.append(
            f"{count} note{'s' if count > 1 else ''} about how this was recorded "
            f"{'are' if count > 1 else 'is'} at the end of this file."
        )
    lines.append('"""')
    return lines


def _docstring_text(text: str) -> str:
    r"""`text` made safe to sit, literally, inside the header's docstring.

    Two escapes, in this order. Backslashes first, doubled, because the
    docstring is an ordinary string literal: a header naming a Windows path,
    `C:\Users\...`, put a `\U` into the source, which Python reads as the
    start of a unicode escape and refuses, so the generated script did not even
    parse. Then every double quote, each escaped: a recording's environment
    fields reach this too, from a file `--regenerate` invites people to edit,
    and three quotes in one closed the docstring early and made the rest of the
    field code. Escaping a run of exactly *three* was not enough: a field
    holding four quotes escaped its first and left the other three bare, which
    closes the docstring just the same, and five after an open short string
    reopened one, so the line of code between the two runs landed in the
    generated module as code. Escaping the quotes after the backslashes means
    the one backslash added in front of each is not itself doubled.
    """
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _screen_geometry(recording: Recording) -> str:
    """The recorded screen geometry, for a note about screen coordinates.

    Rendered from what the session reported rather than from the events, and
    omitted entirely where it reported nothing -- a recording made before
    `screens` existed, or on a backend that could not ask. Scale is named
    only when it is not 1, because that is the case a replay machine can
    differ on without anybody thinking to check.
    """
    screens = recording.environment.screens
    if not screens:
        return ""
    parts = []
    for _index, width, height, scale in screens:
        size = f"{width}x{height}"
        parts.append(f"{size}@{scale:g}x" if scale != 1 else size)
    return ", ".join(parts)


def _targeting_summary(recording: Recording, state: _State) -> str:
    """How much of this script aims at elements rather than at points.

    The fact none of the per-event comments carry. Each of those explains why
    *one* click fell back to a coordinate; this is the proportion over the
    finished file, which is what decides whether the script survives the
    application being laid out differently -- a named element is found
    wherever it moved to, a window-relative point survives the window moving
    and nothing else, and a screen coordinate survives neither.

    Empty for a script with no pointer action in it at all (a recording of
    typing and checks), which has no proportion to report.
    """
    semantic = state.aimed_semantic
    relative = state.aimed_relative
    absolute = state.aimed_absolute
    total = semantic + relative + absolute
    if not total:
        return ""

    def _share(count: int) -> str:
        return f"{count} ({round(100 * count / total)}%)"

    # Past tense throughout, and the later clauses elide the verb: "1 named"
    # and "2 named" both read, where a present-tense "name" has to agree with
    # a count nobody knows in advance. The denominator carries its own
    # definition in a parenthetical rather than in its noun, which is what
    # kept "of 1 click, drag and scroll" from happening -- and a motion run is
    # deliberately not in it.
    summary = (
        f"targeting: of {total} pointer action{'s' if total != 1 else ''} "
        f"(clicks, drags and scrolls), {_share(semantic)} named an element, "
        f"{_share(relative)} a window-relative point and {_share(absolute)} a "
        f"screen coordinate"
    )
    # Only the kinds actually present are explained. A file with no screen
    # coordinate in it does not need to be told what one would not survive,
    # and a reader who has to sort the relevant half out of the irrelevant
    # one stops reading these.
    costs = []
    if relative:
        costs.append(
            "a window-relative point survives the window moving but not a "
            "relayout, a resize, a different scale or a control that moved "
            "within its window"
        )
    if absolute:
        geometry = _screen_geometry(recording)
        measured = f" (recorded at {geometry})" if geometry else ""
        # "none of those" needs the clause above to point at. Standing alone
        # it pointed at nothing, so the list is spelled out in that case --
        # with a colon rather than a dash, which the sentence already spends
        # on the clause separator.
        survives = (
            "none of those and not a different display geometry either"
            if relative
            else (
                "none of that: not the window moving, a relayout, a resize, "
                "a different scale, nor a different display geometry"
            )
        )
        costs.append(f"a screen coordinate survives {survives}{measured}")
    if not costs:
        return f"{summary} -- every one of them survives the window moving"
    return f"{summary} -- {'; '.join(costs)}"


def _notes(recording: Recording, state: _State) -> list[str]:
    """Everything the recording has to say about how it went.

    The targeting summary goes last on purpose. It is the one line here that
    is about the file as a whole rather than about a moment in the recording,
    which reads as a conclusion -- and `_NO_CHECKS` says a reader should meet
    "this script verifies nothing" *before* commentary about which locator
    things fell back to, which putting the summary ahead of the warnings
    would have reversed.
    """
    summary = _targeting_summary(recording, state)
    return [
        *recording.environment.notes,
        *_warnings_only(state),
        *([summary] if summary else []),
    ]


def _warnings_only(state: _State) -> list[str]:
    """Just the warnings, for a script rendered without its header."""
    return [f"WARNING: {w}" for w in state.warnings]


def _connect(state: _State, options: GeneratorOptions) -> str:
    """The `pyguitest.connect(...)` call a script for this recording needs.

    `pyguitest.connect()` on its own is right everywhere but one place. On a Mac
    the input backend is registered `opt_in`, because constructing `macquartz`
    asks for the PostEvent grant, and pyguitest's ADR 003/004 make that the
    caller's decision rather than something a plain `connect()` does on their
    behalf. A generated script *is* that caller -- it recorded input and exists
    to replay it -- and a bare `connect()` there composes the Accessibility read
    backend alone, so the script's own `require(KEY_EVENT, ...)` preamble raised
    `CapabilityUnsupported: KEY_EVENT is unsupported on
    macos+capture:screencapture. Run `pyguitest doctor` to see what this
    desktop is missing.` on the very machine it was recorded on. Measured on a
    granted macOS 26.7 VM: a live round trip could not be replayed until the
    input backend was named.

    Named in precedence order -- input first, then the element and window
    backend, since the first member that has a capability is the one that serves
    it. Both are real on the machine this was recorded on, and a Mac that has
    since lost either gets the named-backend refusal pyguitest documents rather
    than a silent downgrade to coordinates.

    A Wayland recording has the same asymmetry and deliberately does *not* get
    the same treatment. It was captured from evdev below the compositor, a path
    replay cannot use, and the transport that reliably reaches a compositor is
    `eiinput` -- also opt-in, so a bare `connect()` composes `uinput` instead,
    whose pointer events some sessions drop before the compositor. The
    difference is what the consent costs: macOS's PostEvent grant is already
    held on the machine that did the recording and persists, while the libei
    portal raises an interactive dialog, so naming `eiinput` here would make
    every generated script stop for a prompt -- including the unattended runs
    these scripts are written for. The header says what to connect with
    instead, and `_header` is where that is written.

    `event_delay` is the other argument this can carry, and the reason it is
    carried is in `_INPUT_EVENT_DELAY`: the session default of `0.0` has two
    measured ways of losing an event that was sent, and a generated script is
    exactly the "script driving real input against a real application" whose
    `connect()` pyguitest's own docstring says should usually set this. Emitted
    after any backend list, so the two read in the order they are decided.

    Except under `motion = "verbatim"`, whose waits *are* the pacing: that
    mode replays the recorded interval after every event, and `event_delay`
    is charged on top of each wait -- two moves recorded 0.020 s apart would
    replay 0.170 s apart, in the one mode that exists to preserve recorded
    timing. The default steps aside there; an explicit `event_delay` is a
    deliberate override and is written regardless.
    """
    args = []
    if is_macos(state.session_type):
        args.append('backend=["macquartz", "macos"]')
    delay = options.event_delay
    if (
        delay is None
        and options.motion != "verbatim"
        and state.capabilities & _PACED_CAPABILITIES
    ):
        delay = _INPUT_EVENT_DELAY
    if delay is not None:
        args.append(f"event_delay={delay:g}")
    return f"pyguitest.connect({', '.join(args)})"


def _footer(
    recording: Recording, state: _State, options: GeneratorOptions
) -> list[str]:
    """Render the notes as a trailing comment block, or nothing.

    A *warning* survives `include_header=False`; the rest of the notes do
    not. The whole block used to go with the header, which took the
    warnings with it -- and a warning is not commentary about where the
    recording came from, it is the script saying what it could not do:
    typed text that went somewhere unidentifiable, a collision ancestry
    could not resolve, a requested click route the installed pyguitest
    cannot write. A script that looks like it verifies something it does
    not is the exact failure those exist to prevent, so `--no-header`
    cannot be the thing that hides them.
    """
    notes = (
        _notes(recording, state) if options.include_header else _warnings_only(state)
    )
    if not notes:
        return []
    lines = ["", "", "# Notes from the recording, in the order they arose:"]
    for note in notes:
        wrapped = textwrap.wrap(note, width=72)
        lines.append(f"#   - {wrapped[0]}")
        lines.extend(f"#     {rest}" for rest in wrapped[1:])
    return lines


def _title_pattern(title: str) -> str:
    r"""Render a window title as the literal `wait_for_window` wants.

    pyguitest's own `wait_for_window`/`find_window`/`window_element` match a
    plain string literally (as a substring), escaping it internally -- only
    a compiled `re.Pattern` is treated as regex. Before that fix, a plain
    string was always compiled as regex, so this function used to escape the
    title itself: "Document (1)" was otherwise a pattern matching "Document
    1", and a title with an unbalanced bracket did not compile at all.
    Escaping here too, now, would double-escape -- `re.escape` on a string
    that already contains literal backslashes from a first escaping pass
    turns `\\(` into `\\\\(`, which then matches nothing real. So this emits
    the raw title unchanged and lets pyguitest do the one escape.
    """
    return _literal(title)


def _exact_title_pattern(title: str, *former: str) -> str:
    r"""Render a title as a pattern matching that title and nothing longer.

    Or any of `former`, for a window recorded as it was being renamed.

    `window_element` matches a plain string **as a substring**, which is
    right for finding a window and wrong for scoping a lookup to one. Caught
    by the live capture check: a fixture with dialogs "Recorder Check" and
    "Recorder Check Two" open at once rendered
    `gui.window_element("Recorder Check")`, which bound the *second* dialog,
    and the field being scoped to the first was not inside it --
    `ElementNotFound` on a lookup that worked unscoped.

    An anchored compiled pattern is the one spelling that cannot do that:
    pyguitest matches a `re.Pattern` with `.search()`, so `^...$` pins the
    whole title. `re.escape` is applied here because a pattern is *not*
    escaped internally the way a plain string is.

    No `r` prefix on the emitted literal. `_literal` escapes for a normal
    string, so pairing the two doubles every backslash `re.escape` added --
    `re.compile(r'^Save\\ As$')` matches a backslash before the space and so
    matches nothing real. Caught by the tests that name a two-word title.
    """
    if former:
        either = "|".join(re.escape(each) for each in (*former, title))
        return f"re.compile({_literal(f'^(?:{either})$')})"
    return f"re.compile({_literal('^' + re.escape(title) + '$')})"


def _unaddressable_reason(window: WindowRef) -> str:
    """Explain, for a generated comment, why `window.addressable` is False.

    Two different situations look identical from `addressable` alone: a
    window with neither field at all, and one whose only field, app_id, is
    shared with another window open at the same time (seen live on KDE: a
    desktop shell's own desktop, panels, and popups can all report the same
    app_id) and so cannot be trusted to mean this one specifically.
    """
    if window.app_id:
        return (
            f"no title, and its app id {window.app_id!r} was shared by another "
            "open window at the time"
        )
    return "no title and no app id"


def _hotkey_string(keys: tuple[str, ...]) -> str:
    """Render a modifier combination in send_keys' `^%+#` grammar."""
    prefixes = {
        "ctrl": "^",
        "control": "^",
        "alt": "%",
        "shift": "+",
        "meta": "#",
        "super": "#",
        "altgr": "&",
    }
    mods = [prefixes[k.lower()] for k in keys[:-1] if k.lower() in prefixes]
    body = _sendkeys_atom(keys[-1])
    for mod in reversed(mods):
        body = f"{mod}({body})"
    return body


def _sendkeys_atom(key: str) -> str:
    """Render one key as send_keys reads it.

    The full keysym name goes inside the braces, not the three-letter
    abbreviation: send_keys looks a braced name up in the backend's aliases
    and *otherwise passes it to press_key as written*, so `{Return}` resolves
    while `{RET}` -- which is not the alias, `ENT` is -- resolves as neither.
    Truncating was wrong for Return, Down, Next and Prior alike.

    `Pause` is the one exception: `{PAUSE n}` is the grammar's own wait, so
    the key is spelled by its alias, `{PAU}`.

    A one-character key that happens to be grammar (`+`, `(`, `^`) is braced
    for the same reason `quote_for_type` braces it.
    """
    if len(key) == 1 and key not in _SENDKEYS_SPECIAL:
        return key
    if key.upper() == "PAUSE":
        return "{PAU}"
    return "{" + key + "}"


def _ruff_argv() -> list[str] | None:
    """How to invoke `ruff format` here, or None when ruff is unavailable.

    Prefer the `ruff` console script on PATH; fall back to running the module
    with the current interpreter. An environment can have ruff importable
    without its entry-point script on PATH -- a bare virtualenv, or a distro
    that ships ruff as a module only -- and there formatting should still run
    rather than silently emitting unformatted source. `find_spec` keeps us
    from spawning a doomed subprocess on a machine that simply has no ruff.
    """
    ruff = shutil.which("ruff")
    if ruff is not None:
        return [ruff]
    try:
        if importlib.util.find_spec("ruff") is not None:
            return [sys.executable, "-m", "ruff"]
    except (ImportError, ValueError):
        pass
    return None


def _format(source: str) -> str:
    """Normalize layout with `ruff format`, or return the input unchanged.

    Layout is not this module's job. Emitting roughly-right lines and handing
    them to a real formatter is both shorter and more reliable than getting
    line wrapping right by hand -- and it is the same formatter the project
    lints with, so generated files match hand-written ones.
    """
    ruff = _ruff_argv()
    if ruff is None:
        return source
    try:
        done = subprocess.run(
            [*ruff, "format", "--stdin-filename", "generated.py", "-"],
            input=source,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return source
    return done.stdout if done.returncode == 0 and done.stdout else source


def _session_methods() -> frozenset[str]:
    """The method names the installed pyguitest Session actually offers."""
    return _public_names("Session")


def _public_names(attribute: str) -> frozenset[str]:
    """The public attribute names of one pyguitest export, or nothing."""
    try:
        import pyguitest
    except ImportError:  # pragma: no cover - pyguitest is a hard dependency
        return frozenset()
    holder = getattr(pyguitest, attribute, None)
    if holder is None:  # pragma: no cover - every name here is exported
        return frozenset()
    return frozenset(n for n in dir(holder) if not n.startswith("_"))


def generate(recording: Recording, options: GeneratorOptions | None = None) -> str:
    """Render `recording` as pyguitest source."""
    return PythonGenerator(options).render(recording)


def generate_with_targeting(
    recording: Recording, options: GeneratorOptions | None = None
) -> tuple[str, TargetingReport]:
    """Render `recording`, and say how its pointer actions were aimed.

    The report carries the generator's own rendering decisions, which is the
    one honest source for a summary of them -- see `TargetingReport`.
    """
    generator = PythonGenerator(options)
    source = generator.render(recording)
    return source, generator.targeting


def validate(source: str) -> list[str]:
    """Check generated source compiles and only calls the API pyguitest has.

    Returns the list of problems; empty means nothing here would fail before a
    replay machine even started. This is the check that catches a script
    naming a function that does not exist -- the failure the design document's
    own example made -- and the one that catches a call to a method that does
    exist but would refuse the arguments written beside it, which is the same
    failure one release later and a quieter one. It reports rather than
    withholds: `cli._emit` writes the script either way and prints each
    problem as `INVALID: ...` with a non-zero exit, so a caller wanting the
    file kept back until it is clean has to act on the return value itself.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"syntax error at line {exc.lineno}: {exc.msg}"]
    return _unknown_api(tree) + _unknown_keywords(tree) + _unbound_names(tree)


def _unknown_api(tree: ast.AST) -> list[str]:
    """Report calls and constants the installed pyguitest does not have."""
    problems: list[str] = []
    holders = {
        "gui": ("pyguitest.Session has no method", _session_methods()),
        "Capability": ("pyguitest has no Capability", _public_names("Capability")),
        "Role": ("pyguitest has no Role", _public_names("Role")),
    }
    element_names = _public_names("Element")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        value = node.value
        if isinstance(value, ast.Name) and value.id in holders:
            message, known = holders[value.id]
            if known and node.attr not in known:
                problems.append(f"{message} {node.attr!r}")
        elif (
            element_names and _is_element_call(value) and node.attr not in element_names
        ):
            # `gui.element(...).double_click()` is an attribute read on a
            # *result*, not on a `gui` name, so the check above cannot see it --
            # and it is the one API surface a generated script calls that way.
            # Unchecked, a method the installed pyguitest does not have reached
            # the file and failed at replay with an AttributeError naming it.
            problems.append(f"pyguitest.Element has no method {node.attr!r}")
    return problems


def _unknown_keywords(tree: ast.AST) -> list[str]:
    """Report keyword arguments the installed pyguitest would refuse.

    A name that is gone is the loud half of an API moving; a *parameter* a
    method no longer takes is the quiet one, because the call still resolves and
    the file still compiles. `interval=` on a wait that dropped it, or a
    `within=` spelled for a factory that never had one, reaches the reader as a
    script that raises TypeError on the line it happens to reach -- and only if
    it reaches it. Checked on both `gui.<method>(...)` and
    `gui.<factory>(...).<method>(...)`, the same two shapes `_unknown_api`
    already knows how to find.

    Asked of the installed `Session`'s and `Element`'s own signatures, so there
    is no list here to keep up to date as pyguitest grows, and checked
    name-wise rather than value-wise: whether the number handed over is a sane
    cadence is not this function's business (see `_WAIT_INTERVAL`).
    """
    session_accepted = _session_keywords()
    element_accepted = _element_keywords()
    if not session_accepted and not element_accepted:
        return []
    problems: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue
        if isinstance(func.value, ast.Name) and func.value.id == "gui":
            holder, accepted = "Session", session_accepted
        elif element_accepted and _is_element_call(func.value):
            holder, accepted = "Element", element_accepted
        else:
            continue
        # None means the method takes `**kwargs`, so anything written beside it
        # is accepted, or that it is not a method at all -- which is a problem
        # `_unknown_api` is already reporting.
        allowed = accepted.get(func.attr)
        if allowed is None:
            continue
        problems.extend(
            f"pyguitest.{holder}.{func.attr}() takes no keyword argument {kw.arg!r}"
            for kw in node.keywords
            if kw.arg is not None and kw.arg not in allowed
        )
    return problems


def _session_keywords() -> dict[str, frozenset[str] | None]:
    """The keyword names each installed `Session` method accepts, by name."""
    return _keyword_signatures("Session")


def _element_keywords() -> dict[str, frozenset[str] | None]:
    """The keyword names each installed `Element` method accepts, by name."""
    return _keyword_signatures("Element")


def _keyword_signatures(attribute: str) -> dict[str, frozenset[str] | None]:
    """The keyword names each installed pyguitest export's methods accept."""
    try:
        import pyguitest
    except ImportError:  # pragma: no cover - pyguitest is a hard dependency
        return {}
    holder = getattr(pyguitest, attribute, None)
    if holder is None:  # pragma: no cover - both names are documented exports
        return {}
    excluded_kinds = frozenset(
        (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.POSITIONAL_ONLY)
    )
    accepted: dict[str, frozenset[str] | None] = {}
    for name in _public_names(attribute):
        member = getattr(holder, name, None)
        if not callable(member):
            continue
        try:
            parameters = inspect.signature(member).parameters
        except (TypeError, ValueError):  # pragma: no cover - C-level callables
            accepted[name] = None
            continue
        if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
            accepted[name] = None
            continue
        # *args and positional-only parameters are dropped rather than kept:
        # neither can ever be passed by keyword, so keeping the name would let
        # `require(capabilities=1)` -- `require(*capabilities)` refuses that
        # keyword outright, which is exactly the shape worth reporting -- read
        # as "the name matches" and pass unchallenged.
        accepted[name] = frozenset(
            p.name
            for p in parameters.values()
            if p.name != "self" and p.kind not in excluded_kinds
        )
    return accepted


def _is_element_call(node: ast.AST) -> bool:
    """Whether `node` is a `gui.<factory>(...)` call that hands back an Element."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr in _ELEMENT_FACTORIES
        and isinstance(func.value, ast.Name)
        and func.value.id == "gui"
    )


def _unbound_names(tree: ast.AST) -> list[str]:
    """Report names the generated module reads without ever binding.

    Deliberately scope-blind: every binding anywhere in the file counts
    everywhere. That can miss a name bound only in some other function, and
    never invents a problem that is not one -- the right trade for a check
    whose whole job is to stop a generated script failing at run time.

    This is the check that would have caught the pid `wait_for_idle` used to
    read off an `app` variable nothing defined. Compiling the source does not
    catch it; only running the script did.
    """
    bound = {n for n in dir(builtins) if not n.startswith("_")} | _MODULE_DUNDERS
    used: dict[str, int] = {}
    for node in ast.walk(tree):
        bound.update(_bindings(node))
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            used.setdefault(node.id, node.lineno)
    return [
        f"line {line}: {name!r} is used but never assigned"
        for name, line in sorted(used.items(), key=lambda item: item[1])
        if name not in bound
    ]


def _bindings(node: ast.AST) -> set[str]:
    """Every name `node` binds on its own account."""
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
        return {node.id}
    if isinstance(node, ast.arg):
        return {node.arg}
    if isinstance(node, ast.alias):
        # `import a.b.c` binds only `a` in the enclosing scope (`a.b.c` is
        # reached through it, never as its own name) -- split(".")[0] is
        # that rule, not an arbitrary truncation. An `as` alias has no dots
        # to strip, so it passes through unchanged either way.
        return {(node.asname or node.name).split(".")[0]}
    if isinstance(node, ast.ExceptHandler) and node.name:
        return {node.name}
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return {node.name}
    if isinstance(node, ast.Global | ast.Nonlocal):
        return set(node.names)
    return set()
