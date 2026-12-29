#!/usr/bin/python3
"""Laeuft auf dem Repeater: Hotspot fuer die Shellys und Bruecke per LAN-Kabel zum Main-Pi.

Meldet dem Main-Pi regelmaessig seinen Zustand, bekommt in der Antwort das gueltige Hotspot-Passwort
und fuehrt fuer ihn die wenigen WLAN-Befehle aus, die zum Einrichten neuer Shellys noetig sind.
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import diagnose  # noqa: E402

MAIN = os.environ.get("BC_SERVER", "192.168.10.2")
RADIO = "funk0"
HOTSPOT, SETUP = "blindcontrol-hotspot", "blindcontrol-setup"
STATE = "/var/lib/blindcontrol/hotspot.json"
PORT = 8011
lock = threading.RLock()
last_command = [-1000.0]
version, wlan, answer = [""], [""], [{}]


def nmcli(*args, timeout=60):
    try:
        p = subprocess.run(["nmcli", *args], capture_output=True, text=True, errors="replace", timeout=timeout)
        return p.returncode, p.stdout, p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 1, "", "WLAN antwortet nicht"


def allowed(args):
    """Nur Hotspot und Einrichtungs-Verbindung auf dem eigenen Funkmodul, sonst nichts."""
    if not isinstance(args, list) or not 3 < len(args) < 40 or not all(isinstance(a, str) and len(a) < 200 for a in args):
        return False
    a = args[2:] if args[0] == "--wait" and args[1].isdigit() else args
    if a[:2] in (["connection", "up"], ["connection", "down"], ["connection", "delete"]):
        return len(a) == 4 and a[2] == "id" and (a[3] == SETUP or a[3] == HOTSPOT and a[1] != "delete")
    if a[:5] == ["connection", "modify", "--temporary", "id", HOTSPOT]:
        return len(a) == 7 and a[5] == "wifi-sec.psk"
    if a[:10] == ["connection", "add", "save", "no", "type", "wifi", "con-name", SETUP, "ifname", RADIO]:
        return True
    return a == ["-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list", "ifname", RADIO, "--rescan", "yes"]


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.client_address[0] == "127.0.0.1" and self.path == "/api/state":  # fuer update.py
            return self.reply(200, {"version": version[0], "blinds": [],
                                    "job": {"running": time.monotonic() - last_command[0] < 120}})
        if self.client_address[0] != MAIN or self.path != "/diagnose":
            return self.reply(403, {})
        self.reply(200, diagnose.collect())

    def do_POST(self):
        if self.client_address[0] != MAIN or self.path != "/nmcli":
            return self.reply(403, {})
        try:
            d = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 10000)))
            args, timeout = d["args"], min(float(d.get("timeout", 60)), 90)
        except (ValueError, TypeError, KeyError):
            return self.reply(400, {})
        if not allowed(args):
            return self.reply(403, {})
        with lock:
            last_command[0] = time.monotonic()
            code, out, err = nmcli(*args, timeout=timeout)
            last_command[0] = time.monotonic()
        self.reply(200, {"code": code, "out": out, "err": err})

    def log_message(self, *_):
        pass


def bridge():
    """Der Main-Pi erreicht die Shellys ueber diesen Pi. Sie sehen dabei nur dessen Adresse im Hotspot."""
    with open("/proc/sys/net/ipv4/ip_forward", "w") as f:
        f.write("1")
    subprocess.run(["nft", "-f", "-"], text=True, check=True, input=f"""table ip blindcontrol
delete table ip blindcontrol
table ip blindcontrol {{
  chain nach {{
    type nat hook postrouting priority 100;
    ip saddr {MAIN} oifname "{RADIO}" masquerade
  }}
  chain durch {{
    type filter hook forward priority 0; policy drop;
    ct state established,related accept
    ip saddr {MAIN} oifname "{RADIO}" accept
  }}
}}
""")


def use_password(password):
    """Der Main-Pi kennt das gueltige Passwort. Auch ein frisch installierter Repeater uebernimmt es so."""
    if not isinstance(password, str) or not 8 <= len(password) <= 63 or not password.isascii():
        return
    try:
        with open(STATE, encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    if saved.get("passwort") != password:
        with open(os.open(STATE + ".neu", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(saved | {"passwort": password, "quelle": "app"}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(STATE + ".neu", STATE)
    code, active, _ = nmcli("-s", "-e", "no", "-g", "802-11-wireless-security.psk", "connection", "show", "id", HOTSPOT)
    if code == 0 and active.rstrip("\n") != password:
        print("Hotspot-Passwort vom Main-Pi übernommen", flush=True)
        nmcli("connection", "modify", "--temporary", "id", HOTSPOT, "wifi-sec.psk", password)
        nmcli("--wait", "30", "connection", "up", "id", HOTSPOT)


def keep_hotspot():
    """Bricht die Verbindung zum Main-Pi mitten in einer Einrichtung ab, kommt der Hotspot von selbst zurueck."""
    if time.monotonic() - last_command[0] < 120:
        return
    code, out, _ = nmcli("-t", "-f", "NAME", "connection", "show", "--active")
    if code == 0 and HOTSPOT not in out.split():
        code, _, out = nmcli("--wait", "30", "connection", "up", "id", HOTSPOT)
    if code == 0:
        wlan[0] = "In Ordnung"
        return
    try:
        with open("/run/blindcontrol/funk.txt", encoding="utf-8") as f:
            chip = f.read().strip()
    except OSError:
        chip = ""
    wlan[0] = chip if chip not in ("", "bereit") else f"Hotspot startet nicht ({out[:120]})" if out else "Hotspot startet nicht"


def radio_loop():
    """Eigener Faden: Haengt das WLAN, bleibt der Repeater fuer den Main-Pi trotzdem sichtbar."""
    while True:
        try:
            with lock:
                if answer[0].get("hotspot") and time.monotonic() - last_command[0] > 20:
                    use_password(answer[0]["hotspot"])
                keep_hotspot()
        except Exception as e:
            print(f"Repeater: {e!r}", flush=True)
        time.sleep(15)


def report(system):
    req = urllib.request.Request(f"http://{MAIN}/api/repeater", json.dumps(system.read() | {"wlan": wlan[0]}).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read(5000))


def main():
    sys.path.insert(0, "/opt/blindcontrol/aktuell/server")
    from blindcontrol import __version__
    from blindcontrol.sysinfo import System
    system, n, version[0] = System(__version__), 0, __version__
    bridge()
    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever, daemon=True).start()
    threading.Thread(target=radio_loop, daemon=True).start()
    while True:
        try:
            system.watch()
            if n % 3 == 0:
                try:
                    got = report(system)
                except (OSError, ValueError):
                    got = {}  # Main-Pi gerade nicht erreichbar, der Hotspot laeuft trotzdem
                answer[0] = got if isinstance(got, dict) else {}
        except Exception as e:
            print(f"Repeater: {e!r}", flush=True)
        n += 1
        time.sleep(5)


if __name__ == "__main__":
    main()
