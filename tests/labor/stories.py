"""User Stories im Arx-Labor: stories.py [Name ...]   Ohne Namen laufen alle.

Jede Story beginnt beim selben eingefrorenen Stand beider Pis, mit denselben Shellys und Adressen. Gewartet wird auf
das Ergebnis, nicht auf die Uhr. Geprueft wird der Code aus dem Projektordner.
"""
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request

LAB, PHONE = "http://127.0.0.1:8100", "http://127.0.0.1:8090"
WIFI, WIFI_PASS = "Zuhause", "heimnetz1"
ALL = []
REPO, FROZEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../.."), "/v/fertig/code.txt"


def http(url, body=None, timeout=120):
    req = urllib.request.Request(url, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise AssertionError(f"{url}: {e.code} {e.read().decode(errors='replace')[:200]}") from None


def lab(do, **kw):
    return http(LAB + "/do", {"do": do, **kw})


def world():
    return http(LAB + "/state")


def shellys():
    out = {}
    for s in world()["shellys"]:        # bei mehr als drei wiederholen sich die Namen
        out[s["name"] if s["name"] not in out else f"{s['name']} {s['n']}"] = s
    return out


def raw(method, path, body=None):
    return lab("touch", pi="main", method=method, path="/api/" + path, body=body)


def app(method, path, body=None):
    """Am Touchscreen des Main-Pi"""
    d = raw(method, path, body)
    assert d["code"] == 200, f"{method} {path}: {d['code']} {d['text'][:200]}"
    return json.loads(d["text"] or "{}")


def state():
    return app("GET", "state")


def until(what, test, seconds=60):
    """Wartet, bis test() etwas Wahres liefert."""
    end, last = time.monotonic() + seconds, None
    while time.monotonic() < end:
        try:
            last = test()
            if last:
                return last
        except (AssertionError, OSError, KeyError) as e:
            last = e
        time.sleep(.5)
    raise AssertionError(f"Nicht eingetreten in {seconds} s: {what} (zuletzt {str(last)[:300]})")


def job(path, body=None, seconds=120, fails=False):
    app("POST", path, body or {})
    time.sleep(.3)
    j = until(f"{path} fertig", lambda: (j := state()["job"]) and not j["running"] and j, seconds)
    assert bool(j["error"]) == fails, f"{path}: {j['error'] or j['text']}"
    return j


MOVING = ("opening", "closing", "calibrating")


def drive(what="close", seconds=60):
    """Alle fahren und am Motor nachsehen, ob wirklich jeder angekommen ist."""
    want = 0 if what == "close" else 100
    r = app("POST", "all/" + what)
    assert not r.get("failed"), f"Nicht gefahren: {r['failed']}"
    until(f"alle Rollläden auf {want} %", lambda: all(s["window"] == want for s in shellys().values()), seconds)
    # Nicht eingemessen und nicht bewusst von Hand gemessen: Dann behauptet die App auch keine Position
    until("App zeigt dasselbe", lambda: all(b["pos"] == (want if b["calibrated"] or b["manual"] else None) and b["state"] not in MOVING for b in state()["blinds"]), 60)
    until("Motoren stehen", lambda: all(s["state"] not in MOVING for s in shellys().values()), 30)


def go_home(net="192.168.1"):
    if world()["home"]["net"] != net:
        lab("net", net=net)
    job("internet/connect", {"ssid": WIFI, "password": WIFI_PASS}, 120)
    until("Handy erreicht die App", lambda: http(PHONE + "/api/state", timeout=10)["net"]["wlan"], 60)


def take(kind, count, seconds=400):
    """Suchen und alle gefundenen anlegen"""
    found = job({"arx": "setup/scan", "new": "setup/wifi-scan", "home": "setup/home-scan"}[kind], seconds=120)["results"]
    assert len(found) == count, f"{len(found)} statt {count} gefunden: {found}"
    job("setup/many", {"ids": [f.get("mac") or f["ssid"] for f in found]}, seconds)
    return found


def at_repeater(count):
    until(f"{count} Shellys am Hotspot und in der App verbunden",
          lambda: sum(s["wlan"] == "ShellyAP" for s in shellys().values()) == count and sum(bool(b["online"]) for b in state()["blinds"]) == count, 60)
    assert all(s["profile"] == "cover" for s in shellys().values()), "nicht im Rollladen-Modus"


def ready(**places):
    """Shellys aufstellen. arx: haengen schon am Repeater, home: im Heimnetz, new: fabrikneu mit eigenem Hotspot"""
    lab("shellys", places=places)
    n = sum(v for k, v in places.items() if k != "new")
    until("Shellys im WLAN", lambda: sum(bool(s["wlan"]) for s in shellys().values()) == n, 40)


def adopted(count=3):
    ready(arx=count)
    take("arx", count)
    at_repeater(count)


def story(title, **kw):
    def add(f):
        ALL.append((f.__name__, title, f, kw))
        return f
    return add


@story("Shellys hängen schon am Repeater: suchen, alle anlegen, fahren")
def am_repeater():
    adopted()
    drive("close")
    drive("open")


@story("Fabrikneue Shellys mit eigenem Hotspot: suchen, alle einrichten, fahren")
def neu():
    ready(new=3)
    take("new", 3)
    at_repeater(3)
    drive("close")


def from_home(net):
    ready(home=3)
    go_home(net)
    until("Shellys im neuen Heimnetz", lambda: all(s["ip"].startswith(net + ".") for s in shellys().values()), 40)
    take("home", 3)
    at_repeater(3)
    drive("close")
    assert http(PHONE + "/api/state", timeout=15)["net"]["wlan"], "Handy erreicht die App nicht mehr"


@story("Shellys hängen im Heimnetz mit anderem Adressbereich: finden und zum Repeater holen")
def heimnetz_anders():
    from_home("192.168.1")
    assert state()["net"]["apart"] is False


@story("Shellys hängen im Heimnetz mit demselben Adressbereich wie der Hotspot (192.168.8.x)")
def heimnetz_wie_shellys():
    from_home("192.168.8")
    assert state()["net"]["apart"] is True


@story("Shellys hängen im Heimnetz mit demselben Adressbereich wie das Kabel (192.168.10.x)")
def heimnetz_wie_kabel():
    from_home("192.168.10")
    assert state()["net"]["apart"] is True


@story("Gemischt: zwei neu, zwei im Heimnetz, zwei am Repeater")
def gemischt():
    ready(new=2, home=2, arx=2)
    go_home()
    take("arx", 2)
    take("home", 2)
    take("new", 2)
    at_repeater(6)
    drive("close", 80)


@story("Falsches WLAN-Passwort wird gemeldet, danach klappt das richtige")
def falsches_passwort():
    j = job("internet/connect", {"ssid": WIFI, "password": "ganzfalsch"}, 150, fails=True)
    assert "Passwort" in j["error"], j["error"]
    go_home()


@story("Kurzer Aussetzer beim Fahrbefehl: Der Rollladen fährt trotzdem")
def aussetzer():
    adopted()
    s = shellys()["Bad"]
    lab("shelly-blink", n=s["n"], seconds=2)
    drive("close")


@story("Stopp während der Wiederholung: Der Rollladen fährt nicht mehr los")
def stopp_gewinnt():
    adopted()
    s = shellys()["Bad"]
    lab("shelly-blink", n=s["n"], seconds=3)
    bid = next(b["id"] for b in state()["blinds"] if b["ip"] == s["ip"])
    http(LAB + "/do", {"do": "touch-many", "pi": "main", "calls": [["POST", f"blinds/{bid}/close", 0], ["POST", f"blinds/{bid}/stop", 1.5]]})
    until("Shelly wieder verbunden", lambda: next(b for b in state()["blinds"] if b["id"] == bid)["online"], 30)
    time.sleep(6)       # hier ist das Warten selbst die Pruefung: Es darf nichts nachkommen
    assert shellys()["Bad"]["window"] == 100, "ist nach dem Stopp noch losgefahren"


@story("LAN-Kabel ab: App meldet es, nach dem Anstecken geht alles wieder")
def kabel_ab():
    adopted()
    lab("cable", on=False)
    until("App meldet den Repeater als weg", lambda: state()["repeater"] is False, 30)
    lab("cable", on=True)
    until("Repeater wieder da", lambda: state()["repeater"], 60)
    at_repeater(3)
    drive("close")


@story("Router fällt aus: Rollläden gehen weiter, danach verbindet sich der Main-Pi von selbst")
def router_aus():
    adopted()
    go_home()
    lab("router", on=False)
    until("App meldet das Internet als weg", lambda: not state()["net"]["wlan"], 60)
    drive("close")
    lab("router", on=True)
    until("Handy erreicht die App wieder", lambda: http(PHONE + "/api/state", timeout=10)["net"]["wlan"], 150)


@story("Wandtaster: Die App zeigt, dass der Rollladen von Hand gefahren wurde")
def wandtaster():
    adopted()
    job(f"blinds/{next(b['id'] for b in state()['blinds'] if b['mac'] == shellys()['Bad']['mac'])}/calibrate")
    drive("open")
    lab("press", n=shellys()["Bad"]["n"], key="Close")
    until("Motor unten", lambda: shellys()["Bad"]["window"] == 0, 40)
    until("App zeigt genau einen geschlossen", lambda: [b["pos"] for b in state()["blinds"]].count(0) == 1, 60)


@story("Tasterart: Ein Taster für alles, danach Schalter mit vertauschten Anschlüssen")
def tasterart():
    adopted()
    drive("open")
    s = shellys()["Bad"]
    b = next(b for b in state()["blinds"] if b["mac"] == s["mac"])
    press = lambda key: lab("press", n=s["n"], key=key)
    now = lambda: shellys()["Bad"]["state"]
    app("PUT", f"blinds/{b['id']}/buttons", {"kind": "ein", "swap": False})
    for want in ("closing", "stopped", "opening", "stopped"):
        press("Open")
        assert now() == want, f"{now()} statt {want}"
        time.sleep(1.5)
    app("PUT", f"blinds/{b['id']}/buttons", {"kind": "schalter", "swap": True})
    press("Open")       # S1 ist jetzt runter und rastet ein
    assert now() == "closing", now()
    until("Motor unten", lambda: shellys()["Bad"]["window"] == 0, 40)
    press("Open")
    assert now() == "stopped" and app("GET", f"blinds/{b['id']}/buttons") == {"kind": "schalter", "swap": True}


@story("Einmessen: danach zeigt die App genau die Position des Shelly, auch am Wandtaster und nach einem Stromausfall")
def einmessen():
    adopted()
    s = shellys()["Bad"]
    b = next(b for b in state()["blinds"] if b["mac"] == s["mac"])
    mine = lambda: next(x for x in state()["blinds"] if x["id"] == b["id"])
    same = lambda: until("App und Shelly gleich", lambda: mine()["state"] not in MOVING and mine()["pos"] == round(shellys()["Bad"]["window"]), 40)
    assert mine()["pos"] is None, "Position geraten"
    assert raw("POST", f"blinds/{b['id']}/position", {"pos": 50})["code"] == 400
    job(f"blinds/{b['id']}/calibrate")
    assert mine()["calibrated"] and mine()["pos"] == 100
    app("POST", f"blinds/{b['id']}/position", {"pos": 40})
    until("Motor auf 40 %", lambda: round(shellys()["Bad"]["window"]) == 40, 40)
    same()
    lab("press", n=s["n"], key="Close")
    time.sleep(2)
    lab("press", n=s["n"], key="Close")
    same()
    assert 0 < mine()["pos"] < 40, mine()["pos"]
    lab("shelly-power", n=s["n"], on=False)
    until("nicht erreichbar", lambda: mine()["online"] is False, 60)
    lab("shelly-power", n=s["n"], on=True)
    until("wieder da", lambda: mine()["online"], 90)
    same()
    drive("close")
    drive("open")


@story("Shelly ohne Strom: Die anderen fahren, er wird als nicht erreichbar angezeigt")
def shelly_ohne_strom():
    adopted()
    s = shellys()["Bad"]
    lab("shelly-power", n=s["n"], on=False)
    until("als nicht erreichbar angezeigt", lambda: [b["online"] for b in state()["blinds"]].count(False) == 1, 40)
    app("POST", "all/close")
    until("die anderen sind zu", lambda: sorted(x["window"] for x in shellys().values()) == [0, 0, 100], 60)
    lab("shelly-power", n=s["n"], on=True)
    at_repeater(3)
    drive("close")


@story("Motor klemmt: Der Shelly hält ihn an, die App meldet es, danach fährt er wieder")
def motor_klemmt():
    adopted()
    drive("open")
    s = shellys()["Bad"]
    b = next(b for b in state()["blinds"] if b["mac"] == s["mac"])
    mine = lambda: next(x for x in state()["blinds"] if x["id"] == b["id"])
    for dir, end in (("close", 0), ("open", 100)):      # wie "Zeiten messen" in der App
        app("POST", f"blinds/{b['id']}/measure", {"dir": dir})
        until(f"Bad am Anschlag ({end} %)", lambda: shellys()["Bad"]["window"] == end, 60)
        r = app("POST", f"blinds/{b['id']}/measured")
        app("PUT", "times", {"blinds": [b["id"]], "up" if dir == "open" else "down": r["seconds"], "down" if dir == "open" else "up": 30})
    assert mine()["guard"] == 150, mine()
    time.sleep(5)       # naechste Abfrage uebertraegt die Grenze
    lab("jam", n=s["n"], on=True)
    app("POST", "all/close")
    until("App meldet das Klemmen", lambda: mine()["jam"] and mine()["state"] == "stopped", 15)
    until("die anderen sind zu", lambda: sorted(x["window"] for x in shellys().values()) == [0, 0, 100], 60)
    assert mine()["pos"] > 50 and [x["jam"] for x in state()["blinds"]].count(True) == 1, state()["blinds"]
    lab("jam", n=s["n"], on=False)
    drive("close")
    assert not mine()["jam"]


@story("Angelegte Shellys hängen wieder im Heimnetz: finden und zurückholen")
def angelegt_aber_im_heimnetz():
    adopted()
    go_home()
    lab("shellys-home")
    until("Shellys im Heimnetz", lambda: all(s["wlan"] == WIFI for s in shellys().values()), 40)
    until("App zeigt sie als nicht erreichbar", lambda: all(b["online"] is False for b in state()["blinds"]), 60)
    before = [(b["id"], b["name"], b["ip"]) for b in state()["blinds"]]
    take("home", 3)
    at_repeater(3)
    assert [(b["id"], b["name"], b["ip"]) for b in state()["blinds"]] == before, "Die Einträge haben sich geändert"
    drive("close")


@story("Angelegter Shelly wird auf Werkseinstellung zurückgesetzt: neu einrichten, Eintrag bleibt, fährt erst im Rollladen-Modus")
def werksreset():
    adopted()
    before = [(b["id"], b["name"], b["ip"]) for b in state()["blinds"]]
    lab("shelly-reset", n=shellys()["Bad"]["n"])
    until("als nicht erreichbar angezeigt", lambda: [b["online"] for b in state()["blinds"]].count(False) == 1, 40)
    assert app("POST", "all/open").get("failed"), "Nicht erreichbarer Shelly wurde nicht gemeldet"
    take("new", 1)
    at_repeater(3)
    assert [(b["id"], b["name"], b["ip"]) for b in state()["blinds"]] == before, "Die Einträge haben sich geändert"
    drive("close")


@story("Jemand stellt einen Shelly auf Schalter und fährt sofort alle: erst umgestellt, dann gefahren")
def auf_schalter_gestellt():
    adopted()
    lab("shelly-switch", n=shellys()["Bad"]["n"])
    drive("close")
    at_repeater(3)


@story("Repeater verliert den Strom: Nach dem Hochfahren verbinden sich alle von selbst", fresh=True)
def repeater_stromausfall():
    adopted()
    lab("power", pi="repeater", on=False)
    until("App meldet den Repeater als weg", lambda: state()["repeater"] is False, 60)
    lab("power", pi="repeater", on=True, freezable=True)
    until("Repeater wieder da", lambda: state()["repeater"], 300)
    at_repeater(3)
    drive("close")


def code():
    """Fingerabdruck von allem, was im eingefrorenen Stand steckt. Sonst liefen die Stories unbemerkt mit altem Code."""
    h = hashlib.sha256()
    for top in ("server", "image", "tests/labor/imsystem", "tests/labor/agent.py", "tests/labor/touch.py"):
        top = os.path.join(REPO, top)
        for f in sorted([top] if os.path.isfile(top) else [os.path.join(d, n) for d, _, names in os.walk(top) for n in names if "__pycache__" not in d]):
            h.update(f.encode() + open(f, "rb").read())
    return h.hexdigest()


def frozen():
    return os.path.exists(FROZEN) and open(FROZEN).read() == code()


def prepare():
    """Beide Pis mit dem Code aus dem Ordner von der frisch installierten Karte hochfahren und einfrieren."""
    print("Bereite den Ausgangsstand vor …", flush=True)
    for p in ("main", "repeater"):
        lab("power", pi=p, on=False)
        lab("stick", pi=p, on=False)
    lab("load" if world()["saved"] else "save")
    now = code()
    lab("code", on=True)
    lab("shellys", places={})
    for p in ("main", "repeater"):
        lab("power", pi=p, on=True, freezable=True)
    until("Main-Pi antwortet und sieht den Repeater", lambda: state()["repeater"] is True, 400)
    until("Hotspot läuft", lambda: (state()["system"]["repeater"] or {}).get("wlan") == "In Ordnung", 120)
    app("PUT", "auto-update", {"on": False})
    assert not state()["blinds"], "Der Main-Pi ist nicht leer"
    time.sleep(20)          # Nachlaufende Dienste des Systemstarts
    lab("freeze", name="bereit")
    with open(FROZEN, "w") as f:
        f.write(now)


def begin():
    lab("thaw", name="bereit")
    # Nach einem Absturz von Docker kann im Abbild ein aelterer Stand stecken
    if until("Main-Pi antwortet", lambda: lab("touch", pi="main", method="GET", path="/static/stand.txt", body=None), 40)["text"] != code():
        prepare()
        lab("thaw", name="bereit")
    lab("shellys", places={})
    if world()["home"]["net"] != "192.168.1":
        lab("net", net="192.168.1")
    until("beide Pis laufen", lambda: state()["repeater"] is True and not state()["blinds"], 40)


def main():
    names = sys.argv[1:]
    forced = "--vorbereiten" in names
    if forced:
        names.remove("--vorbereiten")
    if forced or not frozen():
        prepare()
    todo = [s for s in ALL if not names or s[0] in names]
    unknown = set(names) - {s[0] for s in ALL}
    if unknown:
        sys.exit(f"Unbekannt: {', '.join(unknown)}. Es gibt: {', '.join(s[0] for s in ALL)}")
    todo.sort(key=lambda s: bool(s[3].get("fresh")))    # Stromausfall zuletzt, danach passt der eingefrorene Stand nicht mehr zum laufenden Pi
    bad = 0
    for name, title, run, _ in todo:
        t = time.monotonic()
        try:
            begin()
            run()
            print(f"OK      {name}: {title} ({time.monotonic() - t:.0f} s)", flush=True)
        except Exception as e:
            bad += 1
            print(f"FEHLER  {name}: {title} ({time.monotonic() - t:.0f} s)\n        {e}", flush=True)
            for s in world()["shellys"]:
                print("        " + ", ".join(f"{k}={s[k]}" for k in ("name", "wlan", "ip", "why", "ap", "power", "window", "state", "last")), flush=True)
    print(f"{len(todo) - bad} von {len(todo)} bestanden")
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
