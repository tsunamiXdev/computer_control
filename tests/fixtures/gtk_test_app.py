"""A small GTK 3 window for the Linux desktop tests: a text entry, a button, a check box and a
multi-line text view. Run with the system Python that has python3-gi and gir1.2-gtk-3.0."""

import sys

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

title = sys.argv[1] if len(sys.argv) > 1 else "CCM test window"
window = Gtk.Window(title=title)
window.set_default_size(480, 360)
window.move(40, 40)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
entry = Gtk.Entry()
entry.set_name("entry")
label = Gtk.Label(label="clicks: 0")
button = Gtk.Button(label="Count")
clicks = [0]


def on_click(_):
    clicks[0] += 1
    label.set_text(f"clicks: {clicks[0]}")


button.connect("clicked", on_click)
check = Gtk.CheckButton(label="Enabled")
view = Gtk.TextView()
view.set_size_request(-1, 120)
for widget in (entry, button, label, check, view):
    box.pack_start(widget, False, False, 0)
window.add(box)
window.connect("destroy", Gtk.main_quit)
window.show_all()
Gtk.main()
