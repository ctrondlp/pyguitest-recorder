"""Capture input on Wayland by reading evdev devices below the compositor.

The acquisition layer base.py's docstring anticipated. No Wayland client can
observe another client's input through the display server -- that is the tier-6
prohibition pyguitest will not cross, and it is why there is no "Wayland
XRecord". But the kernel's input devices sit *below* the compositor, and a
process in the `input` group can read `/dev/input/event*` directly: the same
device nodes, the same permission tier (`input` group / udev ACL), that
pyguitest's own uinput *replay* already requires. That makes this the one
capture path that works identically on every compositor because it does not go
through any of them -- run live on all five in the test fleet: GNOME/Mutter,
KWin, COSMIC, Hyprland and niri.

What it sees and does not:
- It sees every physical click, motion, scroll and key, as `RawEvent`s in the
  same vocabulary XRecord produces, so the existing normalizer consumes them
  unchanged.
- An absolute device (a tablet, or a VM's integration pointer) reports exact
  `x`/`y`, scaled through its own absinfo range to the size the desktop
  session reports for its one screen, or to the DRM connector's preferred mode
  where no session can say. A relative mouse reports deltas, so its position
  is tracked -- seeded from the screen centre (or the absolute device's
  current value), clamped to the screen -- and every click, scroll and motion
  is stamped through `_stamp()`, which prefers the true position from an
  attached `CursorSource` (the opt-in ScreenCast cursor stream,
  `screencast_cursor`) over the tracked one. Exact with an absolute device or
  the cursor stream; the bare delta track's seed is a guess whose offset from
  the real cursor never self-corrects, so on a relative-only session it can
  attribute a click to the wrong window -- the gap `screencast_cursor` exists
  to close. `start` says so in the recording's notes, once, the moment it
  commits to the tracked seed with no cursor source and no absolute device to
  correct it (`_has_untracked_relative_pointer`), rather than leaving a reader
  to notice only as a wrongly attributed click deep in the resolver's output.
- A spike measured on GNOME Wayland that AT-SPI emits no input events at all
  (focus/state changes only), which is why targeting is resolved separately
  and this backend is strictly the input stream.
- It admits to what it lost. The kernel drops events when its queue for this
  reader overruns and says so with SYN_DROPPED; the stream is then discarded
  to the end of the truncated packet, held keys are re-read from the device
  so nothing stays logically pressed, and the recording carries a note. A
  device that will not open is skipped with a note rather than failing the
  whole recording. Timestamps are asked of the kernel in the pipeline's own
  clock (`EVIOCSCLOCKID`) so no offset can go stale under them.

Keys are decoded through `libxkbcommon` (`_xkb.py`) under the layout the
`XKB_DEFAULT_*` variables name -- not the compositor's active keymap, and a
runtime layout switch is not tracked; an environment that exports none of them
decodes as the library's built-in default (US). Only where the library will
not load does translation fall back to the fixed US table in `_evdev_keysyms`
-- which is then the same limitation pyguitest's uinput replay carries. The
stop chord is not recognised here: `stop_pressed_at` stays None and the
consumer's own recogniser ends the recording, which base.py explicitly allows.
"""

from __future__ import annotations

import contextlib
import queue
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from types import ModuleType
from typing import TYPE_CHECKING, Any

from ._xkb import XkbTranslator
from .base import CaptureUnavailable, RawEvent, drain_from, pending_from

if TYPE_CHECKING:
    from ._screencast import CursorSource

# NB: `_evdev_keysyms` is imported lazily (in `_decode_key`), not here: it does
# `from evdev import ecodes` at module scope, so importing it at the top would
# make `import ...backends.wayland` raise a bare ImportError when python-evdev
# is absent -- defeating the clean `CaptureUnavailable` that `_evdev()` raises
# for exactly that case (a pure-Wayland box without the `[wayland]` extra).

__all__ = ["WaylandCaptureBackend", "available", "pick_devices"]

# evdev button code -> X button number (the convention XRecord/detail uses).
_BUTTONS = {
    0x110: 1,
    0x112: 2,
    0x111: 3,
    0x113: 8,
    0x114: 9,
}  # LEFT MIDDLE RIGHT SIDE EXTRA

_EVIOCSCLOCKID = 0x400445A0
"""`EVIOCSCLOCKID`: ask a device to stamp its events with another clock.

`_IOW('E', 0xa0, int)` expanded by hand -- `(1 << 30) | (4 << 16) |
(ord('E') << 8) | 0xa0` -- because Python has no `_IOW`. Correct for every
architecture using asm-generic's `ioctl.h`, which is every one this backend
runs on; an architecture that lays the bits out differently (alpha, mips,
powerpc, sparc) refuses the ioctl rather than acting on a wrong request
number, and `_clock_offset` is the fallback for exactly that.
"""


def _eviocgkey(size: int) -> int:
    """`EVIOCGKEY(size)`: read a device's whole key-state bitmap.

    `_IOC(_IOC_READ, 'E', 0x18, size)`, expanded for the same reason as
    `_EVIOCSCLOCKID`. The length is part of the request number, so this is a
    function where that is a constant.
    """
    return 0x80004518 | (size << 16)


class _SyntheticKey:
    """A key event this backend makes itself, closing a gap an overrun left.

    `_decode_key` reads only `code` and `value` off an event, so a resync
    needs no more of one than this -- and a named class keeps a fabricated
    event legible as such at the call site, which a tuple or a mock would not.
    """

    __slots__ = ("code", "value")

    def __init__(self, code: int, value: int) -> None:
        self.code, self.value = code, value


def _evdev() -> ModuleType:
    # Broad except, not just ImportError: FreeBSD ships a partial python-evdev
    # whose `ecodes` raises KeyError at import. Either way evdev is unusable
    # here, and the caller (choose_backend's auto fallback, available()) must
    # get a clean CaptureUnavailable -- not a raw KeyError crashing the doctor
    # on a BSD box with no X server to fall back from.
    try:
        import evdev  # noqa: PLC0415
    except Exception as exc:
        raise CaptureUnavailable(
            "python-evdev is not installed or not usable on this platform"
        ) from exc
    # Annotated rather than returned directly: CI's lint job runs mypy in an
    # environment without evdev installed, where the import resolves to Any
    # and a bare `return evdev` fails strict's no-any-return. An ignore or a
    # cast would be flagged as unused/redundant wherever evdev IS installed,
    # so the annotation is the one spelling that type-checks in both.
    module: ModuleType = evdev
    return module


def drm_screen_size() -> tuple[int, int] | None:
    """The preferred mode of the DRM connector driving the display, or None.

    A fallback, for when nothing better has said: `set_screen_size` is what
    carries the size the compositor is really running at. Read from sysfs
    because this backend deliberately has no display connection to ask: it is
    not an X client and must not become a Wayland client. The first line of a
    connector's `modes` is its *preferred* mode, and sysfs publishes no
    current one, so this is right only while the desktop runs at the
    monitor's preference. Measured on Hyprland at 1920x1080 on a connector
    preferring 1024x768: a click at (960, 132) was captured as (512, 94) and
    named the control above the one clicked. One screen is assumed;
    multi-monitor arithmetic is the DPI/multi-monitor matrix's territory, not
    guessed at here.

    The `enabled` flag cannot be trusted on every driver. Measured on a
    Fedora 44 KWin box running VMware's SVGA II
    adapter (`vmwgfx`): *every* connector there reports `enabled =
    disabled`, including `card0-Virtual-1`, which is the one actually
    driving the display and whose `modes` correctly reads `1280x800`. So the
    enabled-only filter answered None on a perfectly ordinary desktop -- and
    None is not a harmless "unknown" here. Everything positional is guarded
    on it: `_scale_abs` leaves an absolute device's raw absinfo values
    unscaled, `_flush` skips the delta track entirely, and the screen-centre
    seed in `start` cannot engage -- so `_stamp()` answered (0, 0) for every
    click, scroll and keystroke on that box, which is exactly the symptom
    the seed exists to prevent.

    Three passes, in order of how much each signal can be trusted, because no
    single one is reliable on every driver:

    1. `enabled` says so, and the connector publishes a mode. The original
       rule, so a machine whose flag is honest is answered exactly as before
       -- measured honest on Debian 13, Omarchy (vboxvideo), Pop!_OS/COSMIC,
       Ubuntu and a second vmwgfx box.
    2. `status` says `connected`, and it publishes a mode. This is what
       rescues the KWin/vmwgfx case above, and it is a far narrower guess
       than pass 3: measured on Debian and Omarchy, `status` tracks reality
       exactly (connected iff enabled iff publishing a mode).
    3. Any connector publishing a mode at all. Kept as a last resort in case
       a driver gets `status` wrong too, since answering None is the
       actively harmful outcome.

    Pass 3 is deliberately last rather than second, which an earlier version
    of this had wrong on the strength of "a disconnected connector's `modes`
    file is empty". Fedora 19 disproves that: all eight of its `Virtual-*`
    connectors publish `640x480` while only `Virtual-1` is enabled, so a
    mode-only rule picks whichever connector sorts first and is right there
    only by luck.
    """
    import glob  # noqa: PLC0415

    def read(path: str) -> str:
        try:
            with open(path) as fh:
                return fh.read().strip()
        except OSError:
            return ""

    def mode_of(node: str) -> tuple[int, int] | None:
        try:
            with open(node + "/modes") as fh:
                first = fh.readline().strip()
            width, height = first.split("x", 1)
            return int(width), int(height)
        except (OSError, ValueError):
            return None

    nodes = sorted(
        path[: -len("/enabled")] for path in glob.glob("/sys/class/drm/*/enabled")
    )
    # Annotated, because mypy reads a bare lambda in a typed context as an
    # untyped call.
    accepts: tuple[Callable[[str], bool], ...] = (
        lambda node: read(node + "/enabled") == "enabled",
        lambda node: read(node + "/status") == "connected",
        lambda _node: True,
    )
    for accept in accepts:
        for node in nodes:
            if not accept(node):
                continue
            size = mode_of(node)
            if size is not None:
                return size
    return None


def _qualifying_device(evdev: ModuleType, e: Any, path: str) -> Any | None:
    """Open `path` and hand back the device if it is a keyboard or pointer.

    The open-and-ioctl probe `pick_devices`, `_rescan` and the trustworthy-
    pointer check share -- each used to run its own copy, and two of them
    ran it *twice* per device (a sweep inside `pick_devices` and a reopen
    at the caller). The device comes back **open**, so a caller that wants
    to keep it (the rescan) registers the very handle the probe read,
    rather than paying a second open; a caller that only wanted the answer
    closes it. None for a device that is unreadable, vanished between the
    open and the ioctl (hotplug churn -- the rescan runs on the reader
    thread, where an escaped OSError would end capture for the rest of the
    run), or is neither a keyboard nor a pointer.
    """
    try:
        dev = evdev.InputDevice(path)
    except OSError:
        return None  # not readable -- wrong permissions or gone
    try:
        caps = dev.capabilities()
    except OSError:
        with contextlib.suppress(OSError):
            dev.close()
        return None
    if not _wants_device(e, caps):
        with contextlib.suppress(OSError):
            dev.close()
        return None
    return dev


def pick_devices() -> list[str]:
    """Paths of the readable keyboard and pointer devices, buttons excluded."""
    evdev = _evdev()
    from evdev import ecodes as e  # noqa: PLC0415

    chosen = []
    for path in evdev.list_devices():
        dev = _qualifying_device(evdev, e, path)
        if dev is None:
            continue
        chosen.append(path)
        with contextlib.suppress(OSError):
            dev.close()
    return chosen


def pointer_position_is_trustworthy() -> bool:
    """Whether a recording here would know where the pointer actually is.

    Asked *before* a backend is built, so that `auto` can decline to
    substitute this backend for xrecord where xrecord would report the real
    coordinate and this one would guess -- see
    `recorder._xrecord_would_be_a_phantom`. `_has_untracked_relative_pointer`
    asks the same question of a *running* backend in order to warn; this one
    asks it of the device set in order to choose, and the two must agree or
    `auto` would hand over a recording whose own note says its clicks may be
    attributed to the wrong window.

    True on exactly one condition: an absolute pointer re-stamps the shared
    position from its own reported value, so the position is read rather than
    tracked.

    **A keyboard-only device set is deliberately *not* the second way**,
    though the first version of this said it was -- "no pointer, so no click
    for a seeded position to mis-stamp" -- and that reasoning has a hole this
    very backend digs: `_RESCAN_SECONDS` picks up devices that appear *during*
    a recording, precisely so a mouse plugged in mid-session is captured. So a
    keyboard-only set is only keyboard-only until somebody plugs something in,
    after which the seeded position applies to real clicks, and
    `_has_untracked_relative_pointer` cannot even warn about it because it is
    evaluated once at `start`. A rule with a window that opens on an ordinary
    action is not a rule, so the answer is the simple one. Raised on PR #84.

    The cost is named rather than hidden: a machine with no pointing device at
    all now keeps xrecord on an XWayland session, so keystrokes delivered to
    native Wayland clients are not captured there. `--backend wayland` asks
    for the substitution outright, and a session with no X server at all
    reaches this backend anyway, by the other road.

    The absolute test mirrors `_learn_abs_range`'s own, including its
    touchpad exclusion: a touchpad reports ABS_X/Y but moves the cursor
    relatively, so `BTN_TOOL_FINGER` disqualifies it here exactly as it does
    there. A predicate that counted a touchpad as absolute would reintroduce
    the defect on the one device most likely to have it -- a laptop.

    Conservative on every uncertainty: a device that cannot be opened or read
    is skipped, and a set this cannot establish an absolute source for is
    untrustworthy rather than assumed fine.

    **Answers rather than raises, including where evdev is absent.** This is a
    predicate a selector consults, so the one thing it must not do is take
    `choose_backend` down on an environment it did not expect -- a missing
    python-evdev would otherwise escape as `CaptureUnavailable` from inside a
    question about pointers. In production the ordering makes that
    unreachable, since `available()` has already said evdev is importable, but
    a predicate whose safety depends on its caller's ordering is one refactor
    from a crash. CI found exactly that: its test environment has no evdev,
    and the gate raised there before this `except` existed.
    """
    try:
        evdev = _evdev()
        from evdev import ecodes as e  # noqa: PLC0415
    except Exception:  # noqa: BLE001 - see the docstring: answer, never raise
        return False

    has_absolute = False
    # One pass over the device nodes, ended at the first absolute pointer:
    # this used to iterate pick_devices() -- itself a full open-and-ioctl
    # sweep -- and then re-open every picked device for the same capability
    # reads, doubling a 10-30 node sweep to ~40-60 opens per backend
    # selection and per --doctor probe, and kept sweeping after the answer
    # was settled. The predicate below already requires pointer buttons, so
    # asking every node directly filters exactly as the picked set did.
    for path in evdev.list_devices():
        try:
            dev = evdev.InputDevice(path)
        except OSError:
            continue
        try:
            caps = dev.capabilities()
        except OSError:
            with contextlib.suppress(OSError):
                dev.close()
            continue
        keys = set(caps.get(e.EV_KEY, []))
        pointer_buttons = bool({e.BTN_LEFT, e.BTN_TOUCH} & keys)
        if pointer_buttons and e.BTN_TOOL_FINGER not in keys and e.EV_ABS in caps:
            absinfo = dict(caps[e.EV_ABS])
            ax, ay = absinfo.get(e.ABS_X), absinfo.get(e.ABS_Y)
            # Both axes carry a range, not just X. `_learn_abs_range`
            # registers a device only when each axis has one to scale by, so
            # a degenerate Y is a device this backend will not follow
            # absolutely -- counting it here would claim an absolute source
            # that nothing goes on to track.
            if (
                ax is not None
                and ay is not None
                and ax.max > ax.min
                and ay.max > ay.min
            ):
                has_absolute = True
        with contextlib.suppress(OSError):
            dev.close()
        if has_absolute:
            return True
    return has_absolute


def _wants_device(e: Any, caps: dict[Any, Any]) -> bool:
    """Whether a device's capabilities make it a keyboard or a pointer.

    A keyboard is recognised by `KEY_A`. A pointer must carry pointer
    *buttons* (BTN_LEFT/BTN_TOUCH) or relative pointer axes (REL_X/REL_Y, or
    a wheel). EV_ABS alone is deliberately NOT a pointer: gamepads expose ABS
    sticks and accelerometer nodes expose ABS axes, and treating those as
    pointers captured joystick noise as motion and -- worse -- let
    `_learn_abs_range` seed the pointer position from a stick's resting
    value.
    """
    keys = set(caps.get(e.EV_KEY, []))
    if e.KEY_A in keys:
        return True
    if {e.BTN_LEFT, e.BTN_TOUCH} & keys:
        return True
    rel = set(caps.get(e.EV_REL, []))
    return bool({e.REL_X, e.REL_Y, e.REL_WHEEL, e.REL_HWHEEL} & rel)


def available() -> bool:
    """Whether this machine can capture via evdev (devices readable now)."""
    return unavailable_reason() is None


def unavailable_reason() -> str | None:
    """Why this machine cannot capture via evdev, or None if it can.

    Two distinct failures kept apart, for the reason `win32.unavailable_reason`
    and `x11.unavailable_reason` keep theirs apart: they look identical from
    outside -- "the wayland backend is unavailable" -- and need opposite fixes.
    python-evdev being absent is `pip install 'pyguitest-recorder[wayland]'`;
    no readable device is a group membership or a udev ACL.

    Before this existed `available()` caught `CaptureUnavailable` and returned
    a bare False, which threw the distinction away, and the caller supplied the
    permissions sentence for both. So a user who had installed the package
    without its extra was told to grant machine-wide read access to every
    input device -- the most security-sensitive step in this tool, and the one
    the docs ask them to think hardest about -- when the actual fix was one
    pip command that needs no privilege at all.
    """
    try:
        _evdev()
    except CaptureUnavailable as exc:
        return (
            f"{exc} -- install the extra that provides it: "
            "pip install 'pyguitest-recorder[wayland]'"
        )
    try:
        if not pick_devices():
            return _NO_READABLE_DEVICE
    except CaptureUnavailable:
        return _NO_READABLE_DEVICE
    return None


_NO_READABLE_DEVICE = (
    "no readable evdev input device -- the wayland backend reads "
    "/dev/input/event*, which needs membership in the 'input' group or a udev "
    "ACL (the same access pyguitest's uinput replay needs)"
)


class WaylandCaptureBackend:
    """Capture raw input from evdev devices below the compositor."""

    name = "wayland-evdev"

    needs_cooperative_stop = False
    """The consumer here holds no per-call connection state an async
    exception can tear mid-request -- evdev reads happen on the reader
    thread, not the consumer -- so Ctrl-C may raise into `run` and the
    bounded `drain` below ends the recording at the interrupt."""

    def __init__(
        self,
        paths: Sequence[str] | None = None,
        screen_size: tuple[int, int] | None = None,
        screen: int = 0,
        cursor_source: CursorSource | None = None,
    ) -> None:
        """Capture `paths`, or auto-pick keyboard+pointer devices if None.

        `screen_size` is the pixel size absolute-device coordinates are scaled
        to; None takes what `set_screen_size` was told, or failing that asks
        the DRM connector at `start`. `screen` is the opaque tag carried on
        every event, the same meaning it has on every backend.

        `cursor_source`, when given, is the ScreenCast cursor reader (the
        `screencast_cursor` opt-in): it is started and stopped with this
        backend, and while it has a position every event is stamped with that
        true position instead of the delta-tracked one. None keeps the
        delta tracking, which is every case but a bare-metal relative mouse.
        """
        self._paths = list(paths) if paths is not None else None
        self._screen_size = screen_size
        self._screen = screen
        self._cursor = cursor_source
        self._cursor_stamped = False
        """Whether `_stamp` ever took a position from the cursor source.

        The fact `stop` needs that `start` cannot have: a spawned helper says
        nothing about consent, and the first position arrives -- or never
        does -- only while the recording runs. See the confidence note in
        `stop`."""
        self._untracked_pointer = False
        """`_has_untracked_relative_pointer`'s answer, kept from `start`.

        Re-asking at `stop` would query devices that are already closed."""
        self._confidence_noted = False
        """One pointer-confidence note per recording, whichever path adds it."""
        self._queue: queue.Queue[RawEvent | None] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._failure: Exception | None = None
        """The exception that ended the reader early, or None.

        Kept as the exception rather than a flag so a caller that wants the
        traceback has it (`__traceback__`), while `notes` carries the one
        line a reader of the recording needs. See `_run`.

        `Exception`, not `BaseException`, because that is all `_run` catches
        -- so this staying None means "no ordinary failure", which is a clean
        stop in every case that can actually arise here (a `KeyboardInterrupt`
        is delivered to the main thread, not to a daemon reader) but is not
        quite the same sentence.
        """
        self._devices: list[Any] = []
        self._abs_ranges: dict[int, tuple[int, int, int, int]] = {}
        self._padlike_fds: set[int] = set()
        self._touchpad = False
        """Fds whose ABS stream is not a screen position and must be ignored:
        a touchpad's pad-local finger coordinates, a gamepad's sticks, a
        sensor's axes. Their button events still decode normally."""
        self._pos: tuple[int, int] | None = None  # pointer position, if known
        # Compositor scale factor, 1.0 until `set_scale` is told otherwise.
        # The tracked position above stays physical; this converts on the way
        # out of `_stamp`. See `set_scale` for the measurement behind it.
        self._scale = 1.0
        self._clock_offset = 0.0
        """Added to a kernel timestamp to rebase it onto `time.monotonic`.

        Only for devices whose `EVIOCSCLOCKID` ioctl failed. Where it succeeds
        -- every ordinary Linux device -- the kernel stamps that device's
        events with CLOCK_MONOTONIC itself and no arithmetic is needed; see
        `_monotonic_fds`. Otherwise the stamps are CLOCK_REALTIME, while every
        other backend -- and the recorder's own `_now()`, which the analyzer's
        offsets, `--regenerate --from/--to` trimming and the capture-lag
        accounting (the password focus-lag gate included) are all measured
        against -- speaks `time.monotonic`.

        Asking the kernel is not merely tidier than this subtraction, which is
        why it is tried first. `start` captures the offset once, and a single
        offset does not survive NTP or an administrator stepping the realtime
        clock mid-recording: it *carries the step into the timeline* as a gap
        that never happened, where a gap is the one thing the analyzer reads
        as the user pausing. Recomputing it per event would trade that for a
        timeline that jitters by the drift between two clocks. Only being
        stamped in the pipeline's own clock avoids both. Stays 0.0 for the
        unit tests, which feed `_decode` fabricated timestamps directly.
        """
        self._monotonic_fds: set[int] = set()
        """Fds the kernel stamps with CLOCK_MONOTONIC, which `_clock_offset`
        must not be added to.

        An fd absent here takes the offset -- including the `None` the unit
        tests decode with, which is what keeps a fabricated timestamp
        answering to `_clock_offset` alone.
        """
        self._xkb: XkbTranslator | None = None
        self._held_shift = False  # fallback modifier state when xkb is absent
        self._pending: dict[int | None, dict[str, int]] = {}
        """Per device, the motion banked so far in the packet it is building.

        Per device because a packet belongs to one: it runs from that device's
        events to *that device's* SYN_REPORT, so a SYN_REPORT must never flush
        motion another device banked, and a SYN_DROPPED must never discard it.
        Shared, as this was, both were possible by construction.

        Reaching either from userspace turns out to be another matter, and the
        honest answer is that this is a latent trap rather than a bug anyone
        has seen: the input core buffers a device's events and force-emits a
        SYN_REPORT when its value buffer fills, so a reader is never handed a
        partial packet and a second device is never mid-packet. Measured on
        Debian -- an un-synced write delivers nothing at all, and 120 key
        events in one packet came back as whole packets, three of them. So
        the keying is kept for the invariant it makes unconditional, not for a
        symptom it fixes. Empty entries are dropped so the map is `{}` at rest.
        """
        self._dropped_fds: set[int | None] = set()
        """Fds in the middle of a SYN_DROPPED overrun, whose events are being
        discarded until the SYN_REPORT that closes the incomplete packet."""
        self._held_keys: dict[int | None, set[int]] = {}
        """Per device, the codes this backend believes are held down.

        Per device because the authority it is reconciled against --
        `EVIOCGKEY` -- answers for one device, so a key held on a *different*
        keyboard must not look like one this device lost.
        """
        self.notes: list[str] = []
        """What happened during capture that the recording should admit to.

        Drained into the recording's environment block by the recorder's
        `_collect_warnings`, the same channel the resolver's late warnings
        take, so an overrun or a skipped device reaches both the session
        file's header and the generated script's footer. Appended from the
        reader thread and read once it has been joined; a list append is
        atomic under the GIL, and nothing here reads it in between.
        """
        self.stop_pressed_at: float | None = None
        self._lights_read_at = float("-inf")
        """When the lock lights were read, on the clock events are stamped by.

        A lock pressed between the devices opening and this moment is still
        waiting to be read, and its light may or may not have changed yet. So
        the press is not counted: if the light had changed the lock is already
        right, and if it had not, the change arrives as an event of its own."""

    # -- CaptureBackend protocol --------------------------------------------
    def start(self) -> None:
        """Open the devices, learn the screen, and begin the reader thread."""
        evdev = _evdev()
        from evdev import ecodes as e  # noqa: PLC0415

        paths = self._paths if self._paths is not None else pick_devices()
        if not paths:
            raise CaptureUnavailable("no readable evdev input devices")
        self._devices, failures = self._open(evdev, paths)
        if not self._devices:
            raise CaptureUnavailable(
                "cannot open any input device: " + "; ".join(failures)
            )
        if self._screen_size is None:
            self._screen_size = drm_screen_size()
        self._clock_offset = time.monotonic() - time.time()
        for dev in self._devices:
            self._use_monotonic_clock(dev)
            self._learn_abs_range(e, dev)
        # The screen-centre seed the notes below promise, placed here rather
        # than on the first relative delta. It used to live inside `_flush`'s
        # `if dx or dy:`, which meant it was reached only once a *relative*
        # device had already moved -- and a touchpad never delivers one:
        # `_learn_abs_range` files it under `_padlike_fds` by BTN_TOOL_FINGER,
        # `_decode` drops its ABS stream, and libinput synthesizes REL_X/REL_Y
        # in userspace, above the device node. So on a laptop whose only
        # pointer is its touchpad `_pos` stayed None for the whole recording
        # and `_stamp` answered (0, 0) for every click, scroll and keystroke,
        # all of which then resolved to whatever window sat at the top-left.
        # The same hole caught a plain mouse whose first pointer event was a
        # click, with the pointer already over its target -- the case
        # `_learn_abs_range` seeds an absolute device against for this reason.
        #
        # After an absolute device has seeded from its own reported value this
        # is a no-op, which is why it is guarded rather than unconditional.
        if self._pos is None and self._screen_size is not None:
            width, height = self._screen_size
            self._pos = (width // 2, height // 2)
        # Layout-aware key decoding through libxkbcommon where it is present;
        # None falls back to the fixed US table in `_decode_key`.
        self._xkb = XkbTranslator.create()
        self._read_lights(e)
        self._untracked_pointer = self._has_untracked_relative_pointer(e)
        if self._cursor is not None:
            # Still best-effort -- a failed or denied cursor source must
            # never fail the recording -- but no longer silently believed:
            # a source that yields no position leaves exactly the tracked
            # seed the note below exists for, and configuring it must not
            # suppress the warning the failure re-earns. What can be known
            # here is only a spawn that failed; consent and the first
            # position arrive, or never do, while the recording runs, so
            # `stop` owns that half of the answer via `_cursor_stamped`.
            if not self._cursor.start() and self._untracked_pointer:
                self._confidence_noted = True
                self.notes.append(
                    "screencast_cursor is set but its helper could not be "
                    "spawned, and no absolute pointer device is present: "
                    "this recording's pointer position is tracked from a "
                    "screen-centre seed, not read from the device, and its "
                    "offset from the real cursor never self-corrects -- a "
                    "click can be attributed to the wrong window."
                )
        elif self._untracked_pointer:
            # No absolute device and no opt-in cursor stream: every click's
            # position is the seeded delta track the module docstring
            # describes, whose offset from the real cursor never
            # self-corrects. Said once, at the point this recording commits
            # to that tracking, rather than left for a reader to notice only
            # as a wrongly attributed click deep in the resolver's output.
            self._confidence_noted = True
            self.notes.append(
                "no absolute pointer device and no screencast_cursor: this "
                "recording's pointer position is tracked from a screen-centre "
                "seed, not read from the device, and its offset from the real "
                "cursor never self-corrects -- a click can be attributed to "
                "the wrong window. Set `screencast_cursor = true` in the "
                "configuration for the true position instead."
            )
        if self._touchpad:
            self.notes.append(
                "a touchpad is present: a tap, and scrolling with two fingers, "
                "are gestures the desktop makes out of finger movement after "
                "this recorder has read it, so neither is recorded. Use the "
                "touchpad's buttons, or a mouse."
            )
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _read_lights(self, e: Any) -> None:
        """Start the translator's locks where the keyboard's lights say they are."""
        if self._xkb is not None:
            self._xkb.toggle_locks(self._lit_locks(e))
            if self._has_lights(e):
                self._lights_read_at = time.monotonic()

    def _has_lights(self, e: Any) -> bool:
        """Whether any keyboard here can show a lock, so `_lit_locks` was told."""
        for dev in self._devices:
            with contextlib.suppress(OSError, AttributeError):
                if e.LED_NUML in dev.capabilities().get(e.EV_LED, ()):
                    return True
        return False

    def _decode_light(self, e: Any, ev: Any) -> None:
        """Pass on a change of a lock's light. See `_lights_read_at`."""
        lock = {e.LED_NUML: "Num_Lock", e.LED_CAPSL: "Caps_Lock"}.get(ev.code, "")
        if lock and self._xkb is not None:
            self._xkb.match_light(lock, bool(ev.value))

    def _lit_locks(self, e: Any) -> list[int]:
        """The lock keys already on when the recording starts, as key codes.

        A translator starts with every lock off, and the keyboard did not: Num
        Lock is on at login on most desktops. Read as off, the keypad's digits
        arrived as `KP_End`, `KP_Down` and the rest -- key *names*, which carry
        no text, so a PIN typed on the keypad was neither typed back nor
        recognised as the text of a password field. Caps Lock the same way
        recorded the wrong case for everything typed under it.

        The keyboard's own lights are the one place this is published: the
        compositor sets them, and evdev reads them back. Lit on any keyboard
        counts, since a compositor lights them all and a device that has no
        lights says nothing.
        """
        lit: set[int] = set()
        for dev in self._devices:
            with contextlib.suppress(OSError, AttributeError):
                lit.update(dev.leds())
        return [
            key
            for light, key in (
                (e.LED_NUML, e.KEY_NUMLOCK),
                (e.LED_CAPSL, e.KEY_CAPSLOCK),
            )
            if light in lit
        ]

    def _has_untracked_relative_pointer(self, e: Any) -> bool:
        """Whether a pointer was opened and nothing can correct its position.

        Two conditions, and the second is about the device *set* rather than
        any one device. A pointer has to have been opened at all -- pointer
        capability only, since `_wants_device`'s `KEY_A` clause also matches a
        plain keyboard, and a keyboard-only list has no click for a tracked
        seed to mis-stamp. And `_abs_ranges` has to be empty: one shared
        `_pos` serves every device, so a single absolute device in the set
        re-stamps it from its own reported value whenever it moves (see
        `_learn_abs_range`, which seeds from exactly that), and the position
        is then read rather than guessed.

        Asked that way round because the first cut asked it per device -- "any
        pointer with no range of its own" -- and that fires on every VM in the
        test fleet, which presents a relative PS/2 mouse *beside* its absolute
        integration tablet. Measured on Debian 13 and Pop!_OS: the auto-picked
        set holds both, the tablet is the device the pointer actually moves
        through, and the note went onto a recording whose coordinates were
        exact. A warning that appears on every recording a machine makes is
        worse than no warning, so the gate now matches the sentence it emits:
        "no absolute pointer device".

        The residual, stated rather than papered over: a desktop with both a
        relative mouse and a drawing tablet stays silent, and if the person
        uses only the mouse, `_pos` drifts from the seed with nothing touching
        the tablet to correct it. Deciding that truthfully needs the recording
        to have happened -- whether an absolute event ever arrived is not
        knowable at `start` -- and the note exists to be read *before* a run,
        while plugging something in or granting the cursor stream is still an
        option. `screencast_cursor` is the answer for that desktop too.
        """
        has_pointer = False
        for dev in self._devices:
            try:
                caps = dev.capabilities()
            except OSError:
                continue
            keys = set(caps.get(e.EV_KEY, []))
            rel = set(caps.get(e.EV_REL, []))
            if bool({e.BTN_LEFT, e.BTN_TOUCH} & keys) or bool(
                {e.REL_X, e.REL_Y, e.REL_WHEEL, e.REL_HWHEEL} & rel
            ):
                has_pointer = True
                break
        return has_pointer and not self._abs_ranges

    def _open(
        self, evdev: ModuleType, paths: Sequence[str]
    ) -> tuple[list[Any], list[str]]:
        """Open what can be opened; return the devices and what refused.

        One device at a time rather than a comprehension over all of them.
        A single path can be denied or already gone while its neighbours are
        perfectly readable -- hotplug churn, a udev ACL granted for some
        devices and not others, a uinput device whose creator exited between
        `pick_devices` and here -- and failing the whole recording for one of
        them is the comprehension's behaviour. Worse, it *leaked* every
        descriptor already opened, because the half-built list went out of
        scope with the exception and `self._devices` was never assigned, so
        `stop` had nothing to close.

        Capture with a keyboard and no mouse is worth more than no capture at
        all, so a partial set starts; `start` still refuses when nothing
        opened. What was skipped goes in the notes, because a device missing
        from a recording is invisible in it.
        """
        devices: list[Any] = []
        failures: list[str] = []
        for path in paths:
            try:
                devices.append(evdev.InputDevice(path))
            except OSError as exc:
                failures.append(f"{path} ({exc.strerror or exc})")
        if failures and devices:
            self.notes.append(
                f"capture could not open {len(failures)} of {len(paths)} input "
                f"devices and recorded the rest: {'; '.join(failures)}"
            )
        return devices, failures

    def _use_monotonic_clock(self, dev: Any) -> None:
        """Ask the kernel to stamp this device's events with CLOCK_MONOTONIC.

        The clock correction that cannot go stale. python-evdev never issues
        this ioctl, so without it the stamps are CLOCK_REALTIME and have to be
        rebased by an offset a clock step invalidates -- see `_clock_offset`,
        which stays as the fallback for a kernel or driver that refuses.

        Per device, and before the reader thread starts: events already queued
        when it is set keep the clock they were stamped with, which is why
        this runs in `start` ahead of the thread rather than on first read.
        """
        import fcntl  # noqa: PLC0415
        import struct  # noqa: PLC0415

        try:
            fd = dev.fileno()
            fcntl.ioctl(fd, _EVIOCSCLOCKID, struct.pack("i", time.CLOCK_MONOTONIC))
        except (OSError, AttributeError, ValueError):
            return  # old kernel, odd driver, or a device that just vanished
        self._monotonic_fds.add(fd)

    def _forget_fd(self, fd: int) -> None:
        """Drop the per-device state keyed by a descriptor that has closed.

        Every per-device map here is keyed by file descriptor, and the kernel
        hands the same number back out as soon as it is free -- so a device
        picked up by the rescan can inherit the number a departed one had.
        Left behind, those entries would tell the new device's events the
        wrong clock, scale its coordinates through a stranger's absinfo range,
        or hold a key down that nothing is pressing.
        """
        self._monotonic_fds.discard(fd)
        self._dropped_fds.discard(fd)
        self._abs_ranges.pop(fd, None)
        self._padlike_fds.discard(fd)
        self._held_keys.pop(fd, None)
        self._pending.pop(fd, None)

    def _learn_abs_range(self, e: Any, dev: Any) -> None:
        """Cache an absolute device's range, and seed the pointer from it.

        The range is for scaling later events. The *current* value matters
        too: a recording whose first pointer event is a click -- no motion
        before it, because the pointer was already where it was wanted -- would
        otherwise stamp (0, 0), a click into the corner. Seeding the position
        from where the device already is makes that first click land where the
        pointer actually is, and any later motion corrects it regardless.

        A touchpad is the exception: it reports ABS_X/Y too, but those are
        finger positions in pad-local units that the compositor turns into
        *relative* cursor motion with acceleration -- scaling them to screen
        pixels would stamp coordinates that bear no relation to the cursor.
        Touchpads are recognised by `BTN_TOOL_FINGER`, the tool code every
        touchpad reports and no screen-mapped device (a drawing tablet, a
        VM's integration pointer) does; their ABS events are ignored outright
        and only their button clicks are recorded, stamped from the tracked
        or ScreenCast position like a relative mouse's.

        **Each axis has to span something, and both are checked.** A range is
        a divisor -- `_scale_abs` maps a device unit with
        `(value - min) * (extent - 1) / (max - min)` -- so an axis whose `max`
        equals its `min` is a division by zero rather than a narrow range.
        Only X was guarded while the seed below reads both axes, so a device
        with a real X range and a degenerate Y took `start()` down with a bare
        `ZeroDivisionError` before a single device had been read, and a later
        event on one ended the recording through `_run`'s thread-boundary
        `except` instead. Leaving it unregistered passes the raw device units
        through, which is the honest answer for a device whose geometry cannot
        be mapped -- the same one an unknown screen size already gets.
        """
        try:
            caps = dev.capabilities()
        except OSError:
            return  # the device vanished between open and this ioctl
        if e.EV_ABS not in caps:
            return
        keys = set(caps.get(e.EV_KEY, []))
        if not ({e.BTN_LEFT, e.BTN_TOUCH} & keys):
            # ABS axes with no pointer button: a gamepad stick, an
            # accelerometer. Guarded here as well as in `_wants_device`
            # because an explicit `paths` list bypasses the picker, and a
            # stick's resting value must never become the pointer's seed --
            # nor its events motion: with no registered range `_scale_abs`
            # passes raw device units through, so the fd joins the ignore set
            # and `_decode` drops its ABS stream outright.
            self._padlike_fds.add(dev.fileno())
            return
        if e.BTN_TOOL_FINGER in keys:
            self._padlike_fds.add(dev.fileno())
            self._touchpad = True
            return
        absinfo = dict(caps[e.EV_ABS])
        ax, ay = absinfo.get(e.ABS_X), absinfo.get(e.ABS_Y)
        if ax is None or ay is None or ax.max <= ax.min or ay.max <= ay.min:
            return
        fd = dev.fileno()
        self._abs_ranges[fd] = (ax.min, ax.max, ay.min, ay.max)
        if self._pos is None and self._screen_size is not None:
            self._pos = (
                self._scale_abs(ax.value, fd, axis=0),
                self._scale_abs(ay.value, fd, axis=1),
            )

    def events(self) -> Iterator[RawEvent]:
        """Yield events as they arrive, blocking, until `stop`."""
        while True:
            item = self._queue.get()
            if item is None:
                return
            yield item

    def pending(self) -> list[RawEvent]:
        """What capture has delivered and nothing has consumed yet, oldest first."""
        return pending_from(self._queue)

    def drain(self) -> Iterator[RawEvent]:
        """Yield what is already buffered, without blocking.

        The queue is read once, up to the size it had when the first event
        was asked for -- this is a generator, so `qsize()` runs at the first
        `next()` rather than at the call, the same laziness
        `cosmic.window_events` spells out on pyguitest's side. Microseconds
        apart in practice, and measured: a 400-event backlog handed over as
        402.

        That bound is the one every sibling backend keeps (see x11's `drain`
        for the full rationale), and here it is also what ends an interrupted
        run at the interrupt: on Wayland `cooperative_interrupts` is False,
        so Ctrl-C reaches the recorder's tail collection while the reader
        thread is still capturing -- `stop` runs only in the command line's
        own finally -- and draining until Empty absorbed post-interrupt input
        for as long as input kept coming. Measured against live evdev with a
        producer still typing: bounded, 402 events in 1.49s and the rest left
        in the queue; unbounded, 5043 events and still going at a 16s safety
        cutoff.

        The end-of-stream marker is put back rather than swallowed, so a
        reader that calls `events` afterwards still terminates.
        `base.drain_from` is the implementation, as on every sibling: this
        backend's variant had drifted its own sentinel spelling (None) and
        dropped the error-skip branch -- inert here, since the reader queues
        no exceptions, but a drift all the same.
        """
        return drain_from(self._queue, None)

    def stop(self) -> None:
        """Stop the reader and release the devices. Safe to call more than once.

        The join is followed by an `is_alive` check because what comes after
        it closes the very descriptors the reader reads from. The loop wakes
        every 0.2s, so a thread still alive after three seconds is stuck
        somewhere a longer wait will not fix -- and closing a device
        underneath a live `read()` races both that read and the selector
        registration naming its fd. Leaking those descriptors for the life of
        the process is the lesser harm of the two, and the recording says it
        happened rather than leaving a silent race behind.

        The cursor helper is stopped either way: it is a separate process the
        reader only reads a position from, so nothing races it, and leaving
        one running is a leak with no upside.
        """
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=3)
        if thread is not None and thread.is_alive():
            self.notes.append(
                "the capture reader did not stop within 3s, so its input "
                "devices were left open rather than closed underneath it"
            )
        else:
            for dev in self._devices:
                with contextlib.suppress(OSError):
                    dev.close()
            if self._xkb is not None:
                with contextlib.suppress(Exception):
                    self._xkb.close()
                self._xkb = None
        if self._cursor is not None:
            with contextlib.suppress(Exception):
                self._cursor.stop()
        if (
            self._cursor is not None
            and self._untracked_pointer
            and not self._cursor_stamped
            and not self._confidence_noted
        ):
            # The half of the cursor-source answer `start` could not give: a
            # spawned helper says nothing about consent, and whether a
            # position ever arrived is only known once the recording is
            # over. A source that stamped nothing left every position on the
            # tracked seed -- the exact state the no-cursor note warns
            # about, and configuring the source must not be what silences
            # it. A source that delivered and then died mid-recording stays
            # silent here (its early positions corrected the track); the
            # binary is "ever supplied a position", not "always did".
            # `_confidence_noted` keeps a twice-stopped backend at one note.
            self._confidence_noted = True
            self.notes.append(
                "screencast_cursor is set but the ScreenCast stream supplied "
                "no cursor position for this recording (consent not granted, "
                "or the stream never delivered), and no absolute pointer "
                "device is present: every pointer position fell back to the "
                "screen-centre-seeded track, whose offset from the real "
                "cursor never self-corrects -- a click can be attributed to "
                "the wrong window."
            )
        self._queue.put(None)  # unblock any events() consumer

    # -- reader -------------------------------------------------------------
    _RESCAN_SECONDS = 2.0
    """How often auto-picked capture rescans /dev/input for new devices.

    Input devices appear mid-recording in completely ordinary sessions: a
    mouse plugged in, a Bluetooth keyboard waking, and -- the case measured
    here -- a replay tool creating its uinput device after capture began. A
    recording that silently missed everything from such a device would look
    complete and be wrong, which is the one kind of gap this backend must
    never produce. Only auto-picked capture rescans; an explicit `paths` list
    asked for exactly those devices.
    """

    def _run(self) -> None:
        """Read devices until `stop`, and never leave a consumer waiting.

        Every exit path goes through the `finally`, because a reader thread
        that dies is invisible from the consuming side: `events()` blocks on
        a queue whose only terminator is the sentinel, so an exception
        escaping this thread -- a decode fault, a selector that cannot be
        built or registered, a device condition none of the handlers in
        `_reader_loop` name -- stranded the recorder in `queue.get()` until
        somebody interrupted the process. A dead producer has to be
        observable by its consumer.

        A failure ends the stream and is admitted to in `notes`, which
        `Recorder._collect_warnings` carries into the recording; the events
        captured before it are kept. That is deliberately not an exception
        raised into the consumer: it is the same trade `_collect_the_tail`
        makes for an interrupted run -- what was captured is worth more than
        what will now never arrive -- and raising here would discard a
        recording the user had already made. `failed` exposes the exception
        for a caller that wants to tell the two endings apart.

        `except Exception`, not `BaseException`, so a `SystemExit` still
        unwinds; it reaches the same `finally` either way, which is what
        actually guarantees the sentinel.
        """
        import selectors  # noqa: PLC0415

        sel: Any = None
        try:
            sel = selectors.DefaultSelector()
            self._reader_loop(sel)
        except Exception as exc:  # noqa: BLE001 - thread boundary, recorded
            self._failure = exc
            self.notes.append(
                "capture stopped early: the reader failed with "
                f"{type(exc).__name__}: {exc} -- input after that point is "
                "missing from this recording"
            )
        finally:
            if sel is not None:
                with contextlib.suppress(Exception):
                    sel.close()
            # Exactly one terminator, posted whatever ended the loop. A
            # second from `stop` is harmless: `events` returns on the first
            # and `drain` skips sentinels outright.
            self._queue.put(None)

    @property
    def failed(self) -> Exception | None:
        """The exception that ended the reader early, or None for a clean stop.

        The consuming side's way to tell "the user stopped this" from "the
        reader died", both of which end `events()`. `notes` already carries
        the human-readable half into the recording.
        """
        return self._failure

    def _reader_loop(self, sel: Any) -> None:
        """Poll the registered devices until `stop` is set. Raises on failure."""
        import selectors  # noqa: PLC0415
        import time  # noqa: PLC0415

        from evdev import ecodes as e  # noqa: PLC0415

        watched: set[str] = set()
        for dev in self._devices:
            sel.register(dev.fileno(), selectors.EVENT_READ, dev)
            watched.add(dev.path)
        next_rescan = time.monotonic() + self._RESCAN_SECONDS
        while not self._stop.is_set():
            for key, _ in sel.select(timeout=0.2):
                try:
                    for ev in key.data.read():
                        self._decode(e, ev, key.data.fileno())
                except BlockingIOError:
                    pass
                except OSError:
                    # The device went away (unplugged, or its uinput creator
                    # exited). Everything read before this is already queued.
                    with contextlib.suppress(KeyError, ValueError):
                        sel.unregister(key.fd)
                    watched.discard(key.data.path)
                    with contextlib.suppress(OSError):
                        key.data.close()
                    # The survivors' buffered input first: the consumer takes
                    # the queue in arrival order, so a synthesized release
                    # enqueued now would outrun an OLDER keystroke still
                    # sitting in another keyboard's kernel buffer -- an X
                    # typed under the departed device's Ctrl then decoded
                    # after Ctrl's release, and the chord recorded as a
                    # plain x the desktop never saw.
                    drained = self._drain_survivors(e, sel)
                    # Before `_forget_fd`, which drops the held-key record
                    # the synthesis reads. `drained` rides along so the
                    # vanished-device note can admit the ambiguity the drain
                    # order leaves -- see `_release_the_departed`.
                    self._release_the_departed(e, key.fd, drained=drained)
                    # After the close, since the descriptor number is only
                    # free to be reissued once it is closed -- see `_forget_fd`.
                    self._forget_fd(key.fd)
            if self._paths is None and time.monotonic() >= next_rescan:
                next_rescan = time.monotonic() + self._RESCAN_SECONDS
                self._rescan(e, sel, watched)

    def _rescan(self, e: Any, sel: Any, watched: set[str]) -> None:
        """Pick up devices that appeared since capture started.

        Guarded per device: one can vanish between any two calls here (its
        uinput creator exiting is the very case the rescan exists for), and an
        OSError escaping onto the reader thread would end it -- every event
        for the rest of the recording silently lost, the one failure mode
        this backend must never have.

        A device found here was, by definition, not open between capture
        start and this moment -- there is no kernel buffer to retroactively
        read from an fd nobody held, so whatever it emitted before `_rescan`
        found it is gone. Measured: a uinput device created and clicked
        within the first second of a fresh recording lost the click outright,
        with nothing in the recording to say why it looked one event short.
        A note here is the only way this ever becomes visible -- the same
        reasoning `_RESCAN_SECONDS`'s own docstring gives for why the
        rescan exists at all, just not yet carried to its result.
        """
        import selectors  # noqa: PLC0415

        # The cheap glob first, the probe only for paths not already
        # watched: this used to run the whole pick_devices() sweep -- an
        # open and a capability ioctl for every /dev/input node on the box
        # -- every `_RESCAN_SECONDS`, on the same thread decoding live
        # input, only to discard the watched ones; a ten-minute recording
        # paid thousands of pointless device opens, and each genuinely new
        # device was then opened a second time. `_qualifying_device` hands
        # back the open handle its own probe read, so a new device costs
        # exactly one open.
        evdev = _evdev()
        for path in evdev.list_devices():
            if path in watched:
                continue
            dev = _qualifying_device(evdev, e, path)
            if dev is None:
                continue
            try:
                self._use_monotonic_clock(dev)
                self._learn_abs_range(e, dev)
                sel.register(dev.fileno(), selectors.EVENT_READ, dev)
            except OSError:
                with contextlib.suppress(OSError):
                    dev.close()
                continue
            watched.add(path)
            self._devices.append(dev)
            self.notes.append(
                f"a new input device appeared during the recording and was "
                f"added to capture ({dev.name or path}): whatever it emitted "
                f"before this point is missing from this recording"
            )

    def _decode(self, e: Any, ev: Any, fd: int | None = None) -> None:
        ts = ev.timestamp()
        if fd not in self._monotonic_fds:
            # A device the EVIOCSCLOCKID ioctl could not be set on: its
            # stamps are CLOCK_REALTIME and need rebasing onto the clock the
            # rest of the pipeline keeps. See `_clock_offset`.
            ts += self._clock_offset
        if ev.type == e.EV_SYN:
            self._decode_syn(e, ev, ts, fd)
            return
        if fd in self._dropped_fds:
            # Mid-overrun. This device's stream is not merely shorter, it is
            # incoherent, until the SYN_REPORT that ends the packet the kernel
            # truncated -- so everything up to that point goes on the floor,
            # which is what the kernel's own contract asks of a reader.
            return
        if ev.type == e.EV_KEY:
            self._decode_key(e, ev, ts, fd)
        elif ev.type == e.EV_LED:
            self._decode_light(e, ev)
        elif ev.type == e.EV_REL:
            self._decode_rel(e, ev, ts, fd)
        elif ev.type == e.EV_ABS:
            if fd in self._padlike_fds:
                return  # a touchpad's pad-local finger position, not a cursor
            if ev.code == e.ABS_X:
                self._bank(fd)["x"] = self._scale_abs(ev.value, fd, axis=0)
            elif ev.code == e.ABS_Y:
                self._bank(fd)["y"] = self._scale_abs(ev.value, fd, axis=1)

    def _decode_syn(self, e: Any, ev: Any, ts: float, fd: int | None) -> None:
        """Handle a synchronisation event: the end of a packet, or a loss.

        Split out of `_decode` rather than sitting among its branches because
        the two SYN codes are the only ones whose meaning is about the stream
        itself instead of about input, and because a device mid-overrun has to
        be let through to its closing SYN_REPORT while everything else from it
        is discarded -- an order that reads as a special case inline and as a
        rule here.
        """
        if ev.code == e.SYN_DROPPED:
            self._begin_resync(fd)
        elif ev.code == e.SYN_REPORT:
            if fd in self._dropped_fds:
                self._end_resync(e, fd, ts)
            else:
                self._flush(ts, fd)

    def _bank(self, fd: int | None) -> dict[str, int]:
        """This device's packet-in-progress, created on first use."""
        return self._pending.setdefault(fd, {})

    def _begin_resync(self, fd: int | None) -> None:
        """Start discarding a device's stream, a SYN_DROPPED having arrived.

        The kernel emits SYN_DROPPED when its event queue for this reader
        overran and it threw events away -- the recorder falling behind under
        load being exactly when that happens. What is left is not a shorter
        stream but an incoherent one: a press whose release was dropped holds
        a modifier down over everything after it, and half a motion packet
        stamps a coordinate the pointer was never at. A recording like that
        looks complete and is wrong, which is the one failure this backend
        must not have, so the kernel's contract
        (Documentation/input/event-codes.rst) is followed: discard through the
        next SYN_REPORT, then re-read the device's state.

        Only this device's banked packet goes, since `_pending` is keyed by
        descriptor: the overrun is per reader-device queue, so a second
        pointer mid-packet lost nothing and has nothing to re-read.
        """
        self._dropped_fds.add(fd)
        self._pending.pop(fd, None)

    def _end_resync(self, e: Any, fd: int | None, ts: float) -> None:
        """Resume a device, reconciling what its keys are really doing.

        Called on the SYN_REPORT that closes the dropped window. The kernel is
        the only authority left on what is held, since the events that would
        have said so are the ones it discarded: a key this backend believed
        down that `EVIOCGKEY` reports up gets the release it lost, and one
        reported down that was missed gets its press. Both are stamped at the
        resync, because the moments they really happened are what the overrun
        took.

        Reconstructed in both directions on purpose. Releasing what is no
        longer held is the point -- a dropped Shift or Ctrl release otherwise
        holds that modifier over the whole rest of the recording -- and
        pressing what is held keeps every release in the stream paired with a
        press, which is the shape the normalizer reconstructs holds from. The
        recording says so either way: a note, not a silent repair -- written
        *after* the kernel is asked, because whether the reconciliation
        actually happened is part of what there is to admit to. Claiming held
        keys were re-read when `EVIOCGKEY` refused would describe a repair
        that did not occur, over a recording that can still hold a key down
        for the whole rest of its length.
        """
        self._dropped_fds.discard(fd)
        down = self._kernel_keys_down(e, fd)
        self.notes.append(
            "the kernel dropped input events while recording (SYN_DROPPED -- its "
            "queue for the recorder overran, which happens when the machine is "
            "under load): the truncated packet was discarded and "
            + (
                "held keys were re-read from the device"
                if down is not None
                else "the device would not say which keys it holds, so one may "
                "stay down for the rest of the recording"
            )
            + ", so some input is missing between the overrun and the recovery"
        )
        if down is None:
            return  # cannot be asked; the held set stands rather than guessing
        held = self._held_keys.setdefault(fd, set())
        for code in sorted(held - down):
            self._decode_key(e, _SyntheticKey(code, 0), ts, fd)
        for code in sorted(down - held):
            self._decode_key(e, _SyntheticKey(code, 1), ts, fd)

    def _kernel_keys_down(self, e: Any, fd: int | None) -> set[int] | None:
        """Which of a device's key codes the kernel reports held, or None.

        `EVIOCGKEY` fills a bitmap covering every code up to `KEY_MAX`, which
        includes the pointer buttons -- a button stuck down by an overrun is
        as damaging as a modifier. None where it cannot be asked: no
        descriptor (the unit tests decode without one) or a driver that
        refuses, in which case `_end_resync` leaves the held set alone rather
        than inventing events from a bitmap it does not have.
        """
        if fd is None:
            return None
        import fcntl  # noqa: PLC0415

        size = (e.KEY_MAX + 8) // 8
        try:
            buf = fcntl.ioctl(fd, _eviocgkey(size), bytes(size))
        except OSError:
            return None
        return {
            code for code in range(e.KEY_MAX + 1) if buf[code // 8] & (1 << (code % 8))
        }

    def _drain_survivors(self, e: Any, sel: Any) -> int:
        """Decode what the remaining devices hold buffered; how many events.

        Called on a device's departure, before `_release_the_departed`
        synthesizes its releases: those are stamped and queued *now*, and
        the consumer takes the queue in arrival order, so a keystroke an
        older device buffered before the removal has to be decoded first or
        the synthesized release outruns it. The departed device is already
        unregistered, so the selector map is exactly the survivors; each
        `read()` drains that device's kernel buffer to empty (python-evdev
        raises BlockingIOError at the end, same as the main loop's read).
        A survivor that raises OSError here just died too -- it is left
        registered, so the next select pass hands it to the removal path
        with its own held-key record still intact.

        The count is for the vanished-device note, because this order has a
        residual ambiguity of its own: a keystroke typed AFTER the desktop
        had already released the departed device's keys but before this
        reader noticed the removal (it only can on its next select pass)
        drains here too, ahead of the synthesized release, and is recorded
        under a hold the desktop no longer had. The fds carry no removal
        time, so capture cannot split the two cases -- the note admits it
        instead. See `_release_the_departed`.
        """
        drained = 0
        for key in list(sel.get_map().values()):
            try:
                for ev in key.data.read():
                    self._decode(e, ev, key.data.fileno())
                    drained += 1
            except OSError:  # BlockingIOError included: the buffer is empty
                continue
        return drained

    def _release_the_departed(self, e: Any, fd: int, drained: int = 0) -> None:
        """Release whatever a vanished device still held, as libinput does.

        The kernel's input core releases a removed device's keys toward its
        handlers, but an evdev reader is not one of them: measured live
        (Ubuntu 26.10), a reader holding the fd gets ENODEV and never the
        releases, so a modifier pressed on a device that then vanished
        stayed down in the recording for its whole remaining length -- the
        very next keystroke on any other device recorded as a chord (a
        phantom ctrl+x on the torture probe) while the desktop, whose
        libinput synthesizes exactly these releases on removal, typed a
        plain x. The recording has to match what the desktop experienced,
        so the releases are synthesized here too, through the same
        `_SyntheticKey` path the SYN_DROPPED resync uses, and the recording
        says so rather than silently repairing it.

        Only for codes no *other* device still holds -- key or pointer
        button alike, since `_held_keys` tracks both. A seat's logical state
        is the union over its devices, which is how libinput reconciles a
        removal too: with two keyboards holding Ctrl, the one that vanishes
        takes its own claim away and nothing more, and a release emitted
        anyway dropped Ctrl from the normalizer's shared modifier set while
        the surviving keyboard still held it -- the very next Ctrl+X
        recorded as a plain x. The departed device's own record needs no
        per-code upkeep here: `_forget_fd`, right after this at the call
        site, drops it whole.
        """
        import time  # noqa: PLC0415

        held = self._held_keys.get(fd)
        if not held:
            return
        # Monotonic unconditionally: these events are synthesized locally at
        # this very moment, not read off the device, and they go through
        # `_decode_key` directly -- past `_decode`, whose `_clock_offset`
        # rebase is what makes a realtime-stamped device's events comparable.
        # Picking `time.time()` for an fd absent from `_monotonic_fds` put an
        # epoch stamp into a monotonic stream, and `_gap` then rendered the
        # decades between the two clocks as a `gui.wait(...)`.
        ts = time.monotonic()
        elsewhere: set[int] = set()
        for other_fd, codes in self._held_keys.items():
            if other_fd != fd:
                elsewhere |= codes
        # `sorted` copies: `_decode_key` discards each code from the same set
        # as it goes -- which is also why the count for the note is taken
        # BEFORE the loop: read after it, `len(held)` is what remains, and
        # the note understated a one-key hold as "still held 0".
        released = [code for code in sorted(held) if code not in elsewhere]
        total = len(held)
        kept = total - len(released)
        for code in released:
            self._decode_key(e, _SyntheticKey(code, 0), ts, fd)
        note = f"an input device vanished while it still held {total} key(s)/button(s)"
        if released:
            note += (
                "; the releases the compositor synthesizes for a removed "
                "device were added to this recording too, so nothing stays "
                "held by a device that no longer exists"
            )
        if kept:
            note += (
                f" ({kept} left held: another device on the seat still "
                f"holds {'them' if kept > 1 else 'it'})"
            )
        if released and drained:
            # The ambiguity the drain order leaves, admitted rather than
            # repaired: those events are recorded ahead of the synthesized
            # releases, which is right for everything typed while the
            # device was still attached -- but the desktop releases a
            # removed device's keys the instant it goes, and this reader
            # only notices on its next pass, so anything typed inside that
            # gap is recorded under a hold the desktop had already dropped.
            # The fds carry no removal time to split the two cases with.
            note += (
                f"; {drained} event(s) from the remaining devices were read "
                f"during the removal and are recorded ahead of these "
                f"releases -- any of them typed after the desktop had "
                f"already dropped the departed device's keys (which this "
                f"recorder can only notice after the fact) may be recorded "
                f"under a hold the desktop no longer had"
            )
        self.notes.append(note)

    def _track_held(self, fd: int | None, code: int, value: int) -> None:
        """Record that a code went down or came up, for overrun reconciliation.

        Only for codes this backend actually emits an event for, so that
        `_end_resync` never fabricates one for a code it would drop anyway (a
        touchscreen's BTN_TOUCH, a stylus's tool codes).
        """
        held = self._held_keys.setdefault(fd, set())
        if value == 1:
            held.add(code)
        else:
            held.discard(code)

    def _scale_abs(self, value: int, fd: int | None, axis: int) -> int:
        """Scale a device-unit ABS value to screen pixels where both are known.

        An absolute device reports its own coordinate space (the VirtualBox
        tablet is 0..32767, its integration pointer 0..65535); the screen is
        pixels. Without the device's range or the screen size the raw value
        passes through -- honest, and what the unit tests feed directly.
        """
        rng = self._abs_ranges.get(fd) if fd is not None else None
        if rng is None or self._screen_size is None:
            return value
        amin, amax = (rng[0], rng[1]) if axis == 0 else (rng[2], rng[3])
        extent = self._screen_size[axis]
        return round((value - amin) * (extent - 1) / (amax - amin))

    def set_screen_size(self, width: int, height: int) -> None:
        """Declare the physical size the screen is running at.

        Called by `Recorder.start` for the reason `set_scale` is: the
        compositor knows, and this backend holds no connection to ask it. A
        size given to the constructor is the caller's own and is kept.
        """
        if self._screen_size is None and width > 0 and height > 0:
            self._screen_size = (width, height)

    def set_scale(self, scale: float) -> None:
        """Declare the compositor's scale factor, so events can be emitted logical.

        Called by `Recorder.start` once its pyguitest session exists, which is
        the only thing here that can ask: this backend reads `/dev/input`
        below the compositor and deliberately holds no display connection, so
        it has no way to learn a scale by itself.

        **Why this is needed at all**, measured end to end on a Fedora 44 KWin
        session at 200%: this backend works in DRM *physical* pixels, while
        both consumers of its coordinates work in compositor *logical* ones --
        the resolver hit-tests them with `session.window_at`, and the
        generated script replays them through pyguitest, whose own injection
        is logical. Asked to move the pointer to logical (100, 100), capture
        observed physical (200, 200): the two spaces differ by exactly the
        scale factor. Unconverted, only the top-left 1/scale of the screen
        mapped into the resolver's space at all, and everything inside it was
        attributed to the wrong place -- a click in the middle of the screen
        resolved as if it were in the far corner.

        1.0 leaves every coordinate exactly as before, which is what every
        unscaled session gets and what a session whose scale cannot be
        determined keeps.
        """
        if scale > 0:
            self._scale = float(scale)

    def _to_logical(self, x: int, y: int) -> tuple[int, int]:
        """Physical device coordinates in the space the consumers work in."""
        if self._scale == 1.0:
            return x, y
        return int(x / self._scale), int(y / self._scale)

    def _stamp(self) -> tuple[int, int]:
        """The position to put on an event, preferring the cursor source.

        When the ScreenCast cursor source is running and has reported a
        position it is the ground truth (the whole point of the opt-in), so it
        wins over the delta-tracked `_pos`; otherwise the tracked position, or
        (0, 0) before anything is known.

        Both sources are converted to logical coordinates on the way out --
        see `set_scale`. The tracking itself stays physical, because that is
        the space the devices and the DRM mode speak and the space
        `_scale_abs` and the delta clamp have to work in; this is the one
        boundary where events leave for consumers that speak the other one.

        The cursor source goes through the same conversion, and what that
        rests on is a measurement rather than a symmetry: on Mutter -- the
        one compositor whose ScreenCast stream this opt-in has been run
        against -- `spa_meta_cursor.position` arrives in *physical* pixels,
        the same space the track works in. Other portals' stream spaces are
        unmeasured, so this is the right default for the case that has been
        checked rather than a settled fact about every compositor. The
        alternative was worse in a way nothing downstream could see: leaving
        this path alone stamped physical coordinates into a recording whose
        every other coordinate was logical -- two spaces in one session --
        and the recorder's own scale note tells the reader that captured
        coordinates were converted.
        """
        if self._cursor is not None:
            pos = self._cursor.position()
            if pos is not None:
                self._cursor_stamped = True
                return self._to_logical(*pos)
        if self._pos is None:
            return 0, 0
        return self._to_logical(*self._pos)

    def _decode_key(self, e: Any, ev: Any, ts: float, fd: int | None = None) -> None:
        code, val = ev.code, ev.value
        if code in _BUTTONS:
            if val in (0, 1):
                self._track_held(fd, code, val)
                x, y = self._stamp()
                self._emit(
                    RawEvent(
                        kind="button_press" if val == 1 else "button_release",
                        timestamp=ts,
                        x=x,
                        y=y,
                        screen=self._screen,
                        button=_BUTTONS[code],
                    )
                )
            return
        if code in e.BTN:
            # A button code with no X mapping: BTN_TOUCH, BTN_TOOL_FINGER,
            # BTN_STYLUS and friends. Running those through the keysym decoder
            # fabricated key_press events with garbage keysyms ("0x0",
            # "BTN_TOUCH") that generate un-replayable `tap_key` calls, so
            # they are dropped. Known limit: a tap on a device that reports
            # only BTN_TOUCH (a bare touchscreen) is not recorded as a click.
            return
        if val == 2:  # autorepeat -- the normalizer reconstructs holds, drop it
            return
        pressed = val == 1
        self._track_held(fd, code, val)
        if self._xkb is not None:
            # xkb tracks every modifier itself (Shift, AltGr/level3, Caps) and
            # decodes under the session's real layout; feed it every key.
            early = ts <= self._lights_read_at
            keysym, text, base = self._xkb.key(code, pressed, lock_already_read=early)
        else:
            from ._evdev_keysyms import keysym_and_text  # noqa: PLC0415

            if code in (e.KEY_LEFTSHIFT, e.KEY_RIGHTSHIFT):
                self._held_shift = pressed
            keysym, text = keysym_and_text(code, self._held_shift)
            text = text if pressed else ""
            # No second spelling from the fixed table: its keysym column is
            # the unshifted name already -- the shift pair only moves the
            # *text*, which is the opposite of what xkb does above.
            base = ""
        # Stamped with the pointer, exactly as the button branch above is, and
        # for a reason that is not about this backend: three decisions in the
        # analyzer read a *key* event's coordinates. `inspect(raw.x, raw.y,
        # raw.screen)` is what the check key asks about "whatever the pointer
        # is over"; `_key_target` resolves the window a keystroke went to
        # through `resolve_keyboard`; and `_text_target`'s last resort falls
        # back to `_target(raw)`. x11 has always passed `root_x`/`root_y` here
        # and macOS its `_location()`, while this backend and win32 left the
        # `RawEvent` defaults -- so a check key pointed at a result label
        # inspected screen pixel (0, 0) and every keystroke was attributed to
        # whatever window sat at the top-left corner.
        x, y = self._stamp()
        self._emit(
            RawEvent(
                kind="key_press" if pressed else "key_release",
                timestamp=ts,
                x=x,
                y=y,
                screen=self._screen,
                keysym=keysym,
                # Only where the two differ, which is a shifted character and
                # nothing else -- the same shape the x11 backend's `_key`
                # uses, and see `RawEvent.base_keysym` for who wants which.
                base_keysym=None if not base or base == keysym else base,
                keycode=code,
                text=text,
            )
        )

    def _decode_rel(self, e: Any, ev: Any, ts: float, fd: int | None = None) -> None:
        if ev.code == e.REL_X:
            bank = self._bank(fd)
            bank["dx"] = bank.get("dx", 0) + ev.value
        elif ev.code == e.REL_Y:
            bank = self._bank(fd)
            bank["dy"] = bank.get("dy", 0) + ev.value
        elif ev.code in (e.REL_WHEEL_HI_RES, e.REL_HWHEEL_HI_RES):
            # The same physical detent again, in 120ths: a modern mouse emits
            # BOTH the classic code (value 1) and the hi-res one (value 120)
            # per notch, so honouring both recorded -- and replayed -- a
            # 121-detent scroll for every click of the wheel. The classic
            # code alone is the detent convention the pipeline speaks; what
            # hi-res adds (sub-detent positions from a free-spinning wheel)
            # has no representation downstream to lose.
            return
        elif ev.code == e.REL_WHEEL:
            x, y = self._stamp()
            self._emit(
                RawEvent(
                    kind="scroll",
                    timestamp=ts,
                    x=x,
                    y=y,
                    screen=self._screen,
                    dy=ev.value,
                )
            )
        elif ev.code == e.REL_HWHEEL:
            x, y = self._stamp()
            self._emit(
                RawEvent(
                    kind="scroll",
                    timestamp=ts,
                    x=x,
                    y=y,
                    screen=self._screen,
                    dx=ev.value,
                )
            )

    def _flush(self, ts: float, fd: int | None = None) -> None:
        # Both branches stamp through `_stamp`, so when the ScreenCast cursor
        # source is running its true position is what every motion carries;
        # with it off `_stamp` returns the position each branch just computed,
        # so the behaviour is unchanged (the absolute and delta-tracked cases).
        #
        # Only this device's bank is flushed -- a SYN_REPORT closes the packet
        # of the device that sent it, not whatever another pointer happens to
        # be mid-way through. `self._pos` stays shared, as the one cursor the
        # seat actually has.
        pending = self._pending.get(fd)
        if not pending:
            return
        if "x" in pending or "y" in pending:
            prev = self._pos or (0, 0)
            self._pos = (
                pending.pop("x", prev[0]),
                pending.pop("y", prev[1]),
            )
            x, y = self._stamp()
            self._emit(
                RawEvent(kind="motion", timestamp=ts, x=x, y=y, screen=self._screen)
            )
        dx = pending.pop("dx", 0)
        dy = pending.pop("dy", 0)
        if not pending:
            self._pending.pop(fd, None)  # keep the map `{}` at rest
        if dx or dy:
            # A relative device knows only deltas; its absolute position is
            # tracked from the screen's centre once the screen is known, and
            # clamped to it -- degraded next to a true absolute device or the
            # cursor source, said so in the docs, and better than (0, 0).
            # `start` owns the seed, so by here `_pos` is already set whenever
            # the screen size is known; the fallback below is for the one case
            # it is not, where clamping has no extent to clamp to anyway.
            if self._screen_size is not None:
                w, h = self._screen_size
                px, py = self._pos if self._pos is not None else (w // 2, h // 2)
                self._pos = (
                    min(max(px + dx, 0), w - 1),
                    min(max(py + dy, 0), h - 1),
                )
            x, y = self._stamp()
            self._emit(
                RawEvent(
                    kind="motion",
                    timestamp=ts,
                    x=x,
                    y=y,
                    screen=self._screen,
                    dx=dx,
                    dy=dy,
                )
            )

    def _emit(self, event: RawEvent) -> None:
        self._queue.put(event)
