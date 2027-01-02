import sys
import asyncio
import json
import os
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

sys.path.append("image/files/usr/local/lib/blindcontrol")

from blindcontrol.app import make_app
from blindcontrol.config import Settings
from blindcontrol.manager import Manager
from blindcontrol.shelly import Shelly, ShellyError
from blindcontrol.sim import SimShelly, start_world
from blindcontrol.store import Store, clean_time, new_blind, parse_import
from blindcontrol.wifi import Wifi, WifiError, split_terse


@pytest.fixture
async def world(tmp_path):
    wifi = await start_world()
    m = Manager(Settings({"BC_SIM": "1"}), Store(str(tmp_path)), wifi)
    c = TestClient(TestServer(make_app(m)))
    await c.start_server()
    yield m, c, {d.ip: d for d in wifi.running}
    await c.close()
    for d in {*wifi.running, *wifi.at_home}:
        await d.stop()


async def until(f, t=25):
    for _ in range(int(t * 20)):
        if f():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("Zeit abgelaufen")


async def job(m, c, path, data=None):
    r = await c.post("/api/" + path, json=data or {})
    assert r.status == 200, await r.text()
    await until(lambda: not m.job["running"], 40)
    return m.job


async def test_scan_adopt_move_position(world):
    m, c, dev = world
    j = await job(m, c, "setup/scan")
    assert [r["ip"] for r in j["results"]] == [f"127.0.8.{i}" for i in range(2, 7)]
    bid = (await (await c.post("/api/setup/adopt", json={"ip": "127.0.8.2", "name": "Bad", "up": 8, "down": 6})).json())["id"]
    await until(lambda: m.rt[bid].online)
    assert (await c.post(f"/api/blinds/{bid}/position", json={"pos": 50})).status == 400  # noch unbekannt
    await until(lambda: dev["127.0.8.2"].cfg["maxtime_open"] == 8.8)
    dev["127.0.8.2"].up = dev["127.0.8.2"].down = m.get(bid)["up"] = m.get(bid)["down"] = 2.0
    dev["127.0.8.2"].cfg["maxtime_close"] = 2.2
    await c.post(f"/api/blinds/{bid}/close", json={})
    await until(lambda: m.rt[bid].pos == 0 and m.rt[bid].state == "stopped")
    await c.post(f"/api/blinds/{bid}/position", json={"pos": 50})
    assert dev["127.0.8.2"].calls[-2][1]["duration"] == 1.0  # der Shelly stoppt selbst
    await until(lambda: m.rt[bid].state == "stopped")
    assert abs(dev["127.0.8.2"].real - 50) < 3 and abs(m.rt[bid].pos - 50) < 6
    assert Store(m.store.path.rsplit("/", 1)[0]).blinds[0]["name"] == "Bad"


async def test_switch_profile_is_converted(world):
    m, c, dev = world
    d = dev["127.0.8.6"]
    b = m.add("Alt", d.ip, 10, 20)
    # Schon der erste Befehl stellt um und faehrt erst danach
    assert (await c.post(f"/api/blinds/{b['id']}/open", json={})).status == 200
    names = [x[0] for x in d.calls]
    assert names.index("Shelly.SetProfile") < names.index("Cover.SetConfig") < names.index("Cover.Open")
    assert d.profile == "cover" and d.cfg["maxtime_close"] == 22 and d.cfg["in_mode"] == "dual"
    assert d.outputs == [False, False] and "convert" not in b


async def test_switched_back_outside_is_converted_again(world):
    """Jemand stellt einen angelegten Shelly in der Shelly-App auf Schalter: gleich bemerkt, gemeldet und zurueckgestellt."""
    m, c, dev = world
    d = dev["127.0.8.2"]
    b = m.add("A", d.ip, 10, 10)
    r = m.rt[b["id"]]
    await until(lambda: r.online and r.profile == "cover" and not b["sync"])
    seen, real = [], m.notify
    m.notify = lambda: (seen.append((r.online, r.profile, r.error)), real())
    d.calls.clear()
    d.profile = "switch"
    await until(lambda: d.profile == "cover" and r.profile == "cover" and "convert" not in b)
    assert (True, "switch", "") in seen and not any(x[2] for x in seen)    # so zeigt es die App, ohne Fehlermeldung
    assert d.outputs == [False, False] and not {"Cover.Open", "Cover.Close"} & {x[0] for x in d.calls}


async def test_found_device_is_left_alone_until_used(world):
    m, c, dev = world
    d = dev["127.0.8.6"]
    await job(m, c, "setup/scan")
    assert d.profile == "switch"
    # Nicht angelegt: laesst sich nicht fahren und wird nicht umgestellt, es koennte ja die Lueftung sein
    assert (await c.post("/api/setup/test", json={"ip": d.ip, "dir": "open"})).status == 400
    assert d.profile == "switch" and d.state == "stopped"
    # Anlegen antwortet erst, wenn er umgestellt ist
    assert (await c.post("/api/setup/adopt", json={"ip": d.ip, "name": "A"})).status == 200
    assert d.profile == "cover" and d.outputs == [False, False] and d.cfg["in_mode"] == "dual"
    assert (await c.post("/api/setup/test", json={"ip": d.ip, "dir": "open"})).status == 200
    assert d.state == "opening"


async def test_search_says_when_repeater_is_missing(world, monkeypatch):
    """Ohne Repeater heisst es nicht "0 gefunden"."""
    from blindcontrol import manager
    m, c, _ = world
    for out, ip in ((True, "127.0.0.1"), (False, "127.0.0.9")):  # Kabel ab, oder Kabel steckt und niemand antwortet
        m.s.repeater_ip = ip
        monkeypatch.setattr(manager, "cable_out", lambda: out)
        for url in ("setup/scan", "setup/wifi-scan"):
            t = time.monotonic()
            assert (await c.post("/api/" + url, json={})).status == 200
            await until(lambda: not m.job["running"], 10)
            assert "Repeater" in m.job["error"] and "LAN-Kabel" in m.job["error"] and time.monotonic() - t < 6
    # Repeater da, sein Hotspot nicht
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.9", manager.REPEATER_PORT)
    m.repeater_info = {"wlan": "Der WLAN-Chip fehlt"}
    monkeypatch.setattr(m, "shelly", lambda ip: SimpleNamespace(info=lambda timeout: gone()))

    async def gone():
        raise ShellyError("weg")
    await job(m, c, "setup/scan")
    assert m.job["text"] == "Keine Shellys gefunden. Der Hotspot am Repeater läuft nicht: Der WLAN-Chip fehlt"
    m.repeater_info = {"wlan": "In Ordnung"}
    await job(m, c, "setup/scan")
    assert "ShellyAP verbunden" in m.job["text"]
    server.close()
    m.s.repeater_ip = ""


async def test_not_adopted_if_conversion_fails(world):
    m, c, dev = world
    d, real = dev["127.0.8.6"], dev["127.0.8.6"].rpc

    def refuse(method, p):
        if method == "Shelly.SetProfile":
            raise ValueError("geht nicht")
        return real(method, p)
    d.rpc = refuse
    assert (await c.post("/api/setup/adopt", json={"ip": d.ip, "name": "A"})).status >= 400
    assert m.store.blinds == [] and d.profile == "switch"


async def test_reset_device_is_converted_again(world):
    m, c, dev = world
    d = dev["127.0.8.2"]
    b = m.add("A", d.ip, 20, 20)
    await until(lambda: m.rt[b["id"]].profile == "cover")
    d.profile = "switch"  # Werksreset im Betrieb
    await until(lambda: d.profile == "cover" and m.rt[b["id"]].online)
    # Umstellung vor der Konfiguration unterbrochen
    b["convert"] = True
    d.cfg.pop("in_mode", None)
    await until(lambda: "convert" not in b)
    assert d.cfg["in_mode"] == "dual"


async def test_all_is_staggered_and_stop_cancels(world, monkeypatch):
    from blindcontrol import manager
    monkeypatch.setattr(manager, "START_GAP", 0.6)
    m, c, dev = world
    ids = [m.add(n, ip, 20, 20)["id"] for n, ip in (("A", "127.0.8.2"), ("B", "127.0.8.4"), ("C", "127.0.8.5"))]
    await until(lambda: all(m.rt[i].profile == "cover" for i in ids))
    run = asyncio.create_task(c.post("/api/all/open", json={}))
    await until(lambda: dev["127.0.8.2"].state == "opening")
    assert dev["127.0.8.5"].state != "opening"
    await c.post("/api/all/stop", json={})
    await run
    await asyncio.sleep(1.5)
    assert [dev[f"127.0.8.{i}"].state for i in (2, 4, 5)] == ["stopped"] * 3
    # Einzelner Stopp gilt auch fuer einen Rollladen, der noch auf seinen Start wartet
    run = asyncio.create_task(c.post("/api/all/close", json={}))
    await until(lambda: dev["127.0.8.2"].state == "closing")
    await c.post(f"/api/blinds/{ids[2]}/stop", json={})
    await run
    assert dev["127.0.8.4"].state == "closing" and dev["127.0.8.5"].state == "stopped"


async def test_onboard_new(world):
    m, c, dev = world
    j = await job(m, c, "setup/wifi-scan")
    ssid = j["results"][0]["ssid"]
    j = await job(m, c, "setup/onboard", {"ssid": ssid, "name": "Küche", "up": 9, "down": 8})
    assert not j["error"], j
    b = m.store.blinds[0]
    assert (b["name"], b["ip"], b["mac"]) == ("Küche", "127.0.8.21", "485519A19938")
    new = m.wifi.running[-1]
    assert new.profile == "cover" and new.sta["ssid"] == "ShellyAP"
    assert m.job["blind"] == b["id"]
    j = await job(m, c, "setup/onboard", {"ssid": "ShellyWeg"})
    assert "nicht gefunden" in j["error"] and len(m.store.blinds) == 1


async def test_onboard_known_after_reset(world):
    """Angelegter Shelly wurde zurueckgesetzt: neu einrichten bringt ihn unter seinem alten Eintrag zurueck, im Rollladen-Modus."""
    m, c, dev = world
    b = m.add("Mein Fenster", "127.0.8.30", 20, 18, "485519A19938")
    ssid = (await job(m, c, "setup/wifi-scan"))["results"][0]["ssid"]
    j = await job(m, c, "setup/onboard", {"ssid": ssid, "name": ""})
    assert not j["error"] and "Mein Fenster" in j["text"], j
    assert [(x["id"], x["name"], x["ip"], x["up"], x["down"]) for x in m.store.blinds] == [(b["id"], "Mein Fenster", "127.0.8.30", 20, 18)]
    d = m.wifi.running[-1]
    assert d.ip == "127.0.8.30" and d.profile == "cover" and d.cfg["maxtime_open"] == 22 and d.cfg["in_mode"] == "dual" and "convert" not in b


@pytest.mark.parametrize("path, body", [("open", {}), ("close", {}), ("position", {"pos": 50}), ("stop", {})])
async def test_never_driven_as_switch(world, path, body):
    """Steht er seit eben auf Schalter, obwohl die App noch Rollladen glaubt: erst umstellen, beide Ausgaenge aus, dann fahren."""
    m, c, dev = world
    d = dev["127.0.8.2"]
    b = m.add("A", d.ip, 10, 10)
    r = m.rt[b["id"]]
    await until(lambda: r.online and r.profile == "cover" and not b["sync"])
    async with r.lock:          # keine Abfrage dazwischen
        r.pos, r.profile, d.profile, d.outputs[0] = 100.0, "cover", "switch", True
        d.calls.clear()
        post = asyncio.create_task(c.post(f"/api/blinds/{b['id']}/{path}", json=body))
        await asyncio.sleep(.2)
    assert (await post).status == 200
    names = [x[0] for x in d.calls]
    assert d.profile == "cover" and d.outputs == [False, False] and [x for x in d.calls if x[0] == "Switch.Set" and x[1]["on"]] == []
    moves = [i for i, n in enumerate(names) if n in ("Cover.Open", "Cover.Close", "Cover.GoToPosition")]
    assert bool(moves) == (path != "stop") and all(i > names.index("Shelly.SetProfile") for i in moves)


async def test_not_driven_when_conversion_fails(world):
    """Laesst er sich nicht umstellen, wird nicht gefahren."""
    m, c, dev = world
    d, real = dev["127.0.8.6"], dev["127.0.8.6"].rpc
    d.rpc = lambda method, p: (_ for _ in ()).throw(ValueError("geht nicht")) if method == "Shelly.SetProfile" else real(method, p)
    b = m.add("A", d.ip, 10, 10)
    assert (await c.post(f"/api/blinds/{b['id']}/open", json={})).status != 200
    assert d.profile == "switch" and d.outputs == [False, False] and not [x for x in d.calls if x[0] in ("Cover.Open", "Cover.Close") or x[0] == "Switch.Set" and x[1]["on"]]


async def test_change_password(world, monkeypatch):
    m, c, dev = world
    m.add("A", "127.0.8.2")
    for bad in ("kurz", "mit leer zeichen", "ümlaut123", "simulation", None):
        assert (await c.post("/api/setup/password", json={"password": bad})).status == 400
    assert not (await job(m, c, "setup/password", {"password": "neuesPasswort1"}))["error"]
    assert m.wifi.password == "neuesPasswort1" == Store(m.store.path.rsplit("/", 1)[0]).load_hotspot()["passwort"]
    for d in dev.values():  # auch nicht angelegte Geraete, altes Passwort ist weg
        assert d.sta["pass"] == "neuesPasswort1" and not d.sta1["enable"] and d.sta["ip"] == d.ip
    assert "neuesPasswort1" not in await (await c.get("/api/state")).text()

    # Ein Geraet uebernimmt das neue Passwort nicht: alles zurueck
    d3 = dev["127.0.8.3"]
    monkeypatch.setattr("blindcontrol.shelly.Shelly.wait_ready", short_wait)
    d3.reject = "zweites123"
    j = await job(m, c, "setup/password", {"password": "zweites123"})
    assert "Das bisherige gilt weiter" in j["error"] and "Noch nicht" not in j["error"]
    assert m.wifi.password == "neuesPasswort1" == m.s.hotspot_password
    assert all(d.sta["pass"] == "neuesPasswort1" for d in dev.values())

    # Im Andrang der Suche uebersehen: noch einmal einzeln fragen
    from blindcontrol.shelly import Shelly
    real = Shelly.info

    async def crowded(self, timeout=4):
        if timeout == 3 and self.ip == "127.0.8.2":
            raise ShellyError("zu langsam")
        return await real(self, timeout)
    monkeypatch.setattr(Shelly, "info", crowded)
    d3.reject = None
    assert not (await job(m, c, "setup/password", {"password": "viertes1234"}))["error"]
    assert dev["127.0.8.2"].sta["pass"] == "viertes1234" == m.wifi.password
    assert not (await job(m, c, "setup/password", {"password": "neuesPasswort1"}))["error"]

    # Ausgeschalteter Rollladen: gar nicht erst anfangen
    m.add("Aus", "127.0.8.99")
    j = await job(m, c, "setup/password", {"password": "drittes123"})
    assert "Nichts geändert" in j["error"] and "Aus" in j["error"] and m.wifi.password == "neuesPasswort1"


async def short_wait(self, seconds=0, profile=None):
    for _ in range(6):
        try:
            return await self.info(timeout=1)
        except ShellyError:
            await asyncio.sleep(0.2)
    raise ShellyError("weg")


def test_setup_password_rules(tmp_path):
    import os
    import subprocess
    boot = tmp_path / "boot"
    boot.mkdir()
    state = tmp_path / "root/var/lib/blindcontrol/hotspot.json"

    def run(pw, role="repeater"):
        (boot / "blindcontrol.txt").write_text(f"rolle={role}\r\nhotspot_passwort={pw}\r\n")
        subprocess.run(["python3", "image/files/usr/local/lib/blindcontrol/setup.py"], check=True,
                       env=os.environ | {"BC_BOOT": str(boot), "BC_ROOT": str(tmp_path / "root")})
        d = json.loads(state.read_text())
        net = tmp_path / "root/etc/NetworkManager"
        hotspot, lan = net / "system-connections/blindcontrol-hotspot.nmconnection", (net / "system-connections/blindcontrol-lan.nmconnection").read_text()
        rules, env = net / "conf.d/20-repeater.conf", (tmp_path / "root/run/blindcontrol/env").read_text()
        if role == "repeater":  # macht den Hotspot
            assert f"psk={d['passwort']}\n" in hotspot.read_text() and rules.exists()
            assert "address1=192.168.10.3/24\n" in lan and "route" not in lan
            assert 'BC_SERVER="192.168.10.2"' in env
        else:  # Main-Pi: kein eigener Hotspot, die Shellys liegen hinter dem Repeater
            assert not hotspot.exists() and not rules.exists()
            assert "address1=192.168.10.2/24\nroute1=192.168.8.0/24,192.168.10.3\nroute2=192.168.33.0/24,192.168.10.3\n" in lan
            assert 'BC_SERVER="127.0.0.1"' in env and 'BC_REPEATER_IP="192.168.10.3"' in env
        return d["passwort"]
    first = run("")
    from blindcontrol.config import STANDARD
    assert first == run("") == STANDARD               # Auslieferpasswort, in App und Image gleich
    assert run("vorgabe123") == "vorgabe123"
    Store(str(state.parent)).save_hotspot("ausDerApp1")
    assert run("vorgabe123") == "ausDerApp1"          # alte Vorgabe ueberschreibt nicht
    assert run("andere1234") == "andere1234"          # neue Vorgabe schon
    assert run("andere1234", "server") == "andere1234"  # Rollenwechsel raeumt den Hotspot weg


async def test_new_shelly_never_gets_old_address(tmp_path):
    m = Manager(Settings({}), Store(str(tmp_path)), None)

    class Silent:
        async def info(self, timeout):
            raise ShellyError("aus")
    m.shelly = lambda ip: Silent()
    assert await m._free_ip() == "192.168.8.21"  # darunter koennen alte Shellys liegen


async def test_all_offline_device_does_not_block(world):
    m, c, dev = world
    for i in (2, 3, 99):
        m.add(f"R{i}", f"127.0.8.{i}")
    r = await (await c.post("/api/all/close", json={})).json()
    assert len(r["failed"]) == 1 and r["failed"][0].startswith("R99")
    assert dev["127.0.8.2"].state == dev["127.0.8.3"].state == "closing"
    await c.post("/api/all/stop", json={})
    assert dev["127.0.8.2"].state == "stopped"


async def test_calibrate(world):
    m, c, dev = world
    b = m.add("A", "127.0.8.4")
    await until(lambda: m.rt[b["id"]].online)
    j = await job(m, c, f"blinds/{b['id']}/calibrate")
    dev["127.0.8.5"].no_end = True  # ohne Endschalter: klare Meldung, nichts gilt als eingemessen, Zeiten von Hand gehen
    n = m.add("B", "127.0.8.5")
    await until(lambda: m.rt[n["id"]].online)
    bad = await job(m, c, f"blinds/{n['id']}/calibrate")
    assert "keine Endschalter" in bad["error"] and bad["blind"] == n["id"] and not m.rt[n["id"]].calibrated and not n["manual"]
    await c.put("/api/times", json={"blinds": [n["id"]], "up": 8, "down": 7})
    assert n["manual"]
    assert not j["error"] and dev["127.0.8.4"].cfg["obstruction_detection"]["enable"]
    await c.post(f"/api/blinds/{b['id']}/position", json={"pos": 90})
    await until(lambda: m.rt[b["id"]].pos == 90)


async def test_schedules(world):
    m, c, dev = world
    b, b2 = m.add("A", "127.0.8.2"), m.add("B", "127.0.8.4")
    plan = {"time": "07:30", "days": [0], "blinds": [b["id"]], "pos": 0}
    assert (await c.put("/api/schedules", json={"schedules": [plan]})).status == 200
    for bad in ({"time": "25:00"}, {"days": []}, {"blinds": []}, {"blinds": ["x"]}):
        assert (await c.put("/api/schedules", json={"schedules": [plan | bad]})).status == 400
    assert m.next_run(datetime(2026, 12, 29, 8))["day"] == "2027-01-04"
    await m.run_due(datetime(2026, 12, 29, 7, 30))  # Dienstag
    assert dev["127.0.8.2"].state == "stopped"
    await m.run_due(datetime(2026, 12, 28, 7, 30))  # Montag
    assert dev["127.0.8.2"].state == "closing" and dev["127.0.8.4"].state == "stopped"
    await c.post("/api/all/stop", json={})
    await m.run_due(datetime(2026, 12, 28, 7, 31))
    assert dev["127.0.8.2"].state == "stopped"  # nicht doppelt
    m.last_check = datetime(2026, 12, 28, 7, 28)
    await m.run_due(datetime(2026, 12, 28, 7, 33))
    assert dev["127.0.8.2"].state == "closing"  # nach kurzer Pause nachgeholt
    await c.delete("/api/blinds/" + b["id"], json={})
    assert m.store.schedules == []  # darf nicht zu "alle" werden


async def test_requests_from_other_sites_are_refused(world):
    m, c, dev = world
    assert (await c.post("/api/all/open", json={}, headers={"Origin": "http://evil.example"})).status == 403
    assert (await c.post("/api/all/open", data="x")).status == 415
    assert (await c.post("/api/setup/test", json={"ip": "10.0.0.1"})).status == 400
    assert (await c.post("/api/setup/onboard", json={"ssid": "x; id"})).status == 400
    assert (await c.patch("/api/blinds/nix", json={})).status == 404
    assert (await c.post("/api/import", data="{", headers={"Content-Type": "application/json"})).status == 400
    r = await c.get("/")
    assert r.status == 200 and "Rollläden" in await r.text()


async def test_foreign_mac(world):
    m, c, dev = world
    b = m.add("A", "127.0.8.2", mac="000000000000")
    await until(lambda: m.rt[b["id"]].online is False)
    assert "anderer Shelly" in m.rt[b["id"]].error


def test_import_formats(tmp_path):
    old = {"User": {}, "Blinds": [{"network": {"ssid": "ShellyPlus2PM-X"}, "ip": "192.168.8.2", "name": "",
                                   "uptime": 7, "downtime": 5, "timer": None, "isStopped": True}]}
    assert parse_import(old) == [{"name": "Rollladen 2", "ip": "192.168.8.2", "mac": "", "up": 7, "down": 5}]
    assert parse_import(["192.168.8.9"])[0]["name"] == "Rollladen 9"
    with pytest.raises(ValueError):
        parse_import({"x": 1})
    assert (clean_time(5000), clean_time(None), clean_time("7"), clean_time("nan")) == (5, 30, 7, 30)


def test_store_survives_broken_file(tmp_path):
    s = Store(str(tmp_path))
    s.blinds = [{"id": "1"}]
    s.save(); s.save()
    open(s.path, "w").write("{kaputt")
    assert Store(str(tmp_path)).blinds == [{"id": "1"}]


async def test_internet_connects_only_once():
    calls = []
    w = Wifi(Settings({}))

    async def nmcli(*a, timeout=60):
        calls.append(a)
        if "up" in a:
            assert timeout > int(a[1])  # nmcli darf vor dem Abbruch selbst antworten
            if "falsch-pw" in calls[-2]:
                raise WifiError("Secrets were required")
    w.nmcli = nmcli
    await w.internet_connect("Zuhause", "heim pass;wort")
    add, up, auto = calls[1:]
    assert add[add.index("autoconnect") + 1] == "no" and "up" in up and auto[-2:] == ("connection.autoconnect", "yes")
    with pytest.raises(WifiError, match="Stimmt das Passwort"):
        await w.internet_connect("Zuhause", "falsch-pw")
    assert calls[-1][:2] == ("connection", "delete")


async def test_hotspot_returns_after_failure(monkeypatch):
    calls = []

    class W(Wifi):
        async def nmcli(self, *a, timeout=60):
            calls.append(a)
            if a[-1] == "blindcontrol-setup" and "up" in a:
                raise WifiError("falsch")
            return "Shelly\\:X:70:\nNachbar:90:WPA2\nShellyAP:50:WPA2\n"

    async def fast(_):
        pass
    monkeypatch.setattr("blindcontrol.wifi.asyncio.sleep", fast)
    w = W(Settings({}))
    with pytest.raises(WifiError):
        await w.with_shelly_ap("ShellyX", "", None)
    assert calls[-1][-4:] == ("connection", "up", "id", "blindcontrol-hotspot")
    assert await w.scan() == [{"ssid": "Shelly:X", "signal": 70, "secured": False}]
    assert calls[-1][-3:] == ("up", "id", "blindcontrol-hotspot")
    assert split_terse(r"a\:b:c") == ["a:b", "c"]


def test_installer_role_file():
    path = "image/files/usr/local/lib/blindcontrol/installer.py"
    src = open(path).read().replace("STICK = root_disk()", 'STICK = "sda"')
    ns = {"__name__": "installer"}
    exec(compile(src, path, "exec"), ns)
    text = "# x\r\nrolle=installer\r\nautomatisch=server\r\nhotspot_passwort=geheim123\r\n"
    assert ns["set_role"](text, "server") == "# x\r\nrolle=server\r\nautomatisch=\r\nhotspot_passwort=geheim123\r\n"
    assert "geheim" not in ns["set_role"](text, "repeater")


def test_touch_status():
    """Die Zeile im Installer liest Signale und Stiftleitung richtig ab."""
    import beruehrung
    irq = " 55:          0          0          0          0  bcm2836-timer   1 Edge      arch_timer\n" \
          " 74:          7          1          0          0  pinctrl-bcm2835  25 Edge      spi0.1\n"
    gpio = " gpio-537 (                    |pendown             ) in  %s IRQ ACTIVE LOW\n"
    assert beruehrung.parse(irq, gpio % "hi") == (8, False)
    assert beruehrung.parse(irq, gpio % "lo") == (8, True)
    assert beruehrung.parse("", "") == (None, None)


def test_installer_loose_card(monkeypatch):
    """Eine Karte mit Wackelkontakt laesst die Knoepfe nicht blinken, wird aber gemeldet."""
    path = "image/files/usr/local/lib/blindcontrol/installer.py"
    ns = {"__name__": "installer"}
    exec(compile(open(path).read().replace("STICK = root_disk()", 'STICK = "sda"'), path, "exec"), ns)
    clock, there = [100.0], [None]
    monkeypatch.setattr(ns["time"], "monotonic", lambda: clock[0])
    ns["card"] = lambda: there[0]
    c = {"dev": "mmcblk0", "gb": 32.0, "ok": True, "why": ""}

    def second(card):
        clock[0] += 1
        there[0] = card
        return ns["slot"].look()
    assert second(None) is None
    assert second(c) == c | {"loose": False}
    seen = [second(c if i % 2 else None) for i in range(20)]  # jede Sekunde weg und wieder da
    assert all(s and s["ok"] for s in seen) and not seen[0]["loose"] and seen[-1]["loose"]
    assert [bool(second(None)) for _ in range(8)] == [True] * 5 + [False] * 3  # wirklich herausgenommen
    for _ in range(40):
        last = second(c)
    assert last == c | {"loose": False}  # sitzt wieder fest


async def test_installer_rescues_old_list(tmp_path):
    """Alte Karte der ersten Version, Backup ohne Rolllaeden: beides landet auf dem neuen System."""
    path = "image/files/usr/local/lib/blindcontrol/installer.py"
    ns = {"__name__": "installer"}
    exec(compile(open(path).read().replace("STICK = root_disk()", 'STICK = "sda"'), path, "exec"), ns)
    card, dst, stick = tmp_path / "karte", tmp_path / "ziel", tmp_path / "stick"
    old = {"Blinds": [{"name": "Küche", "ip": "127.0.8.2", "uptime": 21, "downtime": 19}]}
    for folder, text, age in (("home/pi/app/deep/er", json.dumps(old), 50), ("home/pi/.cache", json.dumps({"Blinds": [{"ip": "1"}]}), 0),
                              ("home/pi/leer", '{"Blinds": []}', 0), ("opt/x", "kaputt", 0), ("srv/y", "[1]", 0), ("opt/alt", json.dumps(old).replace("Küche", "Uralt"), 99)):
        (card / folder).mkdir(parents=True)
        (card / folder / "Config.json").write_text(text)
        os.utime(card / folder / "Config.json", (time.time() - age, time.time() - age))
    assert ns["old_config"](str(card)) == str(card / "home/pi/app/deep/er/Config.json")
    assert ns["old_config"](str(tmp_path / "gibtsnicht")) is None
    boot = ns["BOOT"]
    ns["SAVE"] = str(stick / "sicherung")
    (stick / "sicherung").mkdir(parents=True)
    (dst / boot.strip("/")).mkdir(parents=True)
    (dst / boot.strip("/") / "blindcontrol.txt").write_text("hotspot_passwort=\n")
    (stick / "sicherung" / "Config.json").write_text(json.dumps(old))
    make_zip(stick / "backup.zip", {"format": "blindcontrol-backup", "blinds": [], "hotspot": {"passwort": "geheim123"}})
    content = {"blinds": [], "hotspot": {"passwort": "geheim123"}}
    ns["backup_content"] = lambda: content
    ns["BOOT"] = str(stick)
    (dst / str(stick).strip("/")).mkdir(parents=True)
    (dst / str(stick).strip("/") / "blindcontrol.txt").write_text("hotspot_passwort=\n")
    assert ns["take_over"](str(dst), "backup") == ["Backup", "Rollladen-Liste der alten Karte"]
    data, imp = dst / "var/lib/blindcontrol", dst / str(stick).strip("/") / "import.json"
    assert json.loads((data / "hotspot.json").read_text())["passwort"] == "geheim123"
    wifi = await start_world()  # erster Start des neuen Main-Pi
    m = Manager(Settings({"BC_SIM": "1", "BC_IMPORT": str(imp)}), Store(str(data)), wifi)
    await m.start()
    try:
        assert [(b["name"], b["ip"], b["up"], b["down"]) for b in m.store.blinds] == [("Küche", "127.0.8.2", 21, 19)]
    finally:
        await m.stop()
        for d in {*wifi.running, *wifi.at_home}:
            await d.stop()
    imp.unlink()
    content["blinds"] = [{"ip": "127.0.8.3"}]  # Backup mit Rolllaeden hat Vorrang
    assert ns["take_over"](str(dst), "backup") == ["Backup"] and not imp.exists()


VIENNA = {"name": "Wien"}


async def test_internet_detection():
    """Ausgabeformat des echten nmcli; der Hotspot selbst ist kein Weg ins Internet."""
    from blindcontrol.wifi import Wifi, default_route_devices
    head = "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\n"
    table = head + "eth0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\t0\neth0\t000AA8C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\n"
    assert default_route_devices(table) == {"eth0"} and default_route_devices(head) == set()
    w = Wifi(Settings({}))

    async def nmcli(*args, **kw):
        assert args[2] == "DEVICE,TYPE,STATE,CONNECTION"
        return "funk0:wifi:connected:blindcontrol-internet\neth0:ethernet:connected:x\n"
    w.nmcli = nmcli
    assert (await w.internet())["radio"] and (await w.internet())["wlan"]


def test_sun_times(monkeypatch):
    import time
    from datetime import date
    from blindcontrol.sun import sun_times
    monkeypatch.setenv("TZ", "Europe/Vienna")
    time.tzset()
    # Vergleichswerte fuer Wien aus der Bibliothek astral
    for day, rise, down in ((date(2026, 6, 21), "04:54", "20:58"), (date(2026, 12, 21), "07:42", "16:02"),
                            (date(2026, 3, 20), "05:58", "18:06"), (date(2026, 9, 23), "06:42", "18:50")):
        for got, want in zip(sun_times(day, 48.21, 16.37), (rise, down)):
            diff = got.hour * 60 + got.minute - int(want[:2]) * 60 - int(want[3:])
            assert abs(diff) <= 1, (day, got, want)
    assert sun_times(date(2026, 6, 21), 75, 20) == (None, None)


async def test_sun_schedule(world, monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Vienna")
    time.tzset()
    m, c, dev = world
    b = m.add("A", "127.0.8.2")
    plan = {"when": "sunset", "offset": 30, "days": list(range(7)), "all": True, "pos": 0}
    assert (await c.put("/api/schedules", json={"schedules": [plan]})).status == 400  # Standort fehlt
    assert (await c.put("/api/location", json={"lat": 99, "lon": 0})).status == 400
    assert (await c.put("/api/location", json=VIENNA)).status == 200
    assert (await c.put("/api/schedules", json={"schedules": [plan | {"offset": 999}]})).status == 400
    rise = {"when": "sunrise", "limit": "08:00", "days": list(range(7)), "all": True, "pos": 100}
    assert (await c.put("/api/schedules", json={"schedules": [plan, rise]})).status == 200
    day = datetime(2026, 12, 28, 12)
    down = m.fires_at(m.store.schedules[1], day)
    assert abs((down - datetime(2026, 12, 28, 16, 38)).total_seconds()) < 180
    assert m.fires_at(m.store.schedules[0], day).strftime("%H:%M") == "08:00"  # nicht vor 8 Uhr
    await m.run_due(down)
    assert dev["127.0.8.2"].state == "closing"
    assert m.next_run(day)["who"] == "alle"


async def test_old_schedule_format_still_works(world):
    m, c, dev = world
    m.store.schedules = [{"time": "07:30", "days": [0], "all": True, "blinds": [], "pos": 0, "on": True}]
    assert m.next_run(datetime(2026, 12, 28, 7))["time"] == "07:30"


async def test_copy_times(world):
    m, c, dev = world
    a, b, x = m.add("A", "127.0.8.2", 20, 18), m.add("B", "127.0.8.4", 30, 30), m.add("C", "127.0.8.5", 31, 31)
    assert (await c.put("/api/times", json={"blinds": [], "up": 5, "down": 5})).status == 400
    assert (await c.put("/api/times", json={"blinds": [a["id"]], "up": 5})).status == 400
    r = await c.put("/api/times", json={"blinds": [a["id"], b["id"]], "up": 22.5, "down": 19})
    assert r.status == 200
    assert [(q["up"], q["down"]) for q in (a, b, x)] == [(22.5, 19), (22.5, 19), (31, 31)]


async def test_screen_photos_weather(world):
    import base64
    from aiohttp import web
    m, c, dev = world
    seen = []

    async def meteo(request):
        seen.append(dict(request.query))
        return web.json_response({"current": {"temperature_2m": 3.6, "weather_code": 71}, "daily": {
            "time": ["2026-12-28", "2026-12-29"], "weather_code": [71, 0],
            "temperature_2m_max": [4.2, 6.5], "temperature_2m_min": [-1.6, 0]}})
    fake = web.Application()
    fake.router.add_get("/", meteo)
    srv = TestServer(fake)
    await srv.start_server()
    m.s.weather_url = str(srv.make_url("/"))
    await m.update_weather()
    assert not seen  # ohne Standort keine Anfrage
    await c.put("/api/location", json=VIENNA)
    await m.update_weather()
    s = await (await c.get("/api/state")).json()
    assert s["weather"]["text"] == "Schnee" and s["weather"]["temp"] == 4 and s["weather"]["days"][0]["min"] == -2
    assert seen[0]["latitude"] == "48.21"
    await m.update_weather()
    assert len(seen) == 1  # nicht bei jeder Runde
    m.s.weather_url, m.weather_try = "http://127.0.0.1:1/", 0
    await m.update_weather()
    assert m.weather  # Ausfall: letztes Wetter bleibt
    m.weather["at"] -= 4 * 3600
    await m.update_weather()
    assert m.weather is None  # aber nicht ewig
    await srv.close()

    assert (await c.put("/api/screen", json={"mode": "x"})).status == 400
    assert (await c.put("/api/screen", json={"mode": "photos", "after": 2})).status == 200
    assert (await c.post("/api/photos", json={"jpeg": base64.b64encode(b"<script>").decode()})).status == 400
    pic = b"\xff\xd8\xff" + b"x" * 2_000_000
    assert (await c.post("/api/photos", json={"jpeg": base64.b64encode(pic).decode()})).status == 200
    name = (await (await c.get("/api/state")).json())["photos"][0]
    assert await (await c.get("/api/photos/" + name)).read() == pic
    assert (await c.get("/api/photos/..%2fblindcontrol.json")).status in (400, 404)
    await c.delete("/api/photos/" + name, json={})
    assert m.photos.names() == [] and (await c.get("/api/photos/" + name)).status == 404


async def test_measure_times(world):
    m, c, dev = world
    d = dev["127.0.8.2"]
    b = m.add("A", d.ip, 2, 2)  # viel zu kurze Zeiten duerfen die Messung nicht abschneiden
    await until(lambda: m.rt[b["id"]].online and not b.get("sync"))
    url = f"/api/blinds/{b['id']}/"
    assert (await c.post(url + "measured", json={})).status == 400
    assert (await c.post(url + "measure", json={"dir": "?"})).status == 400
    assert (await c.post(url + "measure", json={"dir": "close"})).status == 200
    assert d.cfg["maxtime_close"] > 100 and Store(m.store.path.rsplit("/", 1)[0]).blinds[0]["sync"]
    await asyncio.sleep(3)
    assert d.state == "closing" and d.cfg["maxtime_close"] > 100
    r = await (await c.post(url + "measured", json={})).json()
    assert 2.8 <= r["seconds"] <= 3.4 and d.state == "stopped" and m.rt[b["id"]].pos == 0
    assert (await c.put("/api/times", json={"blinds": [b["id"]], "up": 4, "down": r["seconds"]})).status == 200
    await until(lambda: d.cfg["maxtime_open"] == 4.4)
    # Abbruch durch einen anderen Befehl: alte Zeiten kommen zurueck, keine falsche Messung
    await c.post(url + "measure", json={"dir": "open"})
    await c.post(url + "stop", json={})
    assert (await c.post(url + "measured", json={})).status == 400
    await until(lambda: d.cfg["maxtime_open"] == 4.4)


async def test_position_only_from_shelly(world):
    """Ohne Einmessen wird nichts geraten; danach gilt genau der Wert des Shelly, auch bei Fahrten am Wandtaster."""
    m, c, dev = world
    d = dev["127.0.8.2"]
    b = m.add("A", d.ip)
    r, at = m.rt[b["id"]], lambda p: c.post(f"/api/blinds/{b['id']}/position", json={"pos": p})
    await until(lambda: r.online and not b["sync"])
    assert b["manual"] is False
    await c.post(f"/api/blinds/{b['id']}/close", json={})
    await until(lambda: r.state == "closing")
    await c.post(f"/api/blinds/{b['id']}/stop", json={})
    assert r.pos is None and b["pos"] is None
    x = await at(50)
    assert x.status == 400 and "einmessen" in await x.text()
    assert not (await job(m, c, f"blinds/{b['id']}/calibrate"))["error"]
    assert r.pos == 100 and not b["manual"]
    d.up = d.down = 9  # laenger als der Abstand zweier Abfragen
    assert (await at(50)).status == 200
    await until(lambda: r.state == "stopped" and r.pos == 50)
    d.press(1)
    await until(lambda: r.state == "closing")
    d.press(1)
    await until(lambda: r.state == "stopped" and r.pos == round(d.real) < 50)
    told = d.rpc                       # der Shelly weiss seine Position nicht mehr
    d.rpc = lambda me, p: (told(me, p) | {"current_pos": None}) if me == "Cover.GetStatus" else told(me, p)
    await until(lambda: r.pos is None and b["pos"] is None)
    d.rpc, d.calibrated = told, False  # und nach einem Werksreset wird auch nicht geraten
    await until(lambda: not r.calibrated)
    assert r.pos is None and not b["manual"]
    await c.put("/api/times", json={"blinds": [b["id"]], "up": 9, "down": 9})  # bewusst: Motor ohne Endschalter
    assert b["manual"]


async def test_buttons(world):
    """Jede Tasterart kommt im Shelly an, faehrt wie versprochen und ueberlebt einen Werksreset."""
    m, c, dev = world
    d = dev["127.0.8.2"]
    b = m.add("A", d.ip, 9, 9)
    url = f"/api/blinds/{b['id']}/buttons"
    await until(lambda: m.rt[b["id"]].online and not b.get("sync"))
    assert not any(x[0] == "Input.SetConfig" or "in_mode" in x[1].get("config", {}) for x in d.calls)  # von selbst nichts verstellen
    assert await (await c.get(url)).json() == {"kind": "taster", "swap": False} and "buttons" not in b

    async def choose(kind, swap=False):
        r = await c.put(url, json={"kind": kind, "swap": swap})
        assert r.status == 200, await r.text()
        assert await (await c.get(url)).json() == {"kind": kind, "swap": swap}

    def press(*keys):
        out = []
        for i in keys:
            d.press(i)
            out.append(d.state)
        return out
    d.real = 50.0
    for kind, swap, keys, want in (("taster", False, (0, 0, 1, 1), ["opening", "stopped", "closing", "stopped"]),
                                   ("taster", True, (0, 0, 1, 1), ["closing", "stopped", "opening", "stopped"]),
                                   ("schalter", False, (0, 0, 1, 1), ["opening", "stopped", "closing", "stopped"]),
                                   ("ein", False, (0, 0, 0, 0, 1), ["opening", "stopped", "closing", "stopped", "stopped"]),
                                   ("aus", False, (0, 1), ["stopped", "stopped"])):
        d.last_way = "closing"
        await choose(kind, swap)
        assert press(*keys) == want, kind
    assert (await c.put(url, json={"kind": "?", "swap": False})).status == 400
    assert (await c.put(url, json={"kind": "ein", "swap": 1})).status == 400
    await c.post(f"/api/blinds/{b['id']}/open", json={})
    r = await c.put(url, json={"kind": "ein"})
    assert r.status == 400 and "steht" in await r.text() and d.cfg["in_mode"] == "detached"  # waehrend der Fahrt nicht
    await c.post(f"/api/blinds/{b['id']}/stop", json={})
    await choose("taster")
    told = d.rpc
    def refuse(me, p):
        if me == "Input.SetConfig" and p["config"]["type"] == "switch":
            raise ValueError("Invalid type")
        return told(me, p)
    d.rpc = refuse  # lehnt der Shelly ab, gehen die Taster weiter wie vorher, und niemand versucht es ewig
    assert (await c.put(url, json={"kind": "schalter", "swap": True})).status != 200
    assert await (await c.get(url)).json() == {"kind": "taster", "swap": False} == b["buttons"] and not b["sync"]
    d.rpc = told
    await choose("schalter", True)
    d.profile, d.inputs, d.cfg["in_mode"], d.cfg["swap_inputs"] = "switch", ["button", "button"], "dual", False
    await until(lambda: d.profile == "cover" and d.inputs == ["switch", "switch"] and d.cfg["swap_inputs"] and d.cfg["in_mode"] == "dual" and not b["sync"])


async def test_change_while_syncing(world, monkeypatch):
    """Neue Fahrzeiten, waehrend gerade alte uebertragen werden, duerfen nicht verloren gehen."""
    m, c, dev = world
    d = dev["127.0.8.2"]
    b = m.add("A", d.ip, 20, 20)
    await until(lambda: m.rt[b["id"]].online and not b["sync"])
    real, busy = Shelly.set_times, asyncio.Event()

    async def slow(self, up, down):
        await real(self, up, down)
        busy.set()
        await asyncio.sleep(0.5)
    monkeypatch.setattr(Shelly, "set_times", slow)
    await m.edit(b["id"], {"up": 11, "down": 11})
    await asyncio.wait_for(busy.wait(), 10)
    await m.edit(b["id"], {"up": 30, "down": 30})
    await until(lambda: not b["sync"])
    assert d.cfg["maxtime_close"] == 33 and d.cfg["maxtime_open"] == 33


async def test_jam(world):
    """Die Leistung beim Messen ergibt die Grenze. Klemmt der Motor, haelt der Shelly an und die App sagt es."""
    m, c, dev = world
    d = dev["127.0.8.2"]
    b = m.add("A", d.ip, 9, 9)
    r, url = m.rt[b["id"]], f"/api/blinds/{b['id']}/"
    await until(lambda: r.online and not b.get("sync"))
    assert not d.cfg["obstruction_detection"]["enable"] and m.snapshot()["blinds"][0]["guard"] is None
    for way in ("close", "open"):
        assert (await c.post(url + "measure", json={"dir": way})).status == 200
        await until(lambda: d.real == (0 if way == "close" else 100))
        assert (await c.post(url + "measured", json={})).status == 200
    await until(lambda: not b["sync"])
    g = d.cfg["obstruction_detection"]
    assert g["enable"] and g["power_thr"] == d.watts * 1.25 == m.snapshot()["blinds"][0]["guard"] and g["action"] == "stop"
    assert Store(os.path.dirname(m.store.path)).blinds[0]["power"] == {"close": d.watts, "open": d.watts}
    await c.post(url + "close", json={})  # normale Fahrt: kein Fehlalarm
    await until(lambda: d.real == 0 and r.state == "stopped")
    assert not r.jam
    d.stuck = True
    await c.post(url + "open", json={})
    await until(lambda: r.jam, 5)
    assert d.state == r.state == "stopped" and d.real == 0 and r.pos < 70 and m.faults() >= {"klemmt:" + b["id"]}
    d.stuck = False
    await c.post(url + "open", json={})
    await until(lambda: d.real == 100 and r.state == "stopped")
    assert not r.jam
    # Beim neuen Messen darf die alte Grenze nicht stoeren, danach gilt die neue
    d.watts = 200.0
    for way in ("close", "open"):
        await c.post(url + "measure", json={"dir": way})
        await until(lambda: d.real == (0 if way == "close" else 100))
        await c.post(url + "measured", json={})
    await until(lambda: not b["sync"])
    assert d.cfg["obstruction_detection"]["power_thr"] == 250 and not r.jam
    # Nach einem Werksreset kommt der Klemmschutz mit den Fahrzeiten zurueck
    d.profile, d.cfg["obstruction_detection"] = "switch", {"enable": False, "holdoff": 1, "power_thr": 1000}
    await until(lambda: d.profile == "cover" and d.cfg["obstruction_detection"]["enable"] and not b["sync"])
    assert d.cfg["obstruction_detection"]["power_thr"] == 250


def test_window_sun(monkeypatch):
    from datetime import date

    from blindcontrol.sun import sun_position, window_sun
    # Sonnenhoechststand Wien, 21.6.2027, 10:56 UTC: genau im Sueden, 90 - 48.21 + 23.44 Grad hoch
    azimuth, height = sun_position(1813575360, 48.21, 16.37)
    assert abs(azimuth - 180) < 1.5 and abs(height - 65.2) < 0.2
    monkeypatch.setenv("TZ", "Europe/Vienna")
    time.tzset()
    try:
        summer = {f: window_sun(date(2027, 6, 21), 48.1, 13.66, f) for f in range(0, 360, 45)}
        east, south, west = summer[90][0], summer[180][0], summer[270][0]
        assert east[0].hour in (5, 6) and west[1].hour in (20, 21)
        assert east[0] < south[0] < west[0] and east[1] < south[1] < west[1]
        assert window_sun(date(2026, 12, 21), 48.1, 13.66, 0) == ()  # im Winter keine Sonne im Norden
        assert len(window_sun(date(2027, 3, 28), 48.1, 13.66, 180)) == 1  # Umstellung auf Sommerzeit
    finally:
        monkeypatch.undo()
        time.tzset()


async def test_sun_plans(world, monkeypatch):
    from datetime import datetime, timedelta

    from blindcontrol.sun import window_sun
    m, c, dev = world
    a, b, n = (m.add(x, f"127.0.8.{i}", 1, 1) for x, i in (("Ost", 2), ("West", 4), ("Ohne", 5)))
    for x in (a, b, n):
        dev[x["ip"]].up = dev[x["ip"]].down = 1
        m.rt[x["id"]].pos = 100.0
    plan = {"when": "sun", "days": list(range(7)), "all": True, "blinds": [], "pos": 40, "after": 100}
    put = lambda p: c.put("/api/schedules", json={"schedules": p})
    await c.put("/api/location", json=VIENNA)
    assert (await put([plan])).status == 400  # noch keine Himmelsrichtung
    assert (await c.patch("/api/blinds/" + a["id"], json={"facing": 91})).status == 400
    await c.patch("/api/blinds/" + a["id"], json={"facing": 90})
    await c.patch("/api/blinds/" + b["id"], json={"facing": 270})
    assert (await put([plan | {"after": 101}])).status == 400
    assert (await put([plan])).status == 200
    st = await (await c.get("/api/state")).json()
    assert [x["facing"] for x in st["blinds"]] == [90, 270, None] and st["blinds"][2]["sun"] == []
    day = datetime(2027, 6, 21)
    (e0, e1), = window_sun(day.date(), 48.21, 16.37, 90)
    (w0, w1), = window_sun(day.date(), 48.21, 16.37, 270)
    kinds = sorted((t, k, ids) for t, k, ids, _ in m.events(m.store.schedules[0], day))
    assert kinds == sorted([(e0, "sun", [a["id"]]), (e1, "after", [a["id"]]), (w0, "sun", [b["id"]]), (w1, "after", [b["id"]])])

    async def at(t):
        m.last_check = t - timedelta(seconds=5)
        await m.run_due(t)
        await until(lambda: all(d.state == "stopped" for d in dev.values()))
        await asyncio.sleep(0.8)  # die Abfrage bekommt das Ende der Fahrt mit
    pos = lambda x: m.rt[x["id"]].pos
    await at(e0)
    assert abs(pos(a) - 40) < 12 and pos(b) == 100 and a["shade"] == 40
    await at(e1)
    assert pos(a) == 100 and "shade" not in a
    # von Hand bewegt: bleibt, wie er ist
    await at(w0)
    await m.move(b["id"], "close")
    await until(lambda: pos(b) == 0)
    await at(w1)
    assert pos(b) == 0
    # schon weiter unten: Sonnenschutz hebt ihn nicht an und oeffnet spaeter nicht
    await at(w0)
    await at(w1)
    assert pos(b) == 0
    # "nicht frueher als" und gleichzeitig ein normales Oeffnen: der Sonnenschutz gewinnt
    late = f"{e0 + timedelta(hours=1):%H:%M}"
    assert (await put([plan | {"limit": late}, {"when": "time", "time": late, "days": list(range(7)), "all": True, "pos": 100}])).status == 200
    await at(e0)
    assert pos(a) == 100
    await at(datetime.strptime(f"2027-06-21 {late}", "%Y-%m-%d %H:%M"))
    assert abs(pos(a) - 40) < 12 and pos(n) == 100


async def test_rotation_setting(world):
    m, c, dev = world
    assert (await c.put("/api/screen", json={"rotate": 45})).status == 400
    assert (await c.put("/api/screen", json={"rotate": 90})).status == 200
    await c.put("/api/screen", json={"mode": "clock", "after": 1})
    assert Store(m.store.path.rsplit("/", 1)[0]).settings["screen"] == {"mode": "clock", "after": 1, "rotate": 90, "touch": None}


def load_script(name):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, f"image/files/usr/local/lib/blindcontrol/{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_small_display_without_id(tmp_path, monkeypatch):
    """Displays ohne Kennung bekommen 800 x 480, alle anderen Bildschirme bleiben unberuehrt."""
    sys.path.insert(0, "image/files/usr/local/lib/blindcontrol")
    import schirm
    with open("image/files/usr/lib/firmware/" + schirm.EDID, "rb") as f:
        e = f.read()
    d = e[54:72]
    assert len(e) == 128 and sum(e) % 256 == 0
    assert (d[2] | d[4] >> 4 << 8, d[5] | d[7] >> 4 << 8) == schirm.SIZE
    param, port = tmp_path / "param", tmp_path / "card0-HDMI-A-1"
    port.mkdir()
    monkeypatch.setattr(schirm, "PARAM", str(param))
    monkeypatch.setattr(schirm, "PORTS", str(tmp_path / "card*-HDMI-A-*"))
    for status, edid, want in ((b"connected\n", b"x" * 128, None), (b"disconnected\n", b"", None), (b"connected\n", b"", schirm.SIZE)):
        param.write_text("\n")
        (port / "status").write_bytes(status)
        (port / "edid").write_bytes(edid)
        assert schirm.small() == want
        assert param.read_text() == ("HDMI-A-1:" + schirm.EDID if want else "\n")
    assert (port / "status").read_text() == "detect"
    assert schirm.small() == schirm.SIZE  # beim zweiten Aufruf schon hinterlegt
    param.unlink()
    assert schirm.small() is None
    with open("image/boot/overlays/arx-touch.dtbo", "rb") as f:
        touch = f.read()
    assert (25).to_bytes(4, "big") + (1).to_bytes(4, "big") in touch  # Stiftsignal an GPIO 25, bei Beruehrung auf Masse
    assert "\ndtoverlay=arx-touch\n" in open("image/boot/config.txt").read()
    assert all(len(line) <= 98 for line in open("image/boot/config.txt"))  # mehr liest der Pi nicht


def test_boot_logo_and_rotation(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend("image/files/usr/local/lib/blindcontrol")
    logo, drehen = load_script("logo"), load_script("drehen")
    with open("server/web/logo.png", "rb") as f:
        w, h, rows = logo.read_png(f.read())
    assert w <= 1000 and len(rows) == h and all(len(r) == w for r in rows)
    assert len({c for r in rows for c in r}) > 20
    # Bild und Beruehrung muessen gleich drehen: Bildpunkt (x, y) zeigt, was die Beruehrung dort trifft
    small = (3, 2, [[(v, u, 0) for u in range(3)] for v in range(2)])
    matrix = {"90": "0 -1 1 1 0 0", "180": "-1 0 1 0 -1 1", "270": "0 1 0 -1 0 1"}  # wie gedreht.html, siehe stories.js
    for angle in ("0", "90", "180", "270"):
        pw, ph, out = logo.turn(*small, angle)
        a, b, c, d, e, f = map(int, matrix.get(angle, "1 0 0 0 1 0").split())
        for y in range(ph):
            for x in range(pw):
                px, py = (x + 0.5) / pw, (y + 0.5) / ph
                assert out[y][x] == (int((d * px + e * py + f) * 2), int((a * px + b * py + c) * 3), 0)
    for wide, want in ((1920, w), (800, w // 2), (480, w // 2)):
        assert logo.fit(w, h, rows, wide)[0] == want
    w, h, rows = logo.fit(w, h, rows, 800)
    for bits, size in ((32, 4), (16, 2)):
        data = logo.paint((w, h, rows), 800, 480, bits, 800 * size + 64)
        assert len(data) == 480 * (800 * size + 64)
    with pytest.raises(ValueError):
        logo.paint((w, h, rows), 320, 240, 32, 1280)
    # gewaehlte Drehung schlaegt blindcontrol.txt, Unsinn in der Datei nicht
    drehen.CHOICE = str(tmp_path / "drehung")
    monkeypatch.setenv("BC_ROTATE", "180")
    assert drehen.angle() == "180"
    (tmp_path / "drehung").write_text("90")
    assert drehen.angle() == "90"
    (tmp_path / "drehung").write_text("quer")
    assert drehen.angle() == "180"


async def test_usb_backup(world, tmp_path, monkeypatch):
    m, c, dev = world
    u, stick = load_script("usb"), tmp_path / "stick"
    stick.mkdir()
    u.DIR, u.MNT = m.usb_dir, str(stick)
    disks = []

    def run(cmd, **kw):
        class R:
            returncode, stderr = 0, ""
            stdout = json.dumps({"blockdevices": [{"name": "mmcblk0", "tran": None}] + disks})
        return R
    monkeypatch.setattr(u.subprocess, "run", run)

    async def helper():
        while True:
            if (tmp_path / "usb/auftrag").exists():
                u.main()
            await asyncio.sleep(0.05)
    t = asyncio.create_task(helper())
    try:
        b = m.add("Küche", "127.0.8.2", 21, 19)
        await c.patch("/api/blinds/" + b["id"], json={"facing": 135})
        assert "Kein USB-Stick" in (await job(m, c, "usb/save", {}))["error"]
        disks.append({"tran": "usb", "children": [{"path": "/dev/sda1", "fstype": "ntfs", "mountpoint": None}]})
        assert "FAT32" in (await job(m, c, "usb/save", {}))["error"]
        disks[0]["children"].append({"path": "/dev/sda2", "fstype": "vfat", "label": "BCSTICK", "mountpoint": None})
        assert "kein Backup" in (await job(m, c, "usb/restore", {}))["error"]
        for _ in range(2):
            j = await job(m, c, "usb/save", {})
            assert not j["error"] and "abziehen" in j["text"], j
        assert sorted(p.name for p in stick.iterdir()) == ["backup-alt.zip", "backup.zip"]
        await c.delete("/api/blinds/" + b["id"], json={})
        j = await job(m, c, "usb/restore", {})
        assert not j["error"], j
        assert [(x["name"], x["up"], x["facing"]) for x in m.store.blinds] == [("Küche", 21, 135)]
        assert not (tmp_path / "usb/backup.zip").exists()  # enthaelt das Passwort
    finally:
        t.cancel()


def make_zip(path, settings, files=()):
    import zipfile
    with zipfile.ZipFile(path, "w") as z:
        if settings is not None:
            z.writestr("einstellungen.json", json.dumps(settings))
        for name, data in files:
            z.writestr(name, data)
    return open(path, "rb").read()


async def upload(m, c, data):
    r = await c.post("/api/restore", data=data, headers={"Content-Type": "application/zip"})
    if r.status == 200:
        await until(lambda: not m.job["running"], 40)
    return r.status


async def test_backup_and_restore(world, tmp_path):
    import base64
    import io
    import zipfile
    m, c, dev = world
    a, b = m.add("Küche", "127.0.8.2", 21, 19), m.add("Bad", "127.0.8.4", 11, 9)
    a["power"] = {"close": 98.5, "open": 130.0}
    a["buttons"] = {"kind": "ein", "swap": True}
    await c.put("/api/location", json=VIENNA)
    await c.put("/api/screen", json={"mode": "photos", "after": 10})
    plan = {"when": "sunset", "offset": 30, "days": [0], "all": False, "blinds": [b["id"]], "pos": 0}
    assert (await c.put("/api/schedules", json={"schedules": [plan]})).status == 200
    pic = b"\xff\xd8\xff" + b"p" * 5000
    await c.post("/api/photos", json={"jpeg": base64.b64encode(pic).decode()})
    m.store.save_hotspot("simulation")
    before = json.loads(json.dumps(m.store.dump())) | {"photos": m.photos.names()}
    r = await c.get("/api/backup")
    assert "Arx-Backup-" in r.headers["Content-Disposition"]
    data = await r.read()
    assert json.loads(zipfile.ZipFile(io.BytesIO(data)).read("einstellungen.json"))["hotspot"]["passwort"] == "simulation"

    # alles veraendern, dann zurueck
    await c.delete("/api/blinds/" + b["id"], json={})
    m.add("Neu", "127.0.8.5")
    await c.delete("/api/photos/" + before["photos"][0], json={})
    assert await upload(m, c, data) == 200
    assert not m.job["error"], m.job
    now = m.store.dump()
    assert [(x["id"], x["name"], x["ip"], x["up"], x["down"], x["facing"], x.get("power"), x.get("buttons")) for x in now["blinds"]] == \
           [(x["id"], x["name"], x["ip"], x["up"], x["down"], x["facing"], x.get("power"), x.get("buttons")) for x in before["blinds"]]
    assert now["schedules"] == before["schedules"] and now["settings"] == before["settings"]
    assert m.photos.names() == before["photos"] and open(m.photos.path(before["photos"][0]), "rb").read() == pic
    await until(lambda: m.rt[b["id"]].online)
    assert (await c.post(f"/api/blinds/{b['id']}/open", json={})).status == 200
    assert [f for f in __import__("os").listdir(str(tmp_path)) if f.endswith(".zip")] == []


async def test_bad_backups_change_nothing(world, tmp_path):
    m, c, dev = world
    b = m.add("A", "127.0.8.2")
    before = json.dumps(m.store.dump()["blinds"][0]["name"])
    good = {"format": "blindcontrol-backup", "blinds": [{"id": "x", "name": "B", "ip": "127.0.8.4"}]}
    zp = str(tmp_path / "t.zip")
    for bad in (b"kein zip", make_zip(zp, None), make_zip(zp, {"blinds": []}), make_zip(zp, good | {"blinds": 5}),
                make_zip(zp, good | {"blinds": good["blinds"] + [{"id": "x", "ip": "127.0.8.5"}]})):
        assert await upload(m, c, bad) == 400
    for bad in (good | {"schedules": [{"when": "nie"}]}, good | {"blinds": [{"id": "x", "ip": "8.8.8.8"}]}):
        assert await upload(m, c, make_zip(zp, bad)) == 200
        assert m.job["error"]
    assert json.dumps(m.store.dump()["blinds"][0]["name"]) == before and b["id"] in m.rt
    # fremde Pfade im ZIP landen nirgends, kaputte Einstellungen fallen auf die Vorgabe zurueck
    evil = good | {"settings": {"location": {"lat": "x"}, "screen": {"mode": "?"}}}
    assert await upload(m, c, make_zip(zp, evil, [("../boese.jpg", b"\xff\xd8\xff"), ("fotos/../../x.jpg", b"\xff\xd8\xff")])) == 200
    assert not m.job["error"] and m.photos.names() == [] and m.store.settings["screen"]["mode"] == "both"
    assert (await c.post("/api/restore", data=b"x", headers={"Content-Type": "text/plain"})).status == 415


async def test_restore_password_only_without_shellys(world, tmp_path):
    m, c, dev = world
    zp = str(tmp_path / "t.zip")
    data = make_zip(zp, {"format": "blindcontrol-backup", "blinds": [{"id": "x", "name": "B", "ip": "127.0.8.4"}],
                         "hotspot": {"passwort": "ausdembackup1", "quelle": "app"}})
    b = m.add("A", "127.0.8.2")
    await until(lambda: m.rt[b["id"]].online)
    await upload(m, c, data)
    assert m.wifi.password == "simulation" and "bleibt" in m.job["text"]
    await c.delete("/api/blinds/x", json={})
    await upload(m, c, data)
    assert m.wifi.password == "ausdembackup1" == m.store.load_hotspot()["passwort"]
    # Repeater noch aus: Passwort trotzdem merken, er bekommt es spaeter
    from blindcontrol.wifi import RepeaterGone

    async def gone(password):
        raise RepeaterGone("aus")
    m.wifi.set_password, m.s.repeater_ip = gone, "192.168.10.3"
    await c.delete("/api/blinds/x", json={})
    make_zip(zp, {"format": "blindcontrol-backup", "blinds": [], "hotspot": {"passwort": "ausdembackup2"}})
    await upload(m, c, open(zp, "rb").read())
    assert not m.job["error"] and "sobald er verbunden" in m.job["text"]
    assert m.store.load_hotspot()["passwort"] == "ausdembackup2"
    assert m.repeater_answer("192.168.10.3") == {"hotspot": "ausdembackup2"}


async def test_restore_from_installer(tmp_path):
    wifi = await start_world()
    try:
        make_zip(tmp_path / "restore.zip", {"format": "blindcontrol-backup", "blinds": [{"name": "Alt", "ip": "127.0.8.2", "uptime": 7}]})
        m = Manager(Settings({"BC_SIM": "1"}), Store(str(tmp_path)), wifi)
        await m.start()
        assert [(b["name"], b["up"]) for b in m.store.blinds] == [("Alt", 7)] and not (tmp_path / "restore.zip").exists()
        await m.stop()
    finally:
        for d in {*wifi.running, *wifi.at_home}:
            await d.stop()


def test_wireless_reason():
    """Fehlt das WLAN, steht die letzte Fehlermeldung des Kernels dabei."""
    import funk
    log = "[    3.1] mmc1: new high speed SDIO card\n[    9.2] brcmfmac: probe failed with error -110\n[   10.0] usb 1-1: ok\n"
    assert funk.reason(log).endswith("(brcmfmac: probe failed with error -110)")
    assert funk.reason("") == "Chip meldet sich nicht"


async def test_mute_fault(world, monkeypatch):
    """Eine ausgeblendete Stoerung bleibt still, bis sie einen Tag lang behoben war."""
    m, client = world[:2]
    m.store.settings["repeater"], m.repeater_seen = True, time.monotonic() - 100
    assert "repeater" in m.faults()
    r = await client.put("/api/muted", json={"keys": ["repeater", "gibtsnicht"], "on": True})
    assert r.status == 200 and m.snapshot()["muted"] == ["repeater"]
    assert Store(os.path.dirname(m.store.path)).settings["muted"] == ["repeater"]  # auch nach einem Neustart
    m.forget_muted()
    m.repeater_seen, now = time.monotonic() + 10**6, time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + 80000)
    m.forget_muted()
    assert m.store.settings["muted"] == ["repeater"]
    monkeypatch.setattr(time, "monotonic", lambda: now + 90000)
    m.forget_muted()
    assert m.store.settings["muted"] == []
    for bad in ({"keys": "repeater", "on": True}, {"keys": [1], "on": True}, {"keys": [], "on": 1}):
        assert (await client.put("/api/muted", json=bad)).status == 400


def test_cable_out(tmp_path):
    from blindcontrol.sysinfo import cable_out
    root, net = str(tmp_path) + "/", tmp_path / "sys/class/net"
    for name, parts in (("lo", []), ("funk0", ["device", "wireless"]), ("end0", ["device"])):
        for p in parts or ["x"]:
            (net / name / p).mkdir(parents=True)
        (net / name / "carrier").write_text("1\n")
    assert not cable_out(root)
    (net / "end0/carrier").write_text("0\n")
    assert cable_out(root)
    assert not cable_out(str(tmp_path) + "/leer/")


async def test_separate_networks():
    """Heimnetz im selben Bereich wie der Hotspot: eigene Routentabelle, sonst alles unveraendert."""
    calls, show = [], ["IP4.ADDRESS[1]:192.168.8.171/24\nIP4.GATEWAY:192.168.8.1\n"]

    class W(Wifi):
        async def nmcli(self, *a, timeout=60):
            calls.append(a)
            return show[0] if "show" in a else ""
    w = W(Settings({}))
    assert await w.separate() is True
    assert calls[1][-4:] == ("ipv4.routes", "192.168.8.0/24 table=200, 0.0.0.0/0 192.168.8.1 table=200",
                             "ipv4.routing-rules", "priority 90 from 192.168.8.171 table 200")
    assert calls[2] == ("device", "reapply", "funk0")
    await w.separate()
    assert len(calls) == 4                                  # nur nachgesehen
    show[0] = "IP4.ADDRESS[1]:10.0.0.7/24\nIP4.GATEWAY:10.0.0.1\n"
    assert await w.separate() is False
    assert calls[5][-3:] == ("", "ipv4.routing-rules", "")
    n = len(calls)
    show[0] = ""
    assert await w.separate() is None
    assert len(calls) == n + 1 and w.separated is None


async def test_separate_shellys_apart():
    """Gleicher Adressbereich: Der Weg ueber den Repeater gilt nur noch fuer die Shelly-Steuerung."""
    calls, cable, home = [], ["end0:blindcontrol-lan\n"], ["192.168.8"]

    class W(Wifi):
        async def nmcli(self, *a, timeout=60):
            calls.append(a)
            if "show" in a:
                return f"IP4.ADDRESS[1]:{home[0]}.171/24\nIP4.GATEWAY:{home[0]}.1\n"
            return "funk0:blindcontrol-internet\n" + cable[0] if a[-1] == "device" else ""
    w = W(Settings({"BC_REPEATER_IP": "192.168.10.3", "BC_SCAN_NETS": "192.168.8.1/24,192.168.10.2/24"}))
    await w.separate()
    assert calls[-3][4:] == ("blindcontrol-lan", "ipv4.routes",
                             "192.168.8.0/24 192.168.10.3 table=201, 192.168.33.0/24 192.168.10.3 table=201",
                             "ipv4.routing-rules", "priority 80 from 192.168.10.2 table 201", "ipv4.route-metric", "-1")
    assert calls[-1] == ("device", "reapply", "end0") and w.separated
    w.separated, cable[0] = None, "end0:\n"      # Kabel steckt noch nicht: Profil trotzdem vorbereiten
    await w.separate()
    assert calls[-2][4] == "blindcontrol-lan" and calls[-1][-1] == "device"
    home[0] = "192.168.10"                       # Heimnetz wie das Kabel: dort nur noch der Repeater
    await w.separate()
    assert calls[-2][6].startswith("192.168.10.3/32, 192.168.8.0/24 ") and calls[-2][-2:] == ("ipv4.route-metric", "700")


async def test_short_dropout_is_retried(world, monkeypatch):
    """Antwortet ein Shelly beim Fahrbefehl kurz nicht, faehrt er trotzdem. Ein Stopp dazwischen gewinnt."""
    from blindcontrol import manager
    m, c, dev = world
    b, d = m.add("A", "127.0.8.3"), dev["127.0.8.3"]
    await until(lambda: m.rt[b["id"]].online)
    monkeypatch.setattr(manager, "RETRY", (0.6, 1))
    d.offline_until = time.monotonic() + 0.4
    r = await (await c.post("/api/all/close", json={})).json()
    assert r["failed"] == [] and d.state == "closing"
    await until(lambda: m.rt[b["id"]].online)
    d.offline_until = time.monotonic() + 0.4
    run = asyncio.create_task(c.post("/api/all/open", json={}))
    await asyncio.sleep(0.5)
    await c.post(f"/api/blinds/{b['id']}/stop", json={})
    await run
    await asyncio.sleep(0.5)
    assert d.state == "stopped" and not any(x[0] == "Cover.Open" for x in d.calls)


async def test_apart_is_shown(world):
    """Einstellungen, Internet: ob Arx Heimnetz und Shelly-Netz auseinanderhalten muss."""
    m, c, dev = world
    m.wifi.home, answers = True, [True, False, WifiError("geht nicht")]

    async def separate():
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    m.wifi.separate = separate
    for want in (True, False, "fehler"):
        await m.refresh_net()
        assert (await (await c.get("/api/state")).json())["net"]["apart"] == want


async def test_repeater_status(world, monkeypatch):
    m, c, dev = world
    state = lambda: m.snapshot()["repeater"]
    assert state() is None
    await c.post("/api/repeater", json={})  # der eigene Rechner zaehlt nicht
    assert state() is None
    m.repeater_alive()
    assert state() is True
    m.repeater_seen -= 61
    assert state() is False
    m.repeater_seen = None  # Neustart des Main-Pi: erst Zeit zum Hochfahren
    assert state() is True
    m.started -= 200
    assert state() is False
    # Das Passwort bekommt nur der echte Repeater, und nicht waehrend einer Aenderung
    m.s.repeater_ip = "192.168.10.3"
    monkeypatch.setattr("blindcontrol.manager.cable_out", lambda: False)
    m.repeater_seen = None
    await c.post("/api/repeater", json={})              # fremdes Geraet zaehlt nicht
    assert m.repeater_seen is None
    m.repeater_alive()
    assert state() is True
    monkeypatch.setattr("blindcontrol.manager.cable_out", lambda: True)
    assert state() is False                             # Kabel abgezogen: sofort
    assert m.repeater_answer("192.168.10.3") == {"hotspot": "simulation"} and m.repeater_answer("192.168.10.9") == {}
    m.job["running"] = True
    assert m.repeater_answer("192.168.10.3") == {}
    m.job["running"] = False


async def test_repeater_radio(tmp_path, monkeypatch):
    """Der echte Befehlsweg: Wifi am Main-Pi, HTTP, repeater.py, nmcli."""
    import threading
    from http.server import ThreadingHTTPServer
    from blindcontrol import wifi
    r, calls, active = load_script("repeater"), [], ["altes-pw"]
    r.MAIN, r.STATE = "127.0.0.1", str(tmp_path / "hotspot.json")

    def nmcli(*a, timeout=60):
        calls.append(a)
        if "--rescan" in a:
            return 0, "Shelly\\:X:70:\nNachbar:90:WPA2\n", ""
        if a[-1] == "blindcontrol-setup" and "up" in a:
            return 4, "", "falsch"
        if "wifi-sec.psk" in a and "modify" in a:
            active[0] = a[-1]
        return 0, active[0] + "\n" if "-g" in a else "blindcontrol-hotspot\n" if "--active" in a else "", ""
    r.nmcli = nmcli
    srv = ThreadingHTTPServer(("127.0.0.1", 0), r.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(wifi, "REPEATER_PORT", srv.server_port)
    real = asyncio.sleep
    monkeypatch.setattr(wifi.asyncio, "sleep", lambda t: real(0))
    w = Wifi(Settings({"BC_REPEATER_IP": "127.0.0.1"}))
    try:
        assert await w.scan() == [{"ssid": "Shelly:X", "signal": 70, "secured": False}]
        assert calls[-1][-4:] == ("connection", "up", "id", "blindcontrol-hotspot")
        with pytest.raises(WifiError, match="falsch"):
            await w.with_shelly_ap("Shelly:X", "geheim-123", None)
        assert calls[-1][-4:] == ("connection", "up", "id", "blindcontrol-hotspot")
        await w.set_password("neu-4711-abc")
        assert active == ["neu-4711-abc"]
        with pytest.raises(WifiError, match="lehnt"):
            await w.radio("connection", "delete", "id", "blindcontrol-lan")
        n = len(calls)
        r.MAIN = "192.168.10.2"  # fremder Absender
        with pytest.raises(WifiError, match="lehnt"):
            await w.radio("connection", "up", "id", "blindcontrol-hotspot")
        assert len(calls) == n
    finally:
        srv.shutdown()
        srv.server_close()
    with pytest.raises(WifiError, match="antwortet nicht"):  # Kabel ab: sofort eine klare Meldung
        await w.scan()
    ok = r.allowed
    assert not ok(["general", "hostname", "x", "y"]) and not ok("connection up") and not ok([]) and not ok(["connection", "up", "id", "x"])
    assert not ok(["connection", "delete", "id", "blindcontrol-hotspot"]) and not ok(["connection", "modify", "--temporary", "id", "blindcontrol-hotspot", "ipv4.method", "auto"])
    r.use_password("vom-main-pi-1")  # frisch installierter Repeater uebernimmt es
    assert active == ["vom-main-pi-1"] and json.load(open(r.STATE))["passwort"] == "vom-main-pi-1"
    n = len(calls)
    r.use_password("vom-main-pi-1")
    r.use_password("kurz")
    r.use_password(None)
    assert len(calls) == n + 1 and json.load(open(r.STATE))["passwort"] == "vom-main-pi-1"
    active[0], r.last_command[0] = "x", -1000.0
    r.keep_hotspot()
    assert "up" not in calls[-1]  # laeuft schon
    assert r.wlan == ["In Ordnung"]
    fine = r.nmcli
    r.nmcli = lambda *a, **k: (0, "", "") if "--active" in a else (4, "", "kein Geraet")
    r.keep_hotspot()
    assert r.wlan == ["Hotspot startet nicht (kein Geraet)"]
    r.nmcli = fine


def test_sysinfo(tmp_path):
    from blindcontrol.sysinfo import System, clean
    def put(p, v):
        (tmp_path / p).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / p).write_text(v)
    s = System("2.0.1", str(tmp_path), str(tmp_path) + "/")
    i = s.read()  # fehlende Dateien duerfen nie stoeren
    assert i["temp"] is None and not i["hot"] and not i["low"] and i["uptime"] is None and i["free"] > 0
    put("proc/uptime", "7265.12 100.0\n")
    put("proc/meminfo", "MemTotal: 1000 kB\nMemFree: 1 kB\nMemAvailable: 600 kB\n")
    put("proc/device-tree/model", "Raspberry Pi 3 Model B Rev 1.2\0")
    put("sys/class/hwmon/hwmon1/name", "rpi_volt\n")
    put("sys/class/hwmon/hwmon1/in0_lcrit_alarm", "0\n")
    s.watch()
    for raw, temp, hot in (("48312", 48, False), ("75000", 75, True), ("72000", 72, True), ("69000", 69, False), ("74000", 74, False)):
        put("sys/class/thermal/thermal_zone0/temp", raw + "\n")
        i = s.read()
        assert (i["temp"], i["hot"]) == (temp, hot)
    assert i["uptime"] == 7260 and i["mem"] == 40 and i["model"] == "Raspberry Pi 3 Model B Rev 1.2" and not i["low"]
    put("sys/class/hwmon/hwmon1/in0_lcrit_alarm", "1\n")
    s.watch()
    put("sys/class/hwmon/hwmon1/in0_lcrit_alarm", "0\n")
    s.watch()
    assert s.read()["low"]  # bleibt kurz sichtbar
    s.low_at -= 601
    assert not s.read()["low"]
    assert clean(i) == i | {"wlan": ""}
    bad = clean({"temp": "<b>", "uptime": -1, "free": True, "mem": float("nan"), "model": 5, "version": "x" * 500, "hot": 1, "ip": "x"})
    assert bad == dict.fromkeys(("temp", "uptime", "free", "total", "mem")) | {"model": "", "version": "x" * 60, "wlan": "", "hot": False, "low": False}


async def test_system_info(world):
    m, c, dev = world
    s = (await (await c.get("/api/state")).json())["system"]
    assert s["repeater"] is None and s["main"]["version"] and s["main"]["free"] > 0
    assert (await c.post("/api/repeater", json={"temp": 50})).status == 200
    assert m.repeater_info is None  # der eigene Rechner zaehlt nicht
    assert (await c.post("/api/repeater", json=[1])).status == 400
    m.set_repeater_info({"temp": 51, "version": "2.0.1"}, "192.168.10.3")
    m.repeater_alive()
    s = (await (await c.get("/api/state")).json())["system"]["repeater"]
    assert s["temp"] == 51 and s["ip"] == "192.168.10.3"


async def test_internet(world):
    m, c, dev = world
    j = await job(m, c, "internet/scan")
    assert j["results"][0]["ssid"] == "Zuhause"
    j = await job(m, c, "internet/connect", {"ssid": "Zuhause", "password": "falsch123"})
    assert "Passwort" in j["error"] and not m.net["ssid"]
    j = await job(m, c, "internet/connect", {"ssid": "Zuhause", "password": "richtig1"})
    assert not j["error"] and m.net["wlan"] and m.net["ssid"] == "Zuhause"
    assert "richtig1" not in await (await c.get("/api/state")).text()
    assert b"richtig1" not in await (await c.get("/api/backup")).read()
    await c.post("/api/internet/forget", json={})
    assert not m.net["wlan"] and not m.net["ssid"]


@pytest.fixture
def updater(tmp_path):
    """Echter Updater gegen einen lokalen Webserver und echte Serverprozesse."""
    import functools
    import hashlib
    import http.server
    import os
    import shutil
    import socket
    import subprocess
    import sys
    import threading
    app, www = tmp_path / "opt/blindcontrol", tmp_path / "www"
    www.mkdir()
    shutil.copytree("server", app / "a/server", ignore=shutil.ignore_patterns("__pycache__"))
    os.symlink("a", app / "aktuell")
    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(www)))
    threading.Thread(target=web.serve_forever, daemon=True).start()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    script = tmp_path / "restart.sh"
    script.write_text(f"""#!/bin/bash
[ -f {tmp_path}/pid ] && P=$(cat {tmp_path}/pid) && kill $P && while kill -0 $P 2>/dev/null; do sleep 0.1; done
cd {app}/aktuell
env BC_PORT={port} BC_DATA={tmp_path}/data BC_SCAN_NETS=127.0.9.0/30 PYTHONPATH={app}/aktuell/server \
  {sys.executable} -m blindcontrol >> {tmp_path}/log 2>&1 &
echo $! > {tmp_path}/pid
""")
    env = os.environ | {"BC_ROOT": str(tmp_path), "BC_UPDATE_URL": f"http://127.0.0.1:{web.server_port}",
                        "BC_UPDATE_SERVER": f"http://127.0.0.1:{port}", "BC_UPDATE_WAIT": "6",
                        "BC_UPDATE_RESTART": f"bash {script}"}

    class U:
        link, status = app / "aktuell", tmp_path / "var/lib/blindcontrol-update/status.json"

        def publish(self, version, breakage=None, digest=None):
            src = tmp_path / "src"
            shutil.rmtree(src, ignore_errors=True)
            shutil.copytree(app / "a/server", src / "server", ignore=shutil.ignore_patterns("__pycache__"))
            init = src / "server/blindcontrol/__init__.py"
            init.write_text(f'__version__ = "{version}"\n')
            if breakage:
                with open(src / "server/blindcontrol" / breakage[0], "a") as f:
                    f.write(breakage[1])
            subprocess.run(["tar", "-czf", www / "blindcontrol-app.tar.gz", "-C", src, "server"], check=True)
            real = hashlib.sha256((www / "blindcontrol-app.tar.gz").read_bytes()).hexdigest()
            (www / "version.json").write_text(json.dumps({"version": version, "sha256": digest or real}))

        def run(self):
            subprocess.run([sys.executable, "image/files/usr/local/lib/blindcontrol/update.py"], env=env, check=True)
            return json.loads(self.status.read_text())

        def restart(self):
            subprocess.run(["bash", script])

        def running(self):
            import time
            import urllib.request
            for _ in range(40):
                try:
                    return json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=2))["version"]
                except OSError:
                    time.sleep(0.2)
    u = U()
    u.restart()
    assert u.running() == "2.0.0"
    yield u
    subprocess.run(["bash", "-c", f"kill $(cat {tmp_path}/pid)"])
    web.shutdown()


def test_update_ab(updater):
    import os
    u = updater
    assert "Noch keine Version" in u.run()["check"]
    u.publish("2.0.1", digest="0" * 64)                 # beschaedigter Download
    assert "fehlgeschlagen" in u.run()["check"] and u.running() == "2.0.0"
    u.publish("2.0.1")
    assert "2.0.1 eingespielt" in u.run()["last"]
    assert u.running() == "2.0.1" and os.readlink(u.link) == "b"
    u.publish("2.0.0")                                  # nie auf eine aeltere Version
    u.run()
    assert u.running() == "2.0.1"


def test_update_rolls_back(updater):
    import os
    u = updater
    u.publish("2.1.0", ("config.py", "\nSyntaxfehler hier\n"))   # laesst sich nicht laden
    assert "fehlerhaft" in u.run()["last"] and os.readlink(u.link) == "a"
    u.publish("2.2.0", ("manager.py", "\nasync def _x(self):\n    raise SystemExit(1)\nManager.start = _x\n"))
    st = u.run()                                        # laedt, stuerzt aber beim Start ab
    assert "wiederhergestellt" in st["last"] and u.running() == "2.0.0" and st["bad"] == ["2.1.0", "2.2.0"]
    u.run()
    assert os.readlink(u.link) == "a"                   # kaputte Version wird nicht erneut versucht
    u.publish("2.3.0")
    assert "2.3.0 eingespielt" in u.run()["last"]


def test_update_after_power_loss(updater):
    import os
    u = updater
    u.publish("2.0.1")
    u.run()
    # Stromausfall direkt nach dem Umschalten auf eine Version, die nicht startet
    broken = u.link.parent / "a/server/blindcontrol/__main__.py"
    broken.write_text("raise SystemExit(1)\n")
    os.remove(u.link)
    os.symlink("a", u.link)
    st = json.loads(u.status.read_text()) | {"pending": {"to": "2.9.9", "back": "b"}}
    u.status.write_text(json.dumps(st))
    u.restart()
    assert "wiederhergestellt" in u.run()["last"] and u.running() == "2.0.1"


async def test_places(world):
    m, c, _ = world
    asked = []

    async def answer(request):
        asked.append(request.query["name"])
        return web.json_response({"results": [{"name": "Kleindorf", "latitude": 48.123456, "longitude": 13.6,
                                               "admin1": "Oberösterreich", "country": "Österreich"}]} if asked[-1] != "xx" else {})
    app = web.Application()
    app.router.add_get("/", answer)
    srv = TestServer(app)
    await srv.start_server()
    m.s.places_url = str(srv.make_url("/"))
    get = lambda q: c.get("/api/places", params={"q": q})
    r = await (await get("Kleind")).json()
    assert r == {"online": True, "places": [{"name": "Kleindorf", "lat": 48.1235, "lon": 13.6, "info": "Oberösterreich, Österreich"}]}
    p = r["places"][0]
    assert (await c.put("/api/location", json=p)).status == 200
    assert m.store.settings["location"] == {"name": "Kleindorf", "lat": 48.1235, "lon": 13.6}
    assert (await (await get("xx")).json())["places"] == []
    assert len((await (await get("")).json())["places"]) > 50 and asked == ["Kleind", "xx"]
    await srv.close()
    r = await (await get("wels")).json()  # ohne Internet
    assert r["online"] is False and [x["name"] for x in r["places"]] == ["Wels"]


async def test_diagnose(world, tmp_path, monkeypatch):
    """Vom Knopf bis zur Datei, mit dem Repeater und ohne Passwoerter."""
    import io
    import threading
    import zipfile
    from http.server import ThreadingHTTPServer
    m, c, dev = world
    u, r = load_script("usb"), load_script("repeater")
    d, stick, root = u.diagnose, tmp_path / "stick", tmp_path / "wurzel"
    stick.mkdir()
    (root / "var/lib/blindcontrol").mkdir(parents=True)
    (root / "run/blindcontrol").mkdir(parents=True)
    (root / "var/lib/blindcontrol/hotspot.json").write_text('{"passwort": "ganz-geheim-1", "txt": "alt-geheim-2"}')
    (root / "var/lib/blindcontrol/internet.json").write_text('{"ssid": "Daheim", "passwort": "heim-geheim-3"}')
    (root / "run/blindcontrol/env").write_text('BC_REPEATER_IP="127.0.0.1"\n')
    (root / "run/blindcontrol/funk.txt").write_text("bereit")
    log = "hallo ganz-geheim-1 heim-geheim-3 alt-geheim-2\npsk=anderes-geheim-4 ende"
    for mod in (d, r.diagnose):
        monkeypatch.setattr(mod, "ROOT", str(root))
        monkeypatch.setattr(mod, "run", lambda cmd: log)
    r.MAIN = "127.0.0.1"
    srv = ThreadingHTTPServer(("127.0.0.1", 0), r.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    fetch = d.from_repeater
    monkeypatch.setattr(d, "from_repeater", lambda ip: fetch(ip, srv.server_port))
    u.DIR, u.MNT = m.usb_dir, str(stick)
    monkeypatch.setattr(u, "partition", lambda: "/dev/sda1")

    class Done:
        returncode, stderr = 0, ""
    monkeypatch.setattr(u, "subprocess", type("P", (), {"run": staticmethod(lambda *a, **k: Done), "CalledProcessError": OSError}))

    async def helper():
        while True:
            if (tmp_path / "usb/auftrag").exists():
                await asyncio.to_thread(u.main)
            await asyncio.sleep(0.05)
    t = asyncio.create_task(helper())

    def check(data):
        z = zipfile.ZipFile(io.BytesIO(data))
        texts = {n: z.read(n).decode() for n in z.namelist()}
        assert {"main/protokoll.txt", "main/app.json", "main/zustand.txt", "repeater/kernel.txt"} <= set(texts), texts.keys()
        assert "geheim" not in "".join(texts.values()) and "hallo" in texts["repeater/protokoll.txt"]
        assert "bereit" in texts["main/zustand.txt"] and "location" not in json.loads(texts["main/app.json"])
    try:
        a = await c.post("/api/diagnose", json={})
        assert a.status == 200
        check(await a.read())
        j = await job(m, c, "usb/report", {})
        assert not j["error"] and "abziehen" in j["text"], j
        files = list(stick.iterdir())
        assert len(files) == 1 and files[0].name.startswith("Arx-Diagnose-")
        check(files[0].read_bytes())
        assert not (tmp_path / "usb/diagnose.zip").exists() and not (tmp_path / "usb/zustand.json").exists()
        srv.shutdown(); srv.server_close()
        a = await c.post("/api/diagnose", json={})
        assert "repeater/nicht-erreichbar.txt" in zipfile.ZipFile(io.BytesIO(await a.read())).namelist()
    finally:
        t.cancel()


async def test_ssh(world, tmp_path, monkeypatch):
    m, c, _ = world
    u, calls = load_script("usb"), []
    u.DIR, m.ssh_pid = m.usb_dir, str(tmp_path / "sshd.pid")

    def run(cmd, input="", **kw):
        calls.append((cmd[0], input))
        if cmd[:2] == ["systemctl", "start"]:
            (tmp_path / "sshd.pid").write_text("1")
        if cmd[:2] == ["systemctl", "stop"]:
            (tmp_path / "sshd.pid").unlink()
    monkeypatch.setattr(u.subprocess, "run", run)

    async def helper():
        while True:
            if (tmp_path / "usb/auftrag").exists():
                assert os.stat(tmp_path / "usb/auftrag").st_mode & 0o77 == 0
                u.main()
            await asyncio.sleep(0.05)
    t = asyncio.create_task(helper())
    try:
        assert m.snapshot()["ssh"] is False
        a = await (await c.put("/api/ssh", json={"on": True})).json()
        assert len(a["password"]) == 14 and ("chpasswd", f"pi:{a['password']}\n") in calls and m.snapshot()["ssh"]
        assert a["password"] not in json.dumps(m.snapshot())
        b = await (await c.put("/api/ssh", json={"on": False})).json()
        assert b["password"] == "" and calls[-1][0] == "passwd" and not m.snapshot()["ssh"]
        assert (await c.put("/api/ssh", json={"on": 1})).status == 400
        with pytest.raises(u.Problem):
            u.ssh("boese\nroot:x")
    finally:
        t.cancel()


async def test_usb_start(world, tmp_path, monkeypatch):
    """Freischalten des 3B: nur einmal in die config.txt, Neustart, danach Pruefung im Chip."""
    m, c, _ = world
    u, calls, otp = load_script("usb"), [], ["1020000a"]
    u.DIR, u.CONFIG = m.usb_dir, str(tmp_path / "config.txt")
    (tmp_path / "config.txt").write_text("[pi3]\ndtoverlay=x\n[all]\n")
    monkeypatch.setattr(u, "firmware", lambda cmd: f"16:00280000\n17:{otp[0]}\n18:{otp[0]}\n")
    monkeypatch.setattr(u.subprocess, "run", lambda cmd, **kw: calls.append(cmd))

    async def helper():
        while True:
            if (tmp_path / "usb/auftrag").exists():
                u.main()
            await asyncio.sleep(0.05)
    t = asyncio.create_task(helper())
    try:
        for _ in range(2):
            j = await job(m, c, "usb/start")
            assert not j["error"] and "startet gleich neu" in j["text"], j
        assert len(calls) == 2 and calls[0][-1] == "reboot"
        text = (tmp_path / "config.txt").read_text()
        assert text.startswith("[pi3]\ndtoverlay=x\n[all]\n") and text.endswith("[all]\nprogram_usb_boot_mode=1\n")
        assert text.count("program_usb") == 1 and not (tmp_path / "config.txt.neu").exists()
        mark = tmp_path / "usb/freischalten"
        assert mark.exists()
        m.start_job("usb", m.job_usb_start_result)  # nach dem Neustart, Chip noch gesperrt
        await until(lambda: not m.job["running"])
        assert "nicht geklappt" in m.job["error"] and not mark.exists()
        mark.write_text("")
        otp[0] = "3020000a"
        m.start_job("usb", m.job_usb_start_result)
        await until(lambda: not m.job["running"])
        assert not m.job["error"] and m.job["text"].startswith("Freigeschaltet")
        assert "nichts zu tun" in (await job(m, c, "usb/start"))["text"] and len(calls) == 2
        otp[0] = "?"
        assert "nicht auslesen" in (await job(m, c, "usb/start"))["error"]
        b = m.add("Küche", "127.0.8.2", 21, 19)
        m.rt[b["id"]].state = "opening"
        assert "stehen" in (await job(m, c, "usb/start"))["error"] and len(calls) == 2
        m.rt[b["id"]].state = "stopped"

        def old(order):
            raise u.Problem("Unbekannter Auftrag")
        monkeypatch.setattr(u, "work", old)
        assert "neu installieren" in (await job(m, c, "usb/start"))["error"]
    finally:
        t.cancel()


@pytest.mark.parametrize("works", [True, False])
def test_hotspot_one_auth(tmp_path, monkeypatch, works):
    """Der Hotspot bietet nur WPA2-PSK an. Vertraegt der Chip das nicht, bleibt der Hotspot von vorher."""
    import socket
    import threading
    monkeypatch.syspath_prepend(os.path.dirname(load_script("diagnose").__file__))
    u, seen, up = load_script("repeater"), [], []
    net = {"mode": "2", "key_mgmt": "WPA-PSK WPA-PSK-SHA256", "on": True}
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(str(tmp_path / "funk0"))

    def serve():
        while True:
            d, who = srv.recvfrom(4096)
            c = d.decode().split(" ")
            seen.append(c[0])
            if c[0] == "LIST_NETWORKS":
                a = "network id / ssid / bssid / flags\n0\tShellyAP\tany\t[CURRENT]\n"
            elif c[0] == "GET_NETWORK":
                a = net[c[2]]
            elif c[0] == "SET_NETWORK":
                a = "OK\n"
                net[c[2]] = " ".join(c[3:])
            elif c[0] == "STATUS":
                a = "ssid=ShellyAP\nwpa_state=" + ("COMPLETED" if net["on"] else "SCANNING") + "\n"
            else:
                a, net["on"] = "OK\n", c[0] == "SELECT_NETWORK" and works
            srv.sendto(a.encode(), who)
    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setattr(u, "REPLY", str(tmp_path))
    monkeypatch.setattr(u, "SUPPLICANT", str(tmp_path / "funk0"))
    monkeypatch.setattr(u.time, "sleep", lambda s: None)
    monkeypatch.setattr(u, "nmcli", lambda *a, **k: up.append(a) or (0, "blindcontrol-hotspot\n", ""))
    u.keep_hotspot()
    assert net["key_mgmt"] == "WPA-PSK" and u.wlan[0] == "In Ordnung"
    assert [c for c in seen if c in ("DISABLE_NETWORK", "SET_NETWORK", "SELECT_NETWORK")] == ["DISABLE_NETWORK", "SET_NETWORK", "SELECT_NETWORK"]
    assert ("--wait", "30", "connection", "up", "id", "blindcontrol-hotspot") in up or works
    n = seen.count("DISABLE_NETWORK")
    net["key_mgmt"] = "WPA-PSK" if works else "WPA-PSK WPA-PSK-SHA256"
    u.keep_hotspot()                                   # kein zweites Mal
    assert seen.count("DISABLE_NETWORK") == n
    net.update(mode="0", key_mgmt="WPA-PSK WPA-PSK-SHA256")
    u.plain_auth[0] = True
    u.keep_hotspot()                                   # gerade mit einem neuen Shelly verbunden: Finger weg
    assert seen.count("DISABLE_NETWORK") == n
    monkeypatch.setattr(u, "SUPPLICANT", str(tmp_path / "weg"))
    u.keep_hotspot()                                   # Dienst fehlt: kein Absturz
    assert u.wlan[0] == "In Ordnung" and not [f for f in os.listdir(tmp_path) if f.startswith("wlan-")]


def test_firmware_message(monkeypatch):
    """Aufbau wie im Original vcgencmd von Raspberry Pi."""
    import struct
    u, seen = load_script("usb"), []

    def ioctl(fd, nr, buf):
        seen.append((nr, bytes(buf)))
        buf[24:24 + 13] = b"17:3020000a\n\0"
    monkeypatch.setattr(u.os, "open", lambda *a: 99)
    monkeypatch.setattr(u.os, "close", lambda fd: None)
    monkeypatch.setattr(u.fcntl, "ioctl", ioctl)
    assert u.usb_start() is True
    nr, buf = seen[0]
    assert nr == 0xC0086400 and len(buf) == 4 * (4096 // 4 + 7)
    assert struct.unpack("=6I", buf[:24]) == (len(buf), 0, 0x30080, 4100, 0, 0) and buf[24:33] == b"otp_dump\0"


def test_repeater_update(tmp_path):
    """Der Repeater holt sich die am Main-Pi laufende Version ueber das LAN-Kabel, eine kaputte nimmt er zurueck."""
    import shutil
    import socket
    import subprocess
    import urllib.error
    import urllib.request

    def free():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]
    main_port, rep_port = free(), free()
    main_app, root = tmp_path / "main", tmp_path / "rep"
    app = root / "opt/blindcontrol"

    def slot(path, version):
        shutil.rmtree(path, ignore_errors=True)
        shutil.copytree("server", path / "server", ignore=shutil.ignore_patterns("__pycache__"))
        (path / "server/blindcontrol/__init__.py").write_text(f'__version__ = "{version}"\n')
        subprocess.run(["image/programme.sh", str(path)], check=True)
    slot(app / "a", "2.0.1")
    os.symlink("a", app / "aktuell")
    (root / "run/blindcontrol").mkdir(parents=True)
    (root / "run/blindcontrol/rolle-repeater").touch()
    runner = tmp_path / "runner.py"
    runner.write_text(f"""import sys
sys.path[:0] = ["{app}/aktuell/programme", "{app}/aktuell/server"]
import repeater
from blindcontrol import __version__
repeater.version[0] = __version__
repeater.ThreadingHTTPServer(("127.0.0.1", {rep_port}), repeater.Handler).serve_forever()
""")
    restart = tmp_path / "restart.sh"
    restart.write_text(f"[ -f {tmp_path}/pid ] && kill $(cat {tmp_path}/pid) 2>/dev/null; sleep 0.3\n"
                       f"{sys.executable} -B {runner} >> {tmp_path}/log 2>&1 &\necho $! > {tmp_path}/pid\n")
    get = lambda url: json.load(urllib.request.urlopen(url, timeout=2))

    def wait(url):
        for _ in range(60):
            try:
                return get(url)["version"]
            except OSError:
                time.sleep(0.2)

    def main_pi(version, breakage=""):
        slot(main_app, version)
        with open(main_app / "programme/repeater.py", "a") as f:
            f.write(breakage)
        p = subprocess.Popen([sys.executable, "-B", "-m", "blindcontrol"], env=os.environ | {
            "PYTHONPATH": str(main_app / "server"), "BC_PORT": str(main_port), "BC_DATA": str(tmp_path / "data"),
            "BC_SCAN_NETS": "127.0.9.0/30", "BC_APP_DIR": str(main_app), "BC_UPDATE_STATE": str(tmp_path / "status.json")})
        assert wait(f"http://127.0.0.1:{main_port}/api/state") == version
        return p

    def update():
        subprocess.run([sys.executable, "image/files/usr/local/lib/blindcontrol/update.py"], check=True, env=os.environ | {
            "BC_ROOT": str(root), "BC_UPDATE_URL": f"http://127.0.0.1:{main_port}/api/paket", "BC_UPDATE_WAIT": "6",
            "BC_UPDATE_SERVER": f"http://127.0.0.1:{rep_port}", "BC_UPDATE_RESTART": f"bash {restart}"})
        return json.loads((root / "var/lib/blindcontrol-update/status.json").read_text())
    running = lambda: wait(f"http://127.0.0.1:{rep_port}/api/state")
    subprocess.run(["bash", str(restart)])
    p = None
    try:
        assert running() == "2.0.1"
        p = main_pi("2.0.2")
        (tmp_path / "status.json").write_text('{"pending": {"to": "2.0.2", "back": "a"}}')
        with pytest.raises(urllib.error.HTTPError):  # noch nicht bewaehrt
            get(f"http://127.0.0.1:{main_port}/api/paket/version.json")
        assert update().get("last") is None and running() == "2.0.1"
        (tmp_path / "status.json").write_text("{}")
        assert "2.0.2 eingespielt" in update()["last"] and running() == "2.0.2"
        for version, bad in (("2.0.3", "\nraise SystemExit(1)\n"), ("2.0.4", "\nHandler.do_GET = lambda self: self.reply(500, {})\n")):
            p.terminate(); p.wait()
            p = main_pi(version, bad)
            st = update()
            assert version in st["bad"] and running() == "2.0.2", st
        assert "wiederhergestellt" in st["last"]
    finally:
        if p:
            p.terminate()
        subprocess.run(["bash", "-c", f"kill $(cat {tmp_path}/pid)"])


async def test_touch_correction(world):
    m, c, _ = world
    good = [1.05, 0.01, -0.02, 0.0, 0.98, 0.01]
    assert (await c.put("/api/screen", json={"touch": good})).status == 200
    assert (await c.put("/api/screen", json={"after": 10})).status == 200
    assert m.store.settings["screen"]["touch"] == good
    for bad in ([3, 0, 0, 0, 1, 0], [1, 0, 0], "x", [1, 0, None, 0, 1, 0]):
        assert (await c.put("/api/screen", json={"touch": bad})).status == 400
    assert m.store.settings["screen"]["touch"] == good


async def test_repeater_wlan_fault(world):
    m, c, _ = world
    m.repeater_alive()
    m.set_repeater_info({"model": "Pi", "wlan": "In Ordnung"}, "192.168.10.3")
    assert "wlan:repeater" not in m.faults()
    m.set_repeater_info({"model": "Pi", "wlan": "Chip meldet sich nicht"}, "192.168.10.3")
    assert "wlan:repeater" in m.faults() and m.repeater_info["wlan"] == "Chip meldet sich nicht"


def test_shellys_only_behind_repeater():
    """Shellys werden nur mit der Adresse des LAN-Kabels angesprochen, nie im Heimnetz."""
    env = {"BC_REPEATER_IP": "192.168.10.3", "BC_SCAN_NETS": "192.168.8.1/24,192.168.10.2/24"}
    assert Settings(env).lan_ip == "192.168.10.2"
    assert Settings({}).lan_ip == "" and Settings(env | {"BC_SIM": "1"}).lan_ip == ""


def test_label():
    from blindcontrol.store import label
    assert label({"name": "Wohnzimmer", "facing": 90}) == "Wohnzimmer Ost" and label({"name": "Bad", "facing": None}) == "Bad"
    assert label({"name": "Küche Ost", "facing": 90}) == "Küche Ost" and label({"name": "Küche Ost", "facing": 135}) == "Küche Ost Südost"


async def test_repeater_hot(world):
    m, _, _ = world
    for temp, hot in ((74, False), (75, True), (71, True), (69, False)):
        m.set_repeater_info({"temp": temp, "hot": False}, "192.168.10.3")
        assert m.repeater_info["hot"] is hot


async def test_home(world):
    """Alle ganz auf bis zum Anschlag, auch mit viel zu kurzer Fahrzeit. Nicht Erreichbare werden gemeldet, nichts umgestellt."""
    m, c, dev = world
    d = dev["127.0.8.2"]
    d.real, d.up = 0, 4
    a, gone = m.add("A", d.ip, 1, 1), m.add("Weg", "127.0.8.99", 1, 1)
    await until(lambda: m.rt[a["id"]].online and not a.get("sync") and m.rt[gone["id"]].online is False)
    r = await (await c.post("/api/setup/home", json={})).json()
    assert r["failed"] == ["Weg: nicht erreichbar"] and d.state == "opening" and d.cfg["maxtime_open"] > 100
    await asyncio.sleep(3)
    assert d.state == "opening"                             # die eingestellte 1 s haelt ihn nicht auf
    await c.post("/api/all/stop", json={})
    await until(lambda: d.cfg["maxtime_open"] == 1.1)       # danach gelten wieder die eingestellten Zeiten
    m.rt[a["id"]].profile = "switch"
    with pytest.raises(ValueError, match="noch nicht"):
        await m.home(a["id"])
    assert "Shelly.SetProfile" not in [x[0] for x in d.calls]


async def test_old_repeater_hotspot(world, monkeypatch):
    """Ein Repeater mit aelterem Image meldet den Hotspot nicht, der Main-Pi liest ihn aus dessen Diagnose."""
    from aiohttp import web

    from blindcontrol import manager
    from blindcontrol.sysinfo import read_radio
    on = {"netz.txt": "GENERAL.DEVICE: eth0\nGENERAL.STATE: 100 (connected)\nGENERAL.CONNECTION: lan\n\n"
                      "GENERAL.DEVICE: funk0\nGENERAL.STATE: 100 (connected)\nGENERAL.CONNECTION: blindcontrol-hotspot\nIP4.ADDRESS[1]: 192.168.8.1/24\n"}
    off = {"netz.txt": "GENERAL.DEVICE: eth0\nGENERAL.STATE: 100 (connected)\nGENERAL.CONNECTION: lan\n",
           "zustand.txt": "== /proc/cmdline\nx\n\n== /run/blindcontrol/funk.txt\nChip meldet sich nicht (mmc1: error -110)\n\n== /x\n1"}
    assert read_radio(on) == "In Ordnung" and read_radio(off) == "Chip meldet sich nicht (mmc1: error -110)"
    assert read_radio({"netz.txt": ""}) == "Hotspot startet nicht" and read_radio({}) == read_radio([]) == ""
    now = [off]
    app = web.Application()

    async def diagnose(_):
        return web.json_response(now[0])
    app.router.add_get("/diagnose", diagnose)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 8019).start()
    monkeypatch.setattr(manager, "REPEATER_PORT", 8019)
    m, _, _ = world
    monkeypatch.setattr(m.s, "repeater_ip", "127.0.0.1")
    monkeypatch.setattr(manager, "cable_out", lambda: False)
    try:
        m.repeater_alive()
        m.set_repeater_info({"model": "Pi"}, "127.0.0.1")
        await until(lambda: "wlan:repeater" in m.faults())
        assert "-110" in m.repeater_info["wlan"]
        now[0] = on
        m.set_repeater_info({"model": "Pi"}, "127.0.0.1")
        assert "-110" in m.repeater_info["wlan"]  # hoechstens alle drei Minuten fragen
        m.radio_at -= 200
        m.set_repeater_info({"model": "Pi"}, "127.0.0.1")
        await until(lambda: m.repeater_info["wlan"] == "In Ordnung")
        m.set_repeater_info({"model": "Pi", "wlan": ""}, "127.0.0.1")
        assert m.repeater_info["wlan"] == ""      # ein neuer Repeater meldet es selbst
    finally:
        await runner.cleanup()


async def test_update_running(world, tmp_path):
    """Ein laufendes Update ist sichtbar, auch mit dem Update-Programm eines aelteren Images, und danach wieder weg."""
    m, _, _ = world
    m.s.app_dir, m.s.update_state = str(tmp_path / "aktuell"), str(tmp_path / "status.json")

    def slot(name, version):
        (tmp_path / name / "server/blindcontrol").mkdir(parents=True, exist_ok=True)
        (tmp_path / name / "server/blindcontrol/__init__.py").write_text(f'__version__ = "{version}"\n')

    def running(**st):
        (tmp_path / "status.json").write_text(json.dumps(st))
        return m.snapshot()["update"]["running"]
    slot("a", "2.0.0")
    (tmp_path / "aktuell").symlink_to("a")
    assert running(check="Aktuell") == ""
    slot("b", "1.9.9")
    assert running(check="Aktuell") == ""
    slot("b", "2.0.10")
    assert running(check="Aktuell") == "2.0.10"
    assert running(check="Aktuell", bad=["2.0.10"]) == ""
    assert running(check="Laden von Version 2.0.10 fehlgeschlagen, neuer Versuch folgt") == ""
    assert running(check="Aktuell", bad=["2.0.10"], pending={"to": "2.0.10", "back": "a"}) == "2.0.10"
    m.store.settings["auto_update"] = False
    assert running(check="Aktuell") == ""


async def test_update_now(world, tmp_path):
    """Automatik aus, Knopf gedrueckt: gilt einmal als an, bis das Update-Programm fertig ist."""
    from blindcontrol.manager import clean_settings
    m, c, _ = world
    m.s.app_dir, m.s.update_state, st = str(tmp_path / "x"), str(tmp_path / "status.json"), tmp_path / "status.json"
    stored = lambda: json.loads(open(m.store.path).read())["settings"]
    assert (await c.post("/api/update-now", json={})).status == 400  # laeuft ohnehin automatisch
    await c.put("/api/auto-update", json={"on": False})
    assert (await c.post("/api/update-now", json={})).status == 200
    assert stored()["auto_update"] is True and not clean_settings(stored())["auto_update"]
    s = m.snapshot()
    assert s["auto_update"] is False and s["update"]["searching"]
    m.end_update_now()
    assert m.store.settings["auto_update"]
    st.write_text(json.dumps({"check": "Aktuell", "pending": {"to": "2.0.9", "back": "a"}}))
    os.utime(st, (time.time() + 5,) * 2)
    m.end_update_now()
    assert m.store.settings["auto_update"]                  # wird gerade eingespielt
    st.write_text(json.dumps({"check": "Aktuell"}))
    os.utime(st, (time.time() + 5,) * 2)
    m.end_update_now()
    s = m.snapshot()
    assert stored()["auto_update"] is False and not s["auto_update"] and not s["update"]["searching"]


def test_mdns_packets():
    """Namen aus echten Paketen, auch in anderer Schreibweise, und nie fuer fremde Namen."""
    import struct

    from blindcontrol.mdns import addresses, encode, question, record
    n, head = encode("arx-home.local"), lambda *h: struct.pack(">6H", *h)
    ask = lambda name, kind=1, cls=1: head(0, 0, 1, 0, 0, 0) + name + struct.pack(">HH", kind, cls)
    assert question(ask(n), n) == (True, False) and question(ask(n, cls=0x8001), n) == (True, True)
    assert question(ask(encode("ARX-Home.local"), 255), n)[0]
    assert not question(ask(encode("arx-home-2.local")), n)[0] and not question(ask(n, 28), n)[0]
    assert not question(b"", n)[0] and not question(ask(n)[:-3], n)[0]
    answer = head(0, 0x8400, 0, 1, 0, 0) + record(n, "192.168.8.99")
    assert addresses(answer, n) == {"192.168.8.99"} and not question(answer, n)[0]
    legacy = head(7, 0x8400, 1, 1, 0, 0) + n + struct.pack(">HH", 1, 1) + b"\xc0\x0c" + record(b"", "192.168.8.5", False)
    assert addresses(legacy, n) == {"192.168.8.5"}
    assert addresses(head(0, 0x8400, 0, 1, 0, 0) + record(encode("drucker.local"), "192.168.8.7"), n) == set()


async def test_own_addresses_are_taken(world, monkeypatch):
    """Die Adressen von Main-Pi und Repeater bekommt kein Rollladen, auch nicht automatisch."""
    m, _, _ = world
    monkeypatch.setattr(m, "refresh_net", lambda: asyncio.sleep(0))
    m.net = m.net | {"ip": "127.0.8.21"}
    for ip, who in (("127.0.8.21", "Main-Pi"), (m.s.hotspot_ip, "Repeater")):
        with pytest.raises(ValueError, match=who):
            m.add("X", ip)
    assert await m._free_ip() != "127.0.8.21"


def test_random_password_becomes_standard(tmp_path):
    """Ein nie benutztes Zufallspasswort weicht dem Auslieferpasswort, ein selbst gewaehltes oder benutztes nie."""
    from blindcontrol.config import STANDARD
    store = Store(str(tmp_path))
    make = lambda: Manager(Settings({}), store, None).s.hotspot_password
    store.save_hotspot("eigenes123")
    assert make() == "eigenes123"
    store.save_hotspot("0123456789abcdef", "zufall")
    store.blinds.append(new_blind("A", "192.168.8.21", 1, 1, "AABBCC"))
    assert make() == "0123456789abcdef"
    store.blinds.clear()
    assert make() == STANDARD and store.load_hotspot()["quelle"] == "standard"


MOVES = [("position", {"pos": 0}), ("open", {}), ("close", {}), ("measure", {"dir": "open"}), ("measure", {"dir": "close"})]


async def test_never_drives_outside_cover_mode(world):
    """Sicherheit: Kein Weg faehrt den Motor, bevor der Shelly im Rollladen-Modus ist. Nur dort sperrt er beide Richtungen."""
    m, c, dev = world
    devs = list(dev.values())[:4]
    m.store.blinds.clear()
    blinds = [m.add(f"T{i}", d.ip, 20, 20) for i, d in enumerate(devs)]
    ready = lambda d, b: d.profile == "cover" and m.rt[b["id"]].online and m.rt[b["id"]].profile == "cover" and "convert" not in b
    await until(lambda: all(ready(d, b) and not b.get("sync") for d, b in zip(devs, blinds)))
    runs = []

    def watch(d):  # merkt sich den Modus bei jeder Bewegung
        run = d.run
        d.run = lambda state, secs: (runs.append((d.ip, d.profile)), run(state, secs))
    for d in devs:
        watch(d)

    def reset(d):  # Werksreset im Betrieb: Die App haelt ihn im ersten Moment noch fuer einen Rollladen
        d.profile, d.state = "switch", "stopped"
        d.outputs[:] = [True, False]
        d.calls.clear()

    def check(d, what):
        assert not any(n == "Switch.Set" and p["on"] for n, p in d.calls), what  # schaltet nie einen Ausgang einzeln ein
        assert d.outputs == [False, False] and {x[1] for x in runs} <= {"cover"}, what

    async def single(d, b, ways):
        for url, data in ways:
            reset(d)
            await c.post(url, json=data)
            await until(lambda: ready(d, b), 15)
            check(d, url)
            await c.post(f"/api/blinds/{b['id']}/stop", json={})
    ways = [[(f"/api/blinds/{b['id']}/{p}", x) for p, x in MOVES] + [("/api/setup/test", {"ip": d.ip, "dir": x}) for x in ("open", "close")]
            for d, b in zip(devs, blinds)]
    await asyncio.gather(*(single(d, b, w[i::4]) for i, (d, b, w) in enumerate(zip(devs, blinds, ways))))
    for url in ("/api/all/open", "/api/all/close", "/api/setup/home"):
        for d in devs:
            reset(d)
        await c.post(url, json={})
        await until(lambda: all(ready(d, b) for d, b in zip(devs, blinds)), 15)
        for d in devs:
            check(d, url)
        await c.post("/api/all/stop", json={})
    runs.clear()  # umgestellt faehrt jeder wieder ganz normal
    await c.post("/api/all/close", json={})
    await until(lambda: set(runs) == {(d.ip, "cover") for d in devs}, 15)


async def test_failed_conversion_never_drives(world):
    """Laesst sich der Shelly nicht umstellen, faehrt er auch nicht."""
    m, c, dev = world
    d = dev["127.0.8.6"]
    b = m.add("A", d.ip, 20, 20)
    await until(lambda: m.rt[b["id"]].online and m.rt[b["id"]].profile == "cover" and not b.get("sync"))
    real, runs = d.rpc, []

    def refuse(method, p):
        if method == "Shelly.SetProfile":
            raise ValueError("geht nicht")
        return real(method, p)
    d.rpc, d.run = refuse, lambda *a: runs.append(a)
    d.profile, d.state, m.rt[b["id"]].profile = "switch", "stopped", None
    for url, data in [(f"/api/blinds/{b['id']}/{p}", x) for p, x in MOVES] + [("/api/setup/test", {"ip": d.ip, "dir": "open"})]:
        assert (await c.post(url, json=data)).status >= 400, url
    assert d.profile == "switch" and not runs


def test_no_single_output_is_ever_switched_on():
    """Im ganzen Programm gibt es Switch.Set nur zum Ausschalten."""
    from pathlib import Path
    code = "".join(p.read_text() for p in Path("server/blindcontrol").glob("*.py") if p.name != "sim.py")
    assert code.count("Switch.") == 1 and '"Switch.Set", {"id": ch, "on": False}' in code


# ---------- Kalender ----------
def ics(*events, head=""):
    return "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + head + "".join(
        "BEGIN:VEVENT\r\n" + "\r\n".join(e) + "\r\nEND:VEVENT\r\n" for e in events) + "END:VCALENDAR\r\n"


def entries(*events, today="2026-12-29", days=60):
    from datetime import date
    from blindcontrol.cal import expand, read_events
    return [(e["date"][5:], e["from"], e["to"], e["title"]) for e in expand(read_events(ics(*events))[1], date.fromisoformat(today), days)]


@pytest.fixture
def vienna(monkeypatch):
    import time
    monkeypatch.setenv("TZ", "Europe/Vienna")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_calendar_times_and_zones(vienna):
    assert entries(["DTSTART:20261230T080000Z", "DTEND:20261230T090000Z", "SUMMARY:Zahnarzt\\, Dr. M\\nzweite Zeile"]) == [("12-30", "09:00", "10:00", "Zahnarzt, Dr. M zweite Zeile")]
    assert entries(["DTSTART;TZID=America/New_York:20261230T080000", "DURATION:PT1H30M", "SUMMARY:NY"]) == [("12-30", "14:00", "15:30", "NY")]
    assert entries(['DTSTART;TZID="W. Europe Standard Time":20261230T080000', "DTEND;TZID=W. Europe Standard Time:20261230T083000", "SUMMARY:Outlook"]) == [("12-30", "08:00", "08:30", "Outlook")]
    assert entries(["DTSTART;TZID=Gibt/Es/Nicht:20261230T080000", "SUMMARY:X"]) == [("12-30", "08:00", "", "X")]
    assert entries(["DTSTART;VALUE=DATE:20261231", "DTEND;VALUE=DATE:20270102", "SUMMARY:Urlaub"]) == [("12-31", "", "", "Urlaub"), ("01-01", "", "", "Urlaub")]
    assert entries(["DTSTART;VALUE=DATE:20261231"]) == [("12-31", "", "", "Termin")]
    # ueber Mitternacht, laeuft schon, und genau bis Mitternacht
    assert entries(["DTSTART:20261228T200000", "DTEND:20261230T100000", "SUMMARY:Reise"]) == [("12-29", "", "", "Reise"), ("12-30", "", "10:00", "Reise")]
    assert entries(["DTSTART:20261230T200000", "DTEND:20261231T000000", "SUMMARY:Party"]) == [("12-30", "20:00", "", "Party")]
    # gefaltete Zeilen, Erinnerung im Termin, abgesagt, unbrauchbar
    assert entries(["DTSTART:20261230T080000", "SUMMARY:Sehr lan", " ger Name", "BEGIN:VALARM", "SUMMARY:Alarm", "DTSTART:20270101T000000", "END:VALARM"]) == [("12-30", "08:00", "", "Sehr langer Name")]
    assert entries(["DTSTART:20261230T080000", "STATUS:CANCELLED", "SUMMARY:X"]) == []
    assert entries(["DTSTART:Unsinn", "SUMMARY:X"], ["SUMMARY:ohne Beginn"], ["DTSTART:20261230T080000", "RRULE:FREQ=QUATSCH", "SUMMARY:Y"]) == [("12-30", "08:00", "", "Y")]


def test_calendar_series(vienna):
    # Ein kaputter Termin laesst die anderen gelten
    assert entries(["DTSTART:00010101T000000Z", "RRULE:FREQ=DAILY;COUNT=999999999", "SUMMARY:X"], ["DTSTART:20261230T080000", "SUMMARY:Y", "DURATION:P99999999999D"], ["DTSTART:20261230T090000", "SUMMARY:Z"])[-1] == ("12-30", "09:00", "", "Z")
    # Sommerzeit: 18 Uhr bleibt 18 Uhr
    got = entries(["DTSTART;TZID=Europe/Vienna:20260105T180000", "DTEND;TZID=Europe/Vienna:20260105T190000", "RRULE:FREQ=WEEKLY", "SUMMARY:Yoga"], today="2026-03-20", days=14)
    assert [x[:3] for x in got] == [("03-23", "18:00", "19:00"), ("03-30", "18:00", "19:00")]
    # ausgefallen, verschoben, abgesagt
    serie = ["UID:a", "DTSTART;TZID=Europe/Vienna:20261201T180000", "RRULE:FREQ=WEEKLY;BYDAY=TU", "EXDATE;TZID=Europe/Vienna:20270105T180000", "SUMMARY:Chor"]
    moved = ["UID:a", "RECURRENCE-ID:20270112T170000Z", "DTSTART;TZID=Europe/Vienna:20270113T190000", "SUMMARY:Chor neu"]
    off = ["UID:a", "RECURRENCE-ID;TZID=Europe/Vienna:20270119T180000", "DTSTART;TZID=Europe/Vienna:20270119T180000", "STATUS:CANCELLED"]
    assert entries(serie, moved, off, days=30) == [("12-29", "18:00", "", "Chor"), ("01-13", "19:00", "", "Chor neu"), ("01-26", "18:00", "", "Chor")]
    assert entries(["DTSTART;VALUE=DATE:19800229", "RRULE:FREQ=YEARLY", "SUMMARY:Geburtstag"], today="2028-02-01") == [("02-29", "", "", "Geburtstag")]
    assert entries(["DTSTART;VALUE=DATE:19800130", "RRULE:FREQ=YEARLY", "SUMMARY:G"]) == [("01-30", "", "", "G")]
    assert entries(["DTSTART:20261130T100000", "RRULE:FREQ=MONTHLY;BYDAY=-1MO;COUNT=2", "SUMMARY:M"]) == []
    assert entries(["DTSTART:20261130T100000", "RRULE:FREQ=MONTHLY;BYDAY=-1MO;UNTIL=20270125", "SUMMARY:M"]) == [("01-25", "10:00", "", "M")]
    assert entries(["DTSTART:20261230T100000", "RDATE:20270102T100000,20270103T100000", "SUMMARY:R"]) == [("12-30", "10:00", "", "R"), ("01-02", "10:00", "", "R"), ("01-03", "10:00", "", "R")]


SECRET = "geheimer-link-4711"


@pytest.fixture
async def calserver():
    """Webserver mit ICS-Datei und einem CalDAV wie bei iCloud oder Nextcloud."""
    import base64
    from datetime import datetime, timedelta
    from aiohttp import web
    state = {"fail": 0, "auth": []}
    day = (datetime.now() + timedelta(days=1)).strftime("%Y%m%d")
    text = ics([f"DTSTART:{day}T100000", f"DTEND:{day}T110000", "SUMMARY:Termin A"], head="X-WR-CALNAME:Familie\r\n")
    multi = lambda *r: web.Response(status=207, content_type="application/xml", text='<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">' + "".join(
        f"<d:response><d:href>{h}</d:href><d:propstat><d:prop>{p}</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>" for h, p in r) + "</d:multistatus>")

    async def handle(request):
        path, state["last"] = request.path, request
        if state["fail"]:
            return web.Response(status=state["fail"])
        if path == f"/{SECRET}/basic.ics" and request.method == "GET":
            return web.Response(text=text, content_type="text/calendar")
        if path == "/seite":
            return web.Response(text="<html>Anmelden</html>", content_type="text/html")
        if path == "/um":
            raise web.HTTPFound(f"/{SECRET}/basic.ics")
        if path == "/fremd":
            raise web.HTTPFound(f"http://127.0.8.2/relay/0?turn=on")
        if path == "/kreis":
            raise web.HTTPFound("/kreis")
        if path.startswith("/dav") or path == "/.well-known/caldav":
            if request.headers.get("Authorization") != "Basic " + base64.b64encode("jö:pass wort".encode()).decode():
                return web.Response(status=401)
            if path == "/.well-known/caldav":
                raise web.HTTPMovedPermanently("/dav/")
            if path == "/dav/datei.ics":
                return web.Response(text=text) if request.method == "GET" else web.Response(status=405)
            if request.method == "PROPFIND":
                assert b"propfind" in await request.read()
                if path == "/dav/":
                    return multi(("/dav/", "<d:current-user-principal><d:href>/dav/ich/</d:href></d:current-user-principal>"))
                if path == "/dav/ich/":
                    return multi((path, "<c:calendar-home-set><d:href>/dav/ich/kal/</d:href></c:calendar-home-set>"))
                cal_ = '<d:resourcetype><d:collection/><c:calendar/></d:resourcetype><d:displayname>{}</d:displayname><c:supported-calendar-component-set><c:comp name="{}"/></c:supported-calendar-component-set>'
                if path == "/dav/ich/kal/":
                    return multi((path, "<d:resourcetype><d:collection/></d:resourcetype>"), (path + "a/", cal_.format("Privat", "VEVENT")),
                                 (path + "b/", cal_.format("Arbeit", "VEVENT")), (path + "todo/", cal_.format("Aufgaben", "VTODO")))
                if path == "/dav/ich/kal/a/":
                    return multi((path, cal_.format("Privat", "VEVENT")))
            if request.method == "REPORT" and path in ("/dav/ich/kal/a/", "/dav/ich/kal/b/"):
                assert b"time-range" in await request.read() and request.headers["Depth"] == "1"
                return multi((path + "1.ics", f"<c:calendar-data>{ics([f'DTSTART:{day}T1{ord(path[-2]) - 97}0000', 'SUMMARY:Aus ' + path[-2] + ' &amp; mehr'])}</c:calendar-data>"))
        return web.Response(status=404)
    server = TestServer(app := web.Application())
    app.router.add_route("*", "/{x:.*}", handle)
    await server.start_server()
    state["url"] = f"http://127.0.0.1:{server.port}"
    yield state
    await server.close()


async def add_cal(c, url, user="", password=""):
    r = await c.post("/api/calendars", json={"url": url, "user": user, "password": password})
    d = await r.json()
    return d.get("name") if r.status == 200 else d["error"]


async def shown(c):
    return [(e["from"], e["title"], e["cal"]) for e in (await (await c.get("/api/calendar")).json())["entries"]]


async def test_subscribe_ics(world, calserver, capsys, tmp_path):
    m, c, _ = world
    url = f"{calserver['url']}/{SECRET}/basic.ics"
    assert await add_cal(c, "  " + url + " ") == "Familie"
    assert await shown(c) == [("10:00", "Termin A", 0)]
    assert "schon" in await add_cal(c, url)
    # Die geheime Adresse verlaesst den Main-Pi nie: weder Zustand noch Diagnose noch Protokoll noch Einstellungsdatei
    calserver["fail"] = 500
    m.cal_data[m.calendars[0]["id"]]["next"] = 0
    await until(lambda: m._cal_state(m.calendars[0])["error"])
    st = json.dumps(await (await c.get("/api/state")).json())
    assert SECRET not in st and "Fehler 500" in st and SECRET not in capsys.readouterr().out
    assert SECRET not in (tmp_path / "blindcontrol.json").read_text() if (tmp_path / "blindcontrol.json").exists() else True
    assert (tmp_path / "kalender.json").stat().st_mode & 0o77 == 0
    assert await shown(c) == [("10:00", "Termin A", 0)]  # der letzte Stand bleibt
    calserver["fail"] = 0
    m.cal_data[m.calendars[0]["id"]]["next"] = 0
    await until(lambda: not m._cal_state(m.calendars[0])["error"])
    # Neustart: Abo ist noch da
    again = Manager(m.s, Store(str(tmp_path)), None)
    assert again.calendars == m.calendars
    cid = m.calendars[0]["id"]
    assert (await c.delete("/api/calendars/" + cid, json={})).status == 200 and (await c.delete("/api/calendars/" + cid, json={})).status == 404
    assert await shown(c) == [] and Store(str(tmp_path)).load_calendars() == []


async def test_subscribe_caldav(world, calserver):
    m, c, _ = world
    u = calserver["url"]
    assert await add_cal(c, u + "/dav/", "jö", "falsch") == "Benutzername oder Passwort stimmt nicht"
    for url in ("/dav/", "", "/dav/ich/", "/dav/ich/kal/a/"):  # Einstieg, nur der Rechnername, Benutzer, einzelner Kalender
        name = await add_cal(c, u + url, "jö", "pass wort")
        both = url != "/dav/ich/kal/a/"
        assert name == ("Privat und 1 weitere" if both else "Privat"), url
        assert await shown(c) == [("10:00", "Aus a & mehr", 0)] + [("11:00", "Aus b & mehr", 0)] * both
        assert (await c.delete("/api/calendars/" + m.calendars[0]["id"], json={})).status == 200
    assert await add_cal(c, u + "/dav/datei.ics", "jö", "pass wort") == "Familie"  # einfache Datei mit Anmeldung


async def test_calendar_errors(world, calserver):
    m, c, dev = world
    u = calserver["url"]
    for url, want in (("", "keine gültige"), ("ftp://x.at/a", "keine gültige"), ("http://a b.at", "keine gültige"), ("hallo", "keine gültige"),
                      (u + "/fehlt", "gibt es keinen"), (u + "/seite", "kein Kalender"), (u + "/kreis", "zu oft"),
                      ("http://127.0.0.1:1/x", "nicht erreichbar"), (u + "/dav/", "Anmeldung")):
        assert want in await add_cal(c, url), url
    assert "Privatadresse" in await add_cal(c, "https://calendar.google.com/x", "ich", "pw")
    # Ein fremder Kalender darf nicht auf Geraete im Heimnetz umleiten
    dev["127.0.8.2"].calls.clear()
    assert "Heimnetz" in await add_cal(c, u.replace("127.0.0.1", "localhost") + "/fremd") and m.calendars == []
    assert await add_cal(c, u + "/um") == "Familie"
    assert await add_cal(c, "webcal://127.0.0.1:1/x") == "Der Kalender ist nicht erreichbar"


def test_calendar_password_stays_with_provider():
    from blindcontrol.cal import clean_url, same_owner
    assert same_owner("https://caldav.icloud.com/", "https://p42-caldav.icloud.com:443/1/")
    assert not same_owner("https://caldav.icloud.com/", "http://p42-caldav.icloud.com/1/")
    assert not same_owner("https://caldav.icloud.com/", "https://evil.com/") and not same_owner("https://192.168.8.5/", "https://10.1.8.5/")
    assert not same_owner("https://a.at/", "http://a.at/") and clean_url("webcal://a.at/x") == "https://a.at/x" and clean_url("caldav.icloud.com") == "https://caldav.icloud.com"


async def test_calendar_backup(world, calserver, tmp_path):
    import zipfile
    m, c, _ = world
    url = f"{calserver['url']}/{SECRET}/basic.ics"
    await add_cal(c, url)
    path = str(tmp_path / "b.zip")
    m.backup(path)
    await c.delete("/api/calendars/" + m.calendars[0]["id"], json={})
    await m.restore(path)
    assert [x["url"] for x in m.calendars] == [url]
    await until(lambda: m.calendar_entries())
    # Ein Backup aus der Zeit vor dem Kalender laesst die Abos stehen
    old = str(tmp_path / "alt.zip")
    with zipfile.ZipFile(path) as a, zipfile.ZipFile(old, "w") as b:
        d = json.loads(a.read("einstellungen.json"))
        del d["kalender"]
        b.writestr("einstellungen.json", json.dumps(d))
    await m.restore(old)
    assert len(m.calendars) == 1


# ---------- Shellys aus dem Heimnetz holen ----------
HOME = {"ssid": "Zuhause", "pass": "richtig1"}


async def home_found(m, c):
    await job(m, c, "setup/home-scan")
    return {r["name"]: r for r in m.job["results"]}


async def test_home_scan_changes_nothing(world):
    m, c, _ = world
    found = await home_found(m, c)
    assert list(found) == ["Lüftung", "Kabinett", "Stiege"] and m.job["text"] == "3 Shellys im Heimnetz gefunden"
    for d in m.wifi.at_home:
        assert {x[0] for x in d.calls} == {"Shelly.GetDeviceInfo"} and d.ip == d.home


async def test_home_move(world):
    m, c, dev = world
    m.store.save_internet("Zuhause", "richtig1")
    r = (await home_found(m, c))["Kabinett"]
    d = next(x for x in m.wifi.at_home if x.name == "Kabinett")
    d.outputs[0] = True
    await job(m, c, "setup/home-move", {"ip": r["ip"], "mac": r["mac"], "name": r["name"]})
    assert not m.job["error"], m.job
    b = m.store.blinds[0]
    assert b["ip"] == d.ip == "127.0.8.21" and b["mac"] == d.mac and b["name"] == "Kabinett" and m.job["blind"] == b["id"]
    # umgestellt, solange er noch im Heimnetz war, und das Heimnetz danach vergessen
    names = [x[0] for x in d.calls]
    assert d.profile == "cover" and d.outputs == [False, False] and names.index("Shelly.SetProfile") < names.index("WiFi.SetConfig")
    assert d.sta["ssid"] == "ShellyAP" and d.sta1 == {"enable": False}
    assert [x["name"] for x in m.job["results"]] == ["Lüftung", "Stiege"]
    others = [x for x in m.wifi.at_home if x is not d]
    assert all({x[0] for x in o.calls} == {"Shelly.GetDeviceInfo"} for o in others)  # die Lueftung bleibt unberuehrt
    await until(lambda: m.rt[b["id"]].online)
    assert (await c.post(f"/api/blinds/{b['id']}/open", json={})).status == 200


async def test_home_move_known(world):
    """Schon angelegt, haengt aber wieder im Heimnetz: kommt unter der alten Adresse zurueck, der Eintrag bleibt."""
    m, c, dev = world
    m.store.save_internet("Zuhause", "richtig1")
    r = (await home_found(m, c))["Kabinett"]
    d = next(x for x in m.wifi.at_home if x.name == "Kabinett")
    b = m.add("Mein Fenster", "127.0.8.30", 20, 18, r["mac"])
    await job(m, c, "setup/home-move", {"ip": r["ip"], "mac": r["mac"], "name": ""})
    assert not m.job["error"] and "Mein Fenster" in m.job["text"], m.job
    assert [(x["id"], x["name"], x["ip"], x["up"], x["down"]) for x in m.store.blinds] == [(b["id"], "Mein Fenster", "127.0.8.30", 20, 18)]
    assert d.ip == "127.0.8.30" and d.profile == "cover" and d.sta1 == {"enable": False}
    await until(lambda: m.rt[b["id"]].online and not b["sync"] and d.cfg["maxtime_open"] == 22)
    # seine Adresse ist inzwischen vergeben: nichts anfassen
    r = (await home_found(m, c))["Stiege"]
    s = next(x for x in m.wifi.at_home if x.name == "Stiege")
    m.add("Zweites", "127.0.8.2", 20, 18, r["mac"])
    await job(m, c, "setup/home-move", {"ip": r["ip"], "mac": r["mac"], "name": ""})
    assert "antwortet schon ein Gerät" in m.job["error"] and s.ip == s.home and {x[0] for x in s.calls} == {"Shelly.GetDeviceInfo"}


async def test_home_move_falls_back(world):
    """Hotspot zu weit weg: zurueck ins Heimnetz, nichts angelegt."""
    m, c, _ = world
    m.move_wait = 4
    m.store.save_internet("Zuhause", "richtig1")
    r = (await home_found(m, c))["Kabinett"]
    d = next(x for x in m.wifi.at_home if x.name == "Kabinett")
    d.far = True
    await job(m, c, "setup/home-move", {"ip": r["ip"], "mac": r["mac"], "name": ""})
    assert "wieder im Heimnetz" in m.job["error"] and m.store.blinds == []
    await until(lambda: d.sta["ssid"] == "Zuhause" and not d.sta1["enable"])
    assert d.ip == d.home
    # Heimnetz-Passwort unbekannt: klare Anleitung
    m.store.forget_internet()
    await job(m, c, "setup/home-move", {"ip": r["ip"], "mac": r["mac"], "name": ""})
    assert "zurücksetzen" in m.job["error"]


async def test_home_move_refuses(world, monkeypatch):
    from blindcontrol import manager
    m, c, _ = world
    found = await home_found(m, c)
    r, d = found["Kabinett"], next(x for x in m.wifi.at_home if x.name == "Kabinett")

    async def fails(text, **over):
        await job(m, c, "setup/home-move", {"ip": r["ip"], "mac": r["mac"], "name": ""} | over)
        assert text in m.job["error"], m.job["error"]
        assert d.profile == "switch" and d.sta["ssid"] == "Zuhause"
    await fails("anderer Shelly", mac=found["Lüftung"]["mac"])
    await fails("nicht im Heimnetz", ip="127.0.8.2")
    m.s.repeater_ip = "127.0.0.9"
    monkeypatch.setattr(manager, "cable_out", lambda: True)
    await fails("Repeater ist nicht verbunden")  # vorher geprueft, nichts angefasst
    m.s.repeater_ip = ""
    m.s.sim_home = ""
    monkeypatch.setattr(manager, "own_address", lambda: ("x.local", ""))
    await job(m, c, "setup/home-scan")
    assert "nicht im Heimnetz" in m.job["error"]
    assert (await c.post("/api/setup/home-move", json={"ip": "x", "mac": "y"})).status == 400


async def test_add_many(world):
    m, c, dev = world
    m.store.save_internet("Zuhause", "richtig1")
    # am Hotspot: einer laesst sich nicht umstellen, die anderen schon
    await job(m, c, "setup/scan")
    ids = [r["mac"] for r in m.job["results"]]
    d, real = dev["127.0.8.6"], dev["127.0.8.6"].rpc
    d.rpc = lambda method, p: (_ for _ in ()).throw(ValueError("geht nicht")) if method == "Shelly.SetProfile" else real(method, p)
    await job(m, c, "setup/many", {"ids": ids})
    assert m.job["error"].startswith(f"{len(ids) - 1} von {len(ids)} angelegt.") and "geht nicht" in m.job["error"] and len(m.store.blinds) == len(ids) - 1
    d.rpc = real
    # im Heimnetz: nur die gewaehlten
    found = await home_found(m, c)
    await job(m, c, "setup/many", {"ids": [found["Kabinett"]["mac"], found["Stiege"]["mac"], "unbekannt"]})
    assert not m.job["error"] and m.job["text"].startswith("2 von 2 angelegt")
    fan = next(x for x in m.wifi.at_home if x.name == "Lüftung")
    assert fan.profile == "switch" and fan.ip == fan.home and [r["name"] for r in m.job["results"]] == ["Lüftung"]
    # frisch ausgepackte
    await job(m, c, "setup/wifi-scan")
    n = len(m.store.blinds)
    await job(m, c, "setup/many", {"ids": [r["ssid"] for r in m.job["results"]]})
    assert not m.job["error"], m.job
    assert len(m.store.blinds) == n + 2 and all(b["mac"] for b in m.store.blinds) and len({b["ip"] for b in m.store.blinds}) == n + 2
    assert (await c.post("/api/setup/many", json={"ids": []})).status == 400


# ---------- Sicherheit ----------
async def test_foreign_device_is_never_touched(world):
    """Antwortet unter der Adresse ein anderer Shelly (etwa eine Lueftung), wird er weder umgestellt noch gefahren."""
    m, c, dev = world
    d = dev["127.0.8.6"]  # Schalter-Modus
    b = m.add("A", d.ip, 20, 20, "00AA00AA00AA")
    await until(lambda: m.rt[b["id"]].online is False)
    d.outputs[0] = True
    for url, data in [(f"/api/blinds/{b['id']}/{p}", x) for p, x in MOVES] + [
            ("/api/setup/test", {"ip": d.ip, "dir": "open"}), (f"/api/blinds/{b['id']}/invert", {})]:
        assert (await c.post(url, json=data)).status >= 400, url
    for url in ("/api/all/open", "/api/setup/home"):
        assert (await (await c.post(url, json={})).json())["failed"]
    await job(m, c, f"blinds/{b['id']}/calibrate")
    assert m.job["error"]
    assert d.profile == "switch" and d.outputs == [True, False] and {x[0] for x in d.calls} == {"Shelly.GetDeviceInfo"}


@pytest.mark.parametrize("seed", range(3))
async def test_random_commands_at_once(world, seed):
    """Mehrere Bediener, Werksresets, Aussetzer: Nie faehrt ein Motor ausserhalb des Rollladen-Modus, nie sind beide Richtungen an."""
    import random
    m, c, dev = world
    rnd, bad = random.Random(seed), []
    m.store.blinds.clear()
    blinds = [m.add(f"T{i}", d.ip, 20, 20) for i, d in enumerate(dev.values())]
    await until(lambda: all(m.rt[b["id"]].profile == "cover" and "convert" not in b for b in blinds))

    def watch(d):
        real_rpc, real_run = d.rpc, d.run

        def rpc(method, p):
            if method == "Switch.Set" and p["on"]:
                bad.append((d.ip, method))
            if method == "Shelly.SetProfile" and rnd.random() < .2:
                raise ValueError("geht gerade nicht")
            out = real_rpc(method, p)
            if all(d.outputs):
                bad.append((d.ip, "beide an"))
            return out

        def run(state, secs):
            if d.profile != "cover" or any(d.outputs):
                bad.append((d.ip, state, d.profile))
            real_run(state, secs)
        d.rpc, d.run = rpc, run
    for d in dev.values():
        watch(d)

    async def user():
        for _ in range(25):
            b = rnd.choice(blinds)
            url, data = rnd.choice([(f"/api/blinds/{b['id']}/{p}", x) for p, x in MOVES] + [
                (f"/api/blinds/{b['id']}/position", {"pos": rnd.randrange(101)}), (f"/api/blinds/{b['id']}/stop", {}),
                (f"/api/blinds/{b['id']}/invert", {}), ("/api/all/open", {}), ("/api/all/close", {}), ("/api/all/stop", {}),
                ("/api/setup/home", {}), ("/api/setup/test", {"ip": b["ip"], "dir": rnd.choice(["open", "close"])})])
            assert (await c.post(url, json=data)).status in (200, 400, 409, 502), url  # 502: Shelly gerade nicht erreichbar
            await asyncio.sleep(rnd.random() * .15)

    async def trouble():
        import time
        for _ in range(8):
            await asyncio.sleep(rnd.random() * .8)
            d = rnd.choice(list(dev.values()))
            if rnd.random() < .6 and d.profile == "cover" and time.monotonic() > d.offline_until + 1:  # nicht mitten in der Umstellung
                d.profile, d.state = "switch", "stopped"
                d.outputs[:] = rnd.choice([[True, False], [False, True], [False, False]])
            else:
                d.offline_until = time.monotonic() + 1
    await asyncio.wait_for(asyncio.gather(*(user() for _ in range(5)), trouble()), 90)
    assert not bad
    await c.post("/api/all/stop", json={})
    # danach ist jeder wieder im Rollladen-Modus und bedienbar
    await until(lambda: all(d.profile == "cover" for d in dev.values()) and all(m.rt[b["id"]].online and "convert" not in b for b in blinds), 40)
    assert (await (await c.post("/api/all/close", json={})).json())["failed"] == [] and not bad


async def test_scans_never_change_anything(world):
    """Jede Suche liest nur."""
    m, c, dev = world
    for d in [*dev.values(), *m.wifi.at_home]:
        d.calls.clear()
    for p in ("setup/scan", "setup/home-scan", "setup/wifi-scan"):
        await job(m, c, p)
    assert {x[0] for d in [*dev.values(), *m.wifi.at_home, *m.wifi.new.values()] for x in d.calls} <= {"Shelly.GetDeviceInfo"}
