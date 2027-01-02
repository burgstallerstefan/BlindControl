"""Dauerhafter Speicher (eine JSON-Datei, atomar geschrieben) und Import alter Listen."""
import json
import os
import re
import uuid

from .sun import FACINGS

DEFAULT_TIME = 30.0


def clean_time(value, default=DEFAULT_TIME):
    try:
        t = float(value)
    except (TypeError, ValueError):
        return default
    if t != t or t <= 0:
        return default
    if t > 300:  # sehr alte Listen enthalten Millisekunden
        t /= 1000
    return round(min(max(t, 1.0), 270.0), 1)


def label(b):
    """Name mit Himmelsrichtung (wie in app.js), damit zwei Fenster gleich heissen duerfen."""
    d = {0: "Nord", 45: "Nordost", 90: "Ost", 135: "Südost", 180: "Süd", 225: "Südwest", 270: "West", 315: "Nordwest"}.get(b.get("facing"))
    return f"{b['name']} {d}" if d and d.lower() not in re.split(r"[\s-]+", b["name"].lower()) else b["name"]


def clean_facing(value):
    """Himmelsrichtung, in die das Fenster schaut (0 = Norden, 90 = Osten ...), oder None."""
    if value is None:
        return None
    if value not in FACINGS or isinstance(value, bool):
        raise ValueError("Ungültige Himmelsrichtung")
    return int(value)


def new_blind(name, ip, up=None, down=None, mac=""):
    return {"id": uuid.uuid4().hex[:8], "name": str(name or "").strip()[:40],
            "ip": ip, "mac": mac, "up": clean_time(up), "down": clean_time(down), "pos": None, "sync": True, "facing": None,
            "manual": bool(up or down)}  # Motor ohne Endschalter: Position aus von Hand gemessenen Zeiten


def parse_import(data):
    """Akzeptiert das alte Config.json, den neuen Export und einfache Listen (IPs oder Objekte)."""
    if isinstance(data, dict):
        items = data.get("Blinds", data.get("blinds"))
        if items is None:
            raise ValueError("Keine Rollladen-Liste gefunden (erwartet „Blinds“ oder „blinds“)")
    else:
        items = data
    if not isinstance(items, list):
        raise ValueError("Die Rollladen-Liste ist keine JSON-Liste")
    out = []
    for it in items:
        if isinstance(it, str):
            it = {"ip": it}
        if not isinstance(it, dict) or not it.get("ip"):
            continue
        ip = str(it["ip"]).strip()
        out.append({"name": str(it.get("name") or "").strip() or f"Rollladen {ip.split('.')[-1]}",
                    "ip": ip, "mac": str(it.get("mac") or ""),
                    "up": it.get("up", it.get("uptime")),
                    "down": it.get("down", it.get("downtime"))})
    return out


class Store:
    def __init__(self, directory):
        os.makedirs(directory, exist_ok=True)
        self.path = os.path.join(directory, "blindcontrol.json")
        self.hotspot_path = os.path.join(directory, "hotspot.json")
        self.internet_path = os.path.join(directory, "internet.json")
        self.calendars_path = os.path.join(directory, "kalender.json")
        self.blinds = []
        self.schedules = []
        self.settings = {"location": None, "auto_update": True, "repeater": False, "muted": [], "screen": {"mode": "both", "after": 5, "rotate": None}}
        self.load()

    def load(self):
        for path in (self.path, self.path + ".bak"):
            try:
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
                self.blinds, self.schedules = d["blinds"], d.get("schedules", [])
                self.settings |= d.get("settings", {})
                return
            except FileNotFoundError:
                continue
            except (ValueError, KeyError, TypeError) as e:
                print(f"Datei {path} nicht lesbar: {e}", flush=True)

    # Das Hotspot-Passwort liegt getrennt, damit es nie im Export landet
    def load_hotspot(self):
        """{"passwort": ..., "quelle": "txt" | "standard" | "app" | frueher auch "zufall", "txt": zuletzt gelesene Vorgabe}"""
        try:
            with open(self.hotspot_path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) and d.get("passwort") else {}
        except (OSError, ValueError):
            return {}

    def save_hotspot(self, password, source="app"):
        self._secret(self.hotspot_path, self.load_hotspot() | {"passwort": password, "quelle": source})

    def save_internet(self, ssid, password):
        """Wird beim Systemstart von setup.py in ein Netzwerkprofil uebersetzt."""
        self._secret(self.internet_path, {"ssid": ssid, "passwort": password})

    def forget_internet(self):
        if os.path.exists(self.internet_path):
            os.remove(self.internet_path)

    # Abo-Links sind geheim (wer den Link hat, liest den Kalender). Getrennt, damit sie weder im Export noch in der Diagnose landen
    def load_calendars(self):
        try:
            with open(self.calendars_path, encoding="utf-8") as f:
                return json.load(f)["abos"]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def save_calendars(self, subs):
        self._secret(self.calendars_path, {"abos": subs})

    @staticmethod
    def _secret(path, d):
        tmp = path + ".tmp"
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(d, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def dump(self):
        return {"version": 2, "blinds": self.blinds, "schedules": self.schedules, "settings": self.settings}

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.dump(), f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        # Vorige Fassung behalten, falls beim Stromausfall etwas schiefgeht
        if os.path.exists(self.path):
            os.replace(self.path, self.path + ".bak")
        os.replace(tmp, self.path)
