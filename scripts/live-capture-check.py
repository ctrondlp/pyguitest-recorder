#!/usr/bin/env python3
"""Record real input from a real X server, end to end, and print what came out.

Everything in `tests/` stops at the point where bytes arrive from the wire.
This is the other half: an actual X server, an actual application, actual
input, and the whole pipeline -- capture, normalize, infer, generate, validate,
**replay** -- run over it. The generated script is run against fresh windows at
the end, which is what turns "renders and validates" into "does what it says":
a script can validate clean and still do the wrong thing, and until the replay
step every X11 replay to date had been run by hand.

By default it runs against a **private, throwaway X server**, not the desktop
you are sitting in front of. XRecord sees every application's keystrokes, so a
run on a real session captures whatever else is typed while it lasts, and
drives that desktop's pointer and keyboard.

    scripts/live-capture-check.py              # start Xvfb, run, tear down
    scripts/live-capture-check.py --display :5 # use a server already running
    scripts/live-capture-check.py --display :0 # a test machine's own desktop
    scripts/live-capture-check.py --record-motion   # the costly setting too

Only the private server needs Xvfb (`xorg-x11-server-Xvfb` on Fedora, `xvfb`
on Debian). `--display` needs none, and on a machine kept for testing it is
the better check: a real window manager, and the desktop's own accessibility
bus. A rootless XWayland is *not* a substitute for either: the compositor owns
the pointer there, so XTEST cannot inject and there is no input to record.
That is worth knowing rather than working around -- it is the same wall the
recorder itself hits, from the other side.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pyguitest_recorder.analyzer import infer_synchronization
from pyguitest_recorder.backends.x11 import unavailable_reason
from pyguitest_recorder.config import Settings
from pyguitest_recorder.generator import generate, validate
from pyguitest_recorder.model import Origin, Recording
from pyguitest_recorder.recorder import Recorder

GEOMETRY = "1280x800x24"
"""What the private server is asked for; only the size matters to the test."""

APP_TITLE = "Recorder Check"
"""Title the test application is given, and waited for by."""

SECOND_TITLE = "Recorder Check Two"
"""A second window, somewhere else, so switching between windows is covered."""

TYPED_TEXT = "Ada"
"""What `send_input` types, and so what a replay must leave behind.

Which *entry* receives it is the scene's business and is not named here: an
earlier version of this check asserted on a `Name` field until a run showed
the scenario of the time left its text in `Second` instead, so naming the
field up front made the check wrong about a replay that was right.
"""

SECOND_AT = (600, 400)
SECOND_SIZE = (320, 200)

A11Y_DIRECTORIES = (
    "/usr/libexec",
    "/usr/lib/at-spi2-core",
    "/usr/lib",
    "/usr/local/libexec",
)
"""Where the accessibility daemons live, which is not the same on every
distribution: Fedora puts them in /usr/libexec, Debian and Ubuntu have used
/usr/lib/at-spi2-core, and FreeBSD's port (GhostBSD included) installs under
/usr/local/libexec. None is on PATH, so all are searched rather than one being
assumed -- guessing wrong here does not fail, it silently drops to
"no accessibility bus" and the element half of the check stops being tested.
The last one was found exactly that way, running this on GhostBSD."""


def a11y_daemon(name: str) -> str | None:
    """Find one accessibility daemon, wherever this distribution keeps it."""
    for directory in A11Y_DIRECTORIES:
        candidate = Path(directory) / name
        if candidate.exists():
            return str(candidate)
    return shutil.which(name)


INNER = "PYGUITEST_RECORDER_CHECK_INNER"
"""Set on the re-exec, so the private bus is only established once."""

OWN_RUNTIME = "PYGUITEST_RECORDER_CHECK_OWN_RUNTIME"
"""Carries the private XDG_RUNTIME_DIR across the re-exec, so the inner run
removes what the outer one made -- the outer process is gone by then."""


@functools.cache
def publishes_a11y_bus(display: str) -> bool:
    """Whether a session already publishes its accessibility bus on `display`.

    A desktop does, in the `AT_SPI_BUS` property of the root window, and there
    this check has to use that bus rather than start its own. A second
    `at-spi-bus-launcher` replaces the property and deletes it on the way out,
    so the desktop loses its own entry until the next login. Seen on FreeBSD's
    XFCE on 2026-12-28, after a run that started its own.

    Cached per display, because the run commits to the answer in main()
    before anything starts and `app_environment` re-asks per subprocess: one
    X connection decides for the whole run, where fresh reads could even
    disagree mid-run (the FreeBSD incident above is a property changing
    under a running session). A dead or mistyped display raises
    `Failure` -- the one-line exit every other precondition gets -- rather
    than an Xlib traceback.
    """
    from Xlib import display as xdisplay

    try:
        connection = xdisplay.Display(display)
    except Exception as exc:
        raise Failure(f"cannot open display {display!r}: {exc}") from exc
    try:
        found = connection.screen().root.get_full_property(
            connection.intern_atom("AT_SPI_BUS"), 0
        )
    finally:
        connection.close()
    return bool(found and found.value)


def reexec_on_a_private_bus() -> None:
    """Re-run this script on a session bus of its own, if one can be had.

    Without an accessibility bus nothing publishes elements, so the resolver's
    element half -- the reason a recording can say `gui.button("Save")` rather
    than a coordinate -- is never exercised. Starting the bus needs a session
    bus to start it on, and borrowing the desktop's would put the recorded
    application on the *desktop's* accessibility bus, which is the leak this
    check exists to keep out.
    """
    if os.environ.get(INNER) or a11y_daemon("at-spi-bus-launcher") is None:
        return
    runner = shutil.which("dbus-run-session")
    if runner is None:
        return
    # A private session bus is not enough on its own, and this is the half
    # that was missing. at-spi-bus-launcher derives its socket path from
    # XDG_RUNTIME_DIR rather than from the bus it was started on, so the one
    # started below binds $XDG_RUNTIME_DIR/at-spi/bus -- the very path the
    # developer's own session keeps its accessibility socket at -- and evicts
    # it. Silently, for every GTK3 and Qt application on that desktop, until
    # the next login; and pyguitest processes then abort outright, because
    # at-spi-bus-launcher outlives the bus it launched and keeps handing out
    # its address. Measured on 2026-09-22 with four dead sockets in that
    # directory, one per session this and pyguitest's own harness had run.
    runtime = tempfile.mkdtemp(prefix="pyguitest-recorder-runtime.")
    os.chmod(runtime, 0o700)
    os.environ["XDG_RUNTIME_DIR"] = runtime
    os.environ[OWN_RUNTIME] = runtime
    os.environ[INNER] = "1"
    try:
        os.execvp(runner, [runner, "--", sys.executable, *sys.argv])
    except OSError:
        # execvp returns only by failing. The re-exec is what hands ownership
        # of this directory to the inner run, and main()'s finally -- which
        # removes it -- belongs to that run, so a failure here is the one path
        # where nothing else will ever clean it up.
        shutil.rmtree(runtime, ignore_errors=True)
        raise


def start_a11y_bus() -> list[subprocess.Popen[bytes]]:
    """Start the accessibility bus on this session bus; empty if there is none.

    Every process started is returned, because every one of them has to be
    stopped: the registry used to be started and forgotten, and each run left an
    orphaned `at-spi2-registryd` behind on the machine it ran on.

    A failure partway through stops what did start before re-raising, for the
    same reason. The launcher is started first and the registry second, and a
    raise from the second one left `main()` with an empty list -- so its
    `finally` had nothing to stop and the launcher outlived the run, which is
    the leak this function exists to prevent.
    """
    bus = a11y_daemon("at-spi-bus-launcher")
    if bus is None or not os.environ.get(INNER):
        return []
    started = [
        subprocess.Popen(
            [bus, "--launch-immediately"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    ]
    try:
        time.sleep(2)
        # Started by hand because systemd activation is not available on a
        # private session bus. Without it the bus exists and answers nothing
        # -- and `Atspi.get_desktop(0)` still succeeds against that, which is
        # why the resolver probes by counting children rather than by asking
        # for a desktop.
        registry = a11y_daemon("at-spi2-registryd")
        if registry is not None:
            started.append(
                subprocess.Popen(
                    [registry], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
            )
            time.sleep(2)
    except BaseException:
        for process in started:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                stop(process)
        raise
    return started


def _a11y_verdict(started: list[subprocess.Popen[bytes]], display: str) -> str:
    """How to describe the accessibility bus this run actually has.

    The desktop's own, where `display` belongs to one. Otherwise three
    answers, because there are three states and only two used to be
    reported: a bus that is up, one whose processes have died, and one that
    was never fully started because `at-spi2-registryd` is not installed --
    the registry is what resolves elements, and without it the bus exists
    and answers nothing.
    """
    if not started and publishes_a11y_bus(display):
        return "the desktop's own"
    if not started:
        return "none (elements off)"
    dead = [process for process in started if process.poll() is not None]
    if dead:
        return (
            f"none (elements off) -- {len(dead)} of its processes exited "
            "during start-up"
        )
    if a11y_daemon("at-spi2-registryd") is None:
        return "none (elements off) -- no at-spi2-registryd to resolve elements"
    return "private"


def stop(process: subprocess.Popen[bytes]) -> None:
    """Terminate a process this check started, and kill it if it will not go."""
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def app_environment(display: str) -> dict[str, str]:
    """The environment an application under test is started in.

    GDK_BACKEND and dropping WAYLAND_DISPLAY are both load-bearing: a GTK client
    with a Wayland socket in its environment opens its window on the
    developer's real compositor instead of the display under test, which is
    silent and lands a window on their screen.

    So is what this does about the accessibility bridge, and it is the same kind
    of failure. `NO_AT_BRIDGE=1` -- exported by plenty of shells, containers and
    tool runners to quiet GTK's "couldn't connect to accessibility bus"
    warning -- stops the toolkit registering with the accessibility bus at all.
    Inherited into the application under test it leaves the private bus up and
    empty, every click resolving to no element, and the check still passing:
    found running it on GhostBSD from a shell that set it. With no bus, private
    or the desktop's own, the bridge is turned off instead, because without one
    GTK stalls looking for it.
    """
    environment = {**os.environ, "DISPLAY": display, "GDK_BACKEND": "x11"}
    environment.pop("WAYLAND_DISPLAY", None)
    if os.environ.get(INNER) or publishes_a11y_bus(display):
        environment.pop("NO_AT_BRIDGE", None)
    else:
        environment["GTK_A11Y"] = "none"
    return environment


class Failure(Exception):
    """The check could not run, or the recorder did not see what was sent."""


def start_server(number: int) -> subprocess.Popen[bytes]:
    """Start a private Xvfb, or explain what is missing."""
    xvfb = shutil.which("Xvfb")
    if xvfb is None:
        raise Failure(
            "Xvfb is not installed, so there is no private server to run on. "
            "Install xorg-x11-server-Xvfb (Fedora) or xvfb (Debian), or pass "
            "--display. On a machine kept for testing that can be its own "
            "desktop, such as --display :0. It captures every application's "
            "keystrokes there while it runs, so not on a desktop in use."
        )
    if Path(f"/tmp/.X11-unix/X{number}").exists():
        raise Failure(f"display :{number} is already in use; pass --display")
    server = subprocess.Popen(
        [xvfb, f":{number}", "-screen", "0", GEOMETRY, "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(80):
        if Path(f"/tmp/.X11-unix/X{number}").exists():
            time.sleep(0.5)
            return server
        if server.poll() is not None:
            raise Failure(f"Xvfb exited immediately with {server.returncode}")
        time.sleep(0.25)
    server.terminate()
    raise Failure("Xvfb never created its socket")


def claim_window_manager(display: str):
    """Publish the two EWMH properties a manager publishes, or decline to.

    A bare Xvfb has no window manager, and `X11Backend` correctly withholds
    WINDOW_PLACEMENT where none runs -- the request it would send has nobody
    to act on. The side effect is what broke the replay: with placement
    withheld, the composite's window-family override finds no member that
    both lists and places windows, so `atspi` (priority 90) issues the
    windows while `x11` (40) has to serve WINDOW_GEOMETRY -- and a handle one
    member issued means nothing to the other, so `geometry()` raised
    `WindowNotFound` on a window that was right there. A managed server is
    also what a recording is replayed against in anger.

    **It declines where a manager already claims the server.** Overwriting
    `_NET_SUPPORTING_WM_CHECK` on a supplied `--display` that has a real
    manager would leave EWMH readers treating that manager as absent once
    this connection closes and its check window disappears, which the spec
    requires them to do. So an existing claim is left exactly as it is.

    Returns the connection, which the caller must hold open -- the check
    window dies with its client, and that is how a dead claim is detected --
    or None where nothing was claimed.
    """
    from Xlib import X
    from Xlib import display as xdisplay

    connection = xdisplay.Display(display)
    root = connection.screen().root
    existing = root.get_full_property(
        connection.intern_atom("_NET_SUPPORTING_WM_CHECK"), 0
    )
    if existing and existing.value:
        print("window manager: already claimed on this server; left alone")
        connection.close()
        return None
    window_atom = connection.intern_atom("WINDOW")
    check = root.create_window(-100, -100, 1, 1, 0, X.CopyFromParent)
    check.change_property(
        connection.intern_atom("_NET_SUPPORTING_WM_CHECK"), window_atom, 32, [check.id]
    )
    check.change_property(
        connection.intern_atom("_NET_WM_NAME"),
        connection.intern_atom("UTF8_STRING"),
        8,
        b"live-capture-check",
    )
    root.change_property(
        connection.intern_atom("_NET_SUPPORTING_WM_CHECK"), window_atom, 32, [check.id]
    )
    root.change_property(
        connection.intern_atom("_NET_SUPPORTED"),
        connection.intern_atom("ATOM"),
        32,
        [
            connection.intern_atom(name)
            for name in (
                "_NET_SUPPORTED",
                "_NET_SUPPORTING_WM_CHECK",
                "_NET_CLIENT_LIST",
                "_NET_CLIENT_LIST_STACKING",
                "_NET_ACTIVE_WINDOW",
                "_NET_MOVERESIZE_WINDOW",
                "_NET_WM_NAME",
                "_NET_WM_PID",
            )
        ],
    )
    connection.sync()
    print("window manager: none found, claimed for this run")
    return connection


def replay_backends() -> list[str]:
    """The backends a replay on this private server must be pinned to.

    **Not an optimisation -- a containment.** The generated script calls a
    plain `pyguitest.connect()`, and on a private Xvfb inside a Wayland
    session that composes `gnomeshell+atspi+uinput+...+x11` with **uinput**
    serving KEY_EVENT, TEXT_ENTRY and POINTER_MOVE. uinput is a kernel
    device and Xvfb reads no evdev at all, so those events are delivered to
    the **host seat** -- the desktop the developer is sitting in front of --
    and not to the server under test. The replay then types into whatever
    has focus there, reports exit 0, and proves nothing. Measured on this
    machine; the composite and the providers are printed above.

    `x11` is the one transport that reaches an X server through the X
    protocol (XTEST), so it is pinned, and `atspi` with it where elements
    can be read through one. Where they cannot the pin is `x11` alone and
    the coordinate half of the replay still runs -- a session without
    accessibility is a supported configuration for this check, and
    requiring `atspi` would fail it rather than narrow it.

    **Whether the backend builds, not whether the bus answers.** Asking
    `a11y_bus_reachable` alone was this function's own bug: the bus is
    exactly what this check starts for itself (`start_a11y_bus`), so it
    answers yes on a runner that has no dogtail -- and `atspi` needs both.
    A *named* backend that cannot build raises rather than dropping out of
    the composite, so that pin turned a replay which merely loses element
    names into `BackendUnavailable` before it ran at all. `available()`
    asks both halves, and asks the bus first, which is what keeps the
    dogtail import from aborting the process on a session with no bus.
    """
    from pyguitest.backends.atspi import available as atspi_available

    return ["atspi", "x11"] if atspi_available() else ["x11"]


def pin_backends(source: str, names: list[str]) -> str:
    """`source` with its `connect()` pinned to `names`. See `replay_backends`."""
    pinned = "pyguitest.connect(backend=[" + ", ".join(f'"{n}"' for n in names) + "], "
    if "pyguitest.connect()" in source:
        return source.replace("pyguitest.connect()", pinned.rstrip(", ") + ")", 1)
    return source.replace("pyguitest.connect(", pinned, 1)


def app_state(display: str, pids: set[int]) -> list[tuple[str, str]] | None:
    """Every entry the applications `pids` hold, read through their own trees.

    The question `replay`'s exit status cannot answer. A generated script
    asserts on its own behalf -- `expect_window` found a window, an element
    lookup resolved -- and exits 0 having done so even if every keystroke
    went somewhere else: `type_text` into a field that never took focus
    raises nothing, and this package's own history has an entry for that
    shape.

    One pair per entry, **not a dict keyed by name**: a name is not an
    identity. Where neither zenity nor xterm is installed both windows are
    `check_app.py`, which names its entry `Second` unconditionally, so two
    entries answer to that name -- and a dict would keep whichever was
    enumerated last. Half the orderings drop the entry the typed text is in
    and fail a replay that worked.

    None where the accessible tree cannot be read at all, which the caller
    reports as a SKIP rather than a failure: this check is also run on
    sessions that cannot read one -- no bus, or no dogtail -- where the
    coordinate half of the replay is still worth having and this assertion
    simply cannot be made.

    Only `pids`, because a desktop's own panels and menus publish text too, and
    the text looked for could be in one of them.
    """
    import pyguitest

    was = os.environ.get("DISPLAY")
    os.environ["DISPLAY"] = display
    try:
        with pyguitest.connect(backend=replay_backends()) as gui:
            fields = []
            for element in gui.elements(role="text", predicate=lambda e: e.pid in pids):
                try:
                    fields.append((element.name or "<unnamed>", element.text))
                except Exception:  # noqa: BLE001 - a field that will not read
                    continue
            return fields
    except Exception as exc:  # noqa: BLE001 - reported as a SKIP by the caller
        print(f"   state: the entries could not be read ({exc})")
        return None
    finally:
        if was is None:
            os.environ.pop("DISPLAY", None)
        else:
            os.environ["DISPLAY"] = was


def start_app(display: str) -> subprocess.Popen[bytes]:
    """Put something on the server that has a window and takes typing.

    **`gtk_probe_window.py` first, because the claim under test is element
    naming.** This check used to prefer zenity, whose entry dialog publishes
    a label, an entry and two buttons -- and whose clickable area is mostly
    none of them. Measured 2026-12-19 on four boxes (Debian, GhostBSD, KaOS,
    Mint), every run reported `0 (0%) named an element` while replaying and
    validating clean: the one thing a recorder exists to do was exercised at
    zero by the check whose whole subject it is. The probe window is this
    repository's own fixture for exactly that -- every widget carries an
    explicit accessible name, and `linux-live-settings-check.py` already
    drives it -- so the primary application is now that, and zenity and
    xterm are the fallbacks for a box without PyGObject.

    `check_app.py` stays the last resort rather than xmessage: xmessage names
    its window "xmessage" whatever text it is given and draws it well under
    MIN_APP_SIZE, so `app_rectangle` can never find it by title or accept it
    by size -- that rung had silently never worked, seen live on a KaOS box
    with neither zenity nor xterm installed, where the *second* window
    (already that same GTK script) came up fine while the primary app could
    not.
    """
    here = Path(__file__).resolve().parent
    probe = here / "gtk_probe_window.py"
    plain = here / "check_app.py"
    commands = []
    if probe.is_file():
        commands.append(
            [
                sys.executable,
                str(probe),
                "--title",
                APP_TITLE,
                "--at",
                "40",
                "40",
                "--size",
                "520",
                "400",
            ]
        )
    commands += [
        ["zenity", "--entry", "--title=" + APP_TITLE, "--text=Name"],
        ["xterm", "-T", APP_TITLE],
    ]
    if plain.is_file():
        commands.append(
            [
                sys.executable,
                str(plain),
                "--title",
                APP_TITLE,
                "--at",
                "40",
                "40",
                "--size",
                "420",
                "320",
            ]
        )
    for command in commands:
        if command[0] != sys.executable and shutil.which(command[0]) is None:
            continue
        app = subprocess.Popen(
            command,
            env=app_environment(display),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(3)
        if app.poll() is None:
            return app
    raise Failure(
        "no test application available (tried this check's own GTK probe "
        "window and its plainer fallback, which need PyGObject, then zenity "
        "and xterm)"
    )


MIN_APP_SIZE = 100
"""Smallest window worth aiming at, in pixels on a side."""


def _toplevels(connection) -> list:
    """The windows a manager lists as applications', then the root's children."""
    root = connection.screen().root
    listed = root.get_full_property(connection.intern_atom("_NET_CLIENT_LIST"), 0)
    managed = [
        connection.create_resource_object("window", window)
        for window in (listed.value if listed else ())
    ]
    return managed + list(root.query_tree().children)


def app_rectangle(display: str, title: str) -> tuple[int, int, int, int]:
    """Where the test application actually is, so the clicks land on it.

    A bare X server has no window manager, so the window sits wherever the
    toolkit put it, at whatever size it asked for. Clicking a fixed point in
    the middle of the screen misses it entirely, and the recorder is then only
    ever asked about empty root -- which passes, and proves nothing.

    A window manager puts each window inside a frame of its own, which carries
    no title, so the application's window is no longer a child of the root.
    The manager's client list names it, and its position is asked for relative
    to the root rather than to the frame.

    Waiting for the window by *name* matters as much as by size. A GTK client
    maps a 1x1 leader window at the origin before its real one, and a run that
    catches that instead clicks (0, 0), resolves the leader, and produces a
    plausible transcript of an interaction that never happened.
    """
    from Xlib import display as xdisplay

    connection = xdisplay.Display(display)
    seen: list[str] = []
    try:
        for _ in range(60):
            seen = []
            for child in _toplevels(connection):
                try:
                    name = child.get_wm_name()
                    box = child.get_geometry()
                    at = connection.screen().root.translate_coords(child, 0, 0)
                except Exception:  # noqa: BLE001 - windows come and go
                    continue
                seen.append(f"{name!r} {box.width}x{box.height}")
                if name != title:
                    continue
                if box.width >= MIN_APP_SIZE and box.height >= MIN_APP_SIZE:
                    return (at.x, at.y, box.width, box.height)
            time.sleep(0.25)
    finally:
        connection.close()
    raise Failure(
        f"no window at least {MIN_APP_SIZE}px square appeared for {title!r}; "
        f"aiming at whatever else is on the display would prove nothing. "
        f"Saw: {', '.join(seen) or 'nothing'}"
    )


def start_second_window(display: str) -> subprocess.Popen[bytes] | None:
    """Open a window somewhere else, or report that we cannot.

    Needs PyGObject. Without it the check still runs and says which part of the
    scenario went uncovered, rather than passing as though it had not.
    """
    script = Path(__file__).resolve().parent / "check_app.py"
    environment = app_environment(display)
    app = subprocess.Popen(
        [
            sys.executable,
            str(script),
            "--title",
            SECOND_TITLE,
            "--at",
            str(SECOND_AT[0]),
            str(SECOND_AT[1]),
            "--size",
            str(SECOND_SIZE[0]),
            str(SECOND_SIZE[1]),
        ],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(3)
    return app if app.poll() is None else None


def sweep_pointer(connection, xtest, motion, *, start, end, steps: int = 60) -> None:
    """Walk the pointer between two points, the way a hand crosses a window.

    The one input shape that makes recorded motion expensive, and the shape
    nothing else in this check produces: one event per *position* rather than
    one per action. With `record_motion` on that is what a recording spends its
    whole time consuming, and it is what a recorder that cannot keep up falls
    behind on. Deliberately not the `point` helper inside `send_input`, whose
    0.2s pause per step exists to make each move stand as its own hover-able
    event, and which would turn sixty positions into twelve seconds of input.
    """
    for step in range(steps):
        fraction = step / steps
        xtest.fake_input(
            connection,
            motion,
            x=int(start[0] + (end[0] - start[0]) * fraction),
            y=int(start[1] + (end[1] - start[1]) * fraction),
        )
        connection.sync()
        time.sleep(0.005)


def control_points(display: str, title: str) -> dict[str, tuple[int, int]]:
    """The screen centres of named controls in the probe window, to aim clicks at.

    **Why the clicks are aimed rather than placed.** This check used to click
    the window's centre and a point near its bottom edge, and on
    `gtk_probe_window.py` both land in the *gaps* between stacked controls:
    measured 2026-12-19 on Debian, GhostBSD, KaOS and Mint, every run
    reported `0 (0%) named an element` -- with the resolver working
    perfectly. The same fixture, probed directly on the same private Xvfb,
    answers `element_at` correctly for all five of its named controls. So the
    0% was never the resolver and never the toolkit: the pointer was simply
    never over a control.

    A fixed offset cannot fix that, because the layout moves with the theme
    and the GTK version -- which is the same reason a recorded *script* names
    elements instead of coordinates. So the points come from the tree.

    Using pyguitest's element lookup to aim at what the *recorder* must name
    is not circular: the lookup is a read of the accessibility tree, while
    what is under test is whether the recorder's resolver names the click
    that lands there. `linux-live-settings-check.py` aims the same way.

    `Save`, `Enabled` and `Name` only, deliberately: a button with no handler,
    a check box and an entry, so none changes the scene that the coordinates
    after them were computed against. `Confirm` is excluded for
    exactly that reason -- it raises a modal dialog, and a scenario that
    moves the thing it is clicking on invalidates everything after it (the
    same reasoning the drag's own comment gives).

    Empty where the tree cannot be read, where the fixture is not the probe
    window, or where a control publishes no rectangle. The caller falls back
    to its geometric points, so a box with no accessibility bus still runs
    the rest of the check.
    """
    import pyguitest

    was = os.environ.get("DISPLAY")
    os.environ["DISPLAY"] = display
    points: dict[str, tuple[int, int]] = {}
    try:
        with pyguitest.connect(backend=replay_backends()) as gui:
            # **The process comes from the accessible frame, not from
            # `find_window`.** `APP_TITLE` is a prefix of `SECOND_TITLE`
            # ("Recorder Check" / "Recorder Check Two"), and asking the window
            # list for the shorter one answered with the *other* window's
            # process -- measured here: `find_window(APP_TITLE)` returned pid
            # 17913 while this fixture's own buttons carried 17890, and 17913
            # published `Apply`, which only the second window has. Every
            # lookup scoped by that pid then found nothing, which is how this
            # function reported "no named controls" while the bus was
            # publishing all of them.
            #
            # An exact match on the frame's own name cannot make that mistake,
            # and one source of truth for both halves (the pid and the
            # controls) is the point. Uniqueness is required for the same
            # reason `DesktopResolver._pid_from_tree` requires it: two frames
            # with one caption would scope this to the wrong application, and
            # unscoped is better than confidently wrong -- `role` plus `name`
            # already resolves to one control per application here.
            frames = [
                frame
                for frame in gui.elements(role="frame")
                if (frame.name or "").strip() == title
            ]
            pid = getattr(frames[0], "pid", None) if len(frames) == 1 else None
            # Role as well as name, the way `linux-live-settings-check.py`
            # asks: a bare `name=` matches this fixture's `File > Save` menu
            # item as well as its `Save` button -- two elements, and the menu
            # item is not on screen to be clicked.
            for name, role in (
                ("Save", "push button"),
                ("Enabled", "check box"),
                ("Name", "text"),
            ):
                try:
                    element = gui.element(
                        role=role,
                        name=name,
                        predicate=lambda e, pid=pid: (
                            pid is None or getattr(e, "pid", None) == pid
                        ),
                    )
                    rect = gui.extents(element)
                except Exception as exc:  # noqa: BLE001 - absent, not fatal
                    print(f"   aim: {name!r} ({role}) not located ({exc})")
                    continue
                if rect is None:
                    print(f"   aim: {name!r} publishes no rectangle")
                    continue
                x, y, width, height = rect
                points[name] = (x + width // 2, y + height // 2)
    except Exception as exc:  # noqa: BLE001 - reported, then fallen back from
        print(f"   aim: the controls could not be located ({exc})")
    finally:
        if was is None:
            os.environ.pop("DISPLAY", None)
        else:
            os.environ["DISPLAY"] = was
    return points


def send_input(
    display: str,
    rectangle: tuple[int, int, int, int],
    second: tuple[int, int, int, int] | None,
    targets: dict[str, tuple[int, int]] | None = None,
) -> None:
    """Synthesize the interaction the recorder is supposed to see.

    One of each kind the normalizer groups differently: a click, a word typed,
    a hotkey, a drag, a pause worth synchronizing on, a move to another window
    and back, a right click and a wheel notch.

    `targets` are named controls to aim the two plain clicks at, from
    `control_points`; without them both fall back to the window's own
    geometry, which is what every other action here still uses. The right
    click follows the second of them, as it always has -- it does not
    reposition, so it lands on that control too, which costs nothing (a
    check box ignores button 3) and exercises naming on a non-primary
    button. The drag is the one that must *not* be aimed: dragging a control
    would move the thing every coordinate after it was computed against.

    **The typed run clicks the `Name` entry first.** A window manager gives
    focus to whatever was clicked, and that would otherwise be the `Save`
    button, which takes no text. The replay then leaves `Ada` in `Name` on a
    private server and on a desktop alike, measured both ways on GhostBSD and
    Mint.
    """
    from Xlib import XK, X
    from Xlib import display as xdisplay
    from Xlib.ext import xtest

    connection = xdisplay.Display(display)

    def key(name: str) -> int:
        """The keycode for a keysym name, on this X server's layout."""
        return connection.keysym_to_keycode(XK.string_to_keysym(name))

    def tap(*codes: int) -> None:
        """Press each code in order and release in reverse, then pause.

        The pause is not politeness. The events this script synthesizes only
        mean anything to the recorder because they are separable in time, and
        every delay in here exists for that.
        """
        for code in codes:
            xtest.fake_input(connection, X.KeyPress, code)
        for code in reversed(codes):
            xtest.fake_input(connection, X.KeyRelease, code)
        connection.sync()
        time.sleep(0.08)

    def point(x: int, y: int) -> None:
        """Put the pointer at x, y and let the move stand as its own event."""
        xtest.fake_input(connection, X.MotionNotify, x=x, y=y)
        connection.sync()
        time.sleep(0.2)

    def click(button: int = 1) -> None:
        """Press and release one button, then pause for the recorder to see it."""
        xtest.fake_input(connection, X.ButtonPress, button)
        xtest.fake_input(connection, X.ButtonRelease, button)
        connection.sync()
        time.sleep(0.3)

    def drag(from_x: int, from_y: int, to_x: int, to_y: int) -> None:
        """Press at one point, move to the other in steps, and release.

        The intermediate points are what makes it a drag: they are what the
        recorder sees between the press and the release, where a single jump
        would be a press and a release with nothing in between.

        They bow, too. A straight interpolation is a straight route, and a
        straight route is the one case where the recorded path adds nothing --
        so a check meant to exercise the path has to be curved, or it agrees
        with any amount of dropping it. See `sweep_pointer` for the same
        reasoning about motion at all.
        """
        point(from_x, from_y)
        xtest.fake_input(connection, X.ButtonPress, 1)
        connection.sync()
        bow = 18 if to_y >= from_y else -18
        for step in range(1, 6):
            fraction = step / 5
            # An arc: furthest from the straight line halfway along, back on it
            # at both ends, so the route has a shape to record.
            arc = int(bow * 4 * fraction * (1 - fraction))
            point(
                from_x + int((to_x - from_x) * fraction),
                from_y + int((to_y - from_y) * fraction) + arc,
            )
        xtest.fake_input(connection, X.ButtonRelease, 1)
        connection.sync()
        time.sleep(0.3)

    x, y, width, height = rectangle
    aimed = targets or {}
    first = aimed.get("Save", (x + width // 2, y + height // 2))
    last = aimed.get("Enabled", (x + width // 2, y + height - 20))
    point(*first)
    click()
    # Sixty positions across the window, before anything else is done: cheap to
    # ignore and the only thing that costs anything to record.
    sweep_pointer(
        connection,
        xtest,
        X.MotionNotify,
        start=(x + 20, y + 20),
        end=(x + width - 20, y + height - 20),
    )
    point(*aimed.get("Name", first))
    click()
    for char in "Ada":
        tap(key(char)) if char.islower() else tap(key("Shift_L"), key(char.lower()))
    tap(key("Control_L"), key("s"))
    time.sleep(2.0)  # long enough to become a Pause, and then a wait
    if second is not None:
        sx, sy, swidth, sheight = second
        point(sx + swidth // 2, sy + sheight // 2)
        click()
        # ...and back, which is the case a recording cannot replay without an
        # explicit raise: injected input goes wherever focus already is.
        point(*first)
        click()
    point(*last)
    click()
    click(3)
    # The drag comes last on purpose. Dragging a blank part of a window with
    # no window manager drags the *window*, and a scenario that moves the
    # thing it is clicking on invalidates every coordinate after it.
    drag(x + 40, y + 60, x + 200, y + 60)
    xtest.fake_input(connection, X.ButtonPress, 4)
    xtest.fake_input(connection, X.ButtonRelease, 4)
    connection.sync()
    time.sleep(0.5)
    # The panic key, which is also the only way a real recording ends without
    # the terminal it was started from. Exercised here rather than described --
    # and pressed *twice*, because the default chord is two presses: a single
    # press that never finds a second is handed on and recorded as the
    # application's own keystroke, which is the behaviour that keeps "press
    # Escape to close the dialog" recordable. This used to tap it once and let
    # the watchdog end the run, so the stop key was never exercised at all.
    tap(key("Pause"))
    time.sleep(0.4)
    tap(key("Pause"))
    time.sleep(0.5)
    connection.close()


def check(display: str, record_motion: bool = False, do_replay: bool = True) -> int:
    """Capture, render, replay, and report. Returns the process exit status.

    Driven through `Recorder` rather than the capture backend alone, so the
    window resolver, the environment block and the panic key are exercised too
    -- a bare `Normalizer` resolves nothing, which leaves every inference rule
    with no evidence to work from and proves much less than it appears to.

    `record_motion` turns on the one setting whose cost is the reason this
    check has a note about falling behind in it at all: every pointer position
    is resolved and emitted, rather than only where the pointer rested.
    """
    os.environ["DISPLAY"] = display
    reason = unavailable_reason()
    if reason is not None:
        raise Failure(reason)

    app = start_app(display)
    second_app = start_second_window(display)
    settings = Settings(
        display=display,
        record_raw=True,
        stop_key="Pause",
        record_motion=record_motion,
    )
    recorder = Recorder(settings=settings)
    recorder.start()
    print(f"capturing on {display}")
    resolver = recorder._resolver
    print(f"resolver:  {type(resolver).__name__}")
    for note in recorder.recording.environment.notes:
        print(f"    note: {note}")

    # Injection runs alongside `run()`, which blocks until the panic key. The
    # timer is only a safety net for a run that never sees it.
    time.sleep(0.5)
    rectangle = app_rectangle(display, APP_TITLE)
    print(f"application at: {rectangle}")
    second = None
    if second_app is None:
        print("no second window (PyGObject missing); window switching uncovered")
    else:
        try:
            second = app_rectangle(display, SECOND_TITLE)
            print(f"second window at:  {second}")
        except Failure as exc:
            print(f"second window unusable, switching uncovered: {exc}")
    targets = control_points(display, APP_TITLE)
    if targets:
        print(f"aiming clicks at {len(targets)} named control(s): {targets}")
    else:
        print("no named controls to aim at; clicking window geometry instead")
    sender = threading.Thread(
        target=send_input, args=(display, rectangle, second, targets), daemon=True
    )
    watchdog = threading.Timer(30.0, recorder.stop)
    sender.start()
    watchdog.start()
    try:
        recording = recorder.run()
    finally:
        watchdog.cancel()
        recorder.stop()
        # stop(), not bare terminate(): it waits for each app to actually
        # exit (escalating to kill), so the capture windows are gone before
        # replay() relaunches applications with the identical titles. A
        # capture-phase window still mapped when the replay scene is built
        # would briefly double a title and let a lookup bind the dying one.
        for process in (app, second_app):
            if process is not None:
                stop(process)

    report(recording)

    recording.events = infer_synchronization(recording.events)
    print("inferred:  ", [type(e).__name__ for e in recording.events])
    added = [e for e in recording.events if e.origin is Origin.INFERRED]
    print(f"synchronization added: {len(added)}")

    source = generate(recording)
    print("\n" + source)
    problems = validate(source)
    print("validate:", problems or "clean")
    problems += round_trip(recording, source)
    if do_replay:
        problems += replay(source, display)
    else:
        print("replay: skipped (--no-replay)")
    return 1 if problems else 0


def report(recording: Recording) -> None:
    """Print what the capture actually saw, before anything is inferred from it.

    Kept apart from `check` because the two answer different questions. This
    one is the diagnostic a failing run is read for -- which events arrived,
    which of them resolved to a window and an element, and what the resolver
    warned about -- and it is the half that grows every time a live run
    surprises us.
    """
    print(f"\ncaptured {len(recording.raw)} raw events")
    for event in recording.raw[:40]:
        button = f"button {event['button']}" if event["button"] else ""
        name = event["keysym"] or button
        print(
            f"    {event['kind']:15} {name:12} at ({event['x']},{event['y']})"
            f"{'  text=' + repr(event['text']) if event['text'] else ''}"
        )
    if not recording.raw:
        raise Failure(
            "the server accepted the recording context but delivered no events; "
            "on a rootless XWayland this is expected, because XTEST cannot "
            "inject there -- run against Xvfb instead"
        )

    print("\nnormalized:", [type(e).__name__ for e in recording.events])
    windows = {
        t.window.title or t.window.app_id
        for t in (getattr(e, "target", None) for e in recording.events)
        if t is not None and t.window is not None
    }
    elements = {
        f"{t.element.role} {t.element.name!r}"
        for t in (getattr(e, "target", None) for e in recording.events)
        if t is not None and t.element is not None
    }
    for event in recording.events:
        target = getattr(event, "target", None)
        if target is not None:
            window = target.window
            print(
                f"    ({target.x},{target.y}) -> window "
                f"{(window.title if window else None)!r} "
                f"geometry={window.geometry if window else None}"
            )
    print("windows resolved: ", sorted(windows) or "none")
    print("elements resolved:", sorted(elements) or "none")
    for event in recording.events:
        target = getattr(event, "target", None)
        if target is not None and target.element is not None:
            window_pid = target.window.pid if target.window else None
            print(
                f"    element {target.element.role!r} pid={target.element.pid} "
                f"extents={target.element.extents} | window pid={window_pid} "
                f"geometry={target.window.geometry if target.window else None}"
            )
    print("screens:", recording.environment.screens)
    for event in recording.events:
        route = getattr(event, "route", None)
        if route:
            print(
                f"    route: {len(route)} points recorded in a {type(event).__name__}"
            )
    for note in recording.environment.notes:
        print(f"    note: {note}")


def replay(source: str, display: str) -> list[str]:
    """Run the generated script against fresh windows, and report what failed.

    The half this check never had: it recorded, generated and validated, but
    the script itself had never been *run* -- while the win32 check replays by
    default -- so a script could validate clean, run clean by hand months
    later, and still have been shipped by a green check that proved only its
    syntax. The windows the recording was made against are gone by now (the
    capture half terminates them), so the scene is rebuilt the way a replay in
    anger would rebuild it: same applications, same titles, asked for in the
    same places.

    What exit 0 proves is everything the script asserts on its own behalf:
    every `expect_window` found its window, every element lookup resolved, and
    no call named an API the installed pyguitest lacks. The rectangle check
    afterwards is the cheap scene read a bare server allows -- the window the
    script drove is still there and still answerable, so the run did not end
    by destroying what it was aimed at.
    """
    app = start_app(display)
    # Started inside the try, after `second_app = None`, so that a failure
    # in start_second_window() cannot leak the app already running: the
    # finally below then stops it. `stop` (not bare terminate) escalates to
    # kill after 5s, for the reason its own docstring gives -- an app slow
    # on SIGTERM would otherwise be left on the private server.
    second_app = None
    try:
        second_app = start_second_window(display)
        fd, name = tempfile.mkstemp(suffix=".py")
        os.close(fd)
        script = Path(name)
        pins = replay_backends()
        print(f"replay: pinned to {pins} -- see `replay_backends`")
        script.write_text(pin_backends(source, pins), encoding="utf-8")
        try:
            result = subprocess.run(
                [sys.executable, str(script)],
                capture_output=True,
                text=True,
                timeout=120,
                env=app_environment(display),
            )
        except subprocess.TimeoutExpired:
            return ["the replay did not finish within 120s"]
        finally:
            script.unlink(missing_ok=True)
        if result.returncode != 0:
            print("replay stdout:\n", result.stdout)
            print("replay stderr:\n", result.stderr)
            return [f"the replay exited {result.returncode}"]
        try:
            app_rectangle(display, APP_TITLE)
        except Failure as exc:
            return [f"after the replay, the application window is gone: {exc}"]
        print("replay: PASS -- the generated script ran clean against fresh windows")
        # The question exit 0 cannot answer: did the application end up in
        # the state the recording describes? Read before the finally below
        # tears the scene down -- the windows have to be standing. A session
        # with no accessible tree reports SKIP, since the coordinate half of
        # this replay is still worth having there.
        state = app_state(
            display, {process.pid for process in (app, second_app) if process}
        )
        if state is None:
            print("   state: SKIP -- no accessible tree to read it from")
            return []
        print(f"   fields: {state}")
        landed = [name for name, text in state if TYPED_TEXT in text]
        if not landed:
            return [
                f"no entry holds {TYPED_TEXT!r} -- the script exited 0 and the "
                f"keystrokes reached nothing. Entries: {state}"
            ]
        print(f"   {TYPED_TEXT!r} landed in {', '.join(landed)}")
        return []
    finally:
        for process in (app, second_app):
            if process is not None:
                stop(process)


def round_trip(recording: Recording, source: str) -> list[str]:
    """Save the recording, read it back, and check it renders the same.

    The claim `--regenerate` rests on: a recording is the durable artifact and
    the script is derived from it, so a saved one has to render to the same
    thing on a later run. Only ever checked against events built in a test
    before this; here it is a real capture, with real windows, elements,
    timings and environment in it.
    """
    with tempfile.TemporaryDirectory() as directory:
        path = Recording(
            events=recording.events,
            environment=recording.environment,
            started_at=recording.started_at,
        ).save(Path(directory) / "recording.json")
        again = generate(Recording.load(path))
    if again == source:
        print("round trip:", f"{path.name} re-rendered identically")
        return []
    print("round trip: FAILED, the saved recording renders differently")
    return ["a saved recording did not re-render to the same script"]


def main() -> int:
    """Parse arguments, run the check, and tear down whatever it started."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--display",
        help="an X server already running, private or a test machine's own "
        "desktop; without this a private one is started and stopped",
    )
    parser.add_argument("--number", type=int, default=99, help="display for Xvfb")
    parser.add_argument(
        "--record-motion",
        action="store_true",
        help="record every pointer position rather than only the rests, which is "
        "the setting whose cost this check exists to measure",
    )
    parser.add_argument(
        "--no-replay",
        action="store_true",
        help="skip running the generated script against fresh windows -- the "
        "half that proves it does what it says, kept skippable for a machine "
        "whose pyguitest cannot inject on the private server",
    )
    args = parser.parse_args()

    try:
        on_desktop_bus = args.display is not None and publishes_a11y_bus(args.display)
    except Failure as exc:
        # The probe runs before the main try below, so without this a bad
        # --display surfaced as a raw Xlib traceback instead of the same
        # one-line exit every later precondition gets.
        print(f"live-capture-check: {exc}", file=sys.stderr)
        return 2
    if not on_desktop_bus:
        reexec_on_a_private_bus()
    server = None
    a11y: list[subprocess.Popen[bytes]] = []
    try:
        display = args.display
        if display is None:
            server = start_server(args.number)
            display = f":{args.number}"
        # Before the accessibility daemons, not after. The registry injects
        # input into whichever display it was started on, so one started here
        # with the developer's own DISPLAY still set is attached to the desktop
        # they are sitting in front of -- and one started with none can click
        # into nothing while every call still reports success, which is how a
        # replay that did nothing came to exit 0 on GhostBSD.
        os.environ["DISPLAY"] = display
        # Held for the whole run: see `claim_window_manager` for what a
        # server with no manager does to the composite's window family. It
        # declines where a manager already claims the server, so a real
        # desktop passed as `--display` keeps its own.
        wm_claim = claim_window_manager(display)  # noqa: F841 - held on purpose
        a11y = start_a11y_bus()
        # "private" means a bus that can actually resolve an element, not a
        # launcher that was spawned. Two different ways it cannot: a process
        # that exited during start-up, and `at-spi2-registryd` not being
        # installed at all -- in which case `start_a11y_bus` starts only the
        # launcher and every process in the list is alive. Either way a run
        # that named nothing used to read as a pass with elements on.
        print("accessibility bus:", _a11y_verdict(a11y, display))
        return check(
            display, record_motion=args.record_motion, do_replay=not args.no_replay
        )
    except Failure as exc:
        print(f"live-capture-check: {exc}", file=sys.stderr)
        return 2
    finally:
        # The bus goes before the server it was started beside, and the
        # registry before the launcher that owns the bus it is registered on.
        for process in (*reversed(a11y), server):
            if process is not None:
                stop(process)
        # After the daemons that hold sockets in it, never before.
        own_runtime = os.environ.get(OWN_RUNTIME)
        if own_runtime:
            shutil.rmtree(own_runtime, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
