#!/usr/bin/python3
"""Vollbild-Browser fuer die Oberflaeche. Laedt nach Fehlern und Abstuerzen von selbst neu."""
import os

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, Gtk, WebKit2  # noqa: E402

START = "file:///usr/share/blindcontrol/warten.html?server=" + os.environ.get("BC_SERVER", "192.168.10.2")

ctx = WebKit2.WebContext.new_ephemeral()
ctx.set_cache_model(WebKit2.CacheModel.DOCUMENT_VIEWER)  # wenig Speicher
view = WebKit2.WebView.new_with_context(ctx)
view.get_settings().set_enable_write_console_messages_to_stdout(True)


def restart(*_):
    GLib.timeout_add_seconds(2, lambda: view.load_uri(START) and False)
    return True


view.connect("context-menu", lambda *_: True)
view.connect("web-process-terminated", restart)
view.connect("load-failed", restart)
win = Gtk.Window()
win.connect("destroy", Gtk.main_quit)
win.add(view)
win.fullscreen()
win.show_all()
view.load_uri(START)
Gtk.main()
