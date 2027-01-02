"""Rolllaeden: Zustand, Fahrbefehle, Zeitplaene und Einrichtung."""
import asyncio
import io
import ipaddress
import json
import math
import os
import secrets
import re
import socket
import tarfile
import time
from datetime import datetime, timedelta
from pathlib import Path

import aiohttp

from . import __version__
from .config import STANDARD
from .shelly import BUTTONS, PROFILES, Shelly, ShellyError, ShellyGone
from . import cal
from .backup import read_backup, restore_photos, write_backup
from .mdns import Name
from .screen import DELAYS, MODES, Photos, load_weather, search_places
from .sun import PLACES, sun_times, window_sun
from .sysinfo import COOL, HOT, System, cable_out, clean, read_radio
from .store import clean_facing, clean_time, label, new_blind, parse_import
from .wifi import REPEATER_PORT, RepeaterGone, WifiError

START_GAP = 0.4  # Sekunden zwischen zwei Motorstarts
RETRY = (1, 3)   # Sekunden bis zum naechsten Versuch, wenn ein Shelly beim Fahrbefehl kurz nicht antwortet
CLOCK = r"([01]\d|2[0-3]):[0-5]\d"
ACTIONS = {"open", "close", "stop"}
SYNC_FLAG = "/run/systemd/timesync/synchronized"


def own_address():
    """Unter welchem Namen und welcher Adresse das Handy im Heimnetz die App findet."""
    ip = ""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # sendet nichts, waehlt nur die Verbindung nach aussen
            ip = s.getsockname()[0]
    except OSError:
        pass  # keine Verbindung ins Heimnetz
    return socket.gethostname().split(".")[0] + ".local", ip


def clean_touch(t):
    """Korrektur des Touchscreens (affin, Anteile der Bildschirmgroesse); nur in glaubhaften Grenzen."""
    if not isinstance(t, list) or len(t) != 6 or not all(type(v) in (int, float) and math.isfinite(v) for v in t):
        return None
    a, b, c, d, e, f = t
    good = abs(a - 1) < .5 and abs(e - 1) < .5 and max(abs(b), abs(d)) < .2 and max(abs(c), abs(f)) < .4
    return [round(v, 5) for v in t] if good else None


def clean_settings(d):
    """Einstellungen aus einem Backup; Unbekanntes und Ungueltiges faellt auf die Vorgabe zurueck."""
    out = {"location": None, "auto_update": d.get("auto_update") is not False and not d.get("update_once"), "repeater": False, "muted": [],
           "screen": {"mode": "both", "after": 5, "rotate": None, "touch": None}}
    try:
        loc = d["location"]
        lat, lon = float(loc["lat"]), float(loc["lon"])
        if -66 <= lat <= 66 and -180 <= lon <= 180:
            out["location"] = {"name": str(loc["name"])[:60], "lat": lat, "lon": lon}
    except (KeyError, TypeError, ValueError):
        pass
    screen = d.get("screen")
    if isinstance(screen, dict) and screen.get("mode") in MODES and screen.get("after") in DELAYS:
        rotate = screen.get("rotate")
        out["screen"] = {"mode": screen["mode"], "after": screen["after"], "rotate": rotate if rotate in ROTATIONS else None,
                         "touch": clean_touch(screen.get("touch"))}
    return out


MOVING = ("opening", "closing")
ROTATIONS = (None, 0, 90, 180, 270)  # None: wie in blindcontrol.txt
MEASURE_MAX = 120  # Sekunden


GUARD = 1.25      # Klemmschutz: so viel mehr als beim Messen darf der Motor ziehen
GUARD_MIN = 10    # Watt; darunter hat der Shelly beim Messen keinen laufenden Motor gesehen


def guard(b):
    """Ab so viel Watt klemmt der Motor. None, solange nicht beide Richtungen gemessen sind."""
    p = b.get("power") or {}
    return round(max(p.values()) * GUARD) if p.get("open") and p.get("close") else None


def manual(b):
    """Motor ohne Endschalter, bewusst so gewaehlt: Nur dann rechnet BlindControl die Position selbst.
    Rolllaeden von frueher haben das Feld nicht und laufen weiter wie bisher, bis sie eingemessen sind."""
    return b.get("manual", True)


class Runtime:
    """Fluechtiger Zustand eines Rollladens."""

    def __init__(self, pos):
        self.online = None
        self.state = "stopped"
        self.profile = None
        self.seq = 0            # zaehlt Befehle, damit ein wartender Start keinen neueren uebergeht
        self.calibrated = False
        self.pos = pos          # 0 = zu, 100 = offen, None = unbekannt
        self.moved_at = None    # Zeitpunkt der letzten Positionsberechnung
        self.stop_at = None     # vorgegebenes Fahrtende, wenn wir eine Dauer mitgegeben haben
        self.travel = 0         # gefahrener Weg in %, solange die Position unbekannt ist
        self.error = ""
        self.jam = False        # der Shelly hat angehalten, weil der Motor klemmt
        self.peak = 0           # hoechste Leistung waehrend der Zeitmessung in Watt
        self.measure = None     # laufende Zeitmessung: (Richtung, Start, Ende oder None)
        self.lock = asyncio.Lock()


class Manager:
    def __init__(self, settings, store, wifi):
        self.s, self.store, self.wifi = settings, store, wifi
        hotspot = store.load_hotspot()
        # Frueher bekam eine neue Installation ein Zufallspasswort. Solange kein Shelly es kennt, gilt das Auslieferpasswort.
        if hotspot.get("quelle") == "zufall" and not any(b["mac"] for b in store.blinds):
            store.save_hotspot(STANDARD, "standard")
            hotspot = store.load_hotspot()
        settings.hotspot_password = hotspot.get("passwort", settings.hotspot_password)
        self.password_changed = hotspot.get("quelle") != "txt"
        self.rt = {}
        self.tasks = {}
        self.listeners = set()
        self.job = {"running": False, "kind": "", "text": "", "error": "", "results": []}
        self.job_task = None
        self.clock_set = False
        self.last_check = None
        self.net = {"lan": False, "radio": False, "wlan": False, "ssid": ""}
        self.session = None
        self.batch = 0
        self.fault_seen = {}  # ausgeblendete Stoerungen: wann zuletzt vorhanden, monoton
        self.update_running = None
        self.name = Name()
        self.repeater_seen = None  # letztes Lebenszeichen, monoton
        self.radio, self.radio_at, self.radio_task = "", None, None  # Hotspot eines Repeaters, der ihn nicht selbst meldet
        self.started = time.monotonic()
        self.system = System(__version__, os.path.dirname(store.path))
        self.main_info, self.repeater_info = self.system.read(), None
        self.photos = Photos(os.path.dirname(store.path))
        self._package, self.touch_log = None, []
        self.ssh_pid = "/run/sshd.pid"
        self.usb_dir = os.path.join(os.path.dirname(store.path), "usb")
        self.usb_lock = asyncio.Lock()
        self.weather = None
        self.weather_try = 0
        self.calendars = cal.clean_subs(store.load_calendars())
        self.cal_data = {}  # je Abo {"entries", "error", "next": monoton}
        self.cal_rev = int(time.time())    # zaehlt Aenderungen, die Anzeige holt die Termine dann neu
        self.cal_lock = asyncio.Lock()
        self.sched_task = None
        self.move_wait = 90  # Sekunden fuer den Wechsel an den Hotspot

    async def start(self):
        self.session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=100, force_close=True))
        # Shellys gibt es nur hinter dem Repeater. Mit der Adresse des LAN-Kabels als Absender erreicht der Main-Pi nie
        # ein fremdes Geraet im Heimnetz, auch wenn es dieselbe IP hat und der Repeater gerade fehlt.
        self.shelly_session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(
            limit=100, force_close=True, local_addr=(self.s.lan_ip, 0) if self.s.lan_ip else None))
        for b in self.store.blinds:
            self._watch(b)
        await self._restore_file()
        self._import_file()
        self.sched_task = asyncio.create_task(self._schedule_loop())
        self.net_task = asyncio.create_task(self._net_loop())
        self.weather_task = asyncio.create_task(self._weather_loop())
        self.cal_task = asyncio.create_task(self._cal_loop())
        self.system_task = asyncio.create_task(self._system_loop())
        if os.path.exists(self.usb_dir + "/freischalten"):
            self.start_job("usb", self.job_usb_start_result)

    def _import_file(self):
        """Liste von der Boot-Partition, nur solange noch nichts angelegt ist."""
        if self.store.blinds or not self.s.import_file or not os.path.exists(self.s.import_file):
            return
        try:
            with open(self.s.import_file, encoding="utf-8-sig") as f:
                print(f"Import: {self.import_list(json.load(f))}", flush=True)
        except (OSError, ValueError) as e:
            print(f"Import fehlgeschlagen: {e}", flush=True)

    async def stop(self):
        tasks = [*self.tasks.values(), self.sched_task, self.net_task, self.weather_task, self.cal_task, self.system_task]
        if self.radio_task:
            tasks.append(self.radio_task)
        if self.job_task and not self.job_task.done():
            tasks.append(self.job_task)  # stellt im finally den Hotspot wieder her
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.name.close()
        await self.session.close()
        await self.shelly_session.close()

    # ---------- Zustand ----------
    def _watch(self, b):
        self.rt[b["id"]] = Runtime(b.get("pos"))
        self.tasks[b["id"]] = asyncio.create_task(self._poll_loop(b))

    def shelly(self, ip):
        return Shelly(self.shelly_session, ip)

    def get(self, bid):
        for b in self.store.blinds:
            if b["id"] == bid:
                return b
        raise KeyError("Rollladen nicht gefunden")

    def clock_ok(self):
        return self.s.clock_trusted or self.clock_set or os.path.exists(SYNC_FLAG)

    def snapshot(self):
        blinds, now = [], datetime.now()
        for b in self.store.blinds:
            r = self.rt[b["id"]]
            blinds.append({k: b[k] for k in ("id", "name", "ip", "mac", "up", "down")} | {
                "facing": b.get("facing"), "sun": self._sun_today(b, now),
                "pos": None if r.pos is None else round(r.pos), "state": r.state,
                "online": r.online, "profile": r.profile, "calibrated": r.calibrated,
                "manual": manual(b), "error": r.error, "jam": r.jam, "guard": None if r.calibrated else guard(b)})
        return {"next": self.next_run(now), "sun": self.sun_info(now),
                "repeater": self.repeater(), "system": {"main": self.main_info, "repeater": self.repeater_info},
                "screen": self.store.settings["screen"], "photos": self.photos.names(), "weather": self.weather,
                "calendar": {"rev": self.cal_rev, "list": [{"id": c["id"], "name": c["name"], **self._cal_state(c)} for c in self.calendars]},
                "today": [self._today(sc, now) for sc in self.store.schedules], "location": self.store.settings["location"],
                "muted": self.store.settings["muted"], "ssh": os.path.exists(self.ssh_pid),
                "auto_update": self.store.settings["auto_update"] and not self.store.settings.get("update_once"), "update": self.update_info(), "net": self.net,
                "password_changed": self.password_changed, "blinds": blinds, "schedules": self.store.schedules, "job": self.job,
                "clock": {"now": time.time(), "text": datetime.now().strftime("%H:%M"),
                          "date": datetime.now().strftime("%Y-%m-%d"), "ok": self.clock_ok()}}

    def notify(self):
        for ev in self.listeners:
            ev.set()

    async def _poll_loop(self, b):
        r = self.rt[b["id"]]
        while True:
            before = (r.online, r.state, r.pos, r.profile, r.calibrated, r.error, r.jam)
            try:
                async with r.lock:
                    await self._poll(b, r)
            except ShellyError as e:
                r.online, r.state, r.moved_at, r.error = False, "stopped", None, str(e)
            except Exception as e:  # ein Geraet darf die Ueberwachung nie beenden
                r.error = f"Unerwartete Antwort: {e}"
                print(f"{b['name']} ({b['ip']}): {e!r}", flush=True)
            if before != (r.online, r.state, r.pos, r.profile, r.calibrated, r.error, r.jam):
                self.notify()
            await asyncio.sleep(5 if r.online is False else 0.7 if r.state in ("opening", "closing") else 2)

    async def _poll(self, b, r):
        sh = self.shelly(b["ip"])
        if not r.online or r.profile != "cover" or b.get("convert"):  # auch eine unterbrochene Umstellung zu Ende bringen
            d = await sh.info()
            if b["mac"] and d["mac"] != b["mac"]:
                raise ShellyError("Unter dieser IP antwortet ein anderer Shelly")
            r.profile = d.get("profile")
            if not b["mac"]:
                b["mac"] = d["mac"]
                self.store.save()
            await self._ensure_cover(b, r)
        try:
            st = await sh.rpc("Cover.GetStatus", {"id": 0})
        except ShellyGone:
            r.profile = None  # Profil beim naechsten Mal neu pruefen
            raise
        except ShellyError:  # antwortet, kennt aber keinen Rollladen mehr: jemand hat ihn auf Schalter gestellt
            await self._ensure_cover(b, r, fresh=True)
            st = await sh.rpc("Cover.GetStatus", {"id": 0})
        r.online, r.error = True, ""
        self._apply(b, r, st)
        if r.measure and r.state in MOVING and time.monotonic() - r.measure[1] > 1:  # ohne Anlaufstrom
            r.peak = max(r.peak, st.get("apower") or 0)
        if r.measure and r.state not in MOVING and not r.measure[2]:
            r.measure = (*r.measure[:2], time.monotonic())
        if b.get("sync") and r.state not in (*MOVING, "calibrating"):  # Fahrzeiten noch nicht ans Geraet uebertragen
            want = lambda: (b["up"], b["down"], guard(b), b.get("buttons"))
            sent = want()
            if not r.calibrated:
                await sh.set_times(b["up"], b["down"])
                if guard(b):
                    await sh.set_guard(True, guard(b))
            if b.get("buttons"):
                await sh.set_buttons(**b["buttons"])
            if want() == sent:  # sonst wurde waehrenddessen etwas geaendert: naechstes Mal noch einmal
                b["sync"] = False
                self.store.save()

    async def _ensure_cover(self, b, r, fresh=False):
        """Vor jeder Bedienung: Nur im Rollladen-Modus verriegelt der Shelly beide Richtungen."""
        if r.profile == "cover" and not b.get("convert") and not fresh:
            return
        sh = self.shelly(b["ip"])
        d = await sh.info()
        if b["mac"] and d["mac"] != b["mac"]:  # nie ein fremdes Geraet umstellen oder fahren
            raise ShellyError("Unter dieser IP antwortet ein anderer Shelly")
        r.profile = d.get("profile")
        if r.profile != "cover" or b.get("convert"):
            b["convert"] = True  # bleibt gemerkt, falls die Umstellung unterbrochen wird
            self.store.save()
            r.online, r.state, r.error = True, "stopped", ""
            self.notify()
            print(f"{b['name']} ({b['ip']}): stelle auf Rollladen-Modus um", flush=True)
            await sh.make_cover(b["up"], b["down"], setup=True)
            r.profile = "cover"
            b.pop("convert")
            b["sync"] = True  # auch der Klemmschutz muss wieder ins Geraet
            self.store.save()

    def _apply(self, b, r, st):
        now = time.monotonic()
        old, new = r.state, st.get("state", "stopped")
        r.calibrated = bool(st.get("pos_control"))
        r.jam = "obstruction" in (st.get("errors") or ())  # bleibt bis zur naechsten Fahrt
        if r.calibrated:  # immer genau das, was der Shelly sagt, auch wenn er es gerade nicht weiss
            r.pos = None if st.get("current_pos") is None else float(st["current_pos"])
        elif not manual(b):
            r.pos = {"open": 100.0, "closed": 0.0}.get(new)
        else:
            # Nicht kalibriert: Position aus der Fahrzeit schaetzen
            if old in ("opening", "closing") and r.moved_at is not None:
                until = min(now, r.stop_at) if r.stop_at else now
                pct = max(0, until - r.moved_at) * 100 / (b["up"] if old == "opening" else b["down"])
                if r.pos is None:
                    # Start unbekannt: Position steht erst nach einer vollen Fahrt fest
                    r.travel = r.travel + pct
                    if r.travel >= 100:
                        r.pos = 100.0 if old == "opening" else 0.0
                else:
                    r.pos = min(100.0, max(0.0, r.pos + (pct if old == "opening" else -pct)))
            if new != old:
                r.travel = 0
                r.stop_at = None
            if new == "open":
                r.pos = 100.0
            elif new == "closed":
                r.pos = 0.0
        r.moved_at = now if new in ("opening", "closing") else None
        r.state = new
        pos = None if r.pos is None else round(r.pos)
        if new not in MOVING and new != "calibrating" and b.get("pos") != pos:
            b["pos"] = pos
            self.store.save()

    # ---------- Fahren ----------
    async def _command(self, b, method, params=None):
        """Ein kurzer Aussetzer soll keinen Rollladen stehen lassen. Ein neuerer Befehl hat immer Vorrang."""
        r = self.rt[b["id"]]
        r.seq += 1
        seq = r.seq
        # Mit Dauer nicht wiederholen: Kam der Befehl doch an, liefe der Motor doppelt so lang
        waits = RETRY if r.online and "duration" not in (params or {}) else ()
        for wait in (*waits, None):
            try:
                return await self._send(b, r, seq, method, params)
            except ShellyGone:
                if wait is None:
                    raise
            await asyncio.sleep(wait)  # ohne Sperre, damit ein Stopp sofort durchkommt
            if seq != r.seq or self.rt.get(b["id"]) is not r:
                return

    async def _send(self, b, r, seq, method, params):
        async with r.lock:
            r.measure = None
            b.pop("shade", None)
            sh = self.shelly(b["ip"])
            if method == "Cover.Stop":  # sofort, ohne vorher zu fragen
                try:
                    await sh.rpc(method, {"id": 0})
                except ShellyGone:
                    raise
                except ShellyError:  # kein Rollladen-Modus: Umstellen schaltet zuerst beide Ausgaenge ab
                    await self._ensure_cover(b, r, fresh=True)
            else:
                # Nie auf den zuletzt gemeldeten Modus verlassen: Der Shelly koennte gerade zurueckgesetzt worden sein
                await self._ensure_cover(b, r, fresh=True)
                if seq != r.seq:  # waehrend des Umstellens kam ein neuerer Befehl, etwa Stopp
                    return
                await sh.rpc(method, {"id": 0} | (params or {}))
            try:
                self._apply(b, r, await sh.rpc("Cover.GetStatus", {"id": 0}))
                secs = (params or {}).get("duration")
                r.stop_at = time.monotonic() + secs if secs else None
                r.online, r.error, r.profile = True, "", "cover"
            except ShellyError:
                pass  # Befehl ist angekommen, der Zustand folgt mit der naechsten Abfrage
        self.notify()

    async def move(self, bid, action):
        if action not in ACTIONS:
            raise ValueError("Unbekannter Befehl")
        await self._command(self.get(bid), f"Cover.{action.capitalize()}")

    async def nudge(self, bid, direction, seconds=1.5):
        """Kurz fahren, um das Fenster zu erkennen. Der Shelly stoppt selbst."""
        await self._command(self.get(bid), "Cover.Open" if direction == "open" else "Cover.Close", {"duration": seconds})

    async def measure(self, bid, direction, learn=True):
        """Faehrt fuer die Zeitmessung bis zum Anschlag, unabhaengig von der bisherigen Fahrzeit."""
        if direction not in ("open", "close"):
            raise ValueError("Unbekannte Richtung")
        b = self.get(bid)
        r = self.rt[bid]
        r.seq += 1
        seq = r.seq
        async with r.lock:
            await self._ensure_cover(b, r, fresh=True)
            if seq != r.seq:
                raise ValueError("Durch einen neueren Befehl abgebrochen")
            if r.calibrated:
                raise ValueError("Dieser Rollladen ist bereits eingemessen")
            sh = self.shelly(b["ip"])
            b["sync"] = True  # die echten Zeiten kommen danach wieder ins Geraet, auch nach einem Stromausfall
            self.store.save()
            await sh.rpc("Cover.Stop", {"id": 0})
            await sh.set_times(MEASURE_MAX / 1.1, MEASURE_MAX / 1.1)
            if learn:  # eine alte Grenze darf die neue Messung nicht anhalten
                await sh.set_guard(False)
            r.peak = 0
            await sh.rpc(f"Cover.{direction.capitalize()}", {"id": 0})
            r.measure = (direction, time.monotonic(), None)
            self._apply(b, r, await sh.rpc("Cover.GetStatus", {"id": 0}))
        self.notify()

    async def home(self, bid):
        """Ausgangsposition: ganz auf bis zum Anschlag, auch wenn die Fahrzeiten noch nicht stimmen. Stellt nie um."""
        b, r = self.get(bid), self.rt[bid]
        if not r.online:
            raise ShellyError("nicht erreichbar")
        if r.profile != "cover" or b.get("convert"):
            raise ValueError("noch nicht als Rollladen eingerichtet")
        if r.calibrated:
            return await self.move(bid, "open")
        await self.measure(bid, "open", learn=False)
        r.measure = None

    async def measured(self, bid):
        """Rollladen ist am Anschlag: anhalten und Sekunden zurueckgeben."""
        r = self.rt[self.get(bid)["id"]]
        now, m = time.monotonic(), r.measure
        if not m or (m[2] or now) - m[1] > MEASURE_MAX - 5:
            r.measure = None
            raise ValueError("Die Fahrt wurde vorzeitig beendet. Bitte noch einmal messen")
        if r.peak >= GUARD_MIN:
            b = self.get(bid)
            b["power"], b["sync"] = (b.get("power") or {}) | {m[0]: round(r.peak, 1)}, True
        self.get(bid)["manual"] = True
        await self._command(self.get(bid), "Cover.Stop")
        r.pos = 100.0 if m[0] == "open" else 0.0
        self.get(bid)["pos"] = round(r.pos)
        self.store.save()
        self.notify()
        return round((m[2] or now) - m[1], 1)

    async def move_to(self, bid, pos):
        pos = int(pos)
        if not 0 <= pos <= 100:
            raise ValueError("Position muss zwischen 0 und 100 liegen")
        b = self.get(bid)
        r = self.rt[bid]
        if pos in (0, 100):
            return await self.move(bid, "open" if pos else "close")
        if r.calibrated:
            return await self._command(b, "Cover.GoToPosition", {"pos": pos})
        if not manual(b):
            raise ValueError("Bitte zuerst einmessen")
        if r.state in ("opening", "closing"):
            await self.move(bid, "stop")
        if r.pos is None:
            raise ValueError("Position noch unbekannt – bitte einmal ganz öffnen oder schließen")
        diff = pos - r.pos
        secs = abs(diff) / 100 * (b["up"] if diff > 0 else b["down"])
        if secs < 0.3:
            return
        await self._command(b, "Cover.Open" if diff > 0 else "Cover.Close", {"duration": round(secs, 1)})

    async def for_many(self, ids, func, *args):
        """Alle gleichzeitig; ein ausgefallenes Geraet haelt die anderen nicht auf."""
        return await self.for_many_calls(ids, [func(i, *args) for i in ids])

    async def for_many_calls(self, ids, calls):
        res = await asyncio.gather(*calls, return_exceptions=True)
        failed = []
        for i, e in zip(ids, res):
            if isinstance(e, Exception):
                try:
                    failed.append(f"{label(self.get(i))}: {e}")
                except KeyError:
                    pass
        return failed

    async def drive_many(self, ids, func, *args):
        """Startet die Motoren versetzt (Anlaufstrom). Jeder neue Sammelbefehl bricht wartende Starts ab."""
        self.batch += 1
        batch = self.batch

        seq = {i: self.rt[i].seq for i in ids}

        async def later(bid, n):
            await asyncio.sleep(n * START_GAP)
            if batch == self.batch and bid in self.rt and seq[bid] == self.rt[bid].seq:
                await func(bid, *args)
        return await self.for_many_calls(ids, [later(bid, n) for n, bid in enumerate(ids)])

    # ---------- Verwalten ----------
    async def adopt(self, name, ip, up=None, down=None):
        """Erst auf Rollladen umstellen, dann anlegen: Vorher gibt es in der App nichts, womit man ihn fahren koennte."""
        ip = self.check_new(ip)
        d = await self.shelly(ip).make_cover(clean_time(up), clean_time(down), setup=True)
        return self.add(name, ip, up, down, d["mac"])

    def check_new(self, ip, mac=""):
        ip = self.s.check_ip(ip)
        if ip in (self.s.hotspot_ip, self.net.get("ip")):
            raise ValueError(f"{ip} gehört dem {'Repeater' if ip == self.s.hotspot_ip else 'Main-Pi'}. Bitte dem Shelly eine andere Adresse geben")
        for b in self.store.blinds:
            if b["ip"] == ip or (mac and b["mac"] == mac):
                raise ValueError(f"{ip} ist bereits als „{label(b)}“ angelegt")
        return ip

    def add(self, name, ip, up=None, down=None, mac=""):
        ip = self.check_new(ip, mac)
        b = new_blind(name or f"Rollladen {ip.split('.')[-1]}", ip, up, down, mac)
        self.store.blinds.append(b)
        self.store.save()
        self._watch(b)
        self.notify()
        return b

    async def edit(self, bid, data):
        b = self.get(bid)
        if "name" in data:
            name = str(data["name"]).strip()[:40]
            if not name:
                raise ValueError("Der Name darf nicht leer sein")
            b["name"] = name
        up, down = clean_time(data.get("up"), b["up"]), clean_time(data.get("down"), b["down"])
        changed = (up, down) != (b["up"], b["down"])
        if "facing" in data:
            b["facing"] = clean_facing(data["facing"])
        b["up"], b["down"] = up, down
        if changed and not self.rt[bid].calibrated:  # Zeiten von Hand
            b["manual"] = True
        b["sync"] = b.get("sync") or changed  # die naechste Abfrage uebertraegt sie
        self.store.save()
        self.notify()

    async def set_times(self, ids, up, down):
        """Dieselben Fahrzeiten fuer mehrere Rolllaeden."""
        blinds = [self.get(i) for i in ids]
        if not blinds:
            raise ValueError("Bitte mindestens einen Rollladen wählen")
        up, down = clean_time(up, None), clean_time(down, None)
        if not up or not down:
            raise ValueError("Bitte beide Fahrzeiten angeben")
        for b in blinds:
            if not self.rt[b["id"]].calibrated:
                b["manual"] = True
            await self.edit(b["id"], {"up": up, "down": down})

    async def remove(self, bid):
        b = self.get(bid)
        self.store.blinds.remove(b)
        for s in self.store.schedules:
            if bid in s["blinds"]:
                s["blinds"].remove(bid)
        # Zeitplaene, die nur diesen Rollladen hatten, duerfen nicht zu "alle" werden
        self.store.schedules = [s for s in self.store.schedules if s["all"] or s["blinds"]]
        self.store.save()
        t = self.tasks.pop(bid)
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
        self.rt.pop(bid)
        self.notify()

    async def invert(self, bid):
        b = self.get(bid)
        sh = self.shelly(b["ip"])
        async with self.rt[bid].lock:
            await self._ensure_cover(b, self.rt[bid])
            cfg = await sh.rpc("Cover.GetConfig", {"id": 0})
            await sh.rpc("Cover.Stop", {"id": 0})
            res = await sh.rpc("Cover.SetConfig", {"id": 0, "config": {
                "invert_directions": not cfg.get("invert_directions", False)}})
            if res.get("restart_required"):
                await sh.rpc("Shelly.Reboot")
        self.rt[bid].pos = b["pos"] = None
        self.store.save()
        self.notify()

    async def buttons(self, bid):
        b = self.get(bid)
        if self.rt[bid].profile != "cover":
            raise ValueError("Noch nicht als Rollladen eingerichtet")
        return await self.shelly(b["ip"]).buttons()

    async def set_buttons(self, bid, kind, swap):
        """Art der Wandtaster. Bleibt gemerkt und kommt nach einem Werksreset wieder in den Shelly."""
        if kind not in BUTTONS or not isinstance(swap, bool):
            raise ValueError("Unbekannte Tasterart")
        b, r = self.get(bid), self.rt[bid]
        async with r.lock:
            await self._ensure_cover(b, r, fresh=True)
            sh = self.shelly(b["ip"])
            if (await sh.rpc("Cover.GetStatus", {"id": 0})).get("state") in (*MOVING, "calibrating"):
                raise ValueError("Bitte warten, bis der Rollladen steht")
            old, sync = b.get("buttons"), b.get("sync")
            b["buttons"], b["sync"] = {"kind": kind, "swap": swap}, True
            self.store.save()  # reisst die Verbindung mittendrin ab, holt die naechste Abfrage es nach
            try:
                await sh.set_buttons(kind, swap)
            except ShellyError:
                await sh.info()  # antwortet er noch, hat er abgelehnt: nicht immer wieder versuchen
                b["buttons"], b["sync"] = old, sync
                self.store.save()
                raise
            b["sync"] = sync
            self.store.save()

    def import_list(self, data):
        added, skipped = 0, []
        for it in parse_import(data):
            try:
                self.add(it["name"], it["ip"], it["up"], it["down"], it["mac"])
                added += 1
            except ValueError as e:
                skipped.append(str(e))
        return {"added": added, "skipped": skipped}

    # ---------- Backup ----------
    def backup(self, path):
        write_backup(path, self.store, self.photos)

    async def _restore_file(self):
        """Vom Installer abgelegtes Backup beim ersten Start uebernehmen."""
        path = os.path.join(os.path.dirname(self.store.path), "restore.zip")
        if not os.path.exists(path):
            return
        try:
            await self.restore(path)
            print("Backup übernommen", flush=True)
            os.remove(path)
        except (ValueError, OSError) as e:
            print(f"Backup nicht übernommen: {e}", flush=True)
            os.replace(path, path + ".fehler")

    async def restore(self, path):
        """Ersetzt alles durch das Backup. Ist es unbrauchbar, bleibt der bisherige Stand unveraendert."""
        new = read_backup(path)
        for b in new["blinds"]:
            b["ip"] = self.s.check_ip(b["ip"])
        old = self.store.blinds, self.store.schedules, self.store.settings
        self.store.blinds = new["blinds"]
        self.store.settings = clean_settings(new["settings"])
        try:
            self.set_schedules(new["schedules"])
        except (ValueError, TypeError, AttributeError) as e:
            self.store.blinds, self.store.schedules, self.store.settings = old
            self.store.save()
            raise ValueError(f"Die Zeitpläne im Backup sind ungültig: {e}")
        self.batch += 1
        tasks = list(self.tasks.values())
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks.clear()
        self.rt.clear()
        for b in self.store.blinds:
            self._watch(b)
        restore_photos(path, new["photos"], self.photos)
        self.weather, self.weather_try = None, 0
        if new["calendars"] is not None:
            self._set_calendars(new["calendars"])
            self.cal_data.clear()
        self.notify()
        return new["hotspot"]

    async def _usb(self, order):
        async with self.usb_lock:
            await self._usb_order(order)

    async def _usb_order(self, order):
        """bc-usb.service (root) haengt den Stick ein, kopiert und schreibt das Ergebnis."""
        d = self.usb_dir
        for name in ("ergebnis", "auftrag"):
            if os.path.exists(f"{d}/{name}"):
                os.remove(f"{d}/{name}")
        with open(os.open(f"{d}/auftrag.neu", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            f.write(order)
        os.replace(f"{d}/auftrag.neu", f"{d}/auftrag")
        for _ in range(900):
            if os.path.exists(f"{d}/ergebnis"):
                with open(f"{d}/ergebnis", encoding="utf-8") as f:
                    error = f.read().strip()
                if error:
                    raise ValueError(error)
                return
            await asyncio.sleep(0.2)
        raise ValueError("Der USB-Stick antwortet nicht")

    async def job_usb_save(self):
        self.say("Speichere das Backup auf den USB-Stick …")
        os.makedirs(self.usb_dir, exist_ok=True)
        path = self.usb_dir + "/backup.zip"
        try:
            await asyncio.to_thread(self.backup, path)
            await self._usb("save")
        finally:
            if os.path.exists(path):
                os.remove(path)
        self.say("Backup gespeichert. Du kannst den Stick jetzt abziehen")

    async def diagnose(self, order="diagnose"):
        """Protokolle beider Pis: auf den Stick ("report") oder als Datei zum Herunterladen."""
        os.makedirs(self.usb_dir, exist_ok=True)
        path = self.usb_dir + "/zustand.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in self.snapshot().items() if k not in ("location", "weather", "sun", "calendar")} |
                      {"touch": self.touch_log}, f, indent=1, default=str)
        try:
            await self._usb(order)
        finally:
            os.remove(path)
        return self.usb_dir + "/diagnose.zip"

    async def set_ssh(self, on):
        """Fernzugriff fuer die Fehlersuche, jedes Mal mit neuem Passwort. Nach einem Neustart ist er wieder aus."""
        if self.job["running"]:
            raise ValueError("Bitte warten, bis der laufende Vorgang fertig ist")
        os.makedirs(self.usb_dir, exist_ok=True)
        chars = "abcdefghijkmnpqrstuvwxyz23456789"  # ohne leicht Verwechselbares
        password = "-".join("".join(secrets.choice(chars) for _ in range(4)) for _ in range(3)) if on else ""
        await self._usb(f"ssh {password}".strip())
        self.notify()
        return password

    async def job_usb_report(self):
        self.say("Sammle die Diagnose von beiden Pis und schreibe sie auf den USB-Stick …")
        await self.diagnose("report")
        self.say("Diagnose gespeichert. Du kannst den Stick jetzt abziehen")

    async def job_usb_start(self):
        """Schaltet beim 3B ohne Plus den Start vom USB-Stick frei. Wirksam wird das beim Neustart."""
        if any(r.state in MOVING for r in self.rt.values()):
            raise ValueError("Bitte warten, bis alle Rollläden stehen")
        os.makedirs(self.usb_dir, exist_ok=True)
        self.say("Prüfe diesen Pi …")
        if await self._usb_start():
            return self.say("Dieser Pi startet schon vom USB-Stick. Es ist nichts zu tun")
        await self._usb("usbstart")
        with open(self.usb_dir + "/freischalten", "w", encoding="utf-8") as f:
            f.flush()
            os.fsync(f.fileno())
        self.say("Der Pi startet gleich neu. Danach steht hier, ob es geklappt hat")
        await asyncio.sleep(4)
        await self._usb("neustart")

    async def _usb_start(self):
        try:
            await self._usb("usbstart?")
            return True
        except ValueError as e:
            if str(e) == "Unbekannter Auftrag":  # Karte von einem Image, das diesen Dienst noch fest eingebaut hatte
                raise ValueError("Diese SD-Karte ist zu alt dafür. Bitte zuerst mit dem aktuellen Image neu installieren") from None
            if str(e) != "gesperrt":
                raise
            return False

    async def job_usb_start_result(self):
        """Nach dem Neustart: Hat es geklappt?"""
        os.remove(self.usb_dir + "/freischalten")
        self.say("Prüfe die Freischaltung …")
        if not await self._usb_start():
            raise ValueError("Die Freischaltung hat nicht geklappt. Bitte noch einmal versuchen")
        self.say("Freigeschaltet. Dieser Pi startet jetzt auch vom USB-Stick")

    async def job_usb_restore(self):
        self.say("Lese das Backup vom USB-Stick …")
        os.makedirs(self.usb_dir, exist_ok=True)
        await self._usb("load")
        await self.job_restore(self.usb_dir + "/backup.zip")

    async def job_restore(self, path):
        try:
            self.say("Stelle das Backup wieder her …")
            online = any(r.online for r in self.rt.values())
            hotspot = await self.restore(path)
            password = str(hotspot.get("passwort") or "")
            text = f"Backup wiederhergestellt: {len(self.store.blinds)} Rollläden"
            if re.fullmatch(r"[!-~]{8,63}", password) and password != self.s.hotspot_password:
                if online:  # sonst verloeren die gerade verbundenen Shellys den Hotspot
                    text += ". Das Hotspot-Passwort bleibt, weil Shellys damit verbunden sind"
                else:
                    self.say("Starte den Hotspot mit dem Passwort aus dem Backup …")
                    try:
                        await self.wifi.set_password(password)
                    except RepeaterGone:  # er holt es sich beim naechsten Lebenszeichen
                        text += ". Der Repeater übernimmt das Hotspot-Passwort, sobald er verbunden ist"
                    self.store.save_hotspot(password)
                    self.s.hotspot_password, self.password_changed = password, True
            self.say(text)
        finally:
            if os.path.exists(path):
                os.remove(path)

    # ---------- Einrichtung (immer nur ein Vorgang gleichzeitig) ----------
    def start_job(self, kind, coro_func, *args):
        if self.job["running"]:
            raise ValueError("Es läuft bereits ein Vorgang")
        self.job = {"running": True, "kind": kind, "text": "", "error": "", "results": []}
        self.job_task = asyncio.create_task(self._run_job(coro_func, *args))
        self.notify()

    async def _run_job(self, coro_func, *args):
        try:
            await coro_func(*args)
        except (ShellyError, WifiError, ValueError, KeyError) as e:
            self.job["error"] = str(e.args[0]) if e.args else "Fehler"
        except Exception as e:
            print(f"Einrichtung: {e!r}", flush=True)
            self.job["error"] = f"Unerwarteter Fehler: {e}"
        finally:
            self.job["running"] = False
            self.notify()

    def say(self, text):
        self.job["text"] = self.job.get("step", "") + text
        self.notify()

    async def need_repeater(self):
        """Ohne Repeater findet keine Suche etwas. Das gleich sagen, statt "0 gefunden" zu melden."""
        if not self.s.repeater_ip:
            return
        if cable_out():
            raise RepeaterGone("Der Repeater ist nicht verbunden. Steckt das LAN-Kabel, und ist er eingeschaltet?")
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(self.s.repeater_ip, REPEATER_PORT), 4)
            w.close()
        except (OSError, asyncio.TimeoutError):
            raise RepeaterGone("Der Repeater antwortet nicht. Ist er eingeschaltet, und steckt das LAN-Kabel?") from None

    def no_radio(self):
        """Zusatz, wenn nichts gefunden wurde, weil der Repeater gar keinen Hotspot hat."""
        state = (self.repeater_info or {}).get("wlan")
        return f" Der Hotspot am Repeater läuft nicht: {state}" if self.s.repeater_ip and state and state != "In Ordnung" else ""

    async def job_scan(self):
        self.say("Suche Shellys im Netz …")
        await self.need_repeater()
        known = {b["ip"] for b in self.store.blinds}
        gate = asyncio.Semaphore(60)

        async def probe(ip):
            async with gate:
                try:
                    d = await self.shelly(ip).info(timeout=2.5)
                except ShellyError:
                    return
            self.job["results"].append({
                "ip": ip, "mac": d["mac"], "model": d.get("app", ""), "profile": d.get("profile"),
                "name": d.get("name") or "", "known": ip in known})
            self.job["results"].sort(key=lambda x: tuple(map(int, x["ip"].split("."))))
            self.notify()

        ips = [str(h) for n in self.s.scan_nets for h in n.hosts() if str(h) != self.s.hotspot_ip]
        await asyncio.gather(*(probe(ip) for ip in ips))
        n = len(self.job["results"])
        self.say(f"{n} Shelly{'s' if n != 1 else ''} gefunden" if n else
                 "Keine Shellys gefunden." + (self.no_radio() or f" Haben sie Strom, und sind sie mit {self.s.hotspot_ssid} verbunden?"))

    # Shellys, die im Heimnetz des Benutzers haengen. Dort sucht nur der Main-Pi: Ueber den Router erreicht er alle,
    # egal wo sie montiert sind, und der Hotspot am Repeater bleibt dabei an.
    def home_address(self):
        ip = self.s.sim_home or own_address()[1]
        if not ip or ip == self.s.lan_ip:
            raise ValueError("Der Main-Pi ist nicht im Heimnetz. Bitte zuerst unter Einstellungen, Internet verbinden")
        return ip

    def home_session(self, ip):
        """Mit der Adresse im Heimnetz als Absender geht nichts ueber das Kabel zum Repeater, auch bei gleichem Adressbereich."""
        return aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=100, force_close=True, local_addr=(ip, 0)))

    async def job_home_scan(self):
        self.say("Suche Shellys im Heimnetz …")
        me, gate, other = self.home_address(), asyncio.Semaphore(60), []
        macs = {b["mac"] for b in self.store.blinds if b["mac"]}
        async with self.home_session(me) as session:
            async def probe(ip):
                async with gate:
                    try:
                        d = await Shelly(session, ip).info(timeout=2.5)
                    except ShellyError:
                        return
                if d.get("profile") not in PROFILES:  # kann keinen Rollladen steuern
                    return other.append(ip)
                self.job["results"].append({"ip": ip, "mac": d["mac"], "model": d.get("app", ""), "profile": d["profile"],
                                            "name": d.get("name") or "", "known": d["mac"] in macs, "home": True})
                self.job["results"].sort(key=lambda x: tuple(map(int, x["ip"].split("."))))
                self.notify()
            net = ipaddress.ip_network(me + "/24", strict=False)
            await asyncio.gather(*(probe(str(h)) for h in net.hosts() if str(h) != me))
        n = len(self.job["results"])
        self.say((f"{n} Shelly{'s' if n != 1 else ''} im Heimnetz gefunden" if n else "Keine passenden Shellys im Heimnetz gefunden") +
                 (f". {len(other)} weitere können keinen Rollladen steuern" if other else ""))

    def home_wifi(self, cur):
        """Zugang zum Heimnetz, wenn der Shelly im selben WLAN haengt wie der Main-Pi. Sonst None."""
        try:
            with open(self.store.internet_path, encoding="utf-8") as f:
                d = json.load(f)
            if not cur.get("ssid") or d["ssid"] != cur["ssid"]:
                return None
            keep = {k: cur[k] for k in ("ssid", "ipv4mode", "ip", "netmask", "gw", "nameserver") if cur.get(k)}
            return {"ipv4mode": "dhcp"} | keep | {"pass": d["passwort"], "enable": True}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    async def job_home_move(self, ip, mac, name, others=()):
        """Holt einen Shelly aus dem Heimnetz an den Hotspot. Umgestellt wird zuerst, solange er noch sicher erreichbar ist.

        Ein schon angelegter kommt unter seiner bisherigen Adresse zurueck, sein Eintrag bleibt, wie er ist.
        """
        self.job["results"] = others = list(others)
        me = self.home_address()
        if ipaddress.ip_address(ip) not in ipaddress.ip_network(me + "/24", strict=False):
            raise ValueError(f"{ip} liegt nicht im Heimnetz")
        if not self.s.hotspot_password:
            raise ValueError("Das Hotspot-Passwort ist nicht bekannt")
        mine = next((b for b in self.store.blinds if b["mac"] == mac), None)
        self.say("Prüfe den Repeater …")
        await self.need_repeater()
        if self.no_radio():
            raise RepeaterGone("Nichts geändert." + self.no_radio())
        new_ip = mine["ip"] if mine else await self._free_ip()
        if mine:
            try:
                await self.shelly(new_ip).info(timeout=2.5)
            except ShellyError:
                pass
            else:
                raise ValueError(f"Unter {new_ip}, der Adresse von „{label(mine)}“, antwortet schon ein Gerät")
        async with self.home_session(me) as session:
            old = Shelly(session, ip)
            if (await old.info())["mac"] != mac:
                raise ShellyError("Unter dieser Adresse antwortet jetzt ein anderer Shelly. Bitte neu suchen")
            back = self.home_wifi(await old.wifi())
            self.say("Stelle auf Rollladen-Modus um …")
            await old.make_cover(setup=True)
            self.say(f"Schicke ihn zu {self.s.hotspot_ssid} …")
            sta = {"ssid": self.s.hotspot_ssid, "pass": self.s.hotspot_password, "enable": True, "ipv4mode": "static", "ip": new_ip,
                   "netmask": "255.255.255.0", "gw": self.s.hotspot_ip, "nameserver": self.s.hotspot_ip}
            await old.change_wifi(sta, back or {"enable": False})
            self.say("Warte, bis sich der Shelly am Hotspot anmeldet …")
            sh = self.shelly(new_ip)
            try:
                d = await sh.wait_ready(self.move_wait)
            except ShellyError:
                raise ShellyError(await self._back_home(old, mac, back)) from None
            if d["mac"] != mac:
                raise ShellyError("Unter der neuen Adresse antwortet ein anderer Shelly")
        if back:  # das Heimnetz wieder vergessen, sonst wechselt er spaeter von selbst zurueck
            await sh.change_wifi(sta, {"enable": False})
            await asyncio.sleep(2)
            await sh.wait_ready(60, profile="cover")
        if mine:
            mine["sync"] = bool(mine["up"] and mine["down"])  # die naechste Abfrage uebertraegt die Fahrzeiten
            self.store.save()
            self.notify()
        else:
            self.job["blind"] = self.add(name, new_ip, None, None, mac)["id"]
        self.job["results"] = [o for o in others if o.get("mac") != mac]
        self.say(f"„{label(mine)}“ ist wieder am Hotspot" if mine else "Fertig eingerichtet")

    async def _back_home(self, old, mac, back):
        text = f"Der Shelly erreicht {self.s.hotspot_ssid} nicht, vermutlich ist der Repeater zu weit weg."
        if back:
            self.say("Hole ihn ins Heimnetz zurück …")
            try:
                if (await old.wait_ready(self.move_wait))["mac"] == mac:
                    await old.change_wifi(back, {"enable": False})
                    return text + " Er ist wieder im Heimnetz und steht jetzt auf Rollladen-Modus"
            except ShellyError:
                pass
        return text + " Bitte den Shelly zurücksetzen und über „Neuer Shelly“ einrichten"

    async def job_many(self, items, found):
        """Mehrere gefundene Shellys nacheinander anlegen. Einer, der nicht will, haelt die anderen nicht auf."""
        self.job["results"], failed, done = list(found), [], 0
        for n, it in enumerate(items, 1):
            self.job["step"] = f"{n} von {len(items)}: "
            name = it.get("name") or ""
            try:
                if it.get("ssid"):
                    if it.get("secured"):
                        raise ValueError("hat ein eigenes Passwort, bitte einzeln einrichten")
                    await self.job_onboard(it["ssid"], "", name, None, None, self.job["results"])
                elif it.get("home"):
                    await self.job_home_move(it["ip"], it["mac"], name, self.job["results"])
                else:
                    self.say("Stelle auf Rollladen-Modus um …")
                    await self.adopt(name, it["ip"])
                done += 1
            except RepeaterGone as e:  # dann klappt es bei den uebrigen auch nicht
                failed.append(str(e))
                break
            except (ShellyError, WifiError, ValueError) as e:
                failed.append(f"{name or it.get('ssid') or it['ip']}: {e}")
        self.job.pop("blind", None)
        self.job["step"] = ""
        text = f"{done} von {len(items)} angelegt."
        if failed:
            raise ValueError(f"{text} {'. '.join(failed)}")
        self.say(text + " Jetzt unten bei jedem Namen, Himmelsrichtung und Fahrzeiten einstellen")

    async def job_wifi_scan(self):
        self.say("Suche neue Shellys (WLAN der vorhandenen ist kurz unterbrochen) …")
        await self.need_repeater()
        self.job["results"] = await self.wifi.scan()
        n = len(self.job["results"])
        self.say(f"{n} neue{'r' if n == 1 else ''} Shelly{'s' if n != 1 else ''} gefunden" if n else
                 "Keine neuen Shellys gefunden." + (self.no_radio() or " Ist das Gerät im Auslieferungszustand und in Reichweite?"))

    async def _free_ip(self):
        """Freie feste Adresse .21 bis .199: nicht angelegt und nicht benutzt.

        .2 bis .20 bleiben frei: Dort koennen noch Shellys aus der ersten Version auftauchen.
        """
        used = {b["ip"] for b in self.store.blinds} | {self.s.hotspot_ip, self.net.get("ip")}
        for h in self.s.shelly_net.hosts():
            ip = str(h)
            if ip in used or not 21 <= int(ip.split(".")[-1]) <= 199:
                continue
            try:
                await self.shelly(ip).info(timeout=1.5)
            except ShellyError:
                return ip
        raise ValueError("Keine freie IP-Adresse mehr")

    async def job_onboard(self, ssid, password, name, up, down, others=()):
        self.job["results"] = others = list(others)
        if not self.s.hotspot_password:
            raise ValueError("Das Hotspot-Passwort ist nicht bekannt")
        self.say("Suche freie Adresse …")
        ip = await self._free_ip()
        found, mine = {}, None

        async def configure(ap_ip):
            nonlocal ip, mine
            sh = self.shelly(ap_ip)
            self.say("Verbunden, übertrage WLAN-Daten …")
            found.update(await sh.wait_ready(20))
            # Schon angelegt und zurueckgesetzt: kommt unter seiner alten Adresse zurueck, der Eintrag bleibt
            mine = next((b for b in self.store.blinds if b["mac"] == found["mac"]), None)
            ip = mine["ip"] if mine else ip
            await sh.rpc("WiFi.SetConfig", {"config": {"sta": {
                "ssid": self.s.hotspot_ssid, "pass": self.s.hotspot_password, "enable": True,
                "ipv4mode": "static", "ip": ip, "netmask": "255.255.255.0",
                "gw": self.s.hotspot_ip, "nameserver": self.s.hotspot_ip}}}, timeout=10)

        self.say(f"Verbinde mit {ssid} …")
        await self.wifi.with_shelly_ap(ssid, password, configure)
        self.say("Warte, bis sich der Shelly am Hotspot anmeldet …")
        sh = self.shelly(ip)
        d = await sh.wait_ready(90)
        if found.get("mac") and d["mac"] != found["mac"]:
            raise ShellyError("Unter der neuen Adresse antwortet ein anderer Shelly")
        self.say("Stelle auf Rollladen-Modus um …")
        if mine:
            r = self.rt[mine["id"]]
            async with r.lock:
                mine["convert"] = True
                await self._ensure_cover(mine, r)
            self.notify()
        else:
            await sh.make_cover(clean_time(up), clean_time(down), setup=True)
            self.job["blind"] = self.add(name, ip, up, down, d["mac"])["id"]
        self.job["results"] = [o for o in others if o["ssid"] != ssid]
        self.say(f"„{label(mine)}“ ist wieder eingerichtet" if mine else "Fertig eingerichtet")

    async def job_password(self, new):
        """Erst alle Shellys, dann der Hotspot. Kommt einer nicht wieder, geht alles zurueck."""
        old = self.s.hotspot_password
        self.say("Suche alle Shellys am Hotspot …")
        gate = asyncio.Semaphore(60)

        async def probe(ip, timeout=3):
            async with gate:
                try:
                    return ip, (await self.shelly(ip).info(timeout=timeout))["mac"]
                except ShellyError:
                    return None

        ips = [str(h) for h in self.s.shelly_net.hosts() if str(h) != self.s.hotspot_ip]
        devices = dict(filter(None, await asyncio.gather(*(probe(i) for i in ips))))
        names = {b["ip"]: label(b) for b in self.store.blinds}
        for ip in names:  # im Andrang uebersehen? Bekannte noch einmal einzeln und geduldiger fragen
            if ip in ips and ip not in devices:
                devices.update(filter(None, [await probe(ip, 10)]))
        missing = [n for ip, n in names.items() if ip in ips and ip not in devices]
        if missing:
            raise ValueError("Nichts geändert. Nicht erreichbar: " + ", ".join(missing) +
                             ". Bitte einschalten oder zuerst löschen.")

        async def back(ip, seconds):
            d = await self.shelly(ip).wait_ready(seconds)
            if d["mac"] != devices[ip]:
                raise ShellyError("Anderer Shelly unter dieser Adresse")

        async def rollback(reason):
            self.say("Stelle das bisherige Passwort wieder her …")
            for ip in devices:  # wer schon erreichbar ist, bekommt das alte sofort zurueck
                try:
                    await self.shelly(ip).set_wifi(old, fallback=new)
                except ShellyError:
                    pass
            await self.wifi.set_password(old)
            res = await asyncio.gather(*(back(ip, 150) for ip in devices), return_exceptions=True)
            lost = [names.get(ip, ip) for ip, r in zip(devices, res) if isinstance(r, Exception)]
            for ip, r in zip(devices, res):
                if not isinstance(r, Exception):
                    try:
                        await self.shelly(ip).set_wifi(old)
                    except ShellyError:
                        pass
            text = f"Passwort nicht geändert ({reason}). Das bisherige gilt weiter."
            raise ValueError(text + (" Noch nicht zurück: " + ", ".join(lost) if lost else ""))

        try:
            for i, ip in enumerate(devices, 1):
                self.say(f"Übertrage neues Passwort ({i}/{len(devices)}) …")
                try:
                    await self.shelly(ip).set_wifi(new, fallback=old)
                except ShellyError as e:
                    await rollback(f"{names.get(ip, ip)}: {e}")
            self.say("Starte den Hotspot mit dem neuen Passwort …")
            try:
                await self.wifi.set_password(new)
            except WifiError as e:
                await rollback(str(e))
            self.say("Warte, bis alle Shellys wieder da sind …")
            res = await asyncio.gather(*(back(ip, 150) for ip in devices), return_exceptions=True)
            lost = [names.get(ip, ip) for ip, r in zip(devices, res) if isinstance(r, Exception)]
            if lost:
                await rollback("nicht wieder verbunden: " + ", ".join(lost))
        except asyncio.CancelledError:
            await self.wifi.set_password(old)  # Abbruch: die Shellys kennen noch beide Passwoerter
            raise
        self.store.save_hotspot(new)
        self.s.hotspot_password, self.password_changed = new, True
        left = []
        for ip in devices:  # altes Passwort auch aus den Shellys entfernen
            try:
                await self.shelly(ip).set_wifi(new)
            except ShellyError:
                left.append(names.get(ip, ip))
        self.say(f"Passwort geändert, {len(devices)} Shelly{'s' if len(devices) != 1 else ''} übernommen" +
                 (". Altes Passwort noch als Reserve gespeichert bei: " + ", ".join(left) if left else ""))

    async def job_calibrate(self, bid):
        b = self.get(bid)
        self.job["blind"] = bid
        sh = self.shelly(b["ip"])
        self.say(f"„{label(b)}“ fährt zum Einmessen auf und zu …")
        r = self.rt[bid]
        r.seq += 1
        seq = r.seq
        async with r.lock:
            await self._ensure_cover(b, r, fresh=True)
            if seq != r.seq:
                raise ShellyError("Durch einen neueren Befehl abgebrochen")
            await sh.rpc("Cover.Calibrate", {"id": 0})
        end = time.monotonic() + 400
        await asyncio.sleep(3)
        while time.monotonic() < end:
            try:
                st = await sh.rpc("Cover.GetStatus", {"id": 0})
            except ShellyError:
                await asyncio.sleep(2)
                continue
            if st.get("state") != "calibrating":
                if not st.get("pos_control"):
                    raise ShellyError("Einmessen fehlgeschlagen: " + (", ".join(st.get("errors", [])) or "Endlagen nicht erkannt") +
                                      ". Nichts im Weg? Dann hat der Motor vielleicht keine Endschalter")
                b["manual"] = False  # ab jetzt zaehlt nur der Shelly, auch nach einem Werksreset
                self._apply(b, self.rt[bid], st)
                self.store.save()
                await sh.set_guard(True)  # die Grenze hat der Shelly beim Einmessen selbst bestimmt
                return self.say("Eingemessen, die Position ist jetzt genau")
            await asyncio.sleep(1)
        raise ShellyError("Einmessen dauert zu lange")

    # ---------- Zeitplaene ----------
    def set_schedules(self, items):
        if not isinstance(items, list):
            raise ValueError("Ungültige Zeitpläne")
        out = []
        ids = {b["id"] for b in self.store.blinds}
        for it in items:
            when = it.get("when", "time")
            days = sorted({int(d) for d in it.get("days", []) if 0 <= int(d) <= 6})
            blinds = [i for i in it.get("blinds", []) if i in ids]
            everyone = bool(it.get("all"))
            t, limit, offset = str(it.get("time") or ""), it.get("limit") or None, int(it.get("offset") or 0)
            if when not in ("time", "sunrise", "sunset", "sun"):
                raise ValueError("Unbekannter Auslöser")
            if when == "time":
                limit, offset = None, 0
                if not re.fullmatch(CLOCK, t):
                    raise ValueError("Bitte eine Uhrzeit angeben")
            elif not self.store.settings["location"]:
                raise ValueError("Bitte zuerst unter Einstellungen den Standort wählen")
            elif not -180 <= offset <= 180 or (limit and not re.fullmatch(CLOCK, str(limit))):
                raise ValueError("Ungültige Zeitangabe")
            if not days:
                raise ValueError("Bitte mindestens einen Tag wählen")
            if not everyone and not blinds:
                raise ValueError("Bitte mindestens einen Rollladen wählen")
            pos = int(it.get("pos", 0))
            after = it.get("after") if when == "sun" else None
            if not 0 <= pos <= 100 or after is not None and not 0 <= int(after) <= 100:
                raise ValueError("Ungültige Position")
            if when == "sun":
                offset = 0
                if not any(b.get("facing") is not None and (everyone or b["id"] in blinds) for b in self.store.blinds):
                    raise ValueError("Bitte zuerst bei den Fenstern die Himmelsrichtung einstellen")
            out.append({"when": when, "time": t if when == "time" else "", "offset": offset, "limit": limit,
                        "days": days, "all": everyone, "blinds": [] if everyone else blinds,
                        "pos": pos, "after": None if after is None else int(after), "on": bool(it.get("on", True))})
        order = {"sunrise": "06:00", "sunset": "18:00", "sun": "12:00"}
        self.store.schedules = sorted(out, key=lambda s: s["time"] or order[s["when"]])
        self.store.save()
        self.notify()

    def set_clock(self, epoch):
        epoch = float(epoch)
        if not 1.7e9 < epoch < 4.1e9:
            raise ValueError("Ungültige Uhrzeit")
        if not self.s.sim:
            try:
                time.clock_settime(time.CLOCK_REALTIME, epoch)
            except PermissionError:
                raise ValueError("Uhr darf hier nicht gestellt werden")
        self.clock_set = True
        self.last_check = None
        self.notify()

    def fires_at(self, sch, day):
        """Zeitpunkt eines Zeitplans an einem Tag oder None."""
        if not sch["on"] or day.weekday() not in sch["days"]:
            return None
        midnight = datetime(day.year, day.month, day.day)

        def clock(text):
            return midnight.replace(hour=int(text[:2]), minute=int(text[3:]))
        when = sch.get("when", "time")
        if when == "time":
            return clock(sch["time"])
        loc = self.store.settings["location"]
        if not loc or when == "sun":
            return None
        t = sun_times(midnight.date(), loc["lat"], loc["lon"])[when == "sunset"]
        if t is None:
            return None
        t = (t + timedelta(minutes=sch["offset"])).replace(second=0, microsecond=0)
        if sch.get("limit"):  # Aufgang: frühestens, Untergang: spätestens
            t = (max if when == "sunrise" else min)(t, clock(sch["limit"]))
        return t

    def _sun_spans(self, b, day):
        loc = self.store.settings["location"]
        if not loc or b.get("facing") is None:
            return ()
        return window_sun(day.date() if isinstance(day, datetime) else day, loc["lat"], loc["lon"], b["facing"])

    def _sun_today(self, b, now):
        return [f"{x:%H:%M}–{y:%H:%M}" for x, y in self._sun_spans(b, now)]

    def events(self, sch, day):
        """Alle Fahrten eines Zeitplans an einem Tag: (Zeit, Art, Fenster, Position)."""
        ids = [b["id"] for b in self.store.blinds] if sch["all"] else list(sch["blinds"])
        if sch.get("when") != "sun":
            t = self.fires_at(sch, day)
            return [(t, "plan", ids, sch["pos"])] if t else []
        if not sch["on"] or day.weekday() not in sch["days"]:
            return []
        found = {}
        for b in self.store.blinds:
            if b["id"] not in ids:
                continue
            for start, end in self._sun_spans(b, day):
                if sch.get("limit"):  # nicht frueher als
                    start = max(start, start.replace(hour=int(sch["limit"][:2]), minute=int(sch["limit"][3:])))
                if start >= end:
                    continue
                found.setdefault((start, "sun", sch["pos"]), []).append(b["id"])
                if sch.get("after") is not None:
                    found.setdefault((end, "after", sch["after"]), []).append(b["id"])
        return [(t, kind, who, pos) for (t, kind, pos), who in found.items()]

    def _today(self, sch, now):
        times = [e[0] for e in self.events(sch | {"on": True, "days": range(7)}, now) if e[1] != "after"]
        return min(times).strftime("%H:%M") if times else ""

    def next_run(self, now):
        shaded = {b["id"] for b in self.store.blinds if "shade" in b}
        for add in range(8):
            best = min((e for sch in self.store.schedules for e in self.events(sch, now + timedelta(days=add))
                        if e[0] > now and (e[1] != "after" or shaded & set(e[2]))),
                       key=lambda e: e[0], default=None)
            if best:
                names = {b["id"]: label(b) for b in self.store.blinds}
                return {"time": best[0].strftime("%H:%M"), "day": best[0].strftime("%Y-%m-%d"), "in_days": add,
                        "pos": best[3], "who": "alle" if len(best[2]) == len(names) else
                        f"{len(best[2])} Rollläden" if len(best[2]) > 2 else
                        ", ".join(names.get(i, "?") for i in best[2])}
        return None

    def sun_info(self, now):
        loc = self.store.settings["location"] or {"lat": 48.21, "lon": 16.37}  # nur fuer die Darstellung
        rise, down = sun_times(now.date(), loc["lat"], loc["lon"])
        if not rise:
            return {"rise": "", "set": "", "sky": "day" if 3 < now.month < 10 else "night"}
        edge = timedelta(minutes=40)
        sky = ("dawn" if abs(now - rise) < edge else "dusk" if abs(now - down) < edge
               else "day" if rise < now < down else "night")
        return {"rise": rise.strftime("%H:%M"), "set": down.strftime("%H:%M"), "sky": sky}

    async def find_places(self, q):
        """Orte zur Suche: weltweit ueber das Internet, sonst aus der eingebauten Liste."""
        q = q.strip()[:60]
        own = [{"name": n, "lat": p[0], "lon": p[1], "info": ""} for n, p in sorted(PLACES.items()) if q.lower() in n.lower()]
        if len(q) < 2:
            return {"places": own, "online": None}
        try:
            return {"places": await search_places(self.session, self.s.places_url, q), "online": True}
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError, AttributeError) as e:
            print(f"Ortssuche: {e!r}", flush=True)
            return {"places": own, "online": False}

    def set_location(self, d):
        name = str(d.get("name") or "").strip()[:60]
        if name in PLACES and "lat" not in d:
            lat, lon = PLACES[name]
        else:
            lat, lon = float(d["lat"]), float(d["lon"])
            name = name or "Eigener Standort"
        if not (-66 <= lat <= 66 and -180 <= lon <= 180):
            raise ValueError("Ungültige Koordinaten")
        self.store.settings["location"] = {"name": name, "lat": lat, "lon": lon}
        self.weather, self.weather_try = None, 0
        self.store.save()
        self.notify()

    def update_now(self):
        """Einmal aktualisieren, auch wenn es sonst aus ist. Das Update-Programm laeuft alle fuenf Minuten und liest nur
        diese Einstellung, deshalb gilt sie so lange als eingeschaltet, bis es fertig ist."""
        s = self.store.settings
        if s["auto_update"]:
            raise ValueError("Es wird bereits nach Updates gesucht")
        s |= {"auto_update": True, "update_once": time.time()}
        self.store.save()
        self.notify()

    def end_update_now(self):
        since = self.store.settings.get("update_once")
        if not since:
            return
        try:
            done = os.path.getmtime(self.s.update_state) > since and not self.update_info().get("running")
        except OSError:
            done = False
        if done or not 0 <= time.time() - since < 1800:
            self.set_auto_update(False)

    def set_auto_update(self, on):
        self.store.settings["auto_update"] = bool(on)
        self.store.settings.pop("update_once", None)
        self.store.save()
        self.notify()

    def faults(self):
        """Kennungen aller vorhandenen Stoerungen, gleich gebildet wie in app.js (alarms)."""
        out = {"repeater"} if self.repeater() is False else set()
        for b in self.store.blinds:
            r = self.rt[b["id"]]
            if r.online is False or r.error:
                out.add(("offline:" if r.online is False else "fehler:") + b["id"])
            elif r.jam:
                out.add("klemmt:" + b["id"])
        if self.net.get("ssid") and not self.net["wlan"] and not self.net["lan"]:
            out.add("internet")
        for name, info in (("main", self.main_info), ("repeater", self.repeater() and self.repeater_info)):
            out |= {f"{kind}:{name}" for kind in ("hot", "low") if info and info[kind]}
            if info and info.get("wlan") not in (None, "", "In Ordnung"):
                out.add(f"wlan:{name}")
        return out if self.clock_ok() else out | {"uhr"}

    def set_muted(self, keys, on):
        """Blendet Stoerungen aus oder wieder ein."""
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys) or not isinstance(on, bool):
            raise ValueError("Ungültige Störung")
        keys, old = set(keys), self.store.settings["muted"]
        new = sorted(set(old) | keys & self.faults() if on else set(old) - keys)
        if new != old:
            self.store.settings["muted"] = new
            self.store.save()
            self.notify()

    def forget_muted(self):
        """Behoben heisst: einen Tag lang nicht mehr aufgetreten. Kommt sie spaeter wieder, wird sie neu gemeldet."""
        now, muted = time.monotonic(), self.store.settings["muted"]
        self.fault_seen = {k: self.fault_seen.get(k, now) for k in muted} | {k: now for k in self.faults() if k in muted}
        self.set_muted([k for k, t in self.fault_seen.items() if now - t > 86400], False)

    def package(self):
        """Die laufende Version als Paket fuer den Repeater, sobald sie sich hier bewaehrt hat."""
        try:
            with open(self.s.update_state, encoding="utf-8") as f:
                if json.load(f).get("pending"):
                    return None
        except (OSError, ValueError, AttributeError):
            pass
        if not os.path.isdir(self.s.app_dir + "/programme"):
            return None
        if not self._package:
            out = io.BytesIO()
            with tarfile.open(fileobj=out, mode="w:gz") as t:
                for name in ("server", "programme"):
                    t.add(os.path.join(os.path.realpath(self.s.app_dir), name), name,
                          filter=lambda i: None if "__pycache__" in i.name else i)
            self._package = out.getvalue()
        return self._package

    def update_info(self):
        try:
            with open(self.s.update_state, encoding="utf-8") as f:
                d = json.load(f)
            return {k: d.get(k) for k in ("check", "checked", "last", "when", "online")} | {
                "running": self.updating(d), "searching": bool(self.store.settings.get("update_once"))}
        except (OSError, ValueError, AttributeError):
            return {"searching": bool(self.store.settings.get("update_once"))}

    def updating(self, d):
        """Version, die gerade eingespielt wird, sonst "". Sie liegt dann schon im freien Platz oder startet gerade."""
        if isinstance(d.get("pending"), dict):
            return str(d["pending"].get("to") or "")
        here = os.path.realpath(self.s.app_dir)
        other = {"a": "b", "b": "a"}.get(os.path.basename(here))
        if not other or not self.store.settings["auto_update"] or str(d.get("check")).startswith("Laden"):
            return ""
        try:
            with open(f"{os.path.dirname(here)}/{other}/server/blindcontrol/__init__.py", encoding="utf-8") as f:
                new = re.search(r'__version__ = "(\d+(?:\.\d+){1,3})"', f.read())[1]
        except (OSError, TypeError):
            return ""
        newer = [int(x) for x in new.split(".")] > [int(x) for x in __version__.split(".")]
        return new if newer and new not in (d.get("bad") or []) else ""

    async def run_due(self, now):
        """Fuehrt alles aus, was seit der letzten Pruefung faellig wurde (auch nach kurzem Neustart)."""
        last = self.last_check
        if last is None or not timedelta(0) <= now - last <= timedelta(minutes=10):
            last = now - timedelta(minutes=2)  # Start oder Zeitsprung
        self.last_check = now
        days = [now] + ([last] if last.date() != now.date() else [])
        due = [e for s in self.store.schedules for d in days for e in self.events(s, d) if last < e[0] <= now]
        # Zur selben Zeit gilt der Sonnenschutz, sonst wuerde "Oeffnen um 7" ihn gleich wieder aufheben
        for t, kind, ids, pos in sorted(due, key=lambda e: (e[0], ("after", "plan", "sun").index(e[1]))):
            func = {"plan": self.move_to, "sun": self._shade, "after": self._unshade}[kind]
            for f in await self.drive_many(ids, func, pos):
                print(f"Zeitplan {t:%H:%M}: {f}", flush=True)

    async def _shade(self, bid, pos):
        """Die Sonne scheint aufs Fenster. Teilweise schliessen hebt einen schon tieferen Rollladen nicht an."""
        b, r = self.get(bid), self.rt[bid]
        if pos < 100 and r.pos is not None and r.pos <= pos:
            return
        await self.move_to(bid, pos)
        b["shade"] = pos  # jede andere Fahrt loescht das wieder
        self.store.save()

    async def _unshade(self, bid, pos):
        """Die Sonne ist weg: nur zurueck, wenn seither niemand diesen Rollladen bewegt hat."""
        b, r = self.get(bid), self.rt[bid]
        shade = b.pop("shade", None)
        self.store.save()
        if shade is not None and (r.pos is None or abs(r.pos - shade) <= 10):
            await self.move_to(bid, pos)

    # ---------- Internet ----------
    async def refresh_net(self):
        try:
            net = await self.wifi.internet()
        except WifiError:
            net = {"lan": False, "radio": False, "wlan": False}
        if net["wlan"]:
            try:
                net["apart"] = await self.wifi.separate()
            except WifiError as e:
                net["apart"] = "fehler"
                print(f"Netze trennen: {e}", flush=True)
        try:
            with open(self.store.internet_path, encoding="utf-8") as f:
                net["ssid"] = json.load(f)["ssid"]
        except (OSError, ValueError, KeyError):
            net["ssid"] = ""
        net["host"], net["ip"] = own_address()
        try:
            net["host"] = await self.name.check(net["host"], net["ip"])
        except OSError as e:
            print(f"Name im Heimnetz: {e}", flush=True)
        if net != self.net:
            self.net = net
            self.notify()

    def repeater(self):
        """None = nie einer verbunden, sonst True/False. Nach dem Start bekommt er drei Minuten Zeit."""
        if not self.store.settings["repeater"]:
            return None
        if self.s.repeater_ip and cable_out():
            return False  # Kabel ab: sofort melden, nicht erst auf das naechste Lebenszeichen warten
        now = time.monotonic()
        return now - (self.repeater_seen or self.started + 140) < 40

    def repeater_alive(self):
        fresh = self.repeater() is not True or self.repeater_seen is None
        self.repeater_seen = time.monotonic()
        if not self.store.settings["repeater"]:
            self.store.settings["repeater"] = True
            self.store.save()
        if fresh:
            self.radio_at = None
            self.notify()

    async def ask_radio(self, ip):
        """Ein Repeater mit aelterem Image meldet den Hotspot nicht von selbst. Seine Diagnose verraet ihn trotzdem."""
        try:
            async with self.session.get(f"http://{ip}:{REPEATER_PORT}/diagnose", timeout=aiohttp.ClientTimeout(total=90)) as r:
                self.radio = read_radio(await r.json())
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
            self.radio = ""  # unbekannt, beim naechsten Mal wieder
        if self.repeater_info:
            self.repeater_info["wlan"] = self.radio
            self.notify()

    def repeater_answer(self, ip):
        """Der echte Repeater bekommt das gueltige Hotspot-Passwort, ausser es wird gerade geaendert."""
        if ip == self.s.repeater_ip and not self.job["running"] and self.s.hotspot_password:
            return {"hotspot": self.s.hotspot_password}
        return {}

    def set_repeater_info(self, d, ip):
        info = clean(d) | {"ip": ip}
        if "wlan" not in d and ip == self.s.repeater_ip:
            info |= {"wlan": self.radio, "old": True}
            now = time.monotonic()
            if (self.radio_at is None or now - self.radio_at > 180) and (not self.radio_task or self.radio_task.done()):
                self.radio_at, self.radio_task = now, asyncio.create_task(self.ask_radio(ip))
        hot = bool(self.repeater_info and self.repeater_info["hot"])  # Grenze gilt auch fuer einen aelteren Repeater
        info["hot"] = info["temp"] is not None and info["temp"] >= (COOL if hot else HOT)
        if info != self.repeater_info:
            self.repeater_info = info
            self.notify()

    def set_screen(self, d):
        cur = self.store.settings["screen"]
        mode, after = d.get("mode", cur["mode"]), d.get("after", cur["after"])
        rotate = d.get("rotate", cur.get("rotate"))
        touch = clean_touch(d["touch"]) if "touch" in d else cur.get("touch")
        if mode not in MODES or after not in DELAYS or rotate not in ROTATIONS or ("touch" in d and not touch):
            raise ValueError("Ungültige Einstellung")
        self.store.settings["screen"] = {"mode": mode, "after": after, "rotate": rotate, "touch": touch}
        self.store.save()
        self.weather_try = 0
        self.notify()

    async def update_weather(self):
        """Alle 30 Minuten neu, nach Fehlern alle 5. Veraltetes Wetter wird nicht mehr gezeigt."""
        loc, screen = self.store.settings["location"], self.store.settings["screen"]
        if self.weather and time.time() - self.weather["at"] > 3 * 3600:
            self.weather = None
            self.notify()
        if not loc or not screen["after"] or screen["mode"] not in ("both", "weather") or \
           time.monotonic() < self.weather_try:
            return
        self.weather_try = time.monotonic() + 300
        try:
            self.weather = await load_weather(self.session, self.s.weather_url, loc)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, IndexError, TypeError) as e:
            return print(f"Wetter: {e!r}", flush=True)
        self.weather_try = time.monotonic() + 1800
        self.notify()

    # ---------- Kalender ----------
    def _cal_state(self, c):
        d = self.cal_data.get(c["id"])
        return {"error": d["error"], "loaded": d["entries"] is not None} if d else {"error": "", "loaded": False}

    def _set_calendars(self, subs):
        self.store.save_calendars(subs)
        self.calendars = subs
        self.cal_rev += 1
        self.notify()

    async def add_calendar(self, url, user, password):
        """Holt den Kalender gleich einmal, damit ein Tippfehler sofort auffaellt."""
        sub = {"id": secrets.token_hex(4), "name": "", "url": cal.clean_url(url), "user": user.strip()[:200], "password": password[:200]}
        async with self.cal_lock:
            if any(c["url"] == sub["url"] and c["user"] == sub["user"] for c in self.calendars):
                raise ValueError("Diesen Kalender gibt es schon")
            if len(self.calendars) >= cal.MAX_CALENDARS:
                raise ValueError(f"Mehr als {cal.MAX_CALENDARS} Kalender sind nicht möglich")
            sub["name"], entries = await cal.load(self.session, sub, datetime.now().date())
            self.cal_data[sub["id"]] = {"entries": entries, "error": "", "next": time.monotonic() + 900}
            self._set_calendars([*self.calendars, sub])
        return sub["name"]

    async def remove_calendar(self, cid):
        if not any(c["id"] == cid for c in self.calendars):
            raise KeyError("Kalender nicht gefunden")
        self._set_calendars([c for c in self.calendars if c["id"] != cid])
        self.cal_data.pop(cid, None)

    def calendar_entries(self):
        today, out = datetime.now().strftime("%Y-%m-%d"), []
        for n, c in enumerate(self.calendars):
            out += [e | {"cal": n} for e in (self.cal_data.get(c["id"]) or {}).get("entries") or [] if e["date"] >= today]
        return sorted(out, key=lambda e: (e["date"], e["from"], e["title"], e["cal"]))[:cal.MAX_ENTRIES]

    async def update_calendars(self):
        """Alle 15 Minuten neu, nach Fehlern alle 5. Ohne Internet bleiben die zuletzt geholten Termine stehen."""
        for c in list(self.calendars):
            old = self.cal_data.get(c["id"]) or {"entries": None, "error": "", "next": 0}
            if time.monotonic() < old["next"]:
                continue
            new = {"entries": old["entries"], "error": "", "next": time.monotonic() + 900}
            try:
                _, new["entries"] = await cal.load(self.session, c, datetime.now().date())
            except Exception as e:  # die Meldung nie samt Adresse ausgeben
                new |= {"error": str(e) if isinstance(e, cal.CalendarError) else "Der Kalender kann nicht gelesen werden", "next": time.monotonic() + (300 if old["entries"] is not None else 60)}
                print(f"Kalender: {type(e).__name__}, {new['error']}", flush=True)
            if not any(x is c for x in self.calendars):
                continue  # inzwischen entfernt
            self.cal_data[c["id"]] = new
            if new["entries"] != old["entries"] or new["error"] != old["error"]:
                self.cal_rev += 1
                self.notify()

    async def _cal_loop(self):
        while True:
            try:
                if self.calendars and self.clock_ok():
                    await self.update_calendars()
            except Exception as e:
                print(f"Kalender: {type(e).__name__}", flush=True)
            await asyncio.sleep(3)

    async def _system_loop(self):
        n = 0
        while True:
            try:
                self.system.watch()
                self.forget_muted()
                self.end_update_now()
                if (running := self.update_info().get("running")) != self.update_running:
                    self.update_running = running
                    self.notify()
                if n % 6 == 0 and (info := self.system.read()) != self.main_info:
                    self.main_info = info
                    self.notify()
            except Exception as e:
                print(f"System: {e!r}", flush=True)
            n += 1
            await asyncio.sleep(5)

    async def _weather_loop(self):
        while True:
            try:
                await self.update_weather()
            except Exception as e:
                print(f"Wetter: {e!r}", flush=True)
            await asyncio.sleep(10)

    async def _net_loop(self):
        while True:
            try:
                if not self.job["running"]:
                    await self.refresh_net()
            except Exception as e:
                print(f"Netzwerk: {e!r}", flush=True)
            await asyncio.sleep(30)

    async def job_internet_scan(self):
        self.say("Suche WLANs …")
        self.job["results"] = await self.wifi.internet_scan()
        self.say("" if self.job["results"] else "Keine WLANs gefunden")

    async def job_internet_connect(self, ssid, password):
        self.say(f"Verbinde mit {ssid} …")
        try:
            await self.wifi.internet_connect(ssid, password)
            self.store.save_internet(ssid, password)
        except WifiError:
            self.store.forget_internet()
            raise
        finally:
            await self.refresh_net()
        self.say(f"Mit {ssid} verbunden")

    async def forget_internet(self):
        await self.wifi.internet_forget()
        self.store.forget_internet()
        await self.refresh_net()

    async def _schedule_loop(self):
        while True:
            try:
                if self.clock_ok():
                    await self.run_due(datetime.now())
            except Exception as e:
                print(f"Zeitplan: {e!r}", flush=True)
            self.notify()  # haelt die Uhr in der Anzeige aktuell
            await asyncio.sleep(5)
