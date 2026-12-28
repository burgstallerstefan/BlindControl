#!/usr/bin/python3
"""Vollbild-Browser fuer die Oberflaeche. Laedt nach Fehlern und Abstuerzen von selbst neu."""
import os

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, GLib, Gtk, WebKit2  # noqa: E402

import drehen  # noqa: E402

PAGES = "file:///usr/share/blindcontrol/"
SERVER = "?server=" + os.environ.get("BC_SERVER", "127.0.0.1")


def show(*_):
    """Gedreht wird im Browser (gedreht.html): cage stuerzt ab, wenn man den Bildschirm selbst drehen laesst."""
    angle = drehen.angle()
    view.load_uri(PAGES + ("warten.html" + SERVER if angle == "0" else f"gedreht.html{SERVER}&grad={angle}"))
    return False


def wish(_manager, result):
    """Die Oberflaeche meldet die in der App eingestellte Drehung."""
    value = result.get_js_value().to_string()
    if value not in ("0", "90", "180", "270") or value == drehen.angle():
        return
    try:
        with open(drehen.CHOICE + ".neu", "w", encoding="ascii") as f:
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
        os.replace(drehen.CHOICE + ".neu", drehen.CHOICE)
    except OSError as e:
        return print(f"Drehung nicht gespeichert: {e}", flush=True)
    GLib.idle_add(show)


ctx = WebKit2.WebContext.new_ephemeral()
ctx.set_cache_model(WebKit2.CacheModel.DOCUMENT_VIEWER)  # wenig Speicher
content = WebKit2.UserContentManager()
content.connect("script-message-received::drehung", wish)
content.register_script_message_handler("drehung")
view = WebKit2.WebView(web_context=ctx, user_content_manager=content)
dark = Gdk.RGBA(15 / 255, 23 / 255, 32 / 255, 1)  # kein weisses Aufblitzen, bis die Seite da ist
view.set_background_color(dark)
view.get_settings().set_enable_write_console_messages_to_stdout(True)


def restart(*_):
    GLib.timeout_add_seconds(2, show)
    return True


view.connect("context-menu", lambda *_: True)
view.connect("web-process-terminated", restart)
view.connect("load-failed", restart)
win = Gtk.Window()
win.connect("destroy", Gtk.main_quit)
css = Gtk.CssProvider()
css.load_from_data(b"window{background:#0f1720}")
win.get_style_context().add_provider(css, Gtk.STYLE_PROVIDER_PRIORITY_USER)
win.add(view)
win.fullscreen()
win.show_all()
show()
Gtk.main()
