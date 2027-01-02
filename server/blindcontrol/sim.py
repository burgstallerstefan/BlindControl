"""Simulierte Shellys (je eine Adresse 127.0.8.x) und simuliertes WLAN fuer Tests ohne Hardware."""
import asyncio
import time

from aiohttp import web


class SimShelly:
    def __init__(self, ip, mac, profile="cover", up=8.0, down=7.0, port=80, name=None):
        self.ip, self.mac, self.profile, self.port, self.name = ip, mac, profile, port, name
        self.up, self.down = up, down      # echte Laufzeit des Motors
        self.real = 100.0                  # echte Position
        self.state, self.since, self.until = "stopped", 0.0, 0.0
        self.calibrated = False
        self.no_end = False                # Motor ohne Endschalter: Einmessen schlaegt fehl
        self.cfg = {"maxtime_open": 60.0, "maxtime_close": 60.0, "invert_directions": False, "in_mode": "dual", "swap_inputs": False, "obstruction_detection": {
            "enable": False, "direction": "both", "action": "stop", "power_thr": 1000, "holdoff": 1}}
        self.watts, self.stuck, self.errors, self.began = 120.0, False, [], 0.0  # klemmt er, zieht der Motor das Doppelte
        self.inputs, self.held, self.last_way = ["button", "button"], [False, False], "closing"
        self.outputs = [False, False]
        self.offline_until = 0.0
        self.runner = None
        self.calls = []
        self.sta = None
        self.sta1 = {}
        self.reject = None  # Test: Geraet verbindet sich mit diesem Passwort nie
        self.home = None    # Adresse im Heimnetz, solange er dort haengt oder zurueck kann
        self.world = None
        self.far = False    # Test: erreicht den Hotspot nie
        self.wifi = None    # SimWifi, sobald das Geraet am Hotspot haengt

    def tick(self):
        now = time.monotonic()
        if self.state == "calibrating":
            if now >= self.until and self.no_end:
                self.state, self.real = "stopped", 100.0
            elif now >= self.until:
                self.state, self.calibrated, self.real = "open", True, 100.0
                self.cfg["obstruction_detection"]["power_thr"] = self.watts * 1.15
            return
        if self.state in ("opening", "closing"):
            t = min(now, self.until) - self.since
            sign = 100 / self.up if self.state == "opening" else -100 / self.down
            if not self.stuck:
                self.real = min(100.0, max(0.0, self.real + t * sign))
            self.since = min(now, self.until)
            end = 100.0 if self.state == "opening" else 0.0
            if self.calibrated and self.real == end:
                self.state = "open" if end else "closed"
            elif now >= self.until:
                self.state = "stopped"
            g = self.cfg["obstruction_detection"]
            if g["enable"] and self.since - self.began > g["holdoff"] and self.load() > g["power_thr"]:
                self.state, self.errors = "stopped", ["obstruction"]

    def load(self):
        """Leistung in Watt. Am Anschlag schaltet der Endschalter den Motor ab."""
        if self.state not in ("opening", "closing") or self.real == (100.0 if self.state == "opening" else 0.0):
            return 0.0
        return self.watts * 2 if self.stuck else self.watts

    def run(self, state, seconds):
        self.tick()
        self.state, self.since, self.errors, self.last_way = state, time.monotonic(), [], state
        self.began = self.since
        self.until = self.since + seconds

    def rpc(self, method, p):
        self.calls.append((method, p))
        self.tick()
        kind = method.split(".")[0]
        if kind in ("Cover", "Switch") and kind.lower() != self.profile:
            raise ValueError(f"No handler for {method}")
        if method == "Shelly.GetDeviceInfo":
            return {"id": "shellyplus2pm-" + self.mac.lower(), "mac": self.mac, "gen": 2, "name": self.name,
                    "app": "Plus2PM", "auth_en": False, "profile": self.profile}
        if method == "Shelly.SetProfile":
            was, self.profile = self.profile, p["name"]
            self.offline_until = time.monotonic() + 1.5
            return {"profile_was": was}
        if method == "WiFi.SetConfig":
            self.sta = p["config"]["sta"]
            self.sta1 = p["config"].get("sta1", {})
            if self.home:
                self.moving = asyncio.create_task(self.move())
            return {"restart_required": False}
        if method == "WiFi.GetConfig":
            return {"sta": {k: v for k, v in (self.sta or {}).items() if k != "pass"}}
        if method == "Switch.Set":
            was = self.outputs[p["id"]]
            self.outputs[p["id"]] = p["on"]
            if all(self.outputs):
                raise AssertionError("Beide Richtungen gleichzeitig an")
            return {"was_on": was}
        if method == "Cover.GetStatus":
            return {"id": 0, "state": self.state, "pos_control": self.calibrated, "apower": self.load(),
                    **({"errors": self.errors} if self.errors else {}),
                    "current_pos": round(self.real) if self.calibrated else None}
        if method == "Input.GetConfig":
            return {"id": p["id"], "type": self.inputs[p["id"]]}
        if method == "Input.SetConfig":
            self.inputs[p["id"]] = p["config"]["type"]
            return {"restart_required": False}
        if method == "Cover.GetConfig":
            return {"id": 0, **self.cfg}
        if method == "Cover.SetConfig":
            if self.state in ("opening", "closing", "calibrating"):
                raise ValueError("Cover is moving")
            for k, v in p["config"].items():
                self.cfg[k] = self.cfg[k] | v if isinstance(v, dict) else v
            return {"restart_required": False}
        if method == "Cover.Open":
            self.run("opening", p.get("duration", self.cfg["maxtime_open"]))
        elif method == "Cover.Close":
            self.run("closing", p.get("duration", self.cfg["maxtime_close"]))
        elif method == "Cover.Stop":
            if self.state in ("opening", "closing", "calibrating"):
                self.state = "stopped"
        elif method == "Cover.Calibrate":
            self.run("calibrating", 6)
        elif method == "Cover.GoToPosition":
            if not self.calibrated:
                raise ValueError("Not calibrated")
            d = p["pos"] - self.real
            if d:
                self.run("opening" if d > 0 else "closing",
                         abs(d) / 100 * (self.up if d > 0 else self.down))
        elif method != "Shelly.Reboot":
            raise ValueError(f"No handler for {method}")
        return None

    def press(self, i):
        """Druck auf den Wandtaster an Eingang i. Ein Schalter rastet dabei um."""
        self.tick()
        self.held[i] = not self.held[i]
        mode, latch, n = self.cfg["in_mode"], self.inputs[i] == "switch", i ^ self.cfg["swap_inputs"]
        if mode == "detached" or mode == "single" and n:
            return
        moving = self.state in ("opening", "closing")
        if mode == "single":
            go = None if moving else "Cover.Close" if self.last_way == "opening" else "Cover.Open"
        else:
            go = None if (not self.held[i] if latch else moving) else "Cover.Close" if n else "Cover.Open"
        self.rpc(go or "Cover.Stop", {})

    async def handle(self, request):
        if self.reject and self.wifi and self.wifi.password == self.reject:
            request.transport.close()
            return web.Response()
        known = [n.get("pass") for n in (self.sta or {}, self.sta1) if n.get("enable")]
        if time.monotonic() < self.offline_until or (self.wifi and self.wifi.password not in known):
            request.transport.close()
            return web.Response()
        d = await request.json()
        out = {"id": d.get("id"), "src": "sim"}
        try:
            out["result"] = self.rpc(d["method"], d.get("params") or {})
        except ValueError as e:
            out["error"] = {"code": 404, "message": str(e)}
        return web.json_response(out)

    async def start(self):
        app = web.Application()
        app.router.add_post("/rpc", self.handle)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, self.ip, self.port).start()

    async def move(self):
        """Wechselt zwischen Heimnetz und Hotspot wie das echte Geraet: zuerst sta, sonst sta1."""
        await asyncio.sleep(0.2)
        want = None
        for n in (self.sta, self.sta1):
            if n.get("enable") and n["ssid"] == "ShellyAP" and not self.far and n["pass"] == self.world.password:
                want = n["ip"]
            elif n.get("enable") and n["ssid"] == "Zuhause" and n["pass"] == "richtig1":
                want = self.home
            if want:
                break
        if want == self.ip:
            return
        await self.stop()
        self.runner = None
        await asyncio.sleep(1)
        if want:
            self.ip, self.wifi = want, self.world if want != self.home else None
            await self.start()

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()


class SimWifi:
    def __init__(self, new=()):
        self.new = {f"ShellyPlus2PM-{s.mac}": s for s in new}
        self.running = []
        self.at_home = []
        self.password = "simulation"
        self.home = False

    async def internet(self):
        return {"lan": False, "radio": True, "wlan": self.home}

    async def separate(self):
        return False

    async def internet_scan(self):
        await asyncio.sleep(1)
        return [{"ssid": "Zuhause", "signal": 82, "secured": True}, {"ssid": "Gast", "signal": 40, "secured": False}]

    async def internet_connect(self, ssid, password):
        from .wifi import WifiError
        await asyncio.sleep(1)
        self.home = ssid == "Gast" or password == "richtig1"
        if not self.home:
            raise WifiError(f"Verbindung mit {ssid} fehlgeschlagen. Stimmt das Passwort?")

    async def internet_forget(self):
        self.home = False

    async def set_password(self, password):
        await asyncio.sleep(0.5)
        self.password = password

    async def scan(self):
        await asyncio.sleep(1.5)
        return [{"ssid": n, "signal": 80 - 10 * i, "secured": False} for i, n in enumerate(self.new)]

    async def with_shelly_ap(self, ssid, password, action):
        from .wifi import WifiError
        dev = self.new.get(ssid)
        if not dev:
            raise WifiError(f"{ssid} nicht gefunden")
        dev.ip = "127.0.8.250"
        await dev.start()
        try:
            await action(dev.ip)
        finally:
            await dev.stop()
        del self.new[ssid]
        dev.ip = dev.sta["ip"]
        await dev.start()
        dev.wifi = self
        self.running.append(dev)


async def start_world():
    devs = [SimShelly(f"127.0.8.{i}", f"A0A3B3C4D5{i:02X}", up=u, down=d)
            for i, u, d in ((2, 8, 6), (3, 12, 10), (4, 9, 8), (5, 15, 13))]
    devs.append(SimShelly("127.0.8.6", "A0A3B3C4D506", profile="switch"))
    devs[1].calibrated = True
    for d in devs:
        await d.start()
    wifi = SimWifi([SimShelly("", "485519A19938", "switch"), SimShelly("", "485519A1AABB", "switch")])
    wifi.running = devs
    for i, name, profile in ((40, "Lüftung", "switch"), (41, "Kabinett", "switch"), (42, "Stiege", "cover")):
        d = SimShelly(f"127.0.9.{i}", f"C0A3B3C4D5{i}", profile=profile, name=name)
        d.home, d.world = d.ip, wifi
        d.sta = {"ssid": "Zuhause", "pass": "richtig1", "enable": True, "ipv4mode": "dhcp"}
        await d.start()
        wifi.at_home.append(d)
    for d in devs:
        d.wifi = wifi
        d.sta = {"ssid": "ShellyAP", "pass": wifi.password, "enable": True, "ipv4mode": "static", "ip": d.ip}
    return wifi
