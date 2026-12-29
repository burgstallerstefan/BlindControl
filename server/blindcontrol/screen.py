"""Sperrbildschirm: eigene Fotos und Wetter."""
import os
import re
import secrets
import time

import aiohttp

MODES = ("both", "photos", "weather", "calendar", "clock", "black")  # both: alles im Wechsel
DELAYS = (0, 1, 2, 5, 10, 30)  # Minuten, 0 = nie
MAX_PHOTOS = 100
MAX_SIZE = 3 * 2**20
NAME = re.compile(r"[0-9a-f]{16}\.jpg")

# WMO-Wettercodes, wie sie Open-Meteo liefert
CODES = [((0,), "Klar", "clear"), ((1, 2), "Leicht bewölkt", "partly"), ((3,), "Bewölkt", "cloud"),
         ((45, 48), "Nebel", "fog"), ((51, 53, 55, 56, 57), "Nieselregen", "rain"),
         ((61, 63, 65, 66, 67, 80, 81, 82), "Regen", "rain"), ((71, 73, 75, 77, 85, 86), "Schnee", "snow"),
         ((95, 96, 99), "Gewitter", "storm")]


def describe(code):
    return next(((text, icon) for codes, text, icon in CODES if code in codes), ("Bewölkt", "cloud"))


class Photos:
    def __init__(self, directory):
        self.dir = os.path.join(directory, "fotos")
        os.makedirs(self.dir, exist_ok=True)

    def names(self):
        found = [n for n in os.listdir(self.dir) if NAME.fullmatch(n)]
        return sorted(found, key=lambda n: (os.path.getmtime(self.path(n)), n))

    def path(self, name):
        if not NAME.fullmatch(name):
            raise ValueError("Unbekanntes Foto")
        return os.path.join(self.dir, name)

    def add(self, data):
        if not data.startswith(b"\xff\xd8\xff") or len(data) > MAX_SIZE:
            raise ValueError("Dieses Bild kann nicht verwendet werden")
        if len(self.names()) >= MAX_PHOTOS:
            raise ValueError(f"Mehr als {MAX_PHOTOS} Fotos sind nicht möglich")
        path = self.path(secrets.token_hex(8) + ".jpg")
        with open(path + ".tmp", "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path + ".tmp", path)

    def remove(self, name):
        if os.path.exists(self.path(name)):
            os.remove(self.path(name))


async def search_places(session, url, text):
    """Ortssuche von Open-Meteo (frei, ohne Konto)."""
    params = {"name": text, "count": "12", "language": "de", "format": "json"}
    async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=8)) as r:
        r.raise_for_status()
        found = (await r.json()).get("results") or []
    return [{"name": str(p["name"])[:60], "lat": round(float(p["latitude"]), 4), "lon": round(float(p["longitude"]), 4),
             "info": ", ".join(str(p[k]) for k in ("admin3", "admin2", "admin1", "country") if p.get(k) and p[k] != p["name"])[:120]}
            for p in found]


async def load_weather(session, url, location):
    """Wetter von Open-Meteo (frei, ohne Konto). Der Standort wird auf etwa 1 km gerundet uebertragen."""
    params = {"latitude": f"{location['lat']:.2f}", "longitude": f"{location['lon']:.2f}", "timezone": "auto",
              "current": "temperature_2m,weather_code",
              "daily": "weather_code,temperature_2m_max,temperature_2m_min", "forecast_days": "4"}
    async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=20)) as r:
        r.raise_for_status()
        d = await r.json()
    text, icon = describe(d["current"]["weather_code"])
    day = d["daily"]
    return {"temp": round(d["current"]["temperature_2m"]), "text": text, "icon": icon, "at": time.time(),
            "days": [{"date": day["time"][i], "icon": describe(day["weather_code"][i])[1],
                      "text": describe(day["weather_code"][i])[0], "max": round(day["temperature_2m_max"][i]),
                      "min": round(day["temperature_2m_min"][i])} for i in range(len(day["time"]))]}
