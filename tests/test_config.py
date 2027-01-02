"""Where the config file is found, and what wins when two places disagree.

Defaults with no file at all, the XDG lookup, keys given at the top level
rather than in a section, and the precedence between file and command line
are four separate mechanisms, and they fail in four different ways.
"""

from pathlib import Path

import pytest

from pyguitest_recorder.backends import _keynames
from pyguitest_recorder.config import ConfigError, Settings, config_paths, load_settings
from pyguitest_recorder.config import settings as settings_module


class _FakePlatform:
    """Stands in for the `sys` module, with only `platform` pinned.

    `config.settings` reads `sys.platform` to choose where configuration lives,
    and patching the attribute on the real `sys` would change what `pathlib`,
    `os` and every import does inside the same test. Swapping the module
    reference the one function looks it up on is the narrower move -- the
    shape pyguitest's own `_platform()` seam exists for.
    """

    def __init__(self, platform: str) -> None:
        self.platform = platform


def test_defaults_when_no_file_exists(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    settings, source = load_settings()
    assert source is None
    assert settings.locators == "element"
    assert settings.motion_threshold == 8


def test_xdg_config_home_is_respected(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert config_paths()[0] == tmp_path / "cfg" / "pyguitest-recorder" / "config.toml"


def test_config_home_defaults_under_home(tmp_path, monkeypatch):
    # Path.home() reads USERPROFILE on Windows and ignores HOME, so the
    # platform is pinned rather than inherited: setting HOME and asserting the
    # result followed it was a Linux-only assumption, and it failed on
    # Windows for that reason rather than for a fault in config_paths.
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(settings_module, "sys", _FakePlatform("linux"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert config_paths()[0].is_relative_to(tmp_path / ".config")


def test_config_home_is_appdata_on_windows(tmp_path, monkeypatch):
    # ~/.config is neither conventional nor discoverable on Windows: `~` there
    # is the profile root a user sees in Explorer, and %APPDATA% is the
    # directory Windows itself backs up and roams.
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(settings_module, "sys", _FakePlatform("win32"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert config_paths()[0] == (
        tmp_path / "Roaming" / "pyguitest-recorder" / "config.toml"
    )


def test_xdg_config_home_still_wins_on_windows(tmp_path, monkeypatch):
    # An explicit instruction, and a Cygwin or MSYS2 session that sets it
    # means it -- so the platform default never overrides it.
    monkeypatch.setattr(settings_module, "sys", _FakePlatform("win32"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert config_paths()[0] == tmp_path / "cfg" / "pyguitest-recorder" / "config.toml"


def test_windows_without_appdata_falls_back_rather_than_failing(tmp_path, monkeypatch):
    # %APPDATA% is set on every ordinary login, but a stripped service
    # environment can lack it, and "no config file anywhere" is a worse
    # answer than the path every other platform uses.
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setattr(settings_module, "sys", _FakePlatform("win32"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert config_paths()[0].is_relative_to(tmp_path / ".config")


def test_sections_are_flattened(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text(
        "[analyzer]\nmotion_threshold = 25\n\n[generator]\nlocators = 'absolute'\n"
    )
    settings, source = load_settings(path)
    assert source == path
    assert settings.motion_threshold == 25
    assert settings.locators == "absolute"


def test_a_key_works_under_any_heading_at_all(tmp_path):
    # A section is grouping for whoever reads the file, not a namespace the
    # loader knows the names of. Reading only a fixed list of section names
    # meant a block under any other heading did nothing at all, silently --
    # the newest way for a setting to be ignored without saying so.
    path = tmp_path / "c.toml"
    path.write_text("[my-own-heading]\nmotion_threshold = 25\n")
    settings, _ = load_settings(path)
    assert settings.motion_threshold == 25


def test_an_unknown_key_is_refused_under_any_heading_at_all(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text("[my-own-heading]\nnonsense = 1\n")
    with pytest.raises(ConfigError, match="unknown setting"):
        load_settings(path)


def test_top_level_keys_also_work(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text("record_raw = true\n")
    settings, _ = load_settings(path)
    assert settings.record_raw is True


def test_unknown_key_is_rejected_with_the_known_list(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text("[analyzer]\nnonsense = 1\n")
    with pytest.raises(ConfigError, match="unknown setting"):
        load_settings(path)


def test_malformed_toml_is_reported(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text("[unclosed\n")
    with pytest.raises(ConfigError):
        load_settings(path)


def test_missing_explicit_file_is_an_error(tmp_path):
    with pytest.raises(ConfigError, match="no such configuration file"):
        load_settings(tmp_path / "absent.toml")


@pytest.mark.parametrize("name", ["timeout_factor", "default_timeout", "max_timeout"])
@pytest.mark.parametrize(
    "value", [0.0, -1.0, float("inf"), float("-inf"), float("nan")]
)
def test_a_non_finite_or_non_positive_timeout_setting_is_rejected(name, value):
    # All three feed math.ceil() in the analyzer with nothing else checking
    # them first: inf/nan raises OverflowError/ValueError mid-recording, after
    # capture already happened, and zero or negative produces a nonsensical
    # timeout with no error at all. Caught at construction instead, so it is
    # rejected wherever it can arrive from: a config file, or the command line.
    with pytest.raises(ConfigError, match=name):
        Settings(**{name: value})


@pytest.mark.parametrize(
    "value", [-0.1, -1.0, float("inf"), float("-inf"), float("nan")]
)
def test_a_non_finite_or_negative_event_delay_is_rejected(value):
    # Written straight into the generated connect(...) as a literal, so a
    # negative number reaches time.sleep at replay -- in somebody else's
    # script, long after the flag that caused it -- and inf hangs the replay
    # while nan sleeps for no time at all while looking like a setting.
    with pytest.raises(ConfigError, match="event_delay"):
        Settings(event_delay=value)


@pytest.mark.parametrize("value", ["0.3", True])
def test_a_nonnumeric_event_delay_is_a_config_error_not_a_traceback(value):
    # The TOML route, unlike argparse's type=float, delivers whatever the file
    # says: `event_delay = "0.3"` arrives as a string, and `math.isfinite`
    # raises TypeError on it -- a traceback where the CLI's ConfigError
    # handler prints the diagnostic and exits 2. And TOML's `true` is not one
    # second.
    with pytest.raises(ConfigError, match="event_delay"):
        Settings(event_delay=value)


def test_an_event_delay_of_zero_is_allowed():
    # pyguitest's own unpaced default, asked for deliberately rather than
    # inherited: a value, not a mistake.
    assert Settings(event_delay=0.0).event_delay == 0.0


def test_an_unset_event_delay_stays_unset():
    # None is not zero here: it is "the measured default where the script
    # drives input", which the generator decides, not this dataclass.
    assert Settings().event_delay is None


@pytest.mark.parametrize(
    "value", [0, 0.0, -1.0, float("inf"), float("-inf"), float("nan")]
)
def test_a_degenerate_stop_key_interval_is_rejected(value):
    # Proven by executing it: at or below zero every second press reads as
    # "too slow to be one run" in StopKey.feed, so the stop key can never
    # stop -- while nan, which a TOML file can deliver, fails every comparison
    # and disarms the cadence check instead.
    with pytest.raises(ConfigError, match="stop_key_interval"):
        Settings(stop_key_interval=value)


@pytest.mark.parametrize("value", [0, -1, 1.5, True])
def test_a_stop_key_press_count_below_one_or_not_a_whole_number_is_rejected(value):
    # StopKey clamps a 0 to one press so a hand-built recognizer stays robust,
    # but the announcement built from the *setting* said "Press Escape 0
    # times to stop." -- the Settings refusal is the authoritative one.
    with pytest.raises(ConfigError, match="stop_key_presses"):
        Settings(stop_key_presses=value)


@pytest.mark.parametrize(
    "name",
    [
        "motion_threshold",
        "click_interval",
        "double_click_interval",
        "text_idle",
        "pause_threshold",
    ],
)
@pytest.mark.parametrize(
    "value", [0, 0.0, -1.0, float("inf"), float("-inf"), float("nan")]
)
def test_a_non_positive_analyzer_threshold_is_rejected_by_name(name, value):
    # Each is a bare comparison operand in analyzer/normalize.py, and at zero
    # each grouping rule degenerates rather than switching off -- every
    # press/release a drag, doubles never merging, one TextInput per
    # keystroke, every gap a Pause -- while nan fails every comparison and
    # turns the rule off with nothing to say so.
    with pytest.raises(ConfigError, match=name):
        Settings(**{name: value})


@pytest.mark.parametrize("value", [-0.1, float("inf"), float("nan"), "0.3", True])
def test_a_hover_threshold_below_zero_or_not_a_number_is_rejected(value):
    # Negative would not even reach the documented off switch: it is truthy,
    # so detection stays on while `rested < threshold` is False for every
    # real dwell -- off, arrived at through a spelling nothing documents.
    with pytest.raises(ConfigError, match="hover_threshold"):
        Settings(hover_threshold=value)


def test_a_hover_threshold_of_zero_is_the_documented_off_switch():
    # The one analyzer zero that means something: Normalizer._dwell
    # special-cases a falsy threshold as "hover detection off", and both the
    # field's docstring and config.example.toml promise that spelling.
    assert Settings(hover_threshold=0).hover_threshold == 0


def test_the_analyzer_and_stop_key_defaults_pass_their_own_validation():
    # The refusals exist for values someone set, never for the shipped
    # defaults -- constructing bare Settings is the whole check.
    settings = Settings()
    assert settings.stop_key_presses >= 1
    assert settings.stop_key_interval > 0


def test_a_quoted_threshold_from_a_config_file_is_a_config_error(tmp_path):
    # The TOML route delivers whatever the file says: a quoted "2.0" is a
    # string by the time it reaches validation, and math.isfinite raises
    # TypeError on it -- a traceback where ConfigError prints one line and
    # exits 2.
    path = tmp_path / "quoted.toml"
    path.write_text('[analyzer]\ntext_idle = "2.0"\n')
    with pytest.raises(ConfigError, match="text_idle"):
        load_settings(path)


@pytest.mark.parametrize(
    ("section", "name"),
    [
        ("generator", "max_timeout"),
        ("generator", "event_delay"),
        ("capture", "stop_key_interval"),
        ("analyzer", "text_idle"),
        ("analyzer", "hover_threshold"),
    ],
)
@pytest.mark.parametrize("value", ["1" + "0" * 400, '"5"', "true"])
def test_an_unusable_number_in_a_config_file_is_a_config_error(
    tmp_path, section, name, value
):
    # One setting per validator. A TOML integer has no upper bound, and
    # `math.isfinite` raises OverflowError on one no float can hold.
    path = tmp_path / "unusable.toml"
    path.write_text(f"[{section}]\n{name} = {value}\n")
    with pytest.raises(ConfigError, match=name):
        load_settings(path)


@pytest.mark.parametrize("name", ["screen", "max_waypoints"])
@pytest.mark.parametrize("value", ["5", 1.5, True])
def test_a_whole_number_setting_refuses_anything_else(name, value):
    # A quoted max_waypoints was first compared while generating the script,
    # after the whole interaction had been recorded.
    with pytest.raises(ConfigError, match=name):
        Settings(**{name: value})


@pytest.mark.parametrize("value", [0, -1])
def test_a_max_waypoints_of_zero_or_less_still_means_no_cap(value):
    assert Settings(max_waypoints=value).max_waypoints == value


def test_a_max_timeout_below_default_timeout_is_rejected():
    # Below the floor, min(ceil(wanted), max_timeout) always returns
    # max_timeout -- every inferred wait comes out identical regardless of
    # what the recording actually paused for, with no error to say why.
    with pytest.raises(ConfigError, match="max_timeout"):
        Settings(default_timeout=30.0, max_timeout=10.0)


def test_a_max_timeout_equal_to_default_timeout_is_allowed():
    # Collapsing every wait to one number on purpose is unusual but valid --
    # only strictly below the floor is a mistake this can catch.
    Settings(default_timeout=10.0, max_timeout=10.0)


@pytest.mark.parametrize("motion", ["recorded", "verbatim"])
def test_motion_recorded_or_verbatim_without_record_motion_is_rejected(motion):
    # Without record_motion there is no route in the recording for either
    # value to render -- every move comes out as a plain teleport, silently,
    # which is not what setting motion asked for.
    #
    # Asked of a capturing run specifically. Construction no longer refuses
    # it, because `--regenerate` renders a recording whose motion was captured
    # long before these settings existed -- see `validate_motion_for_capture`.
    with pytest.raises(ConfigError, match="record_motion"):
        Settings(motion=motion, record_motion=False).validate_motion_for_capture()


@pytest.mark.parametrize("motion", ["recorded", "verbatim"])
def test_motion_without_record_motion_constructs_for_a_regenerate(motion):
    # The combination recipes.md recommends for a regenerate: rendering a
    # recorded route from a session that already holds one. It used to be
    # refused at construction, so the only spelling that worked was passing a
    # capture flag to a run that captures nothing.
    settings = Settings(motion=motion, record_motion=False)
    assert settings.motion == motion


@pytest.mark.parametrize("motion", ["recorded", "verbatim"])
def test_motion_recorded_or_verbatim_with_record_motion_is_allowed(motion):
    Settings(motion=motion, record_motion=True)


def test_motion_natural_needs_no_record_motion():
    # "natural" reshapes a move's own two endpoints; it never reads a
    # recorded route, so it has nothing to be starved of.
    Settings(motion="natural", record_motion=False)


def test_check_key_equal_to_stop_key_is_rejected():
    # The stop key is consumed before normalization ever sees it, so a press
    # completing the stop sequence can never register as a check.
    with pytest.raises(ConfigError, match="stop_key"):
        Settings(check_key="ctrl+1", stop_key="ctrl+1")


def test_check_key_equal_to_stop_key_is_rejected_regardless_of_modifier_case():
    with pytest.raises(ConfigError, match="stop_key"):
        Settings(check_key="Ctrl+1", stop_key="ctrl+1")


def test_an_empty_check_key_is_exempt_from_the_stop_key_check():
    # Empty already means "off" on its own terms -- see check_key's docstring.
    Settings(check_key="", stop_key="ctrl+1")


def test_check_key_different_from_stop_key_is_allowed():
    Settings(check_key="ctrl+1", stop_key="Escape")


def test_a_custom_header_with_include_header_false_is_rejected():
    # _assemble only ever reads self.header from inside `if include_header`,
    # so with it off the text would be silently dropped from every script.
    with pytest.raises(ConfigError, match="include_header"):
        Settings(header="# Copyright 2026 Example Corp", include_header=False)


def test_an_empty_header_with_include_header_false_is_allowed():
    # Nothing to discard -- the ordinary way to ask for a bare script.
    Settings(header="", include_header=False)


def test_a_custom_header_with_include_header_true_is_allowed():
    Settings(header="# Copyright 2026 Example Corp", include_header=True)


def test_an_invalid_timeout_setting_in_a_config_file_is_rejected(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text("max_timeout = 0.0\n")
    with pytest.raises(ConfigError, match="max_timeout"):
        load_settings(path)


def test_an_invalid_timeout_setting_from_the_command_line_is_rejected():
    # The command line is the other place these can arrive from, and it is
    # not caught by validating only what a config file parses -- Settings()
    # rejects it at construction regardless of caller.
    with pytest.raises(ConfigError, match="timeout_factor"):
        Settings().merged(timeout_factor=float("inf"))


def test_command_line_overrides_the_file():
    settings = Settings(locators="absolute", motion_threshold=25)
    merged = settings.merged(locators="element", display=None)
    assert merged.locators == "element"
    assert merged.motion_threshold == 25


def test_none_overrides_are_ignored():
    settings = Settings(display=":1")
    assert settings.merged(display=None).display == ":1"


def test_the_check_key_is_configurable(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[analyzer]\ncheck_key = "F10"\n')
    settings, _ = load_settings(path)
    assert settings.check_key == "F10"


def test_click_via_is_configurable_and_defaults_to_auto(tmp_path):
    assert Settings().click_via == "auto"
    path = tmp_path / "config.toml"
    path.write_text('[generator]\nclick_via = "pointer"\n')
    settings, _ = load_settings(path)
    assert settings.click_via == "pointer"


def test_exclude_windows_defaults_empty_and_accepts_a_toml_array(tmp_path):
    assert Settings().exclude_windows == ()
    path = tmp_path / "config.toml"
    path.write_text('[privacy]\nexclude_windows = ["*Bitwarden*", "signal"]\n')
    settings, _ = load_settings(path)
    # Normalized to the tuple the field declares, whatever TOML handed over.
    assert settings.exclude_windows == ("*Bitwarden*", "signal")


def test_exclude_windows_from_the_command_line_list_is_normalized_too():
    merged = Settings().merged(exclude_windows=["*Vault*"])
    assert merged.exclude_windows == ("*Vault*",)


def test_an_empty_exclude_pattern_is_refused_by_name():
    # Empty matches nothing under fnmatch while reading like "everything".
    with pytest.raises(ConfigError, match="exclude_windows"):
        Settings(exclude_windows=("",))


def test_a_non_string_exclude_pattern_is_refused_at_load_time(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("[privacy]\nexclude_windows = [3]\n")
    with pytest.raises(ConfigError, match="exclude_windows"):
        load_settings(path)


@pytest.mark.parametrize("value", ['"*Bitwarden*"', '"*"', "3", "true"])
def test_exclude_windows_that_is_not_an_array_is_refused(tmp_path, value):
    # `exclude_windows = "*Bitwarden*"` where an array was meant. A string is
    # iterable, so it was walked a character at a time, and its first
    # character is `*` -- which matches every window, so the whole recording
    # was discarded under a clean exit.
    path = tmp_path / "config.toml"
    path.write_text(f"[privacy]\nexclude_windows = {value}\n")
    with pytest.raises(ConfigError, match="must be a list of patterns"):
        load_settings(str(path))


def test_exclude_windows_given_as_a_string_in_code_is_refused_too():
    with pytest.raises(ConfigError, match="must be a list of patterns"):
        Settings(exclude_windows="*Vault*")


def test_exclude_windows_with_record_raw_is_a_self_defeating_combination():
    # The raw stream is captured before windows are resolved, so it keeps
    # everything exclusion promised to withhold; a session file carrying both
    # would look scrubbed while being nothing of the kind.
    with pytest.raises(ConfigError, match="record_raw"):
        Settings(exclude_windows=("*Vault*",), record_raw=True)


def test_sensitive_with_record_raw_is_a_self_defeating_combination():
    """The same false impression as the exclusion case, one promise over.

    `sensitive` is decided by the normalizer; the raw stream is captured
    before it runs. So a session file written with both carried `keysym` and
    `text` per event -- the password reassemblable straight out of
    `recording.raw` -- while the flag asked for the opposite.
    """
    with pytest.raises(ConfigError, match="record_raw"):
        Settings(sensitive=True, record_raw=True)


def test_sensitive_with_record_raw_is_refused_at_load_time_too(tmp_path):
    # Not only from the constructor: the pair is just as reachable from a
    # config file, where nobody is watching argparse reject it.
    path = tmp_path / "config.toml"
    path.write_text("[privacy]\nsensitive = true\nrecord_raw = true\n")
    with pytest.raises(ConfigError, match="record_raw"):
        load_settings(path)


def test_sensitive_and_record_raw_are_each_usable_alone():
    # Only the combination is refused. Either one by itself is a supported
    # configuration and must stay one.
    assert Settings(sensitive=True).sensitive is True
    assert Settings(record_raw=True).record_raw is True


def test_every_error_the_package_hands_a_caller_is_exported() -> None:
    """A caller who cannot name an exception cannot catch it.

    `ConfigError` is why this is not hypothetical: `Settings` is in the
    package `__all__` and Settings validation raises `ConfigError` from ten
    places, so before this a caller could construct the exported class but
    not handle what constructing it raises -- they had to reach into
    `pyguitest_recorder.config.settings`, a module path this package reserves
    the right to move. `CaptureUnavailable` is the same shape one layer out:
    `choose_backend` raises it and `Recorder` reaches that during its own
    construction, so it is the first thing a library caller meets on a
    machine with no usable capture path.

    Asked as an invariant rather than three assertions, because naming cases
    individually is what let them be missed: pyguitest's own export test had
    three hand-written cases and a fourth exception still slipped through.
    An exception genuinely internal to this package should take a leading
    underscore rather than be left out of `__all__`.
    """
    import importlib
    import inspect
    import pkgutil

    import pyguitest_recorder

    found: dict[str, str] = {}
    for mod_info in pkgutil.walk_packages(
        pyguitest_recorder.__path__, pyguitest_recorder.__name__ + "."
    ):
        try:
            mod = importlib.import_module(mod_info.name)
        except Exception:  # noqa: BLE001 - a backend whose deps are absent here
            continue
        for name, obj in vars(mod).items():
            if (
                not name.startswith("_")
                and inspect.isclass(obj)
                and issubclass(obj, BaseException)
                and obj.__module__ == mod.__name__
            ):
                found[name] = mod_info.name

    assert found, "found no exceptions to check"
    missing = sorted(set(found) - set(pyguitest_recorder.__all__))
    assert not missing, (
        "raised by the package but unimportable from it: "
        f"{ {n: found[n] for n in missing} }"
    )


@pytest.mark.parametrize(
    ("field", "value", "said"),
    [
        ("comments", "false", "true or false"),
        ("debug", 1, "true or false"),
        ("locators", "elements", "element, relative, absolute"),
        ("motion", 3, "teleport"),
        ("header", 7, "text"),
        ("output", False, "text"),
        ("stop_key", 5, "text"),
    ],
)
def test_a_value_of_the_wrong_kind_is_refused_by_name(field, value, said):
    with pytest.raises(ConfigError, match=rf"{field}.*{said}"):
        Settings(**{field: value})


@pytest.mark.parametrize(
    ("spec", "said"),
    [
        ("Esc", "'Escape'"),
        ("escape", "'Escape'"),
        ("ctrl+PageUp", "'Prior'"),
        ("ctl+F1", "'ctl' is not a modifier"),
        ("", "names no key"),
    ],
)
def test_a_stop_key_nothing_can_press_is_refused(monkeypatch, spec, said):
    # The library's own answer, given for it: a host without libxkbcommon has
    # nothing to ask, and then refuses nothing.
    monkeypatch.setattr(_keynames, "_is_keysym", lambda name: False)
    with pytest.raises(ConfigError, match=said):
        Settings(stop_key=spec)


@pytest.mark.parametrize("spec", ["F12", "ctrl+Page_Up", "super+q", "1"])
def test_a_real_stop_key_is_accepted(spec):
    assert Settings(stop_key=spec).stop_key == spec


@pytest.mark.parametrize(
    ("platform", "accepted"), [("linux", True), ("win32", False), ("darwin", False)]
)
def test_an_x11_only_stop_key_is_accepted_only_where_it_can_arrive(
    monkeypatch, platform, accepted
):
    """The Windows and macOS backends never emit `Cyrillic_ef`; X11 does.

    Only the validator's view of the platform is replaced, so every host
    checks all three answers.
    """
    monkeypatch.setattr(_keynames, "sys", _FakePlatform(platform))
    # By name, `xrecord` reads an X server on every one of them.
    named = Settings(stop_key="Cyrillic_ef", backend="xrecord")
    assert named.stop_key == "Cyrillic_ef"
    if accepted:
        assert Settings(stop_key="Cyrillic_ef").stop_key == "Cyrillic_ef"
    else:
        with pytest.raises(ConfigError, match="'Cyrillic_ef' is not a key name"):
            Settings(stop_key="Cyrillic_ef")


def test_without_libxkbcommon_an_unknown_key_name_is_let_through(monkeypatch):
    monkeypatch.setattr(_keynames, "sys", _FakePlatform("linux"))
    monkeypatch.setattr(_keynames, "_is_keysym", lambda name: None)
    assert Settings(stop_key="Cyrillic_ef").stop_key == "Cyrillic_ef"
