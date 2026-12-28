#!/usr/bin/python3
"""Vollbild-Browser fuer die Oberflaeche. Laedt nach Fehlern und Abstuerzen von selbst neu."""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, GLib, Gtk, WebKit2  # noqa: E402

import drehen  # noqa: E402

ANGLE = drehen.angle()


def turn():
    """Dreht das Bild auf allen angeschlossenen Bildschirmen."""
    try:
        out = subprocess.run(["wlr-randr"], capture_output=True, text=True, timeout=20).stdout
        for line in out.splitlines():
            if line and not line[0].isspace():
                subprocess.run(["wlr-randr", "--output", line.split()[0], "--transform",
                                "normal" if ANGLE == "0" else ANGLE], timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"Drehen: {e!r}", flush=True)


def wish(_manager, result):
    """Die Oberflaeche meldet die in der App eingestellte Drehung. Neu starten dreht Bild und Beruehrung."""
    value = result.get_js_value().to_string()
    if value not in ("0", "90", "180", "270") or value == ANGLE:
        return
    try:
        with open(drehen.CHOICE + ".neu", "w", encoding="ascii") as f:
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
        os.replace(drehen.CHOICE + ".neu", drehen.CHOICE)
    except OSError as e:
        return print(f"Drehung nicht gespeichert: {e}", flush=True)
    Gtk.main_quit()


if ANGLE != "0":
    turn()
START = "file:///usr/share/blindcontrol/warten.html?server=" + os.environ.get("BC_SERVER", "192.168.10.2")

LOGO = os.path.dirname(drehen.CHOICE) + "/logo.png"


def fetch_logo():
    """Updates bekommt nur der Main-Pi, das Logo fuer den naechsten Start holt sich der Repeater von dort."""
    try:
        with urllib.request.urlopen(f"http://{os.environ.get('BC_SERVER', '192.168.10.2')}/static/logo.png", timeout=3) as r:
            data = r.read(2**21)
        old = open(LOGO, "rb").read() if os.path.exists(LOGO) else b""
        if data.startswith(b"\x89PNG") and data != old:
            with open(LOGO + ".neu", "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(LOGO + ".neu", LOGO)
    except (OSError, ValueError):
        pass  # Main-Pi gerade nicht erreichbar, naechster Versuch in einer Stunde
    return True


def report():
    """Meldet Temperatur, Stromversorgung und Co. an den Main-Pi, damit die App beide Pis zeigt."""
    sys.path.insert(0, "/opt/blindcontrol/aktuell/server")
    from blindcontrol import __version__
    from blindcontrol.sysinfo import System
    system, n = System(__version__), 0
    url = f"http://{os.environ.get('BC_SERVER', '192.168.10.2')}/api/repeater/system"
    while True:
        try:
            system.watch()
            if n % 6 == 0:
                req = urllib.request.Request(url, json.dumps(system.read()).encode(), {"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=3).close()
        except (OSError, ValueError):
            pass  # Main-Pi gerade nicht erreichbar
        n += 1
        time.sleep(5)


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
    GLib.timeout_add_seconds(2, lambda: view.load_uri(START) and False)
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
view.load_uri(START)
if os.path.exists("/run/blindcontrol/rolle-anzeige"):
    GLib.timeout_add_seconds(60, lambda: fetch_logo() and False)
    GLib.timeout_add_seconds(3600, fetch_logo)
    threading.Thread(target=report, daemon=True).start()
Gtk.main()
