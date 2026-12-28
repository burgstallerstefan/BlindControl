"""Shelly Gen2+ (Plus 2PM und Nachfolger) ueber die HTTP-RPC-Schnittstelle."""
import asyncio

import aiohttp


class ShellyError(Exception):
    pass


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
            raise ShellyError("Shelly nicht erreichbar") from e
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

    async def make_cover(self, up=None, down=None):
        """Stellt auf das Rollladen-Profil um. Danach verriegelt und stoppt das Geraet selbst."""
        d = await self.info()
        if "profile" not in d:
            raise ShellyError(f"{d.get('app', 'Dieses Gerät')} unterstützt keinen Rollladen-Modus")
        if d["profile"] != "cover":
            for ch in (0, 1):
                await self.rpc("Switch.Set", {"id": ch, "on": False})
            await self.rpc("Shelly.SetProfile", {"name": "cover"}, timeout=10)
            await asyncio.sleep(1)
            d = await self.wait_ready(profile="cover")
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

    async def set_wifi(self, password, fallback=None):
        """Neues WLAN-Passwort; mit fallback bleibt das alte als zweites WLAN hinterlegt."""
        cur = (await self.rpc("WiFi.GetConfig")).get("sta") or {}
        if not cur.get("ssid"):
            raise ShellyError("WLAN-Einstellungen nicht lesbar")
        base = {k: cur[k] for k in ("ssid", "ipv4mode", "ip", "netmask", "gw", "nameserver") if k in cur}
        base["enable"] = True
        second = base | {"pass": fallback} if fallback else {"enable": False}
        await self.rpc("WiFi.SetConfig", {"config": {"sta": base | {"pass": password}, "sta1": second}}, timeout=10)

    async def nudge(self, direction, seconds=1.5):
        """Kurz fahren, um das Geraet zu erkennen. Der Shelly stoppt selbst."""
        d = await self.info()
        if d.get("profile") == "cover":
            await self.rpc("Cover.Open" if direction == "open" else "Cover.Close",
                           {"id": 0, "duration": seconds})
        elif d.get("profile") == "switch":
            on, off = (0, 1) if direction == "open" else (1, 0)
            await self.rpc("Switch.Set", {"id": off, "on": False})
            await asyncio.sleep(0.5)
            await self.rpc("Switch.Set", {"id": on, "on": True, "toggle_after": seconds})
        else:
            raise ShellyError("Gerät hat keinen Rollladen-Ausgang")
