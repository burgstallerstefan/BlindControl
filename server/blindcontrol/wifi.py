"""WLAN ueber NetworkManager: Heimnetz am Main-Pi, Hotspot fuer die Shellys am Repeater. Ohne Shell, daher keine Befehlseinschleusung."""
import asyncio
import ipaddress
import re

import aiohttp

SETUP_CON = "blindcontrol-setup"
INTERNET_CON = "blindcontrol-internet"
LAN_CON = "blindcontrol-lan"
REPEATER_PORT = 8011
TABLE = 200  # Routentabelle fuer das Heimnetz
LAN_TABLE = 201  # Routentabelle fuer die Shellys hinter dem Repeater


class WifiError(Exception):
    pass


class RepeaterGone(WifiError):
    """Ohne Repeater gar nicht erst anfangen."""


def split_terse(line):
    """Zerlegt eine Zeile von `nmcli -t` (Doppelpunkte sind mit \\ maskiert)."""
    return [re.sub(r"\\(.)", r"\1", p) for p in re.split(r"(?<!\\):", line)]


def default_route_devices(table):
    """Geraete mit Standardroute, also moeglichem Weg ins Internet."""
    rows = [line.split() for line in table.splitlines()[1:]]
    return {r[0] for r in rows if len(r) > 7 and r[1] == r[7] == "00000000"}


class Wifi:
    def __init__(self, settings):
        self.s, self.separated = settings, None

    async def nmcli(self, *args, timeout=60):
        try:
            p = await asyncio.create_subprocess_exec(
                "nmcli", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except FileNotFoundError:
            raise WifiError("NetworkManager ist auf diesem System nicht installiert")
        try:
            out, err = await asyncio.wait_for(p.communicate(), timeout)
        except asyncio.TimeoutError:
            p.kill()
            await p.wait()
            raise WifiError("WLAN antwortet nicht")
        if p.returncode:
            raise WifiError(err.decode(errors="replace").strip() or "WLAN-Fehler")
        return out.decode(errors="replace")

    async def radio(self, *args, timeout=60):
        """nmcli auf dem Repeater, dort ist der Hotspot. repeater.py fuehrt nur die hier benoetigten Befehle aus."""
        if not self.s.repeater_ip:
            return await self.nmcli(*args, timeout=timeout)
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout + 15, connect=8)) as s:
                async with s.post(f"http://{self.s.repeater_ip}:{REPEATER_PORT}/nmcli",
                                  json={"args": args, "timeout": timeout}) as r:
                    if r.status != 200:
                        raise WifiError("Der Repeater lehnt den Befehl ab")
                    d = await r.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            raise RepeaterGone("Der Repeater antwortet nicht. Ist er eingeschaltet, und steckt das LAN-Kabel?") from None
        if d["code"]:
            raise WifiError(d["err"] or "WLAN-Fehler")
        return d["out"]

    async def hotspot_down(self):
        try:
            await self.radio("connection", "down", "id", self.s.hotspot_con)
        except RepeaterGone:
            raise
        except WifiError:
            pass  # war schon aus

    async def hotspot_up(self):
        last = None
        for _ in range(5):
            try:
                await self.radio("--wait", "30", "connection", "up", "id", self.s.hotspot_con)
                return
            except WifiError as e:
                last = e
                await asyncio.sleep(3)
        raise WifiError(f"Hotspot startet nicht: {last}")

    async def internet(self):
        """Verbindungen, die ins Internet fuehren koennen."""
        out = await self.nmcli("-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", timeout=15)
        rows = [(split_terse(line) + [""] * 4)[:4] for line in out.splitlines()]
        with open("/proc/net/route", encoding="ascii") as f:
            default = default_route_devices(f.read())
        radio = next((r for r in rows if r[0] == self.s.internet_iface), None)
        return {"lan": any(r[1] == "ethernet" and r[0] in default for r in rows),
                "radio": radio is not None, "funk": "" if radio else self.problem(),
                "wlan": bool(radio and radio[2] == "connected")}

    @staticmethod
    def problem():
        """Was funk.py zum fehlenden WLAN herausgefunden hat."""
        try:
            with open("/run/blindcontrol/funk.txt", encoding="utf-8") as f:
                return f.read(200)
        except OSError:
            return ""

    async def internet_scan(self):
        out = await self.nmcli("-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list",
                               "ifname", self.s.internet_iface, "--rescan", "yes")
        nets = {}
        for line in out.splitlines():
            ssid, signal, sec = (split_terse(line) + ["", "", ""])[:3]
            if ssid and ssid != self.s.hotspot_ssid and int(signal or 0) > nets.get(ssid, {}).get("signal", -1):
                nets[ssid] = {"ssid": ssid, "signal": int(signal or 0), "secured": sec not in ("", "--")}
        return sorted(nets.values(), key=lambda n: -n["signal"])

    async def internet_connect(self, ssid, password):
        await self.internet_forget()
        args = ["connection", "add", "save", "no", "type", "wifi", "con-name", INTERNET_CON,
                "ifname", self.s.internet_iface, "ssid", ssid,
                "autoconnect", "no",  # sonst verbindet NetworkManager sofort selbst und "up" faengt von vorne an
                "connection.autoconnect-retries", "0", "802-11-wireless.powersave", "2"]
        if password:
            args += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password]
        await self.nmcli(*args)
        try:
            await self.nmcli("--wait", "90", "connection", "up", "id", INTERNET_CON, timeout=100)
            await self.nmcli("connection", "modify", "--temporary", "id", INTERNET_CON, "connection.autoconnect", "yes")
        except WifiError:
            await self.internet_forget()
            raise WifiError(f"Verbindung mit {ssid} fehlgeschlagen. Stimmt das Passwort?")

    async def separate(self):
        """Hat das Heimnetz denselben Adressbereich wie der Hotspot oder das LAN-Kabel, gingen Antworten ans Handy
        zum Repeater. Eine eigene Routentabelle fuer die Adresse im Heimnetz haelt beide Netze auseinander.
        Antwortet fuer die Anzeige, ob das noetig ist, oder None ohne Verbindung."""
        out = await self.nmcli("-t", "-f", "IP4.ADDRESS,IP4.GATEWAY", "device", "show", self.s.internet_iface, timeout=15)
        got = {k.split("[")[0]: v for k, _, v in (line.partition(":") for line in reversed(out.splitlines()))}
        try:
            me = ipaddress.IPv4Interface(got["IP4.ADDRESS"])
        except (KeyError, ValueError):
            return None  # gerade nicht verbunden
        gate = got.get("IP4.GATEWAY", "")
        double = any(me.network.overlaps(n) for n in [*self.s.scan_nets, self.s.shelly_net])
        want = (str(me), gate) if double else None
        if want == self.separated:
            return double
        routes = [f"{me.network} table={TABLE}"] + ([f"0.0.0.0/0 {gate} table={TABLE}"] if gate not in ("", "--") else [])
        await self.nmcli("connection", "modify", "--temporary", "id", INTERNET_CON,
                         "ipv4.routes", ", ".join(routes) if double else "",
                         "ipv4.routing-rules", f"priority 90 from {me.ip} table {TABLE}" if double else "")
        await self.nmcli("device", "reapply", self.s.internet_iface)
        if double:
            await self.shellys_apart(me.network)
        self.separated = want
        return double

    async def shellys_apart(self, home):
        """Den Weg zu den Shellys nur noch fuer die eigene LAN-Adresse (so spricht manager.py sie an). Alles andere,
        etwa ein Kalender auf einem NAS im Heimnetz, geht dann trotz gleicher Adressen uebers WLAN."""
        if not (self.s.lan_ip and self.s.repeater_ip):
            return
        routes, metric = [f"{n} {self.s.repeater_ip} table={LAN_TABLE}" for n in (self.s.shelly_net, "192.168.33.0/24")], "-1"
        if ipaddress.IPv4Address(self.s.lan_ip) in home:
            # Auch das Kabel hat die Adressen des Heimnetzes: Dort liegt nur der Repeater, fuer den Rest hat das WLAN Vorrang
            routes, metric = [f"{self.s.repeater_ip}/32", *routes], "700"
        await self.nmcli("connection", "modify", "--temporary", "id", LAN_CON, "ipv4.routes", ", ".join(routes),
                         "ipv4.routing-rules", f"priority 80 from {self.s.lan_ip} table {LAN_TABLE}", "ipv4.route-metric", metric)
        # Steckt das Kabel gerade nicht, gilt das neue Profil von selbst ab dem Einstecken
        out = await self.nmcli("-t", "-f", "DEVICE,CONNECTION", "device", timeout=15)
        for dev in (r[0] for r in map(split_terse, out.splitlines()) if r[-1] == LAN_CON):
            await self.nmcli("device", "reapply", dev)

    async def internet_forget(self):
        self.separated = None
        try:
            await self.nmcli("connection", "delete", "id", INTERNET_CON)
        except WifiError:
            pass

    async def set_password(self, password):
        """Startet den Hotspot mit neuem Passwort. Dauerhaft wird es beim Systemstart aus hotspot.json."""
        await self.radio("connection", "modify", "--temporary", "id", self.s.hotspot_con,
                         "wifi-sec.psk", password)
        await self.hotspot_down()
        await asyncio.sleep(2)
        await self.hotspot_up()

    async def scan(self):
        """Neue Shellys spannen ein eigenes WLAN auf. Der Hotspot muss dabei kurz aus sein."""
        found = {}
        await self.hotspot_down()
        try:
            await asyncio.sleep(2)
            for _ in range(3):
                try:
                    out = await self.radio("-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi",
                                           "list", "ifname", self.s.wifi_iface, "--rescan", "yes")
                except WifiError:
                    await asyncio.sleep(3)
                    continue
                for line in out.splitlines():
                    ssid, signal, sec = (split_terse(line) + ["", "", ""])[:3]
                    if ssid.lower().startswith("shelly") and ssid != self.s.hotspot_ssid:
                        found[ssid] = {"ssid": ssid, "signal": int(signal or 0),
                                       "secured": sec not in ("", "--")}
                await asyncio.sleep(2)
        finally:
            await self.hotspot_up()
        return sorted(found.values(), key=lambda n: -n["signal"])

    async def with_shelly_ap(self, ssid, password, action):
        """Verbindet mit dem WLAN eines neuen Shelly, fuehrt action(ip) aus, stellt den Hotspot wieder her."""
        await self.hotspot_down()
        try:
            await asyncio.sleep(2)
            # "save no": Ubuntu ruft beim Speichern netplan auf und blockiert NetworkManager so lange
            args = ["connection", "add", "save", "no", "type", "wifi", "con-name", SETUP_CON,
                    "ifname", self.s.wifi_iface, "ssid", ssid, "autoconnect", "no", "ipv6.method", "disabled"]
            if password:
                args += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password]
            await self.radio(*args)
            last = None
            for _ in range(3):
                try:
                    await self.radio("--wait", "45", "connection", "up", "id", SETUP_CON)
                    break
                except WifiError as e:
                    last = e
                    await asyncio.sleep(3)
            else:
                raise WifiError(f"Verbindung mit {ssid} fehlgeschlagen: {last}")
            return await action("192.168.33.1")
        finally:
            try:
                await self.radio("connection", "delete", "id", SETUP_CON)
            except WifiError:
                pass
            await self.hotspot_up()
