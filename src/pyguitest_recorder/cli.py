"""The command-line entry point.

Three modes, because a recorder that can only record is hard to trust:
`--doctor` says whether this machine can record at all and why not, the
default records, and `--regenerate` re-renders a saved recording without
touching the desktop. The last is what makes the generator profile useful --
a recording made today can be re-rendered against a later pyguitest without
recording it again.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import math
import os
import re
import signal
import stat
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from types import FrameType
from typing import Any

from . import __version__
from .analyzer import SyncOptions, infer_synchronization
from .backends.base import CaptureUnavailable
from .config import ConfigError, Settings, config_paths, load_settings
from .generator import (
    PROFILE,
    GeneratorOptions,
    TargetingReport,
    generate_with_targeting,
    validate,
)
from .model import (
    Assertion,
    Event,
    HotKey,
    KeyStroke,
    MouseMove,
    Origin,
    Pause,
    Recording,
    TextInput,
    describe_assertion,
    excluded,
)
from .platforms import is_windows, plain_name
from .recorder import (
    ContextReport,
    Recorder,
    choose_backend,
    describe_environment,
    probe_context,
    scoped_environment,
)

__all__ = ["main", "build_parser"]


def _parse_indices(value: str) -> frozenset[int]:
    """Parse `--drop`'s comma-separated index list, e.g. "3,7,12"."""
    try:
        return frozenset(int(piece) for piece in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"--drop wants comma-separated indices, e.g. 3,7,12 (got {value!r})"
        ) from exc


def _trim_seconds(value: str) -> float:
    """Parse `--from`/`--to`, refusing a value no trim can act on.

    Plain `type=float` took `inf` and `nan` as readily as a number, and both
    silently dropped every event -- a trim window with `nan` at an end includes
    nothing, and `inf` is past the end of any recording. A negative offset is
    meaningless too: seconds-into-the-recording counts up from zero. The
    `from <= to` ordering needs both values and is checked once they are known,
    in `_validate_trim`.
    """
    try:
        seconds = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"--from/--to want a number of seconds (got {value!r})"
        ) from exc
    if not math.isfinite(seconds) or seconds < 0:
        raise argparse.ArgumentTypeError(
            f"--from/--to want a finite, non-negative number of seconds (got {value!r})"
        )
    return seconds


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser."""
    parser = argparse.ArgumentParser(
        prog="pyguitest-recorder",
        description="Record GUI activity and generate a pyguitest script.",
        # The three modes are in the module docstring and nowhere a user
        # looks: two of them are flags rather than subcommands, so `--help`
        # lists `--doctor` and `--regenerate` among forty options with no
        # statement that recording is what happens when you name neither --
        # which leaves the tool's whole purpose discoverable by running it.
        epilog=(
            "No subcommands: with no flag it records, --regenerate re-renders "
            "a saved recording without touching the desktop, and --doctor "
            "says whether this machine can record at all."
        ),
    )
    parser.add_argument("--version", action="version", version=_version_string())

    capture = parser.add_argument_group("capture")
    capture.add_argument(
        "--backend",
        choices=("auto", "xrecord", "win32", "macos", "wayland"),
        default=None,
        help="capture backend to use (default: auto, which picks the "
        "platform's own); central to the SSH/Wayland workflow, where "
        '"wayland" selects the evdev backend against a native Wayland session',
    )
    capture.add_argument(
        "--display",
        help="X display to record (default: $DISPLAY); xrecord only, ignored "
        "by the win32 and macos backends and refused by the wayland backend, "
        "which has no display to choose",
    )
    capture.add_argument(
        "--screen",
        type=int,
        help="screen number (default: 0); an opaque tag carried through to "
        "each event on every backend, not a monitor index on any of them",
    )
    capture.add_argument(
        "--stop-key",
        metavar="KEY",
        help="key that ends the recording, e.g. Escape or ctrl+Escape"
        " (default: Escape)",
    )
    capture.add_argument(
        "--stop-presses",
        dest="stop_key_presses",
        type=int,
        metavar="N",
        help="how many stop-key presses in a row end the recording (default: 2,"
        " since a single Escape belongs to the application)",
    )
    capture.add_argument(
        "--check-key",
        metavar="KEY",
        help="key that records a check on whatever the pointer is over,"
        " e.g. ctrl+F9 (default: ctrl+1)",
    )
    capture.add_argument(
        "--no-checks",
        dest="check_key",
        action="store_const",
        const="",
        help="record no checks; the check key types into the application instead",
    )
    capture.add_argument(
        "--no-check-feedback",
        dest="announce_checks",
        action="store_false",
        default=None,
        help="don't print each check to the terminal as it is recorded",
    )
    capture.add_argument(
        "--record-motion",
        action="store_true",
        default=None,
        help="record every pointer movement, for when the path itself matters;"
        " places the pointer rests are recorded as hovers without this",
    )
    capture.add_argument(
        "--no-window-context",
        dest="window_context",
        action="store_false",
        default=None,
        help="do not open a pyguitest session to identify windows",
    )
    capture.add_argument(
        "--no-element-context",
        dest="element_context",
        action="store_false",
        default=None,
        help="do not resolve clicks to accessible elements",
    )

    output = parser.add_argument_group("output")
    output.add_argument("-o", "--output", metavar="FILE.py", help="generated script")
    output.add_argument(
        "--save-session",
        metavar="FILE.json",
        help="also save the recording itself, beside the script: when"
        " recording, the session as captured; under --regenerate, the"
        " re-rendered recording with any --from/--to/--drop applied, written"
        " to a path that must differ from the input -- the recording"
        " --regenerate read is never overwritten",
    )
    output.add_argument(
        "--regenerate",
        metavar="FILE.json",
        help="re-render a saved recording and exit, without recording anything",
    )
    output.add_argument(
        "--from",
        dest="trim_from",
        type=_trim_seconds,
        metavar="SECONDS",
        help="drop every event before this many seconds into the recording"
        " -- works with --regenerate, or right after recording",
    )
    output.add_argument(
        "--to",
        dest="trim_to",
        type=_trim_seconds,
        metavar="SECONDS",
        help="drop every event at or after this many seconds into the recording",
    )
    output.add_argument(
        "--drop",
        type=_parse_indices,
        metavar="N[,N...]",
        help="drop events by their 0-based index in the recording, e.g. 3,7,12"
        " -- indices are into the original recording, applied before --from/--to",
    )
    output.add_argument("--config", metavar="FILE", help="configuration file to use")

    render = parser.add_argument_group("generation")
    render.add_argument(
        "--require-version",
        dest="require_version",
        action="store_true",
        default=None,
        help="open the script with gui.require_version(...) naming the"
        " pyguitest line it was generated against -- for scripts that travel"
        " to machines that may run an older pyguitest; off by default",
    )
    render.add_argument(
        "--absolute-coordinates",
        dest="locators",
        action="store_const",
        const="absolute",
        default=None,
        help="always emit screen coordinates, never elements or window offsets",
    )
    render.add_argument(
        "--relative-coordinates",
        dest="locators",
        action="store_const",
        const="relative",
        help="prefer window-relative coordinates over accessible elements",
    )
    render.add_argument(
        "--natural-motion",
        dest="motion",
        action="store_const",
        const="natural",
        default=None,
        help="shape each pointer move with pyguitest's natural motion, so the "
        "pointer is genuinely on the way rather than only arriving",
    )
    render.add_argument(
        "--recorded-motion",
        dest="motion",
        action="store_const",
        const="recorded",
        help="as --natural-motion, and carry the recorded route too, as via= "
        "waypoints thinned to the corners it turned on",
    )
    render.add_argument(
        "--verbatim-motion",
        dest="motion",
        action="store_const",
        const="verbatim",
        help="every recorded position, with the wait that preceded it: the "
        "recorded timing as well as the route, in a much longer script",
    )
    render.add_argument(
        "--teleport-motion",
        dest="motion",
        action="store_const",
        const="teleport",
        help="the default: gui.move_mouse(), exactly as recorded",
    )
    render.add_argument(
        "--max-waypoints",
        type=int,
        default=None,
        metavar="N",
        help="cap on via points under --recorded-motion (32); 0 or less for no cap",
    )
    render.add_argument(
        "--click-via",
        dest="click_via",
        choices=("auto", "pointer", "action"),
        default=None,
        metavar="ROUTE",
        help='how a named element\'s click is emitted: "auto" (Element.click(), '
        'pyguitest\'s own ladder -- the default), "pointer" (via="pointer", '
        'the user pathway the recording actually captured), or "action" '
        '(via="action", the accessible action only)',
    )
    render.add_argument(
        "--event-delay",
        type=float,
        default=None,
        metavar="SECONDS",
        help="pace the generated script's input with this pause after each "
        "pointer and key event (0.15 for a script that drives either, nothing "
        "for one that does not); 0 asks for pyguitest's unpaced default, which "
        "can lose a click or a key silently",
    )
    render.add_argument(
        "--max-timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help="ceiling on one inferred wait (300); a wait returns as soon as "
        "its condition holds, so this only costs a wait that was going to "
        "expire anyway",
    )
    render.add_argument(
        "--timeout-factor",
        type=float,
        default=None,
        metavar="X",
        help="multiply an observed pause by X before rounding it up to a "
        "timeout, instead of reading it literally (1); raises tolerance for "
        "a slower replay machine at the cost of the header's rounding claim, "
        "which it then states honestly as a multiplier instead",
    )
    render.add_argument(
        "--no-sync-inference",
        dest="sync_inference",
        action="store_false",
        default=None,
        help="keep every pause as a sleep instead of working out what it waited for",
    )
    render.add_argument(
        "--no-idle-inference",
        dest="infer_idle",
        action="store_false",
        default=None,
        help="never turn an unexplained pause into wait_for_idle (needs WINDOW_PID)",
    )
    render.add_argument(
        "--no-header",
        dest="include_header",
        action="store_false",
        default=None,
        help="omit the docstring naming the versions and desktop recorded on",
    )
    render.add_argument(
        "--header",
        metavar="TEXT",
        help="open the generated file with text of your own, above that"
        " docstring; a licence or a ticket number, say",
    )
    render.add_argument(
        "--no-comments",
        dest="comments",
        action="store_false",
        default=None,
        help="omit explanatory comments from the generated script",
    )
    render.add_argument(
        "--suppress-keymap-warning",
        action="store_true",
        default=None,
        help="silence uinput's keyboard-layout caveat at replay (real signal"
        " the first time, noise on repeat runs)",
    )
    render.add_argument(
        "--suppress-atspi-chatter",
        action="store_true",
        default=None,
        help="silence GLib's unrelated AT-SPI/dbind log noise at replay"
        " (a process-wide log handler, so off by default)",
    )

    privacy = parser.add_argument_group("privacy")
    privacy.add_argument(
        "--sensitive",
        action="store_true",
        default=None,
        help="treat all typed text as secret; keep it out of the generated"
        " script (a saved session still carries it -- see --save-session,"
        " and --no-redact writes it into the script as a literal)",
    )
    privacy.add_argument(
        "--no-redact",
        dest="redact_sensitive",
        action="store_false",
        default=None,
        help="write text from password fields into the script as a literal",
    )
    privacy.add_argument(
        "--record-raw",
        action="store_true",
        default=None,
        help="keep the raw event stream for diagnostics (includes keystrokes)",
    )
    privacy.add_argument(
        "--exclude-window",
        dest="exclude_windows",
        action="append",
        default=None,
        metavar="PATTERN",
        help="leave out every event in windows whose title or app_id matches"
        " this case-insensitive glob (e.g. '*Bitwarden*'); repeatable, and"
        " added to any exclude_windows the config file lists",
    )

    parser.add_argument(
        "--doctor",
        action="store_true",
        help="report whether this session can be recorded, and exit",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        default=None,
        help="print, before anything runs, which configuration file won and"
        " every setting actually in force -- the answer to 'my config is"
        " being ignored'",
    )
    return parser


def _resolved_settings(args: argparse.Namespace) -> tuple[Settings, Path | None]:
    """The settings this run uses -- config file, then the command line over it.

    Raises `ConfigError` for a command line that cannot mean what it says,
    before a config file is read or a mode is chosen.
    """
    if args.regenerate == "":
        # Given but empty -- an unset shell variable, usually. Every mode
        # test in `main` asks truthiness, so this read as "no --regenerate"
        # and the run fell through to the default mode: a command written
        # to re-render a file began capturing every keystroke on the
        # desktop instead. Refused before anything else is looked at.
        raise ConfigError(
            "--regenerate was given an empty path; name the recording to "
            "re-render (nothing was recorded)"
        )
    settings, source = load_settings(args.config)
    overrides = _overrides(args)
    if args.exclude_windows:
        # Added to the config file's list, where every other flag
        # replaces its setting. An exclusion is a standing promise: a
        # config that keeps the password manager out of every recording
        # must not stop doing so because one run also named a second
        # window, which is what replacing the list did -- silently, and
        # in the direction that records more than was asked for.
        overrides["exclude_windows"] = list(
            dict.fromkeys((*settings.exclude_windows, *args.exclude_windows))
        )
    if args.regenerate and not args.record_raw:
        # A capture setting. Left standing from a configuration file it made
        # `--regenerate --to` impossible: a trim is refused beside a raw stream
        # it cannot trim, and no flag turns the setting off.
        overrides["record_raw"] = False
    return settings.merged(**overrides), source


def main(argv: list[str] | None = None) -> int:
    """Run the recorder. Returns the process exit status."""
    _tolerate_unencodable_output()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        settings, source = _resolved_settings(args)
        _validate_trim(settings, args.trim_from, args.trim_to, args.drop)
        if not args.regenerate:
            # Only a run that captures can be asked to capture motion; a
            # regenerate is answered from the recording instead, in `_emit`.
            settings.validate_motion_for_capture()
        if not args.doctor:
            # `session_file` is checked where one will actually be written:
            # always on the capture path, and on the regenerate path only
            # when `--save-session` asked for a copy -- a config file's
            # `session_file` does not make a regenerate write one (see
            # `_regenerate`), so checking it there refused a run whose
            # script path was fine.
            _validate_writable_outputs(
                settings,
                session_file=not args.regenerate or args.save_session is not None,
            )
        if args.save_session == "":
            # Given but empty -- an unset shell variable, usually. The flag
            # is gated on `is not None` while every consumer tests
            # truthiness, so this would pass each refusal and then silently
            # write nothing: the run exits 0 and the session the caller
            # asked to persist lands nowhere.
            raise ConfigError(
                "--save-session was given an empty path and would write no "
                "session file; name a path"
            )
        if args.regenerate:
            if args.save_session is not None:
                _refuse_saving_over_the_input(args.regenerate, args.save_session)
            _refuse_a_script_over_the_input(args.regenerate, settings.output)
    except ConfigError as exc:
        _say(
            f"pyguitest-recorder: {exc}",
        )
        return 2
    if settings.debug:
        _report_settings(settings, source)
    if args.doctor:
        return _doctor(settings)
    try:
        if args.regenerate:
            return _regenerate(
                args.regenerate,
                settings,
                args.trim_from,
                args.trim_to,
                args.drop,
                save_session=args.save_session is not None,
            )
        return _record(settings, args.trim_from, args.trim_to, args.drop)
    except ValueError as exc:
        _say(
            f"pyguitest-recorder: {exc}",
        )
        return 2


def _overrides(args: argparse.Namespace) -> dict[str, object]:
    """The settings the command line actually set, ignoring the rest."""
    names = (
        "backend",
        "display",
        "screen",
        "stop_key",
        "stop_key_presses",
        "check_key",
        "announce_checks",
        "record_motion",
        "window_context",
        "element_context",
        "output",
        "session_file",
        "locators",
        "motion",
        "click_via",
        "event_delay",
        "max_waypoints",
        "max_timeout",
        "timeout_factor",
        "comments",
        "require_version",
        "include_header",
        "header",
        "suppress_keymap_warning",
        "suppress_atspi_chatter",
        "sync_inference",
        "infer_idle",
        "sensitive",
        "redact_sensitive",
        "record_raw",
        "exclude_windows",
        "debug",
    )
    values = {name: getattr(args, name, None) for name in names}
    values["session_file"] = args.save_session
    return values


def _writable_path_problem(value: str, flag: str) -> str | None:
    """Why this path cannot be written, or None if it probably can.

    Checked rather than assumed, and as close to the real write as a check can
    get without performing it: the directory has to exist, be a directory, and
    be writable. `_write_script` and `Recording.save` both write through a
    temporary file in that directory and `os.replace` it into place, so
    directory permission is the one that decides -- and the *file's* own mode
    is deliberately not consulted. A rename over a read-only file succeeds
    (replacing needs write and execute on the directory, nothing on the
    target), so refusing `--output report.py` because report.py is mode 0444
    aborted a run before capture that would have written perfectly well.

    The path is resolved first, exactly as both writers resolve it before they
    write. `os.replace` replaces the *link*, which is why they do; checking
    the unresolved parent therefore asked about the wrong directory -- with
    `--output latest.py` pointing at a read-only mount, this passed and the
    write then failed after the whole interaction had been recorded, which is
    the one failure the check exists to prevent.

    Advisory by nature -- the mode can change between here and the write, and
    on Windows `os.access` reports little about ACLs -- so this exists to
    catch the ordinary mistakes (a typo'd directory, a read-only mount, a
    path under a root-owned tree) rather than to make the write infallible.
    """
    path = Path(value)
    with contextlib.suppress(OSError, RuntimeError):
        # Suppressed the way `_write_script` suppresses it: a symlink loop or
        # an unreadable path leaves the original spelling to fail on its own
        # terms rather than turning a resolve error into a refusal here.
        path = path.resolve()
    parent = path.parent
    if not parent.exists():
        return f"{flag} {value!r}: the directory {str(parent)!r} does not exist"
    if not parent.is_dir():
        return f"{flag} {value!r}: {str(parent)!r} is not a directory"
    if not os.access(parent, os.W_OK):
        return f"{flag} {value!r}: the directory {str(parent)!r} is not writable"
    if path.is_dir():
        return f"{flag} {value!r} is a directory, not a file"
    return None


def _validate_writable_outputs(
    settings: Settings, *, session_file: bool = True
) -> None:
    """Refuse an unwritable output or session path before a recording starts.

    Neither path is touched until `_emit`, at the very end -- which for a
    recording means after the whole interaction. So a read-only mount, a
    typo'd directory or a quota surfaced as a `PermissionError` traceback with
    every captured event already discarded: nothing is written until the end,
    and there was nothing left to retry with. `--save-session` is the one the
    docs tell everyone to pass, which made it the likeliest to be aimed at a
    share that could not take it.

    Only two of the three write paths were covered before, and only by the
    writers themselves catching `FileNotFoundError`/`NotADirectoryError` --
    so a missing directory got a clean message while a read-only one did not.
    Raised as `ConfigError` to join `_validate_trim`'s refusals: one line,
    before anything is captured, for the same stated reason.

    `session_file=False` on a regenerate with no `--save-session`, because
    that run writes no session file -- checking it there refused a regenerate
    whose script destination was perfectly writable. With the flag given, a
    regenerate writes one exactly as a recording does, so the check applies.

    One path given for both is refused here too: the session is written first
    and the script second, so the script would replace the recording it was
    made from while the run reported both as written.
    """
    destinations = [(settings.output, "--output")]
    if session_file:
        destinations.append((settings.session_file, "--save-session"))
    for value, flag in destinations:
        if not value:
            continue
        problem = _writable_path_problem(value, flag)
        if problem is not None:
            raise ConfigError(problem)
    if (
        session_file
        and settings.output
        and settings.session_file
        and _is_same_file(settings.output, settings.session_file)
    ):
        raise ConfigError(
            f"--output {settings.output!r} and --save-session "
            f"{settings.session_file!r} are the same file; the script would "
            "replace the recording it was made from, so name two paths"
        )


def _is_same_file(first: str, second: str) -> bool:
    """Whether two paths name one file, however each is spelled.

    Resolved paths first, since either file may not exist yet: that settles
    a relative path beside an absolute one and a symlink beside its target.
    Then the file system's own answer where both do exist, which is the only
    thing that knows `session.json` and `SESSION.json` are one file on a
    case-insensitive volume -- the macOS default -- where `realpath` keeps
    each spelling as it was typed.
    """
    resolved = [os.path.normcase(os.path.realpath(path)) for path in (first, second)]
    if resolved[0] == resolved[1]:
        return True
    # POSIX `normcase` is the identity, so the compare above only folds case
    # on Windows, and `samefile` below can answer only where both files
    # already exist -- a first run writing both leaves nothing to ask the
    # volume about. On macOS, whose default APFS is case-insensitive, two
    # case-variant spellings are therefore treated as one file outright: the
    # false refusal on a case-sensitive Mac volume costs renaming a path,
    # where the false pass wrote the session and then `os.replace`d the
    # script onto the same inode under the other spelling -- destroying the
    # just-captured recording while reporting both files written.
    if sys.platform == "darwin" and resolved[0].lower() == resolved[1].lower():
        return True
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def _refuse_a_script_over_the_input(input_path: str, output: str | None) -> None:
    """Refuse `--output` aimed at the recording `--regenerate` reads.

    The same loss as `_refuse_saving_over_the_input` guards against, and a
    worse one: the only copy of the recording would become a Python file.
    """
    if output and _is_same_file(output, input_path):
        raise ConfigError(
            f"--output {output!r} is the recording --regenerate is reading; "
            "the script would replace it, so name another path"
        )


def _refuse_saving_over_the_input(input_path: str, destination: str) -> None:
    """Refuse `--save-session` aimed at the recording `--regenerate` reads.

    An already-captured recording cannot be scrubbed in place -- that is the
    deliberate refusal `_emit`'s docstring has always carried, and honoring
    `--save-session` under `--regenerate` must not quietly become the way
    around it: a trim that misfired (the wrong `--to`, a `--drop` index off
    by one) would have destroyed the only copy of the session it was
    refining. Writing the trimmed recording to a *fresh* path keeps both.

    Compared as files (`_is_same_file`) rather than as strings, because the
    spellings that matter most are not equal as text -- `Recording.save`
    resolves its destination before writing, so a `latest.json` symlink
    pointing at the input would have overwritten it while naming something
    else. Raised as `ConfigError` to join the other before-anything-runs
    refusals: one line, exit 2, nothing read or written yet.
    """
    if _is_same_file(destination, input_path):
        raise ConfigError(
            f"--save-session {destination!r} is the recording --regenerate is "
            "reading; a recording is never scrubbed in place, so the trimmed "
            "copy must go to a fresh path -- name one and the input stays as "
            "the untouched original"
        )


def _validate_trim(
    settings: Settings,
    trim_from: float | None,
    trim_to: float | None,
    drop: frozenset[int] | None,
) -> None:
    """Refuse a trim request this recorder cannot honour, before anything runs.

    Two refusals, raised as `ConfigError` so `main()` reports them the way it
    reports a bad setting -- a one-line refusal before any session is written,
    not a traceback part-way through.

    `record_raw` with a trim is refused for the same reason `exclude_windows`
    and `sensitive` are refused with it in `settings.py`: a trim drops events
    from the script, but the raw stream is a parallel capture that a trim does
    not touch (its stamps are monotonic ticks while `--from`/`--to` are
    seconds-since-start, so they cannot even be lined up), so a saved session
    would keep in the clear exactly the keystrokes the trim was meant to
    remove -- scrubbed-looking and nothing of the kind. `--drop` is included:
    it drops events too and leaves raw just as whole.

    `--from` above `--to` is an empty window that silently drops every event;
    refused here with both values in hand (the per-value `_trim_seconds` check
    cannot see the pair). `from == to` is left to the drop-everything notice in
    `_emit`, since a one-instant window is a degenerate request rather than a
    contradictory one.
    """
    trimming = trim_from is not None or trim_to is not None or bool(drop)
    if settings.record_raw and trimming:
        raise ConfigError(
            "record_raw cannot be combined with a trim (--from/--to/--drop): a "
            "trim drops events from the script but not from the raw stream, "
            "which cannot be trimmed to match, so a saved session would keep in "
            "the clear exactly what the trim removed -- drop one of the two"
        )
    if trim_from is not None and trim_to is not None and trim_from > trim_to:
        raise ConfigError(
            f"--from ({trim_from:g}) is after --to ({trim_to:g}); that window "
            "is empty and would drop every event"
        )


def _sync_options(settings: Settings) -> SyncOptions:
    """Translate settings into the analyzer's inference switches."""
    return SyncOptions(
        enabled=settings.sync_inference,
        idle=settings.infer_idle,
        min_timeout=settings.default_timeout,
        max_timeout=settings.max_timeout,
        factor=settings.timeout_factor,
    )


def _generator_options(settings: Settings) -> GeneratorOptions:
    """Translate settings into generator options.

    The cap and factor are asked of `_sync_options`, which is these same
    settings read by the rules the analyzer will read them by -- so the
    header's `Timeouts:` line names the ceiling and multiplier the waits in
    the file were actually held to rather than the generator's own defaults.
    """
    sync = _sync_options(settings)
    return GeneratorOptions(
        locators=settings.locators,
        motion=settings.motion,
        click_via=settings.click_via,
        event_delay=settings.event_delay,
        max_waypoints=settings.max_waypoints,
        comments=settings.comments,
        capability_preamble=settings.capability_preamble,
        require_version=settings.require_version,
        function_name=settings.function_name,
        default_timeout=settings.default_timeout,
        max_timeout=sync.max_timeout,
        factor=sync.factor,
        redact_sensitive=settings.redact_sensitive,
        sensitive=settings.sensitive,
        format_output=settings.format_output,
        include_header=settings.include_header,
        header=settings.header,
        suppress_keymap_warning=settings.suppress_keymap_warning,
        suppress_atspi_chatter=settings.suppress_atspi_chatter,
    )


@contextlib.contextmanager
def _interrupt_on_termination(recorder: Any = None) -> Iterator[None]:
    """Let `kill`, a closed terminal and Ctrl-Break end a recording like Ctrl-C.

    Python's default for SIGTERM and SIGHUP is to end the process on the spot,
    so a recording stopped that way -- a `kill`, a CI step's timeout, an SSH
    session dropping, a terminal window closed -- lost everything captured so
    far, where Ctrl-C keeps it. Raising `KeyboardInterrupt` from the handler
    sends these down the path Ctrl-C already takes: collect the tail, write
    the script. Only the main thread can install handlers, so anywhere else
    this changes nothing; the previous handlers are put back on the way out.

    SIGINT is included only where it is *ignored*. A shell starts a background
    job (`pyguitest-recorder -o x.py &`, `nohup`, a CI step) with SIGINT set to
    ignore, Python honours that by not installing its own handler, and so
    `kill -INT` -- the documented way to stop a recording -- did nothing at all,
    silently: found when a test harness spawned recorders that never stopped.
    Where SIGINT is not ignored Python's default already raises
    `KeyboardInterrupt`, so nothing is replaced.

    **Where the recorder says its interrupts must be cooperative** (X11, see
    `Recorder.cooperative_interrupts`) nothing is raised at all. An exception
    landing in the middle of a python-xlib request leaves that connection
    believing another thread is still receiving, and the tail collection that
    follows hangs on it -- found as a recording that would not stop 90 seconds
    after SIGTERM, and reproduced without the recorder. The first signal stops
    capture from a helper thread, exactly as the stop key does, so `run`
    finishes its backlog and returns; a second gives up on what is left. SIGINT
    is then taken over whether or not it was ignored, since Python's own Ctrl-C
    is the same asynchronous exception.
    """
    names = ("SIGTERM", "SIGHUP", "SIGBREAK", "SIGINT")
    previous: dict[int, Any] = {}
    cooperative = bool(getattr(recorder, "cooperative_interrupts", False))
    received = [0]

    def interrupt(_signum: int, _frame: FrameType | None) -> None:
        if not cooperative:
            raise KeyboardInterrupt
        received[0] += 1
        if received[0] == 1:
            threading.Thread(
                target=recorder.stop, name="stop-on-signal", daemon=True
            ).start()
        else:
            recorder.abandon_tail()

    for name in names:
        number = getattr(signal, name, None)
        if number is None:
            continue
        if (
            name == "SIGINT"
            and not cooperative
            and signal.getsignal(number) is not signal.SIG_IGN
        ):
            continue
        try:
            previous[number] = signal.signal(number, interrupt)
        except (ValueError, OSError):
            continue
    try:
        yield
    finally:
        for number, handler in previous.items():
            with contextlib.suppress(ValueError, OSError):
                signal.signal(number, handler)


def _as_secret_as_asked(settings: Settings, assertion: Assertion) -> Assertion:
    """`assertion`, marked sensitive if `--sensitive` says every run is.

    `describe_assertion` reads the event's own flag and nothing else, which is
    the normalizer's answer about the field the text went into. `--sensitive`
    is the caller overriding that for the whole run, and it has to mean the
    same thing in both places the description is printed: the generator
    applies it (`PythonGenerator._described`) and this is the live console's
    half. Without it, `--sensitive` withheld the value from the file and then
    echoed it to the terminal as the check was recorded -- the terminal being
    the one place a reader is certainly looking.
    """
    if settings.sensitive and not assertion.sensitive:
        return dataclasses.replace(assertion, sensitive=True)
    return assertion


def _record(
    settings: Settings,
    trim_from: float | None = None,
    trim_to: float | None = None,
    drop: frozenset[int] | None = None,
) -> int:
    """Record until the stop key or Ctrl-C, then generate."""
    try:
        recorder = Recorder(settings=settings)
        recorder.on_stop_progress = lambda got, needed: _say(
            _stop_progress_message(settings, got, needed),
        )
        if settings.announce_checks:

            def announce(assertion: Assertion) -> None:
                shown = describe_assertion(_as_secret_as_asked(settings, assertion))
                _say(
                    f"Check: {shown}",
                )

            recorder.on_check = announce
        # Nothing else can explain a stop key that appears to do nothing: the
        # presses are in the queue behind the backlog, so saying how far behind
        # the recorder is says why the key has not been answered yet.
        recorder.on_lag = lambda behind: _say(
            f"note: the recorder is {behind:.1f}s behind live input. It is "
            "still recording, but it can only end once it has worked through "
            "that backlog: the stop key and Ctrl-C both wait for it, and "
            "Ctrl-C a second time gives up on whatever is still queued.",
        )
        recorder.start()
    except CaptureUnavailable as exc:
        _say(
            f"pyguitest-recorder: {exc}",
        )
        return 1
    # What the session could not open is known the moment it starts. Left to
    # `_summarize`, a recording made without element context (every click a bare
    # coordinate) says so only once it is over, after the whole interaction has
    # been performed for nothing.
    for note in recorder.recording.environment.notes:
        _say(
            f"note: {note}",
        )
    _say(
        f"Recording. {_stop_hint(settings)} to stop.",
    )
    if settings.check_key:
        _say(
            f"Point at something and press {settings.check_key} to check it.",
        )
    _say(
        "Everything you type is captured, including from other windows.",
    )
    try:
        with _interrupt_on_termination(recorder), _elapsed_reminders(settings):
            recording = recorder.run()
    finally:
        recorder.stop()
    if recorder.unstopped_presses:
        # Pressing the stop key once when two are needed does nothing visible,
        # so the natural next move is to press it again -- and the first press
        # is by then a keystroke in the script. Handing it on is the right
        # default, but it is worth saying out loud the once.
        presses = recorder.unstopped_presses
        _say(
            f"note: {presses} {settings.stop_key} press"
            f"{'es were' if presses > 1 else ' was'} recorded as "
            f"{'keystrokes' if presses > 1 else 'a keystroke'}, not as a stop. "
            f"Stopping takes {settings.stop_key_presses} within "
            f"{settings.stop_key_interval:g}s; delete "
            f"{'them' if presses > 1 else 'it'} if that was a missed attempt.",
        )
    with _finishing():
        return _emit(
            recording,
            settings,
            trim_from=trim_from,
            trim_to=trim_to,
            drop=drop,
            # The recording has already been made: a bad `--drop` index must not
            # be allowed to refuse the run and take it with it. See `_emit`.
            strict_drop=False,
        )


def _regenerate(
    path: str,
    settings: Settings,
    trim_from: float | None = None,
    trim_to: float | None = None,
    drop: frozenset[int] | None = None,
    *,
    save_session: bool = False,
) -> int:
    """Re-render a saved recording without touching the desktop.

    `save_session` is True only when `--save-session` was given on the
    command line, never from a config file's `session_file`: that key means
    "save every recording I make" on the capture path, and letting it reach
    this one would have every regenerate silently rewrite whatever file it
    names -- a trim of one recording clobbering the saved copy of another.
    The flag wins the merge in `_overrides`, so when it was given,
    `settings.session_file` is its value and `_emit` writes there; `main`
    has already refused a destination that is the input itself
    (`_refuse_saving_over_the_input`).

    This is what makes a trim *persistable* at all: `_emit` applies
    `--from`/`--to`/`--drop` ahead of both analysis and the save exactly so a
    recording is fixed once rather than re-trimmed on every future
    regenerate, and with no way to write the result the privacy-relevant
    tail this tool's own long-recording reminder says to trim stayed in the
    only session file forever.
    """
    try:
        recording = Recording.load(path)
    except (OSError, ValueError) as exc:
        _say(
            f"pyguitest-recorder: {exc}",
        )
        return 2
    return _emit(
        recording,
        settings,
        save_session=save_session,
        trim_from=trim_from,
        trim_to=trim_to,
        drop=drop,
    )


_ELAPSED_REMINDERS = (120.0, 300.0)
"""When to remind the user a recording is still running, in seconds.

Two reminders rather than a repeating ticker: the point is to interrupt the
case where someone has forgotten the recording is on, and a line every minute
would be scrolled past like any other. After the last one the interval below
repeats, because a recording that has run for an hour is the case this exists
for most.
"""

_ELAPSED_REPEAT = 300.0


@contextlib.contextmanager
def _elapsed_reminders(settings: Settings) -> Iterator[None]:
    """Say, while it is still running, how long a recording has been going.

    A recording left open keeps capturing everything, in plaintext, from every
    window -- the measured case is eight minutes that swallowed an unrelated
    editor window and the text typed into it. The record path printed its three
    opening lines and then went silent, so nothing between "Recording." and the
    end said how long it had been on, and the remedy (`--regenerate --to`)
    could only be reached after the fact by someone who already knew.

    A timer thread rather than a hook on the event loop, deliberately: the
    recording this matters for is the one nobody is attending, and an
    event-driven reminder says nothing during the silence that most deserves
    it. Daemon, and cancelled on the way out, so it can never hold the process
    open or print after the summary.
    """
    done = threading.Event()

    def tick() -> None:
        elapsed = 0.0
        for target in _ELAPSED_REMINDERS:
            if done.wait(target - elapsed):
                return
            elapsed = target
            _say_elapsed(elapsed, settings)
        while not done.wait(_ELAPSED_REPEAT):
            elapsed += _ELAPSED_REPEAT
            _say_elapsed(elapsed, settings)

    thread = threading.Thread(
        target=tick, name="pyguitest-recorder-elapsed", daemon=True
    )
    thread.start()
    try:
        yield
    finally:
        done.set()
        # Joined, not merely signalled. `done.set()` alone cannot stop a tick
        # that has already returned from `wait()` and is inside
        # `_say_elapsed`, so a recording stopped at that instant interleaved
        # "still recording -- 5 minutes so far" into the run summary printed
        # just after it. A bounded join rather than an open one: the thread
        # does nothing but one `print`, and the reminder is not worth hanging
        # a finished recording over if it somehow does not return.
        thread.join(timeout=2.0)


def _say_elapsed(elapsed: float, settings: Settings) -> None:
    """One elapsed-time reminder, naming the way out."""
    minutes = int(elapsed // 60)
    _say(
        f"note: still recording -- {minutes} minutes so far, capturing every "
        f"window. {_stop_hint(settings)} to stop; "
        "`--regenerate <session> --to <seconds>` trims a tail that was "
        "recorded by accident.",
    )


def _warn_motion_without_waypoints(recording: Recording, settings: Settings) -> None:
    """Say when a motion rendering has no recorded route in *this* recording.

    The regenerate-path counterpart to `validate_motion_for_capture`, and a
    better question than the one it asks: `record_motion` describes what a
    capture was told to do, while this reads what the recording actually
    holds. A session recorded with motion renders waypoints however the flag
    was spelled, and one recorded without them cannot, whatever
    `record_motion` says now.

    A note rather than a refusal, because the script is still correct -- every
    move renders as a teleport, exactly as `motion = "teleport"` would. What
    the reader needs to know is that the waypoints they asked for are not
    there, which is the one thing the silent version did not tell them.

    The way out depends on which run this is, so it is named conditionally.
    Telling someone to pass `--record-motion` when they are *holding* it --
    a capture that recorded no pointer movement at all, because the
    interaction was clicks on already-hovered controls -- names a flag
    already in effect and leaves them with no next step.

    What counts as a route is a *dwell-less* move, which is the generator's own
    rule: `_group_motion` folds runs of those into one drawn movement and never
    a move that is a rest (a hover carries a dwell and stands on its own). A
    test for any `MouseMove` at all was therefore satisfied by hovers, which
    are recorded by default -- so the warning stayed silent in exactly the
    common case it exists for: a session of clicks and rests, every move
    rendering as a teleport, under a `motion` setting that promised otherwise.
    """
    if settings.motion not in ("recorded", "verbatim"):
        return
    if any(
        isinstance(event, MouseMove) and not event.dwell for event in recording.events
    ):
        return
    remedy = (
        "This recording holds no pointer movement to draw a route from."
        if settings.record_motion
        else "A recording made with --record-motion carries the waypoints "
        "this setting draws from."
    )
    _say(
        f"note: motion = {settings.motion!r} has no route to render in this "
        "recording -- it holds no pointer motion, so every move renders as a "
        f"plain teleport. {remedy}",
    )


_RUN_CUT = (
    "the run of typing that began at {began:g}s crossed {flag} and was dropped "
    "whole, characters and all: a run is stored as one event stamped at its "
    "first character, with no record of when it ended, so the part on either "
    "side of the cut cannot be told apart. {why}"
)
"""What is said about a run of typing a trim could not cut exactly.

Names when the run began and which flag cut it, and never a character of what
it held -- nor how many there were: the point of dropping it is that the text
does not survive the trim, and a note quoting it, or counting it, would carry
it out by the other hand. See `_trimmed_events`.

`why` is `_RUN_CUT_TO` or `_RUN_CUT_FROM`, because the two flags drop the same
run for opposite reasons and one sentence cannot be honest about both.
"""

_RUN_CUT_TO = "A trim must not leave behind text that was typed past --to."
"""Why a straddling run goes under `--to`: it is a withholding.

The characters in question were typed after the cut, which is exactly what the
flag is advertised to remove, so losing the ones before it as well is the
cheaper of the two mistakes. See `_typing_ended_before`.
"""

_RUN_CUT_FROM = (
    "Dropping it also loses characters the window asked to keep, which is a "
    "loss rather than a withholding -- nothing on this side of the cut had to "
    "go, it simply cannot be placed."
)
"""Why a straddling run goes under `--from`: it is a loss, and says so.

The shared message used to give `--to`'s reason for both, so a `--from` note
told the reader a trim "must not leave behind text that was typed past it" --
the opposite of the truth there, where the text past the cut is the text they
asked for. The drop is the same and the reason is not.
"""


def _typing_ended_before(events: list[Event], index: int, cut: float) -> bool:
    """Whether the run of typing at `index` provably finished before `cut`.

    The session file stores a coalesced run stamped at its *first* character
    and nothing else: the normalizer knows when the run ended while it is
    still open (`_Typed.last`) and does not carry that onto the event, and the
    raw per-key stream that would answer it is refused outright alongside a
    trim (see `_validate_trim`). So the end has to be bounded from the
    recording's own shape instead of read.

    Any later event that is not a pointer rest does bound it. The normalizer
    flushes pending text before emitting a click, a key, a hotkey, a scroll, a
    check or a pause, so each of those is stamped at or after the last
    character of a run ahead of it in the list. A rest is the exception, and
    deliberately so -- typing does not end a hover, so a hover is emitted with
    the timestamp it *began* at, which can be before the typing it follows --
    so a rest proves nothing and is not read as proof.

    No such event inside the window means the run may have outlived the cut,
    and this answers False: the caller then drops it whole rather than keep
    characters it cannot place. That is pessimistic by design -- a run whose
    last character really was before the cut is dropped too, where the
    recording offers nothing to prove it -- because the cost of the two
    mistakes is not symmetric. Keeping text typed after the cut is the leak
    `--to` is advertised to prevent.
    """
    return any(
        not isinstance(later, MouseMove) and later.timestamp < cut
        for later in events[index + 1 :]
    )


def _say(line: str) -> None:
    """Print one line on stderr, if there is still anyone to read it.

    A recording outlives its terminal: closing the window ends the recording,
    and the first message after that used to raise -- before the script or the
    session file was written, which lost the recording to a status line.
    """
    with contextlib.suppress(OSError, ValueError):
        print(line, file=sys.stderr, flush=True)


@contextlib.contextmanager
def _finishing() -> Iterator[None]:
    """Let one more interrupt go by while a finished recording is written.

    Pressing Ctrl-C twice to stop is a habit, and the second one landed here,
    where the recording exists nowhere but in memory. It is answered with a
    line instead; a third one is meant, and ends the program.
    """
    previous: dict[int, Any] = {}
    seen = [0]

    def wait(_signum: int, _frame: FrameType | None) -> None:
        seen[0] += 1
        if seen[0] > 1:
            raise KeyboardInterrupt
        _say("writing the recording; interrupt again to lose it")

    for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
        number = getattr(signal, name, None)
        if number is not None:
            with contextlib.suppress(ValueError, OSError):
                previous[number] = signal.signal(number, wait)
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def _note(what: str) -> None:
    """Say something about the run on stderr, in the `note:` voice the rest uses.

    A function rather than a `print` inline because the trim passes it down as
    `warn`: the filter decides what had to be said, the caller decides where it
    goes, and a test can read the notes without reading the terminal.
    """
    _say(
        f"note: {what}",
    )


def _trimmed_events(
    events: list[Event],
    trim_from: float | None,
    trim_to: float | None,
    drop: frozenset[int] | None,
    exclude: tuple[str, ...] = (),
    *,
    strict_drop: bool = True,
    warn: Callable[[str], None] | None = None,
) -> list[Event]:
    """Keep only events inside [trim_from, trim_to), not in `drop`, not excluded.

    Two events are spans rather than instants, and a bound that compares one
    timestamp cuts both of them wrongly:

    - A run of typing is one coalesced `TextInput` stamped at its first
      character, so a run that began before `trim_to` compared as inside the
      window and kept every character typed after it -- the exact tail
      `--regenerate --to` is advertised to remove, left in the script in
      clear. It cannot be split (see `_typing_ended_before` for why the
      timing is not in the file at all), so a run that may have outlived the
      cut is dropped whole and said out loud. `trim_from` gets the same
      treatment where it has the same shape -- the run goes, and what went with
      it is named -- but not the same *reason*, which is why the note is
      assembled from `_RUN_CUT_TO` or `_RUN_CUT_FROM` rather than being one
      sentence: under `--to` the drop withholds text, and under `--from` it
      loses text the window asked to keep.
    - A pause's `seconds` is how long the recording waited there, so a pause
      straddling `trim_to` kept its whole wait and the script slept through
      time the trim removed. Its wait is clamped to the cut rather than
      dropped, since the part inside the window really was waited for.
      `trim_from` is the one place the symmetry stops: the surviving part of a
      pause the *start* of the window falls inside is a sleep at the very head
      of the script, which is the spurious leading sleep `_trimmed_recording`
      recomputes its delays to be rid of -- so that one is dropped, as it
      always was, rather than clamped back in.

    `drop` indexes the *original* list, before any of this runs -- so
    `--from 8 --drop 0` always means "the very first event", not "whatever
    is first among the survivors of --from", which would make the meaning
    of one flag depend on whether another happened to run first.

    An out-of-range index raises where the input survives the refusal, which
    is the `--regenerate` path: the session file is still on disk, so a
    recording that turned out to have fewer events than expected is worth
    noticing rather than trimming around quietly, and the run can be repeated
    with a better index. `strict_drop=False` is the capture path, where it
    cannot raise: the length of the event list is not knowable until the
    recording has ended, so a `--drop` given before it started is an ordinary
    mistake -- and raising there exited 2 with the script unwritten and the
    session unsaved, losing a recording that had already been performed to a
    number nobody could have got right. The index is reported and ignored
    instead; the valid ones in the same list still drop.

    `warn` is where a note about what this had to do goes -- an ignored index,
    a run of typing it could not trim exactly. None discards them, which suits
    a caller testing the filter rather than running it.

    `exclude` is `Settings.exclude_windows`, applied in this same pass rather
    than in a filter of its own precisely so `drop` keeps indexing the
    original list: a separate earlier pass would renumber the events the
    indices refer to. `Recorder._add` applies it at capture, which leaves a
    live run filtering twice over the same predicate -- idempotent, and worth
    it to make the `--regenerate` path honour the flag at all, where it was
    silently a no-op: a recording that caught a password manager's window
    rendered it into the script however the flag was spelled.
    """
    say = warn if warn is not None else _discard
    drop = _droppable(events, drop, strict_drop=strict_drop, warn=say)
    kept = []
    for index, event in enumerate(events):
        if drop and index in drop:
            continue
        if trim_from is not None and event.timestamp < trim_from:
            if _crosses_the_cut(events, index, trim_from):
                # Dropped by the bound already; what is said here is that the
                # drop took characters the window asked to keep with it -- a
                # loss, which is why the reason differs from --to's.
                say(
                    _RUN_CUT.format(
                        flag="--from", began=event.timestamp, why=_RUN_CUT_FROM
                    )
                )
            continue
        if trim_to is not None and event.timestamp >= trim_to:
            continue
        if excluded(event, exclude):
            continue
        if trim_to is not None:
            if _crosses_the_cut(events, index, trim_to):
                # The privacy rule: nothing typed at or after the cut may
                # survive it, and this run cannot be split, so it goes.
                say(
                    _RUN_CUT.format(flag="--to", began=event.timestamp, why=_RUN_CUT_TO)
                )
                continue
            clamped = _clamped_to(event, trim_to, say)
            if clamped is None:
                continue
            event = clamped
        kept.append(event)
    return kept


def _discard(what: str) -> None:
    """Say nothing. What `_trimmed_events` does with its notes given no `warn`."""


def _droppable(
    events: list[Event],
    drop: frozenset[int] | None,
    *,
    strict_drop: bool,
    warn: Callable[[str], None],
) -> frozenset[int] | None:
    """`drop` with the out-of-range indices answered for -- see `_trimmed_events`."""
    if not drop:
        return drop
    invalid = sorted(i for i in drop if i < 0 or i >= len(events))
    if not invalid:
        return drop
    trouble = (
        f"--drop index out of range for a {len(events)}-event "
        f"recording: {', '.join(map(str, invalid))}"
    )
    if strict_drop:
        raise ValueError(trouble)
    warn(
        f"{trouble} -- ignored, since the length of a recording is not knowable "
        "before it ends. The rest of the trim was applied and nothing else was "
        "lost."
    )
    return frozenset(drop - set(invalid))


def _crosses_the_cut(events: list[Event], index: int, cut: float) -> bool:
    """Whether the event at `index` is a run of typing a cut falls inside.

    True only for a run the recording cannot place on one side of `cut` --
    which is the case the caller drops whole. An empty run is nothing to cut.
    """
    event = events[index]
    if not isinstance(event, TextInput) or not event.text:
        return False
    return not _typing_ended_before(events, index, cut)


def _clamped_to(event: Event, cut: float, warn: Callable[[str], None]) -> Event | None:
    """`event` with a wait that ran past `cut` shortened to end there.

    Only a pause has a wait of its own to shorten. A pause is a span, so the
    cut falls *inside* it rather than before or after it: the part of the wait
    within the window was really waited for and is kept, and the rest goes,
    which is what trimming a tail means for a wait. Answered as a replacement
    rather than adjusted in place, because a filter must not rewrite the
    recording it was handed.

    None where the surviving wait rounds away to nothing, which the caller
    reads as "drop this event". `seconds` carries three decimal places, so a
    cut falling less than half a millisecond into a pause clamped it to `0.0`
    -- and `_emit_pause` renders a Pause unconditionally, so the script got
    `gui.wait(0.00)` beneath a comment explaining there was nothing to
    synchronize on. A wait that waits for nothing is not a shorter wait, it is
    no wait: dropping it says the same thing in no lines instead of two, and
    `_trimmed_recording` recomputes the delays afterwards, so nothing downstream
    depends on it having been there.
    """
    if not isinstance(event, Pause) or event.timestamp + event.seconds <= cut:
        return event
    waited = round(cut - event.timestamp, 3)
    if not waited:
        warn(
            f"the pause at {event.timestamp:g}s ran past --to {cut:g} with "
            "less than a millisecond of its wait inside the window, so it is "
            f"dropped rather than kept as a {waited:g}s wait that waits for "
            "nothing"
        )
        return None
    warn(
        f"the pause at {event.timestamp:g}s ran past --to {cut:g}, so the "
        f"script waits {waited:g}s there rather than the {event.seconds:g}s "
        "recorded"
    )
    return dataclasses.replace(event, seconds=waited)


def _trimmed_recording(
    recording: Recording,
    trim_from: float | None,
    trim_to: float | None,
    drop: frozenset[int] | None,
    exclude: tuple[str, ...] = (),
    *,
    strict_drop: bool = True,
    warn: Callable[[str], None] | None = None,
) -> Recording:
    """A copy of `recording` with the trim applied and its delays recomputed.

    The events kept by `_trimmed_events` carry whatever `delay` they had in the
    original list, which for the first survivor is the gap to a predecessor the
    trim just dropped -- a spurious leading sleep under `motion = "recorded"` or
    `"verbatim"`. Recomputed exactly as `Recording.from_dict` does after its own
    sort: each delay is the interval to the event now in front of it, and the
    first is zero.
    """
    # Copy each kept event before the delays are recomputed: `_trimmed_events`
    # hands back the *same* Event objects (a pause whose wait it clamped is the
    # one exception, and copying a copy costs nothing), and
    # `_fill_delay(force=True)` mutates `delay` in place, so without the copy
    # the recomputation would silently rewrite the delays on the original
    # recording's events too. The copy mirrors `from_dict`, which builds fresh
    # events.
    kept = [
        dataclasses.replace(event)
        for event in _trimmed_events(
            recording.events,
            trim_from,
            trim_to,
            drop,
            exclude,
            strict_drop=strict_drop,
            warn=warn,
        )
    ]
    trimmed = Recording(
        events=kept,
        environment=recording.environment,
        raw=recording.raw,
        started_at=recording.started_at,
    )
    for index in range(len(trimmed.events)):
        trimmed._fill_delay(index, force=True)
    return trimmed


def _mode_note(path: Path) -> str:
    """The mode clause a warning can append, or empty where it is not a fact.

    Read rather than asserted. The first version of the `--no-redact` warning
    stated "is mode 0600" as literal text, which made it a claim the code was
    not checking -- and under a bug that preserved a widened mode it printed
    0600 over a 0644 file, telling the user the opposite of the truth about a
    file holding their password. Windows has no POSIX mode to report, so it
    gets the warning without the clause rather than a number that means
    nothing there.
    """
    if os.name != "posix":
        return ""
    try:
        return f" is mode {stat.S_IMODE(path.stat().st_mode):04o}"
    except OSError:
        return ""


def _write_script(target: Path, source: str, *, restrict: bool = False) -> Path:
    """Write a generated script to `target`, readable by its owner alone.

    Returns the resolved path actually written, which is `target` itself
    once a symlink is followed.

    `write_text` created it at 0644 under the usual umask, while the session
    file beside it has always been 0600 (`Recording.save`, via `mkstemp`) --
    and a generated script carries every non-password string the recording
    typed, plus password text itself under `--no-redact`. On a shared
    workstation or a multi-user build host that was readable by every other
    local account, so a newly written script now starts as private as the
    session file does.

    An existing file otherwise keeps the mode it already has. Someone who
    widened a generated script deliberately -- to commit it, to let a CI user
    read it -- asked for that, and a regenerate should not quietly undo it.
    Narrowing it would be just as wrong in the other direction.

    `restrict` is the exception, and it exists because preserving the mode
    alone was not safe: regenerating over a script somebody had chmodded to
    0644 kept it 0644, and with `--no-redact` that put password text into a
    world-readable file. Consent to publish the *old* contents is not consent
    to publish a password the next run writes in clear, so redaction being off
    overrides the preserved mode and forces 0600.

    Deliberately keyed on the flag and not on whether the recording actually
    holds a sensitive event. Password detection is best-effort -- a toolkit
    that publishes no password role produces no sensitive event at all (see
    the recorder's privacy notes) -- so a content check would relax the mode
    in exactly the case where detection had already failed. Fail closed.

    Written through a temp file in the same directory and moved into place, so
    an interrupt mid-write leaves the previous script or nothing, never a
    half-written one that still looks like a test. Same reasoning as
    `Recording.save`, and the temp file is mode 0600 from `mkstemp` for the
    window before the final mode is applied.

    **A symlinked target is resolved first, so the script lands where the
    link points.** `os.replace` replaces the *link*, which made
    `--output link.py` report writing `link.py` while leaving the file it
    named untouched and swapping the link for a regular file -- a silent
    no-op for anyone who keeps `latest.py` pointing at a script, and the
    same class of bug pyguitest fixed for the window-capture path. Resolved
    before the mode is read as well, so the preserved mode is the real
    file's. A link whose target does not exist resolves to that path and the
    write creates it, which is what a reader of the link expects; a loop or
    an unreadable path leaves the original target to fail on its own terms.
    A target whose *directory* does not exist -- the resolve above follows a
    dangling link into a removed directory, and a plain `--output` can name
    one directly -- is a `ValueError` naming the path, which `main()`
    already turns into a one-line refusal, rather than `mkstemp`'s raw
    `FileNotFoundError` arriving as a traceback.
    """
    with contextlib.suppress(OSError, RuntimeError):
        target = target.resolve()
    existing: int | None = None
    with contextlib.suppress(OSError):
        existing = stat.S_IMODE(target.stat().st_mode)
    try:
        descriptor, tmp_name = tempfile.mkstemp(
            dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
        )
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise ValueError(
            f"cannot write the script to {target}: its directory "
            f"{target.parent} does not exist"
        ) from exc
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as tmp:
            tmp.write(source)
        if existing is not None and not restrict:
            os.chmod(tmp_name, existing)
        os.replace(tmp_name, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp_name)
        raise
    return target


def _write_source(source: str) -> None:
    """Write a generated script to stdout as UTF-8, whatever stdout's code page is.

    A Python source file is UTF-8 unless it says otherwise, so this has to be
    too -- and stdout is not, on Windows, once it is redirected: it takes the
    ANSI code page (cp1252 here), so `pyguitest-recorder > script.py` failed
    with "'charmap' codec can't encode" on any recording that typed an emoji or
    a non-Latin word, leaving an empty file. Even text the code page *could*
    hold would have been written as cp1252 and read back by Python as invalid
    UTF-8. An interactive console is left alone: it takes text and does its own
    Unicode, which is what a person reading the output wants.

    The stream's own buffer is written when there is one, after flushing what
    the text layer is holding so the order is kept; a stand-in stdout with no
    buffer gets the text as before.
    """
    stream = sys.stdout
    buffer = getattr(stream, "buffer", None)
    if buffer is None or stream.isatty():
        stream.write(source)
        return
    stream.flush()
    buffer.write(source.encode("utf-8"))
    buffer.flush()


def _tolerate_unencodable_output() -> None:
    """Stop a character stdout cannot hold from turning a report into a crash.

    Diagnostics quote things this program does not control -- a config path
    under a user name, a window title in a note -- and on a redirected Windows
    stdout (the ANSI code page) any of them can hold a character it cannot
    encode. `--doctor` printed those with `print`, so one such name ended the
    report with a traceback instead of a line saying `?`. stderr already
    replaces; this gives stdout the same.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")


def _emit(
    recording: Recording,
    settings: Settings,
    save_session: bool = True,
    trim_from: float | None = None,
    trim_to: float | None = None,
    drop: frozenset[int] | None = None,
    strict_drop: bool = True,
) -> int:
    """Generate, validate and write the script; report what was produced.

    Synchronization is inferred here rather than during capture, and what is
    saved is what was *observed*. A recording is then re-analyzed every time it
    is rendered -- so `--regenerate` picks up better inference rules without
    re-recording anything, and rendering the same file twice cannot compound.

    Trimming happens first, ahead of both analysis and `--save-session`, so a
    trimmed recording is what gets re-analyzed *and* what a saved copy holds
    -- the whole point being to fix the recording once rather than repeating
    the same --from/--drop on every future --regenerate.

    `exclude_windows` is applied in the same pass and for the same reason. At
    capture `Recorder._add` already drops those events, so this is what makes
    the flag mean anything on a `--regenerate`, where it was silently a no-op.

    On a regenerate, the same trimmed recording reaches a session file only
    when `--save-session` named one -- `_regenerate` passes `save_session`
    accordingly -- and `main` has already refused a destination that is the
    input itself, so an already-captured recording still cannot be scrubbed
    in place: the trimmed copy lands beside the original, never over it.
    That refusal to overwrite the input is deliberate, not an oversight here.

    `strict_drop` says whether a bad `--drop` index may refuse the run -- see
    `_trimmed_events`. The capture path passes False, because by the time this
    runs the recording has already been performed and there is nothing to
    repeat the run from.
    """
    trimming = trim_from is not None or trim_to is not None or bool(drop)
    # `exclude_windows` joins the trim here rather than being left to capture
    # time, so that it reaches `--regenerate` -- and so that a saved copy is
    # scrubbed too, by the same "fix the recording once" argument below.
    excluding = bool(settings.exclude_windows)
    if trimming or excluding:
        before = len(recording.events)
        recording = _trimmed_recording(
            recording,
            trim_from,
            trim_to,
            drop,
            settings.exclude_windows,
            strict_drop=strict_drop,
            warn=_note,
        )
        kept = len(recording.events)
        removed = before - kept
        # Silent when an exclusion removed nothing. On the capture path
        # `Recorder._add` has already dropped those events, so this second
        # pass can never remove any and the count is *always* zero there --
        # printed right beside the recorder's own "N event(s) were withheld
        # from this recording" note, it said the flag had done nothing while
        # the flag had in fact worked. An explicit trim still reports its
        # zero: "Trimmed 0 of 412" is the answer to a --from or --drop that
        # did not match what the user expected it to.
        if trimming or removed:
            what = "Trimmed" if trimming else "Excluded"
            _say(
                f"{what} {removed} of {before} events",
            )
        if before and not kept:
            # The `_trimmed_events` docstring's stance is to notice, not trim
            # quietly: a window or a drop list that removed every event leaves a
            # script that does nothing, which is worth saying out loud.
            cause = "the trim" if trimming else "--exclude-window"
            _say(
                f"note: {cause} removed every event; the generated script will "
                "do nothing",
            )
    _warn_motion_without_waypoints(recording, settings)
    if save_session and settings.session_file:
        # Ahead of the analysis and the rendering, neither of which can take
        # the recording with it once it is in a file.
        Recording(
            events=recording.events,
            environment=recording.environment,
            raw=recording.raw if settings.record_raw else [],
            started_at=recording.started_at,
        ).save(settings.session_file)
        # Said where the file has just been written, for --no-redact's
        # reason: the flag was set at the start of a run that may have taken
        # minutes, and this is the moment the artifact exists.
        #
        # Unconditional, because a saved recording is sensitive whether or
        # not --record-raw was given: redaction is applied by the generator,
        # so the events in this file carry the text that was typed even when
        # the script withheld it. `--record-raw` adds the raw stream on top,
        # which is the keystrokes as captured, before anything looked at
        # them. Worded as what the file *holds* rather than as "wrote a
        # password", for the same reason the redaction warning is: the one
        # case that matters most is a password field the accessibility tree
        # never published as one, and nothing here knows that happened.
        raw_note = (
            " It also holds the raw event stream (--record-raw), which is "
            "every keystroke as captured."
            if settings.record_raw
            else ""
        )
        # Path, not the configured string: `_mode_note` stats the file, and
        # `session_file` is plain text out of the config or the flag.
        saved = Path(settings.session_file)
        _say(
            f"Recording saved to {saved}{_mode_note(saved)}; it holds the "
            "text that was typed, which script redaction does not cover."
            f"{raw_note} Treat it like a password file.",
        )
    analyzed = _analyze(recording, settings)
    source, targeting = generate_with_targeting(analyzed, _generator_options(settings))
    problems = validate(source)
    written: Path | None = None
    if settings.output:
        written = _write_script(
            Path(settings.output), source, restrict=not settings.redact_sensitive
        )
        _say(
            f"Script written to {written}",
        )
    else:
        _write_source(source)
    if not settings.redact_sensitive:
        # Said once, where the file has just been written, because the flag is
        # set at the start of a run and read at the end of it -- and a run can
        # be minutes long. Covers stdout too: there the text is on a terminal
        # and in whatever the shell redirected it to, which no mode protects.
        #
        # Unconditional, and worded as what the flag *does* rather than as
        # "wrote a password": warning only where a sensitive event exists
        # would stay silent in the one case that matters most, a password
        # field the accessibility tree never published as one, which is
        # exactly when redaction had nothing to redact and the literal went
        # in anyway. Fail closed, and do not claim more than is known.
        _say(
            "WARNING: --no-redact is in effect, so password-field text goes "
            "into the script as a literal instead of os.environ. "
            + (
                f"{written}{_mode_note(written)}; treat it like a password file."
                if written is not None
                else "The script went to stdout, so it is wherever that went."
            ),
        )
    _summarize(analyzed, problems, targeting)
    return 1 if problems else 0


def _analyze(recording: Recording, settings: Settings) -> Recording:
    """Return the recording with synchronization inferred into it."""
    return Recording(
        events=infer_synchronization(recording.events, _sync_options(settings)),
        environment=recording.environment,
        started_at=recording.started_at,
    )


def _recorded_span(recording: Recording) -> float:
    """Seconds from the recording's first event to its last, or 0 for none."""
    stamps = [event.timestamp for event in recording.events]
    return max(stamps) - min(stamps) if stamps else 0.0


def _summarize(
    recording: Recording, problems: list[str], targeting: TargetingReport
) -> None:
    """Print what was recorded and anything that needs the user's attention."""
    observed = sum(1 for e in recording.events if e.origin is Origin.OBSERVED)
    inferred = len(recording.events) - observed
    _say(
        f"{len(recording.events)} events ({observed} observed, {inferred} inferred)",
    )
    # The span, not just the count, because the count does not say how much of
    # the desktop went past. A recording left open keeps capturing everything
    # -- eight minutes of it once swallowed an unrelated editor window and the
    # text typed into it -- and afterwards nothing here said it had covered
    # eight minutes rather than the twenty seconds the author meant to record.
    span = _recorded_span(recording)
    if span >= 1.0:
        _say(
            f"Recorded span: {span:.0f}s",
        )
    _report_quality(recording, targeting)
    for note in recording.environment.notes:
        _say(
            f"note: {note}",
        )
    for problem in problems:
        _say(
            f"INVALID: {problem}",
        )


def _report_quality(recording: Recording, targeting: TargetingReport) -> None:
    """Say how the script aims its pointer actions, and whether checks exist.

    The two things a reader needs before trusting a recording, printed while
    they can still re-record: how many actions the generator aimed
    semantically versus how many rendered as a coordinate -- each degraded
    one named, with its why -- and whether any checks were recorded at all,
    because a recording with none replays the workflow without verifying its
    outcome. The counts are the generator's own (`TargetingReport`), not a
    census of the recording's targets: an element on the target does not
    mean the rendered call aims at it -- every drag and scroll, a right
    click, and anything under --absolute-coordinates renders through the
    pointer -- and classifying here from the target fields alone reported
    those as named while the file said otherwise. Counts only; deliberately
    not a portability claim, since a named locator can still be duplicated,
    localized or absent on another machine.
    """
    total = targeting.named + targeting.window_relative + targeting.absolute
    if total:
        _say(
            f"Pointer actions: {total} -- {targeting.named} named, "
            f"{targeting.window_relative} window-relative, "
            f"{targeting.absolute} absolute",
        )
        for aim in targeting.degraded:
            _say(
                f"  {aim.shape}: {aim.kind} at ({aim.x}, {aim.y}) -- {aim.reason}",
            )
    checks = sum(1 for event in recording.events if isinstance(event, Assertion))
    # HotKey too: a shortcut-only recording (one Ctrl+S) holds neither a
    # KeyStroke nor a TextInput, and it still replays a workflow whose
    # outcome a check could verify.
    acted = total > 0 or any(
        isinstance(event, (HotKey, KeyStroke, TextInput)) for event in recording.events
    )
    if checks:
        _say(
            f"Checks recorded: {checks}",
        )
    elif acted:
        # Keyboard-only workflows need the notice exactly as pointer ones do
        # -- a recording that only types and never checks is still a replay
        # without a verdict. Only a recording with no actions at all is
        # spared it, since there is nothing a check could assert on.
        _say(
            "Checks recorded: none -- the script replays the workflow "
            "without verifying its outcome; press the check key over a "
            "control while recording (--check-key, default ctrl+1) to "
            "assert on it.",
        )


def _doctor(settings: Settings) -> int:
    """Report whether this session can be recorded, and what would degrade."""
    print(_version_string())
    print(f"generator profile: {PROFILE}")
    backend_name = "n/a"
    try:
        backend = choose_backend(settings)
        backend_name = backend.name
        print(f"capture:           {backend.name} (available)")
        capture_ok = True
    except CaptureUnavailable as exc:
        print(f"capture:           unavailable\n                   {exc}")
        capture_ok = False
    # Described from the environment a recording would actually be made in,
    # not the ambient one, when `--display` names a server: the `display:`
    # row otherwise reported the shell's own `$DISPLAY` for a run that would
    # record somewhere else entirely -- the doctor contradicting the flag it
    # was invoked with. `scoped_environment` is the translation `Recorder.start`
    # applies to that display -- and only to an X-reading backend, exactly as
    # `start` gates it: a wayland backend records the compositor's own
    # session whatever `display` says, and scoping would strip
    # WAYLAND_DISPLAY and print a session row every actual recording's
    # header contradicts. With no `--display` the ambient environment is
    # described, so a Wayland session is still reported as one.
    display = settings.display
    environment = describe_environment(
        None,
        backend_name,
        scoped_environment(display)
        if display and not backend_name.startswith("wayland")
        else None,
    )
    print(f"session:           {plain_name(environment.session_type) or 'unknown'}")
    print(f"compositor:        {plain_name(environment.compositor) or 'unknown'}")
    # The backend decides, not the host: a Windows machine can run an X server
    # (Xming, VcXsrv, WSLg) and `backend = "xrecord"` there records that
    # server's clients, so pyguitest still detecting a Windows session must not
    # hide the `$DISPLAY` being recorded or print Windows-only advice for it.
    # With no backend to ask, the detected session is the best that is left.
    on_windows = (
        backend_name == "win32" if capture_ok else is_windows(environment.session_type)
    )
    # `$DISPLAY` names an X server; on Windows there is none to name, and
    # "unset" read as something missing rather than as not applicable.
    print(
        "display:           "
        + (
            "n/a (Windows has no X display)"
            if on_windows
            else environment.display or "unset"
        )
    )
    print(f"pyguitest:         {environment.pyguitest_version or 'not importable'}")
    if _older_than_profile(environment.pyguitest_version):
        print(
            f"note:              this pyguitest is older than the {PROFILE} the "
            "generated scripts are written for; upgrade it, or some of what "
            "they call will be missing or behave differently"
        )
    if on_windows:
        for line in _windows_lines():
            print(line)

    # Capture answers "can input be seen"; this answers what the generated
    # script will look like, which is the part worth knowing before spending
    # ten minutes on a recording that turns out to be all coordinates.
    context = probe_context(settings) if capture_ok else ContextReport()
    print(f"window context:    {'yes' if context.windows else 'no'}")
    print(f"element context:   {'yes' if context.elements else 'no'}")

    for note in environment.notes + context.notes:
        print(f"note:              {note}")
    print("config searched:")
    for path in config_paths():
        print(f"  {'*' if path.is_file() else '-'} {path}")
    print(f"verdict:           {_verdict(capture_ok, context)}")
    return 0 if capture_ok else 1


def _older_than_profile(version: str | None) -> bool:
    """Whether the installed pyguitest is older than the scripts are written for.

    pip keeps to the version this package asks for, and a checkout on
    `PYTHONPATH` or an install made with `--no-deps` does not.
    """
    installed = re.match(r"(\d+)\.(\d+)", version or "")
    wanted = re.search(r"(\d+)\.(\d+)$", PROFILE)
    if installed is None or wanted is None:
        return False
    return [int(n) for n in installed.groups()] < [int(n) for n in wanted.groups()]


def _windows_lines() -> list[str]:
    """What only a Windows session can get wrong, for `--doctor`.

    Two facts the capture line cannot carry. **Elevation**: a low-level hook in
    an unelevated process is not reliably shown the input aimed at an elevated
    window (User Interface Privilege Isolation), so a recording of Task
    Manager, an installer, or an MMC console made from an ordinary prompt has
    silent gaps -- no error, no note, just missing input -- and a replay cannot
    click them either. **The hook timeout**: the limit Windows puts on how long
    the hook may take, past which it is removed with no word to this process
    (see `backends/win32.py`); the configured value is what says how much room
    there is.

    Read off pyguitest's detection with a default for each field, since an
    older pyguitest does not carry them and a doctor that raised for want of one
    would be worse than one that said less. Nothing is printed for a field the
    installed pyguitest cannot answer.
    """
    try:
        import pyguitest

        detected = pyguitest.detect()
    except Exception:  # noqa: BLE001 - a diagnostic must not fail for want of one
        return []
    lines = []
    elevated = getattr(detected, "is_elevated", None)
    if elevated is not None:
        state = "elevated (administrator)" if elevated else "not elevated"
        lines.append(f"elevation:         {state}")
    timeout = getattr(detected, "low_level_hooks_timeout_ms", None)
    if timeout:
        lines.append(
            f"hook timeout:      {timeout} ms (a slower hook is removed without a word)"
        )
    if elevated is False:
        if getattr(detected, "foreground_is_elevated", False):
            lines.append(
                "note:              the window in front right now is elevated, and "
                "an unelevated recorder is not reliably shown its input -- "
                "recording it would come out with gaps"
            )
        else:
            lines.append(
                "note:              input aimed at an elevated window (Task Manager, "
                "regedit, an MMC console, anything run as administrator) is not "
                "reliably shown to an unelevated recorder, and a replay cannot "
                "click it; record from an elevated prompt to include one"
            )
    return lines


def _stop_hint(settings: Settings) -> str:
    """How to describe the stop key to someone about to need it."""
    if not settings.stop_key:
        return "Press Ctrl-C"
    times = {1: "", 2: " twice", 3: " three times"}.get(
        settings.stop_key_presses, f" {settings.stop_key_presses} times"
    )
    return f"Press {settings.stop_key}{times}"


def _stop_progress_message(settings: Settings, got: int, needed: int) -> str:
    """What to print when a stop-key press registers but does not yet stop.

    Without this, pressing the stop key once has no visible effect at all,
    so the natural response is to pause and check before pressing again --
    long enough, live, to exceed `stop_key_interval` and have the first
    press discarded as the recorded application's own keystroke instead.
    """
    return (
        f"{settings.stop_key} ({got}/{needed}) -- press again within "
        f"{settings.stop_key_interval:g}s to stop."
    )


def _verdict(capture_ok: bool, context: ContextReport) -> str:
    """The one line `--doctor` exists to print.

    It reported facts and left the reader to draw the conclusion, which is a
    poor trade when the whole question is "can this machine record?" -- and
    the answer has three outcomes, not two. Recording with no element context
    works and produces a far more fragile script, so saying only "yes" would
    be true and misleading.
    """
    if not capture_ok:
        return "cannot record -- see the capture line above"
    if context.elements and context.bridge_disabled:
        # Element resolution is genuinely available -- and the application
        # about to be recorded will still be absent from the tree, because
        # NO_AT_BRIDGE is set here and it will inherit it. Saying "clicks
        # will be named" was the one answer this reader most needed not to
        # be given: found live on a MATE session, where that verdict sat
        # three lines under the note contradicting it.
        return (
            "can record, but a GTK3 or Qt application that inherits "
            "NO_AT_BRIDGE will have no click named -- see the note above"
        )
    if context.elements:
        return "ready to record, and clicks will be named"
    if context.windows:
        return (
            "can record, but no click will be named -- the script will use "
            "window-relative coordinates"
        )
    return "can record, but every click will be a bare screen coordinate"


def _report_settings(settings: Settings, source: Path | None) -> None:
    """Print the settings actually in force, and where they came from."""
    _say(
        f"config: {source or 'defaults only'}",
    )
    for name, value in sorted(vars(settings).items()):
        _say(
            f"  {name} = {value!r}",
        )


def _version_string() -> str:
    """The version line shared by --version and --doctor."""
    return f"pyguitest-recorder {__version__}"
