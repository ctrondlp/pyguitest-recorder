"""The stop chord, as one implementation shared by capture and consumption.

The state machine is exercised through `Recorder._stop_sequence` in
test_recorder; what is here is what a *second* caller needs from it, now that
the capture backend recognises the same chord over the same stream -- it has to
be able to end the stream where the chord completed, rather than only where the
consumer finally reaches it.
"""

from __future__ import annotations

from pyguitest_recorder.backends.base import RawEvent
from pyguitest_recorder.config import Settings
from pyguitest_recorder.stopkey import Outcome, StopKey


def key(ts: float, keysym: str = "Escape", kind: str = "key_press") -> RawEvent:
    return RawEvent(kind=kind, timestamp=ts, keysym=keysym)


def motion(ts: float) -> RawEvent:
    return RawEvent(kind="motion", timestamp=ts, x=1, y=2)


def test_two_presses_in_a_row_complete_and_are_swallowed():
    stop = StopKey()
    # The first press registers -- that is the moment somebody pressing once is
    # waiting to hear about -- and the second completes the run, which does not.
    assert stop.feed(key(1.0)) == Outcome([], registered=True)
    assert stop.feed(key(1.1)) == Outcome([], stop=True)


def test_one_press_is_handed_back_when_the_stream_moves_on():
    # A single Escape belongs to the application being recorded, so it is held
    # only until something else shows the run is over -- and then it is
    # recorded, in order, ahead of whatever ended it.
    stop = StopKey()
    stop.feed(key(1.0))
    outcome = stop.feed(key(1.2, keysym="a"))
    assert not outcome.stop
    assert [e.keysym for e in outcome.record] == ["Escape", "a"]
    assert stop.passed == 1
    assert stop.pending_presses == 0


def test_the_release_between_two_presses_does_not_break_the_run():
    stop = StopKey()
    stop.feed(key(1.0))
    stop.feed(key(1.05, kind="key_release"))
    assert stop.pending_presses == 1
    assert stop.feed(key(1.1)).stop


def test_a_press_too_slow_to_belong_starts_a_run_of_its_own():
    stop = StopKey(interval=1.0)
    stop.feed(key(0.0))
    outcome = stop.feed(key(5.0))
    assert not outcome.stop
    assert [e.timestamp for e in outcome.record] == [0.0]
    assert stop.passed == 1
    assert stop.pending_presses == 1
    assert stop.feed(key(5.1)).stop


def test_modifier_traffic_does_not_keep_a_slow_run_alive():
    """The interval is between the taps, not between the held events.

    A chord's modifiers pass through `_belongs` on purpose, so releasing and
    re-pressing them between taps does not break the run -- but the interval
    was measured against whatever was held *last*, which is one of those. So
    a modifier arriving in the gap reset the clock, and two taps further
    apart than `interval` still completed the run: a ctrl held down while
    somebody worked for ten seconds, then pressed F12 again, read as a
    deliberate double-tap and stopped the recording.
    """
    stop = StopKey(chord="ctrl+F12", interval=1.0)
    assert stop.feed(key(0.0, keysym="Control_L")).registered is False
    assert stop.feed(key(0.1, keysym="F12")).registered is True
    # ctrl held down through nine seconds of work. X11 auto-repeat makes that
    # a *stream* of presses, each well inside the interval, and they are
    # transparent to the run by design (`_belongs`) -- so the comparison
    # never found a gap and the stream kept the run alive indefinitely.
    for index in range(18):
        stop.feed(key(0.5 + 0.5 * index, keysym="Control_L"))
    outcome = stop.feed(key(9.4, keysym="F12"))
    assert not outcome.stop, "two taps 9.3s apart completed a 1.0s chord"
    assert stop.pending_presses == 1


def test_two_taps_inside_the_interval_still_complete_through_a_modifier():
    # The other half: the modifier traffic must not break a run that really
    # is two quick taps.
    stop = StopKey(chord="ctrl+F12", interval=1.0)
    stop.feed(key(0.0, keysym="Control_L"))
    stop.feed(key(0.1, keysym="F12"))
    stop.feed(key(0.2, keysym="Control_L", kind="key_release"))
    stop.feed(key(0.3, keysym="Control_L"))
    assert stop.feed(key(0.4, keysym="F12")).stop


def test_a_completed_run_leaves_nothing_held():
    stop = StopKey()
    stop.feed(key(1.0))
    stop.feed(key(1.1))
    assert stop.pending_presses == 0
    assert stop.release() == []


def test_release_hands_back_a_run_that_never_completed_in_order():
    stop = StopKey()
    press = key(1.0)
    release = key(1.05, kind="key_release")
    stop.feed(press)
    stop.feed(release)
    assert stop.release() == [press, release]
    assert stop.release() == []


def test_a_press_held_when_the_stream_ends_is_counted_as_handed_back():
    # Whatever `release` gives back goes into the recording, so it is a
    # keystroke and not a stop -- and that count is what the CLI's "presses were
    # recorded as keystrokes" line is built from. Releasing without counting
    # left this one press unreported.
    stop = StopKey()
    stop.feed(key(1.0))
    assert stop.release()
    assert stop.passed == 1


def test_a_click_ends_a_run_and_is_recorded_itself():
    stop = StopKey()
    stop.feed(key(1.0))
    outcome = stop.feed(RawEvent(kind="button_press", timestamp=1.1, button=1))
    assert not outcome.stop
    assert [e.kind for e in outcome.record] == ["key_press", "button_press"]


def test_pointer_movement_between_the_presses_does_not_cancel_the_stop():
    stop = StopKey()
    stop.feed(key(1.0))
    assert stop.feed(motion(1.1)) == Outcome([])
    assert stop.pending_presses == 1
    stop.feed(key(1.2, kind="key_release"))
    stop.feed(motion(1.3))
    assert stop.feed(key(1.4)) == Outcome([], stop=True)
    assert stop.release() == []


def test_movement_held_with_a_run_that_breaks_is_recorded_in_order():
    stop = StopKey()
    stop.feed(key(1.0))
    stop.feed(motion(1.1))
    outcome = stop.feed(key(1.2, keysym="a"))
    assert [e.timestamp for e in outcome.record] == [1.0, 1.1, 1.2]
    assert stop.passed == 1


def test_movement_past_the_interval_ends_the_run():
    # Movement does not extend the time allowed between presses, and is not
    # held once the run can no longer complete.
    stop = StopKey(interval=1.0)
    stop.feed(key(1.0))
    stop.feed(motion(1.9))
    outcome = stop.feed(motion(2.1))
    assert [e.timestamp for e in outcome.record] == [1.0, 1.9, 2.1]
    assert stop.feed(key(2.2)) == Outcome([], registered=True)


def test_a_chord_needs_its_modifier():
    stop = StopKey(chord="ctrl+Escape", presses=1)
    outcome = stop.feed(key(1.0))
    assert not outcome.stop
    assert [e.keysym for e in outcome.record] == ["Escape"]
    stop.feed(key(1.05, keysym="Control_L"))
    assert stop.feed(key(1.1)).stop


def test_an_empty_chord_matches_nothing_at_all():
    # How the key is turned off: nothing is ever swallowed, so every press of it
    # reaches the recording.
    stop = StopKey(chord="", presses=1)
    outcome = stop.feed(key(1.0))
    assert not outcome.stop
    assert [e.keysym for e in outcome.record] == ["Escape"]


def test_one_press_is_enough_where_the_settings_say_so():
    stop = StopKey(chord="Pause", presses=1)
    assert stop.feed(key(1.0, keysym="Pause")) == Outcome([], stop=True)


def test_registered_reports_progress_and_never_the_stop_itself():
    stop = StopKey()
    assert stop.feed(key(1.0)).registered
    assert not stop.feed(key(1.05, kind="key_release")).registered
    assert not stop.feed(key(1.1)).registered


def test_from_settings_reads_the_chord_and_its_timing():
    stop = StopKey.from_settings(
        Settings(stop_key="Pause", stop_key_presses=1, stop_key_interval=0.5)
    )
    assert (stop.chord, stop.presses, stop.interval) == ("Pause", 1, 0.5)


def test_a_chord_completes_when_its_modifier_is_released_between_presses():
    # Two separate ctrl+F12 chords -- ctrl down, F12, ctrl up, ctrl down,
    # F12 -- which is what a person pressing it twice produces, and what
    # `gui.send_keys("^({F12})")` twice produces from a script. The `ctrl`
    # release between the presses used to end the run and hand the presses
    # back, so the count never passed one and the recorder printed "(1/2)"
    # for ever. Only the chord's own modifiers are transparent, and only
    # mid-run.
    stop = StopKey.from_settings(Settings(stop_key="ctrl+F12"))
    assert stop.feed(key(1.0, keysym="Control_L")) == Outcome(
        [key(1.0, keysym="Control_L")]
    )
    assert stop.feed(key(1.01, keysym="F12")) == Outcome([], registered=True)
    stop.feed(key(1.02, keysym="F12", kind="key_release"))
    # The gesture that used to break it.
    stop.feed(key(1.03, keysym="Control_L", kind="key_release"))
    assert stop.pending_presses == 1
    stop.feed(key(1.04, keysym="Control_L"))
    assert stop.feed(key(1.05, keysym="F12")).stop


def test_holding_the_modifier_across_both_taps_still_completes():
    # The one gesture that worked before, which must keep working.
    stop = StopKey.from_settings(Settings(stop_key="ctrl+F12"))
    stop.feed(key(1.0, keysym="Control_L"))
    assert stop.feed(key(1.01, keysym="F12")) == Outcome([], registered=True)
    stop.feed(key(1.02, keysym="F12", kind="key_release"))
    assert stop.feed(key(1.03, keysym="F12")).stop


def test_an_unrelated_modifier_still_ends_the_run():
    # Transparency is only for the modifiers this chord names. Shift is not
    # one of them, so it ends the run exactly as any other key would -- the
    # property that keeps a single application Escape out of the recorder.
    stop = StopKey.from_settings(Settings(stop_key="ctrl+F12"))
    stop.feed(key(1.0, keysym="Control_L"))
    stop.feed(key(1.01, keysym="F12"))
    outcome = stop.feed(key(1.02, keysym="Shift_L"))
    assert not outcome.stop
    assert [e.keysym for e in outcome.record] == ["F12", "Shift_L"]


def test_a_held_modifier_is_neither_registered_nor_counted_as_passed():
    # ctrl down, F12 (run starts), F12 up, ctrl up, ctrl down -- then the
    # user types something else. The modifier events rode along with the
    # run, and are handed back with it in order, but only the one F12 is a
    # stop-key press that became a keystroke: the backend's "(1/2)" must not
    # advance on the ctrl press, and the closing "1 press went into the
    # script" must not say two.
    stop = StopKey.from_settings(Settings(stop_key="ctrl+F12"))
    stop.feed(key(1.0, keysym="Control_L"))
    assert stop.feed(key(1.01, keysym="F12")).registered
    stop.feed(key(1.02, keysym="F12", kind="key_release"))
    stop.feed(key(1.03, keysym="Control_L", kind="key_release"))
    assert stop.feed(key(1.04, keysym="Control_L")) == Outcome([])
    outcome = stop.feed(key(1.05, keysym="a"))
    assert [e.keysym for e in outcome.record] == [
        "F12",
        "F12",
        "Control_L",
        "Control_L",
        "a",
    ]
    assert stop.passed == 1


def test_a_stop_key_named_in_the_base_spelling_is_recognised():
    """The same two-spellings problem as the check key.

    A stop key configured the way the generator would write it -- the base
    spelling under a shifted character -- was compared against the keysym the
    server resolved, so it never fired.
    """
    from pyguitest_recorder.stopkey import StopKey

    def press(keysym, base):
        return RawEvent(
            kind="key_press", timestamp=1.0, keysym=keysym, base_keysym=base
        )

    stop = StopKey(chord="ctrl+shift+equal", presses=1)
    stop.feed(RawEvent(kind="key_press", timestamp=0.9, keysym="Control_L"))
    stop.feed(RawEvent(kind="key_press", timestamp=0.95, keysym="Shift_L"))
    assert stop.feed(press("plus", "equal")).stop, "the base spelling was not seen"


def test_a_stop_key_with_no_base_spelling_is_unaffected():
    from pyguitest_recorder.stopkey import StopKey

    stop = StopKey(presses=1)  # Escape by default: no shifted variant
    event = RawEvent(kind="key_press", timestamp=1.0, keysym="Escape")
    assert stop.feed(event).stop


def test_movement_between_the_presses_is_not_searched_again_each_time(monkeypatch):
    from pyguitest_recorder import stopkey

    asked = []
    real = stopkey._is_chord_press
    monkeypatch.setattr(
        stopkey, "_is_chord_press", lambda *a: asked.append(1) or real(*a)
    )
    stop = StopKey()
    stop.feed(key(1.0))
    asked.clear()
    for n in range(500):
        assert stop.feed(motion(1.0 + n / 1000)) == Outcome([])
    assert not asked
    assert stop.feed(key(1.9)).stop


def test_a_run_that_was_handed_back_does_not_time_the_next_one():
    stop = StopKey()
    stop.feed(key(1.0))
    stop.feed(key(1.1, "a"))
    assert stop.feed(motion(1.2)) == Outcome([motion(1.2)])
    assert stop.feed(key(9.0)) == Outcome([], registered=True)
    assert stop.feed(key(9.5)).stop
