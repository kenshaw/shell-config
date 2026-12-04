#!/usr/bin/env python3
"""Draw a click-through outline just outside a screen region.

usage: cast-outline.py X Y W H [BORDER]

The frame is drawn outside the region so that wf-recorder, which captures
layer-shell overlays along with everything else, does not record it.
Must run with LD_PRELOAD=libgtk4-layer-shell.so (cast.sh does this).
"""
import json
import subprocess
import sys

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk4LayerShell", "1.0")
from gi.repository import Gdk, Gtk  # noqa: E402
from gi.repository import Gtk4LayerShell as LayerShell  # noqa: E402

x, y, w, h = (int(v) for v in sys.argv[1:5])
border = int(sys.argv[5]) if len(sys.argv) > 5 else 6

outputs = json.loads(subprocess.check_output(["swaymsg", "-t", "get_outputs", "-r"]))
output = next(
    (
        o
        for o in outputs
        if o["rect"]["x"] <= x < o["rect"]["x"] + o["rect"]["width"]
        and o["rect"]["y"] <= y < o["rect"]["y"] + o["rect"]["height"]
    ),
    None,
)
if output is None:
    sys.exit("region origin is not on any output")
ox, oy = output["rect"]["x"], output["rect"]["y"]


def draw(_area, cr, _width, _height):
    cr.set_source_rgba(1.0, 0.25, 0.25, 0.95)
    cr.set_line_width(border)
    # stroke is centered on the path, so grow the rectangle by half a border
    cr.rectangle(
        x - ox - border / 2, y - oy - border / 2, w + border, h + border
    )
    cr.stroke()


def on_activate(app):
    win = Gtk.ApplicationWindow(application=app)
    LayerShell.init_for_window(win)
    LayerShell.set_namespace(win, "cast-outline")
    LayerShell.set_layer(win, LayerShell.Layer.OVERLAY)
    LayerShell.set_exclusive_zone(win, -1)
    LayerShell.set_keyboard_mode(win, LayerShell.KeyboardMode.NONE)
    for edge in (
        LayerShell.Edge.TOP,
        LayerShell.Edge.BOTTOM,
        LayerShell.Edge.LEFT,
        LayerShell.Edge.RIGHT,
    ):
        LayerShell.set_anchor(win, edge, True)

    monitors = Gdk.Display.get_default().get_monitors()
    for i in range(monitors.get_n_items()):
        monitor = monitors.get_item(i)
        if monitor.get_connector() == output["name"]:
            LayerShell.set_monitor(win, monitor)
            break

    css = Gtk.CssProvider()
    css.load_from_string("window, window.background { background: transparent; }")
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )

    area = Gtk.DrawingArea()
    area.set_draw_func(draw)
    win.set_child(area)

    def click_through(widget):
        widget.get_surface().set_input_region(cairo.Region())

    win.connect("realize", click_through)
    win.present()


app = Gtk.Application(application_id="local.cast-outline")
app.connect("activate", on_activate)
sys.exit(app.run([]))
