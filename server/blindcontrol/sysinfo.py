"""Zustand des Raspberry Pi: Temperatur, Stromversorgung, Speicher, Laufzeit. Laeuft auf beiden Pis."""
import glob
import os
import time

HOT, COOL = 70, 65  # Warnung ab 70 Grad (ab 80 bremst der Pi), sie geht erst unter 65 wieder weg
KEEP_VOLT = 600  # Sekunden, die eine kurze Unterspannung sichtbar bleibt
RANGES = {"temp": (-40, 150), "uptime": (0, 10**9), "free": (0, 10**6), "total": (0, 10**6), "mem": (0, 100)}


def text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip("\0\n ")
    except OSError:
        return ""


def cable_out(root="/"):
    """True, wenn in keiner LAN-Buchse ein Kabel mit eingeschalteter Gegenstelle steckt."""
    ports = [text(n + "/carrier") for n in glob.glob(root + "sys/class/net/*")
             if os.path.exists(n + "/device") and not os.path.exists(n + "/wireless")]
    return bool(ports) and all(p == "0" for p in ports)


def clean(d):
    """Angaben des Repeaters kommen ueber das Netz, nur erwartete Werte uebernehmen."""
    out = {}
    for k, (lo, hi) in RANGES.items():
        v = d.get(k)
        out[k] = v if type(v) in (int, float) and lo <= v <= hi else None
    for k in ("model", "version"):
        out[k] = d[k][:60] if isinstance(d.get(k), str) else ""
    out["wlan"] = d["wlan"][:160] if isinstance(d.get("wlan"), str) else ""
    out["hot"], out["low"] = d.get("hot") is True, d.get("low") is True
    return out


class System:
    def __init__(self, version, disk="/", root="/"):
        self.version, self.disk, self.root = version, disk, root
        self.hot, self.low_at = False, None

    def watch(self):
        """Alle paar Sekunden aufrufen: Der Kernel zeigt eine Unterspannung nur kurz an."""
        for name in glob.glob(self.root + "sys/class/hwmon/hwmon*/name"):
            if text(name) == "rpi_volt" and text(os.path.dirname(name) + "/in0_lcrit_alarm") == "1":
                self.low_at = time.monotonic()

    def read(self):
        temp = text(self.root + "sys/class/thermal/thermal_zone0/temp")
        temp = round(int(temp) / 1000) if temp.lstrip("-").isdigit() else None
        self.hot = temp is not None and temp >= (COOL if self.hot else HOT)
        up = text(self.root + "proc/uptime").split()
        mem = dict(line.split(":", 1) for line in text(self.root + "proc/meminfo").splitlines() if ":" in line)
        try:
            used = round(100 - 100 * int(mem["MemAvailable"].split()[0]) / int(mem["MemTotal"].split()[0]))
        except (KeyError, ValueError, IndexError, ZeroDivisionError):
            used = None
        try:
            s = os.statvfs(self.disk)
            free, total = round(s.f_bavail * s.f_frsize / 1e9, 1), round(s.f_blocks * s.f_frsize / 1e9, 1)
        except OSError:
            free = total = None
        return {"temp": temp, "hot": self.hot,
                "low": self.low_at is not None and time.monotonic() - self.low_at < KEEP_VOLT,
                "uptime": int(float(up[0])) // 60 * 60 if up else None, "mem": used, "free": free, "total": total,
                "model": text(self.root + "proc/device-tree/model"), "version": self.version}
