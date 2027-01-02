"""Backup: eine ZIP-Datei mit Rolllaeden, Zeitplaenen, Einstellungen, Fotos, Kalendern und Hotspot-Passwort."""
import json
import os
import zipfile

from .cal import clean_subs
from .screen import MAX_PHOTOS, MAX_SIZE, NAME
from .shelly import BUTTONS
from .store import clean_facing, new_blind, parse_import

SETTINGS = "einstellungen.json"
MAX_UPLOAD = 200 * 2**20


def write_backup(path, store, photos):
    with zipfile.ZipFile(path, "w") as z:
        d = store.dump() | {"format": "blindcontrol-backup"}
        hotspot = store.load_hotspot()
        if hotspot:
            d["hotspot"] = {k: hotspot[k] for k in ("passwort", "quelle") if k in hotspot}
        d["kalender"] = clean_subs(store.load_calendars())
        z.writestr(SETTINGS, json.dumps(d, ensure_ascii=False, indent=2), zipfile.ZIP_DEFLATED)
        for name in photos.names():
            z.write(photos.path(name), "fotos/" + name)


def read_backup(path):
    """Prueft alles, bevor irgendetwas ersetzt wird."""
    try:
        with zipfile.ZipFile(path) as z:
            if z.getinfo(SETTINGS).file_size > 5 * 2**20:
                raise ValueError
            d = json.loads(z.read(SETTINGS))
            if d.get("format") != "blindcontrol-backup":
                raise ValueError
            raw = {b["ip"]: b for b in d["blinds"]}
            blinds = []
            for it in parse_import(d["blinds"]):
                b = new_blind(it["name"], it["ip"], it["up"], it["down"], it["mac"])
                b["id"] = str(raw[it["ip"]].get("id") or b["id"])[:32]
                b["facing"] = clean_facing(raw[it["ip"]].get("facing"))
                power = raw[it["ip"]].get("power")
                if isinstance(power, dict) and all(type(power.get(k)) in (int, float) and 0 < power[k] < 5000 for k in ("open", "close")):
                    b["power"] = {k: power[k] for k in ("open", "close")}  # gemessene Leistung fuer den Klemmschutz
                b["manual"] = raw[it["ip"]].get("manual", True) is not False
                buttons = raw[it["ip"]].get("buttons")
                if isinstance(buttons, dict) and buttons.get("kind") in BUTTONS and isinstance(buttons.get("swap"), bool):
                    b["buttons"] = {"kind": buttons["kind"], "swap": buttons["swap"]}
                blinds.append(b)
            if len({b["id"] for b in blinds}) != len(blinds):
                raise ValueError
            photos = [i.filename for i in z.infolist() if i.filename.startswith("fotos/")
                      and NAME.fullmatch(i.filename[6:]) and i.file_size <= MAX_SIZE][:MAX_PHOTOS]
            schedules, settings, hotspot = d.get("schedules", []), d.get("settings", {}), d.get("hotspot") or {}
            if not (isinstance(schedules, list) and isinstance(settings, dict) and isinstance(hotspot, dict)):
                raise ValueError
            return {"blinds": blinds, "schedules": schedules, "settings": settings, "hotspot": hotspot, "photos": photos,
                    "calendars": clean_subs(d["kalender"]) if "kalender" in d else None}  # None: Backup aus der Zeit davor
    except (zipfile.BadZipFile, KeyError, ValueError, TypeError, AttributeError, OSError):
        raise ValueError("Das ist kein gültiges Arx-Backup") from None


def restore_photos(path, names, photos):
    for old in photos.names():
        photos.remove(old)
    with zipfile.ZipFile(path) as z:
        for n in names:
            data = z.read(n)
            if data.startswith(b"\xff\xd8\xff"):
                target = photos.path(n[6:])
                with open(target + ".tmp", "wb") as f:
                    f.write(data)
                os.replace(target + ".tmp", target)
