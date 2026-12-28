#!/usr/bin/python3
"""Liest blindcontrol.txt bei jedem Start und richtet Netzwerk, Rolle und SSH danach ein."""
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys

BOOT = os.environ.get("BC_BOOT", "/boot/firmware")
ROOT = os.environ.get("BC_ROOT", "")
DEFAULTS = {"name": "arx-home", "rolle": "server", "hotspot_name": "ShellyAP", "hotspot_passwort": "",
            "hotspot_ip": "192.168.8.1", "hotspot_kanal": "6", "wlan_land": "AT",
            "server_ip": "192.168.10.2", "anzeige_ip": "192.168.10.3", "drehung": "0",
            "ssh_passwort": "", "automatisch": ""}


def warn(text):
    print("blindcontrol.txt:", text, file=sys.stderr, flush=True)


def is_ip(v):
    try:
        ipaddress.IPv4Address(v)
        return True
    except ValueError:
        return False


CHECKS = {
    "name": lambda v: re.fullmatch("[a-z0-9]([a-z0-9-]{0,40}[a-z0-9])?", v),
    "rolle": lambda v: v in ("server", "anzeige", "installer"),
    "automatisch": lambda v: v in ("", "server", "anzeige"),
    "hotspot_name": lambda v: 1 <= len(v.encode()) <= 32,
    "hotspot_passwort": lambda v: v == "" or 8 <= len(v) <= 63 and v.isascii(),
    "hotspot_ip": is_ip, "server_ip": is_ip, "anzeige_ip": is_ip,
    "hotspot_kanal": lambda v: v in [str(i) for i in range(1, 14)],
    "wlan_land": lambda v: re.fullmatch("[A-Z]{2}", v),
    "drehung": lambda v: v in ("0", "90", "180", "270"),
}


def read_config():
    cfg = dict(DEFAULTS)
    try:
        with open(f"{BOOT}/blindcontrol.txt", encoding="utf-8-sig", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError as e:
        warn(f"nicht lesbar, nutze Standardwerte ({e})")
        lines = []
    for line in lines:
        key, sep, val = line.partition("=")
        key, val = key.strip().lower(), val.strip()
        if not sep or key.startswith("#"):
            continue
        if key not in cfg:
            warn(f"unbekannte Einstellung {key}")
        elif key in CHECKS and not CHECKS[key](val):
            warn(f"ungueltiger Wert bei {key}, nutze {cfg[key]}")
        else:
            cfg[key] = val
    return cfg


def write(path, text, mode=0o644):
    path = ROOT + path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return
    except OSError:
        pass
    tmp = path + ".neu"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def hotspot_password(wanted):
    """Gespeichertes Passwort; eine neue Vorgabe in blindcontrol.txt hat Vorrang.

    In der Oberflaeche geaenderte Passwoerter bleiben gueltig, solange die Vorgabe gleich bleibt.
    """
    state = "/var/lib/blindcontrol/hotspot.json"
    try:
        with open(ROOT + state, encoding="utf-8") as f:
            d = json.load(f)
        if not CHECKS["hotspot_passwort"](d["passwort"]) or not d["passwort"]:
            d = {}
    except (OSError, ValueError, KeyError, TypeError):
        d = {}
    if wanted and wanted != d.get("txt"):
        d = {"passwort": wanted, "quelle": "txt", "txt": wanted}
    elif not d:
        d = {"passwort": secrets.token_hex(8), "quelle": "zufall", "txt": ""}
    write(state, json.dumps(d), 0o600)
    return d["passwort"]


def keyfile(v):
    """Escaping fuer Werte in NetworkManager-Dateien."""
    return v.replace("\\", "\\\\")


def env_value(v):
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`") + '"'


def main():
    c = read_config()
    server = c["rolle"] == "server"
    nm = "/etc/NetworkManager/system-connections/"
    installer = c["rolle"] == "installer"
    lan_ip = c["server_ip"] if server else c["anzeige_ip"]
    if installer:
        lan_ip = "192.168.10.4"
    # Feste Adresse plus zusaetzlich DHCP, falls ein Router vorhanden ist
    write(nm + "blindcontrol-lan.nmconnection", f"""[connection]
id=blindcontrol-lan
uuid=5f0c1a52-6a0e-4d0b-9f0e-2b1c00000001
type=ethernet
autoconnect-retries=0

[ipv4]
method=auto
address1={lan_ip}/24
dhcp-timeout=2147483647
may-fail=true

[ipv6]
method=auto
may-fail=true
""", 0o600)
    hotspot = nm + "blindcontrol-hotspot.nmconnection"
    if server:
        password = hotspot_password(c["hotspot_passwort"])
        write(hotspot, f"""[connection]
id=blindcontrol-hotspot
uuid=5f0c1a52-6a0e-4d0b-9f0e-2b1c00000002
type=wifi
interface-name=shelly0
autoconnect-retries=0

[wifi]
mode=ap
band=bg
channel={c['hotspot_kanal']}
ssid={keyfile(c['hotspot_name']).replace(';', chr(92) + ';')}
powersave=2

[wifi-security]
key-mgmt=wpa-psk
proto=rsn;
pairwise=ccmp;
group=ccmp;
pmf=1
psk={keyfile(password)}

[ipv4]
method=shared
address1={c['hotspot_ip']}/24

[ipv6]
method=disabled
""", 0o600)
    elif os.path.exists(ROOT + hotspot):
        os.remove(ROOT + hotspot)

    internet = nm + "blindcontrol-internet.nmconnection"
    try:
        with open(ROOT + "/var/lib/blindcontrol/internet.json", encoding="utf-8") as f:
            net = json.load(f)
        ssid, pw = net["ssid"], net["passwort"]
        text = f"""[connection]
id=blindcontrol-internet
uuid=5f0c1a52-6a0e-4d0b-9f0e-2b1c00000003
type=wifi
interface-name=internet0
autoconnect-retries=0

[wifi]
mode=infrastructure
ssid={keyfile(ssid).replace(';', chr(92) + ';')}
"""
        if pw:
            text += f"\n[wifi-security]\nkey-mgmt=wpa-psk\npsk={keyfile(pw)}\n"
        text += "\n[ipv4]\nmethod=auto\n\n[ipv6]\nmethod=auto\n"
    except (OSError, ValueError, KeyError, TypeError):
        text = None
    if server and text:
        write(internet, text, 0o600)
    elif os.path.exists(ROOT + internet):
        os.remove(ROOT + internet)

    nets = f"{c['hotspot_ip']}/24,{c['server_ip']}/24"
    write("/run/blindcontrol/env", "".join(f"{k}={env_value(v)}\n" for k, v in {
        "BC_HOTSPOT_SSID": c["hotspot_name"],
        "BC_HOTSPOT_IP": c["hotspot_ip"], "BC_SCAN_NETS": nets,
        "BC_IMPORT": "/run/blindcontrol/import.json", "BC_SERVER": "127.0.0.1" if installer else c["server_ip"],
        "BC_AUTO": c["automatisch"] if installer else "",
        "BC_ROTATE": c["drehung"]}.items()), 0o600)
    try:  # die Boot-Partition ist nur fuer root lesbar
        with open(f"{BOOT}/import.json", encoding="utf-8-sig") as f:
            write("/run/blindcontrol/import.json", f.read())
    except (OSError, ValueError):
        pass
    write("/run/blindcontrol/rolle-" + c["rolle"], "")
    if ROOT:
        return

    name = c["name"] if server else f"{c['name']}-{c['rolle']}"
    write("/etc/hosts", f"127.0.0.1 localhost\n127.0.1.1 {name}\n::1 localhost ip6-localhost ip6-loopback\n")
    write("/etc/hostname", name + "\n")
    subprocess.run(["hostname", name])
    subprocess.run(["iw", "reg", "set", c["wlan_land"]])
    if c["ssh_passwort"]:
        subprocess.run(["chpasswd"], input=f"pi:{c['ssh_passwort']}\n", text=True)
        subprocess.run(["ssh-keygen", "-A"])
        subprocess.run(["systemctl", "start", "--no-block", "ssh.service"])


if __name__ == "__main__":
    main()
