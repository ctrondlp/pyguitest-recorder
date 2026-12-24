#!/usr/bin/env python3
"""Record real input on a native Wayland desktop, end to end, and replay it.

The Wayland counterpart of `live-capture-check.py` (X11),
`win32-live-capture-check.py` and `macos-live-capture-check.py`, and the
last platform to get one: the whole pipeline -- capture below the
compositor, normalize, infer, generate, validate, **replay** -- run over a
real GTK3 window (`gtk3_wayland_probe.py`), with every consequence read
back. A script can validate clean and still do the wrong thing; the probe's
menu action retitles its window and its button flips a label, so the replay
is held to what it *did*, not to whether it raised.

Unlike the X11 check there is no private, throwaway server to hide on: this
touches the desktop you are at, exactly as the win32 and macOS checks do.
The evdev capture reads every input device on the seat, so leave the
keyboard alone while it runs.

Three pieces of measured Wayland physics shape how this drives the probe:

- **Injection is its own uinput device, never `gui.type_text`.** On a
  wtype-ranked session (COSMIC) pyguitest types through the
  virtual-keyboard protocol, which evdev capture cannot see -- one session,
  two transports, and the typed text silently absent from the recording. A
  person's real keyboard is an evdev device; the check's injector has to be
  one too.
- **The menu item is chosen with Down+Enter, not a click.** A popup's
  geometry is unknowable from outside: COSMIC refuses popup extents typed
  (a second window of the application it cannot place), and GTK reports
  them in the overlay's own space -- pyguitest now refuses that typed too.
  The keystrokes are real recorded input and replay deterministically on
  every compositor; the generated script names the *opener* through the
  waiting locator either way.
- **The probe's a11y bridge attaches well after the window maps** (1-2.5s
  on the fleet), and events never emitted cannot be recovered by any later
  pass -- so the check settles before recording.

The typed text may come back attributed to the named entry, or -- on a
session lagging hard enough that focus cannot be trusted -- withheld as a
`SECRET_*` environment demand, which is the recorder failing closed exactly
as documented. The check reports which, supplies the secret at replay, and
passes either way; what it will not pass is text embedded without
attribution.

    scripts/wayland-live-capture-check.py              # record, replay
    scripts/wayland-live-capture-check.py --no-replay  # skip the playback

Needs a native Wayland session (WAYLAND_DISPLAY, the session D-Bus and
XDG_CURRENT_DESKTOP exported when run over ssh), the `input` group,
python-evdev, and gi with GTK 3.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pyguitest

from pyguitest_recorder.config import Settings
from pyguitest_recorder.generator import generate, validate
from pyguitest_recorder.model import Recording
from pyguitest_recorder.recorder import Recorder

PROBE_SCRIPT = Path(__file__).resolve().with_name("gtk3_wayland_probe.py")

APP_TITLE = "Recorder Check"

ATTACH_SETTLE = 2.5
"""Seconds between the probe's window appearing and the recording starting:
the GTK a11y bridge attaches well after the map, and a click before that
emits no effects for the resolver to name it by."""


class Failure(RuntimeError):
    """A step that invalidates the whole check."""


def start_probe(gui: pyguitest.Session, title: str) -> subprocess.Popen[bytes]:
    """Launch the probe and wait until the desktop lists it."""
    process = subprocess.Popen(
        [sys.executable, str(PROBE_SCRIPT), "--title", title],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if gui.wait_for_window(title, timeout=25) is None:
        process.terminate()
        raise Failure(f"probe window {title!r} never appeared")
    time.sleep(ATTACH_SETTLE)
    return process


def stop_probe(process: subprocess.Popen[bytes]) -> None:
    """End the probe, forcefully if it ignores the terminate."""
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


def center(extents: tuple[int, int, int, int]) -> tuple[int, int]:
    """The midpoint of an (x, y, width, height) rectangle."""
    return extents[0] + extents[2] // 2, extents[1] + extents[3] // 2


def drive(gui: pyguitest.Session, injector) -> None:
    """The canonical interaction, through the injector's real input."""

    def tap(key: str) -> None:
        injector.press_key(key)
        time.sleep(0.05)
        injector.release_key(key)

    def click_at(point: tuple[int, int]) -> None:
        injector.move_mouse(*point)
        time.sleep(0.15)
        injector.press_button(1)
        time.sleep(0.05)
        injector.release_button(1)

    button = gui.expect_element(role="push button", name="Click Me", timeout=10)
    click_at(center(gui.extents(button)))
    time.sleep(0.5)

    entry = gui.expect_element(name="Name", timeout=10)
    click_at(center(gui.extents(entry)))
    time.sleep(0.4)
    injector.type_text("Ada")
    time.sleep(0.6)

    opener = gui.expect_element(name="Actions", timeout=10)
    click_at(center(gui.extents(opener)))
    time.sleep(1.2)  # the popup's open animation on a loaded VM
    tap("Down")
    time.sleep(0.3)
    tap("Return")
    time.sleep(1.4)


def record(gui: pyguitest.Session, title: str) -> Recording:
    """One recorded run of the canonical interaction, consequences proven."""
    from pyguitest.backends import uinput

    region = gui.backend.desktop_region()
    injector = uinput.UinputBackend(screen_size=region[2:] if region else (1920, 1080))
    recorder = Recorder(settings=Settings(backend="wayland"))
    collected: list[Recording] = []
    recorder.start()
    # Daemon, so a consumer that never finishes cannot keep the process
    # alive past the timed join below: the Failure raised there must END
    # the check, not hand it to an interpreter exit that waits forever.
    worker = threading.Thread(
        target=lambda: collected.append(recorder.run()), daemon=True
    )
    worker.start()
    time.sleep(0.8)
    try:
        drive(gui, injector)
    finally:
        recorder.stop()
        worker.join(timeout=30)
        injector.close()
    if worker.is_alive() or not collected:
        raise Failure("the recorder's consumer never finished")
    if gui.wait_for_window(title + "-DONE", timeout=5) is None:
        raise Failure("the recorded menu choice fired nothing (no retitle)")
    return collected[0]


def coordinate_fallbacks(recording: Recording) -> list[str]:
    """Every pointer action that kept a coordinate, with the recorder's why."""
    lines = []
    for event in recording.events:
        target = getattr(event, "target", None)
        if target is None or type(event).__name__ not in ("Click", "Drag"):
            continue
        if target.element is None:
            lines.append(
                f"{type(event).__name__} at ({target.x}, {target.y}): "
                f"{target.reason or 'no reason recorded'}"
            )
    return lines


def typed_text_shape(source: str) -> str:
    """How the script writes the typed text: "named", "withheld", or "".

    Read off the AST, not with substrings or squeezed-whitespace regexes:
    both of those changed or ignored the literals they were meant to check
    (squeezing turned `set_text("A da")` and a field named "Na me" into the
    accepted spellings, and `"SECRET_" in source` passed on the binding line
    alone while an unattributed literal did the typing). The parse tree
    survives any formatter wrapping and reads every literal exactly.

    "named" demands the one attributed call: `.set_text("Ada")` whose
    receiver is `text_field("Name", ...)`. "withheld" demands the text-
    writing call itself take a `SECRET_n` variable. Any text-writing call
    that carries a string literal not attributed to the Name field -- a
    `type_text("Ada")` after a focus, a `set_text` on some other field --
    disqualifies the script outright, because that is the exact unattributed
    shape this check exists to fail.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ""  # validate() already reports the syntax error itself
    named = withheld = stray_literal = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in ("set_text", "type_text"):
            continue
        arg = node.args[0] if node.args else None
        if isinstance(arg, ast.Name) and re.fullmatch(r"SECRET_\d+", arg.id):
            withheld = True
            continue
        if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
            continue
        receiver = node.func.value
        attributed = (
            node.func.attr == "set_text"
            and isinstance(receiver, ast.Call)
            and isinstance(receiver.func, ast.Attribute)
            and receiver.func.attr == "text_field"
            and receiver.args
            and isinstance(receiver.args[0], ast.Constant)
            and receiver.args[0].value == "Name"
        )
        if attributed and arg.value == "Ada":
            named = True
        else:
            stray_literal = True
    if stray_literal:
        return ""
    if named:
        return "named"
    return "withheld" if withheld else ""


def check_shapes(source: str) -> list[str]:
    """The locator forms a Wayland recording is expected to produce."""
    canon = source.replace("'", '"')  # formatting may be ruff-less here
    problems = []
    if 'button("Click Me"' not in canon:
        problems.append("the button click is not named")
    shape = typed_text_shape(source)
    if shape == "named":
        pass  # attributed to the entry, the ordinary outcome
    elif shape == "withheld":
        print(
            "typed text: WITHHELD (focus distrusted under lag -- the "
            "documented fail-closed path; the replay supplies SECRET_1)"
        )
    else:
        problems.append("the typed text is neither attributed nor withheld")
    if "expect_element" not in canon or '"Actions"' not in canon:
        problems.append("the menu opener is not a waiting locator")
    return problems


def replay(gui: pyguitest.Session, source: str, title: str) -> list[str]:
    """Run the generated script against a fresh probe, and hold it to effects."""
    probe = start_probe(gui, title)
    try:
        fd, name = tempfile.mkstemp(suffix=".py")
        os.close(fd)
        script = Path(name)
        script.write_text(source, encoding="utf-8")
        environment = dict(os.environ, SECRET_1="Ada")
        result = subprocess.run(
            [sys.executable, str(script)],
            env=environment,
            capture_output=True,
            text=True,
            timeout=150,
        )
        script.unlink(missing_ok=True)
        if result.returncode != 0:
            print("replay stderr:\n", result.stderr)
            return [f"replay exited {result.returncode}"]
        problems = []
        if gui.wait_for_window(title + "-DONE", timeout=8) is None:
            problems.append("the replayed menu choice fired nothing")
        try:
            gui.expect_element(role="label", name="clicked", timeout=5)
        except Exception:  # noqa: BLE001 - absence is the finding, typed or not
            problems.append("the replayed button click did not land")
        # The entry's CONTENT, not the script's source: both text paths end
        # in "Ada" against a fresh probe -- the attributed path types the
        # literal, the withheld path renders SECRET_1 and the environment
        # above supplies it -- so anything else means the replay dropped or
        # misrouted the text, however clean the source looked.
        typed: str | None
        try:
            entry = gui.expect_element(role="entry", name="Name", timeout=5)
            typed = entry.text or ""
        except Exception:  # noqa: BLE001 - absence is the finding, typed or not
            typed = None
        if typed != "Ada":
            problems.append(
                f"the replayed text did not land: the entry reads {typed!r}"
            )
        if not problems:
            print(
                "replay: PASS -- the named button, the typed text and the "
                "menu choice all landed against a fresh window"
            )
        return problems
    finally:
        stop_probe(probe)


def check(*, do_replay: bool) -> int:
    """Capture, render, and (optionally) replay. Returns the exit status."""
    title = f"{APP_TITLE} {os.getpid()}"
    gui = pyguitest.connect()
    probe = start_probe(gui, title)
    try:
        recording = record(gui, title)
    finally:
        stop_probe(probe)

    fallbacks = coordinate_fallbacks(recording)
    print(f"coordinate fallbacks: {len(fallbacks)}")
    for line in fallbacks:
        print(f"  {line}")

    source = generate(recording)
    print(source)
    problems = validate(source)
    print("validate:", problems if problems else "clean")
    failures = [str(p) for p in problems]
    failures += check_shapes(source)
    if do_replay and not failures:
        # The same title, against a fresh probe: the generated script binds
        # the window with an exact-match window_element, and the recorded
        # probe is gone by now, so there is nothing to collide with.
        failures += replay(gui, source, title)
    gui.close()
    for failure in failures:
        print(f"FAILED: {failure}")
    return 1 if failures else 0


def main() -> int:
    """Parse the flags and run the check, Failure as exit 2."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-replay", action="store_true")
    options = parser.parse_args()
    try:
        return check(do_replay=not options.no_replay)
    except Failure as exc:
        print(f"wayland-live-capture-check: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
