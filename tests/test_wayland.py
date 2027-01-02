"""The Wayland/evdev capture path, with most of it driven on any machine.

Like tests/test_macos.py, the decode half -- turning a kernel event into a
`RawEvent`, naming a key by its keysym, accumulating relative motion, dropping
autorepeat -- needs no hardware and runs everywhere `evdev` imports. Only the
round-trip tests need real device nodes (a virtual `uinput` device read back
through `/dev/input`), and they skip when the `input`-group permission tier is
absent, the way the formatter-dependent tests skip without `ruff`.

The keysym table test reaches across repositories: a recording's key names are
only useful if the pyguitest that replays them can press them.
"""

from __future__ import annotations

import contextlib
import glob
import os
import selectors
import subprocess
import sys
import textwrap
import threading
import time
import types

import pytest

# `importorskip` only catches ImportError, but FreeBSD ships an `evdev` whose
# `ecodes` raises KeyError at import (a partial build), and this whole file is
# Linux-only -- so skip the module on *any* evdev failure, including the import
# of `_evdev_keysyms`, which does its own module-scope `from evdev import`.
try:
    import evdev
    from evdev import ecodes as e

    from pyguitest_recorder.backends._evdev_keysyms import keysym_and_text
except Exception as exc:  # noqa: BLE001
    pytest.skip(f"evdev is not usable here: {exc}", allow_module_level=True)

from pyguitest_recorder.analyzer import Normalizer
from pyguitest_recorder.backends import wayland as wayland_module
from pyguitest_recorder.backends._xkb import XkbTranslator
from pyguitest_recorder.backends.base import CaptureBackend, RawEvent
from pyguitest_recorder.backends.wayland import WaylandCaptureBackend


class _FakeEvent:
    """A kernel input_event the decoder can read, with no device behind it."""

    def __init__(self, type_, code, value, ts=1000.0):
        self.type, self.code, self.value, self._ts = type_, code, value, ts

    def timestamp(self):
        return self._ts


def _drain(backend):
    return list(backend.drain())


def _feed(backend, *events):
    for ev in events:
        backend._decode(e, ev)


class TestProtocol:
    def test_satisfies_capture_backend_protocol(self):
        assert isinstance(WaylandCaptureBackend([]), CaptureBackend)

    def test_name_is_stable(self):
        assert WaylandCaptureBackend([]).name == "wayland-evdev"


class TestKeyDecode:
    def test_letter_key_press_carries_keysym_and_text(self):
        b = WaylandCaptureBackend([])
        _feed(b, _FakeEvent(e.EV_KEY, e.KEY_H, 1))
        (ev,) = _drain(b)
        assert ev.kind == "key_press"
        assert ev.keysym == "h"
        assert ev.text == "h"

    def test_release_has_no_text(self):
        b = WaylandCaptureBackend([])
        _feed(b, _FakeEvent(e.EV_KEY, e.KEY_H, 1), _FakeEvent(e.EV_KEY, e.KEY_H, 0))
        _press, release = _drain(b)
        assert release.kind == "key_release"
        assert release.keysym == "h"
        assert release.text == ""

    def test_held_shift_uppercases_text_and_keeps_keysym(self):
        b = WaylandCaptureBackend([])
        _feed(
            b,
            _FakeEvent(e.EV_KEY, e.KEY_LEFTSHIFT, 1),
            _FakeEvent(e.EV_KEY, e.KEY_2, 1),
        )
        shift, two = _drain(b)
        assert shift.keysym == "Shift_L"
        assert two.keysym == "2"
        assert two.text == "@", "shift+2 is the character @"

    def test_named_keys_have_keysym_but_no_text(self):
        b = WaylandCaptureBackend([])
        _feed(
            b, _FakeEvent(e.EV_KEY, e.KEY_ENTER, 1), _FakeEvent(e.EV_KEY, e.KEY_ESC, 1)
        )
        enter, esc = _drain(b)
        assert (enter.keysym, enter.text) == ("Return", "")
        assert (esc.keysym, esc.text) == ("Escape", "")

    def test_autorepeat_is_dropped(self):
        b = WaylandCaptureBackend([])
        _feed(
            b,
            _FakeEvent(e.EV_KEY, e.KEY_A, 1),
            _FakeEvent(e.EV_KEY, e.KEY_A, 2),  # autorepeat
            _FakeEvent(e.EV_KEY, e.KEY_A, 2),
        )
        assert [ev.kind for ev in _drain(b)] == ["key_press"]


class TestPointerDecode:
    def test_buttons_map_to_x_numbers(self):
        b = WaylandCaptureBackend([])
        _feed(
            b,
            _FakeEvent(e.EV_KEY, e.BTN_LEFT, 1),
            _FakeEvent(e.EV_KEY, e.BTN_RIGHT, 1),
            _FakeEvent(e.EV_KEY, e.BTN_MIDDLE, 1),
        )
        assert [ev.button for ev in _drain(b)] == [1, 3, 2]

    def test_relative_motion_accumulates_and_flushes_on_syn(self):
        b = WaylandCaptureBackend([])
        _feed(
            b,
            _FakeEvent(e.EV_REL, e.REL_X, 10),
            _FakeEvent(e.EV_REL, e.REL_Y, -4),
            _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0),
        )
        (ev,) = _drain(b)
        assert ev.kind == "motion"
        assert (ev.dx, ev.dy) == (10, -4)

    def test_absolute_motion_reports_x_y(self):
        b = WaylandCaptureBackend([])
        _feed(
            b,
            _FakeEvent(e.EV_ABS, e.ABS_X, 300),
            _FakeEvent(e.EV_ABS, e.ABS_Y, 200),
            _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0),
        )
        (ev,) = _drain(b)
        assert ev.kind == "motion"
        assert (ev.x, ev.y) == (300, 200)

    def test_wheel_is_a_scroll(self):
        b = WaylandCaptureBackend([])
        _feed(
            b,
            _FakeEvent(e.EV_REL, e.REL_WHEEL, 1),
            _FakeEvent(e.EV_REL, e.REL_WHEEL, -1),
        )
        assert [ev.dy for ev in _drain(b)] == [1, -1]

    def test_a_hi_res_wheel_detent_is_not_counted_twice(self):
        # A modern mouse emits BOTH codes for one physical detent: the classic
        # code with value 1 and the _HI_RES code with value 120. Honouring
        # both recorded -- and replayed -- a 121-detent scroll per notch.
        b = WaylandCaptureBackend([])
        _feed(
            b,
            _FakeEvent(e.EV_REL, e.REL_WHEEL_HI_RES, 120),
            _FakeEvent(e.EV_REL, e.REL_WHEEL, 1),
            _FakeEvent(e.EV_REL, e.REL_HWHEEL_HI_RES, -120),
            _FakeEvent(e.EV_REL, e.REL_HWHEEL, -1),
        )
        assert [(ev.dx, ev.dy) for ev in _drain(b)] == [(0, 1), (-1, 0)]

    def test_an_unmapped_button_code_is_dropped_not_decoded_as_a_key(self):
        # BTN_TOUCH, BTN_TOOL_FINGER and friends have no X button mapping;
        # running them through the keysym decoder fabricated key_press events
        # with garbage keysyms ("0x0", "BTN_TOUCH") that generate
        # un-replayable tap_key calls.
        b = WaylandCaptureBackend([])
        _feed(
            b,
            _FakeEvent(e.EV_KEY, e.BTN_TOUCH, 1),
            _FakeEvent(e.EV_KEY, e.BTN_TOOL_FINGER, 1),
            _FakeEvent(e.EV_KEY, e.BTN_TOUCH, 0),
        )
        assert _drain(b) == []


class TestClockRebase:
    def test_timestamps_are_rebased_by_the_offset_start_captures(self):
        # The kernel stamps evdev events with CLOCK_REALTIME; the pipeline's
        # clock is time.monotonic (`recorder._now`). The offset start()
        # captures moves every stamp into that domain -- without it the
        # analyzer's offsets, --regenerate trimming and the capture-lag
        # accounting (the password focus-lag gate included) all read epoch
        # seconds against a monotonic start and break.
        b = WaylandCaptureBackend([])
        b._clock_offset = -5.0
        _feed(b, _FakeEvent(e.EV_KEY, e.KEY_H, 1, ts=1000.0))
        (ev,) = _drain(b)
        assert ev.timestamp == 995.0

    def test_fabricated_timestamps_pass_through_before_start(self):
        # The offset is captured in start(); a backend that never started (how
        # every decode test here drives it) must not shift fed timestamps.
        b = WaylandCaptureBackend([])
        _feed(b, _FakeEvent(e.EV_KEY, e.KEY_H, 1, ts=1000.0))
        (ev,) = _drain(b)
        assert ev.timestamp == 1000.0

    def test_a_device_stamped_monotonically_by_the_kernel_is_not_rebased(self):
        # Where EVIOCSCLOCKID took, the kernel already stamps in the
        # pipeline's clock and adding the offset would shift it right back
        # out of that domain.
        b = WaylandCaptureBackend([])
        b._clock_offset = -5.0
        b._monotonic_fds.add(7)
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_H, 1, ts=1000.0), 7)
        (ev,) = _drain(b)
        assert ev.timestamp == 1000.0

    def test_a_device_the_ioctl_failed_on_still_takes_the_offset(self):
        # The fallback has to stay per-device: one refusing driver must not
        # take the rebase away from the devices that do answer, nor get it
        # applied twice.
        b = WaylandCaptureBackend([])
        b._clock_offset = -5.0
        b._monotonic_fds.add(7)
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_H, 1, ts=1000.0), 8)
        (ev,) = _drain(b)
        assert ev.timestamp == 995.0

    def test_asking_a_non_device_for_monotonic_stamps_is_survived(self):
        # An ENOTTY from something that is not an input device must leave the
        # offset path in place rather than escaping into start().
        r, w = os.pipe()
        try:
            b = WaylandCaptureBackend([])
            b._use_monotonic_clock(_FakeDevice({}, fd=r))
            assert b._monotonic_fds == set()
        finally:
            os.close(r)
            os.close(w)


class TestDroppedEvents:
    """SYN_DROPPED: the kernel's own admission that it lost events."""

    _GONE_FD = 4242
    """A descriptor nothing owns, so the EVIOCGKEY in `_end_resync` fails with
    EBADF and the reconciliation takes its cannot-be-asked path -- the shape
    every test here wants except the two that monkeypatch it."""

    def test_events_inside_the_dropped_window_are_discarded(self):
        # The kernel threw events away; what is left of the packet is not a
        # shorter truth but a corrupt one, so it goes on the floor through to
        # the SYN_REPORT that closes it.
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_DROPPED, 0), self._GONE_FD)
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_H, 1), self._GONE_FD)
        b._decode(e, _FakeEvent(e.EV_REL, e.REL_X, 50), self._GONE_FD)
        assert _drain(b) == []
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), self._GONE_FD)
        assert _drain(b) == []

    def test_a_half_accumulated_packet_never_becomes_motion(self):
        # The deltas banked before the overrun belong to a packet the kernel
        # truncated; flushing them later stamps a coordinate the pointer was
        # never at.
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        b._decode(e, _FakeEvent(e.EV_REL, e.REL_X, 10), self._GONE_FD)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_DROPPED, 0), self._GONE_FD)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), self._GONE_FD)
        assert _drain(b) == []
        assert b._pending == {}

    def test_another_devices_half_packet_survives_this_ones_overrun(self):
        # The overrun is per reader-device queue, so a second pointer lost
        # nothing. A shared accumulator discarded its banked motion anyway and
        # its own SYN_REPORT could never flush it again -- real input thrown
        # away by a neighbour's bad luck.
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        b._decode(e, _FakeEvent(e.EV_REL, e.REL_X, 10), 9)  # mid-packet
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_DROPPED, 0), self._GONE_FD)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), self._GONE_FD)
        assert _drain(b) == []  # the dropped device contributes nothing
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), 9)
        (ev,) = _drain(b)
        assert (ev.kind, ev.dx) == ("motion", 10)

    def test_two_pointers_packets_do_not_merge(self):
        # The same keying, without an overrun involved: a SYN_REPORT closes the
        # packet of the device that sent it and no other. Shared, the first
        # flush summed both devices' deltas into one motion.
        #
        # Asserted at the decoder, which is the only level that can state it:
        # the kernel force-emits a SYN_REPORT when a device's value buffer
        # fills, so it never hands a reader a partial packet and the live
        # two-pointer case cannot reach this (checked on hardware, Debian and
        # COSMIC, where it does not reproduce). That makes this an invariant
        # the decoder owns rather than a kernel behaviour it may lean on.
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        b._decode(e, _FakeEvent(e.EV_REL, e.REL_X, 10), 9)
        b._decode(e, _FakeEvent(e.EV_REL, e.REL_X, 3), 11)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), 11)
        (ev,) = _drain(b)
        assert ev.dx == 3  # not 13
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), 9)
        (ev,) = _drain(b)
        assert ev.dx == 10
        assert b._pending == {}  # nothing left banked behind either device

    def test_a_syn_report_for_a_device_with_nothing_banked_emits_nothing(self):
        # Every packet ends in one, including the packets that carried only
        # keys -- those must not fall through to the motion branches.
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), 9)
        assert _drain(b) == []
        assert b._pending == {}

    def test_the_stream_resumes_after_the_closing_syn_report(self):
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_DROPPED, 0), self._GONE_FD)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), self._GONE_FD)
        _drain(b)
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_H, 1), self._GONE_FD)
        (ev,) = _drain(b)
        assert ev.kind == "key_press"

    def test_the_recording_is_told_that_events_were_dropped(self):
        # A gap a recording does not admit to is the failure mode this
        # backend must never have: the note is the whole point.
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_DROPPED, 0), self._GONE_FD)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), self._GONE_FD)
        assert any("SYN_DROPPED" in note for note in b.notes)

    def test_the_note_does_not_claim_a_re_read_that_was_refused(self):
        # The note is the admission, so it cannot itself be wrong: with the
        # ioctl refused (what `_GONE_FD` arranges) nothing was reconciled, and
        # a key can still be held down for the rest of the recording.
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_DROPPED, 0), self._GONE_FD)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), self._GONE_FD)
        (note,) = b.notes
        assert "re-read" not in note
        assert "would not say which keys it holds" in note

    def test_the_note_reports_the_re_read_when_the_kernel_answered(self):
        b = WaylandCaptureBackend([])
        b._kernel_keys_down = lambda _e, _fd: set()
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_DROPPED, 0), 9)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), 9)
        (note,) = b.notes
        assert "held keys were re-read from the device" in note

    def test_a_key_whose_release_was_dropped_is_released(self):
        # The harm that makes this worth doing: a lost Shift release holds the
        # modifier down over every key for the rest of the recording.
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_LEFTSHIFT, 1), 9)
        _drain(b)
        b._kernel_keys_down = lambda _e, _fd: set()  # the kernel: nothing held
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_DROPPED, 0), 9)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), 9)
        (ev,) = _drain(b)
        assert ev.kind == "key_release"
        assert ev.keysym == keysym_and_text(e.KEY_LEFTSHIFT, False)[0]
        assert b._held_keys[9] == set()

    def test_a_key_held_through_the_overrun_gets_the_press_that_was_lost(self):
        # Reconstructed so the stream stays internally consistent: the
        # normalizer builds holds out of press/release pairs, and a release
        # with no press is not a shape it can read.
        b = WaylandCaptureBackend([])
        b._kernel_keys_down = lambda _e, _fd: {e.KEY_LEFTCTRL}
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_DROPPED, 0), 9)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), 9)
        (ev,) = _drain(b)
        assert ev.kind == "key_press"
        assert e.KEY_LEFTCTRL in b._held_keys[9]

    def test_a_stuck_pointer_button_is_reconciled_too(self):
        # EVIOCGKEY covers the BTN range, and a button left logically down is
        # as damaging as a modifier -- every later motion reads as a drag.
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_KEY, e.BTN_LEFT, 1), 9)
        _drain(b)
        b._kernel_keys_down = lambda _e, _fd: set()
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_DROPPED, 0), 9)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), 9)
        (ev,) = _drain(b)
        assert (ev.kind, ev.button) == ("button_release", 1)

    def test_a_key_held_on_another_device_is_not_released(self):
        # EVIOCGKEY answers for one device. Held state is tracked per
        # descriptor so a key down on a second keyboard cannot look like one
        # this device lost.
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_LEFTSHIFT, 1), 11)
        _drain(b)
        b._kernel_keys_down = lambda _e, _fd: set()
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_DROPPED, 0), 9)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), 9)
        assert _drain(b) == []
        assert b._held_keys[11] == {e.KEY_LEFTSHIFT}

    def test_held_state_is_left_alone_when_the_kernel_cannot_be_asked(self):
        # No descriptor to ask: inventing releases from a bitmap that was
        # never read would be a guess, so the held set stands.
        b = WaylandCaptureBackend([])
        _feed(b, _FakeEvent(e.EV_KEY, e.KEY_LEFTSHIFT, 1))
        _drain(b)
        _feed(b, _FakeEvent(e.EV_SYN, e.SYN_DROPPED, 0))
        _feed(b, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0))
        assert _drain(b) == []
        assert b._held_keys[None] == {e.KEY_LEFTSHIFT}

    def test_a_dropped_code_is_never_reconstructed(self):
        # BTN_TOUCH and the stylus tool codes are dropped by `_decode_key`, so
        # tracking them would have `_end_resync` fabricate a press for an
        # event this backend does not emit at all.
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_KEY, e.BTN_TOUCH, 1), 9)
        assert _drain(b) == []
        assert b._held_keys.get(9, set()) == set()


class _FlakyEvdev:
    """An `evdev` module stand-in whose InputDevice refuses certain paths."""

    def __init__(self, refuse):
        self._refuse = set(refuse)

    def InputDevice(self, path):  # noqa: N802 - mirrors evdev's own spelling
        if path in self._refuse:
            raise OSError(13, "Permission denied")
        return _FakeDevice({}, fd=100 + len(path))


class TestADepartedDeviceReleasesWhatItHeld:
    """A device that vanishes mid-hold must not leave its keys down.

    Measured live (Ubuntu 26.10): the kernel's input core never delivers the
    removal releases to an evdev reader -- the fd just answers ENODEV -- while
    the compositor's libinput synthesizes them, so the desktop typed a plain
    x where the recording claimed ctrl+x: the modifier pressed on the
    departed device chorded every later keystroke from every other device.
    `_release_the_departed` is the libinput half, applied to the recording.
    """

    def test_a_held_modifier_is_released_when_its_device_departs(self):
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_LEFTCTRL, 1), 9)
        _drain(b)
        b._release_the_departed(e, 9)
        (ev,) = _drain(b)
        assert ev.kind == "key_release"
        assert ev.keysym == keysym_and_text(e.KEY_LEFTCTRL, False)[0]
        assert b._held_keys[9] == set()
        (note,) = b.notes
        assert "vanished while it still held" in note

    def test_a_held_button_is_released_too(self):
        # A button left logically down is as damaging as a modifier: every
        # later motion reads as a drag.
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_KEY, e.BTN_LEFT, 1), 9)
        _drain(b)
        b._release_the_departed(e, 9)
        (ev,) = _drain(b)
        assert ev.kind == "button_release"

    def test_a_device_holding_nothing_adds_no_event_and_no_note(self):
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_H, 1), 9)
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_H, 0), 9)
        _drain(b)
        b._release_the_departed(e, 9)
        assert _drain(b) == []
        assert b.notes == []

    def test_another_devices_held_keys_are_untouched(self):
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_LEFTSHIFT, 1), 7)
        _drain(b)
        b._release_the_departed(e, 9)
        assert _drain(b) == []
        assert e.KEY_LEFTSHIFT in b._held_keys[7]

    def test_a_code_another_device_still_holds_is_not_released(self):
        # Two keyboards holding Ctrl: the one that vanishes takes only its
        # own claim away. The seat's logical state is the union over its
        # devices -- libinput's reconciliation too -- and a release emitted
        # anyway dropped Ctrl from the normalizer's shared modifier set
        # while the surviving keyboard still held it, so the very next
        # Ctrl+X recorded as a plain x. The departed device's X, held
        # nowhere else, still gets its release.
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_LEFTCTRL, 1), 7)
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_LEFTCTRL, 1), 9)
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_X, 1), 9)
        _drain(b)
        b._release_the_departed(e, 9)
        (ev,) = _drain(b)
        assert ev.kind == "key_release"
        assert ev.keysym == keysym_and_text(e.KEY_X, False)[0]
        assert b._held_keys[7] == {e.KEY_LEFTCTRL}
        (note,) = b.notes
        # The count is the hold at departure, taken BEFORE the release loop
        # drains the set -- read after it, this said "still held 1".
        assert "still held 2 key(s)/button(s)" in note
        assert "1 left held" in note

    def test_a_pointer_button_held_elsewhere_is_preserved_too(self):
        # The same rule for buttons: `_held_keys` tracks both, and a phantom
        # BTN_LEFT release turned the surviving device's hold into a click.
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_KEY, e.BTN_LEFT, 1), 7)
        b._decode(e, _FakeEvent(e.EV_KEY, e.BTN_LEFT, 1), 9)
        _drain(b)
        b._release_the_departed(e, 9)
        assert _drain(b) == []
        assert e.BTN_LEFT in b._held_keys[7]
        (note,) = b.notes
        assert "left held" in note

    def test_a_synthesized_release_is_stamped_monotonic_without_the_ioctl(self):
        # The fd never made it into `_monotonic_fds` (EVIOCSCLOCKID refused),
        # so the device's own stamps arrive realtime and are rebased in
        # `_decode` -- but a synthesized release goes through `_decode_key`
        # directly, past that rebase. Picking `time.time()` for such an fd
        # put an epoch stamp into a monotonic stream, and the normalizer's
        # `_gap` rendered the decades between the two clocks as a wait.
        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_LEFTCTRL, 1), 9)
        _drain(b)
        assert 9 not in b._monotonic_fds
        before = time.monotonic()
        b._release_the_departed(e, 9)
        after = time.monotonic()
        (ev,) = _drain(b)
        assert ev.kind == "key_release"
        assert before <= ev.timestamp <= after

    def test_the_reader_loops_removal_path_releases_before_it_forgets(self):
        # Through the real removal handler, not the helper: the synthesis
        # reads the held-key record that `_forget_fd` drops, so the order of
        # those two calls IS the fix -- reversed, these tests would still
        # pass while a departed device's Ctrl chorded the rest of the run.
        import types

        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_LEFTCTRL, 1), 9)
        _drain(b)

        def dead_read():
            raise OSError(19, "No such device")

        device = types.SimpleNamespace(
            path="/dev/input/event9",
            fileno=lambda: 9,
            read=dead_read,
            close=lambda: None,
        )
        b._devices = [device]

        class OneDeathSelector:
            def __init__(self) -> None:
                self.fired = False

            def register(self, fd: int, events: int, data: object) -> None:
                pass

            def unregister(self, fd: int) -> None:
                pass

            def get_map(self) -> dict:
                return {}

            def select(self, timeout: float | None = None) -> list:
                if self.fired:
                    b._stop.set()
                    return []
                self.fired = True
                key = types.SimpleNamespace(data=device, fd=9)
                return [(key, 1)]

        b._reader_loop(OneDeathSelector())
        released = [ev for ev in _drain(b) if ev.kind == "key_release"]
        assert [ev.keysym for ev in released] == [
            keysym_and_text(e.KEY_LEFTCTRL, False)[0]
        ]
        assert 9 not in b._held_keys
        # Nothing was drained from the survivors, so the ambiguity clause
        # has nothing to admit and must not cry wolf.
        (note,) = [n for n in b.notes if "vanished" in n]
        assert "read during the removal" not in note

    def test_a_survivors_buffered_keystroke_outranks_the_synthesized_release(self):
        # The consumer takes the queue in arrival order: an X typed on the
        # surviving keyboard while the departed device's Ctrl was still down
        # sits in the survivor's kernel buffer when the removal is noticed,
        # and a release synthesized first would outrun it -- the chord
        # decoded as a plain x the desktop never saw. The removal path must
        # drain the survivors before it synthesizes.
        import types

        b = WaylandCaptureBackend([])
        b._decode(e, _FakeEvent(e.EV_KEY, e.KEY_LEFTCTRL, 1), 9)
        _drain(b)

        def dead_read():
            raise OSError(19, "No such device")

        dead = types.SimpleNamespace(
            path="/dev/input/event9",
            fileno=lambda: 9,
            read=dead_read,
            close=lambda: None,
        )

        survivor_buffer = [
            _FakeEvent(e.EV_KEY, e.KEY_X, 1, ts=1000.0),
            _FakeEvent(e.EV_KEY, e.KEY_X, 0, ts=1000.05),
        ]

        def survivor_read():
            if not survivor_buffer:
                raise BlockingIOError
            drained, survivor_buffer[:] = list(survivor_buffer), []
            return drained

        survivor = types.SimpleNamespace(
            path="/dev/input/event7",
            fileno=lambda: 7,
            read=survivor_read,
            close=lambda: None,
        )
        b._devices = [dead, survivor]

        class SurvivorSelector:
            """Reports the dead device once; the survivor stays registered."""

            def __init__(self) -> None:
                self.fired = False
                self.map = {
                    7: types.SimpleNamespace(data=survivor, fd=7),
                    9: types.SimpleNamespace(data=dead, fd=9),
                }

            def register(self, fd: int, events: int, data: object) -> None:
                pass

            def unregister(self, fd: int) -> None:
                self.map.pop(fd, None)

            def get_map(self) -> dict:
                return self.map

            def select(self, timeout: float | None = None) -> list:
                if self.fired:
                    b._stop.set()
                    return []
                self.fired = True
                return [(self.map[9], 1)]

        b._reader_loop(SurvivorSelector())
        kinds = [(ev.kind, ev.keysym) for ev in _drain(b)]
        ctrl = keysym_and_text(e.KEY_LEFTCTRL, False)[0]
        assert kinds == [
            ("key_press", "x"),
            ("key_release", "x"),
            ("key_release", ctrl),
        ]
        # The residual ambiguity of this order is admitted, not repaired: a
        # keystroke typed after the desktop had already dropped the departed
        # Ctrl but before the reader noticed the removal drains here too,
        # and the recording cannot tell it from one typed under the hold.
        (note,) = [n for n in b.notes if "vanished" in n]
        assert "2 event(s) from the remaining devices were read" in note
        assert "may be recorded under a hold the desktop no longer had" in note


class TestPartialDeviceOpen:
    def test_one_unreadable_device_does_not_cost_the_others(self):
        # Hotplug churn, a partial udev ACL, or a uinput device whose creator
        # exited between the pick and the open: capture with a keyboard and no
        # mouse beats no capture at all.
        b = WaylandCaptureBackend([])
        devices, failures = b._open(
            _FlakyEvdev(["/dev/input/event1"]),
            ["/dev/input/event0", "/dev/input/event1"],
        )
        assert len(devices) == 1
        assert len(failures) == 1

    def test_a_skipped_device_is_named_in_the_notes(self):
        # A device missing from a recording is invisible in it.
        b = WaylandCaptureBackend([])
        b._open(
            _FlakyEvdev(["/dev/input/event1"]),
            ["/dev/input/event0", "/dev/input/event1"],
        )
        (note,) = b.notes
        assert "event1" in note
        assert "1 of 2" in note

    def test_nothing_openable_is_still_a_clean_refusal(self, monkeypatch):
        fake = _FlakyEvdev(["/dev/input/event0"])
        monkeypatch.setattr(wayland_module, "_evdev", lambda: fake)
        b = WaylandCaptureBackend(["/dev/input/event0"])
        with pytest.raises(wayland_module.CaptureUnavailable, match="cannot open any"):
            b.start()

    def test_a_total_refusal_writes_no_note(self, monkeypatch):
        # The refusal carries the reason itself; a note on a recording that
        # was never made has nowhere to go.
        fake = _FlakyEvdev(["/dev/input/event0"])
        monkeypatch.setattr(wayland_module, "_evdev", lambda: fake)
        b = WaylandCaptureBackend(["/dev/input/event0"])
        with contextlib.suppress(wayland_module.CaptureUnavailable):
            b.start()
        assert b.notes == []


class TestDescriptorReuse:
    def test_closing_a_device_forgets_everything_keyed_by_its_descriptor(self):
        # The kernel reissues a descriptor number as soon as it is free, so a
        # device the rescan picks up can inherit a departed one's number --
        # and with it the wrong clock, a stranger's absinfo range, or a key
        # held by a device that is gone.
        # Stated as an invariant over every per-descriptor container rather
        # than a list of the ones that existed when this was written: each new
        # one is a map `_forget_fd` has to learn about, and a hand-written
        # list goes quietly stale the moment one is added (`_pending` was
        # added and missed exactly that way). Every dict and set on this
        # backend is keyed by descriptor, so the sweep needs no allowlist --
        # and a future container that is not fd-keyed will fail here and ask
        # to be thought about.
        b = WaylandCaptureBackend([])
        keyed = {k: v for k, v in vars(b).items() if isinstance(v, (dict, set))}
        assert keyed, "no per-descriptor state found -- has it been renamed?"
        for store in keyed.values():
            if isinstance(store, set):
                store.add(9)
            else:
                store[9] = {e.KEY_LEFTSHIFT}
        b._forget_fd(9)
        assert [name for name, store in keyed.items() if 9 in store] == []


class _FakeAbsInfo:
    def __init__(self, value, min_, max_):
        self.value, self.min, self.max = value, min_, max_


class _FakeDevice:
    """Just enough of evdev.InputDevice for `_learn_abs_range`."""

    def __init__(self, caps, fd=9):
        self._caps, self._fd = caps, fd

    def capabilities(self):
        if isinstance(self._caps, Exception):
            raise self._caps
        return self._caps

    def fileno(self):
        return self._fd

    def close(self):
        pass


class TestTouchpadAbs:
    def _pad_caps(self):
        return {
            e.EV_KEY: [e.BTN_LEFT, e.BTN_TOUCH, e.BTN_TOOL_FINGER],
            e.EV_ABS: [
                (e.ABS_X, _FakeAbsInfo(500, 0, 1215)),
                (e.ABS_Y, _FakeAbsInfo(300, 0, 680)),
            ],
        }

    def test_a_touchpads_pad_local_abs_is_not_scaled_to_the_screen(self):
        # A touchpad reports ABS_X/Y too, but they are finger positions in
        # pad-local units the compositor turns into *relative* motion --
        # scaling them to pixels stamps coordinates unrelated to the cursor.
        # BTN_TOOL_FINGER is the tool code every touchpad reports and no
        # screen-mapped device (VM tablet, drawing tablet) does.
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        b._learn_abs_range(e, _FakeDevice(self._pad_caps(), fd=9))
        assert 9 in b._padlike_fds
        assert 9 not in b._abs_ranges
        assert b._pos is None, "a finger position must not seed the pointer"
        b._decode(e, _FakeEvent(e.EV_ABS, e.ABS_X, 500), 9)
        b._decode(e, _FakeEvent(e.EV_ABS, e.ABS_Y, 300), 9)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), 9)
        assert _drain(b) == [], "pad-local coordinates must not become motion"

    def test_a_true_absolute_device_still_registers_and_seeds(self):
        caps = self._pad_caps()
        caps[e.EV_KEY] = [e.BTN_LEFT]  # a tablet: no touchpad tool code
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        b._learn_abs_range(e, _FakeDevice(caps, fd=9))
        assert 9 in b._abs_ranges
        assert b._pos is not None, "seeded from the device's current value"

    def test_a_degenerate_axis_registers_no_range_rather_than_dividing(self):
        # A range is a divisor: `_scale_abs` maps a unit with
        # `(value - min) * (extent - 1) / (max - min)`. Only X was guarded
        # while the seed reads both axes, so a device with a real X range and
        # a flat Y took `start()` down with a bare ZeroDivisionError before a
        # single device had been read. Checked on each axis independently.
        for axis in (e.ABS_X, e.ABS_Y):
            caps = self._pad_caps()
            caps[e.EV_KEY] = [e.BTN_LEFT]  # a tablet, not a touchpad
            caps[e.EV_ABS] = [
                (code, _FakeAbsInfo(500, 500, 500) if code == axis else info)
                for code, info in caps[e.EV_ABS]
            ]
            b = WaylandCaptureBackend([], screen_size=(1920, 1080))
            b._learn_abs_range(e, _FakeDevice(caps, fd=9))
            assert b._abs_ranges == {}, f"a flat {axis} must register no range"
            assert b._pos is None
            # Unregistered means raw units pass through -- never a division.
            assert b._scale_abs(500, 9, 1) == 500

    def test_a_device_that_vanishes_during_the_ioctl_is_skipped(self):
        # The rescan calls this on the reader thread, where an escaped
        # OSError would end capture for the rest of the recording.
        b = WaylandCaptureBackend([])
        b._learn_abs_range(e, _FakeDevice(OSError(19, "No such device")))
        assert b._abs_ranges == {}

    def test_a_gamepads_stick_never_seeds_the_pointer(self):
        # A gamepad exposes ABS axes with no pointer button; its stick's
        # resting value is not a cursor position, and explicitly supplied
        # paths bypass the picker, so the guard has to live here too.
        caps = self._pad_caps()
        caps[e.EV_KEY] = [e.BTN_SOUTH]
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        b._learn_abs_range(e, _FakeDevice(caps, fd=9))
        assert b._abs_ranges == {}
        assert b._pos is None

    def test_a_gamepads_abs_events_never_become_motion(self):
        # Explicit paths bypass `_wants_device`, and with no registered range
        # `_scale_abs` passes raw device units through -- so the stick's fd
        # has to join the ignore set or its wiggles emit garbage motion.
        caps = self._pad_caps()
        caps[e.EV_KEY] = [e.BTN_SOUTH]
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        b._learn_abs_range(e, _FakeDevice(caps, fd=9))
        b._decode(e, _FakeEvent(e.EV_ABS, e.ABS_X, 17000), 9)
        b._decode(e, _FakeEvent(e.EV_ABS, e.ABS_Y, 12000), 9)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), 9)
        assert _drain(b) == []


class TestPointerConfidenceNote:
    """`_has_untracked_relative_pointer`: when `start()` warns about tracking.

    No absolute device and no `screencast_cursor` opt-in means every click's
    position is a delta-tracked seed whose offset from the real cursor never
    self-corrects -- the module docstring's own account of the gap. The
    classifier is what `start()` asks before deciding whether to say so.
    """

    def _mouse_caps(self):
        return {e.EV_KEY: [e.BTN_LEFT], e.EV_REL: [e.REL_X, e.REL_Y]}

    def _tablet_caps(self):
        return {
            e.EV_KEY: [e.BTN_LEFT],
            e.EV_ABS: [
                (e.ABS_X, _FakeAbsInfo(500, 0, 32767)),
                (e.ABS_Y, _FakeAbsInfo(300, 0, 32767)),
            ],
        }

    def test_a_bare_relative_mouse_is_untracked(self):
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        b._devices = [_FakeDevice(self._mouse_caps(), fd=9)]
        assert b._has_untracked_relative_pointer(e)

    def test_a_true_absolute_device_needs_no_warning(self):
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        dev = _FakeDevice(self._tablet_caps(), fd=9)
        b._learn_abs_range(e, dev)
        b._devices = [dev]
        assert not b._has_untracked_relative_pointer(e)

    def test_a_keyboard_with_no_pointer_at_all_needs_no_warning(self):
        # Nothing a tracked seed could mis-stamp: no pointer device was
        # opened, so there is no click for the warning to be about.
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        b._devices = [_FakeDevice({e.EV_KEY: [e.KEY_A, e.KEY_B]}, fd=9)]
        assert not b._has_untracked_relative_pointer(e)

    def test_a_touchpad_counts_as_an_untracked_pointer(self):
        # Pad-local ABS axes never enter `_abs_ranges` (see `TestTouchpadAbs`),
        # and the touchpad is tracked exactly like a relative mouse.
        caps = {
            e.EV_KEY: [e.BTN_LEFT, e.BTN_TOUCH, e.BTN_TOOL_FINGER],
            e.EV_ABS: [
                (e.ABS_X, _FakeAbsInfo(500, 0, 1215)),
                (e.ABS_Y, _FakeAbsInfo(300, 0, 680)),
            ],
        }
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        dev = _FakeDevice(caps, fd=9)
        b._learn_abs_range(e, dev)
        b._devices = [dev]
        assert b._has_untracked_relative_pointer(e)

    def test_a_device_that_vanished_is_not_counted_either_way(self):
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        b._devices = [_FakeDevice(OSError(19, "No such device"), fd=9)]
        assert not b._has_untracked_relative_pointer(e)

    def test_a_relative_mouse_beside_an_absolute_device_is_silent(self):
        """The false positive a live run caught, on two boxes.

        Every VM in the test fleet presents a relative PS/2 mouse *beside*
        its absolute integration tablet, and the first cut asked the question
        per device -- "any pointer with no range of its own" -- so the note
        went onto recordings whose coordinates came from the tablet and were
        exact. One shared `_pos` serves every device, so one absolute device
        in the set is enough to re-stamp it from a reported value.
        """
        b = WaylandCaptureBackend([], screen_size=(1920, 1080))
        mouse = _FakeDevice(self._mouse_caps(), fd=9)
        tablet = _FakeDevice(self._tablet_caps(), fd=10)
        b._learn_abs_range(e, mouse)  # contributes no range
        b._learn_abs_range(e, tablet)  # registers fd 10
        b._devices = [mouse, tablet]
        assert b._abs_ranges, "the tablet should have registered a range"
        assert not b._has_untracked_relative_pointer(e)

    def test_start_wires_the_classifier_into_a_note(self, monkeypatch):
        """`start()` asks the classifier and only the classifier decides.

        Stubs `_open`, the thread spawn and the clock/xkb setup that `start()`
        also does, so this is a test of the wiring -- one `if` -- and not a
        second exercise of `_has_untracked_relative_pointer`, which the tests
        above already cover without any device-I/O risk.
        """
        b = WaylandCaptureBackend(["/dev/input/event0"])
        monkeypatch.setattr(b, "_open", lambda evdev, paths: ([_FakeDevice({})], []))
        monkeypatch.setattr(b, "_use_monotonic_clock", lambda dev: None)
        monkeypatch.setattr(b, "_learn_abs_range", lambda e, dev: None)
        monkeypatch.setattr(wayland_module, "drm_screen_size", lambda: (1920, 1080))
        monkeypatch.setattr(wayland_module.XkbTranslator, "create", lambda: None)
        monkeypatch.setattr(threading.Thread, "start", lambda self: None)
        monkeypatch.setattr(b, "_has_untracked_relative_pointer", lambda e: True)
        b.start()
        (note,) = [n for n in b.notes if "tracked from a screen-centre" in n]
        assert "screencast_cursor" in note

    def test_start_is_silent_when_the_classifier_says_no(self, monkeypatch):
        b = WaylandCaptureBackend(["/dev/input/event0"])
        monkeypatch.setattr(b, "_open", lambda evdev, paths: ([_FakeDevice({})], []))
        monkeypatch.setattr(b, "_use_monotonic_clock", lambda dev: None)
        monkeypatch.setattr(b, "_learn_abs_range", lambda e, dev: None)
        monkeypatch.setattr(wayland_module, "drm_screen_size", lambda: (1920, 1080))
        monkeypatch.setattr(wayland_module.XkbTranslator, "create", lambda: None)
        monkeypatch.setattr(threading.Thread, "start", lambda self: None)
        monkeypatch.setattr(b, "_has_untracked_relative_pointer", lambda e: False)
        b.start()
        assert not any("tracked from a screen-centre" in n for n in b.notes)

    def _started(self, monkeypatch, cursor, classifier):
        """Run start() with every device-touching step stubbed."""
        b = WaylandCaptureBackend(["/dev/input/event0"], cursor_source=cursor)
        monkeypatch.setattr(b, "_open", lambda evdev, paths: ([_FakeDevice({})], []))
        monkeypatch.setattr(b, "_use_monotonic_clock", lambda dev: None)
        monkeypatch.setattr(b, "_learn_abs_range", lambda e, dev: None)
        monkeypatch.setattr(wayland_module, "drm_screen_size", lambda: (1920, 1080))
        monkeypatch.setattr(wayland_module.XkbTranslator, "create", lambda: None)
        monkeypatch.setattr(threading.Thread, "start", lambda self: None)
        monkeypatch.setattr(b, "_has_untracked_relative_pointer", lambda e: classifier)
        b.start()
        # The reader Thread was created but `Thread.start` is stubbed, so it
        # was never started and `stop()`'s join would reject it; the reader
        # is not what these tests exercise.
        b._thread = None
        return b

    def test_start_is_silent_while_a_cursor_source_is_believed(self, monkeypatch):
        # The classifier now runs even with a cursor source -- stop() needs
        # its answer -- but start() still raises no note while the source is
        # believed: a spawned source may yet deliver, and only stop() knows.
        b = self._started(monkeypatch, _FakeCursor(pos=(10, 10)), classifier=True)
        assert not any("tracked from a screen-centre" in n for n in b.notes)

    def test_a_cursor_source_that_cannot_spawn_warns_at_start(self, monkeypatch):
        # start() catches the one failure it can see -- a helper that will not
        # even spawn (CursorSource.start() returns False) -- when there is no
        # absolute device to stand in.
        b = self._started(monkeypatch, _UnspawnableCursor(), classifier=True)
        assert any("could not be spawned" in n for n in b.notes)

    def test_a_spawn_failure_with_an_absolute_device_stays_silent(self, monkeypatch):
        # classifier=False means an absolute device is present, so even a
        # dead cursor helper leaves the position corrected.
        b = self._started(monkeypatch, _UnspawnableCursor(), classifier=False)
        assert not any("could not be spawned" in n for n in b.notes)

    def test_a_cursor_source_that_never_delivers_warns_at_stop(self, monkeypatch):
        # Spawned fine, so start() is silent; but no position ever arrived,
        # so every stamp fell back to the track -- stop() raises the note.
        b = self._started(monkeypatch, _FakeCursor(pos=None), classifier=True)
        assert not any("screen-centre" in n for n in b.notes)  # silent at start
        b.stop()
        assert any("no cursor position" in n for n in b.notes)

    def test_a_cursor_source_that_delivered_then_died_stays_silent(self, monkeypatch):
        # It stamped a real position at least once, so the early track was
        # corrected; a later clear does not retroactively doom the recording.
        cursor = _FakeCursor(pos=(10, 10))
        b = self._started(monkeypatch, cursor, classifier=True)
        b._stamp()  # takes the cursor's position -> _cursor_stamped
        cursor._pos = None  # stream dies
        b._stamp()  # falls back to the track
        b.stop()
        assert not any("no cursor position" in n for n in b.notes)

    def test_no_cursor_and_no_absolute_device_still_warns_at_start(self, monkeypatch):
        # The original path is unchanged: no source, untracked pointer -> the
        # start-time note, and stop() must not double it.
        b = self._started(monkeypatch, None, classifier=True)
        assert any("no absolute pointer device" in n for n in b.notes)
        before = len(b.notes)
        b.stop()
        assert len(b.notes) == before


class TestDeviceEligibility:
    """`_wants_device`: what the auto-picker counts as a keyboard or pointer."""

    def test_a_keyboard_is_recognised_by_key_a(self):
        assert wayland_module._wants_device(e, {e.EV_KEY: [e.KEY_A, e.KEY_B]})

    def test_a_relative_mouse_qualifies_by_its_axes(self):
        caps = {e.EV_KEY: [e.BTN_LEFT], e.EV_REL: [e.REL_X, e.REL_Y]}
        assert wayland_module._wants_device(e, caps)

    def test_a_wheel_only_device_still_qualifies(self):
        assert wayland_module._wants_device(e, {e.EV_REL: [e.REL_WHEEL]})

    def test_an_absolute_tablet_qualifies_by_its_buttons(self):
        caps = {e.EV_KEY: [e.BTN_LEFT], e.EV_ABS: [e.ABS_X, e.ABS_Y]}
        assert wayland_module._wants_device(e, caps)

    def test_a_gamepad_is_not_a_pointer(self):
        # ABS sticks + gamepad buttons: picking it captured joystick noise as
        # motion and let the stick's resting value seed the cursor position.
        caps = {e.EV_KEY: [e.BTN_SOUTH, e.BTN_EAST], e.EV_ABS: [e.ABS_X, e.ABS_Y]}
        assert not wayland_module._wants_device(e, caps)

    def test_an_accelerometer_is_not_a_pointer(self):
        assert not wayland_module._wants_device(e, {e.EV_ABS: [e.ABS_X, e.ABS_Y]})


class TestCoordinates:
    """Clicks must carry the screen position the resolver needs.

    Absolute devices scale their own coordinate space (the VirtualBox tablet
    is 0..32767) to screen pixels; relative mice accumulate from the screen's
    centre; a click with no position information says (0, 0) rather than
    inventing one.
    """

    def _abs_backend(self):
        b = WaylandCaptureBackend([], screen_size=(1280, 800))
        b._abs_ranges[7] = (0, 32767, 0, 32767)  # the VBox USB Tablet's range
        return b

    def test_abs_device_units_scale_to_screen_pixels(self):
        b = self._abs_backend()
        b._decode(e, _FakeEvent(e.EV_ABS, e.ABS_X, 32767), 7)
        b._decode(e, _FakeEvent(e.EV_ABS, e.ABS_Y, 0), 7)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), 7)
        (motion,) = _drain(b)
        assert (motion.x, motion.y) == (1279, 0)

    def test_click_is_stamped_with_the_scaled_position(self):
        b = self._abs_backend()
        b._decode(e, _FakeEvent(e.EV_ABS, e.ABS_X, 16384), 7)  # ~ mid-screen
        b._decode(e, _FakeEvent(e.EV_ABS, e.ABS_Y, 16384), 7)
        b._decode(e, _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0), 7)
        b._decode(e, _FakeEvent(e.EV_KEY, e.BTN_LEFT, 1), 7)
        _motion, click = _drain(b)
        assert click.kind == "button_press"
        assert (click.x, click.y) == (640, 400)

    def test_relative_motion_accumulates_from_screen_centre(self):
        b = WaylandCaptureBackend([], screen_size=(1280, 800))
        _feed(
            b,
            _FakeEvent(e.EV_REL, e.REL_X, 10),
            _FakeEvent(e.EV_REL, e.REL_Y, -10),
            _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0),
            _FakeEvent(e.EV_KEY, e.BTN_LEFT, 1),
        )
        motion, click = _drain(b)
        assert (motion.x, motion.y) == (650, 390)
        assert (click.x, click.y) == (650, 390)

    def test_relative_position_clamps_to_the_screen(self):
        b = WaylandCaptureBackend([], screen_size=(1280, 800))
        _feed(
            b,
            _FakeEvent(e.EV_REL, e.REL_X, 99999),
            _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0),
        )
        (motion,) = _drain(b)
        assert (motion.x, motion.y) == (1279, 400)

    def test_click_with_no_position_information_says_origin(self):
        b = WaylandCaptureBackend([])  # no screen, no motion seen
        _feed(b, _FakeEvent(e.EV_KEY, e.BTN_LEFT, 1))
        (click,) = _drain(b)
        assert (click.x, click.y) == (0, 0)

    def test_screen_tag_is_carried_on_every_event(self):
        b = WaylandCaptureBackend([], screen_size=(1280, 800), screen=3)
        _feed(
            b,
            _FakeEvent(e.EV_REL, e.REL_X, 1),
            _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0),
            _FakeEvent(e.EV_KEY, e.BTN_LEFT, 1),
            _FakeEvent(e.EV_REL, e.REL_WHEEL, 1),
        )
        assert all(ev.screen == 3 for ev in _drain(b))


@pytest.mark.skipif(
    XkbTranslator.create("us") is None, reason="libxkbcommon.so.0 not loadable"
)
class TestXkbBaseKeysym:
    """A shifted character captured through libxkbcommon carries both names.

    The layout-aware path, which is the one a real Wayland session takes --
    the fixed US table below it is the fallback. Measured before this worked:
    `XkbTranslator.key(KEY_EQUAL, True)` with Shift held answered
    `('plus', '+')`, so the chord the normalizer built from it named `plus`,
    and the generated `gui.send_keys("^(+({plus}))")` raised `ValueError` on
    uinput, win32 and macquartz alike. x11 had the same bug and was fixed
    first; this is the same fix on the other capture path.
    """

    @staticmethod
    def _backend():
        b = WaylandCaptureBackend([])
        b._xkb = XkbTranslator.create("us")
        return b

    def test_a_shifted_character_carries_the_base_spelling(self):
        b = self._backend()
        _feed(
            b,
            _FakeEvent(e.EV_KEY, e.KEY_LEFTCTRL, 1),
            _FakeEvent(e.EV_KEY, e.KEY_LEFTSHIFT, 1),
            _FakeEvent(e.EV_KEY, e.KEY_EQUAL, 1),
        )
        _ctrl, _shift, equal = _drain(b)
        assert (equal.keysym, equal.text, equal.base_keysym) == ("plus", "+", "equal")

    def test_a_key_that_is_its_own_base_carries_no_second_spelling(self):
        b = self._backend()
        _feed(b, _FakeEvent(e.EV_KEY, e.KEY_A, 1), _FakeEvent(e.EV_KEY, e.KEY_ENTER, 1))
        letter, enter = _drain(b)
        assert letter.base_keysym is None
        assert enter.base_keysym is None

    def test_the_chord_the_normalizer_builds_names_the_base_key(self):
        # End to end, which is where the bug was visible: capture a real
        # Ctrl+Shift+= through the xkb path and hand the raw events to the
        # analyzer, exactly as the recorder does.
        b = self._backend()
        _feed(
            b,
            _FakeEvent(e.EV_KEY, e.KEY_LEFTCTRL, 1),
            _FakeEvent(e.EV_KEY, e.KEY_LEFTSHIFT, 1),
            _FakeEvent(e.EV_KEY, e.KEY_EQUAL, 1),
            _FakeEvent(e.EV_KEY, e.KEY_EQUAL, 0),
            _FakeEvent(e.EV_KEY, e.KEY_LEFTSHIFT, 0),
            _FakeEvent(e.EV_KEY, e.KEY_LEFTCTRL, 0),
        )
        normalizer = Normalizer()
        events = []
        for raw in _drain(b):
            events.extend(normalizer.feed(raw))
        events.extend(normalizer.flush())
        assert [type(event).__name__ for event in events] == ["HotKey"]
        assert events[0].keys == ("ctrl", "shift", "equal")


class TestKeysymVocabulary:
    """Key names this backend emits must be ones pyguitest can replay.

    The cross-repo contract itself lives in tests/test_keysyms.py, which
    checks *every* name both of this repository's keysym tables can emit
    against pyguitest's x11, uinput and win32 name tables. What stays here is
    this backend's own fallback behavior, which is about the decoder rather
    than the vocabulary.
    """

    def test_unmapped_code_is_unnamed_not_a_kernel_spelling(self):
        # A media key, because the keypad is no longer an example of an
        # unmapped code: `KEY_KPPLUS` used to reach this fallback and come
        # out as `KPPLUS`, a name only uinput can press. The fallback then
        # still handed back the raw kernel name (`VOLUMEUP`, `MUTE`,
        # `code_248`) -- non-empty, so it skipped the normalizer's
        # unnamed-key guard (which fires on keysym == "") and the generated
        # `gui.tap_key('MUTE')` raised `unknown key name` at replay on
        # every backend but uinput, eiinput included. "" is the contract's
        # spelling for a key this table cannot name portably; a key worth
        # replaying earns a `_KEYSYMS` entry by passing test_keysyms.py.
        keysym, text = keysym_and_text(e.KEY_KBDILLUMUP, False)
        assert keysym == "" and text == ""
        keysym, text = keysym_and_text(0x7FFF, False)  # no kernel name either
        assert keysym == "" and text == ""


def _can_round_trip():
    # The round-trip WRITES a virtual device to /dev/uinput and READS its
    # events back from /dev/input -- a box can have one without the other
    # (uinput writable but no `input` group, as on a stock COSMIC session,
    # which would make the harness AttributeError on a None device rather than
    # skip). Check access to the nodes directly instead of creating a probe
    # UInput: the event node a UInput creates appears asynchronously via udev,
    # so UInput.device is momentarily None on a cold start even on a fully
    # permissioned box, and a probe would then skip a runnable test. os.access
    # honours the ACLs logind puts on these nodes, so it is both stable and
    # correct.
    return os.access("/dev/uinput", os.W_OK) and any(
        os.access(path, os.R_OK) for path in glob.glob("/dev/input/event*")
    )


@pytest.mark.skipif(
    os.environ.get("PGT_LIVE_INPUT_TESTS") != "1",
    reason="creates real uinput devices and injects real kernel input into "
    "them; `_isolate` grabs each one so the events do not reach the session, "
    "and the tests skip rather than type into the desktop if that grab is "
    "refused -- but this still manipulates the box's input stack, so set "
    "PGT_LIVE_INPUT_TESTS=1 only where that is safe",
)
@pytest.mark.skipif(
    not _can_round_trip(),
    reason="needs /dev/uinput write + /dev/input read (input group)",
)
class TestHardwareRoundTrip:
    """Inject into a virtual device, capture it back through the real backend."""

    @staticmethod
    def _open_device(caps, name="pg-wl-roundtrip"):
        # The event node udev creates for a fresh uinput device can lag the
        # device's creation, and UInput resolves `.device` once at construction
        # without retrying -- so on a cold start it can come back None on a box
        # that is in fact fully permissioned (observed on COSMIC). Recreate
        # until the node appears rather than AttributeError on `ui.device.path`;
        # `_can_round_trip` has already established the permissions, so this
        # only ever waits out udev, never a real denial.
        deadline = time.monotonic() + 2.0
        while True:
            ui = evdev.UInput(caps, name=name)
            if ui.device is not None:
                return ui
            ui.close()
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "uinput device node did not appear within 2s "
                    "(udev not creating /dev/input nodes?)"
                )
            time.sleep(0.05)

    # Virtual devices these tests create are named with this prefix, and only
    # a device carrying it may ever be grabbed -- see `_isolate`.
    _PREFIX = "pg-wl-"

    @classmethod
    def _isolate(cls, backend, path):
        """Stop the injected input reaching the live session.

        EVIOCGRAB gives the grabbing descriptor *exclusive* delivery: while it
        is held, the compositor's own descriptor for this device receives
        nothing. Grabbing the backend's descriptor therefore keeps the whole
        round trip intact -- real uinput, real kernel, real capture -- while
        the keystrokes and the button click stop landing in whatever happens
        to have focus. Without it this class typed "hi" into the live
        desktop's search bar and clicked wherever the pointer sat, which is
        both destructive and a privacy problem on a box someone is using.

        Only ever grabs a device this class created: grabbing the box's real
        keyboard or mouse would take the session's input away from the person
        at it. Events written before the grab go to everyone, so this must be
        called before the first injection.
        """
        dev = next((d for d in list(backend._devices) if d.path == path), None)
        if dev is None:
            raise AssertionError(f"backend never opened {path}")
        if not dev.name.startswith(cls._PREFIX):
            # Refuse rather than silently skip: a real device turning up under
            # a path this class injects into means the test is confused about
            # which device it is driving, and grabbing it would freeze the
            # user's own keyboard.
            raise AssertionError(
                f"refusing to grab {dev.path} ({dev.name!r}) -- not a test device"
            )
        try:
            dev.grab()
        except OSError as exc:
            pytest.skip(
                f"cannot grab {dev.path} to keep injected input out of the "
                f"live session ({exc}); refusing to type into the desktop"
            )
        return dev

    @staticmethod
    def _teardown(backend, ui, grabbed=None):
        """Stop capture and destroy the device without leaking input.

        The order satisfies two separate constraints, and getting either
        wrong is invisible until something downstream is measured.

        The device must be destroyed while the grab still holds. The kernel
        synthesizes a release for every key still held when a device goes
        away and delivers it to every reader -- measured on COSMIC escaping
        to the live session as a stray `KEY_H` and `BTN_LEFT` release, one
        for each test that pressed without releasing. Destroying inside the
        grab contains them, so a future test that forgets a release cannot
        leak either.

        And the reader must be stopped *before* that, with its descriptor
        left open: a reader that notices the device die runs `_forget_fd`,
        which clears the per-descriptor state -- the monotonic-clock set
        among it -- that these tests assert on afterwards. So the thread is
        stopped directly rather than through `stop()`, which would close the
        descriptor and release the grab with it.
        """
        backend._stop.set()
        if backend._thread is not None:
            backend._thread.join(timeout=3)
        with contextlib.suppress(Exception):
            ui.close()
        if grabbed is not None:
            with contextlib.suppress(OSError):
                grabbed.ungrab()
        backend.stop()

    def _run(self, caps, inject, keep=None):
        ui = self._open_device(caps)
        time.sleep(0.3)
        backend = WaylandCaptureBackend([ui.device.path])
        backend.start()
        time.sleep(0.2)
        # Inside the `try`, not before it: `_isolate` skips or fails when the
        # grab is refused or the device is not ours, and outside it that left
        # the reader thread running and the uinput node alive for the rest of
        # the session.
        grabbed = None
        try:
            grabbed = self._isolate(backend, ui.device.path)
            inject(ui)
            time.sleep(0.4)
        finally:
            if keep is not None:
                keep.append(backend)
            self._teardown(backend, ui, grabbed)
        return list(backend.drain())

    def test_the_kernel_accepts_the_monotonic_clock_on_a_real_device(self):
        # The one assertion no fake can make: that EVIOCSCLOCKID is the right
        # request number and a real driver answers it. Everything else about
        # the clock is arithmetic a unit test can drive -- whether the kernel
        # agrees is hardware's to say, and if it ever stops agreeing the
        # offset fallback hides it, so it is asserted here rather than
        # inferred from timestamps that look plausible either way.
        def inject(ui):
            ui.write(e.EV_KEY, e.KEY_H, 1)
            ui.syn()
            # Released, not left held: the kernel synthesizes a release for a
            # held key when the device is destroyed, and a test should not
            # manufacture the stuck-key state this backend exists to fix.
            ui.write(e.EV_KEY, e.KEY_H, 0)
            ui.syn()

        kept = []
        evs = self._run({e.EV_KEY: [e.KEY_H]}, inject, keep=kept)
        (backend,) = kept
        assert backend._monotonic_fds, "EVIOCSCLOCKID was refused by the kernel"
        # And with it set, the stamps need no rebasing to already be in the
        # pipeline's clock -- the offset is captured but must go unused.
        assert evs
        assert all(abs(ev.timestamp - time.monotonic()) < 60 for ev in evs)

    def test_typed_text_round_trips(self):
        def inject(ui):
            for c in (e.KEY_H, e.KEY_I):
                ui.write(e.EV_KEY, c, 1)
                ui.syn()
                ui.write(e.EV_KEY, c, 0)
                ui.syn()
                time.sleep(0.02)

        evs = self._run({e.EV_KEY: [e.KEY_H, e.KEY_I]}, inject)
        text = "".join(ev.text for ev in evs if ev.kind == "key_press")
        assert text == "hi"
        # Live proof of the clock rebase: a started backend's stamps are in
        # time.monotonic's domain, not the kernel's CLOCK_REALTIME epoch.
        assert all(abs(ev.timestamp - time.monotonic()) < 60 for ev in evs)

    def test_click_round_trips(self):
        def inject(ui):
            ui.write(e.EV_KEY, e.BTN_LEFT, 1)
            ui.syn()
            time.sleep(0.02)
            ui.write(e.EV_KEY, e.BTN_LEFT, 0)
            ui.syn()

        evs = self._run({e.EV_KEY: [e.BTN_LEFT]}, inject)
        kinds = [(ev.kind, ev.button) for ev in evs if ev.kind.startswith("button")]
        assert kinds == [("button_press", 1), ("button_release", 1)]

    def test_click_without_motion_is_stamped_from_the_devices_position(self):
        # Regression (caught in the KDE night run): a click with no motion
        # before it must carry the pointer's actual position, not (0, 0). An
        # absolute device already reports where it is -- seed from that.
        from evdev import AbsInfo

        caps = {
            e.EV_KEY: [e.BTN_LEFT],
            e.EV_ABS: [
                (
                    e.ABS_X,
                    AbsInfo(
                        value=16384, min=0, max=32767, fuzz=0, flat=0, resolution=0
                    ),
                ),
                (
                    e.ABS_Y,
                    AbsInfo(
                        value=16384, min=0, max=32767, fuzz=0, flat=0, resolution=0
                    ),
                ),
            ],
        }
        ui = self._open_device(caps, name="pg-wl-seated")
        time.sleep(0.3)
        backend = WaylandCaptureBackend([ui.device.path], screen_size=(1280, 800))
        backend.start()
        time.sleep(0.2)
        # This one builds its own backend rather than going through `_run`,
        # so it needs the grab explicitly -- and needs it most: an absolute
        # pointing device seeded mid-range is the one the compositor warps
        # the real cursor for, and the click below then lands wherever that
        # left it. Ungrabbed on Debian GNOME that meant a click into the
        # top-left hot corner, which opens the Activities overview -- the
        # search bar that the next test's "hi" was then typed into. Called
        # inside the `try` so a refused grab still tears the backend down.
        grabbed = None
        try:
            grabbed = self._isolate(backend, ui.device.path)
            ui.write(e.EV_KEY, e.BTN_LEFT, 1)  # click, no motion first
            ui.syn()
            # Released for the same reason as in the clock test: a button left
            # held becomes a synthetic release to every reader on destroy.
            ui.write(e.EV_KEY, e.BTN_LEFT, 0)
            ui.syn()
            time.sleep(0.4)
        finally:
            self._teardown(backend, ui, grabbed)
        clicks = [ev for ev in backend.drain() if ev.kind == "button_press"]
        assert clicks, "no click captured"
        # 16384 of 32767 across 1280/800 -> the screen's rough middle
        assert clicks[0].x == round(16384 / 32767 * 1279)
        assert clicks[0].y == round(16384 / 32767 * 799)

    def test_a_device_created_after_capture_started_is_still_captured(self):
        # The hotplug case: a mouse plugged in mid-recording, or a replay tool
        # creating its uinput device after capture began. Auto-picked capture
        # rescans and must not silently miss it.
        backend = WaylandCaptureBackend()  # auto-pick + rescan
        backend._RESCAN_SECONDS = 0.3
        backend.start()
        time.sleep(0.4)
        # KEY_A too: pick_devices filters for keyboards (KEY_A) or pointers,
        # and a one-key gadget is deliberately not worth watching.
        ui = self._open_device({e.EV_KEY: [e.KEY_F9, e.KEY_A]}, name="pg-wl-hotplug")
        grabbed = None
        try:
            # Wait for the rescan to have actually taken the device, rather
            # than sleeping a rescan interval and assuming it did. A fresh
            # uinput node is not openable the instant it appears -- udev has
            # to apply the input-group permissions, and pick_devices skips
            # what it cannot open yet -- and pick_devices opens and queries
            # every device on the box. Measured on Debian, the registration
            # lands over a second after creation even with _RESCAN_SECONDS at
            # 0.3, so a fixed 1.0s wait injected into a device nobody was
            # watching yet and lost the keystroke about half the time while
            # the backend was behaving correctly. `_rescan` registers with
            # the selector *before* appending, so seeing the path here means
            # the reader is already watching it.
            deadline = time.monotonic() + 15.0
            while ui.device.path not in {d.path for d in list(backend._devices)}:
                assert time.monotonic() < deadline, (
                    "the rescan never registered the hotplugged device"
                )
                time.sleep(0.05)
            # Keep F9 out of the live session -- see `_isolate`. Safe to grab
            # only now: before registration the backend has no descriptor to
            # grab with, which is also why the poll above has to come first.
            grabbed = self._isolate(backend, ui.device.path)
            ui.write(e.EV_KEY, e.KEY_F9, 1)
            ui.syn()
            ui.write(e.EV_KEY, e.KEY_F9, 0)
            ui.syn()
            time.sleep(0.4)
        finally:
            self._teardown(backend, ui, grabbed)
        f9 = [
            ev for ev in backend.drain() if ev.kind == "key_press" and ev.keysym == "F9"
        ]
        assert f9, "the hotplugged device's keystroke was not captured"

    def test_a_rescanned_device_notes_that_it_was_not_watched_before_now(self):
        # The sibling of the test above: that test proves a hotplugged device
        # IS captured once the rescan finds it. This proves the recording
        # says so when it happens -- there is no kernel buffer to retroactively
        # read from an fd nobody held, so anything the device emitted between
        # its own creation and the rescan noticing it is gone, and silently
        # looking complete is the one failure mode this backend's own
        # _RESCAN_SECONDS docstring says it must never produce.
        backend = WaylandCaptureBackend()
        backend._RESCAN_SECONDS = 0.3
        backend.start()
        time.sleep(0.4)
        assert backend.notes == []
        ui = self._open_device(
            {e.EV_KEY: [e.KEY_F9, e.KEY_A]}, name="pg-wl-hotplug-note"
        )
        grabbed = None
        try:
            deadline = time.monotonic() + 15.0
            while ui.device.path not in {d.path for d in list(backend._devices)}:
                assert time.monotonic() < deadline, (
                    "the rescan never registered the hotplugged device"
                )
                time.sleep(0.05)
            grabbed = self._isolate(backend, ui.device.path)
        finally:
            self._teardown(backend, ui, grabbed)
        assert len(backend.notes) == 1
        assert "pg-wl-hotplug-note" in backend.notes[0]
        assert "missing from this recording" in backend.notes[0]


def test_importing_the_backend_without_evdev_is_a_clean_refusal():
    """`import ...backends.wayland` must not raise when python-evdev is absent.

    The whole point of the lazy `_evdev()` import is that a pure-Wayland box
    without the `[wayland]` extra gets an actionable `CaptureUnavailable`, not
    a bare `ImportError` traceback out of `choose_backend`. A past regression
    imported `_evdev_keysyms` (which does `from evdev import ecodes`) at module
    top, which re-broke exactly that. This runs in a subprocess with `evdev`
    blocked at the import machinery, so the check is real rather than mocked;
    `available()` must come back False via the clean refusal path.
    """
    code = textwrap.dedent(
        """
        import importlib, sys

        class _Block:
            def find_spec(self, name, path=None, target=None):
                if name == "evdev" or name.startswith("evdev."):
                    raise ImportError("evdev blocked for this test")

        sys.meta_path.insert(0, _Block())
        sys.modules.pop("evdev", None)
        sys.modules.pop("pyguitest_recorder.backends._evdev_keysyms", None)
        mod = importlib.import_module("pyguitest_recorder.backends.wayland")
        assert mod.available() is False, "available() should be False, not raise"
        print("CLEAN")
        """
    )
    # The child must import pyguitest_recorder the way this process can,
    # whether the package is pip-installed or merely on pytest's import path:
    # the gate runs the suite from `src/` without installing it, so a bare
    # `sys.executable -c` child -- which inherits none of pytest's path setup
    # -- would fail to import it and the test would fail for a reason that is
    # not the refusal it checks. Hand the child our own import roots.
    roots = [p for p in sys.path if p]
    if os.environ.get("PYTHONPATH"):
        roots.append(os.environ["PYTHONPATH"])
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(roots)}
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env
    )
    assert result.returncode == 0, result.stderr
    assert "CLEAN" in result.stdout


class _FakeCursor:
    """Stand-in for the ScreenCast CursorSource: a fixed position, no stream."""

    def __init__(self, pos=None):
        self._pos = pos
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True
        return True

    def stop(self):
        self.stopped = True

    def position(self):
        return self._pos


class _UnspawnableCursor(_FakeCursor):
    """A cursor source whose helper process will not even spawn."""

    def start(self):
        self.started = True
        return False


class TestCursorSourceStamping:
    """The `screencast_cursor` opt-in: its position wins over delta tracking."""

    def test_a_click_takes_the_cursor_source_position(self):
        b = WaylandCaptureBackend([], cursor_source=_FakeCursor((500, 300)))
        _feed(b, _FakeEvent(e.EV_KEY, e.BTN_LEFT, 1))
        (click,) = _drain(b)
        assert (click.x, click.y) == (500, 300)

    def test_motion_takes_the_cursor_source_position(self):
        b = WaylandCaptureBackend(
            [], screen_size=(1280, 800), cursor_source=_FakeCursor((700, 450))
        )
        _feed(
            b, _FakeEvent(e.EV_REL, e.REL_X, 10), _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0)
        )
        (motion,) = _drain(b)
        assert (motion.x, motion.y) == (700, 450)

    def test_it_falls_back_to_delta_tracking_before_a_position_arrives(self):
        # A source that has emitted nothing yet (position() is None) leaves the
        # centre-seeded delta tracking in place -- same as having no source.
        b = WaylandCaptureBackend(
            [], screen_size=(1280, 800), cursor_source=_FakeCursor(None)
        )
        _feed(
            b,
            _FakeEvent(e.EV_REL, e.REL_X, 10),
            _FakeEvent(e.EV_REL, e.REL_Y, -10),
            _FakeEvent(e.EV_SYN, e.SYN_REPORT, 0),
            _FakeEvent(e.EV_KEY, e.BTN_LEFT, 1),
        )
        _motion, click = _drain(b)
        assert (click.x, click.y) == (650, 390)  # 640,400 centre + (10, -10)

    def test_stop_stops_the_cursor_source(self):
        cur = _FakeCursor()
        WaylandCaptureBackend([], cursor_source=cur).stop()
        assert cur.stopped

    def test_no_cursor_source_is_the_unchanged_default(self):
        # Without a source, a click with no motion still says the origin -- the
        # behaviour every non-opt-in recording keeps.
        b = WaylandCaptureBackend([])
        _feed(b, _FakeEvent(e.EV_KEY, e.BTN_LEFT, 1))
        (click,) = _drain(b)
        assert (click.x, click.y) == (0, 0)


class _StuckThread:
    """A reader that never stops, without costing the join its wall time.

    `stop` asks a thread only for `join` and `is_alive`, so the branch under
    test is reachable without a real thread and without waiting out the
    three-second timeout in a suite that otherwise runs in seconds.
    """

    def __init__(self, alive=True):
        self._alive = alive
        self.joined_with = None

    def join(self, timeout=None):
        self.joined_with = timeout

    def is_alive(self):
        return self._alive


class _ClosableDevice:
    """An evdev device that only records whether it was closed."""

    def __init__(self, fd=7, path="/dev/input/event7"):
        self._fd, self.path, self.closed = fd, path, False

    def fileno(self):
        return self._fd

    def close(self):
        self.closed = True


class TestReaderFailureContract:
    """A reader thread that dies must not strand the consumer in `queue.get()`.

    `events()` blocks on a queue whose only terminator is the sentinel, and
    before this the sentinel came from `stop` alone -- so an exception
    escaping the reader left nothing to end the stream and the recorder waited
    for input that could never arrive. Every exit path now posts it.
    """

    def _failing(self, exc):
        backend = WaylandCaptureBackend([])

        def boom(_sel):
            raise exc

        backend._reader_loop = boom
        return backend

    def test_a_dead_reader_terminates_the_event_stream(self):
        backend = self._failing(ValueError("decode fault"))
        backend._run()
        # Would block forever before the fix; the sentinel ends it.
        assert list(backend.events()) == []

    def test_events_already_captured_survive_the_failure(self):
        backend = self._failing(ValueError("decode fault"))
        _feed(backend, _FakeEvent(e.EV_KEY, e.BTN_LEFT, 1))
        backend._run()
        # Queued before the fault, so they are still the user's recording --
        # and they arrive before the terminator, not after it.
        (click,) = list(backend.events())
        assert click.kind == "button_press"

    def test_the_failure_is_admitted_to_in_the_notes(self):
        backend = self._failing(ValueError("decode fault"))
        backend._run()
        (note,) = backend.notes
        assert "capture stopped early" in note
        assert "ValueError: decode fault" in note

    def test_failed_carries_the_exception_for_a_caller_that_wants_it(self):
        exc = ValueError("decode fault")
        backend = self._failing(exc)
        backend._run()
        assert backend.failed is exc

    def test_failed_is_none_after_a_clean_stop(self):
        backend = WaylandCaptureBackend([])
        backend._reader_loop = lambda _sel: None
        backend._run()
        assert backend.failed is None
        assert backend.notes == []

    def test_a_selector_that_cannot_be_built_still_terminates(self, monkeypatch):
        # The failure the old code could not survive at all: raised before the
        # loop, so no `finally` of any kind had been entered.
        def boom():
            raise OSError("no file descriptors")

        monkeypatch.setattr(selectors, "DefaultSelector", boom)
        backend = WaylandCaptureBackend([])
        backend._run()
        assert list(backend.events()) == []
        assert "OSError: no file descriptors" in backend.notes[0]

    def test_a_registration_failure_still_terminates(self):
        # Registration happens inside `_reader_loop`, over real device
        # objects; a device whose `fileno` is unusable raised straight out.
        backend = WaylandCaptureBackend([])
        backend._devices = [_ClosableDevice(fd=-1)]
        backend._run()
        assert list(backend.events()) == []
        assert backend.failed is not None


class TestDrainIsBoundedToTheCall:
    """`drain` yields what was buffered at the call, never what arrives after.

    On a Wayland recording `cooperative_interrupts` is False, so Ctrl-C
    reaches the recorder's tail collection while the evdev reader thread is
    still capturing -- `stop()` runs only in the command line's own finally. A
    drain that loops until the queue is Empty therefore absorbs post-interrupt
    input into the recording for as long as input keeps coming; every sibling
    backend bounds the read at the call-time queue size for this reason (see
    x11's `drain`), and this one has to match.
    """

    def _event(self, keysym):
        return RawEvent(kind="key_press", timestamp=1.0, keysym=keysym)

    def test_input_arriving_during_the_drain_is_not_absorbed(self):
        b = WaylandCaptureBackend([])
        for key in ("a", "b", "c"):
            b._queue.put(self._event(key))
        drained = []
        for ev in b.drain():
            if len(drained) < 3:
                # The reader thread is still capturing: one more event lands
                # while each buffered one is worked through.
                b._queue.put(self._event("late"))
            drained.append(ev.keysym)
        assert drained == ["a", "b", "c"]

    def test_the_end_of_stream_marker_is_put_back_not_swallowed(self):
        # Mirrors x11's handling: a reader that calls `events` after the
        # drain must still find the marker and terminate.
        b = WaylandCaptureBackend([])
        b._queue.put(self._event("a"))
        b._queue.put(None)  # the sentinel `stop` posts
        assert [ev.keysym for ev in b.drain()] == ["a"]
        assert b._queue.get_nowait() is None

    def test_nothing_past_the_marker_is_yielded(self):
        # The drain stops at the marker; what landed behind it belongs to
        # whoever reads the stream next, and the put-back marker still ends
        # that read.
        b = WaylandCaptureBackend([])
        b._queue.put(None)
        b._queue.put(self._event("late"))
        assert list(b.drain()) == []
        assert [ev.keysym for ev in b.events()] == ["late"]


class TestStopLifecycle:
    """`stop` must not close descriptors the reader may still be reading."""

    def test_a_live_reader_keeps_its_devices_open(self):
        backend = WaylandCaptureBackend([])
        device = _ClosableDevice()
        backend._devices = [device]
        backend._thread = _StuckThread(alive=True)
        backend.stop()
        assert not device.closed, "closed a device under a live reader"
        (note,) = backend.notes
        assert "did not stop within 3s" in note

    def test_a_stopped_reader_releases_its_devices(self):
        backend = WaylandCaptureBackend([])
        device = _ClosableDevice()
        backend._devices = [device]
        backend._thread = _StuckThread(alive=False)
        backend.stop()
        assert device.closed
        assert backend.notes == []

    def test_stop_still_joins_before_deciding(self):
        backend = WaylandCaptureBackend([])
        thread = _StuckThread(alive=False)
        backend._thread = thread
        backend.stop()
        assert thread.joined_with == 3

    def test_stop_is_safe_to_call_twice(self):
        backend = WaylandCaptureBackend([])
        backend._devices = [_ClosableDevice()]
        backend._thread = _StuckThread(alive=False)
        backend.stop()
        backend.stop()  # must not raise on an already-closed device
        assert list(backend.events()) == []

    def test_stop_after_the_reader_already_failed_is_harmless(self):
        backend = WaylandCaptureBackend([])
        backend._reader_loop = lambda _sel: (_ for _ in ()).throw(ValueError("x"))
        backend._run()
        backend.stop()
        assert list(backend.events()) == []


class TestDrmScreenSizeReadsSysfs:
    """`drm_screen_size` against the two shapes sysfs actually presents.

    Everything positional in this backend is guarded on the answer:
    `_scale_abs` leaves an absolute device's raw absinfo values unscaled
    without it, `_flush` skips the delta track, and `start`'s screen-centre
    seed cannot engage -- so None makes `_stamp()` answer (0, 0) for every
    click, scroll and keystroke, which is the symptom the seed exists to
    prevent.

    The second shape was measured on a Fedora 44 KWin box running VMware's
    SVGA II adapter (`vmwgfx`), where *every* connector reports `enabled =
    disabled` including the one driving the display -- whose `modes` still
    read `1280x800`, agreeing with `kscreen-doctor`. A Debian box on the same
    driver reported the flag honestly, so both passes have to work.
    """

    def _sysfs(self, tmp_path, connectors):
        """A fake /sys/class/drm. Values are (enabled, status, modes)."""
        root = tmp_path / "drm"
        root.mkdir()
        for name, fields in connectors.items():
            enabled, status, modes = fields
            node = root / name
            node.mkdir()
            (node / "enabled").write_text(enabled)
            (node / "status").write_text(status)
            (node / "modes").write_text(modes)
        return str(root / "*" / "enabled")

    def _read(self, monkeypatch, pattern):
        import glob as glob_module

        real_glob = glob_module.glob
        monkeypatch.setattr(
            glob_module, "glob", lambda p: real_glob(pattern if "drm" in p else p)
        )
        return wayland_module.drm_screen_size()

    def test_an_honest_enabled_flag_is_used(self, tmp_path, monkeypatch):
        pattern = self._sysfs(
            tmp_path,
            {
                "card0-Virtual-1": ("enabled\n", "connected\n", "1280x800\n1024x768\n"),
                "card0-Virtual-2": ("disabled\n", "disconnected\n", ""),
            },
        )
        assert self._read(monkeypatch, pattern) == (1280, 800)

    def test_a_connector_with_a_mode_is_used_when_no_flag_says_enabled(
        self, tmp_path, monkeypatch
    ):
        # The vmwgfx shape: nothing is flagged enabled, and the connector
        # driving the display is the only one publishing a mode.
        pattern = self._sysfs(
            tmp_path,
            {
                "card0-Virtual-1": ("disabled\n", "connected\n", "1280x800\n"),
                "card0-Virtual-2": ("disabled\n", "disconnected\n", ""),
                "card0-Virtual-3": ("disabled\n", "disconnected\n", ""),
            },
        )
        assert self._read(monkeypatch, pattern) == (1280, 800)

    def test_the_size_the_session_reports_wins_over_the_connector(self):
        # `modes` lists the monitor's preference first, not the mode in use.
        backend = wayland_module.WaylandCaptureBackend(paths=[])
        backend.set_screen_size(1920, 1080)
        backend._abs_ranges[3] = (0, 32767, 0, 32767)
        assert backend._scale_abs(32767, 3, 0) == 1919
        assert backend._scale_abs(32767, 3, 1) == 1079

    def test_a_size_given_to_the_constructor_is_kept(self):
        backend = wayland_module.WaylandCaptureBackend(paths=[], screen_size=(800, 600))
        backend.set_screen_size(1920, 1080)
        assert backend._screen_size == (800, 600)

    def test_an_enabled_connector_still_wins_over_a_merely_moded_one(
        self, tmp_path, monkeypatch
    ):
        # The first pass is kept strictly ahead of the second, so a machine
        # whose flag is honest cannot be answered from a stale connector.
        pattern = self._sysfs(
            tmp_path,
            {
                "card0-Virtual-1": ("disabled\n", "connected\n", "640x480\n"),
                "card0-Virtual-2": ("enabled\n", "connected\n", "1920x1080\n"),
            },
        )
        assert self._read(monkeypatch, pattern) == (1920, 1080)

    def test_no_connector_with_a_mode_is_still_none(self, tmp_path, monkeypatch):
        pattern = self._sysfs(
            tmp_path,
            {
                "card0-Virtual-1": ("disabled\n", "disconnected\n", ""),
                "card0-Virtual-2": ("disabled\n", "disconnected\n", "\n"),
            },
        )
        assert self._read(monkeypatch, pattern) is None

    def test_status_is_preferred_over_a_bare_mode_when_enabled_lies(
        self, tmp_path, monkeypatch
    ):
        # The refinement Fedora 19 earned: there, all eight connectors publish
        # a 640x480 mode while only one is enabled, so "any connector with a
        # mode" is right only by sort order. `status` narrows it properly --
        # measured on Debian and Omarchy, status tracks reality exactly.
        pattern = self._sysfs(
            tmp_path,
            {
                "card0-Virtual-1": ("disabled\n", "disconnected\n", "640x480\n"),
                "card0-Virtual-2": ("disabled\n", "connected\n", "1280x800\n"),
                "card0-Virtual-3": ("disabled\n", "disconnected\n", "640x480\n"),
            },
        )
        assert self._read(monkeypatch, pattern) == (1280, 800)

    def test_a_mode_only_connector_is_still_the_last_resort(
        self, tmp_path, monkeypatch
    ):
        # If a driver gets `status` wrong too, answering None is the actively
        # harmful outcome -- everything positional in this backend is guarded
        # on the size being known.
        pattern = self._sysfs(
            tmp_path,
            {
                "card0-Virtual-1": ("disabled\n", "unknown\n", "1366x768\n"),
                "card0-Virtual-2": ("disabled\n", "unknown\n", ""),
            },
        )
        assert self._read(monkeypatch, pattern) == (1366, 768)

    def test_enabled_still_outranks_a_connected_sibling(self, tmp_path, monkeypatch):
        pattern = self._sysfs(
            tmp_path,
            {
                "card0-Virtual-1": ("disabled\n", "connected\n", "640x480\n"),
                "card0-Virtual-2": ("enabled\n", "connected\n", "1920x1080\n"),
            },
        )
        assert self._read(monkeypatch, pattern) == (1920, 1080)


class TestLogicalCoordinateConversion:
    """Captured physical pixels, emitted in the space the consumers use.

    Measured end to end on a Fedora 44 KWin session at 200%: this backend
    works in DRM physical pixels, while both consumers of its coordinates
    work in compositor logical ones -- the resolver hit-tests them with
    `session.window_at`, and a generated script replays them through
    pyguitest, whose own injection is logical. Asked to move the pointer to
    logical (100, 100), capture observed physical (200, 200): exactly the
    scale factor apart. Unconverted, only the top-left 1/scale of the screen
    mapped into the resolver's space at all.

    With the conversion, the same live run captured (100, 100), (320, 200)
    and (600, 380) for those three injected logical points -- 1:1 across the
    whole screen, including the region that previously fell outside it.
    """

    def _backend(self, scale=None, pos=(200, 200)):
        backend = object.__new__(wayland_module.WaylandCaptureBackend)
        backend._scale = 1.0
        backend._pos = pos
        backend._cursor = None
        backend._cursor_stamped = False
        if scale is not None:
            backend.set_scale(scale)
        return backend

    def test_an_unscaled_session_is_left_exactly_as_it_was(self):
        # Every box in the test fleet is 1x; the conversion must be a no-op.
        assert self._backend()._stamp() == (200, 200)

    def test_a_doubled_session_halves_the_captured_position(self):
        assert self._backend(scale=2.0)._stamp() == (100, 100)

    def test_a_fractional_scale_divides_too(self):
        assert self._backend(scale=1.25, pos=(250, 500))._stamp() == (200, 400)

    def test_the_tracked_position_itself_stays_physical(self):
        # The devices and the DRM mode speak physical, and `_scale_abs` and
        # the delta clamp have to work in it; only the emit boundary converts.
        backend = self._backend(scale=2.0)
        assert backend._pos == (200, 200)
        assert backend._stamp() == (100, 100)

    def test_an_unknown_position_is_still_the_origin(self):
        assert self._backend(scale=2.0, pos=None)._stamp() == (0, 0)

    def test_a_nonsense_scale_is_refused_rather_than_applied(self):
        # A zero or negative factor would divide by zero or mirror the screen.
        backend = self._backend()
        backend.set_scale(0)
        backend.set_scale(-2)
        assert backend._scale == 1.0
        assert backend._stamp() == (200, 200)

    def test_the_cursor_source_position_is_converted_too(self):
        """The screencast cursor goes through the same conversion.

        Measured on Mutter, the one compositor whose ScreenCast stream this
        opt-in has been run against: the stream's `spa_meta_cursor.position`
        is in *physical* pixels, the same space the delta/absolute track
        works in. Left unconverted, the opt-in stamped physical coordinates
        into a recording whose every other coordinate was logical -- two
        spaces in one session, which is worse than either -- and contradicted
        the recorder's own scale note, which tells the reader that captured
        coordinates were converted.
        """
        backend = self._backend(scale=2.0)
        backend._cursor = _FakeCursor((400, 600))
        assert backend._stamp() == (200, 300)
        assert backend._cursor_stamped is True

    def test_an_unscaled_session_leaves_the_cursor_position_untouched(self):
        # Every box in the test fleet is 1x: the conversion is a no-op there,
        # so the opt-in's coordinates are exactly what the stream reported.
        backend = self._backend()
        backend._cursor = _FakeCursor((400, 600))
        assert backend._stamp() == (400, 600)


class TestPointerPositionIsTrustworthy:
    """The gate `auto` consults before substituting this backend for xrecord.

    It has to agree with `_has_untracked_relative_pointer`, which warns about
    the same condition on a running backend: if the two disagreed, `auto`
    would hand over a recording whose own note says its clicks may land on the
    wrong window. The live fleet cannot test this -- every VM there carries an
    absolute tablet -- so the device sets are built here.
    """

    def _mouse(self):
        """A relative-only pointer: buttons and REL axes, no ABS."""
        return {e.EV_KEY: [e.BTN_LEFT], e.EV_REL: [e.REL_X, e.REL_Y]}

    def _keyboard(self):
        return {e.EV_KEY: [e.KEY_A]}

    def _tablet(self):
        """An absolute pointer, the kind `_learn_abs_range` seeds from."""
        return {
            e.EV_KEY: [e.BTN_LEFT],
            e.EV_ABS: [
                (e.ABS_X, _FakeAbsInfo(0, 0, 32767)),
                (e.ABS_Y, _FakeAbsInfo(0, 0, 32767)),
            ],
        }

    def _touchpad(self):
        """Reports ABS_X/Y but moves the cursor relatively -- not a position."""
        return {
            e.EV_KEY: [e.BTN_LEFT, e.BTN_TOOL_FINGER],
            e.EV_ABS: [
                (e.ABS_X, _FakeAbsInfo(0, 0, 1300)),
                (e.ABS_Y, _FakeAbsInfo(0, 0, 700)),
            ],
        }

    def _answer(self, monkeypatch, caps_by_path):
        # The check reads the device nodes itself now -- one pass, ended at
        # the first absolute pointer -- rather than iterating pick_devices()
        # and re-opening everything it picked.
        monkeypatch.setattr(
            wayland_module,
            "_evdev",
            lambda: type(
                "_M",
                (),
                {
                    "list_devices": staticmethod(lambda: list(caps_by_path)),
                    "InputDevice": staticmethod(lambda p: _FakeDevice(caps_by_path[p])),
                },
            ),
        )
        return wayland_module.pointer_position_is_trustworthy()

    def test_a_relative_only_mouse_is_not_trustworthy(self, monkeypatch):
        assert self._answer(monkeypatch, {"/dev/input/event0": self._mouse()}) is False

    def test_an_absolute_tablet_is(self, monkeypatch):
        assert self._answer(monkeypatch, {"/dev/input/event0": self._tablet()}) is True

    def test_a_tablet_beside_a_mouse_is(self, monkeypatch):
        # The fleet's own shape: one absolute device re-stamps the shared
        # position, so the relative mouse beside it does not spoil it.
        assert (
            self._answer(
                monkeypatch,
                {
                    "/dev/input/event0": self._mouse(),
                    "/dev/input/event1": self._tablet(),
                },
            )
            is True
        )

    def test_a_touchpad_does_not_count_as_absolute(self, monkeypatch):
        # The laptop case, and the one most likely to have the defect:
        # `_learn_abs_range` rejects a BTN_TOOL_FINGER device, so this must too.
        assert (
            self._answer(monkeypatch, {"/dev/input/event0": self._touchpad()}) is False
        )

    def test_a_keyboard_only_set_is_not_trustworthy_either(self, monkeypatch):
        """No pointer *now* is not no pointer for the whole recording.

        The first version exempted a keyboard-only set -- "nothing clicks, so
        no seeded position can be mis-stamped" -- and this backend digs the
        hole in that itself: `_RESCAN_SECONDS` adds devices that appear
        *during* a recording, so a mouse plugged in mid-session gets the
        seeded position, and `_has_untracked_relative_pointer` cannot warn
        because it is evaluated once at `start`. Reported on PR #84.
        """
        assert (
            self._answer(monkeypatch, {"/dev/input/event0": self._keyboard()}) is False
        )

    def test_a_degenerate_absolute_range_is_not_trustworthy(self, monkeypatch):
        flat = {
            e.EV_KEY: [e.BTN_LEFT],
            e.EV_ABS: [
                (e.ABS_X, _FakeAbsInfo(0, 0, 0)),
                (e.ABS_Y, _FakeAbsInfo(0, 0, 0)),
            ],
        }
        assert self._answer(monkeypatch, {"/dev/input/event0": flat}) is False

    def test_an_unreadable_device_is_skipped_not_assumed_fine(self, monkeypatch):
        caps = {
            "/dev/input/event0": OSError("gone"),
            "/dev/input/event1": self._mouse(),
        }
        assert self._answer(monkeypatch, caps) is False


@pytest.mark.skipif(
    XkbTranslator.create("us") is None, reason="libxkbcommon.so.0 not loadable"
)
class TestLocksAlreadyOn:
    """Num Lock is lit before the recording starts, on most desktops."""

    @staticmethod
    def _typed(*lit):
        backend = WaylandCaptureBackend([])
        backend._devices = [
            types.SimpleNamespace(leds=lambda: list(lit)),
            types.SimpleNamespace(),  # a pointer: no lights to ask about
        ]
        backend._xkb = XkbTranslator.create("us")
        backend._xkb.toggle_locks(backend._lit_locks(e))
        return [backend._xkb.key(code, True)[:2] for code in (e.KEY_KP7, e.KEY_A)]

    def test_the_keypad_types_digits_when_num_lock_is_lit(self):
        assert self._typed(e.LED_NUML) == [("KP_7", "7"), ("a", "a")]

    def test_it_moves_the_cursor_when_it_is_not(self):
        assert self._typed() == [("KP_Home", ""), ("a", "a")]

    def test_caps_lock_gives_capitals(self):
        assert self._typed(e.LED_CAPSL) == [("KP_Home", ""), ("A", "A")]


@pytest.mark.skipif(
    XkbTranslator.create("us") is None, reason="libxkbcommon.so.0 not loadable"
)
class TestALockPressedWhileStarting:
    """Pressed once the devices were open, before their lights were read."""

    @staticmethod
    def _backend(*lit):
        backend = WaylandCaptureBackend([])
        backend._devices = [
            types.SimpleNamespace(
                leds=lambda: list(lit),
                capabilities=lambda: {e.EV_LED: [e.LED_NUML, e.LED_CAPSL]},
            )
        ]
        backend._clock_offset = 0.0
        backend._xkb = XkbTranslator.create("us")
        backend._xkb.toggle_locks(backend._lit_locks(e))
        assert backend._has_lights(e)
        backend._lights_read_at = 1000.0
        return backend

    @staticmethod
    def _tap(backend, code, ts):
        _feed(
            backend,
            _FakeEvent(e.EV_KEY, code, 1, ts),
            _FakeEvent(e.EV_KEY, code, 0, ts + 0.01),
        )

    def _types(self, backend, code=e.KEY_KP7):
        _drain(backend)
        self._tap(backend, code, 1002.0)
        return _drain(backend)[0].text

    def test_a_press_the_light_already_showed_is_not_counted_twice(self):
        backend = self._backend(e.LED_NUML)
        self._tap(backend, e.KEY_NUMLOCK, 999.9)
        assert [raw.keysym for raw in _drain(backend)] == ["Num_Lock"] * 2
        assert self._types(backend) == "7"

    def test_a_press_the_light_had_not_shown_yet_counts_when_it_does(self):
        backend = self._backend()
        self._tap(backend, e.KEY_NUMLOCK, 999.9)
        _feed(backend, _FakeEvent(e.EV_LED, e.LED_NUML, 1, 1000.1))
        assert self._types(backend) == "7"

    def test_caps_lock_the_same(self):
        backend = self._backend(e.LED_CAPSL)
        self._tap(backend, e.KEY_CAPSLOCK, 999.9)
        assert self._types(backend, e.KEY_A) == "A"

    def test_a_press_since_counts_at_once_and_its_light_changes_nothing(self):
        backend = self._backend(e.LED_NUML)
        self._tap(backend, e.KEY_NUMLOCK, 1000.1)
        _feed(backend, _FakeEvent(e.EV_LED, e.LED_NUML, 0, 1000.2))
        assert self._types(backend) == ""

    def test_another_key_from_before_is_still_held(self):
        backend = self._backend()
        _feed(backend, _FakeEvent(e.EV_KEY, e.KEY_LEFTSHIFT, 1, 999.9))
        assert self._types(backend, e.KEY_A) == "A"
