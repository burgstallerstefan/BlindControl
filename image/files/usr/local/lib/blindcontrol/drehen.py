#!/usr/bin/python3
"""Vor der Anzeige (als root): dreht die Beruehrung passend zum Bild. Das Bild selbst dreht anzeige.py."""
import os
import subprocess

CHOICE = "/var/lib/blindcontrol-anzeige/drehung"
RULE = "/run/udev/rules.d/99-bc-touch.rules"
MATRIX = {"90": "0 -1 1 1 0 0", "180": "-1 0 1 0 -1 1", "270": "0 1 0 -1 0 1"}


def angle():
    """In der App gewaehlte Drehung, sonst die aus blindcontrol.txt."""
    try:
        with open(CHOICE, encoding="ascii") as f:
            v = f.read(10).strip()
        if v in ("0", *MATRIX):
            return v
    except (OSError, ValueError):
        pass
    return os.environ.get("BC_ROTATE", "0")


if __name__ == "__main__":
    a = angle()
    rule = (f'ACTION!="remove", SUBSYSTEM=="input", ENV{{ID_INPUT_TOUCHSCREEN}}=="1", '
            f'ENV{{LIBINPUT_CALIBRATION_MATRIX}}="{MATRIX.get(a, "1 0 0 0 1 0")}"\n')
    old = open(RULE).read() if os.path.exists(RULE) else ""
    if rule != old and (old or a in MATRIX):
        os.makedirs(os.path.dirname(RULE), exist_ok=True)
        with open(RULE, "w") as f:
            f.write(rule)
        subprocess.run(["udevadm", "control", "--reload"])
        subprocess.run(["udevadm", "trigger", "--subsystem-match=input", "--action=change"])
        subprocess.run(["udevadm", "settle", "--timeout=10"])
