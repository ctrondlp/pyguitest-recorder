"""Tie capture, context resolution and normalization into one recording.

The orchestration is deliberately thin: the capture backend produces raw
events, the resolver answers what each one pointed at, and the normalizer
decides what they mean. This module owns only the lifecycle and the
environment block.

One hazard is handled here rather than left to the caller. Opening a pyguitest
session composes live backends, and on a Wayland desktop that negotiation can
raise a consent dialog at the user -- in the middle of the recording they just
started, which is both startling and a corrupted recording. So the session is
opened before capture begins, never during, and `window_context = False`
turns it off entirely.
"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from .analyzer import Normalizer, NormalizerOptions
from .backends.base import CaptureBackend, CaptureUnavailable
from .config import Settings
from .model import Assertion, Environment, Event, Recording, excluded
from .stopkey import StopKey
from .windows import AtspiEffectLog, ContextResolver, DesktopResolver, NullResolver

__all__ = [
    "ContextReport",
    "Recorder",
    "choose_backend",
    "describe_environment",
    "probe_context",
    "scoped_environment",
    "selected_backend_name",
]


_LAG_WARN_SECONDS = 1.0
"""How far behind live input the recorder may fall before it says so.

Consuming an event is not free -- a window lookup, and for a hover or a click
the element hit-test behind it as well -- so a busy recording consumes slower
than the hand making it. Two things make that worth saying rather than hiding.
The stop key is read off the same stream, so until the backlog has been worked
through a stop press cannot be answered at all, which looks exactly like a stop
key that does not work. And the queue lives only in memory: whatever is still
in it when the run ends is gone.
"""

_LAG_REPORT_INTERVAL = 5.0
"""Seconds between "still behind" reports.

Once per event would be a wall of them on a recording that is behind by
minutes, which is precisely the recording that produces them.
"""


def _injected_note(keysyms: list[str], withheld: int = 0) -> str:
    """Say which keystrokes came from another process, and how many.

    Named rather than counted alone: a reader who sees `F15` here recognises
    their own keep-awake script instantly, where "3 injected keystrokes" would
    send them looking through the script for something they did.

    Only names that cannot *be* the injected text are said, though. The same
    injected flag marks a password manager's auto-type, whose keysyms are the
    secret one character at a time -- `U+XXXX` under `KEYEVENTF_UNICODE`, bare
    letters under virtual-key auto-type -- and this note travels with the
    script, so naming "the first five distinct keysyms" printed the first five
    distinct characters of a password into the very artifact the
    sensitive-field redaction had just scrubbed the text run from. The keys
    that did produce text never reach here by name at all -- see
    `Recorder._note_injected`.

    **Nor by number.** `withheld` is how many there were, and for an
    auto-typed password that integer *is* the secret's length: it narrows a
    guess, it is one of the few facts a redacted field exists to withhold, and
    this note travels with the script to wherever the script goes. So the only
    count this says out loud is of the presses it can also name -- the
    keep-awake reading, where "twice a minute" is the useful part -- and the
    withheld presses are reported as having happened and in no other way. Where
    every press was withheld the note carries no digit at all, which is checked
    rather than merely intended -- see
    `test_no_number_at_all_appears_where_every_press_was_withheld`. A *total* is
    just as disclosing as the withheld count, since a reader can subtract the
    named one, so no total is printed either.

    What is left is the same line the excluded-windows note draws when it names
    the patterns and never the titles that matched them: the reader learns that
    something else was typing, which is the whole of what the note is for, and
    nothing about what it typed.

    The test below is a *weaker* backstop than that rule, not the same rule
    applied twice, and the difference is worth stating because it is where the
    residual exposure lives. It withholds a single character and a `U+XXXX`
    form; it does **not** withhold a multi-character keysym that is a
    character, which is exactly what X11 calls punctuation -- `comma`,
    `period`, `minus`, `space`, `semicolon`, `apostrophe`, `grave`, `equal`.
    Given a press marked injected with no `text` filled in, those would be
    named, which for an auto-typed password means naming which punctuation it
    contains.

    Nothing reaches that today: `injected` is set by the win32 backend alone
    (see `RawEvent.injected`), and that backend fills `text` for every key that
    produces one -- `ToUnicodeEx` for a real virtual key, and `VK_PACKET`'s own
    `scanCode` for `KEYEVENTF_UNICODE`, which the `U+XXXX` clause catches in
    any case. So this is a latent gap, owned by whoever next sets `injected` on
    a backend: a capture source that marks injection without filling `text`
    needs this test strengthened before it ships, not merely this note read.
    """
    named: list[str] = []
    presses = 0
    unnamed = withheld
    for keysym in keysyms:
        if len(keysym) > 1 and not keysym.startswith("U+"):
            presses += 1
            if keysym not in named:
                named.append(keysym)
        else:
            unnamed += 1
    shown = ", ".join(named[:5]) + (", ..." if len(named) > 5 else "")
    # The reason the withheld half carries no figure, said once and shared by
    # both branches that have one.
    because = (
        "an injected keysym can be a character of injected text, and how many "
        "there were is how long that text was"
    )
    tail = (
        "whatever the script kept of them it marks rather than drops, but "
        "nothing pressed them -- a keep-awake or macro tool is the usual "
        "source, and stopping it while recording is the fix"
    )
    if not presses:
        # Not one digit in this branch, which is the point of it: an
        # auto-typed password is entirely withheld, so any number here would
        # be its length. "further" is deliberately absent too -- nothing was
        # enumerated, and the phrasing must not read as an elided list.
        return (
            "Keystrokes in this recording were injected by another process "
            f"rather than typed, their names and number withheld -- {because}; "
            f"{tail}"
        )
    if not unnamed:
        return (
            f"{presses} keystroke(s) in this recording were injected by "
            f"another process rather than typed ({shown}); {tail}"
        )
    # Both kinds at once -- a keep-awake tool and a password manager can run
    # in one session. The count is of the *named* presses only, never a total,
    # because a total minus a named count is the withheld count.
    return (
        f"{presses} named keystroke(s) in this recording were injected by "
        f"another process rather than typed ({shown}), along with further "
        f"keystrokes, their names and number withheld -- {because}; {tail}"
    )


def _hook_lost_note(gap: float) -> str:
    """What to say when the Windows input hook stopped being called.

    `win32`'s heartbeat is the only thing that can see this (see
    `backends/win32.py`'s `_unseen_input_seconds`): Windows removes a low-level
    hook whose callback misses `LowLevelHooksTimeout` without saying so, and a
    recording made across that moment looks complete -- it has a hole in it, and
    the script generated from it replays a sequence nobody performed. Naming the
    mechanism, the size of the gap and what to do about it is the whole value
    here, so the note is long on purpose.

    "may be missing" rather than "is missing", because the same reading comes
    from input on a desktop these hooks cannot see -- a UAC prompt, the lock
    screen, an RDP session that dropped -- and nothing here can tell the two
    apart.
    """
    return (
        f"about {gap:.1f}s of input may be missing from this recording: the "
        "keyboard and mouse hooks stopped being called while input kept "
        "arriving, which on Windows means the hook was removed -- a low-level "
        "hook whose callback misses LowLevelHooksTimeout (300ms by default) is "
        "unhooked without an error, and nothing was left to record the input in "
        "the gap. Input on a desktop the hooks cannot see -- a UAC prompt, the "
        "lock screen -- reads the same way, so re-record before assuming the "
        "worst; if it recurs, something is stalling this process rather than "
        "the typing being fast (a busy CPU, a paging storm, another low-level "
        "hook ahead of this one on the chain)"
    )


def _lag_note(lag: float, stopped_at: float | None) -> str:
    """What to say about a recording that fell behind the input it consumed.

    Two endings, and they are not the same story. A run that ended at the stop
    key's own press has everything before that press in it, because the backend
    ends the stream where the chord completed -- so what is missing is what was
    done *after* the press, while the recorder was still catching up to it,
    which is exactly the input a late stop tempts someone into making. A run
    that ended any other way has no such boundary: whatever was still queued
    when it ended is only as complete as `CaptureBackend.drain` could collect,
    and saying so is the whole point of the note.
    """
    if stopped_at is not None:
        return (
            f"the recorder fell {lag:.1f}s behind live input, so the stop key "
            "took about that long to answer: this recording ends at the press "
            "itself, and anything done while waiting for the recorder to catch "
            "up to it is not in this recording"
        )
    return (
        f"the recorder fell {lag:.1f}s behind live input before the run ended, "
        "so the end of this recording may be missing: an event costs a window "
        "lookup to consume, more when it names an element, and only what "
        "capture had already delivered could be collected"
    )


@dataclass
class ContextReport:
    """What a recording made right now would actually be able to say.

    Capture answers "can input be seen at all"; this answers the question that
    decides what the generated script looks like. A recording with neither is
    still a recording, of bare screen coordinates -- which is the outcome most
    worth knowing about *before* spending ten minutes making one.
    """

    windows: bool = False
    """Whether toplevels can be identified, so a coordinate is window-relative."""

    elements: bool = False
    """Whether a click can be named, which is the reason this tool exists."""

    bridge_disabled: bool = False
    """Whether `elements` is true but GTK3 and Qt will still publish nothing.

    `NO_AT_BRIDGE` in this environment, which the element probe cannot see --
    the desktop's own components registered before it was ever set, so the
    tree has children and the probe passes while the application being
    recorded is absent from it. Kept apart from `elements` so the verdict can
    say so without having to read its own notes back."""

    notes: list[str] = field(default_factory=list)
    """Everything that degraded, in the words the recording would carry."""


def _planned_capture_name(settings: Settings) -> str:
    """The name `choose_backend` would build for these settings, without starting it.

    Asked by `probe_context`, which has to describe the configuration a
    recording would use rather than one the settings merely look like. It asks
    `choose_backend` itself rather than re-deriving the answer, because there
    are two roads to the evdev backend -- the XWayland preference and
    xrecord's own refusal -- and the first version of this planned only the
    first. On a pure Wayland session with no X server at all, `--doctor` then
    still planned `xrecord` while a recording would use evdev: the same defect
    on the branch that had not been touched. Reported on PR #84.

    Building to read a name is safe and is the point: both capture backends
    are inert until `start()` -- `X11CaptureBackend` holds its connections at
    `None` and `WaylandCaptureBackend` opens no device -- so nothing is
    captured, no consent dialog is raised, and `stop()` on an unstarted
    backend is a no-op its own guards already cover. And asking the real
    selector is the only way this cannot drift from it.
    """
    try:
        planned = choose_backend(settings)
    except CaptureUnavailable:
        # Nothing can capture here. The probe still has a context to report
        # on, so it gets the static name and the report says the rest.
        return selected_backend_name(settings)
    name: str = getattr(planned, "name", "") or selected_backend_name(settings)
    with contextlib.suppress(Exception):
        planned.stop()
    return name


def probe_context(settings: Settings) -> ContextReport:
    """Open the context a recording would use, report on it, and close it.

    Deliberately the same code path `start()` takes rather than a lighter
    imitation of it: a probe that answers differently from the real thing is
    worse than no probe. Capture is not started, so this takes no input and
    leaves no RECORD context behind.

    **Which is why it resolves the backend first.** `auto` on a Wayland
    session with XWayland now selects the evdev backend, and the context pair
    follows from that -- the compositor's window tier plus `atspi`, not
    `x11` + `atspi`. Left to `selected_backend_name`, which cannot probe, this
    reported on the X11 pair and so answered for a configuration no recording
    would use, breaking the promise in the paragraph above. Resolving it here
    costs one XWayland probe and is allowed: this function already opens a
    session.
    """
    recorder = Recorder(settings=settings)
    recorder._planned_backend = _planned_capture_name(settings)
    notes: list[str] = []
    display = settings.display or os.environ.get("DISPLAY", "")
    session = recorder._open_session(display, notes)
    report = ContextReport(notes=notes)
    if session is None:
        return report
    try:
        report.windows = _lists_windows(session)
        resolver = recorder._open_resolver_for(session)
        report.elements = resolver.resolves_elements
        report.bridge_disabled = resolver.bridge_disabled
        report.notes.extend(w for w in resolver.warnings if w not in report.notes)
    finally:
        with contextlib.suppress(Exception):
            session.close()
    return report


def selected_backend_name(settings: Settings) -> str:
    """Which capture backend these settings select, before it is built.

    Split out of `choose_backend` because a second question depends on this
    answer and must not depend on the *host* instead: whether what is being
    recorded is a native Windows desktop. Windows can run an X server -- Xming,
    VcXsrv, WSLg -- and `backend = "xrecord"` there records X clients, a
    recording whose windows, elements and pid corroboration are all X11's even
    though the process making it is a native Windows one. See `choose_backend`
    for the selection rules themselves.

    Empty for a name this recorder does not know. `choose_backend` is where
    that is refused, with a sentence; the callers here fall back to the host
    platform rather than inventing a second refusal for it.
    """
    if settings.backend == "win32" or (
        settings.backend == "auto" and sys.platform == "win32"
    ):
        return "win32"
    # macOS before xrecord, and for the Windows reason rather than a new one: a Mac
    # can run an X server (XQuartz), and `backend = "xrecord"` there records the X
    # clients drawing into it -- a fraction of a desktop, captured without an error.
    # `auto` on a Mac therefore means the event tap, and naming `xrecord` is what asks
    # for the X server instead.
    if settings.backend == "macos" or (
        settings.backend == "auto" and sys.platform == "darwin"
    ):
        return "macos"
    # `wayland` by name selects the evdev backend outright. Under `auto` this
    # function still answers `xrecord` -- the *name* selection is static --
    # and `choose_backend` is where auto falls back to wayland when no X
    # server is reachable, because that answer needs a live probe this
    # function must not make: everything reading a name off the settings
    # (desktop classification, the doctor's wording) would otherwise open
    # display connections as a side effect.
    if settings.backend == "wayland":
        return "wayland"
    if settings.backend in ("auto", "xrecord"):
        return "xrecord"
    return ""


def _is_xwayland_display(display: str) -> bool | None:
    """Whether `display` is served by XWayland, or None if it cannot be asked.

    A thin wrapper so that `describe_environment` stays importable on a host
    with no X11 extra installed: the capture backend module is only reached
    when there is a display to ask about at all.
    """
    if not display:
        return None
    try:
        from .backends.x11 import is_xwayland
    except ImportError:  # pragma: no cover - the x11 extra is not installed
        return None
    return is_xwayland(display)


def _windows_desktop(backend_name: str) -> bool:
    """Whether a recording through `backend_name` is about a Windows desktop.

    The backend decides, not the host process. `xrecord` records X clients, so
    the desktop it is a recording of is an X11 one whatever machine it runs on;
    `win32` records the native desktop and nothing else. Any other name -- no
    backend yet, or one this recorder does not know -- falls back to the host,
    which is the answer every one of these questions used to be.
    """
    if backend_name == "win32":
        return True
    if backend_name in ("xrecord", "macos"):
        return False
    return sys.platform == "win32"


def _macos_desktop(backend_name: str) -> bool:
    """Whether a recording through `backend_name` is about a Mac's own desktop.

    The backend decides, not the host process, for the reason `_windows_desktop`
    gives: `macos` reads the desktop the window server names -- every
    application's windows and elements, which is the machine's own -- while
    `xrecord` captures the X clients drawn into an X server, and a Mac runs
    those too (XQuartz). A recording of the second kind is of a display, with
    X11's window list, its pids and nothing of macOS in it, so asking about a
    Mac here would name the wrong machinery in every note. `win32` is nobody's
    Mac. Any other name -- no backend yet, or one this recorder does not know --
    falls back to the host, which is what `Recorder._on_macos` relies on.
    """
    if backend_name == "macos":
        return True
    if backend_name in ("xrecord", "win32"):
        return False
    return sys.platform == "darwin"


def choose_backend(settings: Settings) -> CaptureBackend:
    """Pick a capture backend, or explain why none can serve this session.

    `"auto"` prefers the platform's own backend rather than trying every one
    in turn: on native Windows that is always `win32`, never `xrecord`, even
    though an X server genuinely can be present there (Xming, VcXsrv, WSLg).
    Selecting `xrecord` on such a machine would record only the X clients
    drawing into that server -- a recording of a phantom desktop, produced
    with no error at all.

    A Wayland session running XWayland is that same trap, and
    `_xrecord_would_be_a_phantom` is where `auto` now declines it: the
    evdev backend reads below the compositor and sees every client, where
    xrecord on XWayland sees only the X ones -- which on a native Wayland
    desktop is usually nothing. A Wayland session with no X server at all
    reaches the same backend by the other road, through xrecord's own
    refusal and the fallback at the end of this function.

    Naming a backend explicitly bypasses every one of those judgment calls
    and asks for exactly what was named, refusing outright on the wrong
    platform rather than silently degrading to whichever backend the
    platform actually offers -- so `--backend xrecord` is how a Wayland
    session records its XWayland clients through the X server after all.
    """
    name = selected_backend_name(settings)
    if not name:
        # The valid spellings are named, the way `load_settings` names the
        # known settings beside an unknown key: the likeliest wrong guess is
        # `backend = "x11"`, because the install extra is called `x11` while
        # the backend it enables is called `xrecord`, and a refusal that only
        # echoed the guess left exactly that trap unexplained.
        raise CaptureUnavailable(
            f"unknown capture backend {settings.backend!r}; the capture "
            'backends are "auto", "xrecord", "win32", "macos" and "wayland" '
            '-- "x11" names the install extra, and "xrecord" the backend it '
            "enables"
        )
    if name == "win32":
        return _choose_win32(settings)
    if name == "macos":
        return _choose_macos(settings)
    if name == "wayland":
        return _choose_wayland(settings)
    if _xrecord_would_be_a_phantom(settings):
        try:
            return _choose_wayland(settings)
        except CaptureUnavailable as exc:
            # The diversion's build can fail *after* its gate passed -- the
            # evdev devices' ACL changed between the two reads, say. The
            # session still runs XWayland, so silently falling back to
            # xrecord here would hand back exactly the phantom this gate
            # exists to refuse (measured: 0 events for clicks on a native
            # Wayland window). What the refusal owes the user instead is
            # the whole picture: why the working X server was not used,
            # and how to ask for it anyway.
            raise CaptureUnavailable(
                f"{exc} (This session runs XWayland, so `auto` declined "
                "xrecord: it would record only the X clients' input, which "
                "on a native-Wayland desktop is usually nothing at all. To "
                "record the XWayland clients through the X server anyway, "
                "name it: --backend xrecord.)"
            ) from exc
    try:
        return _choose_xrecord(settings)
    except CaptureUnavailable:
        # The other way a Wayland session reaches the evdev backend: no X
        # server is reachable at all, so there was no display for
        # `_xrecord_would_be_a_phantom` to recognise as XWayland and xrecord
        # refused instead. Same four gates as that one bar the XWayland
        # question, which cannot be asked of a display that is not there --
        # and the same reason for them, that the substitute reads
        # machine-wide input devices: `auto` only, never an explicit
        # `xrecord`; an explicit `display` keeps xrecord's own refusal,
        # because it asked for an X server by name; and only where the
        # session itself says it is Wayland -- an X11 session whose XRecord
        # is merely broken, or a session-less shell, must get xrecord's own
        # error rather than be silently switched to global capture. The
        # wayland backend announces itself in the recording header
        # (`Capture: wayland-evdev`), so neither substitution is silent.
        if settings.backend != "auto" or settings.display is not None:
            raise
        if not _session_says_wayland():
            raise
        from .backends.wayland import available as wayland_available

        if not wayland_available():
            raise
        return _choose_wayland(settings)


def _xrecord_would_be_a_phantom(settings: Settings) -> bool:
    """Whether `auto` picking xrecord here would record a desktop nobody is using.

    `choose_backend` has always named this trap for Windows, and named a
    Wayland session as the same one -- but it only ever guarded the case
    where xrecord *fails*. Where the session runs XWayland,
    xrecord succeeds, and the recording then holds only the input delivered to
    X clients. On GNOME, KDE, COSMIC and Hyprland, which all start XWayland by
    default, that is usually nothing at all: measured 2026-12-19 on GNOME,
    Hyprland and COSMIC, two clicks on a native-Wayland GTK window produced
    **0 events** under `auto` and were captured under `--backend wayland`.

    The recording did say so -- a note names XWayland and names the flag --
    but a correct recording beats a correct explanation of an empty one, and
    the evdev backend is strictly the better reader here: it sees input below
    the compositor, so it captures the XWayland clients too.

    Narrow on purpose, because the substitute reads machine-wide input
    devices. Four gates:

    - `auto` only. An explicit `xrecord` asked for the X server by name.
    - No explicit `display`, for the same reason, and because
      `_choose_wayland` refuses one outright.
    - The session says Wayland (`_session_says_wayland`), so an X11 session
      is never diverted.
    - **The X server actually is XWayland.** This is what keeps a real X
      server reachable from a Wayland session -- a nested Xephyr holding the
      application being recorded -- on xrecord, where it belongs: there,
      xrecord records exactly the desktop that was meant. `None` (no display
      to ask, or no x11 extra to ask with) is not XWayland for this purpose;
      a pure Wayland session with no X server at all reaches xrecord's own
      refusal and the fallback below, as it did before.

    Availability is checked last because it is the expensive question and the
    only one that can change between runs: where evdev cannot be read, the
    answer is xrecord and its own error, not a refusal invented here.

    **And the substitute has to be able to say where the pointer is.** The
    evdev backend tracks a relative-only pointer from a seeded position that
    never self-corrects -- its own note says a click "can be attributed to
    the wrong window" -- while xrecord reports the X server's actual
    `root_x`/`root_y` for an XWayland client. Substituting the first for the
    second would trade an empty recording for a confidently misplaced one,
    which is no trade at all. So where no absolute pointer device can
    establish the position, xrecord keeps the recording
    (`pointer_position_is_trustworthy`). This costs nothing on the desktops
    the change is for: a pure Wayland session with no X server reaches the
    evdev backend by the other road, through xrecord's own refusal, where a
    seeded position beats no recording at all.

    **`screencast_cursor` is deliberately not an exemption here**, though it
    is the documented remedy for a relative-only desktop and the first
    version of this gate accepted it. It is a *request*, not a position: the
    portal helper spawns with the backend rather than at selection, consent
    can be declined, and the stream can deliver nothing -- which is why the
    backend carries notes for the spawn failure and for the never-delivered
    case. Nothing here can know which it will be, and by the time it is known
    the choice has been made and xrecord is gone. Probing it to find out is
    not an option either: `_choose_wayland` keeps construction inert so that
    no consent dialog is raised from selection or from `--doctor`. Where
    somebody wants the cursor stream *and* native-Wayland capture on a
    session that still has XWayland, naming `--backend wayland` asks for it
    outright, which is what naming a backend is for. The setting keeps all
    its value on the road where it is actually needed -- a pure Wayland
    session, reached through xrecord's refusal, where the coordinates would
    otherwise be seeded and there is no xrecord to lose.

    Found by CodeRabbit on PR #84, and not reachable from the test fleet: every
    VM there presents an absolute tablet beside its relative mouse, so every
    live run had a real coordinate. A laptop with only a touchpad is the case
    that fails, which is why `pointer_position_is_trustworthy` disqualifies a
    touchpad the same way `_learn_abs_range` does.
    """
    if settings.backend != "auto" or settings.display is not None:
        return False
    if not _session_says_wayland():
        return False
    if _is_xwayland_display(os.environ.get("DISPLAY", "")) is not True:
        return False
    from .backends.wayland import available as wayland_available
    from .backends.wayland import pointer_position_is_trustworthy

    if not wayland_available():
        return False
    return pointer_position_is_trustworthy()


def _session_says_wayland() -> bool:
    """Whether this process's own session advertises itself as Wayland.

    The auto fallback to the evdev backend is gated on this: reading
    `/dev/input` is machine-wide capture, so it must never be reached from an
    X11 session whose XRecord merely failed. `XDG_SESSION_TYPE` is
    authoritative where set (an explicit ``x11`` always refuses); a set
    `WAYLAND_DISPLAY` covers compositors started without the session type
    exported. A bare shell with neither -- a plain ssh login -- selects
    nothing: recording over ssh names `backend = "wayland"` explicitly, which
    this gate does not apply to.
    """
    session = os.environ.get("XDG_SESSION_TYPE", "")
    if session == "x11":
        return False
    return session == "wayland" or bool(os.environ.get("WAYLAND_DISPLAY"))


def _choose_win32(settings: Settings) -> CaptureBackend:
    """The win32 backend, or explain why this machine cannot offer it."""
    if sys.platform != "win32":
        raise CaptureUnavailable(
            "the win32 backend needs a native Windows process; this is "
            f"{sys.platform!r}"
        )
    from .backends.win32 import Win32CaptureBackend
    from .backends.win32 import unavailable_reason as win32_unavailable_reason

    reason = win32_unavailable_reason()
    if reason is not None:
        raise CaptureUnavailable(reason)
    return Win32CaptureBackend(display=settings.display, screen=settings.screen)


def _choose_macos(settings: Settings) -> CaptureBackend:
    """The macos backend, or explain why this machine cannot offer it.

    The reason is worth reading even on a Mac, because the commonest way this backend
    is unavailable is a grant rather than a missing dependency: the tap creation
    `unavailable_reason` performs *is* the permission question, asked of the window
    server rather than through a preflight. pyguitest's docs/validation.md carries the
    measurement behind that.

    `display` is passed through and ignored by the backend itself -- see
    `MacosCaptureBackend.__init__` for why it is accepted at all. The stop key is
    handed over for the same reason it is on X11: so capture ends the stream where the
    chord completed, rather than only where the consumer reached it.
    """
    from .backends.macos import MacosCaptureBackend
    from .backends.macos import unavailable_reason as macos_unavailable_reason

    reason = macos_unavailable_reason()
    if reason is not None:
        raise CaptureUnavailable(reason)
    return MacosCaptureBackend(
        display=settings.display,
        screen=settings.screen,
        stop_key=StopKey.from_settings(settings),
    )


def _choose_wayland(settings: Settings) -> CaptureBackend:
    """The evdev backend, or explain why this machine cannot offer it.

    Like `_choose_macos`, the commonest unavailability is a permission rather
    than a missing dependency: `/dev/input/event*` is readable only to the
    `input` group (or via a udev ACL), the same tier pyguitest's own uinput
    replay needs. "Commonest" is not "only", though, which is why this asks
    `unavailable_reason()` for the sentence instead of supplying its own for a
    bare False -- a package installed without its `[wayland]` extra has no
    python-evdev and needs a pip command, not a privilege. The stop chord is
    not handed over: this backend does not recognise it mid-capture, so the
    consumer's own recogniser ends the recording (see backends/wayland.py).

    A setting this backend cannot honour is refused here, before a recording
    starts, rather than ignored: `display` names an X server, and an evdev
    reader has no display to choose -- a recording made while silently
    dropping it would not be the recording that was configured. `screen` is
    the opaque per-event tag it is on every backend, so it is carried, not
    refused.
    """
    from .backends.wayland import WaylandCaptureBackend
    from .backends.wayland import unavailable_reason as wayland_unavailable_reason

    if settings.display is not None:
        raise CaptureUnavailable(
            f"display = {settings.display!r} is an X11 setting the wayland "
            "backend cannot honour: it reads /dev/input below the compositor "
            "and has no display to choose. Remove `display` from the "
            'configuration, or record with backend = "xrecord" against that '
            "X server instead."
        )
    # Asked for the reason rather than a boolean: "python-evdev is missing"
    # and "the devices are not readable" are opposite fixes, and this used to
    # report the permissions one for both.
    reason = wayland_unavailable_reason()
    if reason is not None:
        raise CaptureUnavailable(reason)
    cursor = None
    if settings.screencast_cursor:
        # Opt-in: the true cursor position via the ScreenCast portal, for a
        # bare-metal relative-only mouse. Built only after every validation
        # above has passed, and construction is deliberately inert -- the
        # helper subprocess (and its consent dialog) starts with the backend,
        # never from selection or `--doctor`.
        from .backends._screencast import CursorSource

        cursor = CursorSource()
    return WaylandCaptureBackend(screen=settings.screen, cursor_source=cursor)


def _choose_xrecord(settings: Settings) -> CaptureBackend:
    """The xrecord backend, or explain why this machine cannot offer it.

    The probe is asked about the display the backend will actually open --
    `settings.display`, or the ambient `$DISPLAY` where none was configured.
    Asked without it, the probe answered for the ambient server while the
    backend below was built with the configured one: `--display :1` was
    refused because `:0` would not open, and accepted because `:0` was
    healthy, with the real answer either way only arriving once capture
    started. See `unavailable_reason` for the message naming which server
    was tried.
    """
    from .backends.x11 import X11CaptureBackend, unavailable_reason

    reason = unavailable_reason(settings.display)
    if reason is not None:
        raise CaptureUnavailable(reason)
    # Handed the stop key so capture can end the stream where the chord
    # completed, rather than only where the consumer finally reaches it -- see
    # `stopkey`. It is a second recogniser over the same stream, from the same
    # settings, so the two cannot disagree about what stops a recording.
    return X11CaptureBackend(
        display=settings.display,
        screen=settings.screen,
        stop_key=StopKey.from_settings(settings),
    )


def describe_environment(
    session: Any, backend_name: str, env: dict[str, str] | None = None
) -> Environment:
    """Snapshot the desktop the recording is being made on.

    `env` describes the session actually being *recorded*, which on a Wayland
    desktop is not the ambient one -- see `Recorder._open_session`. Detecting
    against the ambient environment here would put a compositor in the header
    of a recording made on a private X server.
    """
    environment = Environment(capture_backend=backend_name)
    now = datetime.now().astimezone()
    environment.recorded_at = now.strftime("%Y-%m-%d %H:%M:%S %Z")
    try:
        import pyguitest

        environment.recorder_version = _version()
        environment.pyguitest_version = pyguitest.__version__
        detected = pyguitest.detect(env) if env else pyguitest.detect()
        environment.session_type = str(getattr(detected, "session_type", "") or "")
        environment.compositor = str(getattr(detected, "compositor", "") or "")
        environment.desktop = str(getattr(detected, "desktop", "") or "")
    except Exception as exc:  # noqa: BLE001 - detection is diagnostic, not required
        environment.notes.append(f"environment detection failed: {exc}")
    # Both of these are X11 facts, and on a Windows recording neither describes
    # the session even when the variables are set. An X server (Xming, VcXsrv)
    # or WSLg will happily set `DISPLAY` -- and WSLg sets `WAYLAND_DISPLAY`
    # beside it -- on a machine whose capture backend is `win32` and whose
    # recording contains no X client at all. Left alone, that put a foreign
    # display into the session file and, with both variables present, an
    # "recorded through XWayland" note into a recording made entirely of
    # native Windows input.
    #
    # Asked of the backend rather than of `sys.platform`, because on that
    # machine the two are not the same question: `backend = "xrecord"` there
    # records X clients through that same X server, and clearing the display
    # out of *that* recording's header would delete the one fact explaining
    # where its coordinates came from.
    windows = _windows_desktop(backend_name)
    # macOS answers the same question the same way, and needs to: installing
    # XQuartz puts `DISPLAY` into the login environment, so a Mac recording its
    # own desktop through `backend = "macos"` would otherwise carry an X
    # display in its header -- the mirror image of the Windows bug above, and
    # just as misleading about where the coordinates came from. `xrecord` on a
    # Mac keeps its display, exactly as it does on Windows.
    native = windows or _macos_desktop(backend_name)
    # A wayland-evdev recording is native in the same sense: it reads the
    # kernel's devices below the compositor, so no X display is the source of
    # its coordinates -- `DISPLAY` pointing at the session's XWayland (or a
    # stray Xvfb) must neither go into its header nor make the probe below
    # brand the whole recording "xwayland". The recording sees every client,
    # native and XWayland alike, which is exactly what session_type "wayland"
    # from detection says.
    wayland_native = backend_name.startswith("wayland")
    # From the environment this was *handed*, not the ambient one. `env`
    # already carries the display actually being recorded -- `scoped_environment`
    # puts `--display` into it -- and reading `os.environ` instead recorded the
    # developer's own `:0` in the header of a recording made on a private Xvfb,
    # which is the one fact that header exists to carry. It also decides which
    # server the XWayland probe below asks.
    source = env if env is not None else os.environ
    environment.display = "" if native or wayland_native else source.get("DISPLAY", "")
    # Ask the server being recorded, and only guess where it cannot be asked.
    #
    # Detection alone cannot answer this, because the environment it is handed
    # has had `WAYLAND_DISPLAY` removed on purpose -- see `scoped_environment`,
    # which removes it so that a recording of X clients is not described as a
    # Wayland session. `_classify` needs that variable to say XWAYLAND at all,
    # so every recording made on a real Wayland desktop came back `x11` with
    # `xwayland` false: no note, no header block, and a script that looked
    # exactly like one recorded on Xorg while native Wayland clients had been
    # invisible to it the whole time. `--doctor` said "xwayland" in the same
    # breath, because it detects against the ambient environment instead --
    # two paths disagreeing, with the wrong one going into the file.
    #
    # `is_xwayland` asks the display itself, which is the only thing that can
    # tell a session's own XWayland from a private Xvfb started on that same
    # session -- both have the two variables set, and only the first is an
    # XWayland recording. The environment heuristic stays as the fallback for
    # a host with no python-xlib, where nothing can be asked.
    skip_probe = native or wayland_native
    probed = _is_xwayland_display(environment.display) if not skip_probe else None
    if wayland_native:
        # Not an XWayland recording by definition -- evdev captures below the
        # compositor, X clients and native clients alike -- even though a
        # Wayland desktop usually has both variables set.
        environment.xwayland = False
    elif probed is not None:
        environment.xwayland = probed
    else:
        environment.xwayland = not native and (
            "XWAYLAND" in environment.session_type.upper()
            or (
                not environment.session_type
                and bool(
                    os.environ.get("WAYLAND_DISPLAY") and os.environ.get("DISPLAY")
                )
            )
        )
    if environment.xwayland:
        # The session the *recording* is of, said the way a reader of the
        # header expects to see it. Left as detection found it, this read
        # "Recorded on: x11 (mutter, GNOME)" -- a line naming a Wayland
        # compositor and an X11 session in the same breath.
        environment.session_type = "xwayland"
    if environment.xwayland:
        environment.notes.append(
            "recorded through XWayland: native Wayland clients are invisible "
            "to XRecord and nothing they received appears in this recording "
            "-- record with `--backend wayland` to capture every client from "
            "evdev below the compositor instead"
        )
    if wayland_native:
        # What capture could do and replay cannot. Said in the session file as
        # well as in the generated script's header, because a recording is also
        # read by whoever regenerates it months later, on a machine whose
        # pointer transport is a question nobody has asked yet.
        environment.notes.append(
            "captured from evdev below the compositor, which replay does not "
            "use: a generated script sends input through pyguitest's own input "
            "backend, and some Wayland sessions drop uinput's pointer events "
            'before the compositor -- replay with backend=["eiinput", ...] to '
            "send over libei instead"
        )
    if session is not None:
        try:
            # A property, not a method. Calling it raised "'CapabilitySet'
            # object is not callable" and the note went into every recording's
            # environment block, where it read as a probe that had failed.
            environment.capabilities = sorted(str(c) for c in session.capabilities)
            # (index, width, height, scale). pyguitest's Screen carries no
            # origin -- this read `s.x` and `s.y` and threw on every desktop
            # there is, so no recording ever had a screen block in it. Scale is
            # kept because it is what says whether the captured coordinates and
            # the compositor's agree.
            environment.screens = [
                (int(s.index), int(s.width), int(s.height), float(s.scale))
                for s in session.screens()
            ]
        except Exception as exc:  # noqa: BLE001
            environment.notes.append(f"capability probe failed: {exc}")
    return environment


@dataclass
class Recorder:
    """Run one recording from start to stop."""

    settings: Settings
    recording: Recording = field(default_factory=Recording)

    on_stop_progress: Callable[[int, int], None] | None = None
    """Called with (presses so far, presses needed) on a stop-key press that
    registers but does not yet complete the run.

    `None` (the default) reports nothing -- `Recorder` itself has no UI
    concerns, matching `unstopped_presses` being read after the fact rather
    than printed here. Seen live: someone presses the stop key once, sees no
    visible effect, and naturally pauses to check before pressing again --
    long enough to exceed `stop_key_interval` and have the first press
    discarded as the recorded application's. A caller wanting to head that
    off in real time (the CLI does) sets this rather than `Recorder` needing
    to know how to print anything.
    """

    on_check: Callable[[Assertion], None] | None = None
    """Called with each `Assertion` the moment it is added to the recording.

    Pressing `check_key` has no other visible effect at all, so without this
    the only way to find out whether a check actually recorded something
    useful is to read the generated script afterward -- and a check that
    silently found nothing under the pointer looks, live, identical to one
    that worked. `None` (the default) reports nothing, matching
    `on_stop_progress`'s reasoning: `Recorder` has no UI concerns of its
    own, so a caller wanting live feedback (the CLI does, by default) sets
    this rather than `Recorder` needing to know how to print anything.
    """

    on_lag: Callable[[float], None] | None = None
    """Called with how many seconds behind live input the recorder is.

    Fired when that crosses `_LAG_WARN_SECONDS`, and then at most once per
    `_LAG_REPORT_INTERVAL` for as long as it stays there. `None` (the default)
    reports nothing, matching `on_stop_progress`: the recording carries the
    fact in its own notes either way, so a caller wanting it live sets this.
    """

    _backend: CaptureBackend | None = field(default=None, init=False)
    _planned_backend: str = field(default="", init=False)
    """The capture backend name a caller knows will be selected, where no
    backend has been built yet.

    Only `probe_context` sets it, and only because `--doctor` has to describe
    the configuration a recording would actually use. `selected_backend_name`
    deliberately cannot answer that on `auto`: telling XWayland from a real X
    server needs a live probe, and everything reading a name off the settings
    would then open display connections as a side effect. So the probe, which
    is already allowed to look, looks once and says what it found."""
    _session: Any = field(default=None, init=False)
    _resolver: ContextResolver = field(default_factory=NullResolver, init=False)
    _effect_log: AtspiEffectLog | None = field(default=None, init=False)
    _normalizer: Normalizer | None = field(default=None, init=False)
    _stopping: bool = field(default=False, init=False)
    _consuming: bool = field(default=False, init=False)
    """Whether `run` is still working through events. See `stop`.

    `stop` is documented as the way to end a run from another thread, and it
    used to close the resolver and its pyguitest session the moment it was
    called -- while `run` was still consuming whatever capture had already
    delivered. Every event left in that backlog then resolved against a closed
    session, so it kept its coordinates and lost its window and its element:
    the recording came out as bare `gui.move_mouse(...)`/`gui.click()` with no
    `expect_window`, validated clean, and said nothing about what it had lost.
    Reproduced on a live GNOME Shell 51.rc session, where the same gedit
    interaction generated `gui.button("Open").click()` when the consumer was
    allowed to catch up first and a bare coordinate when it was not.
    """
    _abandon_tail: bool = field(default=False, init=False)
    """Set by `abandon_tail`: stop working through the backlog, keep what is done."""
    _lifecycle: threading.Lock = field(default_factory=threading.Lock, init=False)
    """Guards `_stopping`, `_consuming`, and the decision each makes about who
    closes the context. `stop` is called from another thread by design -- a
    watchdog, a timer, the command line's interrupt -- so "is a run consuming
    right now?" and "then I will not close this" have to be one indivisible
    step. Read and acted on separately, a `stop` arriving in the gap between
    `run` starting and `run` marking itself as consuming saw `_consuming`
    false, closed the session, and left the run to consume its backlog against
    a dead one: the very failure `_consuming` was added to prevent, in a
    smaller window."""
    _notes_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    """Serializes `_collect_warnings`, whose merge is read-then-append.

    Called from `run()`'s tail and from `stop()` -- which is another
    thread's call by design (the command line's interrupt handler, a
    watchdog) -- and `extend(n for n in ... if n not in notes)` evaluates
    its membership test before its append, so two concurrent calls could
    both find a note missing and both add it. A lock of its own rather
    than `_lifecycle`, which guards a different fact and is deliberately
    never held across backend calls."""
    _stop_key: StopKey = field(init=False)
    """The stop-key recogniser, from the settings this recorder was built with.

    One here and another inside the capture backend, both from the same
    settings and both fed the same stream -- see `stopkey`. Built up front
    rather than on demand because the settings cannot change afterwards:
    `merged` returns a new `Settings` and the caller builds the recorder with
    it, so a recogniser that disagreed with the file would be a bug, not a
    feature.
    """

    _worst_lag: float = field(default=0.0, init=False)
    """The furthest behind live input consumption ever fell during this run."""

    _injected_keys: list[str] = field(default_factory=list, init=False)
    """Keysyms another process synthesised during this run, text ones left out.
    See `_note_injected`."""

    _injected_text_keys: int = field(default=0, init=False)
    """How many of this run's injected presses produced text.

    Counted rather than collected, because collecting them would be keeping a
    copy of what another process typed -- which is the password a manager
    auto-typed, in a field the normalizer has just redacted. See
    `_note_injected`.

    An integer held in memory, and never one printed: `_injected_note` reads
    this only to decide *whether* to say that withheld presses happened, since
    the number itself is the length of the text they typed. Anything new that
    reads this field owes the same restraint."""

    _lag_reported_at: float = field(default=0.0, init=False)
    """When `on_lag` was last called, so it is not called per event."""

    _excluded_events: int = field(default=0, init=False)
    """Events withheld because their window matched `exclude_windows`.

    Counted so the recording can say that something was withheld without
    saying what -- see `_add`, and the settings docstring for why this is
    the one sanctioned exception to "marked, never dropped"."""

    def __post_init__(self) -> None:
        """Build the recogniser this recorder's settings ask for."""
        self._stop_key = StopKey.from_settings(self.settings)

    def __enter__(self) -> Recorder:
        """Open the capture backend and the context session."""
        self.start()
        return self

    def __exit__(self, *exc: object) -> Literal[False]:
        """Stop capture and release everything."""
        self.stop()
        return False

    def start(self) -> None:
        """Prepare capture. Raises CaptureUnavailable if this session cannot.

        Also raises `ConfigError` for a motion setting with nothing to render
        from. That refusal moved out of `Settings.__post_init__` so that
        `--regenerate --recorded-motion` -- the combination recipes.md
        recommends -- stops being refused at construction, and `main()` then
        asked it on the capture path instead. But `Recorder` is public API, so
        the command line is not the only capture path: a library caller
        building one directly got no refusal at all, and a silent one is what
        the check exists to prevent (every move renders as a teleport, exactly
        as if the setting had worked). Asked here, the one layer that knows a
        capture is about to happen and that a regenerate never reaches. The
        command line keeps its own earlier call, which refuses before a
        session is opened; `main()` catches `ConfigError` either way.
        """
        self.settings.validate_motion_for_capture()
        with self._lifecycle:
            # A fresh capture gets a fresh lifecycle. `stop` latches
            # `_stopping` so a second stop is a no-op, but the latch used to
            # outlive the recording: `start` never reset it, so a reused or
            # restarted Recorder -- public API, and `start`'s own failure
            # path calls `stop` -- could never be stopped again. Its next
            # `run` read `already_stopped`, never claimed the context, and
            # every later `stop`/`__exit__` returned at the guard with the
            # capture backend still recording input and the session and
            # effect log never closed. `_abandon_tail` is the same shape of
            # latch (a second interrupt sets it, nothing cleared it): left
            # standing, a reused Recorder's next run broke off after its
            # first absorbed event and carried a false "interrupted a second
            # time" note.
            self._stopping = False
            self._abandon_tail = False
            # The recording is lifecycle state too: the environment and its
            # notes were already rebuilt per start (below), but the event
            # list rode along, so a reused Recorder's second recording
            # opened with the first one's events already in it. And so are
            # the per-run tallies the end-of-run notes read: left standing,
            # a lag or an injected F15 from recording A wrote A's note into
            # recording B. A new Recording object rather than clearing the
            # old one in place, so a caller still holding A sees A.
            self.recording = Recording()
            self._worst_lag = 0.0
            self._lag_reported_at = 0.0
            self._injected_keys = []
            self._injected_text_keys = 0
            self._excluded_events = 0
        self._backend = choose_backend(self.settings)
        display = self.settings.display or os.environ.get("DISPLAY", "")
        # Notes are collected before the environment block replaces it, and
        # carried across. Building it first threw away everything `_open_session`
        # had to say -- including "window context off", the one note that
        # explains why a recording has no windows in it.
        opening: list[str] = []
        self._session = self._open_session(display, opening)
        self._resolver = self._open_resolver()
        # On native Wayland, a click the coordinate path cannot place is named
        # from the AT-SPI event it fired -- but that event names the *selected
        # child*, not its container source (the Qt bridge fires selection on a
        # page-tab list, a list, a tree), which `AtspiEffectLog._widget_of`
        # unwraps. The log collects from before the first click and feeds the
        # resolver it was just given; off everywhere else, and a failed start
        # (no gi) simply leaves clicks on coordinates, not an error.
        if self._on_wayland() and isinstance(self._resolver, DesktopResolver):
            log = AtspiEffectLog()
            if log.start():
                self._effect_log = log
                self._resolver.effects = log
        # Between the session opening and capture starting, because only the
        # session can answer and only capture needs the answer.
        self._wire_capture_scale(opening)
        # Before capture starts, so that every window already open is known by
        # the title it had before anything was recorded into it -- see
        # `DesktopResolver.prime`.
        self._resolver.prime()
        # The scoped environment strips WAYLAND_DISPLAY so a recording of X
        # clients is not described as a Wayland session -- but a wayland-evdev
        # recording is OF the Wayland session, so scoping it hid the one
        # variable that identifies what was recorded and every header came out
        # "Recorded on: unknown (none)" (seen live on KWin and COSMIC).
        env = dict(os.environ) if self._on_wayland() else scoped_environment(display)
        self.recording.environment = describe_environment(
            self._session, self._backend.name, env
        )
        self.recording.environment.notes.extend(opening)
        if isinstance(self._resolver, DesktopResolver):
            self.recording.environment.notes.extend(self._resolver.warnings)
        self._normalizer = Normalizer(
            options=self._normalizer_options(),
            resolver=self._resolver,
            started=_now(),
            lag=self._lag_of,
            pending=self._pending_events,
        )
        try:
            self._backend.start()
        except Exception:
            # The pyguitest session above is already open by this point --
            # X11CaptureBackend.start() failing after it (RECORD missing,
            # the second display connection refused, the thread failing to
            # start) must not leak it. Mirrors that backend's own
            # try/except-then-stop pattern one layer up.
            self.stop()
            raise

    def _wire_capture_scale(self, opening: list[str]) -> None:
        """Tell an evdev capture backend the screen's size and scale factor.

        The evdev backend reads `/dev/input` below the compositor and holds no
        display connection, so it cannot learn a scale by itself -- but it
        emits DRM *physical* pixels, while both consumers of those
        coordinates speak compositor *logical* ones: this resolver hit-tests
        them with `session.window_at`, and the generated script replays them
        through pyguitest, whose own injection is logical. Measured on a
        Fedora 44 KWin session at 200%: a move to logical (100, 100) was
        captured as physical (200, 200), so the two spaces differ by exactly
        the scale factor and an unconverted recording mapped only the
        top-left quarter of the screen into the space it was resolved
        against.

        The size is told for the same reason. Without it the backend falls
        back to the DRM connector's preferred mode, which is not the mode in
        use on a desktop running at any other resolution. Only one output's
        size is passed on: several need positions, which `Screen` does not
        carry.

        Wired here, the way pyguitest's own `_wire_atspi_window_geometry`
        hands one member a capability a sibling has: the Recorder is the one
        object holding both the capture backend and a pyguitest session.

        Best effort, and silent when there is nothing to say. A session with
        no `SCREEN_INFO` provider cannot be asked -- KDE was exactly that
        case until pyguitest 0.30.0 added its `kscreen` member -- and a
        failure here must not stop a recording that is perfectly fine on an
        unscaled desktop, which is every desktop in the test fleet. An
        unscaled answer is also silent: there is nothing for a reader to do
        about a factor of 1.
        """
        backend = self._backend
        setter = getattr(backend, "set_scale", None)
        if setter is None:
            # x11/win32/macos capture: nothing to wire, nothing to say.
            return
        if self._session is None:
            # Both context settings off, so no session was opened and there
            # is nothing here that can report a scale -- but the coordinates
            # still go into the script, and under `locators = "absolute"`
            # they are all a replay has. Said rather than skipped silently:
            # on a scaled desktop they are larger than the logical space the
            # replay injects into, by the factor nothing here can read.
            opening.append(
                "no desktop session was opened (window_context and "
                "element_context are both off), so a scaled desktop cannot "
                "be detected: on one, the captured coordinates in this "
                "recording are larger than the space a replay injects into "
                "by the scale factor. Nor can its resolution be read, so the "
                "monitor's preferred one is assumed. Turn one of the context "
                "settings on, or record an unscaled session at that resolution."
            )
            return
        try:
            screens = self._session.screens()
        except Exception:  # noqa: BLE001 - no screen info is not an error here
            opening.append(
                "this session reports no screen information, so a scaled "
                "desktop cannot be detected: on one, captured coordinates "
                "would be larger than the space windows are reported in by "
                "the scale factor, and clicks would be attributed to the "
                "wrong window. The same goes for a desktop running at other "
                "than the monitor's preferred resolution, which is assumed"
            )
            return
        resize = getattr(backend, "set_screen_size", None)
        if resize is not None and len(screens) == 1:
            # Logical times scale, so that dividing by the scale again in
            # `_to_logical` lands back in the space `geometry()` answers in.
            only = screens[0]
            factor = only.scale or 1.0
            resize(round(only.width * factor), round(only.height * factor))
        elif resize is not None and screens:
            opening.append(
                f"this desktop has {len(screens)} monitors, and where each one "
                "sits cannot be read here, so coordinates are captured as if "
                "there were a single monitor at its preferred resolution: "
                "clicks can be attributed to the wrong window. Record with one "
                "monitor enabled"
            )
        elif resize is not None:
            # screens() answered an empty list -- not an error, but nothing
            # to wire either, and the backend then assumes the connector's
            # preferred mode exactly as when nothing could be asked. Said so,
            # like the no-session and raising paths above: silent, this
            # reproduced the measured Hyprland miscoordinate (a click at
            # (960, 132) captured at (512, 94)) with no note explaining it.
            opening.append(
                "this session lists no screens, so a scaled desktop, or one "
                "running at other than the monitor's preferred resolution, "
                "cannot be detected; captured coordinates assume the "
                "preferred one, and clicks can be attributed to the wrong "
                "window"
            )
        scales = {float(screen.scale) for screen in screens if screen.scale}
        if not scales or scales == {1.0}:
            return
        if len(scales) > 1:
            # Per-output scales need per-output arithmetic, which needs output
            # *positions* -- and `Screen` deliberately does not carry them.
            opening.append(
                "this desktop mixes scale factors across outputs "
                f"({', '.join(format(s, 'g') for s in sorted(scales))}), which "
                "this recorder cannot correct for: coordinates are captured in "
                "one space and resolved in another, so clicks on at least one "
                "output will be attributed to the wrong window"
            )
            return
        scale = scales.pop()
        setter(scale)
        opening.append(
            f"this desktop is scaled {scale:g}x; captured coordinates are "
            "converted to the logical space windows are reported in"
        )

    def run(self) -> Recording:
        """Capture until the backend stops, returning the finished recording.

        Blocks. The caller stops it by calling `stop` from another thread, or
        by interrupting -- which is what the command line does, so Ctrl-C ends
        a recording rather than discarding it. A second interrupt, while the
        tail an interrupted run is owed is still being worked through, gives
        that tail up and ends the recording where it stands.
        """
        if self._backend is None or self._normalizer is None:
            raise RuntimeError("start() must be called before run()")
        # From here until the last event has been consumed, `stop` leaves the
        # resolver and its session alone -- see `stop`. Everything below still
        # asks them which window and which element an event landed in, and a
        # `stop` from another thread arriving mid-backlog used to answer those
        # questions with nothing at all.
        with self._lifecycle:
            # If a stop got in first it has already closed the context, so
            # this run must not claim it -- the backend is stopped and the
            # loop below will simply find nothing to consume.
            already_stopped = self._stopping
            self._consuming = not already_stopped
        try:
            interrupted = self._consume_the_stream()
            if interrupted:
                self._collect_the_tail()
            # Presses held for a stop run that never completed are the
            # application's, not the recorder's, so they belong in the recording.
            self._consume(self._stop_key.release())
            for event in self._normalizer.flush():
                self._add(event)
            # Name any native-Wayland click the live effect path left on a
            # coordinate because its selection effect had not arrived yet. By
            # here capture has ended and the effect log is complete but still
            # open, so the whole log is available to match against -- which is
            # what lets a slow Wayland toolkit's late selection still become a
            # `.select()`. Inert off native Wayland (no effect log, nothing
            # deferred). The clicks are already in the recording; this patches
            # them in place.
            self._normalizer.attribute_pending_effects()
        finally:
            with self._lifecycle:
                was_consuming = self._consuming
                self._consuming = False
                # Only where a `stop` has already been asked for and deferred
                # to this run. A run that ended on its own stop key is still
                # owed a `stop` by its caller, and closing the session early
                # here would take the context away from anything that reads the
                # recording afterwards; a run that never claimed the context
                # (a stop that beat it to admission) must not close it twice.
                mine = was_consuming and self._stopping
            if mine:
                self._close_context()
        if self._worst_lag > _LAG_WARN_SECONDS:
            self.recording.environment.notes.append(
                _lag_note(self._worst_lag, self._stop_pressed_at())
            )
        # Only `win32` has this (see `backends/win32.py`), and asking by
        # attribute rather than by backend name is the same shape the injected
        # keys take: a backend that cannot see the failure simply has no answer
        # to give, and one that can says how much went missing.
        gap = getattr(self._backend, "hook_lost_seconds", None)
        if isinstance(gap, float):
            self.recording.environment.notes.append(_hook_lost_note(gap))
        missed = getattr(self._backend, "missed_events", 0)
        if isinstance(missed, int) and missed:
            self.recording.environment.notes.append(
                f"{missed} input event(s) could not be read and are missing from "
                f"this recording (the first failed with "
                f"{getattr(self._backend, 'missed_reason', '')})"
            )
        if self._injected_keys or self._injected_text_keys:
            # Both halves, because an auto-typed password is *only* the half
            # this recorder deliberately did not keep by name -- a note that
            # fired on the keep-awake case and stayed silent on the one that
            # put a whole injected text run in the script would have the
            # priority backwards.
            self.recording.environment.notes.append(
                _injected_note(self._injected_keys, self._injected_text_keys)
            )
        if self._excluded_events:
            # The sanctioned exception to "marked, never dropped": the events
            # are gone on purpose, so the note names how many and under which
            # patterns -- never which windows actually matched, which would
            # put the excluded titles back into the file.
            patterns = ", ".join(repr(p) for p in self.settings.exclude_windows)
            self.recording.environment.notes.append(
                f"{self._excluded_events} event(s) were withheld from this "
                f"recording because their window matched exclude_windows "
                f"({patterns})"
            )
        self._collect_warnings()
        return self.recording

    def _consume_the_stream(self) -> bool:
        """Work through live events until the stream ends. True if interrupted.

        A `KeyboardInterrupt` is the interrupt where signals raise (Windows,
        macOS); `abandon_tail` is the second interrupt where they do not (X11,
        see `cooperative_interrupts`), checked between events so it can never
        land inside a request.

        A capture backend that *fails mid-recording* ends the stream here
        rather than propagating. The alternative loses everything: nothing
        above `run()` catches it -- the command line's own handler wraps
        `start()`, and `main()` catches only `ConfigError` and `ValueError`
        -- so an hour of recording would be discarded as a traceback. What
        was captured before the failure is a real recording and worth
        keeping, and the note says why it stops where it does. The win32
        backend is what made this reachable: a failure in its message pump
        now arrives on its event queue instead of ending the stream
        silently. Whatever the backend had already queued behind that
        failure is drained the same way an interrupted run's tail is, so
        a burst of events delivered just before the failure is not lost
        along with it.
        """
        assert self._backend is not None
        try:
            for raw in self._backend.events():
                if self._absorb(raw):
                    break
                if self._abandon_tail:
                    self.recording.environment.notes.append(
                        "interrupted a second time while working through the "
                        "backlog, so the end of this recording is missing"
                    )
                    break
        except KeyboardInterrupt:
            return True
        except CaptureUnavailable as exc:
            self.recording.environment.notes.append(
                f"capture failed while recording and this recording stops "
                f"where that happened: {exc}"
            )
            self._collect_the_tail()
        return False

    def _collect_the_tail(self) -> None:
        """Sort in what capture had already delivered when the run was interrupted.

        Nothing has been consumed since the interrupt, so the backend's queue is
        the only copy of it. An interrupted run is one the user was still making,
        so its tail belongs in the recording -- and sorting it in the same way as
        live input means a stop press that could not be answered while the
        recorder was behind still ends the run, instead of landing in the script
        as a hundred keystrokes.

        Working through it costs what consuming anything costs, which on a
        recording that fell behind is the very thing that made the tail long --
        so this is a wait someone will try to cut short. A second interrupt does:
        the recording is worth more than the rest of its tail, and losing the
        whole run to an interrupt raised while saving it is the worst way for it
        to end. It is kept as it stands, and says so.

        A backend with no `drain` has no tail to give. The protocol asks for one,
        but nothing a backend leaves out should cost the recording.
        """
        drain = getattr(self._backend, "drain", None)
        if drain is None:
            return
        try:
            for raw in drain():
                if self._absorb(raw):
                    break
        except KeyboardInterrupt:
            self.recording.environment.notes.append(
                "interrupted a second time while collecting what capture had "
                "already delivered, so the end of this recording is missing"
            )

    @property
    def cooperative_interrupts(self) -> bool:
        """Whether an interrupt must stop capture rather than raise into `run`.

        Read off the backend's own `needs_cooperative_stop` -- a property of
        its consumer, declared where that consumer lives, by attribute
        rather than by backend *name* the way `pending`/`stop_pressed_at`
        already are. The name comparison this replaces meant any future
        backend sharing the fragility (a second X-based capture, a renamed
        xrecord, a D-Bus-pumping one with per-call connection state)
        silently got raise-style interrupts and reproduced the measured
        hang: an exception delivered asynchronously to the consuming thread
        lands wherever it happens to be, and on a recording that has fallen
        behind that is almost always inside a python-xlib request --
        per-connection bookkeeping it does not protect, so the connection
        believes another thread is still receiving and the tail collection
        that reuses it spins forever (a recording that would not stop 90
        seconds after SIGTERM). Where this is True a signal asks for a stop
        the way the stop key does, from another thread, and `run` finishes
        normally.
        """
        return bool(getattr(self._backend, "needs_cooperative_stop", False))

    def abandon_tail(self) -> None:
        """Stop working through the backlog, keeping the recording as it stands.

        What a second interrupt means where `cooperative_interrupts` is true:
        the first asked for a stop, which waits for everything capture had
        already delivered; this gives up on the rest. Checked between events,
        never mid-request.
        """
        self._abandon_tail = True

    @property
    def unstopped_presses(self) -> int:
        """Stop-key presses that were recorded rather than ending the recording.

        Worth telling the user about afterwards. Pressing Escape once when two
        are needed does nothing visible, so the natural response is to press it
        again -- and the first press, having been handed on, is now a keystroke
        in their script. That is the right default (it keeps "press Escape to
        close the dialog" recordable) but it surprises people exactly once, and
        a line at the end costs nothing.
        """
        return self._stop_key.passed

    def _stop_pressed_at(self) -> float | None:
        """When the backend's own stop recognition ended the stream, if it did.

        Read off the backend rather than tracked here, because on a recording
        that fell behind, the press that ended it was *consumed* long after it
        was made -- so what capture saw is the only honest answer about which
        way the run ended. `getattr` because a backend is free not to recognise
        the chord itself, in which case this recogniser is what ends the run and
        the note has to read the other way round.
        """
        return getattr(self._backend, "stop_pressed_at", None)

    def _absorb(self, raw: Any) -> bool:
        """Sort one raw event in, live or collected. True means stop.

        The two sources of events differ only in where they came from, so they
        are sorted the same way: a stop press in the collected tail has to mean
        what it would have meant live, or an interrupted run would hand the
        application's escape presses to the script as keystrokes.
        """
        self._note_lag(raw)
        keep, stop = self._stop_sequence(raw)
        if not stop:
            self._consume(keep)
        return stop

    def _note_injected(self, raw: Any) -> None:
        """Count input that another process synthesised rather than a person.

        `RawEvent.injected` comes from `LLKHF_INJECTED`/`LLMHF_INJECTED`, which
        XRecord has no equivalent of -- Windows is telling this recorder
        something X11 structurally cannot. The backend already reads it, and
        until now it went no further than the raw log, which is off by default:
        so a keystroke no one pressed reached the generated script looking
        exactly like one that was.

        Not dropped, which is this package's rule about everything it saw --
        marked. A real case: a keep-awake script sending `{F15}` once a minute
        put a `gui.tap_key("F15")` in the middle of a recording of the Run
        dialog, and nothing in the script or its notes said where it came from.
        Counting keystrokes only, deliberately: an injected *pointer* move is
        what a screen-sharing or remote-control tool does constantly, and a
        note firing on every recording made over RDP would be noise rather
        than a finding.

        A press that produced text is counted and not kept, which is what
        stops the note becoming the leak the redaction just prevented: the
        other thing injection means is a password manager's auto-type, and
        there the keysyms *are* the secret, one character per keystroke. The
        backend's own `text` is what decides, because a key name cannot be
        trusted to tell: X11 names punctuation `comma`, `period`, `minus`,
        `space` -- multi-character names that are characters all the same.

        This is the only test that closes that hole, and `_injected_note`'s own
        is deliberately weaker rather than the same line drawn twice -- it
        withholds a single character and a `U+XXXX` form and would still name
        `comma`. That matters only for a backend that marks a press injected
        without filling `text` in, which none does: `injected` is win32's alone
        and win32 always fills it. See `_injected_note` for what a new capture
        source owes this note before setting the flag.
        """
        if getattr(raw, "injected", False) and getattr(raw, "kind", "") == "key_press":
            if getattr(raw, "text", ""):
                self._injected_text_keys += 1
            else:
                self._injected_keys.append(getattr(raw, "keysym", "") or "?")

    def _pending_events(self) -> list[Any] | None:
        """What capture holds that has not been consumed, or None if it cannot say.

        None is not "nothing": a backend with no way to look at its queue gives
        the analyzer no basis for trusting a late focus read, and it must be
        told that rather than that the coast is clear.
        """
        pending = getattr(self._backend, "pending", None)
        return pending() if callable(pending) else None

    def _lag_of(self, raw: Any) -> float:
        """Seconds between an event being captured and being consumed."""
        now = _now()
        return max(0.0, now - getattr(raw, "timestamp", now))

    def _note_lag(self, raw: Any) -> None:
        """Notice when consumption has fallen behind the input it is consuming.

        Capture stamps every event with the same monotonic clock, so the age of
        the event in hand *is* the backlog: the recording is that far behind
        the hand that made it. Worth knowing live, because the stop key cannot
        be answered from behind a backlog, and worth keeping afterwards,
        because whatever is still queued when the run ends is lost.
        """
        now = _now()
        lag = now - getattr(raw, "timestamp", now)
        if lag <= _LAG_WARN_SECONDS:
            return
        self._worst_lag = max(self._worst_lag, lag)
        if self.on_lag is None or now - self._lag_reported_at < _LAG_REPORT_INTERVAL:
            return
        self._lag_reported_at = now
        self.on_lag(lag)

    def _consume(self, raws: list[Any]) -> None:
        """Record and normalize raw events that are known not to be the stop key."""
        if self._normalizer is None:
            return
        for raw in raws:
            # Counted here, where a raw event actually enters the recording,
            # and not when it arrives: a press that completes the stop chord
            # is absorbed but never consumed, and the note says these keys
            # are *in the script*. Held presses handed on by
            # `StopKey.release()` come through here too, so they count once
            # they are really recorded.
            self._note_injected(raw)
            if self.settings.record_raw:
                self.recording.raw.append(raw.to_dict())
            for event in self._normalizer.feed(raw):
                if not self._add(event):
                    continue
                if self.on_check is not None and isinstance(event, Assertion):
                    self.on_check(event)

    def _add(self, event: Event) -> bool:
        """Add one normalized event, unless its window is excluded.

        The single gate every normalized event passes on its way into the
        recording -- `_consume` for the live stream and `run` for what the
        normalizer flushes at the end -- so `exclude_windows` cannot be
        bypassed by one of the two paths forgetting to check. Returns whether
        the event was kept, so `_consume` does not announce a check that was
        just withheld.
        """
        if excluded(event, self.settings.exclude_windows):
            self._excluded_events += 1
            return False
        self.recording.add(event)
        return True

    def _collect_warnings(self) -> None:
        """Carry what the resolver and the backend learned into the notes.

        Collected again at the end, not only at `start`. The resolver's most
        useful warnings are the ones it can only raise once it has been asked
        about a real point -- a toolkit whose hit-testing does not agree with
        its own extents, an element from a process no window on this display
        owns -- and those all happen after the environment block was built.

        A capture backend's are the same kind of fact and later still: the
        kernel dropping events under load, a device that could not be opened.
        Duck-typed, like `drain` is, because `notes` is not in the
        `CaptureBackend` protocol -- a backend with nothing to admit to says
        nothing, and must not have to carry an empty list to stay valid.

        Under `_notes_lock`, because two callers can overlap: `run()`
        collects at its own tail while `stop()` -- another thread, by
        design -- collects after the backend shuts down, and the
        check-then-append merge below is not atomic, so the overlap wrote
        the same note into the saved recording twice.
        """
        with self._notes_lock:
            notes = self.recording.environment.notes
            from_backend = getattr(self._backend, "notes", None)
            if from_backend:
                notes.extend(n for n in from_backend if n not in notes)
            if not isinstance(self._resolver, DesktopResolver):
                return
            notes.extend(w for w in self._resolver.warnings if w not in notes)

    def _stop_sequence(self, raw: Any) -> tuple[list[Any], bool]:
        """Sort one raw event into what to record and whether to stop.

        A recorder that can only be stopped from its own terminal is a
        recorder you cannot stop while driving another application full
        screen, which is most of the time. So the stop key is read here,
        before normalization, and swallowed.

        The state machine itself is `StopKey.feed`, which the capture backend
        runs over the same stream -- see `stopkey`. The default is Escape
        pressed twice, and what that needs beyond matching a keysym is there:
        a single Escape belongs to the application being recorded, so presses
        are held until the run either completes -- and the recording ends,
        discarding them -- or is broken, at which point they are handed on in
        order and recorded like any other key. That is what keeps "press Escape
        to close the dialog" recordable while Escape is also what stops the
        recording. Nothing is held across the end of the stream: `run` releases
        whatever is pending before finishing.

        What lives here is what the answer means for a *recording*, and the one
        thing a stream cannot know: that a press which registered but did not
        complete the run is worth saying out loud, because a single Escape has
        no visible effect and silence reads as the key not working.
        """
        outcome = self._stop_key.feed(raw)
        if outcome.registered:
            self._report_stop_progress()
        return (outcome.record, outcome.stop)

    def _report_stop_progress(self) -> None:
        """Tell `on_stop_progress` how many stop-key presses have registered.

        Only on a press, and never on the one that completes the run: what
        someone waiting to see whether their press was seen wants counted is
        presses, not the release in between them -- and a completed run needs no
        line, because the recording ending is the line.
        """
        if self.on_stop_progress is None:
            return
        needed = max(1, self.settings.stop_key_presses)
        self.on_stop_progress(self._stop_key.pending_presses, needed)

    def stop(self) -> None:
        """Stop capture, and close what `start` opened once `run` is done with it.

        Capture stops immediately -- that is what ending a recording means, and
        what the stop key, the command line's interrupt and any watchdog are
        asking for. The *context* behind it does not, while `run` is still
        consuming: resolving a click to its window and its element is a
        question asked of that pyguitest session at consume time, not at
        capture time, so closing it out from under a consumer that has fallen
        behind silently strips the window and the element off every event still
        in hand. `run` closes it instead when it has finished, and this closes
        it here when there is no run to wait for -- `start`'s own failure path
        being the case that needs that.
        """
        with self._lifecycle:
            if self._stopping:
                return
            self._stopping = True
            # Decided here, while the flags cannot move: a run that is
            # consuming closes the context itself when it is done, and if
            # there is no such run this call owns it.
            mine = not self._consuming
        if self._backend is not None:
            self._backend.stop()
            # Collected *again*, after the backend has shut down. A capture
            # backend's most important note is the one it can only write
            # during teardown -- `WaylandCaptureBackend.stop()` adds its
            # reader-still-alive timeout there, which is the note that says
            # the recording may have lost events. `run()` collects notes at
            # its own end, and the CLI calls this afterwards, so that one
            # note never reached the saved session or the generated script:
            # the single warning most worth having was the one guaranteed to
            # be missing.
            self._collect_warnings()
        if mine:
            self._close_context()

    def _close_context(self) -> None:
        """Close the resolver and the pyguitest session behind it.

        Split out of `stop` because two paths reach it: `stop` itself where no
        run is in flight, and `run` once its last event has been consumed.
        Idempotent, since both can happen for one recording.
        """
        self._resolver.close()
        if self._effect_log is not None:
            # After the resolver, since a consumer still catching up may ask it
            # to name one last click; best effort, like the session below.
            with contextlib.suppress(Exception):
                self._effect_log.stop()
            self._effect_log = None
        if self._session is not None:
            # Teardown is best effort: a backend that already lost its
            # connection must not stop the recording being saved.
            with contextlib.suppress(Exception):
                self._session.close()
            self._session = None

    # -- setup ---------------------------------------------------------------

    def _backend_name(self) -> str:
        """The capture backend this recording is about, however far along it is.

        Three sources, most authoritative first: a built backend knows its own
        name; a probe may have been told the name it will build
        (`_planned_backend`); and failing both, the static answer the settings
        can give without probing. The middle one exists because `--doctor`
        used to describe `x11 + atspi` while a recording on the same session
        would use the compositor backend and `atspi` -- its own docstring
        promises the opposite, that it takes "the same code path `start()`
        takes rather than a lighter imitation of it". Reported by CodeRabbit
        on PR #84.
        """
        return (
            getattr(self._backend, "name", "")
            or self._planned_backend
            or selected_backend_name(self.settings)
        )

    def _on_windows(self) -> bool:
        """Whether what is being recorded is a native Windows desktop.

        From the backend, not from the host -- see `_windows_desktop` -- and
        asked by everything that has to describe or interpret the recording in
        one platform's terms. Before there is a backend, which is
        `probe_context`'s case (it opens the context a recording *would* use
        without starting capture), the settings answer instead, through the
        same selection rules `choose_backend` applies.
        """
        name = self._backend_name()
        return _windows_desktop(name)

    def _on_macos(self) -> bool:
        """Whether what is being recorded is a Mac's own desktop.

        The same rule as `_on_windows`, from the same place: the capture
        backend decides, and the settings answer only where there is no backend
        yet. A Mac recording through `xrecord` is X11's to describe -- XQuartz
        is a display like any other -- and a Windows process is never macOS.
        """
        name = self._backend_name()
        return _macos_desktop(name)

    def _on_wayland(self) -> bool:
        """Whether what is being recorded is a native Wayland desktop.

        The same rule as `_on_windows`: the capture backend decides, and the
        settings answer only where there is no backend yet. The evdev backend
        records the compositor's own screen space, which is what makes the
        context pair below the right one for it.
        """
        name = self._backend_name()
        return name in ("wayland", "wayland-evdev")

    def _context_backends(self) -> tuple[str, ...]:
        """The pyguitest backends that answer "which window, which element".

        Named per platform rather than probed, because the *pair* is what has
        to compose: the window half must answer in the same coordinate space
        the capture backend reports, and the element half must be the one this
        desktop actually publishes to. On Windows that is `win32` + `uia`;
        everywhere else `x11` + `atspi`. Window first in both, so it keeps
        every window capability when the element backend joins it.

        **macOS names one, not two.** There is no second half to compose there:
        pyguitest's `macos` backend serves the window list and the Accessibility
        elements both, out of the same frameworks, and the backend that injects
        input on a Mac (`macquartz`) is the capture half's counterpart rather
        than something the resolver asks questions of. Asking for it twice, once
        per half, would also be a session composed of the same backend with
        itself. Which half is *wanted* still decides whether anything is opened
        at all, so switching both off asks for no session -- see
        `settings.window_context`.

        Which of these is asked of the capture backend rather than of the
        host -- see `_on_windows` and `_on_macos`. On a Windows machine running
        Xming, VcXsrv or WSLg with `backend = "xrecord"`, the host answers
        Windows while the recording is of an X server: `win32` for the window
        half would ask pyguitest about a native desktop none of whose windows
        are in the recording, and `uia` for the element half would ask a bus the
        X11 clients in it never publish to.

        `macos` on an untrusted process is not an error and not this method's
        business: the backend builds and lists windows without the Accessibility
        grant, and the element half then reports itself missing -- which
        `DesktopResolver` turns into a note naming the grant.
        """
        if self._on_macos():
            asked = self.settings.window_context or self.settings.element_context
            return ("macos",) if asked else ()
        if self._on_windows():
            window, element = "win32", "uia"
        elif self._on_wayland():
            # A native-Wayland recording cannot be asked about through `x11`
            # (it cannot drive the session at all). The compositor's own window
            # tier answers in the same screen space the evdev backend's
            # coordinates are scaled to -- and is what places AT-SPI's
            # window-relative rectangles onto the screen, which is what lets a
            # click be named by coordinate here at all (see `_live_at`). Which
            # backend that is depends on the compositor; `_wayland_window_backend`
            # picks it.
            window, element = self._wayland_window_backend(), "atspi"
        else:
            window, element = "x11", "atspi"
        wanted = []
        if self.settings.window_context:
            wanted.append(window)
        if self.settings.element_context:
            wanted.append(element)
        # Only for a native-Wayland recording. An `xrecord` recording of a
        # private X display on a KWin box would otherwise pick up `kscreen`
        # too -- `_screen_info_members` reads the *ambient* compositor, while
        # `_connect` composes under that display's scoped environment, where
        # a named backend that cannot build takes the whole composition down
        # to a single member and costs the recording its element context.
        # The scale that member exists to supply is only consumed by the
        # evdev backend anyway.
        #
        # `wanted` non-empty is part of the condition and stated here rather
        # than inside: with both context settings off nothing is opened at
        # all, and naming a lone member would open a session to answer a
        # question `_wire_capture_scale` is not going to ask.
        if wanted and self._on_wayland():
            wanted.extend(self._screen_info_members())
        return tuple(wanted)

    def _screen_info_members(self) -> list[str]:
        """A SCREEN_INFO provider to add, where this compositor needs one named.

        `_wire_capture_scale` needs the compositor's scale factor, and the only
        thing that can answer is a pyguitest session with SCREEN_INFO. Most
        compositors already bring one in the members above: `gnomeshell` has
        it on Mutter, and the `windows` group has it on the wlroots
        compositors and COSMIC.

        KWin is the exception, and the reason is the same one that makes
        `_wayland_window_backend` name Mutter's backend directly: `kdotool`,
        the window member there, reports no outputs and declines the
        capability, so a `kdotool+atspi` session cannot be asked about screens
        at all. pyguitest 0.30.0 added `kscreen` as a separate member for
        exactly that gap, so it is named here when it is there to name.

        Both conditions the backend's own factory checks are checked here too
        -- the compositor, and whether the tool exists -- rather than naming it
        hopefully: a *named* backend that cannot build fails the whole
        composition, where the session is otherwise allowed to fall back to
        one half or the other.

        Whether any session is being opened at all is the caller's condition,
        not a parameter here: this reads the compositor and the tool, and
        nothing about it depends on which other members were chosen.
        """
        try:
            import pyguitest
            from pyguitest.backends.kscreen import available as kscreen_available
            from pyguitest.session import Compositor

            if pyguitest.detect().compositor is not Compositor.KWIN:
                return []
            if not kscreen_available():
                return []
        except Exception:  # noqa: BLE001 - detection is best-effort, as above
            return []
        return ["kscreen"]

    def _wayland_window_backend(self) -> str:
        """The pyguitest window backend for the compositor being recorded.

        `windows` is pyguitest's compositor-window *group* -- kdotool on KWin,
        the IPC backends on wlroots, the protocol on COSMIC -- but it does not
        cover Mutter, whose window tier is the GNOME Shell extension, a backend
        named in its own right (`gnomeshell`) rather than one the group selects.
        So name that one directly on Mutter: asking for `windows` there fails to
        compose with `atspi`, the session falls back to one half or the other,
        and with it goes the window geometry that places AT-SPI's
        window-relative rectangles -- every click then stranded on a bare
        coordinate. Any detection failure keeps the group, which is right
        everywhere the group does apply.
        """
        try:
            import pyguitest
            from pyguitest.session import Compositor

            if pyguitest.detect().compositor is Compositor.MUTTER:
                return "gnomeshell"
        except Exception:  # noqa: BLE001 - detection is best-effort here
            pass
        return "windows"

    def _session_locator(self, display: str) -> str:
        """Where the session was looked for, in this platform's own terms.

        `$DISPLAY` is an X11 idea and names nothing on a native Windows
        desktop, where the session is the desktop this process is attached to
        -- so a Windows recording used to carry "no pyguitest session on
        $DISPLAY" into every generated script and session file, sending a
        reader after a variable their machine does not have. A Mac is the same
        sentence for the same reason and was the same bug one platform over:
        the Accessibility API answers about the machine's own desktop and no
        variable names it. The other way round, an `xrecord` recording made *on*
        Windows or on a Mac (Xming, VcXsrv, WSLg, XQuartz) is of an X display
        and says so, which is the whole reason this asks the backend rather
        than the host.
        """
        if self._on_windows() or self._on_macos():
            return "for this desktop"
        return f"on {display or '$DISPLAY'}"

    def _open_session(self, display: str, notes: list[str]) -> Any:
        """Open the pyguitest session the resolver asks its questions of.

        The backends are named rather than left to selection. `x11` is the
        only one scoped to a display at all: a compositor backend answers
        over D-Bus and knows nothing about which X server is being recorded,
        so on a Wayland desktop a plain `connect()` returns the
        *compositor's* window list -- observed here, recording a private Xvfb
        and resolving every click onto the editor this was written in. The
        failure is silent and total: every coordinate comes out relative to
        another desktop's window, and the generated script validates clean.

        It is also the right answer where nothing is leaking. XRecord sees X
        clients, so the window list has to be the X server's: a compositor
        lists native Wayland toplevels that can never appear in a recording,
        and reports geometry in scaled logical coordinates that do not match
        the root coordinates XRecord reports.

        `atspi` joins it for elements, second so that x11 keeps every window
        capability. Composing the two is what lets one session answer both
        halves of a click; naming a backend that cannot build raises rather
        than being skipped, which is why the shorter lists are tried after.

        **Windows names its own pair**, and every sentence above is about the
        other platform. `win32` is the window half there and `uia` the element
        half -- the same split, through the backends that exist on it. Asking
        for `x11`/`atspi` on Windows cannot succeed: there is no X server for
        the first and no accessibility bus for the second, so the session
        never opened and every click in a Windows recording came out as a bare
        screen coordinate with no window and no element. Confirmed on a real
        Windows 11 recording before this was fixed -- thirteen events, every
        one of them `window: null, element: null`, which is the recorder
        losing the thing it exists to do.

        **macOS names one backend for both halves**, where the other platforms
        name a pair -- see `_context_backends` for why there is no second half
        there. Before that, a Mac recording asked for `x11` + `atspi` like any
        other non-Windows host: no X server and no accessibility bus on a Mac,
        so the session never opened, and the note it left blamed `$DISPLAY` --
        a variable a Mac does not have, next to machinery it does not have
        either. Confirmed live on macOS 26.7 before the fix. Both halves are
        genuinely served by one backend here, so this is a name change and not
        a reduction: `macos` answers `WINDOW_AT_POINT` and `ELEMENT_GEOMETRY`
        from the same session, and without the Accessibility grant the element
        half is the only part that goes missing.
        """
        wanted = list(self._context_backends())
        if not wanted:
            return None
        # The native-Wayland context pair ("windows" + "atspi") connects to
        # the compositor and the session's accessibility bus, both of which
        # live in the ambient environment -- scoping it for an X display
        # stripped WAYLAND_DISPLAY and the connect failed on every compositor
        # ("backend 'windows'/'atspi' cannot drive this session", seen live on
        # KWin and COSMIC), degrading every recording to bare coordinates.
        # Every other backend keeps the X-scoped view for the reasons above.
        scoped = dict(os.environ) if self._on_wayland() else scoped_environment(display)
        session, failure = self._connect(wanted, scoped)
        if session is None:
            notes.append(
                f"window and element context off: no pyguitest session "
                f"{self._session_locator(display)} ({failure}); clicks will "
                "carry bare coordinates"
            )
            return None
        if failure is not None:
            notes.append(
                f"opened a smaller context than asked for: connecting "
                f"{' + '.join(wanted)} failed ({type(failure).__name__}: {failure}), "
                "so only part of it is in use -- clicks may lose their element "
                "names. It has been seen to come and go between runs, so "
                "recording again is worth trying"
            )
        if self.settings.window_context and not _lists_windows(session):
            notes.append(
                "window context off: the session that opened lists no windows; "
                "clicks will carry absolute coordinates and no window"
            )
        if not self.settings.element_context and self.settings.locators == "element":
            notes.append(
                "element context off: element_context is disabled, so every "
                "click and text entry will render with a bare coordinate "
                "instead of a named locator, even though locators is "
                '"element" (the default)'
            )
        return session

    def _connect(
        self, wanted: list[str], scoped: dict[str, str]
    ) -> tuple[Any, Exception | None]:
        """Compose `wanted`, then each name alone, returning the first session.

        A recording is worth making with whichever half opened: element
        resolution without window context still names buttons, and window
        context without elements still gives window-relative coordinates.
        The resolver says in the recording's notes which one it lost.

        Returns the session and the failure that came *before* it, if any: the
        error of the first attempt, which is the composed list whenever there
        is more than one name, or None when that attempt worked. With no
        session at all it is the last failure. The first failure is the one
        worth keeping, and not that of whichever singleton failed just before
        the one that opened: the note built from it says the composed list
        failed, so it has to be the composed list's own error. A session that
        opens with less than was asked for is otherwise indistinguishable from
        one that was never going to have more, and the reason is the only clue
        to a drop-out that comes and goes.
        """
        import pyguitest

        failure: Exception | None = None
        first_failure: Exception | None = None
        # The display goes through the environment rather than
        # `backend_options`: pyguitest's x11 factory takes only the
        # environment, so `display_name` -- which `X11Backend.__init__` does
        # accept -- is a TypeError from `connect`. The backends open
        # `$DISPLAY`, so setting it around the call is what reaches them.
        with _environment(scoped):
            for names in ([wanted] if len(wanted) > 1 else []) + [[n] for n in wanted]:
                try:
                    return (
                        pyguitest.connect(
                            backend=names, environment=pyguitest.detect(scoped)
                        ),
                        first_failure,
                    )
                except Exception as exc:  # noqa: BLE001 - context is optional
                    if first_failure is None:
                        first_failure = exc
                    failure = exc
        return (None, failure)

    def _open_resolver(self) -> ContextResolver:
        """Build the resolver matching the settings and what actually opened."""
        if self._session is None:
            return NullResolver()
        return self._open_resolver_for(self._session)

    def _open_resolver_for(self, session: Any) -> DesktopResolver:
        """Build the resolver for one session, so a probe can build the same one.

        The recording's own platform goes with it: the resolver corroborates a
        pid mismatch differently on Windows than on X11 (`is_windows`, which
        reads the host), and an `xrecord` recording made on a Windows machine
        is X11's to interpret. macOS travels the same way and for the same
        reason -- `macos` phrases its notes about the Accessibility API, and an
        XQuartz recording on a Mac is X11's either way. See `_on_windows` and
        `_on_macos`.
        """
        return DesktopResolver(
            session=session,
            elements=self.settings.element_context,
            resolve_windows=self.settings.window_context,
            windows=self._on_windows(),
            macos=self._on_macos(),
            wayland=self._on_wayland(),
        )

    def _normalizer_options(self) -> NormalizerOptions:
        """Translate settings into the analyzer's thresholds."""
        return NormalizerOptions(
            motion_threshold=self.settings.motion_threshold,
            click_interval=self.settings.click_interval,
            double_click_interval=self.settings.double_click_interval,
            text_idle=self.settings.text_idle,
            pause_threshold=self.settings.pause_threshold,
            record_motion=self.settings.record_motion,
            hover_threshold=self.settings.hover_threshold,
            sensitive=self.settings.sensitive,
            check_key=self.settings.check_key,
        )


def _lists_windows(session: Any) -> bool:
    """Whether this session can say which window a point is in."""
    try:
        return "WINDOW_LIST" in {c.name for c in session.capabilities}
    except Exception:  # noqa: BLE001 - anything unreadable is a no
        return False


@contextlib.contextmanager
def _environment(values: dict[str, str]) -> Iterator[None]:
    """Run a block with `os.environ` replaced, then put it back.

    Backends open their own connections from the environment, so detecting
    against one mapping and connecting under another would pin the selection
    to the right display and the connection to the wrong one.
    """
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update(values)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


_DESKTOP_NAME_VARIABLES = (
    "XDG_CURRENT_DESKTOP",
    "XDG_SESSION_DESKTOP",
    "DESKTOP_SESSION",
)
"""What pyguitest's own `_desktop_name`/`_compositor` read to name a session.

Scoped out below whenever `display` is not the ambient one, because unlike
`DISPLAY` and `WAYLAND_DISPLAY` there is no override to put a correct value in
their place -- unlike an XWayland server, a private Xvfb cannot be asked which
desktop environment it belongs to, because it does not belong to one."""


def _same_display(a: str, b: str) -> bool:
    """Whether two X display strings name the same server.

    A bare string comparison treats `:0` and `:0.0` as different displays,
    though they are the same one: a display string is `[host]:server[.screen]`,
    and an omitted screen number means screen 0, the same server X itself
    treats them as. Found the gap by inspection rather than live -- a user
    recording their own ambient desktop with `--display :0` while `$DISPLAY`
    reads `:0.0` (or the reverse) would otherwise have `scoped_environment`
    treat that display as foreign and strip the real desktop name from a
    recording that never left the machine it was made on.
    """
    if a == b:
        return True
    return a.removesuffix(".0") == b.removesuffix(".0")


def scoped_environment(display: str) -> dict[str, str]:
    """The environment as it looks from the display being recorded.

    `WAYLAND_DISPLAY` goes because a recording made through XRecord contains X
    clients and nothing else, so describing it as a Wayland session would put
    a compositor in the header of a recording that compositor never saw.

    The desktop-name variables go too, but only when `display` names a server
    other than the ambient `DISPLAY` -- found live, recording on a private
    Xvfb (`--display :99`) launched from this developer's own MATE session:
    `XDG_CURRENT_DESKTOP` is scoped to the *login session*, not to any one X
    display, so it survived into the scoped environment unchanged and
    `describe_environment` reported "Recorded on: x11 (other, MATE)" for a
    bare server with no window manager and nothing resembling MATE running on
    it at all. Left alone when `display` matches the ambient one, which is
    the ordinary case of recording the desktop you are sitting in front of,
    where those variables are exactly what they claim to be -- see
    `_same_display` for what "matches" means.
    """
    scoped = {k: v for k, v in os.environ.items() if k != "WAYLAND_DISPLAY"}
    if display and not _same_display(display, os.environ.get("DISPLAY", "")):
        for name in _DESKTOP_NAME_VARIABLES:
            scoped.pop(name, None)
    if display:
        scoped["DISPLAY"] = display
    return scoped


def _version() -> str:
    """This recorder's version, without importing the package eagerly."""
    from . import __version__

    return __version__


def _now() -> float:
    """The recording clock: `time.monotonic`, every backend's stamp domain.

    x11 and win32 stamp with it directly, macos documents that
    `CGEventGetTimestamp` is the same mach clock, and wayland rebases the
    kernel's CLOCK_REALTIME evdev stamps onto it at capture -- so an event's
    age (`_now() - event.timestamp`) is a real backlog measurement on all of
    them, which the lag notes and the analyzer's password focus-lag gate
    depend on.
    """
    return time.monotonic()
