"""What the generator writes, and whether the installed pyguitest answers it.

Generated source is parsed and validated against the real API rather than
matched as text, so a call that no longer exists fails here instead of at
replay -- where it would be somebody's test that broke, not this one.
"""

import ast
import inspect
import math
import re
import re as _re
import sys
import unicodedata
from dataclasses import replace

import pytest

from pyguitest_recorder import __version__
from pyguitest_recorder.analyzer import SyncOptions
from pyguitest_recorder.generator import GeneratorOptions, generate, validate
from pyguitest_recorder.generator import python as generator_module
from pyguitest_recorder.model import (
    Assertion,
    Click,
    Comment,
    Drag,
    ElementRef,
    Environment,
    HotKey,
    KeyStroke,
    MouseMove,
    Origin,
    Pause,
    Recording,
    Scroll,
    Sync,
    Target,
    TextInput,
    WaitForElement,
    WaitForIdle,
    WaitForWindow,
    WindowActivate,
    WindowRef,
)


def window_pattern(source):
    """The regex the generated script will actually search window titles with.

    A real call site has a literal title.
    """
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in (
            "wait_for_window",
            "expect_window",
        ):
            title_arg = node.args[0] if node.args else None
        else:
            continue
        if isinstance(title_arg, ast.Constant):
            return title_arg.value
    raise AssertionError("no wait_for_window call in the generated source")


def render(*events, **options):
    recording = Recording(events=list(events))
    return generate(recording, GeneratorOptions(include_header=False, **options))


def window_scope(title: str) -> str:
    """How a generated script renders a `within=` scope on `title`.

    One place, because the spelling is load-bearing and changed once: a
    window-ish scope is matched *exactly* rather than as a substring, since
    `window_element` takes a plain string as a substring and a fixture with
    "Recorder Check" and "Recorder Check Two" open at once then bound the
    wrong one. See `_exact_title_pattern`.
    """
    import ast

    pattern = ast.unparse(ast.Constant("^" + _re.escape(title) + "$"))
    return double_quoted(f"gui.window_element(re.compile({pattern}), timeout=10)")


def double_quoted(source: str) -> str:
    """`source` with single-quoted literals rewritten as double-quoted.

    The generator formats its output with ruff where ruff is installed and
    falls back to a different quote style where it is not -- so an assertion
    naming a quoted literal passes on a developer's machine and fails on a
    test box without ruff. Normalising here keeps such an assertion about the
    call it is checking rather than about which tools the box happens to
    have. Measured on the KDE box, which has no ruff.
    """
    return source.replace("'", '"')


def _is_private(name: str) -> bool:
    """Whether a name is private: a leading underscore, not a dunder or `_`.

    `_` on its own is the throwaway convention -- the generated scripts unpack
    `gui.geometry(...)`'s unused width and height into it -- and a dunder is
    the language's own (`__main__`). Neither says anything about what the
    script is allowed to touch, which is what this is asking.
    """
    if name == "_" or (name.startswith("__") and name.endswith("__")):
        return False
    return name.startswith("_")


def _private_references(source: str) -> list[str]:
    """Every private name the generated source refers to.

    The output is meant to be a script someone could have written by hand
    against pyguitest's *public* API. A private attribute in it is a
    dependency on an implementation detail, and a function of its own is
    extensibility that belongs upstream: the generator once wrote private
    helpers into every script that needed one (`_HELPER_SOURCE`, removed in
    0.2.0), and the test below is what stops that coming back.
    """
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and _is_private(node.attr):
            found.append(f".{node.attr}")
        elif isinstance(node, ast.Name) and _is_private(node.id):
            found.append(node.id)
        elif isinstance(node, ast.alias) and _is_private(node.name):
            found.append(node.name)
    return sorted(set(found))


def test_the_generated_script_names_nothing_private(window):
    """Public API only, and no helper function of its own.

    Every shape that once needed a private helper written into the output is
    in here -- a named click, a selection, a double click, an expand, typed
    text, a redacted secret, a chord, a drag, a scroll, an inferred wait, a
    waited-for element and an assertion -- so a regression has nowhere to
    hide.
    """
    button = ElementRef(
        role="push button", name="Save", extents=(180, 80, 80, 30), actions=("click",)
    )
    radio = ElementRef(
        role="radio button",
        name="High",
        extents=(20, 60, 120, 22),
        actions=(),
        selectable=True,
    )
    tree_row = ElementRef(
        role="tree item",
        name="Documents",
        extents=(20, 140, 200, 20),
        expanded=False,
    )
    label = ElementRef(role="label", name="Status", extents=(30, 300, 200, 20))
    source = render(
        WindowActivate(window=window),
        Click(target=Target(x=220, y=95, window=window, element=button)),
        Click(target=Target(x=80, y=70, window=window, element=radio)),
        Click(target=Target(x=220, y=95, window=window, element=button), count=2),
        Click(target=Target(x=30, y=150, window=window, element=tree_row), count=2),
        TextInput(text="Ada"),
        TextInput(text="hunter2", sensitive=True),
        HotKey(keys=("ctrl", "s")),
        Drag(
            start=Target(x=40, y=40, window=window),
            end=Target(x=90, y=120, window=window),
        ),
        Scroll(target=Target(x=50, y=50, window=window), dy=-1),
        Pause(seconds=1.25),
        WaitForElement(element=ElementRef(role="dialog", name="Save As")),
        WaitForIdle(window=window, pid=99, timeout=30),
        Assertion(
            check="text",
            target=Target(x=60, y=310, window=window, element=label),
            expected="ready",
        ),
    )
    assert validate(source) == []
    assert _private_references(source) == []
    definitions = [
        node.name
        for node in ast.parse(source).body
        if isinstance(node, (ast.FunctionDef, ast.ClassDef))
    ]
    assert definitions == ["main"], "the script defines something of its own"


def test_generated_source_is_valid_and_uses_the_real_api(window, save_button):
    source = render(
        WindowActivate(window=window),
        Click(target=Target(x=180, y=90, window=window, element=save_button)),
        TextInput(text="hello"),
    )
    assert validate(source) == []
    compile(source, "<test>", "exec")


def test_a_recording_that_is_entirely_unaddressable_still_parses():
    # Every event degrading to a comment (no statement at all) used to leave
    # `with pyguitest.connect() as gui:` with nothing indented under it --
    # invalid Python, not just an unhelpful script.
    unaddressable = WindowRef(title="", app_id="")
    source = render(WindowActivate(window=unaddressable))
    assert "pass" in source
    compile(source, "<test>", "exec")
    assert validate(source) == []


@pytest.mark.needs_ruff
@pytest.mark.parametrize(
    "title",
    [
        "x² calc",  # a superscript: alphanumeric to str.isalnum, not to Python
        "½ cup",  # a vulgar fraction, leading
        "H₂O",  # a subscript
        "① first",  # a circled digit, leading
        "\u0663 items",  # a digit from another script, leading
        "\u0301accent",  # a combining mark with nothing before it
        "\uff47\uff55\uff49",  # fullwidth g, u, i: Python reads it as `gui`
        "\uff4f\uff53",  # ... and fullwidth o, s as `os`
        "\uff32\uff4f\uff4c\uff45",  # fullwidth R, o, l, e
        "\ufb01le",  # the fi ligature, NFKC expands to two letters
        "naïve café",
        "日本語のウィンドウ",
        "class",
        "match",
        "...",
        "",
    ],
)
def test_any_window_title_binds_to_a_name_python_accepts(title, save_button):
    # The variable a window is bound to is made from its title, and a title is
    # whatever an application chose to write there. `str.isalnum` let through
    # characters Python does not allow in a name, so one superscript in a
    # title made the whole script a SyntaxError -- a recording that produced a
    # file which could not run. And a name Python normalizes to `gui` passed
    # the reserved-name check as written and rebound the session.
    name = generator_module._identifier(title, set(generator_module._RESERVED))
    assert name.isidentifier(), name
    assert name not in generator_module._RESERVED
    assert unicodedata.normalize("NFKC", name) == name
    titled = WindowRef(title=title, pid=99, geometry=(100, 50, 800, 600))
    recording = Recording(
        events=[
            Click(
                timestamp=1.0,
                target=Target(x=200, y=200, window=titled, element=save_button),
            )
        ]
    )
    source = generate(recording)
    ast.parse(source)
    assert validate(source) == []


def test_two_titles_python_reads_as_one_name_get_two_names():
    taken = set(generator_module._RESERVED)
    first = generator_module._identifier("\ufb01le", taken)
    second = generator_module._identifier("file", taken | {first})
    assert first == "file"
    assert second != first


def test_named_element_beats_a_coordinate(window, save_button):
    source = render(
        Click(target=Target(x=180, y=90, window=window, element=save_button))
    )
    assert 'gui.button("Save").click()' in source
    assert "move_mouse" not in source


def test_a_click_that_renamed_its_window_is_looked_for_under_either_title(window):
    element = ElementRef(
        role="push button",
        name="Save",
        path=(("frame", "Saved"),),
        former_titles=("Untitled",),
    )
    source = render(Click(target=Target(x=1, y=2, window=window, element=element)))
    # It waits, too: the click that renames a window returns before the name
    # the lookup goes by has changed.
    lookup = "gui.window_element(re.compile('^(?:Untitled|Saved)$'), timeout=10)"
    assert lookup in source.replace('"', "'")


@pytest.mark.needs_ruff
def test_unsugared_role_uses_the_element_form(window):
    item = ElementRef(role="list item", name="Inbox")
    source = render(Click(target=Target(x=1, y=2, window=window, element=item)))
    assert 'gui.element(role=Role.LIST_ITEM, name="Inbox").click()' in source
    assert "from pyguitest import Capability, Role" in source


@pytest.mark.needs_ruff
def test_a_click_on_a_tree_item_is_emitted_as_a_select(window):
    # A tree item answers a click with a *selection*, not an activation.
    # `selectable` comes from pyguitest's own Element.selectable, not from
    # `actions` -- GTK measured live publishes no `select` action at all for
    # a selectable row, so `actions` alone would miss this on that platform.
    item = ElementRef(role="tree item", name="Q1", actions=(), selectable=True)
    source = render(Click(target=Target(x=1, y=2, window=window, element=item)))
    assert 'gui.element(role=Role.TREE_ITEM, name="Q1").select()' in source
    assert "gui.click(" not in source
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_a_click_on_a_radio_is_emitted_as_a_click_not_a_select(window):
    # A radio was a `_SELECT_ROLES` member until the cross-platform matrix
    # measured the two bridges against each other. The original note here was
    # that a *coordinate* click on a Windows radio did nothing while
    # `select()` moved it -- both true, and neither says anything about
    # `Element.click()`, which is what this renders now. Measured two runs per
    # route: `click()` drives the radio on Mint/X11, Hyprland and Windows 10
    # alike; `select()` only on Windows, raising ElementNotActionable on
    # at-spi, where a Qt radio reports selectable=False. See _SELECT_ROLES.
    #
    # `actions` carries `toggle` because that is what at-spi publishes for one
    # ("Set Focus", "Toggle"); it is in `_CLICK_ACTIONS`, so the radio is
    # clickable on both platforms and never falls to a coordinate for want of
    # this rung.
    radio = ElementRef(
        role="radio button", name="High", actions=("toggle",), selectable=True
    )
    source = render(Click(target=Target(x=1, y=2, window=window, element=radio)))
    assert 'gui.element(role=Role.RADIO_BUTTON, name="High").click()' in source
    assert ".select()" not in source
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_a_radio_recorded_on_either_bridge_renders_the_same_call(window):
    # The point of the change, stated as the property it buys: the two
    # bridges report a radio differently, and the rendered call must not
    # depend on which one recorded it.
    atspi = ElementRef(
        role="radio button",
        name="High",
        actions=("Set Focus", "Toggle"),
        selectable=False,
    )
    uia = ElementRef(
        role="radio button",
        name="High",
        actions=("do default action", "invoke", "select", "toggle"),
        selectable=True,
    )
    from_atspi = render(Click(target=Target(x=1, y=2, window=window, element=atspi)))
    from_uia = render(Click(target=Target(x=1, y=2, window=window, element=uia)))
    assert 'gui.element(role=Role.RADIO_BUTTON, name="High").click()' in from_atspi
    assert 'gui.element(role=Role.RADIO_BUTTON, name="High").click()' in from_uia
    assert "gui.move_mouse(" not in from_atspi
    assert "gui.move_mouse(" not in from_uia


@pytest.mark.parametrize("role", ["tree item", "list item", "table row"])
def test_select_wins_over_a_click_action_where_selecting_is_the_act(window, role):
    # UIA publishes `do default action` on these too, and a tree row's
    # default action there is a double click -- `click()` would toggle the
    # row, not select it.
    element = ElementRef(
        role=role, name="Q1", actions=("do default action",), selectable=True
    )
    source = render(Click(target=Target(x=1, y=2, window=window, element=element)))
    assert ".select()" in source
    assert ".click()" not in source


@pytest.mark.needs_ruff
def test_a_selectable_menu_item_still_clicks(window):
    # AT-SPI marks menu items SELECTABLE; selecting one only highlights it.
    # And through the WAITING locator: UIA only has a popup's content while
    # the popup is open, and a Win32 menu animates open after the click on
    # its opener returns -- the read-once gui.menu_item raced it, measured
    # flaky across two identical replays on Windows 10. Bounded, so a menu
    # that never opens fails in seconds instead of hanging the script.
    item = ElementRef(
        role="menu item", name="Open", actions=("click",), selectable=True
    )
    source = render(Click(target=Target(x=1, y=2, window=window, element=item)))
    assert (
        'gui.expect_element(role=Role.MENU_ITEM, name="Open", timeout=10).click()'
        in source
    )
    assert ".select()" not in source


def test_an_element_offering_nothing_still_falls_to_a_coordinate(window):
    # A recorded empty tuple is "confirmed: nothing to act through", so the
    # coordinate stays -- and the comment says which element it meant.
    item = ElementRef(role="tree item", name="Q1", actions=())
    source = render(Click(target=Target(x=1, y=2, window=window, element=item)))
    assert "gui.move_mouse(" in source
    assert ".select()" not in source


def test_unknown_actions_do_not_become_a_select(window):
    # `actions is None` is "not captured", not "offered nothing", and guessing
    # a select from it would change what --regenerate writes for recordings
    # made before the field existed.
    item = ElementRef(role="tree item", name="Q1", actions=None)
    source = render(Click(target=Target(x=1, y=2, window=window, element=item)))
    assert ".click()" in source
    assert ".select()" not in source


def test_an_unresolved_element_explains_why_it_stayed_a_coordinate(window):
    # The resolver found an accessible answer under the point but declined to
    # name it, recording why on the target. The coordinate click should carry
    # that reason rather than appear unexplained.
    source = render(
        Click(
            target=Target(
                x=1,
                y=2,
                window=window,
                element=None,
                reason="the accessible element under this point belonged to "
                "another process (pid 3168, not the window's pid 7831)",
            )
        )
    )
    assert "gui.click()" in source
    assert "# no element could be named here" in source
    assert "pid 3168" in source


def test_a_point_with_nothing_resolved_stays_silent(window):
    # No element and no reason is genuinely nothing under the point, not a
    # rejection to explain, so no fallback comment is added.
    source = render(Click(target=Target(x=1, y=2, window=window, element=None)))
    assert "gui.click()" in source
    assert "no element could be named" not in source


def test_locators_absolute_keeps_the_coordinate_for_a_selectable_element(window):
    # The setting that says to favour coordinates wins over the name, however
    # the element could have been acted on.
    item = ElementRef(role="tree item", name="Q1", actions=(), selectable=True)
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=item)),
        locators="absolute",
    )
    assert "gui.move_mouse(" in source
    assert ".select()" not in source


def test_a_repeated_click_keeps_its_coordinates(window):
    # `select()` is idempotent, so there is no rendering of a triple click as
    # one: those stay coordinates rather than silently becoming a single act.
    item = ElementRef(role="tree item", name="Q1", actions=(), selectable=True)
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=item), count=3)
    )
    assert ".select()" not in source
    assert "gui.click(" in source


def test_unnamed_element_falls_back_to_coordinates(window):
    anonymous = ElementRef(role="panel")
    source = render(
        Click(target=Target(x=420, y=315, window=window, element=anonymous))
    )
    assert "gui.geometry(example)" in source
    assert "gui.move_mouse(example_x + 320, example_y + 265)" in source


def test_no_window_geometry_falls_back_to_absolute():
    bare = WindowRef(title="Plain")
    source = render(Click(target=Target(x=42, y=99, window=bare)))
    assert "gui.move_mouse(42, 99)" in source


def test_a_totally_unattributed_click_gets_a_settle_wait_first():
    # Seen live on KDE: dismissing GNOME Text Editor's own in-window
    # "Discard changes?" sheet with a click that resolved to no window at
    # all -- not even the desktop -- landed on whatever was still there
    # before the sheet finished appearing. A bare coordinate with a real
    # window (test above) is not this case: it already has some grounding.
    source = render(Click(target=Target(x=1355, y=408)))
    assert "gui.wait(0.3)" in source
    assert "a moment to finish appearing" in source
    assert source.index("gui.wait(0.3)") < source.index("gui.move_mouse(1355, 408)")
    assert validate(source) == []


def test_an_unattributed_scroll_also_gets_a_settle_wait():
    source = render(Scroll(target=Target(x=5, y=5), dy=1))
    assert "gui.wait(0.3)" in source
    assert validate(source) == []


def test_a_click_with_a_real_window_gets_no_settle_wait(window):
    source = render(Click(target=Target(x=180, y=90, window=window)))
    assert "gui.wait(0.3)" not in source


def test_the_settle_wait_only_fires_once_for_a_stationary_click():
    # `_move` skips re-emitting the same point; the wait must be skipped
    # right along with it, or a click-then-click at the same unattributed
    # spot would pay for two waits it never asked for.
    source = render(
        Click(target=Target(x=1355, y=408)),
        Click(target=Target(x=1355, y=408)),
    )
    assert source.count("gui.wait(0.3)") == 1


def test_absolute_mode_ignores_elements_and_geometry(window, save_button):
    source = render(
        Click(target=Target(x=180, y=90, window=window, element=save_button)),
        locators="absolute",
    )
    assert "gui.move_mouse(180, 90)" in source
    assert "gui.button" not in source


def test_capability_preamble_names_what_the_script_uses(window, save_button):
    source = render(
        Click(target=Target(x=1, y=1, window=window, element=save_button)),
        TextInput(text="x"),
    )
    assert "Capability.ELEMENT_ACTION" in source
    assert "Capability.TEXT_ENTRY" in source
    assert "Capability.POINTER_BUTTON" not in source


def test_preamble_can_be_turned_off(window):
    source = render(
        Click(target=Target(x=1, y=1, window=window)), capability_preamble=False
    )
    assert "gui.require" not in source


def test_warning_suppressions_are_off_by_default():
    source = render(Pause(seconds=0.1))
    assert "KeymapWarning" not in source
    assert "dbind" not in source
    assert "import warnings" not in source


def test_suppress_keymap_warning_emits_a_filter_with_an_explanatory_comment():
    source = render(Pause(seconds=0.1), suppress_keymap_warning=True)
    assert "import warnings" in source
    assert "from pyguitest import KeymapWarning" in source
    assert 'warnings.filterwarnings("ignore", category=KeymapWarning)' in source
    assert "--suppress-keymap-warning" in source
    assert validate(source) == []
    compile(source, "<test>", "exec")


def test_suppress_atspi_chatter_emits_a_best_effort_glib_handler():
    source = render(Pause(seconds=0.1), suppress_atspi_chatter=True)
    assert "from gi.repository import GLib" in source
    assert '"dbind"' in source
    assert "except Exception:" in source
    assert "--suppress-atspi-chatter" in source
    assert validate(source) == []
    compile(source, "<test>", "exec")


def test_both_suppressions_can_be_on_together():
    source = render(
        Pause(seconds=0.1),
        suppress_keymap_warning=True,
        suppress_atspi_chatter=True,
    )
    assert "KeymapWarning" in source
    assert "dbind" in source
    assert validate(source) == []
    compile(source, "<test>", "exec")


def test_double_click_at_a_coordinate_emits_double_click(window):
    source = render(Click(target=Target(x=5, y=5, window=window), count=2))
    assert "gui.double_click()" in source
    assert "gui.click()" not in source


def test_triple_click_emits_three_clicks_with_an_explanation(window):
    source = render(Click(target=Target(x=5, y=5, window=window), count=3))
    assert source.count("gui.click()") == 3
    assert "no primitive past double_click" in source


def test_two_separate_clicks_near_each_other_get_a_settle_wait_between(window):
    # Two distinct Click events (count=1 each) -- normalize.py already
    # decided these were not one double-click -- rendered with nothing in
    # between. Replaying them back to back risks the target app's own
    # double-click gesture firing instead, e.g. toggling a window's
    # maximize state instead of the two single clicks that were recorded.
    source = render(
        Click(target=Target(x=700, y=51, window=window)),
        Click(target=Target(x=698, y=48, window=window)),
    )
    assert source.count("gui.click()") == 2
    assert "gui.wait(0.5)" in source
    first_click = source.index("gui.click()")
    wait_call = source.index("gui.wait(0.5)")
    second_click = source.index("gui.click()", first_click + 1)
    assert first_click < wait_call < second_click


def test_binding_a_window_between_two_clicks_is_not_treated_as_a_pause():
    # Regression, found live on MATE: the click that opens the Applications
    # menu, then the click meant to pick an item out of it, with only a
    # window bind between them. `gui.expect_window("Desktop", ...)` for an
    # already-open window returns instantly, so it separates the two clicks
    # by nothing at all -- the item click landed before the menu had drawn,
    # the menu took it as a dismiss, and the application never started.
    panel = WindowRef(title="Top Panel", app_id="mate-panel", geometry=(0, 0, 1920, 30))
    desktop = WindowRef(title="Desktop", app_id="caja", geometry=(0, 0, 1920, 1080))
    source = render(
        Click(target=Target(x=47, y=16, window=panel)),
        WaitForWindow(window=desktop, timeout=10),
        Click(target=Target(x=226, y=368, window=desktop)),
    )
    assert "gui.wait(0.5)" in source
    assert source.index("gui.wait(0.5)") < source.index("gui.move_mouse(desktop_x")


def test_the_first_click_gets_no_settle_wait(window):
    source = render(Click(target=Target(x=700, y=51, window=window)))
    assert "gui.wait(0.5)" not in source


def test_a_click_after_an_unrelated_action_gets_no_settle_wait(window):
    # Anything else rendered in between -- here, typed text -- is already
    # enough separation; inserting one anyway would be noise.
    source = render(
        Click(target=Target(x=700, y=51, window=window)),
        TextInput(text="hi", target=Target(x=700, y=51, window=window)),
        Click(target=Target(x=698, y=48, window=window)),
    )
    assert "gui.wait(0.5)" not in source


def test_a_double_click_event_gets_no_internal_settle_wait(window):
    # One Click event with count=2 is a real recorded double-click --
    # normalize.py already decided the two presses belonged together, and
    # inserting a wait here would be the same bug the settle wait exists to
    # prevent, turning a real double-click into two single ones on replay.
    source = render(Click(target=Target(x=5, y=5, window=window), count=2))
    assert "gui.wait(0.5)" not in source


def test_a_refused_double_click_leaves_no_element_preamble_behind(window):
    # The module's own rule -- check before asking for a locator -- applied to
    # `_double_click`. A label carries a name but no rectangle and no click
    # action, so the gesture renders as coordinates; asking `_element_expr` for
    # a locator first recorded ELEMENT_TREE anyway, and a script whose every act
    # is a coordinate then opened with `gui.require(..., ELEMENT_TREE)` -- which
    # refuses the whole run on a desktop that publishes no element tree, on line
    # one, for a capability nothing in the file uses.
    label = ElementRef(role="label", name="Total", actions=())
    source = render(
        Click(target=Target(x=5, y=5, window=window, element=label), count=2)
    )
    assert "gui.double_click()" in source
    assert "ELEMENT_TREE" not in source
    assert "gui.element(" not in source


def test_double_click_on_a_named_element_still_degrades(window, save_button):
    # save_button carries no rectangle, so there is nowhere to move the
    # pointer to; the comment has to say that rather than blame the library.
    source = render(
        Click(target=Target(x=5, y=5, window=window, element=save_button), count=2)
    )
    assert source.count(".click()") == 2
    assert "the element has no rectangle to move to" in source


@pytest.mark.needs_ruff
def test_text_into_a_named_field_sets_it_directly():
    field = ElementRef(role="entry", name="Name")
    source = render(TextInput(text="Ada", target=Target(x=1, y=1, element=field)))
    assert 'gui.text_field("Name").set_text("Ada")' in source


class TestTypingIntoAFieldThatAlreadyHeldText:
    """`set_text` replaces a value; typing goes in at a caret.

    Both are the right rendering of a run of typing, and which one depends on
    something no locator can see: what the field held when the run began. For
    an empty field the two end with it holding the same string and `set_text`
    is the better call by a distance -- no caret, no rectangle, no click
    action. For a field that already held something it is a *different act*,
    and a recording of inserting a word into a sentence replayed as a field
    holding the word alone: public API, perfect syntax, wrong outcome.
    """

    FIELD = ElementRef(
        role="entry",
        name="Body",
        extents=(150, 200, 400, 120),
        path=(("frame", "Example"),),
    )

    def _render(self, prior, text=" world", window=None, with_click=True, **options):
        target = Target(x=300, y=240, window=window, element=self.FIELD)
        events = []
        if with_click:
            events.append(Click(timestamp=1.0, target=target))
        events.append(
            TextInput(timestamp=2.0, text=text, target=target, prior_text=prior)
        )
        return render(*events, **options)

    @pytest.mark.needs_ruff
    def test_an_empty_field_is_still_set_by_value(self, window):
        source = self._render("", window=window)
        assert 'gui.text_field("Body", within=example).set_text(" world")' in source
        assert "gui.type_text" not in source

    def test_an_unread_field_renders_as_it_always_did(self, window):
        # None is "not read": a recording made before this field existed, or a
        # desktop whose bridge would not give the text up. Both keep the
        # rendering five platforms' live runs measured.
        source = self._render(None, window=window)
        assert "set_text" in source
        assert "gui.type_text" not in source

    @pytest.mark.needs_ruff
    def test_a_field_read_mid_keystroke_is_still_the_empty_case(self, window):
        # The race on `prior_text`: the read happens as the run opens and the
        # application may already have taken the first character, so a field
        # reading as the beginning of what was typed was empty a moment
        # earlier.
        source = self._render("A", text="Ada", window=window)
        assert 'gui.text_field("Body", within=example).set_text("Ada")' in source

    def test_a_field_with_text_in_it_is_typed_into(self, window):
        source = self._render("Hello", window=window)
        assert "gui.type_text(' world')" in double_quoted(source).replace('"', "'")
        assert "set_text" not in source

    def _in_parts(self, element, *runs, window, clicks=()):
        target = Target(x=300, y=240, window=window, element=element)
        events = [Click(timestamp=1.0, target=target)]
        for index, (text, prior, sensitive) in enumerate(runs):
            if index in clicks:
                events.append(Click(timestamp=index * 2 + 1.5, target=target))
            events.append(
                TextInput(
                    timestamp=index * 2 + 2.0,
                    text=text,
                    target=target,
                    prior_text=prior,
                    sensitive=sensitive,
                )
            )
            events.append(KeyStroke(timestamp=index * 2 + 2.5, key="Num_Lock"))
        return double_quoted(render(*events))

    def test_a_password_typed_in_parts_is_replayed_whole(self, window):
        # Measured with a PIN typed on a keypad around presses of Num Lock:
        # each part replaced the one before, and the field held the last.
        secret = replace(self.FIELD, role="password text", name="PIN")
        source = self._in_parts(
            secret, ("47", None, True), ("19", None, True), window=window
        )
        assert source.count(".set_text(SECRET_1)") == 1
        assert source.count("gui.type_text(SECRET_2)") == 1
        # The click before the first part placed no caret the second needs.
        assert ".focus()" in source
        assert "gui.move_mouse(" not in source

    def test_a_click_between_the_parts_places_the_caret(self, window):
        secret = replace(self.FIELD, role="password text", name="PIN")
        source = self._in_parts(
            secret, ("47", None, True), ("19", None, True), window=window, clicks=(1,)
        )
        assert "gui.type_text(SECRET_2)" in source
        assert source.count("gui.move_mouse(") == 1

    def test_text_that_goes_on_needs_no_point_from_the_first_click(self, window):
        source = self._in_parts(
            self.FIELD, ("ab", "", False), ("12", "ab", False), window=window
        )
        assert '.set_text("ab")' in source
        assert 'gui.type_text("12")' in source
        assert "gui.move_mouse(" not in source

    def test_the_same_secret_field_name_elsewhere_is_a_first_run(self, window):
        one = replace(self.FIELD, role="password text", name="PIN")
        two = replace(one, path=(("dialog", "Confirm"),))
        source = render(
            *(
                TextInput(
                    timestamp=float(index + 1),
                    text="47",
                    target=Target(x=300, y=240, window=window, element=element),
                    sensitive=True,
                )
                for index, element in enumerate((one, two))
            )
        )
        assert source.count(".set_text(") == 2

    def test_the_click_that_placed_the_caret_keeps_its_point(self, window):
        """The focus() rung is lossless only because set_text ignores the caret.

        With the typing emitted as keystrokes, where in the text the click
        landed is the whole question -- and neither `focus()` nor a named
        `click()` can aim at it: one places no caret and the other lands in
        the middle of the field.
        """
        source = self._render("Hello", window=window)
        assert ".focus()" not in source
        assert "gui.move_mouse(" in source
        assert "gui.click()" in source
        assert "the caret this click placed" in source

    def test_an_empty_field_still_gets_the_focus_call(self, window):
        source = self._render("", window=window)
        assert ".focus()" in source
        assert "gui.move_mouse(" not in source

    def test_under_the_action_route_the_caret_click_injects_no_pointer(self, window):
        """`click_via = "action"` must not inject a pointer -- not even a caret.

        The route exists for a replay that must not synthesise input, and the
        coordinate a caret click falls to is exactly that. It stays on the
        ladder there: `focus()` puts the typing into the right field with no
        pointer, and where in the text the caret lands is the fidelity the
        caller gave up by asking for the route.
        """
        source = self._render("Hello", window=window, click_via="action")
        assert "gui.move_mouse(" not in source
        assert "gui.click()" not in source
        assert ".focus()" in source
        assert "gui.type_text" in source

    def test_under_the_pointer_route_the_caret_click_keeps_its_point(self, window):
        # The route that *is* the caret click's own rendering: unchanged.
        source = self._render("Hello", window=window, click_via="pointer")
        assert "gui.move_mouse(" in source
        assert "gui.click()" in source
        assert ".focus()" not in source

    def test_a_click_on_a_different_field_is_not_kept_as_a_point(self, window):
        """Only the click that focused *this* field placed its caret.

        A click elsewhere moved the caret out of the field, so it is not what
        this run went in at, and it keeps whatever rendering it had earned.
        """
        other = ElementRef(role="push button", name="Save", actions=("click",))
        target = Target(x=300, y=240, window=window, element=self.FIELD)
        elsewhere = Target(x=10, y=10, window=window, element=other)
        source = render(
            Click(timestamp=1.0, target=elsewhere),
            TextInput(timestamp=2.0, text=" world", target=target, prior_text="Hello"),
        )
        assert 'gui.button("Save").click()' in double_quoted(source)
        assert "gui.type_text" in source

    def test_a_run_reached_by_tab_needs_no_click(self, window):
        # Nothing to keep and nothing to reproduce: the keystrokes that moved
        # the focus are already in the script, so the caret is whatever the
        # toolkit leaves.
        source = self._render("Hello", window=window, with_click=False)
        assert "gui.type_text" in source
        assert "gui.move_mouse(" not in source

    def test_what_the_field_held_is_never_written_into_the_script(self, window):
        # Desktop content the person did not type during the recording -- the
        # rest of a note, somebody else's name in a form. The comment needs
        # the fact, not the text.
        source = self._render("Mr Hyde, 14 Ransom Street", window=window)
        assert "Ransom" not in source
        assert "already held text" in source

    def test_the_reason_reaches_the_warnings_as_well_as_the_line(self, window):
        source = self._render("Hello", window=window)
        warnings = [line for line in source.splitlines() if "WARNING:" in line]
        assert any("already held text" in line for line in warnings), warnings

    def test_it_is_not_reported_as_a_field_that_could_not_be_identified(self, window):
        # The warning for text that went somewhere unnameable is about exactly
        # that, and this field was named: a false claim there is worse than
        # none, since what it exists to make a reader do is check the file for
        # a secret the recorder could not have known about.
        source = self._render("Hello", window=window)
        assert "could not identify" not in source

    def test_both_renderings_validate(self, window):
        for prior in ("", "Hello", None):
            source = self._render(prior, window=window)
            assert validate(source) == [], prior
            ast.parse(source)


def test_sensitive_text_never_appears_as_a_literal():
    source = render(TextInput(text="hunter2", sensitive=True))
    assert "hunter2" not in source
    assert 'SECRET_1 = os.environ["SECRET_1"]' in source
    assert "gui.type_text(SECRET_1)" in source


def test_text_withheld_for_lag_says_why_not_that_it_was_a_password():
    # A run withheld because the recorder was behind live input is not known to
    # be a password, so the script must not claim it was -- and must carry the
    # recorder's own explanation, which is what tells a reader why a field they
    # typed plain text into wants an environment variable to replay.
    note = "typed while the recorder was 1.1s behind live input; withheld"
    source = render(TextInput(text="ada@example.org", sensitive=True, note=note))
    assert "ada@example.org" not in source
    assert "gui.type_text(SECRET_1)" in source
    assert f"# {note}" in source
    assert "never written here" in source
    assert "password field" not in source.split("def main")[1]


def test_a_real_password_field_still_says_it_was_one():
    source = render(TextInput(text="hunter2", sensitive=True))
    assert "this went into a password field" in source


@pytest.mark.needs_ruff
def test_redaction_can_be_disabled():
    source = render(TextInput(text="hunter2", sensitive=True), redact_sensitive=False)
    assert 'gui.type_text("hunter2")' in source


def test_quotes_and_newlines_survive_the_literal():
    source = render(TextInput(text='say "hi"\n'))
    assert validate(source) == []
    namespace = {}
    exec(compile(source, "<test>", "exec"), namespace)  # noqa: S102


@pytest.mark.needs_ruff
def test_hotkey_uses_send_keys_grammar():
    assert 'gui.send_keys("^(s)")' in render(HotKey(keys=("ctrl", "s")))
    assert 'gui.send_keys("^(+(l))")' in render(HotKey(keys=("ctrl", "shift", "l")))


@pytest.mark.needs_ruff
def test_shift_with_a_named_key_keeps_its_shift_in_the_script():
    # Shift+Left selects, Left moves: the recorder used to drop the Shift.
    source = render(HotKey(keys=("shift", "Left")))
    assert 'gui.send_keys("+({Left})")' in source
    assert 'tap_key("Left")' not in source


@pytest.mark.needs_ruff
def test_named_key_taps():
    assert 'gui.tap_key("Return")' in render(KeyStroke(key="Return"))


def test_scroll_and_sync_and_pause():
    source = render(Scroll(target=Target(x=1, y=1), dy=3), Sync(), Pause(seconds=1.25))
    assert "gui.scroll(dy=3)" in source
    assert "gui.sync()" in source
    assert "gui.wait(1.25)" in source


def test_drag_uses_the_drag_primitive(window):
    source = render(
        Drag(
            start=Target(x=10, y=20, window=window),
            end=Target(x=30, y=40, window=window),
        )
    )
    assert "gui.drag(" in source


def test_a_drag_with_a_resolvable_element_still_uses_coordinates(window):
    """A drag renders from where the pointer went, not what was under it.

    `locators = "element"` (the default here) reaches a click, a selection and
    a text entry -- not a drag, whose path is drawn from the pointer's own
    route regardless of this setting (see `Settings.locators`). An element
    resolving at the endpoints must not change that.
    """
    button = ElementRef(role="push button", name="Start")
    source = render(
        Drag(
            start=Target(x=10, y=20, window=window, element=button),
            end=Target(x=30, y=40, window=window),
        )
    )
    assert "gui.drag(" in source
    assert "Start" not in source


def test_a_scroll_with_a_resolvable_element_still_uses_coordinates(window):
    """A scroll renders at the pointer's position, not the element under it."""
    panel = ElementRef(role="panel", name="Sidebar")
    source = render(Scroll(target=Target(x=1, y=1, window=window, element=panel), dy=3))
    assert "gui.scroll(dy=3)" in source
    assert "Sidebar" not in source


@pytest.mark.needs_ruff
def test_wait_for_element_renders_a_role_constant():
    source = render(WaitForElement(element=ElementRef(role="dialog", name="Save As")))
    expected = (
        'gui.wait_for_element(role="dialog", name="Save As", timeout=10, interval=0.5)'
    )
    assert expected in source


def test_the_interval_written_into_a_wait_is_the_one_pyguitest_defaults_to():
    # `_WAIT_INTERVAL`/`_IDLE_INTERVAL` are pyguitest's own defaults written
    # into the file deliberately: the timeouts beside them were tuned against
    # that cadence, and writing it out is what stops a later release moving it
    # under them. Writing a number out is also how it goes stale, which is the
    # half this holds -- the claim in `python.py` is that these *are* the
    # defaults of the calls they are written into.
    import pyguitest

    for constant, method in (
        ("_WAIT_INTERVAL", "wait_for_element"),
        ("_IDLE_INTERVAL", "wait_for_idle"),
    ):
        written = getattr(generator_module, constant)
        parameters = inspect.signature(getattr(pyguitest.Session, method)).parameters
        assert written == parameters["interval"].default, constant


@pytest.mark.needs_ruff
def test_wait_for_an_ambiguous_element_is_scoped_too(window):
    # The third element-rendering path (sync-inferred waits, alongside
    # clicks and checks) needs the identical ancestry scoping: waiting for
    # one of two same-named elements to appear is just as ambiguous as
    # clicking or checking it.
    in_import = ElementRef(role="push button", name="OK", path=(("dialog", "Import"),))
    in_export = ElementRef(role="push button", name="OK", path=(("dialog", "Export"),))
    source = render(
        WaitForElement(element=in_import),
        Click(target=Target(x=1, y=2, window=window, element=in_export)),
    )
    assert window_scope("Import") in double_quoted(source)
    assert "gui.wait_for_element(" in source
    assert "within=import_window" in source
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_a_scoped_wait_waits_for_its_scope_first(window):
    """The container is usually the thing that has yet to appear.

    The scope binding is an immediate lookup emitted on the line above its
    user -- right for a click, where the dialog is already on screen, and
    wrong for a wait, whose premise is that it is not. So an unscoped script
    waited and a scoped one raised `WindowNotFound` one line earlier,
    turning a valid wait into an immediate failure.
    """
    in_import = ElementRef(role="push button", name="OK", path=(("dialog", "Import"),))
    in_export = ElementRef(role="push button", name="OK", path=(("dialog", "Export"),))
    source = render(
        WaitForElement(element=in_import, timeout=12.0),
        Click(target=Target(x=1, y=2, window=window, element=in_export)),
    )
    lines = [line.strip() for line in source.splitlines()]
    waited = next(i for i, line in enumerate(lines) if "gui.expect_window(" in line)
    bound = next(i for i, line in enumerate(lines) if "gui.window_element(" in line)
    used = next(i for i, line in enumerate(lines) if "gui.wait_for_element(" in line)
    assert waited < bound < used, source
    # And it waits as long as the wait it is for, not pyguitest's default.
    assert "timeout=12" in lines[waited]
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_two_windows_with_different_timeouts_still_collide(window):
    # The warning keyed on the rendered lookup, which embeds `timeout=`, so
    # two windows that find the same live window went unwarned whenever
    # their timeouts differed -- and the timeout has nothing to do with
    # which window the call finds.
    first = WindowRef(title="Open File", app_id="org.x.A", pid=100)
    second = WindowRef(title="Open File", app_id="org.x.A", pid=200)
    recording = Recording(
        events=[
            WaitForWindow(window=first, timeout=4.0),
            WaitForWindow(window=second, timeout=30.0),
        ]
    )
    source = generate(recording, GeneratorOptions())
    assert "timeout=4" in source and "timeout=30" in source, source
    assert "are different windows in the" in source


def test_a_scope_that_is_not_a_toplevel_is_waited_for_and_raises(window):
    # `wait_for_element` answers None on timeout and `within=None` means
    # *unscoped*, so a scope that never appeared silently widened the lookup
    # to the whole tree -- the exact failure the scope exists to prevent.
    # `expect_element` is the raising sibling.
    first = ElementRef(
        role="push button", name="OK", path=(("panel", "Left"), ("group", "Shared"))
    )
    second = ElementRef(
        role="push button", name="OK", path=(("panel", "Right"), ("group", "Shared"))
    )
    recording = Recording(
        events=[
            WaitForElement(element=first, timeout=9.0),
            Click(target=Target(x=1, y=2, window=window, element=second)),
        ]
    )
    source = generate(recording, GeneratorOptions())
    # Asserted on the *binding* line, not on a substring of the whole file:
    # the inferred wait itself calls `wait_for_element(role=..., within=...)`,
    # so a prefix search for that text finds the wrong call whenever the
    # formatter leaves it on one line -- which is what happens where ruff is
    # not installed. Caught on the KDE box.
    bindings = [
        line.strip()
        for line in source.splitlines()
        if _re.match(r"\s*\w+ = gui\.(expect|wait_for)_element\(", line)
    ]
    assert bindings, source
    assert all("gui.expect_element(" in line for line in bindings), bindings


def test_a_scoped_wait_anchors_the_window_it_waits_for(window):
    # The wait and the binding must match the title the same way: a plain
    # string matches as a substring, so waiting for "Recorder Check" was
    # satisfied instantly by "Recorder Check Two" while the anchored binding
    # beneath it then raised. Caught by the live capture check.
    element = ElementRef(
        role="push button", name="OK", path=(("application", "app"), ("dialog", "Save"))
    )
    other = ElementRef(
        role="check box", name="OK", path=(("application", "app"), ("dialog", "Open"))
    )
    recording = Recording(
        events=[
            WaitForElement(element=element, timeout=7.0),
            Click(target=Target(x=1, y=2, window=window, element=other)),
        ]
    )
    source = generate(recording, GeneratorOptions())
    assert "gui.expect_window(re.compile(" in double_quoted(source), source
    assert 'gui.expect_window("Save"' not in double_quoted(source), source


def test_a_click_scope_is_still_bound_without_a_wait(window):
    # The other half: a click's container is already there, so binding it
    # must not grow a wait nobody asked for.
    first = ElementRef(role="push button", name="OK", path=(("dialog", "Import"),))
    second = ElementRef(role="push button", name="OK", path=(("dialog", "Export"),))
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=first)),
        Click(target=Target(x=3, y=4, window=window, element=second)),
    )
    assert "gui.expect_window(" not in source
    assert window_scope("Import") in double_quoted(source)
    assert validate(source) == []


def test_a_wait_scoped_to_an_already_bound_dialog_still_waits(window):
    """The scope cache must not swallow the wait.

    A click binds its dialog scope with an immediate lookup and no wait; an
    inferred wait on *another* element in the same dialog then found the
    binding in `scope_vars` and returned it before the `wait` parameter was
    ever consulted -- skipping the `expect_window` the wait pathway exists
    to emit, which is the WindowNotFound-one-line-early failure the
    scoped-wait fix was for.
    """
    button = ElementRef(role="push button", name="OK", path=(("dialog", "Import"),))
    box = ElementRef(role="check box", name="Confirm", path=(("dialog", "Import"),))
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=button)),
        WaitForElement(element=box, timeout=12.0),
    )
    lines = [line.strip() for line in source.splitlines()]
    clicked = next(i for i, line in enumerate(lines) if ".click()" in line)
    waited = next(
        (i for i, line in enumerate(lines) if "gui.expect_window(" in line), None
    )
    used = next(i for i, line in enumerate(lines) if "gui.wait_for_element(" in line)
    assert waited is not None, source
    assert clicked < waited < used, source
    # As long as the wait it is for, not pyguitest's default.
    assert "timeout=12" in lines[waited]
    # And still one binding: the wait reuses the variable the click bound.
    assert sum("gui.window_element(" in line for line in lines) == 1, source
    assert validate(source) == []


def test_a_wait_scoped_to_an_already_bound_pane_waits_and_raises(window):
    """The non-toplevel flavour of the same cache hole.

    A fresh scoped wait binds its pane with `expect_element`; one whose
    pane a click had already bound used to skip the wait entirely. A bare
    `expect_element` now precedes it -- raising, for the reason the binding
    form does: `wait_for_element` answers None on timeout and `within=None`
    means *unscoped*, not "not found".
    """
    first = ElementRef(
        role="push button", name="OK", path=(("panel", "Left"), ("group", "Shared"))
    )
    second = ElementRef(
        role="push button", name="OK", path=(("panel", "Right"), ("group", "Shared"))
    )
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=first)),
        Click(target=Target(x=3, y=4, window=window, element=second)),
        WaitForElement(element=first, timeout=9.0),
    )
    lines = [line.strip() for line in source.splitlines()]
    bound = next(
        i for i, line in enumerate(lines) if _re.match(r"\w+ = gui\.element\(", line)
    )
    waited = next(
        (i for i, line in enumerate(lines) if line.startswith("gui.expect_element(")),
        None,
    )
    used = next(i for i, line in enumerate(lines) if "gui.wait_for_element(" in line)
    assert waited is not None, source
    assert bound < waited < used, source
    assert "timeout=9" in lines[waited]
    assert validate(source) == []


def test_an_application_ancestor_is_not_rendered_as_a_window(window):
    """Two same-named elements told apart only by the applications owning them.

    `_disambiguating_ancestor` hands back whatever ancestor is named and
    unshared, and with nothing nearer that is the `application` node. An
    application's accessible name is the program's own, not any window's
    title, so rendering it as `gui.window_element("AppName")` made the
    generated script hunt for a window titled after the program and raise
    WindowNotFound. It keeps the role-and-name element form instead.
    """
    in_one = ElementRef(
        role="push button", name="OK", path=(("application", "AppOne"),)
    )
    in_two = ElementRef(
        role="push button", name="OK", path=(("application", "AppTwo"),)
    )
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=in_one)),
        Click(target=Target(x=3, y=4, window=window, element=in_two)),
    )
    assert "gui.window_element(" not in source, source
    assert 'name="AppOne"' in double_quoted(source), source
    assert 'name="AppTwo"' in double_quoted(source), source
    assert validate(source) == []


def test_absolute_locators_still_warn_about_an_ambiguous_scope():
    """The warning follows the scopes, not the locator mode.

    `_ambiguous_scope_warnings` ran only under locators="element", but
    checks and inferred waits compute `within=` scopes whatever the mode --
    so under "absolute" an ambiguous `window_element` scope was emitted
    with no warning at all.
    """
    in_a = ElementRef(
        role="push button",
        name="OK",
        path=(("application", "A"), ("dialog", "Settings")),
    )
    in_b = ElementRef(
        role="push button",
        name="OK",
        path=(("application", "B"), ("dialog", "Settings")),
    )
    recording = Recording(
        events=[
            WaitForElement(element=in_a, timeout=5.0),
            WaitForElement(element=in_b, timeout=5.0),
        ]
    )
    source = generate(recording, GeneratorOptions(locators="absolute"))
    assert "within=" in source, source
    assert "more than one container is named" in source, source


@pytest.mark.needs_ruff
def test_a_drifting_title_is_dropped_for_the_app_id():
    drifting = WindowRef(
        title="Untitled - Editor", app_id="org.x.E", title_stable=False
    )
    source = render(WindowActivate(window=drifting))
    # The title is not matched on at all -- the whole point of noticing it
    # drifted -- and the helper that looks a window up by app id comes along.
    assert 'gui.wait_for_window("Untitled' not in source
    assert 'gui.expect_window(app_id="org.x.E"' in source
    assert "title drifted while recording" in source
    assert validate(source) == []


def test_a_drifting_title_with_no_app_id_is_used_anyway_with_a_warning():
    drifting = WindowRef(title="Untitled - Editor", title_stable=False)
    source = render(WindowActivate(window=drifting))
    assert "gui.expect_window(" in source
    # The comment wraps, so match a phrase that survives the break.
    assert "match is fragile" in source


def test_two_windows_that_look_the_same_up_are_warned_about(window):
    """Distinct bindings that both find one live window.

    `_window_var` separates two windows by pid, which is right for the
    recording and meaningless at replay, while the lookup matches on title
    alone -- so the script bound two variables to one window and every
    interaction with the second went to the first, looking for all the world
    like two windows were handled.
    """
    first = WindowRef(title="Open File", app_id="org.x.A", pid=100)
    second = WindowRef(title="Open File", app_id="org.x.A", pid=200)
    recording = Recording(
        events=[
            WindowActivate(window=first),
            WindowActivate(window=second),
        ]
    )
    source = generate(recording, GeneratorOptions())
    # The comment wraps, so match a phrase that survives the break.
    assert "are different windows in the" in source
    assert "replaying desktop" in source
    assert validate(source) == []


def test_one_window_mentioned_twice_is_not_warned_about(window):
    # The false positive to avoid: one window, two interactions, one binding.
    same = WindowRef(title="Open File", app_id="org.x.A", pid=100)
    recording = Recording(
        events=[WindowActivate(window=same), WindowActivate(window=same)]
    )
    source = generate(recording, GeneratorOptions())
    assert "are different windows" not in source
    assert validate(source) == []


def test_a_title_containing_a_timeout_argument_is_not_a_collision(window):
    """The timeout stripped for the collision check is the *argument*.

    `_TIMEOUT_ARG` ran unanchored over the rendered lookup, so a window
    literally titled "Report, timeout=10 Draft" had that substring stripped
    from inside its own quoted literal -- making its identity equal to a
    window titled "Report Draft" and warning about a collision that does
    not exist.
    """
    first = WindowRef(title="Report, timeout=10 Draft", app_id="org.x.E", pid=1)
    second = WindowRef(title="Report Draft", app_id="org.x.E", pid=2)
    recording = Recording(
        events=[WindowActivate(window=first), WindowActivate(window=second)]
    )
    source = generate(recording, GeneratorOptions())
    assert "are different windows" not in source, source


def test_a_drifting_title_beats_an_ambiguous_app_id():
    # The combination neither branch handled: the app id is shared with
    # another window open at the time, so matching on it picks whichever the
    # replaying desktop answers with first, while the title is merely
    # fragile -- and fragile is said out loud. The generator preferred the
    # app id, because it only asked whether one was present.
    shared = WindowRef(
        title="Open File",
        app_id="plasmashell",
        app_id_ambiguous=True,
        title_stable=False,
    )
    source = render(WindowActivate(window=shared))
    assert 'gui.expect_window(app_id="plasmashell"' not in double_quoted(source)
    assert 'gui.expect_window("Open File"' in double_quoted(source)
    assert "match is fragile" in source
    assert validate(source) == []


def test_an_ambiguous_app_id_with_no_title_is_not_matched_on(save_button):
    # Seen live on KDE: a desktop shell's own desktop, panels, and popups can
    # all report the same app_id ("plasmashell"). Matching on it alone would
    # silently find whichever one happens to be listed first, not the one
    # actually meant, so this must fall back the same way a window with
    # neither field at all does -- not emit `_window_by_app_id`.
    popup = WindowRef(title="", app_id="plasmashell", app_id_ambiguous=True)
    source = render(WindowActivate(window=popup))
    assert "_window_by_app_id" not in source
    # The comment wraps, so match a phrase that survives the break.
    assert "'plasmashell'" in source
    assert "was shared by another" in source
    assert validate(source) == []


def test_an_ambiguous_app_id_drag_endpoint_falls_back_to_absolute_coordinates():
    popup = WindowRef(
        title="",
        app_id="plasmashell",
        app_id_ambiguous=True,
        geometry=(8, 501, 655, 517),
    )
    source = render(
        Drag(
            start=Target(x=100, y=100),
            end=Target(x=667, y=965, window=popup),
        )
    )
    assert "_window_by_app_id" not in source
    assert "667, 965" in source
    assert validate(source) == []


def test_window_variable_is_named_from_the_app_id_when_there_is_no_title():
    # The title leads where there is one -- it is what a reader recognizes --
    # so the app id's reverse-DNS tail is what names a window without one.
    window = WindowRef(title="", app_id="org.gnome.TextEditor")
    source = render(WindowActivate(window=window))
    assert "texteditor = " in source


def test_validate_rejects_a_call_pyguitest_does_not_have():
    problems = validate("def f(gui):\n    gui.telepathy()\n")
    assert problems == ["pyguitest.Session has no method 'telepathy'"]


def test_validate_rejects_a_method_an_element_does_not_have():
    # A method called on an element is an attribute read on a *result*, which
    # the `gui.*` check cannot see: it matches a Name, not a Call. Left
    # unchecked, that shape reached the file and failed at replay with the
    # AttributeError this now reports at generation time.
    source = "def f(gui, Role):\n    gui.element(role=Role.ICON).telepathy()\n"
    assert validate(source) == ["pyguitest.Element has no method 'telepathy'"]


def test_validate_accepts_what_a_generated_script_calls_on_an_element():
    # Every shape the generator emits, plus the accessors it only names when a
    # recording carries that role, and a name -- rather than a call -- whose
    # attribute is nobody's business here.
    source = (
        "def f(gui, Role):\n"
        "    gui.button('Save').click()\n"
        "    gui.checkbox('Enable').click()\n"
        "    gui.dropdown('Country').choose('Norway')\n"
        "    gui.menu_item('Open').click()\n"
        "    gui.link('Docs').click()\n"
        "    gui.text_field('Name').set_text('Ada')\n"
        "    gui.element(role=Role.ICON, name='Computer').double_click()\n"
        "    gui.window_element('Editor').focus()\n"
        "    gui.root_element().children\n"
        "    found = gui.element_at(1, 2)\n"
        "    return found.text\n"
    )
    assert validate(source) == []


def test_validate_sees_the_expression_the_generator_actually_emits(window, monkeypatch):
    # The pair above works on shapes written by hand here. This one takes the
    # generator's own output for a double click and pretends the installed
    # Element has lost the method -- so a check that did not recognise the
    # emitted shape would pass those two and fail this, instead of reporting
    # nothing while looking thorough.
    icon = ElementRef(role="icon", name="Computer", extents=(10, 20, 64, 64))
    source = render(
        Click(target=Target(x=40, y=50, window=window, element=icon), count=2)
    )
    assert validate(source) == []

    real = generator_module._public_names

    def without_double_click(attribute: str) -> frozenset[str]:
        names = real(attribute)
        return names - {"double_click"} if attribute == "Element" else names

    monkeypatch.setattr(generator_module, "_public_names", without_double_click)
    assert validate(source) == ["pyguitest.Element has no method 'double_click'"]


def test_validate_rejects_a_capability_and_a_role_pyguitest_does_not_have():
    source = "def f(gui, Capability, Role):\n    gui.require(Capability.TELEPATHY)\n"
    assert validate(source) == ["pyguitest has no Capability 'TELEPATHY'"]
    source = "def f(gui, Role):\n    gui.element(role=Role.HOLOGRAM)\n"
    assert validate(source) == ["pyguitest has no Role 'HOLOGRAM'"]


def test_validate_rejects_a_keyword_pyguitest_does_not_take():
    # A method that still exists with an argument it no longer takes is the
    # quiet half of an API moving: the call resolves, the file compiles, and the
    # TypeError waits for whichever replay reaches that line. `interval=` is the
    # keyword this generator's own waits are built on.
    source = "def f(gui):\n    gui.wait_for_element(name='Save', cadence=1.0)\n"
    assert validate(source) == [
        "pyguitest.Session.wait_for_element() takes no keyword argument 'cadence'"
    ]


def test_validate_rejects_a_keyword_that_only_matches_a_var_positional_name():
    # `Session.require(self, *capabilities)` refuses a `capabilities=` keyword
    # outright -- Python never lets a *args name be passed by keyword -- so this
    # is the shape the check exists for. Keeping that name in the accepted set
    # let it through unreported.
    source = "def f(gui):\n    gui.require(capabilities=1)\n"
    assert validate(source) == [
        "pyguitest.Session.require() takes no keyword argument 'capabilities'"
    ]


def test_validate_rejects_a_keyword_an_element_method_does_not_take():
    # The Session check's pair: `gui.<factory>(...).<method>(...)` is an
    # Element method call, not a Session one, and went unchecked until now.
    source = "def f(gui):\n    gui.button('Save').click(cadence=1.0)\n"
    assert validate(source) == [
        "pyguitest.Element.click() takes no keyword argument 'cadence'"
    ]


def test_validate_accepts_the_keywords_the_generator_actually_writes(window):
    # The pair to the check above, and the reason it can be trusted: the
    # keywords the generator emits -- `timeout=`, `interval=`, `name=`,
    # `within=`, `app_id=` -- are all read off the installed `Session` rather
    # than off a list kept here, so a release that drops one is caught by the
    # same test that would catch the method going away.
    import pyguitest

    button = ElementRef(role="push button", name="Save", extents=(1, 2, 3, 4))
    label = ElementRef(role="label", name="Status", extents=(30, 300, 200, 20))
    source = render(
        WindowActivate(window=window),
        WaitForWindow(window=window, timeout=20),
        WaitForElement(element=ElementRef(role="dialog", name="Save As")),
        WaitForIdle(window=window, pid=99, timeout=30),
        Click(target=Target(x=10, y=20, window=window, element=button)),
        TextInput(text="Ada"),
        Assertion(
            check="text",
            target=Target(x=60, y=310, window=window, element=label),
            expected="Saved",
        ),
    )
    checked = 0
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "gui"
        ):
            continue
        parameters = inspect.signature(getattr(pyguitest.Session, func.attr)).parameters
        for keyword in node.keywords:
            assert keyword.arg is None or keyword.arg in parameters, (
                f"Session.{func.attr} has no {keyword.arg}="
            )
            checked += 1
    # The timeouts, the two intervals and the element filters this is here for.
    assert checked > 2
    assert validate(source) == []


def test_validate_rejects_a_name_nothing_binds():
    # The failure this exists for: `wait_for_idle` used to read a pid off an
    # `app` variable no generated line ever defined. It compiles; it raises
    # NameError the moment it runs.
    problems = validate("def f(gui):\n    gui.wait_for_idle(app.pid)\n")
    assert problems == ["line 2: 'app' is used but never assigned"]


def test_validate_reports_a_syntax_error():
    assert validate("def (:\n")[0].startswith("syntax error")


def test_empty_recording_still_generates_a_valid_module():
    source = generate(Recording(), GeneratorOptions(include_header=False))
    assert validate(source) == []
    assert "pass" in source


def test_format_output_false_skips_ruff_and_keeps_the_unformatted_rendering(
    window, save_button
):
    # `_literal` renders through `ast.unparse`, which quotes with single
    # quotes; `_format` (a `ruff format` shell-out) is what normalizes that to
    # the project's double-quoted style afterward. Nothing here ever turns
    # `format_output` off, so a generator that called `_format` unconditionally
    # would still pass every other test in this file.
    source = render(
        Click(target=Target(x=180, y=90, window=window, element=save_button)),
        format_output=False,
    )
    assert "gui.button('Save').click()" in source
    assert 'gui.button("Save").click()' not in source
    assert validate(source) == []


class TestRuffDetection:
    """`_ruff_argv` decides how -- or whether -- `_format` reaches ruff.

    The gate that skips the rendering-assertion tests (conftest) asks this
    same function, so a box where the two disagreed would either fail those
    tests or skip them while `_format` quietly formatted anyway.
    """

    def test_the_path_binary_wins_when_present(self, monkeypatch):
        monkeypatch.setattr(generator_module.shutil, "which", lambda _: "/usr/bin/ruff")
        assert generator_module._ruff_argv() == ["/usr/bin/ruff"]

    def test_an_importable_ruff_is_used_when_no_binary_is_on_path(self, monkeypatch):
        # Stock COSMIC: `python -m ruff` works, but no `ruff` entry point is on
        # PATH. Formatting must still run -- through the module, with this
        # interpreter -- not degrade to single-quoted source.
        monkeypatch.setattr(generator_module.shutil, "which", lambda _: None)
        monkeypatch.setattr(
            generator_module.importlib.util,
            "find_spec",
            lambda name: object() if name == "ruff" else None,
        )
        assert generator_module._ruff_argv() == [sys.executable, "-m", "ruff"]

    def test_none_when_ruff_is_neither_on_path_nor_importable(self, monkeypatch):
        monkeypatch.setattr(generator_module.shutil, "which", lambda _: None)
        monkeypatch.setattr(
            generator_module.importlib.util, "find_spec", lambda name: None
        )
        assert generator_module._ruff_argv() is None

    def test_a_find_spec_that_raises_is_treated_as_absent(self, monkeypatch):
        # find_spec can raise for a half-installed package; that must read as
        # "no ruff" and let generation fall back to unformatted source, not
        # crash the whole render.
        monkeypatch.setattr(generator_module.shutil, "which", lambda _: None)

        def boom(_name):
            raise ValueError("broken package state")

        monkeypatch.setattr(generator_module.importlib.util, "find_spec", boom)
        assert generator_module._ruff_argv() is None


def test_function_name_is_used_for_both_the_definition_and_the_call():
    # `main` is never varied in any other test, so a generator that hard-coded
    # `main` at either the `def` or the `if __name__` call site -- rendering
    # `run_scenario()` calling into an undefined `main` -- would still pass
    # everything else here. `validate` catches an undefined name, but only if
    # a test actually asks for a name other than the default.
    source = generate(
        Recording(),
        GeneratorOptions(include_header=False, function_name="run_scenario"),
    )
    assert "def run_scenario() -> None:" in source
    assert "run_scenario()" in source
    assert "def main(" not in source
    assert validate(source) == []


class TestHowMuchOfTheScriptAimsAtElements:
    """The targeting summary: the proportion, which no per-event comment carries.

    Each fallback comment explains why *one* click became a coordinate. What
    decides whether the whole script survives the application being laid out
    differently is how much of it is named at all, and that was in the file
    only for somebody willing to count the calls by hand.
    """

    BUTTON = ElementRef(
        role="push button",
        name="Save",
        extents=(180, 80, 80, 30),
        actions=("click",),
        path=(("frame", "Example"),),
    )

    def _summary(self, *events, screens=((0, 1920, 1080, 1.0),), **options):
        recording = Recording(
            environment=Environment(screens=[tuple(s) for s in screens]),
            events=list(events),
        )
        source = generate(recording, GeneratorOptions(**options))
        lines, taking = [], False
        for line in source.splitlines():
            if "targeting:" in line:
                taking = True
            elif taking and not line.startswith("#     "):
                break
            if taking:
                lines.append(line.lstrip("# ").strip())
        return " ".join(lines)

    def _named(self, window):
        return Click(
            timestamp=1.0,
            target=Target(x=220, y=95, window=window, element=self.BUTTON),
        )

    def test_the_three_kinds_are_counted_and_shown_as_shares(self, window):
        summary = self._summary(
            self._named(window),
            Click(timestamp=2.0, target=Target(x=300, y=300, window=window)),
            Click(timestamp=3.0, target=Target(x=40, y=40)),
        )
        assert "of 3 pointer actions" in summary
        assert "1 (33%) named an element" in summary
        assert "1 (33%) a window-relative point" in summary
        assert "1 (33%) a screen coordinate" in summary

    def test_a_drag_counts_once_rather_than_once_per_endpoint(self, window):
        # The whole reason the tally does not live in `_point`: a drag renders
        # two points and a route of several more, and counting those would
        # report a file as mostly-coordinates on the strength of one gesture.
        summary = self._summary(
            Drag(
                timestamp=1.0,
                start=Target(x=200, y=200, window=window),
                end=Target(x=300, y=320, window=window),
            )
        )
        assert "of 1 pointer action" in summary
        assert "1 (100%) a window-relative point" in summary

    def test_a_scroll_counts_once_despite_its_positioning_move(self, window):
        # `_emit_scroll` calls `_move` to put the pointer back first; that
        # move belongs to the scroll, not beside it.
        summary = self._summary(
            Scroll(timestamp=1.0, target=Target(x=300, y=300, window=window), dy=-2)
        )
        assert "of 1 pointer action" in summary

    def test_generate_with_targeting_surfaces_the_same_tally(self, window):
        # The report is the file's own numbers, surfaced for the CLI run
        # summary: both come from the one tally `render` keeps, so the two
        # can never disagree -- the CLI re-deriving the classification from
        # target fields is exactly the second copy that went stale.
        from pyguitest_recorder.generator import generate_with_targeting

        recording = Recording(
            events=[
                self._named(window),
                Click(timestamp=2.0, target=Target(x=300, y=300, window=window)),
                Scroll(timestamp=3.0, target=Target(x=40, y=40), dy=1),
            ]
        )
        source, report = generate_with_targeting(recording, GeneratorOptions())
        assert (report.named, report.window_relative, report.absolute) == (1, 1, 1)
        assert "1 (33%)" in source.replace("\n#     ", " ")
        assert [(d.kind, d.shape) for d in report.degraded] == [
            ("click", "window-relative"),
            ("scroll", "absolute"),
        ]
        assert (report.degraded[0].x, report.degraded[0].y) == (300, 300)

    def test_travel_is_not_an_action(self, window):
        # A motion run is how the pointer got there, not something it did to
        # anything -- and counting it would swamp the proportion with travel.
        summary = self._summary(
            MouseMove(timestamp=1.0, target=Target(x=10, y=10, window=window)),
            MouseMove(timestamp=1.1, target=Target(x=20, y=20, window=window)),
            self._named(window),
            motion="recorded",
        )
        assert "of 1 pointer action" in summary
        assert "1 (100%) named an element" in summary

    def test_a_fully_semantic_script_is_told_it_survives_a_move(self, window):
        summary = self._summary(self._named(window))
        assert "every one of them survives the window moving" in summary
        assert "screen coordinate survives" not in summary

    def test_a_script_with_no_screen_coordinate_is_not_told_what_one_costs(
        self, window
    ):
        summary = self._summary(
            Click(timestamp=1.0, target=Target(x=300, y=300, window=window))
        )
        assert "a window-relative point survives the window moving" in summary
        assert "a screen coordinate survives" not in summary

    def test_a_screen_coordinate_standing_alone_explains_itself(self, window):
        # "survives none of those" needs the window-relative clause to point
        # at; with no window-relative point in the file it pointed at nothing.
        summary = self._summary(Click(timestamp=1.0, target=Target(x=40, y=40)))
        assert "none of those" not in summary
        assert "none of that: not the window moving" in summary

    def test_screen_geometry_is_named_where_coordinates_are_screen_ones(self, window):
        summary = self._summary(
            Click(timestamp=1.0, target=Target(x=40, y=40)),
            screens=((0, 2560, 1440, 1.5), (1, 1920, 1080, 1.0)),
        )
        # The scale only where it is not 1: that is the one a replay machine
        # can differ on without anybody thinking to check.
        assert "recorded at 2560x1440@1.5x, 1920x1080" in summary

    def test_a_recording_that_reported_no_screens_names_no_geometry(self, window):
        summary = self._summary(
            Click(timestamp=1.0, target=Target(x=40, y=40)), screens=()
        )
        assert "a screen coordinate survives" in summary
        assert "recorded at" not in summary

    def test_absolute_mode_reports_every_action_as_a_screen_coordinate(self, window):
        # The element was nameable; the mode is what made it a point, and the
        # summary reports the file as it actually is rather than as it could
        # have been.
        summary = self._summary(self._named(window), locators="absolute")
        assert "0 (0%) named an element" in summary
        assert "1 (100%) a screen coordinate" in summary

    def test_a_script_with_no_pointer_action_gets_no_summary(self):
        assert self._summary(KeyStroke(timestamp=1.0, key="Return")) == ""

    def test_a_click_the_action_route_dropped_is_not_a_named_action(self, window):
        """A refused click is not in the file, so it is not in the count.

        Under `click_via = "action"` an element with no click action is
        dropped with a comment -- and it was tallied as "named an element",
        so a script whose every click was refused summarised as 100% named.
        A dropped click aims at nothing; only the rendered coordinate click
        should count here.
        """
        # actions=() is "asked, and offers none" -- None would be the old
        # optimism and renders a named click anyway. The companion is a
        # scroll because the action route drops *every* unrendered click
        # (its contract is no pointer injection at all), so only a
        # non-click action can anchor the count.
        unactionable = ElementRef(
            role="push button",
            name="Save",
            extents=(180, 80, 80, 30),
            actions=(),
        )
        summary = self._summary(
            Click(
                timestamp=1.0,
                target=Target(x=220, y=95, window=window, element=unactionable),
            ),
            Scroll(timestamp=2.0, target=Target(x=300, y=300, window=window), dy=-1),
            click_via="action",
        )
        assert "of 1 pointer action " in summary
        assert "0 (0%) named an element" in summary

    def test_a_script_of_only_dropped_clicks_has_no_summary(self, window):
        unactionable = ElementRef(
            role="push button",
            name="Save",
            extents=(180, 80, 80, 30),
            actions=(),
        )
        summary = self._summary(
            Click(
                timestamp=1.0,
                target=Target(x=220, y=95, window=window, element=unactionable),
            ),
            click_via="action",
        )
        assert summary == ""

    def test_a_cancelled_disclosure_pair_is_not_a_named_action(self, window):
        # Two clicks on the triangle cancel out and render a comment alone;
        # a comment is not a pointer action the file performs.
        row = ElementRef(
            role="table cell",
            name="Documents",
            extents=(83, 131, 552, 21),
            expanded=False,
            selectable=True,
        )
        summary = self._summary(
            Click(
                timestamp=1.0,
                target=Target(x=63, y=141, window=window, element=row),
                count=2,
            ),
            self._named(window),
        )
        assert "of 1 pointer action " in summary
        assert "1 (100%) named an element" in summary

    def test_a_drag_is_classified_by_its_weakest_point(self, window):
        """One gesture, counted screen-bound if any of its points is.

        A drag out of a window onto the desktop renders its end as a raw
        screen pair; classified by where it began, the summary reported a
        file as free of screen coordinates while the `gui.drag(...)` right
        there carried one -- and the recorded display geometry note was
        omitted with it.
        """
        summary = self._summary(
            Drag(
                timestamp=1.0,
                start=Target(x=200, y=200, window=window),
                end=Target(x=900, y=700),
            )
        )
        assert "1 (100%) a screen coordinate" in summary
        assert "recorded at 1920x1080" in summary

    def test_a_route_crossing_frames_pins_the_drag_to_the_screen(self, window):
        # Both endpoints survive a window move; the route between them does
        # not, because a frame-crossing route is rendered as raw screen
        # pairs -- the gesture is only as portable as its weakest point.
        summary = self._summary(
            Drag(
                timestamp=1.0,
                start=Target(x=200, y=200, window=window),
                end=Target(x=400, y=380, window=window),
                route=(
                    Target(x=250, y=120),
                    Target(x=390, y=160),
                ),
            )
        )
        assert "1 (100%) a screen coordinate" in summary

    def test_it_comes_after_the_warning_that_nothing_is_checked(self, window):
        # `_NO_CHECKS` is placed first among the warnings deliberately: a
        # reader should meet "this script verifies nothing" before commentary
        # about which locator things fell back to. The summary is about the
        # whole file, so it concludes rather than leads.
        recording = Recording(
            environment=Environment(screens=[(0, 1920, 1080, 1.0)]),
            events=[Click(timestamp=1.0, target=Target(x=40, y=40))],
        )
        source = generate(recording, GeneratorOptions())
        assert source.index("checks nothing") < source.index("targeting:")

    def test_the_summary_is_a_note_rather_than_a_warning(self, window):
        # It is commentary about the finished file, not a thing the script
        # could not do -- so `--no-header` drops it, as it drops the rest of
        # the notes, while every WARNING survives.
        source = generate(
            Recording(events=[self._named(window)]),
            GeneratorOptions(include_header=False),
        )
        assert "targeting:" not in source


def test_header_records_the_xwayland_caveat():
    from pyguitest_recorder.model import Environment

    recording = Recording(
        environment=Environment(xwayland=True, session_type="xwayland")
    )
    source = generate(recording)
    assert "XWayland" in source


def test_header_tells_a_wayland_recording_what_replay_needs():
    # Capture came from evdev below the compositor; replay cannot go back that
    # way, and the default transport's pointer events are dropped before the
    # compositor on some Wayland sessions. A script that says nothing about
    # that looks valid and silently does not click.
    from pyguitest_recorder.model import Environment

    recording = Recording(
        environment=Environment(capture_backend="wayland-evdev", session_type="wayland")
    )
    source = generate(recording)
    assert "eiinput" in source
    # And it stays advice, not a changed call: naming an opt-in backend in the
    # connect() would stop every unattended replay for a consent dialog.
    assert "pyguitest.connect()" in source


def test_an_x11_recording_is_told_none_of_that():
    from pyguitest_recorder.model import Environment

    recording = Recording(
        environment=Environment(capture_backend="xrecord", session_type="x11")
    )
    assert "eiinput" not in generate(recording)


# -- regressions -------------------------------------------------------------
# Every test below stands for a bug that shipped in the first cut of this
# generator and produced a script that compiled, validated and misbehaved.


def test_a_right_click_on_a_named_element_stays_a_right_click(window, save_button):
    # Element.click() takes no button, so routing a recorded right click
    # through it turned a context menu into an ordinary activation.
    source = render(
        Click(target=Target(x=180, y=90, window=window, element=save_button), button=3)
    )
    assert "gui.click(3)" in source
    assert 'gui.button("Save").click()' not in source
    assert "Element.click() takes no button" in source


@pytest.mark.needs_ruff
def test_a_left_click_still_prefers_the_element(window, save_button):
    source = render(
        Click(target=Target(x=180, y=90, window=window, element=save_button))
    )
    assert 'gui.button("Save").click()' in source


def test_a_click_on_an_element_with_no_atspi_actions_falls_back_to_a_coordinate(
    window,
):
    # KDE's QML-based Kickoff menu publishes its category labels with no
    # AT-SPI Action interface at all. Element.click() falls back to it only
    # after dogtail's own coordinate click fails needing GNOME's ponytail
    # daemon -- absent on KDE -- so with no action either, this element was
    # never clickable through the accessible tree and the recording should
    # say so up front rather than emit a call guaranteed to raise at replay.
    office = ElementRef(
        role="label", name="Office", extents=(40, 300, 120, 24), actions=()
    )
    source = render(Click(target=Target(x=60, y=310, window=window, element=office)))
    assert "gui.element(role=Role.LABEL, name='Office').click()" not in source
    assert "gui.click()" in source
    assert "offered AT-SPI no click or" in source


@pytest.mark.needs_ruff
def test_an_element_with_unrecorded_actions_still_prefers_the_element(window):
    # A session saved before this field existed deserializes with
    # actions=None -- unknown, not "confirmed none" -- and --regenerate on it
    # should not downgrade elements that were working fine to coordinates.
    save = ElementRef(role="push button", name="Save", actions=None)
    source = render(Click(target=Target(x=180, y=90, window=window, element=save)))
    assert 'gui.button("Save").click()' in source


# -- click_via -----------------------------------------------------------


@pytest.mark.needs_ruff
def test_click_via_auto_keeps_todays_plain_click(window, save_button):
    # The default: no via= is written, so the generated script is byte-for-byte
    # what it was before the option existed -- pyguitest's own ladder decides.
    source = render(
        Click(target=Target(x=180, y=90, window=window, element=save_button)),
        click_via="auto",
    )
    assert 'gui.button("Save").click()' in source
    assert "via=" not in source


@pytest.mark.needs_ruff
@pytest.mark.needs_via
def test_click_via_pointer_emits_the_pointer_route(window):
    button = ElementRef(role="push button", name="Save", extents=(100, 50, 80, 24))
    source = render(
        Click(target=Target(x=180, y=90, window=window, element=button)),
        click_via="pointer",
    )
    assert 'gui.button("Save").click(via="pointer")' in source
    assert validate(source) == []


@pytest.mark.needs_ruff
@pytest.mark.needs_via
def test_click_via_action_emits_the_action_route(window, save_button):
    source = render(
        Click(target=Target(x=180, y=90, window=window, element=save_button)),
        click_via="action",
    )
    assert 'gui.button("Save").click(via="action")' in source
    assert validate(source) == []


@pytest.mark.needs_via
def test_click_via_pointer_names_an_actionless_element(window):
    # Under the ladder an element with no click action falls to a coordinate
    # (see test_a_click_on_an_element_with_no_atspi_actions_...); the pointer
    # route needs only a rectangle to aim at, so the name survives.
    label = ElementRef(
        role="label", name="Office", extents=(40, 300, 120, 24), actions=()
    )
    source = render(
        Click(target=Target(x=60, y=310, window=window, element=label)),
        click_via="pointer",
    )
    assert 'click(via="pointer")' in source
    assert "Role.LABEL" in source
    assert "move_mouse" not in source
    assert validate(source) == []


@pytest.mark.needs_via
def test_click_via_pointer_without_a_rectangle_stays_a_coordinate(window):
    # The pointer route's one requirement is a rectangle to aim at; without it
    # the click has to stay a coordinate, and the comment says why.
    label = ElementRef(role="label", name="Office", extents=None, actions=("click",))
    source = render(
        Click(target=Target(x=60, y=310, window=window, element=label)),
        click_via="pointer",
    )
    assert 'click(via="pointer")' not in source
    assert "gui.click()" in source
    assert "published no rectangle to aim" in source


@pytest.mark.needs_via
def test_click_via_pointer_declares_the_pointer_capabilities(window):
    save = ElementRef(role="push button", name="Save", extents=(100, 50, 80, 24))
    source = render(
        Click(target=Target(x=180, y=90, window=window, element=save)),
        click_via="pointer",
    )
    assert "Capability.ELEMENT_GEOMETRY" in source
    assert "Capability.POINTER_MOVE" in source
    assert "Capability.POINTER_BUTTON" in source
    assert "Capability.ELEMENT_ACTION" not in source


def test_click_via_action_declares_the_action_capability(window, save_button):
    source = render(
        Click(target=Target(x=180, y=90, window=window, element=save_button)),
        click_via="action",
    )
    assert "Capability.ELEMENT_ACTION" in source
    assert "Capability.POINTER_BUTTON" not in source


def test_click_via_pointer_does_not_touch_a_double_click(window):
    # A double click is already the pointer pathway (Element.double_click has no
    # action spelling), so the option leaves it alone rather than annotating it.
    icon = ElementRef(role="icon", name="Computer", extents=(10, 20, 64, 64))
    source = render(
        Click(target=Target(x=40, y=50, window=window, element=icon), count=2),
        click_via="pointer",
    )
    assert ".double_click()" in source
    assert "double_click(via=" not in source


def test_click_via_pointer_does_not_touch_a_select(window):
    # select() names its own act and takes no via=, whichever route is chosen.
    item = ElementRef(role="tree item", name="Q1", actions=(), selectable=True)
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=item)),
        click_via="pointer",
    )
    assert ".select()" in source
    assert "select(via=" not in source


@pytest.mark.needs_ruff
def test_an_unrecognised_click_via_falls_back_to_the_default(window, save_button):
    # Nothing validates config *values*, only keys, so a typo arrives intact.
    # Falling back to the recorded behaviour is the conservative answer, the
    # same way an unknown motion value does.
    source = render(
        Click(target=Target(x=180, y=90, window=window, element=save_button)),
        click_via="pointr",
    )
    assert 'gui.button("Save").click()' in source
    assert "via=" not in source
    assert validate(source) == []


@pytest.mark.needs_via
def test_click_via_action_leaves_an_actionless_element_unclicked(window):
    # The action route exists for a replay that must not inject a pointer, so
    # an element with no click action is left unclicked with a note, rather
    # than falling through to gui.click() at a coordinate the way the ladder
    # does.
    label = ElementRef(
        role="label", name="Office", extents=(40, 300, 120, 24), actions=()
    )
    source = render(
        Click(target=Target(x=60, y=310, window=window, element=label)),
        click_via="action",
    )
    assert "gui.click()" not in source
    assert "click(via=" not in source
    assert "left it unclicked" in source
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_click_via_unsupported_route_warns_even_without_a_header(
    monkeypatch, window, save_button
):
    # include_header=False drops the footer where warnings normally land, so
    # the lost-route note has to survive as a body comment instead of
    # vanishing with the header.
    monkeypatch.setattr(
        generator_module, "_element_keywords", lambda: {"click": frozenset()}
    )
    source = render(
        Click(target=Target(x=180, y=90, window=window, element=save_button)),
        click_via="pointer",
    )
    assert 'gui.button("Save").click()' in source
    assert "no via=" in source
    assert validate(source) == []


def test_a_scroll_puts_the_pointer_back_where_it_was_recorded(window):
    # The wheel acts on whatever is under the pointer, so a scroll emitted
    # without a move scrolled whichever widget the previous action left it on.
    source = render(Scroll(target=Target(x=420, y=315, window=window), dy=3))
    body = source.split("gui.scroll")[0]
    assert "gui.move_mouse(example_x + 320, example_y + 265)" in body
    assert "gui.scroll(dy=3)" in source


def test_a_scroll_at_the_same_point_does_not_move_twice(window):
    target = Target(x=420, y=315, window=window)
    source = render(Click(target=target), Scroll(target=target, dy=1))
    assert source.count("gui.move_mouse") == 1


def test_a_scroll_of_nothing_emits_nothing(window):
    source = render(Scroll(target=Target(x=1, y=2, window=window)))
    assert "gui.scroll" not in source


@pytest.mark.needs_ruff
def test_hotkeys_name_keys_the_way_send_keys_resolves_them():
    # `{RET}` is not the abbreviation for Return -- `ENT` is -- so truncating
    # a keysym to three letters produced a key send_keys cannot resolve. The
    # full name works, because an unabbreviated name is passed to press_key.
    source = render(
        HotKey(keys=("ctrl", "Return")),
        HotKey(keys=("ctrl", "Down")),
        HotKey(keys=("alt", "Prior")),
    )
    assert 'gui.send_keys("^({Return})")' in source
    assert 'gui.send_keys("^({Down})")' in source
    assert 'gui.send_keys("%({Prior})")' in source


@pytest.mark.needs_ruff
def test_a_hotkey_on_a_grammar_character_is_escaped():
    source = render(HotKey(keys=("ctrl", "+")), HotKey(keys=("ctrl", "(")))
    assert 'gui.send_keys("^({+})")' in source
    assert 'gui.send_keys("^({(})")' in source


def test_a_hotkey_requires_key_event_not_text_entry():
    # send_keys declares no capability of its own and reaches the keyboard
    # through press_key; requiring TEXT_ENTRY let require() pass on a backend
    # that cannot press a modifier.
    source = render(HotKey(keys=("ctrl", "s")))
    assert "Capability.KEY_EVENT" in source
    assert "Capability.TEXT_ENTRY" not in source


def test_wait_for_idle_takes_its_pid_from_the_window(window):
    # It used to read `app.pid` off a variable no generated line ever bound,
    # which compiles and then raises NameError on the first run.
    source = render(WaitForIdle(window=window, pid=99, timeout=30))
    assert "gui.wait_for_idle(example.pid, timeout=30, interval=0.2)" in source
    assert "example = gui.expect_window(" in source
    assert "Capability.WINDOW_PID" in source
    assert validate(source) == []


def test_wait_for_idle_with_no_window_degrades_to_a_sleep():
    source = render(WaitForIdle(pid=99))
    assert "gui.wait(" in source
    assert validate(source) == []


def test_a_window_title_with_regex_metacharacters_is_emitted_unescaped():
    # pyguitest's own wait_for_window matches a plain string literally now
    # (as a substring) -- escaping it here too would double-escape and break
    # the match (see _title_pattern's docstring). "Doc (1) [draft]+" is
    # exactly the kind of title that broke under the old double-escaping
    # regression this guards against.
    title = "Doc (1) [draft]+"
    source = render(
        WindowActivate(window=WindowRef(title=title, geometry=(0, 0, 9, 9)))
    )
    assert window_pattern(source) == title
    assert validate(source) == []


def test_a_title_with_no_metacharacters_is_emitted_unchanged():
    source = render(WindowActivate(window=WindowRef(title="Text Editor")))
    assert window_pattern(source) == "Text Editor"


def test_a_window_named_like_the_session_does_not_shadow_it():
    # `gui = gui.wait_for_window(...)` compiles, validates, and then fails on
    # the next line with an AttributeError about a Window.
    source = render(
        Click(
            target=Target(
                x=5, y=5, window=WindowRef(title="gui", geometry=(0, 0, 9, 9))
            )
        )
    )
    assert "gui = gui.wait_for_window" not in source
    assert validate(source) == []


def test_a_window_named_like_a_keyword_does_not_break_the_file():
    source = render(
        Click(
            target=Target(
                x=5, y=5, window=WindowRef(app_id="org.x.class", geometry=(0, 0, 9, 9))
            )
        )
    )
    assert validate(source) == []
    compile(source, "<test>", "exec")


def test_absolute_coordinates_are_honoured_for_typing_too(window):
    # The element path for text ignored the locator setting entirely, so
    # --absolute-coordinates still emitted set_text on a named field.
    field = ElementRef(role="entry", name="Name")
    source = render(
        TextInput(text="Ada", target=Target(x=1, y=2, window=window, element=field)),
        locators="absolute",
    )
    assert "gui.type_text" in source
    assert "text_field" not in source


def test_a_window_nothing_uses_is_still_waited_for_but_not_bound(window, save_button):
    source = render(
        Click(target=Target(x=180, y=90, window=window, element=save_button))
    )
    assert "gui.wait_for_window" not in source  # no coordinate needed it at all


def test_a_window_a_coordinate_needs_keeps_its_name(window):
    source = render(Click(target=Target(x=180, y=90, window=window)))
    assert "example = gui.expect_window(" in source


def test_binding_a_window_never_raises_or_focuses_it(window):
    # Regression, found live on MATE: binding a window used to activate it,
    # so a script that only wanted the desktop's origin to offset a menu
    # click by raised the desktop, dismissed the open menu, and clicked on
    # nothing. Only a recorded WindowActivate may focus anything.
    source = render(Click(target=Target(x=180, y=90, window=window)))
    assert "gui.focus_window(" not in source
    assert "gui.activate_window(" not in source
    assert "Capability.WINDOW_ACTIVATE" not in source


def test_a_recorded_activation_still_focuses_and_declares_it(window):
    source = render(WindowActivate(window=window))
    assert "gui.focus_window(example)" in source
    assert "Capability.WINDOW_ACTIVATE" in source


def test_typing_confirms_focus_first(window):
    # Regression: a keystroke goes to whatever holds focus, and a freshly
    # opened window can exist before the window manager has focused it --
    # seen live twice as typed text landing in the terminal the replay was
    # running in. A click lands at a coordinate regardless; typing does not.
    source = render(
        Click(target=Target(x=10, y=10, window=window)),
        TextInput(text="Ada", target=Target(x=10, y=10, window=window)),
    )
    assert "gui.focus_window(example)" in source
    assert source.index("gui.focus_window(example)") < source.index("gui.type_text(")
    assert "Capability.WINDOW_ACTIVATE" in source


def test_confirming_focus_re_reads_the_window_origin_afterwards(window):
    """`focus_window` can move a window, so the cached origin has to go.

    `_emit_windowactivate` has always cleared the geometry and pointer
    caches after emitting `focus_window`, and said why: raising a window can
    move it. `_focus_before_typing` emits the same call and did not, so a
    window-relative click after a focus switch reused the origin read before
    the window moved — a click at coordinates from the window's old place.
    """
    anonymous = ElementRef(role="panel")
    source = render(
        Click(target=Target(x=420, y=315, window=window, element=anonymous)),
        TextInput(text="Ada", target=Target(x=420, y=315, window=window)),
        Click(target=Target(x=420, y=315, window=window, element=anonymous)),
    )
    assert "gui.focus_window(example)" in source
    # Twice: once for the first click, once after the focus call.
    assert source.count("gui.geometry(example)") == 2, source


def test_focus_is_confirmed_once_per_window_not_once_per_run(window):
    source = render(
        TextInput(text="one", target=Target(x=10, y=10, window=window)),
        TextInput(text="two", target=Target(x=10, y=10, window=window)),
    )
    assert source.count("gui.focus_window(") == 1


def test_a_key_tap_confirms_focus_too(window):
    source = render(KeyStroke(key="Return", target=Target(x=10, y=10, window=window)))
    assert "gui.focus_window(example)" in source


@pytest.mark.needs_ruff
def test_typing_with_no_window_to_focus_still_renders(window):
    source = render(TextInput(text="Ada", target=Target(x=10, y=10)))
    assert "gui.focus_window(" not in source
    assert 'gui.type_text("Ada")' in source


def test_the_header_says_why_a_recording_degraded():
    # "Why is this script all coordinates?" is the first question a reader
    # asks, and the answer was only ever printed to the terminal that made it.
    from pyguitest_recorder.model import Environment

    recording = Recording(
        environment=Environment(
            notes=["element resolution off: no accessibility bus (no such name)"]
        )
    )
    source = generate(recording)
    assert "element resolution off" in source
    assert validate(source) == []


def test_the_profile_names_the_pyguitest_the_output_was_checked_against():
    # The header's profile is what tells the reader of an old generated
    # script which API it targeted. Letting it drift behind the pyguitest
    # `validate()` actually checked against makes it a false claim.
    import pyguitest

    from pyguitest_recorder.generator import PROFILE

    major_minor = ".".join(pyguitest.__version__.split(".")[:2])
    expected = f"pyguitest-{major_minor}"
    assert expected == PROFILE


def test_the_floor_is_a_patch_release_on_the_profile_line():
    # FLOOR is what `--require-version` writes and what pyproject pins (held
    # equal in test_docs); it carries a patch because the oldest pyguitest
    # that replays every emitted call correctly has been one. It must still
    # lie on PROFILE's line -- a floor on another minor would make the header
    # and the opener disagree about which pyguitest the script is for.
    from pyguitest_recorder.generator import FLOOR, PROFILE

    assert re.fullmatch(r"\d+\.\d+\.\d+", FLOOR), FLOOR
    assert FLOOR.startswith(PROFILE.removeprefix("pyguitest-") + "."), (FLOOR, PROFILE)


def test_a_window_that_moved_has_its_origin_read_again():
    # Every offset is relative to where the window was when that event was
    # captured, so one geometry read shared across a move puts every later
    # coordinate out by however far it travelled. Seen live: a drag inside a
    # window dragged the window, origin (0, 0) -> (-160, 0) mid-recording.
    before = WindowRef(title="W", app_id="org.x.W", geometry=(0, 0, 300, 200))
    after = WindowRef(title="W", app_id="org.x.W", geometry=(-160, 0, 300, 200))
    source = render(
        Click(target=Target(x=50, y=60, window=before)),
        Click(target=Target(x=50, y=60, window=after)),
    )
    assert source.count("gui.geometry(w)") == 2
    assert "the window moved" in source
    # The offsets differ, because the same screen point is a different place
    # in a window that has moved.
    assert "gui.move_mouse(w_x + 50, w_y + 60)" in source
    assert "gui.move_mouse(w_x + 210, w_y + 60)" in source
    assert validate(source) == []


def test_a_window_that_stayed_put_is_read_once(window):
    source = render(
        Click(target=Target(x=180, y=90, window=window)),
        Click(target=Target(x=200, y=95, window=window)),
    )
    assert source.count("gui.geometry(example)") == 1


# -- checks ------------------------------------------------------------------


def check(kind, role=None, name="", expected=None, window=None, sensitive=False):
    element = ElementRef(role=role, name=name) if role else None
    return Assertion(
        check=kind,
        target=Target(x=10, y=20, window=window, element=element),
        expected=expected,
        sensitive=sensitive,
    )


@pytest.mark.needs_ruff
def test_a_text_check_names_the_element_and_what_it_read():
    source = render(check("text", "label", "Status", expected="Saved"))
    assert (
        'gui.expect_text(role=Role.LABEL, name="Status", equals="Saved", timeout=10)'
        in source
    )
    assert "# Check: 'Status' reads 'Saved'" in source
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_a_checked_check_renders_the_recorded_state():
    source = render(check("checked", "check box", "Read only", expected=True))
    # The added timeout pushes this one past ruff's line length, so it wraps --
    # assert on the call and its wrap-stable argument line rather than one line.
    assert "gui.expect_checked(" in source
    assert 'role=Role.CHECK_BOX, name="Read only", checked=True, timeout=10' in source
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_a_showing_check_is_the_floor_for_a_button():
    source = render(check("showing", "push button", "Undo"))
    assert (
        'gui.expect_showing(role=Role.PUSH_BUTTON, name="Undo", timeout=10)' in source
    )
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_element_expects_carry_the_configured_timeout():
    # `_expect` emitted no timeout=, so raising default_timeout for a slow
    # application reached every window lookup and silently not these element
    # checks -- which took pyguitest's own expect_* default instead. It now
    # carries the configured timeout exactly as `_check_window` does.
    source = render(check("showing", "push button", "Undo"), default_timeout=25.0)
    assert (
        'gui.expect_showing(role=Role.PUSH_BUTTON, name="Undo", timeout=25)' in source
    )
    text = render(
        check("text", "label", "Status", expected="Saved"), default_timeout=25.0
    )
    assert 'equals="Saved", timeout=25)' in text


@pytest.mark.needs_ruff
def test_a_check_on_an_ambiguous_element_is_scoped_too(window):
    # Ancestry disambiguation was built for clicked elements first; checks
    # go through a separate rendering path (_expect, not _element_expr) and
    # need the exact same scoping, not a parallel implementation that only
    # clicks get to benefit from.
    in_import = ElementRef(
        role="check box", name="Read only", path=(("dialog", "Import"),)
    )
    in_export = ElementRef(
        role="check box", name="Read only", path=(("dialog", "Export"),)
    )
    source = render(
        Assertion(
            check="checked",
            target=Target(x=1, y=2, window=window, element=in_import),
            expected=True,
        ),
        Click(target=Target(x=3, y=4, window=window, element=in_export)),
    )
    assert window_scope("Import") in double_quoted(source)
    assert "expect_checked(" in source
    # Long enough to be reformatted onto multiple lines by ruff, so check the
    # pieces rather than one contiguous call string.
    assert "within=import_window" in source
    assert validate(source) == []


def test_named_text_input_takes_the_window_scope_too(window):
    # The one lookup left unscoped when clicks, checks and waits gained
    # `within=` -- and the one where binding the wrong element *writes* to
    # it. A second application with a field of the same name could take the
    # recorded text.
    field = ElementRef(
        role="text", name="Name", path=(("application", "ed"), ("dialog", "Save As"))
    )
    source = render(
        TextInput(
            text="notes.txt", target=Target(x=1, y=2, window=window, element=field)
        )
    )
    assert window_scope("Save As") in double_quoted(source)
    assert "within=save_as" in source
    assert validate(source) == []


def test_an_application_ancestor_is_not_used_as_a_window_scope(window):
    # `window_element` matches a window *title*; an application's accessible
    # name is the program's. Scoping to it searched for a window titled after
    # the program and found nothing, or the wrong thing by luck. Asserted on
    # a click, which has been scoped since `within=` was introduced, so this
    # says something on its own rather than only alongside the text-input
    # change above.
    button = ElementRef(
        role="push button", name="Apply", path=(("application", "gedit"),)
    )
    source = render(Click(target=Target(x=1, y=2, window=window, element=button)))
    assert window_scope("gedit") not in double_quoted(source)
    assert "within=" not in source
    assert 'gui.button("Apply").click()' in double_quoted(source)
    assert validate(source) == []


def test_two_containers_sharing_a_name_are_warned_about(window):
    """A scope is found by name, so one name has to mean one container.

    Two applications each with a frame named "Settings" key identically, so
    both recordings' elements take the one cached binding and the generated
    script searches the whole desktop for a name that does not identify
    either of them.
    """
    first = ElementRef(
        role="push button",
        name="Apply",
        path=(("application", "Mail"), ("frame", "Settings")),
    )
    second = ElementRef(
        role="check box",
        name="Wrap lines",
        path=(("application", "Editor"), ("frame", "Settings")),
    )
    # Through `generate` rather than `render`: a warning is a header note,
    # and `render` turns the header off.
    recording = Recording(
        events=[
            Click(target=Target(x=1, y=2, window=window, element=first)),
            Click(target=Target(x=3, y=4, window=window, element=second)),
        ]
    )
    source = generate(recording, GeneratorOptions())
    assert "more than one container is named 'Settings'" in source
    assert validate(source) == []


def test_one_container_reached_at_two_depths_is_not_warned_about(window):
    # The false positive the comparison has to avoid: the same dialog, found
    # from two elements nested at different depths, is one container.
    shallow = ElementRef(role="push button", name="OK", path=(("dialog", "Prefs"),))
    deep = ElementRef(
        role="check box", name="Wrap", path=(("dialog", "Prefs"), ("panel", "General"))
    )
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=shallow)),
        Click(target=Target(x=3, y=4, window=window, element=deep)),
    )
    assert "more than one container" not in source
    assert window_scope("Prefs") in double_quoted(source)
    assert validate(source) == []


def test_no_header_keeps_the_warnings_and_drops_the_rest(window):
    """`--no-header` must not be what hides what the script could not do.

    The whole notes block used to go with the header, warnings included --
    so a script generated without one carried no sign that typed text went
    somewhere unidentifiable, that a collision was unresolved, or that a
    requested click route was lost. The environment's own notes are
    commentary about where the recording came from and do go with the
    header; a warning is not.
    """
    recording = Recording(
        events=[TextInput(text="Ada", target=Target(x=10, y=10, window=window))],
        environment=Environment(notes=["recorded over ssh"]),
    )
    without = generate(recording, GeneratorOptions(include_header=False))
    assert "WARNING:" in without
    assert "recorded over ssh" not in without
    with_header = generate(recording, GeneratorOptions())
    assert "WARNING:" in with_header
    assert "recorded over ssh" in with_header


class TestAScriptThatChecksNothingSaysSo:
    """A recording of actions alone replays; it does not verify anything.

    The distinction the README makes and the generated file never did: a
    script that clicks Save and exits 0 is indistinguishable from one whose
    application refused to save, and the person most likely to read "it ran"
    as "it passed" is the one who has just made their first recording. Said
    in the file, once, as a warning -- so `--no-header` cannot hide it and it
    arrives ahead of the per-event notes.
    """

    PHRASE = "this script checks nothing"

    def test_a_recording_with_no_check_says_so(self, window):
        source = render(Click(target=Target(x=20, y=30, window=window)))
        assert self.PHRASE in source

    def test_a_check_that_rendered_a_call_silences_it(self):
        source = render(check("text", "label", "Status", expected="Saved"))
        assert "gui.expect_text(" in source
        assert self.PHRASE not in source

    def test_a_check_that_could_not_be_made_does_not_count_as_one(self):
        """The five paths that record an `Assertion` and emit no call.

        A `nothing` check is the clearest of them: the person asked for a
        check over something the recorder could not identify, so the script
        has an assertion event and verifies nothing. Counting events rather
        than rendered calls would read that as a checked script.
        """
        source = render(check("nothing"))
        assert self.PHRASE in source

    def test_a_check_whose_element_could_not_be_named_does_not_either(self):
        source = render(check("text", expected="Saved"))
        assert "gui.expect_text(" not in source
        assert self.PHRASE in source

    def test_a_window_check_does_count(self):
        window = WindowRef(title="Report", app_id="org.example.App")
        source = render(check("window", window=window))
        assert self.PHRASE not in source

    def test_it_survives_no_header(self, window):
        recording = Recording(
            events=[Click(target=Target(x=20, y=30, window=window))],
            environment=Environment(notes=["recorded over ssh"]),
        )
        without = generate(recording, GeneratorOptions(include_header=False))
        assert self.PHRASE in without
        assert "recorded over ssh" not in without

    def test_it_is_the_first_warning(self, window):
        """Ahead of the per-event notes, which is the point of the insert.

        A reader scanning the block should meet "this verifies nothing"
        before a note about which locator one click fell back to.
        """
        source = render(
            Click(target=Target(x=20, y=30, window=window)),
            TextInput(text="Ada", target=Target(x=10, y=10, window=window)),
        )
        # Each warning opens a wrapped bullet in the notes block; a line
        # carrying "WARNING:" is the first line of one.
        warnings = [line for line in source.splitlines() if "WARNING:" in line]
        assert len(warnings) > 1, source
        assert self.PHRASE in warnings[0]

    def test_the_script_still_parses_and_validates(self, window):
        source = render(Click(target=Target(x=20, y=30, window=window)))
        ast.parse(source)
        assert validate(source) == []


def test_a_window_check_emits_its_title_unescaped():
    # expect_window forwards straight to wait_for_window, which now matches
    # a plain string literally -- see _title_pattern.
    window = WindowRef(title="Document (1)", app_id="org.example.App")
    source = render(check("window", window=window))
    assert window_pattern(source) == "Document (1)"
    assert validate(source) == []


def test_a_window_check_waits_as_long_as_it_was_configured_to():
    # Both window *lookups* pass the configured timeout and the check did
    # not, so raising `default_timeout` for a slow application reached every
    # other wait in the script and silently not this one.
    window = WindowRef(title="Report", app_id="org.example.App")
    source = render(check("window", window=window), default_timeout=30.0)
    assert "timeout=30" in source
    assert validate(source) == []


def test_a_password_check_is_redacted_like_typed_input_is():
    source = render(
        check("text", "password text", "Password", expected="hunter2", sensitive=True)
    )
    assert "hunter2" not in source
    assert "equals=SECRET_1" in source
    assert 'SECRET_1 = os.environ["SECRET_1"]' in source


@pytest.mark.needs_ruff
def test_a_password_check_can_be_written_out_when_redaction_is_off():
    source = render(
        check("text", "password text", "Password", expected="hunter2", sensitive=True),
        redact_sensitive=False,
    )
    assert 'equals="hunter2"' in source


def test_a_check_that_resolved_to_nothing_is_reported_not_dropped():
    # With comments off there is no line to hang it on, so it goes in the
    # header instead: a script that looks like it checks something it does
    # not is the failure this whole feature exists to avoid.
    recording = Recording(events=[check("nothing")])
    source = generate(recording, GeneratorOptions(comments=False))
    # The call, not the string: the no-checks warning this same recording now
    # earns names the `gui.expect_*` family in its prose, and a bare
    # "expect_ is absent" would read that as the check it is telling the
    # reader to go and write.
    assert not re.search(r"^\s*gui\.expect_\w+\(", source, re.MULTILINE)
    # The note lives in the trailing comment block, wrapped, so match a
    # phrase short enough to survive the wrap.
    assert "neither an element nor" in source
    assert source.index("neither an element nor") > source.index("__main__")


def test_an_unknown_check_from_a_later_recorder_is_reported():
    recording = Recording(events=[check("colour")])
    source = generate(recording, GeneratorOptions())
    assert "unknown check 'colour'" in source


def test_a_check_named_after_a_helper_of_this_class_is_still_unknown():
    # Dispatch by `_check_<name>` could land on a method that is not a
    # renderer: `_check_comment(what, state)` labels a check in a comment, and
    # a hand-edited session asking for `"check": "comment"` reached it with the
    # Assertion itself as `what` -- printing the dataclass repr, the expected
    # value included, straight into the script. A sensitive check's value went
    # in with it, in clear, past the redaction and with no warning. Only the
    # names the model publishes are renderers.
    recording = Recording(
        events=[check("comment", "password text", "Password", expected="hunter2")]
    )
    source = generate(recording, GeneratorOptions())
    assert "unknown check 'comment'" in source
    assert "hunter2" not in source
    assert "Assertion(" not in source


def test_checks_still_generate_with_comments_switched_off():
    source = render(check("showing", "push button", "Undo"), comments=False)
    assert "expect_showing(" in source
    assert "# Check" not in source


def test_a_check_requires_the_capabilities_it_uses():
    source = generate(
        Recording(events=[check("text", "label", "Status", expected="Saved")]),
        GeneratorOptions(include_header=False),
    )
    assert "Capability.ELEMENT_TREE" in source


@pytest.mark.needs_ruff
def test_a_button_recorded_under_any_atspi_name_gets_the_sugar(window):
    # at-spi2 renamed the role without changing its integer, so which string
    # a recording carries depends on the version it was made against. 2.61.1
    # emits only "button", and without that spelling every recorded button
    # came out as the longhand element() form. "push button menu" is what some
    # builds of Qt call a button with a menu attached.
    for role in ("push button", "button", "push button menu"):
        element = ElementRef(role=role, name="Save")
        source = render(Click(target=Target(x=1, y=2, window=window, element=element)))
        assert 'gui.button("Save").click()' in source, role
        assert validate(source) == []


def test_a_button_recorded_as_button_still_names_the_role_constant(window):
    element = ElementRef(role="button", name="Undo")
    source = render(
        WaitForElement(element=element),
        Click(target=Target(x=1, y=2, window=window, element=element)),
    )
    assert "Role.PUSH_BUTTON" in source
    assert validate(source) == []


def test_every_role_constant_the_generator_names_is_one_the_floor_pyguitest_has():
    # `_ROLE_CONSTANTS` is a promise about the installed pyguitest: each value
    # is emitted as `Role.<value>`, which `validate()` then checks against the
    # real `Role`. A member added here ahead of the floor that ships it would
    # make every script naming that role INVALID on exactly the install the
    # floor allows -- so the table is held to the installed `Role` directly,
    # and to the role *string* that member carries, since the table's keys are
    # the strings recordings arrive with. (A key pyguitest itself reads as
    # another role, "button" as "push button", maps to that role's member.)
    import pyguitest
    from pyguitest.roles import canonical_role

    for role, constant in generator_module._ROLE_CONSTANTS.items():
        assert hasattr(pyguitest.Role, constant), f"{role!r} -> Role.{constant}"
        assert getattr(pyguitest.Role, constant) == canonical_role(role), constant


def test_the_window_roles_mirror_is_pyguitests_group_plus_application():
    # `_WINDOW_ROLES` mirrors `Role.WINDOW_ROLES` by hand because this module
    # imports pyguitest only inside functions, like every module here -- a
    # recorder that is slow to start is a recorder that misses input -- so a
    # module-level table cannot name `Role.*` directly. The mirror is held
    # here instead: pyguitest's own group plus the one documented extra.
    # `application` is a toplevel in the accessible tree but not a window,
    # and `_SCOPE_ROLES` subtracts it right back for `within=` scoping --
    # its own docstring carries that story.
    import pyguitest

    assert (
        frozenset(pyguitest.Role.WINDOW_ROLES) | {"application"}
    ) == generator_module._WINDOW_ROLES
    assert frozenset(pyguitest.Role.WINDOW_ROLES) == generator_module._SCOPE_ROLES


def test_the_text_roles_table_is_pyguitests_group_minus_spin_button():
    # Typed runs are attributed to the three field roles; pyguitest's
    # `Role.TEXT_ROLES` also carries `spin button`, which this table has
    # never included. Held to the *named* delta so a change on either side
    # becomes a decision here rather than silent drift -- the same promise
    # `_ROLE_CONSTANTS` makes about constants, made about a group.
    import pyguitest

    from pyguitest_recorder.analyzer import normalize as normalize_module

    expected = frozenset(pyguitest.Role.TEXT_ROLES) - {pyguitest.Role.SPIN_BUTTON}
    assert expected == generator_module._TEXT_ROLES
    assert expected == normalize_module._TEXT_ROLES


def test_the_gtk4_roles_render_as_constants(window):
    # pyguitest 0.21.0 added these three; before it they rendered as string
    # literals, which worked but read as roles pyguitest had never heard of.
    for role, constant in (
        ("switch", "SWITCH"),
        ("tree table", "TREE_TABLE"),
        ("level bar", "LEVEL_BAR"),
    ):
        element = ElementRef(role=role, name="Wi-Fi")
        source = render(
            WaitForElement(element=element),
            Click(target=Target(x=1, y=2, window=window, element=element)),
        )
        assert f"role=Role.{constant}" in source, role
        assert f'role="{role}"' not in source, role
        assert validate(source) == [], role


def test_the_pyguitest_0_29_roles_render_as_constants(window):
    # pyguitest 0.29.0 added these three -- Qt's `popup menu` beside GTK's
    # `menu`, and the two strings every backend produced that finally gained
    # constants. Before the floor moved they rendered as string literals,
    # which worked but read as roles pyguitest had never heard of.
    for role, constant in (
        ("popup menu", "POPUP_MENU"),
        ("menu bar", "MENU_BAR"),
        ("tool tip", "TOOL_TIP"),
    ):
        element = ElementRef(role=role, name="File")
        source = render(
            WaitForElement(element=element),
            Click(target=Target(x=1, y=2, window=window, element=element)),
        )
        assert f"role=Role.{constant}" in source, role
        assert f'role="{role}"' not in source, role
        assert validate(source) == [], role


@pytest.mark.needs_ruff
def test_two_same_named_buttons_are_scoped_by_their_dialog(window):
    # A "Save" button in a Save As dialog and one in Preferences: identical
    # role+name, so an unscoped gui.element(role=..., name="Save") would
    # match whichever pyguitest's search finds first. "dialog" has no Role
    # constant, so the ancestor renders as a plain role= string -- only the
    # ambiguous push-button role does.
    save_as = ElementRef(role="push button", name="Save", path=(("dialog", "Save As"),))
    preferences = ElementRef(
        role="push button", name="Save", path=(("dialog", "Preferences"),)
    )
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=save_as)),
        Click(target=Target(x=3, y=4, window=window, element=preferences)),
    )
    assert window_scope("Save As") in double_quoted(source)
    assert window_scope("Preferences") in double_quoted(source)
    # The sugar is kept, scoped: `gui.button` takes `within=` like the rest.
    assert 'gui.button("Save", within=' in source
    # No unscoped mention of the ambiguous pair -- every use of it is scoped.
    assert 'gui.button("Save")' not in source
    assert 'gui.element(role=Role.PUSH_BUTTON, name="Save")' not in source
    assert "could not be told apart" not in source
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_disambiguation_walks_past_a_shared_immediate_parent(window):
    # Both buttons sit in a container named "Content" -- identical at the
    # nearest level -- so the disambiguating ancestor has to be found one
    # level further out, where the two dialogs' own names differ.
    in_import = ElementRef(
        role="push button",
        name="OK",
        path=(("frame", "Import"), ("panel", "Content")),
    )
    in_export = ElementRef(
        role="push button",
        name="OK",
        path=(("frame", "Export"), ("panel", "Content")),
    )
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=in_import)),
        Click(target=Target(x=3, y=4, window=window, element=in_export)),
    )
    assert window_scope("Import") in double_quoted(source)
    assert window_scope("Export") in double_quoted(source)
    # The shared "Content" panel never gets bound -- it disambiguates nothing.
    assert 'name="Content"' not in source
    assert validate(source) == []


def test_disambiguation_rejects_an_ancestor_shared_at_a_different_depth(window):
    # An extra unnamed wrapper closest to `a`'s leaf shifts every named
    # ancestor beyond it one level deeper than the same names sit at in
    # `b`'s path -- "General" is `a`'s depth-2 ancestor but `b`'s depth-1
    # one. Comparing ancestors only at matching depths (the old behaviour)
    # missed that "General" is shared, and would have scoped `a` to a
    # container `b` sits in too, matching whichever panel named "General"
    # pyguitest's search happened to find first.
    a = ElementRef(
        role="push button",
        name="Save",
        path=(("box", ""), ("panel", "General"), ("dialog", "Prefs")),
    )
    b = ElementRef(
        role="push button",
        name="Save",
        path=(("panel", "General"), ("dialog", "Prefs")),
    )
    recording = Recording(
        events=[
            Click(target=Target(x=1, y=2, window=window, element=a)),
            Click(target=Target(x=3, y=4, window=window, element=b)),
        ]
    )
    source = generate(recording, GeneratorOptions())
    assert "WARNING: 2 elements named" in source
    assert "told apart by ancestry" in source
    assert "within=" not in source
    assert validate(source) == []


def test_an_unresolvable_collision_warns_instead_of_guessing(window):
    # Both elements sit only under unnamed ancestors, at different depths --
    # their full (role, name, path) keys differ, so this is a real collision,
    # but nothing in either path is nameable, so there is nothing left to
    # disambiguate with. Must not silently emit two identical unscoped
    # lookups that pyguitest's search would resolve arbitrarily.
    #
    # The warning is header-only (like the "check that resolved to nothing"
    # warning), so this goes through generate() directly rather than the
    # include_header=False test helper.
    a = ElementRef(role="label", name="Status", path=(("panel", ""),))
    b = ElementRef(role="label", name="Status", path=(("panel", ""), ("group", "")))
    recording = Recording(
        events=[
            Click(target=Target(x=1, y=2, window=window, element=a)),
            Click(target=Target(x=3, y=4, window=window, element=b)),
        ]
    )
    source = generate(recording, GeneratorOptions())
    assert "WARNING: 2 elements named" in source
    # The comment wraps, so match a phrase that survives the break.
    assert "could not be told" in source
    assert "within=" not in source
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_the_same_element_mentioned_twice_is_not_treated_as_a_collision(window):
    # One widget, clicked twice -- same role, name AND path -- is not a
    # collision, so nothing has to tell it apart from anything. It still
    # carries the scope every lookup carries, its own dialog, which is a
    # different thing from a disambiguating ancestor: no warning, and the
    # container is bound once and shared by both clicks rather than being
    # searched for twice.
    element = ElementRef(role="push button", name="Retry", path=(("dialog", "Sync"),))
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=element)),
        Click(target=Target(x=3, y=4, window=window, element=element)),
    )
    assert double_quoted(source).count(window_scope("Sync")) == 1
    assert source.count('gui.button("Retry", within=sync).click()') == 2
    assert "could not be told apart" not in source
    assert validate(source) == []


def test_a_window_variable_is_named_from_the_title_a_reader_recognizes():
    # Identity and readability want different fields. Once X11 began
    # reporting app ids, a window titled "Recorder Check" bound to `zenity`.
    window = WindowRef(title="Recorder Check", app_id="Zenity")
    source = render(WindowActivate(window=window))
    assert "recorder_check = gui.expect_window(" in source
    assert "zenity = " not in source


@pytest.mark.needs_ruff
def test_one_window_still_binds_once_however_it_is_named():
    # Two mentions of the SAME window collapse to a single binding. Title is
    # part of the key, but that does not reintroduce the drift problem: the
    # resolver pins a window's title to what it was first seen as (see
    # WindowRef's docstring) and reuses that pinned title for every later
    # mention, so two WindowRefs for one window always carry the same title
    # here, however many times its title actually changed on screen.
    first = WindowRef(title="Untitled", app_id="Editor", geometry=(0, 0, 800, 600))
    second = WindowRef(title="Untitled", app_id="Editor", geometry=(0, 0, 800, 600))
    source = render(
        WindowActivate(window=first),
        WindowActivate(window=second),
    )
    assert source.count('gui.expect_window("') == 1


@pytest.mark.needs_ruff
def test_two_windows_of_one_app_do_not_collapse_to_one_binding():
    # The bug this guards: app_id alone was the key, and app_id names the
    # application, not the window -- two terminal windows of one app share
    # an app_id, so the second one's clicks were silently generated against
    # the first one's binding. Each window's title is pinned by the
    # resolver at first sight (see the test above), so two windows that are
    # genuinely different keep their own, different titles here.
    first = WindowRef(title="~/project", app_id="Terminal", geometry=(0, 0, 800, 600))
    second = WindowRef(title="~/docs", app_id="Terminal", geometry=(900, 0, 800, 600))
    source = render(
        WindowActivate(window=first),
        WindowActivate(window=second),
    )
    assert source.count('gui.expect_window("') == 2


@pytest.mark.needs_ruff
def test_two_windows_with_the_same_first_seen_title_do_not_collapse_either():
    # Found by a repo-wide bug audit, not live: (app_id, title) alone is not
    # enough either -- two windows launched independently (two "Open File"
    # dialogs from different processes, an unnumbered default title on two
    # freshly-opened windows) can be first seen with the identical title,
    # the same failure class as the app_id-alone bug above, just reopened
    # one field over. pid, which already survives on WindowRef, is what
    # distinguishes different processes; see _window_var's own docstring
    # for the one case even pid cannot catch (two dialogs of one process).
    first = WindowRef(
        title="Open File",
        app_id="org.gnome.TextEditor",
        pid=100,
        geometry=(0, 0, 400, 300),
    )
    second = WindowRef(
        title="Open File",
        app_id="org.gnome.TextEditor",
        pid=200,
        geometry=(500, 0, 400, 300),
    )
    source = render(
        WindowActivate(window=first),
        WindowActivate(window=second),
    )
    assert source.count('gui.expect_window("') == 2


def test_a_program_name_app_id_is_not_mistaken_for_reverse_dns():
    # One dot is not reverse-DNS: `check_app.py` was binding to `py`.
    window = WindowRef(title="", app_id="check_app.py")
    source = render(WindowActivate(window=window))
    assert "check_app_py = gui.wait_for_window" in source or "check_app_py" in source
    assert "\npy = " not in source


def test_reverse_dns_app_ids_still_lose_their_leading_segments():
    window = WindowRef(title="", app_id="org.gnome.TextEditor")
    source = render(WindowActivate(window=window))
    assert "texteditor" in source


def test_a_long_window_title_is_cut_at_a_word_boundary():
    # Truncating to the character produced `hello_there_draft_text_edito`,
    # which reads as a typo everywhere it appears.
    window = WindowRef(title="Hello There (Draft) - Text Editor Deluxe")
    source = render(WindowActivate(window=window))
    assert "edito " not in source and "edito." not in source
    assert "hello_there_draft_text = " in source


def test_a_hyphen_and_parens_in_a_title_are_not_escaped_at_all():
    # pyguitest matches a plain string literally now, so nothing here needs
    # escaping -- "Hello \\(Draft\\) \\- Text Editor" would read badly for no
    # benefit, and would in fact be wrong: pyguitest would escape it a
    # second time, turning the literal backslashes into a pattern that
    # matches none of this title's real characters.
    window = WindowRef(title="Hello (Draft) - Text Editor")
    source = render(WindowActivate(window=window))
    assert window_pattern(source) == "Hello (Draft) - Text Editor"


def full(*events, **options):
    """Render with the header, which `render` deliberately omits."""
    recording = Recording(events=list(events))
    recording.environment.recorder_version = "0.1.0"
    return generate(recording, GeneratorOptions(**options))


def test_the_header_names_the_recorder_that_wrote_the_script():
    # The profile says which pyguitest API the calls were checked against;
    # this says which recorder emitted them, which is the question asked when
    # a script has a bug in its own shape rather than in the application.
    #
    # The *running* version, therefore. `full` stamps the recording's
    # environment with 0.1.0, as a session recorded by an older recorder
    # carries -- and this line used to report that, so every regenerated
    # script named a recorder that had not written it.
    source = full(KeyStroke(key="Return"))
    assert f"Recorder:    pyguitest-recorder {__version__}" in source


def test_the_header_keeps_the_capture_time_recorder_on_its_own_line():
    # The capture-time version is a real fact and the one `Recorded at/on`,
    # `Capture` and `pyguitest` all describe, so it is not dropped -- just
    # separated from the claim about who wrote the file.
    source = full(KeyStroke(key="Return"))
    assert "Recorded by: pyguitest-recorder 0.1.0" in source


def test_the_header_omits_the_capture_line_when_nothing_was_regenerated():
    # The ordinary single-pass run: one version wrote and recorded it, so a
    # second line saying the same number would be noise.
    recording = Recording(events=[KeyStroke(key="Return")])
    recording.environment.recorder_version = __version__
    source = generate(recording)
    assert f"Recorder:    pyguitest-recorder {__version__}" in source
    assert "Recorded by:" not in source


def test_the_header_names_the_session_the_way_a_reader_would():
    # Environment stores the str() of pyguitest's enum members, and the header
    # printed them as stored: `Recorded on: SessionType.X11 (Compositor.OTHER,
    # MATE)`, where the README shows `x11 (mutter)`. Seen on the first real
    # recording made on MATE.
    recording = Recording(events=[KeyStroke(key="Return")])
    recording.environment.session_type = "SessionType.X11"
    recording.environment.compositor = "Compositor.MUTTER"
    source = generate(recording)
    assert "Recorded on: x11 (mutter)" in source
    recording.environment.desktop = "MATE"
    assert "Recorded on: x11 (mutter, MATE)" in generate(recording)
    assert "SessionType" not in source
    assert "Compositor" not in source


def test_the_header_says_what_a_timeout_is_in():
    # A wait carries two numbers that agree -- the comment above it reports the
    # pause the recording took, the call allows that pause rounded up -- and
    # without the unit and the rule beside them the pair is as unreadable as it
    # was when they disagreed on purpose. The README's own example was read as a
    # bug, so both travel with the file.
    source = full(KeyStroke(key="Return"))
    assert (
        "Timeouts:    seconds; the wait the recording observed, rounded up "
        "(floor 10s, cap 300s)" in source
    )


def test_the_header_timeout_line_states_the_scaling_the_analyzer_applies():
    # Those numbers are prose, so nothing else would notice the analyzer moving
    # out from under them: `max_timeout` is the cap, and the floor is the
    # `min_timeout` the CLI hands the analyzer -- the same
    # `Settings.default_timeout` it hands the generator, which is what makes one
    # setting the floor on both sides (`cli._sync_options` and
    # `cli._generator_options`). The cap travels the same way -- it is the
    # analyzer's own, asked for by `cli._generator_options` -- which is why the
    # assertion below is a comparison rather than a constant. "Rounded up" is the
    # third claim and the one with the shortest life: it is what
    # `_Inferencer._timeout` does to every wait it writes only while `factor` is
    # 1.
    options = SyncOptions()
    assert GeneratorOptions().default_timeout == options.min_timeout
    assert GeneratorOptions().max_timeout == options.max_timeout
    assert GeneratorOptions().factor == options.factor
    assert options.factor == 1.0, "the header claims a rounding, not a multiplier"
    source = full(KeyStroke(key="Return"))
    assert "rounded up" in source
    assert f"floor {options.min_timeout:g}s" in source
    assert f"cap {options.max_timeout:g}s" in source


def test_the_header_names_the_multiplier_when_factor_is_not_1():
    # A `timeout_factor` setting above 1 makes `_timeout` multiply before it
    # rounds -- see `analyzer/sync.py` -- so a header that still claimed a
    # plain rounding would misdescribe its own numbers, the exact "looks like
    # a bug" failure this release's rounding change existed to remove.
    source = full(KeyStroke(key="Return"), factor=2.5)
    assert (
        "Timeouts:    seconds; 2.5x the wait the recording observed, "
        "rounded up (floor 10s, cap 300s)" in source
    )


def test_the_header_timeout_line_follows_a_configured_floor():
    # Derived from the options rather than hardcoded: `default_timeout` is a
    # setting, and a script generated under a longer one must not advertise a
    # ten-second floor.
    source = full(KeyStroke(key="Return"), default_timeout=30.0)
    assert "floor 30s, cap 300s" in source


def test_the_header_timeout_line_follows_a_configured_cap():
    # The cap is a number this line states, so it may not be a literal inside
    # it: a script generated under a shorter ceiling must not advertise five
    # minutes, and the ceiling applied is the analyzer's `max_timeout`. It was
    # the one number on the line written by hand.
    source = full(KeyStroke(key="Return"), max_timeout=120.0)
    assert "floor 10s, cap 120s" in source


@pytest.mark.needs_ruff
def test_the_header_can_be_switched_off_entirely():
    source = full(KeyStroke(key="Return"), include_header=False)
    assert "Generated by pyguitest-recorder" not in source
    assert 'gui.tap_key("Return")' in source


def test_a_custom_header_leads_but_does_not_replace_provenance():
    # Setting your own header should not silently drop the record of what
    # made the file; --no-header is how you drop it on purpose.
    source = full(KeyStroke(key="Return"), header="(c) ACME. Ticket QA-1234.")
    assert source.startswith('"""(c) ACME. Ticket QA-1234.')
    assert "Generated by pyguitest-recorder. Edit freely." in source
    assert f"Recorder:    pyguitest-recorder {__version__}" in source
    assert validate(source) == []


def test_a_multi_line_custom_header_keeps_its_shape():
    source = full(KeyStroke(key="Return"), header="Line one.\nLine two.")
    assert '"""Line one.\nLine two.\n' in source
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_a_header_containing_triple_quotes_does_not_corrupt_the_module():
    # Found by a repo-wide bug audit, not live: a licence block or a ticket
    # reference containing `"""` (a plausible --header value) used to close
    # the module's own docstring early, turning the rest of the header into
    # bare top-level string statements and leaving the real closing `"""`
    # to reopen an unterminated string that swallowed the rest of the file.
    source = full(KeyStroke(key="Return"), header='Ticket QA-1234"""')
    assert validate(source) == []
    assert 'gui.tap_key("Return")' in source
    # Each of the three escaped, not just the run itself: see `_docstring_text`
    # for the field holding four quotes, which the earlier form let through.
    assert 'Ticket QA-1234\\"\\"\\"' in source


@pytest.mark.needs_ruff
def test_a_three_key_combination_keeps_every_modifier():
    assert 'gui.send_keys("^(+(S))")' in render(HotKey(keys=("ctrl", "shift", "S")))


_ROW = 'gui.element(role=Role.TREE_ITEM, name="Documents")'
_TOGGLE = (
    f"if {_ROW}.expanded:\n"
    f"            {_ROW}.collapse()\n"
    "        else:\n"
    f"            {_ROW}.expand()\n"
)

# A GTK3 tree row is published as a `table cell`, and a click in its
# disclosure gutter is the same toggle as the double click `_TOGGLE` covers.
_CELL = 'gui.element(role=Role.TABLE_CELL, name="Documents")'
_CELL_TOGGLE = (
    f"if {_CELL}.expanded:\n"
    f"            {_CELL}.collapse()\n"
    "        else:\n"
    f"            {_CELL}.expand()\n"
)


@pytest.mark.needs_ruff
@pytest.mark.parametrize("expanded", [False, True])
def test_a_double_click_on_a_tree_row_replays_as_the_toggle_it_was(window, expanded):
    # Measured live on a GTK3 GtkTreeView: double_click() activates a row
    # rather than opening it, so the row is named and toggled through
    # expand()/collapse() instead. Which one is decided at replay, not from
    # the recorded `expanded`: on Windows that read lands after the native
    # tree view has already toggled the row whenever the consumer runs
    # behind the second press -- a collapsed row recorded True, rendered
    # collapse(), and the replay never opened it. Both recorded states have
    # to render the same toggle for that reason.
    row = ElementRef(role="tree item", name="Documents", expanded=expanded)
    source = render(
        Click(target=Target(x=40, y=50, window=window, element=row), count=2)
    )
    assert _TOGGLE in source
    assert ".double_click()" not in source
    assert validate(source) == []


def test_a_double_click_on_a_non_expandable_element_still_double_clicks(window):
    icon = ElementRef(role="icon", name="Computer", extents=(10, 20, 64, 64))
    source = render(
        Click(target=Target(x=40, y=50, window=window, element=icon), count=2)
    )
    assert ".double_click()" in source
    assert ".expand()" not in source
    assert ".collapse()" not in source


def test_unknown_expanded_state_does_not_become_an_expand(window):
    # expanded is None both for "not expandable" and "recorded before this
    # field existed" -- a recording made before this shipped keeps whatever
    # it rendered as, rather than being guessed into an expand it never saw.
    row = ElementRef(role="tree item", name="Documents", extents=(10, 20, 64, 64))
    source = render(
        Click(target=Target(x=40, y=50, window=window, element=row), count=2)
    )
    assert ".expand()" not in source
    assert ".collapse()" not in source


def test_locators_absolute_keeps_the_coordinate_for_an_expandable_row(window):
    row = ElementRef(role="tree item", name="Documents", expanded=False)
    source = render(
        Click(target=Target(x=40, y=50, window=window, element=row), count=2),
        locators="absolute",
    )
    assert ".expand()" not in source
    assert "gui.double_click()" in source


@pytest.mark.needs_ruff
def test_a_click_in_a_tree_rows_disclosure_gutter_replays_as_the_toggle(window):
    # Measured live on GTK3: a row is opened *and* closed by a single click on
    # the triangle left of its cell -- a double click there toggles twice and
    # changes nothing. Rendered as the toggle, the click names the row instead
    # of falling to a coordinate, and reads the row's state at replay rather
    # than trusting a recorded `expanded` read after the fact.
    row = ElementRef(
        role="table cell",
        name="Documents",
        extents=(83, 131, 552, 21),
        expanded=False,
        selectable=True,
    )
    source = render(Click(target=Target(x=63, y=141, window=window, element=row)))
    assert _CELL_TOGGLE in source
    assert ".select()" not in source
    assert validate(source) == []


def test_a_click_on_a_tree_rows_cell_body_is_still_a_select(window):
    # The same row, clicked on the cell rather than its triangle, selects: the
    # gutter is the only strip that toggles, and a `select()` there would leave
    # the row shut where the recording opened it.
    row = ElementRef(
        role="table cell",
        name="Documents",
        extents=(83, 131, 552, 21),
        expanded=False,
        selectable=True,
    )
    source = render(Click(target=Target(x=340, y=141, window=window, element=row)))
    assert ".select()" in source
    assert ".expand()" not in source
    assert ".collapse()" not in source


def test_a_click_outside_a_rows_own_band_is_not_a_toggle(window):
    # The gutter is only the row's own vertical band: a point level with no
    # row, or past a leaf's, is not the triangle of any row.
    row = ElementRef(
        role="table cell",
        name="Documents",
        extents=(83, 131, 552, 21),
        expanded=False,
        selectable=True,
    )
    source = render(Click(target=Target(x=63, y=400, window=window, element=row)))
    assert ".expand()" not in source
    assert ".collapse()" not in source


def test_a_click_on_the_line_below_a_row_is_not_its_gutter(window):
    # The band is read half-open, the way every rectangle in this generator is
    # read: `y + height` is the first pixel line of the row below, not the last
    # line of this one, so it is no more this row's triangle than a point past
    # it. The resolver's copy of the same strip answers an inclusive band with
    # the first row it matches, which is the row *above* the one clicked.
    row = ElementRef(
        role="table cell",
        name="Documents",
        extents=(83, 131, 552, 21),
        expanded=False,
        selectable=True,
    )
    source = render(Click(target=Target(x=63, y=152, window=window, element=row)))
    assert ".expand()" not in source
    assert ".collapse()" not in source


def test_a_gutter_click_on_a_non_expandable_element_is_not_a_toggle(window):
    icon = ElementRef(
        role="icon", name="Computer", extents=(83, 131, 24, 24), selectable=True
    )
    source = render(Click(target=Target(x=63, y=141, window=window, element=icon)))
    assert ".expand()" not in source
    assert ".collapse()" not in source


def test_locators_absolute_keeps_the_coordinate_for_a_gutter_click(window):
    row = ElementRef(
        role="table cell", name="Documents", extents=(83, 131, 552, 21), expanded=False
    )
    source = render(
        Click(target=Target(x=63, y=141, window=window, element=row)),
        locators="absolute",
    )
    assert ".expand()" not in source
    assert "gui.click()" in source


@pytest.mark.needs_ruff
def test_a_double_click_on_a_tree_rows_disclosure_gutter_replays_nothing(window):
    # Two clicks on the triangle toggle twice and leave the row as it was --
    # measured live on GTK3 -- so the pair has no line of its own. Read as the
    # one toggle a double click on an expandable row gets, it would leave the
    # row open where the recording left it shut, and `normalize.py` merges the
    # two presses into one Click(count=2) without asking what they landed on.
    row = ElementRef(
        role="table cell",
        name="Documents",
        extents=(83, 131, 552, 21),
        expanded=False,
        selectable=True,
    )
    source = render(
        Click(target=Target(x=63, y=141, window=window, element=row), count=2)
    )
    assert ".expand()" not in source
    assert ".collapse()" not in source
    assert ".select()" not in source
    assert "gui.double_click()" not in source
    # Contiguous as wrapped: `_comment` wraps the wording at the project's own
    # limit, so the fragment that has to be asserted is the one that survives
    # wrapping whole.
    assert "pair cancels out and nothing is replayed" in source
    assert validate(source) == []


def test_a_nameless_gutter_pair_keeps_the_coordinate_double_click(window):
    # Nothing can name the row under `--locators absolute`, and a coordinate
    # double click replays the pair faithfully -- both toggles, by position.
    # Consuming the gesture there would be losing it rather than replaying it.
    row = ElementRef(
        role="table cell",
        name="Documents",
        extents=(83, 131, 552, 21),
        expanded=False,
        selectable=True,
    )
    source = render(
        Click(target=Target(x=63, y=141, window=window, element=row), count=2),
        locators="absolute",
    )
    assert ".expand()" not in source
    assert "gui.double_click()" in source


@pytest.mark.needs_ruff
def test_a_double_click_on_a_named_element_stays_one_gesture(window):
    # Two Element.click() calls are not a double click: each is a separate
    # round trip over the accessibility bus, slower than any toolkit's
    # double-click interval, so a double-clicked folder icon never opens.
    icon = ElementRef(role="icon", name="Computer", extents=(10, 20, 64, 64))
    source = render(
        Click(target=Target(x=40, y=50, window=window, element=icon), count=2)
    )
    expected = 'gui.element(role=Role.ICON, name="Computer").double_click()'
    assert expected in source
    main_body = source.split("def main")[1]
    assert ".click()" not in main_body
    assert "double_click_element" not in source
    assert "Capability.ELEMENT_GEOMETRY" in source
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_the_double_click_names_the_element_not_the_recorded_rectangle():
    # The element stays the locator, and the gesture reads its extents fresh
    # at replay (see pyguitest), so baking the recorded rectangle in here
    # would break the moment the window moved.
    icon = ElementRef(role="icon", name="Computer", extents=(10, 20, 64, 64))
    source = render(Click(target=Target(x=40, y=50, element=icon), count=2))
    assert 'gui.element(role=Role.ICON, name="Computer").double_click()' in source
    assert "10" not in source.split("def main")[1]


def test_a_double_click_with_no_rectangle_falls_back_to_two_clicks(window):
    # Nothing said this element has a position worth trusting, and a move to
    # a rectangle that does not exist is worse than two clicks.
    icon = ElementRef(role="icon", name="Computer")
    source = render(
        Click(target=Target(x=40, y=50, window=window, element=icon), count=2)
    )
    assert source.count(".click()") == 2
    assert "double_click_element" not in source
    assert ".double_click()" not in source


def test_a_redacted_run_says_why_at_the_point_of_use():
    # A reader scanning the body should not have to work out why one
    # `type_text` takes a name where every other takes a string.
    source = render(TextInput(text="hunter2", sensitive=True))
    assert "went into a password field" in source
    assert "hunter2" not in source


def test_text_with_no_identified_field_is_reported_as_a_risk():
    # Redaction works by recognising the field, so text typed somewhere the
    # recording could not name is in the script verbatim -- and used to be so
    # silently. A real network-share password went in that way.
    recording = Recording(events=[TextInput(text="whatever")])
    source = generate(recording, GeneratorOptions())
    assert "could not identify" in source
    assert "--sensitive" in source


def test_text_into_a_named_field_is_not_reported_as_a_risk():
    field = ElementRef(role="entry", name="Name")
    recording = Recording(
        events=[TextInput(text="Ada", target=Target(x=1, y=1, element=field))]
    )
    source = generate(recording, GeneratorOptions())
    assert "could not identify" not in source


def test_a_drag_that_moved_its_own_window_uses_screen_coordinates():
    # The window travels with the pointer, so the offset within it barely
    # changes and both endpoints collapse. A real recording of someone
    # dragging a calculator produced gui.drag((x + 485, y + 49), (x + 485, y + 49)).
    before = WindowRef(title="Calculator", geometry=(100, 100, 400, 300))
    after = WindowRef(title="Calculator", geometry=(300, 250, 400, 300))
    source = render(
        Drag(
            start=Target(x=150, y=140, window=before),
            end=Target(x=350, y=290, window=after),
        )
    )
    assert "gui.drag((150, 140), (350, 290))" in source
    assert "moved the window it began in" in source


def test_a_drag_inside_a_window_that_stayed_put_is_still_relative(window):
    source = render(
        Drag(
            start=Target(x=150, y=100, window=window),
            end=Target(x=300, y=200, window=window),
        )
    )
    assert "example_x +" in source
    assert "moved the window it began in" not in source


def drag_with_route(window, *route, start=(150, 100), end=(300, 200)):
    """A drag between two points of one window, through `route`."""
    return Drag(
        start=Target(x=start[0], y=start[1], window=window),
        end=Target(x=end[0], y=end[1], window=window),
        route=tuple(Target(x=x, y=y, window=window) for x, y in route),
    )


def test_a_drag_carries_the_route_it_was_dragged_along(window):
    # `pyguitest.drag` glides between the two ends, so without this a recorded
    # curve replays as a straight line -- and a straight drag between the same
    # points is a different gesture from the one that was made.
    source = render(
        drag_with_route(window, (200, 120), (240, 160), (280, 140)),
        locators="absolute",
    )
    assert "gui.drag(" in source
    assert "(240, 160)" in waypoints(source)
    assert validate(source) == []


def test_a_drag_with_no_recorded_route_is_still_a_plain_drag(window):
    # Nothing is invented for a recording made without `record_motion`: the two
    # ends are all it has, and `gui.drag` is what renders them.
    source = render(drag_with_route(window), locators="absolute")
    assert "gui.drag((150, 100), (300, 200))" in source
    assert "via=" not in source
    assert validate(source) == []


def test_a_straight_drag_route_needs_no_waypoints(window):
    # Collinear points carry nothing the endpoints do not, exactly as they do
    # not for a movement.
    source = render(
        drag_with_route(window, (200, 133), (250, 166)),
        locators="absolute",
    )
    assert "via=" not in source


def test_a_drag_inside_one_window_writes_its_route_relative_to_that_window(window):
    # The ordinary case: one origin serves the whole list, so the route reads
    # like everything else in the script.
    source = render(drag_with_route(window, (200, 120), (240, 160), (280, 140)))
    assert "example_x +" in source
    assert len(waypoints(source)) == 3
    assert validate(source) == []


def test_a_route_that_crossed_windows_is_written_in_screen_coordinates(window):
    # One `window_x`/`window_y` read serves a `via` list, so a route with no
    # single origin cannot be measured against one. Screen coordinates always
    # can be -- and a drag whose endpoints are in two windows is exactly that.
    other = WindowRef(
        title="Other", app_id="org.example.Other", pid=99, geometry=(0, 0, 800, 600)
    )
    source = render(
        Drag(
            start=Target(x=150, y=100, window=window),
            end=Target(x=300, y=200, window=other),
            route=(
                Target(x=200, y=170, window=window),
                Target(x=240, y=110, window=other),
            ),
        )
    )
    kept = waypoints(source)
    assert len(kept) == 2
    assert all("_x +" not in point for point in kept)
    assert validate(source) == []


def test_a_drag_that_moved_its_window_keeps_its_route_in_screen_coordinates(window):
    # Written in screen coordinates every point stands alone, so the whole
    # route goes in even though the window travelled underneath it.
    before = WindowRef(title="Calculator", geometry=(100, 100, 400, 300))
    after = WindowRef(title="Calculator", geometry=(300, 250, 400, 300))
    source = render(
        Drag(
            start=Target(x=150, y=140, window=before),
            end=Target(x=350, y=290, window=after),
            route=(
                Target(x=200, y=170, window=before),
                Target(x=260, y=150, window=after),
            ),
        )
    )
    assert "gui.drag((150, 140), (350, 290)" in source
    assert "(200, 170)" in waypoints(source)
    # Literals, as the drag's own two ends are: nothing is measured against a
    # window that was travelling underneath the gesture.
    assert "calculator_x" not in source
    assert validate(source) == []


def test_a_hover_renders_as_a_move_and_the_wait_that_makes_it_one(window):
    source = render(
        MouseMove(target=Target(x=165, y=97, window=window), dwell=0.9),
        Click(target=Target(x=326, y=418, window=window)),
    )
    assert "gui.move_mouse(example_x + 65, example_y + 47)" in source
    assert "gui.wait(0.90)" in source
    assert source.index("gui.wait(0.90)") < source.index("example_x + 226")
    assert "Capability.TIMING" in source
    assert validate(source) == []


def test_plain_motion_renders_without_a_wait(window):
    source = render(MouseMove(target=Target(x=65, y=47, window=window)))
    assert "gui.move_mouse(" in source
    assert "gui.wait(" not in source


def test_a_very_long_hover_is_capped(window):
    # Past the point the interface has reacted, the pointer was resting
    # because the person was reading -- replaying that only wastes time.
    source = render(MouseMove(target=Target(x=65, y=47, window=window), dwell=45.0))
    assert "gui.wait(2.00)" in source


# -- how a pointer move is rendered -----------------------------------------
#
# One axis, four values: `teleport` (what this always did), `natural` (one
# shaped call, the same length), `recorded` (that, plus the route as thinned
# waypoints) and `verbatim` (every position with the wait that preceded it,
# which is the only one that replays the recorded clock too). Every test below
# asserts on the generated *text*, which is the point: the choice is made while
# rendering and never touches a display, so it behaves the same on X11, on
# XWayland, on a Wayland session and on a BSD with none of the three. What
# varies by platform is whether pyguitest can inject at all, and that is the
# capability preamble's business, not this one's.


def moves(window, *points, dwell=0.0, screen=0):
    """MouseMove events for a path, resting `dwell` at each of `points`."""
    return [
        MouseMove(target=Target(x=x, y=y, screen=screen, window=window), dwell=dwell)
        for x, y in points
    ]


def timed_moves(window, *stamped):
    """MouseMove events for a path, each carrying when it was recorded."""
    return [
        MouseMove(timestamp=t, target=Target(x=x, y=y, window=window))
        for t, x, y in stamped
    ]


def menu_route(window):
    """The route a hand takes out of a menu: right along a row, then down.

    Positions from a real recording on MATE -- into the Applications menu's
    first row, along it, and then down the submenu column that opened from it.
    The shape is the whole point of it: it never crosses another row of the
    menu itself, which is what a shaped path does instead.
    """
    return moves(
        window,
        (77, 41),
        (170, 36),
        (221, 57),
        (232, 76),
        (236, 132),
        (212, 250),
        (212, 345),
    )


def _to_segment(point, start, end):
    """How far `point` sits from the segment start -> end.

    The measure a route's fidelity is judged by: the distance to the nearest
    point of that segment, not to either of its ends.
    """
    ax, ay = start
    bx, by = end
    dx, dy = bx - ax, by - ay
    span = dx * dx + dy * dy
    if not span:
        return math.dist(point, start)
    along = max(0.0, min(1.0, ((point[0] - ax) * dx + (point[1] - ay) * dy) / span))
    return math.dist(point, (ax + along * dx, ay + along * dy))


def waypoints(source):
    """The `via` points a generated script carries, as source text.

    Text rather than numbers because a window-relative point is an expression
    and not a literal -- `example_x + 140` rather than `240` -- so the tests
    that care about the coordinates ask for absolute locators and compare
    against that literal form.
    """
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg == "via":
                    return [ast.unparse(item) for item in keyword.value.elts]
    return []


def test_verbatim_motion_is_every_position_with_the_wait_before_it(window):
    # The one value that replays the clock as well as the path. Three recorded
    # positions 6ms apart are three events 6ms apart and not one call: what the
    # interface saw in between is that interval, and a menu row deciding
    # whether the pointer has *stayed* is reacting to exactly it.
    source = render(
        *timed_moves(window, (0.5, 200, 200), (0.506, 205, 203), (0.512, 210, 206)),
        motion="verbatim",
        locators="absolute",
    )
    assert source.count("gui.move_mouse(") == 3
    assert source.count("gui.wait(0.006)") == 2
    # Nothing is invented between them, and no route is claimed either.
    assert "move_mouse_naturally(" not in source
    assert waypoints(source) == []
    assert validate(source) == []


def test_verbatim_motion_does_not_sleep_through_the_recordings_opening_gap(window):
    # The first event has no earlier statement to be measured from, and the
    # recording's own lead-in is not something a script should replay: the
    # pointer was simply already there before anything happened.
    source = render(
        *timed_moves(window, (3.5, 200, 200), (3.51, 210, 210)),
        motion="verbatim",
        locators="absolute",
    )
    assert "gui.wait(3.500)" not in source
    assert source.count("gui.wait(0.010)") == 1


def test_a_hover_wait_is_not_charged_again_to_the_position_that_leaves_it(window):
    # A rest is one recorded interval, and the position that leaves it is that
    # interval's *end* -- so emitting the hover's wait and then the next
    # event's own timestamp gap would wait out the dwell twice. On the menu
    # this was built for, that dwell is what opened the submenu.
    source = render(
        MouseMove(timestamp=1.0, target=Target(x=57, y=40, window=window), dwell=0.6),
        MouseMove(timestamp=1.6, target=Target(x=180, y=45, window=window)),
        motion="verbatim",
        locators="absolute",
    )
    assert "gui.wait(0.60)" in source
    assert source.count("gui.wait(") == 1


def test_a_gap_too_short_to_deliver_is_not_a_statement(window):
    # Below a millisecond there is nothing to replay -- `time.sleep` does not
    # deliver it -- and a line of noise between every pair of samples is what
    # `verbatim` would otherwise be made of. The 40ms gap after it still is one.
    source = render(
        *timed_moves(window, (0.5, 200, 200), (0.5005, 201, 200), (0.5404, 210, 200)),
        motion="verbatim",
        locators="absolute",
    )
    assert "gui.wait(0.000)" not in source
    assert source.count("gui.wait(") == 1


def test_an_idle_pause_is_not_slept_through_twice_under_verbatim(window):
    # An explicit Pause is timestamped where the idle it stands for *began* --
    # see `_gap` -- and the event that ended that idle sits at the other end of
    # the same seconds. `verbatim` replays the clock from the last statement it
    # emitted, so the sleep a Pause writes has to carry it forward: without
    # that, the interruption is waited out once as the Pause and again as the
    # gap after it, and a 2.5s recording becomes 4.5s of waiting -- on the one
    # value whose whole point is replaying the recorded clock.
    source = render(
        MouseMove(timestamp=0.5, target=Target(x=200, y=200, window=window)),
        Pause(timestamp=1.0, seconds=2.0),
        MouseMove(timestamp=3.0, target=Target(x=210, y=200, window=window)),
        motion="verbatim",
        locators="absolute",
    )
    assert source.count("gui.wait(") == 2
    assert "gui.wait(0.500)" in source  # the gap before the idle began
    assert "gui.wait(2.00)" in source  # the idle itself, once
    assert "gui.wait(2.000)" not in source  # not again as the gap that ended it


def waits(source):
    """Every `gui.wait(...)` a script sleeps through, in seconds."""
    return [float(n) for n in re.findall(r"gui\.wait\(([0-9.]+)\)", source)]


def test_a_rest_is_not_slept_through_again_for_the_positions_inside_it(window):
    # Under `record_motion` every position is an event, the tremor of a resting
    # hand included -- and the hover is only known once the pointer leaves, so it
    # comes out *after* those positions, carrying the time the rest *began*. Each
    # position had already been replayed with the wait that preceded it, so
    # waiting out the whole dwell as well replayed a 0.9s rest as 1.4s, and a
    # real 1.7s one as 3.6s: about twice as long, on the one value whose point is
    # replaying the recorded clock.
    source = render(
        MouseMove(timestamp=1.0, target=Target(x=200, y=100, window=window)),
        MouseMove(timestamp=1.1, target=Target(x=201, y=101, window=window)),
        MouseMove(timestamp=1.5, target=Target(x=202, y=100, window=window)),
        MouseMove(timestamp=1.0, target=Target(x=202, y=100, window=window), dwell=0.9),
        MouseMove(timestamp=1.9, target=Target(x=300, y=140, window=window)),
        motion="verbatim",
        locators="absolute",
    )
    assert sum(waits(source)) == pytest.approx(0.9, abs=0.02)


def test_the_part_of_a_rest_not_yet_replayed_is_what_the_hover_waits_for(window):
    # The tremor stopped 0.4s before the pointer left, and the recording has
    # nothing between those two moments but the rest itself: that stretch is the
    # hover's to wait out, and it is all of it that is.
    source = render(
        MouseMove(timestamp=1.0, target=Target(x=200, y=100, window=window)),
        MouseMove(timestamp=1.5, target=Target(x=202, y=100, window=window)),
        MouseMove(timestamp=1.0, target=Target(x=202, y=100, window=window), dwell=0.9),
        MouseMove(timestamp=1.9, target=Target(x=300, y=140, window=window)),
        motion="verbatim",
        locators="absolute",
    )
    assert waits(source) == [0.5, 0.4]


def test_a_pause_and_a_hover_over_the_same_idle_are_slept_through_once(window):
    # A pointer that stops dead for a second or more is an inferred Pause *and*
    # a hover: the analyzer emits both for the one interval. The Pause is not
    # capped and comes first, so it spends the interval and the hover has nothing
    # left to wait for -- where each used to wait the whole of it.
    source = render(
        MouseMove(timestamp=0.15, target=Target(x=200, y=100, window=window)),
        Pause(timestamp=0.15, seconds=1.7),
        MouseMove(
            timestamp=0.15, target=Target(x=200, y=100, window=window), dwell=1.7
        ),
        MouseMove(timestamp=1.85, target=Target(x=300, y=140, window=window)),
        motion="verbatim",
        locators="absolute",
    )
    assert sum(waits(source)) == pytest.approx(1.7, abs=0.02)


def test_a_hover_wait_is_unchanged_outside_verbatim(window):
    # Every other value replays a hover as the wait it always was, whatever sits
    # around it: only `verbatim` has a clock to keep.
    for motion in ("teleport", "natural", "recorded"):
        source = render(
            MouseMove(timestamp=1.0, target=Target(x=200, y=100, window=window)),
            MouseMove(timestamp=1.5, target=Target(x=202, y=100, window=window)),
            MouseMove(
                timestamp=1.0, target=Target(x=202, y=100, window=window), dwell=0.9
            ),
            motion=motion,
            locators="absolute",
        )
        assert waits(source) == [0.9], motion


def test_teleport_motion_is_unchanged_and_still_the_default(window):
    # The whole reason it is the default: a recording nobody asked anything of
    # comes out exactly as it did before this option existed.
    source = render(*moves(window, (200, 200), (260, 240), (330, 300)))
    assert "gui.move_mouse(" in source
    assert "move_mouse_naturally(" not in source
    assert validate(source) == []


def test_natural_motion_is_one_call_and_carries_no_waypoints(window):
    source = render(
        *moves(window, (200, 200), (260, 240), (330, 300)), motion="natural"
    )
    # Three recorded positions, one call: the movement is the event, not each
    # sample of it. That is what keeps the script the same length as before.
    assert source.count("gui.move_mouse_naturally(") == 1
    assert waypoints(source) == []
    assert validate(source) == []


def test_a_natural_move_that_started_at_a_rest_keeps_the_route_it_took(window):
    # Live, on MATE: the pointer rested on the Applications menu's first row --
    # which is what opens that row's submenu -- and then travelled right and
    # *down the submenu column* to the item it clicked. Collapsed into one leg
    # and shaped, the path bows by a fraction of that leg (pyguitest's own
    # `arc`), which crosses the menu's other rows; each of those opens its own
    # submenu on the way past, so the click landed on an item the recording
    # never chose and the application never opened. The route *is* the
    # interaction here, not travel between two places.
    rest = moves(window, (57, 40), dwell=0.6)[0]
    source = render(
        rest,
        *menu_route(window),
        motion="natural",
        locators="absolute",
    )
    route = [ast.literal_eval(point) for point in waypoints(source)]
    assert route, "the route through the menu was dropped"
    # Right along the first row, then down inside the submenu column: the part
    # of the trip below that row never goes back across the menu's own width.
    below_the_first_row = [(x, y) for x, y in route if y > 100]
    assert below_the_first_row
    assert all(x > 200 for x, _ in below_the_first_row)
    assert validate(source) == []


def test_a_natural_move_that_ended_at_a_rest_keeps_the_route_it_took(window):
    # The other end of the same rule. Where the pointer comes to rest is where
    # something reacted to it, and it got there by the path it took.
    source = render(
        *menu_route(window),
        moves(window, (212, 345), dwell=0.6)[0],
        motion="natural",
        locators="absolute",
    )
    assert waypoints(source)
    assert validate(source) == []


def test_a_natural_move_with_no_rest_next_to_it_is_still_shaped_and_route_free(window):
    # The reason `natural` still exists: a movement with nothing settled on
    # either side of it is travel, and shaping travel is what it is for. Same
    # route as the test above, no rest: no waypoints.
    source = render(*menu_route(window), motion="natural", locators="absolute")
    assert source.count("gui.move_mouse_naturally(") == 1
    assert waypoints(source) == []
    assert validate(source) == []


def test_a_straight_move_that_touched_a_rest_still_needs_no_waypoints(window):
    # Collinear samples carry nothing the endpoints do not, rest or no rest --
    # a `via` here would be claiming a route that was never there.
    source = render(
        moves(window, (200, 200), dwell=0.5)[0],
        *moves(window, (240, 200), (280, 200), (320, 200)),
        motion="natural",
        locators="absolute",
    )
    assert waypoints(source) == []


def test_a_click_between_movements_does_not_confuse_the_run_split(window):
    # A click has no dwell -- only a pointer position does -- and every event
    # is being asked about, not only the movements. Raising an AttributeError
    # here is how the run splitter announced that it had assumed otherwise.
    # Three calls, not two: each run folds to one, and the click positions the
    # pointer for itself again.
    source = render(
        *moves(window, (10, 10), (40, 40)),
        Click(target=Target(x=60, y=60, window=window)),
        *moves(window, (90, 90), (120, 120)),
        motion="natural",
        locators="absolute",
    )
    assert source.count("gui.move_mouse_naturally(") == 3
    assert "gui.click()" in source
    assert validate(source) == []
    # Collinear samples carry nothing the endpoints do not, so a `via` here
    # would be claiming a route that was never there.
    source = render(
        *moves(window, (200, 200), (220, 200), (240, 200), (260, 200)),
        motion="recorded",
    )
    assert source.count("gui.move_mouse_naturally(") == 1
    assert waypoints(source) == []
    assert validate(source) == []


def test_a_recorded_route_thins_to_the_corners_it_turned_on(window):
    # An L: right along y=200, down x=300, then right again. Ten intermediate
    # samples of travel, two corners worth keeping.
    route = moves(
        window,
        (200, 200),
        (220, 200),
        (240, 200),
        (260, 200),
        (280, 200),
        (300, 200),
        (300, 300),
        (300, 400),
        (300, 500),
        (350, 500),
        (400, 500),
    )
    source = render(*route, motion="recorded", locators="absolute")
    kept = waypoints(source)
    assert "(300, 200)" in kept
    assert "(300, 500)" in kept
    assert len(kept) < 10
    assert validate(source) == []


def test_a_thinned_route_stays_within_the_tolerance_it_claims(window):
    """Every dropped sample must be within the tolerance of the line kept.

    This is the property `_WAYPOINT_TOLERANCE` exists to promise, and the one
    an iterative neighbour-dropping loop quietly broke: 500 samples of a 180px
    curve came out as six chords, up to 286px from the path they were meant to
    reproduce, against a tolerance claiming 8. Douglas-Peucker is *defined* by
    the property, so this pins it rather than re-describing it.
    """
    samples = [
        (120 + index * 3, 300 + int(180 * math.sin(index / 25))) for index in range(500)
    ]
    source = render(*moves(window, *samples), motion="recorded", locators="absolute")
    route = [ast.literal_eval(point) for point in waypoints(source)]
    assert route, "the curve thinned away to nothing"
    # Douglas-Peucker keeps both ends of what it is given, so the polyline
    # starts on the first sample and ends on the last one before the target.
    assert route[0] == samples[0], "the route lost its start"
    assert route[-1] == samples[-2], "the route lost the sample before the target"
    walked = [*route, samples[-1]]
    worst = max(
        min(
            _to_segment(sample, walked[index], walked[index + 1])
            for index in range(len(walked) - 1)
        )
        for sample in samples[1:-1]
    )
    assert worst <= generator_module._WAYPOINT_TOLERANCE + 1, (
        f"{worst:.0f}px off the emitted route, tolerance is "
        f"{generator_module._WAYPOINT_TOLERANCE}"
    )


def test_a_route_that_doubles_back_keeps_the_excursion(window):
    """The one case perpendicular distance to the *infinite* line gets wrong.

    A pointer that swings out past its own start and comes back sits almost
    exactly on the line through the two ends -- so `_off_line` measured the
    far point as a pixel or two off, thinning dropped it, and `_straight`
    then called the whole route straight and emitted no `via` at all. The
    replayed script went straight from start to finish and never visited the
    place the recording spent most of its travel.
    """
    route = moves(window, (400, 300), (100, 302), (500, 300))
    source = render(*route, motion="recorded", locators="absolute")
    kept = waypoints(source)
    assert kept, "the excursion thinned away to nothing"
    far = [ast.literal_eval(point) for point in kept]
    assert any(x < 200 for x, _y in far), (
        f"the route doubled back to x=100 and the script kept {kept}"
    )


def test_the_waypoint_cap_backstops_a_route_that_genuinely_wanders(window):
    # A zig-zag has nothing to thin -- every point is a real corner -- so the
    # cap is the only thing keeping the script to a length a person would
    # have been willing to write.
    zigzag = moves(
        window,
        *[(200 + 40 * index, 260 if index % 2 else 140) for index in range(12)],
    )
    thinned = render(*zigzag, motion="recorded", locators="absolute")
    capped = render(*zigzag, motion="recorded", locators="absolute", max_waypoints=2)
    assert len(waypoints(thinned)) > 2
    assert len(waypoints(capped)) == 2


def test_a_hover_is_never_folded_into_a_run(window):
    # The dwell is the whole point of the event: the pointer arrived and
    # stayed, and a menu opened because of it. Folding a run across it would
    # drop the one thing the recording existed to capture.
    events = [
        *moves(window, (200, 200), (220, 220)),
        *moves(window, (300, 300), dwell=1.2),
        *moves(window, (320, 320), (340, 340)),
    ]
    source = render(*events, motion="natural")
    assert source.count("gui.move_mouse_naturally(") == 3
    assert "gui.wait(1.20)" in source


def test_a_run_stops_where_the_window_moved_underneath_it(window):
    # Same title, same pid, different origin. A relative coordinate is an
    # offset into where its window was at the moment of capture, and one `via`
    # is rendered against a single window_x/window_y read -- so these two
    # cannot share a call however alike they look.
    shifted = WindowRef(
        title="Example", app_id="org.example.App", pid=99, geometry=(0, 0, 800, 600)
    )
    source = render(
        MouseMove(target=Target(x=200, y=200, window=window)),
        MouseMove(target=Target(x=260, y=240, window=shifted)),
        motion="natural",
    )
    assert source.count("gui.move_mouse_naturally(") == 2


def test_an_older_pyguitest_falls_back_to_teleports(monkeypatch, window):
    # The method is not on every pyguitest this package can meet -- the test
    # drives the case by emptying the installed method set. Emitting it anyway
    # would produce a script that imports cleanly and then fails at replay,
    # which is the failure validate() exists to prevent -- so the recording
    # still renders, as teleports, and the caller is warned.
    monkeypatch.setattr(generator_module, "_session_methods", lambda: frozenset())
    source = render(*moves(window, (200, 200), (260, 240)), motion="natural")
    assert "gui.move_mouse_naturally(" not in source
    assert "gui.move_mouse(" in source
    # The warning reaches a header-less render too: `render` turns the header
    # off, and a warning is the script saying what it could not do.
    assert "WARNING: the installed pyguitest has no move_mouse_naturally()" in source
    assert validate(source) == []


def test_a_recorded_route_renders_waypoints_relative_to_its_window(window):
    # The default locator mode, and the one a waypoint list could plausibly
    # break: here a point is an *expression*, `example_x + 200` rather than
    # `300`, and every point in one `via` is measured against the same window
    # origin — which is exactly what `_group_motion` refuses to take for
    # granted.
    source = render(
        *moves(window, (300, 300), (400, 400), (200, 400), (100, 200)),
        motion="recorded",
    )
    assert "via=[" in source
    assert "example_x +" in waypoints(source)[0]
    assert validate(source) == []


def test_a_negative_waypoint_cap_is_treated_as_no_cap(window):
    # `range()` over a negative cap is empty, which emptied the route
    # silently — a nonsense setting quietly switching off the one thing it
    # configures. Nonsense now means "no cap" instead.
    source = render(
        *moves(window, (300, 300), (400, 400), (200, 400), (100, 200)),
        motion="recorded",
        max_waypoints=-1,
    )
    assert "via=[" in source
    assert validate(source) == []


def test_an_unrecognised_motion_value_falls_back_to_the_default(window):
    # Nothing validates config *values*, only keys, so a typo arrives intact.
    # Falling back to the recorded behaviour is the conservative answer: an
    # unknown setting should not silently select one of the new ones.
    source = render(
        *moves(window, (200, 200), (260, 240), (330, 300)),
        motion="naturl",
    )
    assert "gui.move_mouse(" in source
    assert "move_mouse_naturally(" not in source
    assert validate(source) == []


class TestKeyActionSettle:
    """The gap after a keystroke, which normalize.py drops below its threshold.

    Measured on a real Windows 11 recording of `Win+R`, `cmd`, Enter: four
    real gaps of 0.49-0.69s, every one under `pause_threshold`, all four
    dropped -- so the script fired the chord, the text and the Return back to
    back and the Run dialog never had time to take focus.
    """

    def _render(self, events):
        recording = Recording(environment=Environment(session_type="x11"))
        for event in events:
            recording.add(event)
        return generate(recording)

    @pytest.mark.needs_ruff
    def test_the_gap_after_a_chord_is_given_back(self):
        source = self._render(
            [
                HotKey(timestamp=1.0, delay=0.0, keys=["meta", "r"]),
                TextInput(timestamp=1.59, delay=0.59, text="cmd"),
            ]
        )
        assert 'gui.send_keys("#(r)")' in source
        assert "gui.wait(0.59)" in source
        assert source.index("send_keys") < source.index("gui.wait(0.59)")
        assert source.index("gui.wait(0.59)") < source.index("type_text")

    def test_a_run_of_fast_keys_gains_no_waits(self):
        # Arrow navigation, or a typed accelerator: the person never paused,
        # so neither should the script.
        source = self._render(
            [
                KeyStroke(timestamp=1.0, delay=0.0, key="Down"),
                KeyStroke(timestamp=1.05, delay=0.05, key="Down"),
                KeyStroke(timestamp=1.10, delay=0.05, key="Return"),
            ]
        )
        assert "gui.wait(" not in source

    def test_a_long_think_is_capped_rather_than_slept_through(self):
        source = self._render(
            [
                KeyStroke(timestamp=1.0, delay=0.0, key="Return"),
                TextInput(timestamp=9.0, delay=8.0, text="hello"),
            ]
        )
        assert "gui.wait(8" not in source
        assert "gui.wait(1.00)" in source

    def test_a_move_does_not_take_the_wait_the_click_after_it_needs(self):
        # A MouseMove is a positioning step and carries its own settle;
        # allowing this one as well put two waits on consecutive lines.
        source = self._render(
            [
                HotKey(timestamp=1.0, delay=0.0, keys=["ctrl", "o"]),
                MouseMove(timestamp=1.6, delay=0.6, target=Target(x=5, y=6)),
            ]
        )
        assert "gui.wait(0.60)" not in source

    def test_a_move_in_between_does_not_lose_the_wait_the_click_needs(self):
        # The wait is owed to the *chord*, and each event's delay is the
        # interval to the one before it: a click 0.2s after a move that was
        # itself 0.7s after the chord read as 0.2s, under the floor, on an
        # interval the recording had spent 0.9s on. The move is a positioning
        # step, so it neither takes the wait nor cancels it.
        source = self._render(
            [
                HotKey(timestamp=1.0, delay=0.0, keys=["meta", "r"]),
                MouseMove(timestamp=1.7, delay=0.7, target=Target(x=5, y=6)),
                Click(timestamp=1.9, delay=0.2, target=Target(x=5, y=6)),
            ]
        )
        assert "gui.wait(0.90)" in source
        assert source.index("send_keys") < source.index("gui.wait(0.90)")

    def test_the_click_that_addresses_the_new_window_takes_the_wait_once(self):
        # The first click after the chord is the line that needed the pause;
        # the one after it is addressing a window that is already up.
        source = self._render(
            [
                HotKey(timestamp=1.0, delay=0.0, keys=["ctrl", "o"]),
                Click(timestamp=1.6, delay=0.6, target=Target(x=5, y=6)),
                Click(timestamp=2.2, delay=0.6, target=Target(x=5, y=6)),
            ]
        )
        assert source.count("gui.wait(0.60)") == 1

    def test_a_recorded_pause_already_stands_for_the_gap(self):
        # A gap long enough to be recorded as a `Pause` is already in the
        # script, so the settle would sleep through the same interval twice.
        source = self._render(
            [
                HotKey(timestamp=1.0, delay=0.0, keys=["meta", "r"]),
                Pause(timestamp=1.6, delay=0.6, seconds=0.6),
                Click(timestamp=1.7, delay=0.1, target=Target(x=5, y=6)),
            ]
        )
        assert "gui.wait(0.60)" in source
        assert "gui.wait(0.70)" not in source


class TestNoForeignPlatformVocabulary:
    """A generated script must not name mechanisms the platform lacks.

    Read by someone at the machine the recording was made on: "offered AT-SPI
    no click action" in a Windows script sends them after an accessibility bus
    their machine has never had.
    """

    def _script(self, session_type):
        window = WindowRef(title="Run", app_id="run", pid=7, geometry=(0, 0, 400, 200))
        element = ElementRef(role="push button", name="OK", actions=())
        recording = Recording(environment=Environment(session_type=session_type))
        recording.add(
            Click(
                timestamp=1.0,
                target=Target(x=20, y=30, window=window, element=element),
            )
        )
        return generate(recording)

    def test_a_windows_script_names_ui_automation_not_atspi(self):
        source = self._script("SessionType.WIN32")
        assert "AT-SPI" not in source
        assert "UI Automation" in source

    def test_a_linux_script_still_names_atspi(self):
        source = self._script("SessionType.X11")
        assert "AT-SPI" in source
        assert "UI Automation" not in source

    def test_a_windows_script_mentions_no_x11_concept_anywhere(self):
        # The whole vocabulary, not just the one comment: $DISPLAY, the X
        # display and the accessibility bus have all reached generated output.
        source = self._script("SessionType.WIN32")
        for absent in ("$DISPLAY", "X display", "accessibility bus", "XWayland"):
            assert absent not in source, f"{absent!r} leaked into a Windows script"

    def test_regenerating_a_windows_recording_anywhere_still_says_windows(
        self, monkeypatch
    ):
        # The recording's platform decides, not the machine regenerating it --
        # `--regenerate` on Linux for a Windows recording is ordinary.
        import pyguitest_recorder.platforms as platforms

        monkeypatch.setattr(platforms.sys, "platform", "linux")
        assert "UI Automation" in self._script("SessionType.WIN32")


class TestTheReplayAsksForTheOptInInputBackend:
    """A Mac recording has to name the input backend to be replayable there.

    `pyguitest.connect()` composes the Accessibility read backend alone on macOS:
    `macquartz` is registered `opt_in`, because constructing it asks for the
    PostEvent grant, and ADR 003/004 make that the caller's decision rather than
    something a bare `connect()` does on their behalf. A generated script *is*
    the caller -- it recorded input and exists to replay it -- and without the
    name its own `require(KEY_EVENT, ...)` preamble raised
    `CapabilityUnsupported: KEY_EVENT is unsupported on
    macos+capture:screencapture` on the machine it was recorded on. Found by a
    live record-replay round trip on a granted macOS 26.7 VM.
    """

    def _connect_line(self, session_type):
        recording = Recording(environment=Environment(session_type=session_type))
        recording.add(Click(timestamp=1.0, target=Target(x=20, y=30)))
        return next(
            line.strip()
            for line in generate(recording).splitlines()
            if "pyguitest.connect" in line
        )

    def test_a_macos_script_names_the_input_backend_first(self):
        assert self._connect_line("SessionType.DARWIN") == (
            'with pyguitest.connect(backend=["macquartz", "macos"], '
            "event_delay=0.15) as gui:"
        )

    def test_no_other_platform_names_a_backend(self):
        # The delay belongs to every platform (see TestTheGeneratedSessionIsPaced);
        # the backend list is the macOS-only part, and this is what says so.
        for session_type in ("SessionType.X11", "SessionType.WIN32", ""):
            assert (
                self._connect_line(session_type)
                == "with pyguitest.connect(event_delay=0.15) as gui:"
            ), session_type

    def test_regenerating_a_macos_recording_on_linux_still_names_it(self, monkeypatch):
        import pyguitest_recorder.platforms as platforms

        monkeypatch.setattr(platforms.sys, "platform", "linux")
        assert "macquartz" in self._connect_line("SessionType.DARWIN")


class TestTheMenuOpenedByMouseAndWalkedByKey:
    """GTK3 selects a menu's first item when the action opens it.

    A mouse click selects nothing, so a recorded Down, Return chose the first
    item, and replayed through the action chose the second -- measured on
    Cinnamon, GNOME and COSMIC.
    """

    OPENER = ElementRef(
        role="menu",
        name="Actions",
        extents=(108, 130, 66, 26),
        actions=("click",),
        path=(("frame", "Example"), ("menu bar", "")),
    )

    def _source(self, window, *then, opener=OPENER, **options):
        click = Click(
            timestamp=1.0, target=Target(x=141, y=143, window=window, element=opener)
        )
        return render(click, *then, **options)

    @pytest.mark.parametrize("role", ["menu", "toggle button"])
    @pytest.mark.parametrize("key", ["Down", "Up", "Return"])
    def test_the_opener_takes_the_pointer(self, window, role, key):
        source = self._source(
            window,
            Pause(timestamp=1.5, seconds=1.2),
            KeyStroke(timestamp=3.0, key=key),
            opener=replace(self.OPENER, role=role),
        )
        assert 'via="pointer"' in source
        assert "through the pointer, not the accessible action" in source

    @pytest.mark.parametrize(
        "then",
        [
            (),
            (KeyStroke(timestamp=2.0, key="Escape"),),
            (
                TextInput(timestamp=2.0, text="d"),
                KeyStroke(timestamp=3.0, key="Down"),
            ),
            (KeyStroke(timestamp=2.0, key="Home"),),
            (KeyStroke(timestamp=2.0, key="End"),),
        ],
    )
    def test_keys_that_do_not_read_the_selection_keep_the_ladder(self, window, then):
        assert "via=" not in self._source(window, *then)

    def test_a_button_followed_by_the_same_keys_keeps_the_ladder(self, window):
        source = self._source(
            window,
            KeyStroke(timestamp=2.0, key="Down"),
            opener=replace(self.OPENER, role="push button"),
        )
        assert "via=" not in source

    def test_an_opener_with_no_rectangle_keeps_its_name(self, window):
        """A pointer click cannot aim without one, and niri places no window."""
        source = self._source(
            window,
            KeyStroke(timestamp=2.0, key="Down"),
            opener=replace(self.OPENER, extents=None),
        )
        assert "via=" not in source
        assert ".click()" in source
        assert "check which item the keys after this choose" in source

    def test_an_explicit_route_is_not_overridden(self, window):
        source = self._source(
            window, KeyStroke(timestamp=2.0, key="Down"), click_via="action"
        )
        body = source.split("def main")[1]
        assert 'via="action"' in body and "pointer" not in body


class TestTheClickThatOpensAWindow:
    """It goes through the pointer, and the measurement says why.

    Replaying a generated script against the GTK probe window on Debian 13
    GNOME: `button("Confirm").click()` opened the modal through the accessible
    action, and then *nothing else in that application answered an action* --
    `button("OK", within=...).click()` left the dialog open, still open ten
    seconds later, with the script exiting 0. A GTK dialog runs its own nested
    loop inside the handler of the action that opened it, so the at-spi bridge
    in that process never returns from that call. Driving the opener through
    the pointer leaves no action handler on the stack, and both routes then
    dismiss the dialog -- measured.
    """

    OPENER = ElementRef(
        role="push button",
        name="Confirm",
        extents=(113, 340, 494, 34),
        actions=("click",),
        path=(("frame", "Example"),),
    )
    INSIDE = ElementRef(
        role="push button",
        name="OK",
        extents=(362, 374, 86, 34),
        actions=("click",),
        path=(("dialog", "Confirm Action"),),
    )

    def _recording(self, window, opened=True, **options):
        dialog = WindowRef(
            title="Confirm Action",
            app_id="org.example.App",
            pid=99,
            geometry=(340, 270, 200, 100),
            title_stable=True,
        )
        events = [
            Click(
                timestamp=1.0,
                target=Target(x=360, y=357, window=window, element=self.OPENER),
            )
        ]
        if opened:
            events.append(WaitForWindow(timestamp=2.0, window=dialog))
        events.append(
            Click(
                timestamp=5.0,
                target=Target(x=405, y=391, window=dialog, element=self.INSIDE),
            )
        )
        return render(*events, **options)

    @pytest.mark.needs_ruff
    def test_the_opener_takes_the_pointer_and_the_rest_the_ladder(self, window):
        source = self._recording(window)
        assert 'gui.button("Confirm", within=example).click(via="pointer")' in source
        assert 'gui.button("OK", within=confirm_action_2).click()' in source

    def test_a_click_that_opened_nothing_keeps_the_ladder(self, window):
        source = self._recording(window, opened=False)
        assert 'via="pointer"' not in source

    def test_it_requires_what_the_pointer_route_needs(self, window):
        """Loud at line one rather than halfway down.

        The pointer route reads a rectangle and moves the pointer, so a
        desktop without those cannot replay this script -- and the preamble is
        where that is said, instead of a `CapabilityUnsupported` from the
        middle of a run.
        """
        source = self._recording(window)
        for capability in (
            "Capability.ELEMENT_GEOMETRY",
            "Capability.POINTER_MOVE",
            "Capability.POINTER_BUTTON",
        ):
            assert capability in source, capability

    def test_the_reason_is_in_the_file(self, window):
        source = self._recording(window)
        assert "through the pointer, not the accessible action" in source

    def test_an_explicit_route_is_not_overridden(self, window):
        """A caller who asked for `action` gets it, deadlock included.

        The override is this generator correcting its own default; it is not
        a veto over a setting somebody chose, and `click_via` is documented as
        the way to pin the route.
        """
        source = self._recording(window, click_via="action")
        assert 'click(via="action")' in source
        assert 'via="pointer"' not in source
        pointed = self._recording(window, click_via="pointer")
        assert pointed.count('via="pointer"') == 2  # both clicks, as asked

    def test_the_window_has_to_follow_this_click_and_not_a_later_one(self, window):
        """A window that appeared after some later input is that input's.

        The search stops at the next real input, so a click, a drag or a
        keystroke in between takes the attribution with it.
        """
        dialog = WindowRef(
            title="Confirm Action",
            app_id="org.example.App",
            pid=99,
            geometry=(340, 270, 200, 100),
            title_stable=True,
        )
        source = render(
            Click(
                timestamp=1.0,
                target=Target(x=360, y=357, window=window, element=self.OPENER),
            ),
            KeyStroke(timestamp=2.0, key="Return"),
            WaitForWindow(timestamp=3.0, window=dialog),
        )
        assert 'via="pointer"' not in source

    ROW = ElementRef(
        role="list item",
        name="Report",
        extents=(20, 60, 200, 22),
        actions=(),
        selectable=True,
        path=(("frame", "Example"),),
    )
    """A row whose rendering says out loud which route it took: `select()` is
    the ladder, `click(via="pointer")` is the opener path that skips it."""

    def _across(self, window, between, pid=99):
        """A click, `between`, then the first touch of some other window.

        `_announce` puts a wait in front of that touch however long the window
        has been open, which is what makes the wait weak evidence on its own.

        The other window shares the clicked window's process by default -- a
        second document window of the same application -- so what these tests
        read is the `between` event and nothing else. A window of an
        *unrelated* process is rejected whatever stands between (see
        `test_a_window_of_another_process_is_not_this_clicks_to_open`), and a
        `pid` that differs here would let these pass without the reset list
        doing any of the work.
        """
        other = WindowRef(
            title="Long Open",
            app_id="org.example.Other",
            pid=pid,
            geometry=(0, 0, 400, 300),
            title_stable=True,
        )
        return render(
            Click(
                timestamp=1.0,
                target=Target(x=60, y=70, window=window, element=self.ROW),
            ),
            between,
            WaitForWindow(timestamp=40.0, window=other),
            Click(timestamp=41.0, target=Target(x=20, y=30, window=other)),
        )

    def test_a_pause_left_in_front_of_the_wait_clears_it(self, window):
        """The reset list read directly, on a shape the analyzer rarely hands over.

        Deliberately a unit test of the filter and labelled as one: a `Pause`
        sitting in front of a `WaitForWindow` is *not* what
        `infer_synchronization` produces for "click, long pause, click into a
        long-open window" -- there the window rule converts the pause into the
        wait rather than leaving it in front of one, which is the limit
        `_opening_clicks` states and
        `test_a_wait_derived_from_the_pause_still_credits_the_click` pins. What
        this covers is the shapes that do reach the `Pause` branch: sync
        inference switched off, a pause the window rule declined, a
        hand-edited session. Kept rather than dropped because the branch is
        live; named so it is not mistaken for coverage of the case above.
        """
        source = self._across(window, Pause(timestamp=10.0, seconds=30.0))
        assert ".select()" in source
        assert 'via="pointer"' not in source

    def _pause_converted_to_the_wait(self, window, pid):
        """A click, a long pause, then the first click in another window.

        `sync._resolve`'s window rule consumes the `Pause` and returns the
        `WaitForWindow` in its place, so nothing is left between the click and
        the wait for the search to stop at. Returns the generated source,
        having asserted that shape -- which is the whole point of going
        through the real analyzer here.
        """
        from pyguitest_recorder.analyzer import SyncOptions, infer_synchronization

        other = WindowRef(
            title="Long Open",
            app_id="org.example.Other",
            pid=pid,
            geometry=(0, 0, 400, 300),
            title_stable=True,
        )
        events = [
            Click(
                timestamp=1.0,
                target=Target(x=60, y=70, window=window, element=self.ROW),
            ),
            Pause(timestamp=2.0, seconds=30.0, origin=Origin.INFERRED),
            Click(timestamp=40.0, target=Target(x=20, y=30, window=other)),
        ]
        analyzed = Recording(events=infer_synchronization(events, SyncOptions()))
        assert [type(event).__name__ for event in analyzed.events] == [
            "WaitForWindow",
            "Click",
            "WaitForWindow",
            "Click",
        ]
        return generate(analyzed, GeneratorOptions(include_header=False))

    def test_a_wait_derived_from_the_pause_still_credits_the_click(self, window):
        """The known limit, pinned end to end so it cannot change unnoticed.

        With the pause consumed into the wait, nothing stands between the
        click and it, and a second window of the *same application* is
        credited to the click however long it had been open. Telling that
        apart from a click that really did open a dialog differs only by
        duration, and no threshold was invented for it -- so this asserts what
        the generator actually does rather than what it would ideally do. If a
        later change does separate the two, this test is the one that should
        fail.
        """
        source = self._pause_converted_to_the_wait(window, pid=99)
        assert 'via="pointer"' in source
        assert ".select()" not in source

    def test_the_same_pause_credits_nothing_across_processes(self, window):
        """Half of that limit is closed, and by evidence rather than a clock.

        The shape is identical -- the pause converted into the wait, nothing
        in between -- and the window that appeared belongs to another process,
        which the action handler this credit exists for cannot have opened.
        """
        source = self._pause_converted_to_the_wait(window, pid=50)
        assert ".select()" in source
        assert 'via="pointer"' not in source

    def test_an_inferred_idle_wait_clears_it_too(self, window):
        # What the pause rule leaves behind where the window was already seen:
        # the same "time passed here" evidence, in the analyzer's own words.
        source = self._across(
            window, WaitForIdle(timestamp=10.0, window=window, timeout=30.0)
        )
        assert ".select()" in source
        assert 'via="pointer"' not in source

    def test_a_window_of_another_process_is_not_this_clicks_to_open(self, window):
        """The evidence that replaced reading a pointer move as a dismissal.

        The credit exists to keep one application's at-spi bridge free of an
        action handler that will not return, so what it turns on is whether
        the window that appeared is in *that* application: a toplevel of
        another process cannot be the nested loop this click would have left
        running, and the later clicks that would wait behind one are answered
        by a different bridge connection. Unknowable on a window backend that
        publishes no pid, which falls to crediting -- the side whose cost is a
        rendering and not a script that silently does nothing.
        """
        source = self._across(
            window,
            MouseMove(timestamp=10.0, target=Target(x=300, y=300, window=window)),
            pid=50,
        )
        assert ".select()" in source
        assert 'via="pointer"' not in source

    def test_a_click_with_no_window_at_all_is_still_credited(self, window):
        """The far end of "unknown is read as yes".

        A missing pid is one way to be unanswerable; a click carrying no
        window reference at all is the other, and it is the one a backend
        that publishes no toplevel for the surface under the pointer leaves
        behind. Both fall the same way and for the same reason -- a wrong
        rejection is a script that opens a dialog and then silently does
        nothing, which is the more expensive of the two mistakes.
        """
        source = self._recording(None)
        assert 'via="pointer"' in source
        assert ".select()" not in source

    def test_a_pointer_move_on_its_own_does_not_clear_it(self, window):
        """Measured: the move is what a *genuine* opener is followed by.

        A move was read as "time passed and the pointer moved on" for one
        round, and that cost more than it bought. Driving the real pipeline
        for "click Confirm, look away for 0.65s, click OK in the dialog" --
        `Normalizer` over raw motion and button events, then
        `infer_synchronization` -- the analyzed stream is the click, one
        `MouseMove` holding the rest, the minted `WaitForWindow` and the click
        in the dialog: the hover is the only thing in between, the pause rule
        never fires (0.95s of idle, under `pause_threshold`), and the opener
        lost its credit to the move. That is the measured GTK deadlock back
        again, on the most ordinary shape there is -- the pointer does not sit
        still while a dialog opens.
        """
        source = self._across(
            window,
            MouseMove(timestamp=10.0, dwell=0.65, target=Target(x=300, y=300)),
        )
        assert 'via="pointer"' in source
        assert ".select()" not in source

    def test_the_analyzers_own_output_reaches_this_rule_that_way(self, window):
        """The same scenario end to end, through the real synchronization pass.

        Worth one test that does not hand-build the event list, because the
        list this rule reads is the analyzer's output and not the recording: a
        long idle in the window that was clicked becomes a `WaitForIdle`, the
        rest the pointer took stays a `MouseMove`, and the wait in front of the
        long-open window's first click is minted by `_announce`. The
        `WaitForIdle` is what this stops at -- the move beside it no longer
        counts, see `test_a_pointer_move_on_its_own_does_not_clear_it` -- and
        the window here shares the clicked window's process, so the idle is
        carrying the rejection on its own. Measured against the rule before
        the reset list grew, this recording rendered `click(via="pointer")`
        and no `select()`.
        """
        from pyguitest_recorder.analyzer import SyncOptions, infer_synchronization

        other = WindowRef(
            title="Long Open",
            app_id="org.example.Other",
            pid=99,
            geometry=(0, 0, 400, 300),
            title_stable=True,
        )
        events = [
            Click(
                timestamp=1.0,
                target=Target(x=60, y=70, window=window, element=self.ROW),
            ),
            Pause(timestamp=2.0, seconds=30.0, origin=Origin.INFERRED),
            MouseMove(
                timestamp=32.0, dwell=1.0, target=Target(x=300, y=300, window=window)
            ),
            Click(timestamp=40.0, target=Target(x=20, y=30, window=other)),
        ]
        analyzed = Recording(events=infer_synchronization(events, SyncOptions()))
        source = generate(analyzed, GeneratorOptions(include_header=False))
        assert ".select()" in source
        assert 'via="pointer"' not in source

    @pytest.mark.needs_via
    def test_a_rest_between_the_opener_and_the_dialog_keeps_the_credit(self, window):
        """The regression, end to end from the normalizer's own output.

        Built as `Normalizer` really renders "click Confirm, move away and
        rest, click OK" -- the hover is emitted when the pointer *leaves* the
        rest, so it sits between the two clicks -- and run through the real
        synchronization pass, which converts nothing here and mints the
        dialog's wait at the click inside it.

        The element name is matched in either quote style, and that is
        load-bearing rather than fussy: the emitter writes `'Confirm'` and
        only `ruff format` rewrites it to `"Confirm"`, so a double-quoted
        literal here asserts the formatter rather than the generator. It
        made this the one test in the suite to fail on the nightly FreeBSD
        job, which installs `.[x11]` and pytest deliberately without the
        `dev` extra and so has no ruff. The claim being made is the `via=`
        credit surviving the rest, which holds either way -- the siblings in
        this class stay green there because they assert quote-free
        fragments. `needs_ruff` would also have hidden it, at the cost of
        the only cross-platform run that exercises this path.
        """
        from pyguitest_recorder.analyzer import SyncOptions, infer_synchronization

        dialog = WindowRef(
            title="Confirm Action",
            app_id="org.example.App",
            pid=99,
            geometry=(340, 270, 200, 140),
            title_stable=True,
        )
        events = [
            Click(
                timestamp=1.05,
                target=Target(x=360, y=357, window=window, element=self.OPENER),
            ),
            MouseMove(
                timestamp=1.3, dwell=0.65, target=Target(x=380, y=200, window=window)
            ),
            Click(
                timestamp=2.05,
                target=Target(x=405, y=391, window=dialog, element=self.INSIDE),
            ),
        ]
        analyzed = Recording(events=infer_synchronization(events, SyncOptions()))
        assert [type(event).__name__ for event in analyzed.events] == [
            "WaitForWindow",
            "Click",
            "MouseMove",
            "WaitForWindow",
            "Click",
        ]
        source = generate(analyzed, GeneratorOptions(include_header=False))
        assert re.search(
            r"""gui\.button\(['"]Confirm['"], within=example_2\)"""
            r"""\.click\(via="pointer"\)""",
            source,
        )

    @pytest.mark.needs_via
    def test_recording_the_motion_does_not_change_how_the_opener_renders(self, window):
        """`record_motion` is a setting about what is kept, not about routing.

        With it on, every position between the click and the dialog is a
        `MouseMove` of its own -- so a reset on moves turned the opener's
        route into a property of that option, and the deadlock into something
        that appeared when somebody asked for a fuller recording.
        """
        dialog = WindowRef(
            title="Confirm Action",
            app_id="org.example.App",
            pid=99,
            geometry=(340, 270, 200, 140),
            title_stable=True,
        )
        source = render(
            Click(
                timestamp=1.0,
                target=Target(x=360, y=357, window=window, element=self.OPENER),
            ),
            *[
                MouseMove(timestamp=1.1 + step / 10, target=Target(x=370 + step, y=360))
                for step in range(6)
            ],
            WaitForWindow(timestamp=2.0, window=dialog),
            Click(
                timestamp=2.5,
                target=Target(x=405, y=391, window=dialog, element=self.INSIDE),
            ),
        )
        assert 'via="pointer"' in source

    @pytest.mark.needs_via
    def test_the_window_that_followed_the_click_is_still_credited(self, window):
        # The sequence this rule exists for, kept: nothing in between, so the
        # window is this click's and the click goes through the pointer.
        dialog = WindowRef(
            title="Confirm Action",
            app_id="org.example.App",
            pid=99,
            geometry=(340, 270, 200, 100),
            title_stable=True,
        )
        source = render(
            Click(
                timestamp=1.0,
                target=Target(x=60, y=70, window=window, element=self.ROW),
            ),
            WaitForWindow(timestamp=2.0, window=dialog),
        )
        assert ".select()" not in source
        assert 'via="pointer"' in source

    def test_a_selection_that_opened_a_window_is_a_pointer_click_too(self, window):
        """`select()` is an accessible action, and carries the same deadlock.

        The rung order used to give a selectable role `select()` before the
        click route was consulted at all -- so a row whose selection opens a
        dialog would have gone through the accessibility layer and left every
        later call in that application unanswered, exactly as the click did.
        """
        row = ElementRef(
            role="list item",
            name="Report",
            extents=(20, 60, 200, 22),
            actions=(),
            selectable=True,
            path=(("frame", "Example"),),
        )
        dialog = WindowRef(
            title="Confirm Action",
            app_id="org.example.App",
            pid=99,
            geometry=(340, 270, 200, 100),
            title_stable=True,
        )
        source = render(
            Click(timestamp=1.0, target=Target(x=60, y=70, window=window, element=row)),
            WaitForWindow(timestamp=2.0, window=dialog),
        )
        assert ".select()" not in source
        assert 'via="pointer"' in source

    def test_a_selection_that_opened_nothing_is_still_a_selection(self, window):
        row = ElementRef(
            role="list item",
            name="Report",
            extents=(20, 60, 200, 22),
            actions=(),
            selectable=True,
            path=(("frame", "Example"),),
        )
        source = render(
            Click(timestamp=1.0, target=Target(x=60, y=70, window=window, element=row))
        )
        assert ".select()" in source

    def test_a_text_field_focus_click_that_opened_a_window_is_a_pointer_click(
        self, window
    ):
        # `focus()` is an action as much as `select()` is.
        field = ElementRef(
            role="entry",
            name="Search",
            extents=(20, 60, 200, 24),
            actions=(),
            path=(("frame", "Example"),),
        )
        dialog = WindowRef(
            title="Results",
            app_id="org.example.App",
            pid=99,
            geometry=(340, 270, 200, 100),
            title_stable=True,
        )
        source = render(
            Click(
                timestamp=1.0, target=Target(x=60, y=70, window=window, element=field)
            ),
            WaitForWindow(timestamp=2.0, window=dialog),
        )
        assert ".focus()" not in source
        assert 'via="pointer"' in source

    def test_a_double_click_keeps_its_own_rendering(self, window):
        """`double_click()` is already a pointer gesture, so it is exempt.

        pyguitest's double click moves the pointer and clicks twice -- there is
        no accessible action in it to deadlock on -- and rendering it as a
        single `click(via="pointer")` would lose the gesture.
        """
        row = ElementRef(
            role="list item",
            name="Report",
            extents=(20, 60, 200, 22),
            actions=("click",),
            path=(("frame", "Example"),),
        )
        dialog = WindowRef(
            title="Report",
            app_id="org.example.App",
            pid=99,
            geometry=(340, 270, 200, 100),
            title_stable=True,
        )
        source = render(
            Click(
                timestamp=1.0,
                target=Target(x=60, y=70, window=window, element=row),
                count=2,
            ),
            WaitForWindow(timestamp=2.0, window=dialog),
        )
        assert ".double_click()" in source

    def test_the_script_still_validates(self, window):
        source = self._recording(window)
        assert validate(source) == []
        ast.parse(source)


class TestTheGeneratedSessionIsPaced:
    """`connect()`'s zero `event_delay` loses events, and silently.

    pyguitest documents two measurements of it, both in its own docs: a click
    arriving before the move in front of it has been processed is dropped with
    no exception (`connect()`'s docstring -- two driver scripts, a high silent-
    miss rate turned clean by `event_delay=0.15`), and `send_keys("7*6~")`
    against mate-calc losing its trailing Enter on a plain `connect()`
    (`docs/validation.md`). A generated script is exactly the "script driving
    real input against a real application" that docstring says should set
    this, and it did not.
    """

    def _connect_line(self, *events, **options):
        source = render(*events, **options)
        return next(
            line.strip() for line in source.splitlines() if "pyguitest.connect" in line
        )

    def test_the_session_default_is_still_zero_upstream(self):
        """The reason this generator names the argument at all.

        A cross-repository read, like `test_macos.py`'s keycode check: if
        pyguitest ever changes the default, the number written here stops
        being a correction of it and this is what says so.
        """
        import inspect

        import pyguitest

        parameters = inspect.signature(pyguitest.Session.__init__).parameters
        assert "event_delay" in parameters, sorted(parameters)
        assert parameters["event_delay"].default == 0.0

    def test_a_coordinate_click_is_paced(self, window):
        assert self._connect_line(Click(target=Target(x=20, y=30, window=window))) == (
            "with pyguitest.connect(event_delay=0.15) as gui:"
        )

    def test_a_key_is_paced_too(self):
        """`send_keys`/`tap_key` charge the delay, and lost the Enter without it."""
        assert "event_delay=0.15" in self._connect_line(KeyStroke(key="Return"))
        assert "event_delay=0.15" in self._connect_line(HotKey(keys=("ctrl", "s")))

    def test_a_scroll_and_a_drag_are_paced(self, window):
        scroll = Scroll(target=Target(x=50, y=50, window=window), dy=-1)
        drag = Drag(
            start=Target(x=40, y=40, window=window),
            end=Target(x=90, y=120, window=window),
        )
        assert "event_delay=0.15" in self._connect_line(scroll)
        assert "event_delay=0.15" in self._connect_line(drag)

    def test_a_script_that_synthesises_nothing_is_left_alone(self):
        """A named click, a check: no input event, so nothing to pace.

        `Session` charges `event_delay` in `move_mouse`, the button and key
        calls, `double_click`, `scroll`, `glide` and `move_mouse_naturally`
        and nowhere else -- an element's own `click()`, `focus()` or an
        `expect_*` synthesise nothing -- so a delay here would be a number
        that does nothing but sit in the file.
        """
        button = ElementRef(
            role="push button",
            name="Save",
            extents=(180, 80, 80, 30),
            actions=("click",),
        )
        named = Click(target=Target(x=220, y=95, element=button))
        assert self._connect_line(named) == "with pyguitest.connect() as gui:"
        assert (
            self._connect_line(check("text", "label", "Status", expected="Saved"))
            == "with pyguitest.connect() as gui:"
        )

    def test_typing_alone_is_not_paced_by_this(self):
        """`type_text` paces itself with `key_delay` and charges no event delay.

        So a recording of typing into a named field would be handed a number
        that changes nothing -- see `_PACED_CAPABILITIES`, which leaves
        TEXT_ENTRY out for this reason.
        """
        field = ElementRef(role="text", name="Name")
        source = render(TextInput(text="Ada", target=Target(x=10, y=10, element=field)))
        assert "event_delay" not in source

    def test_an_explicit_delay_is_written_as_given(self, window):
        line = self._connect_line(
            Click(target=Target(x=20, y=30, window=window)), event_delay=0.4
        )
        assert line == "with pyguitest.connect(event_delay=0.4) as gui:"

    def test_an_explicit_delay_reaches_a_script_with_no_input_too(self):
        assert self._connect_line(
            check("text", "label", "Status", expected="Saved"), event_delay=0.2
        ) == ("with pyguitest.connect(event_delay=0.2) as gui:")

    def test_zero_is_the_unpaced_default_asked_for_deliberately(self, window):
        """0.0 is a value, not an absence: it says the choice was made.

        The old output's session, which is what it reproduces -- but written
        down, so a reader of the file knows a zero-paced replay is what this
        recording was rendered for rather than what it inherited.
        """
        line = self._connect_line(
            Click(target=Target(x=20, y=30, window=window)), event_delay=0.0
        )
        assert line == "with pyguitest.connect(event_delay=0) as gui:"

    def test_verbatim_motion_is_not_paced_on_top_of_its_waits(self, window):
        """Verbatim's waits *are* the pacing; the default must not stack on them.

        `event_delay` is charged after every synthesised event, on top of the
        recorded interval verbatim replays -- two moves recorded 0.020 s apart
        would replay 0.170 s apart, in the one mode that exists to preserve
        recorded timing.
        """
        line = self._connect_line(
            Click(target=Target(x=20, y=30, window=window)), motion="verbatim"
        )
        assert line == "with pyguitest.connect() as gui:"

    def test_an_explicit_delay_survives_verbatim(self, window):
        # Asked for outright, so it is a deliberate override of the recorded
        # timing, written exactly as any other explicit value is.
        line = self._connect_line(
            Click(target=Target(x=20, y=30, window=window)),
            motion="verbatim",
            event_delay=0.3,
        )
        assert line == "with pyguitest.connect(event_delay=0.3) as gui:"

    def test_the_paced_script_still_validates(self, window):
        source = render(Click(target=Target(x=20, y=30, window=window)))
        assert validate(source) == []
        ast.parse(source)


def test_free_text_cannot_leave_its_comment():
    # A Comment's text and an event's note are prose from a user-editable
    # file; a line break in either used to end the comment and start code.
    injected = 'hi\nimport os; os.system("echo PWNED")'
    source = render(
        Comment(timestamp=0.0, text=injected),
        Click(timestamp=1.0, target=Target(x=5, y=6), note=injected),
    )
    for line in source.splitlines():
        if "PWNED" in line:
            assert line.lstrip().startswith("#"), line
    ast.parse(source)


def test_a_header_naming_a_windows_path_still_parses():
    # The docstring is a string literal: `C:\Users` put a `\U` escape into it
    # and the generated script did not parse at all.
    path = "C:" + chr(92) + "Users" + chr(92) + "someone"
    recording = Recording(events=[Click(timestamp=0.0, target=Target(x=5, y=6))])
    source = generate(recording, GeneratorOptions(header=f"Owned by {path}"))
    assert path in ast.get_docstring(ast.parse(source))


def test_a_recordings_environment_cannot_close_the_header():
    # Environment fields come from the recording file and land inside the
    # header docstring: three quotes in one closed it and made the rest code.
    recording = Recording(events=[Click(timestamp=0.0, target=Target(x=5, y=6))])
    recording.environment.desktop = 'x"""\nimport os; os.system("x")\n"""'
    tree = ast.parse(generate(recording))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and "system" in ast.unparse(node.func)
    ]
    assert calls == []
    assert 'os.system("x")' in ast.get_docstring(tree)


def test_a_run_of_quotes_in_a_recording_field_cannot_close_the_header():
    # Escaping a run of exactly three quotes left the fourth alone, and
    # `\"` followed by `"""` closes the docstring just as surely: the escaped
    # quote, three that are not. Four quotes in a field, a line of code, and
    # five more to reopen a string put that line into the module as a
    # statement -- three quotes was never the only run that mattered.
    recording = Recording(events=[Click(timestamp=0.0, target=Target(x=5, y=6))])
    recording.environment.desktop = (
        "x" + '"' * 4 + '\nimport os; os.system("echo PWNED")\ns = "x' + '"' * 5
    )
    tree = ast.parse(generate(recording))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and "system" in ast.unparse(node.func)
    ]
    assert calls == []
    assert 'os.system("echo PWNED")' in ast.get_docstring(tree)


@pytest.mark.needs_ruff
def test_a_tab_bar_is_never_the_scope_anchor(window):
    # A Qt tab bar publishes its *selected* tab as its own accessible name
    # and leaves its description empty, so ("page tab list", "Displays") is
    # not an identity -- it is a reading of what happened to be selected
    # while recording. Anchoring `within=` on it produced a script that died
    # at `gui.element(role="page tab list", name="Displays")` on replay,
    # because the application opens on its first tab and the tab bar is
    # named after that one instead. Measured live: three tab bars answered
    # 'Alpha', 'One' and 'Buttons & Toggles', and selecting the Displays tab
    # renamed the third to 'Displays'.
    here = ElementRef(
        role="page tab",
        name="Buttons & Toggles",
        path=(("frame", "TortureTest"), ("page tab list", "Displays")),
    )
    there = ElementRef(
        role="page tab",
        name="Buttons & Toggles",
        path=(("frame", "Preferences"), ("page tab list", "Displays")),
    )
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=here)),
        Click(target=Target(x=3, y=4, window=window, element=there)),
    )
    # The tab bar must not be bound as a scope, by any spelling.
    assert 'name="Displays"' not in source
    assert "page tab list" not in source
    # The frame above it is stable and unshared, so that is the anchor -- and
    # it is anchored through `window_element`, which names no role at all,
    # since `frame` is at-spi's word for a toplevel and UIA and AX both say
    # `window`. See _ancestor_lookup.
    assert window_scope("TortureTest") in double_quoted(source)
    assert window_scope("Preferences") in double_quoted(source)
    assert "within=" in source
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_a_combo_box_is_never_the_scope_anchor(window):
    # Same defect, same cause, one role along: Qt names a combo box after its
    # current item, which is why pyguitest's own `dropdown()` reads the
    # description for the stable id. With no stabler ancestor to fall back
    # to, the honest answer is the collision warning rather than a scope
    # that will not resolve.
    here = ElementRef(
        role="push button",
        name="Apply",
        path=(("combo box", "100%"),),
    )
    there = ElementRef(
        role="push button",
        name="Apply",
        path=(("combo box", "50%"),),
    )
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=here)),
        Click(target=Target(x=3, y=4, window=window, element=there)),
    )
    assert 'name="100%"' not in source
    assert 'name="50%"' not in source
    assert "combo box" not in source
    # Nothing stabler sits above either button, so there is no anchor to be
    # had: the calls come out unscoped, and the collision is reported to the
    # recorder rather than papered over with a scope that cannot resolve.
    assert "within=" not in source
    assert source.count('gui.button("Apply").click()') == 2
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_a_lookup_is_scoped_to_the_window_it_was_recorded_in(window):
    # An unscoped lookup searches the whole accessible tree, which on a real
    # desktop is every running application rather than the one under test.
    # Measured on GhostBSD replaying a recording: `gui.menu_item("Help")`
    # resolved to pid 1663, /usr/local/bin/mate-panel, whose own 'Help' is
    # not showing -- while the fixture's sat on screen at (245,61) under pid
    # 12037 -- so the replay failed clicking the desktop panel's menu. The
    # recorder rejects a wrong-pid hit-test at record time; the script it
    # writes has to be scoped too.
    element = ElementRef(
        role="menu item",
        name="Help",
        path=(("application", "torture_test"), ("frame", "TortureTest")),
    )
    source = render(Click(target=Target(x=1, y=2, window=window, element=element)))
    assert window_scope("TortureTest") in double_quoted(source)
    # [^)]* spans ruff's wrapping: the scoped call is long enough to split.
    assert re.search(
        r'gui\.expect_element\(\s*role=Role\.MENU_ITEM,\s*name="Help",'
        r"\s*within=torturetest,\s*timeout=10\s*\)",
        source,
    )
    # The bare, desktop-wide lookup must not appear at all.
    assert 'name="Help", timeout=10)' not in source
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_a_dialog_beats_the_frame_behind_it_as_the_scope(window):
    # The nearer of the two: a field in a dialog is scoped to the dialog, so
    # the lookup cannot match a same-named field in the window underneath.
    element = ElementRef(
        role="push button",
        name="Save",
        path=(("frame", "TortureTest"), ("dialog", "Save As")),
    )
    source = render(Click(target=Target(x=1, y=2, window=window, element=element)))
    assert 'gui.button("Save", within=save_as)' in source
    assert "TortureTest" not in source.split("def main")[1]
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_a_file_dialog_and_a_message_box_scope_like_a_dialog(window):
    # What GTK3 and Qt really publish for a Save dialog and a message box
    # -- `file chooser` and `alert`, not `dialog` (pyguitest 0.21.0's
    # `Role.WINDOW_ROLES`). Before they counted here, a button in either
    # was scoped to the frame behind it, or to nothing.
    for role, title, bound in (
        ("file chooser", "Save As", "save_as"),
        ("alert", "Unsaved Changes", "unsaved_changes"),
    ):
        element = ElementRef(
            role="push button",
            name="Cancel",
            path=(("frame", "TortureTest"), (role, title)),
        )
        source = render(Click(target=Target(x=1, y=2, window=window, element=element)))
        # Anchored by title through `window_element`, not by role: a file
        # chooser and an alert are both toplevels, and the three bridges do
        # not agree on what to call one. See _ancestor_lookup.
        # Joined back together where the formatter wrapped a long title.
        joined = _re.sub(r"\(\s+", "(", double_quoted(source))
        joined = _re.sub(r",?\s+\)", ")", _re.sub(r",\s+", ", ", joined))
        assert window_scope(title) in joined, role
        assert f'gui.button("Cancel", within={bound})' in source, role
        assert "TortureTest" not in source.split("def main")[1], role
        assert validate(source) == [], role


@pytest.mark.needs_ruff
def test_a_check_is_scoped_like_the_click_on_the_same_element(window):
    # `_expect` and `_wait_for_element` both promise, in their docstrings, to
    # be scoped the way a click on the same element is. When window scoping
    # arrived they kept using the collision scope alone, so a recorded check
    # still emitted a desktop-wide lookup -- the exact thing that resolved
    # into mate-panel rather than the application under test. All three now
    # ask `_scope_for`, and this is what keeps them agreeing.
    element = ElementRef(
        role="entry",
        name="Full Name",
        path=(("frame", "TortureTest"),),
    )
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=element)),
        Assertion(
            check="text",
            target=Target(x=1, y=2, window=window, element=element),
            expected="torture",
        ),
        WaitForElement(element=element),
    )
    # The frame is bound once and shared, not searched for three times.
    assert double_quoted(source).count(window_scope("TortureTest")) == 1
    # The click, the check and the wait each carry it.
    assert source.count("within=torturetest") == 3
    assert validate(source) == []


class TestRequireVersionPreamble:
    """`require_version`: the opt-in version floor at the top of the body.

    Off by default -- a script replayed where it was recorded runs against
    the pyguitest that generated it. On, the floor opens the body ahead of
    the capability preamble, and the version is FLOOR -- the full release,
    not PROFILE's minor line -- so the two cannot drift.
    """

    def _click(self, window):
        return Click(
            timestamp=1.0,
            delay=0.0,
            target=Target(x=200, y=200, window=window),
        )

    def test_off_by_default(self, window):
        source = render(self._click(window))
        assert "require_version" not in source

    def test_on_it_opens_the_body_with_the_floor_release(self, window):
        # The full release, with its patch: "0.26" would have let a 0.26.0
        # install pass the floor and then refuse an emitted `Prior`/`Next` on
        # macOS, the very case the opener exists to fail early on.
        source = render(self._click(window), require_version=True)
        wanted = f'gui.require_version("{generator_module.FLOOR}")'
        assert wanted in source
        assert generator_module.FLOOR.count(".") == 2
        body = [
            line.strip()
            for line in source.splitlines()
            if line.startswith("        ") and line.strip()
        ]
        assert body[0] == wanted

    def test_the_floor_precedes_the_capability_preamble(self, window):
        source = render(self._click(window), require_version=True)
        if "gui.require(" not in source:
            pytest.skip("this recording asked for no capabilities")
        assert source.index("gui.require_version(") < source.index("gui.require(")

    def test_the_emitted_call_validates_against_the_installed_pyguitest(self, window):
        source = render(self._click(window), require_version=True)
        assert validate(source) == []


# -- a click into a text field is a focus, not a coordinate -----------------
#
# Qt's AT-SPI bridge publishes SetFocus for an entry and nothing else, so
# every one of these elements is the real measured shape: `actions=()` --
# confirmed, nothing to act through -- on a text role with a usable name.


@pytest.mark.needs_ruff
@pytest.mark.parametrize("role", ["entry", "text", "password text"])
def test_a_click_into_a_text_field_is_emitted_as_focus(window, role):
    field = ElementRef(role=role, name="Search Field", actions=())
    source = render(Click(target=Target(x=1, y=2, window=window, element=field)))
    assert ".focus()" in source
    assert "gui.move_mouse(" not in source
    assert "gui.click(" not in source
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_the_focus_rung_drops_the_pointer_capabilities(window):
    # The point of the rung, and the thing a reader of the preamble sees: one
    # coordinate click is what put POINTER_MOVE/POINTER_BUTTON and
    # WINDOW_GEOMETRY into a `require(...)` for a script whose every other act
    # was named -- and the preamble then refuses the whole script on line 1 of
    # a desktop that has no pointer injection to offer.
    field = ElementRef(role="entry", name="Search Field", actions=())
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=field)),
        capability_preamble=True,
    )
    assert "Capability.POINTER_MOVE" not in source
    assert "Capability.POINTER_BUTTON" not in source
    assert "Capability.WINDOW_GEOMETRY" not in source
    assert "Capability.ELEMENT_ACTION" in source


@pytest.mark.needs_ruff
def test_the_focus_rung_says_why_it_is_not_a_coordinate(window):
    field = ElementRef(role="entry", name="Search Field", actions=())
    source = render(Click(target=Target(x=1, y=2, window=window, element=field)))
    assert "a click into a text field is a focus" in source
    assert "Search Field" in source


@pytest.mark.needs_ruff
def test_the_focus_comment_does_not_claim_the_element_offered_nothing(window):
    # This rung runs *before* `_click_call` and deliberately never asks
    # whether the element is clickable, so a comment saying it "offered no
    # click or press action" was false for every UIA recording: an entry
    # there publishes `invoke` and `do default action`. The reason to prefer
    # focus() is that it ports, not that there was nothing else.
    clickable = ElementRef(
        role="entry", name="Search Field", actions=("invoke", "do default action")
    )
    source = render(Click(target=Target(x=1, y=2, window=window, element=clickable)))
    assert ".focus()" in source
    assert "no click or press action" not in source


@pytest.mark.needs_ruff
def test_a_text_field_with_a_click_action_still_focuses(window):
    # The rung runs ahead of `_click_call`, so a recorded click action does
    # not divert it. That ordering is deliberate and measured: UIA publishes
    # `invoke`/`do default action` for an entry, so a Windows recording
    # rendered `.click()` -- which at-spi refuses with ElementNotActionable,
    # taking the rest of the script with it on a compositor that has no
    # coordinate fallback. `focus()` works on both bridges. See _focus_click.
    field = ElementRef(
        role="entry", name="Search Field", actions=("do default action", "invoke")
    )
    source = render(Click(target=Target(x=1, y=2, window=window, element=field)))
    assert ".focus()" in source
    assert ".click()" not in source


@pytest.mark.needs_ruff
def test_an_entry_recorded_on_either_bridge_renders_the_same_call(window):
    # The property the ordering buys, stated directly.
    atspi = ElementRef(role="entry", name="Search Field", actions=("Set Focus",))
    uia = ElementRef(
        role="entry", name="Search Field", actions=("do default action", "invoke")
    )
    from_atspi = render(Click(target=Target(x=1, y=2, window=window, element=atspi)))
    from_uia = render(Click(target=Target(x=1, y=2, window=window, element=uia)))
    assert ".focus()" in from_atspi
    assert ".focus()" in from_uia
    assert "gui.move_mouse(" not in from_atspi
    assert "gui.move_mouse(" not in from_uia


def test_a_double_click_in_a_text_field_does_not_become_focus(window):
    # A double click selects a word and a triple selects the line. focus()
    # reproduces neither, so the pair keeps the coordinate it needs.
    field = ElementRef(role="entry", name="Search Field", actions=())
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=field), count=2)
    )
    assert ".focus()" not in source
    assert "gui.double_click(" in source


def test_an_unnamed_text_field_stays_a_coordinate(window):
    # focus() needs a locator like every other named rung. Nothing can name
    # this one, so the coordinate is still the only option.
    field = ElementRef(role="entry", name="", actions=())
    source = render(Click(target=Target(x=1, y=2, window=window, element=field)))
    assert ".focus()" not in source
    assert "gui.move_mouse(" in source


def test_a_text_field_with_uncaptured_actions_still_focuses(window):
    # Unlike `select`, this rung does not consult `actions` at all, so
    # `actions is None` changes nothing -- and that is the design rather than
    # an oversight.
    #
    # `_select_click` has to be careful with unknown actions because it is
    # inferring a *different act* (selecting rather than activating) from a
    # capability flag, and guessing that from absent data would change what
    # the script does. Here the act is not in doubt: the element's role says
    # it is a text field, a click into a text field is a focus, and the
    # typing that follows is rendered as `set_text`, which replaces the
    # contents wholesale. So the role alone decides it, which also means a
    # recording made before `actions` existed re-renders through the portable
    # call rather than the one that only suits at-spi.
    field = ElementRef(role="entry", name="Search Field", actions=None)
    source = render(Click(target=Target(x=1, y=2, window=window, element=field)))
    assert ".focus()" in source
    assert "gui.move_mouse(" not in source


def test_locators_absolute_keeps_the_coordinate_for_a_text_field(window):
    # The setting that says to favour coordinates wins over the rung, the way
    # it already does over every other named path.
    field = ElementRef(role="entry", name="Search Field", actions=())
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=field)),
        locators="absolute",
    )
    assert ".focus()" not in source
    assert "gui.click(" in source


@pytest.mark.needs_ruff
def test_a_right_click_in_a_text_field_is_not_a_focus(window):
    # Element.focus() takes no button, so rendering a recorded right click as
    # one would turn a context menu into a focus -- the same reason the whole
    # element path is left-click only.
    field = ElementRef(role="entry", name="Search Field", actions=())
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=field), button=3)
    )
    assert ".focus()" not in source
    assert "gui.click(3)" in source


# -- a window-scoped lookup must not name the toplevel's role ---------------


@pytest.mark.needs_ruff
def test_a_window_scope_anchor_uses_window_element(window):
    # at-spi calls a Qt main window a `frame`; UIA and AX both call it a
    # `window`. Naming the recorded role in the anchor made the *second*
    # statement of an otherwise fully portable script raise ElementNotFound
    # on Windows and macOS -- measured, before any control had been driven.
    button = ElementRef(
        role="push button",
        name="Save",
        actions=("click",),
        path=(("frame", "Example"),),
    )
    source = render(Click(target=Target(x=1, y=2, window=window, element=button)))
    assert window_scope("Example") in double_quoted(source)
    assert 'role="frame"' not in source
    assert "Role.FRAME" not in source
    assert validate(source) == []


@pytest.mark.needs_ruff
@pytest.mark.parametrize("role", ["frame", "window", "dialog", "alert", "file chooser"])
def test_every_window_role_anchors_through_window_element(window, role):
    button = ElementRef(
        role="push button", name="Save", actions=("click",), path=((role, "Example"),)
    )
    source = render(Click(target=Target(x=1, y=2, window=window, element=button)))
    assert window_scope("Example") in double_quoted(source)
    assert validate(source) == []


@pytest.mark.needs_ruff
def test_a_non_window_anchor_keeps_its_role(window):
    # The role-and-name form is what tells two identically named panes apart,
    # so only the toplevel loses its role.
    first = ElementRef(
        role="push button",
        name="Apply",
        actions=("click",),
        path=(("frame", "Example"), ("panel", "Left")),
    )
    second = ElementRef(
        role="push button",
        name="Apply",
        actions=("click",),
        path=(("frame", "Example"), ("panel", "Right")),
    )
    source = render(
        Click(target=Target(x=1, y=2, window=window, element=first)),
        Click(target=Target(x=3, y=4, window=window, element=second)),
    )
    assert 'name="Left"' in source
    assert 'name="Right"' in source
    assert "Role.PANEL" in source or 'role="panel"' in source
    assert validate(source) == []


class TestSensitiveTreatsEveryRunAsSecret:
    """`GeneratorOptions.sensitive` -- `--sensitive` on a `--regenerate`.

    Redaction is a *generation* step, so the flag has to be read here and not
    only by the capture-time normalizer. Before the option existed it was
    silently inert on a regenerate, and the asymmetry was the dangerous way
    round: `--no-redact`, which writes a secret into the script as a literal,
    took effect because it lives here, while the two flags that withhold one
    did not. The only privacy flag that reached a regenerated script was the
    one that weakens it.
    """

    def _events(self):
        target = Target(x=1, y=1, element=ElementRef(role="text", name="Token"))
        return (
            TextInput(timestamp=1.0, text="hunter2", target=target),
            Assertion(timestamp=2.0, check="text", expected="hunter2", target=target),
        )

    def test_without_the_flag_an_unflagged_field_keeps_its_text(self):
        source = render(*self._events())
        assert "hunter2" in source

    def test_the_typed_text_is_withheld_from_the_script(self):
        source = render(*self._events(), sensitive=True)
        assert "hunter2" not in source
        assert 'os.environ["SECRET_1"]' in source

    def test_a_text_check_is_withheld_too(self):
        # The check's *expected* value is the same secret read back, so
        # redacting the call and not the comparison would publish it anyway.
        source = render(*self._events(), sensitive=True)
        assert "equals=SECRET_2" in source

    def test_the_check_comment_does_not_print_what_the_call_withholds(self):
        # `describe_assertion` reads the event's own flag, which the
        # normalizer never set here -- so the call was redacted to SECRET_2
        # while the `# Check:` comment beside it printed the value in clear.
        source = render(*self._events(), sensitive=True)
        assert "# Check: 'Token' matches the recorded value" in source

    def test_the_comment_does_not_claim_a_password_field_that_was_not_one(self):
        # The field's role is "text". `--sensitive` is the caller overriding
        # the normalizer's answer, not the accessibility tree reporting a
        # password field, so claiming the role sends a reader looking for one
        # that does not exist.
        source = render(*self._events(), sensitive=True)
        assert "went into a password field" not in source
        assert "--sensitive" in source

    def test_a_genuinely_flagged_field_still_says_so(self):
        source = render(
            TextInput(timestamp=1.0, text="hunter2", sensitive=True),
            sensitive=True,
        )
        assert "went into a password field" in source

    def test_the_script_still_validates_with_everything_withheld(self):
        source = generate(
            Recording(events=list(self._events())),
            GeneratorOptions(sensitive=True),
        )
        assert validate(source) == []


class TestAGeneratedCommentStaysInsideTheLineLimit:
    """A comment is the only thing `ruff format` cannot wrap for us.

    `_comment` wraps at 78 for that reason, and `_emit_comment` used to
    append its line directly instead -- which went unnoticed until the
    normalizer began emitting a `Comment` of its own for a key it could not
    name. That text is 143 characters, so every script holding an unnamed
    key carried a single 151-character line.
    """

    def _longest(self, source):
        return max(len(line) for line in source.splitlines())

    def test_a_long_comment_event_is_wrapped(self):
        text = (
            "a key was pressed here that this recording could not name, so it "
            "is not replayed -- the capture backend reported no key name and "
            "no text for it"
        )
        source = render(
            Comment(timestamp=0.0, text=text),
            Click(timestamp=1.0, target=Target(x=5, y=6)),
        )
        assert self._longest(source) <= 88
        # Wrapped, not truncated: every word still reaches the reader.
        joined = " ".join(
            line.strip().lstrip("# ")
            for line in source.splitlines()
            if line.strip().startswith("#")
        )
        assert "the capture backend reported no key name" in joined

    def test_a_short_comment_is_still_one_line(self):
        source = render(Comment(timestamp=0.0, text="checked by hand"))
        assert "# checked by hand" in source


def test_a_pause_spent_hovering_is_waited_once():
    """One idle stretch is recorded as a Pause and as the hover it was."""
    target = Target(x=50, y=60)
    source = render(
        Pause(timestamp=1.0, seconds=5.0),
        MouseMove(timestamp=1.0, target=target, dwell=5.0),
    )
    # The hover waits its two seconds where the pointer is; the pause the rest.
    assert [float(s) for s in re.findall(r"gui\.wait\(([\d.]+)\)", source)][0] == 3.0
    assert source.index("wait(3.00)") < source.index("move_mouse(50, 60")
    assert source.index("move_mouse(50, 60") < source.index("wait(2.00)")


def test_a_pause_the_hover_covers_whole_is_not_waited_at_all():
    source = render(
        Pause(timestamp=1.0, seconds=1.5),
        MouseMove(timestamp=1.0, target=Target(x=50, y=60), dwell=1.5),
    )
    assert source.count("wait(1.50)") == 1


def test_a_window_named_like_anothers_origin_gets_its_own_variable():
    first = WindowRef(title="Report", pid=1, geometry=(10, 10, 100, 100))
    second = WindowRef(title="Report X", pid=2, geometry=(200, 10, 100, 100))
    for one, other in ((first, second), (second, first)):
        source = render(
            Click(timestamp=1.0, target=Target(x=20, y=20, window=one)),
            Click(timestamp=2.0, target=Target(x=210, y=20, window=other)),
            Click(timestamp=3.0, target=Target(x=25, y=20, window=one)),
        )
        bound = re.findall(r"^ +(\w+)(?:, (\w+), _, _)? = gui\.", source, re.M)
        names = [name for pair in bound for name in pair if name]
        windows = [name for name, pair in bound if not pair]
        assert len(windows) == 2, source
        assert len(bound) > len(windows), source
        assert not set(windows) & {n for pair in bound if pair[1] for n in pair}, names


def test_a_drag_on_a_second_x_screen_says_which():
    point = Target(x=5, y=5, screen=1)
    source = render(Drag(timestamp=1.0, start=point, end=Target(x=90, y=5, screen=1)))
    assert "screen=1" in source


def test_a_comment_holding_a_nul_or_half_a_character_still_compiles():
    source = render(Comment(timestamp=1.0, text="a\x00b\ud800c"))
    compile(source.encode("utf-8"), "script", "exec")
    assert r"a\x00b\ud800c" in source
