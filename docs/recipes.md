# Recipes

Task-shaped answers. For a first recording see
[getting-started.md](getting-started.md); for a recording that came out wrong
see [troubleshooting.md](troubleshooting.md).

- [Record once, regenerate forever](#record-once-regenerate-forever)
- [Checks: what makes it a test](#checks-what-makes-it-a-test)
- [Rebinding the stop and check keys](#rebinding-the-stop-and-check-keys)
- [Recording hovers and menus](#recording-hovers-and-menus)
- [Keeping secrets out of the script](#keeping-secrets-out-of-the-script)
- [Forcing coordinates, or forcing elements](#forcing-coordinates-or-forcing-elements)
- [Turning off inference](#turning-off-inference)
- [Changing how long an inferred wait is allowed](#changing-how-long-an-inferred-wait-is-allowed)
- [Pacing the replay's own input](#pacing-the-replays-own-input)
- [Putting your own header on the file](#putting-your-own-header-on-the-file)
- [Quieting warnings you already know about](#quieting-warnings-you-already-know-about)
- [Recording a specific display](#recording-a-specific-display)
- [Configuration file](#configuration-file)
- [Running without installing](#running-without-installing)

## Record once, regenerate forever

Always pass `--save-session`. The `.json` holds what was *observed* — events,
the windows and elements they resolved to, the pauses between them — and it
outlives the script generated from it:

```sh
pyguitest-recorder -o login_test.py --save-session login.json
```

Later, re-render it under whatever rules exist now, without recording
anything again:

```sh
pyguitest-recorder --regenerate login.json -o login_test.py
```

This is worth doing habitually for two reasons. Inference improves — a pause
that rendered as `gui.wait(3.8)` last month may render as
`gui.expect_window(...)` today, and regenerating gets you that for free across
every recording you ever made. And rendering is deterministic from the
observations, never from the previous script, so regenerating the same file
twice cannot compound artifacts.

It is also the fastest way to try a different rendering: the same recording
with `--absolute-coordinates`, or with `--no-sync-inference`, tells you what
those flags actually change without re-performing the interaction.

For a script that will *travel* — handed to a team, committed to CI, kept for
months — `--require-version` opens it with `gui.require_version(...)` naming
the oldest pyguitest release the script replays correctly under, so an older
install fails at the first statement with both versions named instead of
mid-run with an `AttributeError`. Off by default: a script replayed where it
was recorded runs against the pyguitest that generated it, and a hard floor
would only refuse replays that might have worked.

## Checks: what makes it a test

A recording of actions alone passes as long as nothing raises. Press
**Ctrl+1** while recording, pointing at whatever should have changed, and the
recorder reads what is under the pointer *and what it currently says*:

```python
# Check: 'Status' reads 'Saved'
gui.expect_text(role=Role.LABEL, name="Status", equals="Saved", timeout=10)
# Check: 'Read only' is checked
gui.expect_checked(role=Role.CHECK_BOX, name="Read only", checked=True, timeout=10)
# Check: 'Undo' is showing
gui.expect_showing(role=Role.PUSH_BUTTON, name="Undo", timeout=10)
```

Each carries the `timeout` the script was generated with — the `[generator]`
section's `default_timeout`, 10 seconds unless configured otherwise — so
raising it for a slow application reaches these checks and not only the window
lookups. In a real script these sit inside `main()`, where the `expect_checked`
line wraps across three; it is shown flat here.

What gets checked depends on what was under the pointer, most specific first,
because the value of a check is exactly how much it would notice:

| What the pointer was over | What comes out |
|---------------------------|----------------|
| A checkbox, radio button or toggle | `expect_checked(...)`, against its state |
| A text field, or a label with something to say | `expect_text(...)`, against what it read |
| Any other named element | `expect_showing(...)` — the floor |
| No element, but a window | `expect_window(...)` |
| Neither | nothing, and the notes at the end of the script say so |

**These are pyguitest `Session` methods**, added in pyguitest 0.9, so a generated
script is plain pyguitest source and depends on nothing but pyguitest. Earlier
versions of this recorder wrote a private copy of each one into every script that
needed it; that stopped once pyguitest grew them, and the floor has moved since
for other reasons — the README's install section says where it stands now. They
exist rather than bare `assert` statements for two reasons. A
failing `assert gui.element(...).text == "Saved"` reports an `AssertionError` and
a line number, where these say which element was wrong, what it should have read
and what it actually reads. And each one retries until its timeout — a check
recorded the instant an action returns would otherwise race an application that
has not finished redrawing.

A check that could not be resolved to anything is reported as a note at the
end of the file rather than dropped, so a script never looks like it verifies
something it does not. `--no-checks` turns the key off and lets it through to
the application instead.

## Rebinding the stop and check keys

Both take the same chord syntax — `Escape`, `ctrl+Escape`, `ctrl+shift+F1` —
and both match *exactly*, so binding `ctrl+F1` leaves `ctrl+shift+F1` to the
application being recorded.

```sh
pyguitest-recorder --stop-key Pause --stop-presses 1
pyguitest-recorder --check-key ctrl+shift+F1
```

The defaults are chosen around what laptops actually have. Pause is not on many
keyboards any more, so Escape stands in — twice, because a single Escape belongs
to the application. A key nothing else wants can drop the repeat, as above.

The check key is `ctrl+1` rather than a function key for a blunter reason: a
laptop's bare F1 commonly sends a hardware media keysym (`XF86_AudioMute`) rather
than the `F1` X11 calls it, which the matcher never sees — so a function-key
default fails *silently*, recording an ordinary keystroke instead of a check and
never saying so. `ctrl+F1` was this default until that was measured live. A plain
digit is not remapped that way, and the `ctrl+` makes it a chord no ordinary
typing produces — which matters, because any unmodified printable character used
as the check key can then never be typed into the recorded application again.

## Recording hovers and menus

Hovers are recorded without asking. Where the pointer rests for
`hover_threshold` seconds (0.3 by default), the script moves it there and waits,
which is what opens a submenu, shows a tooltip, or reveals a toolbar's controls.
Rest on the thing for a moment rather than passing over it. Set
`hover_threshold = 0` to record clicks, drags and keys only.

The movement *between* those places is left out: a recording full of every
intermediate position is noise, not a test. Ask for it when the path itself
matters — a gesture, or something drawn:

```sh
pyguitest-recorder --record-motion
```

A click on an open menu is recorded by the item's name --
`gui.menu_item("New").click()` after `gui.element(role=Role.MENU, name="File")
.click()` -- not by whatever sits underneath the popup, which is what the
accessibility hit-test alone would report. That is read while the popup is
showing, so it needs the menu to have been opened by a click the recording saw.

**Choose the motion for a menu-driven interface deliberately.** Under
`motion = "natural"` a move from one point to the next with no rest beside it
is drawn as a bowed line, and from a menu-bar entry down to an item that line can
clip the neighboring entry -- in GTK, an open menu switches to whichever entry
the pointer crosses, so the item the next line clicks is no longer showing. The
same recording replayed correctly under `--teleport-motion` (the default) and
failed under `--natural-motion`, measured on pluma; `--recorded-motion` keeps the
route the hand actually took.

## Keeping secrets out of the script

Keyboard capture sees every application's keystrokes, so this matters more
than it would in a tool that only watched one window.

```sh
pyguitest-recorder --sensitive        # treat ALL typed text as secret
```

By default, text typed into an AT-SPI password field is detected and replaced
with `os.environ["SECRET_1"]` in the generated script, and a check recorded
against a password field is redacted the same way. `--sensitive` extends that
to everything typed, which is the right default when recording anything that
touches a login.

What `--sensitive` governs is the **generated script**. A `--save-session`
`.json` still holds the text, for the same reason redaction is a generation
step at all — so that regenerating later can still produce a working script —
and that file is credential-bearing whatever the flag says (see below).
`--record-raw` is refused in combination with `--sensitive`, as it is with
`--exclude-window`: the raw stream is captured before the normalizer decides
anything is sensitive, so keeping both would write every keystroke out in the
clear while the flag said the opposite.

`--no-redact` does the opposite and writes password-field text into the script
as a literal. There is no good reason to use it outside debugging the redactor
itself. It says so on stderr when it writes, naming the file and its mode, and
the script is forced to mode 0600 even when the file already existed at a
wider one — ordinarily a regenerate preserves the mode you set, but consent to
publish the old contents is not consent to publish a password the next run
writes in clear.

`--exclude-window PATTERN` keeps whole windows out of the recording rather
than redacting what was typed into them — anything typed, clicked or dragged
in a window whose title or app_id matches the pattern never reaches the
session file or the script at all. Patterns are case-insensitive globs, the
flag repeats, and what it names is added to any `exclude_windows` your config
file lists rather than replacing it — a standing exclusion stays in force:

```sh
pyguitest-recorder --exclude-window '*Bitwarden*' --exclude-window 'signal'
```

The recording's notes say how many events were withheld and under which
patterns, and nothing else — naming the matched windows would put the excluded
titles back into the file. Two honest limits: exclusion needs the window to
have been *identified*, so a desktop whose hit-testing fails (bare coordinate
clicks everywhere) has nothing to exclude by; and `--record-raw` is refused in
combination, because the raw stream is captured before windows are resolved
and would keep everything exclusion promised to withhold.

A recording that ran longer than the work is a privacy problem of its own —
the tail holds whatever the desktop did next, from every window. Trim it:
`--to SECONDS` drops every event at or after that point, `--from SECONDS`
every event before it, and `--drop 3,7,12` single events by their 0-based
index in the original recording (applied before `--from`/`--to`). All three
work right after recording or under `--regenerate`:

```sh
pyguitest-recorder --regenerate login.json --to 42 -o login_test.py \
    --save-session login-trimmed.json
```

`--save-session` there writes the *trimmed* recording as well (0.29.0 —
before that, a trim could not be persisted at all), so the original, which
still holds everything, can be deleted. It cannot name the input itself: a
recording is never scrubbed in place, so the trimmed copy lands beside the
original, never over it.

**A saved `--save-session` recording is a credential-bearing artifact** even
with redaction on, because redaction happens at generation time. Treat the
`.json` like a password file, or do not keep one for a session that touched
real credentials.

## Forcing coordinates, or forcing elements

The ladder is element → window-relative coordinate → absolute coordinate, and
the recorder walks down it only as far as it must. Two flags override that:

```sh
pyguitest-recorder --absolute-coordinates    # always screen coordinates
pyguitest-recorder --relative-coordinates    # prefer window-relative over elements
```

`--absolute-coordinates` is a diagnostic more than a mode: it answers "is the
element resolution the thing making this recording weird?" and gives you a
script that depends on nothing but the pointer. Both make the result more
brittle by construction — a named element is the only rung that survives the
window moving.

You can also drop a whole resolution layer:

```sh
pyguitest-recorder --no-element-context     # don't resolve clicks via AT-SPI
pyguitest-recorder --no-window-context      # don't open a pyguitest session at all
```

## Turning off inference

```sh
pyguitest-recorder --no-sync-inference      # keep every pause as a sleep
pyguitest-recorder --no-idle-inference      # drop only the wait_for_idle rule
```

`--no-sync-inference` renders every pause as `gui.wait(...)`, which is what a
macro player would do. It is occasionally the right answer for an application
whose readiness genuinely is not observable, and it is a useful comparison
when a waiting rule guessed wrong. `--no-idle-inference` drops only the third
rule, the one that needs `WINDOW_PID`.

Since inference runs at generation time, `--regenerate` lets you try these
against an existing recording rather than re-performing it.

## Changing how long an inferred wait is allowed

```sh
pyguitest-recorder --max-timeout 60        # cut the five-minute ceiling to one
pyguitest-recorder --timeout-factor 2      # allow twice the observed pause
```

Both default to the numbers [troubleshooting.md](troubleshooting.md#the-script-waits-too-long-or-not-long-enough)
describes: a wait is the pause the recording took, rounded up, floored at ten
seconds and capped at five minutes. `--max-timeout` moves only the cap, which
is close to free — a `wait_*` returns the moment its condition holds, so a
higher ceiling only costs a wait that was going to expire anyway.
`--timeout-factor` above 1 multiplies before that rounding, buying tolerance
for a replay machine slower than the one that recorded at the cost of the
`Timeouts:` line's own honesty: away from 1 it names the multiplier in force
rather than claiming a plain rounding. Both are settings too
(`max_timeout`, `timeout_factor`), for setting them once in
[config.example.toml](../config.example.toml) rather than on every invocation.

## Pacing the replay's own input

```sh
pyguitest-recorder --event-delay 0.3   # a slower application
pyguitest-recorder --event-delay 0     # pyguitest's unpaced default
```

A generated script that drives pointer or key input is written with
`pyguitest.connect(event_delay=0.15)`, and that number is a correction of a
default rather than a preference: pyguitest's session default is `0.0`, and
its own `connect()` documents two ways a zero-paced session loses an event it
sent — a click that arrives before the pointer move in front of it has been
processed is dropped with no exception, and a key can arrive before the
application has registered the key before it. Both are silent, which is why
the generated script names the setting rather than inheriting it.

Raise it for an application that needs longer to settle between events. A
script of named element calls and checks gets no delay at all, because none of
those synthesises an input event for the pause to apply to. `event_delay` is a
setting too, for [config.example.toml](../config.example.toml).

## Putting your own header on the file

```sh
pyguitest-recorder --header "SPDX-License-Identifier: MIT"
pyguitest-recorder --no-header        # drop the provenance docstring
pyguitest-recorder --no-comments      # drop the explanatory comments
```

`--header` puts your text *above* the provenance block rather than instead of
it — a licence line or a ticket number should not silently drop the record of
which versions and which desktop produced the file. A multi-line `header` in
the config file works the same way.

## Quieting warnings you already know about

```sh
pyguitest-recorder --suppress-keymap-warning
pyguitest-recorder --suppress-atspi-chatter
```

Both default off, and both are about noise on a *replay* you already trust,
not about recording. `--suppress-keymap-warning` silences pyguitest's own
`KeymapWarning` (uinput injects raw scancodes, so replaying on a machine with
a different keyboard layout than the one recorded on can type the wrong
characters entirely silently otherwise) — real signal worth seeing at least
once, so leave it on until you have actually checked layouts match. If your
terminal is full of `dbind-WARNING **: AT-SPI: Error in GetItems ...` lines
that have nothing to do with your script, `--suppress-atspi-chatter` silences
GLib's own "dbind" log domain instead; this is native library chatter, not
something pyguitest itself emits, so silencing it installs a process-wide
GLib log handler for the whole replay -- harmless in practice, but the reason
it is not the default.

## Recording a specific display

```sh
pyguitest-recorder --display :99 --screen 0
```

Both the capture and the window/element context follow the display given, so a
recording made against a private X server resolves its clicks against *that*
server's windows rather than the compositor you happen to be sitting in front
of. That was a real bug once; see
[developers/status.md](developers/status.md#the-live-capture-check).

## Configuration file

`$XDG_CONFIG_HOME/pyguitest-recorder/config.toml`, falling back to
`~/.pyguitest-recorder.toml`; `--config FILE` picks a specific one.
Precedence is defaults → file → command line, so a flag always wins over the
file.

See [config.example.toml](../config.example.toml) for every key with its
default.

## Running without installing

The package uses a `src/` layout, so the source directory has to be on the
import path. Every flag works identically this way:

```sh
PYTHONPATH=src python3 -m pyguitest_recorder --doctor
PYTHONPATH=src python3 -m pyguitest_recorder -o login_test.py --save-session rec.json
```

It is not a way to skip the dependencies — `pyguitest` and `python-xlib` still
have to be importable. `scripts/live-capture-check.py` needs neither form: it
puts `src/` on the path itself and runs straight from a checkout.
