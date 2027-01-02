# Changelog

Notable changes, newest first. Dates are when the work landed, not when it
was released.

## [0.30.0] — 2027-01-01

The pyguitest floor and `PROFILE` move to **0.41.0 / pyguitest-0.41**, which
both of the first two entries below need.

### Fixed

- **A script waits for a window under its new name.** A click that renames
  its window, or opens another, returns before the accessible name has
  changed. Where the recording left no pause there, the script looked the
  window up once and stopped with `WindowNotFound`. Every window lookup it
  writes now has a `timeout`, `default_timeout` like its other waits.

- **macOS: a password typed while recording is withheld from the script.**
  A Mac password field reached the recorder as an ordinary entry, so what was
  typed into it was written into the script in clear. The role is corrected
  in pyguitest 0.41.0. The recorder now also treats any field that shows
  masks for what it holds as a password field, whatever its role. **A script
  generated on a Mac by an earlier version may hold a password; check it.**

- **Moving the mouse between the two stop-key presses no longer cancels the
  stop.** A nudge after the first Escape restarted the count, so Escape had to
  be pressed twice more. A click or another key in between still does.

- **macOS: a capital typed quickly is recorded as a capital.** macOS answers
  what a key typed from the modifiers it has by then, not from those the key
  was pressed with, so a Shift+X whose Shift was let go at once was recorded
  as `x`. The application had been sent `X`. The text now follows the
  modifiers the event itself carries.

- **macOS: pressing both Controls, Commands, Options or Shifts at once no
  longer leaves one held.** The flag that says a modifier is down is shared by
  the left and right keys, so letting go of the first with the second still
  down read as another press of it. Every key after that was recorded as part
  of a chord, a password's characters included, and a bare stop key no longer
  matched. Each key's own flag is read now.

- **A lock key pressed as the recording starts is counted once (Wayland).**
  Num Lock pressed between the devices opening and their lights being read was
  in the light and in the queue both, so the keypad's digits were recorded as
  `KP_End`, `KP_Down` and the rest.

- **`--doctor` reports a missing pyguitest again.** It stopped with a traceback
  instead, because checking the stop key's name needs pyguitest's key tables.

- **A password typed in more than one part is replayed whole.** What a
  password field holds is never read, so each run of typing into one was
  taken to start from an empty field and written as `set_text`, which
  replaces. A PIN typed on the keypad around a press of Num Lock replayed as
  its last part alone. A later run in the same field is now typed in, after
  what the earlier one left.

- **A window that renames itself while it is being recorded stays usable in
  the script.** Everything recorded inside it carried the title it had at the
  time, and the lookup matched that one title exactly, so the first step
  after an application put the document's name in its title bar found
  nothing. The lookup now accepts the titles the window went by:
  `re.compile("^(?:Untitled|Report)$")`.

- **A chord on the Pause key replays.** It was written `^({Pause})`, which
  `send_keys` reads as its own wait and refuses, so the script stopped with a
  `ValueError` partway through. It is now `^({PAU})`, and a test runs every
  key name the recorder can write through the real `send_keys` grammar.

- **A horizontal scroll recorded on a Mac goes the way it was recorded, on
  every platform.** Quartz's horizontal delta is positive to the left, and it
  was stored as though positive meant right. pyguitest had the same inversion,
  so replaying on a Mac looked correct and replaying anywhere else went
  backwards. Both are fixed together. A session saved on a Mac by an earlier
  version is corrected when it is loaded, so `--regenerate` gives the right
  script; that is what the saved format's step to 2 marks, and an older
  recorder refuses a file written by this one. A script already generated on
  a Mac needs regenerating, or its `dx` negated, once pyguitest is upgraded.

- **Digits typed on the keypad are text on X11, so a PIN typed there is
  redacted like any other.** The X11 backend treated the whole
  miscellaneous-keys block as non-printing, which is right for Home and the
  arrows and was wrong for what the keypad types with Num Lock on: `KP_7`
  arrived with no text, was recorded as a bare key press, and only a run of
  *text* carries the sensitive flag. A PIN typed on the keypad into a
  password field was written into the script one `tap_key("KP_7")` at a
  time, where the same keys on the Wayland and macOS capture paths were a
  withheld run of text. It also replayed wrong — `KP_7` on a desktop with
  Num Lock off is Home. The keypad's digits, operators, decimal point and
  separator now carry the character they type, and a test holds that table
  equal to libxkbcommon's answer for the same keysyms, which is what the
  Wayland path records. Found in review.

- **A password field is still a password field when it cannot be used as a
  locator.** Keyboard focus is refused as a *name* for the field when
  nothing ties the focused element to a window on the recorded display — it
  publishes no process id, its process owns no window here, or its
  description could not be read. Each refusal also threw away the role that
  had already been read, so the normalizer was told nothing was known and a
  password typed there went into the script in clear. A sandboxed
  application on X11 arrives here in the ordinary way, since its
  accessibility bridge and its window are different processes. The role now
  survives the refusal: the text is withheld and the field still names
  nothing. The safe direction is the cost — a password field focused on
  another display withholds a run typed on this one. Found in review.

- **Text typed while the focused field cannot be read is withheld.** A focus
  read that failed counted as "nothing has focus", so if that field was a
  password's, the password went into the script. Measured with a password
  field reached by Tab in an application that had hung: the password was
  written as text for the field typed into before it. The text is now withheld,
  with a note saying why. A read that failed because a menu or dialog closed
  in between is made again first. A desktop that never reports focus is
  unaffected.

- **`--regenerate ""` is refused instead of starting a recording.** An empty
  path — an unset shell variable, usually — read as "no `--regenerate`", so
  a command written to re-render a file fell through to the default mode and
  began capturing the desktop. Exit 2, with nothing recorded. Found in review.

- **A window title can no longer make the generated script a SyntaxError.**
  The variable a window is bound to is made from its title, and the
  character test was `str.isalnum`, which is true for superscripts,
  subscripts, vulgar fractions and circled digits — none of which Python
  allows in a name. A window titled `x² calc` produced `x²_calc = ...` and a
  script that could not run. Titles are now NFKC-normalized, as Python
  normalizes an identifier, and kept character by character only where the
  language accepts them. The same normalization closes a quieter one: a
  fullwidth `ｇｕｉ` is the identifier `gui` to the parser, so it passed the
  reserved-name check as written and rebound the session the rest of the
  script calls. Found in review.

- **`exclude_windows` written as a string is refused.** `exclude_windows =
  "*Bitwarden*"`, where an array was meant, was walked one character at a
  time — and the first character is `*`, which matches every window. The
  whole recording was discarded under a clean exit. Anything but a list is
  now a configuration error naming the array spelling. Found in review.

- **A modifier is no longer left held for the rest of the recording.** Press
  Shift, then Alt, and let Shift go first: X11 and Wayland name the press
  `Meta_L` and the release `Alt_L`, the two never matched, and every key after
  that was recorded as a shortcut with the Windows key held. Modifiers are now
  followed by physical key. The same change records Alt pressed under Shift as
  Alt, and keeps Ctrl held when only one of two Ctrl keys is let go.

- **On Wayland, Num Lock and Caps Lock are read as they were when the recording
  started.** Both were assumed off, so a PIN typed on the keypad came out as
  cursor keys, written into the script by name instead of being withheld, and
  text typed under Caps Lock had the wrong case.

- **A finished recording survives a closed terminal, a second Ctrl-C, or a bug
  in the generator.** The session file was written last, after the script had
  been generated and after several messages, and any of those failing lost the
  recording. It is now written first. A message nobody can read is skipped, and
  one more interrupt while the files are being written is answered with a line
  instead of ending the program.

- **A click in a window that has renamed itself is still named on Wayland.**
  Clicks there are named from what the application reports afterward, matched
  by window title, and the title compared was the first one the window had. Once
  an editor marked its document modified, every later click became a
  coordinate. A control's role is now also spelled the same as everywhere else
  in a recording, and the recorder's own terminal can no longer name a click.

- **One unreadable event no longer ends a macOS recording.** On Windows such an
  event was dropped without a word. Both are now counted, and the script says
  how many are missing and why.

- **A click near the edge of the focused window belongs to the window that was
  clicked.** A point within 40 pixels of the focused window was taken for its
  title bar. Side by side, that gave one window's clicks to its neighbor; the
  two now have to overlap.

- **A pause spent hovering is waited once.** The same seconds were recorded as
  an idle gap and as the hover, and a script waited through both.

- **A window titled like another one's coordinate no longer breaks the script.**
  Beside a window bound to `report`, one titled "Report X" was bound to
  `report_x`, which the script also uses for the first window's position.

- **Both capture paths on Linux give a key one name.** X11 recorded Page Up as
  `Page_Up` and AltGr on some layouts as `Arabic_switch`, where Wayland recorded
  `Prior` and `Mode_switch`. Media keys are recorded by the name X11 gives them,
  `XF86AudioMute`, on X11, Wayland and Windows, and pyguitest 0.41.0 can press
  them. A key with no name at all is left out with a comment rather than
  written as a number that no replay accepts.

- **`debug = true` in the configuration file works**, and `record_raw = true`
  there no longer stops `--regenerate` from trimming.

- **A drag on a second X screen says which screen**, and a hand-edited session
  with a key event that names no key, or a comment holding a character Python
  cannot read, no longer produces a script that cannot run.

- **The helper that reads the cursor position on Wayland exits with the
  recorder.** If the recorder was killed, it kept the screen cast open.

### Changed

- **A setting of the wrong kind is refused when the recorder starts.**
  `comments = "false"` meant true, and `locators = "elements"` was quietly
  treated as another value. `stop_key` and `check_key` are checked too: `Esc`
  was accepted and then never matched, leaving a recording that could not be
  stopped by key. The message suggests the right name.

- **A recording on a machine with a touchpad says that its taps and two-finger
  scrolling are not recorded.** They are gestures the desktop makes after the
  recorder has read the device. `--doctor` also says when the installed
  pyguitest is older than generated scripts need.

- **`--exclude-window` adds to the config file's `exclude_windows` rather
  than replacing it.** Every other flag replaces its setting, and this one
  did too, so a config that keeps a password manager out of every recording
  stopped doing so the moment one run named a second window — silently, and
  in the direction that records more than was asked for. The two lists are
  now combined.

## [0.29.0] — 2026-12-31

The pyguitest floor and `PROFILE` move to **0.40.0 / pyguitest-0.40**, and
this step is a requirement rather than a pairing one: a recorded AltGr chord
is rendered as `&(...)`, and below 0.40.0 Windows pressed the right Alt alone
for it. On a layout without a third level that key is plain Alt, so the replay
opened a menu accelerator instead of sending the chord, and `validate()` could
not see it. 0.40.0 presses Ctrl with it. The same release answers
`expect_window` with the focused window when several share a title, on Sway,
Hyprland, KDE and GNOME as it already did elsewhere.

### Fixed

- **Focus in one of two same-captioned windows of one Flatpak application
  names the right window, or neither.** The two-applications refusal
  compared processes, and two windows of *one* sandbox share theirs, so
  the first title match was taken — focus in the second window reported at
  the first one's position. The active window now splits them (whatever
  holds the keyboard is in front), and where it names neither, neither is
  taken — the same rule, enforced per window rather than per pid.

- **A proxy pairing is never learned while the window list is unreadable.**
  The caption-ambiguity check fails open for *naming*, but the pairing it
  gates is cached for the session: one concluded during a transient
  `windows()` failure was kept after the recovered list rejected it, and
  later clicks and effects were attributed through it. An unreadable list
  now reads as the same retryable hold-off as an unreadable tree — at the
  caption-to-process sweep too, whose conclusion is cached under the
  window's handle and would outlive the outage the same way.

- **A Wayland recording lands its clicks correctly on a desktop that is not at
  the monitor's preferred resolution.** The evdev backend took the first line
  of the DRM connector's `modes` for the current mode; it is the preferred
  one. On Hyprland at 1920x1080 over a connector preferring 1024x768, a click
  at (960, 132) was recorded at (512, 94) and named the control above the one
  clicked. The size now comes from the desktop session, which knows it, and
  the connector is asked only when no session can say, or when there are
  several monitors -- which the recording's notes then mention, as they now
  also do for a session that answers an *empty* screen list, where the
  preferred mode is assumed and used to be assumed silently.
- **A menu opened with the mouse and then worked with the arrow keys replays
  the item that was chosen, on GTK3.** The opener was replayed through its
  accessible action, which opens a GTK3 menu with the first item already
  selected where a mouse click selects nothing. So the recorded Down, Enter
  chose the item below, and nothing failed. Such a click is now
  written `click(via="pointer")`, with a comment saying why. An explicit
  `--click-via` is still followed. niri reports no position to click at, so
  there the action stays and the comment says to check the item. A check
  chord or a key the recording could not name, pressed in between, ends the
  opener's window exactly as a named key does. A `GtkMenuButton` publishes
  the same `toggle button` role as every ordinary toggle, so a toggle that
  opens no menu takes the pointer route too -- the slower correct route
  there, where the action route on a real menu chose the wrong item.
- **A Qt button that opens a menu is written as `gui.button(...)`.** The Qt
  that Fedora and FreeBSD package gives it a role of its own, `push button
  menu`, which came out as the longhand `element()` call and did not match
  the same button where Qt calls it a push button.
- **Clicks on KDE are identified without a pause of seconds.** pyguitest
  reported no process id for a KDE window, so the first click in each one
  searched every application on the desktop for it, and the recorder fell
  about five seconds behind: it could withhold typed text, and look for an
  open menu after it had closed. pyguitest 0.40.0 reports the process id.
- **Opening a combo box in a Qt or WPF application on Windows records the combo
  box.** The list opens over the box, so by the time the click was looked up
  the answer was an item of the list, and the script chose an item nobody had
  chosen from a list it had not opened. The replay stopped there. The click
  that opens the list now names the box, and the next one the item. An item
  picked from a list that F4 or Alt+Down opened, or from one that is always
  showing, is still recorded as the item. A key-opened list is remembered as
  the *box the focus named* wherever focus can be read -- `focused()`
  answering nothing no longer arms the state, and the match-anything memory
  is kept only for a focus read that failed outright, so a list opened by
  key on one box cannot turn the next press on a different box into a choice
  nobody made. The box is recognized again by its process and an
  *overlapping* rectangle rather than an identical one, since extents re-read
  across a relayout or WPF's slide animation shift by pixels, and exact
  equality renamed the user's choice to a second click on the box. And the
  focus read behind all of this runs only where something consumes it: on
  Linux every F4 or Alt+arrow paid an accessibility round trip -- the
  per-key cost measured at ~1.2 s on KWin -- to arm state only Windows reads.
- **A click on a check box, radio button, tab, tree item or menu entry in a WPF
  or modern WinForms application records the control.** Windows answers such a
  click with the caption drawn inside the control, a label that cannot be
  clicked on replay.
- **A Flatpak application is recorded by its widgets on GNOME, KDE and Hyprland.**
  Its elements carry the process id of the sandbox's bus proxy, not of the
  application whose window it is. The two were compared, so every click in it
  was recorded as a bare position and its typed text was tied to no field. The
  proxy is now matched to the window by its title. Where two applications
  share that title, the click stays a position, and a pairing that cannot
  settle is re-asked only after a short hold-off rather than on every press
  and hover -- the lookup walks the live application list under the same
  lock the event pump needs, and repeating it per event is the per-event
  accessibility cost this recorder has been burned by before. On X11 nothing
  has changed.
- **`--save-session` is honored under `--regenerate`, which is what makes a
  trim persistable at all.** `_regenerate` hardcoded `save_session=False`
  into `_emit`, so the flag was silently ignored and a
  `--from`/`--to`/`--drop` could not be written anywhere: the
  privacy-relevant tail stayed in the only session file forever, while the
  tool's own long-recording reminder was advertising `--regenerate --to` as
  the remedy and `_emit`'s rationale said trimming exists so a recording is
  fixed once rather than re-trimmed on every future regenerate. The
  regenerated recording -- the same trimmed events and environment the
  script was produced from, raw kept only under the conditions the record
  path already uses -- is now written to the `--save-session` destination
  through `Recording.save`'s owner-only tempfile-and-rename path. The one
  destination that stays refused, compared as a file so that a relative
  spelling, a symlink or a different case on a case-insensitive volume cannot
  dodge it, is the input itself: a recording is never scrubbed in place, so
  the trimmed copy lands beside the original, never over it. Only the
  command-line flag opts a regenerate in -- a config file's `session_file`
  means "save every recording I make" on the capture path, and honoring it
  here would have every regenerate silently rewrite whatever file it names.
- **A script can no longer be written over the recording it comes from.**
  `--regenerate session.json -o session.json` replaced the recording with the
  generated Python and exited 0, and so did giving `-o` and `--save-session`
  one path, on a recording as much as a regenerate: the session is written
  first and the script second. Both are refused before anything runs. So is
  `--save-session` with an *empty* path -- an unset shell variable -- which
  used to pass every check and exit 0 having silently written no session
  file at all. And on macOS, whose default file system is case-insensitive,
  two case-variant spellings of one path are refused as the same file even
  when neither exists yet, where `samefile` cannot yet be asked -- a first
  run writing `Run.py` and `RUN.PY` destroyed the just-captured session
  under the script.
- **The xrecord availability probe asks about the display the recording
  would use, and the refusal names it.** `unavailable_reason()` opened the
  ambient `$DISPLAY` unconditionally while the backend below was then built
  with `settings.display` -- so `--display :1` was refused because `:0`
  would not open, and accepted because `:0` was healthy, either way a
  verdict about the wrong server, with the real answer only arriving once
  capture started. The probe now takes the configured display, and the
  cannot-open message names what it actually tried: the explicit name, the
  `$DISPLAY` value, or the fact that neither exists. `--doctor`'s
  `display:` row had the same blind spot -- it described the ambient
  environment even when `--display` was given, contradicting the flag it
  was invoked with -- and now reports through the same `scoped_environment`
  translation the record path applies, gated the way the record path gates
  it: only for an X-reading backend. Scoping a *wayland* backend's doctor
  run stripped WAYLAND_DISPLAY and printed a session row every actual
  recording's header contradicted.
- **Settings refuses a stop-key cadence that can never stop, and analyzer
  thresholds no comparison can act on.** `stop_key_interval = 0` in a
  config file made the stop key permanently unable to stop,
  proven by executing it: the gap between two taps is always greater than
  zero, so every second press read as "too slow to be one run" and the
  recorder logged the first press of two forever -- terminal-only escape
  from the exact situation the stop key exists for -- while `nan` was
  accepted and silently disarmed the cadence check instead.
  `stop_key_presses = 0` was clamped to one by the recognizer, but the
  announcement built from the setting still said to press the key zero
  times. Both are now refused by name at construction, the same
  before-anything-runs `ConfigError` the timeout numbers get, and the six
  analyzer thresholds are held to the same rule: `motion_threshold`,
  `click_interval`, `double_click_interval`, `text_idle` and
  `pause_threshold` must be finite and positive -- at zero each grouping
  rule degenerates rather than switching off -- while `hover_threshold`
  keeps its documented zero as the one deliberate off switch and refuses
  only a negative or non-finite value. Every number setting also refuses a
  quoted value and an integer too large for a float, which ended in a
  `TypeError` or `OverflowError` traceback.
- **The unknown-backend refusal names the valid spellings.** `backend =
  "x11"` is the likeliest wrong guess -- the install extra is named `x11`
  while the backend it enables is named `xrecord` -- and the old message
  only echoed the guess back. It now lists the five backend names, the way
  `load_settings` lists the known settings beside an unknown key, and says
  which name belongs to the extra and which to the backend.
- **`--debug` says what it does in `--help`.** It was the only flag with no
  help string at all, indistinguishable in the listing from a flag that
  does nothing; it now says it prints which configuration file won and
  every setting actually in force, before anything runs -- and a test holds
  every flag to carrying a help line.

- **`scripts/live-capture-check.py --display :0` checks the desktop of a test
  machine, with no Xvfb.** It could not find its window where a window manager
  had put a frame around it. It also started an accessibility bus of its own
  there, which removed the address the desktop publishes for its own.

### Changed

- **The pages that still described the pre-0.27.0 `auto` rule describe the
  real one.** 0.27.0 made `auto` decline xrecord on any Wayland session
  running XWayland -- recording the X clients alone is a phantom of such a
  desktop -- and divert to the evdev backend, but only the README and
  getting-started guide were corrected then. `config.example.toml`'s
  `backend` comment, two sections of `docs/troubleshooting.md` ("Nothing was
  captured at all" and the stop-key blind spot, which now also appears in
  that page's own contents list) and three passages of
  `docs/developers/architecture.md` -- the page the others cite as the
  authority on Wayland capture -- all still said the fallback happened only
  with no reachable X server, so a reader diagnosing an empty capture was
  pointed at a blind spot that no longer applies under `auto` and not told
  their default had widened to a machine-wide reader. All three now state
  the real rule, including the conditions that keep an XWayland session on
  xrecord -- input devices that cannot be read, or no absolute pointer among
  them -- the real X server that stays on xrecord inside a Wayland session,
  the `display` setting disabling the diversion, and `--backend xrecord` as
  the way to record just the XWayland clients on purpose.

## [0.28.0] — 2026-12-22

The pyguitest floor and `PROFILE` move to **0.39.0 / pyguitest-0.39**, and
this step is a requirement rather than a pairing one: the `#` sigil this
generator renders a recorded Super/Windows chord into resolved to `Meta_L`
below 0.39.0 on the x11, eiinput and xdotool transports -- the Alt key on a
default XKB keymap -- so a recorded Super+E replayed as Alt+E there and as
the real Super key on every other backend. One generated line, two
different chords, invisible to `validate()`; 0.39.0 makes `#` the Super key
everywhere (confirmed on the wire on live X11 and BSD sessions).

### Added

- **The run summary reports locator quality and whether any checks were
  recorded.** The summary said how many events a recording held and never
  how well they resolved, so the one fact that decides whether a recording
  is worth keeping -- how many actions degraded to a coordinate -- was only
  discoverable by reading the generated script. It now counts the pointer
  actions as named, window-relative or absolute, names each degraded one
  with its why (the resolver's own recorded reason where no element could
  be named), and states how many checks were recorded -- or says plainly
  that none were, since a recording without one replays the workflow
  without verifying its outcome, and points at `--check-key`; a
  shortcut-only recording gets the notice too, a `HotKey` being as much a
  replay as a click. The counts are the generator's own rendering
  decisions, surfaced from the same tally the script's targeting footer
  prints (CodeRabbit caught the first version re-deriving them from the
  recording's target fields, which called an element-bearing drag, scroll
  or `--absolute-coordinates` click "named" while the file aimed it
  through the pointer). Counts, not a portability claim: a named locator
  can still be duplicated, localized or absent on another machine.
- **`scripts/wayland-live-capture-check.py`: the Wayland counterpart of
  the X11, win32 and macOS live checks**, and the last platform to get
  one. The whole pipeline -- capture below the compositor, normalize,
  generate, validate, replay -- runs against a real GTK3 probe
  (`scripts/gtk3_wayland_probe.py`), and the replay is held to
  consequences (the menu action retitles the probe, the button flips a
  label), not to whether it raised. Every pointer action that kept a
  coordinate is printed with the recorder's own reason. It drives the
  probe with its own uinput device (on a wtype-ranked session,
  `gui.type_text` injects through the virtual-keyboard protocol, which
  evdev capture cannot see) and chooses the menu item with Down+Enter (a
  popup's geometry is unknowable from outside -- COSMIC refuses its
  extents typed, and pyguitest 0.39.0 refuses GTK's overlay-space answer
  the same way). Validated green on GNOME, KDE and COSMIC.

### Fixed

- **An absolute device with a flat axis no longer takes `start()` down with
  a `ZeroDivisionError`.** `_learn_abs_range` checked that ABS_X spanned
  something and not that ABS_Y did, then seeded the pointer by scaling both
  -- and a range is a divisor, so an axis whose `max` equals its `min` is a
  division by zero rather than a narrow range. A device reporting a real X
  range and a degenerate Y therefore crashed the evdev backend's startup
  before a single device had been read, with a bare arithmetic error in
  place of a typed `CaptureUnavailable`; one arriving on a mid-recording
  rescan ended the capture early through the reader thread's own
  `except` instead. Both axes are now required to span something, and a
  device that fails the check keeps raw device units rather than being
  scaled -- the same answer an unknown screen size already gets. The
  absolute-pointer predicate `choose_backend` consults carried the same
  one-axis asymmetry and now matches.
- **A click inside a popup names its element from the effect log by pid.**
  The effect pass tied effects to clicks by window title alone, which two
  live-measured shapes on Wayland GNOME can never satisfy: a Qt menu
  hit-tests to a popup surface (a WindowRef with no title and no geometry),
  and a menu action that retitles its own window (a Save clearing the dirty
  marker is the everyday case) makes the recorded title match no effect's
  live ancestry ever again -- in both, the clicked menu item sat in the
  log, correctly named 8ms after the press, and was dropped, so the click
  rendered as a window-relative coordinate. A titleless window now matches
  effects by the window's pid (never crossing applications, no ancestry
  walk), and a title that matches nothing falls back to pid for MENU-role
  effects only -- the narrowing that keeps the same application's second
  window from lending an unrelated focus or selection to this click. The
  rescue is strictly pid-verified (a lagging pump stamps effects at
  delivery, so another application's backlog can land inside this press's
  window, and only the pid tells the two apart): where the window backend
  publishes no pid (KWin, COSMIC), the resolver recovers one from the
  accessible tree -- the same unique-caption lookup that already scopes
  coordinate searches there -- and writes it onto the recorded WindowRef,
  which is also what lets such a click defer to the next-press boundary
  check at all. No pid means no rescue, and the click keeps its coordinate.
- **A gained menu effect outranks a geometry name.** An open menu overlays
  whatever the scoped hit-test found beneath it, and the accessible tree
  carries no stacking to say so: measured on KDE, a pid-scoped lookup
  confidently named the label UNDER the open menu, and the replayed script
  clicked that label -- no menu, no action. The post-capture pass now sees
  every click (a live-settled selection stays untouchable inside it), and
  a menu-role effect that fired for the press replaces a non-menu geometry
  name. Three names are never overridden: a menu-role element, a combo box
  (the opener is attributed deliberately -- the opening press chose
  nothing), and a selectable element -- a right-click on an ALREADY
  selected row changes no state and fires no row effect, so the context
  menu's own gained effect would otherwise be the earliest in the span and
  steal the row's name; `nearest`'s earliest-effect rule covers the
  not-yet-selected row, whose own effect precedes its context menu's. And
  the override demands proof the menu PREDATES the press (the pid's most
  recent effect before it is a menu's -- an open menu grabs its
  application's input, so nothing else of its fires meanwhile): a press
  whose menu effects only begin after it is that menu's OPENER -- a menu
  button, or the right click that put up a context menu -- and the menu
  gaining inside its span is the menu opening, not the press choosing from
  it (CodeRabbit caught it). Renaming the opener serialized the menu item
  in the button's place, and the generator then waited on an item that
  only exists after the click it was emitted ahead of. The predates-the-
  press evidence survives the effect ring's eviction too (CodeRabbit,
  round two): the ring is a memory bound, and a menu left open while
  other applications logged 256 effects lost its opening effect to it --
  so every identified effect also lands in a per-pid, stamp-ordered trail
  (`_menu_seen`) the gate falls back on when the ring scan comes up
  empty, kept as a trail rather than a newest-wins cell because `nearest`
  identifies a press's own post-press reactions before the gate asks
  about the moment before it.
- **A state LOST is no longer logged as an effect.** The effect listener
  checked `detail1` for `state-changed:selected` but not for `focused` or
  `pressed`, so a widget LOSING a state was recorded as if it had reacted
  to the press -- and choosing from a menu defocuses the menu's opener in
  the press's own instant, so that defocus outran the chosen item's own
  focus in the earliest-effect pick: measured live on GNOME/Qt, the click
  was named as its own menu's OPENER ('Actions', not 'Do Thing') and the
  replayed script re-opened the menu instead of choosing from it. Every
  state change now counts only when gained; bare `focus:` is gain-only by
  definition and unchanged.
- **A recorded menu click replays through the waiting locator.** UIA only
  has a popup's content while the popup is open, and a Win32 menu animates
  open after the click on its opener returns -- so the generated script's
  read-once `gui.menu_item(...)` raced it: two identical replays of one
  recording on Windows 10, one clicked 'Do Thing', the other raised
  ElementNotFound on the same line. Menu-role locators (menu, menu item,
  check/radio menu item) now render as
  `gui.expect_element(..., timeout=10)` -- bounded, so a menu that never
  opens fails in seconds rather than hanging -- and AT-SPI sessions, which
  publish menu content statically, resolve it immediately as before.
- **A device that vanishes mid-hold no longer leaves its keys pressed in
  the recording.** The kernel's input core never delivers removal releases
  to an evdev reader -- the fd just answers ENODEV (measured live on
  Ubuntu 26.10) -- while the compositor's libinput synthesizes them, so a
  modifier pressed on a device whose creator then exited stayed down for
  the recording's whole remaining length: the desktop typed a plain x
  where the recording claimed ctrl+x, chording every later keystroke from
  every other device. The wayland backend now synthesizes the same
  releases libinput does when it drops a departed device -- keys and held
  pointer buttons both, through the same path the SYN_DROPPED resync uses
  -- and the recording carries a note saying so. Only for codes no OTHER
  device still holds (CodeRabbit caught it): a seat's logical state is the
  union over its devices, and with two keyboards holding Ctrl the release
  emitted anyway dropped Ctrl from the normalizer's shared modifier set
  while the surviving keyboard still held it -- the very next Ctrl+X
  recorded as a plain x. The synthesized stamps are `time.monotonic()`
  unconditionally, too: they are made locally at that moment and go
  through `_decode_key` directly, past the realtime rebase in `_decode`,
  so picking `time.time()` for a device whose EVIOCSCLOCKID was refused
  put an epoch stamp into a monotonic stream and the decades between the
  clocks rendered as one long `gui.wait(...)`. The removal path also
  drains the surviving devices' kernel buffers BEFORE synthesizing
  (CodeRabbit, round two): the consumer takes the queue in arrival order,
  so a release queued first outran an older keystroke still buffered on
  another keyboard -- an X typed under the departed Ctrl decoded after
  Ctrl's release, the chord recorded as the plain x the desktop never
  saw. And the note's count is taken before the release loop drains the
  held set it reports on, which had it saying "still held 0". The drain
  order's own residual is admitted rather than repaired (round three): a
  keystroke typed after the desktop had already dropped the departed
  keys but before the reader's next pass noticed the removal drains
  ahead of the synthesized releases too, and the fds carry no removal
  time to split the two cases -- so when the drain read anything while
  the departed device still held keys the seat lost, the note says those
  events may be recorded under a hold the desktop no longer had.
- **`--exclude-window` keeps a drag's whole path out of the recording, not just
  its endpoints.** With `record_motion` on, a drag between two public
  windows whose route crossed an excluded one passed the check on its
  endpoints alone -- the route's own waypoints carry window attributions,
  so the private window's title landed in `session.json` and its points
  rendered as `via=[...]` in the generated script: the exact window the
  user asked to keep out. `windows_of` now reads the route too, so any
  window a gesture touched excludes it.
- **A restarted `Recorder` can be stopped again.** `stop()` latches itself
  so a second stop is a no-op, but `start()` never reset the latch -- and
  `start()`'s own failure path calls `stop()` -- so a reused Recorder
  (public API) whose second recording ran could never be stopped: `run()`
  read the stale flag, never claimed the context, and every later
  `stop()`/`__exit__` returned at the guard with the capture backend still
  recording input and the session and effect log never closed. A fresh
  `start()` now begins a fresh lifecycle -- and that includes the
  `abandon_tail()` latch, the same shape of flag: set by a second interrupt
  and never cleared, it broke a reused Recorder's next recording off after
  its first absorbed event, with a false "interrupted a second time" note
  about a recording nobody interrupted. The recording itself is lifecycle
  state too: its environment was already rebuilt per start, but the event
  list rode along, so the second recording opened with the first one's
  events in it -- and so are the per-run tallies the end-of-run notes
  read (worst lag, injected keys, excluded events), which otherwise wrote
  recording A's notes into recording B.
- **Restarting the AT-SPI effect log cannot resurrect a superseded
  worker.** A worker parked on the dispatch lock behind a long resolve
  could outlive `stop()`'s bounded waits; `start()` then cleared the stop
  flag before the worker ever observed it, so it woke under the new
  generation, pumped forever, never ran the listener cleanup `stop()` had
  deferred to it -- six listeners registered for the life of the process,
  every effect appended twice. The pump is now generation-aware (a
  superseded worker exits whatever the flag says, as its cleanup path
  already did) and `start()` refuses over a still-live predecessor, the
  same guard the capture backends keep.
- **The effect log reads a widget's identity only for the effects a click
  actually consults.** The listener paid three synchronous AT-SPI round
  trips (name, role, pid) per delivered focus/selection event from every
  application on the desktop, under the dispatch lock the consuming thread
  needs -- the bulk of what remained after the ancestry walk moved out
  (measured: the log still doubled a concurrent desktop-wide query, 2.4s
  against 1.2s). Identity now defers into `nearest` with the same
  memoisation the window walk uses, so the per-event cost is a timestamp
  and an append.
- **A key neither capture table can name portably degrades to the
  explanatory comment instead of an unreplayable call.** The win32 backend
  fell back to a hex spelling (`0xc` for keypad-5 with Num Lock off) and
  the evdev table to the raw kernel name (`MUTE`, `code_248`); both are
  non-empty, so they slipped past the normalizer's unnamed-key guard and
  the generated `tap_key('MUTE')` raised `unknown key name` at replay on
  every backend but the recording's own -- eiinput, the transport the
  generated Wayland header recommends, included. Both now answer the empty
  spelling the guard exists for; a key worth replaying earns a table entry
  by passing `test_keysyms.py`'s every-resolver check.
- **A lone Super/Windows-key tap is recorded as the keystroke it is.**
  Tapping Super opens Start or the Activities overview and the capture
  backends record the pair faithfully, but the normalizer consumed it as
  pure modifier state -- no event, no comment -- so the click that followed
  replayed against a desktop whose menu never opened. A press-and-release
  with nothing consuming the modifier in between now emits the tap; a
  chord, a click or a second modifier still consumes it -- and so does the
  check chord, whose own modifier press seeds the same candidate: left
  standing (CodeRabbit caught it), every swallowed check would have
  replayed an extra bare Ctrl -- or, under `check_key="alt+1"`, an Alt tap
  that opens the application's menu bar. The completed tap also bounds
  earlier clicks' effect spans at its press, exactly as a real keypress
  does, held buttons included (CodeRabbit again): left open, the menu an
  Alt tap opens fired its effects into the preceding click's span, and
  final attribution renamed that click to the menu -- emitted into the
  script before the tap that opens it.
- **A relaunched application no longer inherits the closed window's
  identity.** The resolver pins a window's first title keyed on the live
  window, which hashes by backend handle -- and pyguitest's own `Window`
  contract says a handle names one window only for its lifetime: X resource
  ids and Hyprland's heap addresses genuinely come back. Served as a cache
  hit, the new window got the dead one's pinned title, a bogus "renamed
  itself" warning, and every click recorded under a title it never had, so
  the generated `wait_for_window` matched nothing at replay. A changed pid
  now starts the identity over (where the backend publishes none, the old
  behaviour stands -- there is no evidence to act on).
- **Recording motion on KDE no longer falls minutes behind the hand making
  it.** Even on a motion-cache hit, every pointer event re-described its
  window with a live `geometry()` call -- on KDE a `kdotool` subprocess
  (~50-200ms), so 125Hz motion generated roughly ten times real-time work:
  the very fell-N-seconds-behind failure the cache was added for. The
  snapshot now rides the cache for the same quarter-second trust bound
  stacking already accepts. The evdev backend's 2-second device rescan
  likewise stops re-probing every `/dev/input` node (a cheap glob finds the
  new ones, and a genuinely new device is opened once, not twice), and the
  trustworthy-pointer gate sweeps the nodes once, stopping at the first
  absolute device.
- **`auto` on XWayland explains itself when the evdev backend fails
  late.** The diversion away from xrecord could raise the evdev failure
  bare -- correct (falling back to xrecord would reproduce the measured
  0-events phantom recording), but silent about why the working X server
  was not used. The refusal now says the session runs XWayland, what
  xrecord would and would not capture there, and that `--backend xrecord`
  asks for it outright.

### Documentation

- **The Wayland live check is described beside its three siblings.** The
  README's Status section carried a paragraph for each of the X11, win32 and
  macOS checks and none for the new one, and `docs/developers/status.md` --
  the page the other paragraphs send a reader to -- documented only the
  Xvfb-backed X11 check. Both now name it, along with the three pieces of
  measured Wayland physics that shape how anything must drive that backend:
  injection through an explicit `UinputBackend` rather than `gui.type_text`,
  keyboard rather than coordinates for a popup item, and settling before
  recording because an a11y bridge attaches well after its window maps.

## [0.27.0] — 2026-12-19

A minor rather than a patch for one reason: `auto` selects a different
capture backend than it did on a Wayland session running XWayland. The
pyguitest floor and `PROFILE` do not move -- nothing here emits new
pyguitest surface or needs a newer one.

### Changed

- **The README and getting-started guide describe the new `auto` rule.** Both
  still said `auto` "uses it only where no X server is reachable", which this
  release makes false -- an operator following that text would not know their
  default had widened to a machine-wide reader, nor that `--backend xrecord`
  is how to keep X-only capture. Raised as an architecture finding on PR #84.


- **`auto` no longer records XWayland on a session that says Wayland.**
  `choose_backend`'s docstring has always named this trap -- it is why `auto`
  picks `win32` on a Windows box running an X server -- but the guard only
  ever covered the case where xrecord *fails*. Where the session runs
  XWayland, xrecord succeeds and records only the input delivered to X
  clients, which on GNOME, KDE, COSMIC or Hyprland is usually nothing:
  measured 2026-12-19, two clicks on a native-Wayland GTK window gave **0
  events** under `auto` on GNOME, Hyprland and COSMIC, and all three now give
  both clicks through the evdev backend.

  Narrow on purpose, because the substitute reads machine-wide input devices.
  `_xrecord_would_be_a_phantom` requires `auto`, no explicit `display`, a
  session that says Wayland, **and the X server actually being XWayland** --
  so a real X server reached from a Wayland desktop (a nested Xephyr holding
  the application under test) still gets xrecord, and `--backend xrecord` is
  how a Wayland session records its XWayland clients on purpose. The
  `display` gate is load-bearing beyond configuration fidelity: it is what
  keeps `live-capture-check.py`, which pins `display=":99"`, recording its
  private throwaway server instead of the developer's own desktop. Verified
  live -- that check still reports `Capture: xrecord` on `:99` when run from
  a GNOME Wayland session.

- **`live-capture-check.py` exercises element naming instead of measuring
  zero.** The check whose whole subject is "a click becomes
  `gui.button('Save')`" reported `0 (0%) named an element` on all four Xvfb
  boxes, while replaying and validating clean. Three independent causes, each
  of which alone was enough:

  - it preferred `zenity`, whose entry dialog is mostly not controls, over
    this repository's own `gtk_probe_window.py`, where every widget carries
    an explicit accessible name;
  - it clicked the window's geometric centre, which on that fixture lands in
    an 8-pixel **gap between** two stacked controls -- the resolver was
    right every time, the pointer was simply never over a control;
  - the pid it scoped the lookup by came from `find_window(APP_TITLE)`, and
    `APP_TITLE` ("Recorder Check") is a **prefix of** `SECOND_TITLE`
    ("Recorder Check Two"), so the window list answered with the *other*
    window's process and every scoped lookup found nothing.

  The fixture is now the probe window, the two plain clicks are aimed at
  `Save` and `Enabled` through `control_points`, and the process is read from
  the accessible frame whose name matches exactly -- one source of truth for
  both the pid and the controls, and a uniqueness requirement for the reason
  `DesktopResolver._pid_from_tree` has one. `Confirm` is deliberately not a
  target: it raises a modal and would invalidate every coordinate after it.
  Live on Debian, GhostBSD, KaOS and Mint the check now reports **3 of 7
  pointer actions (43%) named an element** and generates
  `gui.button('Save', within=...).click()` and
  `gui.checkbox('Enabled', within=...).click()`, with replay still passing
  and the round trip still identical. Where the tree cannot be read it says
  so and falls back to the geometric points, so a box with no accessibility
  bus still runs the rest of the check.

### Fixed

- **`auto` keeps xrecord where the evdev backend could only guess the pointer
  position.** The substitution above traded an empty recording for a
  confidently misplaced one on any desktop whose only pointer is relative: the
  evdev backend tracks such a pointer from a seeded position that never
  self-corrects -- its own note says a click "can be attributed to the wrong
  window" -- while xrecord reports the X server's actual coordinate for an
  XWayland client. So the gate now also requires an absolute pointer device or
  a `screencast_cursor` stream (`pointer_position_is_trustworthy`, which
  disqualifies a touchpad exactly as `_learn_abs_range` does, that being the
  device most likely to have the defect). A pure-Wayland session with no X
  server is unaffected: it reaches the backend by the other road, where a
  tracked position beats no recording. Found by CodeRabbit on PR #84 and
  **not reachable from the test fleet**, every VM of which presents an absolute
  tablet beside its relative mouse -- so the device sets are faked in
  `tests/test_wayland.py` instead.

- **Ctrl-C while the effect wait restores the dispatch lock no longer eats the
  recording.** `_dispatch_released` put every hold back and then set the depth
  in one assignment, so an interrupt landing between two acquisitions left the
  depth at zero with holds already retaken; the enclosing `_dispatching()`
  then released a lock it did not own and the resulting `RuntimeError: cannot
  release un-acquired lock` *replaced* the `KeyboardInterrupt` the command
  line catches. Each acquisition is now counted as it happens and the original
  interrupt is re-raised only once every hold is back.

- **`--doctor` describes the configuration a recording would actually use.**
  `probe_context` asked `selected_backend_name`, which cannot tell XWayland
  from a real X server without probing, got `"xrecord"`, and so reported on
  `x11 + atspi` while a recording on the same session would use the
  compositor's window tier plus `atspi` -- breaking that function's own
  promise to take "the same code path `start()` takes rather than a lighter
  imitation of it". It now resolves the backend once, up front.

- **`screencast_cursor` no longer admits evdev over a working XRecord.** It
  is a request, not a position: the portal helper spawns with the backend
  rather than at selection, consent can be declined, and the stream can
  deliver nothing -- all of which the backend carries notes for, and none of
  which is knowable while the choice is being made. Probing it is not the
  alternative either, since construction is kept inert so that no consent
  dialog is raised from selection or `--doctor`. On a session that still has
  XWayland, `--backend wayland` asks for the substitution outright; on a pure
  Wayland session the setting is untouched and still supplies the position.

- **A keyboard-only device set is no longer treated as a trustworthy
  position.** The first gate exempted it -- "no pointer, so no click for a
  seeded position to mis-stamp" -- and this backend digs the hole in that
  itself: it rescans `/dev/input` mid-recording so a mouse plugged in during a
  session is captured, after which the seeded position applies to real clicks,
  and the warning that would say so is evaluated once at `start`. The cost is
  named rather than hidden: a machine with no pointing device keeps XRecord on
  an XWayland session.

- **An interrupt during the dispatch lock's *release* phase is restored too.**
  The previous fix guarded the reacquisition loop and left the releases
  outside it, so a signal landing after the last release still left the depth
  at zero with the holds gone -- the same `RuntimeError`-for-`KeyboardInterrupt`
  substitution, one statement earlier. Both phases are now inside the guard and
  count holds as they move, and `_dispatching` releases under
  `suppress(RuntimeError)` so no residue of this class can ever replace a live
  exception again: a leaked hold costs the pump its next slices, a replaced
  exception costs the whole recording.

- **`--doctor` plans both roads to the evdev backend.** It planned the XWayland
  preference and not xrecord's own refusal, so on a pure Wayland session with
  no X server it still reported on `x11 + atspi`. It now asks `choose_backend`
  itself -- safe, because both capture backends are inert until `start()` --
  which is the only way the probe cannot drift from the selection it describes.

- **A stop after the failure-limit exit finds an owner.** `_pump` returning at
  that limit leaves `_stopping` clear, so the worker's own exit path skips the
  release by design; a `stop()` arriving while a reader held the lock through
  its bounded wait then had nobody left to retry, and the listeners stayed
  registered after `Recorder._close_context` dropped the log. `stop()` now
  hands the job to a thread when no live worker is left to owe it.

- **A restart cannot strand the previous generation's listener cleanup.**
  The worker decided whether to release by re-reading `_stopping`, which
  `start()` clears -- so a restart landing while it was still on its way to
  that check made it read "not stopping" and skip the cleanup altogether,
  leaving its listeners registered with nobody to retire them and live again
  under the new generation's cleared flag. Each `start()` now hands the worker
  the list it registered and puts its own on the instance, so "superseded" is
  an identity the flag cannot erase, and each owner releases exactly what it
  created. Raised as an architecture finding on PR #84.

- **Deferred listener cleanup keeps its owner.** The worker can leave `_pump`
  through the loop's own stop check without ever contending for `_dispatch`,
  so reaching its exit proved nothing about a reader having released the lock;
  with both that attempt and `stop()`'s bounded, a reader holding the lock
  through each left the listeners registered with nothing left to retire them.
  `stop()` stays bounded and the worker -- a daemon thread nothing waits on by
  then -- now waits as long as the reader needs.


- **The effect log no longer takes the default main context away from the
  resolver, which was costing every native-Wayland recording its first
  clicks and crashing some outright.** `AtspiEffectLog` ran a
  `GLib.MainLoop` over `GLib.MainContext.default()`, which acquires that
  context for the worker thread and holds it for the whole recording. The
  premise written down for that -- "in the recorder's own process nothing
  else runs a GLib loop, so the acquisition is uncontended" -- was wrong in
  the way that matters: libatspi dispatches *synchronous* calls on that same
  context, and the resolver makes them constantly from the consuming thread.

  Measured live across the fleet on 2026-12-19, recording two clicks on a
  GTK window:

  | session | before | after |
  |---|---|---|
  | Pop!_OS COSMIC | first AT-SPI call blocked **15.1s** | 0.028s |
  | Debian GNOME | `free(): invalid next size` → **SIGABRT**; also a `dbus_message_unref` refcount assertion and a SIGSEGV | no crash in 3 runs |
  | Debian GNOME | 2.5-12.8s behind live input, 1 of 2 clicks kept, **SIGINT ignored in 1 run of 3** (SIGKILL needed) | no lag note, both clicks kept, clean exit 3/3 |
  | KaOS niri | 2.1-12.7s behind, 1 of 2 clicks kept | both clicks kept, clean exit |

  The worker now pumps that context in non-blocking slices and holds it for
  none of them, and `AtspiEffectLog.dispatch_lock` serialises those slices
  against the resolver's own accessibility reads (`_resolve`, `focused`,
  `prime`) so no two threads dispatch libatspi at once. Releasing alone was
  not enough -- the GNOME crashes are two threads inside one D-Bus
  connection, not two threads taking turns.

  The `MainLoop` is gone with it, and so is the start/stop ordering it
  needed a guard source for: a pump that returns to its stop flag every
  10ms is never inside a loop that has to be quit from outside. X11 capture
  is untouched -- no log is created off native Wayland, so `_dispatching`
  is a null context there -- and the full Xvfb record→generate→replay check
  still passes on Debian and Mint.

- **The live effect wait no longer holds the lock its own delivery needs.**
  Found by CodeRabbit reviewing the fix above, and it was a real hole in it:
  `_resolve` takes the dispatch lock for the whole resolve, and
  `_effect_element_in` polls inside that for an effect which only the log's
  pump can deliver -- so the wait was structurally incapable of succeeding,
  and every effect arriving *during* it was behind the lock the waiter held.
  Native-Wayland element naming still worked in the common case, because by
  the time a lagging consumer resolves a click its effect is usually already
  logged; what was lost was exactly the case the wait exists for, a toolkit
  that reacts late. `_dispatch_released` now hands the whole held depth back
  around the poll sleep and takes it again afterwards. Pinned by a test that
  forces the ordering rather than racing it -- the first attempt let the pump
  win before the resolve had started and passed with the fix removed.

- **Three more accessibility-read boundaries take the dispatch lock**, also
  from that review: `focused()` held it across its focus query but let
  `_describe_element` read the live element outside it -- the half that reads
  most -- so the body moved into `_focused_locked()` and the lock now spans
  all of it; `element_text()` and `popup_dismissed_by()` are entry points
  that re-read the live tree and were missed entirely, because the audit
  behind the first version grepped for direct `self.session.` calls and
  these reach it through helpers.

- **A stopped effect log stops appending, which `stop()` already promised.**
  Nothing enforced it, and a listener outlives the pump two ways: `stop()`
  can return with listeners still registered when it cannot get the dispatch
  lock, and -- needing no such expiry -- a *reader's* synchronous libatspi
  call pumps the default context incidentally, which is the very fact this
  class is built around. So an effect could still be delivered and appended
  after `stop()` returned. `_on_event` now declines when `_stopping` is set,
  and the pump re-checks that flag *after* acquiring the lock as well as
  before, so a slice that was waiting behind a reader cannot dispatch once
  more on the way out. The claim that retained listeners were "inert" is
  withdrawn from the docstring that made it.

- **`AtspiEffectLog.stop()` no longer deregisters listeners unserialised.**
  It waits `_STOP_LOCK_TIMEOUT` for the dispatch lock so teardown cannot
  race a dispatch, and where that wait expires it now leaves the listeners
  registered rather than tearing them down anyway -- which would have traded
  a hang for the crash the lock exists to prevent. **The worker's own exit
  path owns that deferred cleanup** -- a third review round pointed out that
  "a later `stop()` will release them" named no owner at all, since
  `Recorder._close_context` drops its reference to the log the moment
  `stop()` returns, so repeated recordings in one process would accumulate
  registrations. The worker is the right owner because it is the other
  contender for the lock: whatever held it finishes, the next slice sees
  `_stopping`, and `_release_listeners` runs on the way out. The
  failure-limit exit deliberately does not, since that log was never
  stopped.

- **The macOS live capture check can reach its replay verification.** It
  called `gui.find_elements(...)`, which is the *backend* protocol's
  spelling; `Session` has only `elements()`. So every run died with an
  `AttributeError` at the point where it reads back what the replay did --
  after recording, generating and validating cleanly, which is why it looked
  like it was working. Confirmed broken and then fixed live on macOS Tahoe
  26.7 and Sequoia 15.8.1, both of which now report `replay: PASS -- text,
  click, toggle and radio all landed`. `win32-live-capture-check.py` carried
  the same call in its diagnostic path and is fixed with it.

## [0.26.0] — 2026-12-18

### Changed

- **The pyguitest floor is now 0.38.0, and `PROFILE` moves with it to
  `pyguitest-0.38`.** `tests/test_docs.py` holds the declared floor equal to
  `FLOOR` and the sample `Profile:` lines equal to `PROFILE`, and
  `tests/test_generator.py` holds `PROFILE` equal to the installed
  pyguitest's minor line, so these move together or not at all.

  **Unlike every earlier step, this one buys this package nothing.** 0.38.0
  adds `Session.expect_focused`, which nothing here emits and the resolver
  does not read; a script generated under 0.37.0 replays identically. The
  step is taken because the profile is a claim about which pyguitest
  `validate()` checked the emitted calls against, and that is now 0.38.0 --
  leaving the header at 0.37 would name a release this output is no longer
  verified against. Recorded explicitly so a reader comparing floors does
  not go looking for the emitted call that forced it.

### Fixed

- **A restarted effect log no longer starts deaf.** `stop()` sets the
  `_stopping` flag that keeps the worker out of its loop, and `start()` did
  not clear it, so a second `start()` on the same instance registered every
  listener, returned True, and then had the worker return without ever
  running the loop -- a log that looks started, holds its listeners and
  dispatches nothing. A regression the default-context fix below brought
  with it: a private-context loop restarted correctly before the flag
  existed. Pinned by a test that drives the real `start()`.

- **Two windows sharing a caption abandon the sweep.** A frame unique in
  the accessible tree is not a window unique on the desktop: where two
  toplevels carry one caption and only one publishes a frame, the tree looked
  unambiguous and answered the *other* window's process -- cached under this
  window's handle, so every later lookup was scoped wrong with no further
  sweep to correct it.

- **An ignored process never becomes a lookup scope.** `ignore_pids` keeps
  the recorder out of its own recording, and the window-level exclusion tests
  `window.pid` -- which is None on exactly the backends this fallback serves,
  so an ignored process reached it unfiltered, and a coordinate lookup that
  succeeds never reaches the focus fallback's own check. The inferred pid is
  now checked on the way out, cached ones included, since the set grows after
  start-up.

- **The session-format fixtures ship in the sdist.** `MANIFEST.in` had no
  rule for `tests/fixtures/*.json`, so setuptools carried
  `tests/test_format_migration.py` with nothing for it to open: from an
  unpacked sdist its fixture list came back empty and the coverage check
  reported format 1 missing. A packager building from the sdist is who would
  have found that.

- **A frame carrying the window's caption with no readable pid no longer
  looks like an absence.** pyguitest turns a failed process-id read into
  None, so such a frame is a candidate -- possibly a second process -- and
  skipping it let the one readable pid pass for a unique match. That is the
  incomplete-scan-passing-for-complete case this lookup exists to refuse,
  already honoured for a role query that raises and a node that goes stale;
  scoping a coordinate lookup to the wrong process names a widget in the
  wrong application, which is worse than the coordinate the caller falls
  back to.

- **The effect log no longer walks a window ancestry per delivered event.**
  `_on_event` resolved the effect's window by climbing up to 24 ancestors,
  each a `get_role_name()` and a `get_parent()` -- up to ~48 synchronous
  D-Bus calls, from the listener thread, for events that are almost all
  discarded. Measured on GNOME: a concurrent desktop-wide AT-SPI query took
  **1.2s with no log running and 10.8s with one**, and skipping only that
  walk brought it to 2.4s, so the ancestry was ~8.3s of the ~9.5s overhead.
  The listener now keeps the source and `nearest` resolves the ancestry for
  the handful of effects that already matched on time, name and role --
  outside the lock the listener needs. The same query now measures a 2.6x
  median against 1.9x for the loop alone, which is the floor the
  default-context design imposes. Live-checked on KWin and COSMIC that a
  deferred walk still resolves: `nearest` returns the focused entry with its
  toplevel resolved to the window's title.

- **The effect log's startup guard stays attached until its loop is
  running.** A GLib source belongs to its context, not to the worker that
  attached it, so another dispatcher of the shared default context could run
  the guard and retire it inside the very window it covers -- after which a
  stop landing before `run()` had no shutdown source left and the timed join
  expired with the worker still alive. It now reports "keep me" until the
  loop is running, and is a timeout source rather than an idle one, since an
  idle declining to retire would spin as fast as whatever dispatches it.

- **A window the pid sweep cannot resolve is no longer swept for on every
  event.** Only successes were cached, so a window with no frame carrying
  its caption -- two frames carrying it, or a role query that could not be
  read -- cost a fresh sweep per call, and `_resolve` runs for hovers and
  `inspect` as well as presses. One sweep is up to `len(WINDOW_ROLES)`
  desktop-wide `elements(role=...)` queries over AT-SPI, the same shape of
  per-event accessibility cost `resolve_keyboard` records at ~1.2s a key and
  225s of accumulated lag; an application publishing no frame at all on KWin
  or COSMIC would have paid it on every click. Misses now hold off further
  sweeps for a second (`_PID_MISS_TTL`) and stay retryable afterwards, since
  a frame can appear as an application finishes starting.

- **A click in a window whose backend publishes no pid can be named by
  coordinate again.** On native Wayland `element_at` is refused unscoped --
  a client is never told its screen position -- and answers only when
  scoped to an already-placed window's process. That scope came from
  `window.pid`, which is `None` on exactly the two backends that publish
  none: kdotool (KWin) and COSMIC's toplevel protocol. Every click in those
  sessions was therefore unnameable by position, leaving only the effect
  log, which names nothing for the controls that emit no event.

  AT-SPI's own `pid` does not come from the window backend -- it is
  `get_process_id()` on the accessible node -- so the tree can answer where
  the compositor will not. Measured on both compositors before building it:
  the frame matching the window's title reported the application's real
  pid, and `element_at` scoped to that then answered at 3 of 3 points inside
  the window, where the unscoped call raised `CapabilityUnsupported` every
  time.

  The caption matched is the window's **live** one rather than the pinned
  first title a `WindowRef` carries, and the answer is cached against the
  window's *handle*: keyed on the caption it would outlive the window that
  earned it, so a click in a different window that later took that caption
  would be scoped to the first process with the ambiguity check never
  running again. Nothing unread narrows the search either -- a role query
  that raises, or a node that goes stale between enumeration and reading,
  could be hiding the second candidate, so both abandon the lookup instead
  of letting an incomplete scan pass for a unique one, and nothing is cached
  from an abandoned one.

  Only a **unique** caption match is accepted. Two windows sharing a title
  give two candidate processes, and scoping to the wrong one would name a
  widget in the wrong application -- a confidently wrong answer, worse than
  the coordinate it falls back to, and the same refusal `wait_for_window`
  already makes on that collision. The answer is cached per title, `None`
  included, because the lookup sweeps every window-role accessible on the
  desktop and paying that per press would cost more than the naming is
  worth.

- **The effect log listened on a main context nothing dispatched, so
  naming a click worked only by accident.** `AtspiEffectLog` created a
  private `GLib.MainContext`, pushed it thread-default around `Atspi.init()`
  and ran its loop on that, on the premise that Atspi binds event dispatch
  to whatever is thread-default when it first initialises. That premise is
  false: libatspi dispatches on the **default** context whoever initialised
  it. The loop therefore dispatched nothing, and effects reached the log
  only when some *other* Atspi user in the same process pumped the default
  context — which, in the recorder, is the resolver's own calls between
  clicks. A click's effect then appeared whenever that next happened to be,
  or not inside `_EFFECT_WINDOW` at all, which is why a list click went
  unnamed on KWin and COSMIC while the same click on a button was fine.

  Measured rather than reasoned, on Fedora KDE (KWin, Wayland) and
  Pop!_OS/COSMIC. `dbus-monitor` on the accessibility bus itself showed
  **96 and 95 `StateChanged` signals** per run, `"selected"` payloads
  included — so applications were emitting and the bus was carrying them
  throughout. A listener-only process (importing no pyguitest, so nothing
  else touched Atspi) heard **nothing** on either box; the same
  subscription with its loop on the default context heard **every** event,
  **4-6 ms** after the selection. With the fix in place the real
  `AtspiEffectLog` in that same listener-only process reports effects
  **10-11 ms** after the trigger.

  So the delay this was blamed for was never the toolkit's: `_EFFECT_WINDOW`
  is not too short at 0.6 s, it is roughly fifty times longer than a
  correctly dispatched effect needs, and the live wait that was "paid for
  nothing" now ends as soon as the effect lands.

  Two consequences of sharing that context came out of review rather than
  measurement, and both are handled. `stop()` can no longer be lost: the
  idle source it attaches may be consumed by any *other* dispatcher of the
  default context before the worker reaches `run()`, which would re-arm the
  loop with no shutdown source left and leave the worker running past its
  own stop, so a `threading.Event` the worker checks before entering the
  loop now covers that ordering. And the worker takes *ownership* of the
  default context for the recording's duration, which is uncontended in the
  recorder's own process and is not in a host application with its own GLib
  or GTK loop -- embedding is now documented as unsupported for that reason
  instead of implying compatibility, since GLib gives the context to
  whichever thread acquires it first and GTK callbacks must run on the
  thread that created their objects.

## [0.25.0] — 2026-12-14

A pairing step — the first since 0.23.4, and it spans three pyguitest
releases rather than one, because 0.36.0 and 0.36.1 went by without this
side needing anything — and **a minor rather than a patch because of the fix
beside it: what a generated script contains changes.** A submenu's leaf is
named now where it used to be whatever was drawn behind the closed submenu.
The pairing half changes nothing emitted; `locate_image`, which most of
those pyguitest releases are about, is a call this generator has never
emitted.

### Fixed

- **A submenu's leaf is named for itself on Linux, instead of for whatever
  the closed submenu was covering.** The popup layer keeps a menu's layout
  while it is open and answers from it after it has closed, because choosing
  an item is what closes the menu and the press is consumed after that. A
  submenu needed the same treatment one level down, and over UI Automation
  it got it: there a submenu's entry is an ordinary `menu item` that reports
  `expandable`, so the press that chose it spends the layout and remembers
  the submenu in its place. **Over AT-SPI that entry is itself a `menu`** —
  `POPUP_ITEM_ROLES`' own comment has always said so — which put it in
  `MENU_OWNER_ROLES` and sent it down the branch that spends nothing and
  remembers nothing. So the submenu was never snapshotted, and the leaf
  chosen from it was named for the widget drawn behind it: the same
  confidently-wrong shape the popup layer exists to prevent, surviving one
  level deeper. Measured on Qt and GTK on 2026-12-01, where `Information`
  under a `Message Boxes` submenu came out as something else entirely.

  `_extend_with_submenu` now waits for the submenu through the same
  `_await_popup` a menu-bar press uses and **appends** its items to the kept
  layout, rather than replacing it — the pointer can slide back up to the
  parent's entries, and a layout holding only the submenu would name those
  presses for the widget underneath again. An entry whose submenu never
  opens, a disabled one, costs the wait once and leaves the layout as it
  was. Three regression tests, and the fixture had to be reworked to make
  them non-vacuous: it now opens the submenu only when the resolver *polls*
  for it, since a fixture that opens it any earlier is caught by the
  ordinary snapshot and the test passes with the fix removed.

### Added

- **`scripts/live-capture-check.py` asserts on the application's own state,
  and can no longer type into the developer's desktop.** Two things, found
  together.

  The check recorded once, replayed once, and asked the replay for its exit
  status — which a script will return happily having asserted only on its
  own behalf, even if every keystroke went somewhere else. The entries are
  now read back out of the application's accessible tree after the replay
  and the typed text has to be in one of them. It earns its keep already:
  the assertion named `Name` until a run showed the recorded scenario leaves
  its text in `Second`, so the check now reads every entry rather than one
  named in advance, and a session whose accessible tree cannot be read at
  all reports the assertion as SKIP instead of failing — the coordinate half
  of the replay is still worth having there, and CI is such a session.

  **And the replay is pinned to `x11`, which is containment rather than
  tuning.** The generated script calls a plain `pyguitest.connect()`, and on
  a private Xvfb inside a Wayland session that composes
  `gnomeshell+atspi+uinput+…+x11` with **uinput** serving KEY_EVENT,
  TEXT_ENTRY and POINTER_MOVE. uinput is a kernel device and Xvfb reads no
  evdev, so those events reach the **host seat** — the desktop the developer
  is sitting at — and never the server under test. The replay then types
  into whatever has focus there and still reports exit 0. This is
  pre-existing, not new: `replay()` has always run the generated script with
  a plain environment. `x11` is the one transport that reaches an X server
  through the X protocol, so it is pinned, with `atspi` beside it where that
  backend actually builds — `available()`, not a reachable bus. The bus is
  the thing this check starts for itself, so it answers on a runner with no
  dogtail, where `atspi` cannot build at all; and a *named* backend that
  cannot build raises rather than dropping out of the composite, so gating
  on the bus turned a replay that merely loses element names into
  `BackendUnavailable` before it ran.

  The check also publishes the two EWMH properties a window manager
  publishes about itself, because on a bare server `X11Backend` correctly
  withholds WINDOW_PLACEMENT and the composite's window family then splits —
  `atspi` issuing windows while `x11` serves geometry, so `geometry()`
  raised `WindowNotFound` on a window that was right there. It **declines
  where a manager already claims the server**, since overwriting
  `_NET_SUPPORTING_WM_CHECK` would leave EWMH readers treating a real
  manager as absent once this connection closes.

### Changed

- **The pyguitest floor is now 0.37.0, and `PROFILE` moves with it to
  `pyguitest-0.37`.** `tests/test_docs.py` holds the declared floor equal to
  `FLOOR` and the sample `Profile:` lines equal to `PROFILE`, so these move
  together or not at all.

- **The reason the step had to be taken is `screens()` on sway, and it cost
  this package two things.** pyguitest reported a switched-off sway output
  straight through as a zero-sized screen carrying `scale=None`, and two
  places here divide by that number.
  `DesktopResolver._any_screen_scaled` reads it inside a blanket `except`
  and answers "nothing is scaled" on the resulting `TypeError` — the one
  safeguard against the Wayland physical/logical mismatch, inert, exactly as
  it was on KDE until pyguitest 0.30.0 gave KWin a `SCREEN_INFO` member.
  `Recorder._environment` builds `environment.screens` as a list
  comprehension over the same values, so the same `TypeError` costs a
  recording its entire screen block, replaced by a "capability probe
  failed" note. Both measured, and they fail differently: the resolver's is
  order-dependent, because `any()` short-circuits past a disabled output
  that sorts *after* a scaled one, while the comprehension visits every
  screen and loses the block either way. So a recording made on a sway
  session with any output switched off carried no record of the geometry it
  was made on, and believed an unscaled desktop. pyguitest 0.37.0 leaves
  disabled outputs out of `screens()`, which closes both with no change on
  this side.

- **Two readings ride along.** pyguitest 0.36.0 has `x11.screens()` answer
  every RandR monitor rather than the one X screen holding them, so a
  dual-head X11 recording's `environment.screens` now carries the outputs it
  was made on instead of a single rectangle of their combined size — which
  is what the scaled-session opening note reasons over. And 0.36.1 and
  0.37.0 together give every pyguitest backend that reports screens an
  answer for `desktop_region()`; that is the rectangle `locate_image` maps a
  match through, so it is a fix a hand-written script gains and a generated
  one does not reach.

## [0.24.0] — 2026-12-10

From a full cross-platform review of this generator and pyguitest, and a
minor because what a generated script *contains* changes: a chord over a
shifted character now names the key under it rather than the character, and
the keypad, the lock keys and the context-menu key are named in X11's
spellings — the vocabulary `Session.press_key` documents, which pyguitest's
X11, Windows and evdev resolvers all accept. Both were scripts that failed
on any desktop but the one they were recorded on, and in the two ways a
portability defect has: a name most backends refuse, which raises
`ValueError` partway through a replay, and a name they accept for the wrong
physical key, which replays quietly and presses something else.

The fixes about what a recording carries out of the session it watched are
the ones to read first. The others share the shape the review found on both
sides: an invariant stated in a docstring, and a path beneath it that did
not keep it.

### Fixed

- **The injected-keystroke note could print the first characters of an
  auto-typed password into the generated script.** Windows marks every
  keystroke a password manager types as injected, so the note that exists
  to tell a reader "a macro tool pressed these, not you" named the first
  five distinct keysyms of the secret — `U+XXXX` code units under
  `KEYEVENTF_UNICODE`, bare letters under virtual-key auto-type — into the
  very artifact the sensitive-field redaction had just scrubbed the typed
  run from. A press that produced text is now withheld from the note
  entirely — never named, and not counted precisely either, since an exact
  count of withheld keystrokes is the length of the secret and a length is
  itself a leak for a password. Where *every* injected press was withheld,
  which is exactly the auto-typed-password case, the note carries no digit
  at all; a run that mixes the two counts only the keys it can name and
  says the rest were withheld, since a total minus a named count is a
  withheld count. Which presses those are is decided by the
  backend's own text field rather than by the shape of the name: X11 calls a
  comma `comma`, so a shape test alone would still have printed a password's
  punctuation. The note's wording no longer claims the keystrokes are in the
  script either, which was false exactly when the text had been withheld.

- **A check key or stop key named in the base spelling never fired.** This
  release made a *generated* chord use `RawEvent.base_keysym` -- Ctrl+Shift+=
  emits `equal`, not the `plus` four of the five replay transports refuse --
  but recognition went on comparing the configured name against the keysym
  the server produced. So `--check-key ctrl+shift+equal`, written the way the
  generator writes it, was never matched, while the identical press generated
  `^(+({equal}))` perfectly well: one keystroke with two spellings, and
  recognition and generation disagreeing about which. Both spellings are
  matched now, in `chord_matches` and in the stop key's own comparisons.
  Found by carrying a pyguitest review finding across -- the same class as a
  window whose focus lookup and whose listing used two identities.

- **Num Lock was ignored on X11, so every keypad press was recorded as the
  key's other legend.** The core protocol's default interpretation makes Num
  Lock a second Shift over the keypad exactly as CapsLock is one over a cased
  letter, and only the CapsLock half was implemented — so with Num Lock on, a
  keypad 7 was recorded as `KP_Home` and a generated script pressed Home
  where the recording had typed a digit. The second of the two shapes this
  release's other keypad work is about, and the quieter one: `KP_Home` is a
  name every backend accepts, so nothing raised and the replay simply did
  something else. Found by measuring rather than reading, with the
  application as the oracle — Num Lock on, a keypad 7 injected through XTEST
  put `7` in a text field while the backend reported `KP_Home` (Mint 22.3,
  Cinnamon/X11, 2026-12-07). Shift is XORed rather than overridden, which is
  the protocol's rule too: Shift with Num Lock on gives the other legend
  back. A keyboard with nothing bound to `Num_Lock` reads the keypad
  unshifted, as such a keyboard produces it.

- **AltGr and secondary-layout characters were recorded as the plain key,
  the accents and other-alphabet letters dropped.** Two selectors decide
  which keysym a keycode produced, and this backend conflated them. The
  *level* (plain / Shift / AltGr / Shift+AltGr) is chosen by modifiers; the
  *group* (which layout, on a `us,ru,de` desktop) is switched by a group
  toggle and rides in the event's own `state` bits 13-14. The code read the
  AltGr modifier, called it a "group 2" switch, and looked up core keymap
  index 2/3 for it — which is a *second layout's* base pair, not AltGr's
  levels, which live at 4/5. So on `us(intl)` an AltGr+q recorded as plain
  `q`, its `ä` lost; and because the group bits were never read at all, a
  Cyrillic **й** typed with the Russian layout active also recorded as `q`.
  The group now comes from the state bits and the level from the modifiers,
  mapped to core indices by the same `XkbGetCoreMap` flattening pyguitest
  0.35.0 reads from the other side — group 1's base at 0/1, its AltGr at 4/5
  where group 1 is four levels wide (see the width entry below), group 2's
  base at 2/3, the two backends agreeing position for position. A secondary
  layout's AltGr and a third-or-later group sit at offsets the flattened row
  does not carry, so those fall back to the group's base: a recorder cannot
  refuse a past keystroke the way pyguitest refuses to synthesize one, so it
  records the wrong *level* of the right key, and that remaining limit is the
  record-side of the one 0.35.0 documents for playback. **Measured end to end
  on GhostBSD 26.1 / Xorg with the application as oracle: before, an injected
  AltGr+q generated `gui.type_text("q")`; after, `gui.type_text("ä")`, and a
  Russian-group press records its Cyrillic letter rather than `q`.**

- **Core index 4/5 was read as group 1's AltGr even when group 1 was not
  four levels wide, recording a *different* group's legend.** The entry
  above places group 1's AltGr at 4/5 — but `XkbGetCoreMap` only fills those
  slots with group 1's own levels when group 1 is four wide; where it is
  narrower, 4/5 carry a *later* group's levels, and an AltGr press group 1
  cannot reach produced its base level. So on `us,de` with `us` (two levels)
  active, an AltGr+q — which `us` has no third level for — was recorded as
  German's `@` (core index 4), a confident wrong character from the other
  layout, not the `q` the server actually produced. The per-key group width
  now settles it: read from the server's own XKB map (`XkbGetMap`, the
  record-side of pyguitest 0.35.0's server-width read, needing no
  libxkbcommon), it falls a 4/5 the active group is too narrow for back to
  the base. The widths are read over the **control connection** — the same
  one the key rows load from, in the same breath — so a key's row and its
  widths always come from one map, rather than a separately-timed query that
  could pair a row with another mapping's widths. The control connection is
  marked XKB-aware for this, which is safe where it would not be on the pump:
  that connection's own `MappingNotify` is redundant (the record stream
  carries it) and already discarded. A mid-recording layout switch re-reads
  rows and widths together; a read that fails, or a server with no fetchable
  XKB map, drops to the width-blind flattened layout, exactly as before.
  **Live A/B on GhostBSD 26.1 / Xorg: on `us,de` with `us` active, AltGr+q
  read `@` without the width and `q` with it (server widths 2 and 4 for the
  two groups); on `us(intl)`, genuinely four wide, it still read `ä` — the
  common accented case does not regress. A start → stop → restart cycle with
  the XKB-aware control connection records and restarts cleanly.**

- **A recording kept capturing after Ctrl-C, on Wayland.** The tail
  collection that salvages what arrived before an interrupt drained the
  queue until it was empty, where every other backend bounds the drain at
  the depth it found — and on a Wayland recording the evdev reader thread is
  still running at that point, because the backend does not take the
  cooperative-interrupt path and the CLI stops it only afterwards. So input
  made *after* the interrupt was absorbed into the recording and reached the
  script, and under continued desktop use the drain could refill faster than
  it emptied. Bounded now, with the end-of-stream marker put back rather
  than swallowed.

- **`--regenerate --to` left behind text typed after the cut.** A run of
  typing is stored as one event stamped at its *first* character, so a run
  that began before the cut kept every character typed after it — in the
  script, and in the re-saved session on the record path that writes one —
  which is precisely what the flag is advertised to remove from a recording
  left open too long. A run whose end
  cannot be proven to fall before the cut is now dropped whole; the end is
  bounded by the next event that is not pointer motion, since the normalizer
  flushes pending text before a click, a key, a hotkey, a scroll, a check or
  a pause, while a move — a rest or a hover alike — is stamped at the moment
  it began and proves nothing about when the typing stopped. The note that
  reports the drop names when the run started and which flag cut it, never a
  character of what it held. A pause that straddles the cut is clamped to it
  instead of kept whole.

- **A chord over a shifted character generated a key name most input
  backends refuse.** X11 records the keysym a keystroke actually produced,
  which is right for text and wrong for a chord: Ctrl+Shift+= was recorded
  as `plus` and Ctrl+Shift+1 as `exclam`, and `send_keys("^(+({plus}))")`
  raises `ValueError` on uinput, win32 and macquartz, which hold no
  shifted-character names, and raised it on the portal transport too until
  pyguitest 0.35.0 gave that backend the names it was missing. Both capture
  paths now also record the key *under*
  the character — X11 from the base index of the active group, Wayland from
  libxkbcommon's level 0 — and the chord is built from that, with Shift
  already named beside it. Offered where both spellings name a character,
  and for a shift pair of *named* keys where the unshifted one is a name
  every replay backend accepts: `Tab` under `ISO_Left_Tab`, `Print` under
  `Sys_Req`, `Pause` under `Break`. All three shifted names are refused by
  two or three of pyguitest's five name-resolving backends, so
  Ctrl+Shift+Tab — "previous tab" in every browser and editor — and even a
  bare Shift+Tab generated a `send_keys` that raised on replay anywhere but
  X11 and the portal. What is still declined is the keypad: with Num Lock
  on, level 0 of the keypad 7 is `KP_Home` and of the decimal key
  `KP_Delete`, its other legend rather than an unshifted spelling, and no
  evdev, virtual-key or Carbon table names either — naming them would break
  a chord that worked. Nothing in the keysyms separates the two cases, so
  what separates them is whether the base can be pressed at all: the names
  that may be substituted are `PORTABLE_BASE_KEYS`, and `test_keysyms.py`
  is what holds each of them to all five backends. On the
  Wayland path the same rule gives German AltGr+q the base `q`, where it
  used to generate the refused `at`. The X11 path now reads AltGr as the
  level 3 it is (see the AltGr fix below, which landed in the same round),
  so its base for that press is the AltGr keysym itself (`at`) — a character
  offered and refused by the scancode backends, no better and no worse than
  the `asciitilde` it sits beside, which is the limit `_base_spelling`
  states rather than the group-versus-level confusion an earlier draft of
  this line repeated. With pyguitest 0.35.0's portal fix beside this one,
  all four of the backends that refused `plus` accept the `equal` that
  replaces it.

- **The keypad, the lock keys and the context-menu key were recorded under
  their evdev names on a Wayland session without libxkbcommon.** That
  fallback table covered letters, the number row, punctuation, editing,
  navigation, modifiers and the function row, and everything else fell
  through to the raw kernel name — `KP7`, `KPPLUS`, `NUMLOCK`, `SYSRQ`,
  `COMPOSE` — which only uinput accepts, and not eiinput, the transport the
  generated Wayland header itself recommends. They are named `KP_7`,
  `KP_Add`, `Num_Lock`, `Print` and `Menu` now, the spellings this
  recorder's own Windows capture already used, and the spellings
  libxkbcommon was already answering wherever it is installed — which is
  why this surfaced only on a session without it. The portability argument
  holds fully only alongside pyguitest 0.35.0: the portal transport refused
  `KP_7` outright until that release gave it the keypad names, so before
  the pair this rename was right for four backends and not for the one the
  generated Wayland header points a reader at.

- **Keypad Enter was recorded as the main Enter.** The same fallback table
  mapped `KEY_KPENTER` to `Return`, which is a perfectly portable name for
  a *different* physical key: the two carry distinct keycodes, visibly so on
  macOS. So this one replayed cleanly and pressed the wrong key, where the
  names above replayed into a `ValueError`. It is `KP_Enter` now.

- **Nothing compared the two capture tables' key names against the backends
  that have to accept them.** A parity test now derives the Windows half of
  its list from that table and checks every name in both against pyguitest's
  X11, Windows and evdev resolvers, so a name one of them takes and another
  rejects fails here rather than part way through someone's replay. Two
  limits worth stating: the evdev half of the list is literal rather than
  derived, and the evdev checks skip where the `evdev` package is absent,
  which includes this project's own CI environment — so that column is
  pinned where a developer has it installed and not in CI. And the check
  asks whether the resolver *knows* each name, not whether the chosen
  transport can send it: `F13`–`F24`, `Cancel` and `Help` are names the
  Windows capture can still emit which pyguitest 0.35.0 now refuses on
  uinput with `CapabilityUnsupported` — the floor turning a press that
  silently did nothing into a loud refusal, which is the better failure but
  is a failure a Linux replay of a Windows recording can now hit.

- **A menu cancelled with Escape could name the next click for an item
  that was no longer there.** An open popup's remembered layout was spent
  only by a press, which is what keeps "click File, press Down, click New"
  naming the item rather than the toolbar behind it — but Escape *cancels*
  a popup, so the layout outlived the menu and a click on the control that
  had been underneath it, inside the same rectangle and inside the
  six-second memory, came back as `gui.menu_item("New").click()`. Driven
  through the real objects, that is exactly what it produced. Reachable in
  the default configuration rather than a corner: the stop key *is*
  Escape, so a single press is handed over late and never reaches the
  keystroke path at all. The one key whose job is to cancel a popup now
  says so — and says it by checking, not on trust: the owner's items are
  re-read, and where they are still showing the layout is refreshed
  instead of dropped, so a submenu's Escape leaves the menu it came from
  in play.

- **A click that opened a dialog lost its pointer route when the pointer
  moved while the dialog appeared.** Such a click is rendered
  `click(via="pointer")` because an accessible-action click on that button
  leaves every later action in the application unanswered — a measured GTK
  deadlock. Pointer movement between the click and the dialog's first
  mention was being read as evidence the click opened nothing, and a
  genuine opener is followed by movement more often than not: measured
  through the real pipeline on "click Confirm, look away, click OK", the
  hover is the *only* event between the two, because 0.95s of idle sits
  under the one-second pause threshold. So the deadlock came back on the
  commonest shape there is, and with `--record-motion` on every shape. A
  move is no longer evidence. What rejects an unrelated window instead is
  whether it belongs to the clicked window's own *process*, which is what
  the credit was always about; a window backend publishing no pid falls to
  crediting, since a wrong rejection is a script that silently does
  nothing and a wrong credit is only a pointer click where a select would
  have read better.

- **An open menu lost its layout to anything the pointer did next.** The
  snapshot that lets a click on a menu item be attributed to the item
  rather than to whatever is drawn behind the menu was spent by resolutions
  that are not presses — a keystroke, a scroll, a typed run's pointer
  fallback — so clicking "File", pressing an arrow key or scrolling, then
  clicking "New" attributed the choosing click to the toolbar widget under
  the popup, confidently and by name. The design said only a press outside
  dismisses a popup; now only a press spends it, on both halves of the path.

- **A refused double click left an element requirement behind in the
  script.** The locator was built, recording a need for `ELEMENT_TREE` and
  sometimes a window-scope binding, before the check that renders the
  gesture as plain coordinates instead — so a script whose every act is a
  coordinate opened by demanding an element backend, and refused outright on
  a session with none.

- **A click was credited with opening a window it had nothing to do with.**
  The analyzer mints a wait before the first act in a window it has not seen
  before, including one that was open all along, and a pause, an inferred
  idle wait or a pointer move did not clear the candidate — so a click in
  one window, a long pause, and then the first click in a long-open second
  window made the first click render as a bare pointer click, skipping the
  disclosure, expand and select routes. (A wait the analyzer derived from
  the pause itself still credits the click; separating that from a genuinely
  opening dialog differs only by duration, and no threshold was invented
  for it here.)

- **An assertion could be rendered by a method that was never a renderer.**
  Dispatch was by name onto this class, and a session file naming the check
  `comment` reached a helper that takes a string — printing the assertion's
  own representation, including a sensitive assertion's expected value in
  clear, past the redaction every real renderer applies. Dispatch is
  restricted to the model's registry of checks now; an unknown name still
  degrades to a comment and a warning.

- **A caption with a trailing space cost a click its element, on pid-less
  Wayland.** Ownership was decided by comparing an unstripped accessible
  name against a stripped window title — the one difference this file
  already strips for elsewhere, measured on KDE — so a correctly focused
  widget was refused and the click fell back to a coordinate. All three
  comparison sites strip now.

- **An out-of-range `--drop` index destroyed the recording it was given.**
  The trim ran before the session was written, so a typo'd index — one that
  cannot be known before recording ends — exited with an error and lost the
  whole capture. On the record path invalid indices are now reported and
  ignored, and the recording and its outputs survive; `--regenerate` keeps
  the hard error, where the input file is still there.

- **The all-teleport warning was silenced by the hovers it was meant to
  warn about.** It asked whether the recording held any pointer motion at
  all, and a hover is motion — but only dwell-less motion is rendered as a
  route, so a session of hovers regenerated with `--recorded-motion` got no
  route and no warning either. It asks for dwell-less motion now, the same
  rule the renderer applies.

- **The screencast cursor position was stamped in physical pixels into a
  logical recording.** Every other coordinate is converted; this one was
  deliberately left alone while its space was unmeasured, which on a scaled
  desktop mixed two spaces inside one session — on the opt-in path whose
  whole purpose is a more accurate pointer. Converted now, with the Mutter
  measurement it rests on named, and the other portals' spaces still
  honestly unmeasured.

- **An X11 backend could not be restarted, though `start()` said it
  could.** Only the held-key set was reset, so a second run inherited the
  finished flag and the stale end-of-stream markers in the reused queue and
  delivered nothing, or ended at once. Fresh queue and reset state now, the
  shape the Windows backend already documented. Latent — nothing in this
  package restarts a backend — but the class is public and its docstring
  invites it.

### Changed

- **`PROFILE`, `FLOOR`, the dependency pin and the documented version
  numbers move to pyguitest 0.35.0.** Not only a pairing step this time: a
  generated script that taps the context-menu key emits `Menu`, and before
  0.35.0 pyguitest's uinput backend derived that name to `KEY_MENU` (139),
  the kernel's remote-control "show menu" code — which is outside the range
  its virtual device declares, so the kernel dropped the press without
  reporting anything. The tap did nothing, silently, on every Linux replay
  that used uinput. 0.35.0 maps the name to `KEY_COMPOSE`, the physical
  context-menu key beside the right Ctrl, so the floor is a real requirement
  of what this version emits rather than a pairing step. (X11 and Windows
  always resolved `Menu` correctly; it was uinput alone.) 0.35.0 also fixes
  `element_at` over an open menu on macOS and typing on non-Latin-1 X11
  layouts, both on the record path the resolver reads.

- **A lost Windows hook is still only reported when input reached neither
  hook, and the module now says so.** `GetLastInputInfo` publishes a time
  and never a device kind, so "the keyboard hook is dead" and "the user is
  scrolling and not typing" are the same reading, and firing on the
  difference would warn on nearly every honest recording. The claim that a
  lost hook is therefore reported is narrowed to what the heartbeat can
  prove, with raw input — which does attribute a kind — named as what would
  close the rest. The groundwork for that is in place: Windows unhooks the
  specific hook whose callback was too slow, and the two callbacks now keep
  separate stamps instead of sharing one. That changes no detection today,
  since the detector holds the system's last-input time against the more
  recent of the two, which is exactly what the shared stamp was — a dead
  keyboard hook stays invisible while the mouse keeps moving, and
  keystrokes still simply vanish from such a recording.

- **Three shapes a caller outside this package can see.** `RawEvent`
  carries a `base_keysym` — the unshifted name of the same physical key,
  `None` where it is the same as `keysym` — and `to_dict` includes it, so a
  `--record-raw` log has one more field per event.
  `ContextResolver.resolve` takes a keyword-only `spend`, which is how a
  resolution that is not a press stops consuming an open menu's layout; a
  resolver implemented against the protocol elsewhere has to accept it. And
  a resolver may implement an optional `popup_dismissed_by(key)`, which the
  normalizer calls for every named key when it is there — the same optional
  seam `resolve_keyboard` and `resolve_hover` use, so a resolver without it
  behaves exactly as before.

- **The failure mode this package keeps shipping is now gated rather than
  commented.** Nearly every blind `except` in the capture backends already
  carried a `# noqa: BLE001` naming its reason — a thread boundary that has
  to record a failure rather than die with it, an accessible object that can
  go stale mid-read — but the rule was never enabled, so each of those
  directives was inert and a *new* swallowed exception sailed through beside
  them, in a package whose whole design is probe-and-degrade. `BLE001` is on;
  the directives now mean what they say; and `RUF100` keeps them honest, so a
  directive that stops applying is a lint failure instead of a comment
  claiming a decision nobody is making any more. Enabling `S102` alongside it
  immediately found the thing the gate exists for: a second `exec` of
  generated source, in `tests/test_replay.py`, with no directive and no
  reason given. Rules this tree declines are declined in `pyproject.toml`
  with the argument written out (`RUF022` would alphabetize `__all__` lists
  that are ordered to carry information; `RUF005`'s rationale is a hot loop
  this generator does not have), and the `# noqa` codes for rules
  deliberately left off are listed in `lint.external` so `RUF100` cannot
  delete the reasoning with them.

- **Three gates the repository did not have: the shell, the workflow, and a
  coverage floor.** `scripts/pre-commit-test.sh` and CI's `lint` job now run
  shellcheck over `scripts/*.sh` and actionlint over the workflow, which is
  where a workflow's shell actually lives — it found the `build` job's tag
  check reading the sdist's filename through `ls | sed`, a line `bash -n`
  accepts without complaint; it now uses the same glob-and-expansion form the
  gate script already used for that check. The suite runs under `coverage` in
  the `tests (evdev)` job, with a floor in `[tool.coverage.report]` set as a
  ratchet below today's measurement rather than at it, so it catches a module
  arriving untested instead of turning every refactor red. That job and not
  another because the evdev reader is only executed where the `wayland` extra
  is installed. `pytest` also runs with `error::DeprecationWarning`, which
  this tree passes with no ignores at all on both of the Python versions to
  hand — the only state a gate like that is worth starting in, since one
  added over an existing backlog becomes a list of ignores nobody revisits.
  shellcheck, actionlint and coverage report SKIP rather than failing where
  the tool is absent, and the first two stay out of the `dev` extra that the
  Windows, macOS and FreeBSD jobs install.

- **The actions the publish job runs are watched rather than pinned.** A
  `.github/dependabot.yml` scoped to `github-actions` makes a new major of an
  action a reviewed pull request instead of a silent jump under a moving tag,
  which is the posture that goes with version-tag refs rather than hash pins.
  Its limits are written into the file so it is not read as more than it is:
  a bare major ref already follows its own patch releases, so this fires on
  majors, and a *branch* ref cannot be watched at all — which is to say the
  most privileged action in the workflow,
  `pypa/gh-action-pypi-publish@release/v1`, is the one entry no version
  watcher can report on.

## [0.23.4] — 2026-12-04

A patch, and a pairing step. Like 0.23.2 and 0.23.3 it follows a pyguitest
release whose change is on the *record* path rather than something a
generated script merely tolerates — nothing this generator emits or replays
changes, so the floor moves only to keep `PROFILE`'s "what the output was
checked against" claim honest.

pyguitest 0.34.0 fixes compositor detection for a session that names no
desktop but has a live one — the shape an SSH-driven capture takes, with only
`WAYLAND_DISPLAY` and the bus address exported. Such a session used to fall
back to a generic composition with none of the compositor's own backends, so
on an SSH-driven KDE or GNOME recording the members that place and scope
windows (`kdotool`, `kwinevents`, `kscreen`; the GNOME Shell extension) did
not join, and the resolver's `within=` scope and window naming — which read
those members through `window_at`/`windows` — had nothing to work from.
pyguitest now asks the session bus and composes the right backends. A
generated script replays the same under 0.33.0 and 0.34.0; what moves is the
`Profile:` header every new script carries (now `pyguitest-0.34`) and, for a
script generated with `--require-version`, its opening
`gui.require_version("0.34.0")`.

### Changed

- **The pyguitest floor is now 0.34.0, and `PROFILE` moves with it to
  `pyguitest-0.34`**, with the pin in `pyproject.toml` and the version
  numbers in `README.md`, `docs/getting-started.md` and
  `docs/troubleshooting.md` following — `tests/test_docs.py` holds the
  declared floor equal to `FLOOR`, and the sample `Profile:` lines equal to
  `PROFILE`, so these move together or not at all.

## [0.23.3] — 2026-12-02

A patch, and a pairing step. Like 0.23.2 it follows a pyguitest release whose
change is on the *record* path rather than something a generated script
merely tolerates — but nothing this generator emits or replays changes, so
the floor moves only to keep `PROFILE`'s "what the output was checked
against" claim honest.

pyguitest 0.33.0 fixes `element_at` on X11: over a point an open popup menu
covers, it now names the item in that popup rather than the widget drawn
behind it. Qt exposes an open menu to AT-SPI as a descendant of the item
that opened it, inside the one application frame, so the frame's own
point query could not see into the popup's separate native window. The
resolver reaches `element_at` as a fallback where its own popup-layout
snapshot (`DesktopResolver._popup_at`) has not already named a coordinate
click, so what improves is a recording's fallback naming of a click over an
open popup. A generated script names such a click by role and name or by a
coordinate — neither touched by `element_at` — so what it *does* on replay is
the same under 0.32.0 and 0.33.0. What moves is the `Profile:` header every
new script carries (now `pyguitest-0.33`) and, for a script generated with
`--require-version`, its opening `gui.require_version("0.33.0")`, which
refuses to run under 0.32.0 rather than replaying unchanged — the floor
doing its job, as it did at 0.32.0 for 0.31.0.

### Changed

- **The pyguitest floor is now 0.33.0, and `PROFILE` moves with it to
  `pyguitest-0.33`**, with the pin in `pyproject.toml` and the version
  numbers in `README.md`, `docs/getting-started.md` and
  `docs/troubleshooting.md` following — `tests/test_docs.py` holds the
  declared floor equal to `FLOOR`, and the sample `Profile:` lines equal to
  `PROFILE`, so these move together or not at all.

## [0.23.2] — 2026-11-29

A patch, and a pairing step — but the first one where the pyguitest release
being followed fixes something on the *record* path rather than somewhere a
generated script merely has to tolerate.

pyguitest 0.32.0 changes which member of a composite serves the window family
on COSMIC and niri. A real session on either desktop sets `DISPLAY` and runs
Xwayland, so it composes `x11` as well as the compositor's own backend — and
because `x11` can place windows while `cosmic` and `niri` cannot, `x11` was
being handed `windows()` and friends. It cannot see a native Wayland client,
so every window lookup on those desktops returned nothing. `ContextResolver`
reads `window_at`/`windows` to put a window and an element under each
recorded point, and the window it finds is what a generated script scopes
every element lookup to (`within=`) — so on those two desktops a recording
could not name its window, and the scoping the generator relies on had
nothing to work with. Nothing this generator emits changes; the floor moves
because the lookup underneath it now works.

### Changed

- **The pyguitest floor is now 0.32.0, and `PROFILE` moves with it to
  `pyguitest-0.32`**, with the pin in `pyproject.toml` and the version
  numbers in `README.md`, `docs/getting-started.md` and
  `docs/troubleshooting.md` following — `tests/test_docs.py` holds the
  declared floor equal to `FLOOR`, and the sample `Profile:` lines equal to
  `PROFILE`, so these move together or not at all.

- **Worth knowing for anyone replaying on COSMIC or niri**: a window
  placement call there now reaches a backend that cannot serve it instead of
  being unreachable for want of a window. COSMIC's protocols carry no
  move/resize request, and `x11` cannot read a `zcosmic_toplevel_handle_v1`
  id, so `move_window` on a window the compositor issued raises rather than
  moving anything. A recorded script only moves a window if the recording
  did, and nothing this generator writes does so on its own.

## [0.23.1] — 2026-11-28

A patch, and a pairing step only: the profile and floor follow pyguitest
0.31.0, because the header names the line the output is checked against and
the floor must lie on it. Nothing this generator emits is new surface over
there — 0.31.0's addition is `Session.keymap_safe`, a read a generated
script has no reason to make.

Worth saying plainly for anyone already installed: **recorder 0.23.0 does
not break on pyguitest 0.31.0.** The dependency was `pyguitest>=0.30.0` with
no ceiling, so the newer release satisfies it and every emitted call behaves
as before. What the move fixes is this repository's own agreement with
itself — `test_generator.py` asserts `PROFILE` names the installed
pyguitest's minor line, so the suite, not the product, is what a stale
profile breaks.

### Changed

- **The pyguitest floor is now 0.31.0, and `PROFILE` moves with it to
  `pyguitest-0.31`**, with the pin in `pyproject.toml` and the version
  numbers in `README.md`, `docs/getting-started.md` and
  `docs/troubleshooting.md` following — `tests/test_docs.py` holds the
  declared floor equal to `FLOOR`, and the sample `Profile:` lines equal to
  `PROFILE`, so these move together or not at all.

- **One behaviour of pyguitest 0.31.0 is worth knowing when replaying on a
  bare X server**, though it changes nothing the generator writes: pyguitest
  now withholds `WINDOW_PLACEMENT`, `WINDOW_RESIZE`, `WINDOW_MAXIMIZE` and
  `WINDOW_CLOSE` where no window manager is running, having previously
  declared them and silently done nothing. A replayed script that moves,
  resizes, maximizes or closes a window on a display with no manager now
  raises `CapabilityUnsupported` at that call instead of passing while
  nothing happens. That is the better outcome and needs no change here, but
  a CI job running a bare `Xvfb` with no manager is where it will show up.

## [0.23.0] — 2026-11-26

From an ease-of-use and cross-platform review of both repositories. The
findings share a shape: the record path has been polished live on seven
boxes, while `--regenerate` — the workflow the docs call habitual — had
been reasoned about on paper. Three of them were silent, which is what
makes them the serious ones: the run exited 0 and the damage was only
visible in the artifact it produced.

### Fixed

- **`--sensitive` and `--exclude-window` did nothing on a `--regenerate`,
  while `--no-redact` worked — so the only privacy flag that reached a
  regenerated script was the one that weakens it.** Both withholding flags
  were read only by the capture-time normalizer, and `redact_sensitive`
  alone was a generator option. A password typed into a field the
  accessibility tree never published as `password text` is written into the
  script as a literal, and the remedy the generated script's own warning
  names, recipes.md states ("redaction is a generation step at all — so
  that regenerating later can still produce a working script") and the
  README repeats, is to regenerate with `--sensitive`. It silently changed
  nothing. `sensitive` is now a `GeneratorOptions` field keyed per event
  through one predicate, and `exclude_windows` joins the trim in the pass
  ahead of analysis, so an already-captured recording can finally be
  rendered without a password manager's window in it. The same argument
  settings.py already used to refuse `sensitive` with `record_raw` — that
  it "would keep in the clear every keystroke sensitive promised to
  withhold" — simply had not been extended to this path. A regenerate still
  never rewrites a session file, so the recording itself is unchanged.

- **Key events carried no pointer position on the win32 and wayland
  backends, and the analyzer reads one off them.** x11 has always passed
  `root_x`/`root_y` and macOS its `_location()`; the other two left the
  `RawEvent` defaults, so the coordinates were (0, 0). Three decisions read
  them: the check key's "whatever the pointer is over", `_key_target`'s
  window attribution, and `_text_target`'s last resort. So a check key
  pointed at a result label inspected the top-left corner of the screen,
  and every keystroke on Windows was attributed to whichever window sat
  there — which the generator then wrote out as a `focus_window(...)` call,
  the one call whose purpose is to stop keys reaching the wrong window.
  win32 now tracks the cursor from `GetCursorPos` at start and every mouse
  message after it; wayland stamps `_stamp()`, as its own button branch
  already did. Invisible to CI, which is the other half of the lesson: the
  shared fixture builds key events with no coordinates and the check-key
  tests use a resolver whose single element spans the whole screen.

- **No keystroke on a non-Latin-1 layout produced any text on X11, and the
  characters leaked into the script as key names.**
  `Xlib.XK.keysym_to_string` covers Latin-1 and eight named control keys —
  its own source says the other blocks "will have to wait" — so Latin-2/3/
  4/5, Cyrillic, Greek, Hebrew, Arabic and Thai all came back empty. Typing
  Cyrillic recorded as a run of `tap_key("Cyrillic_pe")` calls, which
  replay refuses on Windows and macOS, so the recording was unreplayable
  off X11. Worse, redaction only covers a `TextInput`: a password typed on
  such a layout walked straight past it and was spelled out one key name at
  a time. Decoding now goes through libxkbcommon's own stateless keysym
  table first (`_xkb.keysym_text`), falling back to python-xlib where the
  library is absent or too old, which is the behaviour this backend had.
  Dead keys are deliberately left without text: X11 delivers `dead_acute`
  then `e` and the application composes the result, so keeping them as two
  key events is what replays correctly.

- **A chord on a non-Latin layout recorded the key as a hex number.** The
  keysym *name* comes from this backend's own table, which falls back to hex
  for a keysym it has no name for — and only the 'xf86', 'xkb', 'latin1' and
  'miscellany' groups were loaded into it. Measured on a live X11 session
  switched to `ru`: Ctrl plus the ф key recorded
  `gui.send_keys('^({0x6c6})')`, where 0x6c6 is `Cyrillic_ef`. Every
  per-script group python-xlib ships is loaded now, so Cyrillic, Greek,
  Hebrew, Arabic, Thai, Katakana and the Latin-2/3/4 sets all name their
  keys; the same session then records `'^({Cyrillic_ef})'`.

  This is the *name* half of the text fix above, and only a chord needed it:
  plain typing reads its character through libxkbcommon, which is why
  `type_text('фыва')` was already right. pyguitest 0.30.0 carries the
  matching half — it could not resolve `Cyrillic_ef` either, so without it
  this change would only have moved the failure.

- **A typed run was withheld as "possibly a password" on three of the four
  backends, because only x11 implemented `pending()`.** The analyzer asks
  for capture's unconsumed queue to decide whether a late focus read can be
  trusted, and treats no answer as "assume focus moved" — so on Windows,
  macOS and Wayland any typing that began more than the focus lag behind
  consumption was dropped from the script and replaced with a secret
  binding, where the same run on X11 was kept. The threshold is routinely
  crossed: the resolver's own docstring puts a focus read at ~400ms on a
  busy desktop and ~1.2s on KWin. `pending()` is now part of the capture
  protocol with one shared implementation (`base.pending_from`) that all
  four backends use.

- **A touchpad-only Wayland seat stamped every event at the origin.** The
  screen-centre seed the backend's notes promise lived inside the
  relative-delta branch, so it was reached only once a relative device had
  already moved — and a touchpad never delivers one: it is classified
  pad-like by `BTN_TOOL_FINGER`, its ABS stream is dropped, and libinput
  synthesizes `REL_X`/`REL_Y` in userspace above the device node. On a
  laptop whose only pointer is its touchpad the tracked position therefore
  stayed unset for the whole recording and every click, scroll and
  keystroke resolved to whatever window sat at the top-left. The same hole
  caught a plain mouse whose first event was a click with the pointer
  already on target. `start` now seeds the position once the screen size is
  known, which is what the notes already said happened.

- **An unnamed key became a script that could not run.** The macOS backend
  reports `keysym = ""` for a virtual keycode its table does not name — the
  keypad, the ISO section key, the JIS keys — deliberately, saying that what
  an unnamed key means is the normalizer's call. Nothing made that call, so
  it became `KeyStroke(key="")` and rendered `gui.tap_key("")`, refused at
  replay everywhere, or with a modifier held `gui.send_keys("^({})")`, which
  raises outright. The normalizer now renders a comment saying a key was
  observed there and is not reproduced. A keypad digit still types, because
  it arrives with no name but with its character.

- **A finished recording was lost when its output path could not be
  written.** Neither the script nor the session path was touched until the
  emit step at the very end, and only a missing directory got a clean
  message — a read-only mount, a full disk or a quota surfaced as a
  `PermissionError` traceback with every captured event already gone.
  `--save-session`, the one the docs tell everyone to pass, was the likeliest
  to be aimed at a share that could not take it. Both paths are now checked
  before anything is captured, as a one-line refusal beside the trim's.

- **A regenerated script's header named the recorder that recorded it, not
  the one that wrote the file.** The line exists, by its own comment, to
  answer "which recorder wrote them" when a script has a bug in its own
  shape — and it was built from the capture-time environment, so every
  regenerate misattributed itself, possibly by several output changes.
  `Recorder:` is now the running version; the capture-time one keeps its own
  `Recorded by:` line whenever it differs, beside the other facts that
  describe the recording rather than the file.

- **`--regenerate --recorded-motion` was refused, and the spelling that
  worked was a capture flag.** `motion = "recorded"` was validated against
  `record_motion` at construction, which describes a capture a regenerate is
  not doing and whose recording may already have performed it — so the
  combination recipes.md recommends was rejected, and the way through was to
  pass `--record-motion` to a run that captures nothing. The check now runs
  on the record path only; a regenerate asks the recording instead and notes
  when it holds no motion to render.

- **`--backend wayland` without the `[wayland]` extra reported a permissions
  problem.** `available()` caught the capture error and returned a bare
  False, which threw away the distinction, and the caller supplied the
  permissions sentence for both causes — so a user who had installed the
  package without its extra was told to grant machine-wide read access to
  every input device, the most security-sensitive step in this tool, when
  the fix was one pip command needing no privilege. There is now an
  `unavailable_reason()`, as win32 and macos both have.

- **`--sensitive` withheld the value from the script and then echoed it to
  the terminal.** `announce_checks` prints each check as it is recorded
  through the same `describe_assertion`, which reads the event's own flag and
  nothing else -- so a run declared secret wholesale still printed the
  expected text in clear on the console, in the one place a reader is
  certainly looking at that moment. The flag now means the same thing in both
  outputs.

### Fixed (documentation)

- **The headline sample showed two calls the generator has never written.**
  `README.md` and `docs/getting-started.md` both presented
  `gui.wait_for_window(...)` and `gui.activate_window(...)` as the output of
  a recording. A window wait renders as `expect_window` -- the raising
  sibling, because a replay that reaches the wait already knows the window
  opens -- and a deliberate window switch as `focus_window`, which waits for
  the window to settle, asks more than once and confirms the request was
  honored. Both documented calls exist in pyguitest, so nothing failed at
  replay and no check caught it; the reader comparing the page against their
  own first recording is who it fails. The same samples also imported `Role`
  without using it and were one capability short of the `require()` block the
  generator emits. `tests/test_docs.py` now reads the window-call family out
  of a real generated script, so a sample presented as generated output has
  to be output the generator produces.

### Fixed (from the CodeRabbit round on this change set)

- **`--sensitive` redacted the check's value but not the comment beside
  it.** `describe_assertion` reads the event's own `sensitive` flag and
  nothing else, which is right for the live console and wrong once
  `options.sensitive` makes a run secret the normalizer did not mark — so
  the call came out as `SECRET_1` while the `# Check:` line above it printed
  the expected text in clear. A leak inside the redaction, in the output a
  reader scans first.

- **`kscreen` was requested for X11 recordings too.** `_screen_info_members`
  reads the *ambient* compositor, so an `xrecord` recording of a private X
  display on a KWin box asked for a member the display's scoped environment
  may not be able to build — and a named backend that cannot build takes the
  whole composition down to one member, costing the recording its element
  context. It is gated on a native-Wayland recording now, which is the only
  path that consumes the scale.

- **A recording with both context settings off said nothing about scale.**
  No session is opened in that configuration, so nothing can report a scale
  factor — but the coordinates still go into the script, and under
  `locators = "absolute"` they are all a replay has. It notes that now
  instead of returning silently.

- **A regenerate was refused for an unwritable session path it never
  writes.** `_regenerate` passes `save_session=False`, so checking
  `session_file` there rejected a run whose script destination was fine.
  That check is now scoped to the capture path.

- **The unnamed-key branch skipped the action-boundary bookkeeping.** An
  unnamed key is still a real keypress: it bounds a preceding click's effect
  window and marks a held button as keyed, and returning ahead of that let
  the effect pass attribute a selection the key caused to the click before
  it.

- **The ScreenCast cursor position is no longer divided by the scale.** That
  conversion is right for the tracked position, which is built from DRM
  physical pixels, but the cursor source reports `spa_meta_cursor.position`
  in its stream's own space and nothing has established whether that space
  is physical or logical. Halving an already-logical position would break a
  correct answer, so the assumption is not made in either direction until
  the space is measured.

### Fixed (from the review round on this change set)

- **A script holding an unnamed key ran past the line limit.** The comment
  the normalizer now writes for a key it cannot name is longer than a
  generated line is allowed to be, and `_emit_comment` appended it directly
  instead of through `_comment` — the wrapper that exists because a comment
  is opaque to `ruff format`, so an unwrapped one is the only thing in a
  generated file that can exceed the limit. Every script with such a key
  carried one over-long line.

- **An output path that could be written was refused before capture.** The
  new preflight rejected an existing file whose own mode was read-only, but
  both writers create a temporary file in the directory and rename it into
  place — which needs nothing at all on the target — so `--output` aimed at
  a mode-0444 file in a writable directory aborted a run that would have
  written perfectly well. The check also asked about the wrong directory for
  a symlinked target, the one case it was most needed for: both writers
  resolve the path first, because `os.replace` replaces the link, so a link
  into a read-only mount passed the preflight and then failed with the whole
  interaction already recorded.

- **`--sensitive` claimed a password field that was not one.** The flag is
  the caller declaring every typed run secret, not the accessibility tree
  reporting a password field, and the comment beside a withheld run said
  "this went into a password field" either way — sending a reader to look
  for a field that does not exist. The wording now names the flag that
  withheld it, as the event-level note already did.

- **A capture with `--exclude-window` reported excluding nothing.** The
  events are dropped as they arrive, so the second pass at emit time can
  never remove any and the count was always zero — printed immediately
  beside the recorder's own note saying how many events *were* withheld, it
  read as the flag having done nothing. An explicit trim still reports its
  zero, which is the answer to a `--from` or `--drop` that did not match
  what the user expected.

- **Part of X11's dead-key block was left to libxkbcommon.** The guard that
  keeps a dead key from carrying text stopped at the end of the diacritics,
  but the block is not contiguous: the universal syllable-entry vowels and
  the German T3 additions sit above it and were unguarded, against the
  guard's own stated intent.

- **A recording holding no motion was told to pass a flag it was already
  holding.** The note that explains why `motion = "recorded"` has no route
  to render advised `--record-motion` unconditionally, including to the run
  that recorded no pointer movement *with* that flag — an interaction of
  clicks on already-hovered controls — leaving no next step. The remedy is
  named from the run.

- **A library caller got the motion refusal the command line gets.** Moving
  the check off `Settings.__post_init__` — so that `--regenerate
  --recorded-motion`, the combination recipes.md recommends, stops being
  refused at construction — left it asked from `main()` alone, and `Recorder`
  is public API: building one directly with a rendered-motion setting and no
  `record_motion` was accepted and produced a script of silent teleports,
  the outcome the check exists to prevent. `Recorder.start()` asks it now,
  the one layer that knows a capture is beginning and that a regenerate never
  reaches; the command line keeps its earlier call, which still refuses
  before a session is opened.

- **An elapsed reminder could print into the run summary.** Signalling the
  reminder thread cannot stop a tick that has already left its wait, so a
  recording stopped at that instant interleaved "still recording" into the
  summary printed just after it, which the function's own docstring says
  cannot happen. It is now joined, bounded.

### Fixed (documentation, same round)

- **The README still named the previous pyguitest release as the floor.**
  The version this output is verified against moved with the pin, and two
  statements did not — one of them quoting a requirement line that no longer
  exists. The generated-floor guard only matches the "or newer" phrasing, so
  it caught neither.

- **Four more pages still presented `wait_for_window`/`activate_window` as
  generated output** — the same stale-call drift this change set fixed in the
  README and getting-started. The new guard reads only `gui.`-prefixed calls
  out of a real script and does not cover `docs/developers/architecture.md`
  at all, so none of them were caught.

### Added

- **The keypad, Clear and the ISO section key are named on macOS.** The
  table had no keypad at all, so `_key` reported an empty keysym for every
  one of them — and `_typed` correctly refuses the `\r` keypad Enter sends
  as text, so both fields came out empty and the normalizer had nothing to
  name the press by (see the unnamed-key fix above). Measured on macOS
  15.8.1 through `UCKeyTranslate` against the live layout rather than copied
  from `Events.h`: every code produces exactly the character its name claims
  ('0'–'9', '.', '*', '+', '/', '-', '=', ETX for `KP_Enter`, '§' for
  `section`). Each name round-trips back to its own keycode through
  pyguitest's own table, which gained the same entries. The four JIS keys
  stay out: the same probe shows a non-JIS layout gives them no character,
  so there is no reading from this keyboard that would justify them.

- **A scaled Wayland desktop recorded coordinates in the wrong space, and
  only the top-left corner of the screen mapped into the right one.** The
  evdev backend works in DRM *physical* pixels; both consumers of its
  coordinates work in the compositor's *logical* ones — the resolver
  hit-tests them with `session.window_at`, and a generated script replays
  them through pyguitest, whose own injection is logical. Measured end to
  end on a Fedora 44 KWin session at 200%: asked to move the pointer to
  logical (100, 100), capture observed physical (200, 200) — exactly the
  scale factor apart. Unconverted, a click in the middle of the screen
  resolved as if it were in the far corner, and anything in the lower-right
  three quarters resolved to nothing at all. The whole test fleet is 1x,
  which is why this had never shown up.

  `set_scale` now tells the backend the factor and `_stamp` converts on the
  way out, leaving the tracking itself physical because that is the space
  the devices, the DRM mode, `_scale_abs` and the delta clamp all work in.
  `Recorder.start` supplies the factor between opening its session and
  starting capture, since it is the one object holding both — the same shape
  as pyguitest's `_wire_atspi_window_geometry`. On the same live session the
  three injected points came back 1:1 across the whole screen, and at scale
  1 nothing changed and nothing was said.

  Two cases it refuses rather than guesses, each with a note: a session that
  reports no screen information at all (so a scaled desktop cannot be
  detected), and a desktop mixing factors across outputs, which needs
  per-output arithmetic that `Screen` carries no positions for. KDE used to
  be the first of those — `kdotool+atspi` has no `SCREEN_INFO` provider —
  which is why this round also asks for pyguitest 0.30.0's `kscreen` member
  there.

- **`drm_screen_size()` answered None on a desktop that had a perfectly
  ordinary screen, and None is not harmless here.** It accepted only a
  connector whose sysfs `enabled` flag says so, and on a Fedora 44 KWin box
  running VMware's SVGA II adapter (`vmwgfx`) *every* connector reports
  `enabled = disabled` — including the one driving the display, whose
  `modes` correctly reads `1280x800` and agrees with `kscreen-doctor`.
  Everything positional is guarded on that answer: `_scale_abs` leaves an
  absolute device's raw absinfo values unscaled, `_flush` skips the delta
  track entirely, and the screen-centre seed cannot engage — so `_stamp()`
  answered (0, 0) for every click, scroll and keystroke on that box, which
  is precisely the symptom the seed was added to remove. There is now a
  three passes ordered by how far each signal can be trusted: `enabled` plus
  a mode, then `status = connected` plus a mode, then any connector with a
  mode at all — because answering None is the actively harmful outcome.

  The ordering was earned rather than assumed. A first attempt put
  "any connector with a mode" second, on the strength of "a disconnected
  connector's `modes` file is empty"; Fedora 19 disproves that, publishing
  `640x480` on all eight of its `Virtual-*` connectors while only one is
  enabled, so a mode-only rule is right there by sort order alone. `status`
  is the far narrower signal and goes ahead of it: measured on Debian 13 and
  Omarchy, it tracks reality exactly. The strict first pass is unchanged, and
  five live boxes answer through it — Debian 13, Omarchy on vboxvideo,
  Pop!_OS/COSMIC, Ubuntu and a second vmwgfx box — so every path has
  evidence behind it.

- **A recording says how long it has been running, while it is running.**
  Two reminders on stderr, then one every five minutes, each naming the stop
  gesture and `--regenerate <session> --to <seconds>`; and the summary now
  reports the recorded span beside the event count. The measured case this
  answers is eight minutes left open that swallowed an unrelated editor
  window and the text typed into it, after which nothing said the recording
  had covered eight minutes rather than the twenty seconds intended.

### Changed

- **Profile and floor move to pyguitest 0.30.0**, as a pairing step rather
  than for new emitted API — nothing here renders a call that release
  introduced. It does change what one emitted construct does, which is what
  a floor is for: an AltGr chord, spelled `&(…)`, used to type a literal
  ampersand into the application on macOS, because `macquartz` had no entry
  for the sigil and the character fell through to the literal path. 0.30.0
  refuses it. A script generated here and replayed under 0.29.0 on a Mac
  does the wrong thing silently where this floor does it loudly. Profile
  `pyguitest-0.30`, floor and pin 0.30.0; CI's `pyguitest-floor` job stays
  red until that release is on PyPI — release pyguitest first, as ever.

## [0.22.0] — 2026-11-25

**The profile and floor move to pyguitest 0.29.0, and this time the step is
load-bearing: the generator renders three roles that release introduced.**
`Role.POPUP_MENU` is Qt's spelling for an opened menu — GTK publishes
`menu`, Qt publishes `popup menu`, submenus included, so a recording that
navigated a Qt menu named a role this generator could only spell as a raw
string before. `Role.MENU_BAR` and `Role.TOOL_TIP` are the two strings
every backend already produced that finally gained constants over there.
All three are elements a recording really resolves — a submenu walked, a
menu bar clicked, a tooltip under a hovered pointer — and `validate()`
checks each rendered constant against the installed pyguitest, which is
exactly why the floor must carry the release that has them.

The same pyguitest release also makes recordings *made on Windows* more
portable with no change here: a static caption there now reads `label`
rather than `text` (matching every other backend), dialogs — including
WPF and WinForms modals with owners — read `dialog`, checkable WPF menu
items read `check menu item`, and macOS switches read `switch`. The
resolver names whatever the platform reports and every one of those
constants was already rendered, so generated scripts simply come out with
the cross-platform spelling now. Profile `pyguitest-0.29`, floor and pin
0.29.0; CI's `pyguitest-floor` job stays red until that release is on
PyPI — release pyguitest first, as ever.

## [0.21.1] — 2026-11-24

A patch, from a cross-platform review of both repositories. Nothing about
what a generated script *does*: two recordings that were honest about a
limitation in the file and silent about it where somebody could still act on
it. The profile and floor follow pyguitest 0.28.0 as a pairing step -- the
header names the line the output is checked against, and the floor must lie
on it; nothing emitted here is new API over there.

### Fixed

- **A recording whose pointer position is a guess says so, while it is being
  made.** The evdev backend reads exact coordinates from an absolute device (a
  tablet, a VM's integration pointer) and the true cursor from the
  `screencast_cursor` opt-in, but a bare relative mouse has only deltas: its
  position is tracked from a screen-centre seed whose offset from the real
  cursor never self-corrects, so a click can be attributed to the wrong window
  entirely. The module docstring and `docs/getting-started.md` have always said
  so; the recording itself did not, and that is the one place it can be read
  by somebody who still has the option of plugging in a tablet or granting the
  cursor stream. `start` now notes it once, the moment it commits to the
  tracked seed with neither corrective available, and the CLI prints it before
  "Recording." like every other opening note. A touchpad counts as tracked
  (its ABS axes are pad-local, so it is stamped like a relative mouse); a
  keyboard-only device list does not, having no click for a seed to mis-stamp;
  and a relative mouse sitting *beside* an absolute device does not either,
  because one shared position serves every device and the absolute one
  re-stamps it *while it is reporting events*. That last row is the one a
  live run on Debian and Pop!_OS corrected: both present a PS/2 mouse next to
  a VirtualBox tablet, the first cut asked the question per device, and the
  note went onto recordings whose coordinates were exact. A warning that
  appears on every recording a machine makes is worse than no warning. The
  residual is stated, not hidden: a tablet that stays idle while only the
  mouse is used sends no corrective event, so that session stays silent and
  its track can drift -- the note is raised at `start`, to be read while
  plugging something in or granting the cursor stream is still an option, and
  a present absolute device is the honest signal there.
- **A set `screencast_cursor` that delivers no position still gets the
  warning.** Enabling the cursor stream suppressed the pointer-confidence
  note outright, but a helper that cannot spawn, a denied portal, or a stream
  that never delivers all leave every position on the same screen-centre
  track the note exists for -- and configuring the source must not be what
  silences it. A spawn failure is caught at `start`; the rest is only known
  once the recording is over, so `stop` raises the note when the source
  stamped no position and no absolute device stood in for it. A stream that
  delivered and then died mid-recording stays silent, its early positions
  having corrected the track.
- **The XWayland note names the way out of XWayland.** `auto` prefers XRecord
  wherever an X server answers, which on a Wayland desktop with XWayland means
  the narrower capture path -- and the recording already warned that native
  Wayland clients are invisible to it. It did not say what to do instead, so
  the note now carries `--backend wayland` verbatim rather than leaving a
  reader to find it.
- The session file's owner-only mode is pinned by a test of its own. It came
  from `mkstemp` and was covered only against the generated script's mode, so
  both widening together would still have agreed -- and this is the
  credential-bearing half of the pair, holding the unredacted raw stream.

### Added

- **A generated script says how much of itself aims at elements.** The notes
  now carry one line -- of so many clicks, drags and scrolls, how many named
  an element, how many carry a window-relative point and how many a screen
  coordinate -- with what each kind does not survive, and the recorded screen
  geometry where any of them is a screen coordinate. Every one of those
  fallbacks already explained *itself*, inline, at the call it affected; what
  no comment carried was the proportion, which is the thing that decides
  whether the file survives the application being laid out differently, and
  it was available only to somebody willing to count the calls by hand.
  Counted once per action rather than once per coordinate: a drag renders two
  endpoints and a route of several more, and counting those would report a
  file as mostly-coordinates on the strength of one gesture -- and the one
  count is classified by the gesture's weakest point, because an end that
  landed on the desktop or a route that crossed a frame pins the drag to the
  screen whatever its start survives. Travel is not in it either -- a motion
  run is how the pointer got somewhere, not something it did -- and neither
  is a click that was consumed without anything reaching the file (the
  action route refusing an element that offers no action, a disclosure pair
  that cancels out): the summary describes the calls the file holds. A note
  and not a warning, so `--no-header` drops it with the rest of the notes; a
  script with no pointer action in it gets no line at all.

## [0.21.0] — 2026-11-21

A minor, for `event_delay`: new command-line and configuration surface, plus
a new field on a recorded run of typing (`TextInput.prior_text`, optional, so
every older session still loads and regenerates). The pyguitest floor rises
to 0.27.0: a window-opening click is now replayed as `click(via="pointer")`,
and the route keyword only *routes* -- rather than silently doing nothing on
an AT-SPI desktop -- as of that release (its pointer-ordering and macOS
dialog-role fixes, see below).

What the release is actually about is the whole generated artifact: what a
script *does* when it replays, rather than whether it renders. Four of the
fixes are a script that validates clean and does something other than what
was recorded -- the failure class this repository works hardest to avoid --
and three of those were reproduced live on a real GTK application, one of
them with the fix switched off on the same desktop to watch the defect
happen, before being fixed.

### Fixed

- **The click that dismisses a modal dialog is no longer recorded as a click
  on whatever the dialog was covering.** Known, reproduced and left open since
  2026-09-23, and the most serious thing in `docs/developers/status.md`:
  recording "click `Confirm`, then click `OK` in the dialog it raises"
  produced a script that validated clean, ran clean and opened the dialog
  twice without ever dismissing it. The cause is structural rather than lag --
  a click that dismisses a window is always consumed *after* that window has
  gone, so there is no dialog left in the accessible tree to resolve against
  and the hit test answers with the parent's own control at the same point,
  which the window list then agrees with. The resolver now remembers the
  transient toplevels (`dialog`, `alert`, `file chooser`) it has seen over a
  point, with their rectangles, for a couple of seconds, and refuses to name
  an element from a *persistent* window underneath one of them. Refusing is
  the whole fix: the coordinate the click falls back to is relative to the
  parent, the dialog opens in the same place, so the refused click dismisses
  the dialog where the confidently-named one did not. Measured on a real GTK
  modal on a private X server, with and without the change: without it the
  dismissing click came out as `check box 'Enabled'` -- a control in the
  parent window that a generated script would have *toggled*. Costs no window
  list on the ordinary path: a dialog the pointer is already inside is
  remembered from the window rectangle the resolver has in hand, and the one
  lookup happens only on the mismatch that reveals a dialog nobody had seen.

  **Recognised by window class as well as by role, which is what makes it
  work on Windows.** `dialog`, `alert` and `file chooser` are an at-spi
  vocabulary: measured on Windows 11, a `MessageBoxW` modal and an ordinary
  application window *both* publish accessible role `window`, so the role
  cannot tell them apart there at all. The window class can -- `#32770` for a
  standard dialog against the application's own for its frame -- and
  `Window.app_id` carries the class on that platform, the same field the
  frame-host check already reads. So a transient toplevel is recognised by
  either signal, and a click into a dialog that is *still there* is kept by
  either one. What neither signal marks is a framework that builds its own
  toplevel (WPF, WinUI); UI Automation's `IsDialog` property is what would
  answer for those, and pyguitest does not expose it. On macOS the measurement
  says the memory cannot fire at all -- a dialog there publishes role
  `window`, an empty window title and the owning process as its app id -- so
  this is an at-spi and standard-Win32 fix, and `docs/developers/status.md`
  records what each of the three bridges answered.

  The race is also one the recorder can *win*: on Debian 13/GNOME the same
  interaction resolved correctly both with the fix and with it stubbed out,
  because press 2 was consumed before GTK had destroyed the dialog. This is
  the safety net for the losing case, and it costs nothing in the winning one.

  Two holes the first cut left are closed with it. A dialog dismissed over
  *another dialog* is refused too: only the same still-open dialog is exempt
  from the memory rather than every dialog-rooted element, so dismissing the
  inner one of a nested pair no longer names the outer dialog's button. And
  on native Wayland the effect/focus fallbacks do not run for this refusal:
  after a dismissal the parent's focus is the very button the dialog was
  covering, so they would have handed back exactly the name the memory had
  just refused -- an ordinary coordinate miss keeps both fallbacks.

  A third hole: the memory is kept by how long since it was last *seen*, and
  nothing re-sees it while a person just reads it -- a hover is not a press,
  so it never refreshes the clock on its own. A dialog read for longer than
  the two-second timeout, still open, used to lose its protection exactly
  when someone finally dismissed it. An entry past the timeout is no longer
  dropped on elapsed time alone: it is kept, and its clock reset, for as long
  as the window list still carries that dialog open, and the window-list call
  this costs is paid only for an entry already past the timeout -- so the
  ordinary click, nothing expiring, remains free of it. A dialog actually
  closed (by `Escape`, say, where nothing else here would have noticed)
  expires exactly as before.

- **A click that opens a window is emitted through the pointer, which is what
  lets the script that follows it work at all.** Replaying a generated script
  against the GTK probe window on Debian 13/GNOME: `button("Confirm").click()`
  opened the modal through the accessible action, and then *nothing else in
  that application answered an action* — `button("OK", within=…).click()` left
  the dialog open, still open ten seconds later, and the script exited 0
  having not dismissed it. The cause is the one `docs/troubleshooting.md`
  names: a GTK dialog runs its own nested loop inside the handler of the
  action that opened it, so the at-spi bridge in that process never returns
  from that call and every later action waits behind it. The recording already
  knows which click that was — the analyzer put a `wait_for_window` after it —
  so that one click is now rendered `click(via="pointer")`, with the
  capabilities it needs added to the preamble so a desktop that cannot do it
  says so on line one. Measured after the change: the same two clicks dismiss
  the dialog, and the replay ends with the window list clean. Only the opener
  changes, and only under `click_via = "auto"`: a caller who pinned a route
  gets the route they pinned.

- **The dialog memory works on macOS, which needed a fix on each side.** Two
  things stopped it. pyguitest reported every Mac modal as a plain `window` —
  `AXDialog`/`AXSystemDialog` arrive as a *subrole*, not a role, so the map
  never matched them; that is fixed in pyguitest 0.27.0, and with an older one
  installed a Mac dialog is still a `window` and the memory simply does not
  fire, exactly as before. And this side required the element's toplevel name
  to equal the window's title, while a Mac dialog's window-list entry carries
  an **empty** title — measured on 15.8.1, where the element's own toplevel is
  `('dialog', 'alert')` and the window's title is `''`. Only a real
  *disagreement* stops the memory now; a window that publishes no title says
  nothing either way, which is the rule `_other_toplevel_of` already followed
  from the other side. Verified live on macOS: the dialog is remembered, and
  the click that dismisses it is refused rather than attributed to the window
  underneath.

- **Typing into a field that already held text is emitted as keystrokes, not
  as a whole-value replacement.** `Element.set_text` and a run of typing are
  the same act only for a field that was empty: they both leave it holding
  exactly what was typed. For a field with something in it they are not, and
  the script was the wrong one -- a recording of adding a word to a sentence
  replayed as a field holding the word alone, from a public API, with perfect
  syntax. A run now carries what the field held when it opened
  (`TextInput.prior_text`, read once per run and never for a sensitive one,
  where reading the field would carry the secret into the recording by the
  other hand), and a run into a field that was not empty is emitted as
  `gui.type_text(...)` at the caret the click before it placed -- so that
  click also keeps its coordinate, since neither `focus()` nor a named
  `click()` can aim at a position *within* the text. An empty field is
  unchanged, which is the rendering five platforms' live runs measured.
  Live-measured on a real GTK entry: typing `hello` into the empty field
  still renders `set_text("hello")`, and typing `xy` at the end of it renders
  `gui.type_text("xy")`, leaving `helloxy` where `set_text("xy")` would have
  left `xy`. A recording made before this field existed, or on a desktop whose
  bridge will not give the text up, renders exactly as it did. Under
  `click_via = "action"` the caret click stays on the ladder instead of
  falling to a coordinate: that route must not inject a pointer, so `focus()`
  puts the typing into the right field and where in the text the caret lands
  is the fidelity the route trades away.

- **A generated script paces its own input.** `Session`'s `event_delay`
  defaults to `0.0` and pyguitest's own `connect()` says a script driving real
  input should usually override it -- which is what every script generated
  here is, and none of them did. Two measured failures, both silent: a click
  that arrives before the pointer move in front of it has been processed is
  simply dropped (pyguitest's `connect()`: found on two driver scripts that
  "ran for a long time looking fine because nothing checked that each click
  actually landed", and `event_delay=0.15` turned a high silent-miss rate into
  a clean run), and `send_keys("7*6~")` losing its trailing Enter against a
  widget that updates off the main loop (pyguitest's `docs/validation.md`).
  The generated `connect()` now names 0.15 where the script synthesises
  pointer or key input and nothing where it does not -- a named element's
  `click()`, `focus()` or an `expect_*` charges no event delay at all, so a
  fully semantic script is unchanged. `motion = "verbatim"` is also left
  unpaced by default -- its waits replay the recorded interval after every
  event, and the delay is charged on top of each of them, in the one mode
  that exists to preserve recorded timing. `event_delay` is a setting and
  `--event-delay` a flag; `0` asks for pyguitest's unpaced default
  deliberately rather than inheriting it, an explicit value is written under
  every mode, and a non-numeric one in the TOML (a quoted `"0.3"`) is a
  `ConfigError` with the normal exit-2 diagnostic rather than a traceback.

- **A script with no check in it says so.** The README has always explained
  that actions alone are not a test -- a script can click Save, exit 0, and
  prove nothing about whether anything was saved -- and the generated file
  never mentioned it. It now opens its notes with a warning naming the check
  key, for any recording whose checks produced no `expect_*` call at all.
  Counted by calls rendered rather than by `Assertion` events, because five
  paths record a check and emit nothing: a `text`, `checked` or `showing`
  check whose element could not be named, a `window` check on a window with
  no title, the `nothing` check the recorder writes when a check was asked for
  over something unidentifiable, and a check from a later version of this
  package. Each of those already warned on its own; each also leaves the
  script verifying nothing.

- **The toplevel check stops at the nearest toplevel an element names.** It
  walked past one that *matched* the window under the point and refused on an
  outer one that did not, so on a toolkit that nests a dialog under its parent
  frame -- Qt and KDE, where toplevels need not be the siblings GTK makes them
  -- every correctly resolved dialog element was rejected by its own parent's
  name. Only a real disagreement should reject, which is the rule everywhere
  else in that class.

- **The warning about text that went somewhere unnameable is no longer
  attached to a field that was named.** It fired for every run that reached
  `type_text`, which now includes a run at a caret and has always included
  every run under `--absolute-coordinates`. A false claim there is worse than
  none: what it exists to make a reader do is check the file for a secret the
  recorder could not have known about.

### Added

- **`event_delay` / `--event-delay`**: the pause the generated session takes
  after each synthesised pointer and key event. See the fix above for what the
  default answers; a number pins it, and `0` asks for an unpaced session.

- **A FreeBSD job in CI, nightly.** `pyproject.toml` has claimed the platform
  since the live GhostBSD recording and replay, and nothing in CI ran on it --
  while `windows` and `macos` both existed on precisely that reasoning. GitHub
  has no BSD runners, so the job boots a FreeBSD VM under QEMU on an ubuntu
  one and runs the suite there, nightly and on dispatch rather than per push,
  since the boot costs minutes before a single test runs. The sibling
  pyguitest repository's own FreeBSD job tests that package, not this one, so
  it cannot see a Linux-only assumption made here.

### Changed

- **`backends/macos.py`'s module docstring says what has now been run.** It
  still opened with "what has *not*: a recording session against a live
  desktop, and the Unicode string `CGEventKeyboardGetUnicodeString` is
  supposed to hand back" -- both of which `docs/developers/status.md` records
  as measured, one of them the source of the special-key fix in 0.6.0. It now
  names both live runs and keeps the qualification that still holds: every
  event in them was posted, by a separate process, because a tap skips the
  events of the process that installed it, so provenance and modifier-flag
  order are posted-event measurements.

## [0.20.1] — 2026-11-17

### Fixed

- **A native-Wayland click on GNOME is named by its element, not left on a
  coordinate.** Two faults kept the extension's help off the table. The
  compositor window tier was asked for as `windows`, pyguitest's socket/CLI
  group, which does not cover Mutter — whose tier is the GNOME Shell
  extension, a backend named in its own right — so on GNOME the context
  session fell back to one half or the other and lost the window geometry that
  places AT-SPI's window-relative rectangles; the recorder now names
  `gnomeshell` directly there. And even with that geometry wired, the
  coordinate→element lookup was refused on Wayland; it is now scoped to the
  clicked window's process (pyguitest's new `element_at(pid=…)`), which is what
  lets it answer. A GNOME recording now generates `gui.button("Add").click()`,
  `.select()` for a list row or tab, and a named `set_text` — the same script
  an X11 recording of the same session produces, where before every line was a
  bare coordinate. Compositors whose window backend publishes no pid (KWin's
  kdotool, COSMIC's toplevel-info) keep naming selections through the effect
  log as before.

- **A native-Wayland selection is attributed to its click again, through the
  whole pipeline.** 0.20.0 fixed the *generator* to emit `.select()` for a
  selectable control, but a live KWin/Qt recording never reached it: three
  faults in the AT-SPI effect fusion. The window-title walk returned `''`
  because KWin publishes the title-bearing toplevel as `filler`, not `frame`,
  so every effect carried an empty toplevel and matched no click; `nearest`
  returned the *earliest* effect, which is the focus one (not selectable), so
  a matched row still came out a `.click()`; and the live fuse waits for the
  effect during capture, but the press-to-selection-effect latency on a loaded
  Wayland session is large and variable (measured 0.4-1.3s) -- too long for any
  bounded wait that must not stall every button click. Resolved by keeping the
  live wait modest and adding a **post-capture attribution pass**
  (`attribute_effect_final`, run once from `Recorder.run` when the whole effect
  log is in hand), scoped to selection effects so a late unrelated focus is not
  borrowed. Live-validated on KDE Plasma 6 / KWin: a recorded list-item click
  now generates `gui.element(role=Role.LIST_ITEM, name=...).select()`.

- **The post-capture attribution pass stops at the next input action, and
  can upgrade a click the live path named from a focus effect.** Two holes
  in the pass above, found in review. Its match window is wide on purpose
  (2.5s, to cover a slow session), but it had no other bound: a plain button
  clicked at *t* and a row clicked at *t*+0.6 whose selection landed at
  *t*+0.9 handed the row's selection to the *button* click, which came out
  a `.select()` on the row -- a wrong line that validates clean. Each
  deferred click now closes at the press of the next click, drag or
  non-modifier key (a scroll, a lone modifier or the check chord cannot
  select anything, so they do not close it; the second press of a double
  click merges into the first and does not either), and the last click of
  a recording keeps the full span. And a click the live path *had* named
  -- from a row's focus effect, read in the few milliseconds before its
  selection effect was logged -- was skipped by the pass because it already
  had an element, so it kept the `.click()` the generator falls back to
  where `.select()` belonged; such a click is now offered to the pass too,
  which may only mark it selectable when the selection is that same
  widget's (name and role), never rename it.

- **The bound above holds through a held button, and a live effect name it
  disproves is withdrawn.** Three more holes in the attribution pass, found
  in review. A key pressed *while the button was still down* bounded
  nothing: the click is only known at its release, after the key has gone
  by, so a press-Down-Down-release sequence on a list left the button
  click's span open to the next action and the rows the keys selected were
  read as the click's. The first non-modifier key during the hold is now
  kept on the press and becomes the click's bound when it is queued. The
  *live* path had the same blind spot from the other side: it names a press
  from an effect that fires within its window, which it reads before the
  next input is known, so a button clicked and a row selected by a key 0.3s
  later came out as `.select()` on the row — the effect had fired after the
  next input, and belonged to it. The resolver now remembers which effect
  it named each press from, and when the normalizer learns the bound it asks
  whether that name stands; one that fired at or after the bound is
  withdrawn, the click is offered to the pass over its own span instead,
  and if nothing there is its it goes back to a coordinate with the reason
  written beside it. And every deferred click was held to the *end* of the
  recording before attribution, while the effect log is a ring that keeps
  only the most recent effects: a long session evicted the evidence for its
  early clicks before anyone looked, and the clicks that should have been
  named came out coordinates. A click is now attributed the moment the
  next action closes its span, when its evidence is in hand; only the
  trailing click waits for the final pass, so the ring is a memory bound,
  not an attribution window.

- **`scripts/macos-live-capture-check.py` judges the generated script by
  its content, not its quoting, and a run the watchdog had to end is a
  failure.** The generator renders strings through `ast.unparse` (single
  quotes) and only re-formats with `ruff` when it is installed, so on a Mac
  without the dev dependency the check searched for `name="..."` in a
  script that spelled `name='...'` and reported "not named" for controls it
  had named. Quotes are folded before the search. And when the recorder did
  not stop on the two-Escape chord, the 90-second watchdog stopped it and
  the run then passed on the recording it had — hiding exactly the
  stop-chord failure a live check exists to catch; it is now reported and
  fails the run. The chord's success is read from capture's own
  recognition rather than from the watchdog having stayed quiet: a Ctrl-C
  during the run gives `Recorder.run()` a complete recording rather than an
  exception, so the watchdog never fires, and the check printed "the
  recorder stopped on the two Escapes" about a chord nothing had seen --
  and could still answer OK. A run that ended any other way is now named
  and fails as a capture problem.

- **A press that only *looks* like a double click no longer loses its
  bound.** Whether a press merges into the one before it is predicted at the
  press — button, interval, distance — and the prediction can be wrong: a
  press held past the double-click window, or whose click an intervening
  action flushes, never merges after all. The prediction threw the bound
  away, so a press at 1.10 that looked mergeable and a key at 1.25 that
  ruled it out left the first click bounded at the *key* — and a row the
  second press selected at 1.15 came out as the first click's `.select()`.
  The stamp is held as provisional now, applied by whichever settle comes
  first and discarded only when the merge actually happens.
- **A merged press keeps its own typing fallback.** The second press of a
  double click supplies the last-clicked target while the merged click still
  holds the first press's, so a correction to that click — a late upgrade of
  the first press's element — was written over it: typing went to the first
  press's element instead of the one five pixels away that the second press
  actually hit. A fallback that did not come from the click's own target is
  no longer tied to it.
- **A button press bounds the clicks already queued, not just the ones
  still held.** A press was recorded on every *held* button, which is what
  an overlapping release needs — but a click that had already been queued
  at its own release was left to the next key or the next release to bound.
  Click, press a second button, then press a key while that button is still
  down, and the first click's span ran past the second button's press: a
  row that second button selected could be handed to the first click. A
  press now closes the queue as well, except for the second press of a
  double click, which merges into the first and bounds nothing — predicted
  at the press from the same button, interval and distance the release
  reads.
- **A new click keeps its own typing fallback.** The last-clicked text
  field is what names a run of typing where no per-widget focus is
  published, and the new click claimed it *before* the previous click was
  settled — so a correction written into the fallback by that settlement
  overwrote the new click's own target, and the typing that followed went
  to the pointer, or to the previous click's element, instead of the field
  just clicked. The fallback and its owner are assigned together after the
  settle.
- **A revoked name still consumes its selection record.** The resolver
  keeps one record per named press for each of the two settle questions,
  and a question never asked is a record never consumed: a click whose name
  the bound revoked short-circuited the selection check, leaving that
  press's selection stamp in the resolver's map for the rest of the
  recording. Both questions are asked now, whatever the first answers.
- **A click's effect span is bounded in press order, even with two buttons
  held at once.** The bound comes from the next click's press, read at its
  release, which assumes releases arrive in the order the presses did.
  Press left at 10.0, press right at 10.2 and lift the right one first and
  they do not: the right click was queued first, then bounded at 10.0 by
  the left one's release -- an empty span, which cost it the selection it
  had really caused -- while the left click, bounded by nothing, kept a
  span wide enough to take that selection for itself. A button going down
  now bounds any button already held, the way a key press does, and a
  bound that predates a queued click's own press leaves it waiting for the
  action that really follows it.

- **A selection the bound disproves no longer costs a click the widget it
  did reach.** The effect log folds a widget's selection onto its own
  earlier focus effect -- a row's focus leads its selection by a few
  milliseconds on KWin/Qt -- so a live name could be *this* press's by the
  focus effect while the selection that marked it selectable fired after
  the user's next input, which makes that selection the next input's. A row
  focused by a click and selected by the Down key that followed came out
  `.select()`ed, and a name already marked selectable is one the
  post-capture pass skips, so nothing revisited it. The two halves are now
  held against the bound separately: the widget stays, the claim that it
  was selected goes, and the bounded lookup either proves the selection
  inside the span or leaves a plain click on the right widget -- rather
  than the coordinate that dropping the whole name would leave.

- **A click name the bound withdraws is dropped from the typing fallback
  too.** The last clicked text field is what names a run of typing on a
  desktop that publishes no per-widget focus (GNOME Shell holds FOCUSED on
  its own toplevel), and it was taken when the click was buffered. When the
  bound then disproved that click's live name, the fallback still held the
  old target -- so the typing that started in the very same event, which is
  what delivered the bound, was attributed to the field the settle had just
  rejected. The correction now reaches the fallback while it is still that
  click's.

- **The post-capture lookup excludes an effect stamped at the next input
  itself.** The live gate drops a name whose effect fired at or after the
  next input, strictly; the retry clipped its window to that same bound but
  rode on the log's inclusive upper end, so an effect stamped exactly there
  was admitted and handed back the name the gate had just removed. The log
  takes an exclusive bound now, which is the rule the rest of the
  attribution runs on.

- **A press stamp from another clock no longer holds the consumer thread.**
  The live effect wait runs to the end of the match window, which is an
  absolute stamp on the shared monotonic clock (`when + _EFFECT_WINDOW`).
  A stamp from some other domain -- a capture backend whose rebasing broke,
  a caller passing wall-clock seconds -- put that end as far ahead as the
  two clocks differ, and the wait then lasted the difference rather than
  the length of a window: minutes on a freshly booted machine. The wait is
  capped at one window from now, which no legitimate press can exceed, so
  such a stamp degrades to a coordinate promptly -- as the code already
  claimed it would.

### Changed

- **The pyguitest floor is now 0.26.1, and the `require_version(...)` a
  generated script opens with names it.** This generator emits `Prior` and
  `Next` for Page Up/Down -- from both the evdev and win32 keysym tables --
  and pyguitest refused those two names on macOS until 0.26.1, while
  accepting them on X11, uinput and Windows. So a script recorded on Linux
  or Windows that contained a Page Up raised on a Mac and nowhere else.
  Nothing in the generator's output changes but the opener: it derived its
  version from `PROFILE`, which names the *minor line* the output was
  checked against, so `--require-version` wrote `"0.26"` -- a floor that a
  0.26.0 install on a Mac passed, and then refused the first page key, the
  very failure the opener exists to catch at the first line. A new `FLOOR`
  constant beside `PROFILE` carries the full release; the opener derives
  from it, and the test suite holds it equal to the `pyproject.toml` pin
  and on `PROFILE`'s line. The floor is what makes the emitted script's own
  vocabulary portable, which is what this pin is for.
- **Saving a recording now says what the file holds.** The only thing said
  at the moment the artifact appeared was `Recording saved to X`, and a
  saved recording is sensitive whether or not `--record-raw` was given:
  redaction is applied by the *generator*, so the events in the file carry
  the text that was typed even when the script withheld it. `--record-raw`
  adds the raw stream on top -- the keystrokes as captured, before
  anything looked at them -- and is now named in the notice when it was
  used, and not when it was not. Worded as what the file holds rather than
  as "wrote a password", for the same reason `--no-redact`'s warning is:
  the case that matters most is a password field the accessibility tree
  never published as one, and nothing here knows that happened. Said at
  write time, with the file's mode where the platform has one, matching
  the shape `--no-redact` already used.

### Added

- **`scripts/macos-live-capture-check.py`, the macOS counterpart of the
  X11 and Win32 live-capture checks.** Linux and Windows each had a script
  that records real input through the real capture backend and runs the
  whole pipeline over what came back; macOS had only a *settings* check.
  This one drives `macos_probe_window.py` through a real `CGEventTap` --
  typed text, a click, a toggle, a radio selection -- then generates,
  validates, round-trips and replays the result against a fresh window and
  reads the controls back. Run live on a Sequoia Mac: every one of the four
  effects landed on replay, the recorder's first record-and-replay
  demonstration on macOS. It touches the desktop you are at and needs a
  logged-in Aqua session with the Accessibility grant, like the Win32 one
  needs an interactive session.

## [0.20.0] — 2026-11-13

A minor, for `--backend`: new command-line surface, settable before only
through the configuration file. The pyguitest floor also moves to 0.26.0
and `PROFILE` with it, purely by the pairing discipline -- nothing this
generator emits is new surface there. The rest is a review pass that
reached further back than 0.19.0's own changes -- a macOS timebase bug
present since the backend's first day in 0.10.0, alongside a trim that
could leave the recording it trimmed mutated and a native-Wayland selection
role emitted as the wrong call.

### Added

- **`--backend` selects the capture backend from the command line.** It was
  settable in the configuration file alone, and it is the one capture setting
  a recording driven over SSH cannot do without: a bare login exports neither
  `XDG_SESSION_TYPE` nor `WAYLAND_DISPLAY`, so `auto`'s gate cannot see a
  Wayland session there and refuses rather than falling back to the evdev
  backend -- deliberately, since that backend reads machine-wide input. The
  flag takes `auto`, `xrecord`, `win32`, `macos` or `wayland`, overrides the
  file's `backend` the way every other capture flag overrides its key, and
  refuses an unknown name at parse time.

### Changed

- **The pyguitest floor is now 0.26.0, and `PROFILE` moves with it to
  `pyguitest-0.26`.** A pairing step, not a load-bearing one: pyguitest
  0.26.0 adds `close_window`, `maximize_window`/
  `is_window_maximized`, `drag_element`, and `expect_enabled`/
  `expect_disabled`/`expect_value`, none of which this generator emits, and
  makes `focused()`/`focus_tracking_works()` answer `None`/`False` rather
  than raise `CapabilityUnsupported` on a session with no element backend --
  a case `DesktopResolver.focused()` already caught broadly, so nothing here
  was relying on the old behaviour either. A script generated here is
  checked against 0.26 and says so; nothing about what it replays changes.
- **`--record-raw` with a trim is refused.** A privacy refusal, of the same
  shape `settings.py` already applies to `record_raw` with `sensitive` or
  `exclude_windows`: a trim drops events from the generated script, but the
  raw stream is a parallel capture it does not touch -- and cannot, its
  stamps being monotonic ticks where `--from`/`--to` are seconds since the
  start -- so a saved session kept in the clear exactly the keystrokes the
  trim was asked to remove, looking scrubbed and being nothing of the kind.
  `--drop` is included, for the same reason. Reported as a one-line
  `ConfigError` before any session is written.

- **`--from`/`--to` reject a value no trim can act on.** Plain `type=float`
  took `inf` and `nan` as readily as a number and both silently dropped every
  event -- a window with `nan` at an end includes nothing, and `inf` is past
  the end of any recording -- as did a negative offset, seconds into a
  recording counting up from zero. `--from` above `--to` is refused too, once
  both values are in hand: that window is empty and would drop everything.

- **A trim that removes every event says so.** `Trimmed 7 of 7 events` was
  the only sign that the script just written does nothing; a second line now
  says it outright.

### Fixed

- **OS key autorepeat no longer reaches the normalizer on Windows or macOS.**
  `WaylandCaptureBackend` has dropped the kernel's autorepeat since 0.12.0,
  and everything downstream is written for a stream without it -- but the
  win32 and macOS backends passed it straight through, so simply *holding* a
  key recorded as several presses. Three things that broke, all of them
  quiet: a single long press of the stop key satisfied `StopKey`'s "pressed
  twice" and ended the recording early, discarding what the user was
  actually doing; a held chord emitted one `HotKey` per tick, so a `Ctrl+Z`
  held a beat too long replayed as several undos -- a script that runs
  cleanly and does the wrong thing; and a held check key recorded one
  duplicate `expect_*` call per tick. macOS reports a repeat in the event
  itself (`kCGKeyboardEventAutorepeat`). A low-level Windows hook does not:
  `KBDLLHOOKSTRUCT` carries no repeat flag -- the "previous key state" bit
  belongs to the `WM_KEYDOWN` a window procedure receives -- so a repeat is
  identified there as a press of a key the hook never saw come up. That also
  keeps the shadow keyboard state honest: `press()` XORs the toggle bit, so
  a repeating Caps Lock had been flipping the latch on every tick and
  `ToUnicodeEx` reported the wrong case. X11 is fixed the same way, on a
  measurement rather than an assumption: holding one key for two seconds on
  a live Xorg session (Mint/Cinnamon) delivered **12 KeyPress events and a
  single KeyRelease** through XRecord, so repeats arrive press-only there
  too and the held set recognises them. The core protocol's
  release-then-press pair -- the shape XKB's detectable-autorepeat option
  exists to suppress, and the reason this looked like it needed timestamp
  comparison and release-buffering -- never reached the recorded stream. A
  server that did send pairs would simply go unfiltered, exactly as before,
  so the guard cannot make anything worse. Both platform guards are
  confirmed against the real capture path rather than a fake one. On
  Windows 10, in the interactive session (a hook installed from an SSH
  shell attaches to a desktop nobody is using, which the backend refuses),
  one held key injected as six `WM_KEYDOWN`s and a single release recorded
  as **one `key_press` and one `key_release`**. On macOS 15.8.1, six
  keydowns posted through a live event tap with the window server's own
  `kCGKeyboardEventAutorepeat` field set recorded the same. With each
  guard removed in turn, the identical input recorded **six presses**.

- **A macOS recording replayed ~42x too fast on Apple Silicon.**
  `CGEventGetTimestamp` answers in mach *ticks*, which are nanoseconds only
  where the timebase ratio is 1:1 -- every Intel Mac and no Apple Silicon
  one, where it is ~125/3 -- so dividing by `1e9` alone put every interval
  ~42x too short, and every inferred wait and pause with it. The ratio is
  read once per process from `mach_timebase_info` and applied before the
  division; on Intel it is 1/1 and the result is unchanged, and off a Mac the
  honest 1:1 fallback leaves the old plain division in place.

- **A trim left a spurious sleep at the head of the script, and rewrote the
  recording it trimmed.** The surviving events kept whatever `delay` they
  had, so the first one carried the gap to a predecessor the trim had just
  dropped -- a leading sleep under `motion = "recorded"` or `"verbatim"` for
  a wait that no longer has anything in front of it. Delays are recomputed
  exactly as `Recording.from_dict` does, over copies: the recompute was
  in-place, so `--regenerate` with a trim also mutated the source
  recording's own events in memory.

- **A native-Wayland click on a page tab, list item, tree item or table row
  is emitted as `.select()`.** An element named from the AT-SPI effect log
  carried no actions, which `ElementRef.clickable` reads optimistically as
  "clickable", so the click rendered as `.click()` -- which those roles do
  not offer -- instead of reaching `_select_click`. An element named from a
  *selection* effect is selectable by construction, and the log now says
  which effects those were, so the ref carries `selectable=True` and the
  generator emits the call the control answers. A focus or press effect still
  leaves it unknown rather than guessing.

- **Generated `expect_text`/`expect_checked`/`expect_showing` calls carry
  `timeout=`.** They fell back to pyguitest's own `expect_*` default, so
  raising `default_timeout` for a slow application reached every window
  lookup and silently not the element checks standing next to them -- the
  same `timeout=` `_check_window` has always written onto `expect_window`.

### Documentation

- `developers/architecture.md`'s Wayland section was still titled "Why
  Wayland has no capture backend", which `backends/wayland.py` has
  contradicted since 0.12.0. Retitled "Wayland capture: evdev, not a
  compositor protocol", with the distinction the section actually draws in
  its opening lines -- there is no capture path *through* a compositor, which
  is why this one reads below it -- and every link into the old anchor
  (README, `getting-started.md`, `troubleshooting.md`, `developers/status.md`,
  `CONTRIBUTING.md`) updated. `CONTRIBUTING.md`'s Wayland bullet no longer
  tells a contributor there is no backend to work on.
- The README's checks section said generated scripts need "0.16.2 or newer"
  while the install section and the packaging floor both said 0.25.0. It
  names the floor in the shape `tests/test_docs.py` actually guards, which is
  why the stale number survived the floor bump. The README's floor narrative
  also stops re-telling the intermediate steps: it points at the dependency
  comment in `pyproject.toml`, which now carries 0.25.0's reason too.
- The `expect_*` samples in the README, `getting-started.md` and `recipes.md`
  show the `timeout=` the generator now emits.
- `--backend` is documented where the Wayland setup is, in the README and
  `getting-started.md`.

## [0.19.0] — 2026-11-11

A minor, because the pyguitest floor moves to 0.25.0 and `PROFILE` with it:
a pair that installed before -- this recorder with pyguitest 0.24.x -- no
longer does. It is a load-bearing pairing bump of the same shape as 0.20,
not a floor-only step -- a generated script's `focus_window(window)` behaves
differently on macOS under 0.24 than under 0.25 (see below).

The rest is a review pass over 0.18.0's own changes: most of what is fixed
here is a hole in something that release added -- the scoped-wait pathway,
the symlink-resolving script write, the application/window role split.

### Changed

- **The pyguitest floor is now 0.25.0, and `PROFILE` moves with it to
  `pyguitest-0.25`.** Load-bearing, and the 0.20 shape rather than a pairing
  step: it reaches `gui.focus_window(...)` -- which a generated script calls
  for every window the recording switches to -- by fixing what an older
  install gets *wrong* rather than what it lacks, so `validate()` cannot
  catch it. It is downstream of the macOS change 0.24 paired against: 0.24
  made macOS `activate_window()` refuse where it used to half-succeed, but it
  refused with `CapabilityUnsupported` -- the one exception `focus_window`
  reads as "asking is impossible" and gives up on at once, so on macOS
  `focus_window` had quietly lost the retry that is its whole reason for
  being, and a single focus-stealing-prevention refusal consumed the call.
  pyguitest 0.25.0 makes that activation refusal a plain `PyGUITestError`,
  which falls into the retry branch so `focus_window` asks again, pausing
  between attempts, while the "no owning process" case alone keeps the
  `CapabilityUnsupported` fast-fail. A script generated here is checked
  against the 0.25 behaviour and its header says so.

### Fixed

- **An application-role disambiguator was rendered as a window lookup.**
  0.18.0 split `_SCOPE_ROLES` out of `_WINDOW_ROLES` precisely so an
  `application` node would stop being treated as a window, but
  `_ancestor_lookup` still checked the wider set -- so two same-named
  elements told apart only by the applications owning them rendered the
  application as `gui.window_element("AppName")`, and the generated script
  raised `WindowNotFound` hunting for a window titled after the program.
  An application ancestor keeps the role-and-name element form now.

- **A wait scoped to an already-bound container silently skipped its
  wait.** `_ancestor_var`'s cache answered before the new `wait` parameter
  was consulted: a click or a check on one element in a dialog bound the
  scope without a wait, and a `wait_for_element` on *another* element in
  the same dialog then reused the binding and emitted no wait at all --
  the exact "WindowNotFound on the line before the wait" failure 0.18.0's
  scoped-wait fix was for, reopened through the cache. The binding is
  still shared; the wait is emitted in front of it, once per container
  (`expect_window` for a window-ish scope, a raising `expect_element` for
  an inner pane).

- **Ambiguous-scope warnings only ran under `locators = "element"`.**
  Checks and inferred waits emit `within=` scopes whatever the locator
  mode, so under `"absolute"`/`"relative"` an ambiguous `window_element`
  scope went out with no warning. The warning now follows the scopes:
  whenever any were actually bound.

- **Saving a session over a symlink replaced the link, not the file it
  names.** `Recording.save` had the same mkstemp-plus-`os.replace` pattern
  `_write_script` was given symlink resolution for in 0.18.0; the same fix
  is ported, so a symlinked `--save-session` target keeps its link and the
  recording lands where it points.

- **A target directory that does not exist is a refusal, not a
  traceback.** The resolve above can follow a dangling symlink into a
  removed directory -- and a plain `--output`/`--save-session` can name a
  missing directory outright -- and `tempfile.mkstemp` then raised a raw
  `FileNotFoundError` past `main()`'s handlers. Both writers raise
  `ValueError` naming the path and its missing directory, which `main()`
  already turns into a one-line message.

- **The window-collision check could rewrite a title from inside its own
  literal.** The regex that strips `timeout=` before comparing two window
  lookups was unanchored over rendered source, so a window literally
  titled `"Report, timeout=10 Draft"` had that substring removed from its
  quoted title and collided with `"Report Draft"` -- warning about two
  windows that are nothing alike. It is anchored to the call's closing
  parenthesis now, and covers the scientific notation `{:g}` can emit.

- **Concurrent warning collection could duplicate a note.**
  `_collect_warnings` runs at `run()`'s tail and again from `stop()` --
  another thread's call by design -- and its check-then-append merge was
  not atomic, so the same note could land in the saved recording twice. It
  takes a lock of its own now.

- **win32: a second `start()` on one backend saw the first stop's
  sentinel.** `stop()` ends the stream by enqueueing an end-of-stream
  marker, and `start()` reset every neighbouring field except the queue --
  so a reused backend handed `events()` a stale sentinel first and the new
  recording ended before delivering anything. The queue is fresh per
  start, like the fields beside it.

- **win32: a restart could be ended and disarmed by the previous run's
  wedged pump, and could inherit its held keys.** Two more gaps in the
  same reused-backend path. If `stop()`'s join timed out, the previous
  pump was still in its message loop, still owning `self._queue` and the
  shared hook fields; a second `start()` replaced them, and when that pump
  finally unwound, its `_run` finally put a sentinel (ending the new
  recording) and unhooked (disarming its hooks) through the new ones.
  `stop()` now keeps a pump it could not join, and `start()` refuses to
  restart until it exits. Separately, the keyboard/surrogate/wheel/AltGr
  state was built once in the constructor and never reset, so a key
  released after the hooks came down left its DOWN bit set and shifted
  ordinary keys in the next run; each `start()` now begins from the
  constructor's state.

- **A `screens` entry accepted a non-finite scale.** `float(entry[3])`
  passed JSON's `NaN`/`Infinity` tokens straight into a field everything
  downstream does arithmetic with, undercutting the model's own
  reject-malformed-numbers rule; a non-finite scale is refused the way a
  non-finite event timestamp is.

### Internal

- The "is this a press of the chord's own key" predicate lived in three
  spellings across `stopkey.py` (`_presses`, `feed`, `_last_chord_press`);
  it is one helper now, so the three places that count a run's progress
  cannot drift apart.

## [0.18.0] — 2026-11-07

A minor, because the pyguitest floor moves to 0.24.0 and `PROFILE` with it.
This one is a pairing step rather than a load-bearing floor: nothing new is
emitted and no replay is fixed by it, but pyguitest 0.24.0 changes answers a
replayed script can see -- `wait_for_window` picks the last of several
same-titled windows rather than the first, and macOS `activate_window()`
refuses where it used to half-succeed -- and `PROFILE` is the claim about
which pyguitest the output was checked against.

The generated-script changes below are the other reason: a scoped wait now
emits `expect_window` ahead of its `window_element`, named text input takes
a `within=` scope, and warnings survive `--no-header`. Scripts generated by
0.17.0 still replay; these are additions to what is emitted, not changes to
what the calls mean.

A review-backlog pass: every unresolved CodeRabbit finding across this
repository's pull-request history, triaged against current code and fixed
where it was still real.

### Fixed

- **A hotplugged Wayland capture device lost its first events silently.**
  `WaylandCaptureBackend._rescan()` picks up a device that appeared after
  capture started -- a replay tool creating its uinput device mid-recording
  is the documented case -- but there is no kernel buffer to retroactively
  read from an fd nobody had open yet, so whatever it emitted before the
  rescan noticed it was already gone. Nothing said so: a recording could
  look complete and be missing its first click. The rescan now appends a
  note naming the device the moment it is found.

- **A libxkbcommon too old for one of its symbols crashed instead of falling
  back.** `XkbTranslator.create()` documents a clean `None` where the library
  is unavailable, and `_bind()` documents raising `OSError` -- but a library
  that *loads* while missing a symbol makes `ctypes` raise `AttributeError`,
  which neither guard caught. Asking whether a translator could be built was
  therefore enough to raise through: on Fedora 19, whose `libxkbcommon.so.0`
  exports no `xkb_state_key_get_utf8`, that happened during test collection
  and ended the whole session. A too-old library is now reported the way an
  absent one is.

- **A recorded route that doubled back lost its largest movement.**
  `_off_line` measured the perpendicular distance to the *infinite* line
  through a span's two ends, so a pointer that swung out past its own start
  and came back sat a pixel or two off it: thinning dropped the far point and
  `_straight` then called the whole route straight and emitted no `via` at
  all. The replayed script went from start to finish in a line and never
  visited the place the recording spent most of its travel. It is the
  distance to the *segment* now, clamped at both ends.
- **A window-relative click after a focus switch could use a stale origin.**
  `_emit_windowactivate` has always cleared the geometry and pointer caches
  after emitting `focus_window`, and says why: raising a window can move it.
  `_focus_before_typing` emits the same call and did not.
- **A generated `within=` scope was not qualified by the application that
  owns it.** `_ancestor_var` caches by (role, name) and the lookup searches
  the whole accessible tree, so two applications each with a frame named
  "Settings", or each with a file chooser titled "Open", bound the same
  variable -- and a later `Cancel` could act on the other one's dialog. The
  recording's own ancestry now says when a name does not identify one
  container, as a header warning, and an `application` ancestor is no longer
  used as a scope at all: `window_element` matches a window *title*, and an
  application's accessible name is the program's.
- **Named text input was the one lookup left unscoped.** Clicks, checks and
  waits take `within=`; `gui.text_field(name).set_text(...)` did not, which
  is the one place where binding the wrong element *writes* to it.
- **A scoped wait could fail before it waited.** The scope binding is an
  immediate lookup emitted above its user -- right for a click, whose
  container is already on screen, and wrong for `wait_for_element`, where
  the container is usually the dialog that has yet to appear. A scoped wait
  raised `WindowNotFound` one line before the wait that would have
  succeeded; the container is waited for first now.
- **A win32 pump-thread failure reported a successful start and an empty
  recording.** `_start_error` recorded only the two "the hook returned 0"
  outcomes, so a *raise* from `SetWindowsHookExW`/`GetMessageW`/
  `GetCurrentThreadId` ended the thread silently: `start()` returned
  normally, the sentinel was queued, `events()` ended at once, and the
  caller recorded nothing and was told nothing. `events()`'s own
  `isinstance(item, Exception)` branch was written for exactly this and was
  unreachable, because nothing ever put one on the queue.
- **A note the capture backend wrote during teardown never reached the
  recording.** `run()` collects backend notes at its own end and the CLI
  calls `stop()` afterwards, so `WaylandCaptureBackend.stop()`'s
  reader-still-alive timeout -- the note that says the recording may have
  lost events -- was the one warning guaranteed to be missing.
- **A symlinked `--output` was replaced rather than written through.**
  `os.replace` swaps the link, so this reported writing `latest.py` while
  leaving the file it named untouched -- a silent no-op for anyone keeping a
  symlink pointing at their current script, and the same class of bug
  pyguitest fixed for its window-capture path.
- **An ambiguous app id was preferred over a drifting title.**
  `WindowRef.app_id_ambiguous` is recorded because a desktop shell owns its
  desktop, panels and popups under one app id, and the generator never read
  it: a window whose title had drifted and whose only id was shared matched
  on the id and could find any of them. A fragile title that says it is
  fragile is the better of the two.
- **Two different windows could bind to one live window, silently.**
  `_window_var` separates them by pid, which is right for the recording and
  meaningless at replay, while the lookup matches on title alone -- so every
  interaction with the second went to the first, looking for all the world
  like two windows were handled. Said out loud now.
- **`--no-header` hid the warnings.** The whole notes block went with the
  header, so a script generated without one carried no sign that typed text
  went somewhere unidentifiable, that a collision was unresolved, or that a
  requested click route was lost. Warnings now survive it; the environment's
  own notes still go with the header.
- **A window *check* ignored the configured timeout.** Both window lookups
  pass `default_timeout` and `expect_window` as a check did not, so raising
  it for a slow application reached every other wait and silently not this
  one.
- **The stop chord could complete on two taps far further apart than its
  interval.** The gap was measured against whatever the run held last, which
  is often one of the chord's own modifiers -- transparent to the run by
  design -- so a held ctrl auto-repeating through nine seconds of work kept
  resetting the clock and the next tap read as a double-tap. Measured
  between the taps now.
- **Recording validation let four malformed shapes through**: a list of the
  wrong thing (`"capabilities": [1]`, `"raw": ["event"]`) loaded into a
  typed field and was written back out; `"started_at": 10**1000` raised
  `OverflowError` rather than the documented `ValueError` the CLI catches;
  `[true, 1920, 1080, 1.0]` coerced to a screen at index 1 because
  `int(True)` is 1; and a negative `format` loaded as a valid recording,
  since only "newer than this recorder" was refused.
- **A partially started accessibility bus outlived the run.**
  `scripts/live-capture-check.py` returns every process it starts so
  `main()` can stop them, and a failure starting the *second* one left
  `main()` with an empty list -- so the launcher leaked, which is the leak
  that function exists to prevent. It also reported a private bus for a
  registry that had already exited, which read as a pass with elements on.

### Documentation

- The generated focus comment no longer claims the element offered no click
  action. That rung deliberately runs ahead of `_click_call` and never asks,
  so the claim was false for every UIA recording -- an entry there publishes
  `invoke`. It says why `focus()` ports instead.
- `--sensitive`'s help text names the `--no-redact` exception, which can put
  the text it promises to withhold back into the script.
- The first-recording privacy warning covers all three capture mechanisms,
  not only X11's: a Windows low-level hook and a macOS event tap are both
  session-wide.
- `testable-guis.md`'s Save As example scopes its lookups with
  `window_element`, which is what the recorder emits and what keeps
  `gui.text_field("Name")` from answering with a field of that name in
  another window; and its empty-tree troubleshooting now rules out the macOS
  Accessibility grant first, since an untrusted process reads nothing from
  any application.
- `developers/status.md`'s stop-key note is marked as pre-0.9.1 behaviour:
  two separate chords complete since that fix, and the held form is simply
  the one both behaviours accept.
- A wrapped inline code span in `recipes.md` rendered as
  `gui.element(...) .click()`; `win32_probe_window.py`'s `add` builds
  controls in the probe window rather than in a tab page, Win32 tab pages
  not being windows at all.

### Internal

- `tests/test_docs.py` checks the fragment on a cross-page link: a renamed
  heading broke every link into it from another page while the suite stayed
  green.
- `_key_vocabulary`'s `ImportError`-to-`CaptureUnavailable` conversion has a
  test. The one beside it stubs `find_spec`, which is a different question
  from the import succeeding, so a regression there would have reached a
  caller as a `ModuleNotFoundError` from four frames down.

### Declined

- Synchronizing every unattributed pointer action separately, including a
  stationary one. The settle wait goes with the move it belongs to, which is
  a deliberate decision with a test pinning it
  (`test_the_settle_wait_only_fires_once_for_a_stationary_click`): whatever
  is at that point has already had its moment, and the alternative charges
  every stationary click for a wait it never asked for.

## [0.17.0] — 2026-11-06

A minor, because the pyguitest floor moves to 0.23.0 and `PROFILE` with it:
a pair that installed before -- this recorder with pyguitest 0.22.x -- no
longer does.

The floor is load-bearing, and for an unusual reason. Nothing a generated
script *calls* is new: `window_element()` and `Element.focus()`, which this
release starts emitting, are both present in 0.22.0, so `validate()` would
pass against it. What an older pyguitest gets wrong is the *replay*, on two
desktops out of seven: a Mac composes no input backend at all from a plain
`connect()` before 0.22.1, and before 0.23.0 `role="page tab"` and
`role="list item"` match nothing there; on COSMIC, before 0.23.0, every key
that is not typed text is dropped, which loses the Return that commits a
`set_text`. A script generated here replays on five of seven desktops under
0.22.0 and on all seven under 0.23.0 -- the "an older install gets it wrong
rather than lacks it" case a declared floor exists to catch.

What changes is which call the generator writes for three controls, in each
case because the old choice was decided by whichever accessibility bridge
happened to record it. All three were found by recording one Qt fixture on
Linux/X11 and on Windows and replaying each script on seven desktops.

### Fixed

- **A click into a text field is now `focus()`, not a coordinate -- and the
  rung runs ahead of the click rung, so it does not depend on what the
  recording platform published.** at-spi offers a Qt entry `SetFocus` and
  nothing else, so the ladder fell through to a bare coordinate; UIA offers
  `invoke`, so a Windows recording wrote `.click()`, which at-spi then
  refuses with `ElementNotActionable`. Both failed on the other platform.
  The coordinate was the worse of the two: `geometry()` answers the client
  rectangle on X11 and the frame rectangle on GNOME Shell, COSMIC, macOS and
  Windows, so a window-relative point recorded on X11 landed short of the
  field on every frame-rect platform -- on one of them it hit the check box
  above and silently un-ticked it, and the script still exited zero.
  Focusing is what the click was for, since the typing that follows is
  rendered as `set_text`.

  Dropping the pointer also shortens the `gui.require(...)` preamble: that
  one coordinate was why `POINTER_MOVE`, `POINTER_BUTTON` and
  `WINDOW_GEOMETRY` were demanded by a script whose every other act was
  named, which refused the whole thing on the first line of a compositor
  with no pointer injection to offer.

- **A window-scoped `within=` anchor is now `gui.window_element(title)`,
  which names no role.** at-spi calls a Qt main window a `frame`; UIA's
  Window control type and AX's `AXWindow` are both `window`. Asked three
  ways on one fixture window the disagreement is exactly mutual --
  `element(role="frame", ...)` answers on X11 and raises on macOS,
  `element(role="window", ...)` the reverse, and `window_element(title)`
  answers on both. So a recording made on Linux raised `ElementNotFound` on
  the *second statement* of the script on Windows and macOS, before any
  control had been driven.

- **A click on a radio button is `click()` rather than `select()`.** at-spi
  reports a Qt radio `selectable=False`, UIA reports it `True`, so the
  select rung only ever fired for a Windows recording -- and `select()` is
  the one verb at-spi refuses, taking the rest of the script with it.
  Measured per route, `click()` is the only verb that drives the control on
  X11, Hyprland and Windows alike, and a radio is `clickable` on both
  bridges, so it cannot fall to a coordinate for want of the rung.

## [0.16.0] — 2026-11-05

A minor rather than a patch because the pyguitest floor moves: a pair that
installed before -- this recorder with pyguitest 0.21.x -- no longer does.

### Changed

- **The pyguitest floor is now 0.22.0, and `PROFILE` moves with it to
  `pyguitest-0.22` -- and unlike the last step, this one is the pairing
  discipline alone, said plainly.** Nothing a generated script calls is new
  in pyguitest 0.22.0: its additions (a macOS `.app` bundle and a Windows
  packaged application launching as applications through `start_app`, and
  the `pid=` window filter) are session-authoring surface, not generated
  output, and the binding *functional* floor remains 0.21.0's reasons. The
  floor follows anyway because the three values are one value by design:
  `PROFILE` claims the pyguitest surface the output was checked against,
  the nightly `pyguitest-main` job pins `PROFILE` to the installed
  major.minor, and the `require_version(...)` the generator emits is
  derived from `PROFILE` -- a floor left behind at 0.21.0 would have the
  generator emitting a guard the packaging itself did not promise.
  `pyproject.toml`'s floor comment carries the same distinction, so the
  next bump can tell an honest pairing step from a load-bearing one.

## [0.15.0] — 2026-11-04

A minor rather than a patch because the pyguitest floor moves: a pair that
installed before -- this recorder with pyguitest 0.20.x -- no longer does.

### Changed

- **The pyguitest floor is now 0.21.0, and `PROFILE` moves with it to
  `pyguitest-0.21`.** Load-bearing in both of the ways a floor step can be.
  The quiet one, which `validate()` cannot catch: a generated script calls
  `Element.click()` for every click the recording resolved to an element, and
  0.21.0 is where that call takes a control's `activate` action as a last
  resort on a non-text role. Before it, a control publishing only `activate`
  -- GTK4's `GtkExpander`, measured live on 4.24.1 -- fell through to a
  coordinate click, which on that toolkit's X11 build lands nowhere, since
  every one of its widgets reports its position as (0, 0); the script ran,
  the expander stayed shut. The loud one, which `validate()` would report
  under an older install: `Role.SWITCH`, `Role.TREE_TABLE` and
  `Role.LEVEL_BAR` are new in 0.21.0, and the generator now renders those
  three roles through them rather than as string literals, so the floor is
  what makes that output correct. The floor and `PROFILE` stay a single value
  by design, since the `require_version(...)` the generator emits is derived
  from `PROFILE`.

- **A click on a GTK4 window resolves to the widget under it.** Nothing here
  changed; what changed is what pyguitest answers. The resolver asks
  `element_at` for the widget under each click and `extents()` for its
  rectangle, and under 0.20 a GTK4 application answered neither usefully on
  X11: every one of its widgets reports its screen position as (0, 0)
  (measured live on 4.24.1, as it does on Wayland), so `element_at` found
  nothing of it under any real click and `extents()` answered `(0, 0, w, h)`.
  0.21.0 reads such an application in window coordinates and places each
  rectangle by the window's real position from the X11 backend, so a
  recording made against a GTK4 application now carries the element and its
  true rectangle where it used to carry a bare coordinate and the origin.

- **A message box and a file dialog are windows to the resolver, the effect
  listener and the generator.** GTK3's `GtkMessageDialog` and Qt's
  `QMessageBox` publish the role `alert`, `GtkFileChooserDialog` (and so Qt's
  `QFileDialog` on a GTK platform theme) `file chooser` -- neither `dialog`,
  measured live on seven desktops, and pyguitest 0.21.0 added both to
  `Role.WINDOW_ROLES`. Every copy of that set here follows: an effect inside
  a Save dialog is tied to the dialog rather than walked through to the
  application and tied to no window, the resolver tells the dialog's Cancel
  apart from the main window's by the dialog's own title, and the generator
  scopes the lookup to `gui.element(role="file chooser", name=...)` the way
  it already did for a `dialog`.

## [0.14.0] — 2026-11-03

A minor rather than a patch because of the first item: a configuration that
used to run now fails to load.

### Changed

- **BREAKING: `sensitive` together with `record_raw` is refused outright.** A
  config or command line carrying both previously ran and now exits with a
  `ConfigError`. This is the combination `exclude_windows` has always
  refused, one promise over, and for the same reason: the raw stream is
  captured before the normalizer runs, and it is the normalizer that decides
  a text run is sensitive — so `record_raw` kept every keystroke in the
  clear, `keysym` and `text` per event, reassemblable into exactly the
  password `sensitive` was asked to protect. A session file carrying both
  looked scrubbed while being nothing of the kind.

  Refused rather than filtered, because raw's whole value is being
  unfiltered: stripping the keys out of a diagnostic stream whose keyboard
  half *is* the diagnostic leaves something that no longer answers the
  question it was kept for, and doing it silently would be the same false
  impression from the other side. Whichever is actually wanted, say so. The
  fix is to drop one of the two settings.

- **`--sensitive`'s help no longer claims it is never written to disk.** It
  said "treat all typed text as secret; never write it to disk", which the
  prose documentation contradicts in three places — redaction is a
  *generation*-time step, so that regenerating later can still produce a
  working script, and a saved recording is a credential-bearing artifact
  whatever the flag says. The implementation was right and the one-line help
  was wrong; it now says what the flag governs and points at
  `--save-session`.

- **A generated script is written atomically, and a new one is mode 0600.**
  `write_text` created it at 0644 under the usual umask while the session
  file beside it has always been 0600, and a script carries every
  non-password string the recording typed — readable by every other local
  account on a shared workstation or a multi-user build host. It now goes
  through a temp file in the same directory and is renamed into place, so an
  interrupt mid-write leaves the previous script or nothing rather than a
  half-written one that still looks like a test.

  An existing file keeps the mode it already has: widening a generated script
  to commit it, or to let a CI user read it, is a deliberate act and a
  regenerate should not quietly undo it. **Except under `--no-redact`**,
  which forces 0600 regardless — consent to publish the old contents is not
  consent to publish a password the next run writes in clear. Keyed on the
  flag rather than on whether a sensitive event exists, deliberately:
  password detection is best-effort, so a content check would relax the mode
  in exactly the case where detection had already failed.

### Added

- **`--no-redact` now says so on stderr when it writes**, naming the file and
  reading back its actual mode. Worded as what the flag does rather than as
  "wrote a password", and emitted unconditionally: warning only where a
  sensitive event exists would go silent in the case that matters most, a
  password field the accessibility tree never published as one — which is
  precisely when redaction had nothing to redact and the literal went in
  anyway.

- **A macOS CI job**, which this repository had never had although
  `backends/macos.py` ships, the `macos` extra exists, and both MacOS X
  classifiers are declared. `tests/test_macos.py` says of itself that it is
  driven from a machine that is not a Mac, against a stand-in `Quartz` in
  `sys.modules`; what a fake cannot see is whether the names it provides are
  the names PyObjC really exports, and a transcription error in the binding
  is the likeliest way that code is wrong. The job runs the suite on Darwin
  and then checks every entry in `_QUARTZ_NEEDED` against the real module.
  Advisory for now, the route the `windows` job also took, until it has been
  watched passing rather than promoted on the commit that introduces it.

- **`SECURITY.md`**: a private reporting channel, and a threat model
  separating desktop-wide input capture — which is what recording *is* —
  from a privacy control that fails to do what it says. The known, deliberate
  exposures are listed so they need not be re-reported.

### Fixed

- **A dead capture-reader thread left the recorder waiting forever.**
  `WaylandCaptureBackend.events()` blocks on a queue whose only terminator is
  a sentinel, and the sentinel was posted by `stop()` alone. So an exception
  escaping the reader thread — a decode fault, a selector that could not be
  built or registered, a device condition none of the inner handlers name —
  killed the producer silently and stranded the consumer in `queue.get()`
  until somebody interrupted the process. Every exit path now posts the
  terminator exactly once.

  A failure ends the stream and is admitted to in the recording's notes; the
  events captured before it are kept, rather than an exception discarding a
  recording the user had already made. That is the trade `_collect_the_tail`
  already makes for an interrupted run. A new `failed` property exposes the
  exception for a caller that wants to tell the two endings apart.

- **`stop()` closed input devices while the reader might still be reading
  them.** It joined with a three-second timeout and then closed every device
  regardless of whether the thread had actually ended, racing both the read
  and the selector registration naming its fd. It now checks `is_alive()`
  after the join and, if the reader is still running, leaves the descriptors
  open and says so in the notes — leaking them for the life of the process is
  the lesser harm, and a silent race is worse than a recorded one.

### Documentation

- **A CI comment named a pyguitest floor five releases out of date** —
  `>=0.15.0`, against a real floor of `>=0.20.0` — in the block a maintainer
  reads when deciding whether a floor bump is safe. It no longer names a
  version at all: the floor itself is the only copy worth reading, and this
  comment had drifted behind it three times.

- **`_require_version_line`'s docstring illustrated `PROFILE` as
  `"pyguitest-0.18"`**, two minors after the fact, on the function that turns
  the profile into the emitted `require_version(...)` call. It now gives the
  shape rather than an example release.

- `pyproject.toml`'s dependency list no longer mixes quote styles.

## [0.13.0] — 2026-10-30

### Changed

- **The pyguitest floor is now 0.20.0, and `PROFILE` moves with it to
  `pyguitest-0.20`.** Load-bearing rather than the usual "what the output was
  checked against" claim, and of the kind `validate()` cannot catch: a
  generated script calls `gui.focus_window(...)` for every window the
  recording switches to, and before 0.20.0 that call abandoned its own retry
  on the first failure -- one transient refusal consumed the whole `attempts`
  budget, on the single call whose purpose is out-waiting a window manager
  that grants focus late. An older pyguitest does not fail to *have* the
  method, it gets it wrong, and the script then types into whatever held
  focus. The floor and `PROFILE` stay a single value by design, since the
  `require_version(...)` the generator emits is derived from `PROFILE`.

- **A generated script's `KeymapWarning` filter now imports from the package
  root.** Under `--suppress-keymap-warning` the script emitted
  `from pyguitest.backends.input import KeymapWarning`, reaching into a
  private module path pyguitest reserves the right to move. 0.20.0 exports
  the class from `pyguitest` itself -- which is what makes the public
  spelling safe to emit -- so that is what scripts now carry.

### Fixed

- **The native-Wayland backend now says what it missed, and reconciles what
  it lost.** 0.12.0 added evdev capture below the compositor; this is the
  integrity half. The kernel's per-reader buffer can overrun, and when it does
  it says `SYN_DROPPED` -- after which the stream is meaningless until the
  closing `SYN_REPORT`. Those events are now discarded rather than decoded, so
  a half-accumulated packet can no longer surface as motion that never
  happened, and the recording is *told* the drop occurred instead of quietly
  being short a few events.

  A drop also leaves held state wrong, which outlasts the gap: a key whose
  release fell inside the window stays down for the rest of the recording. The
  backend now re-reads the real state from the kernel with `EVIOCGKEY` at the
  resync point and reconciles it -- a key whose release was dropped is
  released, one held right through the overrun gets the press that was lost,
  and a stuck pointer button is fixed the same way. Deliberately bounded: a
  held key on a *different* device is left alone, a code that was never seen is
  never invented, and a kernel that will not answer the ioctl leaves held state
  untouched rather than guessing -- and the note says which of those happened,
  since a note claiming a re-read that was refused would describe a repair
  that did not occur, over a recording that can still hold a key down for the
  whole rest of its length.

  Each device now accumulates its own packet, where the accumulator used to be
  shared across all of them. A packet belongs to one device -- it runs from
  that device's events to *that device's* `SYN_REPORT` -- so a shared
  accumulator meant a `SYN_REPORT` could flush motion a second device had
  banked, and a `SYN_DROPPED` could discard it, neither of which the overrun
  had anything to do with. Keyed by descriptor, neither is expressible.

  Stated as the latent trap it is, rather than a symptom: on real hardware
  the ordinary two-pointer case does **not** reproduce it, and was measured
  not reproducing it on Debian and COSMIC. The input core buffers a device's
  events and force-emits a `SYN_REPORT` when its value buffer fills, so a
  reader is never handed a partial packet and a second device is never found
  mid-packet -- an un-synced write delivers nothing at all, and 120 key events
  written as one packet came back as three whole ones. The keying is kept
  because it makes the invariant hold unconditionally instead of resting on
  that kernel behaviour, which nothing in this backend states or checks.

  Device failures are honest now too. One unreadable `/dev/input` node no
  longer costs the others -- the rest are opened and what was skipped is named
  in the recording's notes, because a device missing from a capture is a reason
  a later reader needs. Nothing openable at all is still a clean refusal, and
  writes no note, since the refusal already carries its own reason. Per-device
  state is also forgotten when a descriptor closes (`_forget_fd`), so a reused
  fd cannot inherit the clock, drop, axis-range, pad and held-key state of the
  device that had it before.

  Carrying all that out needed a channel a capture backend did not have:
  `notes` on the backend, drained into the recording by
  `Recorder._collect_warnings` alongside the resolver's own late warnings.
  Duck-typed, like `drain` already is -- `notes` is not in the
  `CaptureBackend` protocol, so a backend with nothing to admit to says
  nothing rather than having to carry an empty list to stay valid.

- **The opt-in hardware tests no longer type into the desktop that runs
  them.** `PGT_LIVE_INPUT_TESTS=1` creates real uinput devices and injects
  real kernel input, and the events went to the session as well as to the
  backend under test -- measured on Debian GNOME, where the absolute-position
  test warped the real cursor into the top-left hot corner, the click opened
  the Activities overview, and the next test typed "hi" into its search bar.
  Destructive on a machine someone is using, and a privacy problem on any
  machine, since the keystrokes land in whatever holds focus.

  Each test device is now grabbed (`EVIOCGRAB`) on the backend's own
  descriptor, which gives that descriptor exclusive delivery: the compositor's
  descriptor for the device receives nothing while the whole round trip --
  real uinput, real kernel, real capture -- stays intact. Verified by a second
  reader standing in for the compositor: 0 events escape across a full run,
  and 2 per keystroke without the grab. The grab only ever applies to a device
  the tests created, and is refused loudly otherwise, because grabbing the
  box's real keyboard would take input away from the person at it; if the
  grab itself fails the tests skip rather than fall back to typing into the
  session.

  Also fixed a real flake these tests were carrying: the hotplug-rescan test
  slept a fixed interval and assumed the new device had been picked up, which
  failed about half the time on Debian while the backend was behaving
  correctly -- a fresh uinput node is not openable the instant it appears, and
  `pick_devices` opens and queries every device on the box, so registration
  landed over a second after creation. It now waits for the registration it
  actually depends on, and fails with that as the message if it never comes.

- **A Wayland recording now says what replay will need, because it is not the
  path capture used.** Capture reads evdev *below* the compositor; replay sends
  through pyguitest's own input backend *above* it, and some Wayland sessions
  drop uinput's pointer events before the compositor sees them -- measured on
  COSMIC, GNOME and KWin. A generated script could therefore replay nothing
  while looking perfectly correct. The note is now in both places a reader
  looks: the session file's environment notes, and the generated script's
  header, which names the fix outright --
  `connect(backend=["eiinput", "atspi", "windows"])`.

  It is not put into the generated `connect()` call, and the asymmetry with
  macOS is deliberate. macOS names `macquartz` there because that grant is
  already held on the machine that did the recording and persists; libei's
  portal raises an interactive consent dialog, so emitting `eiinput` would make
  every generated script stop for a prompt -- including the unattended runs
  these scripts exist for. The header tells the reader what to change instead.

  `docs/developers/status.md` no longer reads as though Wayland cannot be
  recorded, and the package description names the display servers rather than
  rolling them up as "Linux and BSD", since which one a session runs decides
  which backend records it.

- **The three errors this package hands a caller were unimportable from it.**
  `ConfigError` is the clearest case: `Settings` is in the package `__all__`
  and Settings validation raises it from ten places, so a caller could
  construct the exported class but not handle what constructing it raises --
  they had to reach into `pyguitest_recorder.config.settings`, a module path
  this package reserves the right to move. `CaptureUnavailable` is the same
  shape one layer out: `choose_backend` raises it and `Recorder` reaches that
  during its own construction, so it is the first thing a library caller
  meets on a machine with no usable capture path. `ValidationError` is the
  generator's, raised when emitted calls do not match the installed pyguitest
  API. All three are now exported.

  `tests/test_config.py` asserts it as an invariant rather than three
  assertions -- every exception class defined anywhere in the package appears
  in `__all__` -- because naming cases individually is exactly what let them
  be missed: pyguitest's own export test carried three hand-written cases and
  a fourth exception still slipped past it. An exception genuinely internal
  should take a leading underscore instead.

## [0.12.0] — 2026-10-29

### Added

- **Native Wayland recording, by reading `/dev/input` below the compositor.**
  "Recording is impossible on Wayland" was the standing gap: no Wayland client
  can observe another client's input *through* the compositor, and the
  InputCapture portal the earlier plan rested on is closed. The new
  `wayland-evdev` capture backend sidesteps the compositor entirely — it reads
  the kernel's `/dev/input/event*` devices directly, the same `input`-group /
  udev-ACL tier pyguitest's own uinput replay already needs — so it works
  identically whatever the compositor, because it goes through none of them:
  validated live on all five in the test fleet (GNOME/Mutter, KWin, COSMIC,
  Hyprland and niri). `backend = "wayland"` selects it outright; `auto` still prefers
  `xrecord` wherever an X server is reachable and falls back to evdev only on a
  pure-Wayland session with no `display` set, so one install serves an X11 and
  a Wayland machine alike — and the substitution is never silent, the generated
  header says `Capture: wayland-evdev`. Naming `display` alongside the wayland
  backend is refused before recording rather than ignored. Keys are decoded
  via `libxkbcommon` (bound through ctypes) under the layout the
  `XKB_DEFAULT_*` variables name — an environment that exports none decodes as
  the library's default (US), and a mid-recording layout switch is not
  tracked — and through a fixed US table where the library is absent. Clicks the
  coordinate path cannot name on native Wayland — where `element_at` is refused
  because a client is not told its screen position — are named instead from
  keyboard focus and a live AT-SPI effect log, which only ever *add* a name
  where there would otherwise be a bare coordinate. Install with the `[wayland]`
  extra (`evdev>=1.6`); element naming additionally needs `[atspi]`. Documented
  limits: US-layout fallback without `libxkbcommon`, single-connector
  coordinate scaling on multi-monitor sessions, and plain push buttons staying
  coordinates on native-Wayland clients that publish no observable effect. A
  relative-only mouse's position is otherwise tracked from the screen centre;
  the opt-in `screencast_cursor` reads the true position from the ScreenCast
  portal's cursor metadata (a consented screen-share, so off by default and
  only worth it on a bare-metal relative-mouse machine) and stamps every event
  with it instead.

### Fixed

- **On native Wayland, keystrokes are attributed to the active window instead
  of being resolved like clicks.** Every key and hotkey event went through the
  pointer-shaped resolve, but the pointer there is a tracked guess, so each
  key resolved to the shell under it (plasmashell on KWin) and then paid for a
  focus read of about 1.2s. On KWin a 300-keystroke run left the recorder
  225s behind live input; the focus-lag gate then failed closed and withheld
  every text run (7 of 7) from the script, and the keystrokes were attributed
  to the shell, so the generated waits and focus calls named the wrong window.
  Keyboard events now ask a separate `resolve_keyboard` question, which on
  Wayland is the active window alone (no element, no focus read, about 0.01s);
  elsewhere it is unchanged. The same recording, run twice, now finishes 6.3s
  and 8.4s behind, attributes 300 of its 302 keystrokes to the application,
  withholds 3 of the 7 text runs instead of all 7 (the remainder is the cost
  of the clicks, which still resolve in full), and the generated script
  replays with exit 0. Confirmed on a second compositor, GNOME Shell 51.1,
  where the same bug was costing something different: the pointer-shaped
  resolve named *no* window there rather than the shell, and at 124ms a key
  instead of 1.2s it would never have produced the backlog that made this
  visible on KWin. After the fix, 122 of 122 keyboard events were attributed
  to the application, no text run was withheld, the reported lag was 0.0s and
  the replay exited 0 -- all of it through the pid-less window path, since a
  GNOME toplevel publishes neither a pid nor an app_id. The typed-text
  fallback deliberately keeps asking the *pointer* question: a run is resolved
  once, not once per key, and only that answer carries the element that tells
  a password field from an ordinary one -- asking the keyboard question there
  would have written a password into the script in clear wherever `focused()`
  could not name the field either. And because the answer is focus read at
  consumption time, a key consumed more than `focus_max_lag` late now leaves
  its window unnamed rather than claiming focus-now: a single Escape is held
  back waiting for a second one, so it would otherwise name the parent of the
  dialog it had just closed and have the script focus that parent before
  replaying it.
- **Generated scripts are now formatted whenever `ruff` is importable, not only
  when a `ruff` executable is on `PATH`.** The emitter normalises its output
  with `ruff format`; it previously looked for the console script alone, so a
  bare virtualenv or a distribution that ships ruff as an importable module
  without a `PATH` entry point (a stock COSMIC session, for one) produced a
  correct but unformatted, single-quoted script. It now falls back to running
  the module with the current interpreter, so the project's double-quoted
  layout comes out in those environments too; it still degrades silently to
  unformatted source only when ruff is genuinely absent.

## [0.11.0] — 2026-10-20

### Added

- **CI now tests the pyguitest compatibility range, not just its newest
  edge.** Every job installed whatever pyguitest PyPI resolved that day, so
  the floor in `pyproject.toml` — the version the generator's output is
  verified against — was a promise nothing executed. Two new jobs run the
  suite against the declared floor exactly (read back out of
  `pyproject.toml` by requirement name, so raising the floor cannot leave
  the job testing the old one) and against pyguitest's git main, so a break
  lands here before it ships in a release — nightly as well as on every
  push and PR, because the break is made upstream and no push here is
  guaranteed to catch it in time (the repo's own jobs skip the nightly;
  nothing of theirs changed overnight). The floor job refuses
  capability-gated skips — a floor that silently skipped version-gated
  assertions would claim a pass while testing less — logs the resolved
  install (`pip freeze` names the git sha the version string cannot), and
  gates `publish`: a release whose declared floor demonstrably fails must
  not ship, while the git-main job deliberately does not gate it — its red
  can be upstream churn no release should wait out. Versions below the
  floor are deliberately absent: the floor exists to refuse them, and
  `validate()` against an older Session passes vacuously — the failure mode
  the floor closes.

### Changed

- **A coordinate click the resolver could not name now says why, on the line
  itself.** When the accessibility hit test finds an element under a point but
  the resolver declines to name it — one from another process, one that
  bottomed out at the toplevel, one that did not cover the point — the
  generator used to emit a bare `gui.click()` with no explanation, even though
  the resolver recorded the reason in its footer. The reason is now carried
  per-click (`Target.reason`) and threaded onto the comment above the
  coordinate, the same way a named-but-unclickable element already explains
  itself. A point with nothing accessible under it at all stays silent as
  before. Found while recording gnome-calculator, whose digit buttons resolved
  to a cross-process answer and so generated uncommented coordinate clicks.

## [0.10.0] — 2026-10-16

### Added

- **`--exclude-window PATTERN` / `exclude_windows` keeps named windows out of
  a recording entirely.** Case-insensitive glob patterns matched against each
  window's title and app_id (`*Bitwarden*`, `org.keepassxc.keepassxc`);
  anything typed, clicked or dragged in a matching window never reaches the
  session file or the generated script, and a drag with either endpoint in
  one is withheld whole. This is the one sanctioned exception to the
  package's "marked, never dropped" rule, and it says so: the recording's
  notes carry how many events were withheld and under which patterns — never
  the matched titles, which would put the excluded names back into the file.
  Exclusion needs the window to have been identified, so it cannot withhold a
  bare coordinate click on a desktop whose hit-testing failed, and it is a
  convenience against accidental capture, not a boundary against a recording
  made in bad faith. Combining it with `--record-raw` is refused outright:
  the raw stream is captured before windows are resolved, so a session file
  carrying both would look scrubbed while being nothing of the kind.

### Fixed

- **The X11 live check's xmessage fallback had silently never worked.**
  xmessage names its window "xmessage" whatever text it is given and draws
  it under the check's own 100px size minimum, so on a box without zenity
  or xterm the check failed at setup rather than falling back — seen live
  on KaOS, which has neither. The last resort is now the check's own GTK
  probe window (`scripts/check_app.py`), which is already what the second
  window uses; with it, the full record → generate → validate → replay
  cycle runs and passes on KaOS.

- **`--require-version` / `require_version` opens generated scripts with
  `gui.require_version(...)`**, naming the pyguitest line the generator's
  output was checked against (derived from `PROFILE`, so the two cannot
  drift) — an older install then fails at the script's first statement with
  both versions named and the upgrade command, instead of mid-run with an
  `AttributeError` on an API that release does not have. Off by default: a
  script replayed where it was recorded runs against the pyguitest that
  generated it, and a hard floor would only refuse replays that might have
  worked; turn it on for scripts that travel. Needs pyguitest 0.18.0, which
  ships `require_version` — hence this release's dependency floor.

### Changed

- **The X11 live check now replays what it generates.**
  `scripts/live-capture-check.py` ends by running the generated script
  against fresh windows on the same private Xvfb — the half the Windows
  check always had and this one never did, so a script could validate clean
  and never have been executed by anything. It fails on a non-zero exit, a
  120-second overrun, or a replay that destroyed the scene it was aimed at;
  `--no-replay` skips it for a machine whose pyguitest cannot inject on the
  private server. Run twice on a real machine before landing: validate
  clean, round trip identical, replay PASS, exit 0.
- **The Wayland-recording stance in `docs/developers/architecture.md` now
  separates what is permanent from what is open.** Passive observation (what
  XRecord does) stays impossible by design; the Input Capture portal is the
  consent-shaped route that exists — with the honest caveats that it diverts
  input rather than copying it, that a recorder would have to capture and
  re-inject in a loop, and that some compositors (COSMIC) do not implement
  the portal at all. An open investigation, not a plan.

## [0.9.1] — 2026-10-15

### Fixed

- **A stop chord with a modifier could not be completed by pressing it
  twice.** `--stop-key ctrl+F12`, pressed as two separate chords, produces
  `ctrl` down, `F12`, `ctrl` up, `ctrl` down, `F12` — and the `ctrl` release
  between the presses was neither a matching press nor the stop key's own
  release, so it ended the run and handed the presses back. The count never
  passed one and the recorder printed `ctrl+F12 (1/2)` for ever. Only holding
  the modifier down across every tap worked, which is not the gesture anyone
  makes, and is not what a script sending the chord twice produces either.
  A chord's own modifiers are now transparent to a run in progress, while
  any other key still ends it — so a single `Escape` meant for the
  application still goes to the application. Invisible until now because the
  default stop key is a bare `Escape`, which has no modifier at all. Found
  driving the recorder from a script, and it applies equally to a person.

  `pending_presses` counts presses of the chord's *key* as part of this.
  It counted every press being held, which was accidentally right while
  nothing but that key could be held, and became wrong the moment modifiers
  passed through: the first version of this fix stopped the recording **on
  the modifier press**. The same filter applies to the two other places a
  held press is counted -- the `registered` signal behind the `(1/2)`
  progress line, which must not advance on a `ctrl` press, and the closing
  "N stop-key presses went into the script" count, which a run holding a
  modifier would otherwise have inflated by one.

- **A generated script no longer anchors `within=` to a container whose name
  is its current selection.** Qt publishes a tab bar's accessible Name as
  its *selected tab's* label and a combo box's as its current item, leaving
  the description empty, so `gui.element(role="page tab list",
  name="Displays")` was not an identity -- it was a reading of whatever
  happened to be selected while recording. Replaying such a script died on
  its first tab switch with `ElementNotFound`, because the application opens
  on its first tab and the tab bar is named after that one instead.
  `_disambiguating_ancestor` now skips those roles the way it already skips
  nameless ancestors, and walks outward to a stable one; with none to be had
  the existing collision warning is raised rather than a scope that cannot
  resolve. Measured live on a Qt fixture: three tab bars answered 'Alpha',
  'One' and 'Buttons & Toggles', and selecting the Displays tab renamed the
  third to 'Displays'. Found by replaying a recording for the first time --
  the live check records and regenerates, but has never replayed.

- **Every generated element lookup is now scoped to the window it was
  recorded in.** An unscoped `gui.menu_item("Help")` searches the whole
  accessible tree, and on a real desktop that tree is every running
  application: measured on GhostBSD, it resolved to pid 1663,
  `/usr/local/bin/mate-panel`, whose own 'Help' entry is not even on screen,
  while the fixture's sat at (245,61) under pid 12037 -- so a replay clicked
  the desktop panel's menu and failed. The recorder already rejects a
  wrong-pid hit-test while recording and says so in its notes; the script it
  writes now carries the same scoping, taken from the window-ish ancestor
  the recording saw. A dialog wins over the frame behind it, being the
  nearer of the two, and the `gui.button`/`gui.checkbox`/... sugar is kept
  rather than dropped to `gui.element`, because every element factory takes
  `within=`.

  Clicks, recorded checks (`expect_*`) and inferred waits
  (`wait_for_element`) are all scoped identically. The last two promised
  exactly that parity in their own docstrings -- "scoped the same way a
  clicked element is" -- and did not have it once window scoping arrived, so
  the decision now lives in one place that all three ask rather than in
  three copies that have to agree. An unscoped wait is worth closing in its
  own right: it can be satisfied by another application's same-named element
  and return at once, turning a sync point into no sync at all.

  An element whose collision could not be resolved by ancestry is
  deliberately left unscoped: a scope shared by both halves of a real
  ambiguity would read as though it had told them apart, and the existing
  warning is the whole story there.

- **A window binding no longer silently reassigns a scope binding.**
  `_ancestor_var` reserved the identifiers already used by windows, but the
  window binder did not reserve the ones used by scopes, so the reservation
  only ran one way: a frame named "TortureTest" bound as `torturetest_2`,
  then a later `expect_window("TortureTest")` chose the same identifier and
  overwrote it, leaving `within=torturetest_2` holding a `Window`. pyguitest
  refuses that outright -- "within= takes an Element, not a Window" -- which
  is how it was caught, replaying on GhostBSD. Latent until now, because a
  disambiguating ancestor had to happen to share a name with a window title;
  with every lookup scoped to its frame, and a frame usually named after its
  window, it became immediate.

## [0.9.0] — 2026-10-13

### Added

- **A `click_via` option lets a generated script replay the click pathway the
  recording captured, instead of the element-name ladder.** The recorder
  captures a pointer press and release, then resolves it to a named element and
  emits `gui.button("OK").click()` -- which replays through pyguitest's own
  ladder, the accessible action where there is one, so a click that *was* a
  pointer click comes back as an action click. `click_via = "pointer"` emits
  `click(via="pointer")` instead, the user pathway only; `click_via = "action"`
  emits `click(via="action")`, the accessible action only; the default
  `"auto"` keeps today's output byte-for-byte. Two things change with the
  route, not just the keyword: a pointer click names any element with a
  rectangle to aim at, so an actionable-less element that used to fall to a
  bare coordinate now keeps its name, and the generated `gui.require(...)`
  names the pointer capabilities rather than `ELEMENT_ACTION`. A double click
  is already the pointer pathway, so `Element.double_click` is untouched.
  Configurable from the file (`click_via`) or the new `--click-via` flag. The
  floor below carries `via=`, so the keyword is there on any install that
  satisfies it; a pyguitest without it -- a local tree, a vendored copy, an
  install that ignored the dependency -- still renders, as plain `click()`,
  and the generated script says so rather than emitting a call the library
  would refuse.

### Changed

- **The pyguitest floor is now 0.17.0, and the generator profile moves with
  it to `pyguitest-0.17`.** `click_via` writes `Element.click(via=...)`, which
  is pyguitest 0.17.0's keyword, so this is the first release whose output
  needs that version to replay rather than merely degrade against it. The same
  release is what makes a wedged accessibility call raise `BackendCallTimeout`
  instead of hanging, which is the behaviour the resolver's coordinate
  fallback below is written against.

### Documentation

- **"Why is my script all coordinates?" now covers a third family of cause.**
  It described two (the recorder could not reach the accessibility layer, or
  reached it and did not believe what it was told); there is now a third, the
  lookup that never came back. pyguitest bounds each individual accessibility
  call and raises `BackendCallTimeout` when one wedges rather than merely runs
  slowly -- confirmed live on GhostBSD and Pop!_OS/COSMIC that a single AT-SPI
  call can lock up completely. The resolver already degrades on it (its
  `except Exception` paths catch it, since `BackendCallTimeout` derives from
  `PyGUITestError` and so from `Exception`) and emits a coordinate, which is
  the right trade, but with no corroboration comment to explain why. Worth
  writing down because of what it used to be: before that bound existed, this
  was not a coordinate in the output at all -- it was the recorder hanging,
  unkillable short of SIGKILL, with the session lost. Also notes that a
  recording suddenly all coordinates on a desktop that used to name things
  points at a degraded accessibility bus rather than any of the refusals, and
  that restarting `at-spi2` is the first thing to try.

  **No code change was needed**, which was the question being asked. Audited
  against pyguitest's uncommitted `BackendCallTimeout` work: the resolver
  wraps every pyguitest call it makes in `except Exception` already; this
  package keeps no copy of the macOS window-layer filter that changed there
  (and dropped `gi` entirely some time ago, so it duplicates no AT-SPI
  walking); and generated scripts import only `Capability` and `Role`, no
  error types, so a new exception needs no generator support. `focus_window`
  benefits from the macOS `activate_window` fix without this side changing.
  The audit's own conclusion was that the floor could stay at `0.16.2` and the
  profile at `pyguitest-0.16`, since nothing on this side *requires* the new
  behaviour -- it just degrades better when it is present. `click_via` is what
  moved them anyway; see **Changed**, above.

## [0.8.3] — 2026-10-03

### Changed

- **The pyguitest floor is now 0.16.2.** Two reads behind a recorded click were
  answered from something a reader would not call the live desktop, and neither
  raises on an older install, which is what the floor is for. On macOS
  `Element.text` answered from a memoizing cache, and the resolver's read of it
  is what decides the string a generated `expect_text(..., equals=...)` asserts:
  a field the recording had just written to -- through the script's own
  `set_text`, or by the application -- was described by what it held *before*
  that write. At replay the same cache leaves `expect_text` re-reading one
  value, the opposite of the re-read until timeout it promises. On Linux
  `windows()` listed the override-redirect windows a window manager never takes
  on -- a combo box's drop-down, a menu, the accessibility bridge's own hidden
  toplevel -- each titled after the program and sharing its pid, so `window_at`
  named the popup where the window list names the application's window, 40 asks
  out of 40. Matching a window by pid then saw one application as several
  windows, which is what a resolver resolving a click through both the
  accessibility tree and the window list depends on not happening: it refused
  the element it had resolved correctly, and the click came out as a bare
  coordinate. The generator `PROFILE` stays `pyguitest-0.16`: no emitted call
  changed, and this is the same patch step 0.16.1 was.

### Fixed

- **A click on a GTK3 tree row's disclosure triangle recorded as a bare
  coordinate, so the generated script never opened the row.** The triangle that
  opens -- and closes -- a row is a *single* click in the strip just left of the
  row's cell, measured live at about 30px left of the cell's x and one 18px
  indent further in for each level below the top. That point is outside the
  rectangle AT-SPI reports for the row, so the hit test answers the *view*
  (`tree table 'Folders'`) and the only locator left was a coordinate: the one
  that stops working the moment the window moves. Found by a record -> generate
  -> replay -> re-record round trip against a two-level GTK3 tree on a private
  Xvfb, where the replayed script folded the tree back while the recording it
  was made from held no name for the click at all.

  The resolver now recovers the row from the view's own children -- an
  expandable row whose vertical band holds the point and whose rectangle begins
  to its right -- and the generator renders that click as the
  `expand()`/`collapse()` toggle, decided at replay, that a double click on an
  expandable row already got. The band is read half-open, so the line where one
  row ends and the next begins belongs to the lower row rather than to both. A
  click on the row's *cell* is deliberately untouched: that one still selects,
  which is what clicking the body of a GTK3 tree row does. On the same round
  trip `Documents` and `Reports` now record as named `table cell` elements with
  a toggle apiece, where every triangle click used to be a `tree table
  'Folders'` coordinate.

  A *double* click on the triangle is the one gesture that replays as nothing:
  it toggles the row twice and leaves it as it was, so the pair -- the analyzer
  merges two presses at one point into a single two-count click, without asking
  what either of them landed on -- gets a comment where a line would have been.
  Rendered as the toggle a double click on an expandable row gets, it left the
  row open where the recording left it shut: one toggle, in the wrong
  direction, for a gesture that asked for no change at all. A pair whose row
  cannot be named (`--locators absolute`) keeps the coordinate `double_click()`
  the fallback already renders, which replays both toggles by position rather
  than dropping the gesture.

  One thing the toggle does not reproduce, measured on that round trip and left
  as it is: the triangle click that opened a row *also selected* it, and
  `expand()`/`collapse()` do not, so a recording that ends on a row's triangle
  can come back with that row unselected. Selecting a row is not part of opening
  it, and a `select()` written on the off chance would act where the recording
  did not ask for it.

## [0.8.2] — 2026-10-01

### Changed

- **The pyguitest floor is now 0.16.1.** The release fixes two calls a generated
  script makes, both silent: on Linux `Element.click()` on a GTK switch or
  toggle button did nothing (it offers AT-SPI no `click` or `press` action), and
  the `input` backend's pointer landed one pixel short of every absolute
  position, so a recorded coordinate click missed by one. Neither raises on an
  older install, which is what the floor is for. The generator `PROFILE` stays
  `pyguitest-0.16`: it names the minor series the emitted calls were checked
  against, and no emitted call changed.

- **The package metadata gains the macOS environment facet and a link to
  pyguitest.** The `Environment :: MacOS X` classifier joins the X11 and Win32
  ones -- without it a macOS reader filtering PyPI by environment did not find a
  recorder that has a macOS backend -- and `[project.urls]` links pyguitest,
  whose scripts this writes. Every classifier was checked against the published
  trove list, and the sdist and wheel pass `twine check --strict`.

### Fixed

- **Shift+Left was recorded as Left, so a recorded selection replayed as cursor
  movement.** Shift and AltGr are not counted as command modifiers, because with a
  character key they make text -- `Shift+a` is the letter A. But with a key that has
  *no* text (Left, Home, End, Tab, Return, the function keys) there is nothing for
  them to be making, and `Shift+Left` is a different command from `Left`: it
  selects. The Shift was silently dropped, a three-character selection became three
  cursor moves, and the copy and paste after it acted on nothing -- found when a
  replayed text-editing session ended with different text from the original,
  against a live desktop. A held modifier now makes a non-text key a hotkey, so the
  script says `send_keys("+({Left})")`. `Shift+letter` is still typed text, and
  Ctrl+Shift combinations are unchanged.

- **Every press of Delete was recorded as typing the letter "ÿ".** The X11
  backend decides whether a keysym is text by asking python-xlib's
  `keysym_to_string`, which answers `chr(0xFF)` for Delete (0xFFFF). The recording
  then held a `text_input` of `ÿ` where it should hold a `Delete` keystroke, and the
  script replayed it as `type_text("ÿ")` -- which a scancode backend such as uinput
  refuses, so the whole replay stopped there. Found replaying a recorded
  text-editing session against a live GNOME desktop. The 0xFF00-0xFFFF block is X11's
  miscellaneous keys (Delete, Home, the arrows, F1-F35, the keypad, the modifiers)
  and holds no character, so it is now excluded outright; Latin-1 and the direct
  Unicode block are untouched. A test sweeps the whole block.

- **Typed text was attributed to the wrong field when the recorder fell behind, and
  a password could land in the script in clear.** Keyboard focus is read when a
  typed run is *consumed*, and the read walks the accessible tree -- about 400ms on
  a busy desktop. Behind a backlog it answers where focus is *now*, which after a
  Tab is the next field. Found validating recorded-and-replayed sessions on a live
  GNOME Wayland desktop: a driver typed Name, Tab, Email, Tab, Password at machine
  speed; the recorder fell 1.1s behind, the email was attributed to the password
  field and withheld, the Tab after it to the first field, and the replay script
  asked for a `SECRET_1` that was an email address. The wrong name is the mild
  half. A stale read naming an earlier, ordinary field while a password is being
  typed writes that password into the script verbatim -- the same failure
  `_note_unidentified_text` records happening for real in a network-share dialog.
  Past `NormalizerOptions.focus_max_lag` (0.25s, measured per run at the moment it
  starts) a run now claims no field and is withheld as sensitive, with a note on
  the event and in the script saying the recorder was behind rather than that it
  was a password field, and it no longer pays for the focus read it cannot trust.
  Typing at a human pace keeps up and is unchanged; what is still open is making
  the read cheap or event-driven, which would remove the cause rather than the
  consequence.

- **Late typing is no longer withheld when nothing queued could have moved focus.**
  The rule above failed closed on every run that started past 0.25s behind, and
  resolving a click or a Tab costs 0.2-0.8s, so typing straight after either was
  nearly always withheld: a live recording of a plain form came out with the email
  address as `SECRET_1`, and which fields were masked depended on how fast the
  machine was. Focus moves because input moves it, so a late read is still right
  when nothing that moves focus is waiting. The X11 backend now shows its queue
  (`pending()`), and a late run is trusted when nothing in it is a click, a key
  with no text (Tab, Return, Escape, the arrows) or a key held with Ctrl, Alt or
  Super. It still fails closed when the queue holds any of those, when the backend
  cannot show its queue (Windows and macOS, for now), and past
  `NormalizerOptions.focus_stale_lag` (3s), because input is the only thing the
  queue can speak for -- an application moving its own focus leaves no trace in it.

- **`docs/troubleshooting.md` explains why plain text can come out as `SECRET_n`.**
  The password-field reason was documented in the generated script's comment only;
  the new lag reason above would otherwise look like a bug.

- **`kill`, a dropped SSH session or a closed terminal threw away the whole
  recording, and a signal that did end one could hang it.** Ctrl-C ends a
  recording cleanly -- the tail is collected and the script written -- but
  Python's default for SIGTERM and SIGHUP is to end the process on the spot, so a
  CI timeout, a `kill`, or a terminal window closed mid-recording lost everything
  captured. Found by working through an external audit's abrupt-termination
  questions against the code. Those two signals, and Ctrl-Break on Windows, are
  now handled like Ctrl-C while a recording runs, and the previous handlers are
  restored afterwards. SIGINT is taken over too where it is *ignored*: a shell
  starts a background job (`pyguitest-recorder -o x.py &`, `nohup`, a CI step)
  with SIGINT ignored, Python honours that by installing no Ctrl-C handler, and
  `kill -INT` -- the documented way to stop a recording -- did nothing at all,
  silently. Found when a validation harness started under `nohup` spawned recorders
  that never stopped, each one idle with `SigIgn` showing SIGINT.

  **On X11 the signal no longer raises anything.** The first version raised
  `KeyboardInterrupt` from the handler, as Ctrl-C does, and a recording made while
  the recorder was behind live input then sometimes never stopped: 2 of 9 stops
  hung for over 90 seconds, with faulthandler showing the main thread spinning
  inside python-xlib. An exception delivered asynchronously lands wherever the
  thread happens to be, which for a recorder working through a backlog is almost
  always inside an X request, and python-xlib keeps per-connection bookkeeping it
  does not protect: the interrupted connection then believes another thread is
  still receiving, and the tail collection that reuses it waits for ever. It
  reproduces with no recorder -- interrupt `intern_atom` with an async exception,
  call it again, and three runs in three hang -- so a plain Ctrl-C had the same
  hazard. Now, where `Recorder.cooperative_interrupts` is true (X11), the first
  signal stops capture from a helper thread exactly as the stop key does, `run`
  finishes the backlog capture had already delivered and returns, and a second
  signal gives up on what is left (`Recorder.abandon_tail`), checked between
  events. SIGINT is replaced there whether or not it was ignored. Windows and
  macOS keep the exception, since the hazard is proven only for python-xlib.

  The same exception cost the event it landed in. Twelve `Tab` taps recorded as
  eleven in 7 of 9 stress trials, always exactly one, at a different position each
  time, and never for letters or arrows (cheap to consume) -- the key in flight
  when the signal arrived, aborted mid-event while the recorder was working out
  which window and element it had gone to. The raw capture showed all twelve
  delivered, and replaying that raw stream through the normalizer offline gave
  twelve. It was also why the second recording of a replay kept coming out one
  event short: a dropped drag, a dropped Tab. After the change, 18 of 18 trials
  recorded all twelve and none hung.
  `docs/troubleshooting.md` gains a section on what ends a recording cleanly and
  what cannot.

- **A recording with no element context said so only after it ended.** When the
  pyguitest session could not open, the note -- "clicks will carry bare
  coordinates" -- was printed in the summary after the stop key, by which point
  the whole interaction had been performed for a script of screen coordinates.
  Notes the session already holds are now printed as recording starts.

### Tests

- **Generated scripts are executed, not only read.** `tests/test_replay.py` runs
  the generator's output through `exec` against a real `pyguitest.Session` over
  a fake backend that records what reached it. It pins that an element
  recording reaches the named elements and no coordinates; that a window-relative
  click follows the window to where it now is (recorded at 100,50, replayed at
  300,200, lands at 410,280); that a hotkey leaves no modifier held; and that
  quotes, backslashes, tabs, newlines and non-ASCII text in an element name or
  in typed text arrive unchanged. `validate()` already checked names and keywords
  against the installed pyguitest; nothing ran the result.

## [0.8.1] — 2026-09-30

### Changed

- **`PROFILE` and the `pyguitest` floor both move to 0.16.0, and this is a step
  an older install gets wrong rather than one it merely lacks.** The header a
  generated script carries is a claim about the API its calls were checked
  against, so it follows the pyguitest this generator was last validated against,
  and the floor follows it there — the convention 0.15.0 followed when nothing
  emitted here needed it. 0.16.0 is different: five calls in a generated script
  changed behaviour there. A Windows `gui.tap_key(...)` now carries the scan code
  and extended bit the layout gives the key, where it went out with neither and
  `Home`, an arrow or Right Ctrl arrived as a key no keyboard sends;
  `expect_checked` reads a selected radio button as checked, where it answered
  None and a generated check failed against a button that was plainly selected;
  macOS `double_click()` counts its clicks, where AppKit read two clicks of count
  1 and double-clicking a word selected nothing; `gui.drag(...)` posts drag
  events where it posted moves, which the window server does not deliver as a
  drag at all; and `find_window`/`wait_for_window` name the topmost window, where
  they named the one behind. `window_element()`, whose 4.24s per call is what
  0.15.1's step was about, is 0.11s. An install left at 0.15.1 therefore has to
  move up to run *this* recorder even though most of what it writes would still
  run there — the whole cost, stated rather than discovered. Landing it wants
  pyguitest 0.16.0 *published*, not merely tagged: CI here installs pyguitest
  from PyPI like every other job, so until that release exists the requirement
  cannot resolve at all.

### Fixed

- **A Windows recording begun with Caps Lock on captured every letter in the
  wrong case.** The capture backend keeps its own copy of the keyboard state for
  `ToUnicodeEx` -- the low-level hook is documented as the one place the system's
  copy cannot be trusted -- and that copy started with every toggle off. Caps Lock,
  Num Lock and Scroll Lock are latched, so the key-downs seen during a recording
  say nothing about where they were when it began. Found live on Windows 11: `a`
  pressed with Caps Lock on typed `A` in the application and was recorded as
  `'a'`, so the replay typed the wrong case. The three toggles are now read with
  `GetKeyState` once, when capture starts, and the same keystroke records as `'A'`.

- **Windows of one application were one window to the analyzer.** Sync inference
  keyed a window by its app id alone, which every window of one application
  shares -- every TextEdit window on macOS, where the app id is the owning
  process's name, and every window of one `WM_CLASS` on X11. A second window of the
  same application therefore looked already seen: a pause spent waiting for it to
  open got no `wait_for_window` with the time it actually took, and moving back and
  forth between two of them got no raise, so a replayed click could land on
  whichever was in front. The generator already bound windows by app id, title and
  pid for exactly this reason; the analyzer now uses the same identity.

- **A recording file could put code into the script generated from it.** A
  recording is user-editable JSON -- `--regenerate` exists so one can be trimmed
  by hand, or received from someone else and re-rendered -- and three routes from
  it reached the generated source as code rather than as data. A `Comment`'s text
  or any event's `note` holding a line break ended its `# ...` comment and started
  a line of code. A numeric field that was not a number -- a click's `button`, a
  coordinate, a scroll amount -- was written into the call unquoted, so
  `"button": "1); import os; os.system(...); ("` became a statement. And the
  environment fields shown in the header docstring were inserted unescaped, so
  three double quotes in one closed the docstring early. All three were
  demonstrated with an `os.system` call in the generated file. Loading now checks
  every field against the type it declares (an integer field still takes a finite
  float, which some platforms record coordinates as), comments and notes are
  flattened to one line, and every header line is escaped.
- **A header naming a Windows path produced a script that did not parse, and a
  header holding a run of quotes could still put code into one.** The header
  docstring escaped only a run of exactly three quotes, so `C:\Users\...` in the
  `header` setting put a `\U` into the source -- the start of a unicode escape to
  Python, and a `SyntaxError` -- and four quotes in a recording's own environment
  field (a `desktop`, say) came out as one escaped quote followed by three bare
  ones, which closes the docstring just as surely as three did; five more
  reopened a short string, and the line of code between the two runs landed in the
  generated module as code. Backslashes are escaped, and then every double quote.
- **A recording whose click count was written as `1.0` failed to generate a
  script.** JSON has one number type, so a file that has been through another tool
  can hold `1.0` where the recorder wrote `1`, and the generator repeats the click
  once per count -- `TypeError: can't multiply sequence by non-int`, naming neither
  the field nor the event and landing outside the `ValueError` `--regenerate`
  promises. A whole float is now the integer it says, and a fractional one is
  refused by name. Coordinates keep their floats, which is the different case the
  type check was widened for: they are formatted into the script as numbers rather
  than counted with.
- **On Windows, a menu item chosen by an injected click was recorded as whatever
  was behind the menu.** The recorder names a click when it *consumes* the press,
  and choosing an item closes the menu, so by then the point answered for the
  control underneath: a synthetic click on `Actions` and then on `Do Thing`
  recorded the second as `page tab 'General'`, and the replay never chose the item.
  A person's click is saved by the tenth of a second the button is held; one
  injected by another tool -- recording a replay, which is exactly how the live
  check reads a replay back -- is not. The popup memory that already covered this
  on Linux was switched off on Windows on the reasoning that UI Automation
  hit-tests popups itself, which is only true while the popup is still open. It
  now runs there too, for the shape UI Automation actually publishes (an
  expandable `menu item` on the menu bar, and a `menu` of the same name parented
  by the *window*, whose items are destroyed when it closes -- so they are kept as
  a snapshot). Measured on Windows 11: the same injected clicks now record as
  `menu item 'Do Thing'`.
- **A Windows submenu choice was named for whatever was underneath it.** An entry
  that opens a submenu is an ordinary `menu item`, not a menu owner, so the press
  that opened the submenu spent the remembered popup *without* remembering the one
  it opened -- and the press that chose from the submenu was consumed after that
  had closed too, with nothing left to answer it from. The same misattribution the
  bullet above fixes, one level down, on an item that is a bare coordinate in the
  generated script the moment the window moves. The entry is recognised from the
  `expandable` the snapshot now keeps -- before anything live is read, since over
  UI Automation a read is a round trip -- and the submenu it opened is remembered
  once the popup it came from has been spent.
- **A check recorded on an item in a remembered Windows menu kept no state.** The
  layout kept for a closed popup is a snapshot, and a snapshot carries what naming
  an item needs rather than what reading one gives: no text, no checked state. A
  check made while the menu was still open therefore raised on the first attribute
  read, and the recorder's own rule -- an unreadable state is no state -- dropped
  it to "this is showing", with the live item sitting right there. The live item is
  looked up again for the state and paired with the snapshot by role and name.
- **Touchpad scrolling never reached a Windows recording.** A precision touchpad
  reports a two-finger scroll as a stream of wheel deltas well under one detent
  each, and every report under a whole detent was dropped on its own -- so only a
  mouse wheel's notches were recorded, and a touchpad scroll left nothing behind.
  Fractions are now summed per axis and each whole detent the sum crosses is
  recorded, the remainder carried; a change of direction or a half-second pause
  starts the sum again, so a leftover fraction cannot become a detent nobody
  scrolled. Measured live: six 40-unit reports -- two detents' worth -- recorded as
  two scrolls, where they had recorded as nothing. A button press ends the sum too,
  and that one is not an edge case: the reports either side of a click are close
  enough together to look like a single gesture, so half a detent from before the
  click completed a detent with the report after it, and the scroll was recorded at
  the *later* coordinates -- a point the person had not scrolled at.
- **The test suite now passes on a Mac.** Four tests exercised a Linux or Windows
  rule without pinning the platform, so on a Mac host the code correctly took the
  macOS branch and the tests failed: two about skipping the containment checks on
  a scaled screen (a Mac never reads its scale as a unit mismatch), and two about
  falling back from a composed session (a Mac recording asks for one backend, so
  there is nothing composed to fall back from). They pin the platform they are
  about now; the code is unchanged. Run on macOS 26.7: 941 passed, 0 failed.
- **`max_timeout` now says it has no "no cap" value.** `max_waypoints` takes 0 for
  "uncapped" and `max_timeout` refuses 0 and infinity -- correctly, since the cap is
  what a `timeout=` is clamped to -- but nothing said so, and the two sit next to
  each other. The setting's docstring and `config.example.toml` both do now.

## [0.8.0] — 2026-09-28

### Added

- **`max_timeout` and `timeout_factor` settings, with `--max-timeout` and
  `--timeout-factor` flags.** The analyzer's cap and multiplier on an inferred
  wait were reachable only by hand-editing a generated file, one script and one
  wait at a time -- there was no way to change the rule generation-wide for a
  suite that consistently needs more headroom (CI hardware slower across the
  board) or less (a wait that should fail fast rather than sit out a
  five-minute guess). Both are ordinary `Settings` fields now, threaded through
  `cli._sync_options` and `cli._generator_options` the same way `default_timeout`
  already was, so the generated header's `Timeouts:` line reads whichever
  values were actually applied rather than the defaults. Raising `timeout_factor`
  above 1 reopens the one thing the rounding change below closed -- a wait's two numbers no longer
  agreeing -- so the header now states which rule is in force: "rounded up" at
  the default, "`Nx` the wait the recording observed, rounded up" away from it,
  rather than a fixed sentence that would otherwise misdescribe numbers a raised
  factor no longer matches. Both are rejected at construction if set to
  anything `math.ceil()` in the analyzer cannot use -- `inf` and `nan`, which a
  plain `type=float` CLI flag accepts as readily as an ordinary number, and
  zero or a negative value, which produced a non-positive `timeout=` or
  silently collapsed every inferred wait to the floor with no error at all.
  Checked wherever a value can arrive from, config file or command line,
  before a capture backend ever opens -- and named rather than replaced with
  the default, since a caller's mistake should be reported, not hidden.
- **Every threshold setting under `[analyzer]` now says what it does.**
  `motion_threshold`, `click_interval`, `double_click_interval`, `text_idle`
  and `pause_threshold` carried no docstring at all -- `hover_threshold` and
  the stop/check-key settings beside them did, so these five were the only
  ones in that section a reader had to go find the analyzer code to
  understand. Each now names the exact behavior it gates (click-vs-drag and
  double-click-merge distance for `motion_threshold`; the "held for N.Ns"
  comment threshold for `click_interval`; the merge window for
  `double_click_interval`; the split-into-two-runs gap for `text_idle`; the
  noise-vs-wait cutoff for `pause_threshold`).
- **A settings-time conflict is now rejected rather than silently misbehaving,
  in four more specific ways, on top of the `timeout_factor`/`max_timeout`
  check above.** `Settings.__post_init__` now also refuses `default_timeout`
  the same way (it reaches the same arithmetic and was never checked), a
  `max_timeout` set below `default_timeout` (every inferred wait would
  silently clamp to the cap regardless of what was observed, defeating the
  floor with no error), `motion = "recorded"` or `"verbatim"` without
  `record_motion` (nothing was ever captured to render as a route, so every
  move renders as a plain teleport with no sign the setting did anything), a
  `check_key` that is, chord for chord, the same as `stop_key` (the stop key
  is consumed before normalization ever sees it, so pressing `check_key` in
  that case can never reliably record a check -- it either breaks the stop
  sequence, or completes it and never arrives), and a non-empty `header`
  paired with `include_header = False` (the generator only ever reads
  `header` from inside the block that flag turns off, so a licence or ticket
  number set there was silently never written to any generated script -- the
  exact opposite of what `header`'s own docstring promises).

### Changed

- **Timeouts in a generated script now read as the seconds they are.** A wait is no
  longer multiplied on the way out -- `SyncOptions.factor` drops from 3 to 1 -- and is
  instead rounded up to the next whole second, so a 3.8-second pause becomes
  `timeout=10` (the floor, which is what a short wait always got) and a 12.4-second one
  becomes `timeout=13`. Nothing sits between the number in the call and the comment
  above it any more, which is the point: the two used to disagree on purpose, and a
  reader taking that at face value had found a bug that was not there. The 0.7.0 entry
  below documents the 3x as the policy of the release before this one; the header line,
  the README, `docs/getting-started.md` and `docs/troubleshooting.md` all describe the
  rule that exists now. What the 3x bought was blanket tolerance for a replay machine
  slower than the one that recorded, and it bought it silently -- which is also the only
  reason a timeout was ever unreadable. That tolerance is now a timeout that surfaces,
  and the floor is where the remaining headroom lives: `min_timeout` is ten seconds for
  the hesitation a person leaves in a recording, not for machine speed. The `Timeouts:`
  line a generated file's header carries now reads `seconds; the wait the recording
  observed, rounded up (floor 10s, cap 300s)` -- unless the analyzer was run under a
  custom `SyncOptions`, which that line has never reflected and still does not: a caller
  who raises `factor` gets a header claiming a rounding its numbers no longer have.
- **The ceiling on a single wait moves from two minutes to five.** `max_timeout` is the
  cap the analyzer puts on any one wait it writes, applied after the floor: a 25-second
  pause is `timeout=25`, and a ten-minute one is cut back to 300. Two minutes was the
  wrong number to cut back to -- a desktop under load, a window drawing slowly because
  the machine running the suite is the machine being recorded, is a wait that would have
  passed had the cap not overridden it. With the multiplier gone there is no headroom
  left for the cap to override, so it is purely a limit on a pause that was genuinely
  that long in the recording. It is close to free: a `wait_*` returns the moment its
  condition holds, so a ceiling is only ever spent by a wait that was going to expire
  anyway. The one rule it lengthens with no observed gap behind it is `idle`, whose
  `wait_for_idle` is a guess -- a wrong inference now takes five minutes to fail instead
  of two, and `--no-idle-inference` remains the switch for callers who would rather not
  pay it.
- **Element and idle waits state the cadence they check at.** `wait_for_element` now
  carries `interval=0.5` and `wait_for_idle` `interval=0.2`, pyguitest's own defaults
  written into the file rather than left implicit, so the cadence the numbers beside
  them were tuned against is visible where those numbers are and cannot move under a
  later pyguitest release. Window waits take none, because `Session.expect_window` has
  no such parameter: whether the wait it makes is answered by an event feed or by a poll
  is pyguitest's decision, and it makes it on two things at once. The feed exists on five
  backends -- GNOME Shell, KWin, niri, sway and Windows -- and two of the three platforms
  this recorder captures on are not among them: an `AXObserver` on macOS is a later phase,
  and no X11 session has a `WINDOW_EVENTS` backend at all, so a window wait polls at
  pyguitest's own default on both. An `app_id` wait polls on *every* backend, feed or no
  feed, and that is the form this generator writes on XWayland. An earlier draft of this
  entry said the feed answered window waits on "a backend offering `WINDOW_EVENTS`" and
  left it there, which reads as the rule rather than as the exception it is -- the same
  wrong sentence had also been written into `_WAIT_INTERVAL`'s own docstring, and the two
  are corrected together.

### Fixed

- **The README's links were dead on PyPI, and the sdist carried none of the pages they
  name.** The package page is where most people meet this tool, and every `docs/...`
  cross-reference in its README was relative. PyPI serves that one rendered file and no
  repository files beside it, so each one was a 404 there while working exactly as intended
  in a checkout -- which is why it went unnoticed. They are absolute URLs now,
  `[project.urls]` gained the `documentation` and `changelog` entries pyguitest already
  declared (two routes the PyPI sidebar was missing), and this package gained the
  `MANIFEST.in` it had never had at all: setuptools infers README, LICENSE,
  `pyproject.toml` and `tests/` and infers nothing else, so `docs/`,
  `config.example.toml` and `scripts/` existed in the repository and in no sdist, which
  a distro packager finds out by running this suite out of one. `tests/test_docs.py` now
  holds all three: the README may carry no relative file link, every absolute link into
  this repository must name something that exists, and every page these tests read has to
  be covered by `MANIFEST.in`.

- **`--help` now names the three modes, one of which is not a flag.** Recording is what
  happens when no flag is given, and `--doctor` and `--regenerate` are flags rather than
  subcommands, so the listing offered forty options and never stated what the tool does by
  default: the one thing a reader opens `--help` for was the one thing it did not answer.
  An epilog says it, and `tests/test_cli.py` holds the three names to the parser.

- **`docs/getting-started.md` taught one platform's install and said nothing about the
  only permission that stops a macOS recording.** Its quickstart install line was
  Linux-only, so a Windows or macOS reader was handed a command with the wrong extras on
  the first line of the page; all three are shown now, and the replay line names the
  interpreter each platform has rather than assuming `python3` is on every `PATH`. The page
  also had nothing to say about the grant, which is the one thing that beats every package
  on macOS: it is Accessibility, TCC composes `kTCCServiceListenEvent` from it rather than
  keeping a row of its own, so **Input Monitoring says "No Items" on a machine where
  recording works** -- measured on macOS 26, and now written down beside `--doctor`,
  including the fact that a grant applies to processes started after it was made.

- **Unsupported keyword arguments in generated scripts are now reported as
  `INVALID`.** `validate()` held every `gui.*` call to the installed
  `Session`'s method names and stopped there -- so a call to a method that *does* exist,
  carrying an argument it no longer takes, went out unchallenged. The name is right, the
  file compiles, and the failure waits for a replay machine to reach that line: `interval=`
  on a wait that dropped the parameter, or a `within=` spelled for a factory that never had
  one. It now reads each emitted keyword against the installed signature as well, which is
  the same check one release later and the quiet half of an API moving --
  `tests/test_generator.py` writes `cadence=1.0` into a `wait_for_element` call and expects
  the complaint, and holds `_WAIT_INTERVAL`/`_IDLE_INTERVAL` to the defaults of the two
  calls they are written into, since both of those sentences were prose until now. The check
  covers `gui.<factory>(...).<method>(...)` as well as `gui.<method>(...)` -- an Element
  method call missing its own signature check would have been the same quiet failure one
  level down -- and a `*args` parameter's name (`require(*capabilities)`) is no longer
  accepted as a keyword, since Python refuses one regardless of whether the name matches.
  The keywords are read off `Session` and `Element` themselves rather than off a list, so no
  part of this can fall behind the library it is checking.
- **The header's `cap` is now the ceiling the analyzer applied, rather than a literal.**
  The `Timeouts:` line stated `cap 300s` as a string while the floor beside it was derived
  from the options, so raising `SyncOptions.max_timeout` -- the number the analyzer cuts a
  long wait back with -- left every generated file advertising a ceiling its own timeouts
  were no longer held to, and the test that appeared to hold the two together compared the
  literal against the dataclass default and could only pass. The cap travels the way the
  floor does now: `cli._generator_options` asks the analyzer's own options for it, and
  `tests/test_generator.py` and `tests/test_cli.py` hold the generator's default and the
  CLI's wiring to `SyncOptions` respectively.

- **`element_context = False` silently defeated `locators = "element"` (the
  default) with no explanation anywhere in the recording.** Turning off
  element resolution at capture time makes every event's `element` field
  `None`, so a generator asking for named locators has nothing left to
  prefer and every click and text entry falls back to a bare coordinate --
  correct, but previously undiagnosed: the header's own note mechanism
  already covered a resolver that *failed* to find elements, and said
  nothing when a user had turned it off on purpose but forgotten the
  generator was still asking for names. `Recorder._open_session` now adds an
  "element context off" note whenever this combination occurs, the same way
  it already does for `window_context`.

- **`window_context = False` was a silent no-op on macOS whenever
  `element_context` stayed on (the default) -- confirmed live, every click
  still carried a window.** `DesktopResolver._window()` looked up the window
  under a point unconditionally; on Windows and Linux a session composed
  without the window half simply cannot answer that query, so the setting
  worked there by accident of session composition rather than by being
  checked. macOS composes one backend for both halves, and that backend
  answers window queries regardless of `window_context` -- so with element
  resolution left on, nothing changed. A new `DesktopResolver.resolve_windows`
  field (wired from `Settings.window_context`) now gates the one place
  `_window()` is called from, on every platform, so the setting is honest
  everywhere rather than correct by coincidence on two of three.

## [0.7.0] — 2026-09-27

### Changed

- **`Development Status :: 4 - Beta`, up from `3 - Alpha`.** The classifier had
  carried its own comment withholding the promotion on coverage -- every piece
  working end to end, the note said, was not the same as the coverage `4 - Beta`
  claims -- and that note is retired with the change. What the row claims is what the
  0.6.0 entry below describes: a capture backend on each of Linux, Windows and macOS,
  and the resolver and `SysListView32` click fixes those live runs landed against.
  pyguitest's own list has carried `4 - Beta` for the same reason.
- **The keyword list was missing two names the metadata around it already uses.**
  `xwayland` joins `x11` and `macos` — an XWayland session is exactly what this
  records, and the description names it — and `bsd` joins `freebsd`, which the
  classifiers list as a supported platform.
- **`PROFILE` and the `pyguitest` floor both move to 0.15.0.** The header a generated
  script carries is a claim about the API its calls were checked against, so it
  follows the pyguitest this generator was last validated against; pyguitest's 0.15.0
  is that release. The floor follows it there, which is one step past what the version
  before this one argued: nothing this generator emits needs 0.15.0 -- the macOS
  resolver still reads through the same Accessibility backend and translates its key
  names through the same `macquartz` vocabulary -- and a script generated here still
  replays under 0.14.0. The floor is held to the release the output was verified
  against rather than the oldest that might work, because that is the only version the
  check behind it can speak for, and an install left at 0.14.0 therefore has to move up
  to run *this* recorder even though the scripts it writes would still run there. That
  is the whole cost, stated rather than discovered. Landing it wants pyguitest 0.15.0
  *published*, not merely tagged: CI here installs pyguitest from PyPI like every other
  job, so until that release exists the requirement cannot resolve at all and the
  profile test compares the header against 0.14.x, red for a reason that has nothing to
  do with this change.
- **A generated script now says what its timeouts are in.** Every file opens with
  a `Timeouts:` line — `seconds; 3x the wait the recording observed (floor 10s,
  cap 120s)` — because the two numbers a wait carries disagree on purpose: the
  comment above it reports the pause the recording actually took ("the recording
  waited 3.8s here"), and the call beside it allows three times that. Read
  together with nothing to explain them, that pair looks like a bug, and the
  README's own example was read exactly that way — which is what turned this up.
  Both pages that quote the example now say which number is which, and the
  header line's three numbers are held to the scaling `SyncOptions` actually
  applies, so the prose cannot drift from the code under a green suite.

## [0.6.0] — 2026-09-26

### Added

- **`macos`: capture on a Mac through a `CGEventTap`.** The third capture backend,
  and the one ADR 004 in the pyguitest checkout orders after its Accessibility read
  path: a listen-only tap on the HID tap, whose callback is translated into the same
  `RawEvent`s XRecord and the Windows hooks produce. Pointer, buttons, drags, scroll,
  keys and modifiers are all covered, keys are named with X11 keysyms (`Return`,
  `Super_L`, `bracketleft`) so the rest of the pipeline -- `stopkey`, `normalize` and
  the generator's `send_keys` strings -- needs no Mac-specific spellings, and scroll
  passes `kCGScrollWheelEventDeltaAxis1`/`2` straight through so a recorded scroll
  replays with the same sign through `Session.scroll(dy=)`.
- **The permission question is asked, not inferred.** `unavailable_reason()` creates
  and releases a probe tap, because that is the whole answer: measured on macOS 26.7,
  `CGEventTapCreate` returns a live tap on a machine whose only grant is Accessibility
  and `NULL` without one, TCC composing `kTCCServiceListenEvent` from Accessibility
  rather than filing a row of its own. The sentence a reader gets names that pane.
- **`backend = "auto"` on a Mac means the tap**, not `xrecord`, for the reason it means
  `win32` on Windows rather than an X server that happens to be running: XQuartz is an
  X server, and recording its clients would be a fraction of the desktop with no error
  to show for it. `backend = "macos"` is also accepted by name.
- **A `macos` extra**, pointing at `pyguitest[macos]` rather than naming PyObjC's
  distributions a second time, so the requirement cannot drift from the library's.

### Changed

- **The `pyguitest` floor moves to 0.14.0** — the release whose Accessibility backend
  the macOS resolver reads windows and elements through, and whose `macquartz` key
  vocabulary the tap's names are derived from. `PROFILE` moves with it: the header's
  `Profile: pyguitest-0.14` is what tells a reader which API a generated script was
  written for, and what `--regenerate` re-renders against. The reasoning is in
  `pyproject.toml` beside the earlier bumps.
- The package description, keywords and `--display` help name macOS, which had been
  X11 and Windows only since the win32 backend landed.

### Fixed

- **A tap the window server switches off was ignored.** `kCGEventTapDisabledByTimeout`
  and `kCGEventTapDisabledByUserInput` are not mask bits and are not in `_TAPPED`, so the
  callback handed them to `_translate`, which answered `None` -- and a disabled tap is
  not called again, so a recording that hit one would have gone on capturing nothing at
  all, with no error and nothing in the log. `_re_enable` answers both now, and only
  while the run is live. Measured over five live runs on a granted macOS 26.7 Mac: what
  actually arrives is the user-input one, once, after `stop()` had disabled the tap
  itself, with every event already delivered -- 48 of 48 posted events, including across
  a three-second gap between two bursts. The guard is what that measurement buys, since
  putting the tap back during teardown would fight the teardown it is part of.

- **Every special key recorded the window server's control code as typed text.** A
  `Recorder` run against a live Mac desktop -- the first, see below -- captured `Left` as
  `'\x1c'`, `Return` as `'\r'`, the forward delete as `'\x7f'`, the function keys as
  `'\x10'`, and AppKit's private-use range (`U+E000`-`U+F8FF`) for the keys it has no
  character for. `CGEventKeyboardGetUnicodeString` answers for *every* key event, and a
  control code is not text: carried through, `'\x1c'` reaches the generator as typed text,
  and a script that types `'\x1c'` types nothing like a Left arrow. Measured over the
  113-event control sequence: `_typed` now refuses anything below space, the forward-delete
  code and the private-use range, so every special key carries `text=''` and only real
  characters carry text -- the rule `x11`'s `_printable` already applied to X11's own
  control codes.

- **A generated script could not replay on the Mac it was recorded on.** The header's
  `pyguitest.connect()` had no backend list, and on a Mac the default ordering answers with
  the Accessibility read path: `macquartz` is `opt_in` and sits second in the band order on
  purpose, so the script failed its own `require(Capability.KEY_EVENT)` before posting a
  single key. `_connect(state)` names `["macquartz", "macos"]` on macOS and leaves every
  other platform on the bare call, in the generated header and in `--regenerate` both.

- **A Mac recording had no window or element context at all.** The context the
  resolver asks pyguitest for is composed per platform -- `win32` + `uia` on Windows,
  `x11` + `atspi` everywhere else -- and macOS was still on "everywhere else" after the
  capture backend landed. A Mac has neither an X server nor an accessibility bus, so
  `connect` raised, the resolver was built with no session, and every click in a
  recording came out `window: null, element: null` behind a note reading *"no pyguitest
  session on $DISPLAY (backend 'atspi' cannot drive this session); clicks will carry
  bare coordinates"* -- a display and a bus a Mac does not have, on top of losing the
  names the tool exists to produce. A Mac now asks for **`macos`**, the one backend
  there that answers both halves (`WINDOW_AT_POINT` and `ELEMENT_GEOMETRY` out of the
  same session), so `Recorder._context_backends` names one backend on that platform
  instead of a pair. Measured on the same granted macOS 26.7 Mac, before and after:
  `probe_context` went from `windows: False elements: False` with that note to
  `windows: True elements: True` with **no notes at all**, and a live record → replay
  round trip now generates `gui.expect_window('e2e_doc.txt', timeout=10)` with
  window-relative coordinates, where the pre-fix run's script had a bare `gui.click()`
  and the comment "nothing resolved a window for this point when it was recorded".
- **Notes a Mac reads are written for a Mac.** Six of them named machinery only Linux
  has, and every one was unreachable before the fix above and would have been visible
  afterwards: "on the recorded display" is now "in this recording" (three call sites,
  including the stacked-window sentence, which no longer says "on this display"),
  `NO_AT_BRIDGE` and `org.a11y.Status.IsEnabled` are Linux-only notes behind a new
  `DesktopResolver._atspi`, the session type the wording reads is built as `DARWIN`,
  and `--no-element-context`'s help no longer promises AT-SPI. The one note that had
  to be *added*: a session with no `ELEMENT_GEOMETRY` on a Mac names the Accessibility
  grant, because without it the window half still answers and a reader would otherwise
  go looking for a backend that is working perfectly.
- **A stray `DISPLAY` no longer reaches a Mac recording's header.** Installing XQuartz
  puts `DISPLAY` into the login environment, so a Mac recording its own desktop would
  have carried a display it recorded nothing from -- the mirror image of the Windows
  bug the same code already fixed for Xming and VcXsrv. `xrecord` on a Mac keeps it,
  for the reason it does on Windows: that recording really is of an X display.
- **`Screen.scale` on macOS no longer switches the geometry corroboration off.** The
  scale is DPI/96 wherever it is reported, and on a Mac that is a property of the
  panel rather than a statement about coordinates -- the live machine's display answers
  **0.75**. AX extents, `CGWindowList` and the event tap all report points there, so
  the containment checks that reject a toolkit's nonsense rectangles now run on a Mac
  instead of being skipped as uncomparable. `_any_screen_scaled` says so, and
  `test_a_scaled_screen_on_a_mac_is_not_a_unit_mismatch` pins it against the X11
  behaviour it is exempted from.
- **A Windows hook Windows removed behind the recording's back is noticed now, and the
  recording says so.** `WH_KEYBOARD_LL`/`WH_MOUSE_LL` are dropped silently when a
  callback misses `LowLevelHooksTimeout` (300ms by default), and that was the one
  failure this backend could only *document*: the hook stops being called, and the
  callback -- the only part of the process the platform speaks to -- cannot notice its
  own absence. The session can. `GetLastInputInfo` is maintained for idle detection
  whether or not a hook exists, so `Win32CaptureBackend._unseen_input_seconds` compares
  "time since the system last saw input" with "time since a callback last ran", and the
  difference between those two ages *is* the input that went unrecorded. A heartbeat
  asks once a second and records the answer as `hook_lost_seconds`, which the recorder
  turns into a note on the recording (`_hook_lost_note`) naming the mechanism, the size
  of the gap and what to try next -- instead of a script with a hole in it reading as
  complete. It says *may* be missing rather than naming a cause, because input on a
  desktop these hooks cannot see (a UAC prompt, the lock screen, a dropped RDP session)
  advances the same clock in the same way. Proved live by
  `scripts/win32-hook-health-check.py`: on a real Windows 11 desktop the control run saw
  the hooks fire and reported nothing, and 2.7s after the mouse hook was removed behind
  the backend's back the heartbeat said so. Periodic re-installation is still not
  attempted -- whether re-installing restores a silently-removed hook is unmeasured, and
  this heartbeat is what would verify it -- so the state is *reported* rather than
  guessed at.
- **`scripts/win32-live-capture-check.py` was cutting the end off its own recording, and
  blaming the generator for it.** The drive's whole sequence takes about 92 seconds --
  fixed settling sleeps plus pyguitest's -- and the watchdog that exists to stop a *hung*
  drive was set to 90, so it fired during a healthy run. The probe's last click never
  reached the hook, and the run reported the consequence three steps later: *"the generated
  script does not name role=Role.TREE_ITEM, name=\"Q1\""*, which reads as a resolver or
  generator defect and is neither. The backstop is 180 seconds now, it prints why it fired,
  and a run it fires in says so in its own list of problems. The same run also had nowhere
  to keep the session JSON -- `round_trip` writes one to a temporary directory and deletes
  it -- so there was no raw stream to compare the finished recording against, which is the
  only thing that tells "the hook never saw it" apart from "the analyzer dropped it". A new
  `--save-session PATH` writes exactly what the command line's flag writes, raw stream
  included.
- **A `MacosCaptureBackend` stopped right after starting could leave its tap thread
  parked forever.** `start()` created the tap and returned as soon as the capture
  thread had been asked to run; the thread itself only learns its own run loop's
  identity (`CFRunLoopGetCurrent()`) once it actually starts executing, and `stop()`
  reads that same `self._loop`/`self._source` to unwind it. A `stop()` landing in the
  gap between those two moments found `None` for both, so it disabled the tap (input
  stopped arriving) but had no run loop to tell `CFRunLoopRun()` to return -- the
  thread stayed blocked in it, `thread.join(timeout=2.0)` always timed out, and the
  daemon thread leaked for the rest of the process. Found by code review rather than a
  live run: the window is a race, not a reliable repro, and `win32`'s own `_ready.wait()`
  pattern already existed for the identical problem there. `start()` now blocks on the
  same kind of event until the capture thread has recorded its run loop (or failed
  trying to), which is what closes the window rather than narrowing it. Verified live on
  the same granted macOS 26.7 Mac: 30 back-to-back `start()`/`stop()` cycles with no work
  between them -- the exact shape that used to race -- held the worst `stop()` to 7ms and
  left the thread count exactly where it started, and a capture backend built the same
  way still delivered real injected motion events (`macquartz` posted, the tap read them
  back) once running.
- **`hook_lost_seconds` could report a gap from a recording that already ended.** Nothing
  reset it between one `Win32CaptureBackend.start()`/`stop()` cycle and the next on the
  same object, and `_watch_health` returns for good the moment it finds a gap -- so a
  backend reused for a second recording after its hooks were dropped once would carry
  that stale answer forward and never check again, reporting a hole in a recording whose
  hooks never missed a beat. `choose_backend` builds a fresh backend per `Recorder.start()`
  today, so this was not yet reachable through the CLI, but `start()` resets the field now
  rather than leaving a trap for the next caller that reuses one. Verified live on Windows
  11: one backend run through two cycles, mouse hook removed by hand with real injected
  motion in both -- the first correctly reported `hook_lost_seconds = 2.01s`, and the
  second, with the hooks intact, started at `None` and stayed there through two more
  seconds of real motion, instead of carrying the first cycle's answer forward.
- **A recorded click on a `SysListView32` row could come out with no working route on
  Windows, and which of two symptoms it showed was down to luck.** Report-view list
  rows publish two accessibles at the same point: the row itself (role "list item",
  with a real `invoke`/`select`), and the cell's own text, hit-tested more precisely at
  the exact centre, whose action list flip-flops between empty and a bogus "do default
  action" -- the same universal MSAA-bridge fallback pyguitest's `uia._CLICK_IS_AN_EXPAND`
  was written for a combo box. Empty, `click_by_pointer`'s coordinate fallback reached it
  fine; offered-and-refused, the click ladder's loud-failure policy correctly reported it
  as a failure, since a published route refusing is supposed to be reported rather than
  silently downgraded -- so the same recorded line, `gui.element(role=Role.TEXT,
  name="Gamma").click()`, worked or raised `(-2146233079, ...)` depending on which
  accessible the shim felt like answering with that run. `DesktopResolver._live_at` now
  recognises the shape structurally -- a "text" element whose actions are *exactly*
  `["do default action"]`, with a "list item" parent -- and names the row instead,
  before anything is ever invoked, so a recording writes `gui.element(role=Role.LIST_ITEM,
  name="Gamma").click()` and never hands the flaky text leaf to the shim at all.
  Windows-only, and scoped as narrowly as the combo-box fix it parallels: a text element
  that genuinely offers a real action, or has no list-item parent, is left exactly as it
  was. `docs/developers/status.md` has the two live runs that found it and the one that
  closed it.

### Live

Everything above is fake-driven on CI, and the capture path has now been run against a
live window server too: on a granted macOS 26.7 Mac, over SSH, with a child process
posting through `pyguitest.backends.macquartz` -- the tap skips the installing process's
own events, so the source has to be another process. Nine events translated, including
text (`(1, 'a')` for a letter and `(1, '\x7f')` for the forward delete), scroll at the
sign it was posted with, and every one reporting `injected=False`, which is what that
field is on a platform with no injected bit to read. `CGEventKeyboardGetUnicodeString`
is no longer the unverified call, and the three pyguitest-side bugs this found --
fifteen key names the tap emits that `macquartz` could not press, the `Delete`/`delete`
collision, and a replayed modifier being captured as a *release* -- are all fixed in the
pyguitest 0.14.0 this repository's floor named at the time. `docs/developers/status.md`
carries the numbers.

**Then a whole session: recorded, generated, replayed, and recorded again.** Same Mac,
same day, with the same arrangement of a child process posting through `macquartz`. A
113-event sequence covering every special-key family, the modifier chords and every
pointer verb ended by posting the stop chord, which is the live test of stop recognition
through a tap. It normalised to 35 events, the generated script replayed cleanly through
`connect(backend=["macquartz", "macos"])`, and that replay was captured by a second run
through the same tap. The two generated scripts are 98 lines each and differ in 13: one
`gui.wait(0.16)` and its comment, which the replay's own tighter pacing did not warrant,
and five `gui.wait()` values that moved by 0.01-0.02 s. Remove the waits and the two
bodies are identical -- including `gui.drag((454, 204), (554, 234))`, `gui.scroll(dy=-3)`,
`gui.scroll(dy=5)`, `gui.scroll(dx=3)` at the magnitudes and signs that were posted, and
`^(a)`, `%(+({Up}))`, `%(^(+(a)))` for the chords. Both runs normalised to the same 35
events, which is why the scripts match at all: the raw streams differ in four ways a
reader should know about. Layout-independent typing posts every character on keycode 0, so
a tap reads `key_press 'a' 'b'` where the recording has `key_press 'b' 'b'` -- the text is
right in both, and that keysym is `macquartz.type_text`'s documented trade. Modifier
transitions arrive in a different order inside a burst. A chord's own key carries its
letter in the replay, where the recording read `''` because the control code was refused.
And the replay's `drag` interpolates 38 motion events where the sequence posted 7, which
is most of the 113-versus-141 raw difference.

The macOS context was checked on the same granted macOS 26.7 Mac over SSH the capture
work used, with the pre-fix recorder and its own generated script kept for comparison
(`~/before/`): `probe_context`, a `Recorder` run against an open TextEdit window, and
that script replayed and re-recorded through the tap. What the run cost, measured on
that machine: `windows()` 15 ms, `window_at()` 11 ms, `element_at()` 1 ms,
`active_window()` 12 ms and `focused()` **190 ms** at the median -- the last of which
is why a Mac recording that resolves its text targets falls seconds behind live input
and says so in a note. pyguitest's `screens()` was broken on a real Mac the whole time
(see pyguitest's own `0.14.0`), which is what the run's environment block
reported as `capability probe failed: CGGetActiveDisplayCount`; with that fixed, the
recorder's screen block now arrives on macOS too.

The Windows side was re-run against a real Windows 11 desktop on the same day, twice:
`scripts/win32-hook-health-check.py` (new, and the live half of the heartbeat above)
passed -- the control run saw the injected motion with no gap reported, and the gap was
reported 2.7s after the hook was removed by hand -- and
`scripts/win32-live-capture-check.py` recorded the probe window's full control set,
generated a script, validated it clean and found it re-rendered identically, with **no
hook-loss note** in either run, which is the heartbeat not crying wolf under a real
desktop's input. Its replay half stopped on a combo box, reproducibly, and that turned out
to be pyguitest's to fix: `uia.Element.click` had no route for a control whose click *is*
an expand, and pyguitest 0.14.0 gives it one -- see that package's CHANGELOG and
pyguitest's `docs/validation.md`. The check was re-run the same day with that in place, and with the
two bugs above fixed so the capture is whole: **the replay passes the dropdown line** and
carries on through the recorded sequence, stopping further in at a `SysListView32` cell
whose only advertised action is the same MSAA shim that then declares none. That one is
recorded, named and left open rather than papered over -- what to render for an element
whose only action is a shim is this package's decision -- and
`docs/developers/status.md` has the details.

### Not yet done

Human input. Nothing a person did has been through the tap: every event measured here was
posted, which is not the same as arriving from HID, and provenance and modifier-flag
behaviour are exactly where the two could differ. One gap sits beside it, recorded in
`docs/developers/status.md`: a recording made on a Mac still resolves no window or element
for its clicks, so it names bare coordinates where a Linux or Windows recording names
`Window`/`Element`.

## [0.5.0] — 2026-09-24

### Fixed

- **Text typed through a keycode remapped per character could record as
  the wrong characters, or none.** `xdotool type` types anything outside
  the base layout by remapping one spare keycode to each character in
  turn, and a key event was decoded against the server's mapping at the
  moment the pump reached it -- by then often a later character's, or the
  layout restored after the last one. Found reviewing the remap fix below,
  then confirmed on a private Xvfb with the pump held back while
  `xdotool type "héllo你好ßü"` ran: the recording read `hllo`. The two remap
  requests, `ChangeKeyboardMapping` and `SetModifierMapping`, are now
  recorded in the same ordered stream as the key events and applied to a
  mapping kept here once the server's `MappingNotify` confirms them, so
  each press is decoded by the mapping in force when it was made: the same
  run now records `héllo你好ßü` exactly. A remap no core request explains --
  XKB, which is how `setxkbmap` and a desktop's layout switch work -- is
  still read back from the server when its notify arrives. This also drops
  the round trip every key event used to make to look for a remap.

- **Every recorded click fell to a coordinate on Windows -- `Element.click()`
  was never once named for it.** `ElementRef.clickable` checked the
  element's own `actions` for `"click"` or `"press"`, matching
  `AtspiBackend.Element.click()`'s own fallback -- a GTK measurement, with
  no Windows counterpart. UIA's `Element.click()` answers to a different
  vocabulary entirely: `"invoke"`, `"toggle"`, `"do default action"`, never
  `"click"` or `"press"` -- confirmed live against the win32 probe window in
  this repository, where a push button, a checkbox and a page tab each
  publish `invoke` and/or `do default action` and none of them ever
  publishes `click`. So `clickable` read False for literally every element
  on that platform, and a script recorded there named nothing: `Element
  .checkbox("Enable feature")` existed, addressable and correctly
  resolved, and every click on it still rendered as a bare
  `gui.move_mouse(...)` / `gui.click()` pair. Found the way the `selectable`
  gap in the entry below was: record a session against the win32 probe
  window and read the script it generated. `clickable` now recognises both
  vocabularies.

- **The press that opened a drop-down was recorded as a click on an item
  inside it, and the replay crashed.** A press is resolved when it is
  *consumed*, which is after the application has reacted to it -- so a click
  that opens a combo box is asked about at a moment when the popup is already
  on screen and over the point that was clicked. GTK positions a combo's popup
  so the selected item sits on top of the combo and publishes those items as
  children of the combo itself, so `element_at` answers with the item: smaller
  than the combo, equally covering the point, and with no stacking order to
  tell them apart. Found driving a real GTK combo box: the opening press
  recorded as `gui.menu_item("Alpha").click()` -- an item nothing had chosen --
  and the replay raised `ValueError: Attempting to generate a mouse event at
  negative coordinates: (-2147483647, -2147483647)`, because a closed popup's
  items report AT-SPI's unplaced sentinel. It cascaded, too: `_popup_at` only
  recognises a popup whose opening it saw, and this one registered no owner,
  so the press that *did* choose an item went unnamed as well. The press is
  now attributed to the nearest ancestor that is not itself part of a popup --
  the combo box -- and the popup is remembered on the way past, so the choice
  after it resolves normally. The same interaction now records as
  `gui.dropdown("Size").click()` then `gui.menu_item("Gamma").click()`, and
  replays clean.

  Two limits on that, from review of this change rather than a live run: the
  recovered owner has to be a control that opens a popup (a combo box or a
  menu) -- walking up from a menu item the resolver never saw open could
  otherwise land on the menu bar and name *that* for the click -- and it is
  treated as coming from the popup still on screen over it, so the
  same-process toplevel check below does not reject it because the window
  under the point is that popup rather than the combo's frame.

- **`--doctor` said "ready to record, and clicks will be named" on a session
  where no GTK3 or Qt application could be named at all.** `NO_AT_BRIDGE` --
  exported by plenty of shells, containers and IDE terminals to silence GTK's
  "couldn't connect to accessibility bus" warning -- stops GTK3 and Qt
  registering with the bus at startup, so an application launched from such a
  shell to be recorded publishes nothing. The element probe cannot see it: the
  desktop's own components registered when the session started, long before
  the variable was in anyone's environment, so the tree has children and the
  probe passes. Found on a MATE session where `--doctor` gave that verdict and
  a `mate-calc` launched from the same environment never appeared in the tree,
  while pyguitest's own `doctor` named the variable in the same minute. The
  recorder now reports it too -- in `--doctor` and in every recording's notes --
  and the verdict says "a GTK3 or Qt application that inherits NO_AT_BRIDGE
  will have no click named" rather than contradicting the note three lines
  above it. Stated as the risk rather than the outcome, deliberately: the
  recorder reads its own environment as a proxy for the one the application
  was launched in, and a real run that launched the application without the
  variable did name every click.

- **A click resolved to the wrong toplevel's element whenever a process owned
  two overlapping windows.** `_belongs`'s process check treats a matching pid
  as proof an element belongs to the window resolved under the same point --
  true for a single-window application, but one process routinely owns
  several toplevels at once, most commonly a dialog and its parent. Found
  live: mate-calc's Help > About opens a second window almost the same size
  as `Calculator` and at the same origin, both pid-identical, and a click on
  the About dialog's Close button resolved to `Calculator`'s own `=` button
  instead -- the window was named correctly (window lookup uses real X
  stacking order), but AT-SPI's hit test has no concept of one window being
  stacked above another window of the *same* process, so it answered from
  whichever toplevel's tree it reached first. `path` -- the element's own
  ancestry, already captured for locator disambiguation -- carries the
  (role, name) of the toplevel the element is actually nested under, and now
  settles it: a same-pid element whose own path names a different toplevel
  than the one resolved is refused, the same way an element from a different
  process stacked underneath already was, with a note explaining why.
  The toplevel name read from `path` is stripped before it is compared, the
  same way the window title it is compared against already was: backends
  disagree on trailing whitespace, and a trailing space was enough to refuse
  an element from the very window clicked.

- **Typing anything outside the base X keyboard layout was captured as
  nothing at all.** `xdotool type` (and several input methods) type such a
  character by remapping an unused keycode to it via `XChangeKeyboardMapping`
  and pressing that keycode -- and this backend's keysym lookups run against
  a connection whose local keymap cache is built once and never refreshed,
  because nothing here ever read that connection's own event queue for the
  `MappingNotify` the server broadcasts on every remap. Confirmed live:
  recording real Chinese text typed into gedit captured every keystroke as
  keysym `0x0` with no text, and the generated script called
  `gui.tap_key("0x0")` four times instead of typing anything. Two fixes,
  found together: `_resolve_keysym` now drains and applies any pending
  `MappingNotify` before every lookup, and `_printable` now decodes ICCCM's
  direct-Unicode keysym block (`0x01000000 + codepoint`), which
  `Xlib.XK.keysym_to_string` never covered and which is exactly where a
  character with no legacy X keysym of its own -- all of CJK, among others --
  lands. Re-run after both fixes: the same recording produced
  `gui.type_text("你好世界")`, and replaying it into a fresh gedit read back
  the same text through AT-SPI. The same shape of bug as the Windows
  `VK_PACKET` fix below, on X11 instead.
  A remap that moves AltGr itself -- which modifier bit `Mode_switch` or
  `ISO_Level3_Shift` is bound to, or which keycode carries it -- now also
  re-reads the group-switch mask, which was found once at start and would
  otherwise keep reading every AltGr press after such a remap as group 1.

- **A recording made on a private Xvfb reported the developer's own desktop
  environment.** `scoped_environment` strips `WAYLAND_DISPLAY` so a recording
  of X clients is not described as a Wayland session, but never stripped
  `XDG_CURRENT_DESKTOP`/`XDG_SESSION_DESKTOP`/`DESKTOP_SESSION` -- variables
  scoped to the *login session*, not to any one X display. Found live:
  recording through `--display :99` from a MATE session put
  `XDG_CURRENT_DESKTOP=MATE` into the scoped environment unchanged, and the
  generated script's header read `Recorded on: x11 (other, MATE)` for a bare
  Xvfb with no window manager and nothing resembling MATE running on it.
  Those three variables are now dropped whenever `display` names a server
  other than the ambient one, since unlike `DISPLAY` there is no override to
  put a correct value in their place -- a private Xvfb cannot be asked which
  desktop environment it belongs to, because it does not belong to one. Left
  alone recording the desktop you are sitting in front of, where the
  variables are exactly what they claim to be.

### Changed

- **A recorded double click that opened or closed a tree row, a notebook
  page, or another disclosure control now comes out as an `expand()`/
  `collapse()` toggle on the named element, not `double_click()`.** Measured live
  on a GTK3 GtkTreeView: double-clicking a tree row *selects* it -- it does
  not expand, so the script this used to generate replayed clean and did
  nothing to the tree. A double-click on a Windows tree row happens to
  expand it, which is exactly the kind of agreement-by-accident that stops
  holding the moment a script recorded on one platform runs on the other.
  This needed pyguitest's new `Element.expand()`/`collapse()` (see that
  repository's changelog). Replayed for real against the same window after
  recording: the generated `expand()` opened the row and its children where
  the raw double-click recorded to produce it had only selected the row.

  Which of the two is called is decided at replay -- `collapse()` if the
  row is open, `expand()` if not -- rather than fixed from the `expanded`
  the recording captured. That read was meant to be the state before the
  click, and on Windows it often is not: an element is described when its
  press is consumed, and a native tree view has already toggled the row by
  then whenever the consumer is behind the second press. Found live on the
  win32 probe window: a double click on a collapsed row captured
  `"expanded": true`, rendered `collapse()` -- a no-op on replay -- and the
  nested row the recording went on to click never existed. No read made at
  consume time can be sure of being early enough, so the script replays
  the toggle a double click is, which reproduces the recording from the
  state it started in. `locators = "relative"` or `"absolute"` still
  favours coordinates, and a session saved before `expanded` was captured
  renders exactly as it used to.

- **A recorded click on a radio button, a page tab, a list row or a tree item
  now comes out as `select()` on the named element rather than a coordinate.**
  Measured on Windows 11: a coordinate click at a radio button's own reported
  centre did nothing whatever, while
  `gui.element(role=Role.RADIO_BUTTON, name="High").select()` moved it and
  left the other radio group alone, and a nested tree item came back
  `selected` after a replay that had only ever sent clicks. `locators =
  "relative"` or `"absolute"` still says to favour coordinates, and a
  recording made before `ElementRef.selectable` was captured renders exactly
  as it used to.

  `selectable` is read from pyguitest's own `Element.selectable`, not
  inferred from `actions` the way this first shipped internally: the Windows
  11 measurement above found `select` (and `invoke`) in `actions` for both
  controls, and the first version of this checked for that string there. GTK
  does not agree -- a page tab on the probe window in this same repository
  publishes `actions=[]`, no Action interface entries at all, while
  `Element.selectable` still correctly read True and `.select()` worked,
  because GTK exposes the Selection interface directly rather than naming it
  as an action. The `actions`-only check was blind to that on every GTK page
  tab, tree row and list row, silently falling all of them back to a
  coordinate on Linux while the changelog above claimed to have fixed exactly
  that. Confirmed both ways on a live GTK3 window: recording a click on the
  `Tree` page tab produced `gui.element(role=Role.PAGE_TAB,
  name="Tree").select()`, which switched the tab on replay against a fresh
  window -- where it had rendered as a bare `gui.click()` before this.

  Where one of these roles offers both a selection and a click action,
  `select()` now wins. UIA publishes `do default action` on nearly every
  control, so on Windows the radio and the tree item named `click()` instead
  -- and a tree row's default action there is a double click, which toggles
  the row rather than selecting it. Limited to these roles on purpose: an
  AT-SPI menu item is SELECTABLE too, and selecting one would only highlight
  what the recording chose.

- **The pyguitest floor moved to 0.12.0, and the generated header moved with
  it.** A script generated now says `Profile:     pyguitest-0.12`, because
  `PROFILE` follows the API surface `validate()` checks the emitted calls
  against rather than this package's own version. `.expand()`/`.collapse()`
  and reading `Element.selectable` directly, both above, are pyguitest 0.12.0
  additions -- a floor left at 0.11.0 would let a recording generate calls an
  installed pyguitest does not actually have.

### Added

- **`scripts/gtk_probe_window.py`, a GTK window with a real control set, for
  the X11 live checks.** The X11 counterpart of `win32_probe_window.py`, and
  the answer to this file's own long-standing note that the routine live check
  drove two bare GTK windows -- an entry and a label -- so every control a real
  application is mostly *made of* went unexercised on this platform while the
  Windows side had a tab control, a combo box, a list view and a real menu bar
  to aim at. It publishes an entry, a password entry, a button, a check box, a
  radio pair, a combo box, a spin button, a notebook with two pages, a tree
  view, a two-menu menu bar and a button raising a real modal dialog, each
  with an explicit accessible name. It earned its place immediately:
  recording against it found the notebook hit-test bug fixed upstream in
  pyguitest (see that repository's changelog), the drop-down misattribution
  above, and the `NO_AT_BRIDGE` gap in `--doctor`.

## [0.4.0] — 2026-09-23

### Fixed

- **`scripts/live-capture-check.py`'s private bus was not private enough, and
  evicted the developer's accessibility bus.** It re-execs on a session bus of
  its own precisely so the recorded application does not land on the desktop's
  accessibility bus -- but `at-spi-bus-launcher` derives its socket path from
  `XDG_RUNTIME_DIR` rather than from the bus it was started on, so the launcher
  it starts bound `$XDG_RUNTIME_DIR/at-spi/bus`, the path the real session keeps
  its own accessibility socket at, and replaced it. Silently, for every GTK3 and
  Qt application on that desktop, until the next login; and pyguitest processes
  then aborted outright with SIGABRT, because the launcher outlives the bus it
  launched and goes on handing out its address. Found on 2026-09-22 with four
  dead sockets in that directory, one per session this and pyguitest's own
  harness had run. It now creates a private `XDG_RUNTIME_DIR` before the
  re-exec and removes it after the daemons that hold sockets in it are stopped.

- **The pyguitest floor moved to 0.11.0, and the generated header moved with
  it.** A script generated now says `Profile:     pyguitest-0.11`, because
  `PROFILE` follows the API surface `validate()` checks the emitted calls
  against rather than this package's own version — and the test holding the
  two together failed the moment the floor moved ahead of it, which is what it
  is for. An older script is unaffected: the profile is a claim in its own
  header, not something a later run compares a recording against.

- **The Windows install instructions carried a workaround for a pyguitest that
  could not be imported there, and no longer need to.** This package's floor
  was `pyguitest>=0.10.1`, and 0.10.1 predates Windows support: it imports
  `grp` -- a Unix-only standard-library module -- at module scope, so `import
  pyguitest` raised `ModuleNotFoundError` on Windows and every use of it from
  here failed at that import. `--doctor` degraded honestly (`pyguitest: not
  importable`), `docs/troubleshooting.md` carried the two-step install that
  worked anyway (pyguitest from git, then this package), and the CI job here
  installed pyguitest from git for the same reason. The floor is now
  `pyguitest>=0.11.0`, the first release carrying `pyguitest.backends.win32`,
  so the troubleshooting section is gone, the job installs from PyPI like
  every other job, and a Windows install of either package is a plain
  `pip install`.

- **A `stop()` arriving before `run()` marked itself as consuming could still
  close the context out from under it.** The flag that fixed the larger version
  of this was set after `run()`'s setup checks, leaving a gap in which a stop
  saw no run in progress, closed the session, and left the run to work through
  its backlog against a dead one -- losing exactly the window and element
  attribution the flag was added to protect. Admission and teardown now happen
  under one lock, so whichever arrives first owns the context and the other
  leaves it alone. Found by review, not by a failing run: the window is
  narrow, which is what makes it the kind that survives testing.

- **Priming the resolver cost one window list per window, not the one its own
  docstring claimed.** `_identify` asks `_app_id_ambiguous` whether anything
  else shares the app id, and that listed the windows again for each one --
  N+1 lists on a desktop with many windows, all for an answer already in hand.
  The snapshot `prime()` has just taken is passed down instead. It is not a
  cache: it is that moment's list, which is what the ambiguity rule wants.

- **"It came from another session" was usually the wrong explanation on a
  Wayland desktop.** An element belonging to a process that owns no window on
  the recorded display is refused, correctly -- but the note saying why named
  a cause it cannot actually distinguish. The commonest one by far under
  XWayland is a *native Wayland window in the very same session*: invisible to
  XRecord and to the X window list, while publishing to the same accessibility
  bus. Recording gedit on GNOME Shell 51.rc raised it for GNOME Shell's own
  widgets, from the session the recording was being made in. Both the focus
  and the element wording now name both causes instead of asserting the
  rarer one. (The separate "stacked underneath" case, which the window list
  *can* tell apart, is unchanged.)

- **A `stop()` from another thread no longer strips the window and the element
  off every event still being consumed.** Resolution happens when an event is
  consumed, not when it is captured, and `stop()` -- the documented way to end
  a run from another thread, and what every watchdog and check script uses --
  closed the resolver's pyguitest session the moment it was called, while
  `run()` was still working through the backlog. Everything left in it kept its
  coordinates and lost its names: a recording of a real application came out as
  bare `gui.move_mouse(...)`/`gui.click()` with no `expect_window` in it at
  all, validated clean, and said nothing about what it had lost. The lag note
  it did carry describes a different problem -- events *missing* from the end,
  not events present and unnamed. Proved by control on a live GNOME Shell 51.rc
  session: the identical gedit interaction generated `gui.button("Open").click()`
  when the consumer was allowed to catch up first and a bare coordinate when it
  was not. Capture still stops immediately; `run()` now closes the context when
  it has finished with it.

- **A recording made on a Wayland desktop said it was made on X11**, so the
  XWayland warning it exists to carry appeared in neither its header nor its
  notes. `scoped_environment` removes `WAYLAND_DISPLAY` deliberately, so that a
  recording of X clients is not described as a Wayland session -- and that same
  stripped environment was handed to the detection whose answer set
  `environment.xwayland`, which needs exactly that variable to say XWayland.
  `--doctor` reported `xwayland` for the same session in the same minute,
  detecting against the ambient environment instead: two paths disagreeing,
  with the wrong one going into the file, and
  `docs/developers/architecture.md`'s own claim that this "says so in the
  recording and in the generated script's header" false in practice. Now asked
  of the X server being recorded, which advertises an `XWAYLAND` extension --
  the only thing that can tell a session's own XWayland from a private Xvfb
  started on that same session, since both have the two variables set. Verified
  both ways on one machine: `:0` lists it, an Xvfb on `:77` does not. The
  environment heuristic remains the fallback where python-xlib is absent.

- **A window's identity is fixed before recording starts, not the first time an
  event resolves to it.** That first resolve happens at consume time, so a
  consumer that had fallen behind met the window only after it had already
  reacted to the input being consumed: gedit was first seen as `*Untitled
  Document 1 - gedit`, the modified-marker title that does not exist until the
  recorded typing has happened. Nothing had seen it drift, so the generator
  judged the title stable, matched on it, and the replay raised `WindowNotFound`
  on its first line against a freshly opened copy of the same application. The
  resolver is now primed at `start()` with every window already open -- one
  window list, 2ms measured -- so a title that moves during a recording is seen
  to have moved and the generator reaches for the app id instead.

- **`environment.display` recorded the ambient `DISPLAY` rather than the one
  being recorded**, so a recording made with `--display :99` from a desktop
  session put that session's own `:0` in its header -- the one fact the header
  exists to carry. It reads the environment it was handed, which already has
  the right display in it.

### Added

- **A generated script says when its `app_id` match is protocol-specific.** An
  app id recorded through XWayland is the class half of `WM_CLASS`, and the
  same application running as a native Wayland client publishes a different one
  -- gedit is `Gedit` and `gedit`, gnome-calculator is `gnome-calculator` and
  `org.gnome.Calculator`, and neither is derivable from the other. The match is
  exact, so such a script raises `WindowNotFound` on its first line when
  replayed against the native copy: loud, which is the design, and silent about
  why. pyguitest's `expect_window` has always accepted several ids for exactly
  this case, so a recording made through XWayland now carries a comment saying
  so and naming the fix. Confirmed live: editing the line to
  `app_id=("Gedit", "gedit")` made the same recording replay into a native
  Wayland gedit with the document reading back.


- **`motion = "verbatim"`: every recorded position, each with the wait that
  preceded it.** The rest of the axis replays *where* the pointer went and
  drops the clock -- `teleport` and `natural` keep one position per movement
  and no timing at all, and `recorded` keeps the corners and still hands them
  to a shaper with a duration derived from distance. A hover-driven menu is
  decided by the clock: a row opens its submenu once the pointer has stayed on
  it, and pops down once the pointer has been away from it for long enough, and
  neither of those is in the route. Found on a third live take of the MATE demo
  that produced the two menu fixes here: the route was by then exactly right --
  the corners the hand turned on, down the submenu column -- and the replay
  still clicked something the recording never chose, because it crossed the
  menu's rows in 0.6s where the hand had taken 1.7s and rested on none of them.
  `verbatim` is the value that answers that, and it is the longest by a long
  way: the 602 recorded positions above become a script of some twelve hundred
  lines, which is why it is asked for rather than assumed. Gaps are measured
  between the events the script actually replays rather than between the
  recording's own, so a hover's wait is not charged a second time to the
  position that leaves the rest, and the recording's opening gap is not slept
  through. `--verbatim-motion` sets it from the command line.

- **A Windows CI job.** The suite on `windows-latest`, which is what would
  have caught both of the portability bugs below before they reached a user.
  It also asserts the `needs_ruff` tests actually ran, since the `dev` extra
  installs ruff and a skip there would mean thirty-three assertions had
  quietly stopped running on the one platform the job exists to cover.

### Fixed

- **A chord's `keys` could crash -- or silently misread -- the same way.**
  The field was converted *after* `event_from_dict`'s error translation rather
  than inside it, so `"keys": 5` and `"keys": null` escaped as a bare
  `TypeError: 'int' object is not iterable`: outside the `ValueError` that
  function and `--regenerate` promise, and so one more case of a traceback and
  exit 1 where the message and exit 2 belong. The shapes that did *not* crash
  were the worse outcome -- `"keys": "ctrl+c"` became a six-key chord of one
  character each (`tuple("ctrl+c")`) and `"keys": {"ctrl": 1}` became
  `("ctrl",)`, both accepted in silence, in the very field a generated
  `gui.hotkey(...)` line is built from. `keys` is now read as a list or tuple
  of key names and anything else is refused by name. A hand-typed
  `"ctrl+c"`-style spelling is refused along with them, deliberately: this
  recorder writes and reads the list form, and accepting a second spelling
  would be inventing syntax no `--regenerate` output contains.

- **A quoted `format` still crashed `--regenerate` outside the error it
  promises.** The pass above checked `environment`, `started_at` and `raw` and
  left the version line over them alone: `"format": "1"` -- what a hand-edited
  file, or any writer that quotes its numbers, produces -- reached
  `version > FORMAT_VERSION` as a `str` and raised `TypeError: '>' not
  supported between instances of 'str' and 'int'`. `main()` catches only
  `ValueError`, so the first line of the file a reader is invited to edit gave
  a traceback and exit 1 instead of `pyguitest-recorder: ...` and exit 2: the
  same defect, one field over, and the one reached first. `"format": true` was
  quieter than that -- a `bool` is an `int` subclass, so it loaded as format 1.
  `format` is now read through the same check every other field uses, which
  refuses a `bool` and a float by name.

- **A hand-edited recording could crash `--regenerate` outside the error it
  promises.** `Recording.from_dict` documents that a malformed file raises
  `ValueError` -- `--regenerate` is where someone goes to edit one -- and it
  checked `events` for that while leaving `environment`, `started_at` and
  `raw` unchecked. An `environment` that was not an object raised
  `AttributeError: 'str' object has no attribute 'get'` from inside
  `Environment.from_dict`, and `main()` catches only `ValueError`, so a
  mistyped line gave a traceback and exit 1 instead of
  `pyguitest-recorder: ...` and exit 2. The other two were quieter and worse:
  `"started_at": "3.0"` was stored on a `float` field and round-tripped, and
  `"raw": "x"` came back as a list of characters. Both objects' fields are now
  read through a check that names the field and the type it got instead.

- **The README's link to `docs/developers/` landed on a file listing.** That
  directory holds `architecture.md` and `status.md` and has no `README.md`, so
  the link went to nothing a reader can read -- pyguitest's equivalent
  directory has an index page, which is why the same link works there. The
  entry now names the two pages, and the test that checks relative links
  requires a directory target to have a README rather than merely to exist.

- **Eight missing docstrings, all on private helpers.** `_POINT`, `_noop`,
  `_Entry`, the `__init__`s of `_KeyVocabulary`, `_KeyboardState` and
  `_SurrogatePairs`, and the two inner helpers in the Windows capture scripts.
  None is lint-enforced -- `D105` is ignored and those `__init__`s sit on
  private classes -- but they are the same set the sibling repo closed in its
  own docstring-coverage pass.

- **A click on an open menu item was recorded as a click on whatever lay
  underneath the menu.** Found live on GhostBSD/MATE, recording `File → New` in
  pluma: the script said `gui.button("Open").click()`, the toolbar button
  beneath the popup, and replaying it opens a file dialog instead of making a
  document -- clean, plausible, and wrong. `element_at` walks down from each
  application's frames, and a popup is a window of its own that is no
  descendant of them, so the point is answered for the widget under it; and
  every check the resolver makes passed, because that button is the same process
  as the window and its rectangle does contain the point. pyguitest's own
  docstring says as much (its tree "carries no stacking order"). Menu items are
  in the tree, though, and are found by name inside the menu that was opened, so
  a click on something that opens a popup (`menu`, `combo box`) is now remembered
  as its owner and the popup's items are read while it is open. The script comes
  out as `gui.element(role=Role.MENU, name="File").click()` and
  `gui.menu_item("New").click()`, and replays: two document tabs, not one and a
  dialog.

  It took three attempts to make that true live, and each passed its unit tests
  and changed nothing. **The popup is gone by the time the press is consumed** --
  choosing an item closes it and the recorder handles events after they
  happen -- so the layout is kept from when the popup was open and a press is
  answered from it, and spent by the press that chose an item (a rest beside it,
  which is consumed first, is not a press and spends nothing; nor is one outside
  the popup, which dismisses nothing). **A closed item does not always shrink**:
  mate-calc's report `1x1`, but pluma's kept `233x25` with the position at
  `-2147483648`, so a test on size called nine closed items showing and built the
  popup's bounds from them. Found by tracing the real recorder rather than
  reading it. Windows is skipped, where UI Automation hit-tests popups itself.
  Still weak where the recorder falls far behind (the note on that is in the
  file): a popup that closed before the click that opened it was consumed is
  never seen, and this answers as before. Verified on pluma and mate-calc only.
- **A click within 40 pixels of a window's corner could be recorded against a
  window one pixel wide.** Found by the same run: the File menu of pluma, 20px
  from the corner, came out as an absolute coordinate, and because the window
  looked as if it had only just appeared the 2.5s wait before the next click was
  explained as `expect_window` rather than the popup it was actually waiting
  for. `_prefer_decoration_owner` swaps the hit-test's answer for the *active*
  window when a click is that close, on the theory that a titlebar was just
  clicked -- but GTK maps a 1x1 untitled leader window beside every application
  and under marco that is what `_NET_ACTIVE_WINDOW` names, so its slack claimed
  every click near the real window's corner. A window a pixel wide has no chrome
  and is no longer preferred.
- **A generated script's header read `Recorded on: SessionType.X11
  (Compositor.OTHER, MATE)`.** `Environment` stores the `str()` of pyguitest's
  enum members and always has, because `is_windows` and every saved recording
  read that form; the header printed it as stored where the README shows `x11
  (mutter)`. It is now written as a reader would (`x11 (other, MATE)`), in the
  header and in `--doctor`, and what is stored is unchanged.
- **The note for an element refused for the wrong process blamed "another
  session" when it was from the window next door.** With two windows overlapping
  on one private display, the hit-test answered for the one underneath and the
  note said the accessibility bus was not scoped to one X display, so it came
  from another session -- true of the bus, and no help to someone looking at a
  script with two windows in it. When the element's process owns a window on the
  recorded display the note now says that, and names the window.
- **The live capture check silently tested nothing on GhostBSD, and left a
  daemon behind on every run.** It looked for the accessibility daemons in
  `/usr/libexec`, `/usr/lib/at-spi2-core` and `/usr/lib`; FreeBSD's port
  installs them in `/usr/local/libexec`, so it fell to "elements off" and
  passed. Fixing that showed that a shell exporting `NO_AT_BRIDGE=1` -- as this
  one's tool runner does, to quiet GTK -- stopped the application under test
  registering at all, so the private bus was up and empty and the check passed
  again. `NO_AT_BRIDGE` is now dropped from the application's environment when
  there is a private bus to register on. The registry was started and never
  stopped, leaving an orphaned `at-spi2-registryd` per run, and the daemons
  started before `DISPLAY` was set, which attaches the registry to whichever
  display the developer's shell has -- their own desktop -- and, with none, leaves
  it unable to inject anything: an element `click()` returned success and did
  nothing. Both are fixed, and every process the check starts is stopped.
- **On a keyboard layout with AltGr, typing `@` or `€` on Windows was
  recorded as a Ctrl+Alt chord and the character was lost.** Found reading the
  win32 backend against what Windows documents, not by a live run -- the
  machine here has a US layout, which has no AltGr. On every layout that does,
  a press of it reaches a low-level hook as a left Control with scan code
  `0x21D` that nobody pressed, then the real right Alt; the normalizer read
  `ctrl`+`alt` held and turned `AltGr+Q` into a hotkey. X11 has one key,
  `ISO_Level3_Shift`, which the normalizer already treats as making text, so
  the backend now says that here too: the fake Control is kept in the shadow
  keyboard state (`ToUnicodeEx` needs Ctrl and Alt both down to answer with the
  AltGr character) but never reported, and the Alt is named to match. A real
  Ctrl+Right-Alt on a US layout, whose Control has the ordinary scan code, is
  still a chord. Covered by tests against faked hook structures only.
- **A recording written to a file on Windows was in the wrong encoding.**
  Windows encodes redirected output in the ANSI code page, so
  `pyguitest-recorder > demo.py` turned an emoji into an error or a `?`, in a
  script Python then read as UTF-8. Found live: `Ada😀` typed, recorded and
  replayed. The script now goes to stdout's buffer as UTF-8 whenever stdout is
  not a terminal, and a diagnostic containing a character the code page cannot
  hold prints with a backslash escape rather than raising.
- **Ctrl-C did nothing while a Windows recording was running.** The consumer
  sat in an untimed `queue.get()`, which Windows never interrupts, so the only
  way out was the stop chord. The wait is now timed (a quarter of a second),
  and Ctrl-C lands in about two seconds, measured.
- **A recording made in Windows Terminal recorded the terminal.** Its window
  belongs to a process that is not an ancestor of the recorder -- the console
  is hosted by a pseudo-console -- so the ancestry walk that excludes the
  recorder's own terminal found nothing and the recording began with clicks on
  it. The console's owning window is excluded as well now.
- **A recording that quietly fell back to a smaller UI Automation context said
  nothing about why.** When the fuller connection failed and a smaller one
  opened, the clicks in the result had lost their element names and the notes
  did not say so. They now name what failed. It was seen once and did not
  reproduce, so its cause is still unknown.
- **`--doctor` reported X11 facts on Windows.** It printed `display: unset` --
  Windows has no display to set -- and said nothing about the one thing that
  decides whether a Windows recording sees a window at all. It now says whether
  the recorder is elevated, whether the window in front is, and the hook
  timeout, and warns that Task Manager, `regedit` and other administrator
  windows are not seen by an unelevated recorder.

- **A win32 recording of typed text produced `gui.tap_key("0xe7")` instead of
  `gui.type_text(...)`, because the recorder never read the character
  `SendInput`'s `KEYEVENTF_UNICODE` actually sent.** Found live, the first
  time the win32 capture backend ever recorded a real keystroke on an
  interactive desktop rather than a fake `user32`: typing `"Ada"` produced
  three raw `key_press` events named `0xe7` with no text at all, and the
  generated script replayed three meaningless key taps instead of typing
  anything. `0xE7` is `VK_PACKET`, the virtual key `KEYEVENTF_UNICODE`
  arrives as -- not only from a synthetic probe, but from IMEs composing
  CJK text, on-screen keyboards, and other remote-input tools -- and
  `ToUnicodeEx` cannot translate it: it maps a virtual key through the
  active keyboard layout, and no layout defines `VK_PACKET`. The character
  was never missing, only unread: `KBDLLHOOKSTRUCT.scanCode` carries it
  verbatim for this one virtual key. `Win32CaptureBackend._record_key` now
  reads it directly there instead of asking `ToUnicodeEx` a question no
  layout can answer.
- **A hover that kept running through typing was replayed after it, so the
  wait that let a window appear landed after the text that needed it.** A
  hover is deliberately not ended by keyboard input -- the pointer resting
  while someone types is not someone hovering something -- so its length is
  only known once something else closes it, and `Normalizer.flush()` can hand
  it over last still carrying the time it began at. `Recording.add` appended
  that, `max(0.0, ...)` clamped its negative delay to zero, and the script
  moved the pointer only after the typing it preceded. The normalizer's own
  rule is "the hover began first and must be emitted first"; `add` now keeps
  events in timestamp order so that holds however they arrive, and
  `Recording.from_dict` sorts on load so `--regenerate` repairs a recording
  already saved out of order.

  Measured on a real Windows recording: clicking **OK** in the Run dialog
  launched a console, and the next line typed into it with nothing in
  between -- no `expect_window`, no wait -- so the typing went nowhere. With
  the order restored the script waits for the console before addressing it.

- **Generated scripts named mechanisms Windows does not have.** A control
  that published no action was described as having "offered AT-SPI no click
  or press action" in a Windows script, and a recording's notes spoke of "the
  recorded display" and an accessibility bus "not scoped to one X display" --
  all three naming machinery that desktop has never had. `platforms.py` now
  answers what a given session calls these things, and the generator asks it
  about the *recording's* platform rather than the machine rendering it, so
  regenerating a Windows recording on Linux still says UI Automation.

- **Every widget inside a Store app was thrown away.** Windows hosts a UWP
  toplevel in an `ApplicationFrameWindow` owned by `ApplicationFrameHost.exe`
  while the widgets inside belong to the application, so the element's process
  and its window's differ by design -- which pyguitest already documents on
  `WINDOW_PID`. The resolver treated that as evidence the accessibility bus
  had answered about another login session, which is what it means on Linux,
  and refused them. Measured on a real Calculator recording: window pid 8824,
  buttons pid 16672, and the only element that survived was `Close Calculator`
  on the frame's own title bar, which the host does own. On Windows the pid is
  no longer evidence either way: the element is kept where its window is one of
  the host's `ApplicationFrameWindow`s -- the recorded *class* name is how a
  recording can tell -- or where the element's own rectangle corroborates that
  it sits inside that window. A mismatch with neither is refused, and the
  recording says which of the two was missing; off Windows nothing changes.

- **Keystrokes injected by another process were reported as typed.**
  `RawEvent.injected` is read from `LLKHF_INJECTED` -- something XRecord
  cannot see at all -- and then went no further than the raw log, which is off
  by default. A keep-awake script sending `{F15}` once a minute therefore put
  a `gui.tap_key("F15")` in the middle of a recording with nothing saying
  where it came from. They are still recorded, since this recorder does not
  drop what it saw, but the recording now carries a note naming the keys and
  the count. Key presses only: an injected pointer move is what every
  remote-control tool does constantly, and a note on every recording made over
  RDP would be noise.
  The count is taken where a key enters the recording, not where it arrives:
  the two presses of a completed stop chord are absorbed and never recorded,
  and were being reported as keystrokes "in this script" all the same.

- **The recorder recorded its own terminal on Windows.** `_ancestor_pids`
  shells out to `ps -eo pid=,ppid=` to find the window-owning process the
  recorder is driven from, so that terminal can be excluded. Windows has no
  `ps`: the call raised `FileNotFoundError`, was swallowed, and left the
  ancestry empty -- silently switching off the exclusion. A real recording's
  script then waited for a window titled `C:\WINDOWS\system32\cmd.exe -
  pyguitest-recorder -o script3.py --save-session session3.json`, the very
  console the recorder was running in, under a title that exists only while
  recording and so can never match on replay. Windows now reads parent pids
  from Toolhelp. The walk also stops on a repeated pid, since a process table
  read while processes exit can hand back a cycle.

- **The recorder claimed it could record where it could not.** A low-level
  hook is scoped to the window station and desktop of the thread installing
  it, so a process off the interactive desktop installs one successfully
  against a desktop nobody is using. `unavailable_reason()` took that success
  as proof and answered None -- `--doctor` printed "ready to record" over SSH
  on a real Windows 11 box, for a process that could not have captured a
  keystroke. Its own failure message already named SSH as the usual cause; the
  branch just never fired. It now asks pyguitest whether this process is on
  the interactive window station, and a probe that cannot tell is still not a
  refusal.

- **A Windows recording resolved no window and no element, so every click was
  a bare screen coordinate.** `_open_session` named `x11` and `atspi` on every
  platform, and neither can open on Windows -- no X server for the first, no
  accessibility bus for the second -- so the context session never built.
  Windows now names its own pair, `win32` and `uia`. Found in a real Windows 11
  recording: thirteen events, every one `window: null, element: null`, which is
  the recorder losing the thing it exists to do.

- **A keystroke's effect was not given time to appear before the next line
  replayed.** `normalize.py` records an idle of `pause_threshold` (1.0s) or
  more as an explicit `Pause` and drops anything shorter, which is exactly
  where it costs a replay: a chord routinely *opens* something the next line
  types into. Measured on a real recording of `Win+R`, `cmd`, Enter -- gaps of
  0.59s, 0.53s, 0.69s and 0.49s, all four dropped, so the script fired the
  chord, the text and the Return back to back and the Run dialog never took
  focus before the text arrived. The recorded gap is now restored after a
  keystroke or chord, floored so a run of fast keys gains nothing and capped
  so a long think does not become a long sleep. The same bug class
  `_COORDINATE_CLICK_SETTLE` already fixed for two adjacent clicks, in the
  place it was still open.

- **Generated scripts described things Windows does not have.** The
  no-session note read "no pyguitest session on $DISPLAY" in every Windows
  script and session file, naming a variable that machine has none of; it now
  says "for this desktop" there. `Environment.display` recorded a stray
  `DISPLAY` set by an X server (Xming, VcXsrv) or WSLg on a machine whose
  capture backend is `win32`, and with `WAYLAND_DISPLAY` set beside it -- as
  WSLg does -- the snapshot claimed the recording came "through XWayland", in
  a recording made entirely of native Windows input. Both are now Windows
  facts on Windows.


- **`motion = "verbatim"` replayed a rest for up to twice as long as it
  lasted.** A rest is stamped where it *began* and only known to have been one
  once the pointer leaves, so its hover comes out after the positions taken
  inside it -- and under `record_motion` a resting hand takes plenty, a tremor
  every few tens of milliseconds, each replayed with the wait that preceded it.
  The hover then waited out the whole dwell on top of that. Found by running
  the shape of a real recording through both halves rather than by reading
  either: a pointer that arrived at a menu row, trembled there for 1.7s and
  left came out as a script that slept for 3.58s over a 1.92s recording. A
  hand that stopped dead was no better once the rest passed `pause_threshold`,
  because an idle that long is also an inferred `Pause` over the same interval,
  and that spent it in full a second time. The hover's wait is now whatever is
  left of it: the clock is brought up to the end of the rest and no further, so
  the positions inside it and a `Pause` beside it have each already spent their
  part, and the position that leaves it is measured from there. The same
  recordings now replay at the length they were made at, trembling or still, at
  0.6s, 1.7s and 3.5s. The test that covered this built a hover with nothing
  inside it, which is not what a hand makes. The other three values are not
  touched: a hover and a `Pause` over one idle still both wait there.

- **A recorded move was attributed to the window beneath the one it was over,
  until the pointer left that window.** The cache that lets a run of moves skip
  the window lookup (`_recent_window`) answered from the last lookup for as long
  as the point stayed inside the rectangle that lookup had covered -- and
  containing the point is not the same as being under it. A pointer that began
  over bare desktop and moved onto an application drawn over it stayed inside
  the desktop's rectangle the whole way, so every move on the application came
  out against the desktop's origin and not its own, until a click looked the
  window up properly: three of five moves in a two-window reproduction. The
  answer now expires (`MOTION_TRUST_SECONDS`, a quarter of a second), so a
  stacking change goes unnoticed for at most that long, and a recording pays a
  few lookups a second to notice it where the uncached version paid hundreds.
  It is a bound and not exactness -- a window that opens over the pointer is
  still attributed to the one beneath for up to that long -- because pyguitest
  offers no cheaper question than the window list whose cost the cache exists to
  avoid.

- **A pointer move over nothing waited out a retry meant for a click, and asked
  the whole question again on the next move.** `_window` sleeps 50ms and asks
  twice more when it finds no window at all, a retry earned by a click that
  landed while a window was still animating in, and the motion path went
  through it -- uncached, because only a *hit* was ever remembered. A miss is
  any point no listed window covers, so each move there cost three full
  lookups and two sleeps, on the stretch of screen where a pointer spends much
  of its time. Found reading the motion path end to end for what else it costs per
  event, once the cache had made the hit case cheap. A move now takes the first
  answer and does not retry, and a miss is remembered for as long as a hit is;
  a click keeps its patience.

- **A second Ctrl-C while an interrupted recording was collecting its tail lost
  the whole recording, and the note on the terminal said the opposite of what
  interrupting did.** `Recorder.run` collects what capture had already
  delivered when it is interrupted, at the pace consuming anything goes -- on a
  recording that fell behind, that is the very thing that made the tail long,
  so it is a wait a user cuts short with another Ctrl-C. Only the live loop was
  guarded against `KeyboardInterrupt`, so the second one raised out of `run`
  and past everything it had collected. It now gives the rest of the tail up
  and keeps the recording as it stands, with a note saying its end is missing.
  The line the CLI prints while the recorder is behind said that interrupting
  "would drop whatever is still queued", which stopped being true when the tail
  started being collected; it now says the stop key and Ctrl-C both wait for
  the backlog, and that Ctrl-C a second time gives up on the rest. A backend
  with no `drain` at all -- the protocol asks for one, but a recording is worth
  more than its tail -- no longer costs the recording either.

  That last case was the Windows backend, which was merged after the interrupt
  path was written and had no `drain`: the same Ctrl-C there ended in an
  `AttributeError` once the recording had been made, and nothing on Linux could
  see it, because type-checking there skips the `sys.platform == "win32"`
  branch that builds the class. It has one now, with the contract
  `X11CaptureBackend.drain` has, and each backend's tests ask it whether it
  offers the whole `CaptureBackend` protocol, so a member added to the protocol
  next is checked without anyone remembering to. `mypy --platform win32`, which
  is how this was found, is clean. What Windows still does not do is recognise
  the stop chord at capture: `stop_pressed_at` is always None there, so a
  Windows recording that falls behind answers the stop key only once the backlog
  has been worked through.

- **A rest was reported at the position where it *began*, up to
  `motion_threshold` away from where the pointer actually stopped, so a replay
  waited there and then moved elsewhere.** The still window has to stay
  anchored where it opened -- that is what keeps a hand trembling over a menu
  row one rest rather than a new arrival on every jitter -- but the position
  it was *reported* at was that same opening sample, and a pointer that drifts
  7px on its way to stopping reported the 7px it had passed through. Read off
  a live recording of MATE's Applications menu: the rest that opens the
  submenu holding "Text Editor" spans y=41 to y=48, and the generated script
  waited 0.67s at y=41 before moving back *down* to y=48. A third of a menu row
  above where the hand had settled is exactly what decides whose submenu is
  open when the next click lands, and the element named for the hover was read
  from that same stale point. A rest now keeps the window's opening time and
  the pointer's final position (`_Rest`), so the wait happens where the
  interface saw the pointer stop and the hover names what is under it there.
  The move to a hover is also dropped where the route before it already ended
  at that point, which is now the common case rather than the exception.

- **A pyguitest without `backends.win32` crashed the win32 backend instead of
  explaining itself.** The key vocabulary this backend records against --
  `VK` and `key_name_for_virtual_key` -- lives in pyguitest's own Windows
  backend, which arrived with pyguitest's Windows support and is in no release
  before it. An older pyguitest reached the deferred import and raised
  `ModuleNotFoundError` four frames inside a backend constructor, naming
  nothing a reader could act on. `unavailable_reason()` now asks first and
  refuses with a sentence naming the upgrade, ahead of the window-station
  probe, since it is equally true on a machine whose desktop is perfect.

- **An exception inside either hook callback cost the application its input.**
  A Python exception escaping a `ctypes` callback reaches no caller: ctypes
  prints the traceback and returns 0, so `CallNextHookEx` never ran and the
  rest of the hook chain was skipped for that message -- the keystroke or the
  pointer event the person actually made. `_text_for` alone makes four
  `user32` calls, so this was reachable. Both callbacks now contain their
  processing and reach `CallNextHookEx` down every path.

- **`ToUnicodeEx` was consuming the keyboard layout's dead-key state, breaking
  composition in the application being recorded.** The keyboard hook calls it
  on every key-down to work out what a keystroke types, and called with no
  flags it does not merely read the layout -- it *consumes* a pending dead
  key, which is kernel-mode state belonging to the layout rather than to this
  process. Running ahead of the application the keystroke is going to, that
  meant a person typing `'` then `e` on an international layout got `'e` in
  their editor instead of `é`: the recorder altering exactly what it exists to
  observe. It now passes `ToUnicodeEx`'s "do not change keyboard state" flag,
  which Windows 10 1607 and newer honour.

- **Recorder configuration had no Windows location.** `config_paths()` looked
  under `~/.config` on every platform, which on Windows is neither
  conventional nor discoverable -- `~` there is the profile root a user sees
  in Explorer, not a place for dotfiles. `%APPDATA%` is now the default there,
  with `XDG_CONFIG_HOME` still winning wherever it is set (a Cygwin or MSYS2
  session that sets it means it), and the home-directory dotfile unchanged on
  every platform. Nothing moves on Linux or the BSDs.

- **Thirty-three tests failed rather than skipped where `ruff` was absent.**
  The generator shells out to `ruff format` and is documented to degrade
  silently without it; the tests asserting on an exact rendering were
  therefore asserting that a formatter had run. They now carry a `needs_ruff`
  marker and skip with a reason. Found on a fresh Windows box and reproduced
  identically on Linux with ruff hidden from `PATH`, which is what showed it
  was never a platform problem.

- **A pointer move recorded on Windows was the one injected event that came
  back unmarked.** `RawEvent.injected` exists so a replay's own synthetic input
  can be told apart from the input it replayed; the win32 backend computes it
  once from `LLMHF_INJECTED` for every mouse event it builds, but the motion
  branch spelled its `RawEvent` out with five arguments and no sixth. A
  replayed recording therefore came back with every click and keystroke marked
  and every move in between claiming to belong to whoever was at the keyboard,
  and a move is the event a replay generates most of. The flag is now on the
  motion too.

- **Typing into an already-focused field while the pointer sat still could
  come out of the generator before the hover that preceded it, reversing
  the recorded order.** `_dwell()` always placed buffered click/text ahead
  of the hover `MouseMove` it was about to emit, on the assumption that
  anything still buffered predates the hover -- true for a click (a button
  press always flushes an in-progress hover before a new click can be
  buffered), false for text: `feed()` deliberately lets a hover sit
  undisturbed through typing, so a run of text can start *during* an
  already-open hover, after the pointer had already settled. `_dwell()` now
  orders a buffered text run against the hover by comparing when the run
  actually started, rather than assuming it always came first.

- **A hover the pointer was still resting in when the recording stopped was
  dropped outright instead of being emitted, even when it had already run
  well past `hover_threshold`.** `flush()` only drained the buffered click
  and text run; nothing flushed a `_rest` still in progress, since nothing
  else does either -- every other path to `_dwell()` is triggered by a later
  event that also supplies the "until" timestamp, and there is no such event
  at the end of a recording. `flush()` now flushes a trailing rest too,
  measured against the last raw event actually seen (stop-key presses are
  swallowed before reaching the normalizer and cannot supply this); a rest
  with no later event at all reports as zero-length and stays correctly
  dropped by `_dwell`'s own threshold check rather than this inventing a
  duration nothing observed.

- **A recording that fell behind live input lost its tail without saying so,
  and could not be stopped.** Consuming an event is not free -- a window
  lookup, and under `record_motion` an element hit-test for every motion -- so
  a busy recording consumes slower than the hand making it. Capture's queue is
  unbounded, so nothing is dropped while that lasts, and that is what hid it:
  the stop key is read off that same stream, so a press made from behind the
  backlog had not stopped working, it had not arrived yet -- and whatever was
  still queued when the run ended went with it. Found live on a demo recording:
  39 seconds of wall clock, 209 motions and one click consumed, the first 1.92
  seconds of input, while over a hundred Escape presses and every keystroke
  typed during it stayed in the queue. The generated script had no typing in it
  at all, and the presses could not stop a recorder that had never seen them.
  The notes did carry the whole demo's worth of window titles, because the
  resolver reads the window list live: it was watching the text arrive while
  still working through the motions that preceded it.

  An interrupted run now collects what capture had already delivered before it
  finishes (`CaptureBackend.drain`), and sorts that tail exactly as live input
  is, so a stop press inside it still ends the run instead of landing in the
  script as keystrokes. Falling behind is said out loud as well, on the
  terminal while it lasts (`Recorder.on_lag`, wired up by the CLI) and in the
  recording's own notes, which the generated script's header carries -- a
  script whose end is missing now says so.

- **A pointer move raised the window it crossed, part-way through a script.**
  `_activation` counted any pointer event as the recording *acting* in a
  window, and a move is not one: it says where the pointer is, not what it is
  doing there. A recording of the demo desktop came out with three of them --
  `focus_window` for the desktop and for the panel, between moves -- because
  crossing the desktop/panel boundary on the way to the panel reads as a return
  to each. Raising a window mid-script puts it in front of whatever the next
  line was about to use, which is the failure the drag rule beside it already
  refuses to guess at. Only a click, a drag or a scroll raises a window now;
  the raise a real switch needs still comes from the click that acts in it,
  which is what the drag rule relies on as well.

- **`record_motion` cost an accessibility hit-test per motion event, which is
  what let a recording fall behind live input in the first place.** The element
  under a pointer move is never read -- a move is rendered from its coordinates
  and the origin of the window it was in, and `_point` looks at nothing else --
  so resolving one bought nothing while paying for a round trip to the
  application, hundreds of times a second. Recorded motion now resolves its
  window only (`ContextResolver.resolve_window`, used by
  `Normalizer._window_target`); hovers and clicks still resolve fully, a rest
  being one call per rest and a click being the reason elements are resolved at
  all. What is left per motion event is a window-list lookup, so a recording can
  keep up with the hand making it instead of queueing behind it. The pause
  rules do lose one thing they were never meant to have: a recorded move no
  longer marks the element it crossed as "already seen", so an inferred wait
  can no longer be aimed at one. It only shows up on a recording that has
  pauses to infer from, and recorded motion is the setting that suppresses them
  -- every motion event counts as input, so the idle clock rarely reaches
  `pause_threshold` at all.

- **The window lookup left in the motion path costs a window list per motion
  event, so `record_motion` still fell behind live input.** The change above
  took the accessibility hit-test out of a recorded move and took what was left
  -- a hit test of the window list -- to be affordable hundreds of times a
  second. It is not: `Session.window_at` lists every toplevel and reads a
  rectangle for each one, so "which window is this point in" is O(windows)
  round trips on *every* motion event. Measured on a real demo recording (MATE
  on X11, 21 seconds of wall clock): 583 events consumed, 572 of them motion,
  and the recorder 4.6s behind the hand making it -- about five times the
  throughput that produced the original 39-second recording that started this
  work, and nowhere near enough. The stop key was answered 4.6s late as a
  result, which is the whole of the note that recording carries.

  A recorded move now reuses the window the last lookup answered for as long as
  the point stays inside the rectangle that lookup covered
  (`DesktopResolver._recent_window`), and reads that rectangle again every time,
  so a window that moved is noticed exactly as before. What is left per motion
  event is one geometry read where there was a window list. Clicks and hovers
  are untouched: both still resolve fully, and a click leaves its answer behind
  for the moves that follow it.

- **A recording that fell behind could not be stopped, and said the wrong thing
  about the end it lost.** The stop key is read off the same stream as
  everything else, so a press made from behind the backlog was answered only
  once the loop had worked through everything done *before* it -- and while
  input outpaced consumption that moment never arrived at all. Over a hundred
  presses stayed in the queue unread, which is what "the stop key does not
  work" looks like from the outside. Capture now recognises the chord as it
  captures it and ends the stream at the completing press (`StopKey`, one
  implementation, run by both the pump thread and the consumer), handing over
  nothing captured after it. A recording therefore ends where the press was
  made however far behind consumption is, and the presses still reach the
  consumer first, so a single Escape is still recorded as the application's
  keystroke and "press again within 2s" still appears. Presses handed back
  because a run never completed are counted in one place now, so a press still
  held when a run ends some other way is reported as the keystroke it becomes
  instead of going into the script unmentioned.

  The lag note can tell the two endings apart now, which it could not before. A
  run that ended at the stop key has everything before that press in it, and
  says so -- what is missing is what was done *while waiting* for the recorder
  to catch up to the press, which is exactly what a stop that appears not to
  work tempts someone into doing. That was the note on the 21-second recording
  above, and it read as though the end had been dropped mid-demo. A run
  interrupted some other way still warns that its end may be short.

- **`record_motion` recorded no hovers at all, which is very often what it is
  turned on for.** The whole-path branch returned before the rest bookkeeping
  ran, so somewhere the pointer *stayed* was recorded as a run of positions and
  nothing else: that same session held 572 motion events and not one dwell, and
  the generator's hover wait -- the one thing that opens a submenu at replay,
  its own comment saying a replay that arrives and leaves in the same instant
  gets no submenu, no tooltip, and then clicks a coordinate that only exists
  because of them -- could not appear in the script at all. Rests are tracked
  whichever way motion is recorded now, so a rest is emitted as the hover it
  was, resolved fully and once per rest, ahead of the move that leaves it, while
  the path keeps every position it had.

- **A menu interaction did not replay: `motion = "natural"` replaced the route
  the pointer took with one it invented, straight across the menu.** Seen live
  on MATE, recording the Applications menu. The recording had it exactly right
  -- the pointer rested on the menu's first row (0.60s, which is what opens that
  row's submenu), travelled right along that row, then *down the submenu column*
  to the item at (212, 361) and clicked it. What the script had was a single
  `move_mouse_naturally(212, 352)` from where the pointer rested, because
  `natural` folds a run of positions to its endpoint and hands the rest to
  pyguitest. pyguitest's path bows perpendicular to each leg by a fraction of
  that leg's length (`arc`, 0.15 by default), so one leg from (57, 40) to
  (212, 352) -- 347px long -- bows some 51px across the menu's own rows:
  computed both ways the bow's apex sits at x≈89-180, inside the menu's column,
  where the recorded route at those heights was at x≈212-218, inside the
  submenu. Every row the bowed path crossed opened its own submenu, replacing
  the one the recording depended on, so the click landed on an item that
  recording never chose and the application the demo was opening never opened --
  while the menu itself did open, which is what made it look like a click
  problem rather than a path problem.

  A movement that begins or ends where the pointer came to rest now keeps its
  recorded route whichever shaping is asked for
  (`_MotionRun.touches_a_rest`), rendered as `via=` waypoints thinned to the
  corners it turned on. The rest is the evidence: the pointer had settled
  somewhere, so where it went next was steered rather than travelled, and a
  shaped path is then a *different* path rather than a smoother account of the
  same one. `natural` still folds and shapes every movement that has no rest
  beside it, which is what keeps its scripts short, and `recorded` is unchanged
  -- it keeps every route that is not straight at all. On the recording above,
  the same move now carries the seven points the hand turned on: right along the
  first row, then down inside the submenu column.

- **`natural` motion across a run of positions could ask a non-movement for a
  dwell.** `_group_motion` decides where one movement ends and the next begins,
  and now asks each event in the stream whether the pointer had settled beside
  it -- asked of a `Click`, that is an `AttributeError` and the whole render
  fails. Found by re-rendering the recording above rather than by a test, which
  is why it has one now.

- **A drag's path was not recorded at all, so `record_motion` did not do what it
  says it does.** Motion under a held button was dropped outright by the
  analyzer -- the drag event kept where it began and where it ended and nothing
  between -- and a straight line between those two points is a *different*
  gesture from the one that was made. It showed up as a hole in a real
  recording: 494 positions across 16.68 seconds, with a 1.97-second stretch
  between 11.56s and 13.53s in which no motion event existed at all, and one
  drag sitting in the middle of it. `record_motion`'s own description names
  this exact case ("the route itself -- a drag, a drawing, a gesture"), so the
  setting was promising something the code never did.

  A drag now carries its route (`Drag.route`), collected only when motion is
  being recorded in its own right, each position resolved for its window only
  as a recorded move is -- the element under the pointer is not what a drag is
  drawn from. It is serialized as points, so `--regenerate` keeps it, and it
  renders as pyguitest's own `drag(..., via=[...])`, thinned to the corners the
  hand turned on. Written in screen coordinates -- a drag that moved its own
  window, or a script asking for absolute locators -- the whole route goes in;
  relative to a window, one `window_x`/`window_y` read serves the list, so only
  the points sharing the *end*'s origin can, which is the limit `_group_motion`
  already refused to cross. A recording made before this keeps its drags as
  they were: there is no route in it to render, and none is invented.

  The live capture check's drag now arcs deliberately rather than interpolating
  straight, because a straight route is the one case where the recorded path
  adds nothing -- a check that cannot tell the two apart agrees with any amount
  of dropping it.

- **A configuration block under any heading the loader did not recognise was
  ignored in silence.** Five section names were hard-coded and only those were
  read, so a file grouped any other way -- or one whose heading was simply
  misspelled -- contributed nothing at all: the settings were in the file, the
  file was in force, and none of it applied, with no error and nothing to say
  why. Every table in the file is flattened now, whatever it is called, so a
  section is grouping for the reader and nothing else; an unknown *key* is
  still refused by name, in whichever section it appears. Found by auditing
  every key in the example against the code -- which is also what turned up the
  stale `record_motion` notes above. Two guards came out of it: the example is
  asserted to *be* the defaults, and every setting is asserted to be named in
  it.

- **The wait a chord had earned was thrown away by the pointer move after it,
  and measured from the wrong event when it was not.** `_settle_after_key_action`
  restores the gap a keystroke is followed by where `normalize.py` dropped it
  (below `pause_threshold`), and it is owed to the *chord* -- a `Win+R` opens a
  window the next line addresses. It was tracked as "a keystroke is pending",
  set after every event, so a move in between cleared it and the click that
  actually needed the pause got none. The flag was also answered by each
  event's own `delay`, which is the interval to the event *before* it: a click
  0.2s after a move that was itself 0.7s after the chord read as 0.2s -- under
  the floor -- on an interval the recording had spent 0.9s on. The timestamp of
  the keystroke is kept now, the wait is derived from it, and a move neither
  takes it nor cancels it, since a move is the step towards the line that does.
  An input event or a recorded `Pause`/`WaitForIdle` consumes it, because
  either the line that addressed the new window has already run or the seconds
  are already in the script.

- **A character outside the Basic Multilingual Plane recorded as two unpaired
  surrogates, and the script could not be written.** `SendInput` sends one
  `VK_PACKET` keystroke per UTF-16 code unit, so an emoji arrives as a high
  half and a low half. `chr()` on each half is a lone surrogate -- not the
  character -- and joining the two does not decode them either, because a
  Python string is code points and not UTF-16 units. `normalize.py` carried the
  halves into one `TextInput`, the generator wrote them into
  `gui.type_text(...)`, and the first thing that had to encode that string
  raised `UnicodeEncodeError`: `--regenerate` died writing the file it had just
  built. The high half is held back until its pair arrives now, and an unpaired
  half -- no pair coming, which an ordinary key in between establishes -- is
  dropped rather than passed on, since it has no character to replay.
  Held back means not enqueued either: the first version still queued the
  high half as a text-less press, which the normalizer turns into a
  `KeyStroke`, so the script opened with `gui.tap_key("U+D83D")` -- a key name
  pyguitest rejects -- ahead of the `type_text` for the character it belonged
  to. Found by review, since the live run typed no emoji, and pinned by a test
  that runs a pair through the normalizer rather than stopping at the backend.

- **A recording made through an X server on a Windows machine described itself
  as a native Windows desktop.** Windows can run Xming, VcXsrv or WSLg, and
  `backend = "xrecord"` there records X clients -- but every question about
  which platform a recording was of was answered from `sys.platform`, so the
  context was asked for as `win32` + `uia` (a native desktop none of whose
  windows are in the recording), `$DISPLAY` was cleared out of the header of
  the one recording that display explains, the session was described as "for
  this desktop", and the resolver relaxed its pid corroboration for an X11
  recording. The selected capture backend decides now, through one helper both
  the selection and every one of those questions go through, so `auto` still
  answers for the host and a named backend answers for itself. `probe_context`
  asks the same way, before there is a backend to ask.

- **A hook that installed off the interactive desktop was started anyway.**
  `unavailable_reason` asks whether this process is on the interactive window
  station (see its own entry above), but it is asked during *selection* --
  `Recorder.start` opens the session and only then starts the backend, and
  nothing about `Win32CaptureBackend` requires that anything selected it at
  all. A backend built on a real desktop and started after the session went
  away -- RDP dropping to a disconnected session is enough -- installed its
  hooks successfully and recorded nothing, with no error and no note. `start()`
  now refuses with the same sentence. Same shape as the selector's own fix, in
  the place where the answer can still change under a running process.

- **A recording's saved delays were trusted after the events were reordered,
  and an inserted event kept a delay measured against a predecessor it no
  longer had.** A delay is the interval to the event in front of it, so any
  event the timestamp sort moves is left holding a gap that belongs to another
  neighbour -- visible in a `recorded`/`verbatim` script as a pause in front of
  a line nothing waited for. `Recording.add` recomputed only the delays that
  were empty ("or not event.delay"), so an event arriving with its own delay
  kept it, and `Recording.from_dict` sorted without recalculating anything.
  Both recompute now, the inserted event included, and the first event's delay
  is zero in every case. Found by reading the two paths against each other:
  `add`'s docstring claims both the moved event and the one it displaces are
  recomputed from the neighbour each ends up with, and only one of them was.

- **A hand-edited timestamp could crash `--regenerate` outside the error it
  promises.** `Event.timestamp` defaults to `0.0`, so a missing one read as
  "the recording began here" over the field the model orders events by, a
  `"3.0"` string reached the load-time sort and raised `TypeError` from
  comparing a float to a str -- not the `ValueError` `Recording.from_dict`
  documents and `main()` catches -- and a `NaN` sorted into an order nothing
  can explain, since it compares false to everything including itself.
  `event_from_dict` requires the field to be present, numeric and finite, and
  names which of the three failed. `to_dict` has always written it, so nothing
  this recorder saves is affected: a file that lost it is one a person edited.
  A JSON integer too large for a float (`10**1000` is valid JSON) is the
  fourth: `math.isfinite` converts before it looks, and raised `OverflowError`
  from outside the same contract, so it is reported as not finite too.

## [0.3.0] — 2026-09-13

Two threads. One is the `motion` setting, which decides how a pointer move is
rendered — shaped, recorded, or the teleport every recording has produced until
now. The other is the floor and the prose catching up to what the code already
did, so that a generated script names only what the pyguitest installed beside
it can answer.

### Added

- **A `win32` capture backend: this recorder is no longer X11-only.** Two
  `WH_KEYBOARD_LL`/`WH_MOUSE_LL` hooks stand in for XRecord on native Windows —
  the platform's own counterpart, and the only route available: Windows has no
  interface that lets one process observe another's input the way XRecord
  does, and Microsoft's documented alternative, raw input, needs a
  message-only window this first pass does not build. `choose_backend`
  prefers it automatically on Windows (never falling back to `xrecord`, which
  would silently record only whatever X clients happen to be running under
  Xming, VcXsrv or WSLg — a phantom-desktop recording with no error at all)
  and still honours an explicit `backend = "xrecord"` for whoever wants that
  anyway.

  The honest limit this backend carries and XRecord does not: **a low-level
  hook that misses `LowLevelHooksTimeout` (300ms by default, 1000ms the most
  any recent Windows build will honour) is silently unhooked, with no
  `CallNextHookEx`, no error, and no way for this process to find out.** The
  callback is kept to the least possible work — read the structure, enqueue
  it, return — which is Microsoft's own mitigation, and the rest (keysym
  resolution, `ToUnicodeEx` for typed text) runs off that same thread rather
  than being deferred, so `analyzer/normalize.py` needed no changes at all:
  every `RawEvent` this backend produces is shaped exactly like X11's, down to
  `raw.text` being populated in the callback the same way `_printable()`
  populates it there.

  Two things XRecord cannot do at all come along with the platform:
  `RawEvent` gained an `injected` field, set from `LLKHF_INJECTED`/
  `LLMHF_INJECTED` — a synthetic keystroke or click is recorded and marked
  rather than silently dropped or silently kept indistinguishable from a
  real one, which is the same "never drop what you saw" rule this package
  applies everywhere else. And every keysym this backend names uses X11's
  own spelling (`Control_L`, `BackSpace`, `Super_L`), not pyguitest's own
  lower-cased internal vocabulary — replay would not care either way, but
  `analyzer/normalize.py`'s `MODIFIERS` table matches X11's spelling exactly,
  character for character, and a lower-cased `control_l` would have made
  every Windows-recorded Ctrl-chord invisible to it.

  **Nothing here has run on a Windows machine.** Every structure, flag and
  call shape is transcribed from Microsoft's own documentation, and the
  tests drive a fake `user32` the same shape `tests/test_x11.py` fakes
  `Xlib` — real hook installation, a real background pump thread, real
  `ctypes` structures cast from raw addresses, none of it a live Win32 API.

- **`motion`, deciding how a pointer move is rendered: `teleport` (unchanged,
  and still the default), `natural`, or `recorded`.** `teleport` is
  `gui.move_mouse()`, as every recording has always produced. `natural` emits
  `gui.move_mouse_naturally()` instead — the same call length, the same
  recorded endpoints, and a path pyguitest shapes, so the pointer is genuinely
  on its way rather than only arriving: a hover reveal, a hot corner, or a menu
  that opens on the approach now fires on the approach at replay.
  `recorded` also puts the route back, as `via=` waypoints. The default stays
  `teleport` because `_move` positions the pointer before every coordinate
  click and scroll too, where the path was incidental — shaping those would put
  a derived 0.25-1.5s in front of each one, which is the slowdown
  `_HOVER_WAIT_CAP` exists to avoid. `--natural-motion`, `--recorded-motion`,
  `--teleport-motion` and `--max-waypoints` set it from the command line.

  `recorded` is the only value that can make a script long, which is why it is
  asked for rather than assumed, and it is kept in hand by thinning rather than
  by a budget. The route goes through Douglas-Peucker at `motion_threshold`
  (8px — the line this codebase already draws between "the pointer meant this"
  and "the pointer was passing through"), which is chosen for the property that
  matters here: **every point it drops is within that tolerance of the line it
  keeps.** Measured, on synthetic routes: 500 samples of a 180px curve become
  29 waypoints, a quarter circle becomes 9, a 300-sample line carrying 7px of
  hand jitter becomes none at all, and a route that never turned emits no `via`
  rather than a route-shaped lie. `max_waypoints` (32) sits above all of that as
  a backstop, and it is met by loosening the tolerance rather than by
  subsampling — dropping every N-th point throws away exactly the corners
  thinning just identified, which is how a 12-point zigzag came out a straight
  line under a cap of 8.

  A run of positions is folded into one move only where folding is safe. A
  `MouseMove` that *is* a hover is never collapsed into one — its dwell is the
  whole point of it, and a submenu that opened because the pointer stayed would
  be lost. Nor does a run span two windows at different origins: a relative
  coordinate is an offset into where its window was at the moment of capture,
  and one `via` is rendered against a single `window_x`/`window_y` read, so a
  window that moved partway through the run would have its earlier points
  measured from an origin the script no longer has. That is the same failure
  `_ensure_geometry` already handles within one event, met across a run.

  As with the `Element.double_click` spelling, the generator asks the
  installed pyguitest whether it has the method before emitting it, so an
  install that predates it still gets a script it answers — rendered as
  teleports, with a warning — rather than one naming a method it does not have.

### Changed

- **The pyguitest floor is now 0.10.1**, the release that adds
  `move_mouse_naturally`. The `motion` setting above emits that call under
  "natural" and "recorded", so a floor that still permitted 0.10.0 would let
  pip install a pair whose generated scripts name a method the library does not
  have — which is precisely the failure `validate()` exists to catch, arriving
  as a dependency's problem rather than a generator's. The generator's own
  check for the method is unchanged, and still renders teleports with a warning
  on an install the floor would not have allowed in the first place: a checkout
  of an older pyguitest, or an install made with `--no-deps`.

- **A double click on a named element is asked of the element itself where
  the installed pyguitest can do it, and of the session where it cannot.**
  pyguitest's `Element` gained `double_click` after 0.9.0 — the release the
  floor still names — so the generator asks `pyguitest.Element` what it offers
  before it emits the call, the same way it already asked `Session`, and falls
  back to `gui.double_click_element(element)` on an install that predates it.
  An older pyguitest therefore keeps getting a script it answers instead of
  one naming a method it does not have, and no floor bump is needed to take
  the new spelling when it arrives. Nothing about the gesture changes: the
  element stays the locator, its rectangle is read at replay rather than baked
  in, and an element carrying no rectangle still degrades to two
  `Element.click()` calls. That degradation's comment now says so — it used to
  claim `Element` had no `double_click` at all, which was true of 0.9.0 and is
  about to stop being true.

- **The pyguitest floor is now 0.10.0, and the code that existed to support
  0.9.0 went with it: the generator no longer asks the installed `Element`
  whether it has a `double_click`, and never emits
  `Session.double_click_element` as a fallback spelling.** Under a 0.9.0 floor
  the two spellings named the same gesture, and which one came out depended on
  what was installed — a branch no supported install takes now.
  `Element.double_click` is what generated scripts get, and `_element_methods()`
  is deleted along with the fallback it served. The floor also buys several
  `app_id`s per window lookup, for a window named differently by each protocol,
  which pyguitest 0.10.0 added.

- **`validate()` now checks what a generated script calls on an element against
  the installed `Element`, not only `gui.*` calls against `Session`.**
  `gui.element(...).double_click()` is an attribute read on a *result* rather
  than on the `gui` name, so the older check never saw it — which meant a script
  naming a method its pyguitest did not have passed validation and failed at
  replay with the `AttributeError` naming it. The factories come from the
  generator's own sugar table, so an accessor added there is covered the moment
  it can be emitted; the other ways a script gets an element (`window_element`,
  `root_element`, `element_at`) are covered too, since these files are meant to
  be edited.

### Fixed

- **Three claims about the project were older than its code: the status page
  and the troubleshooting guide both said pyguitest could not look a window up
  by application id — the stated reason a helper function had to be carried
  into each generated script — and `pyproject.toml` gave the floor as 0.5.0 in
  one place and 0.9.0 in another while calling 0.2.0 "never tagged".** None of
  it was true any more. `app_id` lookups landed in pyguitest 0.7.0, which the
  `v0.9.0` tag the floor names is verified to contain; the generator emits
  `gui.expect_window(app_id=...)` for a window whose title drifted; the private
  helpers stopped being written into scripts in 0.2.0; and `v0.2.0` was tagged
  on 2026-09-12 with a CHANGELOG section of its own. The cost was a status page
  inviting somebody to build a feature that already existed. The `atspi`
  extra's floor is gone rather than corrected — the base dependency sets it,
  and a second copy is one more number to go stale. Found by checking whether
  the feature existed before starting on it.

- **Four documentation pages still described the release before 0.2.0,
  including two code samples and the key users are told to press to record a
  check.** The private `expect_*` helpers stopped being written into generated
  scripts in 0.2.0 — they are pyguitest `Session` methods now — but `README.md`,
  `docs/getting-started.md` and `docs/recipes.md` still showed the old
  free-function call `expect_text(gui, ...)` and still explained that the
  helpers were "written into the generated file". The same pages and
  `docs/troubleshooting.md` also told users to press **Ctrl+F1**, which was the
  default until 0.2.0 moved it to **Ctrl+1** — precisely because a laptop's bare
  F1 commonly sends `XF86_AudioMute` rather than `F1`, so the press is never
  matched and is silently recorded as an ordinary keystroke. The instructions
  were therefore describing the exact failure the change existed to remove. Two
  pages also stated a pyguitest floor of 0.5.0 against `pyproject.toml`'s
  0.9.0, and both copies of the sample generated file still opened
  `Profile: pyguitest-0.5` against a generator `PROFILE` of `pyguitest-0.9`.

  `tests/test_docs.py` is the new guard. It compares the prose against the real
  code rather than grepping for words: the stated floor against `pyproject.toml`,
  the sample header against `PROFILE`, the documented check key against
  `Settings.check_key`, and every documented `--flag` against the CLI parser —
  plus that every relative link and every entry in a page's own table of
  contents still resolves. pyguitest's `test_docs.py` and python-libei's
  `test_documentation_shape.py`/`test_documented_examples.py` were already
  doing this; this repo's suite was all code and no prose, which is how a
  release could land with four pages describing the one before it.

## [0.2.0] — 2026-09-12

Everything here came out of recording real applications and replaying what
came back: MATE's Applications menu, a GNOME Text Editor window on
GhostBSD, KDE's Kickoff. Recording was already right in each case — what
the generated script did with it was not, and each fix below is a replay
that did the wrong thing on a real desktop.

### Added

- **Hovering is recorded now**, as a `MouseMove` carrying how long the
  pointer rested (`hover_threshold`, default 0.3s). A hover is an input:
  it opens submenus, shows tooltips, and starts the auto-scroll on a long
  menu — and none of it is a click, so a recording that kept only clicks
  replayed a pointer teleporting to a coordinate that was only valid
  *because* of a hover that never happened. Found live on MATE: the
  Applications menu opens a category's submenu on hover, so a recorded
  click on "Text Editor" at (226, 368) replayed onto bare desktop — the
  submenu holding it was never opened — and dismissed the menu instead.
  The generated script now renders the hover as the move plus the wait
  that makes it one, capped at 2s.

  Deliberately not built as menu detection: menus are override-redirect
  windows that do not appear in the window list at all (confirmed live —
  `windows()` showed nothing while a menu was open, and `window_at()` on a
  menu entry returned the desktop), so recognizing them means dropping to
  raw X11 for something Wayland has no equivalent of, and it would only
  ever solve menus. Resting the pointer is observable everywhere.

  The pointer is tracked for this without paying `record_motion`'s price:
  position and time only, with the resolver consulted once per hover
  rather than once per motion event.

- **`Recorder.on_stop_progress(got, needed)`**, called on a stop-key press
  that registers but does not yet complete the run. Pressing the stop key
  once has no visible effect at all, so the natural response is to pause
  and check before pressing again -- long enough, live, to exceed
  `stop_key_interval` and have the first press discarded as the recorded
  application's own keystroke. The CLI now wires this up to print
  `Escape (1/2) -- press again within 2s to stop.` (using whatever key and
  interval are actually configured), so there is no need to guess whether a
  press was seen.

- **Two new, off-by-default flags for quieting warnings on a replay you
  already trust**: `--suppress-keymap-warning`/`suppress_keymap_warning`
  silences pyguitest's own `KeymapWarning` (uinput can type the wrong
  characters entirely silently when record and replay machines have
  different keyboard layouts -- real signal the first time, noise on
  repeat runs of a script you have already checked), and
  `--suppress-atspi-chatter`/`suppress_atspi_chatter` silences GLib's
  "dbind" log domain (native AT-SPI registry chatter that never goes
  through Python's `warnings` module at all -- confirmed unrelated
  background noise on a desktop where the accessibility bus is not scoped
  to one display, not a signal of anything wrong with the script). Both
  emit a one-line comment in the generated script explaining why the
  suppression is there. See `docs/recipes.md`'s "Quieting warnings you
  already know about".

### Changed

- **Generated scripts no longer carry a private copy of `expect_window`,
  `expect_element`, `expect_text`, `expect_checked`, `expect_showing`, or
  `double_click_element` -- they call the pyguitest `Session` methods of the
  same names instead** (new in pyguitest 0.9; see its changelog). A window
  binding used to read `window = _expect_window(gui, "Title", timeout=10)`
  followed, at the bottom of the file, by a ~30-line function definition
  duplicated into *every* script that needed one; it now reads
  `window = gui.expect_window("Title", timeout=10)` and nothing else, with
  the exact same behavior (settle, retry-focus, raise on timeout) living
  once in pyguitest instead of once per generated script. Raises the
  minimum pyguitest version accordingly (see the dependency comment in
  `pyproject.toml`).

- **`stop_key_interval`'s default is now 2.0s, not 1.0.** 1.0 measured live
  as too tight for how people actually press it: a real capture showed
  1.333s between the release of a first Escape press and the start of a
  second meant as the same deliberate run -- comfortably past the old
  default, so the first press was discarded and a third press was needed to
  actually stop. Paired with the progress feedback above rather than
  instead of it, since a wider window alone does not tell anyone whether
  their first press was seen.

### Fixed

- **Binding a window raised and focused it, which dismissed any menu that
  was open.** Found live on MATE: a script that only wanted the desktop's
  origin to offset a menu click by got `gui.expect_window("Desktop", ...)`,
  which activated the desktop — raising it over the open Applications menu,
  dismissing it, and leaving every click that followed landing on bare
  desktop. The replay opened the menu, closed it, and did nothing else.
  A lookup is now a lookup: `expect_window` finds a window and does not
  touch it. The settle-and-confirm-focus behavior moved to pyguitest's new
  `Session.focus_window()`, which a generated script now calls in the two
  places that actually need it — where the recording carries a
  `WindowActivate`, and immediately before typing into a window — rather
  than on every window it happens to bind. Typing is the case that matters:
  a click lands at its coordinate whether or not the window was ready, but
  a keystroke goes to whatever *does* hold focus, and a freshly-opened
  window can exist before the window manager has focused it. Confirming
  focus on every bind was the overcorrection in the other direction, and
  dropping it entirely was this fix's own first overcorrection: it sent
  `type_text` into whatever had focus, usually the terminal running the
  replay. Generated scripts no longer declare `Capability.WINDOW_ACTIVATE`
  unless they actually focus something.

- **Two clicks the recording made close together but not close enough to
  merge into a double-click could replay fast enough to trigger the target
  app's own double-click gesture -- toggling a window's maximize state
  instead of the plain close it was recorded as.** Root cause in
  `normalize.py`: clicks under `double_click_interval` (0.4s) apart merge
  into one double-click event, and only a gap of `pause_threshold` (1.0s)
  or more becomes an explicit `gui.wait(...)`; a real gap in between --
  long enough to be genuinely separate, too short to be worth a comment --
  fell through both and was silently dropped, so the generated script
  issued the two clicks back to back. Reproduced live on GhostBSD/MATE:
  three real, separately-timed clicks near a GNOME Text Editor window's
  close button replayed as a fast pair that read as a double-click on the
  header bar, toggling maximize instead of closing. Fixed in the
  generator, not `normalize.py` -- the dropped gap's exact duration is not
  worth reconstructing, only that two clicks the recording already decided
  were separate must not collapse back into one on replay -- by inserting
  a fixed 0.5s `gui.wait(...)` between any two coordinate clicks rendered
  with nothing else in between.

- **A generated script's pointer actions had no synchronization at all when
  a click resolved to no window at all -- not even the desktop -- leaving
  it to the user's own recorded pause, which was too short to notice on a
  fast, confident click.** Same live KDE reproduction as the resolver retry
  below: dismissing GNOME Text Editor's own in-window "Discard changes?"
  sheet with two clicks close together in time meant `normalize.py`'s
  1-second `pause_threshold` never saw a gap worth turning into an explicit
  wait, so nothing paced the second click against the sheet still
  animating in. `target.window is None` is the one case a generated script
  has nothing else grounding the point in, so it is now also the one case
  that gets a small (0.3s) unconditional settle wait before the pointer
  moves there, regardless of what the recording user happened to notice.

- **A click resolving to no window at all -- not even the active-window
  fallback -- gave up permanently on the first empty answer, even when the
  window was real, already active, and resolvable moments later.**
  Reproduced repeatedly live on KDE: dismissing GNOME Text Editor's own
  in-window "Discard changes?" sheet (not a separate top-level window --
  confirmed live, it never shows up in a window list of its own) with two
  clicks close together in time recorded with zero window attribution
  every single time, forcing both into bare, unanchored absolute
  coordinates that then had to also survive the window opening at the same
  screen position on every future replay. `DesktopResolver._window()` now
  retries the whole hit-test / decoration / active-window chain up to twice
  more, a beat apart, before giving up -- most likely recovering from a
  slow kdotool subprocess round trip racing a fast second click, not a
  genuinely missing window. Bounded and best-effort: a click that truly has
  no window still degrades to a coordinate exactly as before, just after a
  fair chance to resolve first.

- **A freshly-opened window's geometry could be read before it finished
  animating into its final position, so a click computed from it could
  land wherever was really there instead -- and the keystrokes meant for
  the new window went there too.** Seen live on KDE: after the Kickoff
  scroll-to-"Text Editor" fixes above got it opening reliably, typing meant
  for GNOME Text Editor landed in the Konsole the replay script itself was
  running in. `_expect_window` found the window (it existed the moment
  KWin fired a window-created event) and immediately read its geometry to
  compute a click point -- but "exists" and "finished sliding into its
  resting position" are not the same moment, and nothing between those two
  calls waited for the second one. `_expect_window` now reads geometry
  again a couple of times, a beat apart, and only returns once two
  consecutive reads agree; a window whose geometry never stops changing
  within that budget is used as last read rather than waited on forever,
  so this costs nothing extra once a window is already settled (the
  overwhelmingly common case) and only spends time here when there is
  something real to wait for.

- **A window identified only by an ambiguous app_id could be silently
  matched to the wrong window instead of the one actually meant, or the
  generated script could time out waiting for it forever.** Seen live on
  KDE: a drag inside KDE's Kickoff menu resolved its end point to a window
  reporting app_id "plasmashell" with no usable title -- but the desktop,
  the panel, and the popup itself all report that same app_id, since one
  process owns all three. Depending on which backend a script replays
  against, matching on app_id alone either found some *other*
  plasmashell-owned window first (wrong window, no error at all) or found
  none, because not every backend fills app_id in yet (`KdotoolBackend`
  never did, see the matching pyguitest fix) and the wait then ran out its
  full timeout. `WindowRef` now records whether another window open at the
  moment this one was identified shared its app_id; when that is true and
  there is no title to fall back on, the window is no longer treated as
  addressable at all, and every locator that depended on it (a wait, an
  activation, a coordinate computed relative to its origin) falls back the
  same way it already does for a window with no identity whatsoever --
  absolute coordinates, or a plain comment explaining why.

- **A recording where every single event turned out unaddressable generated
  a script that did not even parse.** `with pyguitest.connect() as gui:`
  needs at least one indented statement under it; a body made entirely of
  explanatory comments (the fallback above, `_window_lookup`'s own "no
  title and no app id" case, and others) is not one, and the emptiness
  check guarding against exactly this only caught a body with *no lines at
  all*, not one with comments and nothing else. Now checks for at least one
  non-comment line and emits `pass` when there is none, regardless of
  whether comments are present.

- **The terminal the recorder itself was running in was recorded as if it
  were an application under test.** `ignore_pids` exists to keep the
  recorder out of its own recording, but it only ever held `os.getpid()` --
  and the recorder has no window of its own. It runs in a terminal, and it
  is that *terminal's* pid the window carries, so the window the recorder
  was being driven from looked like any other. Seen live on KDE: typing into
  GTK4's Text Editor was attributed to the Konsole the recorder was running
  in, because AT-SPI named a focused text field owned by that terminal and
  the resolver was happy to match it. The generated script then waited for a
  window titled after that terminal's foreground process -- reading
  `pyguitest-recorder` while recording and `python3` while replaying -- so it
  matched nothing and aborted the run on a window the typing never needed.
  The nearest ancestor process that owns a window is now ignored too. It
  stops at the *first* such ancestor rather than ignoring the whole
  ancestry: a desktop-launched chain reaches the session's own shell a few
  steps further up, and ignoring `plasmashell`/`gnome-shell` would blind the
  recorder to the panels and menus it most needs to see. An ancestry with no
  window-owning process in it -- the recorder driven over SSH -- contributes
  nothing, and the process table is read through `ps` rather than `/proc`,
  which FreeBSD does not have without linprocfs.

- **A drag that ended in a different window than it began in made the *next*
  click look like a return to that window, and the `activate_window` emitted
  for it dismissed whatever popup the recording was working in.** Seen live
  on KDE: a press-drag-to-scroll inside the Kickoff menu began inside the
  Xwayland Video Bridge's rectangle -- the capture apparatus, which happened
  to sit under the pointer -- and ended below it, on the desktop. Kickoff
  itself is a native-Wayland popup with no X11 window at all, so hit-testing
  cannot see the thing actually being scrolled and answers with whatever is
  behind it. Since a drag's window is tracked by its *start*, the click that
  followed read as "back on the desktop", and the generated script raised
  the desktop between the scroll and the click that depended on it: the
  scroll replayed at exactly the right screen coordinates, the raise closed
  the menu, and the click landed on bare desktop, so the application it was
  supposed to open never opened. Note that the coordinates were never wrong
  -- both endpoints reconstruct to the recorded screen positions -- which is
  why this looked like a failed scroll rather than a spurious window raise.
  A drag whose ends disagree about the window now changes neither the
  current window nor what counts as visited, since it says nothing
  trustworthy about where the recording *is*. Tracking the end instead would
  only move the same failure to drags that cross the other way; refusing to
  guess holds in both directions, and a genuine drag between two windows
  still gets its raise from the next event that acts in one of them.

- **A recorded window title could carry a trailing space real backends
  never agreed it had, so a matching window still failed to be found at
  replay.** Seen live on KDE: the same window's title came back as
  `"Desktop @ QRect(0,0 1920x1080) "` from whatever backend recording
  used, but neither kdotool nor KWin's own live `window.caption` scripting
  property ever reported that trailing space when checked directly against
  the running desktop -- confirmed both ways. Since `wait_for_window`
  matches literally, that one invisible character was enough to make an
  identical-looking window never match. Titles are now stripped of
  surrounding whitespace where a window's identity is first captured, so a
  whitespace-only difference can no longer decide a match, or register as
  the title having drifted.

- **A generated script assumed `wait_for_window` always finds its window,
  so a timeout crashed with a raw error naming neither the window nor the
  real cause.** `wait_for_window` returning `None` on timeout is documented,
  correct behavior -- but every generated call site handed the result
  straight to `gui.geometry()`/`gui.activate_window()`/etc. with no check,
  so a `None` slipped through to whichever one ran first and crashed several
  frames down inside that backend. Seen live on a KDE replay: the very first
  `wait_for_window(...)` call fed straight into `gui.geometry(...)`, which
  crashed with a bare `TypeError: expected str, bytes or os.PathLike object,
  not NoneType` from deep inside `subprocess.run` -- nothing in that error
  named the window, or said it had never appeared. Window lookups now go
  through a new `_expect_window` helper, mirroring `_expect_element`'s
  existing shape: a clear "expected a window matching ... but none
  appeared" failure, at the point that actually went wrong.

- **`Recorder.run()` could crash outright and lose the entire recording,
  including anything `--save-session` would have kept, on nothing worse
  than a menu closing at an unlucky moment.** `DesktopResolver.focused()`
  read `session.focused()` inside a `try`/`except`, but the very next line
  -- `element.role in WINDOW_ROLES` -- read the live accessibility bus
  again, unguarded. The two are separate reads, not one atomic snapshot:
  an element `focused()` could still hand back is not guaranteed to still
  exist by the time `.role` is asked, and a menu closing (Escape, most
  often) is exactly the kind of moment that un-existing happens in. Seen
  live: stopping a KDE recording with Escape, Escape crashed the whole
  process on a `gi.repository.GLib.GError` ("No such object path") that
  had nothing to do with the recording itself, with no recording saved to
  show for it. `.role` is now read inside the same guard as `focused()`.

- **A click on an element AT-SPI offered no action for at all generated
  `Element.click()`, which fails at replay on every non-GNOME Wayland
  compositor.** *Elements lead, coordinates follow* took "AT-SPI can name
  it" as reason enough to prefer the element path, without checking whether
  AT-SPI actually offered a way to click it. `Element.click()` needs either
  a `click`/`press` AT-SPI action or dogtail's own coordinate click, which
  itself needs GNOME's `gnome-ponytail-daemon` -- absent everywhere else.
  KDE's QML-based Kickoff menu (`Applications > Office`, `Development`, and
  its other categories) exposes neither: confirmed live on a real KDE
  session (`node.actions == {}`) after a recorded script crashed on exactly
  this line, one click after the launcher opened. `ElementRef` now carries
  the AT-SPI actions seen at record time, and the element path is offered
  for a click only when one of them is usable -- otherwise this falls
  straight to a coordinate, the same way it already did for a right click
  `Element.click()` cannot express. `actions=None` (a session saved before
  this field existed) is treated as unknown rather than "confirmed none", so
  `--regenerate` on an old `.json` does not downgrade elements that were
  working fine.

## [0.1.0] — 2026-09-10

The first working version. Records X11 input, resolves what each action
pointed at, works out what every pause was waiting for, and writes pyguitest
source.

### Added

- Canonical event model with a JSON format, so a recording outlives the
  script generated from it and can be re-rendered against a later pyguitest.
- XRecord capture backend, the only interface on this stack that lets one
  client observe another's input.
- Window and element resolution: a click becomes `gui.button("Save").click()`
  where AT-SPI can name what was under it, a window-relative coordinate where
  it cannot, and an absolute one only as a last resort.
- Element resolution now goes through pyguitest's own
  `Capability.ELEMENT_GEOMETRY` — `element_at()`, `extents()` and
  `Element.pid`, added upstream for this and released in pyguitest 0.4.0 —
  instead of calling
  `Atspi.Component` through `gi` directly. The recorder opens one session
  composing `x11` (windows, scoped to the recorded display) with `atspi`
  (elements), and the capability doubles as the version check: a pyguitest
  without it degrades the recording to coordinates rather than failing.
- A double click at a coordinate emits pyguitest's own `gui.double_click()`,
  added to pyguitest after this project first shipped with no way to express
  one, and released in 0.4.0. On a *named* element it emits a
  `double_click_element` helper instead, since `Element` has no
  `double_click` of its own -- see the fix below for why two `Element.click()`
  calls are not a substitute.
- `docs/testable-guis.md`, for the application developers on the other end of
  a recording that came out as coordinates: what to publish so a control can
  be named, with every claim marked as measured or as taken from toolkit
  documentation. Its app-id advice now says which value that actually is on
  X11 — `WM_CLASS` is a pair and tools read the *class* — since "set the app
  id" is not actionable without that, and its widget-position section carries
  the three-application GTK 4 measurement rather than the single dialog it
  started from.
- The generated script's header carries **the recorder's own version**, not
  only pyguitest's -- the profile says which API the calls were checked
  against, this says which recorder emitted them. `--no-header` drops the
  docstring; `--header TEXT`, or a multi-line `header` in the config file,
  puts your own text above it while keeping the provenance block below.
- **The diagnostic notes moved to the end of the file.** One recording of a
  text editor put forty lines of them above the first import; the header now
  carries a one-line pointer and the notes sit in a comment block after
  `main()`. Long emitted comments are wrapped, too -- a comment is opaque to
  `ruff format`, so it was the one thing in a generated file that could run
  past the line limit.
- A long run of one key collapses into the loop it obviously is. Clearing a
  field with Backspace rendered as twenty consecutive identical lines; the
  recording still holds every tap, so this is a rendering decision and an old
  recording picks it up on `--regenerate`.
- `--record-motion` has a command-line flag at last. It was a config-file key
  only, which made the one setting that records hover-driven menu navigation
  undiscoverable from `--help`.
- **Checks, which are what make a recording a test.** Pressing Ctrl+F1 over
  something records a check on it, and the generated script verifies it: a
  checkbox against its state, a field or a label against what it read, any
  other named element against being on screen, and a window against being
  open. Without them a generated script asserts nothing and passes as long as
  it does not raise — clicking Save and never looking at the result passes
  against a build where saving silently fails. The `expect_` functions are
  written into the generated file rather than imported, so its only dependency
  is still pyguitest; they name the element, the wanted value and the actual
  one when they fail, and retry until their timeout, because a check recorded
  the instant an action returns races an application that has not redrawn.
  Password fields are redacted as typed input is, and a check that resolved to
  nothing is reported in the script's header rather than dropped.
- Both bound keys are configurable and take a chord syntax (`Escape`,
  `ctrl+Escape`, `ctrl+shift+F1`), matched exactly so binding one leaves the
  combinations around it to the application. The defaults moved to what
  laptops actually have: **Escape pressed twice** to stop, since many
  keyboards have no Pause key, and **Ctrl+F1** to check, since a bare F9 is a
  screenshot key on some laptops and a bare F1 is help nearly everywhere.
  Stop presses that do not complete a run are passed through and recorded, so
  "press Escape to close the dialog" stays recordable; `--stop-presses 1`
  restores single-press behaviour for a key nothing else wants.
- Window variables and comments are named from the **title**, while window
  *identity* still keys on the app id. The two want different fields: the app
  id is what does not drift, and the title is what a reader recognizes. This
  had no visible effect while X11 reported no app id at all; the moment
  pyguitest started populating it from `WM_CLASS`, a window called "Recorder
  Check" began binding to `zenity` and its comment read "the recording moved
  back to 'zenity'". Also stopped reading a one-dot app id as reverse-DNS,
  which bound `check_app.py` to `py`; two dots are required now, so
  `org.gnome.TextEditor` still shortens and a program name does not.
- **Typed text is attributed by keyboard focus**, not by where the pointer
  happened to be resting. A run of typing asks the toolkit what has focus, so
  a field reached by Tab, by an accelerator, or focused by the application
  itself is named — none of which the pointer sees. It also works where
  hit-testing cannot: GTK4 publishes a size at the origin and no position for
  every widget, so `element_at` returns the frame for essentially every point,
  while focus involves no geometry and is measurably reliable. The live check
  now generates `gui.text_field("Name").set_text("Ada")` where it produced
  `gui.type_text("Ada")` before — the first element this harness has ever
  named on that stack.

  Believed only when corroborated, since focus carries no coordinate to check
  against: a *toplevel* holding focus means the desktop publishes no
  per-widget focus (GNOME Shell holds it session-wide) and reads as no answer;
  the process must own a window on the recorded display, or the answer came
  from another session over the login-scoped accessibility bus; and the window
  is the one the element's accessible ancestry names, not the first the
  process owns — zenity owns both its dialog and a window called "zenity", and
  taking the first generated a stray `wait_for_window("zenity")` for typing
  that went into the dialog. The last clicked text field remains the fallback.
- **Synchronization inference.** Each recorded pause is asked what it was
  waiting for and answered from what the events themselves saw: a window that
  had never been seen becomes `wait_for_window`, a new element in an open
  window becomes `wait_for_element`, and an unexplained pause becomes
  `wait_for_idle` on the window's process. A sleep is what is left when
  nothing better could be established, and the script says so.
- Generated scripts open with `gui.require(...)` naming what they use, and are
  validated before being offered: every `gui.<method>`, `Capability` and `Role`
  is checked against the installed pyguitest, and any name the module reads
  without binding is reported.
- `scripts/live-capture-check.py`, which records a real application on a
  private X server and runs the whole pipeline over the result. CI runs it.
- A button recorded as `"button"` now generates `gui.button("Save")` rather
  than the longhand `element()` form. at-spi2 renamed `ATSPI_ROLE_PUSH_BUTTON`
  to `ATSPI_ROLE_BUTTON` without changing its integer, so which spelling a
  recording carries depends on the at-spi2 it was made against — and 2.61.1
  emits only the new one, so the sugar had stopped firing on a current
  desktop. Both names map to the same accessor and the same `Role` constant.

  **This needs the matching pyguitest fix**, which accepts both spellings in
  its own role lookups and shipped in **pyguitest 0.5.0** — which is why the
  dependency floor is 0.5.0 rather than the 0.4.0 that first provided
  `ELEMENT_GEOMETRY`. On an older pyguitest, `gui.button("Save")` searches
  `"push button"` and finds nothing on a current desktop, where the longhand
  `element(role="button", ...)` this replaces did work.
- Lint and type settings matched against pyguitest's, taking the stricter of
  the two throughout: `max-complexity` ratcheted from 15 to 11 (nothing under
  `src/` or `tests/` exceeds 8), mypy's `sqlite_cache = false` carried over so
  the type checker runs on a Python built without `_sqlite3`, and `strict`
  kept, which already implies the three flags pyguitest sets by hand.
- **`--doctor` and every recording now say when Chromium or Electron will
  resolve to no element**, rather than leaving it to read as a resolver bug.
  Chromium — and so Electron, VS Code, Slack and the rest — builds no
  accessible tree at all until something announces that an assistive
  technology is running (`org.a11y.Status.IsEnabled`), so element resolution
  can be genuinely working (a GTK or Qt window resolves fine) while a
  Chromium-family window silently finds nothing. `DesktopResolver` now checks
  the same probe pyguitest's own `assistive_technology_enabled()` measures,
  and adds a note — through the same warnings mechanism `--doctor` already
  surfaces and every recording's environment block already carries — only
  when the answer is a measured `False`; an unmeasurable answer (`None`, no
  `gdbus`, no bus) stays silent rather than warning about a gap that may not
  even apply.
- **Trimming a saved recording**, without hand-editing the generated script.
  `--from SECONDS`/`--to SECONDS` drop everything outside a time window;
  `--drop N[,N...]` drops specific events by their 0-based index in the
  original recording — indices are always into the *original* list, so
  `--from 8 --drop 0` unambiguously means "the very first event", not
  whichever event happens to be first among `--from`'s survivors. Works with
  `--regenerate` on a saved `.json`, and equally right after a live
  recording, ahead of both re-analysis and `--save-session` — so a trim is
  applied once and the saved copy keeps it, rather than needing to be
  repeated on every future `--regenerate`. An out-of-range `--drop` index is
  reported and refused rather than silently ignored.

### Fixed

- **A click on a window's own titlebar/close button recorded as a click
  inside a different, unrelated window.** pyguitest deliberately reports
  only a window's client rectangle, never the window manager's own
  decoration -- but `DesktopResolver`'s hit test used plain bounding-box
  containment over that rectangle alone, so a click on a titlebar or its
  close/minimize/shade buttons (which sit outside it) fell straight through
  to whatever *other* window's rect happened to occupy that screen pixel,
  which is nearly always something, since decorations hug a window's edge.
  Found live on Xfce/xfwm4: closing "Application Finder" by its titlebar X
  was recorded as a click deep inside a terminal window sitting behind it --
  confirmed by computing that the recorded coordinates landed within a
  couple pixels of the titlebar region twice, in two independent recordings.
  `_window()` now prefers the active window over a plain hit-test match when
  the point falls just outside the active window's rect (within the new
  `DECORATION_SLACK`, sized from a live `_NET_FRAME_EXTENTS` reading) but the
  plain match found something else -- the active window is almost always the
  one whose chrome was just clicked.

- **`Recorder.start()` leaked the pyguitest session if the capture backend
  failed to start after the session was already open.** The session opens
  before `self._backend.start()` is called, with no try/except around that
  last step -- so RECORD being missing, the second X11 connection being
  refused, or the capture thread failing to start left the session's
  connections open with nothing to close them: the CLI's own
  `except CaptureUnavailable: return 1` never reaches `Recorder.stop()`,
  which only runs in the `finally` around `Recorder.run()` -- a path
  `start()` failing never lets the caller reach. Fixed by wrapping
  `self._backend.start()` and calling `self.stop()` before re-raising,
  mirroring the identical try/except-then-`stop()` pattern
  `X11CaptureBackend.start()` itself already uses one layer down. Found by
  a repo-wide bug audit, not live.

- **A `--header` value containing `"""` corrupted the generated file.** The
  custom header text is spliced directly into the module's own
  triple-quoted docstring with no escaping, so a licence block or a ticket
  reference containing an embedded `"""` (a plausible value someone pastes
  in) closed the docstring early -- the rest of the intended header became
  bare top-level string statements, and the real closing `"""` further down
  reopened an unterminated string that swallowed the remainder of the
  module. `_header()` now escapes an embedded `"""` as `\"""`, which reads
  as a literal `"""` inside the rendered docstring rather than closing it.
  Found by a repo-wide bug audit, not live.

- **Two windows launched independently could still collapse onto one
  generated binding, the same failure class as the app_id-alone bug
  below, just reopened one field over.** `_window_var`'s dedup key was
  `(app_id, title)` -- safe against title drift (the resolver pins a
  window's *first-seen* title and reuses it), but two windows that are
  genuinely different can still be first seen with the identical title:
  two "Open File" dialogs from different processes, or two freshly-opened
  windows of one app with an unnumbered default title. `pid`, which
  already survives on `WindowRef` for exactly this reason, is now part of
  the key too, catching every case where the collision is between
  different processes. It does not catch two windows of the *same*
  process sharing both an app_id and a first-seen title (two dialogs from
  one running instance) -- `WindowRef` deliberately carries no live handle
  to distinguish those (see its own docstring), so they still collapse to
  one binding; see `_window_var`'s docstring for the full reasoning. Found
  by a repo-wide bug audit, not live.

- **Generated window lookups would have started silently failing to match
  any title containing regex metacharacters, once pyguitest is upgraded.**
  `_title_pattern()` used to escape a recorded title before emitting it
  (`"Document (1)"` -> `"Document \(1\)"` in the generated source), because
  `wait_for_window`/`find_window`/`window_element` used to compile a plain
  string as a regex unconditionally. That upstream pyguitest behavior
  itself changed -- found live, validating against a real KDE Plasma 6 /
  KWin session, where `window_element(window.title)` raised
  `WindowNotFound` for GNOME Text Editor's own default title, "New Document
  (Draft) - Text Editor" -- to match a plain string literally, as a
  substring, escaping it internally instead. Once pyguitest carries that
  fix, this generator's own pre-escaping would have doubled up: `re.escape`
  on a string that already contains literal backslashes turns `\(` into
  `\\(`, which matches nothing real. `_title_pattern()` now emits the raw
  title unchanged and lets pyguitest do the one escape; the floor on
  `pyguitest` bumped accordingly (see `pyproject.toml`).

- **Two same-named elements in different containers were indistinguishable
  in generated scripts.** `ElementRef.path` (the chain of named ancestors)
  was recorded but never read by the generator, so a Save button in a Save
  As dialog and one in Preferences both rendered as the identical
  `gui.element(role=..., name="Save")`, matching whichever one pyguitest's
  search happened to find first. The generator now scans the whole
  recording once for (role, name) collisions and scopes each colliding
  element to the nearest ancestor in its own path that is not shared by any
  other member of the group, emitting `within=<ancestor>` (walking outward
  past a shared immediate parent when needed, and skipping any ancestor
  with no name -- a nameless container cannot be looked up either). Where
  no named, unshared ancestor exists anywhere in the path -- two
  identically structured panes, say -- the elements are left unscoped, but
  the script now carries a header warning naming the collision instead of
  silently guessing. Checks (`expect_text`/`expect_checked`/`expect_showing`)
  and sync-inferred waits (`wait_for_element`) get the same scoping as
  clicks -- both render through separate paths (`_expect` and
  `_emit_waitforelement`, not `_element_expr`) that needed the identical
  fix, and now take `within=` too.

- **X11 keyboard capture only ever read Shift, ignoring CapsLock and
  AltGr/group-2 layouts entirely.** `_key()` looked up a keysym at index 0
  or 1 -- group 1, unshifted or shifted -- so a CapsLock-affected letter or
  an AltGr-produced character (group 2, selected by whichever modifier the
  server binds to Mode_switch/ISO_Level3_Shift) recorded whatever group 1
  happened to hold at that keycode instead. `_resolve_keysym` now finds the
  server's actual group-switch modifier once in `start()` (not assumed to
  be Mod5 -- `xmodmap` can bind it to any of Mod1-Mod5, and a layout with
  no third level leaves it unset, which reads as before this fix) and
  treats Lock as a second Shift only for a keysym pair that is actually one
  letter's two cases, matching `XLookupString`'s own interpretation rules.

- **A malformed or hand-edited recording could leak a display connection, or
  fail with a bare `KeyError`/`TypeError` instead of a message naming what
  was wrong.** Three items from the external review batch, all real:
  `X11CaptureBackend.start()` only ran cleanup for the "no RECORD extension"
  case, so any later failure -- the second connection refused,
  `record_create_context` rejected -- leaked whatever had already been
  opened; now the whole setup runs under one try/except that tears down
  everything opened so far. `event_from_dict`/`Recording.from_dict` did no
  validation of their own, so a missing `kind`, an unknown one, or a
  required field left out of a hand-trimmed recording (`--regenerate` exists
  precisely to invite that kind of editing) surfaced as a raw exception from
  wherever the code first touched the bad value; both now raise `ValueError`
  naming the event index and what was wrong, which `main()` already catches
  and reports cleanly. `Recording.save()` wrote directly to the target path,
  so an interrupt mid-write (a crash, a full disk, Ctrl-C) could leave a
  truncated, unparsable file in place of a working recording -- possibly the
  only copy of one that took real effort to make; it now writes to a temp
  file in the same directory and renames it into place, which is atomic on
  the same filesystem.

- **Two windows of one application could silently collapse into one
  generated binding.** `_window_var` keyed a window's variable on `app_id`
  alone, but `app_id` names the *application*, not the window -- two
  terminal windows of one app share an app_id, so clicking in the second
  one generated a click against the first one's `wait_for_window` binding
  instead, with no error anywhere in the pipeline. The key is now
  `(app_id, title)` together. Safe to add title back into the key, unlike
  before app_id existed: the resolver already pins a window's title to what
  it was first seen as and reuses that pinned value for every later
  mention, so two mentions of the *same* window always carry the same
  title here, however many times the real window renamed itself on screen
  -- only two genuinely different windows see different titles. The
  identical `app_id`-alone comparison in `_dragged_its_own_window` (deciding
  whether a drag moved its own window) got the same fix, for a drag that
  starts in one window of an app and ends in a different window of it.
  Found reviewing an external audit's claim that this reproduces; it does,
  and matters more now that X11 and GNOME Shell both fill `app_id`.

- **A recorded AltGr keystroke generated a script that failed at replay,
  not just at recording time.** The normalizer already mapped
  `ISO_Level3_Shift` to an "altgr" modifier and the generator already
  rendered it as `gui.send_keys("&...")`; what neither could fix is that
  pyguitest's own `Xlib.XK` never loaded the keysym group
  `ISO_Level3_Shift` lives in, so every such script raised `ValueError:
  unknown key name 'ISO_Level3_Shift'` the moment it ran, on any layout
  with a group-2 symbol. **Needs the matching pyguitest fix**, which loads
  that keysym group and shipped in **pyguitest 0.6.0** — which is why the
  dependency floor is 0.6.0 rather than the 0.5.0 that first provided the
  role-spelling fix. This was always a pyguitest-side bug, not a recorder
  one; the floor bump is what actually closes it for anyone recording on
  this version.

### Documentation

- **Restructured around recording a test rather than around how the recorder
  was engineered**, following an external review that found the same thing
  across all three of these projects: the depth was there, but a reader met
  the reasoning before the instructions. The README opened with a
  twelve-row verification table and an essay on why Wayland cannot be
  recorded, and the warning that keyboard capture sees *every* application's
  keystrokes sat at line 429 of 490 — well past where someone would have
  started recording.

  Now: a quick start at the top with that privacy warning beside the first
  record command, the element → window-relative → absolute ladder drawn
  before it is discussed, and `--save-session`/`--regenerate` promoted to the
  quick start as "record once, regenerate forever". The README is 374 lines
  shorter and nothing was deleted.

  New `docs/`: `getting-started.md` (doctor through replay), `recipes.md`
  (every flag that matters, by the task it serves), `troubleshooting.md`
  (opening with "why is my script all coordinates?", the question the tool
  actually generates), and an index. The engineering narrative moved intact
  to `docs/developers/architecture.md` (why X11 only, recording versus
  replaying, the element-resolution corroboration rules, focus-based
  targeting) and `docs/developers/status.md` (the verification table, the
  live-capture-check history, the known gaps).

- **`docs/testable-guis.md` reworked against a 40-point line review.**
  Accessibility is now framed as the *foundation* of robust automation rather
  than a synonym for it; a Role / Name / State / Value / Relationships mental
  model is introduced up front instead of being scattered through examples;
  form-field label association (`labelled-by`, `set_mnemonic_widget`,
  `setBuddy`) is covered, which was missing entirely and is the reason a
  visibly-labelled entry can still be unnamed; lists, trees, tables and
  custom widgets get real guidance rather than a paragraph; the app-id
  section now separates native Wayland, X11 and XWayland instead of treating
  the last as obvious; there is a worked before/after showing the same
  interaction recorded against a badly and a well labelled application; and
  `assert_accessible()` now states exactly what it checks *and what it does
  not*, since the name under-promises in one direction and over-promises in
  the other.

  The GTK4 "widgets report size but no position" finding is now qualified by
  the versions it was measured on, with a snippet for measuring your own
  stack — it is the kind of thing that gets fixed upstream without an
  announcement, and stating it as a permanent property of GTK4 would age
  badly.

### Found by the first recording of a real application

Everything above was found on a private X server driving a test dialog. The
first recording of somebody's actual desktop -- a file manager, a text editor
and a terminal on GhostBSD -- found three more in one pass.

- **A window that renamed itself became four windows.** The editor retitled
  itself on every keystroke, and window identity was "app id, or failing that
  the title", so each new title read as a new window: four `wait_for_window`
  calls for one window, three matching nothing at replay. `wait_for_window`
  answers None rather than raising, so the script then failed several lines
  further down on `None.pid`. Identity now follows the live window handle --
  which is what pyguitest's own `Window` compares on, precisely because
  titles move -- and the *first* title seen is the one every later mention
  reuses. That is also the right one to match on: replay starts from the same
  state and follows the same sequence, so the title the window had when the
  recording first touched it is the title the script will find.
- **The same element was waited for twice.** Two pauses in front of one
  element emitted two identical `wait_for_element` calls: the window rule
  marked its window seen, the element rule never marked its element.
- **A long title truncated mid-word**, giving variables like
  `hello_there_draft_text_edito`, which reads as a typo in every line it
  appears in. Cut at a word boundary now.
- A hyphen in a title is no longer escaped into the matching pattern. It is
  only special inside a character class, and titles are full of them.

### Fixed before anyone could hit them

Everything below was found by running the thing rather than by reading it, and
each had passed the test suite, the type checker and the generated-source
validator first.

- The XRecord context was created on one display connection and enabled on the
  other, which the server refuses with `BadContext`. **Capture had never
  worked.**
- Window context came from the compositor rather than the recorded display, so
  a recording made on a private X server resolved its clicks onto whatever
  application happened to be in front on the real desktop.
- The accessibility bus is scoped to the login session, not to a display, so
  elements leaked across sessions the same way. Four corroboration checks now
  stand between an AT-SPI answer and a generated locator.
- A GTK4 dialog reports every widget at the origin, so hit-testing returned
  the same label for every point in the window; that is now detected instead
  of believed.
- `wait_for_idle` emitted a pid read off a variable nothing defined.
- A window titled `gui` generated `gui = gui.wait_for_window(...)`.
- Window titles went into `wait_for_window`'s **regex** unescaped.
- **A password reached a generated script in clear.** Redaction recognises a
  password field by its `password text` role, and the focus-based targeting
  added earlier required the focused element to be *named* before it would use
  it -- a sound rule for a locator, since an unnamed field cannot be found
  again at replay, and the wrong rule for secrecy. A GTK password entry
  commonly publishes no name at all (its label is a sibling), so the field was
  rejected, the run was attributed to the username box it had been tabbed out
  of, and a real network-share password went in verbatim. Locating and secrecy
  are asked separately now: a field must be nameable to be used as a locator,
  and needs no name to make the run secret.

  Two things around it, because recognition can always fail: a redacted run
  says so at the point of use rather than only in the binding block, and text
  typed somewhere the recording *could not identify at all* now raises a note
  saying it is in the file verbatim and to re-record with `--sensitive`. That
  case cannot be fixed by guessing -- withholding every unidentified run would
  redact most typing on a toolkit whose hit-testing does not work -- but it
  can stop being silent.
- **A drag that moved its own window rendered as a no-op.** Every other point
  in a generated script is window-relative, because that is what survives the
  window being somewhere else -- but a drag on a titlebar moves the window
  with the pointer, so the offset within it barely changes and both endpoints
  collapse. A recording of someone dragging a calculator around produced
  `gui.drag((x + 485, y + 49), (x + 485, y + 49))`. Such a drag is written in
  screen coordinates now, with a comment saying why.
- **A drag whose ends were the same point.** Whether a press and release is a
  drag is decided by where the button went down and came up, not by whether
  the pointer moved in between. Dragging out and coming back produced
  `gui.drag((x, y), (x, y))` -- seen in a real recording -- which moves
  nothing while looking like it does. It records as a click now, noting that
  the pointer wandered.
- **Every multimedia key was nameless.** python-xlib loads only the core
  keysym groups into `XK`, so anything outside them fell through to its hex
  value and generated `gui.send_keys("^({0x1008ff12})")` -- a name `press_key`
  cannot resolve, and one `validate()` cannot catch because it is a string
  argument rather than a method. Found on a laptop whose F-row sends media
  keys unless Fn is held, where Ctrl+F1 is really Ctrl+XF86AudioMute. The
  groups are loaded now, so that records as `XF86_AudioMute`.
- **A combination lost its Shift.** Shift and AltGr are excluded from the
  test for "is this a hotkey at all", because they make text rather than
  commands -- but they were then excluded from the combination itself, so
  Ctrl+Shift+S recorded as `send_keys("^(s)")`. A recorded "Save As" replayed
  as "Save": a script that runs cleanly and does the wrong thing, which is the
  failure this project cares about most. Every held modifier is kept now.
- Hotkey keysyms were truncated to three letters, so `Return` became `{RET}`,
  which is not the abbreviation.
- A wait *after typing* was never detected at all, which is the shape
  synchronization inference most wants to see.
- Nothing ever emitted `WindowActivate`, so a recording spanning two windows
  replayed into whichever one happened to have focus.
- A window that moved mid-recording kept one geometry read, putting every
  later coordinate out by however far it had travelled.
