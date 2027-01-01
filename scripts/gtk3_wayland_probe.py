"""The probe window `wayland-live-capture-check.py` records against.

The GTK3 counterpart of `win32_probe_window.py` and `macos_probe_window.py`:
real toolkit controls whose accessibility comes for free, each action with a
consequence the check can read back. A labeled entry, a button that proves
its click (the status label flips to 'clicked'), and a menubar menu whose
first item retitles the window ('-DONE') -- the only state change a Wayland
session lets an outside observer confirm without a coordinate. The items
below it do nothing but make the menu taller than the menu bar: a hit test
that mistakes the popup's coordinates for the window's then names an item
for the click on the opener, which a one-item menu is too short to show.

GTK3 rather than GTK4, measured: GTK4's zenity emits no AT-SPI events at
all on COSMIC and GNOME (a bare gi listener sees nothing), while GTK3's
effects arrive within milliseconds once the bridge has attached. The bridge
attaches noticeably AFTER the window maps -- 1-2.5 seconds on the test
fleet -- which is why the check settles before recording: events never
emitted cannot be recovered by any later pass.

    python gtk3_wayland_probe.py --title "Recorder Check"
"""

import argparse
import sys

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402


def main() -> int:
    """Build the probe window and run GTK until it is closed."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--title", default="Recorder Check")
    options = parser.parse_args()

    window = Gtk.Window(title=options.title)
    window.set_default_size(460, 260)
    window.connect("destroy", Gtk.main_quit)

    bar = Gtk.MenuBar()
    actions = Gtk.MenuItem(label="Actions")
    menu = Gtk.Menu()
    do_thing = Gtk.MenuItem(label="Do Thing")
    do_thing.connect("activate", lambda *_: window.set_title(options.title + "-DONE"))
    menu.append(do_thing)
    for number in range(2, 9):
        menu.append(Gtk.MenuItem(label=f"Spare {number}"))
    actions.set_submenu(menu)
    bar.append(actions)

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.pack_start(bar, False, False, 0)

    entry = Gtk.Entry()
    entry.get_accessible().set_name("Name")
    box.pack_start(entry, False, False, 0)

    status = Gtk.Label(label="ready")
    button = Gtk.Button(label="Click Me")
    button.connect("clicked", lambda *_: status.set_text("clicked"))
    box.pack_start(button, False, False, 0)
    box.pack_start(status, True, True, 0)

    window.add(box)
    window.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
