"""Defaults, the user configuration file, and the command line.

Precedence is built-in defaults, then the configuration file, then command
line arguments, each overriding the last -- so a flag always wins and a
default is never silently in force where the user set something.

The file lives at `$XDG_CONFIG_HOME/pyguitest-recorder/config.toml`, which is
`~/.config/...` only when that variable is unset. `~/.pyguitest-recorder.toml`
is read as a fallback for people who prefer a single dotfile.
"""

from __future__ import annotations

import math
import os
import sys
from dataclasses import dataclass, fields
from pathlib import Path
from types import UnionType
from typing import Any, Literal, get_args, get_origin, get_type_hints

if sys.version_info >= (3, 11):
    import tomllib
else:  # Python 3.10 predates tomllib; tomli is the same parser
    import tomli as tomllib

__all__ = ["Settings", "config_paths", "load_settings", "ConfigError"]


class ConfigError(Exception):
    """The configuration is unusable.

    Unreadable, names something unknown, or holds a value nothing downstream
    can act on -- wherever it came from, a config file or the merged command
    line.
    """


@dataclass
class Settings:
    """Everything the recorder can be told, from any source."""

    # -- capture ---------------------------------------------------------
    display: str | None = None
    screen: int = 0
    backend: str = "auto"
    window_context: bool = True
    element_context: bool = True
    """Resolve what a click or key landed on, not just where.

    Off means every event's `element` is None regardless of what was under
    the pointer -- so `locators = "element"` (the default) has nothing left
    to prefer and every click and text entry falls back to a bare
    coordinate, silently rather than by naming a wrong target. The recording
    still says so: a note in the environment block, surfaced by `--debug`
    and pointed to from a generated script's header. Off is for a desktop
    where element resolution itself is the problem being worked around (a slow or
    unreliable accessibility bus), not a way to ask for coordinate output --
    `locators = "absolute"` is that."""

    screencast_cursor: bool = False
    """Read the true cursor position from the ScreenCast portal (Wayland only).

    The evdev `wayland` backend sees a relative mouse only as deltas, so on a
    bare-metal machine with no absolute pointing device it tracks the pointer
    from the screen centre and clamps it -- good enough to name a window, but
    not the real position. Turning this on starts a consented ScreenCast
    screen-share whose cursor metadata gives the actual position, and every
    click, scroll and motion is stamped with it instead.

    Off by default, and only worth turning on for that bare-metal
    relative-only case: it raises a one-time "Share your screen?" consent
    dialog (so it cannot be used unattended), and it does nothing for an
    absolute device -- every VM's integration pointer and every tablet already
    reports an exact position, so the delta tracking never runs. It is ignored
    on every backend but `wayland`. The reader runs in an isolated subprocess;
    if consent is denied or it cannot start, the recording simply keeps the
    delta-tracked position rather than failing."""

    # -- analyzer --------------------------------------------------------
    motion_threshold: int = 8
    """Pixels the pointer must travel to count as having moved, not jittered.

    One number, three jobs: it is what tells a press-and-release apart from a
    drag (the release has to land at least this far from the press for the
    gesture to become a `Drag`), what a rest has to be left by before it stops
    counting as the same hover, and how far apart two clicks may land and
    still be allowed to merge into one double- or triple-click. Too small and
    a hand that trembles over a button records as a drag of one pixel; too
    large and a deliberate short drag records as a click that did not move.
    """

    click_interval: float = 0.5
    """Seconds a click may be held before the script notes how long it was.

    Purely a comment, not a classification: however long a press-and-release
    lasted at one point is still a `Click`, never a `Drag` (see
    `motion_threshold` for what does draw that line). Past this many seconds
    the generated script gets a `# held for N.Ns` note beside it, which is the
    only visible effect -- lower it to annotate ordinary clicks, raise it to
    stop noting anything but a genuinely long hold.
    """

    double_click_interval: float = 0.4
    """Seconds between two clicks (same button, near the same point) that
    still count as one double- or triple-click rather than two separate ones.

    Measured from the first click's own timestamp to the next press, so three
    clicks each this far apart chain into one triple-click. Raise it for a
    slow double-click gesture that keeps recording as two singles; lower it
    if two genuinely separate clicks are merging into one.
    """

    text_idle: float = 1.5
    """Seconds of silence inside typing before it splits into two text runs.

    A run of keystrokes with no gap this long between any two of them becomes
    one `TextInput`; a longer gap ends it and starts a new one on the next
    keystroke, and also stops that gap from being swallowed by a run it would
    otherwise still count as part of (see `pause_threshold`, which is what
    would otherwise report it as a wait).
    """

    pause_threshold: float = 1.0
    """Seconds of inactivity before a gap becomes an explicit wait.

    Measured from the last real input, not the last thing the script emitted
    -- a buffered click waiting to see if it becomes a double-click does not
    itself reset this clock. Below this many seconds a gap is silently
    dropped as noise between ordinary actions; at or above it, it becomes a
    `Pause` (or, with `sync_inference` on, something more specific than a bare
    sleep). Raise it on a desktop whose ordinary clicks are already slow, to
    stop every one of them from reading as a deliberate wait.
    """

    record_motion: bool = False
    hover_threshold: float = 0.3
    """Seconds the pointer must rest somewhere for that to record as a hover.

    Hovering is how menus open their submenus and how tooltips appear, and
    none of it is a click -- see NormalizerOptions.hover_threshold. Set to 0
    to record nothing but clicks, drags and keys, as this did before.
    """
    stop_key: str = "Escape"
    """Key that ends the recording, so stopping never needs the terminal.

    Takes the same `+` chord syntax as `check_key`, so `ctrl+Escape` works
    if a bare one is wanted by the application. `Pause` was the old default
    and still suits a keyboard that has one -- with `stop_key_presses = 1`,
    since nothing else uses it. Many laptops have no Pause key at all, which
    is why it is no longer the default.
    """

    stop_key_presses: int = 2
    """How many times `stop_key` must be pressed in a row to stop.

    Two, because the default is Escape and a single Escape belongs to the
    application being recorded -- swallowing it would make closing a dialog
    unrecordable. Presses that do not complete the run are passed through to
    the recording, so a lone Escape is still captured as one.
    """

    stop_key_interval: float = 2.0
    """Seconds within which those presses have to arrive to count as a run.

    1.0 measured live as too tight for how people actually press it:
    pressing once, seeing no visible effect, and pausing to check before
    pressing again is a natural response with no feedback that the first
    press was seen -- and that pause reliably lands just over 1 second (a
    real capture: 1.333s between the release of the first press and the
    start of the second). 2.0 gives that unhurried cadence real room without
    opening the window so wide that two genuinely unrelated presses of the
    application's own become likely to be mistaken for a deliberate run.
    """

    check_key: str = "ctrl+1"
    """Key that records a check on whatever the pointer is over.

    This is what makes a recording a test rather than a replay: without it a
    generated script asserts nothing and passes as long as it does not raise.
    Empty records no checks and lets the key through to the application.

    Modifiers are written with `+`, as in `ctrl+F9` or `ctrl+shift+c`, and
    must match exactly -- `ctrl+F9` does not fire on `ctrl+shift+F9`, so the
    combinations near it stay usable in the application being recorded. A
    bare `F9` is still accepted and then fires only with no modifier held.

    `ctrl+F1` was the old default and is no longer used: measured live, a
    laptop's bare F1 key commonly sends a hardware media keysym
    (`XF86_AudioMute`, confirmed live) rather than the literal `F1` X11
    calls it, which the matcher never sees -- silently making the check key
    unusable with no error at all, every single press recorded as an
    ordinary keystroke instead. Function keys generally carry this risk, so
    the default moved to a plain digit, which keyboards do not remap.
    Setting `check_key` to an unmodified printable character (a bare letter
    or digit) has its own real cost either way: that character can then
    never be typed into the recorded application again, since every press
    of it is swallowed as a check instead of text -- `ctrl+1` sidesteps that
    by being a chord no ordinary typing produces.
    """

    announce_checks: bool = True
    """Print each check to the terminal the moment it is recorded.

    Pressing `check_key` has no other visible effect at all, so without this
    the only way to find out whether a check actually recorded something
    useful -- rather than nothing being identified under the pointer -- is
    to read the generated script afterward. On by default for the same
    reason `on_stop_progress` exists: silent success and silent failure look
    identical while recording, and there is no cost to saying which one just
    happened.
    """

    sync_inference: bool = True
    """Work out what each pause was waiting for, instead of sleeping for it."""

    infer_idle: bool = True
    """Let an otherwise unexplained pause become `wait_for_idle` on the window.

    Separate from `sync_inference` because it is the one rule that needs
    `WINDOW_PID`, a compositor-tier capability, so it is also the one that can
    make a generated script demand more of a desktop than the rest of it does.
    """

    # -- generator -------------------------------------------------------
    locators: Literal["element", "relative", "absolute"] = "element"
    """Prefer a named element, a window-relative point, or a bare coordinate.

    "element" only reaches as far as a click, a double click, a selection
    (radio, tab, tree, list, table row) and a text entry -- the actions a
    named element can stand in for. A drag, a scroll and every pointer move
    or hover render as coordinates regardless of this setting: a drag's path
    is drawn from where the pointer actually went, not from what was under
    it, and the same is true of a scroll's position and of motion in
    general. See `element_context` for the one way "element" degrades to
    coordinates everywhere at once, silently but for a recorded note."""

    motion: Literal["teleport", "natural", "recorded", "verbatim"] = "teleport"
    """How a pointer move is rendered -- see GeneratorOptions.motion.

    Off by default, and on purpose: `_move` positions the pointer before a
    click and a scroll too, so shaping every move would put a derived
    0.25-1.5s in front of each one. Turn it on for a recording whose hover and
    approach behaviour is what has to replay.

    `verbatim` is the longest and the most faithful: every recorded position
    with the wait that preceded it, so the recorded *timing* is replayed as
    well as the route. That is what a menu row that opens its submenu on a
    hover, and pops down when the pointer leaves for long enough, is actually
    reacting to. It needs `record_motion` for anything to replay, and it turns
    a few seconds of motion into a thousand-line script.
    """

    click_via: Literal["auto", "pointer", "action"] = "auto"
    """The route a named element's `click()` is emitted with, or the ladder.

    The recorder captures a pointer press and release and then resolves it to
    a named element. `Element.click()` replays that through pyguitest's own
    ladder by default -- the accessible action where there is one, the pointer
    otherwise -- so a click that *was* a pointer click comes back as an action
    click, the one place replay diverges from what was recorded. `"pointer"`
    closes it: the generated call is `element.click(via="pointer")`, the user
    pathway only, which is the mechanism the recorder actually saw. `"action"`
    is the opposite extreme, `element.click(via="action")`, the accessible
    action only, for a replay that must not inject a pointer at all. `"auto"`
    (the default) emits a plain `element.click()` and keeps today's ladder, so
    no existing recording changes output.

    Applies to a single named click. A double click is already the pointer
    pathway (`Element.double_click` has no action spelling), and `select()`,
    `expand()` and `collapse()` name their own act, none of which takes a
    `via=`. The floor this package names carries `via=`, so the keyword is
    there on any install that satisfies it; one without it renders the chosen
    route as a plain `click()` and the generated script says so, rather than
    failing to import.
    """

    event_delay: float | None = None
    """`event_delay` for the generated script's own `pyguitest.connect(...)`.

    Unset is not "no delay": it is the measured default
    (`generator.python._INPUT_EVENT_DELAY`) for a script that synthesises
    pointer or key input, and nothing for a script of named element calls and
    checks, which charges no event delay anyway. pyguitest's session default is
    `0.0` and its own `connect()` docstring says a script driving real input
    should usually override it -- a generated script is that script, and the two
    failures it prevents (a click lost behind the move in front of it, a key
    lost behind the key in front of it) are both silent.

    Set a number to pin one: higher for an application that needs longer to
    settle between events, or `0.0` to ask for pyguitest's unpaced default
    deliberately. There is no separate `key_delay` setting -- nothing measured
    here needs one, and `type_text`'s pacing is the generated script's own
    literal to edit if an autocompleting field ever does.
    """

    max_waypoints: int = 32
    """Cap on `via` points under `motion = "recorded"`; 0 or less means no cap.

    A backstop above what thinning produces rather than a budget it works
    inside -- see GeneratorOptions.max_waypoints for why that distinction
    matters, and why a smaller cap silently straightens a zigzag.
    """
    comments: bool = True
    capability_preamble: bool = True
    require_version: bool = False
    """Open generated scripts with `gui.require_version(...)`, naming the
    pyguitest line this generator's output was checked against (`PROFILE`).

    Off by default: a script replayed where it was recorded runs against the
    pyguitest that generated it, and a hard floor would only refuse replays
    that might have worked. Turn it on for scripts that travel -- handed to a
    team, committed to CI, kept for months -- where an older pyguitest should
    fail at the first line with both versions named rather than mid-run with
    an AttributeError on an API that release does not have.
    """
    default_timeout: float = 10.0
    max_timeout: float = 300.0
    """Ceiling on one inferred wait, however long the gap that asked for it.

    A `wait_*` returns the moment its condition holds, so this is only ever
    spent by a wait that was going to expire anyway -- see
    `SyncOptions.max_timeout`, which this becomes. Lower it for a suite that
    would rather fail fast than sit out a five-minute guess; the one rule that
    routinely reaches it with no observed gap behind it is `infer_idle`.

    There is no "no cap" spelling, unlike `max_waypoints`, where 0 means none:
    zero, a negative number and infinity are all refused, because the cap is
    what `timeout=` is clamped to and a wait of zero or infinite seconds is not
    a wait. A suite that never wants a ceiling in practice sets a large finite
    number instead.
    """
    timeout_factor: float = 1.0
    """Multiplier between the pause a recording took and the timeout written.

    Becomes `SyncOptions.factor`. 1 is a literal reading: a script's numbers
    are the seconds the recording actually waited, rounded up, which is what
    lets the comment above a wait and the call beside it agree instead of
    reading like a bug. Raising it buys blanket tolerance for a replay machine
    slower than the one that recorded, at the price of that agreement -- the
    generated header names whichever rule is actually in force, so a value
    above 1 does not silently misdescribe itself.
    """
    format_output: bool = True
    function_name: str = "main"

    suppress_keymap_warning: bool = False
    """Silence pyguitest's KeymapWarning in generated scripts. Off by
    default: real signal the first time (record/replay keyboard layout
    mismatch types the wrong characters silently), noise on repeat runs."""

    suppress_atspi_chatter: bool = False
    """Silence GLib's "dbind" log domain in generated scripts -- AT-SPI's
    own registry chatter, not pyguitest's. Off by default: a process-wide
    GLib log handler with no way to undo it, so it should be opted into,
    not assumed safe for every desktop."""

    include_header: bool = True
    """Write the docstring saying where the script came from. On by default.

    It carries the recorder and pyguitest versions, the desktop recorded on,
    and a pointer to the notes at the end -- which is what makes a generated
    script answerable months later. Off produces a bare script.
    """

    header: str = ""
    """Text of your own to open the file with, above the generated detail.

    For a licence, a ticket number, a team convention -- whatever a generated
    file is expected to carry where you work. Multi-line is fine; a TOML
    triple-quoted string is the natural way to write one. The "Generated by
    pyguitest-recorder" line and the version block still follow it, so
    provenance is never lost by setting this.
    """

    # -- privacy ---------------------------------------------------------
    sensitive: bool = False
    redact_sensitive: bool = True
    record_raw: bool = False

    exclude_windows: tuple[str, ...] = ()
    """Windows whose events are left out of the recording entirely.

    Case-insensitive glob patterns matched against each window's title and
    app_id -- `*Bitwarden*` for a vault whose title carries the entry name,
    `signal` for that app_id exactly. Anything typed, clicked or dragged in
    a matching window never reaches the session file or the generated
    script. This is the one deliberate exception to the package's rule that
    everything seen is marked rather than dropped: the recording's notes say
    how many events were withheld and under which patterns, but the events
    themselves are gone -- that is the point. Exclusion needs the window to
    have been identified: it cannot withhold a bare coordinate click on a
    desktop whose hit-testing failed (see `window_context`), and it is a
    convenience against accidental capture, not a boundary against a
    recording made in bad faith.
    """

    # -- output ----------------------------------------------------------
    output: str | None = None
    session_file: str | None = None
    debug: bool = False

    def __post_init__(self) -> None:
        """Reject values, and combinations, this package cannot act on.

        Checked here, at construction, so both `load_settings()` (a config
        file) and `Settings.merged()` (the command line) refuse a bad value
        or a self-defeating combination before a capture backend ever opens,
        rather than partway through a recording -- and named rather than
        replaced, since substituting a default for a value someone actually
        set would hide the mistake instead of reporting it.
        """
        self._validate_types()
        self._validate_timeout_numbers()
        self._validate_timeout_ordering()
        self._validate_event_delay()
        self._validate_stop_key_numbers()
        self._validate_whole_numbers()
        self._validate_analyzer_thresholds()
        # `validate_motion_for_capture` is deliberately *not* here: it is only
        # true of a run that captures. See its own docstring, and `_validate_trim`
        # in cli.py for the same shape -- a check that depends on the mode of
        # invocation belongs where the mode is known.
        self._validate_chords()
        self._validate_check_key_is_not_the_stop_key()
        self._validate_header_needs_include_header()
        self._validate_exclude_windows()
        self._validate_sensitive_with_record_raw()

    def _validate_types(self) -> None:
        """Reject a value of the wrong kind, or a word a choice does not have.

        A configuration file is typed by hand: `comments = "false"` is a
        non-empty string, so it meant *true*, and `locators = "elements"`
        matched none of the three the generator compares against and quietly
        became the last of them. The numbers are left to the checks below,
        which also say what range they need.
        """
        hints = get_type_hints(type(self))
        for setting in fields(self):
            value = getattr(self, setting.name)
            hint = hints[setting.name]
            kinds = get_args(hint) if get_origin(hint) is UnionType else (hint,)
            if type(None) in kinds and value is None:
                continue
            if bool in kinds and not isinstance(value, bool):
                raise ConfigError(
                    f"{setting.name} must be true or false, got {value!r}"
                )
            if str in kinds and not isinstance(value, str):
                raise ConfigError(f"{setting.name} must be text, got {value!r}")
            if get_origin(hint) is Literal and value not in get_args(hint):
                raise ConfigError(
                    f"{setting.name} must be one of "
                    f"{', '.join(get_args(hint))}, got {value!r}"
                )

    def _validate_chords(self) -> None:
        """Reject a stop or check key that no key press can ever match.

        Imported here rather than at the top for the reason
        `_validate_check_key_is_not_the_stop_key` gives.
        """
        from ..analyzer.normalize import CHORD_MODIFIERS, parse_chord  # noqa: PLC0415
        from ..backends._keynames import key_name_problem  # noqa: PLC0415

        for name in ("stop_key", "check_key"):
            spec = getattr(self, name)
            modifiers, key = parse_chord(spec)
            if not key:
                if name == "stop_key" or spec:
                    raise ConfigError(f"{name} names no key, got {spec!r}")
                continue
            unknown = sorted(modifiers - CHORD_MODIFIERS)
            if unknown:
                raise ConfigError(
                    f"{name} = {spec!r}: {unknown[0]!r} is not a modifier; they "
                    f"are {', '.join(sorted(CHORD_MODIFIERS))}"
                )
            problem = key_name_problem(key, self.backend)
            if problem is not None:
                raise ConfigError(f"{name} = {spec!r}: {problem}")

    def _validate_timeout_numbers(self) -> None:
        """Reject a `timeout_factor`, `default_timeout` or `max_timeout` unusable value.

        All three reach arithmetic in `analyzer/sync.py`'s `_timeout` with
        nothing else in between: `inf` or `nan` -- which argparse's plain
        `type=float` accepts as readily as an ordinary number -- raises
        `OverflowError`/`ValueError` there, mid-recording and before
        `--save-session` has written anything, losing the whole session
        rather than just refusing a flag. Zero or negative is worse for being
        quiet: `max_timeout <= 0` or `default_timeout <= 0` produces a
        non-positive `timeout=` on every inferred wait, and
        `timeout_factor <= 0` silently collapses every one of them to the
        floor with no error at all.
        """
        self._require_positive_finite(
            "timeout_factor", "default_timeout", "max_timeout"
        )

    def _validate_event_delay(self) -> None:
        """Reject an `event_delay` that would be written into a script as-is.

        Refused rather than clamped for the same reason the timeouts are: the
        value is rendered straight into the generated `connect(...)` as a
        literal, so a negative number reaches `time.sleep` at replay and raises
        there -- in somebody else's script, long after the flag that caused it
        -- and `inf`/`nan`, which argparse's `type=float` accepts as readily as
        a number, either hang the replay forever or sleep for no time while
        looking like a setting. `0` is allowed and meaningful: it is pyguitest's
        own unpaced default, asked for deliberately.

        The type is checked first because the TOML route, unlike argparse's
        `type=float`, delivers whatever the file says: `event_delay = "0.3"`
        is a string by the time it reaches here, and `math.isfinite` raises
        `TypeError` on it -- a traceback where the CLI's `ConfigError` handler
        would have printed the diagnostic and exited 2. A bool is refused too:
        TOML's `true` is not one second.
        """
        if self.event_delay is None:
            return
        if not self._is_finite_number(self.event_delay) or self.event_delay < 0:
            raise ConfigError(
                f"event_delay must be a finite number of seconds, 0 or more, "
                f"got {self.event_delay!r}"
            )

    def _require_positive_finite(self, *names: str) -> None:
        """Refuse any of `names` whose value is not a finite number above zero.

        One raiser for the timeout numbers and the analyzer thresholds, so
        the rule and its exact diagnostic -- which tests assert on -- cannot
        drift between loops that used to spell them separately.
        """
        for name in names:
            value = getattr(self, name)
            if not self._is_finite_number(value) or value <= 0:
                raise ConfigError(
                    f"{name} must be a finite number greater than 0, got {value!r}"
                )

    @staticmethod
    def _is_whole_number(value: Any) -> bool:
        """Whether `value` is an integer, with `bool` refused by name.

        The same TOML trap `_is_finite_number` documents: `true` is an `int`
        subclass, and spelling the exclusion by hand at each site is how a
        fourth whole-number setting would one day forget it.
        """
        return isinstance(value, int) and not isinstance(value, bool)

    @staticmethod
    def _is_finite_number(value: Any) -> bool:
        """Whether `value` is a finite number, by `_validate_event_delay`'s rule.

        The TOML route delivers whatever the file says -- a quoted "2.0" is a
        string by the time it reaches a validator, and `math.isfinite` raises
        `TypeError` on it, a traceback where `ConfigError` would have printed
        the diagnostic and exited 2. A bool is refused too: it is an `int`
        subclass, and TOML's `true` is not two seconds or eight pixels. An
        integer too large for a float is the same traceback by another road:
        TOML integers have no upper bound, and `math.isfinite` converts first
        and raises `OverflowError`.
        """
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        try:
            return math.isfinite(value)
        except OverflowError:
            return False

    def _validate_stop_key_numbers(self) -> None:
        """Reject a stop-key cadence that can never stop a recording.

        Both reach `stopkey.StopKey.feed` with nothing else in between.
        `stop_key_interval` at or below zero is the quiet disaster, proven by
        executing it: the gap between two taps is always greater than zero,
        so every second press reads as "too slow to be one run" and is handed
        back as the application's -- the recorder logs the first press of two
        forever, and the recording can only end from the terminal, which is
        exactly the situation the stop key exists for. `nan`, which a TOML
        file delivers as readily as a number, disarms the cadence check the
        other way (every comparison against it is False, so arbitrarily stale
        presses count as one run), and `inf` does the same while looking like a setting.

        `stop_key_presses` below one is a count `StopKey` clamps to one so a
        hand-built recognizer stays robust -- but the announcement built from
        the *setting* said "Press Escape 0 times to stop.", a sentence no
        clamp downstream can take back. Refusing it here makes the Settings
        answer authoritative and leaves the clamp as the backstop for direct
        construction it was written to be. A bool is refused with the
        non-integers: TOML's `true` is not one press.
        """
        value = self.stop_key_interval
        if not self._is_finite_number(value) or value <= 0:
            raise ConfigError(
                "stop_key_interval must be a finite number of seconds greater "
                f"than 0, got {value!r}; at or below 0 the second press always "
                "reads as too slow, and the stop key can never stop"
            )
        presses = self.stop_key_presses
        if not self._is_whole_number(presses) or presses < 1:
            raise ConfigError(
                f"stop_key_presses must be a whole number of 1 or more, got {presses!r}"
            )

    def _validate_whole_numbers(self) -> None:
        """Reject a `screen` or `max_waypoints` that is not a whole number.

        Any whole number means something for both, so only the type is
        checked. It matters most for `max_waypoints`: a quoted one is first
        compared while the script is generated, after the whole interaction.
        """
        for name in ("screen", "max_waypoints"):
            value = getattr(self, name)
            if not self._is_whole_number(value):
                raise ConfigError(f"{name} must be a whole number, got {value!r}")

    _POSITIVE_THRESHOLDS = (
        "motion_threshold",
        "click_interval",
        "double_click_interval",
        "text_idle",
        "pause_threshold",
    )
    """The analyzer thresholds for which zero is as unusable as a negative.

    Each is a bare comparison operand in `analyzer/normalize.py`, and at zero
    each grouping rule degenerates rather than switching off: a
    `motion_threshold` of 0 makes any travel at all a drag, ends a pointer
    rest on every motion event so no hover can ever accumulate, and stops two
    clicks from ever merging into a double; `click_interval` 0 annotates every
    click as held; `double_click_interval` 0 records every double click as two
    singles; `text_idle` 0 splits typing into one `TextInput` per keystroke
    and lets every inter-key gap escape to the pause rule; `pause_threshold`
    0 turns each of those gaps into an explicit wait. None of that is a
    configuration anyone states on purpose, and a negative or non-finite
    value is the same degeneration reached less legibly -- `nan` in
    particular fails every comparison, turning each rule off with nothing to
    say so. `hover_threshold` is deliberately not here: see
    `_validate_analyzer_thresholds`.
    """

    def _validate_analyzer_thresholds(self) -> None:
        """Reject an analyzer threshold no comparison downstream can act on.

        The five in `_POSITIVE_THRESHOLDS` must be finite and greater than
        zero, for the per-field reasons given there. `hover_threshold` is the
        one documented zero: `Normalizer._dwell` special-cases a falsy
        threshold as "hover detection off", and both the field's own
        docstring and config.example.toml promise that spelling -- so it is
        held to finite and zero *or more* instead. A negative would not even
        reach that switch: it is truthy, so detection stays on while
        `rested < threshold` is False for every real dwell -- the same off,
        arrived at silently through a spelling nothing documents.
        """
        self._require_positive_finite(*self._POSITIVE_THRESHOLDS)
        hover = self.hover_threshold
        if not self._is_finite_number(hover) or hover < 0:
            raise ConfigError(
                "hover_threshold must be a finite number of 0 or more, got "
                f"{hover!r}; 0 is the documented way to switch hover "
                "detection off"
            )

    def _validate_timeout_ordering(self) -> None:
        """Reject a `max_timeout` below `default_timeout`.

        `analyzer/sync.py`'s `_timeout` computes `min(ceil(wanted), max_timeout)`
        where `wanted` is never less than `default_timeout` (the floor it
        becomes `SyncOptions.min_timeout` as) -- so with the cap set below the
        floor, `min()` always returns the cap: every inferred wait in the
        script comes out identically `max_timeout`, whether the recording
        paused for a second or a minute, with nothing to say the floor was
        ever set. `==` is allowed -- that collapses every wait to one number
        on purpose, which is a valid (if unusual) thing to ask for.
        """
        if self.max_timeout < self.default_timeout:
            raise ConfigError(
                f"max_timeout ({self.max_timeout!r}) is below default_timeout "
                f"({self.default_timeout!r}); every inferred wait would be "
                "clamped to max_timeout regardless of what was observed"
            )

    def validate_motion_for_capture(self) -> None:
        """Reject `motion = "recorded"`/`"verbatim"` with nothing being recorded.

        Both values render the pointer's own route -- `via` waypoints, or
        every position with its wait -- and that route only exists in a
        recording when `record_motion` captured it (see `motion`'s own
        docstring). Without it there is no error today: `_group_motion`
        simply finds no multi-point run to draw from, and every move renders
        exactly as `motion = "teleport"` would -- indistinguishable from the
        setting having worked, except that the waypoints someone turned this
        on for are not there.

        Called from the *record* path only, not from `__post_init__`, because
        `record_motion` describes a capture that a `--regenerate` is not doing
        and that its recording may already have performed. Asked at
        construction, this refused `--regenerate session.json
        --recorded-motion` outright -- the combination recipes.md recommends,
        on a session recorded with motion -- and the spelling that worked was
        to pass the capture flag to a run that captures nothing. The
        regenerate path asks the recording instead: see
        `_warn_motion_without_waypoints` in cli.py.
        """
        if self.motion in ("recorded", "verbatim") and not self.record_motion:
            raise ConfigError(
                f"motion = {self.motion!r} needs record_motion = True to have "
                "any route to render; without it every move renders as a "
                'plain teleport, which is what motion = "teleport" already '
                "does with no motion capture cost"
            )

    def _validate_check_key_is_not_the_stop_key(self) -> None:
        """Reject a `check_key` that is, chord for chord, the `stop_key`.

        The stop key is consumed before normalization ever sees it --
        `Recorder._stop_sequence`'s own docstring says so -- so a press
        completing the stop sequence never reaches `check_key` matching in
        `analyzer/normalize.py`, and a press that does not complete it is
        only released once the sequence breaks. Set the two chords equal and
        `check_key` cannot record a check without risking, or requiring,
        exactly `stop_key_presses` of them to end the recording instead --
        the setting still parses and neither name is unknown, so nothing
        else would ever say why the check key seemed not to work. An empty
        `check_key` is exempt: that already means "off" on its own terms.
        """
        from ..analyzer import parse_chord

        if not self.check_key:
            return
        if parse_chord(self.check_key) == parse_chord(self.stop_key):
            raise ConfigError(
                f"check_key ({self.check_key!r}) is the same chord as "
                f"stop_key ({self.stop_key!r}); pressing it can never "
                "reliably record a check"
            )

    def _validate_header_needs_include_header(self) -> None:
        """Reject a custom `header` that `include_header = False` would discard.

        `generator/python.py`'s `_assemble` only ever calls `_header` (which is
        the only place `self.header` is read) inside `if self.options.include_header`
        -- so with it off, a licence, ticket number or team convention set in
        `header` is silently never written to any generated script, with
        nothing to say the text was asked for at all. `header`'s own docstring
        promises the opposite: that setting it never loses provenance.
        """
        if not self.include_header and self.header:
            raise ConfigError(
                "header is set but include_header = False would discard it; "
                "either drop header or leave include_header on"
            )

    def _validate_exclude_windows(self) -> None:
        """Normalize `exclude_windows` and reject what it cannot keep a promise about.

        A TOML array arrives as a list and the command line builds one too, so
        both are normalized to the tuple the field declares. Each entry must
        be a non-empty string: an empty pattern matches nothing under fnmatch
        yet reads like "exclude everything", and a non-string is a config
        mistake worth naming at load time rather than a TypeError mid-match.

        The combination with `record_raw` is refused outright. The raw stream
        is captured before any window is resolved, so it keeps every
        keystroke and coordinate the exclusion just promised to withhold --
        a session file carrying both would look scrubbed while being nothing
        of the kind, which is worse than either setting alone.
        """
        patterns = self.exclude_windows
        if not isinstance(patterns, list | tuple):
            # A bare string above all: `exclude_windows = "*Vault*"` where an
            # array was meant. A string is iterable, so it was walked one
            # character at a time -- and the first character of that pattern
            # is `*`, which matches every window there is. The whole recording
            # was discarded, with a clean exit and "Excluded 2 of 2 events".
            raise ConfigError(
                "exclude_windows must be a list of patterns, got "
                f"{patterns!r} -- write it as an array, e.g. "
                'exclude_windows = ["*Vault*"]'
            )
        if isinstance(patterns, list):
            patterns = tuple(patterns)
            self.exclude_windows = patterns
        for pattern in patterns:
            if not isinstance(pattern, str) or not pattern:
                raise ConfigError(
                    "exclude_windows entries must be non-empty strings, "
                    f"got {pattern!r}"
                )
        if patterns and self.record_raw:
            raise ConfigError(
                "exclude_windows cannot be honoured with record_raw: the raw "
                "stream is captured before windows are resolved, so it would "
                "keep everything exclusion promised to withhold -- drop one "
                "of the two"
            )

    def _validate_sensitive_with_record_raw(self) -> None:
        """Refuse `sensitive` together with `record_raw`, as `exclude_windows` is.

        Exactly the combination `_validate_exclude_windows` refuses, one
        promise over: the raw stream is captured before the normalizer runs,
        and it is the normalizer that decides a text run is sensitive. So
        `record_raw` keeps every keystroke in the clear -- `keysym` and
        `text` per event, reassemblable into the password `sensitive` was
        asked to protect -- and a session file carrying both would look
        scrubbed while being nothing of the kind.

        Refused rather than filtered because raw's whole value is being
        unfiltered: stripping the keys out of a diagnostic stream whose
        keyboard half is the diagnostic leaves something that no longer
        answers the question it was kept for, and doing it silently would be
        the same false impression from the other side. Whichever the caller
        actually wants, they should say so.
        """
        if self.sensitive and self.record_raw:
            raise ConfigError(
                "sensitive cannot be honoured with record_raw: the raw stream "
                "is captured before the normalizer marks text sensitive, so it "
                "would keep in the clear every keystroke sensitive promised to "
                "protect -- drop one of the two"
            )

    def merged(self, **overrides: Any) -> Settings:
        """Return a copy with the non-None overrides applied."""
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        data.update({k: v for k, v in overrides.items() if v is not None})
        return Settings(**data)


def _config_home() -> Path:
    """The directory `pyguitest-recorder/config.toml` sits under.

    `XDG_CONFIG_HOME` wins wherever it is set, on every platform: it is an
    explicit instruction, and a Cygwin or MSYS2 session that sets it means it.

    Failing that, the answer is per-platform. `%APPDATA%` is where a Windows
    program's own configuration belongs -- it is the directory Windows backs
    up and roams -- and `~/.config` is neither conventional nor discoverable
    there, since `~` on Windows is the profile root a user sees in Explorer
    rather than a place for dotfiles. Everywhere else it is `~/.config`, which
    is what XDG specifies as the default and what this has always been.
    """
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg)
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata)
    return Path.home() / ".config"


def config_paths() -> list[Path]:
    """The configuration files that would be read, most general first.

    Two places on Linux and the BSDs -- `$XDG_CONFIG_HOME` (or `~/.config`),
    then a dotfile in the home directory -- and the same two on Windows with
    `%APPDATA%` standing in for the first. The dotfile stays on every
    platform: it costs one `is_file()` and it is what somebody moving a
    checkout between machines will already have.
    """
    return [
        _config_home() / "pyguitest-recorder" / "config.toml",
        Path.home() / ".pyguitest-recorder.toml",
    ]


def load_settings(path: str | Path | None = None) -> tuple[Settings, Path | None]:
    """Load settings from `path`, or the first configuration file that exists.

    Returns the settings and the file they came from, which is None when no
    file was found -- the caller reports that in `--debug` output so "my
    config is being ignored" is answerable without guessing.
    """
    candidates = [Path(path)] if path is not None else config_paths()
    for candidate in candidates:
        if candidate.is_file():
            return _read(candidate), candidate
    if path is not None:
        raise ConfigError(f"no such configuration file: {path}")
    return Settings(), None


def _read(path: Path) -> Settings:
    """Parse one TOML file into Settings, rejecting unknown keys.

    Every table in the file is flattened, whatever it is called: a section is
    grouping for whoever reads the file, and the keys are what mean anything.
    Reading only a fixed list of section names was quietly wrong -- a block
    under any other heading contributed nothing at all, so a file could be
    half-ignored in silence, with no error and nothing to say why. An unknown
    *key* is still refused, by name, in whatever section it appears.
    """
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    flat: dict[str, Any] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    known = {f.name for f in fields(Settings)}
    unknown = sorted(set(flat) - known)
    if unknown:
        raise ConfigError(
            f"{path}: unknown setting(s) {', '.join(unknown)}; "
            f"known settings are {', '.join(sorted(known))}"
        )
    return Settings(**flat)
