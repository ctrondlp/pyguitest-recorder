"""Recorder.start()'s own lifecycle: what it opens, and what happens on failure.

Nothing here drives a real X server or pyguitest session -- `_open_session`
and `_open_resolver` are overridden directly so this exercises `start()`'s
own wiring, not the connection logic underneath it (already covered
elsewhere).
"""

from __future__ import annotations

import contextlib
import threading
import time
from typing import Any, ClassVar
from unittest import mock

import pytest

from conftest import FakeResolver
from pyguitest_recorder.analyzer import Normalizer
from pyguitest_recorder.backends import x11 as x11_module
from pyguitest_recorder.backends.base import CaptureUnavailable, RawEvent
from pyguitest_recorder.config import ConfigError, Settings
from pyguitest_recorder.model import ElementRef, Recording
from pyguitest_recorder.recorder import Recorder
from pyguitest_recorder.stopkey import StopKey
from pyguitest_recorder.windows import NullResolver


def _key(kind: str, ts: float, keysym: str = "Escape") -> RawEvent:
    return RawEvent(kind=kind, timestamp=ts, keysym=keysym)


def _key_injected(kind: str, ts: float, keysym: str) -> RawEvent:
    return RawEvent(kind=kind, timestamp=ts, keysym=keysym, injected=True)


class FakeBackend:
    """A capture backend whose start() fails after being asked to start."""

    name = "fake"

    def __init__(self, fails: bool = False) -> None:
        self.fails = fails
        self.started = False
        self.stopped = False

    def start(self) -> None:
        if self.fails:
            raise CaptureUnavailable("no RECORD extension")
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def events(self):
        return iter(())


class FakeSession:
    """A pyguitest Session stand-in with a close() a test can spy on."""

    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _recorder(session: FakeSession | None) -> Recorder:
    settings = Settings(window_context=False, element_context=False)
    recorder = Recorder(settings=settings)
    recorder._open_session = mock.Mock(return_value=session)  # type: ignore[method-assign]
    recorder._open_resolver = mock.Mock(return_value=NullResolver())  # type: ignore[method-assign]
    return recorder


def test_a_successful_start_opens_the_session_and_the_backend() -> None:
    session = FakeSession()
    backend = FakeBackend(fails=False)
    recorder = _recorder(session)
    with mock.patch("pyguitest_recorder.recorder.choose_backend", return_value=backend):
        recorder.start()
    assert backend.started
    assert recorder._session is session
    assert not session.closed


def test_a_restarted_recorder_can_be_stopped_again() -> None:
    # `stop` latches `_stopping` so a second stop is a no-op, but the latch
    # used to outlive the recording: `start` never reset it, so a reused or
    # restarted Recorder -- public API, and `start`'s own failure path calls
    # `stop` -- could never be stopped again. Its next run never claimed the
    # context and every later stop returned at the guard, with the capture
    # backend still recording input and the session never closed.
    first_session, second_session = FakeSession(), FakeSession()
    first_backend, second_backend = FakeBackend(fails=False), FakeBackend(fails=False)
    recorder = _recorder(first_session)
    with mock.patch(
        "pyguitest_recorder.recorder.choose_backend", return_value=first_backend
    ):
        recorder.start()
    recorder.stop()
    assert first_backend.stopped

    recorder._open_session = mock.Mock(return_value=second_session)  # type: ignore[method-assign]
    with mock.patch(
        "pyguitest_recorder.recorder.choose_backend", return_value=second_backend
    ):
        recorder.start()
    assert recorder._stopping is False
    recorder.stop()
    assert second_backend.stopped, "the second recording's capture was unstoppable"
    assert second_session.closed, "the second recording's session leaked"


def test_a_motion_setting_with_nothing_to_record_from_is_refused_here_too() -> None:
    # `Recorder` is public API, so the command line is not the only capture
    # path. The refusal lives on the record path rather than in
    # `Settings.__post_init__` (so that `--regenerate --recorded-motion` is
    # allowed), and `main()` is only one caller of it: a library caller
    # building a Recorder directly got no refusal and a script of silent
    # teleports, which is the outcome the check exists to prevent.
    recorder = Recorder(settings=Settings(motion="recorded", record_motion=False))
    with pytest.raises(ConfigError, match="needs record_motion"):
        recorder.start()


def test_that_refusal_comes_before_any_backend_or_session_is_opened() -> None:
    # A configuration that cannot be served should cost nothing: no capture
    # backend chosen, so no consent dialog and no device opened on the way to
    # being told the setting is unusable.
    recorder = Recorder(settings=Settings(motion="verbatim", record_motion=False))
    with (
        mock.patch("pyguitest_recorder.recorder.choose_backend") as chosen,
        pytest.raises(ConfigError),
    ):
        recorder.start()
    assert not chosen.called


def test_a_regenerate_shaped_motion_setting_is_not_refused_on_the_record_path() -> None:
    # The other half: `record_motion` on with a rendered-motion setting is
    # exactly what a capture asking for waypoints looks like, and must start.
    recorder = _recorder(FakeSession())
    recorder.settings = Settings(
        window_context=False,
        element_context=False,
        motion="recorded",
        record_motion=True,
    )
    backend = FakeBackend(fails=False)
    with mock.patch("pyguitest_recorder.recorder.choose_backend", return_value=backend):
        recorder.start()
    assert backend.started


def test_the_session_is_not_leaked_when_the_backend_fails_to_start() -> None:
    # Live-caught by a repo-wide bug audit, not live testing: the session
    # this opens is already real by the time backend.start() runs (RECORD
    # missing, the second display connection refused, the record thread
    # failing) -- without cleanup here, nothing else ever closes it, since
    # the CLI's own except CaptureUnavailable: return 1 never reaches
    # Recorder.stop() (that only runs in the finally around Recorder.run(),
    # which start() failing never lets the caller reach).
    session = FakeSession()
    backend = FakeBackend(fails=True)
    recorder = _recorder(session)
    with mock.patch("pyguitest_recorder.recorder.choose_backend", return_value=backend):
        try:
            recorder.start()
        except CaptureUnavailable:
            pass
        else:
            raise AssertionError("expected CaptureUnavailable")
    assert session.closed
    assert backend.stopped


class TestStopProgress:
    """`on_stop_progress`, and the interval that decides when a run resets.

    Exercises `_stop_sequence` directly -- it only reads `self.settings` and the
    recogniser those settings build, so a bare `Recorder` needs no backend or
    session at all to test the stop-key state machine in isolation. The machine
    itself is `StopKey`, which the capture backend runs over the same stream;
    it is tested in test_stopkey.
    """

    def _recorder(self, **settings_kwargs):
        return Recorder(settings=Settings(**settings_kwargs))

    def test_fires_on_a_press_that_does_not_yet_complete_the_run(self):
        calls = []
        recorder = self._recorder()
        recorder.on_stop_progress = lambda got, needed: calls.append((got, needed))
        recorder._stop_sequence(_key("key_press", 0.0))
        assert calls == [(1, 2)]

    def test_does_not_fire_on_the_press_that_completes_the_run(self):
        calls = []
        recorder = self._recorder()
        recorder.on_stop_progress = lambda got, needed: calls.append((got, needed))
        recorder._stop_sequence(_key("key_press", 0.0))
        recorder._stop_sequence(_key("key_release", 0.05))
        _, stop = recorder._stop_sequence(_key("key_press", 0.1))
        assert stop is True
        assert calls == [(1, 2)]

    def test_does_not_fire_on_a_release(self):
        calls = []
        recorder = self._recorder()
        recorder.on_stop_progress = lambda got, needed: calls.append((got, needed))
        recorder._stop_sequence(_key("key_press", 0.0))
        calls.clear()
        recorder._stop_sequence(_key("key_release", 0.05))
        assert calls == []

    def test_fires_again_after_a_too_slow_reset_starts_a_new_run(self):
        # Seen live: a first press outside the interval does not just vanish
        # silently -- it starts a fresh run of its own, which should also
        # tell the user their (now first) press registered.
        calls = []
        recorder = self._recorder(stop_key_interval=1.0)
        recorder.on_stop_progress = lambda got, needed: calls.append((got, needed))
        recorder._stop_sequence(_key("key_press", 0.0))
        recorder._stop_sequence(_key("key_release", 0.05))
        calls.clear()
        recorder._stop_sequence(_key("key_press", 2.0))
        assert calls == [(1, 2)]

    def test_none_is_the_default_and_nothing_calls_it(self):
        recorder = self._recorder()
        assert recorder.on_stop_progress is None
        # Must not raise with no listener attached.
        recorder._stop_sequence(_key("key_press", 0.0))

    def test_reflects_a_custom_stop_key_presses_setting(self):
        calls = []
        recorder = self._recorder(stop_key_presses=3)
        recorder.on_stop_progress = lambda got, needed: calls.append((got, needed))
        recorder._stop_sequence(_key("key_press", 0.0))
        assert calls == [(1, 3)]


class TestOnCheck:
    """`on_check`, fired the moment an Assertion is added to the recording."""

    def _recorder_with_normalizer(self, resolver) -> Recorder:
        recorder = Recorder(settings=Settings())
        recorder._normalizer = Normalizer(resolver=resolver, started=0.0)
        return recorder

    def _check_chord(self):
        return [
            RawEvent(kind="key_press", timestamp=1.0, keysym="Control_L", x=10, y=10),
            RawEvent(kind="key_press", timestamp=1.05, keysym="1", x=10, y=10),
        ]

    def test_fires_for_a_recorded_check(self):
        calls = []
        resolver = FakeResolver(
            elements=[((0, 0, 100, 100), ElementRef(role="label", name="Status"))],
            text="Saved",
        )
        recorder = self._recorder_with_normalizer(resolver)
        recorder.on_check = calls.append
        recorder._consume(self._check_chord())
        assert len(calls) == 1
        assert calls[0].check == "text"
        assert calls[0].expected == "Saved"

    def test_does_not_fire_for_an_ordinary_keystroke(self):
        calls = []
        recorder = self._recorder_with_normalizer(FakeResolver())
        recorder.on_check = calls.append
        recorder._consume(
            [RawEvent(kind="key_press", timestamp=1.0, keysym="a", text="a", x=0, y=0)]
        )
        recorder._consume([RawEvent(kind="key_release", timestamp=1.05, keysym="a")])
        assert calls == []

    def test_none_is_the_default_and_nothing_calls_it(self):
        recorder = self._recorder_with_normalizer(FakeResolver())
        assert recorder.on_check is None
        # Must not raise with no listener attached.
        recorder._consume(self._check_chord())


class TestRecordRaw:
    """`record_raw`: whether the raw capture stream is kept beside the normalized ones.

    `Recording.raw` is the most sensitive thing the recorder can hold -- every
    keystroke typed into every application, unfiltered by the normalizer's
    "record intent, not input" rule (see `Recording`'s own docstring). Off is
    the default for exactly that reason, so a `_consume` that appended to it
    unconditionally would turn every recording into a keylogger regardless of
    what the user asked for.
    """

    def _recorder(self, **settings: Any) -> Recorder:
        recorder = Recorder(settings=Settings(**settings))
        recorder._normalizer = Normalizer(resolver=NullResolver(), started=0.0)
        return recorder

    def _keystroke(self) -> list[RawEvent]:
        return [
            RawEvent(kind="key_press", timestamp=1.0, keysym="a", text="a"),
            RawEvent(kind="key_release", timestamp=1.05, keysym="a"),
        ]

    def test_true_retains_the_raw_events(self):
        recorder = self._recorder(record_raw=True)
        recorder._consume(self._keystroke())
        assert len(recorder.recording.raw) == 2
        assert recorder.recording.raw[0]["keysym"] == "a"

    def test_false_is_the_default_and_drops_them(self):
        recorder = self._recorder()
        recorder._consume(self._keystroke())
        assert recorder.recording.raw == []


def test_stop_key_interval_default_is_loosened_from_the_original_1_0():
    # 1.0 measured live as too tight for a natural press-pause-press cadence
    # with no feedback that the first press registered -- a real capture
    # showed a 1.333s gap between two presses meant as one deliberate run.
    assert Settings().stop_key_interval == 2.0


def test_check_key_default_moved_off_a_bare_function_key():
    # ctrl+F1 measured live as unusable on a real laptop: its F1 sends the
    # XF86_AudioMute hardware keysym instead of the literal F1 the matcher
    # looks for, so the check silently never fires.
    assert Settings().check_key == "ctrl+1"


def test_announce_checks_defaults_on():
    assert Settings().announce_checks is True


class _SilentBackend:
    """A capture backend that hands over a fixed stream and nothing else.

    The three fakes below differ only in how the stream ends and in what the run
    is still owed when it does, so the parts that are the same live here: a
    name, a no-op lifecycle, and a `drain` that reports having been asked.
    """

    name = "fake"

    def __init__(self, *events: RawEvent) -> None:
        self._events = list(events)
        self.drained = False

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def events(self):
        return iter(self._events)

    def drain(self):
        self.drained = True
        return iter(())


class InterruptedBackend(_SilentBackend):
    """A capture backend interrupted while its queue still held events.

    The first event is what the recording loop had seen; the rest is everything
    capture had already delivered but not yet handed over -- which is the state
    a run that fell behind live input is in.
    """

    def events(self):
        delivered, self._events = self._events[0], self._events[1:]
        yield delivered
        raise KeyboardInterrupt

    def drain(self):
        self.drained = True
        return iter(self._events)


class InterruptedTwiceBackend(InterruptedBackend):
    """A capture backend interrupted again while its tail is being collected.

    The first tail event is delivered and the interrupt lands before the next,
    which is where an impatient Ctrl-C lands on a long backlog.
    """

    def drain(self):
        self.drained = True
        yield self._events[0]
        raise KeyboardInterrupt


class NoDrainBackend:
    """A capture backend that predates `drain`: interrupted, and nothing more."""

    name = "fake"

    def __init__(self, *events: RawEvent) -> None:
        self._events = list(events)

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def events(self):
        yield self._events[0]
        raise KeyboardInterrupt


class StopKeyBackend(_SilentBackend):
    """A capture backend whose own events end the recording."""


class StoppedBackend(StopKeyBackend):
    """A capture backend that recognised the stop chord itself.

    `stop_pressed_at` is what such a backend sets when it ends the stream where
    the chord completed -- the moment the recording's own note is written from.
    """

    def __init__(self, stopped_at: float | None, *events: RawEvent) -> None:
        super().__init__(*events)
        self.stop_pressed_at = stopped_at


def _start(backend: Any) -> Recorder:
    """Start a recorder on `backend`, with no session behind it."""
    recorder = _recorder(FakeSession())
    with mock.patch("pyguitest_recorder.recorder.choose_backend", return_value=backend):
        recorder.start()
    return recorder


def _run(backend: Any) -> Recording:
    """Run one recording against `backend`, with no session behind it."""
    return _start(backend).run()


class NotingBackend(_SilentBackend):
    """A capture backend with something to admit to, the way evdev has.

    `notes` is not in the `CaptureBackend` protocol -- the three fakes above
    carry none and stay valid, which is the half of this worth a test of its
    own.
    """

    notes: ClassVar[list[str]] = [
        "the kernel dropped input events while recording (SYN_DROPPED)"
    ]


def test_what_a_backend_admits_to_reaches_the_recording() -> None:
    # The evdev backend learns two things only while capturing -- the kernel
    # dropping events under load, a device it could not open -- and both are
    # facts about how complete the recording is. Collected at the end like the
    # resolver's late warnings, since the environment block was built before
    # capture even started.
    recording = _run(NotingBackend())
    assert [n for n in recording.environment.notes if "SYN_DROPPED" in n]


def test_the_injected_keys_note_reaches_the_recording_by_name() -> None:
    # `_injected_note` has its own tests for what the line may and may not
    # say; this is the other half, and the half those cannot see: that a run
    # which saw injected presses actually attaches it. A note nobody appends
    # is as absent as one that was never written, and the keep-awake case is
    # the one a reader is meant to recognise instantly.
    recording = _run(_SilentBackend(_key_injected("key_press", 1.0, "F15")))
    notes = [n for n in recording.environment.notes if "injected" in n]
    assert notes, recording.environment.notes
    assert "F15" in " ".join(notes)


def test_an_injected_run_that_typed_text_is_noted_without_naming_it() -> None:
    # The same attachment on the path that matters most: an auto-typed
    # password is marked injected too, and the note still has to arrive --
    # saying that a macro tool was typing while naming none of what it typed.
    recording = _run(
        _SilentBackend(
            RawEvent(
                kind="key_press", timestamp=1.0, keysym="s", injected=True, text="s"
            )
        )
    )
    notes = [n for n in recording.environment.notes if "injected" in n]
    assert notes, recording.environment.notes
    assert "names and number withheld" in " ".join(notes)
    assert not any(character.isdigit() for character in " ".join(notes))


class LateNotingBackend(_SilentBackend):
    """A backend whose note is written during teardown, as Wayland's is.

    `WaylandCaptureBackend.stop()` adds its reader-still-alive timeout note
    there -- the note that says the recording may have lost events -- so it
    arrives after `run()` has already collected everything it could see.
    """

    def __init__(self, *events: RawEvent) -> None:
        super().__init__(*events)
        self.notes: list[str] = []

    def stop(self) -> None:
        self.notes.append("the capture reader did not stop; events may be missing")


def test_a_note_written_during_teardown_still_reaches_the_recording() -> None:
    # The single warning most worth having was the one guaranteed to be
    # missing: `run()` collects notes at its own end and the CLI calls
    # `stop()` afterwards, so a note added by the backend's shutdown reached
    # neither the saved session nor the generated script.
    backend = LateNotingBackend()
    recorder = _start(backend)
    recording = recorder.run()
    assert not [n for n in recording.environment.notes if "may be missing" in n]
    recorder.stop()
    assert [n for n in recording.environment.notes if "may be missing" in n]


class FailingMidStreamBackend(_SilentBackend):
    """A backend that delivers some events and then fails, as win32 can."""

    def events(self):
        yield from self._events
        raise CaptureUnavailable("the message pump died")


def test_a_capture_failure_mid_recording_keeps_what_was_captured() -> None:
    # Nothing above run() catches this: the CLI's handler wraps start(), and
    # main() catches only ConfigError and ValueError -- so letting it
    # propagate would discard an hour of recording as a traceback. What was
    # captured before the failure is a real recording.
    backend = FailingMidStreamBackend(
        RawEvent(kind="key_press", timestamp=1.0, keysym="a"),
    )
    recording = _run(backend)
    assert recording.events, "the events captured before the failure were lost"
    assert [n for n in recording.environment.notes if "capture failed while" in n]


class FailingMidStreamWithQueuedTailBackend(FailingMidStreamBackend):
    """A backend whose queue still holds a burst delivered just before it died.

    The same shape `InterruptedBackend`'s tail has, but behind a capture
    failure instead of an interrupt -- win32's queue can hold events behind
    the one that carried the failure, and losing them with it would throw
    away exactly what the failure note claims was kept.
    """

    def drain(self):
        self.drained = True
        yield RawEvent(kind="key_press", timestamp=1.1, keysym="z", text="z")


def test_a_capture_failure_mid_recording_also_drains_what_was_queued_behind_it() -> (
    None
):
    backend = FailingMidStreamWithQueuedTailBackend(
        RawEvent(kind="key_press", timestamp=1.0, keysym="a", text="a"),
    )
    recording = _run(backend)
    assert backend.drained, "the tail queued behind the failure was never collected"
    assert [type(e).__name__ for e in recording.events] == ["TextInput"]
    assert recording.events[0].text == "az"


def test_a_backend_with_nothing_to_admit_to_adds_no_note() -> None:
    # Only that the collection adds nothing of its own: the environment block
    # has notes of its own to put here (an XWayland session says so), and this
    # runs on machines that produce them.
    recording = _run(_SilentBackend())
    assert not [n for n in recording.environment.notes if "SYN_DROPPED" in n]


def test_two_concurrent_collections_do_not_duplicate_a_note() -> None:
    """Overlapping `_collect_warnings` calls must not write a note twice.

    It is called from `run()`'s tail and from `stop()` on another thread,
    and its merge is read-then-append: two overlapping calls could both
    find a note missing and both add it, so the saved recording carried
    the same warning twice.

    The overlap is forced rather than raced: membership is checked through
    `notes.__contains__`, so a list whose `__contains__` computes its answer
    and *then* holds the caller at a barrier parks both threads between
    their check and their append -- the exact window the merge leaves open.
    With the lock the second caller never reaches the barrier until the
    first has appended (the barrier times out and breaks, which is the
    pass); without it both check an empty list and both append.
    """
    barrier = threading.Barrier(2, timeout=0.5)

    class HoldingList(list):
        def __contains__(self, item: object) -> bool:
            present = super().__contains__(item)
            with contextlib.suppress(threading.BrokenBarrierError):
                barrier.wait()
            return present

    recorder = Recorder(settings=Settings())
    recorder._backend = NotingBackend()
    recorder.recording.environment.notes = HoldingList()
    first = threading.Thread(target=recorder._collect_warnings)
    second = threading.Thread(target=recorder._collect_warnings)
    first.start()
    second.start()
    first.join(timeout=5.0)
    second.join(timeout=5.0)
    notes = list(recorder.recording.environment.notes)
    assert notes.count(NotingBackend.notes[0]) == 1, notes


def test_a_stop_from_another_thread_keeps_the_context_until_run_has_drained() -> None:
    """Resolution happens at consume time, so the session has to outlive `stop`.

    `stop` is documented as the way to end a run from another thread -- a
    watchdog, a timer, the check scripts -- and it used to close the resolver's
    pyguitest session the moment it was called. A consumer that had fallen
    behind then resolved every remaining event against a closed session and
    kept only its coordinates: the recording came out as bare
    `gui.move_mouse(...)`/`gui.click()` with no window and no element, validated
    clean, and said nothing about what it had lost.

    Reproduced live on GNOME Shell 51.rc against gedit, where the identical
    interaction generated `gui.button("Open").click()` when the consumer was
    given time to catch up and a bare coordinate when it was not. See
    docs/developers/status.md.
    """
    session = FakeSession()
    recorder = _recorder(session)
    open_while_consuming = []

    class StopMidBacklogBackend:
        """Asks the recorder to stop while events are still being delivered."""

        name = "fake"

        def __init__(self) -> None:
            self.stopped = False

        def start(self) -> None:
            pass

        def stop(self) -> None:
            self.stopped = True

        def events(self):
            yield RawEvent(kind="key_press", timestamp=1.0, keysym="a", text="a")
            recorder.stop()
            open_while_consuming.append(session.closed)
            yield RawEvent(kind="key_press", timestamp=1.1, keysym="b", text="b")
            open_while_consuming.append(session.closed)

    backend = StopMidBacklogBackend()
    with mock.patch("pyguitest_recorder.recorder.choose_backend", return_value=backend):
        recorder.start()
    recording = recorder.run()

    assert backend.stopped, "capture itself must stop straight away"
    assert open_while_consuming == [False, False], (
        "the session was closed while events were still being consumed"
    )
    assert session.closed, "and must be closed once the run is finished with it"
    assert [e.text for e in recording.events] == ["ab"]


def test_a_stop_landing_before_run_claims_the_context_does_not_lose_it() -> None:
    """The same loss as above, in the gap `_consuming` left open.

    `run` marks itself as consuming after its setup checks, so a `stop` from
    another thread arriving in that gap used to see a run that was not yet
    consuming, close the session, and leave the run to work through its
    backlog against a dead one. Narrow, but it is the exact failure the flag
    was added to prevent, so the transition is made under a lock and this
    pins it: the stop wins admission, the run consumes nothing, and the
    context is closed exactly once.
    """
    session = FakeSession()
    recorder = _recorder(session)
    backend = FakeBackend(fails=False)
    with mock.patch("pyguitest_recorder.recorder.choose_backend", return_value=backend):
        recorder.start()

    recorder.stop()  # lands before run() is ever entered
    assert session.closed, "no run was consuming, so stop closes it itself"

    session.closed = False  # would be set again by a second, wrong close
    recording = recorder.run()
    assert not session.closed, "the run must not close a context it never claimed"
    assert recording.events == []


class TestLagFeedsTheNormalizer:
    """The recorder is what knows how old an event is, so it tells the normalizer."""

    def test_lag_is_the_age_of_the_event_on_the_capture_clock(self):
        recorder = Recorder(settings=Settings())
        with mock.patch("pyguitest_recorder.recorder._now", return_value=110.6):
            lag = recorder._lag_of(RawEvent(kind="key_press", timestamp=110.0))
            assert lag == pytest.approx(0.6)

    def test_an_event_stamped_in_the_future_is_not_negative_lag(self):
        recorder = Recorder(settings=Settings())
        with mock.patch("pyguitest_recorder.recorder._now", return_value=5.0):
            assert recorder._lag_of(RawEvent(kind="key_press", timestamp=9.0)) == 0.0

    def test_start_hands_the_normalizer_that_clock(self):
        recorder = _recorder(FakeSession())
        with mock.patch(
            "pyguitest_recorder.recorder.choose_backend",
            return_value=FakeBackend(fails=False),
        ):
            recorder.start()
        try:
            assert recorder._normalizer is not None
            assert recorder._normalizer.lag == recorder._lag_of
        finally:
            recorder.stop()

    def test_start_hands_the_normalizer_the_backends_queue(self):
        recorder = _recorder(FakeSession())
        backend = FakeBackend(fails=False)
        queued = [RawEvent(kind="key_press", timestamp=1.0, keysym="Tab")]
        backend.pending = lambda: queued  # type: ignore[attr-defined]
        with mock.patch(
            "pyguitest_recorder.recorder.choose_backend", return_value=backend
        ):
            recorder.start()
        try:
            assert recorder._normalizer is not None
            assert recorder._normalizer.pending() == queued
        finally:
            recorder.stop()

    def test_a_backend_that_cannot_show_its_queue_answers_none_not_empty(self):
        # Empty would say "nothing could have moved focus" and trust a late read.
        recorder = _recorder(FakeSession())
        with mock.patch(
            "pyguitest_recorder.recorder.choose_backend",
            return_value=FakeBackend(fails=False),
        ):
            recorder.start()
        try:
            assert recorder._pending_events() is None
        finally:
            recorder.stop()


class TestCooperativeInterrupts:
    """On X11 an interrupt stops capture; it is never raised into `run`."""

    def test_the_backends_own_declaration_decides_it(self):
        # By attribute, not by backend name: a future backend with the same
        # fragile consumer (per-call connection state an async exception can
        # tear mid-request) declares `needs_cooperative_stop` next to that
        # consumer, instead of the shared Recorder having to learn its name
        # -- the drift that silently handed raise-style interrupts to any
        # rename or sibling and reproduced the 90s no-stop hang.
        for declared in (True, False):
            recorder = Recorder(settings=Settings())
            recorder._backend = mock.Mock()
            recorder._backend.needs_cooperative_stop = declared
            assert recorder.cooperative_interrupts is declared

    def test_every_backend_declares_it_and_only_xrecord_needs_it(self):
        # The class attributes, read without constructing anything: the
        # declaration must exist on each backend (a missing one would read
        # as False through getattr and silently change interrupt behavior)
        # and only python-xlib's consumer carries the fragility today.
        from pyguitest_recorder.backends.macos import MacosCaptureBackend
        from pyguitest_recorder.backends.wayland import WaylandCaptureBackend
        from pyguitest_recorder.backends.win32 import Win32CaptureBackend
        from pyguitest_recorder.backends.x11 import X11CaptureBackend

        declared = {
            X11CaptureBackend: True,
            Win32CaptureBackend: False,
            MacosCaptureBackend: False,
            WaylandCaptureBackend: False,
        }
        for backend, expected in declared.items():
            assert "needs_cooperative_stop" in vars(backend), backend.__name__
            assert backend.needs_cooperative_stop is expected, backend.__name__

    def test_with_no_backend_it_is_not_cooperative(self):
        assert Recorder(settings=Settings()).cooperative_interrupts is False

    def test_abandoning_the_tail_ends_the_run_early_and_says_so(self):
        recorder = _recorder(FakeSession())

        class Backend(FakeBackend):
            def events(self_inner):
                for i in range(6):
                    if i == 2:
                        recorder.abandon_tail()
                    yield RawEvent(
                        kind="key_press", timestamp=1.0 + i, keysym="a", text="a"
                    )

        with mock.patch(
            "pyguitest_recorder.recorder.choose_backend", return_value=Backend()
        ):
            recorder.start()
        recording = recorder.run()
        assert any(
            "interrupted a second time" in note for note in recording.environment.notes
        )
        typed = "".join(getattr(e, "text", "") for e in recording.events)
        assert 0 < len(typed) < 6

    def test_an_abandoned_tail_does_not_outlive_the_recording(self):
        # The same latch shape `_stopping` had: `abandon_tail` set the flag
        # and nothing cleared it, so a reused Recorder's next run broke off
        # after its first absorbed event and carried a false "interrupted a
        # second time" note about a recording nobody interrupted.
        recorder = _recorder(FakeSession())

        class Backend(FakeBackend):
            def events(self_inner):
                for i in range(3):
                    yield RawEvent(
                        kind="key_press", timestamp=1.0 + i, keysym="a", text="a"
                    )

        with mock.patch(
            "pyguitest_recorder.recorder.choose_backend", return_value=Backend()
        ):
            recorder.start()
        recorder.abandon_tail()
        recorder.run()
        recorder.stop()

        recorder._open_session = mock.Mock(  # type: ignore[method-assign]
            return_value=FakeSession()
        )
        with mock.patch(
            "pyguitest_recorder.recorder.choose_backend", return_value=Backend()
        ):
            recorder.start()
        assert recorder._abandon_tail is False
        recording = recorder.run()
        assert not any(
            "interrupted a second time" in note for note in recording.environment.notes
        )
        assert "".join(getattr(e, "text", "") for e in recording.events) == "aaa"

    def test_the_per_run_tallies_do_not_outlive_the_recording_either(self):
        # The end-of-run notes read these: left standing, a lag or an
        # injected F15 from recording A wrote A's note into recording B.
        recorder = _recorder(FakeSession())
        with mock.patch(
            "pyguitest_recorder.recorder.choose_backend",
            return_value=FakeBackend(fails=False),
        ):
            recorder.start()
            recorder.stop()
            recorder._worst_lag = 5.0
            recorder._lag_reported_at = 123.0
            recorder._injected_keys = ["F15"]
            recorder._injected_text_keys = 4
            recorder._excluded_events = 2
            recorder._open_session = mock.Mock(  # type: ignore[method-assign]
                return_value=FakeSession()
            )
            recorder.start()
        assert recorder._worst_lag == 0.0
        assert recorder._lag_reported_at == 0.0
        assert recorder._injected_keys == []
        assert recorder._injected_text_keys == 0
        assert recorder._excluded_events == 0
        recorder.stop()

    def test_a_stop_from_another_thread_still_consumes_what_was_queued(self):
        import threading

        recorder = _recorder(FakeSession())

        class Backend(FakeBackend):
            def events(self_inner):
                yield RawEvent(kind="key_press", timestamp=1.0, keysym="a", text="a")
                stopper = threading.Thread(target=recorder.stop)
                stopper.start()
                stopper.join()
                # What capture had already delivered is still in the queue.
                yield RawEvent(kind="key_press", timestamp=1.1, keysym="b", text="b")

        with mock.patch(
            "pyguitest_recorder.recorder.choose_backend", return_value=Backend()
        ):
            recorder.start()
        recording = recorder.run()
        assert "".join(getattr(e, "text", "") for e in recording.events) == "ab"


class TestTheCollectedTail:
    """What an interrupted run does with input capture already delivered."""

    def test_an_interrupted_run_records_what_was_already_captured(self):
        # Live: 39s of wall clock, 209 motions consumed, and every keystroke
        # still in the queue when the run ended -- so the script held none of
        # them. An interrupted run is one the user was still making, so what
        # capture already delivered belongs in it.
        backend = InterruptedBackend(
            RawEvent(kind="key_press", timestamp=1.0, keysym="a", text="a"),
            RawEvent(kind="key_press", timestamp=1.1, keysym="b", text="b"),
            RawEvent(kind="key_press", timestamp=1.2, keysym="c", text="c"),
        )
        recording = _run(backend)
        assert backend.drained
        assert [type(e).__name__ for e in recording.events] == ["TextInput"]
        assert recording.events[0].text == "abc"

    def test_a_stop_press_in_the_tail_still_ends_the_run(self):
        # The escape presses that could not be answered while the recorder was
        # behind are in that queue too. Collected the same way as live input
        # they end the recording, and they are the stop rather than keystrokes
        # in the script -- which is what a hundred of them, typed at a recorder
        # that was behind, would otherwise have become.
        backend = InterruptedBackend(
            RawEvent(kind="key_press", timestamp=1.0, keysym="a", text="a"),
            RawEvent(kind="key_press", timestamp=1.1, keysym="Escape"),
            RawEvent(kind="key_press", timestamp=1.2, keysym="Escape"),
            RawEvent(kind="key_press", timestamp=1.3, keysym="z", text="z"),
        )
        recording = _run(backend)
        assert [type(e).__name__ for e in recording.events] == ["TextInput"]
        assert recording.events[0].text == "a"

    def test_a_run_stopped_with_the_key_collects_nothing_after_it(self):
        # Once the stop key has been answered the queue holds input made
        # *after* the user asked to stop, which is not part of the recording.
        backend = StopKeyBackend(
            RawEvent(kind="key_press", timestamp=1.0, keysym="Escape"),
            RawEvent(kind="key_press", timestamp=1.1, keysym="Escape"),
        )
        _run(backend)
        assert not backend.drained

    def test_a_press_held_when_the_stream_ends_is_reported_as_a_keystroke(self):
        # The CLI's "presses were recorded as keystrokes, not as a stop" line is
        # built from this count, and a press still held when the run ended some
        # other way went into the script without it.
        backend = StopKeyBackend(
            RawEvent(kind="key_press", timestamp=1.0, keysym="Escape")
        )
        recorder = _start(backend)
        recording = recorder.run()
        assert [type(e).__name__ for e in recording.events] == ["KeyStroke"]
        assert recorder.unstopped_presses == 1

    def test_a_second_interrupt_gives_up_the_tail_but_keeps_the_recording(self):
        # Working through a tail costs what consuming anything costs, which on a
        # recording that fell behind is why the tail is long -- so the wait is
        # one a user cuts short by pressing Ctrl-C again. That used to raise out
        # of `run` past everything it had collected: the whole recording lost
        # to an interrupt made while it was being saved.
        backend = InterruptedTwiceBackend(
            RawEvent(kind="key_press", timestamp=1.0, keysym="a", text="a"),
            RawEvent(kind="key_press", timestamp=1.1, keysym="b", text="b"),
            RawEvent(kind="key_press", timestamp=1.2, keysym="c", text="c"),
        )
        recording = _run(backend)
        assert [type(e).__name__ for e in recording.events] == ["TextInput"]
        assert recording.events[0].text == "ab"
        note = " ".join(recording.environment.notes)
        assert "interrupted a second time" in note
        assert "end of this recording is missing" in note

    def test_a_backend_with_no_drain_still_gives_up_its_recording(self):
        # The protocol asks for one, but a backend that lacks it -- which the
        # Windows one did when this was written -- must not turn an ordinary
        # Ctrl-C into an AttributeError raised after the recording was made.
        backend = NoDrainBackend(
            RawEvent(kind="key_press", timestamp=1.0, keysym="a", text="a")
        )
        recording = _run(backend)
        assert [type(e).__name__ for e in recording.events] == ["TextInput"]
        assert recording.events[0].text == "a"


class TestFallingBehind:
    """`on_lag`, and the note the recording carries whether or not one is set."""

    def test_says_nothing_while_the_recorder_is_in_step(self):
        calls: list[float] = []
        recorder = Recorder(settings=Settings())
        recorder.on_lag = calls.append
        recorder._note_lag(_key("key_press", time.monotonic()))
        assert calls == []
        assert recorder._worst_lag == 0.0

    def test_reports_how_far_behind_it_is(self):
        calls: list[float] = []
        recorder = Recorder(settings=Settings())
        recorder.on_lag = calls.append
        recorder._note_lag(_key("key_press", time.monotonic() - 30.0))
        assert len(calls) == 1
        assert 29.0 < calls[0] < 31.0
        assert recorder._worst_lag >= 30.0

    def test_does_not_report_once_per_event(self):
        # A recorder minutes behind would otherwise print for every event it
        # finally reaches, which is the wall of text it most needs not to be.
        calls: list[float] = []
        recorder = Recorder(settings=Settings())
        recorder.on_lag = calls.append
        for _ in range(5):
            recorder._note_lag(_key("key_press", time.monotonic() - 30.0))
        assert len(calls) == 1

    def test_none_is_the_default_and_nothing_calls_it(self):
        recorder = Recorder(settings=Settings())
        assert recorder.on_lag is None
        # Must not raise with no listener attached.
        recorder._note_lag(_key("key_press", time.monotonic() - 30.0))
        assert recorder._worst_lag >= 30.0

    def test_the_recording_says_so_even_with_no_listener(self):
        # Whoever reads the generated script later is the one who needs to
        # know its end may be missing, and they were not at the terminal.
        backend = InterruptedBackend(
            RawEvent(
                kind="key_press",
                timestamp=time.monotonic() - 30.0,
                keysym="a",
                text="a",
            )
        )
        recording = _run(backend)
        assert [n for n in recording.environment.notes if "behind live input" in n]

    def test_a_recording_in_step_carries_no_such_note(self):
        backend = InterruptedBackend(
            RawEvent(kind="key_press", timestamp=time.monotonic(), keysym="a", text="a")
        )
        recording = _run(backend)
        assert not [n for n in recording.environment.notes if "behind live input" in n]

    def test_a_run_that_ended_at_the_stop_key_says_what_is_actually_missing(self):
        # The distinction the note exists to draw. A run ended by the stop key
        # has everything before that press in it -- the backend ends the stream
        # there -- so what is missing is what was done *while waiting* for the
        # recorder to catch up to the press, which is exactly what a stop that
        # appears not to work tempts someone into doing.
        behind = time.monotonic() - 30.0
        backend = StoppedBackend(
            behind,
            RawEvent(kind="key_press", timestamp=behind, keysym="a", text="a"),
        )
        recording = _run(backend)
        note = " ".join(recording.environment.notes)
        assert "ends at the press itself" in note
        assert "may be missing" not in note

    def test_a_run_ended_some_other_way_while_behind_still_warns(self):
        # No press to bound it: whatever was still queued when the run ended is
        # only as complete as the drain could collect, and that is worth saying.
        behind = time.monotonic() - 30.0
        backend = InterruptedBackend(
            RawEvent(kind="key_press", timestamp=behind, keysym="a", text="a")
        )
        recording = _run(backend)
        note = " ".join(recording.environment.notes)
        assert "may be missing" in note
        assert "ends at the press itself" not in note


def test_capture_is_given_the_stop_key_the_settings_ask_for():
    # Two recognisers, one implementation: capture ends the stream at the chord
    # the consumer ends the recording on, and it has to be the same chord, from
    # the same settings -- otherwise a recording stops in one place and claims
    # to have stopped in another.
    from pyguitest_recorder.recorder import choose_backend

    seen: dict[str, Any] = {}
    with (
        mock.patch.object(x11_module, "unavailable_reason", return_value=None),
        mock.patch.object(
            x11_module, "X11CaptureBackend", side_effect=lambda **kw: seen.update(kw)
        ),
    ):
        # The backend is named because "auto" is a platform decision: on native
        # Windows it is always win32, never xrecord, so this test built nothing
        # for it to look at there and failed with a KeyError on the one CI job
        # that runs on that platform. Naming it asks for exactly the backend
        # under test, on every platform.
        choose_backend(
            Settings(
                backend="xrecord",
                stop_key="Pause",
                stop_key_presses=1,
                stop_key_interval=0.5,
            )
        )
    assert isinstance(seen["stop_key"], StopKey)
    recogniser = seen["stop_key"]
    assert (recogniser.chord, recogniser.presses, recogniser.interval) == (
        "Pause",
        1,
        0.5,
    )


class TestWindowsEnvironmentSnapshot:
    """X11 facts must not describe a Windows recording.

    An X server (Xming, VcXsrv) or WSLg sets `DISPLAY` -- WSLg sets
    `WAYLAND_DISPLAY` beside it -- on a machine whose capture backend is
    `win32` and whose recording contains no X client at all. Left alone that
    put a foreign display into the session file and an "recorded through
    XWayland" note into a recording made entirely of native Windows input.
    """

    def _describe(
        self, backend, variables, platform="linux", detected=None, probed=None
    ):
        """The environment a recording through `backend` would carry.

        The platform is the *machine's*, and it is deliberately no longer what
        decides any of this: the backend a recording is made with is, so that
        `xrecord` on a Windows host keeps the display it recorded through.

        `pyguitest.detect` is stood in for, and that is the point rather than a
        convenience. What it answers is a fact about the host the suite is
        running on and the pyguitest installed there: patching `sys.platform`
        to `win32` makes a pyguitest with Windows support say `WIN32`
        whatever `DISPLAY` holds, while a release without it goes on reading
        the variables and says `XWAYLAND`. The same test therefore passed on
        Linux and failed on Windows for a reason that had nothing to do with
        what `describe_environment` does with the answer -- which is all this
        class is about. `detected` is the answer to give; left out, it is what
        a Linux classifier says for the variables in play.

        `probed` stands in for the XWayland probe, which asks a real X server
        whether it advertises the `XWAYLAND` extension. Left out it answers
        None -- "could not be asked" -- which is what a host with no python-xlib
        gives and which sends `describe_environment` back to the environment
        heuristic these tests were written against. Stubbed rather than allowed
        to run, because otherwise every assertion here would depend on whether
        the machine running the suite happens to be on a Wayland desktop.
        """
        from types import SimpleNamespace

        import pyguitest

        from pyguitest_recorder import recorder as recorder_module

        def fake_detect(env=None):
            source = recorder_module.os.environ if env is None else env
            if detected is not None:
                session_type = detected
            elif source.get("DISPLAY") and source.get("WAYLAND_DISPLAY"):
                session_type = "SessionType.XWAYLAND"
            elif source.get("DISPLAY"):
                session_type = "SessionType.X11"
            else:
                session_type = ""
            return SimpleNamespace(session_type=session_type, compositor="", desktop="")

        with (
            mock.patch.object(recorder_module.sys, "platform", platform),
            mock.patch.dict(recorder_module.os.environ, variables, clear=False),
            mock.patch.object(pyguitest, "detect", fake_detect),
            mock.patch.object(
                recorder_module, "_is_xwayland_display", lambda display: probed
            ),
        ):
            return recorder_module.describe_environment(None, backend)

    def test_the_server_is_believed_over_the_variables(self):
        """A private Xvfb on a Wayland desktop is not an XWayland recording.

        Both variables are set either way, so the environment cannot tell the
        two apart -- and `scoped_environment` has removed `WAYLAND_DISPLAY`
        from what detection sees by then anyway, which is why every recording
        made on a real Wayland desktop used to come back `x11` with no
        XWayland note at all while `--doctor` said `xwayland` about the same
        session. The server itself answers: XWayland advertises an `XWAYLAND`
        extension and Xvfb does not.
        """
        variables = {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}
        xvfb = self._describe("xrecord", variables, probed=False)
        assert xvfb.xwayland is False
        assert not any("XWayland" in note for note in xvfb.notes)

    def test_a_wayland_evdev_recording_is_native_not_xwayland(self):
        # evdev reads below the compositor, so every client -- native and
        # XWayland alike -- is in the recording and no X display is the source
        # of its coordinates. DISPLAY pointing at the session's XWayland must
        # neither go into the header nor let the probe brand the whole
        # recording "xwayland", even though that probe answers True for the
        # display itself.
        variables = {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-1"}
        env = self._describe(
            "wayland-evdev", variables, probed=True, detected="SessionType.WAYLAND"
        )
        assert env.display == ""
        assert env.xwayland is False
        assert "xwayland" not in env.session_type.lower()

    def test_an_evdev_recording_says_what_replay_will_need(self):
        # The asymmetry that only shows up at replay: capture read the kernel's
        # devices, and a generated script sends input back through pyguitest's
        # own backend, whose uinput pointer events some Wayland sessions drop
        # before the compositor. Said in the session file as well as the
        # script, since whoever regenerates it later reads this instead.
        env = self._describe(
            "wayland-evdev",
            {"WAYLAND_DISPLAY": "wayland-1"},
            detected="SessionType.WAYLAND",
        )
        (note,) = [n for n in env.notes if "eiinput" in n]
        assert "replay" in note

    def test_an_xrecord_recording_is_told_nothing_about_replay_transports(self):
        env = self._describe("xrecord", {"DISPLAY": ":0"}, detected="SessionType.X11")
        assert not [n for n in env.notes if "eiinput" in n]

    def test_a_probed_xwayland_server_is_said_so_even_when_detection_says_x11(self):
        # The live case: `scoped_environment` strips WAYLAND_DISPLAY before
        # detection sees it, so the classifier can only answer X11 -- and the
        # recording still has to say that native Wayland clients were invisible
        # to it.
        env = self._describe(
            "xrecord",
            {"DISPLAY": ":0"},
            detected="SessionType.X11",
            probed=True,
        )
        assert env.xwayland is True
        assert env.session_type == "xwayland"
        (note,) = [n for n in env.notes if "XWayland" in n]
        # Naming the gap without naming the way out leaves the reader to
        # search for it: the note carries the override verbatim.
        assert "--backend wayland" in note

    def test_a_stray_display_is_not_recorded_on_windows(self):
        env = self._describe("win32", {"DISPLAY": ":0"})
        assert env.display == ""

    def test_an_x_server_plus_wslg_does_not_claim_xwayland_on_windows(self):
        env = self._describe("win32", {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"})
        assert env.xwayland is False
        assert not any("XWayland" in note for note in env.notes)

    def test_an_xrecord_recording_on_windows_keeps_its_display(self):
        # The other side of the same question: that is the recording the X
        # server is *for*, so clearing the display out of its header would
        # delete the one fact explaining where its coordinates came from.
        env = self._describe(
            "xrecord",
            {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"},
            platform="win32",
        )
        assert env.display == ":0"
        # The machine being Windows does not switch the XWayland question off
        # for this backend; what the desktop *is* answers it, and here the
        # detector says XWayland.
        assert env.xwayland is True

    def test_a_windows_desktop_is_not_xwayland_even_when_recorded_through_xrecord(
        self,
    ):
        # The case the test above cannot be: a native Windows host, where the
        # detector answers WIN32 whatever the variables say. An X server there
        # (VcXsrv, Xming) is not XWayland, so the display is kept -- it still
        # explains where the coordinates came from -- and the note that would
        # tell someone Wayland clients were missing from the recording is not
        # written, because no Wayland client was ever in reach.
        env = self._describe(
            "xrecord",
            {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"},
            platform="win32",
            detected="SessionType.WIN32",
        )
        assert env.display == ":0"
        assert env.xwayland is False
        assert not any("XWayland" in note for note in env.notes)

    def test_the_same_pair_still_means_xwayland_off_windows(self):
        env = self._describe(
            "xrecord", {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}
        )
        assert env.display == ":0"
        assert env.xwayland is True


class TestScopedEnvironmentDropsForeignDesktopNames:
    """A private Xvfb does not belong to the ambient login session's desktop.

    Found live: recording through `--display :99` from a MATE session put
    `XDG_CURRENT_DESKTOP=MATE` into the scoped environment unchanged, and
    `describe_environment` reported "Recorded on: x11 (other, MATE)" for a
    bare Xvfb with no window manager and nothing resembling MATE running on
    it. `DISPLAY` and `WAYLAND_DISPLAY` are display-scoped and this function
    already corrects for both; the desktop-name variables are scoped to the
    login session instead, so the only correct move for a foreign display is
    to drop them rather than guess at a replacement.
    """

    def test_a_foreign_display_loses_the_ambient_desktop_name(self):
        from pyguitest_recorder import recorder as recorder_module

        variables = {
            "DISPLAY": ":0",
            "XDG_CURRENT_DESKTOP": "MATE",
            "XDG_SESSION_DESKTOP": "mate",
            "DESKTOP_SESSION": "mate",
        }
        with mock.patch.dict(recorder_module.os.environ, variables, clear=False):
            scoped = recorder_module.scoped_environment(":99")
        assert scoped["DISPLAY"] == ":99"
        assert "XDG_CURRENT_DESKTOP" not in scoped
        assert "XDG_SESSION_DESKTOP" not in scoped
        assert "DESKTOP_SESSION" not in scoped

    def test_the_ambient_display_keeps_its_own_desktop_name(self):
        # The ordinary case: recording the desktop you are sitting in front
        # of, where no `--display` was given and the variables are exactly
        # what they claim to be.
        from pyguitest_recorder import recorder as recorder_module

        variables = {"DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "MATE"}
        with mock.patch.dict(recorder_module.os.environ, variables, clear=False):
            scoped = recorder_module.scoped_environment(":0")
        assert scoped["XDG_CURRENT_DESKTOP"] == "MATE"

    def test_no_display_argument_keeps_the_ambient_desktop_name(self):
        # `display=""` is what a caller with nothing to override passes; it is
        # never "a different display" and must not be read as one.
        from pyguitest_recorder import recorder as recorder_module

        variables = {"DISPLAY": ":0", "XDG_CURRENT_DESKTOP": "MATE"}
        with mock.patch.dict(recorder_module.os.environ, variables, clear=False):
            scoped = recorder_module.scoped_environment("")
        assert scoped["XDG_CURRENT_DESKTOP"] == "MATE"

    def test_an_implicit_and_explicit_screen_number_are_the_same_display(self):
        # VITAL -- keep this test. `:0` and `:0.0` name the same X server --
        # an omitted screen number means screen 0 -- so a user recording
        # their own ambient desktop with `--display :0` while `$DISPLAY`
        # reads `:0.0` must not have the real desktop name stripped from a
        # recording that never left the machine it was made on.
        from pyguitest_recorder import recorder as recorder_module

        variables = {"DISPLAY": ":0.0", "XDG_CURRENT_DESKTOP": "MATE"}
        with mock.patch.dict(recorder_module.os.environ, variables, clear=False):
            scoped = recorder_module.scoped_environment(":0")
        assert scoped["XDG_CURRENT_DESKTOP"] == "MATE"

    def test_a_genuinely_different_screen_still_loses_the_desktop_name(self):
        # The equivalence above must not swallow a real difference: screen 1
        # of the same server is a different display from screen 0.
        from pyguitest_recorder import recorder as recorder_module

        variables = {"DISPLAY": ":0.0", "XDG_CURRENT_DESKTOP": "MATE"}
        with mock.patch.dict(recorder_module.os.environ, variables, clear=False):
            scoped = recorder_module.scoped_environment(":0.1")
        assert "XDG_CURRENT_DESKTOP" not in scoped


class TestPlatformSemanticsFollowTheBackend:
    """The context a recording opens is the recording's platform's, not the host's.

    Windows runs X servers (Xming, VcXsrv, WSLg), and `backend = "xrecord"`
    there records X clients -- so the context has to be asked for in X11's
    terms even though the process is a native Windows one. Asking for
    `win32` + `uia` would describe a desktop none of whose windows are in the
    recording, and `$DISPLAY` would be named at nobody.
    """

    def _answer(self, backend, platform, question, *args):
        """What `question` answers for a recorder with these settings.

        The platform is patched around the *call*, not only the construction: a
        recorder that has not started has no backend to ask, so it falls back to
        the settings and then to the host -- which is the one path where
        `sys.platform` still decides anything (see `Recorder._on_windows`).
        """
        from pyguitest_recorder import recorder as recorder_module

        with mock.patch.object(recorder_module.sys, "platform", platform):
            made = recorder_module.Recorder(settings=Settings(backend=backend))
            return question(made, *args)

    def test_auto_asks_the_host(self):
        pair = Recorder._context_backends
        assert self._answer("auto", "linux", pair) == ("x11", "atspi")
        assert self._answer("auto", "win32", pair) == ("win32", "uia")

    def test_xrecord_on_windows_asks_for_x11s_pair(self):
        pair = Recorder._context_backends
        assert self._answer("xrecord", "win32", pair) == ("x11", "atspi")

    def test_the_session_locator_follows_the_backend_too(self):
        # "for this desktop" is a sentence about a Windows session: an xrecord
        # recording on Windows was made on a display and says so.
        locator = Recorder._session_locator
        assert self._answer("xrecord", "win32", locator, ":0") == "on :0"
        assert self._answer("win32", "win32", locator, ":0") == "for this desktop"

    def test_the_resolver_is_built_for_the_recording(self):
        # No started backend to ask, so the settings answer -- and xrecord is
        # X11's whatever machine it runs on, which is what stops a Windows
        # host's pid corroboration being applied to an X11 recording.
        made = Recorder(settings=Settings(backend="xrecord"))._open_resolver_for(None)
        assert made.windows is False


class TestInjectedInputIsReported:
    """Input another process synthesised is marked, not silently included.

    `RawEvent.injected` comes from `LLKHF_INJECTED`, which XRecord has no
    equivalent of. The backend reads it and, until now, it went no further
    than the raw log -- which is off by default -- so a keystroke nobody
    pressed reached the script looking exactly like one that was. A real
    case: a keep-awake script sending `{F15}` once a minute.
    """

    def _note_for(self, keysyms, withheld=0):
        from pyguitest_recorder.recorder import _injected_note

        return _injected_note(keysyms, withheld)

    def test_the_note_names_the_key_and_the_count(self):
        note = self._note_for(["F15", "F15", "F15"])
        assert "3 keystroke" in note
        assert "F15" in note
        assert "injected" in note

    def test_repeated_keys_are_named_once(self):
        assert self._note_for(["F15", "F15"]).count("F15") == 1

    def test_many_distinct_keys_are_truncated(self):
        note = self._note_for(["F13", "F14", "F15", "F16", "F17", "F18", "F19"])
        assert "..." in note

    def test_text_producing_keysyms_are_neither_named_nor_counted(self):
        """The auto-typed password, which is what this rule exists for.

        Naming the keysyms printed the secret a character at a time, and that
        was fixed first -- but *counting* them published its length, which for
        a password is a leak of its own: it narrows a guess, it is exactly the
        fact a redacted field is supposed to withhold, and the note travels
        with the script. So a withheld press is reported as having happened
        and in no other way. The reader still learns that a macro tool was
        typing, which is the whole of what the note is for.
        """
        secret = ["Q", "Z", "%", "~", "@", "Q", "1", "!"]
        note = self._note_for(secret)
        for character in set(secret):
            assert character not in note
        # Not the exact figure, and not by any spelling of it.
        assert str(len(secret)) not in note
        assert "8" not in note
        assert "names and number withheld" in note
        assert "injected" in note

    def test_no_number_at_all_appears_where_every_press_was_withheld(self):
        # Belt and braces on the rule above, across lengths: whatever the
        # length of the injected run, the note must carry no digit that could
        # be read as one. A note with no number in it cannot leak a length.
        for length in (1, 2, 5, 9, 10, 17, 128):
            note = self._note_for(["a"] * length)
            assert not any(character.isdigit() for character in note), (
                f"a run of {length} injected characters put a digit in the note"
            )

    def test_unicode_auto_type_keysyms_are_text_despite_their_length(self):
        # `KEYEVENTF_UNICODE` arrives as VK_PACKET, whose keysym is the
        # character itself spelled `U+XXXX` -- multi-character, but each one
        # IS a character of the injected text, so neither the names nor how
        # many there were may be said.
        note = self._note_for(["U+0068", "U+0075", "U+006E"])
        assert "U+" not in note
        assert "3" not in note
        assert "names and number withheld" in note

    def test_a_key_that_cannot_be_text_is_named_beside_withheld_ones(self):
        # The keep-awake reading survives the redaction: F15 cannot be a
        # character of anything, so it is still said by name.
        note = self._note_for(["F15", "Q"])
        assert "F15" in note
        assert "Q" not in note

    def test_the_note_does_not_claim_the_keystrokes_are_in_the_script(self):
        # A sensitive field's injected text is withheld from the script by
        # redaction, so a note asserting "they are in the script" would be
        # false exactly when it matters most.
        note = self._note_for(["Q"])
        assert "they are in the script" not in note

    def test_withheld_keys_are_reported_without_a_number_beside_named_ones(self):
        """The mixed case: an exact count for what can be named, none for the rest.

        A keep-awake tool and a password manager can both be running, and the
        two halves of the note are owed different things. `F15` can be named
        and counted -- the number is the useful part of "something pressed this
        twice a minute" -- while the withheld half gets no figure, because the
        figure is the password's length. The headline count is therefore the
        count of *named* presses, not the total.
        """
        note = self._note_for(["F15", "F15"], withheld=9)
        assert "2 named keystroke" in note
        assert "F15" in note
        # Neither the withheld count nor a total that would reveal it.
        assert "9" not in note
        assert "11" not in note
        assert "further keystrokes" in note

    def test_a_press_that_produced_text_is_never_collected_by_name(self):
        # The hole a key-name shape test cannot close: X11 names punctuation
        # with multi-character keysyms -- `comma`, `period`, `minus`, `space`
        # -- which look like key names and ARE characters of the text. The
        # backend already says which presses produced text, so that is what
        # decides, and the shape test is only the backstop for a backend that
        # does not fill it in.
        from pyguitest_recorder.backends.base import RawEvent
        from pyguitest_recorder.config import Settings
        from pyguitest_recorder.recorder import Recorder

        made = Recorder(Settings())
        for raw in (
            RawEvent(
                kind="key_press",
                timestamp=1.0,
                keysym="comma",
                text=",",
                injected=True,
            ),
            RawEvent(kind="key_press", timestamp=2.0, keysym="F15", injected=True),
        ):
            made._note_injected(raw)
        assert made._injected_keys == ["F15"]
        assert made._injected_text_keys == 1

    def test_only_injected_key_presses_are_counted(self):
        # An injected pointer move is what a screen-sharing or remote-control
        # tool does constantly; a note firing on every recording made over RDP
        # would be noise rather than a finding.
        from pyguitest_recorder.backends.base import RawEvent
        from pyguitest_recorder.config import Settings
        from pyguitest_recorder.recorder import Recorder

        made = Recorder(Settings())
        for raw in (
            RawEvent(kind="key_press", timestamp=1.0, keysym="F15", injected=True),
            RawEvent(kind="key_press", timestamp=2.0, keysym="a", injected=False),
            RawEvent(kind="motion", timestamp=3.0, x=1, y=1, injected=True),
        ):
            made._note_injected(raw)
        assert made._injected_keys == ["F15"]

    def _recorder_absorbing(self, sequence):
        """A recorder that has been fed `sequence` through `_absorb`, as live."""
        from pyguitest_recorder.recorder import Recorder

        made = Recorder(Settings())
        made._normalizer = Normalizer(resolver=NullResolver(), started=0.0)
        for raw in sequence:
            if made._absorb(raw):
                break
        return made

    def test_the_stop_chord_is_not_counted_as_being_in_the_recording(self):
        # Found by review, and visible in the first live Windows recording's
        # own note, which listed `Escape`: the note counted a key when it
        # *arrived*, so the two presses of a completed stop chord -- absorbed,
        # never recorded -- were reported as keystrokes "in this script".
        made = self._recorder_absorbing(
            [
                _key_injected("key_press", 1.0, "F13"),
                _key_injected("key_release", 1.05, "F13"),
                _key_injected("key_press", 2.0, "Escape"),
                _key_injected("key_release", 2.05, "Escape"),
                _key_injected("key_press", 2.3, "Escape"),
            ]
        )
        assert [type(event).__name__ for event in made.recording.events] == [
            "KeyStroke"
        ]
        assert made._injected_keys == ["F13"]

    def test_a_lone_escape_handed_on_to_the_recording_is_counted(self):
        # The other direction: a single Escape is the application's own, is
        # held while the recorder waits for a second, and reaches the recording
        # when the chord is broken -- so once recorded it counts.
        made = self._recorder_absorbing(
            [
                _key_injected("key_press", 1.0, "Escape"),
                _key_injected("key_release", 1.05, "Escape"),
                _key_injected("key_press", 9.0, "a"),
            ]
        )
        assert made._injected_keys == ["Escape", "a"]


class TestASmallerContextThanAskedForSaysWhy:
    """A session that opens with less than was asked for must give its reason.

    `_connect` tries the composed backends first and each alone after, so a
    recording is still made when one half will not open. That fallback threw
    the reason away: the recording then said only that element resolution was
    off, which is indistinguishable from a desktop that never had any -- and on
    Windows the UI Automation half has been seen to drop out for one run and be
    back for the next (`--doctor` answering "element context: no" and then
    "yes" minutes apart, with nothing else changed), which is exactly the case
    where the reason is the only clue.
    """

    class _Capability:
        name = "WINDOW_LIST"

    class _Session:
        capabilities = None  # set per instance below

        def close(self):
            """Do nothing: there is no connection behind the fake to release."""

    def _session(self):
        """A session that lists windows, which is all `_open_session` asks of it."""
        session = self._Session()
        session.capabilities = [self._Capability()]
        return session

    def test_the_failure_of_the_fuller_attempt_reaches_the_notes(self, monkeypatch):
        """The composed list's error is what the note gives for the smaller session."""
        import pyguitest

        attempts = []

        def fake_connect(backend=None, environment=None, **_kwargs):
            """Refuse the composed list and open either half alone."""
            attempts.append(list(backend))
            if len(backend) > 1:
                raise RuntimeError("UI Automation is not answering")
            return self._session()

        monkeypatch.setattr(pyguitest, "connect", fake_connect)
        # Pinned off macOS: a Mac recording asks for one backend and there is
        # no composed attempt to fall back from, so the composed pair followed
        # by each half alone -- what this test is about -- is the path every
        # other platform takes.
        monkeypatch.setattr(Recorder, "_on_macos", lambda _self: False)
        made = Recorder(Settings())
        notes: list[str] = []
        session = made._open_session("", notes)
        assert session is not None
        assert len(attempts[0]) == 2 and len(attempts[1]) == 1
        (note,) = [n for n in notes if "smaller context" in n]
        assert "UI Automation is not answering" in note
        assert "RuntimeError" in note

    def test_the_composed_failure_is_kept_when_a_later_singleton_opens(
        self, monkeypatch
    ):
        """The note names the composed list, so it carries that list's own error.

        With the composed attempt and the first singleton both failing and the
        second singleton opening, the error of the first singleton used to be
        the one reported -- under a note saying the composed list failed.
        """
        import pyguitest

        errors = iter(
            [
                RuntimeError("composed would not open"),
                RuntimeError("first half would not open"),
            ]
        )

        def fake_connect(backend=None, environment=None, **_kwargs):
            """Fail the composed list and the first half, then open the second."""
            try:
                raise next(errors)
            except StopIteration:
                return self._session()

        monkeypatch.setattr(pyguitest, "connect", fake_connect)
        monkeypatch.setattr(Recorder, "_on_macos", lambda _self: False)
        notes: list[str] = []
        assert Recorder(Settings())._open_session("", notes) is not None
        (note,) = [n for n in notes if "smaller context" in n]
        assert "composed would not open" in note
        assert "first half would not open" not in note

    def test_a_first_attempt_that_works_says_nothing(self, monkeypatch):
        """A session that opens as asked for carries no note about its size."""
        import pyguitest

        monkeypatch.setattr(pyguitest, "connect", lambda **_kwargs: self._session())
        notes: list[str] = []
        assert Recorder(Settings())._open_session("", notes) is not None
        assert not any("smaller context" in n for n in notes)

    def test_no_session_at_all_keeps_its_own_message(self, monkeypatch):
        """With nothing opening, the note says context is off, not that it shrank."""
        import pyguitest

        def fake_connect(**_kwargs):
            """Refuse every attempt."""
            raise RuntimeError("nothing answers")

        monkeypatch.setattr(pyguitest, "connect", fake_connect)
        notes: list[str] = []
        assert Recorder(Settings())._open_session("", notes) is None
        assert any("window and element context off" in n for n in notes)
        assert not any("smaller context" in n for n in notes)

    def test_element_context_off_with_default_locators_is_noted(self, monkeypatch):
        """Turning element resolution off leaves a reason when locators still wants it.

        Without this, `locators = "element"` (the default) quietly rendered
        every click and text entry as a bare coordinate, with nothing in the
        recording to say why -- indistinguishable from element resolution
        having failed on its own.
        """
        import pyguitest

        monkeypatch.setattr(pyguitest, "connect", lambda **_kwargs: self._session())
        notes: list[str] = []
        made = Recorder(Settings(element_context=False))
        assert made._open_session("", notes) is not None
        assert any("element context off" in n for n in notes)

    def test_element_context_off_with_absolute_locators_says_nothing(self, monkeypatch):
        """No note when coordinates were already asked for on purpose."""
        import pyguitest

        monkeypatch.setattr(pyguitest, "connect", lambda **_kwargs: self._session())
        notes: list[str] = []
        made = Recorder(Settings(element_context=False, locators="absolute"))
        assert made._open_session("", notes) is not None
        assert not any("element context off" in n for n in notes)


class HookLostBackend(InterruptedBackend):
    """A Windows capture whose low-level hook stopped being called mid-run.

    `hook_lost_seconds` is the attribute `win32`'s heartbeat sets (see
    `backends/win32.py`), and this class is the whole contract the recorder
    depends on: an attribute, asked with `getattr`, carrying how much input went
    unseen. Every other backend simply does not have it.
    """

    hook_lost_seconds = 4.5


class TestALostWindowsHookIsReported:
    """A recording with a hole in it must not read as complete.

    Windows removes a low-level hook whose callback misses
    `LowLevelHooksTimeout` without telling the process, so the recording looks
    fine and the script generated from it replays a sequence nobody performed.
    `win32`'s heartbeat is what sees it; this is the recorder's half -- a note
    on the recording, naming what may be missing and the mechanism behind it.
    """

    def test_the_recording_carries_the_gap(self):
        recording = _run(
            HookLostBackend(
                RawEvent(
                    kind="key_press",
                    timestamp=time.monotonic(),
                    keysym="a",
                    text="a",
                )
            )
        )
        note = " ".join(recording.environment.notes)
        assert "about 4.5s of input may be missing" in note
        assert "LowLevelHooksTimeout" in note

    def test_the_note_does_not_claim_to_know_what_happened(self):
        # A UAC prompt and a locked screen read exactly like a removed hook, so
        # the note points at the possibility and says so rather than accusing a
        # cause nothing here can see.
        from pyguitest_recorder.recorder import _hook_lost_note

        note = _hook_lost_note(3.0)
        assert "UAC prompt" in note
        assert "re-record" in note

    def test_a_backend_with_no_answer_says_nothing(self):
        # Every other backend has no reading to give, and a note built from
        # their silence would put a Windows mechanism in a Linux recording.
        recording = _run(
            InterruptedBackend(
                RawEvent(
                    kind="key_press",
                    timestamp=time.monotonic(),
                    keysym="a",
                    text="a",
                )
            )
        )
        assert not [n for n in recording.environment.notes if "input the hooks" in n]


class TestExcludeWindows:
    """`exclude_windows`: events in a matching window never enter the recording.

    The deliberate exception to "marked, never dropped" -- see the setting's
    own docstring. What is checked here is the recorder half: `_add` is the
    single gate for both the live stream and the normalizer's flush, and the
    recording's notes say how many events were withheld without naming the
    windows they were withheld from.
    """

    def _recorder(self, window, **settings: Any) -> Recorder:
        recorder = Recorder(settings=Settings(**settings))
        recorder._normalizer = Normalizer(
            resolver=FakeResolver(window=window), started=0.0
        )
        return recorder

    def _click(self) -> list[RawEvent]:
        return [
            RawEvent(kind="button_press", timestamp=1.0, x=50, y=50, button=1),
            RawEvent(kind="button_release", timestamp=1.1, x=50, y=50, button=1),
        ]

    def _finish(self, recorder: Recorder) -> None:
        """What `run` does at the end: flush the normalizer through the gate."""
        for event in recorder._normalizer.flush():
            recorder._add(event)

    def _vault(self):
        from pyguitest_recorder.model import WindowRef

        return WindowRef(title="Secrets - KeePassXC", app_id="org.keepassxc.KeePassXC")

    def test_a_click_in_an_excluded_window_is_withheld(self):
        recorder = self._recorder(self._vault(), exclude_windows=("*KeePassXC*",))
        recorder._consume(self._click())
        self._finish(recorder)
        assert recorder.recording.events == []
        assert recorder._excluded_events > 0

    def test_the_same_click_records_when_no_pattern_matches(self):
        recorder = self._recorder(self._vault(), exclude_windows=("*Bitwarden*",))
        recorder._consume(self._click())
        self._finish(recorder)
        assert recorder.recording.events != []
        assert recorder._excluded_events == 0

    def test_typing_into_an_excluded_window_is_withheld(self):
        recorder = self._recorder(self._vault(), exclude_windows=("*KeePassXC*",))
        recorder._consume(
            [
                RawEvent(
                    kind="key_press", timestamp=1.0, keysym="a", text="a", x=5, y=5
                ),
                RawEvent(kind="key_release", timestamp=1.05, keysym="a", x=5, y=5),
            ]
        )
        self._finish(recorder)
        texts = [e for e in recorder.recording.events if getattr(e, "text", None)]
        assert texts == []

    def test_run_notes_what_was_withheld_by_count_and_pattern(self):
        recorder = self._recorder(self._vault(), exclude_windows=("*sxc*",))
        recorder._backend = _SilentBackend(*self._click())
        recording = recorder.run()
        assert recording.events == []
        notes = [n for n in recording.environment.notes if "withheld" in n]
        assert len(notes) == 1
        # The count and the user's own pattern, never the matched window's
        # title -- that would put the excluded name back into the file.
        assert "'*sxc*'" in notes[0]
        assert "KeePassXC" not in notes[0]

    def test_run_writes_no_note_when_nothing_was_withheld(self):
        recorder = self._recorder(self._vault(), exclude_windows=("*Bitwarden*",))
        recorder._backend = _SilentBackend(*self._click())
        recording = recorder.run()
        assert recording.events != []
        assert not any("withheld" in n for n in recording.environment.notes)


class TestCaptureScaleIsWiredFromTheSession:
    """`_wire_capture_scale`: the Recorder is the only thing that can tell it.

    The evdev backend reads `/dev/input` below the compositor and holds no
    display connection, so it cannot learn a scale by itself -- while the
    coordinates it emits are consumed in the compositor's logical space. The
    Recorder holds both the capture backend and a pyguitest session, so it is
    where the two meet, the way pyguitest's own
    `_wire_atspi_window_geometry` hands one member a sibling's capability.
    """

    class _Backend:
        def __init__(self):
            self.scale = None
            self.size = None
            self.name = "wayland-evdev"

        def set_scale(self, scale):
            self.scale = scale

        def set_screen_size(self, width, height):
            self.size = (width, height)

    class _Screen:
        def __init__(self, scale, width=1280, height=800):
            self.scale = scale
            self.width = width
            self.height = height

    def _recorder(self, screens, backend=None):
        recorder = object.__new__(Recorder)
        recorder._backend = backend if backend is not None else self._Backend()

        class _Session:
            def screens(inner):
                if isinstance(screens, Exception):
                    raise screens
                return screens

        recorder._session = _Session()
        return recorder

    def test_a_scaled_desktop_is_wired_and_said_out_loud(self):
        recorder = self._recorder([self._Screen(2.0)])
        notes = []
        recorder._wire_capture_scale(notes)
        assert recorder._backend.scale == 2.0
        assert any("scaled 2x" in note for note in notes)

    def test_an_unscaled_desktop_is_wired_with_nothing_and_says_nothing(self):
        # Every box in the fleet. A factor of 1 is not news.
        recorder = self._recorder([self._Screen(1.0)])
        notes = []
        recorder._wire_capture_scale(notes)
        assert recorder._backend.scale is None
        assert notes == []

    def test_the_screen_size_is_wired_whatever_the_scale(self):
        # Hyprland at 1920x1080 on a connector preferring 1024x768: left to
        # the connector, every click landed at about half its real position.
        recorder = self._recorder([self._Screen(1.0, 1920, 1080)])
        recorder._wire_capture_scale([])
        assert recorder._backend.size == (1920, 1080)

    def test_the_screen_size_is_wired_in_physical_pixels(self):
        # `Screen` is logical on a scaled session; the devices are not.
        recorder = self._recorder([self._Screen(1.5, 1280, 720)])
        recorder._wire_capture_scale([])
        assert recorder._backend.size == (1920, 1080)

    def test_one_of_several_screens_is_not_passed_off_as_the_desktop(self):
        recorder = self._recorder([self._Screen(1.0), self._Screen(1.0)])
        notes = []
        recorder._wire_capture_scale(notes)
        assert recorder._backend.size is None
        assert any("has 2 monitors" in note for note in notes)

    def test_a_session_that_cannot_report_screens_says_so(self):
        # KDE was exactly this until pyguitest 0.30.0's `kscreen` member: the
        # refusal was caught and the session assumed unscaled, which is how a
        # 200% desktop recorded coordinates double the resolver's space.
        recorder = self._recorder(RuntimeError("SCREEN_INFO is unsupported"))
        notes = []
        recorder._wire_capture_scale(notes)
        assert recorder._backend.scale is None
        assert any("no screen information" in note for note in notes)

    def test_mixed_scales_are_refused_rather_than_averaged(self):
        # Per-output scales need per-output arithmetic, which needs output
        # positions -- and `Screen` deliberately does not carry them.
        recorder = self._recorder([self._Screen(1.0), self._Screen(2.0)])
        notes = []
        recorder._wire_capture_scale(notes)
        assert recorder._backend.scale is None
        assert any("mixes scale factors" in note for note in notes)

    def test_no_session_at_all_is_said_rather_than_skipped(self):
        # Both context settings off, so nothing was opened that could answer
        # -- but the coordinates still go into the script, and under
        # `locators = "absolute"` they are the only thing a replay has.
        recorder = self._recorder([])
        recorder._session = None
        notes = []
        recorder._wire_capture_scale(notes)
        assert recorder._backend.scale is None
        assert any("no desktop session was opened" in note for note in notes)

    def test_a_backend_with_no_scale_to_set_is_left_alone(self):
        # x11/win32/macos capture: nothing to wire, and no note to make.
        class _Other:
            name = "xrecord"

        recorder = self._recorder([self._Screen(2.0)], backend=_Other())
        notes = []
        recorder._wire_capture_scale(notes)
        assert notes == []
