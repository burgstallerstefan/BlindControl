"""Zustand des Touch-Chips (ADS7846/XPT2046) auf der Stiftleiste, fuer die Anzeige im Installer. Liest nur mit."""
import glob
import re
import struct
import threading
import time

EVENT = struct.Struct("llHHi")
seen = {"events": 0, "x": None, "y": None}


def text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def device():
    for name in glob.glob("/sys/class/input/event*/device/name"):
        if text(name).startswith("ADS784"):
            return "/dev/input/" + name.split("/")[4]
    return None


def follow():
    """Zaehlt, was der Treiber wirklich meldet."""
    while True:
        path = device()
        try:
            if path:
                with open(path, "rb", buffering=0) as f:
                    while data := f.read(EVENT.size):
                        kind, code, value = EVENT.unpack(data)[2:]
                        if kind == 3 and code in (0, 1):
                            seen["xy"[code]] = value
                            seen["events"] += code == 0
        except OSError:
            pass
        time.sleep(3)


def parse(interrupts, gpio):
    """Signale seit dem Start und Pegel der Stiftleitung (True = gedrueckt)."""
    count = None
    for line in interrupts.splitlines():
        if re.search(r"\bspi0\.1$|\bads7846$", line.strip()):
            count = sum(int(n) for n in re.match(r"\s*\d+:((?:\s+\d+)+)\s", line)[1].split())
    pen = re.search(r"pendown[^)]*\)\s+in\s+(hi|lo)", gpio)
    return count, pen and pen[1] == "lo"


def look():
    """Kurze Zeile: Wie weit kommt eine Beruehrung?"""
    count, down = parse(text("/proc/interrupts"), text("/sys/kernel/debug/gpio"))
    if not glob.glob("/sys/bus/spi/devices/spi0.1"):
        return "Touch: Anschluss SPI fehlt"
    if not glob.glob("/sys/bus/spi/devices/spi0.1/driver") or not device():
        return "Touch: Treiber nicht geladen"
    pen = "?" if down is None else "gedrückt" if down else "frei"
    at = "" if seen["x"] is None else f" · zuletzt {seen['x']}/{seen['y']}"
    return f"Touch: bereit · Signale {count} · Stift {pen} · Messungen {seen['events']}{at}"


def start():
    threading.Thread(target=follow, daemon=True).start()
