#!/usr/bin/python3
"""Automatische Updates nach dem A/B-Prinzip.

/opt/blindcontrol/a und /b enthalten je eine Version, der Link "aktuell" zeigt auf die laufende.
Die neue Version kommt in den freien Platz. Startet sie nicht sauber, wird zurueckgeschaltet.
"""
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request

ROOT = os.environ.get("BC_ROOT", "")
APP = ROOT + "/opt/blindcontrol"
LINK = APP + "/aktuell"
STATE = ROOT + "/var/lib/blindcontrol-update/status.json"
DATA = ROOT + "/var/lib/blindcontrol/blindcontrol.json"
# Der Repeater hat kein Internet: Er holt sich die Version, die auf dem Main-Pi gerade laeuft, ueber das LAN-Kabel
REPEATER = os.path.exists(ROOT + "/run/blindcontrol/rolle-repeater")
SOURCE = os.environ.get("BC_UPDATE_URL") or (
    f"http://{os.environ.get('BC_SERVER', '192.168.10.2')}/api/paket" if REPEATER else
    "https://github.com/burgstallerstefan/BlindControl/releases/latest/download")
SERVER = os.environ.get("BC_UPDATE_SERVER") or ("http://127.0.0.1:8011" if REPEATER else "http://127.0.0.1")
SERVICE = "bc-repeater.service" if REPEATER else "blindcontrol.service"
WAIT = float(os.environ.get("BC_UPDATE_WAIT", "120"))
MAX_SIZE = 20 * 2**20


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".neu"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE)


def fetch(url, limit, timeout=60):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Datei zu gross")
    return data


def number(v):
    return tuple(int(x) for x in v.split("."))


def version_of(slot):
    try:
        with open(f"{APP}/{slot}/server/blindcontrol/__init__.py", encoding="utf-8") as f:
            return re.search(r'__version__ = "([\d.]+)"', f.read()).group(1)
    except (OSError, AttributeError):
        return "0"


def current():
    return os.path.basename(os.readlink(LINK))


def switch(slot):
    tmp = LINK + ".neu"
    if os.path.lexists(tmp):
        os.remove(tmp)
    os.symlink(slot, tmp)
    os.replace(tmp, LINK)
    os.sync()


def server_state():
    try:
        return json.loads(fetch(SERVER + "/api/state", 2**20, 5))
    except (OSError, ValueError):
        return None


def healthy(version):
    """Die neue Version muss antworten und danach durchgehend weiterlaufen."""
    end, good = time.monotonic() + WAIT, 0
    while time.monotonic() < end:
        good = good + 1 if (server_state() or {}).get("version") == version else 0
        if good >= 5:
            return True
        time.sleep(WAIT / 60)
    return False


def restart():
    subprocess.run(os.environ.get("BC_UPDATE_RESTART", "systemctl restart " + SERVICE).split(), check=False)


def busy():
    s = server_state()
    if s is None:
        return False
    return s["job"]["running"] or any(b["state"] in ("opening", "closing", "calibrating") for b in s["blinds"])


def unpack(data, slot):
    path = f"{APP}/{slot}"
    if slot == current():
        raise RuntimeError("Laufende Version darf nicht ueberschrieben werden")
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        t.extractall(path, filter="data")
    # Laesst sich die Version ueberhaupt laden? Noch laeuft die alte ungestoert weiter.
    subprocess.run([sys.executable, "-c", "import blindcontrol.__main__"], check=True, timeout=120,
                   env={"PYTHONPATH": path + "/server", "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"})
    if REPEATER:
        subprocess.run([sys.executable, "-c", "import repeater"], check=True, timeout=120,
                       env={"PYTHONPATH": path + "/programme", "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"})
    os.sync()


def confirm(st):
    """Wartet auf die neue Version; auch nach einem Stromausfall mitten im Update."""
    p = st["pending"]
    if healthy(p["to"]):
        st.update(last=f"Version {p['to']} eingespielt", when=time.time(), pending=None)
        save(st)
        print(st["last"], flush=True)
        return True
    switch(p["back"])
    restart()
    st.setdefault("bad", []).append(p["to"])
    st.update(last=f"Version {p['to']} startete nicht sauber, vorige Version wiederhergestellt",
              when=time.time(), pending=None)
    save(st)
    print(st["last"], flush=True)
    return False


def main():
    st = load(STATE)
    if st.get("pending"):
        confirm(st)
        return
    if load(DATA).get("settings", {}).get("auto_update", True) is False:
        return
    try:
        new = json.loads(fetch(SOURCE + "/version.json", 10000, 20))
        version, digest = new["version"], new["sha256"]
        if not re.fullmatch(r"\d+(\.\d+){1,3}", version) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Ungueltige Versionsangabe")
    except urllib.error.HTTPError as e:
        st.update(check="Noch keine Version veröffentlicht" if e.code == 404 else f"GitHub antwortet mit Fehler {e.code}",
                  online=True, checked=time.time())
        return save(st)
    except (OSError, ValueError, KeyError, TypeError) as e:
        st.update(check="Kein Internet", online=False)
        save(st)
        return print(f"Pruefung: {e}", flush=True)
    st.update(check="Aktuell", online=True, checked=time.time())
    cur = current()
    if number(version) <= number(version_of(cur)) or version in st.get("bad", []):
        return save(st)
    slot = "b" if cur == "a" else "a"
    try:
        data = fetch(SOURCE + "/blindcontrol-app.tar.gz", MAX_SIZE)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Pruefsumme stimmt nicht")
        unpack(data, slot)
        if version_of(slot) != version:
            raise ValueError("Paket enthaelt eine andere Version")
    except (OSError, ValueError, tarfile.TarError) as e:
        st.update(check=f"Laden von Version {version} fehlgeschlagen, neuer Versuch folgt")
        save(st)
        return print(f"Laden: {e}", flush=True)
    except subprocess.SubprocessError as e:
        st.setdefault("bad", []).append(version)
        st.update(last=f"Version {version} ist fehlerhaft und wurde übersprungen", when=time.time())
        save(st)
        return print(e, flush=True)
    for _ in range(60):  # nicht mitten in einer Fahrt umschalten
        if not busy():
            break
        time.sleep(5)
    else:
        return save(st)
    st["pending"] = {"to": version, "back": cur}
    save(st)
    switch(slot)
    restart()
    confirm(st)


if __name__ == "__main__":
    main()
