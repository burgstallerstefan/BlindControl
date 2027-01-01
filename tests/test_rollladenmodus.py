"""Nie im Schaltermodus fahren: an jeder einzelnen Stelle jedes Ablaufs geht gezielt etwas schief.

Laeuft ohne Netz mit kuenstlicher Uhr. Jeder Fall ist deshalb bei jedem Lauf exakt gleich und dauert Millisekunden.
"""
import asyncio
import itertools
import os
import random
import selectors
import time

import pytest

from blindcontrol.config import Settings
from blindcontrol.manager import Manager
from blindcontrol.shelly import Shelly, ShellyError, ShellyGone
from blindcontrol.store import Store

MOTION = ("Cover.Open", "Cover.Close", "Cover.GoToPosition", "Cover.Calibrate")
MAC = "A0A3B3C4D5"


class Loop(asyncio.SelectorEventLoop):
    """Statt zu warten, springt die Uhr zum naechsten Ereignis."""

    def __init__(self):
        loop = self
        self.now = 1000.0

        class Jump(selectors.DefaultSelector):
            def select(self, timeout=None):
                assert timeout is not None, "Alles wartet, nichts kann mehr passieren"
                loop.now += max(0, timeout)
                return super().select(0)
        super().__init__(Jump())

    def time(self):
        return self.now


class Device:
    """Ein Plus 2PM mit Motor. Prueft bei jedem Aufruf selbst, ob Arx sich an die Regeln haelt."""

    def __init__(self, loop, n, profile="cover", on=None, calibrated=False):
        self.loop, self.mac, self.calibrated = loop, f"{MAC}{n:02X}", calibrated
        self.profile, self.cfg, self.relays = profile, {"in_mode": "dual", "initial_state": "stopped"} if profile == "cover" else {}, [False, False]
        if on is not None:
            self.relays[on] = True
        self.down_until, self.state, self.end = 0, "stopped", 0
        self.confirmed = False      # hat er Arx seit der letzten Fahrt den Rollladen-Modus gemeldet?
        self.stuck = 0              # Firmware-Fehler: so oft sagt er beim Umstellen Ja und tut es nicht
        self.log, self.broken, self.count = [], [], 0
        self.faults, self.hit = {}, 0

    def switched(self, reset):
        self.profile, self.state, self.calibrated = "switch", "stopped", False
        if reset:       # Werkseinstellung, neu gestartet, und ein Wandtaster haelt gerade einen Ausgang an
            self.cfg, self.relays, self.down_until = {}, [True, False], self.loop.time() + 1.5

    def rule(self, ok, text):
        if not ok:
            self.broken.append(f"{text} bei Aufruf {self.count}: {self.log[-6:]}")

    async def rpc(self, method, p):
        await asyncio.sleep(.02)
        self.count += 1
        fault = self.faults.pop(self.count, None)
        self.hit += fault is not None
        if fault == "weg" or self.loop.time() < self.down_until:
            await asyncio.sleep(1)
            raise ShellyGone("Shelly nicht erreichbar")
        if fault == "fehler":
            raise ShellyError("Interner Fehler")
        if fault in ("reset davor", "schalter davor"):
            self.switched(fault == "reset davor")
            if fault == "reset davor":
                raise ShellyGone("Shelly nicht erreichbar")
        if fault == "umstellen klappt nicht":
            self.switched(False)
            self.stuck = 1
        out = self.run(method, p)
        if fault in ("reset danach", "schalter danach"):
            self.switched(fault == "reset danach")
        if fault == "neustart danach":
            self.state, self.down_until = "stopped", self.loop.time() + 1.5
        if fault == "antwort weg":
            await asyncio.sleep(4)
            raise ShellyGone("Shelly nicht erreichbar")
        return out

    def run(self, method, p):
        self.log.append((round(self.loop.time(), 2), method, p))
        if self.state != "stopped" and self.loop.time() >= self.end:
            self.state = "stopped"
        if method == "Switch.Set":
            self.rule(not p["on"], "Arx schaltet einen Ausgang einzeln ein")
        if method in MOTION:
            self.rule(self.confirmed, "Fahrbefehl ohne frische Bestaetigung des Rollladen-Modus")
            self.confirmed = False
        kind = method.split(".")[0]
        if kind in ("Cover", "Switch") and kind.lower() != self.profile:
            raise ShellyError(f"No handler for {method}")
        if method == "Shelly.GetDeviceInfo":
            self.confirmed = self.profile == "cover"
            return {"mac": self.mac, "app": "Plus2PM", "profile": self.profile}
        if method == "Shelly.SetProfile":
            self.rule(p["name"] == "cover", "Arx stellt auf Schalter")
            self.rule(not any(self.relays), "Umgestellt, obwohl noch ein Ausgang an ist")
            if self.stuck:
                self.stuck -= 1
            else:
                self.profile, self.cfg, self.down_until = "cover", {}, self.loop.time() + 1.5
        elif method == "Switch.Set":
            self.relays[p["id"]] = p["on"]
        elif method == "Cover.SetConfig":
            self.cfg |= p["config"]
        elif method == "Cover.GetStatus":
            return {"state": self.state, "pos_control": self.calibrated, "current_pos": 50 if self.calibrated else None}
        elif method == "Cover.Stop":
            self.state = "stopped"
        elif method in MOTION:
            self.rule(not any(self.relays), "Gefahren, obwohl ein Ausgang einzeln an ist")
            self.rule(self.cfg.get("in_mode") == "dual" and self.cfg.get("initial_state") == "stopped", "Gefahren, bevor der Shelly eingerichtet war")
            if method == "Cover.Calibrate":
                self.calibrated = True
            self.state, self.end = {"Cover.Open": "opening", "Cover.Close": "closing", "Cover.Calibrate": "calibrating"}.get(method, "opening"), self.loop.time() + p.get("duration", 10)
        return {}

    def fine(self):
        return self.profile == "cover" and not any(self.relays) and self.cfg.get("in_mode") == "dual" and self.cfg.get("initial_state") == "stopped"


class Fake(Shelly):
    def __init__(self, dev):
        self.dev = dev

    async def rpc(self, method, params=None, timeout=4):
        if not self.dev:
            await asyncio.sleep(1)
            raise ShellyGone("Shelly nicht erreichbar")
        return await self.dev.rpc(method, params or {})


@pytest.fixture
def play(tmp_path, monkeypatch):
    nr = itertools.count()

    def go(devices, story):
        """Spielt eine Geschichte in kuenstlicher Zeit durch und gibt die Geraete zurueck."""
        loop = Loop()
        folder = tmp_path / str(next(nr))
        folder.mkdir()

        async def main():
            devs = [Device(loop, n, **d) for n, d in enumerate(devices, 2)]
            m = Manager(Settings({"BC_SIM": "1"}), Store(str(folder)), None)
            by_ip = {f"127.0.8.{n}": d for n, d in enumerate(devs, 2)}
            m.shelly = lambda ip: Fake(by_ip.get(ip))
            try:
                await story(m, devs)
            finally:
                for t in asyncio.all_tasks() - {asyncio.current_task()}:
                    t.cancel()
            return devs
        with monkeypatch.context() as mp:
            mp.setattr(time, "monotonic", loop.time)
            mp.setattr(os, "fsync", lambda fd: None)     # Stromausfall ist hier nicht das Thema
            try:
                return loop.run_until_complete(main())
            finally:
                loop.close()
    return go


async def quiet(c):
    """Ein Befehl darf scheitern, aber nur mit einer ordentlichen Meldung."""
    try:
        await c
    except (ShellyError, ValueError):
        pass


def blind(m, n=2):
    return m.add(f"R{n}", f"127.0.8.{n}", 10, 10, f"{MAC}{n:02X}")


async def conv_stop(m, bid):
    go = asyncio.create_task(quiet(m.move(bid, "open")))
    await asyncio.sleep(.5)
    await quiet(m.move(bid, "stop"))
    await go


async def half(m, bid):
    m.rt[bid].pos = 100.0
    await m.move_to(bid, 50)


async def adopt_again(m, bid):
    m.tasks.pop(bid).cancel()
    m.store.blinds.clear()
    m.rt.clear()
    await m.adopt("Neu", "127.0.8.2", 10, 10)


COMMANDS = {
    "auf": lambda m, i: m.move(i, "open"), "zu": lambda m, i: m.move(i, "close"), "stopp": lambda m, i: m.move(i, "stop"),
    "halb": half, "kurz fahren": lambda m, i: m.nudge(i, "open"), "messen": lambda m, i: m.measure(i, "close"),
    "einmessen": lambda m, i: m.job_calibrate(i), "ausgangsposition": lambda m, i: m.home(i), "alle": lambda m, i: m.drive_many([i], m.move, "close"),
    "stopp beim umstellen": conv_stop, "neu anlegen": adopt_again}
STARTS = {"rollladen": {}, "eingemessen": {"calibrated": True}, "schalter": {"profile": "switch"}, "schalter, ausgang an": {"profile": "switch", "on": 1}}
FAULTS = ("weg", "antwort weg", "fehler", "reset davor", "reset danach", "schalter davor", "schalter danach", "neustart danach", "umstellen klappt nicht")


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("start", STARTS)
def test_fault_at_every_step(play, command, start):
    """Jeder Befehl, aus jedem Ausgangszustand, mit jeder Stoerung an jeder Stelle."""
    cases = 0
    for settled in (True, False):       # Arx kennt den Shelly schon, oder der Befehl kommt als Allererstes
        for fault in FAULTS:
            for k in range(1, 60):
                async def story(m, devs):
                    d, b = devs[0], blind(m)
                    if settled:
                        await asyncio.sleep(30)
                        d.__dict__.update(Device(d.loop, 2, **STARTS[start]).__dict__, log=d.log)     # seit eben wieder so, Arx weiss nichts davon
                    d.count, d.faults = 0, {k: fault}
                    begin = d.loop.time()
                    await quiet(COMMANDS[command](m, b["id"]))
                    await asyncio.sleep(max(0, begin + 20 - d.loop.time()))
                    d.within = d.hit                # traf die Stoerung noch den Ablauf?
                    await asyncio.sleep(150)
                d, = play([STARTS[start]], story)
                case = f"{command}, {start}, bekannt={settled}, {fault} bei Aufruf {k}"
                assert not d.broken, f"{case}: {d.broken}"
                cases += 1
                if k >= 25 or not d.within:
                    break
                if command != "neu anlegen":        # danach stellt Arx ihn von selbst wieder richtig ein
                    assert d.fine(), f"{case}: bleibt falsch eingestellt, {d.profile} {d.relays} {d.cfg} {d.log[-5:]}"
    assert cases > len(FAULTS) * 2


def test_stop_during_conversion_wins(play):
    """Stopp, waehrend umgestellt wird: Der aeltere Fahrbefehl faehrt danach nicht mehr los. Zu jedem Zeitpunkt."""
    for ms in range(0, 3000, 25):
        async def story(m, devs):
            b = blind(m)
            go = asyncio.create_task(quiet(m.move(b["id"], "open")))
            await asyncio.sleep(ms / 1000)
            devs[0].pressed = devs[0].loop.time()
            await quiet(m.move(b["id"], "stop"))
            await go
            await asyncio.sleep(60)
        d, = play([{"profile": "switch"}], story)
        late = [x for x in d.log if x[1] in MOTION and x[0] > d.pressed + .05]
        assert not d.broken and not late and d.state == "stopped" and d.fine(), f"Stopp nach {ms} ms: {late or d.broken}"


def test_never_drives_when_conversion_never_works(play):
    """Firmware-Fehler: sagt beim Umstellen immer Ja und bleibt Schalter. Dann wird gar nicht gefahren."""
    for name, command in COMMANDS.items():
        async def story(m, devs):
            devs[0].stuck = 10**6
            b = blind(m)
            await quiet(command(m, b["id"]))
            await asyncio.sleep(300)
            assert m.rt.get(b["id"]) is None or m.rt[b["id"]].profile != "cover"
        d, = play([{"profile": "switch", "on": 0}], story)
        assert not d.broken and not any(x[1] in MOTION for x in d.log) and not any(d.relays), name


def test_other_device_under_same_address(play):
    """Unter der Adresse antwortet jetzt ein fremdes Geraet, etwa eine Lueftung: weder umstellen noch fahren."""
    for name, command in COMMANDS.items():
        if name == "neu anlegen":
            continue

        async def story(m, devs):
            b = blind(m)
            await asyncio.sleep(30)
            devs[0].__dict__.update(Device(devs[0].loop, 9, profile="switch", on=0).__dict__)
            await quiet(command(m, b["id"]))
            await asyncio.sleep(60)
        d, = play([{}], story)
        assert d.profile == "switch" and d.relays == [True, False] and not any(x[1] in (*MOTION, "Switch.Set", "Shelly.SetProfile") for x in d.log), (name, d.log)


@pytest.mark.parametrize("block", range(10))
def test_long_random_days(play, block):
    """Drei Rolllaeden, viele Befehle durcheinander und viele Stoerungen. Die Zufallszahlen sind festgelegt, jeder Lauf ist gleich."""
    for seed in range(block * 20, block * 20 + 20):
        rnd = random.Random(seed)

        async def story(m, devs):
            ids = [blind(m, n)["id"] for n in (2, 3, 4)]
            for d in devs:
                d.faults = {rnd.randrange(1, 400): rnd.choice(FAULTS) for _ in range(40)}
            running = []
            for _ in range(60):
                name = rnd.choice([c for c in COMMANDS if c != "neu anlegen"])
                running.append(asyncio.create_task(quiet(COMMANDS[name](m, rnd.choice(ids)))))
                await asyncio.sleep(rnd.choice((0, .01, .3, 2, 8)))
            await asyncio.gather(*running)
            for d in devs:
                d.faults = {}
            await asyncio.sleep(200)
        for d in play([{}, {"profile": "switch", "on": 0}, {"calibrated": True}], story):
            assert not d.broken, f"Zufall {seed}: {d.broken}"
            assert d.hit > 5 and d.fine(), f"Zufall {seed}: {d.hit} Stoerungen, {d.profile} {d.relays} {d.cfg}"


def test_same_every_time(play):
    """Derselbe Fall ergibt bis auf die Hundertstelsekunde denselben Ablauf."""
    async def story(m, devs):
        b = blind(m)
        devs[0].faults = {3: "reset danach", 9: "antwort weg"}
        await quiet(m.move(b["id"], "open"))
        await asyncio.sleep(60)
    assert play([{}], story)[0].log == play([{}], story)[0].log
