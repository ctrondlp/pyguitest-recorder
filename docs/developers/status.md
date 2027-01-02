# Status and known gaps

What has actually been run, and what is still missing. Following pyguitest's
own convention of saying which parts are verified and how, rather than
claiming everything works.

**Early, but the engine is complete and every path has now been run.**

| Part | State |
|------|-------|
| Canonical event model, JSON round-trip | tested, on CI |
| Semantic analyzer (clicks, drags, text, hotkeys, pauses) | tested |
| Synchronization inference | tested |
| Checks (the check key, and what they generate) | run live, with a negative control -- see below |
| Script generator + API validation | tested against the installed pyguitest |
| Configuration (TOML, XDG, precedence) | tested |
| CLI (`--doctor`, `--regenerate`) | tested |
| Window/title-drift resolution | tested; drift fix found by a live recording |
| XRecord decoding, keysyms, teardown | tested against synthetic X events; text in nine scripts run live -- see below |
| The control set (combo, tabs, tree view, menus, radio, check) | run live against `scripts/gtk_probe_window.py` |
| Redaction of a real password field | run live, all three modes |
| XRecord capture of a real application | run live, here and on CI runners |
| win32 capture (low-level hooks, keysyms, `ToUnicodeEx`) | run live on Windows 11 -- see below |
| AT-SPI element resolution | run live against a real accessibility bus; same-process multi-window case run live -- see below |
| The click that dismisses a modal dialog | run live on a real GTK modal, measured with the fix and with it switched off -- see below |
| Whether a typed run replaces a field's value or goes in at a caret | run live on a real GTK entry, both cases -- see below |
| Focus-based targeting for typed text | run live; names a GTK4 field |
| Drag, window switching, save/regenerate | run live |
| Record-and-replay round trip on X11, with verification | run live on a private Xvfb -- see below |
| macOS capture (event tap, keycodes, availability) | run live on a granted macOS 26.7 Mac over SSH -- translation, modifier flags and teardown measured; see below |
| macOS record -> generate -> replay -> re-record | run live on the same Mac -- two recordings, two generated scripts, compared event by event; see below |
| macOS window/element context (which backends, and the wording of every note) | run live on the same Mac -- `probe_context` and a full round trip, both halves resolving, no notes; see below |
| wayland (evdev) capture, decode, coordinate scaling | tested (virtual uinput round-trip + fake-event decode); run live on all five fleet compositors -- KWin, GNOME/Mutter, COSMIC, Hyprland, niri; see below |
| wayland record -> generate -> replay, auto fallback, `--doctor` | run live on native-Wayland KDE Plasma 6 and GNOME Shell 51 sessions -- see below |
| Keyboard attribution on native Wayland (`resolve_keyboard`) | run live on KWin and GNOME Shell 51 -- 122/122 keystrokes named the application, replay exit 0; see below |
| win32 hook health (a hook Windows removed silently) | run live on Windows 11 -- a real hook removed by hand, reported 2.7s later; see below |

## A PIN typed on the keypad, measured both ways (2027-01-01)

Found in review and confirmed on a live X11 session (FreeBSD, XFCE, a Qt
window with one unnamed password field). The same run was made twice with
one variable changed — the recorder tree — and everything else held: a click
into the field, Num Lock on, the keypad's 1, 2, 3 and 4 as real key events,
Num Lock off, the stop key.

- **Before:** the script held `gui.tap_key("KP_1")`, `"KP_2"`, `"KP_3"`,
  `"KP_4"` — the PIN, in order, in clear. The field was resolved as
  `password text` the whole time (the click into it is reported as "recorded
  on password text"); redaction never ran because a keypad digit arrived
  with no text, and only a run of text carries the sensitive flag.
- **After:** the same four presses are one `gui.type_text(SECRET_1)`, and no
  `KP_` name reaches the script or the session file.

The session file still holds the typed text, as it does for every withheld
run and as the save-time notice says: redaction is a property of the script.

## A password typed into a hung application (2027-01-01)

Measured on a live X11 session (Cinnamon, a Qt window with a text field and a
password field). Each run clicked and typed into the text field, pressed Tab to
reach the password field, stopped the application and typed the password.

| | Before | After |
|---|---|---|
| application never stopped | withheld | withheld |
| stopped, resumed later | in the script, as text for the other field | withheld, with a note |
| stopped, then ended | in the script, as text for the other field | withheld, with a note |

Clicking the password field instead of pressing Tab was withheld in every run,
before and after, because the click had already named it. Two things were
needed: pyguitest 0.41.0 refuses to say where focus is when the active
application does not answer, and the recorder takes that refusal as a reason to
withhold.

## Record and replay, compared by what the application ended up with (2027-01-01)

One Qt form recorded and replayed on KWin, Cinnamon, Hyprland, COSMIC, GNOME,
Windows 10, macOS 26.7 and XFCE on FreeBSD: two text fields, a password field,
a check box and a window that renames itself. The form wrote its own state out
after the recording and again after the replay, and the two were identical on
every one. On niri the text and the password replayed right, but the clicks
there were made through the accessibility layer, which sends no input events to
record.

What the runs found, each fixed and run again:

- On macOS a password field reported itself as an ordinary text field, so **the
  password was written into the script**. It is now withheld, both by role and,
  failing that, by a value that shows only mask characters.
- On macOS, keys sent by another program were recorded with the wrong shift
  state. The text is now worked out from each event's own modifier flags.
- A password typed in two parts replayed only the second part, because
  `set_text` replaced the first.
- A window that changed its title a moment after opening was looked up once and
  missed. Generated lookups now wait for it.

## The pointer-confidence note, and the false positive it started as (2026-11-24)

The note `start` writes when nothing can correct a delta-tracked pointer
position. Measured on Debian 13 (GNOME/Wayland) and Pop!_OS (COSMIC), both of
which present **both** kinds of pointer -- an `ImExPS/2 Generic Explorer
Mouse` (relative) *beside* a `VirtualBox USB Tablet` and a `VirtualBox mouse
integration` (both absolute, screen-mapped). That combination is what made the
live run worth doing.

Three device sets per box, each the live form of a case the unit tests cover
with fakes:

| device set | position source | note |
|---|---|---|
| the auto-picked set (holds the tablet) | read from the absolute device | silent |
| keyboard + the PS/2 mouse, named explicitly | delta-tracked from a screen-centre seed | fires |
| the keyboard alone | no pointer opened | silent |

**The first cut got the first row wrong on both boxes.** It asked the question
per device -- "any pointer with no range of its own" -- and the relative mouse
in the auto-picked set answered yes, so the note went onto recordings whose
coordinates came from the tablet and were exact. One shared `_pos` serves every
device and an absolute device re-stamps it from its own reported value, so the
gate now matches the sentence it emits ("no absolute pointer device"): a
pointer has to have been opened, and `_abs_ranges` has to be empty. A warning
that appears on every recording a machine makes is worse than no warning.
3/3 on both boxes after the fix, and `tests/test_wayland.py`'s
`test_a_relative_mouse_beside_an_absolute_device_is_silent` holds the row that
failed.

The residual is recorded in `_has_untracked_relative_pointer` rather than
papered over: a desktop with both a relative mouse and a drawing tablet stays
silent, and if only the mouse is used `_pos` drifts with nothing touching the
tablet to correct it. Answering that truthfully needs the recording to have
happened, and the start-time note exists to be read before one.

**The cursor source cannot be believed at `start` either, and a review round
closed that (2026-11-24, unit-verified).** Enabling `screencast_cursor`
suppressed the note outright, but the source can fail to spawn, be denied
consent, or simply never deliver -- and every one of those leaves the
position on the same tracked seed the note exists for. A spawn failure is the
only outcome `start` can see (`CursorSource.start()` returns False); consent
and the first position arrive after it returns, so `stop` owns the rest: a
`_cursor_stamped` flag records whether `_stamp` ever took a real position,
and `stop` raises the note when the source stamped none and no absolute
device stood in. A source that delivered and then died mid-recording stays
silent -- its early positions corrected the track. `tests/test_wayland.py`'s
`TestPointerConfidenceNote` covers spawn-failure (and its absolute-device
exemption), never-delivered, delivered-then-died, and the one-note-per-run
invariant; the spawn-failure and never-delivered cases fail with the fix
reverted.

## The targeting summary, measured where it should disagree (2026-11-24)

The summary is generation-time arithmetic and cannot be wrong in an
OS-dependent way, so what was worth measuring is whether its numbers carry
information. Run against the real resolver and the real accessibility tree on
three desktops, aiming at a GTK fixture's own controls:

| desktop | named an element | window-relative | screen coordinate |
|---|---|---|---|
| GhostBSD 15.1, X11 | 9 of 9 | 0 | 0 |
| Debian 13, GNOME/Wayland | 0 of 12 | 0 | 12 |
| Pop!_OS, COSMIC (native Wayland) | 0 of 12 | 0 | 12 |

So it does distinguish them, and starkly. **What the two Wayland rows measure
is worth stating exactly, because it is not only "Wayland cannot name a
button".** On both, the session's window list came back *empty* while AT-SPI
saw the frame perfectly well (`('frame', 'Live Probe')`), and with no window
list to place a window-relative rectangle against, pyguitest refuses
`ELEMENT_GEOMETRY` outright -- its refusal names that exact cascade. A control's
own centre is therefore unaskable there, so those rows aimed at a grid over the
area the fixture was placed in instead. The reading is honest about what a
recording on such a session would get, but the cause is as much a missing
compositor window driver (the GNOME Shell window-control extension inactive on
the Debian box; COSMIC's driver reporting nothing) as it is Wayland's element
naming -- a pre-existing gap this summary reports rather than one it found.

The X11 row is the one that exercises the summary's good case end to end: every
one of the nine controls resolved to a named element, and the line reads "every
one of them survives the window moving". The all-screen-coordinate rows
exercise the self-contained wording ("survives none of that: not the window
moving, ...") that stands in for the dangling "none of those" when no
window-relative point is in the file.

## The modal dialog, fixed and measured both ways (2026-11-21)

**The gap this file has carried since 2026-09-23 is closed.** The section
further down ("A modal dialog: found, reproduced, and **not** fixed") is the
record of finding it; this is the record of fixing it, and of watching the
defect happen on the same desktop with the fix switched off.

A private Xvfb with its own accessibility bus, `scripts/gtk_probe_window.py`
as the application, and the interaction the earlier run characterised: click
`Confirm`, which raises the modal `Confirm Action`, then click that dialog's
`OK`, which dismisses it. Both presses were driven by XTEST and resolved by a
real `Recorder` against a real AT-SPI bus. Two passes in one run, the second
with `_transient_over` stubbed out, which is the behaviour before the fix.

Without the fix, press 2 -- the click that dismissed the dialog, aimed at
`OK`'s own measured rectangle -- was recorded as:

```
press 2 at (404, 354)  -> window 'Modal Probe', element check box 'Enabled'
```

A **check box** in the parent window, at the same point the dialog's button
had been. Worse than the original finding's `button 'Confirm'`: a generated
script would not merely have missed the dialog, it would have toggled a
control nobody touched, and reported success.

With the fix, the same press:

```
press 2 at (404, 354)  -> window 'Modal Probe', element None
    reason: a 'Confirm Action' dialog was over this point a moment before
            this click, and the click that dismisses a dialog is consumed
            after it has gone -- so what is named here is whatever the
            dialog was covering
```

Press 1 is refused in both passes, by the toplevel check that found this in
the first place, and that refusal is where the memory comes from: it is the
only moment the resolver sees the dialog at all, so the rectangle is looked
up then, once, rather than by listing windows on every click. Reproduced
twice, identically.

**What this run cannot show.** Whether the *replay* then dismisses the dialog.
A GTK toplevel under no window manager never takes keyboard focus on this
server -- measured separately below -- and a replay of this script needs the
window focused for its own keystrokes; the coordinate half of the argument
(the fallback point is relative to the parent, and the dialog opens in the
same place) is reasoned from the recorded geometry rather than replayed here.

## The same two fixes, taken to the fleet (2026-11-21)

The private-Xvfb runs above are one bridge on one machine. These are the same
two changes measured on the three bridges and the two other platforms the
package claims, and two of the five results changed the code.

### Debian 13 / GNOME, XWayland client, real window manager

The thing a bare X server cannot test: a pointer click that genuinely focuses
a field and places a caret in it.

- **Typing: the generated script is accurate, by its end state.** Recorded
  clicking into the empty `Name` entry and typing `hello`, then clicking past
  the end of that text and typing `xy`. `prior_text` read `''` then `'hello'`;
  the script came out as `set_text("hello")` for the first run and, for the
  second, the kept coordinate click plus `gui.type_text("xy")`. Replayed
  against a *fresh* window it left the entry holding **`helloxy`** -- the same
  string the recording produced, where `set_text("xy")` would have left `xy`.
- **The modal attribution did not need the fix here, and was not harmed by
  it.** The same "click Confirm, then OK" interaction resolved *correctly*
  with the fix and with `_transient_over` stubbed out: both runs named
  `button("OK")` scoped to `Confirm Action`. So the misattribution is a race
  the recorder can also *win* -- on this box it consumed press 2 before GTK
  had destroyed the dialog, where on the Xvfb box it did not. The fix is a
  safety net for the losing case and costs nothing in the winning one.
- **The replay did not dismiss the dialog -- found, diagnosed and fixed.** The
  generated script named the right controls and still left the modal open,
  ten seconds later and at the end of the run. Two defects underneath, one on
  each side:

  **1. `click(via="pointer")` moved no pointer at all** (fixed in pyguitest
  0.27.0). Four routes against the same button, each from a fresh window:

  | route | pointer | dialog opened |
  |---|---|---|
  | `move_mouse(centre)` + `click()` | (587,231) -> (360,357) | yes |
  | `gui.click_element(element)` | (587,231) -> (360,357) | yes |
  | `element.click(via="pointer")` | **(587,231) -> (587,231)** | **no** |
  | `element.click()` (the ladder) | unmoved (action route) | yes |

  The pointer route tried dogtail's own click first and fell back to the
  session's pointer only when dogtail *raised*; on this compositor dogtail
  injected nothing and raised nothing, so the fallback never happened. The
  order is now the session's pointer first. Re-measured after the fix: all
  four routes land. The *default* ladder reaches the same rung whenever an
  element publishes no clickable action, so those clicks were going nowhere
  here as well -- measured after the fix on an action-less element, with the
  pointer parked at (20, 20): `click()` left it exactly at the element's
  centre.

  **2. The *opening* click must not go through an accessible action** (fixed
  here). With the pointer route working, both routes dismiss the dialog --
  `via=action` and `via=pointer`, measured -- which located the real fault:
  it is not the dismissing click but the one that *opens* the modal. A GTK
  dialog runs its own nested loop inside the handler of the action that
  opened it, so the at-spi bridge in that process never returns from that
  call and every later action queues behind it. The generator now renders a
  click the recording shows opened a window as `click(via="pointer")`.

  End to end after both fixes, on a fresh window: `replay exit: 0`,
  `windows after the replay: ['Live Probe']`, **the modal was left open:
  False** -- where the same scenario before them ended with
  `['Live Probe', 'Confirm Action']`.

### Windows 11, UI Automation

Two measurements, and the first one changed the code.

- **A modal publishes the role a main window publishes.** A `MessageBoxW`
  dialog and this repo's own probe window both resolved to
  `('window', <title>)` in an element's ancestry -- so `TRANSIENT_ROLES`, an
  at-spi vocabulary, can never fire here. What does tell them apart is the
  window class, which `Window.app_id` carries on this platform: `#32770` for
  the dialog, `PyguitestRecorderProbeWindow` for the frame. `DIALOG_CLASSES`
  is that signal, and the dialog memory now reads role *or* class.
- **With that, the sequence was measured here both ways.** One process owning
  a main window and the `#32770` modal it raises -- this repo's own Win32
  fixture with its push button changed to raise one -- the pointer resting on
  the dialog's `OK` and then clicking it. The hover is where the dialog gets
  remembered (`remembered: ['Confirm Action']`, which on this platform can
  only have come from the class), and a point the dialog had covered, resolved
  while that memory was live, answered:

  ```
  with the fix:  window 'Modal Fixture', element None
                 reason: a 'Confirm Action' dialog was over this point a
                 moment before this click ...
  without it:    window 'Modal Fixture', element menu item 'Actions'
  ```

  A menu item a generated script would have *activated*. Two things the run
  also settled, both worth knowing before the next probe is written here:
  Windows places a message box where it likes -- here mostly outside the
  window that owns it, on a 125%-scaled display, so the point the dialog's own
  button sat at is refused by the pid check rather than by this -- and the
  two-second memory is shorter than a probe that prints diagnostics between
  the click and the resolve, which is why the first attempt refused nothing.
- **A field's prior text is readable.** `element_text` answered `'hello'` both
  by the target's point and off keyboard focus, so `prior_text` -- and with it
  the choice between setting a value and typing at a caret -- works on this
  bridge too.
- The suite runs clean from the deployed tree (1394 passed, 23 skipped before
  the class work, 1399 after it).

### macOS 15.8.1, the Accessibility API

**Closed the same day, with a fix on each side.** The first measurement said
the memory could not fire here at all: a dialog resolved to an element whose
nearest toplevel was `('window', 'alert')` — the same `window` role Windows
gives — while its window-list entry carried an *empty* title and the owning
process as its `app_id` (`UserNotificationCenter`). Two separate causes, and
both are now fixed:

- **pyguitest reported every Mac modal as a plain `window`.** Read straight
  off the live tree: the dialog is `role='AXWindow'
  subrole='AXSystemDialog' title='' roleDescription='system dialog'`, a
  Terminal window `AXWindow`/`AXStandardWindow`. `AXDialog` and
  `AXSystemDialog` had been in pyguitest's role table since its macOS backend
  landed and never matched anything, because they are *subroles*.
  pyguitest 0.27.0 consults `kAXSubroleAttribute` for a window, and
  `gui.elements(role=Role.DIALOG)` now returns the modal where it returned
  nothing. With an older pyguitest installed a Mac dialog is still a `window`
  and the memory does not fire — the behaviour this file recorded before,
  degraded rather than broken.
- **This side required the names to agree.** `_remember_transient` compared
  the element's toplevel name with the window's title, and here one is
  `'alert'` and the other `''`. Only a real disagreement stops it now.

**A Mac dialog's title depends on who owns it, and both shapes now work.**
The empty title above is the shape macOS gives a dialog it routes through
`UserNotificationCenter` -- which is what happens for an application that is
not frontmost. A dialog owned by the application itself carries its title
normally: measured on the same box, `title='Confirm Action'
app_id='Terminal'`, `elements(role=Role.DIALOG)` returning
`('dialog', 'Confirm Action')`, and -- the part a generated script depends on
-- **`gui.window_element("Confirm Action")` resolving to that dialog**, with
its `OK` and `Cancel` buttons findable `within=` it. That scoping is new on
this platform: before the subrole fix the dialog answered `window`, so a
`window_element` lookup could not tell it from the application window behind
it. `focused()` still answers a widget rather than a toplevel, which is the
other thing a role change could have broken.

With both in place, measured live on 15.8.1: the pointer rests on the
dialog's own button (`hover -> element push button 'Allow'`), the dialog is
remembered (`remembered: ['alert']`), and the point it covered — resolved
after the dialog has gone — comes back refused, naming the dialog in its
reason. The hit test inside a Mac dialog does name widgets, which is what
makes the free half of the memory reachable there: `element_at` answered
`push button 'Allow'`, labels and images, all with
`(('application', 'UserNotificationCenter'), ('dialog', 'alert'))` as their
ancestry. The suite runs clean from the deployed tree (1330 passed, 87
skipped before this work, 1335 after it).

One harness note for the next run here: `osascript`'s own `display dialog`
never reaches the logged-in session from an SSH shell (that is the
`Background` launchd domain), so the dialog has to be told to an application
already in the session — `tell application "Finder" to display dialog …` —
and which *window* carries it then depends on what is frontmost: macOS routes
a background app's dialog through `UserNotificationCenter` and a frontmost
app's through the app itself. Look for a window the list did not have before,
not for a particular owner. Terminating an `osascript` that is holding a
modal can also leave Finder refusing the next one for a while.

### Both suites, both trees, on all four (2026-11-21, after the fixes)

The two platform fixes above are a pyguitest change and a recorder change
together, so both trees were deployed to each box and both suites run from
them -- `pyguitest 0.27.0` first on the path, since the recorder's `PROFILE`
test ties itself to the *installed* pyguitest:

| box | pyguitest suite | recorder suite |
|---|---|---|
| FreeBSD 15.1 | 2953 passed, 68 skipped | 1494 passed, 3 skipped |
| Debian 13 (GNOME) | 2993 passed, 28 skipped | 1570 passed, 7 skipped |
| macOS 15.8.1 | 2932 passed, 89 skipped | 1349 passed, 88 skipped |
| Windows 11 | 2663 passed, 112 skipped | 1414 passed, 23 skipped |

**What is verified live and what is not.** The dialog memory's *fix path* is
measured on all three bridges: at-spi (the Xvfb run and Debian), the Windows
class route, and macOS. The *contrast* -- the defect happening with the fix
switched off -- is measured on at-spi and on Windows; on macOS it is not,
because that box serves one AppleScript dialog at a time and a second pass
queues behind the first, so the stubbed run never got a dialog of its own.
The macOS shape is covered by `tests/test_resolver.py`'s
`TestTheSameDialogAsMacosPublishesIt`, built from the live measurements
above.

Two holes the review round closed are verified at the unit level, not live:
the nested-dialog case (dismissing dialog B over dialog A no longer names A's
button -- only the *same* still-open dialog is exempt from the memory) and
the native-Wayland one (the effect/focus fallbacks no longer run for a
dismissed-dialog refusal, which would have handed back the very name the
memory refused -- reachable on GNOME Shell, where `element_at(pid=)` lets the
memory engage on native Wayland). Both regression tests fail with the
respective guard removed; the Wayland one is worth a live pass on a GNOME
Wayland session when one is next up.

### FreeBSD 15.1

The new nightly CI job's own steps, run on a real box rather than trusted:
`python3 -m ensurepip` answers (pip 25.0.1), `pip install -e '.[x11]' pytest`
resolves pyguitest 0.26.1 from PyPI and builds this package editable, and the
suite passes -- **1474 passed, 3 skipped**, comfortably over the job's floor.
The one correction it forced: `python3` there is **3.12**, so the job's
fallback package name is derived from the interpreter rather than written as
`py311-pip`, which would have installed pip for a Python the job does not use.

## Typing into a field that already held text (2026-11-21)

`TextInput.prior_text`, measured on a real GTK entry on the same private
server. The question it answers: whether replacing a field's value is the same
act as typing into it. For an empty field it is -- both leave the field
holding exactly what was typed -- and for a field with something in it, it is
not.

Two runs into `gtk_probe_window.py`'s `Name` entry, in one recording:

| run | field held before | `prior_text` read | generated |
|-----|-------------------|-------------------|-----------|
| typed `hello` | `''` | `'h'` | `gui.text_field("Name", within=…).set_text("hello")` |
| typed `xy`, caret at the end | `'hello'` | `'hellox'` | `gui.type_text("xy")` |

The entry ended holding `helloxy`, which the generated script reproduces;
`set_text("xy")` -- what the generator wrote for that run before this change
-- would have left it holding `xy`.

Both reads caught the race the field's own docstring names: the read happens
as the run opens and the application had already taken the first character
(`'h'`, `'hellox'`). A re-run on Debian, where the recorder was running a
second or so behind live input, read the *whole* post-run value instead
(`'hello'` for the run that typed `hello`, `'helloxy'` for the run that typed
`xy`) -- and both decisions still came out right, because "a prefix of what
was typed" covers an equal string as well as a partial one, and a value
*longer* than what was typed can only mean the field already held something.
The prefix rule is therefore not only about the first character: it is what
makes the answer independent of how far behind the read happened to be. That is why a value which is a *prefix* of what was
typed reads as the empty case -- the first run is exactly that shape, and
rendering it as a replacement is correct, since the field did end up holding
`hello` and nothing else.

**Two things this run measured about the harness rather than the recorder**,
both worth knowing before the next live check is written here:

- **A GTK toplevel under no window manager never takes keyboard focus.** On
  this private server neither a pointer click into the entry nor typing over
  it reached the widget at all (`Element.focused` stayed False, the entry
  stayed empty), while `Element.focus()` through AT-SPI focused it and the
  typing then landed. So the runs above were focused through AT-SPI, and the
  caret-placing *click* -- the other half of the fix -- is covered by the
  suite rather than by this run. `live-capture-check.py` types into its own
  application the same way and is subject to the same limitation: its typed
  text lands only where the toolkit focuses an entry on map, which zenity does
  and this probe window does not.
- **`Element.focus()` on a GTK entry selects the whole value**, so typing
  straight after it replaces the text rather than appending -- which is a
  whole-value replacement, correctly rendered as one. The append case above
  needed an explicit `End` first, and that is the gesture a pointer click
  makes.

## Wayland: the evdev backend run live on KDE Plasma 6 (2026-10-27)

The fourth capture backend's first full validation, on a native-Wayland
KDE Plasma 6 / KWin session, driven remotely with the session environment
exported. Everything below used the project's own replay stack as
the input source -- pyguitest's uinput devices are real `/dev/input` nodes, so
an injected session is captured exactly as a human one would be.

**`--doctor`, both verdicts.** With `backend = "wayland"`:
`capture: wayland-evdev (available)`, window context yes, element context yes,
`verdict: ready to record, and clicks will be named`. With an invalid
setting (`display = ":1"` alongside the wayland backend) the doctor -- and any
recording attempt -- refuses *before* capture with the full sentence naming
the setting and the fix, which is the contract: a parameter the backend cannot
honour is stated up front, never silently dropped.

**Record -> generate -> replay, through `auto`.** Config said `backend =
"auto"` with no `DISPLAY` in the environment; the fallback selected the evdev
backend and the generated header says so (`Capture: wayland-evdev`,
`Recorded on: wayland (kwin, KDE)`). The recorded session -- three Tabs, typed
text, one pointer click on the fixture's `Primary Action`, Escape twice --
came out as:

- the Tab taps with their observed inter-key waits;
- `gui.type_text('hello')` (focus was on a button, so the field is honestly
  unidentified and the verbatim-text warning is in the notes);
- `gui.expect_window('TortureTest', timeout=10)` for the 1.98s the recording
  observed, then a **window-relative** click: the absolute coordinates came
  from the VM's absolute tablet device's units scaled through its absinfo range
  to the screen the DRM connector reports (1280x800, agreeing with
  kscreen-doctor), and the resolver attributed them to the fixture's window.
- The stop chord ended the stream (`Escape (1/2) -- press again within 2s`).

The generated script **replayed with exit 0** on the same session.

Element *naming* for the click degraded to window-relative coordinates by the
known pyguitest platform caveat -- AT-SPI extents on native-Wayland clients
are window-relative, so a screen-coordinate hit test cannot be trusted there
-- which is the resolver doing what it documents, not a capture gap; on
XWayland clients the naming path is unchanged. Keyboard-focus attribution on
pid-less window backends (kdotool's KWin UUIDs publish no pid) resolves by the
focused element's own ancestry title since this same change, with the
recorder's own-terminal exclusion preserved by the element's pid.

Keys are decoded under the session's real layout through `libxkbcommon`
(`backends/_xkb.py`, bound by ctypes against `libxkbcommon.so.0` -- a core
desktop library -- so there is no build dependency and no PyPI package that
would need `-devel` headers; it falls back to the fixed US table only where
the library will not load). `xkb_state` tracks every modifier itself, so
Shift, AltGr/level3 and Caps are handled, and it yields both the X keysym name
and the UTF-8 character. Verified against a forced German layout: the QWERTZ
Y/Z swap and `;`->`odiaeresis` (`ö`) decode correctly (tests/test_xkb.py).
The layout is read from libxkbcommon's `XKB_DEFAULT_*` resolution; reading the
compositor's active keymap over `wl_keyboard` is a later refinement.

Remaining limits, stated where users will meet them (getting-started):
relative-mouse positions tracked from the screen centre (absolute devices --
tablets, every VM -- are exact), and whole-machine capture, so the privacy
note applies with full force.

**The relative-mouse absolute-position scaffold (ScreenCast).** The one source
of a bare-metal relative mouse's true absolute position on Wayland is the
ScreenCast portal's cursor metadata over PipeWire. `backends/_screencast.py`
is the process-isolated front for it: `CursorSource` spawns a helper
subprocess and reads `x y` lines, tolerating garbage, silence or a crash
without ever raising into the recorder (tested). `_screencast_portal.py`
implements the portal negotiation -- CreateSession / SelectSources
(cursor_mode = metadata) / Start / OpenPipeWireRemote -- and `_pipewire.py` is
the PipeWire cursor *reader*: it binds `libpipewire-0.3.so.0` through ctypes,
hand-builds the SPA pods the stream needs, connects an input stream to the
portal node, requests `SPA_META_Cursor` on the buffers, and emits each
`spa_meta_cursor` position. **Validated live on GNOME 51 Mutter**: real cursor
positions stream end-to-end through the production path (`CursorSource` ->
helper -> `open_cursor_stream` -> reader), 500+ positions tracking the mouse.
Two things that cost real debugging and are worth keeping written down: the SPA
`spa_type` enums start at a `START=0` sentinel, so `SPA_TYPE_Object` is **15**
(14 is Struct) -- getting this wrong makes `pw_stream_update_params` reject
every pod with `!spa_pod_is_object`; and the requested cursor-meta *size* range
must reach Mutter's fixed `CURSOR_META_SIZE(384, 384)` (~590 KB) or the meta is
silently dropped from the buffer (a 256x256 max was below it). The reader lives
in the helper process precisely so a ctypes mistake -- a wrong offset is a
segfault, not an exception -- can never reach a recording. It is wired into the
recording path behind the **`screencast_cursor`** opt-in (default off): when
set, `_choose_wayland` builds a `CursorSource`, the `WaylandCaptureBackend`
starts and stops it, and while it has a position `_stamp()` puts that true
position on every click, scroll and motion instead of the centre-seeded
delta-tracked one. Off, the backend is byte-for-byte unchanged. It is opt-in
rather than automatic because it raises a consent dialog (so it cannot run
unattended) and is only needed for a bare-metal relative-only mouse -- every VM
pointer and tablet is absolute and already exact. Validated end-to-end on GNOME
51: a captured click came back stamped with the live ScreenCast cursor position
through the real `CursorSource` -> backend path, and a denied/absent source
degrades to the delta tracking rather than failing.

**Naming a click on native Wayland, and the validation wall.** `element_at`
is refused on native Wayland (a client is not told its screen position), so a
click is named from what the toolkit publishes, not a coordinate hit-test. Two
paths, both gated to the wayland backend and both strictly additive -- they
only ever turn a bare coordinate into a name, never change another platform:
- *Focus* (`DesktopResolver._focus_element_in`): a focus-taking control (an
  entry, a checkbox) holds keyboard focus after a click, and `focused()` names
  it. This is the path the Password field above was named through.
- *Effect log* (`windows/atspi_effects.py`): a tab, combo, list or tree item
  publishes a selection event when chosen. Measured on the Qt bridge, that
  event's source is the *container* (a page-tab list, the tree), so the log
  unwraps the selected *child* -- `_widget_of` -- which is the widget acted on.
A plain push button publishes no observable event and the resolver's `_belongs`
check rejects the container focus it does see, so it stays an honest
coordinate -- which is the right answer, not a wrong name.

The validation wall is the test method, not the code: **injected pointer
clicks do not land on KWin Wayland.** Measured here -- `gui.click()` (uinput)
left the fixture's status unchanged while the AT-SPI *action* click updated it
("Clicked: Primary Action") -- which is the same uinput-pointer gap the torture
fleet documents, and why its drivers click through actions. uinput *keyboard*
does land (the 504-keystroke run, the named Password field prove it), so the
keyboard and focus paths are validated; the effect-log click path is built and
unit-tested but cannot be exercised by injection here (an AT-SPI action bypasses
the input layer, and libei/eiinput injection bypasses `/dev/input`, so neither
is both landable and capturable). It needs a real human click, or a Wayland box
whose uinput pointer lands -- the fleet session.

**Repeatability and two limitations the repetition found.** Five back-to-back
record -> generate -> replay cycles on the same session all came out identical
and all replayed exit 0. The first pass exposed two gaps the single run above
had not, both now fixed with hardware round-trip tests and re-verified 10/10
pixel-exact (the recorded click reconstructs to the injected pixel, delta
(0,0)):

- *A click with no motion before it stamped (0, 0).* The recorder knew the
  pointer's position only from motion it had observed, so a click onto a spot
  the pointer was already at -- the second and later cycles, which aimed at the
  same control -- carried the origin. Fixed by seeding the position from the
  absolute device's *current* value at `start`, so the first click lands where
  the pointer actually is even with no motion first.
- *A device appearing mid-recording was missed.* Auto-picked capture now
  rescans `/dev/input` every couple of seconds, so a mouse plugged in or a
  tool's uinput device created after capture began is picked up rather than
  silently dropped -- which is also how the long run below captured the
  driver's device, created after the recorder started.

**A full torture driver run recorded end to end.** The 105-control KDE torture
driver (`drivers/kde.py`) was recorded through `backend = "auto"` from start to
`all controls verified` (exit 0, 393 s). The recorder captured **542 events
(511 observed, 31 inferred)** with no loss across the whole run and generated a
100 KB script that compiles. The driver drives most controls through AT-SPI
*actions* (no input events exist for those), so the script is the driver's
**keyboard** stream -- 504 `tap_key`, 2 `type_text` -- which is the right
answer: an input recorder records input, and an action is not input. One of
those `type_text`s was the fixture's **Password** field, which the recorder
recognised and both element-named and redacted:
`gui.text_field('Password').set_text(SECRET_1)` with
`SECRET_1 = os.environ["SECRET_1"]`. With that variable supplied the 504-key
script **replayed exit 0**; without it, replay stops at the missing variable,
which is fail-closed redaction working, not a defect.

## Wayland: the same capture on five compositors (2026-10-28)

"It records every compositor identically because it goes through none of them"
is the design claim, and it was run rather than argued: the hardware
round-trip -- a virtual uinput device injected below the display server,
captured back through the real `WaylandCaptureBackend`, and decoded -- ran
live on every Wayland compositor in the test fleet. **KWin** (the full suite
plus a second record -> generate -> replay over SSH), **GNOME/Mutter** (the
workstation runs above, plus a kernel-only round-trip on a bare Debian 13),
**COSMIC** (full suite, 1238 passed, round-trip repeated), **Hyprland** and
**niri** (the complete `test_wayland.py` hardware-and-decode module, 29/29 on
each -- for niri, the first live validation of anything in this project on
that compositor). Typed text comes back decoded, clicks come back as
press/release pairs, on every one of them.

Two facts the fleet taught, now encoded in the suite:

- **The `input` group is not one grant but two tiers.** Reading
  `/dev/input/event*` -- all that *capture* needs -- is the `input` group or
  an ACL. *Writing* `/dev/uinput` -- what the round-trip's input synthesis
  and pyguitest's own replay need -- is a separate permission: Pop!_OS and
  KaOS ship a logind uaccess ACL that grants it to the seated user, while
  Arch leaves the node `root:root 0600`, where it takes a udev rule
  (`KERNEL=="uinput", GROUP="input", MODE="0660"`) or a per-boot `setfacl`.
  A box can therefore capture but not synthesize, and the suite's skip guard
  distinguishes exactly that.
- **A fresh uinput device's event node appears asynchronously** (udev
  creates it after the device exists), so probing capability by creating a
  device races -- it once skipped a fully-permissioned box. The guard now
  checks node *access* directly (`os.access`, which honours those ACLs), and
  the harness waits out the node's appearance instead of reading a path that
  is not there yet.

Those round-trip tests inject *real* input -- the typed keys and the click
land in whatever has focus on the box running them -- so they are opt-in:
they run only with `PGT_LIVE_INPUT_TESTS=1` set, which the fleet runs export
and a developer's desktop, or CI, never should.

The suite as a whole ran green on every OS in the fleet in the same pass:
GhostBSD (1209), Windows 10 (1145), and macOS (1145 -- the first full-suite
run on that box, which also exercised the generator's ruff-as-a-module
fallback in production conditions, since ruff was importable there but not on
`PATH`). The CI floor interpreter, Python 3.10, was replicated locally with
the exact CI install (`.[x11,dev]`, no evdev, headless): 1208 passed.

## Wayland: keystroke attribution, on a second compositor (2026-10-29)

`resolve_keyboard` -- keys asking the active window rather than being resolved
like clicks -- was found and measured on KWin. This is the confirming run on
the other compositor it has to answer to: GNOME Shell 51.1, native Wayland,
the workstation's own session, against a GTK3 probe started as a native
Wayland client (`GDK_BACKEND=wayland`, no `DISPLAY` -- on XWayland the extents
are screen coordinates and the bug cannot appear at all).

**The same fix, a different failure behind it.** Asked at the coordinate the
evdev backend actually has on native Wayland -- a tracked guess, or `(0, 0)` --
the pointer-shaped `resolve()` took 124-151ms and named **no window at all**,
where on KWin it named the desktop shell. `resolve_keyboard()` answered the
focused probe window in 0.9-1.5ms, about a hundred times cheaper. Over the
probe itself, at the screen centre, `resolve()` does find the window (52-72ms)
and is still ~55x the cost. So the harm GNOME was taking was the attribution,
not the stall: 124ms a key is an order of magnitude under KWin's ~1.2s, and a
tab-walk here would never have fallen the 225s behind that made the bug
visible there. **Validating this change on KWin alone would have measured the
loud half of it.**

End to end, through the real backend: 120 Tab presses and two typed runs
recorded on `wayland-evdev` with the resolver's `wayland` flag on. **122 of
122** keyboard events were attributed to the application window -- none to
the shell, none unnamed -- the focus-lag gate withheld **0 of 2** typed runs
(on KWin, 7 of 7 before the fix and 3 of 7 after), and the recorder reported a
maximum lag of **0.0s**. Drive and drain took 18.9s; the generated script
validated clean and replayed **exit 0**.

One GNOME fact this run depended on: the probe window has **no pid and no
`app_id`** here (`pid=None`, `app_id=''`), so every one of those 122
attributions went through the pid-less path PR #53's re-review added, named by
title with `ignore_pids` enforced. That path is reachable on GNOME and was not
on KWin, which is the second reason one compositor was not enough.

Re-run unchanged after review, because review changed the code under it. The
typed-text fallback went back to the pointer question — the keyboard one
carries no element, and the element is what tells a password field from an
ordinary one — and a key consumed past `focus_max_lag` now goes unnamed rather
than taking focus-now. The second run holds: 120 of 120 keystrokes and both
typed runs named the application, maximum lag 0.0s, validate clean, replay
exit 0. The difference visible in it is the one that mattered: each typed run
now arrives with its element (`page tab list` here) instead of a bare window,
which is what `_is_secret` needs to see.

Observed alongside, and not from this change: on GNOME the recorder's context
request for `windows + atspi` fails its window half with
`BackendUnavailable: backend 'windows' cannot drive this session` and warns
that "clicks may lose their element names", because Mutter's window control is
pyguitest's `gnomeshell` backend rather than the one named `windows`. Window
attribution plainly worked anyway throughout this run, so the note overstates
what was lost; worth a look on its own, not a blocker here.

## The torture fixture: recorded on three platforms, replayed, four bugs (2026-10-14)

The first time anything *replayed* what this package writes. Recording and
regeneration have been exercised for a year; replay had not, and it found
four defects in one sitting -- three of them fixed here, none of which
recording or regeneration could have surfaced.

The subject was [pyguitest-torture-test][fixture], a 702-widget Qt
application with 105 uniquely-named controls, driven by its own per-platform
driver while this recorder captured. That is all three platforms a recording
is possible on: `x11` (GhostBSD), `win32` (Windows 11) and `macos`. The
Wayland boxes cannot be recorded at all -- no Wayland capture backend, and
their drivers click through AT-SPI actions, which emit no input events.

> **Superseded on the Wayland point (2026-10-27 onward).** The paragraph
> above is what was true in October 2026 and is kept as the record of that
> run. There is a Wayland capture backend now -- evdev, below the compositor
> -- run live on all five fleet compositors; see [the evdev sections
> above](#wayland-the-evdev-backend-run-live-on-kde-plasma-6-2026-10-27).
> What still holds is the *second* half: a driver clicking through AT-SPI
> actions emits no input events, so a driver-driven run on those boxes
> remains unrecordable for that reason rather than for want of a backend.

| Platform | Events | Distinct names | Of those, verified controls | Unexplained |
|---|---|---|---|---|
| GhostBSD / x11 | 376 (302 observed) | 29 | 11 | 1 |
| Windows 11 / win32 | 771 (669 observed) | 84 | 40 | 1 |
| macOS / macos | 182 (130 observed) | 70 | 49 | 3 |

**Not one fabricated name.** Each script's named elements were checked
against the fixture's own `EXPECTED_CONTROLS` and then against its source.
The five "unexplained" resolve on inspection: a tab's own long description
string, Windows' `System` window menu, two table-cell coordinates, and
`Academy Engraved LET` -- a font the macOS font chooser offered, which
exists on that machine and in no source file.

### What replay found

1. **A scope anchored to a name that was not an identity.** `gui.element(
   role="page tab list", name="Displays")` died within seconds on
   `ElementNotFound`. Fixed: selection-named roles are refused as anchors.
2. **Unscoped lookups resolving into other applications** -- `mate-panel`
   rather than the fixture. Fixed: every lookup, check and wait is scoped to
   its recorded window. See
   [architecture.md](architecture.md#naming-an-element-correctly-is-only-half-of-it).
3. **A window binding silently reassigning a scope binding.** With every
   lookup scoped, a frame named `TortureTest` bound as `torturetest_2` and a
   later `expect_window("TortureTest")` took the same identifier, so
   `within=` was handed a `Window`. pyguitest refuses that outright, which
   is how it surfaced. Latent until scoping made it common: the reservation
   ran one way only.
4. **A click on a *closed* combo box resolves to the item it displays** --
   **not fixed.** The script carried five
   `gui.element(role=Role.LIST_ITEM, name="100%", within=...).select()`
   lines and died on the first: selecting a list item needs the popup open,
   and at replay time it is shut. The click was on the combo box, whose
   current value UIA publishes as a `LIST_ITEM` child. Note the contrast
   with the ListView row in the 2026-10-04 row above, where the same shape
   is correct -- that list really was open. Telling, and the reason this is
   recorded rather than guessed at: the recording *also* captured the `Down`
   and `Return` that actually changed the value, so those five lines are
   redundant as well as wrong.

### The thing to know before recording a driver again

With those lines removed the Windows replay reached line 261 of 1991 and
failed on `expect_window("Open File")`. The trace says why:

    [  23.5s] line  256 (+  1.0s) gui.menu_item("File", ...).click(via="pointer")
    [  23.5s] line  257 (+  0.0s) gui.move_mouse(torturetest_x + 203, ...)
    [  23.5s] line  258 (+  0.0s) gui.click()

The menu is opened and the item under it clicked in the same instant, so the
click lands before the menu has rendered. Nothing is wrong with the
inference: it inserts the waits it *observed*, and what it observed was a
driver clicking at machine speed while capture ran seconds behind. A person
leaves gaps to find. **A recorder is a fidelity instrument for human input;
recording a machine driving the same application yields a script that is
accurate about what happened and not replayable as it stands.**

### Also learned

- **An accessible-action click on a modal-opening control deadlocks.** The
  driver clicks with the pointer; the generator emits an element click,
  which replays through the accessible action. For a button that opens a
  modal dialog those are not equivalent: AT-SPI answered "Did not receive a
  reply" and UIA returned `0x80131505`, a timeout, because neither replies
  until the modal loop does. `--click-via pointer` replays the route that
  was actually recorded.
- **Stopping a recording from a script needed the modifier held across both
  presses, before 0.9.1**: `gui.send_keys("^({F12 2})")`. Sending
  `^({F12})` twice presses and releases Ctrl each time, and the intervening
  release used to reset the consecutive-press streak -- it logged `(1/2)`
  forever, at any gap. Verified on both `win32` and `x11`. 0.9.1 made the
  chord's own modifiers transparent mid-run so that two separate chords
  complete as well as one held one -- `StopKey._belongs`, with a test named
  for each gesture. **That is the state machine's behaviour, asserted by
  those tests and not yet re-measured on a box**, so the held form
  (`^({F12 2})`) remains the one to use from a script: it is the gesture both
  behaviours accept, and the live note above was measured rather than
  reasoned.
- **A recording left open keeps capturing everything.** Eight minutes of it
  here swallowed an unrelated VS Code window and the text typed into it, in
  plaintext. `--regenerate <session>.json --to <seconds>` trims the tail
  afterwards; the session file still holds what was captured.

[fixture]: https://github.com/ctrondlp/pyguitest-torture-test

## macOS capture: run live, and the three bugs it found (2026-09-26)

**The backend captures real events from a live window server.** Everything below was
measured on that machine over SSH, with the events posted by a *separate* process: the tap
skips the installing process's own events, so the source has to be another one, and
`pyguitest.backends.macquartz` is what posts them. What a live check still cannot show
is a person's own keyboard -- no real hardware key has been through it yet.

- **The tap is real and was made on real hardware.** On the macOS 26.7 Mac that
  pyguitest's own `docs/validation.md` describes, `CGEventTapCreate` returned a live
  tap for both the listen-only and the active mask, and both were released again.
  That is the measurement `unavailable_reason()` is built on: the tap *is* the
  permission question, and it answers that the grant is Accessibility --
  `kTCCServiceListenEvent` composes up to it rather than needing a row of its own,
  which is why Input Monitoring reads `No Items` on a machine where the tap works.
- **Everything after the tap is fake-driven on CI, and has been driven by real events
  by hand.** `tests/test_macos.py` (40 tests) covers translation, the keycode table,
  the stop chord, the queue's three endings, the disabled-tap recovery and the
  availability sentences against a stand-in `Quartz`. Against the live window server,
  a child process posting through `pyguitest.backends.macquartz` produced nine events
  that all translated: `key_press`/`key_release` of `a` with `text='a'` and of `Delete`
  with `text='\x7f'`, the `Super_L` transitions, `motion` at the posted coordinates,
  and `scroll` with `dy=-3` -- the value it was posted with, so the sign convention
  passes through untouched. Every one reported `injected=False`, and that is what the
  field is on this platform rather than a bug in the translation: macOS publishes no
  injected bit, and the fields that do differ -- `kCGEventSourceUnixProcessID`, which
  names the *poster*, and `kCGEventSourceUserData`, which carried an `0xDEADBEEF` set
  by hand through to the tap -- say who sent an event, not whether it was synthetic.
- ~~**`CGEventKeyboardGetUnicodeString` is the one unverified call.**~~ **Verified:**
  the PyObjC marshalling is `(length, text)` -- measured `(1, 'a')` for the key `a` and
  `(1, '\x7f')` for the forward delete -- so `_text`'s unpacking is right, and folding
  a failure to `""` stays as the belt for a binding that behaves otherwise on another
  build.

**Two gaps on the pyguitest side were found by this backend's tests, and a third by the
live run.** All three need a recording made on a Mac to replay *as recorded*, and all
three are closed in pyguitest 0.14.0 -- the release whose `macos` backend and
`macquartz` key vocabulary the macOS read path resolves through, and the version the
repository's floor required until the 0.15.0 validation pass raised it:

1. ~~**Fifteen key names the recorder emits are not in `macquartz`'s vocabulary.**~~
   **Closed:** the names differed only in spelling -- X11's `Page_Up`, `bracketleft` and
   `apostrophe` against that table's `pageup`, `leftbracket` and `quote`, and the eight
   modifiers against the `command`/`option`/`control`/`shift` labels a Mac prints on
   them -- so `macquartz` grew an X11-keysym table consulted ahead of its fold. A
   recording of `Command+S` generates `send_keys("#(s)")` and replays as the chord,
   where it raised `CapabilityUnsupported` before. Pinned from this side by
   `test_every_name_this_backend_emits_resolves_through_pyguitest`, which reads every
   name in `_KEYCODES` back through `macquartz._key_name` and compares the keycode with
   the one recorded here.
2. ~~**`Delete` collides with `delete`, which is a different key.**~~ **Closed:** the
   X11 spelling now resolves case-sensitively *before* the fold, which is the fix this
   file said would be needed. `Delete` is 117 (`forwarddelete`), `delete` stays 51, and
   a recorded forward delete replays as one. Pinned by
   `test_the_one_collision_resolves_to_the_forward_delete_key`.
3. **A replayed modifier was captured as a *release*.** Found only by the live run, and
   unreachable from a fake: a `kCGEventFlagsChanged` carries press-or-release in its
   flag set and nowhere else, and `macquartz` built a modifier's own press event
   *before* recording that key as held -- so the event carried no flag, and the tap
   read a Command press as a Command release. Measured by posting the same event by
   hand with `kCGEventFlagMaskCommand` stamped on it: that one arrived as
   `key_press Super_L` and the chord after it read perfectly. So a replayed `Command+S`
   captured as "release Command, press s" -- a chord with no press in it, which nothing
   downstream can recognise as one. Fixed by recording the modifier as held first; the
   same chord now captures as `key_press Super_L`, `key_press a`, `key_release a`,
   `key_release Super_L`. Pinned from this side by
   `test_a_recorded_modifier_is_held_as_the_key_it_names`, and in pyguitest by
   `test_a_modifier_is_recorded_and_stamped_on_what_follows`.

All three are the recorder naming and pressing keys the way the *rest* of this pipeline
does, which is the only way a recording stays portable between platforms.

**A tap that is switched off, and the measurement that says when.** A tap is handed
`kCGEventTapDisabledByTimeout` or `kCGEventTapDisabledByUserInput` when the window
server turns it off, and both were ignored: a disabled tap is not called again, so a
recording that hit one would have captured nothing more, with no error and nothing in
the log. Measured over five live runs, what actually arrives is the user-input one,
once, after `stop()` had disabled the tap itself, with every event already delivered --
48 of 48 posted events, across a three-second gap between two bursts. So `_re_enable`
puts a tap back only while the run is live: the teardown case it was measured in is
left alone, and a tap switched off *during* a recording (secure input; or the timeout,
which a listen-only tap measurably cannot hit -- a 1.5 s callback did not disable it)
comes back rather than ending the recording silently.

## macOS: the round trip, and the two bugs it found (2026-09-26)

**A `Recorder` run against a live Mac desktop -- generated, replayed, and recorded again.**
The gap this file has been carrying since the backend landed (no `Recorder` run against a
live Mac) is closed, and closing it found two bugs that only a whole run could: the tap's
text for every special key was the window server's control code, and the script it generated
could not replay on the machine it was recorded on.

The arrangement is the one in the section above -- on a granted macOS 26.7 Mac, over SSH, with
a child process posting through `pyguitest.backends.macquartz`, because a tap skips its own
process's events. Three passes, in one script:

1. **Record.** A 113-event sequence posted into an open TextEdit window: letters and `space`,
   `Return`, `Tab`, `BackSpace`, the forward `Delete`, the four arrows, `Home`/`End`/
   `Page_Up`/`Page_Down`, `F5`/`F6`/`F10`/`F12`, `Command+A`/`C`/`Z`, `Shift+Left`,
   `Option+Right`, `Option+Shift+Up`, `Control+A`/`E`, a three-modifier chord, right, middle
   and double clicks, a five-step drag and three scrolls. It ends by posting the stop chord
   `ctrl+F12` from inside that child, which is itself the live test of stop recognition
   through a tap: the chord arrives as two `key_press`es and the *backend's* recogniser, not
   the consumer, is what decides where the stream stops.
2. **Generate.** 35 semantic events out, a 98-line script.
3. **Replay, and record the replay.** The generated script ran unmodified in a child
   process, a second `Recorder` captured what that replay put on the wire, and both streams
   and both scripts were diffed against the first pair.

**What came out.** Both runs normalised to the same 35 events. The two scripts are 98 lines
each and differ in 13 lines: one `gui.wait(0.16)` and its comment, which the replay's own
tighter pacing did not warrant, and five `gui.wait()` values that moved by 0.01-0.02 s.
Remove the waits and the bodies are identical -- `gui.drag((454, 204), (554, 234))`,
`gui.scroll(dy=-3)`, `gui.scroll(dy=5)`, `gui.scroll(dx=3)` at the magnitudes and signs that
were posted, and `^(a)`, `%(+({Up}))`, `%(^(+(a)))` for the chords. So the fidelity that
matters is *the same script*, not byte-identical events; the raw streams differ in four
measured ways, and each is worth knowing before a diff of two recordings is read as a bug
list:

- **Layout-independent typing is visible as keycode 0.** `macquartz.type_text` posts every
  character as a Unicode string on a keycode-0 event, so a tap reads `key_press 'a' 'b'`:
  text is the character, keysym is the ANSI `a`. The recording, whose child posted real
  keycodes, has `key_press 'b' 'b'`. That is `type_text`'s documented trade rather than a
  capture bug, and it costs nothing downstream because the generator types from `text`: the
  re-recorded script's `gui.type_text('abc def')` is what the first pass produced too.
- **Modifier transitions reorder inside a burst.** A chord posted at once arrives as
  `key_press Alt_L`, `Control_L`, `Shift_L`, `a` where the recording has `Control_L`,
  `Alt_L`, `Shift_L`, `a`. Same set, same key, different order in the flag stream -- the
  flags-changed events are the window server's, so how fast the chord was posted is the
  whole of their order.
- **A chord's own key carries its letter in the replay.** Recording `Control+A` reads
  `key_press 'a' ''`, because the unicode string for it is `'\x01'` and `_typed` refuses
  control codes; replaying `gui.send_keys('^(a)')` reads `key_press 'a' 'a'`. Same key
  either way, which is why the generator's chord is unchanged.
- **The replay's drag interpolates more pointer motion.** 38 `motion` events where the
  child's five-step loop posted 7, which is most of the 113-versus-141 raw difference. The
  analyzer folds both into one `gui.drag(...)`, and the scroll counts (3 and 3) and the
  button counts (6 and 6) match exactly.

**The two bugs it found, both fixed.** `CGEventKeyboardGetUnicodeString` answers for *every*
key event, and what the window server answers for a special key is a control code: `Left`
arrived as `'\x1c'`, `Return` as `'\r'`, the forward delete as `'\x7f'`, the function keys as
`'\x10'`, and AppKit's private-use range (`U+E000`-`U+F8FF`) for what it has no character
for. Handed on, those reach the generator as typed text, and a script that types `'\x1c'`
types nothing like a Left arrow. `_typed` now refuses anything below space, the
forward-delete code and the private-use range -- the rule `x11`'s `_printable` already
applied -- so every special key in the 113-event recording carries `text=''` and only real
characters carry text. The other one is the generated header: `pyguitest.connect()` with no
backend list answers on a Mac with the Accessibility read path, because `macquartz` is
`opt_in` and second in the band order on purpose, so the script died at its own
`require(Capability.KEY_EVENT)` before posting a key. `_connect(state)` names
`["macquartz", "macos"]` on macOS and leaves every other platform alone, in the header and in
`--regenerate` both. Pinned by `test_a_special_key_carries_no_text`,
`test_a_function_keys_private_use_code_is_not_text_either` and
`TestTheReplayAsksForTheOptInInputBackend`, which includes the case that regenerating on
Linux still writes the bare call.

**What the run cannot say, and one thing it found about the harness.** No human's own
keyboard or pointer has been through the tap: every event was posted, and provenance and
modifier-flag behaviour are exactly where HID and a posted event could differ. A
recording made on a Mac also resolved no window or element for its clicks at the time --
the run's own note read "no pyguitest session on $DISPLAY (backend 'atspi' cannot drive
this session); clicks will carry bare coordinates" -- so the script this pass generated
names bare coordinates where a Linux or Windows one names `Window`/`Element`. That was
the resolver's session rather than the tap; it is fixed and re-measured below.

**One harness artifact, written down because it nearly became a wrong fix.** A recorder
launched with `nohup ... &` from a non-interactive shell inherits `SIGINT` as `SIG_IGN`, and
Python leaves an ignored signal alone: `signal.getsignal(signal.SIGINT)` answers `1` in such a
process and `default_int_handler` in the foreground. A pass that ends a recording with an
interrupt therefore looks exactly like a recorder that ignores Ctrl-C on a Mac, and the
plausible reading -- that an untimed `queue.get()` on the main thread defers the signal, as it
measurably does on Windows -- is wrong here. Three lines of probe settled it: a process parked
in that very wait was interrupted in 3.00 s under the default disposition, so the wait was
never involved, and the harness now gives its children the disposition a foreground run has.
**Ctrl-C does end a macOS recording.** The same class of artifact, found by reading the
desktop back afterwards: rewriting `e2e_doc.txt` while an earlier run's TextEdit still had it
open makes TextEdit raise a modal "could not be autosaved; the file has been changed by
another application" alert, and input aimed at the document then lands on the alert --
`focused()` answered `Element('dialog', 'alert')`, and the element at the click point was the
alert's own label. Quit TextEdit before writing the file it has open.

## macOS: the context a recording asks for (2026-09-26)

**A Mac recording names its windows now.** The gap the round trip above found and left
open, closed and re-measured on the same granted macOS 26.7 Mac. The resolver's session
is composed per platform -- `win32` + `uia` on Windows, `x11` + `atspi` for everything
else -- and macOS was still on "everything else": a Mac has neither an X server nor an
accessibility bus, so `connect` raised, the resolver was built with no session, and
every click came out `window: null, element: null`. The statement of that bug was itself
wrong-platform: *"no pyguitest session on $DISPLAY (backend 'atspi' cannot drive this
session); clicks will carry bare coordinates"* -- a display and a bus a Mac does not
have, read by someone sitting at a Mac.

| Same probe, same Mac, one sync apart | before | after |
|---|---|---|
| `probe_context` | `windows: False  elements: False` | `windows: True  elements: True` |
| the note it carried | "no pyguitest session on $DISPLAY (backend 'atspi' cannot drive this session)..." | none |
| the generated script's click | a bare `gui.click()`, with "nothing resolved a window for this point when it was recorded" | `gui.expect_window('e2e_doc.txt', timeout=10)` and coordinates relative to its origin |
| the session's capabilities | `[]` | the 16 the `macos` backend publishes, `ELEMENT_GEOMETRY` and `WINDOW_AT_POINT` among them |

**The fix is one backend, not a pair.** pyguitest's `macos` backend answers the window
half and the element half out of the same session -- `WINDOW_AT_POINT` and
`ELEMENT_GEOMETRY` both -- so `Recorder._context_backends` names it once on that
platform, where the other two name two. Which half is *wanted* still decides whether
anything is opened at all. The grant is not this method's business and not a new failure
mode: without Accessibility the backend still builds and still lists windows (that half
is ungated), and only the element half goes missing -- which is the one case where the
platform now gets a note of its own, naming the pane rather than the capability.

**Six notes had to move with it, and none of them was reachable before.** They were
written for AT-SPI and were correct as long as a Mac had no session at all: the scope
phrase is now `"in this recording"` rather than `"on the recorded display"` (three call
sites, including the stacked-window sentence that used to say "on this display"),
`NO_AT_BRIDGE` and `org.a11y.Status.IsEnabled` are notes Linux alone can have (behind a
new `_atspi`, the same gating `_on_windows`/`_on_macos` do elsewhere), the session type
the wording reads is built as `DARWIN` so `platforms.foreign_element_reason` answers in
macOS's terms, and `--no-element-context`'s help text stopped promising AT-SPI. The
`DISPLAY` in a Mac recording's header went the same way: XQuartz sets that variable in
the login environment, so a native macOS recording would have named an X server it
recorded nothing from -- the Windows bug this code already fixed for Xming and VcXsrv,
one platform over. `xrecord` on a Mac keeps its display, for the reason it does on
Windows.

**`Screen.scale` is not a unit mismatch on a Mac, and treating it as one cost the
geometry checks.** `_any_screen_scaled` is what decides whether AX rectangles and the
capture coordinates are comparable, and it read `scale != 1.0`. On macOS the scale is
DPI/96 -- the live display answers **0.75** -- which is a fact about the panel, not about
coordinates: AX extents, `CGWindowList` bounds and the event tap all report points there,
so the containment checks that reject a toolkit's nonsense rectangles now run on a Mac
instead of being skipped. Pinned by
`test_a_scaled_screen_on_a_mac_is_not_a_unit_mismatch`, with the X11 behaviour it is
exempted from pinned beside it.

### What the same run cost, and the bug it found in pyguitest

An unplanned benefit of re-running the round trip: the environment block reached
further, so the run reported things no macOS run had reported before.

- **`windows()` 15 ms, `window_at()` 11 ms, `element_at()` 1 ms, `active_window()` 12 ms,
  `focused()` 190 ms** medians over 30 calls on that Mac. The last one is the interesting
  number: keyboard focus is what a run of typing is attributed to (`Session.focused`,
  asked once per run rather than per keystroke -- see `Normalizer._text_target`), and
  190 ms per run is why the re-run's recording fell 6.5 s behind the 113-event sequence
  where the pre-fix run fell 3.3 s, with the resolver's own lag note saying so on the
  recording. A person typing slowly is unaffected; a scripted burst is not, and the
  honest mitigation is a *cached* focus read rather than a skipped one, which is not
  written yet.
- **pyguitest's `screens()` did not work on a real Mac at all**, which the run's
  environment block reported as `capability probe failed: CGGetActiveDisplayCount`.
  `MacosBackend.screens` asked `CGGetActiveDisplayCount()` -- a function CoreGraphics
  does not have, since the real family answers a count *and* a list -- so every
  `screens()` on a Mac was an `AttributeError` while pyguitest's own
  `tests/test_macos_backend.py` supplied the invented name and stayed green. That is
  ADR 004's `kAXActionNamesAttribute` lesson one layer down, and it is fixed in pyguitest
  with a test that reads the module's own source for `self._quartz.<name>` calls outside
  `_QUARTZ_NEEDED`; re-measured here, `Screen(0, 1280x800, scale 0.75, 'main')` in 38 ms,
  so the recorder's screen block arrives on macOS now too.

### What is still open on macOS

- ~~**The popup and menu paths have never been exercised on a Mac.** `_popup_at` and the
  menu-owner machinery exist because AT-SPI's hit test knows nothing about stacking;
  Windows skips them because UI Automation hit-tests popups itself, and macOS runs them
  today only because it is not Windows. Whether AX's
  `AXUIElementCopyElementAtPosition` needs them is unmeasured, and a menu-bar click is
  what would measure it.~~ **Closed 2026-09-27:** measured live against Finder's own
  menu bar, and AX's hit test needs no help. With Finder's File menu open,
  `session.element_at(237, 48)` -- the centre of the open menu's "New Finder Window"
  row -- returned `Element('menu item', 'New Finder Window')`, straight from
  `AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), 237, 48, None)`
  answering `role=AXMenuItem title="New Finder Window"`. The same point with the menu
  closed answers `role=AXGroup title="Weather"` -- a desktop widget that sits where the
  menu draws over it -- so this really is a stacking-order question, of the same shape
  as pluma's `Open` button standing in for `New`, and AX got it right on the first ask,
  no popup memory involved.

  The ported machinery could not even engage here to help or hurt. `MENU_OWNER_ROLES`
  is `{"menu", "combo box"}`, but a Finder menu-bar entry's own accessible role is
  `AXMenuBarItem`, which macOS's `_AX_ROLES` sends to `Role.MENU_ITEM` (`"menu item"`,
  not `"menu"`) -- deliberately, per that map's own comment, because "the bar itself is
  the element above it". So the click on `File` never sets `_menu_owner`, `_popup_at`
  answers `_NO_POPUP` for the rest of the interaction (`self._menu_owner is None`), and
  the click on `New Finder Window` reaches `_live_at`'s `POPUP_ITEM_ROLES` branch, whose
  `_revealed_popup_owner` walk finds no ancestor with a role in `MENU_OWNER_ROLES` -- a
  Mac menu's ancestry bottoms out at `AXMenuBar`, role `"menu bar"`, never `"menu"` --
  returns `None`, and falls through to the plain element `session.element_at` already
  named. `_popup_at`/the menu-owner fallback is dead weight on macOS for a
  menu-bar-opened menu, structurally rather than just coincidentally: nothing in that
  path can fire for a real `AXMenuBarItem` click. Not measured here: an
  `AXPopUpButton`/combo-box popup, the one shape left where a Mac control's role could
  plausibly land in `MENU_OWNER_ROLES` and the fallback could in principle do something
  -- though the same system-wide `AXUIElementCopyElementAtPosition` answers that hit
  test too, so there is no mechanism-level reason to expect a different outcome.
- **A real keyboard has never been through the tap** (see the section above), so
  provenance and the modifier flags are posted-event measurements.
- **The focus read is the one cost worth attacking** -- the numbers above are what it
  costs today.
- **`xrecord` on a Mac (XQuartz) is X11's end to end, by construction**, and no
  recording has been made through it on a Mac: the tests pin the choice of pair and the
  wording, not a live XQuartz session.

## Windows: the hook Windows removes, and the live re-check (2026-09-26)

**A low-level hook Windows drops is now noticed, and the recording says so.** This file
has carried that removal as a documented limit since the win32 backend landed: a callback
that misses `LowLevelHooksTimeout` (300ms by default) loses its hook with no error, and
the callback -- the only part of the process the platform speaks to -- cannot notice its
own absence. It is detectable after all, and the reading is the system's own:
`GetLastInputInfo` is maintained for idle detection whether or not a hook exists, so
"time since the session last saw input" and "time since this backend's callback last ran"
are two ages that agree while the hook works and differ by exactly the unrecorded input
while it does not. `Win32CaptureBackend._unseen_input_seconds` is that arithmetic and
`_watch_health` asks it once a second; `hook_lost_seconds` carries the answer into the
recording as a note (`recorder._hook_lost_note`).

Measured live, on Windows 11, with `scripts/win32-hook-health-check.py` (new, and the
only way to produce a removal deliberately -- provoking one honestly takes a callback
stalled past the timeout):

| Step | Result |
|---|---|
| a live hook, motion injected through `SendInput` | 2 motion events captured, `hook_lost_seconds` is `None` |
| the mouse hook removed by hand, motion continuing | `hook_lost_seconds = 2.7s` (the threshold is 2.0s) |
| what that becomes on a recording | "about 2.7s of input may be missing from this recording: ... LowLevelHooksTimeout ..." |

The note says *may* be missing rather than naming a cause, and that is not hedging: input
on a desktop these hooks cannot see -- a UAC prompt, the lock screen, a dropped RDP
session -- advances the same clock in the same way, and nothing here can tell the two
apart. What a recording can now promise is that the gap is not silent.

**Still open here.** Whether *re-installing* a hook restores capture after Windows has
dropped it is unmeasured, and the code deliberately does not attempt it: the reason for
not doing so was that an unverifiable mitigation is a guess, and that reason has not
changed -- what has changed is that such a re-install could now be *verified* by this same
heartbeat. Until somebody measures it, a recording whose hook was lost is reported, never
repaired.

**`scripts/win32-live-capture-check.py`, re-run twice: the combo box is fixed, and the
replay reaches much further in.** The morning's pair of runs recorded the probe window's
whole control set -- 157 raw events the first time: entry text, both title-bar buttons, all
four page tabs, the dropdown and one of its items, the check box, a right-click, Escape,
three scrolls, a double click, both radio groups and three tree rows -- generated a script
from it, found `validate` clean and the recording re-rendered identically, with no
hook-loss note in either, which is the heartbeat above not crying wolf under a real
desktop's input. The replay stopped at `gui.dropdown("clicked 4").click()` with
`CapabilityUnsupported: the do default action pattern failed on this element
(0x80131509)`, at that same line in both runs -- and the cause was pyguitest's side of the
ladder, not this package's: a combo box publishes `ExpandCollapsePattern` and none of the
Invoke/Toggle/Legacy routes `uia.Element.click` walked, while its MSAA shim *advertised* a
default action and then raised .NET's `InvalidOperationException` from it.

**pyguitest 0.14.0 fixes exactly that** (`uia._CLICK_IS_AN_EXPAND`, a combo box routed
through its own ExpandCollapse before the shim), and the check was re-run the same day with
it in place and with the two check bugs below fixed. **The replay now passes the dropdown
line** and carries on through the recorded sequence, stopping further in at
`gui.element(role=Role.TEXT, name="Gamma").click()` -- a `SysListView32` *cell* whose only
advertised action is that same legacy shim, which for this control really declares none, so
there was no accessible action to name and the recorded click had to stay a coordinate.
The probe's *entry* is shim-only too and its shim works
(`DoDefaultAction` on an EDIT control takes focus), so the measured lesson is not "the shim
is useless" but "the shim's fidelity varies by control and cannot be asked in advance".

**What closed it, and what is still owed.** pyguitest's `Element.click()` now ends its
ladder in a coordinate click at the element's own rectangle -- `click_by_pointer` in its
`backends/base.py`, plus `Session.click_element` as the spelling for an element with no
session behind it -- which is the fallback this paragraph asked for and the one the line
above needs: the element stays the locator, its rectangle is read fresh, and the generated
`gui.element(role=Role.TEXT, name="Gamma").click()` has a route again without any
generator-side change. The loud-failure policy is untouched, which is the point of the
shape: the pointer is reached only where an element published *nothing*, never where a
published route refused, so a combo box's ExpandCollapse refusal is still reported.
**It ships in pyguitest 0.14.0 with its own live pass still outstanding**, because it
is a public-contract change on every platform and wants one -- this check on Windows, and
a live session on a Mac. The method itself is 0.14.0's, while this repository's
`pyguitest>=` floor names 0.15.0 -- the release the pass above was measured against,
which is the convention that floor has always followed.

**Two bugs in this script, found by that session and fixed.** The watchdog that exists to
stop a *hung* drive was set to 90 seconds while a healthy drive takes about 92: it fired
mid-sequence, the probe's last click never reached the hook, and the run reported the
consequence three steps later as *"the generated script does not name role=Role.TREE_ITEM,
name=\"Q1\""* -- a resolver or generator defect that was neither. It is a 180-second
backstop now, it says why it fired, and a run it fires in says so in its own problem list.
Second, there was nowhere to keep the session JSON: `round_trip` writes one into a
temporary directory and deletes it, so the raw stream -- the only thing that separates "the
hook never saw it" from "the analyzer dropped it" -- could not be read afterwards. A new
`--save-session PATH` keeps it, and that is how the truncation was diagnosed. A third run
after both fixes confirms them: `validate` clean, no watchdog line, the recording's last
click present, and the script's own check for the nested tree item passing.

**And it is not hermetic, which a third run made plain.** The hook sees the whole desktop
rather than the probe window, so a stray window the drive's pointer passes over lands in
the generated script as well -- that run's script began by matching the editor window open
beside the probe, whose title then changed, and the replay failed there rather than in the
probe. The recorder notes it on the recording, and the script's own docstring now says to
close what should not be recorded; the probe's own steps are what the check verifies, and
they are still the ones it fails on when nothing else intervenes.

**Read out of those JSONs and left alone.** The combo box's name comes out `"clicked 4"`
because UIA computed a label for an unlabelled control from the nearest static -- the
probe's own status label, whose text changes as the runs proceed. That is the probe
window's doing, not a resolution bug; label your controls, which is what
`docs/testable-guis.md` is for. And the click on the combo's own dropdown item, and the one
on a submenu item, both resolve to coordinates, because the popup has closed by the time
the press is consumed -- the case `_popup_at` exists for on Linux. Windows skips that
mechanism on the documented grounds that UI Automation hit-tests popups itself, which it
does while the popup is *open* and cannot once it has closed; both replays landed, the way
a coordinate does when the window is where the script expects it.

## The 2026-09-26 external review, item by item

A static review of the public repositories (source, changelogs, validation material, CI
and packaging; the reviewer had no way to run either package) listed eleven gaps plus
four packaging notes. The recorder's half of that list is answered here; the pyguitest
half is in that repository's `docs/validation.md`, beside the runs it belongs to.

| Review item | Where it stands |
|---|---|
| **Windows hook loss (High)** | **Fixed and measured.** Detected through the session's own last-input time and reported on the recording: 2.7s after a hook was removed by hand, live on Windows 11. See the section above. Re-installation is still deliberately unimplemented, and is now verifiable. |
| **Windows double-click on a collapsed tree row (High)** | **Already fixed**, and by the review's own standard: a double click on an expandable row renders as a toggle decided *at replay* (`collapse()` if the row is open when the script runs, `expand()` if it is not), so the stale state read decides nothing. The review was reading the 2026-09-24 status entry, before that landed in 0.6.0. Visible again in the script today's live run generated. |
| **Record -> replay -> state verification as a release gate (item 11)** | **Closed 2026-10-04, on both platforms.** macOS: run twice that day, compared event by event (see the sections above), and re-run again after pyguitest 0.14.0 with the same figures (80 differing event lines, 23 script lines). **Windows: the replay now finishes the recorded sequence**, and the `SysListView32` stop this row used to describe is gone rather than worked around at replay -- 0.7.0's `_past_a_bare_text_leaf` names the row where the cell's text leaf was flaky, so the recording carries `gui.element(role=Role.LIST_ITEM, name="Gamma").select()`. Re-run live on Windows 11 (build 26200) on 2026-10-04: `validate` clean, the saved recording re-rendered identically, and **the replay passed -- every click, the menu action, the ListView selection, both radio groups and the nested tree item landed**. |
| **AltGr and dead keys against a real non-US layout (Medium)** | **Partly, and honestly so.** Unit-tested (the AltGr fake-Control fold-back and the dead-key distinction are pinned in `tests/test_win32.py`) and unmeasured against a real German or French layout, which needs a machine whose layout is that -- not reachable from this session. The backend's docstring already draws the line at plain Shift and CapsLock, as X11's does. |
| **UAC/UIPI boundaries (Medium)** | **Documented, and now with a diagnostic behind it.** A non-elevated hook still cannot reach a higher-integrity process, which stays the documented product boundary. What is new is the reading that catches the desktop it cannot see: input on a UAC prompt or the lock screen advances the session's last-input clock with no callback, so the recording carries "about Ns of input may be missing". Same-integrity-level workflows remain the only way to record an elevated application. |
| **Adversarial accessibility trees (item 10)** | **The pyguitest half is closed, 2026-09-26; this half was already pinned, and is now named rather than assumed.** pyguitest gained one adversarial-tree class per platform -- `tests/test_uia_backend.py::TestTreesThatLie` and `tests/test_macos_backend.py::TestTreesThatLie` -- for the combinations this row used to call untested: every child reported at `(0, 0)`, one name in two windows of one process, a popup that closes between the capture and the read, a condition a provider answers with more than was asked, a parent chain that loops, a title that is not text, and the node and depth budgets a merely enormous tree has to stop at. Writing them found three defects in its own read paths -- a NULL element-array slot wrapped as a real element and handed to a caller inside a search's answer, a non-string name reaching a compiled-regex filter as a `TypeError` instead of "no match", and a macOS tree reporting an ancestor as its child walked into itself so one widget came back as twelve matches -- all three fixed (pyguitest's CHANGELOG). The four named combinations are pinned here too, spread over the suite rather than gathered into one class: the `(0, 0)` toolkit in `test_resolver.py::test_an_element_that_does_not_cover_the_point_is_refused`, with the cover check's slack and its scaled-screen exemption in the two tests beside it; duplicated names in `test_generator.py::test_two_same_named_buttons_are_scoped_by_their_dialog` and `test_a_check_on_an_ambiguous_element_is_scoped_too`; one process owning several windows in the toplevel-path tests and `TestProcessAncestry`; and a popup whose rectangle exists only while it is open in `test_a_press_consumed_after_its_popup_closed_is_still_named_for_the_item` and `test_a_menu_that_is_closed_claims_no_points`. What stays genuinely uncovered is a *real* toolkit lying -- the GTK4 `(0, 0)` finding was one, and a fake can only reproduce the lie it was told about -- plus a third platform's tree: a live-run item rather than a test-writing one. |
| **Package maturity and a tested/untested matrix** | The state table at the top of this file is that matrix, and it is kept current rather than summarised: it says which parts were run live and where. It is also what moved `pyproject.toml` from `3 - Alpha` to `4 - Beta` in 0.7.0 -- the comment withholding that promotion said every piece working end to end was not the same as the coverage `4 - Beta` claims, and the rows below are that coverage: a capture backend on each of Linux, Windows and macOS, and the resolver and `SysListView32` click fixes those live runs landed against. |

## The live capture check

`scripts/live-capture-check.py` is what closed the last two rows. It starts a
private Xvfb and a private accessibility bus, puts an application on them,
synthesises real input, and runs the whole pipeline over what comes back —
capture, resolve, normalize, infer, generate, validate, replay. That needs
`xorg-x11-server-Xvfb` (Fedora) or `xvfb` (Debian). It does not pick your own
session by itself, because XRecord captures every application's keystrokes and
not only the one being recorded. CI runs it on every push, so the capture
backend is not a thing that only works on one developer's machine.

On a machine kept for testing, `--display :0` runs it on the desktop itself.
No Xvfb is needed there, and it covers what a bare server has none of: a
window manager that frames each window and gives focus to the one clicked. It
uses the desktop's own accessibility bus, because starting a second one there
removes the address the desktop publishes for its own.

It earns its keep. Running it the first time found a fatal bug no unit test
could have: the RECORD context was created on one display connection and
enabled on the other, which the server refuses with `BadContext`, so capture
had never worked at all. Running it the second time found that the window
context came from the *compositor* rather than the recorded display, so a
recording made on a private X server resolved its clicks onto the editor this
was written in.

**A rootless XWayland is not a substitute for Xvfb.** Verified against a
private headless GNOME session: the RECORD context comes up and disables
cleanly, but neither XTEST nor kernel-level `uinput` can inject into it —
the compositor owns the pointer — so there is no input to record. It is the
same wall described in
[architecture.md](architecture.md#wayland-capture-evdev-not-a-compositor-protocol),
met from the other side.

**The three counterparts.** `scripts/win32-live-capture-check.py`,
`scripts/macos-live-capture-check.py` and
`scripts/wayland-live-capture-check.py` are the same check on the other
platforms, and none of them has a private server to hide on: each drives the
desktop it is run on. The Wayland one is the newest and closes the last
platform gap — evdev capture over a real GTK3 window
(`scripts/gtk3_wayland_probe.py`), the whole pipeline, and a replay held to
the probe's *observable* consequences (its menu action retitles the window,
its button flips a label), because a generated script replays exit-0 even
when it does the wrong thing. `replay: PASS` on GNOME, KDE and COSMIC.

Three pieces of measured Wayland physics shape how it drives the probe, and
each is a trap for anything else written against this backend: injection goes
through an explicit `UinputBackend` rather than `gui.type_text`, since a
wtype-ranked session types through the virtual-keyboard protocol that evdev
capture cannot see; the menu item is chosen with Down+Enter rather than a
click, since popup geometry is unknowable from outside (COSMIC refuses popup
extents typed, and pyguitest now refuses GTK's overlay-space answer the same
way); and the check settles before recording, because the probe's a11y bridge
attaches one to two and a half seconds after the window maps and events never
emitted cannot be recovered by any later pass.

## Run live on a private Xvfb, agent session (2026-09-23)

Not the developer's own desktop at any point: a private Xvfb (`:97`) and a
private accessibility bus, torn down after, the same pattern
`live-capture-check.py` uses — set up by hand rather than through that
script, specifically to close the gap this file had named since it was
written: **a real record-and-replay round trip, with the end state read
back**, which `live-capture-check.py` itself still does not do (see Known
gaps). `mate-calc` and `gedit` were the applications, both real, both driven
through pyguitest's own `x11`+`atspi` composite the way any caller would.

**A full round trip, with verification.** Typed Chinese text
(`xdotool type` into gedit), recorded, generated, and replayed into a fresh
copy of the application, read back through AT-SPI both times: `你好世界`
both before and after. A second round trip — `7 + 3 =` by button name in
mate-calc, then Help → About and back out of it — recorded, generated, and
replayed clean into a fresh `mate-calc`; see the popup finding below for
what that replay's coordinate fallback did and did not reproduce.

**Three real bugs, each reproduced live before it was fixed, each in code
this file or `docs/validation.md` had exercised before but never with
non-Latin-1 text, a second toplevel, or a display other than the ambient
one all three at once:**

- **Typing anything outside the base X keyboard layout was captured as
  nothing.** `xdotool type` of `你好世界` came back as four `key_press`
  events with keysym `0x0` and no text — `gui.tap_key("0x0")` four times in
  the generated script, not a character typed. Two causes, found together:
  the X11 backend's own keysym cache never picked up the `MappingNotify` a
  remap like this broadcasts (`xdotool` retargets an unused keycode to type
  a character outside the layout, exactly how several input methods do it
  too), and `_printable` never covered ICCCM's direct-Unicode keysym block,
  which is exactly where a character with no legacy X keysym of its own —
  all of CJK included — lands. Fixed in `backends/x11.py`; the same
  recording now produces `gui.type_text("你好世界")`, confirmed replaying
  correctly above. Same shape of bug as the Windows `VK_PACKET` fix, on X11.

- **A click on a dialog resolved to a button in the window underneath it.**
  mate-calc's Help → About opens a second toplevel, same process, almost the
  same size and position as `Calculator`. The window was named correctly
  (real X stacking order), but the accessible hit test has no concept of one
  window of a process being stacked above another window of the *same*
  process, and answered with `Calculator`'s own `=` button — silently: pid
  matched, so the existing cross-process check waved it through. The
  element's own `path` is what catches it — its toplevel ancestor is named
  `'Calculator'`, not the resolved window's `'About MATE Calculator'` — and
  the resolver now checks that too, degrading to a coordinate rather than
  naming the wrong widget. See `resolver.py`'s `_other_toplevel_of`.

- **A recording made on a private Xvfb described the developer's own MATE
  session.** `scoped_environment` strips `WAYLAND_DISPLAY` so an X11
  recording is not called a Wayland one, but never stripped
  `XDG_CURRENT_DESKTOP` and its two cousins — variables scoped to the login
  session, not to any one display. `Recorded on: x11 (other, MATE)` for a
  bare Xvfb with no window manager and nothing resembling MATE running on
  it. Fixed by dropping those three whenever `--display` names a server
  other than the ambient one; left alone recording the desktop you are
  actually sitting in front of.

**A near-miss the harness itself caused, worth recording so the next live
session does not repeat it.** `at-spi2-registryd` injects a synthetic click
(`Atspi.generate_mouse_event`, what `Element.click()` uses on X11) into
whichever display it was *started* on — read from its own environment at
launch, not from anything a caller passes later. An ad hoc test script for
this session started that daemon without first pointing `DISPLAY` at the
private Xvfb, so it inherited the ambient one — the real desktop — and a run
of `Element.click()` calls almost certainly landed real synthetic clicks on
the developer's actual screen, near the top-left, at coordinates sized for a
420×261 calculator window. `live-capture-check.py`'s own `main()` already
gets this right (`os.environ["DISPLAY"] = display` before
`start_a11y_bus()`, with a comment saying exactly why); the ad hoc script
had not copied that ordering. No consequence this time — confirmed with the
developer, who was away from the machine — and every script for the rest of
this session set `DISPLAY` first. Worth a line here because nothing about
"clicked at the wrong coordinate" would have looked wrong from inside the
recording itself: this is a way the *test harness* touches the real desktop
that has nothing to do with what the recorder under test does.

### The control set, against a purpose-built GTK window

`scripts/gtk_probe_window.py` was written for this and closes the gap the
Known-gaps list had named for months: the routine live check drove two bare
GTK windows, so a combo box, a notebook tab, a tree-view row and a real menu
had never been recorded on this platform at all. Recording one click on each
found three separate bugs in an afternoon, which is the argument for the
window existing.

**Two of them are above and in the CHANGELOG** (the drop-down
misattribution, the `NO_AT_BRIDGE` verdict). **The third was upstream:**
every control on a notebook page resolved to the `page tab list` container
and came out as a bare coordinate, because GtkNotebook publishes a page's
contents under the `page tab`, whose own rectangle is just the tab label --
so the accessible tree stops nesting geometrically exactly where pyguitest's
hit test assumed it would. Measured at the `Save` button's own centre
(360, 234): `page tab list.getAccessibleAtPoint` answered `None` and
`page tab.getAccessibleAtPoint` answered the page's content correctly, so
one step through the tab was the whole fix. Fixed in pyguitest; see its
`docs/validation.md`.

**Confirmed working afterwards, one click each, all named:**
`gui.text_field("Name").set_text("Ada")`, `gui.button("Save").click()`,
`gui.checkbox("Enabled").click()`,
`gui.element(role=Role.RADIO_BUTTON, name="Large").click()`,
`gui.dropdown("Size").click()` followed by `gui.menu_item("Gamma").click()`,
`gui.element(role=Role.MENU, name="File").click()` followed by
`gui.menu_item("Open").click()`. Replayed into a fresh copy of the window and
read back through AT-SPI: the entry reads `Ada`, `Enabled` is checked,
`Large` is selected and `Small` is not — none of which was true before.

**Three controls are named in the recording and still emit a coordinate,
correctly.** A spin button, a notebook tab and a tree-view row offer AT-SPI no
click or press action, so the generator falls back to a coordinate and says
which element it means and why: *"'Count' was named, but offered AT-SPI no
click or press action, so this has to stay a coordinate"*. That is the
designed ladder working, not a gap.

### The check key, run live at last

The one row in the table above that still read "tested; not yet run live".
Pointing at a widget and pressing `ctrl+1` recorded three assertions against
the probe window — `gui.expect_text(role=Role.TEXT, name="Name",
equals="Ada")`, `gui.expect_checked(role=Role.CHECK_BOX, name="Enabled",
checked=True)` and `gui.expect_showing(role=Role.PUSH_BUTTON, name="Save")` —
which replayed clean against a fresh window.

Clean is not the same as meaningful, and this project has been caught by that
distinction before, so the assertions were run again with every *action* line
commented out and only the assertions left. Against a fresh window they fail,
as they must: `AssertionError: expected 'Name' to read 'Ada', but it reads
''`. The checks assert rather than merely run.

### Redaction, against a real password field

The probe window publishes a real `password text` widget, which is the one
signal redaction keys off and the one thing no unit test can produce. All
three modes behave as documented, with `hunter2swordfish` typed into it:

- default — the password becomes `os.environ["SECRET_1"]` in the script and
  ordinary text stays literal;
- `--sensitive` — *both* fields are redacted, `SECRET_1` and `SECRET_2`;
- `--no-redact` — the literal is written, which is what it is for.

And the warning in the README and `docs/recipes.md` is **accurate, not
cautious**: the saved `--save-session` JSON carries the plaintext either way,
sitting next to the `"sensitive": true` flag that marks it. Redaction happens
at generation time, exactly as documented. A `.json` from a session that
touched real credentials is a credential file.

### Text beyond Latin-1, across nine scripts

The Chinese failure drove the keysym fix; these are the other shapes the same
path has to survive. Typed into the probe window and read back from the
widget, then compared against what the recorder captured — all nine matched,
and each generated the right `set_text` call:

| | sent | captured |
|---|---|---|
| Chinese | `你好` | ✓ |
| Arabic (RTL) | `مرحبا` | ✓ |
| Hebrew (RTL) | `שלום` | ✓ |
| Emoji (astral plane) | `😀🎉` | ✓ |
| Latin-1 accents | `café` | ✓ |
| Latin Extended | `Ċħŗ` | ✓ |
| Greek | `αβγ` | ✓ |
| Cyrillic | `Привет` | ✓ |
| Mixed | `aA1 你好 é` | ✓ |

The astral-plane emoji is the interesting one: a single keysym above the
BMP, and the case a naive UTF-16-shaped decoder splits. Greek and Cyrillic
are the other: both have legacy X keysyms of their own, and `xdotool`
nevertheless sends them through the direct-Unicode block, so the same branch
handles them.

### A modal dialog: found, reproduced, and not fixed *then*

**Fixed 2026-11-21** -- see "The modal dialog, fixed and measured both ways"
above, which took exactly the cheaper route this entry describes at its end.
What follows is the record of the run that found it, kept as written.

The one finding of this run left open, and the most serious. Recording
"click `Confirm`, then click `OK` in the modal dialog it raises" produces a
script that **validates clean, runs clean, and does the wrong thing** — the
failure mode this file keeps warning about, caught again:

```
press 1 at (360, 318)  -> window 'Probe Window', element None
press 2 at (405, 318)  -> window 'Probe Window', element button 'Confirm'
```

Press 2 landed on the dialog's `OK` button, whose extents were measured live
at (362, 301, 86, 34). It was recorded as a click on **`Confirm`** — the
button of the *parent* window that happens to sit under the same point —
because `Confirm` is at window-relative y 218 and the window origin is
(100, 100), so the two overlap exactly. The generated script therefore opens
the dialog twice and never dismisses it, which the replay confirms: the
window list afterwards still has `Confirm Action` in it.

**The cause is structural, not lag.** A click that dismisses a window is
always consumed after that window has gone: the application processes the
press, `dialog.run()` returns and the dialog is destroyed, all in
milliseconds and all independently of the recorder, which reads a stream from
another process. By the time the press is resolved there is no dialog left in
the tree to resolve it against, so the hit test answers with whatever is
underneath. It is the same shape as the menu problem `_popup_at` exists for —
"the press is consumed after the popup has closed" — but a dialog is an
ordinary toplevel, and nothing remembers those.

**The toplevel check did its half.** Press 1 *was* refused rather than
misnamed: by its consume time the dialog had already opened over it, so
`element_at` answered with a dialog element, and the check added this same
day caught the mismatch and degraded to a coordinate with a note. Without it
press 1 would have been confidently wrong as well.

**Why it is not fixed here.** Detecting "a window that covered this point has
since vanished" needs a window list per click, and window listing is the
expensive question this resolver has already been tuned hard to avoid — the
motion cache and `_recent_window` exist for exactly that reason. A cheaper
route is visible and worth designing properly rather than landing in a hurry:
the resolver *already saw* the dialog, at press 1's resolve, in the very
element it refused. Remembering the toplevels named in elements it has
already looked at, with their rectangles and for a second or two, would cost
no extra round trip and would let press 2 be refused the same way press 1
was. Refusing is enough to fix the replay, too, and that is the part worth
saying: the coordinate the click would fall back to is window-relative to the
parent, the dialog opens in the same place, so a refused-and-coordinate script
dismisses the dialog correctly where today's confidently-named one does not.

**Measured, not chased further.** mate-calc's own numeric display answered
empty through both AT-SPI's `Text` and `Value` interfaces after a real
`7 + 3 =` driven the same way the recording above drove it, on this
`mate-calc` build in this environment — a question about what this
particular build publishes, not about anything in this repository, and not
pursued past confirming it is not this project's own resolution or replay
at fault. Separately, the About dialog's `Close` button has no reliable
accessible action here (the toplevel-mismatch fix above only proves the
*wrong* element is no longer named, not that a right one exists to name
instead), so its click degrades to a coordinate the same as any other
last-resort locator — and a repeat run under otherwise identical conditions
left that particular dialog open, consistent with the coordinate not
tolerating a rendering difference as small as a few pixels, which is a
known, general property of coordinate fallbacks and not a new finding.

## Run live on Windows 11 (build 26200), interactive desktop

2026-09-19, the console session itself (not SSH) — the exact gap the row
above used to name. `scripts/win32-live-capture-check.py` is the Windows
counterpart of `live-capture-check.py`, closing it the same way: a real
`SetWindowsHookExW` hook, a real window (`scripts/win32_probe_window.py`, a
hand-rolled `EDIT`/`BUTTON`/`STATIC`/`SysTabControl32`/`COMBOBOX`/
`SysListView32`/menu-bar window — not an OS application, for the reason in
its own module docstring), and the whole pipeline run over what came back.

**A real bug, found on the first live run and fixed before this line was
written.** Typing `"Ada"` produced three raw `key_press` events named
`0xe7` with no text at all, and the generated script replayed
`gui.tap_key("0xe7")` three times instead of typing anything. `0xE7` is
`VK_PACKET` — the virtual key `SendInput`'s `KEYEVENTF_UNICODE` arrives as,
which is not only how a synthetic probe types but how IMEs, on-screen
keyboards, and other remote-input tools produce text too — and
`ToUnicodeEx` cannot translate it: it maps a virtual key through the active
keyboard *layout*, and no layout defines `VK_PACKET`. The character was
never missing, only unread: `KBDLLHOOKSTRUCT.scanCode` carries it verbatim
for this one virtual key. Fixed in `Win32CaptureBackend._record_key` — see
the CHANGELOG.

**Confirmed working, full pipeline, one purpose-built window:** typed text
landing correctly (`gui.type_text`, read back through `uia`'s own
`Element.text` rather than a raw `GetWindowText` — see pyguitest's own
`docs/validation.md` for why that distinction mattered), a plain button
click, a real menu bar (`Actions` → `Do Thing`), a `SysTabControl32` tab
switch, a `COMBOBOX` selection, a checkbox toggle, a right click dismissed
with Escape, a scroll, a double click, and — the two deliberately adversarial
cases — a window **drag** mid-recording and a **maximize/restore** cycle,
neither preceded by a `WindowActivate` event. Both correctly produced "the
window moved, so its origin is read again" in the generated script
(`generator/python.py`'s `_ensure_geometry`, previously fixed for exactly
this shape of bug per its own docstring, now confirmed live on Windows too)
— three re-reads for three real geometry changes, all landing at the right
place on replay against a fresh window.

A **real `SysListView32`** (report view, a real header, real rows) offered
`Element.click()`/`.selected` a working `SelectionItem` action — confirmed
in isolation (`False` before a click, `True` after) — unlike this window's
tabs, menu items, and checkbox, none of which offer UI Automation any
click/press action at all, so the generator correctly falls back to a
coordinate for those and says so in a comment. A list selection did not
reproduce in the first full run, and was first put down to resolver lag; it
was the probe window. A plain report-view list only selects when the click
lands on the item's *label*, and the recorded click was at the centre of the
row's UI Automation rectangle -- blank space to the right of the word -- so
nothing was selected at record time either, and the replay faithfully
reproduced that. Setting `LVS_EX_FULLROWSELECT`, as real list views nearly
always do, made the same recording replay with the row selected.

**A real application, not only the purpose-built window:** recording and
replaying typed text, Ctrl+A/Ctrl+B (bold), and opening/closing the File and
Edit menus against Windows 11's own Notepad. The generated script correctly
recorded and replayed the click and keystrokes; what made the round-trip
*look* like a replay failure was Notepad itself, not this package —
**Windows 11 Notepad restores its previous draft session even after the
process is killed outright** (`taskkill /F`, no graceful shutdown, no save
prompt possible), so "kill the process" does not mean "next launch starts
blank" the way it does for a hand-rolled window or most classic Win32 apps.
A second run's typing landed in the *same* restored, previously-typed
document rather than a fresh one, reading back doubled. Confirmed by
listing the window's own elements before touching anything: a freshly
"killed and relaunched" Notepad came back with the exact draft tabs open
before the kill, unmodified. Not a recorder bug and not chased further as
one; recorded here because it is a real trap for testing Notepad
specifically; the earlier, purpose-built-window checks are unaffected and
are what this project leans on for anything needing a clean slate.

**Two more things this run settled, briefly:** `services.msc`,
`certmgr.msc`, and `regedit.exe` all auto-elevate via UAC on at least this
machine (confirmed by a non-elevated process being refused even
`TerminateProcess` on them) — out of reach for a non-elevated recorder
session by UIPI before capture even enters into it, which is why the
"real application" checks above use Notepad and a hand-rolled window rather
than one of those. `--doctor` now says so up front on Windows: whether this
process is elevated, and whether the window in front is.

**A second pass, on what a recording depends on but a probe window does not
exercise,** found four more bugs, each reproduced before it was fixed and
described in the CHANGELOG: a script redirected to a file was written in the
ANSI code page rather than UTF-8; Ctrl-C did nothing while recording; the
recorder recorded the Windows Terminal it was started from; and a fall-back to
a smaller UI Automation context said nothing about why. `--doctor` now reports
whether the recorder and the window in front are elevated.

**Not verified, and why.** AltGr (the fake left Control Windows sends with it,
scan code `0x21D`) is handled and unit-tested, but this machine has a US
layout, which has no AltGr, so it has not been seen on a real keyboard; dead
keys are in the same position. The `LowLevelHooksTimeout` limit itself has not
been provoked. What has been measured is the callback's cost: 0.04 ms at the
median and 3 ms at the worst over 20,000 key-downs, against the 300 ms limit.

## Run live on GhostBSD 26.1 / MATE, recorded and replayed (2026-09-20)

A private Xvfb with the real MATE window manager (`marco`) on it, a private
session bus and a private accessibility bus -- never the desktop the machine was
being used from -- with real applications on it: mate-calc and pluma. Each was
recorded with the CLI, the generated script replayed into a fresh copy of the
application, and then replayed again into a window moved across the screen.

**Confirmed working:** `7 + 3 =` in mate-calc, by button name, replayed into the
same window and into a moved one, the display reading `10` each time; typed text,
a Ctrl+Home chord and a menu in pluma, replayed into both, the document reading
back exactly; `File → New` in pluma by menu-item name, two document tabs after
replay with teleport motion.

**Found and fixed, all described in the CHANGELOG:** a click on an open menu item
recorded as the widget under the menu (`gui.button("Open")` for `New`); a click
near a window's corner recorded against its one-pixel GTK leader window; the
header printing enum reprs; a misleading "another session" note; and the live
check itself, which silently tested nothing here and leaked a daemon per run. The
popup bug took three attempts to fix live because each passed its tests and
changed nothing -- the press is consumed after the popup has closed, and a closed
item's size is not always a sign of it -- and the second and third were found by
tracing the real recorder rather than by reading it.

**Measured, not fixed:** `Session.focused()` is a walk of every node on the
desktop, ~1.5s per call on pluma's 461 nodes (~3ms a node), and the recorder calls
it once per run of typed text -- that is the "fell 1.7s behind live input" note in
a light recording, and it grows with the application. A prototype that reads only
the active frame, skips what is not showing and stops at the first hit took 0.3s
on the same tree. It belongs in pyguitest, so it is recorded here rather than
worked around. **Not run:** the user's own live desktop, where the same fixes are
unconfirmed.

## Run live on the developer's own GNOME Shell 51.rc desktop (2026-09-21)

The line the section above ended on — "**Not run:** the user's own live
desktop" — closed. Fedora 45, GNOME Shell 51.rc, Wayland, recording through
the session's own XWayland on `:0`, with `gedit` (GTK3) as an XWayland client
and again as a native Wayland one. Recorded with the `Recorder` API, driven
by pyguitest through in-process uinput, and each generated script replayed
into a fresh copy of the application with the document read back through
AT-SPI afterwards — because a script that runs clean and does the wrong thing
is the failure this project keeps meeting.

**Confirmed working:** typed text, a click on a named `Open` button, the file
chooser it raised recorded as a second window, and the Escape that dismissed
it — generated as `gui.expect_window(...)`, `gui.focus_window(...)`,
`gui.type_text(...)`, `gui.button("Open").click()`,
`gui.wait_for_idle(pid)`, and window-relative coordinates for the move. The
script replayed into a fresh XWayland gedit with the document reading back
`Ada Lovelace`, and into a *native Wayland* gedit after one edit described
below.

**Four bugs, each reproduced before it was fixed.**

- **`stop()` from another thread silently stripped every window and element
  off the backlog.** It closed the resolver's pyguitest session the moment it
  was called, while `run()` was still consuming what capture had already
  delivered — and resolution happens at consume time. The recording kept its
  coordinates and lost its names: bare `gui.move_mouse(...)`/`gui.click()`
  with no `expect_window` at all, validating clean, with nothing saying what
  had been lost. Proved by control rather than by reading: the *identical*
  interaction generated `gui.button("Open").click()` when the consumer was
  given 20s to catch up first and a bare coordinate when it was not. `stop()`
  now stops capture immediately and leaves the context to `run()`, which
  closes it once it has finished with it. This is the documented way to end a
  run from another thread, so every watchdog and check script was exposed to
  it.

- **A recording made on a Wayland desktop said it was made on X11.**
  `scoped_environment` removes `WAYLAND_DISPLAY` on purpose, so that a
  recording of X clients is not described as a Wayland session — and the same
  stripped environment was then handed to the detection whose answer decides
  `environment.xwayland`. `_classify` needs that variable to say XWayland at
  all, so every recording ever made on a real Wayland session came back
  `x11`: no note, no header block, a script indistinguishable from one
  recorded on Xorg while native Wayland clients had been invisible to it
  throughout. `--doctor` said `xwayland` about the same session in the same
  minute, because it detects against the ambient environment — two paths
  disagreeing, with the wrong one going into the file. It contradicted
  [architecture.md](architecture.md#wayland-capture-evdev-not-a-compositor-protocol)'s own
  claim that this "says so in the recording and in the generated script's
  header". Now asked of the server being recorded: XWayland advertises an
  `XWAYLAND` X extension, which is the only thing that can tell a session's
  own XWayland from a private Xvfb started on that same session — both have
  the two variables set. Checked both ways on one machine: `:0` lists it and
  an Xvfb on `:77` does not.

- **Window identity was fixed from a window that had already reacted.** The
  resolver establishes a window's identity the first time an event resolves
  to it, which is consume time. With the consumer behind, gedit was first
  seen as `*Untitled Document 1 - gedit` — the modified-marker title that
  does not exist until the recorded typing has happened. Nothing had seen it
  drift, so the generator judged it stable and matched on it, and the replay
  raised `WindowNotFound` on its first line against a freshly opened copy.
  The resolver is now primed at `start()` with every window already open —
  one window list, 2ms measured — so a title that moves during a recording is
  seen to have moved and the generator reaches for the app id instead.

- **`environment.display` recorded the ambient `DISPLAY`,** not the one being
  recorded, so a recording made with `--display :99` put the developer's own
  `:0` in its header — the one fact that header exists to carry. It reads the
  environment it is handed now, which is also what the XWayland probe above
  asks about.

**Found here, fixed upstream in pyguitest, and the reason this run was worth
making:** `Session.focused()` cost **4.49s** a call on this desktop and
returned the **wrong element** — GNOME Shell's own `Main stage` toplevel,
because both the shell and the focused widget publish `FOCUSED` and a
root-first walk reaches the shell's first. That single call is the whole of
the "fell 6.2s behind live input" note in these recordings, and this tool's
own rule (see
[architecture.md](architecture.md#typing-goes-where-focus-is-not-where-the-pointer-is))
treats a toplevel answer as "no answer" — so the recorder paid 4.5s per run
of typed text to be told nothing. Scoped to the active window's application
it is 0.33s and correct; the lag in a comparable recording fell from 6.2s to
1.6s. See pyguitest's `docs/validation.md`.

**A gap this run measured rather than closed:** an app id is
protocol-specific, and a recording only ever sees the one it was made
through. gedit is `Gedit` through XWayland (the `WM_CLASS` class) and `gedit`
natively; gnome-calculator is `gnome-calculator` and `org.gnome.Calculator`.
Replayed against the same application running natively, the generated script
raised `WindowNotFound: no window matching app_id='Gedit'` on its first line
— loud, which is the design, but silent about *why*. pyguitest's
`expect_window` has always accepted several ids for exactly this, so the
generator now writes that advice into the script whenever the recording was
an XWayland one. Editing the line to `app_id=("Gedit", "gedit")` made the
same recording replay into a native Wayland gedit, document reading back.

**Not fixed, and known:** typed text still comes out as `gui.type_text(...)`
rather than a named field here, and correctly so — gedit's document area
publishes no accessible name, so there is nothing to address it by. Element
*geometry* for native Wayland clients is wrong rather than withheld upstream;
this tool is insulated from it by its own containment checks, which is why
clicks there degrade to coordinates rather than to wrong elements.

## Known gaps

- ~~**X11 still passes OS key autorepeat through to the normalizer.**~~
  **Closed 2026-11-13, by measuring it.** The question was whether a held
  key reaches XRecord as repeated KeyPress events or as the core protocol's
  synthetic KeyRelease-then-KeyPress pair -- the latter would have needed
  `event.time` comparison and a one-event release buffer in the capture hot
  path. Measured on a live Xorg session (Mint/Cinnamon, python-xlib 0.33),
  holding one key for 2.0s through XTEST while recording:

      events recorded for that keycode: 13
      presses=12 releases=1
      VERDICT: repeats arrive as PRESS ONLY

  Two things fell out of that. XTEST-synthesised keys *do* autorepeat on
  this server, so no real device was needed after all -- the earlier note
  here assumed otherwise and was wrong. And because repeats are press-only,
  the fix is the same held-keycode guard win32 uses, with no timestamps and
  no buffering. An X server that does send pairs stays unfiltered, as it
  was before, so the guard can only help.
- ~~**`scripts/live-capture-check.py` itself records and regenerates but still
  never replays**, where the Windows one replays by default. Every replay in
  this file, including the private-Xvfb round trips above, was run by hand
  rather than by that script.~~ **Narrowed 2026-10-16:** the check now ends by
  running the generated script against fresh windows on the same private
  server and fails on a non-zero exit, a 120s overrun, or a scene the replay
  destroyed (`--no-replay` skips it). Observed twice on a Fedora 45 machine:

      validate: clean
      round trip: recording.json re-rendered identically
      replay: PASS -- the generated script ran clean against fresh windows

  (exit status 0, both runs). What is still true from the original entry: a clean exit is a weaker read
  than a real end-state verification -- the worst bug of the GhostBSD day
  produced a script that validated clean *and* ran clean, and only reading an
  end state back (the tab count, the calculator's display) showed it doing
  the wrong thing. The replay step covers everything the script asserts for
  itself (`expect_window`, element lookups, the API floor); a richer
  end-state read against the zenity entry needs an element-level read-back
  the bare-server scenario does not reliably have.
- ~~**A click that dismisses a modal dialog is recorded as a click on whatever
  is underneath it.**~~ **Fixed 2026-11-21**, by the route the entry asked for:
  the resolver remembers the transient toplevels it has already seen over a
  point, with their rectangles, and refuses to name an element from a
  persistent window underneath one of them -- no window list per click. Found,
  reproduced and characterised on 2026-09-23; fixed and measured both ways on
  a real GTK modal, with the defect watched happening on the same desktop with
  the fix switched off. Both runs are in their own sections above.
- **No UI yet.** The design calls for a timeline, inspector and source preview;
  this is the CLI and the engine underneath it.
- **Two recordings have been made of a real desktop application** — a file
  manager, a text editor and a terminal on GhostBSD, and Windows 11's own
  Notepad (both above). The first found three bugs in one pass, all now fixed
  (see the CHANGELOG), the worst of which made any recording of an editor fail
  at replay; the second is what turned up Notepad restoring its previous draft
  session, which is a trap for testing that application rather than a defect
  here. ~~The routine live check still uses two GTK windows on a private
  server, so this remains the thinnest-covered part of the tool.~~
  **Narrowed 2026-09-23:** `scripts/gtk_probe_window.py` now puts a real
  control set on that server -- combo box, notebook, tree view, menu bar,
  radio pair, check box, spin button, password field -- and recording against
  it found three bugs in an afternoon. What is still thin is *real
  applications*: a purpose-built window cannot surprise you the way a shipped
  one does, which is the whole point of the two recordings above.
- ~~The CI `live` job has never run on a GitHub runner.~~ **Closed:** it now
  runs green on `ubuntu-latest` on every push, so the Ubuntu package names and
  daemon paths are observed rather than reasoned.
- ~~**A double click on a named element is emitted on the element itself only
  where the installed pyguitest has `Element.double_click`.**~~ **Closed:** the
  floor guarantees it -- 0.11.0 when this row was closed, higher since -- and
  `Element.double_click` has been in since 0.10.0, so the
  `double_click_element` fallback and the probe that chose between the two
  spellings are gone. The element is looked
  up, its rectangle read *at replay*, and `element.double_click()` called
  there — the element stays the locator and the gesture stays one gesture. It
  still needs the element to have a trustworthy rectangle, and falls back to
  two `Element.click()` calls where it does not, which no toolkit is obliged
  to read as a double click. A triple click has no primitive and emits three
  clicks.
- **Element resolution needs `Capability.ELEMENT_GEOMETRY`**, added upstream
  for this and released in pyguitest 0.4.0. A pyguitest without it declares
  the capability nowhere, so the recorder degrades to coordinates and says so
  rather than failing. (The floor is higher than that, and set by
  `pyproject.toml` rather than by this capability — see the README's install
  section.)
- ~~**pyguitest cannot look a window up by application id**, only by title
  regex.~~ **Closed:** `find_windows`/`find_window`/`wait_for_window`/
  `expect_window` have taken an `app_id` since pyguitest 0.7.0, well inside
  the floor, and the generator uses it — a window whose title drifted comes
  out as `gui.expect_window(app_id=...)`. No helper is written into the script
  to do it, and none has been since the private helpers stopped being emitted
  in 0.2.0.
- **pyguitest's X11 backend could not be pointed at a display by argument.**
  Fixed upstream; the recorder still sets `DISPLAY` around the call, which
  works on any version.
- **GTK4 applications cannot be located by AT-SPI hit-testing.** Their
  widgets report a size at the origin and no position, so `element_at`
  returns the frame for essentially every point — measured across
  gnome-calculator (48 of 49 sampled points), baobab (42/49) and
  gnome-text-editor (48/49). Nothing above AT-SPI can recover a position
  that was never published, so **clicks** there come out as coordinates.
  Typed text is the exception and does get named, through focus rather than
  geometry — see
  [architecture.md](architecture.md#typing-goes-where-focus-is-not-where-the-pointer-is).


## The win32 live check's verification, corrected (2026-09-23)

Two consecutive runs of `scripts/win32-live-capture-check.py` on the Windows
box failed at *different* points -- `role='entry'` one run, `role='list item',
name='Gamma'` the next -- with capture, generation and `validate` clean both
times. The cause was the check's own verification, in three parts, all fixed:

- **A tab's controls are not in the UI Automation tree at all while another
  tab is selected.** Measured on the probe window: with List showing, the
  entry is absent even from a search that asks for invisible elements, and it
  reappears when General is selected again. The verifier read the entry
  *before* selecting any tab, so it depended on whichever page the replayed
  script happened to leave showing. Every control is now read with its own
  tab selected first.
- **A flat 0.6s after a tab click is a guess.** The driver and the verifier
  now wait for the page's own controls to appear, which is the only signal
  that the click landed -- `_select_tab` in the check.
- **A failure now says what the window was publishing.** That wait first
  reported "the 'List' tab never showed its 'list item'" and nothing else;
  with the tree in the message the state named itself -- General still
  showing, `push button:'Restore'` (the replay leaves the window maximized) --
  which is what pointed at the click and the page rather than at the recorder.

**Still open, in two parts.** First, pyguitest's `element()` intermittently
misses an element that is present: the same query that fails one moment
answers the next, and `find_elements()` on the same window finds what the
lookup missed (measured on this box and on Windows 11; see pyguitest's
`docs/validation.md`). The check retries every lookup now, which is enough for
that. Second, and not explained by it: with the retries in place the
verifier's click on the List tab still does nothing *in the check's own
process*, repeatably, while the identical click from a separate process works
every time -- including with the window maximized, with the pointer parked
first, on the already-selected tab first, with two sessions in the process, and
after a Recorder has been started and stopped in that process. Each of those
was measured and eliminated. The check now reports the state it finds when this
happens (`showing: page tab 'General', entry:'', ... push button:'Restore'`),
which is what stopped it looking like a recorder failure -- but the cause is
still open, and instrumentation inside the check is where the next attempt
should start.

**2026-09-27: still open, and blocked one step earlier this time.** The next
attempt did add that instrumentation -- `GetForegroundWindow`,
`GetWindowThreadProcessId`, `GetGUIThreadInfo` on both this process's thread
and the foreground thread's, and the tab control's own `TCM_GETCURSEL` read
back directly (ground truth independent of UI Automation) -- placed around
`_verify_replay`'s `_select_tab(gui, title, "List")` call. It never fired: two
consecutive live runs on this box (pyguitest 0.14.0, editable-installed from
the sibling checkout, which also carries the `click_by_pointer` fallback that
0.14.0 cuts) both
failed one step earlier and at the identical line both times --
`gui.element(role=Role.TEXT, name="Gamma").click()`, inside the *replayed
script's own subprocess*, with

```
_ctypes.COMError: (-2146233079, None, (None, None, None, 0, None))
...
pyguitest.errors.CapabilityUnsupported: ELEMENT_ACTION is unsupported on uia:
the do default action pattern failed on this element: (-2146233079, ...)
```

That return code is .NET's `InvalidOperationException`, the same one this
file already has on record for a combo box's `LegacyIAccessiblePattern` shim
(see "the win32 live check's verification, corrected" further up and
pyguitest's `CHANGELOG.md`). What is new is that it is now this `SysListView32`
*cell* raising it, not just the combo box -- and raising it every time on this
box, where the 2026-09-26 session recorded the same element's shim as
cleanly *absent* (`_call_pattern` returning "not offered" rather than raising),
which is what let `click_by_pointer`'s fallback reach it there. `_call_pattern`
in `uia.py` treats those two outcomes as deliberately different -- "not
offered" falls through to a coordinate click, "offered but refuses" is raised
loudly on purpose -- so this is either a same-element pattern whose
availability is itself racy (in the shape of the already-documented
intermittent-`element()` finding above, one level deeper: the *pattern*
answering differently run to run rather than the *element* itself), or a
narrower repeat of the combo-box shim bug on a second control type. Neither is
confirmed; both are guesses from two data points. This blocks the click
mystery investigation rather than explaining it -- the verifier's process
never got far enough to reach the List-tab click this session -- so that
question is exactly where it was, and the instrumentation for it was written,
tried, and (having never executed) removed again rather than left
unexercised in the checked-in script. The next attempt should either work
around this ListView-cell failure first (`--no-replay` skips it entirely but
also skips the click mystery, since that only reproduces during `_verify_replay`
after a real replay) or chase it as its own bug -- reading what
`LegacyIAccessiblePattern.GetCurrentPattern`/`DoDefaultAction` actually returns
for that cell across several tries would settle which of the two guesses above
is right.

**Closed 2026-09-27, by routing around the cell entirely rather than settling
which guess was right.** Measured live against the same probe window: a
`SysListView32` row's *own* accessible (role "list item") has always answered
with a real `invoke`, `select` and `scroll into view`, live, every time this
was checked -- it is only the cell's nested *text* run, hit-tested more
precisely at the exact centre point, whose action list is the one flip-flopping
between empty and a bogus "do default action". So the racy half and the fixed
half are two different accessibles standing at the same pixel, not one
accessible answering two ways, which is a third explanation neither of the two
guesses above named. `DesktopResolver._live_at` now calls a new
`_past_a_bare_text_leaf` (Windows-only) immediately after `element_at`: where
the hit test answers a "text" element whose actions are *exactly*
`["do default action"]` and whose parent is a "list item", the parent is named
instead. Scoped as narrowly as `_CLICK_IS_AN_EXPAND` on purpose -- a structural
check on role and action list, made before anything is ever invoked, not a
guess from a caught exception -- so a recording now writes
`gui.element(role=Role.LIST_ITEM, name="Gamma").click()`, which has a stable
route regardless of whatever the text leaf's shim does on a given run.
`click_by_pointer`'s fallback stays exactly as useful as it was for every
other "nothing published" case; this fix means the ListView row is simply
never handed to it, or to the shim, in the first place. Pinned by four tests
in `tests/test_resolver.py` (the recovery, a text leaf with a real action of
its own left alone, one with no list-item parent left alone, and the Windows
gate). **Not re-measured against a full record -> replay round trip this
session** -- the fix and its tests are against the resolver directly, on the
same live control the two guesses above were read from -- so a next live run
of `scripts/win32-live-capture-check.py` is what would confirm the *whole*
click mystery investigation can now reach the List-tab step it was blocked
before.

**Also found on the X11 side while doing this, upstream:** replaying a
generated script against the GTK control-set window, the entry and the check
box landed correctly and then `gui.menu_item("Gamma").click()` -- an item in an
open combo-box popup -- died with
`ValueError: Attempting to generate a mouse event at negative coordinates:
(-2147483647, -2147483647)` from dogtail, via `atspi.py`'s `self.node.click()`.
AT-SPI's INT_MIN sentinel for "not showing", handed to the injection layer
instead of being refused. See pyguitest's `docs/validation.md`.

**Also worth knowing for these harnesses:** `move_window` and
`resize_window` are EWMH client messages, so on the bare Xvfb the live check
starts they do nothing at all rather than failing. Nothing in the generator
emits them today, so no recording is affected -- see pyguitest's
`docs/validation.md` for the measurement.



## Radio groups and a nested tree, and what they found (2026-09-23)

Both probe windows grew the two controls whose *structure* is the point: two
radio groups that must not see each other, and a tree with a branch that
starts collapsed. `scripts/gtk_probe_window.py` gained a second radio group
(Compact/Comfortable, separate from Small/Large) and a `Tree` page, and
`scripts/win32_probe_window.py` a `Groups` page with two radio groups and a
`SysTreeView32` (Documents -> Reports -> Q1/Q2).

**The Windows tree worked end to end**, by name and by mouse: a double-click
opened a branch (`page tab 'Groups'` then `tree item 'Documents'`, `'Reports'`,
`'Q1'` all resolved), `element.do_action("expand")` opened one without any
input at all, and the nested `Q1` came back `selected=True` after a replay
that only ever sent clicks. GTK's did not: `Gtk.TreeView` publishes a row as a
`table cell`, and neither a double-click (which only activates the row), nor
`Right`, nor a click on the expander left the child rows in the accessible
tree -- so the GTK nested-tree *drive* is still to do, while the Win32 one is
covered. Note also that a hidden `Gtk.Notebook` page keeps its rows in the
accessible tree, where a hidden `SysTabControl32` page's controls vanish from
it; the two platforms disagree about what "not showing" means.

**A `BS_GROUPBOX` swallowed the radios**, which is why the first version of
this found nothing: with one, a click at a radio's *own* reported centre
resolved to the group box (`push button 'Priority'` for a click aimed at
`High`) and the radio never moved -- measured, and the reason the probe now
uses plain `STATIC` captions with `WS_GROUP` for the separation. Both groups
are independent: `select()` on `High` moved the priority group and left
Safe/Fast alone, and `select()` on `Fast` moved the mode group with `High`
still selected.

**The generator now prefers a name for a selection as well as for a click.**
A radio button and a tree item publish `select` and no `click`, so a recorded
click on one used to fall all the way to a coordinate -- the one locator that
breaks when the window moves. `ElementRef.selectable` mirrors `clickable`, and
the click ladder now tries `click()`, then `select()`, then a coordinate; the
`locators` setting still says to favour coordinates when that is what is
wanted, and `actions is None` (a recording made before the field existed)
keeps the old rendering. Six unit tests in `tests/test_generator.py` cover it,
including the repeated-click and unknown-actions cases.

**Still open from the same run.** The label the replayed tour ends on reads
`'clicked 3'` where a clean replay must read `'menu 5'`, and `'menu 4'` in
another run: the recorded clicks that come *after* the replay drags and
maximizes the window do not all land, which is exactly the shape of failure
this check exists to catch. And the replay of a generated script that clicks
the Groups tab by coordinate failed to switch it, so the tree items were not
there to find -- the same "click lands nowhere" family the focus fix narrowed
but did not close.

## The GTK nested-tree gap, closed (2026-09-24)

The previous run left "the GTK nested-tree *drive* is still to do" open.
pyguitest gained `Element.expand()`/`collapse()`/`expanded`/`expandable`
(both backends; see that repository's changelog) specifically to close it,
and this generator now prefers them over `double_click()` for any element
that reports one.

**Confirmed live, both directions of the bug.** Recording a real
double-click on the GTK probe window's `Documents` row (private Xvfb,
`gtk_probe_window.py`) produced `gui.element(role=Role.TABLE_CELL,
name="Documents").expand()` -- and a screenshot of the raw double-click
itself showed the row merely *selected* (highlighted, still collapsed),
confirming again that `double_click()` was never going to work here.
Replaying the generated script against a fresh window actually opened the
row: `Reports` and `Notes` appeared as children, screenshotted after
switching back to the Tree tab. `validate()` on the generated script: `[]`.

**Two bugs found and fixed on the way, both regressions the new field would
otherwise have caused silently:**

- `ElementRef`'s dict round-trip (`_rebuild` in `model/events.py`) lists
  fields by hand rather than reading them off the dataclass, so the new
  `expanded` field was reconstructed as `None` on every `--regenerate` and
  every `--save-session` reload, regardless of what was recorded --
  `to_dict` (which uses `dataclasses.asdict`) carried it out fine, only the
  read-back silently dropped it. `test_expanded_round_trips_through_to_dict_and_back`
  in `tests/test_model.py` exists because `save_button`, the fixture the
  existing round-trip test used, carries no `expanded` state either way and
  would not have caught this.
- `test_resolver.py`'s `FakeElement` had no `.expanded` attribute at all;
  `_describe_element` now reads it unconditionally, so every resolver test
  using the default fixture would have raised `AttributeError` the moment
  this landed. Given a default of `None`, same as pyguitest's own answer for
  "not expandable."

23 new tests total, across `pyguitest/tests/test_atspi.py`,
`pyguitest/tests/test_uia_backend.py`, and this repository's
`tests/test_generator.py`, `tests/test_model.py` and `tests/test_resolver.py`.

## `selectable` was blind on GTK the whole time it claimed to be fixed (2026-09-24)

Found doing exactly what was asked for after the above: record a session,
replay the generated script while recording *that*, and see how closely the
two agree. A varied sequence (type text, click a button, click a radio,
click a page tab, expand a tree row) recorded against the live GTK probe
window surfaced it before the second recording was even needed -- the raw
JSON from the first recording showed the `Tree` page tab's `actions` as `[]`,
and the "Radio groups and a nested tree" entry above's own `select()`
feature reads `selectable` from exactly that field. It was never wrong on
Windows because Windows 11, the only platform it was measured against, was
the one platform where it happened to be right.

`ElementRef.selectable` now reads pyguitest's own `Element.selectable`
(captured in `_describe_element`, carried through the JSON round trip, both
new gaps of the same shape the `expanded` field opened two sections up and
caught the same way: a fixture or round-trip test with nothing to catch a
silently-dropped field). Confirmed live: the `Tree` tab recorded as
`gui.element(role=Role.PAGE_TAB, name="Tree").select()` where it used to
fall to a coordinate, and replaying it against a fresh window actually
switched the tab.

**Worth doing again.** The record/replay/record comparison did not even need
its second half here -- reading the first recording's own JSON was enough
once the question was "does the actions list actually say what I assumed
it says." The second half (replay while recording, diff the two) is still
worth running as its own pass; nothing in this session got to it.

## Ran the second half, found a pyguitest bug (2026-09-24)

Recorded session A (click a field, type, click Save, click a radio, click a
page tab, double-click a tree row) against a live GTK window, replayed the
generated script against a *fresh* copy of the same window while a second
recording watched, then compared. The raw event counts diverged exactly as
expected -- session B saw `move_mouse_naturally`'s real pointer motion and
nothing else, since `Element.click()`/`select()`/`expand()`/`set_text()` all
act through the accessibility bus with no X input to see, by design. That
part is not a bug.

Checking whether B's replay actually *reproduced* A's end state was: the
Name field and the tree both matched, but the `Large` radio and `Enabled`
checkbox stayed unchecked, though the script ran with no error. Isolated
outside either recorder: `element.click()` on that radio returned normally
having changed nothing; `element.do_action("click")` on the identical
element toggled it every time. This is a pyguitest bug, not this
repository's -- `AtspiBackend.Element.click()` tried dogtail's own
coordinate click first and the action interface only as a fallback from an
exception, and GTK reports a checkbox/radio's extents as its *whole row*
(494px, to the window edge) rather than the small toggle the row reacts to,
so the coordinate click lands in dead space and dogtail raises nothing.
Fixed there: the action interface is now tried first wherever one is
published, coordinates only where none is. See that repository's changelog;
nothing in this repository needed to change for it.

This is what the technique was for -- a bug neither recorder's own test
suite would ever catch, since both assert what a script *says*, not what it
*does* once replayed. Worth keeping as a standing check, not a one-off.

## Taken to the Windows box, live (2026-09-24)

Same techniques, against a real Windows 11 desktop over SSH -- reached
through a scheduled task run with `/it` (only when logged on), since plain
SSH lands in Session 0 and cannot see, let alone drive, the interactive
desktop's UI Automation tree at all; every script below ran that way.

**`clickable` was checking the wrong vocabulary on the whole platform.**
Recording a session against the win32 probe window and reading the script
it generated: `gui.checkbox("Enable feature")` was named and correctly
resolved, and its click still rendered as a bare coordinate. Isolated
directly: every interactive UIA control's own `actions` -- a push button, a
checkbox, a page tab -- includes `invoke` and/or `do default action`, never
`click` or `press`, so `ElementRef.clickable`'s AT-SPI-shaped check
(`"click"`/`"press"` only) answered False for everything on this platform.
Fixed; see the changelog. Confirmed live afterward: the same checkbox now
records as `gui.checkbox("Enable feature").click()`.

**Resolved in the generator, not in capture: a double click on a *collapsed*
tree row recorded as `collapse()`.** A double click on an expandable row now
renders as a toggle decided at replay (`collapse()` if open, `expand()` if
not), so the stale read below no longer decides anything. What follows is the
investigation that led there. Isolated to a single double-click event, nothing else: read
`Documents.expanded` directly beforehand (`False`), recorded one
double-click on it, and the JSON `_describe_element` wrote for that same
event carries `"expanded": true`. Win32's native `SysTreeView32` toggles a
row synchronously as part of handling the click, and `_describe_element` is
called from `_element()`, which -- deliberately, per the GTK dropdown-popup
entry above ("a press is resolved when it is *consumed*, which is after the
application has reacted to it") -- resolves after the application has
already reacted, which is *why* popup attribution works at all. That same
deliberate lateness means `expanded` is read after Windows has already
toggled the row, not before, so `_expand_click` reads the row's state
*after* the click it is trying to describe and picks the opposite of the
right verb every time on this platform. GTK's `"expand or contract"` is a
toggle with no OS-side pre-emptive state change, so the equivalent read
there is not stale the same way -- this looks Windows-specific, though
nothing here has tried to break it on GTK on purpose either.

Not fixed this pass: resolving earlier would need to not disturb the
popup-attribution timing the rest of `_element`/`_describe_element` depends
on, which needs more than the scope of a live-testing session to get right.

Two mitigations considered and ruled out without touching anything: reading
`expanded` inside the `WH_MOUSE_LL` hook callback directly contradicts that
file's own documented design (the callback must stay minimal or risk being
silently unhooked at the 300ms mark -- see its module docstring); boosting
the resolver thread's OS priority would not have helped at all, since the
delay is COM/UI-Automation round-trip latency, not scheduling contention.

One mitigation tried and measured live: pyguitest's `uia.Element` was making
several *redundant* `GetCurrentPattern` round trips per description --
`expanded`/`expandable`, `checked`/`checkable` and `selected`/`selectable`
each separately re-asking about a pattern `actions` had already asked about
once each, for all seven patterns, to build its own list. Caching the
pattern *lookup* per Element (not any value read through it, which still
goes back to UIA every time) is a real fix in its own right -- see
pyguitest's changelog -- and cuts real round trips from one `_describe_
element` call. Retested live afterward, isolated exactly as above: still
`"expanded": true` for a row that read `False` immediately beforehand.
Removing a few redundant calls was not enough to win a race against a
synchronous, same-process native toggle; the redundant calls were not
where most of the time was going. The bigger fix -- UI Automation's own
`IUIAutomationCacheRequest`, batching every property `_describe_element`
wants into the *original* hit-test round trip, so there is no second
round trip to lose the race during at all -- is real engineering (new COM
interface bindings, no way to test it without a live Windows box) and
stays out of scope for a live-testing pass. A pre-click snapshot of just
`expanded`, taken at raw-event time rather than at describe time, remains
the other untried shape of a fix.

## The win32 live check, re-run: item 11's `SysListView32` stop is gone (2026-10-04)

**The Windows half of the release-gate item is closed, measured rather than
argued.** `scripts/win32-live-capture-check.py` ran end to end against a real
Windows 11 desktop (build 26200), reached -- as every run of it is -- through a
scheduled task run with `/it`, since a plain SSH shell lands in Session 0 and
cannot see, let alone drive, the interactive desktop's UI Automation tree.
`validate` was clean, the saved recording re-rendered identically, and the
replay finished the sequence:

```
validate: clean
round trip: recording.json re-rendered identically
replay: PASS -- every click, the menu action, the ListView selection, both
radio groups and the nested tree item landed
```

A pass had already been recorded on pyguitest's side (its `docs/validation.md`,
2026-09-30, after the `window_element` step cost came down); this is the
re-measurement that lets the item be closed here, where it was tracked, rather
than cited from the package it depends on.

**What changed is upstream of the replay, and the generated script shows it.**
The line that used to stop the run -- `gui.element(role=Role.TEXT,
name="Gamma").click()`, the `SysListView32` cell whose only advertised action
was the MSAA shim that declared none -- is not in this recording's script at
all. In its place the script carries the row:

```python
gui.element(role=Role.PAGE_TAB, name="List").select()
gui.element(role=Role.LIST_ITEM, name="Gamma").select()
```

That is 0.7.0's `_past_a_bare_text_leaf` doing exactly what it was written to do
(see "Closed 2026-09-27", above): the resolver names the `list item` at the
point, which has always published a real `invoke` and `select`, instead of the
nested `text` run whose action list flipped between empty and a bogus "do
default action" from run to run. Nothing fell back to a coordinate and no route
was chosen from a caught exception, because the flaky leaf is never handed to
the shim in the first place -- which is the whole point of fixing this
structurally rather than at replay.

**The run itself, for the record.** 155 raw events covering the probe window's
whole control set, resolved by `DesktopResolver`: the entry, both title-bar
buttons, all four page tabs, the combo box and one of its items, the check box,
the ListView row, the menu action, a right click, a scroll, a double click, both
radio groups and the three tree rows, with two synchronization steps inferred.
Two of the notes the recording carries are the known ones rather than new
findings: the hook sees the whole desktop, so an unrelated editor window open
beside the probe appeared in the resolved window set, and four keystrokes
arrived injected by another process rather than typed by anything in the
session. Neither changed the outcome, and the check's own docstring already says
to close what should not be recorded.

