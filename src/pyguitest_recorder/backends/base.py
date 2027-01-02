"""The capture interface, and the raw event every backend produces.

Capture is the one thing pyguitest does not do. pyguitest injects input;
`Capability.INPUT_STATE_QUERY` -- reading global keyboard or pointer state --
sits in its tier 6, "deliberately prevented", described there as what a
keylogger reads. That is not an oversight to work around: no ordinary Wayland
client can observe another client's input, on any compositor, and no backend
added later will change it.

X11 is not the only exception, which is why three backends sit behind this
interface now: XRecord for the X11 stream, the low-level Windows hooks for
`WH_KEYBOARD_LL`/`WH_MOUSE_LL`, and a `CGEventTap` at the HID tap on macOS —
each one a stream the platform publishes to a process that asks for it.
`RawEvent` is deliberately free of all three vocabularies, which is what let
the later two arrive without the normalizer changing: an acquisition layer that
is none of them — AT-SPI events being the plausible one, since those behave
identically under Wayland — can feed the same normalizer.
"""

from __future__ import annotations

import queue
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

__all__ = [
    "PORTABLE_BASE_KEYS",
    "RawEvent",
    "RawKind",
    "CaptureBackend",
    "CaptureUnavailable",
    "drain_from",
    "pending_from",
]

CANONICAL_KEYS = {
    "Page_Up": "Prior",
    "Page_Down": "Next",
    "KP_Page_Up": "KP_Prior",
    "KP_Page_Down": "KP_Next",
}
"""Keys X11 gives two names, and the one every capture backend records."""

PORTABLE_BASE_KEYS = frozenset(
    {"Tab", "Print", "Pause", "Alt_L", "Alt_R", "Shift_L", "Shift_R"}
)
"""Named keys a *shifted* keysym may be rewritten to as its base spelling.

`RawEvent.base_keysym` is offered wherever both keysyms name a character --
`equal` under a `plus` -- and that rule, on its own, declined every pair whose
members are both *keys*. Two of those are real and common: Shift+Tab resolves
to `ISO_Left_Tab` and Shift+Print to `Sys_Req` (Shift+Pause to `Break` on the
X11 path), and all three of those shifted names are refused by pyguitest's
uinput, win32 and macquartz backends -- so a recorded Ctrl+Shift+Tab, which is
"previous tab" in every browser and editor there is, generated
`gui.send_keys("^(+({ISO_Left_Tab}))")` and raised on three of the five
backends that resolve a name.

The pairs that must keep declining are the keypad's. With Num Lock on, the
keypad 7 resolves to `KP_7` while level 0 of that key is `KP_Home` -- the
key's *other legend*, not an unshifted spelling of this one -- and carrying it
as a base renames a recorded Ctrl+KP_7 to a key uinput, win32 and macquartz
have no name for at all, which is the very failure a base spelling exists to
prevent. Nothing readable from the keysyms separates the two cases, so what
separates them here is the one thing that actually matters: whether the base
is a name a replay can press. `Tab`, `Print` and `Pause` are names this
package already records plain presses of, so substituting one introduces no
refusal the plain key does not already have (`Print` and `Pause` have no key
on a Mac, which is true of `Sys_Req` and `Break` as well). `KP_Home`,
`KP_Delete` and the rest of the keypad's level-0 legends are not.

The three are the measured level-0 names of every named shift pair a standard
PC keymap carries -- enumerated over a live US keymap, where the only others
were the keypad's and two vendor keycodes above 200 whose shifted member is a
hex keysym nothing can press either way. `tests/test_keysyms.py` is the
authority that each name here really does resolve on every replay backend;
this set must stay a subset of the vocabulary that file holds to them, and a
name added here without going through that check is a name that can raise at
replay.

`Alt_L` and `Alt_R` are here because a PC keymap puts `Meta_L`/`Meta_R` on their
shift level, so Alt pressed while Shift is down arrives as Meta -- a different
modifier, and the chord built on it pressed the Windows key. `Shift_L` and
`Shift_R` carry `ISO_Next_Group` there on a keymap that switches layouts with
Alt+Shift."""

RawKind = Literal[
    "motion",
    "button_press",
    "button_release",
    "scroll",
    "key_press",
    "key_release",
]


class CaptureUnavailable(Exception):
    """This machine cannot capture input the way this backend needs to."""


@dataclass(frozen=True)
class RawEvent:
    """One observed input event, before any interpretation.

    `keysym` is an X keysym name such as `Return` or `Control_L`, which is
    also the vocabulary `Session.press_key` accepts, so key names survive the
    whole pipeline unchanged. `text` is the character the key produced when it
    produced one, which is what the normalizer coalesces into typed strings.

    `base_keysym` is the *unshifted* name of the same physical key, carried
    only where it differs from `keysym` -- `equal` beside a `plus` that Shift
    produced. Two names for one press, because the two consumers want
    different ones: a run of typing wants the character that was typed, and a
    chord has to name a key `Session.press_key` will accept, which a shifted
    character is not: `uinput`, `win32`, `macquartz` and the portal transport
    all refuse `plus` by name. None means
    "the keysym above is already the base spelling", which is the answer for
    every key that is not a shifted character and for every backend that does
    not fill this in. See `analyzer/normalize.py`'s `_on_key_press`, which is
    where the choice between the two is made.

    `keycode` identifies the *physical* key in whatever numbering the backend
    reads -- an X keycode, an evdev code, a Windows virtual key, a Mac virtual
    keycode -- and 0 means "not said". It is only ever compared with another
    `keycode` of the same recording. A release has to be paired with its press
    by this and not by `keysym`, because the name a key resolves to depends on
    what else is down: Shift then Alt, with Shift let go first, presses
    `Meta_L` and releases `Alt_L`. See `HeldModifiers`.

    `injected` is False everywhere except the win32 backend, which is the one
    capture source that can actually tell: `KBDLLHOOKSTRUCT`/`MSLLHOOKSTRUCT`
    carry `LLKHF_INJECTED`/`LLMHF_INJECTED`, a bit XRecord has no equivalent
    of. It is recorded rather than acted on here -- see backends/win32.py's
    module docstring for why dropping an injected event silently would be the
    wrong call, and why marking it and moving on is the right one.
    """

    kind: RawKind
    timestamp: float
    x: int = 0
    y: int = 0
    screen: int = 0
    button: int = 0
    dx: int = 0
    dy: int = 0
    keysym: str = ""
    text: str = ""
    base_keysym: str | None = None
    injected: bool = False
    keycode: int = 0

    def to_dict(self) -> dict[str, object]:
        """Serialize for the raw diagnostic log."""
        return {
            "kind": self.kind,
            "timestamp": round(self.timestamp, 6),
            "x": self.x,
            "y": self.y,
            "screen": self.screen,
            "button": self.button,
            "dx": self.dx,
            "dy": self.dy,
            "keysym": self.keysym,
            "text": self.text,
            "base_keysym": self.base_keysym,
            "injected": self.injected,
            "keycode": self.keycode,
        }


@runtime_checkable
class CaptureBackend(Protocol):
    """A source of raw input events."""

    name: str

    needs_cooperative_stop: bool
    """Whether an async exception can kill this backend's consuming thread.

    True for a backend whose consumer keeps unprotected per-call state an
    exception delivered mid-request corrupts -- python-xlib's XRecord
    connection is the measured case: interrupted mid-request, it believes
    another thread is still receiving, and the tail collection that reuses
    the connection spins forever (a recording that would not stop 90
    seconds after SIGTERM). The Recorder reads this to decide whether an
    interrupt must ask for a stop the way the stop key does, from another
    thread, rather than raise into `run` -- by attribute rather than by
    backend *name*, the same shape `pending`/`stop_pressed_at` take, so a
    future backend with the same fragile consumer (a second X-based
    capture, a D-Bus-pumping one with per-call connection state) declares
    it next to the consumer that needs it instead of waiting for the
    shared Recorder to learn its name.
    """

    def start(self) -> None:
        """Begin capturing. Raises CaptureUnavailable if it cannot."""

    def events(self) -> Iterator[RawEvent]:
        """Yield raw events until `stop` is called."""

    def drain(self) -> Iterator[RawEvent]:
        """Yield what has already been captured, without waiting for more.

        `events` blocks, which is right for the recording loop and wrong at the
        end of it: a run that was interrupted has to be able to keep whatever
        arrived before the interrupt, and waiting for input that is not coming
        would throw it away instead. A backend with nothing buffered yields
        nothing and returns immediately.
        """

    def pending(self) -> list[RawEvent]:
        """What capture has delivered and nothing has consumed yet, oldest first.

        Read-only: the queue is left exactly as it was, because the consumer
        is another thread and goes on taking from it. `pending_from` is the
        implementation every backend here uses.

        Part of the protocol rather than one backend's extra, because the
        analyzer's answer changes when it is missing. `_focus_untrusted` asks
        for this to decide whether a late focus read can be trusted, and with
        no answer it has to assume the worst -- so on the three backends that
        did not implement it, *any* typing that began more than the focus lag
        behind consumption was dropped from the script and replaced with a
        secret binding noting it might have been a password. The same run on
        x11 was kept. The threshold is routinely crossed: the resolver's own
        docstring puts a focus read at ~400ms on a busy desktop and ~1.2s on
        KWin, so Windows, macOS and Wayland recordings were quietly losing
        typed text that X11 recordings kept.
        """

    @property
    def stop_pressed_at(self) -> float | None:
        """When the stop key completed, on the capture clock, or None.

        A backend that recognises the stop chord as it captures it sets this and
        ends the stream there, so a recording ends where the press was made
        rather than where the consumer finally reached it. That distinction is
        the whole of the note a lagging recording carries: a run that ended at
        the press has everything before it, and one interrupted some other way
        may not. A backend that does not recognise the chord leaves this None
        and the consumer's own recogniser ends the recording.
        """

    def stop(self) -> None:
        """Stop capturing and release the display connection."""


def pending_from(source: queue.Queue[Any]) -> list[RawEvent]:
    """`CaptureBackend.pending` over a backend's own event queue.

    A copy taken under the queue's own lock, leaving the queue exactly as it
    was. Anything that is not a `RawEvent` is left out: the end-of-stream
    marker and a pump's exception are not events, and the caller is asking
    what input is waiting.

    Shared rather than reimplemented per backend because all four keep a
    plain `queue.Queue` and the answer has to mean the same thing on each --
    the analyzer treats "no answer" as "assume focus moved", so a backend
    that quietly lacked this cost its recordings their typed text.
    """
    with source.mutex:
        queued = list(source.queue)
    return [item for item in queued if isinstance(item, RawEvent)]


def drain_from(source: queue.Queue[Any], sentinel: Any) -> Iterator[RawEvent]:
    """`CaptureBackend.drain` over a backend's own event queue.

    Yields what capture has already delivered, without waiting for more.
    The queue is read once, up to the size it had when the first event was
    asked for -- this is a generator, so `qsize()` runs at the first
    `next()` rather than at the call. That bound is what ends an
    interrupted run at the interrupt: draining until `Empty` absorbed
    post-interrupt input for as long as input kept coming (measured against
    live evdev with a producer still typing: bounded, 402 events in 1.49s
    and the rest left in the queue; unbounded, 5043 events and still going
    at a 16s safety cutoff).

    `sentinel` is the backend's own end-of-stream marker, put back rather
    than swallowed so a reader that calls `events` afterwards still
    terminates. An error the pump queued is skipped: `events` raises it,
    but here the run is already over and this exists to salvage what
    arrived before the failure -- raising would throw away the events
    queued behind it, which are the point.

    Shared for `pending_from`'s reason: all four backends keep a plain
    `queue.Queue`, and what an interrupted recording salvages has to mean
    the same thing on each. The four hand copies had already diverged --
    three byte-identical, and the wayland one with its own sentinel
    spelling and no error-skip branch -- so a fix to the bound or the
    re-queue made in one file left the other platforms salvaging a
    different tail.
    """
    for _ in range(source.qsize()):
        try:
            item = source.get_nowait()
        except queue.Empty:  # pragma: no cover - qsize raced a consumer
            return
        if item is sentinel:
            source.put(sentinel)
            return
        if isinstance(item, Exception):
            continue
        yield item
