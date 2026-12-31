"""`choose_backend`'s platform dispatch.

What "auto" means on each platform, and what naming a backend explicitly
does on the wrong one. Both real backends' own `unavailable_reason()` are
patched out here rather
than exercised -- this file is about the dispatch *decision*, which backend
gets asked at all, not about whether either one can actually capture on this
machine.
"""

import pytest

from pyguitest_recorder import recorder as recorder_module
from pyguitest_recorder.backends import win32 as win32_module
from pyguitest_recorder.backends.base import CaptureUnavailable
from pyguitest_recorder.config import Settings
from pyguitest_recorder.recorder import choose_backend


def _settings(**overrides):
    return Settings(**overrides)


def _raise_no_evdev():
    """Stand in for `wayland._evdev` on a box without python-evdev."""
    raise CaptureUnavailable(
        "python-evdev is not installed or not usable on this platform"
    )


def _evdev_can_capture(monkeypatch):
    """Let the evdev backend be selected, whatever the box running this has.

    Patches `unavailable_reason` rather than `available`, because that is the
    seam `_choose_wayland` reads -- and since `available()` is defined as it
    answering None, this opens the auto-fallback gate too. Patching only
    `available` leaves the selection asking the real machine: it passes on a
    developer box whose user is in the `input` group, and fails in CI, where
    there is no python-evdev at all.
    """
    monkeypatch.setattr(
        "pyguitest_recorder.backends.wayland.unavailable_reason", lambda: None
    )
    # Selection needs a trustworthy pointer position as well as readable
    # devices, and for the same reason this helper patches the first: without
    # it the real predicate asks the machine running the tests, which on CI has
    # no python-evdev at all. Tests about the pointer gate itself override this
    # afterwards, which works because the later `setattr` wins.
    monkeypatch.setattr(
        "pyguitest_recorder.backends.wayland.pointer_position_is_trustworthy",
        lambda: True,
    )


def _x_server_is(monkeypatch, *, xwayland):
    """Answer the XWayland question without asking a display.

    `_xrecord_would_be_a_phantom` probes the live `DISPLAY` to tell XWayland
    from a real X server, so a test that leaves it unpatched reads whatever
    desktop happens to be running the suite. Two tests here did exactly that
    and passed on CI while asserting the opposite of what this box answers:
    a GNOME Wayland session with XWayland on `:0` selects the evdev backend,
    correctly, and they expected xrecord. Pinned explicitly now, so the file
    says which session each case is about.

    `None` is the third answer and is not XWayland: no display to ask, or no
    x11 extra to ask with.
    """
    monkeypatch.setattr(
        recorder_module, "_is_xwayland_display", lambda _display: xwayland
    )


class TestAutoOnLinux:
    def test_auto_picks_xrecord(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: None,
        )
        _x_server_is(monkeypatch, xwayland=False)
        backend = choose_backend(_settings(backend="auto"))
        assert backend.name == "xrecord"

    def test_auto_still_reports_xrecords_own_unavailable_reason(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: "no RECORD extension",
        )
        # With no wayland fallback to take (the machine running this test may
        # genuinely have readable /dev/input), the reason stays xrecord's own.
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.available", lambda: False
        )
        with pytest.raises(CaptureUnavailable, match="no RECORD extension"):
            choose_backend(_settings(backend="auto"))

    def test_naming_win32_explicitly_refuses_with_the_platform_named(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        with pytest.raises(CaptureUnavailable, match="native Windows process"):
            choose_backend(_settings(backend="win32"))

    def test_auto_prefers_xrecord_where_a_real_x_server_is_reachable(self, monkeypatch):
        # Unchanged behaviour on every X11 machine: with a real X server to
        # record, auto never substitutes the wayland backend.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: None,
        )
        _x_server_is(monkeypatch, xwayland=False)
        assert choose_backend(_settings(backend="auto")).name == "xrecord"

    def test_auto_declines_xrecord_on_xwayland_and_reads_evdev_instead(
        self, monkeypatch
    ):
        # The phantom desktop: xrecord on XWayland records only the X clients,
        # which on a native Wayland session is usually nothing at all -- 0
        # events for two clicks, measured on GNOME, Hyprland and COSMIC.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: None,
        )
        _x_server_is(monkeypatch, xwayland=True)
        _evdev_can_capture(monkeypatch)
        assert choose_backend(_settings(backend="auto")).name == "wayland-evdev"

    def test_a_real_x_server_on_a_wayland_session_still_gets_xrecord(self, monkeypatch):
        # The case the XWayland gate exists to protect: a nested Xephyr on a
        # Wayland desktop, holding the application being recorded. There
        # xrecord records exactly the desktop that was meant, so the session
        # saying "wayland" must not be enough on its own to divert it.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        monkeypatch.setenv("DISPLAY", ":1")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: None,
        )
        _x_server_is(monkeypatch, xwayland=False)
        _evdev_can_capture(monkeypatch)
        assert choose_backend(_settings(backend="auto")).name == "xrecord"

    def test_an_unanswerable_display_is_not_treated_as_xwayland(self, monkeypatch):
        # None is the third answer -- no x11 extra to ask with -- and it must
        # not divert a reachable X server on a guess.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: None,
        )
        _x_server_is(monkeypatch, xwayland=None)
        _evdev_can_capture(monkeypatch)
        assert choose_backend(_settings(backend="auto")).name == "xrecord"

    def test_the_xwayland_preference_needs_readable_devices(self, monkeypatch):
        # Availability is the last gate and the only one that can change
        # between runs: where evdev cannot be read, the answer is xrecord --
        # a partial recording beats a refusal invented for the substitute.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: None,
        )
        _x_server_is(monkeypatch, xwayland=True)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.available", lambda: False
        )
        assert choose_backend(_settings(backend="auto")).name == "xrecord"

    def test_explicit_xrecord_records_xwayland_after_all(self, monkeypatch):
        # Naming a backend bypasses the judgment call, which is how a Wayland
        # session records its XWayland clients through the X server on purpose.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: None,
        )
        _x_server_is(monkeypatch, xwayland=True)
        _evdev_can_capture(monkeypatch)
        assert choose_backend(_settings(backend="xrecord")).name == "xrecord"

    def test_an_explicit_display_on_xwayland_keeps_xrecord(self, monkeypatch):
        # `display` asked for an X server by name, and `_choose_wayland`
        # refuses one outright -- so diverting here would turn a configured
        # recording into an error.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: None,
        )
        _x_server_is(monkeypatch, xwayland=True)
        _evdev_can_capture(monkeypatch)
        chosen = choose_backend(_settings(backend="auto", display=":0"))
        assert chosen.name == "xrecord"

    def test_auto_falls_back_to_wayland_where_no_x_is_reachable(self, monkeypatch):
        # One configuration serves every machine: the pure-Wayland session
        # that used to end in xrecord's refusal records through evdev instead.
        #
        # Pinned as "no display to ask about" so this is the *fallback* being
        # exercised and not the XWayland preference ahead of it: left to the
        # ambient environment it passed either way, and the branch it names
        # could have rotted without the assertion noticing.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        _x_server_is(monkeypatch, xwayland=None)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: "no X server",
        )
        _evdev_can_capture(monkeypatch)
        assert choose_backend(_settings(backend="auto")).name == "wayland-evdev"

    def test_auto_fallback_needs_wayland_to_be_available(self, monkeypatch):
        # Where neither can serve, the refusal is xrecord's own, not a second
        # one invented for the fallback.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        _x_server_is(monkeypatch, xwayland=None)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: "no X server",
        )
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.available", lambda: False
        )
        with pytest.raises(CaptureUnavailable, match="no X server"):
            choose_backend(_settings(backend="auto"))

    def test_a_broken_xrecord_on_x11_never_falls_back_to_evdev(self, monkeypatch):
        # Reading /dev/input is machine-wide capture. An X11 session whose
        # XRecord is merely broken gets xrecord's own error -- it is never
        # silently switched to the global input reader, even with readable
        # devices right there.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: "no RECORD extension",
        )
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.available", lambda: True
        )
        with pytest.raises(CaptureUnavailable, match="no RECORD extension"):
            choose_backend(_settings(backend="auto"))

    def test_a_sessionless_shell_never_falls_back_to_evdev(self, monkeypatch):
        # A bare shell (a plain ssh login) advertises no session at all; auto
        # keeps xrecord's refusal there too. Recording over ssh asks for
        # `backend = "wayland"` explicitly, which this gate does not apply to.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: "no X server",
        )
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.available", lambda: True
        )
        with pytest.raises(CaptureUnavailable, match="no X server"):
            choose_backend(_settings(backend="auto"))

    def test_explicit_xrecord_never_falls_back(self, monkeypatch):
        # Naming a backend asks for exactly what was named.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: "no X server",
        )
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.available", lambda: True
        )
        with pytest.raises(CaptureUnavailable, match="no X server"):
            choose_backend(_settings(backend="xrecord"))

    def test_an_explicit_display_keeps_xrecords_refusal(self, monkeypatch):
        # display asks for an X server by name; substituting a backend that
        # has no displays would record something else than was configured.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: "no X server",
        )
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.available", lambda: True
        )
        with pytest.raises(CaptureUnavailable, match="no X server"):
            choose_backend(_settings(backend="auto", display=":1"))

    def test_naming_wayland_picks_it_when_devices_are_readable(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        _evdev_can_capture(monkeypatch)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.pick_devices", lambda: []
        )
        assert choose_backend(_settings(backend="wayland")).name == "wayland-evdev"

    def test_naming_wayland_refuses_with_the_permission_reason(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.unavailable_reason",
            lambda: (
                "no readable evdev input device -- needs membership in the "
                "'input' group or a udev ACL"
            ),
        )
        with pytest.raises(CaptureUnavailable, match=r"input.*group"):
            choose_backend(_settings(backend="wayland"))

    def test_naming_wayland_says_pip_when_evdev_is_the_missing_piece(self, monkeypatch):
        # The distinction the reason exists for: a package installed without
        # its [wayland] extra needs a pip command, and telling that user to
        # grant machine-wide read access to every input device sends them at
        # the most security-sensitive step in the tool for no reason.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland._evdev",
            _raise_no_evdev,
        )
        with pytest.raises(CaptureUnavailable) as caught:
            choose_backend(_settings(backend="wayland"))
        message = str(caught.value)
        assert "pyguitest-recorder[wayland]" in message
        assert "input' group" not in message

    def test_wayland_refuses_an_explicit_display_before_recording(self, monkeypatch):
        # A setting the backend cannot honour is stated up front, not ignored:
        # display names an X server and an evdev reader has none to choose.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.available", lambda: True
        )
        with pytest.raises(CaptureUnavailable, match=r"display.*cannot honour"):
            choose_backend(_settings(backend="wayland", display=":1"))

    def test_wayland_carries_the_screen_tag_instead_of_refusing_it(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        _evdev_can_capture(monkeypatch)
        backend = choose_backend(_settings(backend="wayland", screen=2))
        assert backend._screen == 2

    def test_wayland_has_no_cursor_source_by_default(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        _evdev_can_capture(monkeypatch)
        backend = choose_backend(_settings(backend="wayland"))
        assert backend._cursor is None

    def test_screencast_cursor_opt_in_attaches_a_cursor_source(self, monkeypatch):
        # The opt-in builds a CursorSource and hands it to the backend; it is
        # only *started* (consent dialog) when the backend starts, not here.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        _evdev_can_capture(monkeypatch)
        backend = choose_backend(_settings(backend="wayland", screencast_cursor=True))
        assert backend._cursor is not None
        # Selection must be side-effect-free: nothing is spawned (and so no
        # consent dialog can appear) until the backend itself starts.
        assert backend._cursor._proc is None


@pytest.mark.skipif(
    not win32_module._pyguitest_win32_available(),
    reason=(
        "the installed pyguitest has no backends.win32, so the win32 backend "
        "cannot be constructed to be dispatched to"
    ),
)
class TestAutoOnWindows:
    """Skipped where pyguitest predates its own Windows support.

    These assert which backend `choose_backend` *returns*, so they build one
    -- and building one needs the key vocabulary that lives in pyguitest's
    own win32 backend. The dispatch decision is what is under test; the
    dependency is what makes the decision reachable.
    """

    def test_auto_picks_win32_rather_than_xrecord(self, monkeypatch):
        # The one judgment call this function makes: an X server genuinely
        # can be present on Windows (Xming, VcXsrv, WSLg), and picking it
        # anyway would record only the X clients drawing into that server --
        # a phantom-desktop recording with no error at all.
        monkeypatch.setattr(recorder_module.sys, "platform", "win32")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.win32.unavailable_reason", lambda: None
        )
        backend = choose_backend(_settings(backend="auto"))
        assert backend.name == "win32"

    def test_auto_reports_win32s_own_unavailable_reason_rather_than_falling_back(
        self, monkeypatch
    ):
        monkeypatch.setattr(recorder_module.sys, "platform", "win32")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.win32.unavailable_reason",
            lambda: "not on an interactive desktop",
        )
        with pytest.raises(CaptureUnavailable, match="not on an interactive desktop"):
            choose_backend(_settings(backend="auto"))

    def test_naming_xrecord_explicitly_is_still_honoured_on_windows(self, monkeypatch):
        # A deliberate override: the caller accepted the phantom-desktop risk
        # by naming xrecord outright, so this does not second-guess it.
        monkeypatch.setattr(recorder_module.sys, "platform", "win32")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: None,
        )
        backend = choose_backend(_settings(backend="xrecord"))
        assert backend.name == "xrecord"


def test_an_unknown_backend_name_is_refused_with_the_valid_names_listed():
    # The refusal names what *would* have been accepted, the way load_settings
    # lists the known settings beside an unknown key: a bare echo of the guess
    # left the reader to find the spellings in the docs.
    with pytest.raises(CaptureUnavailable, match="unknown capture backend") as caught:
        choose_backend(_settings(backend="nonesuch"))
    for name in ("auto", "xrecord", "win32", "macos", "wayland"):
        assert f'"{name}"' in str(caught.value)


def test_backend_x11_is_refused_with_the_extra_and_the_backend_told_apart():
    # The likeliest wrong guess: the install extra is named `x11`, the backend
    # it enables `xrecord`, and someone who just ran
    # `pip install 'pyguitest-recorder[x11]'` has every reason to type the
    # first. The message says which name belongs to what.
    with pytest.raises(CaptureUnavailable, match="xrecord") as caught:
        choose_backend(_settings(backend="x11"))
    assert "install extra" in str(caught.value)


def test_the_xrecord_probe_is_asked_about_the_configured_display(monkeypatch):
    # `unavailable_reason()` used to be called with no argument, so the probe
    # answered for the ambient $DISPLAY while the backend below was built with
    # `settings.display` -- `--display :1` refused because `:0` would not
    # open, and accepted because `:0` was healthy, either way about the wrong
    # server.
    monkeypatch.setattr(recorder_module.sys, "platform", "linux")
    asked = []

    def probe(display=None):
        asked.append(display)
        return "refused, so the backend is never built"

    monkeypatch.setattr("pyguitest_recorder.backends.x11.unavailable_reason", probe)
    with pytest.raises(CaptureUnavailable):
        choose_backend(_settings(backend="xrecord", display=":42"))
    assert asked == [":42"]


class TestContextBackends:
    """Which pyguitest backends answer "which window, which element".

    The pair has to exist on the platform being recorded. Asking for
    `x11`/`atspi` on Windows cannot succeed -- no X server, no accessibility
    bus -- and the session then never opened, so every click in a real
    Windows recording came out `window: null, element: null`.
    """

    def _recorder(self, **overrides):
        from pyguitest_recorder.recorder import Recorder

        return Recorder(_settings(**overrides))

    def test_windows_names_win32_and_uia(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "win32")
        assert self._recorder()._context_backends() == ("win32", "uia")

    def test_every_other_platform_keeps_x11_and_atspi(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        assert self._recorder()._context_backends() == ("x11", "atspi")

    def _patch_compositor(self, monkeypatch, compositor):
        import types

        import pyguitest

        monkeypatch.setattr(
            pyguitest,
            "detect",
            lambda *a, **k: types.SimpleNamespace(compositor=compositor),
        )

    def test_wayland_names_the_window_tier_and_atspi(self, monkeypatch):
        # Native Wayland cannot be asked through x11 (it cannot drive the
        # session); the compositor's own window tier (`windows`) + atspi is the
        # pair, and `_on_wayland` is what selects it. On a non-Mutter
        # compositor the `windows` group is that tier.
        from pyguitest.session import Compositor

        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        self._patch_compositor(monkeypatch, Compositor.KWIN)
        # A KDE host has the real tool, and the session then gains `kscreen`.
        monkeypatch.setattr("pyguitest.backends.kscreen.available", lambda: False)
        recorder = self._recorder(backend="wayland")
        assert recorder._on_wayland() is True
        assert recorder._context_backends() == ("windows", "atspi")

    def test_wayland_on_mutter_names_gnomeshell(self, monkeypatch):
        # Mutter's window tier is the GNOME Shell extension, a backend named in
        # its own right that the `windows` group does not cover -- so the pair
        # is `gnomeshell` + atspi there, or the session strands on bare
        # coordinates. See `_wayland_window_backend`.
        from pyguitest.session import Compositor

        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        self._patch_compositor(monkeypatch, Compositor.MUTTER)
        recorder = self._recorder(backend="wayland")
        assert recorder._context_backends() == ("gnomeshell", "atspi")

    def test_auto_is_not_wayland_before_a_backend_is_built(self, monkeypatch):
        # `auto` reads as xrecord by name; only a built wayland-evdev backend
        # makes `_on_wayland` true, so the pre-backend answer stays x11/atspi.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        recorder = self._recorder(backend="auto")
        assert recorder._on_wayland() is False
        assert recorder._context_backends() == ("x11", "atspi")

    def test_the_window_backend_comes_first_on_both(self, monkeypatch):
        # Order is load-bearing: the window backend must keep every window
        # capability when the element backend composes onto it.
        for platform, window in (("win32", "win32"), ("linux", "x11")):
            monkeypatch.setattr(recorder_module.sys, "platform", platform)
            assert self._recorder()._context_backends()[0] == window

    def test_each_half_can_be_switched_off_independently(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "win32")
        assert self._recorder(element_context=False)._context_backends() == ("win32",)
        assert self._recorder(window_context=False)._context_backends() == ("uia",)
        assert (
            self._recorder(
                window_context=False, element_context=False
            )._context_backends()
            == ()
        )

    def test_the_failure_note_names_no_display_on_windows(self, monkeypatch):
        # `$DISPLAY` is an X11 idea that names nothing on Windows, and this
        # string goes into every generated script and session file.
        monkeypatch.setattr(recorder_module.sys, "platform", "win32")
        assert "DISPLAY" not in self._recorder()._session_locator("")

    def test_the_failure_note_still_names_the_display_elsewhere(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        assert self._recorder()._session_locator(":9") == "on :9"
        assert "$DISPLAY" in self._recorder()._session_locator("")


class TestXWaylandPreferenceNeedsAPointerPosition:
    """`auto` must not trade an empty recording for a misplaced one.

    The evdev backend tracks a relative-only pointer from a seeded position
    that never self-corrects, while XRecord reports the X server's own
    coordinate for an XWayland client. So where the position would only be a
    guess, an XWayland session keeps xrecord. Reported by CodeRabbit on PR
    #84, and unreachable from the live fleet: every VM there presents an
    absolute tablet beside its relative mouse, so every live run had a real
    coordinate.
    """

    def _wayland_xwayland_session(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: None,
        )
        _x_server_is(monkeypatch, xwayland=True)
        _evdev_can_capture(monkeypatch)

    def test_a_relative_only_pointer_keeps_xrecord(self, monkeypatch):
        self._wayland_xwayland_session(monkeypatch)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.pointer_position_is_trustworthy",
            lambda: False,
        )
        assert choose_backend(_settings(backend="auto")).name == "xrecord"

    def test_an_absolute_pointer_still_gets_evdev(self, monkeypatch):
        self._wayland_xwayland_session(monkeypatch)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.pointer_position_is_trustworthy",
            lambda: True,
        )
        assert choose_backend(_settings(backend="auto")).name == "wayland-evdev"

    def test_the_cursor_stream_is_not_an_exemption(self, monkeypatch):
        """`screencast_cursor` is a request, not a position.

        The first version of this gate accepted it as proof and so admitted
        evdev over a working xrecord even when the portal helper fails to
        spawn or consent is declined -- both of which the backend carries
        notes for, because neither is knowable until after selection. Asking
        the portal here is not the alternative: `_choose_wayland` keeps
        construction inert so no consent dialog is raised from selection or
        `--doctor`. Reported on PR #84.
        """
        self._wayland_xwayland_session(monkeypatch)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.pointer_position_is_trustworthy",
            lambda: False,
        )
        chosen = choose_backend(_settings(backend="auto", screencast_cursor=True))
        assert chosen.name == "xrecord", (
            "screencast_cursor admitted evdev over a working xrecord on the "
            "strength of a setting that may never deliver a position"
        )

    def test_the_cursor_stream_still_serves_the_no_x_server_road(self, monkeypatch):
        # Where there is no xrecord to lose, the setting keeps all its value:
        # the coordinates would otherwise be seeded and nothing is traded away.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        _x_server_is(monkeypatch, xwayland=None)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: "no X server",
        )
        _evdev_can_capture(monkeypatch)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.pointer_position_is_trustworthy",
            lambda: False,
        )
        chosen = choose_backend(_settings(backend="auto", screencast_cursor=True))
        assert chosen.name == "wayland-evdev"

    def test_a_session_with_no_x_server_is_unaffected(self, monkeypatch):
        # The other road to the same backend: there is no xrecord to keep, so
        # a tracked position beats no recording and the gate must not apply.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        _x_server_is(monkeypatch, xwayland=None)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: "no X server",
        )
        _evdev_can_capture(monkeypatch)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.pointer_position_is_trustworthy",
            lambda: False,
        )
        assert choose_backend(_settings(backend="auto")).name == "wayland-evdev"


class TestProbeContextUsesTheSelectedBackend:
    """`--doctor` must describe the configuration a recording would use.

    `probe_context`'s own docstring promises "the same code path `start()`
    takes rather than a lighter imitation of it". Once `auto` could select
    evdev on an XWayland session, the probe still asked
    `selected_backend_name` -- which cannot tell XWayland from a real X server
    without probing -- got `"xrecord"`, and reported on `x11 + atspi` while a
    recording would use the compositor's window tier plus `atspi`. Reported by
    CodeRabbit on PR #84.
    """

    def test_the_probe_plans_the_backend_auto_would_build(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: None,
        )
        _x_server_is(monkeypatch, xwayland=True)
        _evdev_can_capture(monkeypatch)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.pointer_position_is_trustworthy",
            lambda: True,
        )
        seen = {}

        def _capture_pair(self, display, notes):
            seen["wayland"] = self._on_wayland()
            seen["pair"] = self._context_backends()
            return  # no session: the probe returns its report early

        monkeypatch.setattr(recorder_module.Recorder, "_open_session", _capture_pair)
        recorder_module.probe_context(_settings(backend="auto"))

        assert seen["wayland"] is True, (
            "the probe still thought it was describing an X11 recording"
        )
        assert "atspi" in seen["pair"] and "x11" not in seen["pair"], (
            f"the probe asked about the wrong context pair: {seen['pair']}"
        )

    def test_an_x11_session_probe_is_unchanged(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: None,
        )
        _x_server_is(monkeypatch, xwayland=False)
        seen = {}

        def _capture_pair(self, display, notes):
            seen["pair"] = self._context_backends()
            return

        monkeypatch.setattr(recorder_module.Recorder, "_open_session", _capture_pair)
        recorder_module.probe_context(_settings(backend="auto"))
        assert seen["pair"] == ("x11", "atspi")


class TestProbeContextPlansBothRoads:
    """`--doctor` must plan the backend for either road to evdev.

    There are two: the XWayland preference, and xrecord's own refusal where no
    X server is reachable. The first version of the planning covered only the
    first, so on a pure Wayland session `--doctor` still reported on `x11 +
    atspi` while a recording would use the compositor pair -- the same defect
    it was written to fix, on the branch it did not touch. Reported on PR #84.
    """

    def _pair_for(self, monkeypatch, settings):
        seen = {}

        def _capture(self, display, notes):
            seen["pair"] = self._context_backends()
            return

        monkeypatch.setattr(recorder_module.Recorder, "_open_session", _capture)
        recorder_module.probe_context(settings)
        return seen["pair"]

    def test_the_no_x_server_road_is_planned_too(self, monkeypatch):
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        _x_server_is(monkeypatch, xwayland=None)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: "no X server",
        )
        _evdev_can_capture(monkeypatch)
        pair = self._pair_for(monkeypatch, _settings(backend="auto"))
        assert "x11" not in pair, (
            f"the probe planned an X11 context for a session with no X server: {pair}"
        )
        assert "atspi" in pair

    def test_a_session_that_can_capture_nothing_still_reports(self, monkeypatch):
        # Neither backend can serve. The probe must still describe a context
        # rather than raising out of the planning step.
        monkeypatch.setattr(recorder_module.sys, "platform", "linux")
        monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        _x_server_is(monkeypatch, xwayland=None)
        monkeypatch.setattr(
            "pyguitest_recorder.backends.x11.unavailable_reason",
            lambda display=None: "no X server",
        )
        monkeypatch.setattr(
            "pyguitest_recorder.backends.wayland.available", lambda: False
        )
        pair = self._pair_for(monkeypatch, _settings(backend="auto"))
        assert pair == ("x11", "atspi")
