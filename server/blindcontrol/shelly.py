"""Shelly Gen2+ (Plus 2PM und Nachfolger) ueber die HTTP-RPC-Schnittstelle."""
import asyncio

import aiohttp


PROFILES = ("switch", "cover")  # nur diese Geraete haben zwei Ausgaenge, die sich gegenseitig sperren koennen


class ShellyError(Exception):
    pass


class ShellyGone(ShellyError):
    """Gar keine Antwort: kann ein kurzer Aussetzer im WLAN sein."""


class Shelly:
    def __init__(self, session, ip):
        self.session, self.ip = session, ip

    async def rpc(self, method, params=None, timeout=4):
        body = {"id": 1, "method": method, "params": params or {}}
        try:
            async with self.session.post(f"http://{self.ip}/rpc", json=body,
                                         timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                if r.status == 401:
                    raise ShellyError("Shelly ist mit Passwort geschützt")
                d = await r.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as e:
            raise ShellyGone("Shelly nicht erreichbar") from e
        if not isinstance(d, dict):
            raise ShellyError("Unerwartete Antwort")
        if d.get("error"):
            raise ShellyError(d["error"].get("message", "Shelly meldet einen Fehler"))
        return d.get("result") or {}

    async def info(self, timeout=4):
        d = await self.rpc("Shelly.GetDeviceInfo", timeout=timeout)
        if not d.get("mac"):
            raise ShellyError("Kein Shelly")
        return d

    async def wait_ready(self, seconds=60, profile=None):
        """Wartet, bis das Geraet (wieder) antwortet, optional im gewuenschten Profil."""
        end = asyncio.get_running_loop().time() + seconds
        while True:
            try:
                d = await self.info(timeout=2)
                if profile is None or d.get("profile") == profile:
                    return d
            except ShellyError:
                pass
            if asyncio.get_running_loop().time() > end:
                raise ShellyError("Shelly hat sich nicht zurückgemeldet")
            await asyncio.sleep(1)

    async def make_cover(self, up=None, down=None, setup=False):
        """Stellt auf das Rollladen-Profil um. Danach verriegelt und stoppt das Geraet selbst."""
        d = await self.info()
        if d.get("profile") not in PROFILES:
            raise ShellyError(f"{d.get('app', 'Dieses Gerät')} unterstützt keinen Rollladen-Modus")
        if d["profile"] != "cover":
            for ch in (0, 1):
                await self.rpc("Switch.Set", {"id": ch, "on": False})
            await self.rpc("Shelly.SetProfile", {"name": "cover"}, timeout=10)
            await asyncio.sleep(1)
            d = await self.wait_ready(profile="cover")
            setup = True
        if setup:
            await self.rpc("Cover.SetConfig", {"id": 0, "config": {
                "in_mode": "dual", "initial_state": "stopped"}})
        if up and down:
            await self.set_times(up, down)
        return d

    async def set_times(self, up, down):
        # 10 % Reserve, damit der Rollladen sicher den Endschalter erreicht
        await self.rpc("Cover.SetConfig", {"id": 0, "config": {
            "maxtime_open": round(min(up * 1.1, 300), 1),
            "maxtime_close": round(min(down * 1.1, 300), 1)}})

    async def set_guard(self, on, watts=None):
        """Klemmschutz: Zieht der Motor mehr als watts, haelt der Shelly selbst an. Die erste Sekunde (Anlaufstrom) zaehlt nicht."""
        c = {"enable": on, "direction": "both", "action": "stop", "holdoff": 1}
        await self.rpc("Cover.SetConfig", {"id": 0, "config": {"obstruction_detection": c | ({"power_thr": watts} if watts else {})}})

    async def wifi(self):
        return (await self.rpc("WiFi.GetConfig")).get("sta") or {}

    async def set_wifi(self, password, fallback=None):
        """Neues WLAN-Passwort; mit fallback bleibt das alte als zweites WLAN hinterlegt."""
        cur = await self.wifi()
        if not cur.get("ssid"):
            raise ShellyError("WLAN-Einstellungen nicht lesbar")
        base = {k: cur[k] for k in ("ssid", "ipv4mode", "ip", "netmask", "gw", "nameserver") if k in cur}
        base["enable"] = True
        second = base | {"pass": fallback} if fallback else {"enable": False}
        await self.rpc("WiFi.SetConfig", {"config": {"sta": base | {"pass": password}, "sta1": second}}, timeout=10)

    async def change_wifi(self, sta, second):
        """Wechselt das WLAN. Die Antwort kann dabei schon verloren gehen, das ist kein Fehler."""
        try:
            await self.rpc("WiFi.SetConfig", {"config": {"sta": sta, "sta1": second}}, timeout=10)
        except ShellyError as e:
            if str(e) != "Shelly nicht erreichbar":
                raise
