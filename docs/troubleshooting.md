# Troubleshooting

Symptom first. The generated script's own footer is worth reading before any
of this — every refusal to name an element is recorded there as a note, for
that specific recording.

- [Why is my script all coordinates?](#why-is-my-script-all-coordinates)
- [`--doctor` says element resolution is off](#--doctor-says-element-resolution-is-off)
- [Nothing was captured at all](#nothing-was-captured-at-all)
- [On Windows, one window records nothing](#on-windows-one-window-records-nothing)
- [The recording stopped when I did not mean it to](#the-recording-stopped-when-i-did-not-mean-it-to)
- [Pressing the stop key does not seem to stop it](#pressing-the-stop-key-does-not-seem-to-stop-it)
- [Text I typed came out as `SECRET_1`](#text-i-typed-came-out-as-secret_1)
- [I killed the recorder and lost the recording](#i-killed-the-recorder-and-lost-the-recording)
- [A coordinate click replays a title bar too high on GNOME](#a-coordinate-click-replays-a-title-bar-too-high-on-gnome)
- [The check key typed into the application instead of recording a check](#the-check-key-typed-into-the-application-instead-of-recording-a-check)
- [The script clicked the wrong thing](#the-script-clicked-the-wrong-thing)
- [The script fails at replay](#the-script-fails-at-replay)
- [The script waits too long, or not long enough](#the-script-waits-too-long-or-not-long-enough)
- [A window is found by title and the title changed](#a-window-is-found-by-title-and-the-title-changed)

## Why is my script all coordinates?

This is the most common question, and there are three families of answer: the
recorder could not *reach* the accessibility layer, it reached it and did not
*believe* what it was told, or the lookup never came back.

**Start with `--doctor`.** If element resolution is off, that is the whole
answer — see [the next section](#--doctor-says-element-resolution-is-off). A
recording made that way says so as it starts, in a `note:` line above
`Recording.`, so you need not perform the whole interaction to find out.

If resolution is on, the recorder looked and refused. It drops an accessible
element, and falls back to a coordinate, whenever the answer cannot be
corroborated:

| It refused because | Which usually means |
|---|---|
| The element's process does not own the window under the same point | Two applications overlapping, or a stale accessibility node |
| No window on the recorded display accounts for it | You are recording `--display :99` but the element came from your real session |
| The element's rectangle does not fit inside that window | The toolkit is reporting geometry in window coordinates, not screen coordinates |
| The element's own extents do not contain the point it was looked up at | The toolkit reported a position that is not where the widget is |
| The answer was the *toplevel itself*, not anything inside it | Every widget in that window reports the same rectangle, so hit-testing cannot distinguish them |

The last two are the GTK 4 case, and they are not your mistake or the
recorder's. Measured on Fedora 45 (GTK 4.23.3, at-spi2-core 2.61.1), every
widget in gnome-calculator, baobab and gnome-text-editor reported its correct
*size* at position `(0, 0)` — so "what is at this point?" cannot tell two
widgets apart and answers with the window. A coordinate that works beats a
named element that does not, so the recorder takes the coordinate.

**One thing that is not a refusal, and still comes out as a coordinate: a click
on a popup that has already closed.** A press is resolved once the application
has consumed it, and choosing a combo box's own item, or a submenu entry, closes
the popup it was in — so by then there is nothing there to name. On Linux the
recorder looks at the popup while it is open and remembers its layout, which is
what `_popup_at` exists for; on Windows it relies on UI Automation hit-testing
popups itself, and that cannot see one that has closed. Measured on Windows 11
(2026-09-26) against a real combo box and a real submenu: both clicks recorded as
coordinates, with none of the `'X' was named, but ...` comments that accompany an
element the recorder *did* name and could not act on — there was nothing there to
name by then. Both replayed correctly, because the script's coordinates are
relative to the window's own origin. If that matters for a particular control, a
hand-written `gui.menu_item("Save As").click()` or
`gui.dropdown("Size").choose("Large")` is the upgrade — those go through the
accessibility layer instead.

**Typed text is the exception** and still gets named, because focus involves
no geometry: you will see `gui.text_field("Name").set_text("Ada")` in a
recording whose clicks are all coordinates. That is expected, not
inconsistent.

**Rectangle checks are skipped entirely where any screen is scaled**, since
AT-SPI extents and window geometry are then not reliably in the same units.

**The third family: a lookup that never came back.** pyguitest bounds each
individual accessibility call and raises `BackendCallTimeout` when one does
not return at all -- confirmed live on GhostBSD and Pop!_OS/COSMIC that a
single AT-SPI call can wedge completely, not merely run slowly. The resolver
treats that like every other backend failure and degrades to a coordinate,
which is the right trade (a coordinate that works beats a named element that
cannot be looked up), but it means a widget whose subtree wedges records as a
coordinate with no corroboration comment to explain it.

Before that bound existed this was not a coordinate in the output at all --
it was the whole recorder hanging, unkillable by anything short of SIGKILL,
with the session lost. So if you have seen a recording freeze on one
particular control historically, this is what it was, and an up-to-date
pyguitest turns it into a coordinate instead of a lost recording. A whole
recording that is suddenly all coordinates on a desktop where it used to name
things points at a degraded accessibility bus rather than at any of the
refusals above; restarting `at-spi2` is the first thing to try.

If the application is yours, this is fixable at the source:
[testable-guis.md](testable-guis.md) is written to be handed to its
developers.

## `--doctor` says element resolution is off

`dogtail`, which element resolution goes through, **declares no dependencies
of its own** — PyGObject and pyatspi have to come from your distribution, and
`pip install 'pyguitest-recorder[atspi]'` cannot supply them. Miss them and nothing errors;
every click just comes out as a coordinate.

```sh
# Fedora
sudo dnf install python3-gobject python3-pyatspi at-spi2-core
# Debian / Ubuntu
sudo apt install python3-gi python3-pyatspi gir1.2-atspi-2.0
```

pyguitest's [install guide](https://github.com/ctrondlp/pyguitest/blob/main/docs/install.md)
carries the full table, including Arch, openSUSE and FreeBSD.

Two further causes worth knowing, both of which look identical from here:

- **The accessibility bridge is switched off.** GTK applications need
  `toolkit-accessibility`; GNOME sessions set it, KDE sessions do not.
  `gsettings set org.gnome.desktop.interface toolkit-accessibility true`.
- **The application is Chromium or Electron.** Those publish *nothing* to the
  accessibility tree until an assistive technology is announced — not a
  partial tree, none. Launch it with `--force-renderer-accessibility`.

## Nothing was captured at all

**Are you recording through XRecord on Wayland?** XRecord reaches XWayland
clients and nothing else — recording a native Wayland application through it
produces nothing, and
[developers/architecture.md](developers/architecture.md#wayland-capture-evdev-not-a-compositor-protocol)
explains why that is a property of the platform rather than a missing feature.
What closes it is the experimental `wayland` backend, which reads the kernel's
input devices *below* the compositor instead, and since 0.27.0
`backend = "auto"` chooses it on a Linux session running XWayland too, because
recording the X clients alone is exactly the empty capture this section is
about — not only where no X server is reachable at all.

It can only choose it where it would work, though, and with XWayland running
`auto` otherwise falls back to XRecord — so an empty recording under `auto`
can still be this blind spot. The `Capture:` line in the generated script's
header names the backend. If it was XRecord, one of these was missing:

- the `[wayland]` extra and read access to `/dev/input` — see
  [getting-started.md](getting-started.md#recording-on-wayland-experimental)
  for the setup and the privacy consequences of granting that;
- an absolute pointer device. A mouse or touchpad does not say where the
  cursor is, so with nothing else attached `auto` keeps XRecord, whose click
  positions are real. `--backend wayland` records the native clients anyway,
  with a position that is tracked rather than read.

XRecord is also what captures when you named `--backend xrecord`, when you set
`display`, which asks for an X server by name, and under any release older than
0.27.0, whose `auto` still preferred the X server.

If you are recording through `xrecord` on a Wayland session, check which kind
the application under test actually is: in a GNOME Wayland session, some
applications are native Wayland and some are XWayland, and they look identical
on screen.

**Is `python-xlib` installed?** On an X11 session, the `xrecord` backend
needs the `x11` extra: `pip install 'pyguitest-recorder[x11]'`. (The `wayland`
backend needs the `wayland` extra instead.)

**Is this a rootless XWayland?** A private headless GNOME session is not a
substitute for Xvfb — the RECORD context comes up cleanly, but the compositor
owns the pointer and neither XTEST nor `uinput` can inject into it, so there
is nothing to record. Use a real Xvfb for automated capture testing.

## On Windows, one window records nothing

Windows does not show an unelevated process the input going to an elevated
window (UIPI), so a recorder started from an ordinary prompt sees nothing
typed into Task Manager, `regedit`, an MMC snap-in such as `services.msc`, or
anything else that runs as administrator. Nothing fails; the recording just
has no events for it.

`pyguitest-recorder --doctor` says whether the recorder is elevated and, if it
is not, whether the window in front is. To record an administrator window,
start the recorder from an elevated prompt too.

The other Windows-only limit is a keyboard layout with dead keys or AltGr,
which has been unit-tested but not tried on a real keyboard; if `é` or `@`
comes out wrong, that is worth a report.

## The recording stopped when I did not mean it to

The stop key is **Escape pressed twice in a row** by default. An application
that uses Escape heavily — a dialog you open and close repeatedly — can hit
that by accident.

```sh
pyguitest-recorder --stop-key Pause --stop-presses 1
```

Any chord works (`ctrl+Escape`, `ctrl+shift+F12`), and matching is exact, so a
bound `ctrl+F1` leaves `ctrl+shift+F1` to the application.

## Pressing the stop key does not seem to stop it

Pressing it once has no visible effect at all — by design, a single press
belongs to the application being recorded — so the natural response is to
pause and check before pressing again. That pause has to land within
`stop_key_interval` (2.0s by default) for the two presses to count as one
run; slower than that, the first press is handed on as a keystroke and the
count restarts. A click or another key between the presses restarts it too;
moving the mouse does not, and neither does letting go of the stop key's own
modifiers and pressing them again. Recording now prints `Escape (1/2) — press again within
2s to stop.` the moment the first press registers, precisely so there is no
need to guess whether it was seen. If it is still happening with presses
close together in time, check which backend is capturing — the recording's
header says. Under `xrecord` on a Wayland session — chosen by name with
`--backend xrecord`, by setting `display`, or by an `auto` that could not use
the `wayland` backend ([why](#nothing-was-captured-at-all)) — a press landing on a genuinely
native-Wayland surface never reaches the recorder in the first place — see
`docs/developers/architecture.md#wayland-capture-evdev-not-a-compositor-protocol`.
A genuine X11 session has no such surface to lose the press to, and the
`wayland` backend has
no such blind spot either: it reads below the compositor, so the stop chord
is seen wherever focus happens to be.

**A chord with a modifier used to be unstoppable by the obvious gesture —
fixed in 0.9.1.** Pressing `ctrl+F12` twice as two separate chords puts a
`ctrl` release between the two presses, and that was neither a matching
press nor the stop key's own release, so it ended the run: the count never
passed one and the recorder logged `ctrl+F12 (1/2)` for ever. Only holding
the modifier down across every tap completed it. This affected anyone
pressing the chord, not only scripts — and it was invisible for a long time
because the default stop key is a bare `Escape`, which has no modifier.

On 0.9.1 and later either gesture works. On an earlier version, hold the
modifier across both taps: from a script that is
`gui.send_keys("^({F12 2})")`, where the modifier group holds Ctrl for the
whole group and `{KEY N}` repeats within it, rather than
`gui.send_keys("^({F12})")` twice.

**Stop the recorder as soon as whatever you were recording finishes.** A
recording left open keeps capturing everything, from every window, in
plaintext — including an unrelated window someone types into while you are
working out why the stop key did not take. `--regenerate <session>.json --to
<seconds>` trims the tail off the script afterwards. Add `--save-session
<trimmed>.json` to write a trimmed recording as well; it cannot be the input
itself — a recording is never scrubbed in place — and the original still
holds everything that was captured until you delete it.

## Text I typed came out as `SECRET_1`

Typed text is withheld from the script, and replaced by an environment variable
you supply at replay, for one of two reasons. The script says which, in a comment
above the line.

- **It went into a password field.** The comment says so. Nothing else is needed.
- **The recorder was behind live input when the typing started.** The comment
  says how far behind. Keyboard focus is read when a typed run is processed, not
  when it was typed, and reading it takes time; behind a backlog it reports where
  focus is *now*, which after a Tab is the next field. A stale answer that names an
  ordinary field while you are typing a password would put the password in the
  script, so past 0.25s behind, the recorder claims no field and withholds the text
  instead -- unless nothing that could have moved focus (a click, a Tab, Return,
  an arrow, a shortcut) was typed after it, in which case focus is still where the
  typing went and it is read normally. On Linux that check is made against what
  capture has queued; elsewhere, and past 3s behind, the text is withheld. It is
  not known to have been secret.

The second is most likely when typing fast, or when the desktop is busy — machine
typing, a replay being re-recorded, a slow accessibility tree. Typing at a human
pace keeps up. Either way the replay needs `SECRET_1` and so on set in its
environment, in the order they appear in the script's header. `--doctor` on a
desktop whose accessibility tree is slow is a fair first check, and the
`note: the recorder is N.Ns behind live input` lines printed while recording say
when it happened.

## I killed the recorder and lost the recording

Ctrl-C, `kill` (SIGTERM or `kill -INT`), a closed terminal or dropped SSH session
(SIGHUP) and, on Windows, Ctrl-Break all end a recording the same way -- including
when the recorder was started as a background job (`&`, `nohup`, a CI step), which
a shell starts with SIGINT ignored: what was captured is
collected and the script is written, as if you had pressed the stop key. A
second Ctrl-C while it collects gives up the events still queued and keeps the
rest. What cannot be caught is a signal the process never sees — `kill -9`, a
crash, or the machine losing power — and those lose the recording, because
nothing is written until the end. End a long recording with the stop key or
Ctrl-C rather than by killing the process outright.

## A coordinate click replays a title bar too high on GNOME

A click the recorder could not name -- a drawing area, an unnamed control -- is
written as an offset from its window's origin. The recorder measures that origin
through the X11 backend, which reports the client window; a generated script's
bare `pyguitest.connect()` replays it through the GNOME Shell extension when that
is installed, which reports the visible frame including the title bar. On GNOME
Shell 51.0 the two differed by 37 pixels vertically for a GTK3 window under
XWayland, so every such click landed 37 pixels too high.

Elements the recorder names are not affected, because they are found by name at
replay. For the rest, pin the session the way the recorder measured, input
backend first:

```python
with pyguitest.connect(backend=["input", "x11", "atspi"]) as gui:
```

Measured with it, a replayed recording reproduced the original's event log and
final state exactly. Detail, and why the two disagree, in pyguitest's
[troubleshooting](https://github.com/ctrondlp/pyguitest/blob/main/docs/troubleshooting.md#geometry-is-a-few-dozen-pixels-off-between-two-sessions-on-gnome).

## The check key typed into the application instead of recording a check

The check key matches *exactly*, so a held Shift silently turns a check into a
keystroke: `ctrl+1` is not matched by `ctrl+shift+1`. That is deliberate — the
application can still have the shifted chord.

A key that is *remapped by the hardware* fails the same silent way, which is why
the default is a plain digit. A laptop's bare F1 commonly sends
`XF86_AudioMute` rather than the `F1` X11 calls it, and the matcher never sees
that — so every press is recorded as an ordinary keystroke and nothing says so.
`ctrl+F1` was the default until that was measured live.

`--no-checks` turns the key off entirely and passes it through, and
`--check-key` rebinds it.

## The script clicked the wrong thing

**Up to 0.9.0, a lookup could resolve into a different application
entirely.** Generated element lookups were unscoped, and the accessible tree
on a real desktop spans every running process: on GhostBSD,
`gui.menu_item("Help")` resolved to `mate-panel` rather than the application
under test, whose own 'Help' was on screen while the panel's was not. Every
lookup is now scoped to the window-ish ancestor the recording saw — a dialog
winning over the frame behind it — so a regenerated script carries
`within=` where an older one did not. If you are reading an older generated
script, that is the difference, and regenerating from the saved session is
the fix.

**The scope is found by title, not by role.** A toplevel is the one thing
the three accessibility bridges flatly disagree about: at-spi calls a Qt main
window a `frame`, while UIA's Window control type and AX's `AXWindow` are
both `window`. A scope written as `gui.element(role="frame", name=...)`
therefore resolved on Linux and raised `ElementNotFound` on the *second
statement* of the script on Windows and macOS, before anything had been
driven. Since 0.17.0 the scope is `gui.window_element(title)`, which names no
role and answers on all three. Regenerating from the saved session is the fix
for an older script.

**A tab bar is never used as that scope.** Qt publishes a tab bar's
accessible name as its *selected tab's* label, so `role="page tab list",
name="Displays"` named whatever happened to be selected while recording and
stopped resolving the moment anything selected another tab. Combo boxes
behave the same way. Both roles are skipped when a scope is chosen.

**If it clicked a coordinate**, the window moved, resized, or opened at a
different position than when it was recorded. That is the failure mode
coordinates have; the fix is making the target findable by name — see
[Why is my script all coordinates?](#why-is-my-script-all-coordinates).

**If a click seems not to have happened at all**, and the script carried on
and exited 0, suspect the pacing rather than the target. A click sent before
the application has processed the pointer move in front of it is dropped
outright — no exception, just a control that never responded — and the same
race can lose a keystroke behind the key before it. Generated scripts are
written with `pyguitest.connect(event_delay=0.15)` wherever they drive
pointer or key input, which is what answers both; a script generated before
0.21.0 has a bare `connect()` and inherits pyguitest's zero-paced default.
Regenerating from the saved session is the fix, or add the argument by hand.
`--event-delay` raises it further for an application that needs longer —
see [recipes.md](recipes.md#pacing-the-replays-own-input).

**If it clicked a named element and got the wrong one**, two elements shared a
role and a name — two "Remove" buttons, say — and the generator could not
tell them apart. It tries to on its own first: when the elements' recorded
ancestry differs by a *named* container anywhere above them, it scopes each
one to that container automatically, emitting `within=<ancestor>` with no
edit needed.

That only fails when nothing in either element's path is both named and
unique to it — two identically structured, identically named panes, say. In
that case the notes at the end of the script carry a `WARNING:` line naming
the collision, and the generated calls are left unscoped, matching whichever
pyguitest's search finds first. Disambiguate by hand:

```python
gui.element(
    role=Role.PUSH_BUTTON, name="Remove", within=gui.window_element("Accounts")
).click()
```

Generated scripts are meant to be edited; this is one of the places where a
user adds something the recording could not know.

## The script fails at replay

**A click on a control that opens a modal dialog can hang, and the cure is
`click_via`.** The recorder captures a *pointer* click and emits an element
click, which replays through pyguitest's ladder — the accessible action where
one exists. For a button that opens a modal dialog those two are not
equivalent: the toolkit does not answer the action until the modal loop
returns, so the call never comes back. Measured both ways:
`gui.button("About TortureTest").click()` on AT-SPI raised "Did not receive a
reply", and `gui.button("Save As").click()` on UI Automation returned
`0x80131505`, a timeout. Regenerate with `--click-via pointer` to replay the
route that was actually recorded. The `auto` default is still right for
everything else, and still the default so no existing output changes.

**On the first line, with a typed exception**, that is `gui.require(...)`
working: the session you are replaying on lacks a capability the recording
used. The message names it. A recording made on X11 that used window
placement, pointer coordinates or `wait_for_idle` will do this on a Wayland
desktop that does not grant them.

**With `ElementNotFound`**, the application published different names this
time — often because it opened in a different state, or a dialog had not
appeared yet. Adding a wait is usually the fix, and the recorder's inference
did not add one because nothing observable changed at that moment.

**With `ElementNotActionable`, or a `CapabilityUnsupported` naming a pattern**,
the element the recorder named has no action to run — and the two shapes now call
for different things. A `CapabilityUnsupported` naming a pattern — *"the do
default action pattern failed on this element"* with a hex HRESULT — is a
**refusal**: the element advertises a `LegacyIAccessible` default action and its
own provider throws when asked for it, which is what a WinForms control that
declares no default action looks like from UI Automation: the MSAA bridge
exposes `accDoDefaultAction` for everything, so `actions` carries `do default
action` (which is why the generator named it at all) and the call then raises
.NET's `InvalidOperationException` (`0x80131509`). Measured live on Windows 11
(2026-09-26) on this repository's probe window: a `SysListView32` *cell* refused
while the window's `EDIT` accepted the identical call, so the shim's fidelity
varies by control and cannot be asked in advance. The fix is to act on the
*control* rather than the piece under the cursor —
`gui.element(role="list item", name="Gamma").click()`,
or `.select()` where the row offers it — and `docs/developers/status.md` records
what the recorder itself will do about the naming.

A plain `ElementNotActionable` is the other shape: the element publishes
*nothing at all*, which is what that same cell does on a platform whose shim
declares none, and **pyguitest's `Element.click()` now clicks such an element by
coordinate rather than raising** — the element stays the locator and only the
gesture falls back to the pointer, so a recording that names one keeps working
with no change to what the recorder generated. Seeing this error there now means
the element had no *rectangle* to aim at either — it is not showing, or the
backend reports none — and the message says so; `Session.click_element(element)`
is the same call spelled for an element taken straight from a backend. Both are
in pyguitest 0.14.0, with a live pass still to come. On a pyguitest older than
that, a no-action element fails at replay, so edit that one line of
the generated script to the coordinate pair the recording carries —
`gui.move_mouse(x, y)` then `gui.click()`, which is what the generator renders
for a click that has no element at all — or act on the control as above.

**With an `AttributeError` on `gui.something`**, your installed pyguitest is
older than the recording expects. **pyguitest 0.41.0 or newer is required
outright** — the floor the generated code is verified against. Generated scripts
may call `Element.expand()`/`.collapse()` or read `.selectable` directly
(0.12.0), call the `expect_` family as `Session` methods (0.9.0 and later),
double-click named elements with `Element.double_click` (0.10.0), and under
`motion = "natural"` or `"recorded"` move the pointer with
`Session.move_mouse_naturally` (0.10.1). 0.11.0 is the first release that
imports on Windows at all, and 0.14.0 is the one a macOS recording needs: before
it there is no `macos` backend for the recording's windows and elements to be
resolved through, and no `macquartz` key vocabulary for its key names to be
translated through. 0.15.0 was where the floor stood with nothing generated here
actually needing what it added -- simply the release the output was last
verified against. 0.15.1 was a real need: a script under `locators = "element"`
(the default) scopes its search with `gui.window_element(title)`, and an older
pyguitest there could resolve that call to a shell-owned decoration proxy
instead of the real window on a real GNOME/Mutter desktop, found live. 0.16.0 is
a real need in the same silent way: `gui.tap_key(...)` on Windows injected keys
that carried no scan code and no extended bit, `expect_checked` read a selected
radio button as unchecked, macOS `double_click()` sent two single clicks where
`gui.drag()` posted no drag events, and `find_window`/`wait_for_window` could
name the window behind another with the same title. None of that raises on its
own -- a script left on 0.15.1 presses a key the layout does not spell, or is
told a control is not set when it plainly is -- which is why the floor is what
it is. 0.16.1 is a patch step with the same character: on Linux,
`Element.click()` on a GTK switch or toggle button did nothing, and the `input`
backend's pointer landed one pixel short of an absolute position, so a recorded
coordinate click missed by one. 0.16.2 is a patch step with the same character
again: on macOS `Element.text` answered from a cache, so a generated
`expect_text` could assert what a field held before the recording's own write
reached it, and on Linux `windows()` listed the override-redirect popups a
window manager never manages, so a click could resolve to a drop-down instead
of the application's window. 0.17.0 is the bluntest step of the lot, and the
only one that raises on sight rather than misbehaving quietly: on a desktop
with dogtail 2.1.0 -- Debian 13 and Pop!_OS/COSMIC, both confirmed live --
`active_window()` called a camelCase alias that version had dropped, and the
pyatspi constant underneath it came from a module whose own import fails
there, so `gui.focus_window(...)` and `gui.wait_window_focus(...)` were
unusable outright. Generated scripts emit both. The same release stops a
wedged accessibility call hanging a script forever, raising
`BackendCallTimeout` instead. 0.18.0 is the release that ships
`Session.require_version`, which a script generated under `--require-version`
opens with — and the one floor step that explains itself: on an older
pyguitest that line *is* the AttributeError this section begins with, which
is exactly what the option exists to replace with a sentence naming both
versions. Older floors matter as well: `gui.button(...)` finds nothing on a
current at-spi2 before 0.5.0.

## The script waits too long, or not long enough

Timeouts come from what was actually observed during the recording, not guessed
— a 12.4 second wait becomes `timeout=13`, a pause under ten seconds still gets
the ten-second floor, and five minutes is the ceiling on any one wait. Earlier
versions multiplied each wait up instead — three times it, floor and ceiling
included — which left the timeout unreadable beside the comment above it and
quietly absorbed a replay machine slower than the one that recorded. Nothing is
absorbed now: if that machine needs longer, the number to edit says how long the
wait took. It is a plain literal in a plain script.

That is the fix for one script. For a whole suite that consistently needs more
than a plain reading gives — CI hardware slower across the board, or a wait
you would rather fail fast than sit out — `max_timeout` (`--max-timeout`) and
`timeout_factor` (`--timeout-factor`) change the rule generation-wide instead
of every file by hand: `max_timeout` moves the five-minute ceiling, and
`timeout_factor` above 1 buys the same blanket tolerance the old default did,
at the same price — a wait's two numbers stop agreeing, and the generated
header says so, naming the multiplier in force rather than claiming a plain
rounding it is no longer doing. See
[config.example.toml](../config.example.toml) to set either from a config
file, or `pyguitest-recorder --help` for the flags.

If a pause became `gui.wait(...)` with a comment saying why, that means
nothing observable changed while it waited — no new window, no new element.
That is the application not making its progress visible, and
[testable-guis.md](testable-guis.md#7-make-busy-and-ready-visible) is the fix
at the source.

To try different inference rules without re-recording, keep the `.json` and
[regenerate](recipes.md#record-once-regenerate-forever).

## A window is found by title and the title changed

Window titles drift — GNOME Text Editor renames its window the moment the
document has content. Where the recorder can tell that happened, the script
does not match on the title at all: it matches the application id instead, as
`gui.expect_window(app_id="org.gnome.TextEditor", timeout=10)`, and no helper
is written into the file to do it. A window whose title never changed still
matches by title, which is the thing a reader recognizes.

If a replay then fails to find a window that is plainly on screen, check the
app id the script asks for before anything else. A window has two possible
identities and they do not always agree — the `xdg_toplevel` app id on
Wayland, the class half of `WM_CLASS` on X11 — so a recording made one way can
name a window the other way never shows; see
[testable-guis.md](testable-guis.md#which-value-is-the-app-id). Failing that,
the call takes an ordinary title or pattern, and these files are meant to be
edited — that is what they are for.
