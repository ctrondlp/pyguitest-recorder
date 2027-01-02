"""The event model: what each event carries, and what survives storage.

Serialisation is checked rather than assumed, because a recording is meant to
outlive the script generated from it: a field dropped in the round trip is a
decision lost between two renders of the same session.
"""

import json
import sys

import pytest

from pyguitest_recorder.model import (
    Assertion,
    Click,
    Drag,
    ElementRef,
    Environment,
    HotKey,
    MouseMove,
    Origin,
    Recording,
    Target,
    TextInput,
    WindowRef,
    describe_assertion,
    event_from_dict,
)
from pyguitest_recorder.model.recording import FORMAT_VERSION


def test_describe_assertion_text_reads_the_recorded_value():
    element = ElementRef(role="label", name="Status")
    assertion = Assertion(
        check="text", target=Target(x=1, y=2, element=element), expected="Saved"
    )
    assert describe_assertion(assertion) == "'Status' reads 'Saved'"


def test_describe_assertion_text_redacts_a_sensitive_value_by_default():
    element = ElementRef(role="password text", name="Password")
    assertion = Assertion(
        check="text",
        target=Target(x=1, y=2, element=element),
        expected="hunter2",
        sensitive=True,
    )
    described = describe_assertion(assertion)
    assert described == "'Password' matches the recorded value"
    assert "hunter2" not in described


def test_describe_assertion_text_can_show_a_sensitive_value_when_asked():
    element = ElementRef(role="password text", name="Password")
    assertion = Assertion(
        check="text",
        target=Target(x=1, y=2, element=element),
        expected="hunter2",
        sensitive=True,
    )
    described = describe_assertion(assertion, redact_sensitive=False)
    assert described == "'Password' reads 'hunter2'"


def test_describe_assertion_checked():
    element = ElementRef(role="check box", name="Read only")
    on = Assertion(
        check="checked", target=Target(x=1, y=2, element=element), expected=True
    )
    off = Assertion(
        check="checked", target=Target(x=1, y=2, element=element), expected=False
    )
    assert describe_assertion(on) == "'Read only' is checked"
    assert describe_assertion(off) == "'Read only' is not checked"


def test_describe_assertion_showing():
    element = ElementRef(role="push button", name="Undo")
    assertion = Assertion(check="showing", target=Target(x=1, y=2, element=element))
    assert describe_assertion(assertion) == "'Undo' is showing"


def test_describe_assertion_window(window):
    assertion = Assertion(check="window", target=Target(x=1, y=2, window=window))
    assert describe_assertion(assertion) == f"the {window.title!r} window is open"


def test_describe_assertion_nothing_identified():
    assertion = Assertion(check="nothing", target=Target(x=7, y=8))
    described = describe_assertion(assertion)
    assert "(7, 8)" in described
    assert "neither an element nor a window" in described


def test_describe_assertion_with_no_element_names_the_check_type():
    for check in ("text", "checked", "showing"):
        assertion = Assertion(check=check, target=Target(x=1, y=2))
        assert "had no element to make it against" in describe_assertion(assertion)


def test_describe_assertion_window_with_no_window_or_title():
    no_window = Assertion(check="window", target=Target(x=1, y=2))
    blank_title = Assertion(
        check="window", target=Target(x=1, y=2, window=WindowRef(title=""))
    )
    assert "had no window to make it against" in describe_assertion(no_window)
    assert "had no window to make it against" in describe_assertion(blank_title)


def test_target_relative_uses_window_origin(window):
    target = Target(x=420, y=315, window=window)
    assert target.relative == (320, 265)


def test_target_relative_is_none_without_geometry():
    target = Target(x=1, y=2, window=WindowRef(title="x"))
    assert target.relative is None


def test_event_round_trip_preserves_context(window, save_button):
    click = Click(
        timestamp=1.5,
        delay=0.25,
        target=Target(x=10, y=20, window=window, element=save_button),
        count=2,
    )
    rebuilt = event_from_dict(click.to_dict())
    assert isinstance(rebuilt, Click)
    assert rebuilt.count == 2
    assert rebuilt.target.window.app_id == "org.example.App"
    assert rebuilt.target.window.geometry == (100, 50, 800, 600)
    assert rebuilt.target.element == save_button


def test_expanded_round_trips_through_to_dict_and_back():
    # _rebuild lists ElementRef's fields by hand rather than reading them off
    # the dataclass, so a field added there is not a field this reconstructs
    # for free -- save_button above carries no state either way and would
    # not have caught expanded being silently dropped on the way back in.
    row = ElementRef(role="tree item", name="Documents", expanded=True)
    click = Click(target=Target(x=1, y=2, element=row))
    rebuilt = event_from_dict(click.to_dict())
    assert isinstance(rebuilt, Click)
    assert rebuilt.target.element.expanded is True


def test_selectable_round_trips_through_to_dict_and_back():
    tab = ElementRef(role="page tab", name="Tree", actions=(), selectable=True)
    click = Click(target=Target(x=1, y=2, element=tab))
    rebuilt = event_from_dict(click.to_dict())
    assert isinstance(rebuilt, Click)
    assert rebuilt.target.element.selectable is True


def test_prior_text_round_trips_through_to_dict_and_back():
    # What a field held decides how the run is rendered -- so a `prior_text`
    # lost on the way back in is a `--regenerate` that silently replaces a
    # field's value where the original generation typed into it.
    typed = TextInput(text=" world", prior_text="Hello")
    rebuilt = event_from_dict(typed.to_dict())
    assert isinstance(rebuilt, TextInput)
    assert rebuilt.prior_text == "Hello"


def test_an_empty_prior_text_survives_as_empty_not_as_unknown():
    # The two answers that must not be confused: "" is a field that was read
    # and held nothing, None is one that was never read.
    rebuilt = event_from_dict(TextInput(text="Ada", prior_text="").to_dict())
    assert rebuilt.prior_text == ""
    rebuilt = event_from_dict(TextInput(text="Ada").to_dict())
    assert rebuilt.prior_text is None


def test_a_prior_text_that_is_not_a_string_is_refused():
    data = TextInput(text="Ada", prior_text="Hello").to_dict()
    data["prior_text"] = 17
    with pytest.raises(ValueError, match="prior_text"):
        event_from_dict(data)


def test_target_reason_round_trips_through_to_dict_and_back():
    # _rebuild lists Target's fields by hand (same hazard as expanded above),
    # so reason has to be reconstructed explicitly or it is silently dropped.
    click = Click(
        target=Target(
            x=1,
            y=2,
            element=None,
            reason="belonged to another process (pid 3168, not pid 7831)",
        )
    )
    rebuilt = event_from_dict(click.to_dict())
    assert isinstance(rebuilt, Click)
    assert (
        rebuilt.target.reason == "belonged to another process (pid 3168, not pid 7831)"
    )
    assert rebuilt.target.element is None


def test_a_named_target_round_trips_with_no_reason(save_button):
    click = Click(target=Target(x=1, y=2, element=save_button))
    rebuilt = event_from_dict(click.to_dict())
    assert rebuilt.target.reason is None


def test_window_with_ambiguous_app_id_round_trips(save_button):
    ambiguous = WindowRef(app_id="plasmashell", app_id_ambiguous=True)
    click = Click(timestamp=0, delay=0, target=Target(x=1, y=2, window=ambiguous))
    rebuilt = event_from_dict(click.to_dict())
    assert rebuilt.target.window.app_id_ambiguous is True


def test_ambiguous_app_id_alone_is_not_addressable():
    assert not WindowRef(app_id="plasmashell", app_id_ambiguous=True).addressable


def test_ambiguous_app_id_with_a_title_is_still_addressable():
    assert WindowRef(
        title="Kickoff", app_id="plasmashell", app_id_ambiguous=True
    ).addressable


def test_unambiguous_app_id_is_addressable():
    assert WindowRef(app_id="plasmashell", app_id_ambiguous=False).addressable


def test_hotkey_keys_round_trip_as_tuple():
    rebuilt = event_from_dict(HotKey(keys=("ctrl", "s")).to_dict())
    assert rebuilt.keys == ("ctrl", "s")


def test_a_drag_route_round_trips_as_points(window):
    # A gesture's path is a list of the same points every other event carries,
    # and it has to come back as one: a drag that loses its route on the way
    # through storage replays as a straight line.
    drag = Drag(
        timestamp=1.0,
        start=Target(x=10, y=10, window=window),
        end=Target(x=200, y=90, window=window),
        route=(
            Target(x=60, y=40, window=window),
            Target(x=120, y=70, window=window),
        ),
    )
    rebuilt = event_from_dict(drag.to_dict())
    assert isinstance(rebuilt, Drag)
    assert [(point.x, point.y) for point in rebuilt.route] == [(60, 40), (120, 70)]
    assert rebuilt.route[0].window.app_id == "org.example.App"


def test_origin_survives_round_trip():
    rebuilt = event_from_dict(TextInput(text="x", origin=Origin.MANUAL).to_dict())
    assert rebuilt.origin is Origin.MANUAL


def test_recording_round_trip(tmp_path, window):
    recording = Recording(environment=Environment(session_type="x11", xwayland=True))
    recording.add(Click(timestamp=0.0, target=Target(x=1, y=2, window=window)))
    recording.add(Click(timestamp=2.0, target=Target(x=3, y=4, window=window)))
    path = recording.save(tmp_path / "r.json")

    loaded = Recording.load(path)
    assert len(loaded.events) == 2
    assert loaded.environment.xwayland is True
    assert loaded.events[1].delay == pytest.approx(2.0)


def test_add_fills_in_delay_from_previous_event():
    recording = Recording()
    recording.add(Click(timestamp=1.0, target=Target(x=0, y=0)))
    second = recording.add(Click(timestamp=3.5, target=Target(x=0, y=0)))
    assert second.delay == pytest.approx(2.5)


def test_future_format_is_refused():
    with pytest.raises(ValueError, match="newer than this recorder"):
        Recording.from_dict({"format": FORMAT_VERSION + 1})


def test_a_non_object_event_entry_raises_a_clear_error():
    with pytest.raises(ValueError, match="not an object"):
        event_from_dict("just a string")  # type: ignore[arg-type]


def test_an_event_with_no_kind_raises_a_clear_error():
    with pytest.raises(ValueError, match="no 'kind'"):
        event_from_dict({"timestamp": 1.0})


def test_an_event_with_an_unknown_kind_raises_a_clear_error():
    with pytest.raises(ValueError, match="unknown event kind 'not_a_real_kind'"):
        event_from_dict({"kind": "not_a_real_kind"})


def test_a_malformed_target_raises_a_clear_error_naming_the_event_kind():
    # Target.x/y are required. A hand-edited recording missing one used to
    # surface as a bare KeyError three calls of indirection down in _rebuild
    # -- `--regenerate` is meant to support exactly this kind of editing, so
    # the failure has to name what went wrong.
    with pytest.raises(ValueError, match="malformed 'click' event"):
        event_from_dict({"kind": "click", "timestamp": 1.0, "target": {"y": 2}})


def test_a_required_field_missing_entirely_raises_a_clear_error():
    # MouseMove.target has no default, so an event with none at all used to
    # surface as a bare TypeError from the dataclass constructor.
    with pytest.raises(ValueError, match="malformed 'mouse_move' event"):
        event_from_dict({"kind": "mouse_move", "timestamp": 1.0})


def test_a_malformed_chord_raises_a_clear_error_instead_of_a_type_error():
    # `keys` was the one field the error translation did not cover: it was
    # converted with `tuple(...)` *after* that try block, so `"keys": 5` and
    # `"keys": null` escaped as a bare TypeError -- past `main()`'s `except
    # ValueError`, giving a traceback and exit 1 where `--regenerate` promises
    # the message and exit 2. The two shapes on the right were worse than a
    # crash: `tuple("ctrl+c")` is six keys of one character each and
    # `tuple({"ctrl": 1})` is `("ctrl",)`, both accepted in silence.
    for bad in (5, None, "ctrl+c", {"ctrl": 1}, [1, 2]):
        with pytest.raises(ValueError, match="malformed 'hotkey' event"):
            event_from_dict({"kind": "hotkey", "timestamp": 1.0, "keys": bad})


def test_a_well_formed_chord_still_round_trips():
    # Refusing the shapes above must not cost the working one: a chord written
    # as its serialized list comes back as the tuple the model holds.
    event = event_from_dict({"kind": "hotkey", "timestamp": 1.0, "keys": ["ctrl", "s"]})
    assert event.keys == ("ctrl", "s")


def test_an_event_with_no_timestamp_raises_a_clear_error():
    # `Event.timestamp` defaults to 0.0 for one built in memory, which read a
    # missing one as "the recording began here" -- over the field this model
    # orders events by, in a file `--regenerate` invites people to edit.
    with pytest.raises(ValueError, match="no 'timestamp'"):
        event_from_dict({"kind": "mouse_move", "target": {"x": 1, "y": 2}})


def test_a_non_numeric_timestamp_raises_a_clear_error():
    # It used to reach Recording.from_dict's sort and raise TypeError from
    # comparing a float to a str -- outside the ValueError contract that
    # method documents for a malformed file.
    with pytest.raises(ValueError, match="'timestamp' is not a number"):
        event_from_dict(
            {"kind": "mouse_move", "timestamp": "3.0", "target": {"x": 1, "y": 2}}
        )


def test_a_boolean_timestamp_is_not_a_number():
    # `isinstance(True, int)` is True in Python, and a bool in this field is
    # somebody's hand-edited file meaning something no reader can guess.
    with pytest.raises(ValueError, match="'timestamp' is not a number"):
        event_from_dict(
            {"kind": "mouse_move", "timestamp": True, "target": {"x": 1, "y": 2}}
        )


def test_a_non_finite_timestamp_raises_a_clear_error():
    # NaN compares false to everything, itself included, so a file with one
    # sorts into an order nothing can explain.
    for value in (float("nan"), float("inf")):
        with pytest.raises(ValueError, match="not a finite number"):
            event_from_dict(
                {"kind": "mouse_move", "timestamp": value, "target": {"x": 1, "y": 2}}
            )


def test_an_integer_too_large_for_a_float_is_a_value_error_not_an_overflow():
    # `10**1000` is valid JSON, and `math.isfinite` converts an int to a float
    # before it looks: it raised OverflowError, outside the ValueError that
    # `from_dict` and `--regenerate` document and catch. Both entry points are
    # checked, and the message must stay readable rather than quote a
    # thousand digits.
    huge = 10**1000
    with pytest.raises(ValueError, match="not a finite number") as raised:
        event_from_dict(
            {"kind": "mouse_move", "timestamp": huge, "target": {"x": 1, "y": 2}}
        )
    assert len(str(raised.value)) < 120
    with pytest.raises(ValueError, match="not a finite number"):
        Recording.from_dict(
            {
                "events": [
                    {
                        "kind": "mouse_move",
                        "timestamp": huge,
                        "target": {"x": 1, "y": 2},
                    }
                ]
            }
        )


def test_recording_from_dict_rejects_a_non_object_top_level():
    with pytest.raises(ValueError, match="not a JSON object"):
        Recording.from_dict(["not", "an", "object"])  # type: ignore[arg-type]


def test_recording_from_dict_rejects_a_non_list_events_field():
    with pytest.raises(ValueError, match="'events' is not a list"):
        Recording.from_dict({"events": "oops"})


def test_recording_from_dict_names_which_event_index_is_malformed():
    with pytest.raises(ValueError, match=r"event #1: malformed 'click' event"):
        Recording.from_dict(
            {
                "events": [
                    {"kind": "click", "timestamp": 1.0, "target": {"x": 1, "y": 2}},
                    {"kind": "click", "timestamp": 2.0, "target": {"y": 2}},
                ]
            }
        )


def test_recording_from_dict_rejects_an_environment_that_is_not_an_object():
    # The contract `from_dict` documents covers every field, and this one was
    # left out: `Environment.from_dict` called `.get` on whatever it was
    # handed, so `"environment": "nonsense"` raised AttributeError past
    # `main()`'s `except ValueError` -- a traceback and exit 1 where the
    # promised message and exit 2 belong. Found reviewing the load path.
    with pytest.raises(ValueError, match="'environment' is not an object"):
        Recording.from_dict({"environment": "nonsense"})


def test_recording_from_dict_rejects_a_non_numeric_started_at():
    # `"started_at": "3.0"` used to be stored on a float field and written
    # back out unchanged -- silently, unlike the event timestamps checked
    # beside it.
    with pytest.raises(ValueError, match="'started_at' is not a number"):
        Recording.from_dict({"started_at": "3.0"})
    with pytest.raises(ValueError, match="'started_at' is not a number"):
        Recording.from_dict({"started_at": True})


def test_recording_from_dict_rejects_a_non_list_raw():
    # `list("x")` is one element per character, so a wrong type here used to
    # load as corrupt raw data rather than as a refusal -- and the raw stream
    # is the one field whose whole purpose is fidelity.
    with pytest.raises(ValueError, match="'raw' is not a list"):
        Recording.from_dict({"raw": "nonsense"})


def test_recording_from_dict_rejects_a_format_that_is_not_a_whole_number():
    # The one field the load contract still let through: `"format": "1"` --
    # a quoted version, which is what a hand-edited file and a strict JSON
    # writer both produce -- reached `version > FORMAT_VERSION` and raised
    # `TypeError: '>' not supported between instances of 'str' and 'int'`.
    # `main()` catches only ValueError, so the first line a reader would edit
    # gave a traceback and exit 1 rather than `pyguitest-recorder: ...` and
    # exit 2. `true` was worse: an int subclass, so it loaded as format 1.
    for bad in ("1", None, True, 1.5, []):
        with pytest.raises(ValueError, match="'format' is not a whole number"):
            Recording.from_dict({"format": bad})


def test_recording_from_dict_rejects_a_negative_format():
    # Only "newer than this recorder" was refused, so -1 loaded as a valid
    # recording. A format is a number compared against, not a measurement:
    # there is no reading under which a negative one means anything.
    with pytest.raises(ValueError, match="not a format version"):
        Recording.from_dict({"format": -1})


def test_recording_from_dict_rejects_a_number_too_large_to_be_one():
    # `10**1000` passes the int check and then raises OverflowError inside
    # `float()` -- outside the ValueError the load contract promises and the
    # CLI catches, so it reached the user as a traceback.
    with pytest.raises(ValueError, match="too large to be a number"):
        Recording.from_dict({"started_at": 10**1000})


def test_recording_from_dict_validates_the_items_of_its_list_fields():
    # A list of the wrong *thing* used to load cleanly, sit in a typed field
    # holding something else, and be written straight back out.
    with pytest.raises(ValueError, match=r"'capabilities'\[0\] is not a str"):
        Recording.from_dict({"environment": {"capabilities": [1]}})
    with pytest.raises(ValueError, match=r"'notes'\[1\] is not a str"):
        Recording.from_dict({"environment": {"notes": ["fine", {}]}})
    with pytest.raises(ValueError, match=r"'raw'\[0\] is not a dict"):
        Recording.from_dict({"raw": ["event"]})


def test_a_screen_entry_holding_a_boolean_is_refused():
    # `int(True)` is 1 and `float(True)` is 1.0, so this coerced to a screen
    # at index 1 -- a geometry nobody wrote -- rather than being refused.
    with pytest.raises(ValueError, match="holds a boolean"):
        Recording.from_dict({"environment": {"screens": [[True, 1920, 1080, 1.0]]}})


def test_recording_from_dict_rejects_a_malformed_environment_field():
    # Every member is read through the same check, so a hand-edited one fails
    # naming itself rather than as whatever it broke when it was first used.
    with pytest.raises(ValueError, match="'capabilities' is not a list"):
        Recording.from_dict({"environment": {"capabilities": "POINTER"}})
    with pytest.raises(ValueError, match="a 'screens' entry is not"):
        Recording.from_dict({"environment": {"screens": [1]}})
    with pytest.raises(ValueError, match="a 'screens' entry is not four numbers"):
        Recording.from_dict({"environment": {"screens": [[0, None, 1080, 1.0]]}})


def test_a_screen_entry_with_a_non_finite_scale_is_refused():
    # The scale is the one field kept as a float, so it is the one that can
    # arrive from `json.loads` as NaN or Infinity (both are tokens Python's
    # decoder accepts) -- and `float(entry[3])` passed them straight into a
    # field everything downstream does arithmetic with, undercutting the
    # finiteness the neighbouring validation (an event's timestamp) insists
    # on.
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="not a finite number"):
            Recording.from_dict({"environment": {"screens": [[0, 1920, 1080, bad]]}})


def test_an_environment_with_screens_round_trips():
    # `screens` holds tuples in memory and lists on disk, and the scale is a
    # float where the rest are ints: this pins the coercion on the way back
    # in, on an environment that actually has a screen to carry.
    recording = Recording(environment=Environment(screens=[(0, 1920, 1080, 1.0)]))
    rebuilt = Recording.from_dict(recording.to_dict())
    assert rebuilt.environment.screens == [(0, 1920, 1080, 1.0)]
    assert rebuilt.started_at == recording.started_at


def test_element_addressable_requires_a_name():
    assert ElementRef(role="push button", name="Save").addressable
    assert not ElementRef(role="push button").addressable


def test_element_clickable_matches_pyguitests_atspi_fallback():
    # AtspiBackend.Element.click() matches whichever action is named "click"
    # or "press", case-insensitively -- see the sibling test below for the
    # separate UIA vocabulary clickable also recognises.
    assert ElementRef(role="push button", name="Save", actions=("click",)).clickable
    assert ElementRef(role="push button", name="OK", actions=("Press",)).clickable
    assert not ElementRef(role="label", name="Office", actions=()).clickable
    assert not ElementRef(role="label", name="Status", actions=("expand",)).clickable


def test_element_clickable_recognises_uias_own_action_names():
    # Measured live on the win32 probe window: every interactive UIA control
    # publishes "invoke" and/or "do default action", never "click" or
    # "press" -- the vocabulary AtspiBackend.Element.click() answers to is a
    # GTK/AT-SPI one, and UIA's Element.click() tries "invoke", "toggle" and
    # "do default action" instead, in that order. Checking only the first
    # pair meant clickable read False for literally every element on
    # Windows, and every click recorded there fell to a coordinate.
    assert ElementRef(
        role="push button", name="Click Me", actions=("do default action", "invoke")
    ).clickable
    assert ElementRef(
        role="check box",
        name="Enable feature",
        actions=("do default action", "invoke", "toggle"),
    ).clickable
    assert not ElementRef(role="label", name="Status", actions=("select",)).clickable


def test_element_clickable_defaults_true_when_actions_were_never_recorded():
    # None means "predates this field", not "confirmed no actions".
    assert ElementRef(role="push button", name="Save").clickable
    assert ElementRef(role="push button", name="Save", actions=None).clickable


def test_element_actions_round_trip(window):
    element = ElementRef(role="label", name="Office", actions=())
    click = Click(target=Target(x=1, y=2, window=window, element=element))
    rebuilt = event_from_dict(click.to_dict())
    assert rebuilt.target.element.actions == ()
    assert not rebuilt.target.element.clickable


def test_a_check_round_trips(window, save_button):
    check = Assertion(
        timestamp=3.5,
        check="text",
        target=Target(x=1, y=2, window=window, element=save_button),
        expected="Saved",
        sensitive=True,
    )
    rebuilt = event_from_dict(check.to_dict())
    assert rebuilt.check == "text"
    assert rebuilt.expected == "Saved"
    assert rebuilt.sensitive is True
    assert rebuilt.target.element.name == "Save"


def test_save_does_not_leave_a_temp_file_behind(tmp_path, window):
    recording = Recording()
    recording.add(Click(timestamp=0.0, target=Target(x=1, y=2, window=window)))
    path = recording.save(tmp_path / "r.json")
    assert list(tmp_path.iterdir()) == [path]


def test_save_leaves_the_previous_file_untouched_if_the_write_fails(
    tmp_path, window, monkeypatch
):
    # A crash or interrupt mid-write must not corrupt the file that was
    # already there -- write-then-rename means the old file (or nothing)
    # survives, never a truncated one.
    path = tmp_path / "r.json"
    path.write_text('{"format": 1, "events": []}', encoding="utf-8")

    recording = Recording()
    recording.add(Click(timestamp=0.0, target=Target(x=1, y=2, window=window)))

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("pyguitest_recorder.model.recording.os.replace", boom)
    with pytest.raises(OSError, match="disk full"):
        recording.save(path)

    assert path.read_text(encoding="utf-8") == '{"format": 1, "events": []}'
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_save_writes_through_a_symlink_rather_than_replacing_it(tmp_path, window):
    # `os.replace` replaces the *link*, so saving over a `latest.json`
    # symlink swapped it for a regular file and left the file it named
    # untouched -- the same silent no-op `cli._write_script` fixed for the
    # generated script beside the session file.
    real = tmp_path / "session.json"
    real.write_text("{}", encoding="utf-8")
    link = tmp_path / "latest.json"
    link.symlink_to(real)
    recording = Recording()
    recording.add(Click(timestamp=0.0, target=Target(x=1, y=2, window=window)))
    recording.save(link)
    assert link.is_symlink(), "the link itself was replaced"
    assert json.loads(real.read_text(encoding="utf-8"))["format"] == FORMAT_VERSION


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_save_through_a_symlink_to_a_missing_file_creates_what_it_names(
    tmp_path, window
):
    # A reader of the link expects the recording to appear where it points.
    real = tmp_path / "not-yet.json"
    link = tmp_path / "latest.json"
    link.symlink_to(real)
    Recording().save(link)
    assert link.is_symlink()
    assert real.is_file()


def test_save_into_a_missing_directory_is_a_clean_refusal(tmp_path):
    # `mkstemp` raised a raw FileNotFoundError here, which nothing above
    # (`main()` catches ConfigError and ValueError) turned into a message.
    with pytest.raises(ValueError, match="gone"):
        Recording().save(tmp_path / "gone" / "session.json")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_save_through_a_dangling_symlink_into_a_missing_directory_refuses(tmp_path):
    # The resolve that keeps a symlinked target a symlink can also follow a
    # dangling link into a directory that no longer exists; that must be
    # the same clean refusal, not a traceback.
    link = tmp_path / "latest.json"
    link.symlink_to(tmp_path / "gone" / "session.json")
    with pytest.raises(ValueError, match="gone"):
        Recording().save(link)


def test_a_boolean_expectation_survives_the_json_form():
    # `checked` is the one check whose expected value is not a string, and
    # a recording is JSON on disk.
    rebuilt = event_from_dict(
        Assertion(check="checked", target=Target(x=0, y=0), expected=False).to_dict()
    )
    assert rebuilt.expected is False


def test_an_out_of_order_event_is_inserted_where_its_timestamp_belongs():
    # A hover is deliberately not ended by keyboard input, so it can be
    # handed over last while carrying the time it began at. Appended, that
    # put the move after typing it preceded -- and the script then typed into
    # a window before the line that waited for it.
    recording = Recording(environment=Environment(session_type="win32"))
    recording.add(Click(timestamp=1.0, target=Target(x=1, y=1)))
    recording.add(TextInput(timestamp=3.0, text="exit"))
    recording.add(MouseMove(timestamp=2.0, target=Target(x=5, y=5)))
    assert [e.timestamp for e in recording.events] == [1.0, 2.0, 3.0]


def test_the_displaced_event_gets_the_delay_of_its_new_neighbour():
    recording = Recording(environment=Environment(session_type="win32"))
    recording.add(Click(timestamp=1.0, target=Target(x=1, y=1)))
    recording.add(TextInput(timestamp=3.0, text="exit"))
    recording.add(MouseMove(timestamp=2.0, target=Target(x=5, y=5)))
    move, typed = recording.events[1], recording.events[2]
    assert move.delay == pytest.approx(1.0)
    # Recomputed: it used to follow the click at 1.0, and now follows the move.
    assert typed.delay == pytest.approx(1.0)


def test_events_already_in_order_are_appended_unchanged():
    recording = Recording(environment=Environment(session_type="x11"))
    recording.add(Click(timestamp=1.0, target=Target(x=1, y=1)))
    recording.add(TextInput(timestamp=2.5, text="hi"))
    assert [e.timestamp for e in recording.events] == [1.0, 2.5]
    assert recording.events[1].delay == pytest.approx(1.5)


def test_loading_repairs_a_recording_saved_out_of_order():
    # `--regenerate` is where someone goes for a better script out of a
    # recording they already have, so it repairs the order rather than
    # reproducing it.
    recording = Recording(environment=Environment(session_type="win32"))
    recording.events.append(Click(timestamp=1.0, target=Target(x=1, y=1)))
    recording.events.append(TextInput(timestamp=3.0, text="exit"))
    recording.events.append(MouseMove(timestamp=2.0, target=Target(x=5, y=5)))
    loaded = Recording.from_dict(recording.to_dict())
    assert [e.timestamp for e in loaded.events] == [1.0, 2.0, 3.0]


def test_an_inserted_event_is_given_the_delay_of_its_new_predecessor():
    # A delay is the interval to the event in front of it, so one that arrives
    # carrying a delay of its own -- a saved event re-added, an editor moving
    # an event along -- was measured against whatever preceded it *then*.
    # Keeping it puts a gap in front of an event nothing waited for.
    recording = Recording()
    recording.add(Click(timestamp=1.0, target=Target(x=1, y=1)))
    recording.add(TextInput(timestamp=3.0, text="exit"))
    stalled = MouseMove(timestamp=2.0, target=Target(x=5, y=5))
    stalled.delay = 9.0
    recording.add(stalled)
    assert [e.timestamp for e in recording.events] == [1.0, 2.0, 3.0]
    assert recording.events[1].delay == pytest.approx(1.0)
    assert recording.events[2].delay == pytest.approx(1.0)


def test_loading_recalculates_each_delay_from_the_neighbour_it_ended_up_with():
    # The same rule on the way in from a file: the sort can move an event, and
    # a delay is the interval to whatever ended up in front of it. Left as
    # written, a `recorded`/`verbatim` script made from this file pauses for
    # the predecessor the event no longer has.
    recording = Recording(environment=Environment(session_type="win32"))
    recording.events.append(Click(timestamp=1.0, target=Target(x=1, y=1)))
    typed = TextInput(timestamp=3.0, text="exit")
    typed.delay = 2.0
    moved = MouseMove(timestamp=2.0, target=Target(x=5, y=5))
    moved.delay = 1.0
    recording.events.append(typed)
    recording.events.append(moved)
    loaded = Recording.from_dict(recording.to_dict())
    assert [e.timestamp for e in loaded.events] == [1.0, 2.0, 3.0]
    assert [e.delay for e in loaded.events] == pytest.approx([0.0, 1.0, 1.0])


# -- a loaded field must be the type it declares ------------------------------
#
# The generator writes numbers into the script as code, unquoted, so a
# hand-edited recording whose `button` or coordinate was a string ran whatever
# the string said: `"1); import os; os.system(...); ("` came out as a line of
# the generated script.


@pytest.mark.parametrize(
    "entry",
    [
        {
            "kind": "click",
            "timestamp": 1.0,
            "button": "1); import os; (",
            "target": {"x": 1, "y": 2},
        },
        {
            "kind": "click",
            "timestamp": 1.0,
            "target": {"x": "1); import os; (", "y": 2},
        },
        {"kind": "scroll", "timestamp": 1.0, "dy": [1], "target": {"x": 1, "y": 2}},
        {"kind": "click", "timestamp": 1.0, "count": True, "target": {"x": 1, "y": 2}},
        {
            "kind": "click",
            "timestamp": 1.0,
            "target": {"x": 1, "y": 2, "window": {"geometry": [0, 0, "w", 9]}},
        },
    ],
)
def test_a_field_that_is_not_its_declared_type_is_refused(entry):
    from pyguitest_recorder.model.events import event_from_dict

    with pytest.raises(ValueError, match="malformed"):
        event_from_dict(entry)


def test_a_float_coordinate_still_loads():
    # Coordinates arrive as floats on some platforms, and a float formats as a
    # number all the same.
    from pyguitest_recorder.model.events import event_from_dict

    event = event_from_dict(
        {"kind": "click", "timestamp": 1.0, "target": {"x": 1.5, "y": 2}}
    )
    assert event.target.x == 1.5


def test_a_click_count_written_as_a_float_is_made_whole():
    # JSON has one number type, so a tool that reads a recording and writes it
    # back turns `"count": 1` into `1.0`. A count is not a coordinate: the
    # generator repeats the call it renders once per count
    # (`["gui.click()"] * event.count`), which raised `TypeError: can't
    # multiply sequence by non-int` -- past the ValueError `--regenerate`
    # promises and naming neither the field nor the event.
    from pyguitest_recorder.model.events import event_from_dict

    event = event_from_dict(
        {"kind": "click", "timestamp": 1.0, "count": 1.0, "target": {"x": 1, "y": 2}}
    )
    assert event.count == 1
    assert isinstance(event.count, int)


def test_a_fractional_click_count_is_refused_by_name():
    # The other half of a count being whole: 1.5 is not a number of times to
    # write a call out, and it reached the same TypeError even once whole
    # floats were accepted.
    from pyguitest_recorder.model.events import event_from_dict

    with pytest.raises(ValueError, match="'count' is not a whole number"):
        event_from_dict(
            {
                "kind": "click",
                "timestamp": 1.0,
                "count": 1.5,
                "target": {"x": 1, "y": 2},
            }
        )


class TestWindowExclusion:
    """`windows_of` and `excluded`: the policy half of `exclude_windows`.

    Matching is deliberately against both title and app_id, case-insensitive,
    glob semantics -- a vault's title carries the entry name (`*Bitwarden*`)
    while an app_id is stable and exact (`org.keepassxc.keepassxc`).
    """

    def _vault(self):
        return WindowRef(title="Secrets - KeePassXC", app_id="org.keepassxc.KeePassXC")

    def test_windows_of_reads_the_target(self):
        from pyguitest_recorder.model import windows_of

        event = Click(target=Target(x=1, y=2, window=self._vault()))
        assert [w.title for w in windows_of(event)] == ["Secrets - KeePassXC"]

    def test_windows_of_reads_both_drag_endpoints(self):
        from pyguitest_recorder.model import windows_of

        other = WindowRef(title="Editor")
        event = Drag(
            start=Target(x=1, y=2, window=self._vault()),
            end=Target(x=9, y=9, window=other),
        )
        assert [w.title for w in windows_of(event)] == ["Secrets - KeePassXC", "Editor"]

    def test_windows_of_reads_the_window_field(self):
        from pyguitest_recorder.model import WindowActivate, windows_of

        event = WindowActivate(window=self._vault())
        assert len(windows_of(event)) == 1

    def test_a_drag_route_through_an_excluded_window_is_excluded(self):
        # The privacy leak the route check closes: a drag between two public
        # windows whose recorded path crossed the vault passed the check on
        # its endpoints alone, so the vault's own title landed in
        # session.json and its waypoints rendered as via=[...] in the
        # generated script -- the exact window the user asked to keep out.
        from pyguitest_recorder.model import excluded, windows_of

        event = Drag(
            start=Target(x=1, y=2, window=WindowRef(title="Editor")),
            end=Target(x=900, y=900, window=WindowRef(title="Terminal")),
            route=(
                Target(x=300, y=300, window=WindowRef(title="Editor")),
                Target(x=500, y=500, window=self._vault()),
                Target(x=700, y=700, window=WindowRef(title="Terminal")),
            ),
        )
        assert "Secrets - KeePassXC" in [w.title for w in windows_of(event)]
        assert excluded(event, ("*keepassxc*",))

    def test_an_unattributed_event_has_no_windows_and_never_matches(self):
        from pyguitest_recorder.model import excluded, windows_of

        event = Click(target=Target(x=1, y=2))
        assert windows_of(event) == ()
        assert not excluded(event, ("*",))

    def test_excluded_matches_the_title_case_insensitively(self):
        from pyguitest_recorder.model import excluded

        event = Click(target=Target(x=1, y=2, window=self._vault()))
        assert excluded(event, ("*keepassxc*",))

    def test_excluded_matches_the_app_id_exactly(self):
        from pyguitest_recorder.model import excluded

        event = Click(target=Target(x=1, y=2, window=self._vault()))
        assert excluded(event, ("org.keepassxc.keepassxc",))

    def test_a_glob_is_not_a_substring(self):
        # "keepassxc" with no asterisks matches only a title or app_id that
        # IS that string -- the documented contract, so a user who meant
        # substring matching finds out from the docs, not from silence.
        from pyguitest_recorder.model import excluded

        event = Click(target=Target(x=1, y=2, window=WindowRef(title="KeePassXC says")))
        assert not excluded(event, ("keepassxc",))
        assert excluded(event, ("keepassxc*",))

    def test_either_drag_endpoint_is_enough(self):
        from pyguitest_recorder.model import excluded

        event = Drag(
            start=Target(x=1, y=2, window=WindowRef(title="Editor")),
            end=Target(x=9, y=9, window=self._vault()),
        )
        assert excluded(event, ("*KeePassXC*",))

    def test_no_patterns_excludes_nothing(self):
        from pyguitest_recorder.model import excluded

        event = Click(target=Target(x=1, y=2, window=self._vault()))
        assert not excluded(event, ())


def _mac_scroll(format_version, backend="macos"):
    return {
        "format": format_version,
        "started_at": 0.0,
        "environment": {"capture_backend": backend},
        "events": [
            {"kind": "scroll", "timestamp": 1.0, "target": {"x": 1, "y": 2}}
            | {"dx": -3, "dy": 2}
        ],
        "raw": [{"kind": "scroll", "dx": -3, "dy": 2}],
    }


def test_an_old_mac_recording_has_its_horizontal_scrolls_righted_once():
    recording = Recording.from_dict(_mac_scroll(1))
    assert (recording.events[0].dx, recording.events[0].dy) == (3, 2)
    assert recording.raw[0]["dx"] == 3
    # Saved and loaded again -- what `--regenerate --save-session` does.
    again = Recording.from_dict(recording.to_dict())
    assert again.events[0].dx == 3


def test_righting_the_scrolls_leaves_the_callers_data_alone():
    data = _mac_scroll(1)
    first = Recording.from_dict(data)
    second = Recording.from_dict(data)
    assert data["raw"][0]["dx"] == -3
    assert (first.raw[0]["dx"], second.raw[0]["dx"]) == (3, 3)


def test_every_other_recording_keeps_its_scrolls():
    assert Recording.from_dict(_mac_scroll(2)).events[0].dx == -3
    assert Recording.from_dict(_mac_scroll(1, "win32")).events[0].dx == -3


@pytest.mark.parametrize(
    "event",
    [
        {"kind": "hotkey", "timestamp": 1.0, "keys": []},
        {"kind": "hotkey", "timestamp": 1.0, "keys": ["ctrl", ""]},
        {"kind": "key_stroke", "timestamp": 1.0, "key": " "},
    ],
)
def test_an_edited_key_event_that_names_no_key_is_refused(event):
    with pytest.raises(ValueError, match="key"):
        event_from_dict(event)


def test_the_other_titles_a_window_may_have_had_survive_storage():
    element = ElementRef(
        role="push button",
        name="Save",
        path=(("frame", "Saved"),),
        former_titles=("Untitled",),
    )
    event = Click(target=Target(x=1, y=2, element=element))
    data = json.loads(json.dumps(event.to_dict()))
    assert event_from_dict(data).target.element.former_titles == ("Untitled",)
    # A session recorded before this was kept has none.
    del data["target"]["element"]["former_titles"]
    assert event_from_dict(data).target.element.former_titles == ()
