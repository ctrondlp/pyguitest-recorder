"""Turning a recorded coordinate into a window, an element, or a fallback.

The failure side is most of it: which window a click is attributed to when
hit-testing misses, what a geometry read that raises leaves behind, the
bounded retry that covers a window still animating in, and the recorder's own
window never being the answer.
"""

import os
import sys
import threading
import time
from dataclasses import replace
from unittest import mock

import pytest
from pyguitest import Capability
from pyguitest.errors import CapabilityUnsupported, PyGUITestError

from pyguitest_recorder.model import ElementRef, Target, WindowRef
from pyguitest_recorder.platforms import (
    foreign_element_reason,
    foreign_focus_reason,
)
from pyguitest_recorder.windows import DesktopResolver, NullResolver
from pyguitest_recorder.windows import resolver as resolver_module
from pyguitest_recorder.windows.resolver import _FocusUnreadable


class FakeClock:
    """The clock a remembered window lookup ages by, moved by hand."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Frozen for every test here, so counting lookups never depends on speed.

    A remembered answer expires after a fraction of a second of real time, which
    is longer than any of these runs take and shorter than a stalled CI machine
    is willing to promise. Tests about that expiry ask for this and move it.
    """
    made = FakeClock()
    monkeypatch.setattr(resolver_module, "_now", made)
    return made


OWN_PID = 424242
"""What every test here means by "the process the recorder is running in".

Not a real pid, which is the point: see `own_pid`."""


@pytest.fixture(autouse=True)
def own_pid(monkeypatch):
    """Pin this process's pid, so no fake window can be mistaken for it.

    `DesktopResolver` refuses to resolve a window belonging to its own
    process -- the recorder never records itself -- and the windows here carry
    made-up pids, `FakeWindow`'s 1234 above all. On a box where the test
    process genuinely *is* pid 1234 the whole file inverts: every point
    resolves to no window, because the resolver is correctly declining to
    attribute clicks to itself. Twenty-four tests with nothing to do with pids
    then fail, which is what the macOS CI runner did on 2026-11-27.

    Patched here rather than by picking a larger fake pid, because no literal
    is out of reach on every platform -- Linux allows pids past four million.
    The patch is `os.getpid` itself, so the tests that build a window or an
    ancestry out of "this process" read the same answer the resolver does.
    """
    monkeypatch.setattr(resolver_module.os, "getpid", lambda: OWN_PID)


class FakeWindow:
    def __init__(self, title="Example", app_id="org.example.App", pid=1234):
        self.title = title
        self.app_id = app_id
        self.pid = pid


class FakeSession:
    """Stands in for a pyguitest Session, without touching a desktop."""

    def __init__(self, window=None, geometry=(100, 50, 800, 600), fail=()):
        self.window = window or FakeWindow()
        self._geometry = geometry
        self.fail = set(fail)

    def windows(self):
        # The one window being driven, which is what a real listing holds in
        # these scenes. `_caption_ambiguous` now tells a readable list from
        # an unreadable one, so the base fake answers rather than raising --
        # a test about the unreadable case makes `windows` raise explicitly.
        return [self.window]

    def window_at(self, x, y, screen=0):
        if "window_at" in self.fail:
            raise RuntimeError("no WINDOW_AT_POINT on this backend")
        return self.window

    def active_window(self):
        if "active_window" in self.fail:
            raise RuntimeError("nope")
        return self.window

    def geometry(self, window):
        if "geometry" in self.fail:
            raise RuntimeError("no WINDOW_GEOMETRY")
        return self._geometry


class CountingSession(FakeSession):
    """A session that counts the two expensive questions separately.

    A window lookup on this stack is a window list with a geometry read per
    window -- see `resolve_window` -- so a test that only counted calls would
    not be able to tell one lookup from one geometry read, which is the
    difference the motion path lives on.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.window_lookups = 0
        self.geometry_reads = 0

    def window_at(self, x, y, screen=0):
        self.window_lookups += 1
        return super().window_at(x, y, screen)

    def geometry(self, window):
        self.geometry_reads += 1
        return super().geometry(window)


class StackedSession:
    """A desktop of overlapping windows, with a hit test that honours the stack.

    `stack` is bottom to top, the order pyguitest's own `windows()` returns, and
    the last window covering a point is the one under it -- which is what
    `Session.window_at` answers. The single-window fakes above cannot say
    whether a lookup found the window that is *on top*, which is the whole of
    what a cached answer has to get right.
    """

    def __init__(self, *stack):
        self.stack = list(stack)
        self.window_lookups = 0

    def window_at(self, x, y, screen=0):
        self.window_lookups += 1
        found = None
        for window, (wx, wy, width, height) in self.stack:
            if wx <= x < wx + width and wy <= y < wy + height:
                found = window
        return found

    def active_window(self):
        return self.stack[-1][0]

    def geometry(self, window):
        return dict(self.stack)[window]


def desktop_with_an_app_on_it():
    """A full-screen desktop with an application window drawn over part of it."""
    desktop = FakeWindow(title="Desktop", app_id="org.example.Desktop", pid=1)
    app = FakeWindow(title="App", app_id="org.example.App", pid=2)
    return StackedSession(
        (desktop, (0, 0, 1000, 800)),
        (app, (200, 100, 400, 300)),
    )


def resolver(session, **kwargs):
    return DesktopResolver(session=session, elements=False, **kwargs)


def test_null_resolver_returns_bare_coordinates():
    target = NullResolver().resolve(5, 6)
    assert (target.x, target.y) == (5, 6)
    assert target.window is None and target.element is None


def test_null_resolver_resolves_a_window_only_point_the_same_way():
    # This floor has no windows to offer either way, so it is the same answer
    # the full resolve gives -- but it has to exist, because the recorder asks
    # for it whenever it records motion.
    target = NullResolver().resolve_window(5, 6)
    assert (target.x, target.y) == (5, 6)
    assert target.window is None and target.element is None


def test_window_and_geometry_are_captured():
    target = resolver(FakeSession()).resolve(420, 315)
    assert target.window.app_id == "org.example.App"
    assert target.window.geometry == (100, 50, 800, 600)
    assert target.relative == (320, 265)


def test_hit_test_failure_falls_back_to_the_active_window():
    # A point the focused window actually covers; the geometry is
    # (100, 50, 800, 600), and a point outside it is a different test below.
    target = resolver(FakeSession(fail={"window_at"})).resolve(150, 100)
    assert target.window is not None
    assert target.window.title == "Example"


def test_geometry_failure_still_yields_a_window():
    target = resolver(FakeSession(fail={"geometry"})).resolve(1, 2)
    assert target.window is not None
    assert target.window.geometry is None
    assert target.relative is None


def test_total_window_failure_degrades_to_coordinates():
    target = resolver(FakeSession(fail={"window_at", "active_window"})).resolve(7, 8)
    assert target.window is None
    assert (target.x, target.y) == (7, 8)


def test_a_transient_total_miss_is_retried_and_can_still_resolve(monkeypatch):
    # Seen live on KDE: dismissing GNOME Text Editor's own in-window "Discard
    # changes?" sheet -- two clicks close together in time -- came back with
    # no window attribution at all, every time, even though the window was
    # real and already active moments later. Most likely a slow kdotool
    # subprocess round trip racing a fast second click, not a genuinely
    # missing window -- a short, bounded retry on a total miss should
    # recover from that instead of giving up on the first empty answer.
    monkeypatch.setattr(resolver_module.time, "sleep", lambda seconds: None)
    session = FakeSession(fail={"window_at"})
    attempts = []
    real_active_window = session.active_window

    def flaky_active_window():
        attempts.append(None)
        if len(attempts) < 2:
            raise RuntimeError("kdotool timed out")
        return real_active_window()

    session.active_window = flaky_active_window
    target = resolver(session).resolve(150, 100)
    assert target.window is not None
    assert target.window.title == "Example"
    assert len(attempts) == 2


def test_the_retry_gives_up_after_a_bounded_number_of_attempts(monkeypatch):
    # Built BEFORE time.sleep is patched, here and in the two retry tests
    # below: construction runs `ps` for the terminal's own pids, and
    # subprocess's bounded wait polls the child through time.sleep in a
    # doubling loop on Python 3.13 and older -- whether any of those
    # stdlib sleeps land in the list is a race against `ps` exiting, which
    # CI's slower runners lost often while a dev box won. The lists below
    # pin what *resolve()* sleeps, so the patch starts there.
    made = resolver(FakeSession(fail={"window_at", "active_window"}))
    sleeps = []
    monkeypatch.setattr(resolver_module.time, "sleep", sleeps.append)
    target = made.resolve(7, 8)
    assert target.window is None
    # One initial attempt plus two retries -- not retried forever.
    assert sleeps == [0.05, 0.05]


def test_no_session_means_no_window_context():
    target = resolver(None).resolve(7, 8)
    assert target.window is None


def test_the_recorders_own_window_is_never_the_target():
    session = FakeSession(window=FakeWindow(pid=os.getpid()))
    assert resolver(session).resolve(1, 2).window is None


def test_extra_ignored_pids_are_honoured():
    session = FakeSession(window=FakeWindow(pid=4321))
    assert resolver(session, ignore_pids={4321}).resolve(1, 2).window is None


class ListingSession(FakeSession):
    """A session that can also list every window, which `windows()` needs."""

    def __init__(self, windows, **kwargs):
        super().__init__(window=windows[0], **kwargs)
        self._windows = windows

    def windows(self):
        return list(self._windows)


class LeaderSession(FakeSession):
    """pluma under marco: the hit test names the window, the active window is a leader.

    GTK maps a 1x1, untitled, pid-less leader window beside every application,
    and here `_NET_ACTIVE_WINDOW` names it, a pixel from the real window's corner.
    """

    def __init__(self):
        self.real = FakeWindow(
            title="Unsaved Document 1 - Pluma", app_id="Pluma", pid=12163
        )
        self.leader = FakeWindow(title="", app_id="", pid=None)
        super().__init__(window=self.real)
        self.rects = {
            id(self.real): (315, 165, 650, 500),
            id(self.leader): (314, 164, 1, 1),
        }

    def active_window(self):
        return self.leader

    def geometry(self, window):
        return self.rects[id(window)]


def test_a_one_pixel_active_window_is_not_preferred_over_the_hit_test():
    # Found live: the File menu of pluma under marco -- 20px from the window's
    # corner, inside the decoration slack of the 1x1 leader window that was the
    # "active" one -- resolved to a window with no title and no size, so the
    # first click of the recording became an absolute coordinate and the
    # window looked as if it had only just opened.
    target = resolver(LeaderSession()).resolve(334, 177)
    assert target.window is not None
    assert target.window.title == "Unsaved Document 1 - Pluma"
    assert target.window.geometry == (315, 165, 650, 500)


def test_the_terminal_the_recorder_runs_in_is_never_the_target(monkeypatch):
    # The recorder has no window of its own: it runs in a terminal, and that
    # terminal's pid is what the window carries. Seen live on KDE -- typing
    # into Text Editor was attributed to the Konsole the recorder was running
    # in, and the script then waited for a window titled after that terminal's
    # foreground process, which reads differently at replay.
    terminal = FakeWindow(title="pyguitest-recorder : bash", pid=4649)
    monkeypatch.setattr(resolver_module, "_ancestor_pids", lambda *a, **k: [4649])
    made = resolver(ListingSession([terminal]))
    assert 4649 in made.ignore_pids
    assert made.resolve(1, 2).window is None


def test_the_walk_stops_at_the_terminal_and_never_reaches_the_shell(monkeypatch):
    # Walking the whole ancestry would reach the session's own shell, and
    # ignoring plasmashell/gnome-shell would blind the recorder to the panels
    # and menus it most needs to see.
    terminal = FakeWindow(title="Konsole", pid=4649)
    shell = FakeWindow(title="plasmashell", pid=3131)
    monkeypatch.setattr(resolver_module, "_ancestor_pids", lambda *a, **k: [4649, 3131])
    made = resolver(ListingSession([terminal, shell]))
    assert 4649 in made.ignore_pids
    assert 3131 not in made.ignore_pids


def test_an_ancestry_owning_no_window_is_ignored_no_further(monkeypatch):
    # The recorder driven over SSH has no terminal on this desktop at all.
    window = FakeWindow(title="Example", pid=999)
    monkeypatch.setattr(
        resolver_module, "_ancestor_pids", lambda *a, **k: [111, 222, 333]
    )
    made = resolver(ListingSession([window]))
    assert made.ignore_pids == {os.getpid()}
    assert made.resolve(1, 2).window is not None


def test_a_console_hosted_outside_the_process_tree_is_still_the_terminal(monkeypatch):
    """A console's owner is ignored even when it is in none of the ancestry.

    Measured on Windows 11 with a console started through Explorer: the
    launching chain was python -> cmd.exe -> explorer.exe -> svchost.exe, and
    the window that hosted the console belonged to WindowsTerminal.exe, which
    is in none of it -- Windows Terminal is launched by the system, not by the
    process that asked for a console. The ancestry walk found no terminal, and
    the recorder recorded its own console window.
    """
    terminal = FakeWindow(title=r"C:\WINDOWS\system32\cmd.exe", pid=13492)
    other = FakeWindow(title="Example", pid=999)
    monkeypatch.setattr(resolver_module, "_ancestor_pids", lambda *a, **k: [3660, 8088])
    monkeypatch.setattr(resolver_module, "_console_owner_pid", lambda: 13492)
    made = resolver(ListingSession([terminal, other]))
    assert 13492 in made.ignore_pids
    assert 999 not in made.ignore_pids


def test_the_console_owner_and_an_ancestor_terminal_are_both_ignored(monkeypatch):
    """A terminal that is an ancestor keeps being found by the walk.

    The console answer adds to it rather than replacing it.
    """
    editor = FakeWindow(title="Editor", pid=4649)
    terminal = FakeWindow(title="Terminal", pid=13492)
    monkeypatch.setattr(resolver_module, "_ancestor_pids", lambda *a, **k: [4649])
    monkeypatch.setattr(resolver_module, "_console_owner_pid", lambda: 13492)
    made = resolver(ListingSession([editor, terminal]))
    assert {4649, 13492} <= made.ignore_pids


def test_a_console_owner_with_no_listed_window_is_not_ignored(monkeypatch):
    """A console owner is held to the rule an ancestor is: it must own a window.

    A pid counts only if it owns a window this session lists. A console answer
    naming some other process must not put an arbitrary pid on the ignore list.
    """
    window = FakeWindow(title="Example", pid=999)
    monkeypatch.setattr(resolver_module, "_ancestor_pids", lambda *a, **k: [])
    monkeypatch.setattr(resolver_module, "_console_owner_pid", lambda: 77777)
    made = resolver(ListingSession([window]))
    assert made.ignore_pids == {os.getpid()}


def test_no_console_answer_changes_nothing(monkeypatch):
    """No console owner leaves the ignore set as the ancestry alone made it.

    That is a GUI launcher, a service, or a platform with no such thing.
    """
    terminal = FakeWindow(title="Konsole", pid=4649)
    monkeypatch.setattr(resolver_module, "_ancestor_pids", lambda *a, **k: [4649])
    monkeypatch.setattr(resolver_module, "_console_owner_pid", lambda: None)
    made = resolver(ListingSession([terminal]))
    assert made.ignore_pids == {os.getpid(), 4649}


def test_the_console_owner_is_none_off_windows(monkeypatch):
    """Off Windows there is no console owner to ask about."""
    monkeypatch.setattr(resolver_module.sys, "platform", "linux")
    assert resolver_module._console_owner_pid() is None


@pytest.mark.skipif(sys.platform != "win32", reason="asks the real Windows API")
def test_the_console_owner_call_is_safe_on_a_real_windows_process():
    """Asking the real Windows API gives a pid or None, never an exception.

    Whatever this process's console is -- a real one, a pseudoconsole, or none
    at all under a CI runner or an IDE.
    """
    answer = resolver_module._console_owner_pid()
    assert answer is None or (isinstance(answer, int) and answer > 0)


def test_app_id_shared_by_another_open_window_is_flagged_ambiguous():
    # Seen live on KDE: a desktop shell's own desktop, panels, and popups can
    # all report the same app_id ("plasmashell"), so finding a window by that
    # alone can silently land on the wrong one of several.
    popup = FakeWindow(title="", app_id="plasmashell", pid=555)
    panel = FakeWindow(title="plasmashell", app_id="plasmashell", pid=555)
    target = resolver(ListingSession([popup, panel])).resolve(1, 2)
    assert target.window.app_id_ambiguous is True


def test_app_id_unique_among_open_windows_is_not_ambiguous():
    window = FakeWindow(app_id="org.example.App", pid=555)
    other = FakeWindow(title="Other", app_id="org.other.App", pid=777)
    target = resolver(ListingSession([window, other])).resolve(1, 2)
    assert target.window.app_id_ambiguous is False


def test_app_id_ambiguity_ignores_windows_owned_by_ignored_pids():
    # The recorder's own terminal (or another ignored process) sharing an
    # app_id with the real target should not taint the target as ambiguous.
    window = FakeWindow(app_id="konsole", pid=555)
    own_terminal = FakeWindow(title="recorder", app_id="konsole", pid=os.getpid())
    target = resolver(ListingSession([window, own_terminal])).resolve(1, 2)
    assert target.window.app_id_ambiguous is False


def test_windows_listing_failure_during_ambiguity_check_defaults_to_not_ambiguous():
    class NoListing(FakeSession):
        def windows(self):
            raise RuntimeError("no WINDOW_LIST on this backend")

    target = resolver(NoListing()).resolve(1, 2)
    assert target.window.app_id_ambiguous is False


def test_a_drifting_title_is_marked_unstable():
    session = FakeSession()
    context = resolver(session)
    first = context.resolve(1, 2)
    assert first.window.title_stable is True

    session.window.title = "notes.txt - Example"
    second = context.resolve(1, 2)
    assert second.window.title_stable is False


def test_a_steady_title_stays_stable():
    context = resolver(FakeSession())
    context.resolve(1, 2)
    assert context.resolve(3, 4).window.title_stable is True


def test_a_title_is_stripped_of_surrounding_whitespace():
    # Seen live on KDE: the same window's title came back with a trailing
    # space from one backend and without one from another, so a recorded
    # "Desktop @ QRect(0,0 1920x1080) " never matched the identical-looking
    # window `wait_for_window` found at replay -- a meaningless whitespace
    # difference should not be able to break a title match.
    session = FakeSession(window=FakeWindow(title="  Desktop @ QRect(0,0 1920x1080) "))
    window = resolver(session).resolve(1, 2).window
    assert window.title == "Desktop @ QRect(0,0 1920x1080)"


def test_whitespace_only_title_changes_do_not_count_as_drift():
    session = FakeSession(window=FakeWindow(title="Example"))
    context = resolver(session)
    first = context.resolve(1, 2)
    assert first.window.title_stable is True

    session.window.title = "  Example  "
    second = context.resolve(3, 4)
    assert second.window.title_stable is True
    assert second.window.title == "Example"


# -- session leakage ---------------------------------------------------------


def leak_resolver(
    element_pid, window_pid, window_app_id="org.example.App", path=(), **kwargs
):
    """A resolver whose window and element deliberately may not agree.

    `window_app_id` is the window's class name as Windows reports it, which is
    what `_in_a_frame_host` reads -- "ApplicationFrameWindow" for a Store app
    and anything else for an ordinary one. `path` is the element's own
    ancestry, empty by default like an element recorded before that field
    existed.
    """
    session = FakeSession(
        window=FakeWindow(title="Target", app_id=window_app_id, pid=window_pid)
    )
    made = DesktopResolver(session=session, elements=False, **kwargs)
    made._resolves_elements = True
    made._element = lambda x, y: ElementRef(
        role="push button", name="Save", pid=element_pid, path=path
    )
    return made


def test_an_element_from_another_process_is_refused(monkeypatch):
    # The accessibility bus is session-scoped, not display-scoped, so a
    # recorder capturing a private X server is answered about applications on
    # every other one -- and both were asked about the same coordinate, so the
    # wrong answer is indistinguishable from the right one.
    #
    # Pinned to Linux, because that reasoning is Linux's. On Windows a pid
    # mismatch is what a correctly resolved UWP widget looks like -- see
    # TestTheUwpProcessSplit -- so unpinned this failed there for no defect.
    import pyguitest_recorder.platforms as platforms

    monkeypatch.setattr(platforms.sys, "platform", "linux")
    made = leak_resolver(element_pid=4242, window_pid=77)
    target = made.resolve(100, 100)
    assert target.element is None
    assert target.window is not None
    assert any("pid 4242" in warning for warning in made.warnings)
    # The same fact is carried per-click so the generator can explain the bare
    # coordinate it then emits, not only in the footer summary.
    assert target.reason is not None
    assert "pid 4242" in target.reason and "pid 77" in target.reason


def test_the_mismatch_is_warned_about_once_not_per_event(monkeypatch):
    # Linux, for the reason the test above pins it.
    import pyguitest_recorder.platforms as platforms

    monkeypatch.setattr(platforms.sys, "platform", "linux")
    made = leak_resolver(element_pid=4242, window_pid=77)
    for _ in range(5):
        made.resolve(100, 100)
    assert len(made.warnings) == 1


def stacked_resolver(windows, element_pid, **kwargs):
    """A resolver over listed windows, whose hit test answers for `element_pid`.

    The first window is the one under the pointer; the element is from whichever
    process `element_pid` names, which is what a hit test with no stacking order
    does when a smaller widget from a window underneath wins.
    """
    made = DesktopResolver(session=ListingSession(windows), elements=False, **kwargs)
    made._resolves_elements = True
    made._element = lambda x, y: ElementRef(
        role="push button", name="Save", pid=element_pid
    )
    return made


def test_an_element_from_a_window_stacked_underneath_is_not_blamed_on_a_session(
    monkeypatch,
):
    # Found live, two overlapping windows on one private X server: the note
    # said the element "came from another session", and it had come from the
    # window next door. The accessible tree has no stacking order, so the hit
    # test answers for whichever overlapping window has the smaller widget
    # there. The refusal is right; the explanation was not.
    import pyguitest_recorder.platforms as platforms

    monkeypatch.setattr(platforms.sys, "platform", "linux")
    top = FakeWindow(title="Top", pid=77)
    beneath = FakeWindow(title="Underneath", pid=4242)
    made = stacked_resolver([top, beneath], element_pid=4242)
    target = made.resolve(100, 100)
    assert target.element is None
    assert target.window is not None and target.window.title == "Top"
    (warning,) = made.warnings
    assert "pid 4242" in warning
    assert "'Underneath'" in warning
    assert "stacked underneath" in warning
    assert "another session" not in warning


def test_priming_takes_exactly_one_window_list(monkeypatch):
    """Its docstring promises one, and the ambiguity check used to ask again.

    `_identify` calls `_app_id_ambiguous`, which lists windows to see whether
    anything else shares the app id -- so priming N windows cost N+1 lists,
    not the one claimed, and on a desktop with many windows that is real
    startup latency for an answer already in hand.
    """
    import pyguitest_recorder.platforms as platforms

    monkeypatch.setattr(platforms.sys, "platform", "linux")
    windows = [
        FakeWindow(title="One", pid=11, app_id="shell"),
        FakeWindow(title="Two", pid=12, app_id="shell"),
        FakeWindow(title="Three", pid=13, app_id="editor"),
    ]
    made = stacked_resolver(windows, element_pid=11)
    calls = []
    original = made.session.windows

    def counted():
        calls.append(1)
        return original()

    made.session.windows = counted
    made.prime()
    assert len(calls) == 1, f"one window list, not {len(calls)}"
    # And the answer is still right: two windows share "shell", one does not.
    assert made._identify(windows[0]).app_id_ambiguous is True
    assert made._identify(windows[2]).app_id_ambiguous is False


def test_an_element_from_a_process_with_no_window_here_names_both_causes(
    monkeypatch,
):
    """The window list tells the stacking cause apart; it cannot tell these two.

    A process the window list does not mention is off the recorded display,
    and there are two ways to be: a native Wayland window in this same
    session -- invisible to XRecord and to the X window list, while publishing
    to the same accessibility bus -- or a genuinely separate login session.
    Nothing available here distinguishes them, and the note used to assert the
    second, which on a Wayland desktop is usually the wrong one. Recording
    gedit on GNOME Shell 51.rc raised it for GNOME Shell's own widgets, from
    the session the recording was being made in.
    """
    import pyguitest_recorder.platforms as platforms

    monkeypatch.setattr(platforms.sys, "platform", "linux")
    made = stacked_resolver([FakeWindow(title="Top", pid=77)], element_pid=4242)
    assert made.resolve(100, 100).element is None
    (warning,) = made.warnings
    assert "native Wayland" in warning
    assert "another session" in warning
    assert "stacked underneath" not in warning


def test_the_recorders_own_terminal_is_not_called_a_window_underneath(monkeypatch):
    # A window the recorder deliberately ignores is not one of the recording's
    # windows, so an element from it is not "stacked underneath" anything.
    import pyguitest_recorder.platforms as platforms

    monkeypatch.setattr(platforms.sys, "platform", "linux")
    terminal = FakeWindow(title="Terminal", pid=4242)
    made = stacked_resolver(
        [FakeWindow(title="Top", pid=77), terminal],
        element_pid=4242,
        ignore_pids={4242},
    )
    assert made.resolve(100, 100).element is None
    (warning,) = made.warnings
    assert "stacked underneath" not in warning


def test_an_element_from_the_same_process_is_kept():
    target = leak_resolver(element_pid=77, window_pid=77).resolve(100, 100)
    assert target.element is not None
    assert target.element.name == "Save"


def test_a_same_process_element_from_a_different_toplevel_is_refused():
    """A pid match is not a window match -- one process owns several at once.

    Found live: mate-calc's Help > About opened a second toplevel almost the
    same size as 'Calculator' and at the same origin, both pid 6700 -- the
    window list correctly told them apart, but the click still resolved to
    the Calculator's own '=' button, because AT-SPI's hit test has no idea a
    dialog is stacked above its parent. The element's own `path` is what
    settles it: its toplevel ancestor is named 'Calculator', not the 'About
    MATE Calculator' the window list resolved for the same point.
    """
    made = leak_resolver(
        element_pid=77,
        window_pid=77,
        path=(("frame", "Calculator"),),
    )
    made.session.window.title = "About MATE Calculator"
    target = made.resolve(100, 100)
    assert target.element is None
    assert target.window is not None and target.window.title == "About MATE Calculator"
    (warning,) = made.warnings
    assert "'Calculator'" in warning
    assert "'About MATE Calculator'" in warning
    # A same-pid rejection names a different window, not another process.
    assert target.reason is not None
    assert "different window of the same process" in target.reason


def test_an_open_popups_item_is_kept_though_its_path_names_the_parent_frame():
    """The exemption without which the toplevel check undoes `_popup_at`.

    A GTK menu is an override-redirect window of its own, which the window
    list names after the process -- while its items stay published as
    descendants of the frame owning the menu bar. So every item in an open
    menu has a path naming the parent frame and a window under the point
    naming the popup: a disagreement in form only. Caught live, the same
    afternoon the check was written, when `gui.menu_item("Open").click()`
    degraded to a bare coordinate.
    """
    item_path = (("frame", "Probe Window"), ("menu bar", ""), ("menu", "File"))
    made = leak_resolver(element_pid=77, window_pid=77, path=item_path)
    made.session.window.title = "gtk_probe_window.py"

    def from_open_popup(x, y):
        """Stand in for `_element` answering out of `_popup_at`.

        That path is what sets `_from_popup`, and carries the rectangle the
        item had while the popup was open.
        """
        made._from_popup = True
        return ElementRef(
            role="menu item",
            name="Open",
            pid=77,
            path=item_path,
            extents=(10, 20, 80, 24),
        )

    made._element = from_open_popup
    target = made.resolve(15, 25)
    assert target.element is not None
    assert target.element.name == "Open"
    assert not made.warnings


def test_a_same_process_element_with_no_path_is_kept():
    # An element recorded before `path` existed, or a bridge that never
    # populates it -- no evidence of a mismatch, so none is assumed.
    target = leak_resolver(element_pid=77, window_pid=77, path=()).resolve(100, 100)
    assert target.element is not None


def test_a_same_process_element_whose_path_agrees_is_kept():
    made = leak_resolver(
        element_pid=77,
        window_pid=77,
        path=(("frame", "Target"),),
    )
    target = made.resolve(100, 100)
    assert target.element is not None


def test_a_same_process_element_is_kept_when_the_window_has_no_title():
    made = leak_resolver(
        element_pid=77,
        window_pid=77,
        path=(("frame", "Something Else"),),
    )
    made.session.window.title = ""
    target = made.resolve(100, 100)
    assert target.element is not None


def test_a_same_process_element_is_kept_once_the_window_title_has_drifted():
    # VITAL -- keep this test. `window.title` is anchored to the *first*
    # title a window was seen with (see `_identify`), but an element's own
    # `path` is read live at click time -- so once a title has drifted (a
    # text editor gaining an unsaved-changes marker, GNOME Text Editor
    # renaming itself the moment it has content), the two are no longer
    # comparable, and a same-window click would otherwise be misread as
    # landing in a different toplevel and downgraded to a bare coordinate.
    made = leak_resolver(
        element_pid=77,
        window_pid=77,
        path=(("frame", "Untitled Document 1 - gedit"),),
    )
    made.session.window.title = "Untitled Document 1 - gedit"
    first = made.resolve(100, 100)
    assert first.element is not None

    made._element = lambda x, y: ElementRef(
        role="push button",
        name="Save",
        pid=77,
        path=(("frame", "*Untitled Document 1 - gedit"),),
    )
    made.session.window.title = "*Untitled Document 1 - gedit"
    second = made.resolve(100, 100)
    assert second.element is not None
    assert second.window is not None
    assert second.window.title == "Untitled Document 1 - gedit"  # still anchored
    assert not second.window.title_stable


def test_a_same_process_element_is_still_refused_after_the_window_stays_stable():
    # The drift exemption above must not swallow a genuine mismatch: with no
    # drift ever observed, title_stable stays True and the check still runs.
    made = leak_resolver(
        element_pid=77,
        window_pid=77,
        path=(("frame", "Calculator"),),
    )
    made.session.window.title = "About MATE Calculator"
    target = made.resolve(100, 100)
    assert target.element is None


def test_the_nearest_toplevel_ancestor_is_checked_not_the_outermost():
    # `_best_owner` reads `path` nearest-to-element first, for the same
    # reason this does: a dialog nested under another toplevel (plausible on
    # Qt/KDE, unlike GTK's flatter sibling toplevels) must be judged by the
    # one the element is actually inside. A path naming the right outer
    # frame first and a mismatched dialog second, closest to the element,
    # must still be refused.
    made = leak_resolver(
        element_pid=77,
        window_pid=77,
        path=(("frame", "Target"), ("dialog", "About")),
    )
    target = made.resolve(100, 100)
    assert target.element is None
    (warning,) = made.warnings
    assert "'About'" in warning


def test_the_nearest_toplevel_matching_the_window_ends_the_walk():
    """The other half of the test above, and the behaviour it used to lack.

    With the nearest toplevel naming the window under the point, the element
    is in the window everything thinks it is -- so an *outer* toplevel named
    differently is not a disagreement, and the walk used to carry on past the
    match and refuse on it. On a toolkit that nests a dialog under its parent
    frame that rejected every correctly resolved dialog element.
    """
    made = leak_resolver(
        element_pid=77,
        window_pid=77,
        path=(("dialog", "About"), ("frame", "Target")),
    )
    target = made.resolve(100, 100)
    assert target.element is not None
    assert not made.warnings


class ModalSession:
    """A parent window with a modal dialog over it, and a lagging hit test.

    The measured shape of the modal-dialog run: `window_at` answers the parent
    for both presses -- for the first because it ran a moment before the dialog
    mapped, for the second because by then the dialog has been dismissed -- so
    the window list is the only thing that can say where the dialog was, and
    only while it is open.
    """

    def __init__(self):
        self.parent = FakeWindow(title="Probe Window", app_id="probe", pid=77)
        self.dialog = FakeWindow(title="Confirm Action", app_id="probe", pid=77)
        self.rects = {
            self.parent: (100, 100, 420, 320),
            self.dialog: (340, 270, 200, 100),
        }
        self.dialog_open = True
        self.window_lists = 0

    def window_at(self, x, y, screen=0):
        return self.parent

    def active_window(self):
        return self.parent

    def geometry(self, window):
        return self.rects[window]

    def windows(self):
        self.window_lists += 1
        return [self.parent, *([self.dialog] if self.dialog_open else [])]


def modal_resolver():
    made = DesktopResolver(session=ModalSession(), elements=False)
    made._resolves_elements = True
    return made


OK_IN_DIALOG = ElementRef(
    role="push button",
    name="OK",
    pid=77,
    path=(("dialog", "Confirm Action"),),
    extents=(362, 301, 86, 34),
)
CONFIRM_IN_PARENT = ElementRef(
    role="push button",
    name="Confirm",
    pid=77,
    path=(("frame", "Probe Window"),),
    extents=(362, 301, 86, 34),
)
ELSEWHERE_IN_PARENT = ElementRef(
    role="push button",
    name="Reset",
    pid=77,
    path=(("frame", "Probe Window"),),
    # Inside the parent window and clear of where the dialog opens, which the
    # two buttons above deliberately share.
    extents=(120, 130, 80, 30),
)
APPLY_IN_OUTER_DIALOG = ElementRef(
    role="push button",
    name="Apply",
    pid=77,
    path=(("dialog", "Options"),),
    # Where the inner dialog sat, which is the point its dismissal hits.
    extents=(362, 301, 86, 34),
)


class TestTheClickThatDismissesADialog:
    """The modal-dialog misattribution: found live, reproduced, now refused.

    Recording "click Confirm, then click OK in the dialog it raises" produced
    a script that validated clean, ran clean and did the wrong thing: the
    second click was recorded as another click on the parent's own `Confirm`
    button, which sits at the same point, so the script opened the dialog
    twice and never dismissed it.

    The cause is structural rather than lag. A click that dismisses a window
    is always consumed after that window has gone -- the application processes
    the press, the dialog is destroyed, and the recorder is reading a stream
    from another process -- so there is no dialog left to resolve against and
    both halves agree about the wrong one. The only thing that knows better is
    what the resolver saw a moment earlier, which is what it now keeps.
    """

    def _open_the_dialog(self, made):
        """Press 1: the click that opens the modal, resolved after it opened.

        Refused already, by the toplevel check -- the window hit test answers
        the parent while the accessible hit test answers a widget in the
        dialog. This is the only moment the resolver ever sees the dialog.
        """
        made._element = lambda x, y: OK_IN_DIALOG
        first = made.resolve(360, 318)
        assert first.element is None, "press 1 was already refused before this"
        return first

    def test_the_dismissing_click_is_refused_rather_than_misnamed(self):
        made = modal_resolver()
        self._open_the_dialog(made)
        made.session.dialog_open = False  # dismissed by the press below
        made._element = lambda x, y: CONFIRM_IN_PARENT
        second = made.resolve(405, 318)
        assert second.element is None, "named the parent's button under the dialog"
        assert second.window is not None and second.window.title == "Probe Window"
        assert second.reason is not None
        assert "'Confirm Action'" in second.reason
        assert any("Confirm Action" in warning for warning in made.warnings)

    def test_the_coordinate_it_falls_back_to_is_still_the_dialogs_button(self):
        """Why refusing is enough to fix the replay, not just the recording.

        The fallback coordinate is relative to the parent window, and the
        dialog opens in the same place every time -- so the refused click
        lands on the dialog's own button, which is what the confidently-named
        one never did.
        """
        made = modal_resolver()
        self._open_the_dialog(made)
        made.session.dialog_open = False
        made._element = lambda x, y: CONFIRM_IN_PARENT
        second = made.resolve(405, 318)
        assert second.relative == (305, 218)

    def test_a_click_inside_the_still_open_dialog_is_named(self):
        """The memory must not refuse the dialog's own widgets.

        A click on a widget whose nearest toplevel is itself transient is a
        click into a dialog that is there *now* -- and `_belongs` has already
        agreed it is the window under the point.
        """
        made = modal_resolver()
        self._open_the_dialog(made)
        made.session.window_at = lambda x, y, screen=0: made.session.dialog
        made._element = lambda x, y: OK_IN_DIALOG
        inside = made.resolve(405, 318)
        assert inside.element is not None
        assert inside.element.name == "OK"

    def test_the_memory_expires(self, clock):
        made = modal_resolver()
        self._open_the_dialog(made)
        made.session.dialog_open = False
        made._element = lambda x, y: CONFIRM_IN_PARENT
        clock.advance(made._TRANSIENT_MEMORY + 0.1)
        later = made.resolve(405, 318)
        assert later.element is not None, "a dialog is not remembered forever"
        assert later.element.name == "Confirm"

    def test_a_dialog_still_open_outlasts_the_timeout(self, clock):
        """A slow reader must not lose the protection the timeout exists for.

        The timeout is "how long since this was last *seen*", and nothing
        re-sees it while a person just reads it -- a hover is not a press, so
        no resolve happens in between. A dialog that has not actually closed
        must stay remembered regardless, which the window list -- consulted
        only once the clock-based check would otherwise have dropped it --
        can say for certain.
        """
        made = modal_resolver()
        self._open_the_dialog(made)
        clock.advance(made._TRANSIENT_MEMORY + 0.1)  # a slow read, not a dismissal
        # made.session.dialog_open stays True: nothing has closed it yet.
        made._element = lambda x, y: CONFIRM_IN_PARENT
        still_reading = made.resolve(405, 318)
        assert still_reading.element is None, "dropped a dialog that never closed"
        assert still_reading.reason is not None
        assert "'Confirm Action'" in still_reading.reason

    def test_the_window_list_is_not_consulted_for_an_unexpired_entry(self):
        # The cost discipline `_remember_transient` already follows: nothing
        # past the timeout means nothing to double-check, so the ordinary
        # click -- the common case -- pays no window-list call for this.
        made = modal_resolver()
        self._open_the_dialog(made)
        asked = []
        made._transient_window = lambda name, element: (
            asked.append(name) or made.session.dialog
        )
        made.session.dialog_open = False
        made._element = lambda x, y: CONFIRM_IN_PARENT
        made.resolve(405, 318)
        assert asked == [], "consulted the window list for an entry still fresh"

    def test_a_point_the_dialog_never_covered_is_unaffected(self):
        made = modal_resolver()
        self._open_the_dialog(made)
        made.session.dialog_open = False
        made._element = lambda x, y: ELSEWHERE_IN_PARENT
        # The dialog was at (340, 270, 200, 100); this is above and left of it.
        elsewhere = made.resolve(150, 150)
        assert elsewhere.element is not None
        assert elsewhere.element.name == "Reset"

    def test_a_dialog_clicked_into_is_remembered_without_a_window_list(self):
        """The free half of the memory: the window under the point *is* the dialog.

        Its rectangle is the one `_describe` already read, so a sequence that
        clicks inside the dialog before dismissing it needs no second lookup
        to be protected -- and is protected even once press 1 has aged out.
        """
        made = modal_resolver()
        asked = []
        made._transient_rect = lambda name, element: asked.append(name)

        made.session.window_at = lambda x, y, screen=0: made.session.dialog
        made._element = lambda x, y: OK_IN_DIALOG
        assert made.resolve(400, 300).element is not None

        made.session.dialog_open = False
        made.session.window_at = lambda x, y, screen=0: made.session.parent
        made._element = lambda x, y: CONFIRM_IN_PARENT
        after = made.resolve(405, 318)
        assert after.element is None
        assert asked == [], "looked the dialog up when the window already was it"

    def test_an_ordinary_click_remembers_nothing(self):
        """No memory, so no window list and nothing to refuse later.

        The cost question: a frame is not transient, so the common click --
        in an application's own window, resolving cleanly -- adds nothing and
        asks nothing. A `frame` in the memory would be far worse than useless:
        a parent window covers every point its dialogs open over, so it would
        refuse the dialog clicks this exists to protect.
        """
        made = modal_resolver()
        made._element = lambda x, y: CONFIRM_IN_PARENT
        assert made.resolve(405, 318).element is not None
        assert made._transient == []

    def test_a_dialog_under_the_dismissed_one_is_refused_too(self):
        """Nested modals: dismissing B must not name a button in dialog A.

        With dialog B opened over dialog A, the click that dismisses B
        hit-tests through to A's widgets -- a transient toplevel, and still
        the wrong answer. Exempting every dialog-rooted element would skip
        B's remembered rectangle exactly here; only the *same* still-open
        dialog is exempt, which is the loop's name check. The cost -- a
        chained wizard's next dialog opening over the last one's rectangle
        within the memory window degrades to a coordinate -- lands in the
        open dialog at replay, the refusal path's own argument.
        """
        made = modal_resolver()
        self._open_the_dialog(made)  # B = 'Confirm Action', remembered
        made.session.dialog_open = False  # B dismissed by the press below
        outer = FakeWindow(title="Options", app_id="probe", pid=77)
        made.session.rects[outer] = (330, 260, 220, 120)
        made.session.window_at = lambda x, y, screen=0: outer
        made._element = lambda x, y: APPLY_IN_OUTER_DIALOG
        second = made.resolve(405, 318)
        assert second.element is None, "named dialog A's button under dialog B"
        assert second.reason is not None
        assert "'Confirm Action'" in second.reason

    def test_the_wayland_fallbacks_do_not_resurrect_the_refused_name(self):
        """Native Wayland: the effect/focus fallbacks skip a dismissal refusal.

        GNOME-Wayland resolves elements through `element_at(pid=)`, so this
        memory engages there too -- and after a dismissal the parent's focus
        is the very button that sat under the gone dialog, so the ordinary-
        miss fallback would hand the refused name straight back and drop the
        reason with it. A dismissed-dialog refusal keeps its coordinate and
        its reason; an ordinary miss keeps the fallbacks (the Wayland focus
        tests below).
        """
        session = ModalSession()
        session.focused = lambda: FakeElement("push button", "Confirm", pid=77)
        made = DesktopResolver(session=session, elements=False, wayland=True)
        made._resolves_elements = True
        made._element = lambda x, y: OK_IN_DIALOG
        made.resolve(360, 318)  # press 1: the dialog is remembered
        assert made._transient, "press 1 should have remembered the dialog"
        session.dialog_open = False
        made._element = lambda x, y: CONFIRM_IN_PARENT
        second = made.resolve(405, 318)
        assert second.element is None, "focus handed back the refused name"
        assert second.reason is not None
        assert "'Confirm Action'" in second.reason

    def test_the_about_dialog_case_still_resolves_afterwards(self):
        """A mismatch naming a *frame* must not poison the memory.

        mate-calc's About dialog: the window list resolved the dialog and the
        accessible hit test answered the Calculator's own '=' button, so the
        toplevel named in the refusal is the persistent parent rather than
        anything transient. Remembering that would refuse every subsequent
        click in the About dialog -- the opposite of this feature.
        """
        made = modal_resolver()
        made.session.window_at = lambda x, y, screen=0: made.session.dialog
        made._element = lambda x, y: CONFIRM_IN_PARENT  # path names the frame
        assert made.resolve(400, 300).element is None  # refused, as it was before
        assert made._transient == []

        made._element = lambda x, y: OK_IN_DIALOG
        assert made.resolve(400, 300).element is not None


class WindowsModalSession(ModalSession):
    """The same scene as Windows publishes it, measured on Windows 11.

    UI Automation gives a modal the role it gives a main window -- both
    resolved to `('window', <title>)` -- so the role cannot tell them apart
    here. The window *class* can, and `Window.app_id` carries it on that
    platform: `#32770` for a standard dialog, the application's own for its
    frame.
    """

    def __init__(self):
        super().__init__()
        self.parent.app_id = "PyguitestRecorderProbeWindow"
        self.dialog.app_id = "#32770"


OK_IN_WINDOWS_DIALOG = ElementRef(
    role="push button",
    name="OK",
    pid=77,
    # The path a Windows modal's button really carries: a desktop panel, then
    # the dialog as a plain `window`.
    path=(("panel", "Desktop 1"), ("window", "Confirm Action")),
    extents=(362, 301, 86, 34),
)
CONFIRM_IN_WINDOWS_PARENT = ElementRef(
    role="push button",
    name="Confirm",
    pid=77,
    path=(("panel", "Desktop 1"), ("window", "Probe Window")),
    extents=(362, 301, 86, 34),
)


class TestTheSameDialogAsWindowsPublishesIt:
    """The modal fix on the bridge whose role vocabulary does not have `dialog`.

    Measured on Windows 11: a `MessageBoxW` and an ordinary application window
    both publish accessible role `window`, so `TRANSIENT_ROLES` alone can
    never fire there. The class is the signal, and these are the cases that
    says it is read in the right places.
    """

    def _resolver(self):
        made = DesktopResolver(session=WindowsModalSession(), elements=False)
        made._resolves_elements = True
        return made

    def test_the_dismissing_click_is_refused_by_the_window_class(self):
        made = self._resolver()
        made.session.window_at = lambda x, y, screen=0: made.session.dialog
        made._element = lambda x, y: OK_IN_WINDOWS_DIALOG
        # A resolve inside the dialog: the window under the point *is* the
        # dialog, so its rectangle is remembered without a second lookup.
        assert made.resolve(400, 320).element is not None
        assert [seen.name for seen in made._transient] == ["Confirm Action"]

        made.session.dialog_open = False
        made.session.window_at = lambda x, y, screen=0: made.session.parent
        made._element = lambda x, y: CONFIRM_IN_WINDOWS_PARENT
        after = made.resolve(405, 318)
        assert after.element is None, "named the parent's button under the dialog"
        assert after.reason is not None and "Confirm Action" in after.reason

    def test_a_click_inside_the_dialog_is_still_named(self):
        """The exemption the role check cannot make here.

        With both toplevels publishing `window`, "the element's own toplevel
        is transient" is never true on Windows -- so what keeps a click into
        the open dialog nameable is that the window under the point is itself
        a dialog by class.
        """
        made = self._resolver()
        made.session.window_at = lambda x, y, screen=0: made.session.dialog
        made._element = lambda x, y: OK_IN_WINDOWS_DIALOG
        assert made.resolve(400, 320).element is not None
        inside = made.resolve(405, 318)
        assert inside.element is not None and inside.element.name == "OK"

    def test_a_main_window_is_not_remembered_as_transient(self):
        """The failure the role set was careful about, now on a second axis.

        A parent window covers every point its dialogs open over, so if its
        class read as transient every click into a dialog would be refused.
        `PyguitestRecorderProbeWindow` is not `#32770`, and this is what says
        the check is the class and not merely "has a class".
        """
        made = self._resolver()
        made._element = lambda x, y: CONFIRM_IN_WINDOWS_PARENT
        assert made.resolve(405, 318).element is not None
        assert made._transient == []

    def test_the_mismatch_path_asks_the_window_list_for_the_class(self):
        """The other half of the memory, on this platform.

        Where the dialog is only ever seen in a refused element's ancestry,
        the class comes from the window list entry -- which is why
        `_transient_window` hands the window back rather than its rectangle.
        """
        made = self._resolver()
        # The window hit test lags behind the dialog opening, as it did in the
        # measured Linux case: the parent answers while the element is in the
        # dialog.
        made._element = lambda x, y: OK_IN_WINDOWS_DIALOG
        first = made.resolve(360, 318)
        assert first.element is None, "the toplevel check refuses this one"
        assert [seen.name for seen in made._transient] == ["Confirm Action"]

        made.session.dialog_open = False
        made._element = lambda x, y: CONFIRM_IN_WINDOWS_PARENT
        assert made.resolve(405, 318).element is None

    def test_nothing_is_remembered_when_the_class_says_nothing(self):
        """A framework that rolls its own toplevel is the documented residual.

        Neither the role nor the class marks a WPF or WinUI modal, so the fix
        cannot fire for one -- and this pins that as a known limit rather than
        something the tests quietly assume works.
        """
        made = self._resolver()
        made.session.dialog.app_id = "HwndWrapper[MyApp;;abc]"
        made.session.window_at = lambda x, y, screen=0: made.session.dialog
        made._element = lambda x, y: OK_IN_WINDOWS_DIALOG
        assert made.resolve(400, 320).element is not None
        assert made._transient == []


class MacModalSession(ModalSession):
    """The scene as macOS publishes it, measured on 15.8.1.

    The dialog's window-list entry carries an **empty** title and the owning
    process as its app id, while the element's own toplevel is named -- so the
    memory's "the element's toplevel is the window under the point" test has
    one named side and one empty one.
    """

    def __init__(self):
        super().__init__()
        self.parent.title = "Live Probe"
        self.parent.app_id = "org.example.Probe"
        self.dialog.title = ""
        self.dialog.app_id = "UserNotificationCenter"


ALLOW_IN_MAC_DIALOG = ElementRef(
    role="push button",
    name="Allow",
    pid=77,
    # What the live Mac answered, once `AXSubrole` was read: an application
    # above, the dialog below it, named where its *window* is not.
    path=(("application", "UserNotificationCenter"), ("dialog", "alert")),
    extents=(362, 301, 86, 34),
)
BUTTON_IN_MAC_PARENT = ElementRef(
    role="push button",
    name="Confirm",
    pid=77,
    path=(("application", "Probe"), ("window", "Live Probe")),
    extents=(362, 301, 86, 34),
)


class TestTheSameDialogAsMacosPublishesIt:
    """An untitled window, which is what a Mac dialog is to the window list.

    The role arrives correctly from pyguitest only once its `AXSubrole` is
    read -- before that a Mac modal was a plain `window`, measured. With the
    role right, the remaining obstacle was this: requiring the element's
    toplevel name to equal the window's title means nothing is ever
    remembered for a window whose title is empty.
    """

    def _resolver(self):
        made = DesktopResolver(session=MacModalSession(), elements=False)
        made._resolves_elements = True
        return made

    def test_an_untitled_dialog_is_remembered(self):
        made = self._resolver()
        made.session.window_at = lambda x, y, screen=0: made.session.dialog
        made._element = lambda x, y: ALLOW_IN_MAC_DIALOG
        assert made.resolve(400, 320).element is not None
        assert [seen.name for seen in made._transient] == ["alert"]

    def test_the_dismissing_click_is_then_refused(self):
        made = self._resolver()
        made.session.window_at = lambda x, y, screen=0: made.session.dialog
        made._element = lambda x, y: ALLOW_IN_MAC_DIALOG
        assert made.resolve(400, 320).element is not None

        made.session.dialog_open = False
        made.session.window_at = lambda x, y, screen=0: made.session.parent
        made._element = lambda x, y: BUTTON_IN_MAC_PARENT
        after = made.resolve(405, 318)
        assert after.element is None
        assert after.reason is not None and "alert" in after.reason

    def test_a_real_disagreement_still_stops_it(self):
        """The check is not dropped, only narrowed to a disagreement.

        A window that *does* publish a title, naming a different toplevel from
        the element's own, is the mate-calc About case -- the element is not in
        the window under the point, and nothing about it should be remembered
        as that window's dialog.
        """
        made = self._resolver()
        made.session.dialog.title = "Some Other Dialog"
        made.session.window_at = lambda x, y, screen=0: made.session.dialog
        made._element = lambda x, y: ALLOW_IN_MAC_DIALOG
        made.resolve(400, 320)
        assert made._transient == []

    def test_an_untitled_window_that_is_not_transient_is_not_remembered(self):
        # The relaxation is about the *title*, not about what counts as a
        # dialog: an untitled frame is still a frame.
        made = self._resolver()
        made.session.dialog.title = ""
        made.session.window_at = lambda x, y, screen=0: made.session.dialog
        made._element = lambda x, y: ElementRef(
            role="push button",
            name="Allow",
            pid=77,
            path=(("application", "Probe"), ("frame", "untitled")),
            extents=(362, 301, 86, 34),
        )
        made.resolve(400, 320)
        assert made._transient == []


def test_an_element_with_no_pid_is_kept_rather_than_lost():
    # Plenty of bridges publish no process id, and refusing every element on
    # those desktops would cost far more than the mismatch it prevents.
    target = leak_resolver(element_pid=None, window_pid=77).resolve(100, 100)
    assert target.element is not None


def test_the_check_is_skipped_when_the_window_has_no_pid():
    target = leak_resolver(element_pid=4242, window_pid=None).resolve(100, 100)
    assert target.element is not None


def test_an_element_with_no_window_to_corroborate_it_is_refused():
    # A window lookup that ran and found nothing is evidence, not silence: on
    # a display with no window under the pointer, an accessible under that
    # same point came from some other session's applications.
    made = DesktopResolver(session=FakeSession(window=None), elements=False)
    made.session.window = None
    made._resolves_elements = True
    made._element = lambda x, y: ElementRef(role="panel", name="", pid=4242)
    target = made.resolve(100, 100)
    assert target.window is None
    assert target.element is None
    # The refusal is what this test is about, not the sentence: the reason is
    # worded per platform (see platforms.foreign_element_reason), so matching
    # the Linux phrasing here failed the suite on Windows for no defect.
    assert any("ignored accessible elements" in warning for warning in made.warnings)
    assert any(foreign_element_reason() in warning for warning in made.warnings)
    # The per-click reason must not claim same-process ownership it cannot show:
    # there is no window here at all.
    assert target.reason is not None and "no window was found" in target.reason
    assert "same process" not in target.reason


def test_without_window_context_at_all_the_element_is_kept():
    # Nothing to verify against, and one display is the normal case.
    made = DesktopResolver(session=None, elements=False)
    made._resolves_elements = True
    made._element = lambda x, y: ElementRef(role="push button", name="Save")
    assert made.resolve(100, 100).element is not None


def fitting_resolver(extents, geometry=(0, 0, 310, 263), scale=1.0, **kwargs):
    """A resolver whose window and element rectangles may not be compatible."""
    session = FakeSession(
        window=FakeWindow(title="Target", pid=None), geometry=geometry
    )
    session.screens = lambda: [type("S", (), {"scale": scale})()]
    made = DesktopResolver(session=session, elements=False, **kwargs)
    made._resolves_elements = True
    made._element = lambda x, y: ElementRef(role="panel", name="", extents=extents)
    return made


def test_an_element_bigger_than_its_window_is_refused():
    # 1920x1080 extents reported for a widget in a 310x263 window: the two
    # answers describe different screens. Seen live, recording a private X
    # server alongside a real desktop.
    made = fitting_resolver(extents=(0, 0, 1920, 1080))
    target = made.resolve(100, 100)
    assert target.element is None
    assert any("different screen" in warning for warning in made.warnings)
    # A pid was missing on both sides, so the reason must not claim same-process
    # ownership -- it says the pid was missing and the geometry did not fit.
    assert target.reason is not None and "process id was missing" in target.reason
    assert "same process" not in target.reason


def test_an_element_inside_its_window_is_kept():
    target = fitting_resolver(extents=(10, 90, 100, 30)).resolve(100, 100)
    assert target.element is not None


def test_client_side_decoration_slack_is_allowed():
    target = fitting_resolver(extents=(-4, -4, 316, 269)).resolve(100, 100)
    assert target.element is not None


def test_the_fit_check_is_skipped_on_a_scaled_screen():
    # AT-SPI extents and window geometry are not reliably in the same units
    # there, and a false rejection costs every named element on the desktop.
    # Pinned off macOS: a Mac never reads its scale as a unit mismatch (see
    # `_any_screen_scaled`), so on a Mac host this asked a different question.
    target = fitting_resolver(
        extents=(0, 0, 1920, 1080), scale=2.0, macos=False
    ).resolve(100, 100)
    assert target.element is not None


def test_a_matching_pid_settles_it_without_consulting_geometry():
    session = FakeSession(window=FakeWindow(title="Target", pid=77))
    made = DesktopResolver(session=session, elements=False)
    made._resolves_elements = True
    made._element = lambda x, y: ElementRef(
        role="panel", name="", pid=77, extents=(0, 0, 9999, 9999)
    )
    assert made.resolve(100, 100).element is not None


def hit_resolver(extents, scale=1.0, **kwargs):
    """A resolver whose AT-SPI hit-testing may be answering nonsense."""
    session = FakeSession(window=FakeWindow(title="Target", pid=77))
    session.screens = lambda: [type("S", (), {"scale": scale})()]
    made = DesktopResolver(session=session, elements=False, **kwargs)
    made._resolves_elements = True
    made._element = lambda x, y: ElementRef(
        role="label", name="Recorder Check", pid=77, extents=extents
    )
    return made


def test_an_element_that_does_not_cover_the_point_is_refused():
    # A GTK4 dialog reporting every widget at the origin returns the same
    # label for every point in the window. Believing it generates a click on
    # a label the pointer was nowhere near -- seen live.
    made = hit_resolver(extents=(0, 0, 252, 25))
    target = made.resolve(155, 131)
    assert target.element is None
    assert any("cannot be trusted" in warning for warning in made.warnings)
    assert target.reason is not None and "did not actually cover" in target.reason


def test_an_element_that_covers_the_point_is_kept():
    assert hit_resolver(extents=(0, 100, 252, 60)).resolve(155, 131).element is not None


def test_the_cover_check_allows_the_same_decoration_slack():
    assert hit_resolver(extents=(0, 0, 252, 128)).resolve(155, 131).element is not None


def test_the_cover_check_is_skipped_on_a_scaled_screen():
    # Pinned off macOS for the reason the fit-check test above gives.
    made = hit_resolver(extents=(0, 0, 252, 25), scale=2.0, macos=False)
    assert made.resolve(155, 131).element is not None


def test_an_element_with_no_extents_is_still_trusted():
    made = hit_resolver(extents=None)
    assert made.resolve(155, 131).element is not None


def test_the_active_window_fallback_must_contain_the_point():
    # A click that misses every window resolved, through this fallback, to the
    # focused one -- and every coordinate under it came out relative to the
    # wrong origin. Seen live at (760, 500) against a window at (-160, 0).
    session = FakeSession(
        window=FakeWindow(title="Focused", pid=7),
        geometry=(-160, 0, 310, 263),
        fail=["window_at"],
    )
    made = DesktopResolver(session=session, elements=False)
    target = made.resolve(760, 500)
    assert target.window is None
    assert any("does not cover" in warning for warning in made.warnings)


def test_the_active_window_fallback_is_kept_where_it_does_contain_the_point():
    session = FakeSession(
        window=FakeWindow(title="Focused", pid=7),
        geometry=(0, 0, 800, 600),
        fail=["window_at"],
    )
    target = DesktopResolver(session=session, elements=False).resolve(100, 100)
    assert target.window is not None
    assert target.window.title == "Focused"


def test_the_fallback_is_trusted_when_there_is_no_geometry_to_check_it():
    session = FakeSession(
        window=FakeWindow(title="Focused", pid=7), fail=["window_at", "geometry"]
    )
    target = DesktopResolver(session=session, elements=False).resolve(760, 500)
    assert target.window is not None


def test_a_hit_test_answer_is_not_second_guessed():
    # window_at is a hit test; by construction it contains the point, and
    # doubting it would cost the one authoritative answer available.
    session = FakeSession(
        window=FakeWindow(title="Hit", pid=7), geometry=(-160, 0, 310, 263)
    )
    target = DesktopResolver(session=session, elements=False).resolve(760, 500)
    assert target.window is not None


def test_resolve_windows_false_withholds_a_window_even_when_the_session_has_one():
    # macOS composes one backend for both halves and answers window queries
    # regardless of window_context -- confirmed live, every click there still
    # carried a window with window_context = False as long as element_context
    # stayed on. This is the shared gate `_window` reads, which keeps the
    # setting honest independent of whether a platform's session structurally
    # lacks the capability (most do, which is why this went unnoticed there).
    session = FakeSession(
        window=FakeWindow(title="Focused", pid=7), geometry=(0, 0, 800, 600)
    )
    made = DesktopResolver(session=session, elements=False, resolve_windows=False)
    assert made.resolve(100, 100).window is None


def test_resolve_windows_true_is_the_default():
    session = FakeSession(
        window=FakeWindow(title="Focused", pid=7), geometry=(0, 0, 800, 600)
    )
    made = DesktopResolver(session=session, elements=False)
    assert made.resolve(100, 100).window is not None


def test_resolve_windows_false_also_gates_the_motion_path():
    # resolve_window (the elementless variant the motion path calls) shares
    # `_window` with resolve/resolve_hover, so the same flag has to reach it.
    session = FakeSession(
        window=FakeWindow(title="Focused", pid=7), geometry=(0, 0, 800, 600)
    )
    made = DesktopResolver(session=session, elements=False, resolve_windows=False)
    assert made.resolve_window(100, 100).window is None


# -- elements, now asked of the session --------------------------------------


class FakeCapability:
    """Stands in for one member of pyguitest's Capability enum."""

    def __init__(self, name):
        self.name = name


class FakeElement:
    def __init__(
        self,
        role,
        name,
        description="",
        pid=None,
        parent=None,
        children=(),
        text=None,
        checked=None,
        checkable=False,
        actions=(),
        expanded=None,
        selectable=None,
    ):
        self.role = role
        self.name = name
        self.description = description
        self.pid = pid
        self.parent = parent
        self.children = list(children)
        self.text = text
        self.checked = checked
        self.checkable = checkable
        self.actions = list(actions)
        self.expanded = expanded
        self.selectable = selectable


class ElementSession(FakeSession):
    """A session that answers about elements as well as windows."""

    def __init__(
        self,
        element=None,
        capabilities=("WINDOW_LIST", "ELEMENT_GEOMETRY"),
        extents=(120, 120, 60, 24),
        tree_error=None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        frame = FakeElement("frame", "Target")
        self.element = element or FakeElement(
            "push button", "Save", description="Save the file", pid=77, parent=frame
        )
        self._capabilities = capabilities
        self._extents = extents
        self._tree_error = tree_error

    @property
    def capabilities(self):
        return {FakeCapability(name) for name in self._capabilities}

    def root_element(self):
        if self._tree_error is not None:
            raise self._tree_error
        return FakeElement("desktop frame", "main")

    def element_at(self, x, y):
        if "element_at" in self.fail:
            raise RuntimeError("the tree went stale")
        return self.element

    def extents(self, element):
        if "extents" in self.fail:
            raise RuntimeError("no rectangle")
        return self._extents


class PidScopingSession(ElementSession):
    """An `ElementSession` whose `element_at` accepts and records a `pid` scope.

    Models pyguitest from the release that added it, so the resolver's
    signature probe sees the parameter and the native-Wayland path engages.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.element_at_pids = []

    def element_at(self, x, y, *, pid=None):
        self.element_at_pids.append(pid)
        return super().element_at(x, y)


def test_wayland_resolve_scopes_element_at_to_the_window_pid():
    # On native Wayland the coordinate lookup is scoped to the clicked window's
    # process -- the one thing that lets `element_at` answer there at all. The
    # window carries pid 1234, so the resolve must pass that through.
    session = PidScopingSession(window=FakeWindow(pid=1234))
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    r.resolve(150, 100)
    assert 1234 in session.element_at_pids
    assert None not in session.element_at_pids


class TreePidSession(PidScopingSession):
    """A pid-less window backend whose accessible tree still knows the pid.

    kdotool (KWin) and COSMIC's toplevel protocol both publish no window
    pid, while AT-SPI's own `pid` -- `get_process_id()` on the node -- does.
    `frames` is what the tree answers for a window-role query.
    """

    def __init__(self, frames=(), **kwargs):
        super().__init__(**kwargs)
        self._frames = list(frames)
        self.role_queries = []

    def elements(self, within=None, predicate=None, **kwargs):
        role = kwargs.get("role")
        self.role_queries.append(role)
        return [f for f in self._frames if f.role == role]


def test_a_pid_less_window_takes_its_scope_from_the_accessible_tree():
    # Measured on KWin and COSMIC 2026-12-17: the window backend publishes no
    # pid, the frame matching the window's title reports the application's
    # real one, and element_at scoped to it then answers where the unscoped
    # call raises. Without this the click is unnameable by coordinate.
    session = TreePidSession(
        window=FakeWindow(pid=None, title="TortureTest"),
        frames=[FakeElement("frame", "TortureTest", pid=4321)],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    r.resolve(150, 100)
    assert 4321 in session.element_at_pids
    assert None not in session.element_at_pids


def test_a_recovered_pid_rides_the_window_ref():
    # The deferred effect pass gates and verifies on the window's own pid
    # (`_Deferred.pid`), so a ref recorded pid-less could neither defer nor
    # have a live name revoked at the next press's boundary -- the recovered
    # pid is written onto the WindowRef the resolve answers, and the
    # recording's session.json carries the truer window either way.
    session = TreePidSession(
        window=FakeWindow(pid=None, title="TortureTest"),
        frames=[FakeElement("frame", "TortureTest", pid=4321)],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    target = r.resolve(150, 100)
    assert target.window is not None
    assert target.window.pid == 4321


def test_the_effect_log_alone_is_reason_to_recover_a_pid():
    # The menu rescue is strictly pid-verified, and on a pid-less window
    # backend (KWin, COSMIC) the accessible tree is the only source of a pid
    # to verify against -- so a live effect log widens the recovery gate
    # even where elements are not being resolved. The retitle shape rides
    # along: the stale title matches nothing, and the verified rescue names
    # the menu item anyway.
    session = TreePidSession(
        window=FakeWindow(pid=None, title="Doc"),
        frames=[FakeElement("frame", "Doc", pid=77)],
    )
    log = FakeEffectLog([_effect("Do Thing", "menu item", 1000.5, toplevel="Doc-DONE")])
    r = DesktopResolver(
        session=session,
        elements=False,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
        effects=log,
    )
    r._EFFECT_WAIT = 0.0
    target = r.resolve(150, 100, when=1000.4)
    assert target.window is not None
    assert target.window.pid == 77
    assert target.element is not None
    assert target.element.name == "Do Thing"


def test_two_frames_with_one_title_scope_to_neither():
    # Two candidate processes for one title: scoping to the wrong one names a
    # widget in the wrong application, which is worse than the coordinate the
    # caller falls back to. Same refusal wait_for_window makes on a collision.
    session = TreePidSession(
        window=FakeWindow(pid=None, title="TortureTest"),
        frames=[
            FakeElement("frame", "TortureTest", pid=4321),
            FakeElement("frame", "TortureTest", pid=9876),
        ],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    r.resolve(150, 100)
    assert session.element_at_pids == [None]


def test_the_tree_is_walked_once_per_window_not_once_per_click():
    # The lookup asks for every window-role accessible on the desktop; paying
    # that per press would cost more than the naming is worth. Keyed on the
    # window's handle, so the saving applies to repeated clicks in one window.
    session = TreePidSession(
        window=FakeWindow(pid=None, title="TortureTest"),
        frames=[FakeElement("frame", "TortureTest", pid=4321)],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    r.resolve(150, 100)
    r.resolve(151, 101)
    r.resolve(152, 102)
    assert session.element_at_pids == [4321, 4321, 4321]
    # One sweep of the window roles, not three.
    assert len(session.role_queries) == len(resolver_module.WINDOW_ROLES)


def test_a_window_backend_with_a_pid_never_consults_the_tree():
    # GNOME publishes one, and the tree walk must not happen there at all.
    session = TreePidSession(
        window=FakeWindow(pid=1234, title="TortureTest"),
        frames=[FakeElement("frame", "TortureTest", pid=4321)],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    r.resolve(150, 100)
    assert session.element_at_pids == [1234]
    assert session.role_queries == []


def test_a_role_query_that_raises_leaves_uniqueness_unresolved():
    """An unread role could be hiding the second candidate.

    Skipping it and calling the rest unique is how an incomplete scan
    passes for a complete one: a dialog named "Example" in another process
    would be invisible, and the click would be scoped to the frame's.
    """

    class RaisingRoleSession(TreePidSession):
        def elements(self, within=None, predicate=None, **kwargs):
            if kwargs.get("role") == "dialog":
                raise RuntimeError("the tree went away mid-sweep")
            return super().elements(within=within, predicate=predicate, **kwargs)

    session = RaisingRoleSession(
        window=FakeWindow(pid=None, title="Example"),
        frames=[FakeElement("frame", "Example", pid=4321)],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    r.resolve(150, 100)
    assert session.element_at_pids == [None]
    assert r._pid_by_handle == {}, "an abandoned sweep must cache nothing"


def test_a_candidate_that_goes_stale_mid_read_leaves_it_unresolved():
    """The node whose name cannot be read could be the second candidate."""

    class StaleNode:
        """An accessible that disappeared between enumeration and reading."""

        role = "frame"
        pid = 4321

        @property
        def name(self):
            raise RuntimeError("the accessible went away")

    session = TreePidSession(
        window=FakeWindow(pid=None, title="Example"),
        frames=[StaleNode()],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    r.resolve(150, 100)
    assert session.element_at_pids == [None]
    assert r._pid_by_handle == {}


def test_two_windows_sharing_a_caption_abandon_the_sweep():
    """A frame unique in the tree is not a window unique on the desktop.

    Where two toplevels carry one caption and only one publishes a frame, the
    tree looks unambiguous and answers the *other* window's process -- cached
    under this window's handle, so every later lookup is scoped wrong with no
    further sweep to correct it. The same refusal as the two-frame case, and
    for the same reason: a confidently wrong process is worse than the
    coordinate the caller falls back to.
    """

    class TwoWindowsOneCaption(TreePidSession):
        """Two toplevels share the caption; only one publishes a frame."""

        def windows(self):
            return [self.window, FakeWindow(pid=None, title="Example")]

    session = TwoWindowsOneCaption(
        window=FakeWindow(pid=None, title="Example"),
        frames=[FakeElement("frame", "Example", pid=4321)],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    assert r._pid_from_tree(session.window) is None, (
        "the sweep took a frame's process for a window that shares its "
        "caption with another"
    )
    assert r._pid_by_handle == {}, "an abandoned sweep must cache nothing"


def test_an_ignored_process_never_becomes_a_lookup_scope():
    """`ignore_pids` keeps the recorder out of its own recording.

    The window-level exclusion tests `window.pid`, which is None on exactly
    the backends this fallback serves, so an ignored process reaches here
    unfiltered -- and a coordinate lookup that succeeds never reaches the
    focus fallback's own check. Scoping to the recorder's own terminal would
    name the tool in the recording.
    """
    session = TreePidSession(
        window=FakeWindow(pid=None, title="Example"),
        frames=[FakeElement("frame", "Example", pid=4321)],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    r.ignore_pids.add(4321)
    assert r._pid_from_tree(session.window) is None, (
        "an ignored process was handed back as a lookup scope"
    )
    # Held off as well, deliberately: a window owned by an ignored process is
    # one this will reject every time, so re-sweeping the desktop for it on
    # every event is exactly the waste the hold-off exists to stop.
    assert r._pid_miss_until, "an ignored process still cost a sweep per event"


def test_a_cached_pid_does_not_outlive_its_addition_to_ignore_pids():
    """The set grows after start-up, so the check belongs on the way out.

    `_own_terminal_pids` runs during setup and callers can add more later; a
    pid cached before an addition would otherwise keep scoping lookups into a
    process the recorder has since been told to stay out of.
    """
    session = TreePidSession(
        window=FakeWindow(pid=None, title="Example"),
        frames=[FakeElement("frame", "Example", pid=4321)],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    assert r._pid_from_tree(session.window) == 4321
    assert r._pid_by_handle, "the successful sweep was not cached"

    r.ignore_pids.add(4321)
    assert r._pid_from_tree(session.window) is None, (
        "a cached pid outlived its addition to ignore_pids"
    )


def test_a_matching_frame_whose_pid_cannot_be_read_abandons_the_sweep():
    """An unreadable pid is a candidate, not an absence.

    pyguitest turns a failed process-id read into None, so a frame carrying
    the window's caption with no pid could be a second process. Skipping it
    and calling the one readable pid unique is how an incomplete scan passes
    for a complete one -- the single thing this lookup exists to refuse, and
    what its docstring already promises for a role query that raises or a
    node that goes stale. Scoping a coordinate lookup to the wrong process
    names a widget in the wrong application: a confidently wrong answer,
    worse than the coordinate the caller falls back to.
    """
    session = TreePidSession(
        window=FakeWindow(pid=None, title="Example"),
        frames=[
            FakeElement("frame", "Example", pid=4321),
            # Same caption, pid unreadable -- possibly another process.
            FakeElement("frame", "Example", pid=None),
        ],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    assert r._pid_from_tree(session.window) is None, (
        "a matching frame with an unreadable pid was discarded, leaving the "
        "other frame looking like a unique match"
    )
    assert r._pid_by_handle == {}, "an abandoned sweep must cache nothing"


def test_an_unresolved_window_is_not_swept_for_again_immediately():
    """A miss costs one whole-desktop sweep, not one per event.

    Only successes were cached, so a window the sweep cannot resolve -- no
    frame carrying its caption here -- was swept for again on every call, and
    `_resolve` runs for hovers and `inspect` as well as presses. One sweep is
    up to `len(WINDOW_ROLES)` desktop-wide `elements(role=...)` queries over
    AT-SPI; `resolve_keyboard`'s own docstring records that shape of
    per-event accessibility cost at ~1.2s a key and 225s of accumulated lag.
    An application publishing no frame at all on KWin or COSMIC would have
    paid it on every click.
    """
    session = TreePidSession(
        window=FakeWindow(pid=None, title="Example"),
        frames=[FakeElement("frame", "Another Window", pid=4321)],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    window = session.window
    assert r._pid_from_tree(window) is None
    first = len(session.role_queries)
    assert first, "the first call made no sweep at all"

    assert r._pid_from_tree(window) is None
    assert len(session.role_queries) == first, (
        "the second call swept the desktop again inside the hold-off"
    )
    assert r._pid_by_handle == {}, "a miss must not be cached as a pid"


def test_the_hold_off_is_measured_from_when_the_sweep_finished():
    """A slow sweep must not expire its own hold-off before it returns.

    The sweeps this guards against are the slow ones -- `resolve_keyboard`
    records ~1.2s for a query of this shape -- and the hold-off is a second.
    A deadline taken *before* the sweep would therefore already be in the
    past by the time a slow one came back, so the next event would sweep
    again and the hold-off would buy nothing on exactly the sessions it
    exists for. The other tests here use instant fakes and cannot tell the
    two apart.

    Driven by a controlled clock rather than real sleeps: a test that leaves
    a few tens of milliseconds between the deadline and the next lookup
    fails whenever CI pauses the process for longer than that, which would
    make it flaky about correct behaviour. The clock advances only inside
    the sweep and is frozen between the two lookups, so the margin is exact.
    """
    clock = {"now": 1000.0}

    class SlowSession(TreePidSession):
        """Each role query costs fake time, as a desktop-wide one does."""

        def elements(self, within=None, predicate=None, **kwargs):
            clock["now"] += 0.3
            return super().elements(within=within, predicate=predicate, **kwargs)

    session = SlowSession(
        window=FakeWindow(pid=None, title="Example"),
        frames=[FakeElement("frame", "Another Window", pid=4321)],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    with (
        mock.patch.object(resolver_module.time, "monotonic", lambda: clock["now"]),
        mock.patch.object(resolver_module, "_PID_MISS_TTL", 1.0),
    ):
        began = clock["now"]
        assert r._pid_from_tree(session.window) is None
        assert clock["now"] - began > 1.0, (
            "the fake sweep did not outlast the TTL, so this test cannot "
            "distinguish the two deadlines"
        )
        before = len(session.role_queries)
        assert r._pid_from_tree(session.window) is None
        assert len(session.role_queries) == before, (
            "the hold-off had already expired when the slow sweep returned, "
            "so it was timed from the sweep's start rather than its finish"
        )


def test_a_miss_is_retried_once_the_hold_off_expires():
    """The hold-off is a cost control, not a verdict about the window.

    A frame can appear a moment later -- an application still starting -- so
    an expired entry has to sweep again rather than answer None for the life
    of the window.
    """
    session = TreePidSession(
        window=FakeWindow(pid=None, title="Example"),
        frames=[FakeElement("frame", "Another Window", pid=4321)],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    window = session.window
    assert r._pid_from_tree(window) is None
    first = len(session.role_queries)

    # Expire it rather than sleeping the suite for the real TTL.
    for key in list(r._pid_miss_until):
        r._pid_miss_until[key] = 0.0
    # The frame the application had not published yet.
    session._frames.append(FakeElement("frame", "Example", pid=4321))

    assert r._pid_from_tree(window) == 4321
    assert len(session.role_queries) > first, "an expired hold-off swept nothing"
    assert r._pid_miss_until == {}, "the expired entry was left behind"


def test_an_unstripped_accessible_caption_still_matches():
    # `_identify` strips the title it pins; an accessible caption need not be
    # stripped at all, and comparing the two raw misses the frame entirely.
    session = TreePidSession(
        window=FakeWindow(pid=None, title="Example"),
        frames=[FakeElement("frame", "Example ", pid=4321)],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    r.resolve(150, 100)
    assert 4321 in session.element_at_pids


def test_a_second_window_with_the_same_caption_is_not_served_from_cache():
    """The cache is keyed on the handle, so a different window re-sweeps.

    Keyed on the caption it would outlive the window that earned it: once a
    pid owned "Example", a click in a *different* window that later took
    that caption would be scoped to the first process, and the ambiguity
    check would never run again.
    """
    first = FakeWindow(pid=None, title="Example")
    session = TreePidSession(
        window=first,
        frames=[FakeElement("frame", "Example", pid=4321)],
    )
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    r.resolve(150, 100)
    assert session.element_at_pids == [4321]

    # A different window, same caption, and now two processes claim it.
    session.window = FakeWindow(pid=None, title="Example")
    session._frames = [
        FakeElement("frame", "Example", pid=4321),
        FakeElement("frame", "Example", pid=9876),
    ]
    r.resolve(151, 101)
    assert session.element_at_pids[-1] is None, (
        "the second window was served the first window's pid from cache"
    )


def test_off_wayland_resolve_calls_element_at_unscoped():
    # Where coordinates are trustworthy, `element_at` is called as before --
    # no pid -- so an older pyguitest with only the two-argument form still
    # works and nothing changes off Wayland.
    session = PidScopingSession(window=FakeWindow(pid=1234))
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=False,
    )
    r.resolve(150, 100)
    assert session.element_at_pids == [None]


def test_an_old_pyguitest_without_pid_is_not_scoped():
    # The signature probe decides: a session whose `element_at` takes only
    # (x, y) is called that way even on Wayland, degrading to the effect log
    # rather than raising TypeError on every click.
    session = ElementSession(window=FakeWindow(pid=1234))  # element_at(x, y)
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    assert r._element_at_scopes is False
    r.resolve(150, 100)  # must not raise


class DisclosureSession(ElementSession):
    """A GTK3 tree view whose hit test answers the view, not the row.

    Measured live on this repository's own probe window: `element_at` on a
    row's disclosure triangle -- the strip to the left of the cell -- answers
    the `tree table`, and only the view's own children say which row the point
    belongs to. `Documents` and `Notes` are the two expandable rows; the view
    is what `element_at` hands back.
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("geometry", (30, 30, 620, 780))
        super().__init__(**kwargs)
        self.tree = FakeElement("tree table", "Folders", pid=77)
        self.documents = FakeElement(
            "table cell", "Documents", pid=77, parent=self.tree
        )
        self.documents.expanded = False
        self.documents.expandable = True
        self.notes = FakeElement("table cell", "Notes", pid=77, parent=self.tree)
        self.notes.expanded = False
        self.notes.expandable = True
        self.element = self.tree

    def elements(self, within=None, predicate=None, **kwargs):
        if within is not self.tree:
            return []
        rows = [self.documents, self.notes]
        return [row for row in rows if predicate is None or predicate(row)]

    def extents(self, element):
        if element is self.tree:
            return (43, 105, 594, 692)
        if element is self.documents:
            return (83, 131, 552, 21)
        if element is self.notes:
            # Tiled against `documents`, the way a tree view's rows are: the
            # second begins on the line the first one ends on.
            return (83, 152, 552, 21)
        return super().extents(element)


class UnreadableView(DisclosureSession):
    """A tree view whose rows cannot be listed at all."""

    def elements(self, within=None, predicate=None, **kwargs):
        raise RuntimeError("the view closed mid-read")


class CountingDisclosureSession(DisclosureSession):
    """A disclosure view that counts how often its children are listed."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.child_reads = 0

    def elements(self, within=None, predicate=None, **kwargs):
        self.child_reads += 1
        return super().elements(within=within, predicate=predicate, **kwargs)


def disclosure_resolver(session_class=DisclosureSession):
    """A resolver whose session hit-tests a GTK3 tree the way GTK3 does."""
    session = session_class(window=FakeWindow(title="Target", pid=77))
    return DesktopResolver(session=session, elements=True, windows=False, macos=False)


def element_resolver(windows=None, macos=None, wayland=False, **kwargs):
    """An element resolver whose session answers about elements too.

    `windows` and `macos` are the recording's platform, which the resolver
    reads for its wording and, in `_atspi`, for whether a note about an
    accessibility bus or `NO_AT_BRIDGE` means anything at all. Left out they
    ask the host, which is what the recorder does with no backend yet -- and
    which makes a test that depends on Linux-only notes pass on Linux and fail
    on Windows for no defect (`element_resolver(windows=False, macos=False)`
    is the X11 session these fakes are pretending to be). `wayland` is
    forwarded to the resolver (not the session) so the native-Wayland-only
    paths -- the title-only focus ownership among them -- can be exercised.
    """
    session = ElementSession(window=FakeWindow(title="Target", pid=77), **kwargs)
    return DesktopResolver(
        session=session, elements=True, windows=windows, macos=macos, wayland=wayland
    )


def test_resolving_a_window_only_never_asks_the_tree_for_an_element():
    # A move is rendered from its window and its coordinates and nothing else,
    # so this lookup has no buyer -- and it is the expensive half. One
    # accessibility round trip per motion event under `record_motion` is what
    # left a live recording consuming 20x slower than the hand making it.
    made = element_resolver()
    asked = []
    made.session.element_at = lambda x, y: asked.append((x, y))
    target = made.resolve_window(130, 130)
    assert asked == []
    assert target.window is not None
    assert target.element is None


def test_an_element_is_described_from_what_the_session_says():
    target = element_resolver().resolve(130, 130)
    assert target.element.role == "push button"
    assert target.element.name == "Save"
    assert target.element.description == "Save the file"
    assert target.element.pid == 77
    assert target.element.extents == (120, 120, 60, 24)


@pytest.fixture
def sandbox(monkeypatch):
    """Say which pids are Flatpak applications, and which are their bus proxies."""

    def install(apps=(), proxies=()):
        monkeypatch.setattr(resolver_module, "_in_flatpak", lambda pid: pid in apps)
        monkeypatch.setattr(
            resolver_module, "_is_bus_proxy", lambda pid: pid in proxies
        )

    return install


class SandboxedSession(PidScopingSession):
    """A Flatpak application: its window has one pid, its elements another.

    The accessibility bus answers for the connection's owner, which is the
    sandbox's `xdg-dbus-proxy` (pid 77 here) and not the application (500).
    `applications` is what the accessible desktop lists.
    """

    def __init__(self, applications=None, **kwargs):
        kwargs.setdefault("window", FakeWindow("Target", pid=500))
        super().__init__(**kwargs)
        self.applications = (
            [sandboxed_application()] if applications is None else applications
        )
        self.listings = 0

    def root_element(self):
        return _Desktop(self)

    def windows(self):
        return [self.window]


class _Desktop:
    """The accessible root, counting each time its applications are listed."""

    def __init__(self, session):
        self._session = session

    @property
    def children(self):
        self._session.listings += 1
        return self._session.applications


def sandboxed_application(title="Target", pid=77):
    return FakeElement(
        "application", "app", pid=pid, children=[FakeElement("frame", title, pid=pid)]
    )


def sandbox_resolver(session, **kwargs):
    r = DesktopResolver(
        session=session,
        elements=True,
        windows=False,
        macos=False,
        wayland=True,
        **kwargs,
    )
    r._EFFECT_WAIT = 0.0
    return r


def test_a_click_in_a_flatpak_application_is_named(sandbox):
    # Measured on KDE with org.gnome.Calculator: once KDE windows carried a
    # pid, every widget in it was refused as another process's.
    sandbox(apps={500}, proxies={77})
    session = SandboxedSession()
    r = sandbox_resolver(session)
    for _ in range(3):
        target = r.resolve(140, 130)
        assert target.element is not None
        assert target.element.name == "Save"
        assert target.window.pid == 500
    assert session.element_at_pids == [77, 77, 77]
    assert session.listings == 2  # the start-up probe, then learned once
    assert not any("ignored" in warning for warning in r.warnings)


def test_a_process_that_cannot_be_read_is_not_sandboxed():
    # No such process, or no `/proc` at all.
    for pid in (None, 2**31 - 1):
        assert resolver_module._in_flatpak(pid) is False
        assert resolver_module._is_bus_proxy(pid) is False


def test_a_flatpak_dialog_is_found_from_an_element_in_it(sandbox):
    sandbox(apps={500}, proxies={77})
    session = SandboxedSession()
    r = sandbox_resolver(session)
    element = r.resolve(140, 130).element
    assert r._transient_window("Target", element) is session.window
    assert r._other_window_of(element) is session.window


@pytest.mark.parametrize(
    "applications",
    [
        pytest.param([sandboxed_application("Other")], id="no such caption"),
        pytest.param([sandboxed_application(pid=88)], id="not a proxy"),
        pytest.param(
            [sandboxed_application(), sandboxed_application(pid=78)],
            id="two proxies with it",
        ),
    ],
)
def test_a_flatpak_window_is_not_paired_with_a_guess(sandbox, applications):
    sandbox(apps={500}, proxies={77, 78})
    session = SandboxedSession(applications)
    assert sandbox_resolver(session).resolve(140, 130).element is None
    assert session.element_at_pids[0] == 500


def test_an_ignored_window_makes_a_title_ambiguous(sandbox):
    # The recorder's own terminal can carry the application's caption, and the
    # element then belongs to either.
    sandbox(apps={500, 600}, proxies={77})
    session = SandboxedSession()
    element = sandbox_resolver(session).resolve(140, 130).element
    r = sandbox_resolver(session, ignore_pids={600})
    assert r._window_owning(element).pid == 500
    session.windows = lambda: [session.window, FakeWindow("Target", pid=600)]
    assert r._window_owning(element) is None


def test_an_application_without_a_pid_leaves_the_pairing_open(sandbox):
    # It has the caption too, so the one proxy found is not the only candidate.
    sandbox(apps={500}, proxies={77})
    session = SandboxedSession(
        [sandboxed_application(), sandboxed_application(pid=None)]
    )
    assert sandbox_resolver(session).resolve(140, 130).element is None


def test_an_unreadable_tree_leaves_the_pairing_open(sandbox):
    sandbox(apps={500}, proxies={77})
    session = SandboxedSession()
    r = sandbox_resolver(session)
    session.applications = [_UnreadableApplication(), *session.applications]
    assert r.resolve(140, 130).element is None
    session.applications = session.applications[1:]
    # Open, but not re-asked per event: a failed learn stands for
    # `_PID_MISS_TTL`, the same hold-off `_pid_from_tree` keeps, so the
    # readable tree is only consulted again once the miss has expired.
    assert r.resolve(140, 130).element is None
    for key in list(r._bus_pid_miss_until):
        r._bus_pid_miss_until[key] = 0.0
    assert r.resolve(140, 130).element.name == "Save"
    assert r._bus_pid_miss_until == {}, "the expired entry was left behind"


def test_an_unreadable_window_list_does_not_cache_a_pairing(sandbox):
    # `_caption_ambiguous` failing open is for *naming*; the pairing learned
    # here is cached for the session, and one concluded while windows() was
    # down was kept after the recovered list rejected it. An unreadable list
    # reads as the same retryable TTL miss an unreadable tree does -- never
    # as "unique".
    sandbox(apps={500}, proxies={77})
    session = SandboxedSession()
    r = sandbox_resolver(session)
    live = session.windows

    def down():
        raise RuntimeError("the compositor went away")

    session.windows = down
    assert r.resolve(140, 130).element is None
    assert r._bus_pid_of == {}, "a pairing was cached with no list behind it"
    session.windows = live
    for key in list(r._bus_pid_miss_until):
        r._bus_pid_miss_until[key] = 0.0
    assert r.resolve(140, 130).element.name == "Save"


def test_an_unreadable_window_list_holds_off_the_caption_sweep():
    # `_pid_from_tree` caches the pid it concludes under the window's
    # handle, so the same rule holds one layer down: with no list to check
    # the caption against, uniqueness is unresolved, and the sweep is not
    # even paid -- the TTL hold-off stands in, exactly as it does for an
    # ambiguous caption.
    session = TreePidSession(
        window=FakeWindow(pid=None, title="Example"),
        frames=[FakeElement("frame", "Example", pid=4321)],
    )

    def down():
        raise RuntimeError("the compositor went away")

    session.windows = down
    r = DesktopResolver(
        session=session,
        elements=True,
        resolve_windows=True,
        windows=False,
        macos=False,
        wayland=True,
    )
    assert r._pid_from_tree(session.window) is None
    assert session.role_queries == [], "the sweep ran with uniqueness unresolved"
    assert r._pid_by_handle == {}, "an unresolved caption must cache nothing"
    assert r._pid_miss_until, "the refusal must stand for the TTL, not per event"


class _UnreadableApplication:
    @property
    def pid(self):
        raise RuntimeError("gone")


def test_an_ordinary_window_never_lists_the_applications(sandbox):
    sandbox(apps=(), proxies={77})
    session = SandboxedSession()
    assert sandbox_resolver(session).resolve(140, 130).element is None
    assert session.listings == 1  # the start-up probe alone


def test_a_flatpak_effect_is_matched_by_the_pid_its_elements_carry(sandbox):
    # A menu's popup has no title, so the log can only match it by pid.
    sandbox(apps={500}, proxies={77})
    log = FakeEffectLog([_effect("Row", "list item", 1000.5, selectable=True)])
    r = sandbox_resolver(SandboxedSession(), effects=log)
    r.resolve(140, 130)
    row = r.attribute_effect_final(1000.4, "", pid=500)
    assert row is not None
    assert row.name == "Row"


class WaylandFocusSession(ElementSession):
    """A native-Wayland client: element_at is unusable, but focus is not.

    The toolkit reports widget extents in window coordinates, so `element_at`
    hands back the frame for every screen point (the window-relative-extents
    trap). The widget a click lands on does take focus, which carries no
    coordinates and so is unaffected -- which is what the focus fallback is
    for.
    """

    def __init__(self, focused=None, **kwargs):
        frame = FakeElement("frame", "Target")
        # element_at always answers the frame -- never a widget
        super().__init__(
            element=frame, window=FakeWindow(title="Target", pid=77), **kwargs
        )
        self._focused = focused or FakeElement(
            "push button", "Primary Action", pid=77, parent=frame
        )

    def focused(self):
        return self._focused

    def windows(self):
        return [self.window]


def wayland_resolver(session=None):
    """A native-Wayland DesktopResolver (focus fallback on)."""
    session = session or WaylandFocusSession()
    return DesktopResolver(
        session=session, elements=True, windows=False, macos=False, wayland=True
    )


def test_wayland_click_names_the_focused_widget_when_coords_cannot():
    # The gap this closed: element_at answers the frame (window-relative
    # extents), so coordinates would name nothing -- but the clicked button
    # holds focus, and that names it.
    target = wayland_resolver().resolve(640, 400)
    assert target.element is not None
    assert target.element.name == "Primary Action"
    assert target.element.role == "push button"
    # the click keeps its own coordinates, only the name comes from focus
    assert (target.x, target.y) == (640, 400)
    assert target.window.title == "Target"


def test_wayland_focus_fallback_refuses_a_foreign_focused_widget():
    # Focus is login-session-wide; a focused widget in a process that owns no
    # window on this display must not be borrowed, exactly as for typed text.
    session = WaylandFocusSession(focused=FakeElement("entry", "Elsewhere", pid=4242))
    target = wayland_resolver(session).resolve(640, 400)
    assert target.element is None
    assert target.reason  # the coordinate-fallback reason is still carried


def test_wayland_focus_fallback_does_not_fire_for_a_hover():
    # A rest is not a press; only a click leaves a widget focused to borrow.
    target = wayland_resolver().resolve_hover(640, 400)
    assert target.element is None


def test_focus_fallback_is_off_without_the_wayland_flag():
    # Every other backend is unchanged: element_at answering the frame stays a
    # coordinate, never a focus-borrowed name.
    session = WaylandFocusSession()
    plain = DesktopResolver(session=session, elements=True, windows=False, macos=False)
    assert plain.resolve(640, 400).element is None


# The pid-less-window focus fallback is exercised through `_focus_element_in`
# directly: `_describe`/`_identify` recompute `title_stable` from observed
# title drift, which `.resolve()` cannot be made to fake in one lookup, so a
# hand-built WindowRef is the only way to drive the pid/title matrix exactly.
def _pidless_focus(window, focused=None, **kwargs):
    session = WaylandFocusSession(focused=focused)
    r = DesktopResolver(
        session=session,
        elements=True,
        windows=False,
        macos=False,
        wayland=True,
        **kwargs,
    )
    return r._focus_element_in(window)


def test_wayland_focus_fallback_names_on_a_pidless_window_backend():
    # COSMIC's toplevel-info publishes no window pid,
    # and native-Wayland extents are window-relative -- so neither pid nor
    # geometry can confirm ownership and `_belongs` alone left this fallback
    # dead on exactly the compositors it exists for. The element's own
    # ancestry toplevel matching the window's title is the one fact left,
    # the same rule the typed-text path already trusts.
    ref = _pidless_focus(WindowRef(title="Target", pid=None, title_stable=True))
    assert ref is not None
    assert ref.name == "Primary Action"


def test_wayland_pidless_title_match_still_honours_ignore_pids():
    # The recorder's own terminal must stay excluded even where the window
    # cannot say whose it is -- the element's own pid, which AT-SPI still
    # knows, carries the exclusion.
    ref = _pidless_focus(
        WindowRef(title="Target", pid=None, title_stable=True), ignore_pids={77}
    )
    assert ref is None


def test_wayland_pidless_title_mismatch_stays_a_coordinate():
    # A focused widget whose own toplevel is some other window must not be
    # borrowed just because the window under the click cannot prove anything.
    frame = FakeElement("frame", "Another Window")
    focused = FakeElement("entry", "Name", pid=77, parent=frame)
    ref = _pidless_focus(
        WindowRef(title="Target", pid=None, title_stable=True), focused=focused
    )
    assert ref is None


def test_wayland_pidless_title_match_ignores_a_trailing_space():
    # Measured on KDE: a caption carries a trailing space, `_identify` strips it
    # out of `window.title`, and the ancestry name it is compared against is
    # whatever the toolkit published -- so the two disagreed in form only and a
    # correctly focused widget was refused, the click degrading to a bare
    # coordinate. `_path_toplevel` already strips here for this reason.
    frame = FakeElement("frame", "Target ")
    focused = FakeElement("push button", "Primary Action", pid=77, parent=frame)
    ref = _pidless_focus(
        WindowRef(title="Target", pid=None, title_stable=True), focused=focused
    )
    assert ref is not None
    assert ref.name == "Primary Action"


def test_wayland_pidless_title_match_needs_a_stable_title():
    # `window.title` is the lookup's snapshot; a window seen renaming itself
    # makes that snapshot the one title the ancestry can no longer be trusted
    # against -- a sibling window could hold it by now -- so an unstable title
    # falls back to geometry (which native-Wayland extents fail) and the click
    # keeps its honest coordinates.
    ref = _pidless_focus(WindowRef(title="Target", pid=None, title_stable=False))
    assert ref is None


class FakeEffectLog:
    """Stands in for AtspiEffectLog over a fixed list of effects.

    `nearest` is the *real* one, called on a log whose ring holds the
    effects a test handed in: the matching rules -- earliest wins, the
    exclusive `before` bound, the fold that carries a widget's selection
    onto its own earlier focus effect -- are what the resolver's behaviour
    turns on, and a reimplementation here would be a second, diverging copy
    of them. Nothing is started, so no AT-SPI listener exists.
    """

    def __init__(self, effects=()):
        from pyguitest_recorder.windows.atspi_effects import AtspiEffectLog

        self.effects = list(effects)
        self._log = AtspiEffectLog()
        self._log._effects.extend(self.effects)

    def nearest(self, after, within, toplevel, before=None, pid=None):
        return self._log.nearest(after, within, toplevel, before, pid=pid)

    def menu_open_before(self, at, pid):
        return self._log.menu_open_before(at, pid)

    @property
    def dispatch_lock(self):
        """The real log's lock, so `_dispatching` serialises here as it would live.

        Delegated rather than reimplemented for the same reason `nearest` is:
        the resolver takes this around every accessibility read, and a stand-in
        lock here would be a second copy of the one property that keeps the
        resolver and the effect pump off libatspi at the same time.
        """
        return self._log.dispatch_lock


def _effect(name, role, at, toplevel="Target", selectable=False):
    from pyguitest_recorder.windows.atspi_effects import AtspiEffect

    return AtspiEffect(
        at=at, name=name, role=role, pid=77, toplevel=toplevel, selectable=selectable
    )


def _wayland_effect_resolver(log):
    session = WaylandFocusSession(focused=FakeElement("frame", "Target", pid=77))
    r = DesktopResolver(
        session=session,
        elements=True,
        windows=False,
        macos=False,
        wayland=True,
        effects=log,
    )
    # Effects are injected synchronously in these tests; the live-arrival wait
    # would only slow them, so turn it off.
    r._EFFECT_WAIT = 0.0
    return r


def test_a_menu_effect_outranks_the_geometry_name_in_the_final_pass():
    # Measured on KDE: with a recovered pid to scope by, the hit-test
    # confidently named the label UNDER the open menu, and the replayed
    # script clicked that label -- no menu, no action. An open menu overlays
    # whatever geometry found, and the tree carries no stacking to say so;
    # the gained menu effect is the causal truth. The menu's own gained
    # effect at 1000.0 is the earlier click that opened it: the override
    # demands proof the menu predates the press (`menu_open_before`), since
    # without it the same branch renamed menu OPENERS -- see the test below.
    r = _wayland_effect_resolver(
        FakeEffectLog(
            [
                _effect("Actions", "menu", 1000.0),
                _effect("Do Thing", "menu item", 1000.5),
            ]
        )
    )
    under = ElementRef(role="label", name="fixture body", selectable=False)
    ref = r.attribute_effect_final(1000.4, "Target", element=under, pid=77)
    assert ref is not None
    assert (ref.role, ref.name) == ("menu item", "Do Thing")


def test_a_menu_opener_is_not_renamed_to_the_menu_it_opened():
    # The other side of the override: a press whose menu effects BEGIN after
    # it is the menu's opener -- a menu button, or the right click that put
    # up a context menu -- and the gained menu effect in its span is the
    # menu opening, not the press choosing from it. Renaming the opener
    # serialized the menu item in the button's place, and the generator then
    # waited for an item that only exists after the click it preceded.
    r = _wayland_effect_resolver(FakeEffectLog([_effect("Actions", "menu", 1000.5)]))
    opener = ElementRef(role="push button", name="Actions", selectable=False)
    assert r.attribute_effect_final(1000.4, "Target", element=opener, pid=77) is None


def test_a_coordinate_menu_opener_keeps_its_coordinate():
    # Same rule with no hit-test name at all: a coordinate click that opened
    # a menu replays correctly as the coordinate (it lands on the opener),
    # and renaming it to the first item the opening focused would select an
    # item the menu has not shown yet.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Do Thing", "menu item", 1000.5, selectable=True)])
    )
    assert r.attribute_effect_final(1000.4, "Target", element=None, pid=77) is None


def test_a_chooser_press_with_prior_menu_activity_is_still_renamed():
    # A press inside an already-open menu whose hit test found nothing: the
    # popup's own earlier hover selections are the pid's most recent effects
    # before the press, so the override stands and the item names the click.
    r = _wayland_effect_resolver(
        FakeEffectLog(
            [
                _effect("Do Thing", "menu item", 1000.1, selectable=True),
                _effect("Do Thing", "menu item", 1000.5, selectable=True),
            ]
        )
    )
    ref = r.attribute_effect_final(1000.4, "Target", element=None, pid=77)
    assert ref is not None
    assert (ref.role, ref.name) == ("menu item", "Do Thing")


def test_a_menu_named_click_is_not_relitigated_by_the_menu_branch():
    # The live path already named a menu item; the override exists for
    # geometry names, not for renaming one menu element to another.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Do Thing", "menu item", 1000.5)])
    )
    live = ElementRef(role="menu item", name="Do Thing", selectable=None)
    assert r.attribute_effect_final(1000.4, "Target", element=live, pid=77) is None


def test_a_selectable_row_is_not_stolen_by_its_own_context_menu():
    # A right-click on an ALREADY selected row changes no state and fires no
    # row effect, so the context menu's gained effect is the earliest in the
    # span -- and must not steal the row's name.
    r = _wayland_effect_resolver(FakeEffectLog([_effect("Context", "menu", 1000.5)]))
    row = ElementRef(role="list item", name="Cherry", selectable=True)
    assert r.attribute_effect_final(1000.4, "Target", element=row, pid=77) is None


def test_a_combo_opener_keeps_its_own_attribution():
    # `_revealed_popup_owner` names the combo deliberately: the opening
    # press chose nothing, and the popup's first-item effect (focused the
    # moment it opens) must not rename the opener to an item.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Norway", "menu item", 1000.5)])
    )
    combo = ElementRef(role="combo box", name="Country", selectable=False)
    assert r.attribute_effect_final(1000.4, "Target", element=combo, pid=77) is None


def test_a_settled_selection_is_untouchable_inside_the_final_pass():
    # The gate that used to live at the caller: a selection the live path
    # settled is upgraded never, relitigated never -- and it has to hold
    # INSIDE the pass now that every click is passed through it.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Other", "list item", 1000.5, selectable=True)])
    )
    settled = ElementRef(role="list item", name="Cherry", selectable=True)
    assert r.attribute_effect_final(1000.4, "Target", element=settled, pid=77) is None


def test_a_titleless_popup_click_names_from_effects_by_pid():
    # A Qt menu on Wayland GNOME hit-tests to a popup WindowRef with no
    # title and no geometry, so the title key could never tie its effects
    # back -- measured live, with the clicked menu item sitting named in
    # the log 8ms after the press and the gate dropping it. The window's
    # pid is the fallback key; see `AtspiEffectLog.nearest`.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Do Thing", "menu item", 1000.5)])
    )
    popup = WindowRef(title="", app_id="", pid=77)
    ref = r._effect_element_in(popup, 1000.4)
    assert ref is not None
    assert (ref.role, ref.name) == ("menu item", "Do Thing")


def test_a_titleless_window_with_another_pid_names_nothing():
    # The fallback stays inside the one application the popup belongs to:
    # another process's effect is never this click's.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Do Thing", "menu item", 1000.5)])
    )
    ref = r._effect_element_in(WindowRef(title="", app_id="", pid=12), 1000.4)
    assert ref is None


def test_wayland_click_names_a_tab_from_the_effect_log():
    # The focus path misses a tab (clicking it selects without taking keyboard
    # focus); the effect log catches the selection event, whose source is it.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Choosers", "page tab", 1000.5)])
    )
    target = r.resolve(640, 400, when=1000.4)
    assert target.element is not None
    assert (target.element.name, target.element.role) == ("Choosers", "page tab")
    assert (target.x, target.y) == (640, 400)


def test_wayland_effect_arriving_late_but_within_the_window_is_caught():
    # Capture running behind live input: resolution starts well after the
    # press and the selection effect fires late -- but still inside the
    # [when, when+_EFFECT_WINDOW] window `nearest` honours. The wait must
    # reach the end of that window, not give up at a fixed offset from when
    # resolution happened to start. Measured on KWin/Wayland: a list-item
    # selection fired 0.02s past the old deadline and came out a coordinate
    # click. With `_EFFECT_WAIT` at 0 a fixed-offset deadline expires at once,
    # so this would fail on the pre-fix resolver -- the non-vacuous part.
    #
    # Driven on a clock of the test's own, which each poll advances: the
    # real one made this the suite's one load-sensitive test -- a stall
    # longer than the window between two polls expires the deadline and
    # the effect is missed, which is a failure about the machine rather
    # than about the resolver.
    class Clock:
        """`time`, as `_effect_element_in` uses it."""

        def __init__(self):
            self.now = 1000.0

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            self.now += seconds

    clock = Clock()
    now = clock.now
    when = now - 0.1  # the press is already 0.1s old by the time it resolves
    eff = _effect("Cherry", "list item", now + 0.15, selectable=True)

    class LateLog:
        def __init__(self):
            self.calls = 0
            self.dispatch_lock = threading.RLock()
            """Matching the real log, which the resolver locks against."""

        def nearest(self, after, within, toplevel, before=None, pid=None):
            self.calls += 1
            if self.calls < 3:  # the effect "arrives" only after a few polls
                return None
            if after <= eff.at <= after + within and eff.toplevel == toplevel:
                return eff
            return None

    r = _wayland_effect_resolver(LateLog())
    r._EFFECT_WAIT = 0.0  # a fixed-offset deadline would give up immediately
    with mock.patch.object(resolver_module, "time", clock):
        target = r.resolve(640, 400, when=when)
    assert target.element is not None
    assert (target.element.name, target.element.role) == ("Cherry", "list item")


def test_wayland_selection_effect_names_a_selectable_element():
    # A page tab named from a SELECTION effect is selectable by construction,
    # so the ref carries selectable=True -- which is what lets the generator
    # emit `.select()` instead of `.click()`. Without it the effect ref had
    # actions=None, which `ElementRef.clickable` reads optimistically as
    # clickable, so `_click_call` emitted a `.click()` a page tab does not
    # offer and `_select_click` was never reached.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Choosers", "page tab", 1000.5, selectable=True)])
    )
    target = r.resolve(640, 400, when=1000.4)
    assert target.element is not None
    assert target.element.selectable is True


def test_wayland_focus_effect_is_not_marked_selectable():
    # A focus or press effect says nothing about selectability, so the ref
    # keeps the honest "unknown" (None), not a guessed True.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Save", "push button", 1000.5, selectable=False)])
    )
    target = r.resolve(640, 400, when=1000.4)
    assert target.element is not None
    assert target.element.selectable is None


def test_wayland_selection_effect_renders_as_a_select_not_a_click():
    # End to end: the selectable ref the effect produces makes the generator
    # emit `.select()` for the page tab, where before it fell to `.click()`.
    from pyguitest_recorder.generator import GeneratorOptions, generate
    from pyguitest_recorder.model import Click, Recording

    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Choosers", "page tab", 1000.5, selectable=True)])
    )
    target = r.resolve(640, 400, when=1000.4)
    source = generate(
        Recording(events=[Click(target=target)]),
        GeneratorOptions(include_header=False),
    )
    assert ".select()" in source
    assert ".click()" not in source


def test_wayland_effect_log_is_scoped_to_the_clicked_window():
    # An effect from another window must not name this click.
    log = FakeEffectLog([_effect("Elsewhere", "list item", 1000.5, toplevel="Other")])
    assert _wayland_effect_resolver(log).resolve(640, 400, when=1000.4).element is None


def test_wayland_effect_log_only_binds_effects_after_the_press():
    # An effect that predates the press is a different interaction's.
    log = FakeEffectLog([_effect("Earlier", "list item", 999.0)])
    assert _wayland_effect_resolver(log).resolve(640, 400, when=1000.4).element is None


def test_attribute_effect_final_names_a_selection_past_the_live_window():
    # The post-capture pass: a selection effect that fired far later than the
    # live window would wait (1.8s after the press) still names the click,
    # because by then the whole effect log is in hand -- the slow-Wayland case
    # the live fast path cannot cover without stalling recording.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Cherry", "list item", 1001.8, selectable=True)])
    )
    ref = r.attribute_effect_final(when=1000.0, title="Target")
    assert ref is not None
    assert (ref.name, ref.role, ref.selectable) == ("Cherry", "list item", True)


def test_attribute_effect_final_ignores_a_non_selection_effect():
    # A late focus or press effect (a push button) must stay a coordinate, not
    # borrow an unrelated effect the wide post-capture window happens to reach.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Save", "push button", 1001.8, selectable=False)])
    )
    assert r.attribute_effect_final(when=1000.0, title="Target") is None


def test_attribute_effect_final_needs_a_window_title():
    # No title, nothing to scope the match to -- it declines rather than guess.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Cherry", "list item", 1000.5, selectable=True)])
    )
    assert r.attribute_effect_final(when=1000.0, title="") is None


def test_attribute_effect_final_stops_at_the_next_input_action():
    # A button clicked at 1000.0, a row clicked at 1000.6, its selection logged
    # at 1000.9: inside the 2.5s span from the first press, but after the
    # second. It is the second click's effect; the first must not be named by
    # it. Without the bound the same log names the button click a row.
    log = FakeEffectLog([_effect("Cherry", "list item", 1000.9, selectable=True)])
    r = _wayland_effect_resolver(log)
    assert r.attribute_effect_final(when=1000.0, title="Target", until=1000.6) is None
    assert r.attribute_effect_final(when=1000.0, title="Target") is not None
    ref = r.attribute_effect_final(when=1000.6, title="Target", until=None)
    assert ref is not None and ref.name == "Cherry"


def test_attribute_effect_final_upgrades_a_focus_named_ref_of_the_same_widget():
    # The live path read the log between the row's focus effect and its
    # selection effect and named the row without `selectable`. Handed that
    # ref, the pass marks it selectable -- same name and role -- so the
    # generator emits `.select()` after all.
    log = FakeEffectLog([_effect("Cherry", "list item", 1000.3, selectable=True)])
    r = _wayland_effect_resolver(log)
    focused = ElementRef(role="list item", name="Cherry", pid=77, selectable=None)
    ref = r.attribute_effect_final(when=1000.0, title="Target", element=focused)
    assert ref == ElementRef(role="list item", name="Cherry", pid=77, selectable=True)


def test_attribute_effect_final_never_renames_a_named_ref():
    # A different widget's selection inside the span is not this click's: a
    # focus-named button stays the button, unchanged, rather than becoming the
    # row somebody else selected.
    log = FakeEffectLog([_effect("Cherry", "list item", 1000.3, selectable=True)])
    r = _wayland_effect_resolver(log)
    button = ElementRef(role="push button", name="Save", pid=77, selectable=None)
    assert r.attribute_effect_final(when=1000.0, title="Target", element=button) is None


def test_effect_attribution_falls_when_the_effect_fired_after_the_next_input():
    # The live resolver named the press at 1000.4 from a selection that fired at
    # 1000.75 -- inside the effect window, so it looked like this click's. The
    # normalizer later learns the next input landed at 1000.7, BEFORE that
    # effect: the row selected because of the second action, not this one, and
    # the live name was a guess the bound now disproves. Measured on COSMIC: a
    # button click followed 0.3 s later by a Down key came out as a click on the
    # row the key had selected.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Cherry", "list item", 1000.75, selectable=True)])
    )
    target = r.resolve(640, 400, when=1000.4)
    assert target.element is not None and target.element.name == "Cherry"
    assert r.effect_attribution_stands(1000.4, until=1000.7) is False


def test_effect_attribution_stands_when_the_effect_precedes_the_next_input():
    # Same press, but the next input came at 1000.8: the effect fired inside
    # this click's span and the name stays.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Cherry", "list item", 1000.75, selectable=True)])
    )
    r.resolve(640, 400, when=1000.4)
    assert r.effect_attribution_stands(1000.4, until=1000.8) is True


def test_effect_attribution_question_is_answered_once_per_press():
    # The record is consumed by the question: a second ask about the same
    # press has nothing to revoke and answers "stands" -- so a normalizer that
    # settles a click twice cannot strip a name it already kept.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Cherry", "list item", 1000.75, selectable=True)])
    )
    r.resolve(640, 400, when=1000.4)
    assert r.effect_attribution_stands(1000.4, until=1000.8) is True
    assert r.effect_attribution_stands(1000.4, until=1000.5) is True


def test_a_press_stamped_in_another_clock_domain_does_not_hold_the_consumer():
    # The live wait runs to the end of the match window, which is an
    # absolute stamp: `when + _EFFECT_WINDOW`. A press stamp from another
    # clock -- a backend whose rebasing onto `monotonic` broke, a caller
    # passing wall-clock seconds -- put that end as far in the future as the
    # two clocks differ, and the consumer thread sat there for the
    # difference (minutes on a freshly booted machine, where `monotonic` is
    # still small and a wall-clock stamp is not). Capped at one window from
    # now, the press simply finds no effect and keeps its coordinates.
    #
    # Driven on a clock of the test's own, which each poll advances: an
    # uncapped wait would poll an hour of that clock away in no real time
    # at all, so the budget below fails the run *promptly* rather than
    # after the elapsed-time assertion a real clock would make us wait for.
    class Clock:
        """`time`, as `_effect_element_in` uses it."""

        def __init__(self):
            self.now = 1000.0
            self.polls = 0

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            self.polls += 1
            assert self.polls <= 20, (
                "the live wait is polling on and on: it is not capped at a "
                "window from now"
            )
            self.now += seconds

    clock = Clock()
    r = _wayland_effect_resolver(FakeEffectLog([]))
    r._EFFECT_WINDOW = 0.05
    with mock.patch.object(resolver_module, "time", clock):
        target = r.resolve(640, 400, when=clock.now + 5_000)
    assert target.element is None
    assert clock.polls <= 3, f"waited {clock.polls} polls for a stamp it cannot use"


def test_a_folded_selection_past_the_bound_falls_while_the_focus_name_stands():
    # The row took focus at 1000.5, inside the click's span, and was selected
    # at 1000.75 -- after the Down key at 1000.7 that actually selected it.
    # `nearest` folds the selection onto the focus effect, so the live name
    # came back selectable and the post-capture pass skipped it: the click was
    # rendered `.select()`ed on the strength of the key's reaction. The two
    # halves answer to the bound separately now -- the widget is this press's,
    # the selection is the key's.
    r = _wayland_effect_resolver(
        FakeEffectLog(
            [
                _effect("Cherry", "list item", 1000.5),
                _effect("Cherry", "list item", 1000.75, selectable=True),
            ]
        )
    )
    target = r.resolve(640, 400, when=1000.4)
    assert target.element is not None and target.element.selectable is True
    assert r.effect_attribution_stands(1000.4, until=1000.7) is True
    assert r.effect_selection_stands(1000.4, until=1000.7) is False


def test_a_folded_selection_inside_the_bound_stands():
    # The same two effects with the next input at 1000.9: both halves are
    # inside the span, and the click really did select the row.
    r = _wayland_effect_resolver(
        FakeEffectLog(
            [
                _effect("Cherry", "list item", 1000.5),
                _effect("Cherry", "list item", 1000.75, selectable=True),
            ]
        )
    )
    r.resolve(640, 400, when=1000.4)
    assert r.effect_attribution_stands(1000.4, until=1000.9) is True
    assert r.effect_selection_stands(1000.4, until=1000.9) is True


def test_the_selection_question_is_answered_once_and_apart_from_the_other():
    # Two records, consumed independently: a normalizer that asks in either
    # order gets the same answers, and a second ask about the same press has
    # nothing left to disprove.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Cherry", "list item", 1000.5, selectable=True)])
    )
    r.resolve(640, 400, when=1000.4)
    assert r.effect_selection_stands(1000.4, until=1000.45) is False
    assert r.effect_selection_stands(1000.4, until=1000.45) is True
    assert r.effect_attribution_stands(1000.4, until=1000.45) is False


def test_a_press_named_from_a_focus_effect_has_no_selection_to_disprove():
    # A push button that only ever took focus: the live name is not
    # selectable, so there is no selection record and nothing to reject.
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Save", "push button", 1000.5)])
    )
    target = r.resolve(640, 400, when=1000.4)
    assert target.element is not None and target.element.selectable is None
    assert r.effect_selection_stands(1000.4, until=1000.45) is True


def test_the_final_lookup_excludes_an_effect_at_the_next_input_itself():
    # The live gate drops a name whose effect fired *at* the next input --
    # strictly, `at < until`. The retry clipped its window to `until` and rode
    # on `nearest`'s inclusive end, so that same effect came back and restored
    # the name the gate had just removed.
    log = FakeEffectLog([_effect("Cherry", "list item", 1000.7, selectable=True)])
    r = _wayland_effect_resolver(log)
    assert r.attribute_effect_final(when=1000.0, title="Target", until=1000.7) is None
    assert (
        r.attribute_effect_final(when=1000.0, title="Target", until=1000.75) is not None
    )


def test_effect_attribution_stands_for_a_press_not_named_from_an_effect():
    # A press the focus path named (or nothing named) has no effect record to
    # disprove; an unbounded one (the last click of the recording) neither.
    r = _wayland_effect_resolver(FakeEffectLog([]))
    assert r.resolve(640, 400, when=1000.4).element is None
    assert r.effect_attribution_stands(1000.4, until=1000.5) is True
    r = _wayland_effect_resolver(
        FakeEffectLog([_effect("Cherry", "list item", 1000.75, selectable=True)])
    )
    r.resolve(640, 400, when=1000.4)
    assert r.effect_attribution_stands(1000.4, until=None) is True


def _stale_focus_resolver(effects):
    # A field focused BEFORE this press is still reported focused after a click
    # elsewhere; it belongs to the window, so `_belongs` alone cannot reject it.
    session = WaylandFocusSession(focused=FakeElement("entry", "Old Field", pid=77))
    r = DesktopResolver(
        session=session,
        elements=True,
        windows=False,
        macos=False,
        wayland=True,
        effects=effects,
    )
    r._EFFECT_WAIT = 0.0
    return r


def test_wayland_a_causal_effect_beats_a_stale_focus():
    # The D1 regression: the effect log is consulted before focus, so a click
    # that fired an effect is named by what it actually did -- never by a field
    # left focused from an earlier interaction.
    r = _stale_focus_resolver(FakeEffectLog([_effect("Save", "push button", 1000.5)]))
    target = r.resolve(640, 400, when=1000.4)
    assert target.element is not None
    assert (target.element.name, target.element.role) == ("Save", "push button")


def test_wayland_stale_focus_is_only_the_last_resort():
    # With no effect fired, focus is the documented last resort -- a no-effect
    # click can still inherit a stale focused name. Pinned so any future change
    # to that residual is deliberate, not accidental.
    r = _stale_focus_resolver(FakeEffectLog([]))
    target = r.resolve(640, 400, when=1000.4)
    assert target.element is not None and target.element.name == "Old Field"


CLOSED_ITEM = (-2147483648, -2147483648, 233, 25)
"""Where AT-SPI puts a menu item whose popup is not open, as pluma reports it.
The position is `G_MININT` and the size is *kept* -- mate-calc's closed items are
1x1 instead -- which is what made a test on size alone call them all showing."""

MENU_BAR_ENTRY = (20, 10, 40, 20)
TOOLBAR_BUTTON = (100, 190, 300, 40)
NEW_ITEM = (100, 200, 100, 24)
OPEN_ITEM = (100, 230, 100, 24)
RECENT_ENTRY = (100, 260, 100, 24)
# The submenu Recent opens, beside the popup rather than inside it -- which
# is why appending it to the layout widens the rectangle the point test uses.
RECENT_FIRST = (200, 260, 140, 24)
RECENT_SECOND = (200, 290, 140, 24)


@pytest.fixture(autouse=True)
def no_popup_wait(monkeypatch):
    """Do not wait for a popup that these tests have already decided is closed."""
    monkeypatch.setattr(resolver_module, "POPUP_WAIT_SECONDS", 0)


class PopupSession(ElementSession):
    """A File menu whose popup is stacked over a toolbar button, as in pluma.

    The hit test cannot see into the popup, so over the popup it answers for the
    toolbar button beneath -- which is the whole trap. `elements(within=...)`
    does find the popup's items, and they have a rectangle only while it is open.
    """

    def __init__(self, popup_open=True):
        super().__init__(window=FakeWindow(title="Target", pid=77))
        frame = FakeElement("frame", "Target")
        self.popup_open = popup_open
        self.menu = FakeElement("menu", "File", pid=77, parent=frame)
        self.new = FakeElement("menu item", "New", pid=77, parent=self.menu)
        self.opened = FakeElement("menu item", "Open...", pid=77, parent=self.menu)
        # An entry that opens a submenu is a `menu` in GTK3, not a `menu item`.
        self.recent = FakeElement("menu", "Recent", pid=77, parent=self.menu)
        # The submenu's own leaves. They are children of the entry, so they are
        # descendants of the top-level menu too -- but they have no rectangle
        # until the entry is pressed, which is why the layout kept a moment
        # earlier cannot contain them.
        self.draft = FakeElement("menu item", "draft.txt", pid=77, parent=self.recent)
        self.notes = FakeElement("menu item", "notes.txt", pid=77, parent=self.recent)
        self.recent.children = [self.draft, self.notes]
        self.submenu_open = False
        # Whether pressing the entry opens anything. False is a disabled entry.
        self.submenu_opens = True
        self.menu.children = [self.new, self.opened, self.recent]
        self.beneath = FakeElement(
            "button", "Open", pid=77, parent=frame, actions=["click"]
        )
        self.rects = {
            id(self.menu): MENU_BAR_ENTRY,
            id(self.beneath): TOOLBAR_BUTTON,
        }
        self.popup_open = popup_open
        self._place_popup()

    def _place_popup(self):
        for item, rect in (
            (self.new, NEW_ITEM),
            (self.opened, OPEN_ITEM),
            (self.recent, RECENT_ENTRY),
        ):
            self.rects[id(item)] = rect if self.popup_open else CLOSED_ITEM
        for item, rect in ((self.draft, RECENT_FIRST), (self.notes, RECENT_SECOND)):
            placed = self.popup_open and self.submenu_open
            self.rects[id(item)] = rect if placed else CLOSED_ITEM

    def close_popup(self):
        """What choosing an item does: every item loses its rectangle at once."""
        self.popup_open = False
        self.submenu_open = False
        self._place_popup()

    def element_at(self, x, y):
        for element in (self.menu, self.beneath):
            rect = self.rects[id(element)]
            if rect[0] <= x < rect[0] + rect[2] and rect[1] <= y < rect[1] + rect[3]:
                return element
        return None

    def elements(self, within=None, predicate=None, **kwargs):
        if within is self.menu:
            # A subtree search, so the submenu's leaves are in here too -- they
            # simply have no rectangle until it opens.
            found = [*self.menu.children, *self.recent.children]
        elif within is self.recent:
            # Reaching for the submenu's items is the only thing that can see
            # them: the application opens it a moment *after* the press that
            # chose the entry, so it is not placed at the instant that press is
            # drained. Modelled by placing it on this read, which is the poll
            # `_await_popup` makes -- so a resolver that never polls can never
            # find the submenu, and the tests below are not vacuous.
            if self.submenu_opens and not self.submenu_open:
                self.submenu_open = True
                self._place_popup()
            found = list(self.recent.children)
        else:
            return []
        return [item for item in found if predicate is None or predicate(item)]

    def extents(self, element):
        return self.rects[id(element)]


def popup_resolver(**kwargs):
    # Pinned to a non-Windows recording, because the popup handling is Linux's:
    # unpinned, `windows=None` asks the host, and on the Windows CI job every one
    # of these would skip the logic they exist to test.
    return DesktopResolver(session=PopupSession(**kwargs), elements=True, windows=False)


def test_a_click_in_an_open_popup_is_named_for_the_item_not_the_widget_under_it():
    # Found live on MATE: File -> New in pluma was recorded as
    # `gui.button("Open").click()`. The toolbar button is the same process as the
    # window and its rectangle contains the point, which is everything the
    # resolver checks, so a script that opens a file dialog instead of making a
    # document came out clean.
    made = popup_resolver()
    assert made.resolve(30, 20).element.name == "File"
    target = made.resolve(150, 212)
    assert (target.element.role, target.element.name) == ("menu item", "New")
    assert target.element.extents == NEW_ITEM


def test_a_point_between_popup_items_is_a_coordinate_never_what_lies_beneath():
    # Inside the popup and on no item -- a separator. The toolbar button under it
    # contains the point, and is not what was clicked.
    made = popup_resolver()
    made.resolve(30, 20)
    assert made.resolve(150, 227).element is None
    assert made._menu_owner is not None, "the popup is still open"


def test_a_click_outside_the_popup_hit_tests_normally_and_forgets_the_menu():
    made = popup_resolver()
    made.resolve(30, 20)
    target = made.resolve(350, 210)
    assert (target.element.role, target.element.name) == ("button", "Open")
    assert made._menu_owner is None


def test_a_menu_that_is_closed_claims_no_points():
    # Its items report a rectangle at the far corner of the screen, so nothing
    # has to be told that the menu closed.
    made = popup_resolver(popup_open=False)
    made.resolve(30, 20)
    target = made.resolve(150, 212)
    assert (target.element.role, target.element.name) == ("button", "Open")
    assert made._menu_owner is None


def test_a_press_consumed_after_its_popup_closed_is_still_named_for_the_item():
    # The live failure the first version of this shipped with. Choosing an item
    # closes the menu, the recorder handles the press after it happened, and a
    # closed item has no rectangle -- so looking at the popup as it stood named
    # the toolbar button again, in every real recording, while every test that
    # left the popup open passed.
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.close_popup()
    target = made.resolve(150, 212)
    assert (target.element.role, target.element.name) == ("menu item", "New")


def test_a_rest_on_the_menu_entry_consumed_late_does_not_forget_the_popup():
    # The second live failure, in the order events are actually consumed: the
    # press that opens the menu, then the rest the pointer sat in on that entry
    # -- consumed once the popup has already closed again -- then the press that
    # chooses from it. A rest outside the popup dismisses nothing, and finding
    # the same menu entry again must not replace the layout with nothing.
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.close_popup()
    assert made.resolve_hover(30, 20).element.name == "File"
    assert made.resolve(150, 212).element.name == "New"


def test_a_rest_on_another_menu_entry_takes_over_when_its_popup_is_showing():
    # The pointer sliding along the menu bar with a menu open: GTK swaps the
    # popup as it goes, with no press.
    made = popup_resolver(popup_open=False)
    made.resolve_hover(30, 20)
    assert made._menu_owner is None
    made.session.popup_open = True
    made.session._place_popup()
    made.resolve_hover(30, 20)
    assert made._menu_owner is made.session.menu


def test_the_press_that_chose_an_item_uses_the_popup_up():
    # Or a later click on the toolbar button that was underneath, inside the
    # same rectangle, would be answered with a menu item that no longer exists.
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.close_popup()
    assert made.resolve(150, 212).element.name == "New"
    assert made.resolve(150, 212).element.name == "Open"
    assert made._menu_owner is None


def test_a_rest_beside_the_press_does_not_use_the_popup_up():
    # The normalizer resolves the rest the pointer was in when the press arrives,
    # then the press itself, and both after the popup has closed. The rest is not
    # what chose anything.
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.close_popup()
    assert made.resolve_hover(150, 212).element.name == "New"
    assert made.resolve(150, 212).element.name == "New"


def test_a_check_does_not_use_the_popup_up_either():
    made = popup_resolver()
    made.resolve(30, 20)
    made.inspect(150, 212)
    assert made._menu_owner is not None


def test_a_press_on_a_submenu_entry_leaves_the_popup_in_play():
    # It opens more menu rather than choosing anything, so the item picked from
    # it next is still inside the popup this layout describes.
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.close_popup()
    assert made.resolve(150, 272).element.name == "Recent"
    assert made.resolve(150, 212).element.name == "New"


def test_a_submenus_leaf_is_named_for_itself_not_for_what_lay_under_it():
    # The gap measured on Qt and GTK 2026-12-01: an AT-SPI submenu entry is a
    # `menu`, so the press that opened it took the branch that spends nothing
    # and remembers nothing, and the leaf chosen from the submenu was named for
    # whatever the closed submenu had been covering. The parent's own layout
    # cannot contain the leaf: the press being described is the one that opens
    # it, and by the time it is chosen the whole menu has gone.
    made = popup_resolver()
    made.resolve(30, 20)  # press the File menu
    assert made.resolve(150, 272).element.name == "Recent"
    made.session.close_popup()  # choosing the leaf closes it all
    target = made.resolve(260, 272)
    assert (target.element.role, target.element.name) == ("menu item", "draft.txt")
    assert target.element.extents == RECENT_FIRST


def test_the_parents_entries_survive_a_submenu_being_appended():
    # Appended rather than replacing: the pointer can slide back up to the
    # parent menu, and a layout holding only the submenu would name those
    # presses for the widget underneath again.
    made = popup_resolver()
    made.resolve(30, 20)
    made.resolve(150, 272)
    made.session.close_popup()
    assert made.resolve(150, 212).element.name == "New"


def test_a_submenu_that_never_opens_leaves_the_layout_as_it_was():
    # A disabled entry. The wait is paid once and nothing is appended, so the
    # parent's items still answer.
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.submenu_opens = False  # a disabled entry
    assert made.resolve(150, 272).element.name == "Recent"
    made.session.close_popup()
    assert made.resolve(150, 212).element.name == "New"
    assert made.resolve(260, 272).element is None


def test_a_remembered_popup_expires(clock):
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.close_popup()
    clock.advance(resolver_module.POPUP_MEMORY_SECONDS + 1)
    assert made.resolve(150, 212).element.name == "Open"


def test_a_keystroke_inside_an_open_menu_does_not_use_the_popup_up():
    # Only a press dismisses a popup, and a keystroke is not one. Choosing with
    # the keyboard and then the mouse -- File, Down, click New -- is an ordinary
    # way to use a menu, and the arrow key is consumed with the pointer still
    # sitting over the popup: spending the layout there left the choosing click
    # answered by the toolbar button underneath, named and wrong.
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.close_popup()
    made.resolve_keyboard(150, 212)
    assert made._menu_owner is not None, "the menu is still open"
    assert made.resolve(150, 212).element.name == "New"


def test_a_keystroke_outside_an_open_menu_does_not_dismiss_it_either():
    # The same rule on the other side of the popup's rectangle: type-ahead with
    # the pointer left out over the toolbar is still not a press.
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.close_popup()
    made.resolve_keyboard(350, 210)
    assert made._menu_owner is not None, "the menu is still open"
    assert made.resolve(150, 212).element.name == "New"


def test_an_observation_resolve_can_decline_to_spend_the_popup():
    # The door the non-press pointer paths go through: a scroll over a long menu
    # and a typed run's pointer fallback both resolve a point without anything
    # having been pressed there, so they ask not to spend -- the same answer
    # `resolve_hover` gets, from the entry point they already call.
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.close_popup()
    assert made.resolve(150, 212, spend=False).element.name == "New"
    assert made._menu_owner is not None, "the menu is still open"
    assert made.resolve(350, 210, spend=False).element.name == "Open"
    assert made._menu_owner is not None, "a point outside it is no press either"
    assert made.resolve(150, 212).element.name == "New"


def test_a_press_still_spends_the_popup_through_the_same_entry_point():
    # The invariants the non-spending door must not have loosened: a press on an
    # item uses the layout up, and a press outside dismisses the menu.
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.close_popup()
    assert made.resolve(150, 212, spend=True).element.name == "New"
    assert made._menu_owner is None
    made.session.popup_open = True
    made.session._place_popup()
    made.resolve(30, 20)
    made.resolve(350, 210)
    assert made._menu_owner is None


def test_escape_dismisses_the_popup_a_later_click_must_not_be_named_from():
    """The fourth case neither of the first three rules covered.

    A press outside dismisses, a press on an item spends, an observation does
    neither -- and a keystroke was filed under the third, which is right for
    every key that works a menu and wrong for the one that closes it. Escape
    closes a popup in every toolkit, so the layout outlived its popup and a
    click on the toolbar button that was underneath, inside the same
    rectangle and inside `POPUP_MEMORY_SECONDS`, came back named for a menu
    item that no longer existed.
    """
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.close_popup()
    made.popup_dismissed_by("Escape")
    made.resolve_keyboard(150, 212)
    target = made.resolve(150, 212)
    assert (target.element.role, target.element.name) == ("button", "Open")
    assert made._menu_owner is None


def test_escape_that_left_a_parent_menu_open_keeps_the_layout():
    # Escape on an open submenu closes that submenu and leaves the menu it came
    # from on screen, so the dismissal is checked against the popup rather than
    # assumed: the items are still showing, and the click that then chooses from
    # them is consumed once they have closed in their turn.
    made = popup_resolver()
    made.resolve(30, 20)
    made.popup_dismissed_by("Escape")
    assert made._menu_owner is not None, "the menu it came from is still open"
    made.session.close_popup()
    assert made.resolve(150, 212).element.name == "New"


def test_a_key_that_works_a_menu_rather_than_closing_one_dismisses_nothing():
    # The rule the non-spending keystroke exists for, unchanged: File, Down,
    # click New. An arrow key is consumed with the popup already closed under
    # a recorder running behind live input, and it must not be read as a
    # dismissal on that account.
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.close_popup()
    for key in ("Down", "Up", "Home", "a", "Return"):
        made.popup_dismissed_by(key)
    assert made._menu_owner is not None, "the menu is still open"
    assert made.resolve(150, 212).element.name == "New"


def test_a_dismissal_with_no_popup_remembered_is_harmless():
    made = popup_resolver(popup_open=False)
    made.popup_dismissed_by("Escape")
    assert made.resolve(150, 212).element.name == "Open"


def test_a_menu_that_went_stale_mid_read_falls_back_to_what_was_remembered():
    made = popup_resolver()
    made.resolve(30, 20)

    def gone(**kwargs):
        raise RuntimeError("no such object path")

    made.session.elements = gone
    assert made.resolve(150, 212).element.name == "New"


@pytest.mark.parametrize(
    "closed",
    [
        (-2147483648, -2147483648, 233, 25),  # pluma: sentinel position, real size
        (-2147483648, -2147483648, 1, 1),  # mate-calc: sentinel position, 1x1
    ],
)
def test_a_closed_item_is_recognised_by_its_position_not_its_size(closed):
    # Found live by tracing the real recorder: pluma's nine closed File items
    # kept their 233x25, so a size test called them all showing, their bounds
    # came out as the far corner of the screen, and a press inside the popup was
    # taken to be outside it and dismissed the layout it needed.
    made = popup_resolver()
    made.resolve(30, 20)
    made.session.close_popup()
    for item in (made.session.new, made.session.opened, made.session.recent):
        made.session.rects[id(item)] = closed
    assert made.resolve(150, 212).element.name == "New"


def test_a_menu_that_was_never_seen_open_has_nothing_to_remember():
    # Resting the pointer over a menu-bar entry, say: nothing opened.
    made = popup_resolver(popup_open=False)
    made.resolve_hover(30, 20)
    assert made.resolve(150, 212).element.name == "Open"


def test_a_check_recorded_on_a_popup_item_reads_the_item(monkeypatch):
    # The check re-reads what is under the point, so it has to look where the
    # click looked -- or it reports the element "changed between being named and
    # being read" for every check made inside a menu.
    made = popup_resolver()
    made.resolve(30, 20)
    observation = made.inspect(150, 212)
    assert observation.target.element.name == "New"
    assert not any("changed between" in warning for warning in made.warnings)


def test_a_gtk_shaped_menu_on_windows_is_left_to_ui_automation():
    # The Linux route keys on a `menu` opener with its items beneath it, which
    # is not what UI Automation publishes; Windows has its own route, for the
    # shape it does publish -- see `Win32MenuSession` below.
    made = DesktopResolver(session=PopupSession(), elements=True, windows=True)
    made.resolve(30, 20)
    assert made.resolve(150, 212).element.name == "Open"


def test_windows_never_pays_for_a_popup_it_will_not_use(monkeypatch):
    # The lookup was skipped there from the start, but tracking the menu and
    # waiting for its popup was not: every press on a menu would have cost up to
    # POPUP_WAIT_SECONDS and a subtree read over UI Automation, and been thrown
    # away. Nothing about Linux is asked for on Windows.
    monkeypatch.setattr(resolver_module, "POPUP_WAIT_SECONDS", 5)
    session = PopupSession(popup_open=False)
    reads = []
    session.elements = lambda **kwargs: reads.append(kwargs) or []
    made = DesktopResolver(session=session, elements=True, windows=True)
    slept = []
    monkeypatch.setattr(resolver_module.time, "sleep", slept.append)
    made.resolve(30, 20)
    made.resolve_hover(30, 20)
    assert reads == []
    assert slept == []
    assert made._menu_owner is None


def test_a_run_of_moves_in_one_window_looks_the_window_up_once():
    # The cost this removes: pyguitest's X11 hit test lists every window and
    # reads a rectangle for each one, so one lookup per motion event is a window
    # list per motion event. Found live: 572 motions over a 21-second session
    # left the recorder 4.6s behind the hand making it, and the stop key
    # unanswered until the backlog had been worked through.
    session = CountingSession(geometry=(100, 50, 800, 600))
    made = resolver(session)
    targets = [
        made.resolve_window(x, y) for x, y in ((120, 80), (300, 200), (700, 500))
    ]
    assert session.window_lookups == 1
    assert all(target.window is not None for target in targets)
    assert {target.window.geometry for target in targets} == {(100, 50, 800, 600)}


def test_a_moved_origin_is_noticed_at_the_next_refresh(clock):
    # The snapshot the lookup was made with answers motion while it is fresh,
    # rectangle included: re-reading the rectangle per move was itself a live
    # geometry() call, which on KDE's kdotool backend is a subprocess per
    # motion event -- the recorder fell minutes behind the hand making the
    # recording. A window that moved is rendered against an origin at most
    # MOTION_TRUST_SECONDS old, the same bound stacking already accepts, and
    # the next refresh reads where it is now.
    session = CountingSession(geometry=(100, 50, 800, 600))
    made = resolver(session)
    made.resolve_window(300, 200)
    reads = session.geometry_reads
    session._geometry = (250, 50, 800, 600)
    target = made.resolve_window(300, 200)
    # Inside the trust window: the snapshot answers, and no geometry is read.
    assert target.window.geometry == (100, 50, 800, 600)
    assert session.geometry_reads == reads
    clock.advance(resolver_module.MOTION_TRUST_SECONDS)
    target = made.resolve_window(300, 200)
    assert target.window.geometry == (250, 50, 800, 600)


def test_a_move_that_leaves_the_window_looks_it_up_again():
    # Outside the rectangle the cached window no longer covers the point, so the
    # question has to be asked again -- this is the case that keeps a run of
    # moves from being answered by a window it has left.
    session = CountingSession(geometry=(100, 50, 800, 600))
    made = resolver(session)
    made.resolve_window(300, 200)
    made.resolve_window(20, 20)
    assert session.window_lookups == 2


def test_a_window_that_moved_off_the_point_is_looked_up_at_refresh(clock):
    # Once the snapshot expires, the re-read rectangle no longer covers the
    # point and the question is asked of the desktop again: whatever is under
    # the pointer now is the window the coordinate belongs to.
    session = CountingSession(geometry=(100, 50, 800, 600))
    made = resolver(session)
    made.resolve_window(300, 200)
    session._geometry = (0, 0, 40, 40)
    clock.advance(resolver_module.MOTION_TRUST_SECONDS)
    made.resolve_window(300, 200)
    assert session.window_lookups == 2


def test_a_move_on_another_screen_is_looked_up_again():
    # A window on one screen says nothing about a point on another, and the
    # origin a coordinate is rendered against has to come from its own.
    session = CountingSession(geometry=(100, 50, 800, 600))
    made = resolver(session)
    made.resolve_window(300, 200, screen=0)
    made.resolve_window(300, 200, screen=1)
    assert session.window_lookups == 2


def test_a_window_whose_rectangle_cannot_be_read_still_resolves():
    # No rectangle means nothing to check the point against, so the hit test
    # stands in -- the point is attributed to a window with no origin rather
    # than dropped, which is what the generator needs to see to fall back to
    # absolute coordinates.
    session = CountingSession(fail=("geometry",))
    made = resolver(session)
    first = made.resolve_window(300, 200)
    second = made.resolve_window(300, 210)
    assert first.window is not None and second.window is not None
    assert second.window.geometry is None


def test_a_click_leaves_the_moves_after_it_a_warm_answer():
    # A click resolves the window fully anyway; keeping that answer is free, and
    # it means the pointer moving after a click does not pay for a hit test it
    # has just paid for.
    session = CountingSession(geometry=(100, 50, 800, 600))
    made = resolver(session)
    made.resolve(300, 200)
    made.resolve_window(300, 210)
    assert session.window_lookups == 1


def test_a_window_drawn_over_the_last_answer_is_noticed_once_it_expires(clock):
    # A rectangle containing the point does not say the window is the one *under*
    # it: the pointer starts over bare desktop, moves onto an application drawn
    # over it, and every move from there is still inside the desktop's rectangle.
    # Answered on containment alone they were all attributed to the desktop --
    # rendered against its origin, not the application's -- until the pointer left
    # the desktop altogether, which it never does. Found by comparing the moves
    # against what a full lookup answers for the same points.
    made = resolver(desktop_with_an_app_on_it())
    assert made.resolve_window(50, 50).window.title == "Desktop"
    assert made.resolve_window(250, 150).window.title == "Desktop"  # still trusted
    clock.advance(resolver_module.MOTION_TRUST_SECONDS)
    assert made.resolve_window(300, 200).window.title == "App"
    assert made.resolve_window(350, 250).window.title == "App"


def test_a_recent_answer_is_trusted_for_a_fraction_of_a_second_and_no_longer(clock):
    # The bound is what makes the saving honest: a few lookups a second where
    # there were hundreds, and a stacking change noticed within one interval.
    session = CountingSession(geometry=(100, 50, 800, 600))
    made = resolver(session)
    made.resolve_window(300, 200)
    clock.advance(resolver_module.MOTION_TRUST_SECONDS / 2)
    made.resolve_window(310, 200)
    assert session.window_lookups == 1
    clock.advance(resolver_module.MOTION_TRUST_SECONDS / 2)
    made.resolve_window(320, 200)
    assert session.window_lookups == 2


def test_a_move_over_bare_desktop_does_not_sleep_through_a_retry(monkeypatch):
    # A click that finds no window waits and asks again, because a window still
    # animating in is worth waiting for. A pointer move is one of hundreds and
    # the next will ask anyway: sleeping 50ms twice per move over bare desktop
    # is a tenth of a second each, a recorder that cannot keep up with a hand
    # on the one stretch of screen nothing is drawn.
    made = resolver(FakeSession(fail={"window_at", "active_window"}))
    slept = []  # patched after construction; see the bounded-attempts test
    monkeypatch.setattr(resolver_module.time, "sleep", slept.append)
    target = made.resolve_window(7, 8)
    assert slept == []
    assert target.window is None
    assert (target.x, target.y) == (7, 8)


def test_a_click_that_finds_no_window_still_waits_and_retries(monkeypatch):
    # The counterpart to the above, so the patience is not lost from the one
    # caller that has a use for it.
    made = resolver(FakeSession(fail={"window_at", "active_window"}))
    slept = []  # patched after construction; see the bounded-attempts test
    monkeypatch.setattr(resolver_module.time, "sleep", slept.append)
    made.resolve(7, 8)
    assert slept == [0.05, 0.05]


def test_a_miss_is_remembered_for_the_moves_that_follow_it(clock):
    # Bare desktop is where a pointer spends much of its time, and a miss is the
    # expensive answer -- the whole lookup, where a hit at least stops at the
    # first window that covers the point. A hit-only cache did nothing for it.
    session = CountingSession(fail=("window_at", "active_window"))
    made = resolver(session)
    for point in ((7, 8), (9, 8), (11, 9)):
        assert made.resolve_window(*point).window is None
    assert session.window_lookups == 1
    clock.advance(resolver_module.MOTION_TRUST_SECONDS)
    made.resolve_window(13, 9)
    assert session.window_lookups == 2


def test_a_miss_does_not_hide_a_window_from_a_click(clock):
    # Only the motion path reads the remembered answer. A click still resolves
    # the point it was made at, whatever the moves before it found.
    session = desktop_with_an_app_on_it()
    made = resolver(session)
    stack, session.stack = session.stack, []
    assert made.resolve_window(300, 200).window is None
    session.stack = stack
    assert made.resolve(300, 200).window.title == "App"


def test_an_element_with_no_actions_is_described_as_unclickable():
    # KDE's Kickoff menu categories are AT-SPI labels with an empty Action
    # interface -- confirmed live, not a fake session's guess -- and the
    # generator needs to see that to route around Element.click().
    element = FakeElement("label", "Office", pid=77, actions=())
    target = element_resolver(element=element).resolve(130, 130)
    assert target.element.actions == ()
    assert not target.element.clickable


def test_an_element_with_a_click_action_is_described_as_clickable():
    element = FakeElement("push button", "Save", pid=77, actions=("click",))
    target = element_resolver(element=element).resolve(130, 130)
    assert target.element.actions == ("click",)
    assert target.element.clickable


def test_selectable_is_described_from_pyguitest_directly_not_actions():
    # A GTK page tab measured live publishes no Action interface entries at
    # all -- actions=() -- while pyguitest's own Element.selectable still
    # correctly reads True and .select() works, because GTK exposes the
    # Selection interface without naming it as an action. Reading `actions`
    # for this, the way clickable does, would have missed it on that
    # platform entirely.
    element = FakeElement("page tab", "Tree", pid=77, actions=(), selectable=True)
    target = element_resolver(element=element).resolve(130, 130)
    assert target.element.selectable is True


def test_an_expandable_elements_open_state_is_described():
    element = FakeElement("tree item", "Documents", pid=77, expanded=True)
    target = element_resolver(element=element).resolve(130, 130)
    assert target.element.expanded is True
    assert target.element.expandable


def test_an_unexpandable_elements_state_is_described_as_none():
    element = FakeElement("push button", "Save", pid=77)
    target = element_resolver(element=element).resolve(130, 130)
    assert target.element.expanded is None
    assert not target.element.expandable


def test_a_click_in_a_tree_rows_disclosure_gutter_names_the_row():
    # Measured live on GTK3: the triangle that *opens* a row is a single click
    # in the strip left of the cell, and the hit test answers the view for it.
    # Without recovering the row the click has no name, and the generated
    # script keeps a coordinate -- the locator that breaks when the window moves.
    made = disclosure_resolver()
    target = made.resolve(63, 141)
    assert target.element is not None
    assert target.element.name == "Documents"
    assert target.element.role == "table cell"
    assert target.element.extents == (83, 131, 552, 21)
    assert target.element.expandable


def test_a_gutter_click_does_not_warn_that_hit_testing_cannot_be_trusted():
    # The row lies outside the point by design, and `_covers` answers that
    # with a warning about a toolkit whose hit test cannot be trusted. True
    # of a bad answer, and wrong here: nothing was disbelieved, so a note
    # saying so would send a reader after a defect that is not there.
    made = disclosure_resolver()
    made.resolve(63, 141)
    assert not any("cannot be trusted" in note for note in made.warnings)


def test_a_gutter_point_picks_the_row_whose_own_band_holds_it():
    # Both rows share the gutter's x range, so the point's vertical band is
    # what says which row's triangle it is; the second row is not the first.
    made = disclosure_resolver()
    assert made.resolve(63, 164).element.name == "Notes"


def test_a_gutter_point_on_the_line_between_two_rows_is_the_lower_one():
    # Rows tile, so the line one ends on is the first of the next, and the band
    # is read half-open the way `_has_point` reads every rectangle here. An
    # inclusive band holds a point that belongs to the lower row in the upper
    # row too, and this answers with the first match -- the row *above* the
    # triangle that was clicked.
    made = disclosure_resolver()
    assert made.resolve(63, 152).element.name == "Notes"


def test_a_leaf_rows_gutter_is_not_refined_into_a_row():
    # A row that cannot expand has no triangle, so its gutter is just the view.
    made = disclosure_resolver()
    made.session.documents.expandable = False
    target = made.resolve(63, 141)
    assert target.element.name == "Folders"
    assert target.element.role == "tree table"


def test_a_tree_view_whose_rows_cannot_be_read_still_resolves():
    # Listing the view's children is an extra read per press on a tree, so a
    # view that closes mid-read has to leave the answer it would have given.
    made = disclosure_resolver(session_class=UnreadableView)
    target = made.resolve(63, 141)
    assert target.element.name == "Folders"


def test_a_click_on_a_tree_rows_own_cell_body_is_left_alone():
    # The body of the row is inside the cell's rectangle, where a click
    # *selects*: only the gutter is the toggle, so nothing is refined here.
    made = disclosure_resolver()
    made.session.element = made.session.documents
    target = made.resolve(368, 141)
    assert target.element.role == "table cell"
    assert target.element.name == "Documents"


def test_a_press_past_a_gutters_reach_reads_no_children():
    # A press further right than any row could be indented is some cell's own
    # body, and listing the view's children to be told so is a round trip this
    # recorder pays once per press already.
    made = disclosure_resolver(session_class=CountingDisclosureSession)
    made.resolve(500, 141)
    assert made.session.child_reads == 0


def test_a_press_near_a_views_edge_lists_its_children_once():
    made = disclosure_resolver(session_class=CountingDisclosureSession)
    made.resolve(63, 141)
    assert made.session.child_reads == 1


def test_the_ancestry_walks_the_elements_own_parents():
    target = element_resolver().resolve(130, 130)
    assert target.element.path == (("frame", "Target"),)


def test_a_pyguitest_without_element_geometry_degrades_to_coordinates():
    # The capability is the version check too: an older pyguitest declares
    # none, so this must degrade rather than call a method it lacks.
    made = element_resolver(capabilities=("WINDOW_LIST",))
    assert made.resolve(130, 130).element is None
    assert any("ELEMENT_GEOMETRY" in warning for warning in made.warnings)


def test_a_dead_accessible_tree_is_noticed_before_it_is_believed():
    # A reachable bus whose registry is dead answers every question emptily
    # rather than failing, so element resolution would switch on against a
    # tree that can never name anything.
    made = element_resolver(tree_error=RuntimeError("registry is not running"))
    assert made.resolve(130, 130).element is None
    assert any("accessible tree" in warning for warning in made.warnings)


def test_chromium_invisibility_is_noted_when_measured_off(monkeypatch):
    # Chromium/Electron build no accessible tree at all until something
    # announces an AT is running -- element resolution otherwise works, so
    # without this note a click on VS Code or Slack finding no element
    # would read as a resolver bug rather than a known, diagnosable gap.
    # Pinned to X11: `org.a11y.Status.IsEnabled` is a signal on the
    # accessibility bus, so this note is Linux's (see `_atspi`) and asking the
    # host made the assertion depend on where the suite runs.
    monkeypatch.setattr("pyguitest.session.assistive_technology_enabled", lambda: False)
    made = element_resolver(windows=False, macos=False)
    assert made.resolves_elements
    assert any("org.a11y.Status.IsEnabled" in warning for warning in made.warnings)


def test_no_chromium_note_when_measured_on(monkeypatch):
    monkeypatch.setattr("pyguitest.session.assistive_technology_enabled", lambda: True)
    made = element_resolver(windows=False, macos=False)
    assert not any("IsEnabled" in warning for warning in made.warnings)


def test_no_chromium_note_when_it_cannot_be_measured(monkeypatch):
    # None means the question could not be asked (no gdbus, no bus) -- not
    # a reason to warn about a desktop-specific gap that may not apply.
    monkeypatch.setattr("pyguitest.session.assistive_technology_enabled", lambda: None)
    made = element_resolver(windows=False, macos=False)
    assert not any("IsEnabled" in warning for warning in made.warnings)


def test_no_at_bridge_is_noted_even_though_the_tree_answers(monkeypatch):
    """The probe cannot see this one, which is exactly why it needs saying.

    `NO_AT_BRIDGE` stops GTK3 and Qt registering at startup, so an
    application launched from such an environment publishes nothing -- while
    the desktop's own components, which registered long before the variable
    was ever set, keep the tree populated and the probe passing. Found live
    on a MATE session where `--doctor` answered "ready to record, and clicks
    will be named" and a mate-calc launched from that same environment never
    appeared in the tree at all.
    """
    monkeypatch.setenv("NO_AT_BRIDGE", "1")
    made = element_resolver(windows=False, macos=False)
    assert made.resolves_elements
    assert made.bridge_disabled
    assert any("NO_AT_BRIDGE" in warning for warning in made.warnings)


def test_no_bridge_note_when_the_variable_is_unset(monkeypatch):
    monkeypatch.delenv("NO_AT_BRIDGE", raising=False)
    made = element_resolver(windows=False, macos=False)
    assert not made.bridge_disabled
    assert not any("NO_AT_BRIDGE" in warning for warning in made.warnings)


def test_no_bridge_note_when_the_variable_is_switched_off(monkeypatch):
    # "0" is how a shell turns it back off again, and reads as unset here --
    # the toolkits treat it that way too.
    monkeypatch.setenv("NO_AT_BRIDGE", "0")
    made = element_resolver(windows=False, macos=False)
    assert not made.bridge_disabled
    assert not any("NO_AT_BRIDGE" in warning for warning in made.warnings)


def test_no_session_leaves_element_resolution_off_and_says_so():
    made = DesktopResolver(session=None, elements=True)
    assert made.resolve(130, 130).element is None
    assert any("no pyguitest session" in warning for warning in made.warnings)


def test_a_lookup_that_raises_mid_recording_falls_back_to_the_coordinate():
    made = element_resolver(fail=["element_at"])
    target = made.resolve(130, 130)
    assert target.element is None
    assert target.window is not None


def test_an_unreadable_rectangle_leaves_the_element_without_one():
    # The element is still worth naming; only the corroboration checks that
    # need a rectangle are skipped.
    target = element_resolver(fail=["extents"]).resolve(130, 130)
    assert target.element is not None
    assert target.element.extents is None


def test_a_hit_that_bottoms_out_at_the_window_is_not_a_widget():
    # What a toolkit reporting widgets in window coordinates looks like from
    # outside: the frame's own rectangle checks out, every widget inside it
    # claims points elsewhere, so the walk stops at the frame. Clicking that
    # is never the click that was recorded.
    frame = FakeElement("frame", "Recorder Check", pid=77)
    made = element_resolver(element=frame, extents=(100, 50, 310, 263))
    target = made.resolve(130, 130)
    assert target.element is None
    assert target.window is not None
    assert any("bottomed out at the window" in w for w in made.warnings)


# -- inspecting for a check --------------------------------------------------


def test_null_resolver_inspects_to_a_bare_point():
    observed = NullResolver().inspect(5, 6)
    assert (observed.target.x, observed.target.y) == (5, 6)
    assert observed.text is None and observed.checked is None


def test_inspect_reads_the_state_off_the_live_element():
    element = FakeElement(
        "entry", "Filename", pid=77, text="report.txt", checkable=False
    )
    observed = element_resolver(element=element).inspect(130, 130)
    assert observed.target.element.name == "Filename"
    assert observed.text == "report.txt"


def test_inspect_reads_a_checkbox_state():
    element = FakeElement(
        "check box", "Read only", pid=77, checked=True, checkable=True
    )
    observed = element_resolver(element=element).inspect(130, 130)
    assert observed.checked is True and observed.checkable is True


def test_a_tree_that_changed_between_the_two_reads_drops_the_state():
    # The element is named once and read again; a menu closing under the
    # pointer between the two is enough. A reading that cannot be attributed
    # to the element the check named is worse than no reading, because the
    # generated check would then assert some other widget's text.
    made = element_resolver()
    swapped = FakeElement("label", "Something else", pid=77, text="not the same widget")
    named = made.session.element

    answers = [named, swapped]

    def element_at(x, y):
        return answers.pop(0) if answers else swapped

    made.session.element_at = element_at
    observed = made.inspect(130, 130)
    assert observed.text is None
    assert any("changed between" in warning for warning in made.warnings)


def test_a_state_read_that_raises_leaves_the_check_at_showing():
    made = element_resolver()
    made.session.fail.add("element_at")
    observed = made.inspect(130, 130)
    assert observed.text is None and observed.checked is None


# -- reading a field before it is typed into ---------------------------------


class TestWhatAFieldHeldBeforeTheTyping:
    """One read per run of typing, and what it is for.

    `TextInput.prior_text`: whether replacing a field's value is the same act
    as typing into it, which it only is for a field that was empty. Every
    uncertainty answers None rather than an empty string, because "could not
    read" and "held nothing" are the two answers that must not be confused --
    one of them is what makes a whole-value replacement exact.
    """

    def test_it_reads_the_text_the_field_holds(self):
        element = FakeElement("entry", "Body", pid=77, text="Hello")
        made = element_resolver(element=element)
        target = made.resolve(130, 130)
        assert made.element_text(target) == "Hello"

    def test_an_empty_field_reads_as_empty(self):
        element = FakeElement("entry", "Body", pid=77, text="")
        made = element_resolver(element=element)
        target = made.resolve(130, 130)
        assert made.element_text(target) == ""

    def test_a_target_with_no_element_is_no_answer(self):
        made = element_resolver()
        assert made.element_text(Target(x=1, y=2)) is None

    def test_an_element_that_changed_under_the_second_read_is_no_answer(self):
        # The same guard `_state` makes, for the same reason: a reading that
        # cannot be attributed to the element the run was attributed to is
        # worse than no reading, because it decides how the run is rendered.
        made = element_resolver()
        target = made.resolve(130, 130)
        made.session.element_at = lambda x, y: FakeElement(
            "label", "Something else", pid=77, text="not the same widget"
        )
        assert made.element_text(target) is None

    def test_a_read_that_raises_is_no_answer(self):
        made = element_resolver()
        target = made.resolve(130, 130)
        made.session.fail.add("element_at")
        assert made.element_text(target) is None

    def test_a_resolver_with_no_element_half_is_no_answer(self):
        element = FakeElement("entry", "Body", pid=77, text="Hello")
        made = element_resolver(element=element)
        target = made.resolve(130, 130)
        made._resolves_elements = False
        assert made.element_text(target) is None

    def test_a_focus_resolved_target_reads_the_focused_field_not_the_corner(self):
        """A target at its window's origin is focus's coordinate, not a click.

        A focus-resolved target carries the window origin as its point (focus
        has no coordinates of its own), so a same-role, same-name widget
        sitting in that corner must not answer for the field -- least of all
        with the empty string that turns the run into a whole-value
        replacement.
        """
        corner = FakeElement("entry", "Body", pid=77, text="")
        made = element_resolver(element=corner)
        made.session.focused = lambda: FakeElement(
            "entry", "Body", pid=77, text="Hello"
        )
        window = WindowRef(
            title="Target", app_id="probe", pid=77, geometry=(100, 100, 400, 300)
        )
        expected = ElementRef(role="entry", name="Body", pid=77)
        target = Target(x=100, y=100, window=window, element=expected)
        assert made.element_text(target) == "Hello"

    def test_a_same_named_twin_in_another_process_is_no_answer(self):
        # Role and name alone cannot tell the field from another
        # application's twin under an overlapping window -- the same
        # session-scoped-bus problem `_mismatch_reason` documents -- and a
        # twin that reads empty would turn typing into a whole-value
        # `set_text` on a field that holds text.
        twin = FakeElement("entry", "Body", pid=4242, text="")
        made = element_resolver(element=twin)
        made.session.focused = lambda: None
        window = WindowRef(
            title="Target", app_id="probe", pid=77, geometry=(100, 100, 400, 300)
        )
        expected = ElementRef(role="entry", name="Body", pid=77)
        target = Target(x=130, y=130, window=window, element=expected)
        assert made.element_text(target) is None


# -- keyboard focus ----------------------------------------------------------


def _sandboxed_entry():
    """A focused entry as a Flatpak application's bus proxy, pid 77, answers it."""
    frame = FakeElement("frame", "Target", pid=77)
    return FakeElement("entry", "Search", pid=77, parent=frame)


def focus_resolver(focused, windows=None, **kwargs):
    """A resolver whose session reports `focused` and lists `windows`."""
    made = element_resolver(**kwargs)
    made.session.focused = lambda: focused
    made.session.windows = lambda: (
        windows if windows is not None else [made.session.window]
    )
    return made


def test_null_resolver_knows_nothing_about_focus():
    assert NullResolver().focused() is None


def test_focus_names_the_focused_field():
    element = FakeElement("entry", "Search", pid=77)
    target = focus_resolver(element).focused()
    assert target is not None
    assert target.element.name == "Search"
    assert target.window.title == "Target"


def test_a_toplevel_holding_focus_is_read_as_no_answer():
    # GNOME Shell carries FOCUSED on its own window for the whole desktop, so
    # a window role means "this desktop does not publish per-widget focus"
    # rather than "the frame is what you are typing into".
    for role in ("frame", "window", "dialog"):
        assert focus_resolver(FakeElement(role, "Shell", pid=77)).focused() is None


def test_focus_in_a_process_owning_no_window_here_is_refused():
    # The leak that matters most: the accessibility bus is scoped to the login
    # session, `focused()` searches the whole desktop, and unlike a click
    # there is no coordinate to corroborate the answer against. Typing would
    # otherwise be attributed to a widget in the developer's own editor.
    made = focus_resolver(FakeElement("entry", "Elsewhere", pid=4242))
    assert made.focused() is None
    # Worded per platform; `test_platforms.py` is where each wording is pinned.
    assert any("ignored keyboard focus" in warning for warning in made.warnings)
    assert any(foreign_focus_reason() in warning for warning in made.warnings)


def test_focus_on_an_element_with_no_pid_is_refused():
    # Nothing else can tie it to the recorded display.
    made = focus_resolver(FakeElement("entry", "Search", pid=None))
    assert made.focused() is None
    assert any("no process id" in warning for warning in made.warnings)


def test_a_focused_password_field_keeps_its_role_when_it_is_refused_as_a_locator():
    # Whether focus is in a password field and whether that field can be
    # trusted to *name* anything are separate questions. Every refusal here
    # answered the second and threw the first away with it: `None` told the
    # normalizer nothing was known, and a password typed into a field whose
    # window could not be established was written out in clear. A sandboxed
    # application on X11 is the ordinary way to arrive: its accessibility
    # bridge and its window are different processes.
    for pid in (4242, None):
        target = focus_resolver(FakeElement("password text", "", pid=pid)).focused()
        assert target is not None, pid
        assert target.element.role == "password text"
        # Nothing a script could be built from: no name, so it is never taken
        # as the field the text went into, and no window.
        assert not target.element.addressable
        assert target.element.pid is None
        assert target.window is None
        assert "password field" in target.reason


def test_a_refused_password_field_with_a_name_does_not_become_a_locator():
    # The refusal stands. Its name came from a process nothing ties to the
    # recorded display, so it must not reach a generated script either.
    target = focus_resolver(
        FakeElement("password text", "Vault passphrase", pid=4242)
    ).focused()
    assert target.element.name == ""


def test_a_password_field_whose_description_cannot_be_read_is_still_one():
    # The role is read before the description, and a description that raises
    # (an accessible reaped mid-read) loses the locator, not the role.
    class Vanishing(FakeElement):
        @property
        def description(self):
            raise RuntimeError("no such object path")

        @description.setter
        def description(self, value):
            pass

    target = focus_resolver(Vanishing("password text", "", pid=77)).focused()
    assert target is not None
    assert target.element.role == "password text"


def test_an_ordinary_field_refused_as_a_locator_is_still_no_answer():
    # Only the secret survives a refusal. An ordinary field nothing ties to
    # this display says nothing about where the keys are going.
    assert focus_resolver(FakeElement("entry", "Elsewhere", pid=4242)).focused() is None
    assert focus_resolver(FakeElement("entry", "Search", pid=None)).focused() is None


def test_typing_into_a_password_field_no_window_accounts_for_is_withheld():
    # End to end, through the real resolver: the keys below must not reach the
    # generated script.
    from pyguitest_recorder.analyzer import Normalizer
    from pyguitest_recorder.backends.base import RawEvent
    from pyguitest_recorder.generator import generate
    from pyguitest_recorder.model import Recording, TextInput

    made = focus_resolver(FakeElement("password text", "", pid=4242))
    normalizer = Normalizer(resolver=made)
    events = []
    for offset, char in enumerate("hunter2"):
        raw = RawEvent(
            kind="key_press", timestamp=1.0 + offset / 10, keysym=char, text=char
        )
        events.extend(normalizer.feed(raw))
    events.extend(normalizer.flush())
    typed = [event for event in events if isinstance(event, TextInput)]
    assert [event.sensitive for event in typed] == [True]
    assert "hunter2" not in generate(Recording(events=events))


def test_focus_on_a_pidless_window_backend_is_owned_by_ancestry_title():
    # COSMIC's toplevel-info publishes no window pid at
    # all, so ownership-by-process can never match there. The element's own
    # ancestry names the toplevel it descends from -- the same fact
    # `_best_owner` already trusts -- and that title settles ownership instead,
    # so typing on a native-Wayland desktop is attributed rather than dropped.
    frame = FakeElement("frame", "Target", pid=77)
    element = FakeElement("entry", "Search", pid=77, parent=frame)
    windows = [
        FakeWindow(title="Other", pid=None),
        FakeWindow(title="Target", pid=None),
    ]
    # Wayland: pid-less window lists are a compositor trait, and the title
    # match that follows is gated to it (see the mismatching-backend test).
    made = focus_resolver(element, windows=windows, wayland=True)
    target = made.focused()
    assert target is not None
    assert target.element.name == "Search"
    assert target.window.title == "Target"


def test_pidless_title_ownership_ignores_a_trailing_space_on_either_side():
    # The same KDE caption, on the window side this time: `session.windows()`
    # hands over the title as the compositor published it, so the ancestry name
    # and the window title can differ by whitespace alone. Both sides are
    # stripped before they are compared, the way `_path_toplevel` does it.
    frame = FakeElement("frame", "Target", pid=77)
    element = FakeElement("entry", "Search", pid=77, parent=frame)
    windows = [
        FakeWindow(title="Other", pid=None),
        FakeWindow(title="Target ", pid=None),
    ]
    target = focus_resolver(element, windows=windows, wayland=True).focused()
    assert target is not None
    assert target.element.name == "Search"
    assert target.window.title == "Target"


def test_focus_picks_the_right_window_though_its_caption_has_a_trailing_space():
    # `_best_owner`'s own comparison, which decides between the windows of one
    # process: zenity's dialog and its "zenity" window both answer by pid, and a
    # trailing space in the caption sent the answer back to "whichever came
    # first" -- the exact failure that comparison was written to end.
    entry = FakeElement("entry", "Name", pid=77)
    entry.parent = FakeElement("dialog", "Recorder Check", pid=77)
    made = focus_resolver(
        entry,
        windows=[
            FakeWindow(title="zenity", pid=77),
            FakeWindow(title="Recorder Check ", pid=77),
        ],
    )
    assert made.focused().window.title == "Recorder Check"


def test_pidless_title_ownership_is_wayland_only():
    # On a non-Wayland backend a pid-less window list must not let a focused
    # element be owned by title alone: focus is session-wide, and a foreign
    # display's element whose ancestry happens to carry the same title would
    # be wrongly attributed. Title equality says nothing about which display
    # owns it -- only the Wayland compositors that publish no window pid get
    # the title fallback.
    frame = FakeElement("frame", "Target", pid=77)
    element = FakeElement("entry", "Search", pid=77, parent=frame)
    windows = [FakeWindow(title="Target", pid=None)]
    made = focus_resolver(element, windows=windows)  # wayland defaults off
    assert made.focused() is None


def test_pidless_windows_still_respect_the_ignore_list():
    # The ancestry fallback must not undo the recorder's own-terminal
    # exclusion: the element's pid is still known to AT-SPI even when the
    # window backend knows no pids, and an ignored pid stays ignored.
    frame = FakeElement("frame", "Target", pid=77)
    element = FakeElement("entry", "Search", pid=77, parent=frame)
    windows = [FakeWindow(title="Target", pid=None)]
    made = focus_resolver(element, windows=windows, wayland=True)
    made.ignore_pids = {77}
    assert made.focused() is None


def test_a_flatpak_windows_focus_is_owned_by_title(sandbox):
    # The window's pid is the application's, the element's its bus proxy's.
    sandbox(apps={500}, proxies={77})
    target = focus_resolver(
        _sandboxed_entry(), windows=[FakeWindow("Target", pid=500)], wayland=True
    ).focused()
    assert target is not None
    assert target.element.name == "Search"
    assert target.window.pid == 500


@pytest.mark.parametrize(
    "windows",
    [
        pytest.param([FakeWindow("Target", pid=600)], id="not a flatpak"),
        pytest.param([FakeWindow("Other", pid=500)], id="another title"),
        pytest.param(
            [FakeWindow("Target", pid=500), FakeWindow("Target", pid=501)],
            id="two applications sharing it",
        ),
    ],
)
def test_a_flatpak_elements_focus_is_not_guessed_at(sandbox, windows):
    sandbox(apps={500, 501}, proxies={77})
    made = focus_resolver(_sandboxed_entry(), windows=windows, wayland=True)
    assert made.focused() is None


def test_two_flatpak_windows_of_one_application_resolve_by_the_active_one(sandbox):
    # One pid over two windows sharing the caption is still two places the
    # focus could be: the pid set collapses to one entry, so the
    # two-applications refusal never fired and the first title match was
    # taken -- focus in the second window was reported at the first one.
    # The active window splits them: whatever holds the keyboard is in
    # front.
    sandbox(apps={500}, proxies={77})
    first = FakeWindow("Target", pid=500)
    second = FakeWindow("Target", pid=500)
    first.handle, second.handle = "w-1", "w-2"
    made = focus_resolver(_sandboxed_entry(), windows=[first, second], wayland=True)
    made.session.active_window = lambda: second
    described = []
    original = made._describe
    made._describe = lambda window: (described.append(window), original(window))[1]
    assert made.focused() is not None
    assert described == [second]


def test_two_flatpak_windows_unresolved_by_the_active_one_name_neither(sandbox):
    # The same rule the process check applies, per window: where the active
    # window does not name one of the two either, neither is taken.
    sandbox(apps={500}, proxies={77})
    first = FakeWindow("Target", pid=500)
    second = FakeWindow("Target", pid=500)
    first.handle, second.handle = "w-1", "w-2"
    elsewhere = FakeWindow("Other", pid=42)
    elsewhere.handle = "w-3"
    made = focus_resolver(_sandboxed_entry(), windows=[first, second], wayland=True)
    made.session.active_window = lambda: elsewhere
    assert made.focused() is None


def test_a_window_paired_with_one_proxy_is_not_matched_to_another(sandbox):
    sandbox(apps={500}, proxies={77, 88})
    made = focus_resolver(
        _sandboxed_entry(), windows=[FakeWindow("Target", pid=500)], wayland=True
    )
    made._bus_pid_of[500] = 88
    assert made.focused() is None


def test_an_ordinary_process_is_not_matched_to_a_flatpak_window(sandbox):
    # Only a bus proxy publishes for somebody else.
    sandbox(apps={500}, proxies=())
    made = focus_resolver(
        _sandboxed_entry(), windows=[FakeWindow("Target", pid=500)], wayland=True
    )
    assert made.focused() is None


def test_an_ignored_flatpak_terminal_stays_ignored(sandbox):
    # The recorder's own terminal is ignored by the window's pid, which its
    # elements never carry.
    sandbox(apps={500}, proxies={77})
    made = focus_resolver(
        _sandboxed_entry(), windows=[FakeWindow("Target", pid=500)], wayland=True
    )
    made.ignore_pids = {500}
    assert made.focused() is None


def test_no_focus_at_all_is_not_a_failure():
    assert focus_resolver(None).focused() is None


def test_a_focus_read_that_keeps_failing_is_not_no_focus():
    # None would say nothing is known against the field, and a password typed
    # into it would be written down.
    made = element_resolver()

    def boom():
        raise RuntimeError("the tree went stale")

    made.session.focused = boom
    with pytest.raises(_FocusUnreadable):
        made.focused()


def test_an_application_that_does_not_answer_is_not_asked_about_twice():
    # Seen live: a password typed into an application that was hung and then
    # exited. By a second ask the focus is in something else entirely, and the
    # password was put down as text for the field typed into before it.
    made = focus_resolver(FakeElement("entry", "Search", pid=77))
    after = made.session.focused()
    answers = iter([PyGUITestError("the application did not answer"), after])

    def focused():
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    made.session.focused = focused
    with pytest.raises(_FocusUnreadable):
        made.focused()
    assert next(answers) is after


def test_a_desktop_that_never_answers_for_focus_is_no_focus():
    # Withholding here would withhold every run of every recording on it.
    made = element_resolver()

    def refused():
        raise CapabilityUnsupported(Capability.ELEMENT_TREE, "fake")

    made.session.focused = refused
    assert made.focused() is None


class _ElementReapedBetweenFocusAndRole:
    """An element that `session.focused()` could still return, but is gone.

    `.role` raises the way dogtail does for an accessible the bus has
    already dropped (a real GLib.GError there, stood in for here so this
    test needs no gi dependency).
    """

    @property
    def role(self):
        raise RuntimeError("atspi_error: No such object path '/org/a11y/x' (1)")


def test_an_element_reaped_between_focus_and_its_role_is_read_again():
    # `session.focused()` and `.role` are two separate live bus reads, not
    # one atomic snapshot -- a menu closing (Escape, most often) between them
    # is enough to make the second one ask about an accessible already gone.
    # Seen live: recording stopped with Escape, Escape and the whole process
    # crashed on this exact GError, losing the recording -- not caught by
    # the try/except around `session.focused()` alone, since that call had
    # already returned successfully. By the second ask the menu is gone and
    # the bus names what has focus now.
    made = focus_resolver(FakeElement("password text", "", pid=77))
    answers = iter([_ElementReapedBetweenFocusAndRole(), made.session.focused()])
    made.session.focused = lambda: next(answers)
    assert made.focused().element.role == "password text"

    made.session.focused = lambda: _ElementReapedBetweenFocusAndRole()
    with pytest.raises(_FocusUnreadable):
        made.focused()


def test_focus_is_not_asked_when_element_resolution_is_off():
    made = element_resolver(capabilities=("WINDOW_LIST",))
    made.session.focused = lambda: FakeElement("entry", "Search", pid=77)
    assert made.focused() is None


def test_focus_picks_the_window_the_element_actually_descends_from():
    # A process commonly owns more than one window, and taking the first is
    # how a recording announces a window nothing was ever done in. Seen live:
    # zenity owns both its dialog and a window called "zenity", and typing
    # into the dialog generated wait_for_window("zenity").
    entry = FakeElement("entry", "Name", pid=77)
    entry.parent = FakeElement("dialog", "Recorder Check", pid=77)
    made = focus_resolver(
        entry,
        windows=[
            FakeWindow(title="zenity", pid=77),
            FakeWindow(title="Recorder Check", pid=77),
        ],
    )
    target = made.focused()
    assert target.window.title == "Recorder Check"


def test_focus_falls_back_to_the_first_window_when_ancestry_says_nothing():
    entry = FakeElement("entry", "Name", pid=77)
    made = focus_resolver(
        entry,
        windows=[FakeWindow(title="Only", pid=77), FakeWindow(title="Other", pid=77)],
    )
    assert made.focused().window.title == "Only"


# -- a title that drifts while the recording is being made -------------------


class Handled(FakeWindow):
    """A window whose identity is its handle, as pyguitest's own Window is."""

    def __init__(self, handle, **kwargs):
        super().__init__(**kwargs)
        self.handle = handle

    def __eq__(self, other):
        return isinstance(other, Handled) and self.handle == other.handle

    def __hash__(self):
        return hash(self.handle)


def test_a_drifting_title_stays_one_window():
    # The bug the first recording of a real application found: a text editor
    # renamed itself on every keystroke, each title looked like a new window,
    # and the script waited for four windows that were always one.
    session = FakeSession(window=Handled(1, title="New Document - Editor"))
    made = resolver(session)
    first = made.resolve(1, 2)
    session.window = Handled(1, title="Hello - Editor")
    second = made.resolve(1, 2)
    session.window = Handled(1, title="Hello There - Editor")
    third = made.resolve(1, 2)

    titles = {t.window.title for t in (first, second, third)}
    assert titles == {"New Document - Editor"}
    assert third.window.title_stable is False
    assert any("renamed itself" in w for w in made.warnings)
    # One note per window, not one per title: an editor retitling on
    # every keystroke put eight near-identical notes in one header.
    assert sum("renamed itself" in w for w in made.warnings) == 1


def test_an_element_read_after_a_rename_says_what_its_window_was_called(monkeypatch):
    # The click renames the window, and the element is read once it has: the
    # script then waited for the new title before making the click.
    clock = [10.0]
    monkeypatch.setattr(resolver_module, "_now", lambda: clock[0])
    session = FakeSession(window=Handled(1, title="Untitled"))
    made = resolver(session)
    made.resolve(1, 2)
    clock[0] = 20.0
    session.window = Handled(1, title="Saved")
    made.resolve(1, 2)
    inside = ElementRef(
        role="push button", name="Save", pid=1234, path=(("frame", "Saved"),)
    )
    assert made.former_titles(inside, 15.0) == ("Untitled",)
    # Pressed once the new title had been seen: that is the name to wait for.
    assert made.former_titles(inside, 21.0) == ()
    # Named for the title it always had.
    before = replace(inside, path=(("frame", "Untitled"),))
    assert made.former_titles(before, 15.0) == ()


def test_a_rename_between_the_two_reads_is_not_another_window():
    made = leak_resolver(element_pid=77, window_pid=77, path=(("frame", "Saved"),))
    made.session.window.title = "Untitled"
    shown = made.session.window

    def windows():
        shown.title = "Saved"
        return [shown]

    made.session.windows = windows
    assert made.resolve(100, 100).element is not None
    assert made.warnings == [] or "renamed itself" in made.warnings[0]


def test_a_recycled_handle_is_a_new_window_not_a_rename():
    # pyguitest's own Window contract: a handle names one window only for
    # that window's lifetime, and both X resource ids and Hyprland's heap
    # addresses genuinely come back. Close an app and relaunch it during a
    # recording and the new window can take the old handle: served from the
    # identity cache, it got the dead window's pinned title, a bogus
    # "renamed itself" warning, an unstable marking -- and every click was
    # recorded under a title the window never had, so the generated
    # wait_for_window matched nothing at replay. A changed pid starts the
    # identity over.
    session = FakeSession(window=Handled(1, title="Old - Editor", pid=100))
    made = resolver(session)
    first = made.resolve(1, 2)
    assert first.window.title == "Old - Editor"
    session.window = Handled(1, title="New - Viewer", pid=200)
    second = made.resolve(1, 2)
    assert second.window.title == "New - Viewer"
    assert second.window.title_stable is True
    assert not any("renamed itself" in w for w in made.warnings)


def test_without_a_pid_a_recycled_handle_stays_undetectable():
    # No evidence, no verdict: where the backend publishes no pid
    # (COSMIC) a changed title on the same handle still reads as a rename,
    # which is the old behaviour and the honest one.
    session = FakeSession(window=Handled(1, title="Old - Editor", pid=None))
    made = resolver(session)
    made.resolve(1, 2)
    session.window = Handled(1, title="New - Viewer", pid=None)
    second = made.resolve(1, 2)
    assert second.window.title == "Old - Editor"


def test_the_first_title_is_the_one_kept():
    # Replay starts from the same state and follows the same sequence, so the
    # title the window had when the recording first touched it is the one the
    # script will find.
    session = FakeSession(window=Handled(7, title="Untitled"))
    made = resolver(session)
    made.resolve(1, 2)
    session.window = Handled(7, title="Report.odt")
    assert made.resolve(1, 2).window.title == "Untitled"


def test_two_different_windows_keep_their_own_titles():
    session = FakeSession(window=Handled(1, title="First"))
    made = resolver(session)
    assert made.resolve(1, 2).window.title == "First"
    session.window = Handled(2, title="Second")
    assert made.resolve(1, 2).window.title == "Second"


def test_a_steady_title_is_still_stable():
    session = FakeSession(window=Handled(1, title="Steady"))
    made = resolver(session)
    made.resolve(1, 2)
    assert made.resolve(3, 4).window.title_stable is True


def test_an_app_id_seen_later_is_adopted():
    # Some backends fill app_id in only once the window is fully mapped.
    session = FakeSession(window=Handled(1, title="App", app_id=""))
    made = resolver(session)
    made.resolve(1, 2)
    session.window = Handled(1, title="App", app_id="org.example.App")
    assert made.resolve(1, 2).window.app_id == "org.example.App"


class TestPlatformWordingInNotes:
    """The notes a recording carries must describe the platform it was made on.

    These strings end up in the generated script's own footer, where a Windows
    reader told about "the recorded display" and "one X display" is being sent
    after machinery their desktop does not have.
    """

    def test_windows_notes_name_no_display(self, monkeypatch):
        import pyguitest_recorder.platforms as platforms
        from pyguitest_recorder.windows import resolver as resolver_module

        monkeypatch.setattr(platforms.sys, "platform", "win32")
        phrase = resolver_module._scope_phrase()
        assert "display" not in phrase
        assert phrase == "in this recording"

    def test_other_platforms_keep_the_recorded_display(self, monkeypatch):
        import pyguitest_recorder.platforms as platforms
        from pyguitest_recorder.windows import resolver as resolver_module

        monkeypatch.setattr(platforms.sys, "platform", "linux")
        assert resolver_module._scope_phrase() == "on the recorded display"

    def test_the_recording_can_overrule_the_host(self, monkeypatch):
        # Backend = "xrecord" on a Windows machine records X clients, so the
        # recording is of a display even though the process is a Windows one
        # -- see DesktopResolver.windows.
        import pyguitest_recorder.platforms as platforms
        from pyguitest_recorder.windows import resolver as resolver_module

        monkeypatch.setattr(platforms.sys, "platform", "win32")
        assert resolver_module._scope_phrase(False) == "on the recorded display"

    def test_macos_notes_name_no_display_either(self, monkeypatch):
        # The second half of the same fix: `AXUIElementCopyElementAtPosition`
        # and `CGWindowList` answer about the machine's own desktop, with no X
        # server in the question, so "the recorded display" sent a Mac reader
        # after machinery their machine does not have.
        import pyguitest_recorder.platforms as platforms
        from pyguitest_recorder.windows import resolver as resolver_module

        monkeypatch.setattr(platforms.sys, "platform", "darwin")
        phrase = resolver_module._scope_phrase()
        assert "display" not in phrase
        assert phrase == "in this recording"

    def test_an_xquartz_recording_on_a_mac_keeps_the_display(self, monkeypatch):
        # The other way round, and the reason this asks the backend rather than
        # the host: `xrecord` on a Mac captures the X clients drawn into
        # XQuartz, which is a recording of a display like any other.
        import pyguitest_recorder.platforms as platforms
        from pyguitest_recorder.windows import resolver as resolver_module

        monkeypatch.setattr(platforms.sys, "platform", "darwin")
        assert resolver_module._scope_phrase(False, False) == "on the recorded display"
        assert resolver_module._scope_phrase(False, True) == "in this recording"


class TestTheUwpProcessSplit:
    """A Store app's window and its widgets are owned by different processes.

    Windows hosts every UWP toplevel in an `ApplicationFrameWindow` belonging
    to `ApplicationFrameHost.exe`, while the widgets inside belong to the
    application -- which pyguitest documents on `WINDOW_PID`. Treating that
    mismatch as evidence of another session, which is what it means on Linux,
    rejected every widget in the app.

    Measured on a real Calculator recording: window pid 8824 (the host),
    buttons pid 16672, and the only element that survived was `Close
    Calculator` on the frame's own title bar, which the host does own. The
    frame *class* is what a recording can check that against, since
    `Window.app_id` carries the window class on this platform.

    The other half of the same rule is that a mismatch with nothing behind it
    is refused: `_fits` answers True wherever it cannot tell, and on a scaled
    screen -- the ordinary case on Windows -- that is every element from every
    other process on the machine.
    """

    def test_a_uwp_widget_is_kept_on_windows(self, monkeypatch):
        import pyguitest_recorder.platforms as platforms

        monkeypatch.setattr(platforms.sys, "platform", "win32")
        target = leak_resolver(
            element_pid=16672, window_pid=8824, window_app_id="ApplicationFrameWindow"
        ).resolve(100, 100)
        assert target.element is not None
        assert target.element.name == "Save"

    def test_the_frame_class_is_matched_without_regard_to_case(self, monkeypatch):
        # Window classes are compared case-insensitively, and this string is
        # whatever the backend quoted out of `GetClassNameW`.
        import pyguitest_recorder.platforms as platforms

        monkeypatch.setattr(platforms.sys, "platform", "win32")
        target = leak_resolver(
            element_pid=16672, window_pid=8824, window_app_id="applicationframewindow"
        ).resolve(100, 100)
        assert target.element is not None

    def test_an_unexplained_mismatch_is_refused_on_windows(self, monkeypatch):
        # No frame host, and no rectangle on either side for the geometry to
        # corroborate it with: this used to be kept as soon as the geometry
        # stopped talking.
        import pyguitest_recorder.platforms as platforms

        monkeypatch.setattr(platforms.sys, "platform", "win32")
        made = leak_resolver(element_pid=16672, window_pid=8824)
        assert made.resolve(100, 100).element is None
        assert any("ApplicationFrameWindow" in w for w in made.warnings)

    def test_a_scaled_screen_no_longer_excuses_an_unexplained_mismatch(
        self, monkeypatch
    ):
        # 125%/150% displays are the ordinary case on Windows, and there the
        # units are not agreed well enough to compare at all -- which is
        # exactly why "cannot tell" stopped being enough for a pid that
        # disagrees.
        import pyguitest_recorder.platforms as platforms

        monkeypatch.setattr(platforms.sys, "platform", "win32")
        made = leak_resolver(element_pid=16672, window_pid=8824)
        made._scaled = True
        made._element = lambda x, y: ElementRef(
            role="push button", name="Save", pid=16672, extents=(95, 95, 10, 10)
        )
        assert made.resolve(100, 100).element is None

    def test_geometry_that_corroborates_keeps_the_mismatch(self, monkeypatch):
        # The other side of the same rule: an element whose own rectangle is
        # inside the window has corroborated itself, which is the evidence
        # this already accepted wherever a pid was missing outright.
        import pyguitest_recorder.platforms as platforms

        monkeypatch.setattr(platforms.sys, "platform", "win32")
        made = leak_resolver(element_pid=16672, window_pid=8824)
        made._element = lambda x, y: ElementRef(
            role="push button", name="Save", pid=16672, extents=(95, 95, 10, 10)
        )
        assert made.resolve(100, 100).element is not None

    def test_an_x11_recording_on_a_windows_host_still_refuses_the_mismatch(
        self, monkeypatch
    ):
        # `backend = "xrecord"` on a Windows machine records X clients through
        # Xming/VcXsrv/WSLg: the host answers Windows, the recording is X11's,
        # and `Recorder` hands the resolver that answer. A frame class means
        # nothing to a desktop with no `ApplicationFrameHost` on it.
        import pyguitest_recorder.platforms as platforms

        monkeypatch.setattr(platforms.sys, "platform", "win32")
        made = leak_resolver(
            element_pid=16672,
            window_pid=8824,
            window_app_id="ApplicationFrameWindow",
            windows=False,
        )
        assert made.resolve(100, 100).element is None

    def test_the_same_mismatch_is_still_refused_off_windows(self, monkeypatch):
        # On Linux it means exactly what it always meant: the accessibility
        # bus answering about another login session.
        import pyguitest_recorder.platforms as platforms

        monkeypatch.setattr(platforms.sys, "platform", "linux")
        made = leak_resolver(element_pid=16672, window_pid=8824)
        assert made.resolve(100, 100).element is None
        assert any("pid 16672" in warning for warning in made.warnings)

    def test_windows_still_rejects_an_element_that_cannot_fit(self, monkeypatch):
        # The pid stops being evidence there; geometry takes over, and an
        # element bigger than the window it is supposedly inside is still
        # describing a different screen.
        import pyguitest_recorder.platforms as platforms

        monkeypatch.setattr(platforms.sys, "platform", "win32")
        session = FakeSession(window=FakeWindow(title="Target", pid=8824))
        made = DesktopResolver(session=session, elements=False)
        made._resolves_elements = True
        made._element = lambda x, y: ElementRef(
            role="push button", name="Save", pid=16672, extents=(0, 0, 9999, 9999)
        )
        assert made.resolve(100, 100).element is None


class TestProcessAncestry:
    """Finding the terminal the recorder is being driven from.

    `ps` does not exist on Windows, so the Unix reader raised
    FileNotFoundError, was swallowed, and left the ancestry empty -- silently
    turning off the terminal exclusion it exists for. A real Windows recording
    then waited for a window titled after the recording command itself, a
    title that only exists while recording and can never match on replay.
    """

    def test_the_chain_is_walked_nearest_first(self):
        from pyguitest_recorder.windows.resolver import _walk_parents

        me = os.getpid()
        chain = _walk_parents({me: 100, 100: 200, 200: 300, 300: 0}, limit=8)
        assert chain == [100, 200, 300]

    def test_the_limit_is_honoured(self):
        from pyguitest_recorder.windows.resolver import _walk_parents

        me = os.getpid()
        parents = {me: 1000}
        parents.update({n: n + 1 for n in range(1000, 1020)})
        assert len(_walk_parents(parents, limit=3)) == 3

    def test_a_cycle_cannot_hang_the_walk(self):
        # A process table read while processes are exiting can hand back a
        # cycle, and a reused pid can point back down its own chain.
        from pyguitest_recorder.windows.resolver import _walk_parents

        me = os.getpid()
        chain = _walk_parents({me: 100, 100: 200, 200: 100}, limit=8)
        assert chain == [100, 200]

    def test_windows_does_not_shell_out_to_ps(self, monkeypatch):
        import pyguitest_recorder.platforms as platforms
        from pyguitest_recorder.windows import resolver as resolver_module

        monkeypatch.setattr(platforms.sys, "platform", "win32")

        def _explode(*args, **kwargs):
            raise AssertionError("ps was called on Windows")

        monkeypatch.setattr(resolver_module.subprocess, "run", _explode)
        monkeypatch.setattr(
            resolver_module, "_parent_pids_windows", lambda: {os.getpid(): 4242}
        )
        assert resolver_module._ancestor_pids() == [4242]


def test_a_recovered_popup_owner_has_to_be_a_control_that_opens_one():
    # Walking up from an item in a menu the resolver never saw open passes the
    # `menu` and stops at the menu bar -- which names nothing the user pressed.
    # The item stays the answer, rather than the bar being made its owner.
    bar = FakeElement("menu bar", "")
    menu = FakeElement("menu", "File", parent=bar)
    item = FakeElement("menu item", "New", parent=menu)
    made = popup_resolver()
    assert made._revealed_popup_owner(item) is None
    assert made._menu_owner is None


def test_a_combo_box_is_recovered_as_its_popups_owner():
    combo = FakeElement("combo box", "Size")
    popup = FakeElement("menu", "", parent=combo)
    item = FakeElement("menu item", "Alpha", parent=popup)
    made = popup_resolver()
    assert made._revealed_popup_owner(item) is combo
    assert made._menu_owner is combo


def test_a_listview_cells_bare_text_is_recovered_as_its_row():
    # Measured live: a SysListView32 row in report view publishes both the row
    # itself (a real `invoke`/`select`) and, hit-tested more precisely, the
    # cell's own text -- whose only action is the universal MSAA-bridge
    # fallback `uia.py`'s `_CLICK_IS_AN_EXPAND` was written for. Recorded
    # as-is, the click had no working route: `gui.element(role=Role.TEXT,
    # name="Gamma").click()` raised the same `(-2146233079, ...)` HRESULT the
    # combo box bug did, on a plain native control with no .NET in it anywhere.
    # pid matches `FakeWindow`'s default and the point matches
    # `ElementSession`'s default extents -- both are what `_belongs`/`_covers`
    # need to keep the element rather than dropping it before this is ever
    # reached.
    row = FakeElement(
        "list item",
        "Gamma",
        pid=1234,
        actions=("do default action", "invoke", "select"),
    )
    text = FakeElement(
        "text", "Gamma", pid=1234, parent=row, actions=("do default action",)
    )
    made = DesktopResolver(session=ElementSession(element=text), windows=True)
    assert made.resolve(140, 130).element.role == "list item"


def test_a_text_leaf_with_a_real_action_of_its_own_is_not_second_guessed():
    # The signature is structural -- role "text" and *only* the bogus action --
    # so a text element that genuinely offers something real is left alone.
    row = FakeElement("list item", "Gamma", pid=1234)
    text = FakeElement(
        "text",
        "Gamma",
        pid=1234,
        parent=row,
        actions=("do default action", "invoke"),
    )
    made = DesktopResolver(session=ElementSession(element=text), windows=True)
    assert made.resolve(140, 130).element.role == "text"


def test_a_bare_text_leaf_with_no_list_item_parent_is_left_alone():
    # Deliberately as narrow as `_CLICK_IS_AN_EXPAND`: only the one shape that
    # has been measured recovers, not a general "find something clickable"
    # walk that would also decide the answer for roles nobody has checked.
    group = FakeElement("group", "", pid=1234)
    text = FakeElement(
        "text", "Gamma", pid=1234, parent=group, actions=("do default action",)
    )
    made = DesktopResolver(session=ElementSession(element=text), windows=True)
    assert made.resolve(140, 130).element.role == "text"


def _leaf_in(parent, role="label"):
    """A press on the text UI Automation publishes inside `parent`, resolved."""
    text = FakeElement(
        role, "Alpha", pid=1234, parent=parent, actions=("do default action",)
    )
    made = DesktopResolver(session=ElementSession(element=text), windows=True)
    return made.resolve(140, 130).element


@pytest.mark.parametrize(
    ("role", "action"),
    [
        ("list item", "select"),
        ("check box", "toggle"),
        ("radio button", "select"),
        ("page tab", "select"),
        ("tree item", "select"),
        ("menu item", "invoke"),
        ("combo box", "expand"),
    ],
)
def test_a_controls_own_caption_is_recorded_as_the_control(role, action):
    # Measured on Windows 10: WPF and modern WinForms publish each of these
    # captions as a `label` inside the control, and the hit test answers it.
    control = FakeElement(
        role, "Alpha", pid=1234, actions=("do default action", action)
    )
    assert _leaf_in(control).role == role


def test_a_list_items_cell_need_not_carry_its_name():
    row = FakeElement("list item", "Row one", pid=1234, actions=("select",))
    assert _leaf_in(row).name == "Row one"


@pytest.mark.parametrize(
    ("name", "actions"),
    [
        # A window or a group header that only shares the name.
        ("Alpha", ("do default action",)),
        # A control the text is inside of without being its caption.
        ("Other", ("do default action", "toggle")),
        ("", ("do default action", "toggle")),
    ],
)
def test_a_label_that_is_not_a_caption_stays_a_label(name, actions):
    parent = FakeElement("panel", name, pid=1234, actions=actions)
    assert _leaf_in(parent).role == "label"


def test_a_nameless_label_in_a_nameless_control_stays_a_label():
    control = FakeElement("panel", "", pid=1234, actions=("toggle",))
    text = FakeElement(
        "label", "", pid=1234, parent=control, actions=("do default action",)
    )
    made = DesktopResolver(session=ElementSession(element=text), windows=True)
    assert made.resolve(140, 130).element.role == "label"


class DropDownSession(ElementSession):
    """A combo box on Windows whose open list covers it, as Qt draws one."""

    def __init__(self, between=("list",)):
        super().__init__()
        self.box = FakeElement("combo box", "Plan", pid=1234)
        inside = self.box
        for role in between:
            inside = FakeElement(role, "", pid=1234, parent=inside)
        self.free = FakeElement("list item", "Free", pid=1234, parent=inside)
        self.pro = FakeElement("list item", "Pro", pid=1234, parent=inside)
        self.other = FakeElement("push button", "Save", pid=1234)
        self.rects = {
            self.box: (120, 120, 60, 24),
            self.free: (120, 124, 90, 24),
            self.pro: (120, 148, 90, 24),
            self.other: (300, 120, 60, 24),
        }
        self.element = self.free

    def extents(self, element):
        return self.rects.get(element)

    def press(self, made, element, x=140, y=130):
        """The name a press answered with `element` is recorded under."""
        self.element = element
        return made.resolve(x, y).element.name


@pytest.fixture
def drop_down():
    session = DropDownSession()
    return session, DesktopResolver(session=session, windows=True)


@pytest.mark.parametrize("between", [(), ("list",), ("list", "group")])
def test_the_press_that_opens_a_combo_box_names_the_box(between):
    # Measured on Windows 10: consumed after Qt or WPF has opened the list, the
    # press on the box answers the item now lying over it.
    session = DropDownSession(between)
    made = DesktopResolver(session=session, windows=True)
    assert session.press(made, session.free) == "Plan"


def test_the_press_after_it_is_the_choice(drop_down):
    session, made = drop_down
    assert session.press(made, session.free) == "Plan"
    assert session.press(made, session.free) == "Free"
    # The list has closed, so the next press opens it again.
    assert session.press(made, session.free) == "Plan"


def test_an_item_outside_the_box_is_always_a_choice(drop_down):
    session, made = drop_down
    assert session.press(made, session.pro, 140, 160) == "Pro"
    session.press(made, session.free)
    assert session.press(made, session.pro, 140, 160) == "Pro"
    assert session.press(made, session.free) == "Plan"


def test_a_press_answered_with_the_box_itself_opens_it_too(drop_down):
    session, made = drop_down
    assert session.press(made, session.box) == "Plan"
    assert session.press(made, session.free) == "Free"


def test_a_second_press_on_the_box_closes_it(drop_down):
    session, made = drop_down
    session.press(made, session.box)
    session.press(made, session.box)
    assert session.press(made, session.free) == "Plan"


def test_a_press_elsewhere_closes_the_list(drop_down):
    session, made = drop_down
    session.press(made, session.free)
    assert session.press(made, session.other, 310, 130) == "Save"
    assert session.press(made, session.free) == "Plan"


def test_another_combo_box_is_not_the_one_that_is_open(drop_down):
    # Another box sits somewhere else: two combo boxes never share screen
    # space, so disjoint rectangles are what "another" looks like.
    session, made = drop_down
    session.press(made, session.free)
    session.rects[session.box] = (120, 300, 60, 24)
    assert session.press(made, session.free, 140, 310) == "Plan"


def test_a_box_whose_rectangle_shifted_is_still_the_one_that_is_open(drop_down):
    # The extents are re-read live at each press, and WPF slides its list
    # over the box for a tenth of a second while relayout and DPI rounding
    # nudge rectangles by pixels -- exact tuple equality renamed the user's
    # choice to a second click on the box, and the selection vanished from a
    # script that exited 0. Overlap is what says it is the same box.
    session, made = drop_down
    session.press(made, session.free)
    session.rects[session.box] = (121, 118, 60, 26)
    assert session.press(made, session.free) == "Free"


@pytest.mark.parametrize(
    ("key", "named"),
    [
        ("Escape", "Plan"),
        ("Return", "Plan"),
        ("KP_Enter", "Plan"),
        ("Tab", "Plan"),
        ("Down", "Free"),
    ],
)
def test_a_key_that_closes_the_list_is_remembered(drop_down, key, named):
    session, made = drop_down
    session.press(made, session.free)
    made.popup_dismissed_by(key)
    assert session.press(made, session.free) == named


def test_a_list_opened_with_a_key_is_chosen_from(drop_down):
    # F4 or Alt+Down, then the mouse on the item lying over the box.
    session, made = drop_down
    made.drop_down_toggled()
    assert session.press(made, session.free) == "Free"
    assert session.press(made, session.free) == "Plan"


def test_the_same_key_somewhere_else_opens_no_list(drop_down):
    session, made = drop_down
    entry = FakeElement("entry", "", pid=1234, parent=session.box)
    for focused, named in (
        (session.other, "Plan"),
        (session.box, "Free"),
        (entry, "Free"),
        # focused() answering None is a readable answer -- nothing has
        # focus -- and nothing unfocused can be the box a toggle key just
        # opened. Arming on it (as this once did) invented choices: the
        # next press on any combo box whose list covers it read as a pick.
        (None, "Plan"),
    ):
        session.focused = lambda focused=focused: focused
        made._open_drop_down = None
        made.drop_down_toggled()
        assert session.press(made, session.free) == named


def test_an_unreadable_focus_still_arms_the_toggle(drop_down):
    # A failed read says nothing either way, and losing a real key-opened
    # choice to a transient read failure is the worse error -- so only this
    # case keeps the match-anything sentinel.
    session, made = drop_down

    def raising():
        raise RuntimeError("focus read failed")

    session.focused = raising
    made.drop_down_toggled()
    assert made._open_drop_down is not None
    assert session.press(made, session.free) == "Free"


def test_the_toggle_reads_no_focus_off_windows(drop_down):
    # The state it arms is read only under `_named_on_windows`, and the
    # focused-element read costs ~1.2s a key on KWin -- see
    # `drop_down_toggled`. F4 and Alt+arrows are live keys in Linux editors.
    session, made = drop_down
    made.windows = False
    reads = []

    def counting():
        reads.append(True)
        return session.box

    session.focused = counting
    made.drop_down_toggled()
    assert reads == []
    assert made._open_drop_down is None


def test_the_same_key_in_a_list_that_is_not_a_combo_boxs_opens_no_list(drop_down):
    # `Alt+Down` is a no-op in an ordinary list box, so it must not arm the
    # open-drop-down flag. It did: a bare `list`/`list item` satisfied
    # `_focus_is_in_a_drop_down` with no combo box anywhere above it, nothing
    # clears the flag afterwards, and the next press on a real combo box then
    # answered with the item lying over it -- an item nobody chose, from a list
    # the replay never opened. The combo box's own list still counts, which is
    # what the second half of this asserts.
    session, made = drop_down
    loose_list = FakeElement("list", "Regions", pid=1234)
    loose_item = FakeElement("list item", "Norway", pid=1234, parent=loose_list)
    for focused, named in ((loose_list, "Plan"), (loose_item, "Plan")):
        session.focused = lambda focused=focused: focused
        made._open_drop_down = None
        made.drop_down_toggled()
        assert session.press(made, session.free) == named

    # The same roles *under* a combo box are its list, and still arm it.
    session.focused = lambda: session.free
    made._open_drop_down = None
    made.drop_down_toggled()
    assert session.press(made, session.free) == "Free"


def test_a_key_reaches_as_deep_for_the_box_as_a_press_does():
    # The two walks have to agree about how far up a combo box still counts.
    # `_past_a_drop_down` starts at the item's parent and spends all
    # `_MAX_POPUP_ANCESTRY` steps on ancestors; the focus walk starts on the
    # focused element itself, so with the same bound it reached one ancestor
    # less -- and a box the press would still find was forgotten by the key,
    # leaving the choosing press to be read as another opener. Seven levels
    # between item and box is exactly that boundary.
    between = ("list", "group", "group", "group", "group", "group", "group")
    session = DropDownSession(between)
    made = DesktopResolver(session=session, windows=True)
    session.focused = lambda: session.free
    made.drop_down_toggled()
    assert session.press(made, session.free) == "Free"


def test_a_press_that_names_nothing_closes_the_list(drop_down):
    session, made = drop_down
    for answer in (mock.Mock(return_value=None), mock.Mock(side_effect=OSError)):
        session.press(made, session.free)
        with mock.patch.object(session, "element_at", answer):
            made.resolve(600, 600)
        assert session.press(made, session.free) == "Plan"
        made._open_drop_down = None


def test_a_hover_that_names_nothing_leaves_the_list_open(drop_down):
    session, made = drop_down
    session.press(made, session.free)
    with mock.patch.object(session, "element_at", return_value=None):
        made.inspect(600, 600)
    assert session.press(made, session.free) == "Free"


def test_a_key_closes_the_list_a_press_opened(drop_down):
    session, made = drop_down
    session.press(made, session.free)
    made.drop_down_toggled()
    assert session.press(made, session.free) == "Plan"


def test_a_list_opened_with_a_key_is_forgotten_with_a_press_elsewhere(drop_down):
    session, made = drop_down
    made.drop_down_toggled()
    session.press(made, session.other, 310, 130)
    assert session.press(made, session.free) == "Plan"


def test_an_item_of_a_list_that_is_always_showing_is_a_choice():
    # The rectangles a CBS_SIMPLE combo box reports on Windows 10.
    session = DropDownSession()
    session.rects = {
        session.box: (728, 298, 200, 120),
        session.free.parent: (728, 319, 200, 95),
        session.free: (730, 321, 196, 13),
        session.pro: (730, 334, 196, 13),
    }
    made = DesktopResolver(session=session, windows=True)
    for _ in range(2):
        assert session.press(made, session.free, 758, 327) == "Free"
        assert session.press(made, session.pro, 758, 340) == "Pro"


def test_a_drop_down_that_fits_inside_its_box_still_names_the_box(drop_down):
    # One item, so the list laid over the box is no taller than the box is.
    session, made = drop_down
    session.rects[session.free] = session.rects[session.free.parent] = (
        121,
        122,
        58,
        18,
    )
    assert session.press(made, session.free) == "Plan"
    assert session.press(made, session.free) == "Free"


def test_a_rest_over_the_box_changes_nothing(drop_down):
    session, made = drop_down
    # Before the press, the same answer a press would get.
    assert made.resolve_hover(140, 130).element.name == "Plan"
    assert session.press(made, session.free) == "Plan"
    # With the list open, the item the pointer really rests on.
    assert made.resolve_hover(140, 130).element.name == "Free"
    # Nor does passing over something else on the way.
    session.element = session.other
    assert made.resolve_hover(310, 130).element.name == "Save"
    assert session.press(made, session.free) == "Free"


def test_a_list_item_in_no_combo_box_keeps_its_name(drop_down):
    session, made = drop_down
    alone = FakeElement(
        "list item", "Alpha", pid=1234, parent=FakeElement("list", "", pid=1234)
    )
    session.rects[alone] = (120, 120, 60, 24)
    assert session.press(made, alone) == "Alpha"


def test_the_drop_down_rule_is_windows_only():
    session = DropDownSession()
    made = DesktopResolver(session=session, windows=False)
    assert session.press(made, session.free) == "Free"


def test_the_bare_text_leaf_recovery_is_windows_only():
    # AT-SPI has no equivalent quirk measured, and `_past_a_bare_text_leaf` is
    # gated in `_live_at` for that reason -- a text leaf on Linux is reported
    # exactly as the accessible tree gives it.
    row = FakeElement(
        "list item", "Gamma", pid=1234, actions=("do default action", "invoke")
    )
    text = FakeElement(
        "text", "Gamma", pid=1234, parent=row, actions=("do default action",)
    )
    made = DesktopResolver(session=ElementSession(element=text), windows=False)
    assert made.resolve(140, 130).element.role == "text"


def test_a_file_dialog_of_the_clicked_window_is_another_toplevel():
    # pid equality cannot tell a Save dialog's Cancel from the main window's
    # -- same process -- but the dialog's own title in the element's path
    # can, now that `file chooser` and `alert` are toplevel roles (what GTK3
    # and Qt really publish for a file dialog and a message box; pyguitest
    # 0.21.0's `Role.WINDOW_ROLES`). Before, the path entry was not a
    # toplevel and the element was taken for the clicked window's own.
    made = popup_resolver()
    for role in ("file chooser", "alert"):
        element = ElementRef(role="button", name="Cancel", path=((role, "Save"),))
        assert made._other_toplevel_of(element, WindowRef(title="Target")) == "Save"


def test_a_toplevel_name_with_trailing_whitespace_is_not_another_toplevel():
    # `_identify` strips the window's title; the path entry it is compared
    # against has to be stripped the same way, or a trailing space refuses an
    # element from the very window that was clicked.
    made = popup_resolver()
    element = ElementRef(role="button", name="Save", path=(("frame", "Target "),))
    assert made._other_toplevel_of(element, WindowRef(title="Target")) is None


class TestTheMacPlatformInNotes:
    """A Mac recording describes itself in macOS's terms, not Linux's.

    The same rule Windows needed, one platform over, and the residue the macOS
    capture work left behind: the session a Mac asked for was `x11` + `atspi`,
    so no context opened at all, and the notes that *did* come out named
    `$DISPLAY`, an accessibility bus and `NO_AT_BRIDGE` -- three pieces of
    machinery a Mac has never had. These strings end up in the generated
    script's own footer, read by whoever is sitting at the Mac.

    The `ELEMENT_GEOMETRY` note is the one worth the most: without the
    Accessibility grant it is the note a Mac recording carries, and reading it
    as a broken package rather than an unticked pane is the difference between
    a five-minute fix and a bug report.
    """

    def test_the_recording_decides_the_session_type(self):
        made = DesktopResolver(session=None, windows=False, macos=True)
        assert made._session_type() == "DARWIN"
        # And the recording wins over the machine this suite happens to run on.
        assert made._on_macos() is True
        assert made._on_windows() is False

    def test_an_xquartz_recording_on_a_mac_is_x11s(self):
        # `xrecord` captures X clients: X11's window list, X11's pids and a
        # display to name. See `DesktopResolver.macos`.
        made = DesktopResolver(session=None, windows=False, macos=False)
        assert made._session_type() == "X11"

    def test_an_element_from_no_window_names_the_accessibility_api(self):
        made = DesktopResolver(
            session=FakeSession(window=None), elements=False, windows=False, macos=True
        )
        made.session.window = None
        made._resolves_elements = True
        made._element = lambda x, y: ElementRef(role="panel", name="", pid=4242)
        assert made.resolve(100, 100).element is None
        assert any("in this recording" in warning for warning in made.warnings)
        assert any("Accessibility API" in warning for warning in made.warnings)
        assert not any("recorded display" in warning for warning in made.warnings)

    def test_the_bridge_variable_is_not_read_on_a_mac(self, monkeypatch):
        # `NO_AT_BRIDGE` is read by GTK's and Qt's AT-SPI bridges, so there is
        # nothing on a Mac for it to silence -- and a note about a bridge that
        # is not on the machine is worse than the silence it replaced.
        monkeypatch.setenv("NO_AT_BRIDGE", "1")
        made = DesktopResolver(
            session=FakeSession(), elements=False, windows=False, macos=True
        )
        made._warn_if_bridge_disabled()
        assert made.warnings == []
        assert made.bridge_disabled is False

    def test_the_bridge_variable_is_still_read_on_x11(self, monkeypatch):
        monkeypatch.setenv("NO_AT_BRIDGE", "1")
        made = DesktopResolver(
            session=FakeSession(), elements=False, windows=False, macos=False
        )
        made._warn_if_bridge_disabled()
        assert made.bridge_disabled is True

    def test_chromium_invisibility_is_not_noted_off_linux(self, monkeypatch):
        # `org.a11y.Status.IsEnabled` is a signal on the accessibility bus.
        # Neither UI Automation nor the Accessibility API has it, so the note
        # would name a bus that is not on the machine.
        monkeypatch.setattr(
            "pyguitest.session.assistive_technology_enabled", lambda: False
        )
        windows = DesktopResolver(
            session=ElementSession(window=FakeWindow(title="Target", pid=77)),
            elements=True,
            windows=True,
        )
        for made in (mac_element_resolver(), windows):
            assert not any("IsEnabled" in warning for warning in made.warnings)


def mac_element_resolver(**kwargs):
    """An element resolver for a recording of a Mac's own desktop.

    Explicit rather than a flag on `element_resolver`, because `windows` and
    `macos` are the resolver's to know and not `ElementSession`'s -- they
    travel from the capture backend (see `Recorder._open_resolver_for`), and a
    fake session that accepted them would hide a mistake there.
    """
    session = ElementSession(window=FakeWindow(title="Target", pid=77), **kwargs)
    return DesktopResolver(session=session, elements=True, windows=False, macos=True)


def test_a_mac_without_the_accessibility_grant_is_told_so():
    # Without the grant the session still lists windows -- that half is ungated
    # -- while ELEMENT_GEOMETRY is missing. Naming the pane is the whole
    # difference between an actionable note and a reader hunting for a backend
    # that is working perfectly. Measured on macOS 26.7.
    made = mac_element_resolver(capabilities=("WINDOW_LIST",))
    assert made.resolve(130, 130).element is None
    warning = next(w for w in made.warnings if "ELEMENT_GEOMETRY" in w)
    assert "Accessibility" in warning
    assert "System Settings" in warning


def test_the_grant_hint_is_macos_only():
    # No other platform's note grows a sentence about a pane it does not have.
    assert resolver_module._missing_capability_hint(False) == ""
    assert "Accessibility" in resolver_module._missing_capability_hint(True)


def test_a_scaled_screen_on_a_mac_is_not_a_unit_mismatch():
    """`Screen.scale` is DPI/96 on macOS: a panel fact, not a unit mismatch.

    AX extents, `CGWindowList` and the event tap all report points there, so a
    scaled display must not switch off the checks that keep a toolkit's
    nonsense rectangles out of a recording -- which is what believing the DPI
    convention would do, on every Mac. The live virtual display this was
    checked against answers 0.75.
    """
    made = fitting_resolver(extents=(0, 0, 1920, 1080), scale=0.75, macos=True)
    assert made._scaled is False
    assert made.resolve(100, 100).element is None
    assert (
        hit_resolver(extents=(0, 0, 252, 25), scale=0.75, macos=True)
        .resolve(155, 131)
        .element
        is None
    )


def test_the_same_screen_is_still_skipped_on_x11():
    # The behaviour macOS is being exempted from, kept honest here.
    made = fitting_resolver(extents=(0, 0, 1920, 1080), scale=2.0, macos=False)
    assert made._scaled is True
    assert made.resolve(100, 100).element is not None


class _DeadElement(FakeElement):
    """What a UI Automation element is once its popup has closed: unreadable."""

    def __getattribute__(self, name):
        if name.startswith("__"):
            return object.__getattribute__(self, name)
        raise RuntimeError("the element is no longer available")


class Win32MenuSession(ElementSession):
    """A Win32 menu bar under UI Automation, measured on Windows 11.

    The menu-bar entry is an expandable `menu item` with no children; its open
    popup is a `menu` of the same name parented by the *window*; and closing
    the popup destroys its items, so reading one afterwards raises. Over the
    popup the hit test sees the popup while it is open and the tab beneath it
    once it has closed -- which is when the choosing press is consumed.
    """

    def __init__(self):
        super().__init__(window=FakeWindow(title="Probe", pid=77))
        self.window_el = FakeElement("window", "Probe", pid=77)
        bar = FakeElement("menu bar", "Application", pid=77, parent=self.window_el)
        self.actions = FakeElement("menu item", "Actions", pid=77, parent=bar)
        self.actions.expandable = True
        self.popup = FakeElement("menu", "Actions", pid=77, parent=self.window_el)
        self.do_thing = FakeElement(
            "menu item", "Do Thing", pid=77, parent=self.popup, actions=["invoke"]
        )
        # An entry that opens a submenu is still a `menu item`, and the one
        # signal that says so is `expandable`.
        self.more = FakeElement("menu item", "More", pid=77, parent=self.popup)
        self.more.expandable = True
        # An item that carries state, which a stored layout does not.
        self.tick = FakeElement(
            "check menu item",
            "Tick",
            pid=77,
            parent=self.popup,
            text="Tick",
            checked=True,
            checkable=True,
        )
        self.popup.children = [self.do_thing, self.more, self.tick]
        self.submenu = FakeElement("menu", "More", pid=77, parent=self.window_el)
        self.do_other = FakeElement(
            "menu item",
            "Do Other Thing",
            pid=77,
            parent=self.submenu,
            actions=["invoke"],
        )
        self.submenu.children = [self.do_other]
        self.tab = FakeElement("page tab", "General", pid=77, parent=self.window_el)
        self.window_el.children = [bar, self.tab]
        self.open = False
        self.submenu_open = False

    def element_at(self, x, y):
        if (x, y) == (30, 20):
            if not self.open:
                self.open = True
                self.window_el.children.append(self.popup)
            return self.actions
        if (x, y) == (60, 50):
            return self.do_thing if self.open else self.tab
        if (x, y) == (60, 80):
            # Pressing the submenu's own entry: the submenu opens beside it,
            # and the entry stays where it was -- still what the point answers
            # with while UI Automation has the submenu open.
            if self.open and not self.submenu_open:
                self.submenu_open = True
                self.window_el.children.append(self.submenu)
            return self.more if self.open else self.tab
        if (x, y) == (60, 110):
            return self.tick if self.open else self.tab
        if (x, y) == (250, 80):
            return self.do_other if self.submenu_open else self.tab
        return None

    def close(self):
        """Choosing an item: the popup goes, and its items die with it."""
        self.open = False
        self.window_el.children.remove(self.popup)
        self.do_thing.__class__ = _DeadElement

    def close_submenu(self):
        """Choosing from the submenu: it goes the same way."""
        self.submenu_open = False
        self.window_el.children.remove(self.submenu)
        self.do_other.__class__ = _DeadElement

    def elements(self, within=None, predicate=None, **kwargs):
        if within is self.popup and self.open:
            items = self.popup.children
        elif within is self.submenu and self.submenu_open:
            items = self.submenu.children
        else:
            return []
        return [c for c in items if predicate is None or predicate(c)]

    def extents(self, element):
        if element is self.do_thing:
            return (50, 40, 176, 28)
        if element is self.more:
            return (50, 70, 176, 28)
        if element is self.tick:
            return (50, 100, 176, 28)
        if element is self.do_other:
            return (240, 70, 200, 28)
        if element is self.tab:
            return (40, 40, 100, 30)
        return (20, 10, 60, 20)


def test_a_win32_menu_choice_consumed_after_the_menu_closed_is_still_named():
    # Measured on Windows 11: an injected click on `Actions` then on `Do Thing`
    # recorded the second as the page tab behind the popup, because the popup
    # had closed by the time the press was consumed.
    session = Win32MenuSession()
    made = DesktopResolver(session=session, elements=True, windows=True)
    assert made.resolve(30, 20).element.name == "Actions"
    session.close()
    chosen = made.resolve(60, 50).element
    assert (chosen.role, chosen.name) == ("menu item", "Do Thing")
    assert chosen.path[-1] == ("menu", "Actions")
    # Spent: the next press at that point is the tab again.
    assert made.resolve(60, 50).element.name == "General"


def test_a_win32_submenu_choice_consumed_after_the_submenu_closed_is_still_named():
    # An entry that opens a submenu is an ordinary `menu item`, not a menu
    # owner, so the press that opened the submenu spent the popup it came from
    # without remembering the one it opened -- and the press that chose from
    # the submenu was consumed after that had closed too, with nothing to
    # answer it from: the same misattribution as the menu-bar click above, one
    # level down, on a menu item that is really a coordinate in the script.
    session = Win32MenuSession()
    made = DesktopResolver(session=session, elements=True, windows=True)
    assert made.resolve(30, 20).element.name == "Actions"
    opened = made.resolve(60, 80).element
    assert (opened.role, opened.name) == ("menu item", "More")
    session.close_submenu()
    chosen = made.resolve(250, 80).element
    assert (chosen.role, chosen.name) == ("menu item", "Do Other Thing")
    assert chosen.path[-1] == ("menu", "More")


def test_a_check_on_a_remembered_win32_menu_item_reads_its_state():
    # The stored layout is a snapshot: `_Frozen` keeps what naming an item
    # needs, and not the text or checked state a check records. Reading state
    # through one raised on the first attribute and the observation was
    # dropped to "this is showing" -- while the popup was still open and the
    # live item was right there to read.
    session = Win32MenuSession()
    made = DesktopResolver(session=session, elements=True, windows=True)
    made.resolve(30, 20)
    assert session.open, "the popup is open"
    observation = made.inspect(60, 110)
    assert observation.target.element.name == "Tick"
    assert observation.checked is True
    assert observation.checkable is True


class FocusCountingSession(StackedSession):
    """Counts the one question a keystroke must never pay for on Wayland."""

    def __init__(self, *stack):
        super().__init__(*stack)
        self.focus_reads = 0
        self.element_reads = 0

    @property
    def capabilities(self):
        return {FakeCapability("WINDOW_LIST"), FakeCapability("ELEMENT_GEOMETRY")}

    def focused(self):
        self.focus_reads += 1
        return

    def element_at(self, x, y):
        self.element_reads += 1
        return


def keyboard_resolver(session, **kwargs):
    return DesktopResolver(
        session=session, elements=False, windows=False, macos=False, **kwargs
    )


def test_a_wayland_keystroke_names_the_active_window_not_the_one_under_the_pointer():
    # With no real pointer coordinate the hit test lands on the desktop shell
    # (0, 0), which is where a tab-walk recorded on KWin was attributed.
    session = desktop_with_an_app_on_it()
    made = keyboard_resolver(session, wayland=True)
    assert made.resolve_keyboard(0, 0).window.title == "App"
    assert session.window_lookups == 0
    assert made.resolve(0, 0).window.title == "Desktop"


def test_a_wayland_keystroke_never_asks_for_focus_or_an_element():
    # `session.focused()` measured ~1.2s on KWin; one per Tab put the recorder
    # 225s behind live input.
    desktop = FakeWindow(title="Desktop", app_id="org.example.Desktop", pid=1)
    app = FakeWindow(title="App", app_id="org.example.App", pid=2)
    session = FocusCountingSession(
        (desktop, (0, 0, 1000, 800)), (app, (200, 100, 400, 300))
    )
    made = DesktopResolver(
        session=session, elements=True, windows=False, macos=False, wayland=True
    )
    made.resolve_keyboard(0, 0)
    assert (session.focus_reads, session.element_reads) == (0, 0)


def test_off_wayland_a_keystroke_resolves_by_pointer_as_before():
    session = desktop_with_an_app_on_it()
    made = keyboard_resolver(session, wayland=False)
    assert made.resolve_keyboard(0, 0).window.title == "Desktop"
    assert made.resolve_keyboard(300, 200).window.title == "App"


def test_a_wayland_keystroke_keeps_its_own_coordinates():
    target = keyboard_resolver(
        desktop_with_an_app_on_it(), wayland=True
    ).resolve_keyboard(7, 9, 1)
    assert (target.x, target.y, target.screen) == (7, 9, 1)


def test_a_wayland_keystroke_with_no_active_window_names_none():
    # The shell is no better an answer than silence: a window on the target
    # makes the script confirm focus on it before typing.
    session = FakeSession(fail={"active_window"})
    assert (
        keyboard_resolver(session, wayland=True).resolve_keyboard(0, 0).window is None
    )


def test_a_wayland_keystroke_in_the_recorders_own_window_names_none():
    own = FakeSession(window=FakeWindow(pid=os.getpid()))
    assert keyboard_resolver(own, wayland=True).resolve_keyboard(0, 0).window is None
    other = FakeSession(window=FakeWindow(pid=4321))
    made = keyboard_resolver(other, wayland=True, ignore_pids={4321})
    assert made.resolve_keyboard(0, 0).window is None


def test_a_wayland_keystroke_without_window_context_names_none():
    made = DesktopResolver(
        session=FakeSession(),
        elements=False,
        resolve_windows=False,
        windows=False,
        macos=False,
        wayland=True,
    )
    assert made.resolve_keyboard(0, 0).window is None
    assert keyboard_resolver(None, wayland=True).resolve_keyboard(0, 0).window is None


def test_the_dispatch_lock_is_handed_back_while_waiting_for_an_effect():
    """The live effect wait must not hold the lock the pump needs to deliver one.

    `_resolve` takes the effect log's dispatch lock so the resolver and the
    log's pump never dispatch libatspi at once -- but `_effect_element_in`
    polls for an effect that has not arrived yet, and the thing that makes it
    arrive is that same pump. Holding the lock across the wait therefore made
    the wait structurally incapable of succeeding: every effect it waited for
    was behind the lock it was holding, so it could only ever time out.
    Reported by CodeRabbit against the first version of the fix.

    **The ordering is forced, not hoped for.** A first attempt let the pump
    thread race the resolve and it won every time -- taking the lock before
    the resolve had taken it, so `nearest` answered on its first call, there
    was no wait at all, and the test passed with the hand-back removed. So
    the pump is held back until the resolver is demonstrably *inside* the
    poll loop, which is the only state the question is about.
    """
    import threading

    polling = threading.Event()
    grabbed = threading.Event()
    effect = _effect("Cherry", "list item", 1000.5)

    class _PollingLog:
        def __init__(self):
            self.dispatch_lock = threading.RLock()
            self.calls = 0

        def nearest(self, after, within, toplevel, before=None, pid=None):
            self.calls += 1
            # The resolver is now in the wait, holding the lock.
            polling.set()
            if not grabbed.is_set():
                return None
            return effect

    log = _PollingLog()

    def pump():
        """What the log's worker does every slice, once the wait is under way."""
        if not polling.wait(timeout=5):
            return
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if log.dispatch_lock.acquire(timeout=0.01):
                log.dispatch_lock.release()
                grabbed.set()
                return

    r = _wayland_effect_resolver(log)
    r._EFFECT_WAIT = 1.0  # a real wait, so there is something to hand back
    worker = threading.Thread(target=pump, daemon=True)
    worker.start()
    target = r.resolve(640, 400, when=1000.4)
    worker.join(timeout=10)

    assert grabbed.is_set(), "the pump never got the lock during the effect wait"
    assert target.element is not None, (
        "the effect that arrived mid-wait was never collected -- the wait held "
        "the lock its delivery needed"
    )
    assert (target.element.name, target.element.role) == ("Cherry", "list item")


def test_releasing_the_dispatch_lock_restores_every_level_it_held():
    """`_dispatch_released` unwinds the whole depth and puts it back.

    The entry points call one another (`inspect` reaches `_resolve`), so the
    resolver can hold the lock more than once; handing back one level would
    leave the pump still locked out, and restoring the wrong number would
    leave the lock held after the resolve or release one it never took.
    """
    import threading

    class _Log:
        dispatch_lock = threading.RLock()

        def nearest(self, *a, **k):
            return None

    log = _Log()
    r = _wayland_effect_resolver(log)
    assert r._dispatch_depth == 0

    with r._dispatching(), r._dispatching():
        assert r._dispatch_depth == 2
        with r._dispatch_released():
            assert r._dispatch_depth == 0
            # Fully released: another thread can take it.
            taken = []

            def grab():
                taken.append(log.dispatch_lock.acquire(timeout=1))
                if taken[-1]:
                    log.dispatch_lock.release()

            other = threading.Thread(target=grab)
            other.start()
            other.join(timeout=5)
            assert taken == [True], "a nested hold was not fully released"
        assert r._dispatch_depth == 2
    assert r._dispatch_depth == 0


def test_an_interrupt_mid_restore_leaves_the_lock_accounting_straight():
    """Ctrl-C between two reacquisitions must not become a RuntimeError.

    `_dispatch_released` hands every hold back and takes them again. A version
    that restored the depth in one assignment *after* the loop left it at zero
    with holds already retaken, so the enclosing `_dispatching()` released a
    lock it did not own and raised `RuntimeError: cannot release un-acquired
    lock` -- replacing the KeyboardInterrupt the command line catches, which
    cost the recording it was trying to save. Reported by CodeRabbit on PR #84.

    The interrupt is injected into `acquire` itself, which is where it has to
    land for the window to open at all.
    """
    import threading

    real = threading.RLock()
    raised = {"n": 0}

    class _InterruptingLock:
        """Raises on the first reacquisition, then behaves."""

        def acquire(self, *a, **kw):
            if raised["n"] == 0:
                raised["n"] += 1
                raise KeyboardInterrupt
            return real.acquire(*a, **kw)

        def release(self):
            return real.release()

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *_exc):
            self.release()

    class _Log:
        dispatch_lock = _InterruptingLock()

        def nearest(self, *a, **k):
            return None

    r = _wayland_effect_resolver(_Log())

    # One hold, as `_resolve` would take, then a released span that is
    # interrupted while putting it back.
    real.acquire()
    r._dispatch_depth = 1
    try:
        with pytest.raises(KeyboardInterrupt), r._dispatch_released():
            pass
    finally:
        # Whatever happened, the depth must describe what is really held, so
        # the enclosing _dispatching() can unwind without over-releasing.
        assert r._dispatch_depth == 1, (
            "the interrupt left the depth disagreeing with the holds taken"
        )
        real.release()


def test_an_interrupt_during_the_release_phase_is_restored_too():
    """The release half of the handoff needs the same guard as the restore.

    The first fix put the reacquisition loop inside a `try` but left the
    releases outside it, so an interrupt landing after the last `release()`
    and before the `try` was entered left the depth at zero with the holds
    already gone -- the enclosing `_dispatching()` then released an unowned
    lock and the `RuntimeError` replaced the interrupt. Reported a second
    time on PR #84, against the fix for the first report.
    """
    import threading

    real = threading.RLock()
    calls = {"release": 0}

    class _InterruptingLock:
        """Releases once, then raises as the second release is attempted."""

        def acquire(self, *a, **kw):
            return real.acquire(*a, **kw)

        def release(self):
            calls["release"] += 1
            if calls["release"] == 2:
                raise KeyboardInterrupt
            return real.release()

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *_exc):
            self.release()

    class _Log:
        dispatch_lock = _InterruptingLock()

        def nearest(self, *a, **k):
            return None

    r = _wayland_effect_resolver(_Log())

    # Two holds, as nested entry points would take.
    real.acquire()
    real.acquire()
    r._dispatch_depth = 2
    with pytest.raises(KeyboardInterrupt), r._dispatch_released():
        pass  # pragma: no cover - the release phase raises first

    assert r._dispatch_depth == 2, (
        "the interrupt during the release phase left the depth disagreeing "
        "with the holds actually owned"
    )
    # And the holds really are back: two releases must succeed.
    real.release()
    real.release()


def _decorated(hit):
    """A window at (100, 100, 200, 100) has focus; `hit` is what is at the point."""
    active = FakeWindow(title="Active", pid=1)
    session = FakeSession(window=active)
    made = DesktopResolver(session=session, elements=False)
    other = FakeWindow(title="Other", pid=2)
    made._active_window = lambda: active
    made._window_at = lambda x, y, screen: other
    made._geometry = lambda w: (100, 100, 200, 100) if w is active else hit
    return made


def test_a_window_tiled_beside_the_focused_one_keeps_its_clicks():
    made = _decorated((300, 100, 200, 100))
    assert made._resolve_window(305, 150, 0).title == "Other"


def test_a_window_behind_the_focused_ones_titlebar_does_not_take_its_clicks():
    made = _decorated((0, 0, 800, 600))
    assert made._resolve_window(150, 90, 0).title == "Active"


def test_a_warning_that_quotes_a_point_is_given_once():
    made = DesktopResolver(session=FakeSession(), elements=False)
    made._warn("off by (1, 2)", about="off")
    made._warn("off by (3, 4)", about="off")
    assert made.warnings.count("off by (1, 2)") == 1
    assert "off by (3, 4)" not in made.warnings


def test_an_effect_in_a_renamed_window_still_names_the_click():
    log = FakeEffectLog([_effect("Save", "list item", 1000.5, toplevel="*Target")])
    made = _wayland_effect_resolver(log)
    made.resolve(640, 400, when=900.0)
    for known in made._identity.values():
        known.titles.add("*Target")
    found = made.resolve(640, 400, when=1000.4).element
    assert found is not None and found.name == "Save"


def test_an_effect_from_the_recorders_own_terminal_names_nothing():
    effect = _effect("Cherry", "list item", 1000.5, selectable=True)
    made = _wayland_effect_resolver(FakeEffectLog([effect]))
    made.ignore_pids = {effect.pid}
    assert made.attribute_effect_final(when=1000.0, title="Target") is None


def _two_untitled(log, titles_after):
    """Two windows of one process that both began as "Untitled"."""
    made = _wayland_effect_resolver(log)
    windows = [Handled(n, title="Untitled", pid=77) for n in (1, 2)]
    for window in windows:
        made._identify(window)
    for window, title in zip(windows, titles_after, strict=True):
        window.title = title
        made._identify(window)
    return made, windows


def test_an_effect_in_one_renamed_window_does_not_name_a_click_in_another():
    log = FakeEffectLog(
        [_effect("Row", "list item", 1000.5, toplevel="Beta", selectable=True)]
    )
    made, (alpha, beta) = _two_untitled(log, ("Alpha", "Beta"))
    for window, named in ((alpha, None), (beta, "Row")):
        for when in (1000.4, 1000.45):
            found = made._effect_element_in(made._describe(window), when)
            assert getattr(found, "name", None) == named
            # And after the recording, when only the press says which it was.
            final = made.attribute_effect_final(when, "Untitled", pid=77)
            assert getattr(final, "name", None) == named
    assert not made._pressed_in


def test_a_title_two_windows_share_is_not_widened_to_either_ones_names():
    made, _ = _two_untitled(FakeEffectLog(), ("Alpha", "Beta"))
    assert made._every_title("Untitled", 77, None) == "Untitled"


def test_importing_the_cli_does_not_import_pyguitest():
    import subprocess
    import sys

    code = "import sys, pyguitest_recorder.cli; print('pyguitest' in sys.modules)"
    ran = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert ran.stdout.strip() == "False"
