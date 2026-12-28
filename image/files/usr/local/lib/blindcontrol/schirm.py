"""Kleine Displays ohne eigene Kennung (Waveshare 5 Zoll und baugleiche) melden dem Pi ihre Groesse nicht.

Er nimmt dann 1024 x 768 an, und rechts und unten fehlt ein Stueck. Fuer sie wird die Kennung
800x480.bin hinterlegt. Bildschirme mit eigener Kennung bleiben unberuehrt.
"""
import glob
import os

EDID = "arx/800x480.bin"  # unter /usr/lib/firmware
SIZE = 800, 480
PARAM = "/sys/module/drm/parameters/edid_firmware"
PORTS = "/sys/class/drm/card*-HDMI-A-*"


def read(path):
    with open(path, "rb") as f:
        return f.read()


def small():
    """Hinterlegt bei Bedarf die Kennung. Liefert die Groesse des kleinen Displays, sonst None."""
    try:
        if EDID.encode() in read(PARAM):
            return SIZE
        for port in sorted(glob.glob(PORTS)):
            if read(port + "/status").strip() != b"connected" or read(port + "/edid"):
                continue
            with open(PARAM, "w", encoding="ascii") as f:
                f.write(os.path.basename(port).split("-", 1)[1] + ":" + EDID)
            with open(port + "/status", "w", encoding="ascii") as f:
                f.write("detect")  # Aufloesungen neu einlesen
            return SIZE
    except OSError as e:
        print(f"Bildschirm: {e}")
    return None
