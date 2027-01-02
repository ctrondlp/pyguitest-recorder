"""The stop key, recognised the same way wherever the stream is read.

A recording is ended by a chord pressed in the application being recorded --
never by the terminal, which is the point: a recorder that can only be stopped
from a shell you cannot reach is a recorder you cannot stop while driving
another application full screen, which is most of the time.

That makes recognising the chord a property of the *input stream*, not of the
loop consuming it, and two places need the answer:

- The consumer, which decides what belongs in the recording. A run of presses
  that completes is the recorder's and is swallowed; presses that do not are
  the application's and are recorded like any other key.
- The capture backend, which sees the presses as they arrive -- ahead of the
  backlog in front of them -- and has to be able to end the stream there. A
  recorder that fell behind live input used to answer the stop key only once it
  had worked through everything done *before* the press, and while input
  outpaced consumption that moment never arrived at all: the run could not be
  stopped, and a hundred presses sat in the queue unread.

One implementation, so the two cannot disagree about what stops a recording.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .analyzer import (
    HeldModifiers,
    canonical_key,
    chord_matches,
    modifier_of,
    parse_chord,
)
from .backends.base import RawEvent
from .config import Settings

__all__ = ["Outcome", "StopKey"]


def _is_chord_press(event: RawEvent, key: str) -> bool:
    """Whether this event is a press of the chord's own key.

    `key` filters because a run can hold events that are not the chord's key
    at all: the chord's own modifiers pass through `_belongs` so that
    releasing and re-pressing them between taps does not break the run, and
    counting those as presses made a two-press chord stop on the modifier.
    Empty `key` counts every press, which is what a chord with no modifiers
    always amounted to.

    The one spelling of the question, asked three ways -- counting a run's
    progress (`_presses`), registering a new press (`feed`) and timing the
    interval between taps (`_last_press`) -- so the three cannot
    drift apart about what advances a run.
    """
    return event.kind == "key_press" and (not key or bool(_names(event) & {key}))


def _names(event: RawEvent) -> set[str]:
    """Every spelling this keystroke can be named by.

    Both the keysym the server resolved and the base spelling under it,
    because a chord is *generated* in the base one -- see
    `normalize.chord_matches`. A stop key configured as the generator
    would write it has to be recognised when it is pressed.
    """
    resolved = getattr(event, "keysym", "") or ""
    base = getattr(event, "base_keysym", "") or ""
    return {canonical_key(name) for name in (resolved, base) if name}


def _presses(events: list[RawEvent], key: str = "") -> int:
    """How many of these are presses of the chord's key rather than releases.

    See `_is_chord_press` for what qualifies and why `key` filters.
    """
    return sum(1 for event in events if _is_chord_press(event, key))


@dataclass(frozen=True)
class Outcome:
    """What one raw event turned out to be, for whoever asked.

    Three answers, because the two callers want different ones. `record` is
    what belongs in the recording, in order. `stop` says the run completed on
    this event, so the recording ends here. `registered` says a press was
    counted towards a run without completing it -- the moment somebody pressing
    the key is waiting to hear about, and never true of the press that stops.
    """

    record: list[RawEvent]
    stop: bool = False
    registered: bool = False


@dataclass
class StopKey:
    """The stop chord, as it appears in a stream of raw events.

    Feed every event in order and read the `Outcome`: the events that belong in
    the recording, whether the run just completed, and whether a press merely
    registered. Nothing is thrown away by `feed` -- deciding what a run of
    presses *means* happens here, and what to do about it belongs to the caller.
    The consumer records what it is handed back and ends the recording when told
    to; the backend ends the stream there. Anything still held when a run ends
    some other way is handed back by `release`.
    """

    chord: str = "Escape"
    """The key, or chord, that ends a recording -- `ctrl+Escape` and the like."""

    presses: int = 2
    """How many times it must be pressed in a row. Two by default, because a
    single Escape belongs to the application being recorded. A 0 or a negative
    is read as one: a stop key that can never be pressed enough to stop is not
    a setting anybody wants. `Settings` refuses those values by name before a
    recording starts, so the clamp here is a backstop for a recognizer built
    directly, not the way configuration is answered -- see
    `Settings._validate_stop_key_numbers`."""

    interval: float = 2.0
    """Seconds within which those presses must arrive to be one run."""

    passed: int = field(default=0, init=False)
    """Presses handed back rather than ending the run.

    Worth telling the user about afterwards: a single Escape pressed with no
    second press behind it becomes a keystroke in their script.
    """

    _held: list[RawEvent] = field(default_factory=list, init=False)
    """Presses collected so far for a run that may still complete.

    With the releases, modifiers and pointer movement that arrived among them,
    so that a run which does not complete is handed back in order.
    """

    _last_press: float | None = field(default=None, init=False)
    """When the run's last press of the chord's own key arrived, or None.

    The interval is between the *taps* a person makes, so it has to be
    measured against the last of those and not against whatever event happens
    to be held last. The chord's modifiers pass through `_belongs` --
    deliberately, so releasing and re-pressing them between taps does not
    break the run -- and comparing against one of those meant a modifier
    arriving in the gap kept resetting the clock: two taps further apart than
    `interval` still completed the run, because the only comparison ever made
    was against the modifier traffic between them.

    Kept rather than looked up in `_held`, which fills with pointer movement:
    searching back through that on every movement made each one cost as much
    as all those before it, inside the capture callback.
    """

    _mods: HeldModifiers = field(default_factory=HeldModifiers, init=False)
    """Modifiers currently down, tracked from the stream itself.

    The stop key is read before normalization, so its modifier state cannot
    come from the normalizer -- and `ctrl+Escape` has to be told apart from a
    bare Escape by exactly this.
    """

    @classmethod
    def from_settings(cls, settings: Settings) -> StopKey:
        """Build the recogniser one recording's settings ask for."""
        return cls(
            chord=settings.stop_key,
            presses=settings.stop_key_presses,
            interval=settings.stop_key_interval,
        )

    @property
    def pending_presses(self) -> int:
        """How many presses of the current run are being held.

        Presses of the chord's *key*: a held modifier is part of the run
        without advancing it. See `_presses`.
        """
        _, key = parse_chord(self.chord)
        return _presses(self._held, key)

    def feed(self, raw: RawEvent) -> Outcome:
        """Sort one raw event in, and say what it turned out to be.

        The three endings the stream has. An event that is not part of a run
        ends any run in progress -- handing its presses back to be recorded,
        since a press that never found a second is the application's -- and is
        recorded itself. A press that arrives too long after the last one is not
        part of that run either, and starts one of its own. And a press that
        belongs to the run is held, until either the run completes or something
        else ends it.

        Pointer movement inside the interval is held with them rather than
        ending the run: a hand resting on the mouse moves it, and a nudge
        between the two presses made the stop key need pressing twice again.
        Past the interval the run can no longer complete, so movement ends it
        then, and is not held back any longer than that.
        """
        mods = self._modifiers_after(raw)
        if raw.kind == "motion" and self._held:
            last = self._last_press
            if last is not None and raw.timestamp - last <= self.interval:
                self._held.append(raw)
                return Outcome([])
        if not self._belongs(raw, mods):
            return Outcome([*self._hand_back(), raw])
        # A press of the chord's key, as opposed to one of its modifiers
        # passing through mid-run: only the former registers as progress.
        _, key = parse_chord(self.chord)
        counted = _is_chord_press(raw, key)
        last = self._last_press
        if counted and last is not None and raw.timestamp - last > self.interval:
            # Too slow to be one run, so the earlier presses were the
            # application's and this one starts a new run of its own.
            record = self._hand_back()
            self._held, self._last_press = [raw], raw.timestamp
            return Outcome(record, registered=counted)
        self._held.append(raw)
        if counted:
            self._last_press = raw.timestamp
        if self.pending_presses >= max(1, self.presses):
            self._held, self._last_press = [], None
            return Outcome([], stop=True)
        return Outcome([], registered=counted)

    def release(self) -> list[RawEvent]:
        """Hand back whatever is held, for a run that ended without completing.

        Presses held for a run that never completed are the application's, not
        the recorder's -- a single Escape meant to close a dialog -- so they
        belong in the recording, in order, ahead of whatever ended the run. The
        same reason `feed` hands them back: these are keystrokes, not a stop,
        and saying so afterwards is the point of counting them.
        """
        return self._hand_back()

    def _hand_back(self) -> list[RawEvent]:
        """End the run in progress, counting what it was holding.

        A press that never found its second is the application's, so it is
        handed back to be recorded -- and counted, because the count is what
        tells the user afterwards that a press of theirs went into the script as
        a keystroke. A completed run hands back nothing: those presses are the
        stop, and are the recorder's.
        """
        spent, self._held, self._last_press = self._held, [], None
        _, key = parse_chord(self.chord)
        # Presses of the key, not of a modifier the run let through: the
        # count is "stop-key presses that became keystrokes", and a ctrl
        # held mid-run is not one of those.
        self.passed += _presses(spent, key)
        return spent

    def _modifiers_after(self, raw: RawEvent) -> set[str]:
        """Track which modifiers are down, which the normalizer cannot do here."""
        if raw.kind == "key_press":
            self._mods.press(raw)
        elif raw.kind == "key_release":
            self._mods.release(raw)
        return self._mods.names

    def _belongs(self, raw: RawEvent, mods: set[str]) -> bool:
        """Whether this event belongs to a run of stop-key presses.

        Releases count as belonging to the run without advancing it, so the
        release between two presses does not read as the run being broken.
        That holds for the chord's **modifiers** as well as for the key
        itself: without it, a chord like `ctrl+F12` could only be completed
        by holding ctrl down across every tap, because the `ctrl` release
        between two separate chord presses would end the run and hand the
        presses back. The count then never passes one, whoever is pressing
        it -- measured driving it from a script, and the same gesture a
        person makes tapping ctrl+F12 twice. A bare `Escape`, the default,
        has no modifier and never showed it.

        Any *other* key still ends the run, which is the property this
        exists for: a single Escape meant for the application goes back to
        the application.
        """
        if raw.kind not in ("key_press", "key_release"):
            return False
        modifiers, key = parse_chord(self.chord)
        if self._held and modifier_of(raw) in modifiers:
            # One of this chord's own modifiers, mid-run: transparent, and
            # advancing nothing, because `pending_presses` counts presses of
            # the chord's key alone. Counting every press instead made a
            # two-press chord stop on the modifier -- see `_presses`.
            return True
        if raw.kind == "key_release":
            return bool(key) and bool(_names(raw) & {key}) and bool(self._held)
        return chord_matches(
            self.chord, mods, raw.keysym, getattr(raw, "base_keysym", "") or ""
        )
