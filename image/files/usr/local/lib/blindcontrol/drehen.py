"""In der App gewaehlte Drehung, sonst die aus blindcontrol.txt. Fuer Anzeige und Logo."""
import os

CHOICE = "/var/lib/blindcontrol-anzeige/drehung"


def angle():
    try:
        with open(CHOICE, encoding="ascii") as f:
            v = f.read(10).strip()
        if v in ("0", "90", "180", "270"):
            return v
    except (OSError, ValueError):
        pass
    return os.environ.get("BC_ROTATE", "0")
