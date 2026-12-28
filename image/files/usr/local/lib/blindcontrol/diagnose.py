#!/usr/bin/python3
"""Sammelt auf beiden Pis Protokolle und Zustand fuer die Fehlersuche (als root). Passwoerter kommen nicht hinein."""
import glob
import json
import os
import re
import subprocess
import urllib.request
import zipfile

ROOT = os.environ.get("BC_ROOT", "")
MAX = 3 * 2**20  # je Datei, das Ende ist am wichtigsten
COMMANDS = {
    "protokoll.txt": ["journalctl", "-b", "-n", "15000", "--no-pager", "-o", "short-iso"],
    "protokoll-davor.txt": ["journalctl", "-b", "-1", "-n", "5000", "--no-pager", "-o", "short-iso"],
    "kernel.txt": ["dmesg"],
    "dienste.txt": ["systemctl", "list-units", "--all", "--no-pager", "bc-*", "blindcontrol*", "NetworkManager*", "wpa*", "avahi*"],
    "fehler-dienste.txt": ["systemctl", "--failed", "--no-pager"],
    "netz.txt": ["nmcli", "device", "show"],
    "netz-verbindungen.txt": ["nmcli", "connection", "show"],
    "netz-adressen.txt": ["ip", "address"],
    "netz-routen.txt": ["ip", "route"],
    "wlan.txt": ["iw", "dev"],
    "wlan-land.txt": ["iw", "reg", "get"],
    "module.txt": ["lsmod"],
    "laufwerke.txt": ["lsblk", "-o", "NAME,SIZE,TRAN,FSTYPE,LABEL,MOUNTPOINT"],
    "platz.txt": ["df", "-h"],
    "speicher.txt": ["free", "-m"],
    "programme.txt": ["ps", "-eo", "pid,user,pcpu,pmem,etime,comm"],
}
FILES = ["/proc/cmdline", "/proc/device-tree/model", "/proc/bus/input/devices", "/proc/interrupts",
         "/boot/firmware/config.txt", "/run/blindcontrol/funk.txt", "/sys/class/thermal/thermal_zone0/temp",
         "/sys/class/hwmon/hwmon*/in0_lcrit_alarm", "/sys/class/net/*/operstate", "/sys/class/rfkill/*/soft",
         "/sys/class/rfkill/*/hard", "/sys/bus/sdio/devices/*/uevent", "/sys/bus/platform/devices/*.mmcnr/uevent",
         "/proc/device-tree/soc/firmware/expgpio/gpio-line-names", "/sys/kernel/debug/gpio", "/sys/kernel/debug/clk/clk_summary",
         "/sys/kernel/debug/mmc*/ios", "/sys/kernel/debug/mmc*/err_stats", "/sys/kernel/debug/pinctrl/*/pinmux-pins",
         "/sys/kernel/debug/pinctrl/*/pins"]


def secrets():
    """Alles, was nicht hinaus darf: Hotspot, Heimnetz, SSH."""
    found = set()
    for name in ("hotspot.json", "internet.json"):
        try:
            with open(f"{ROOT}/var/lib/blindcontrol/{name}", encoding="utf-8") as f:
                d = json.load(f)
            found |= {d.get("passwort"), d.get("txt")}
        except (OSError, ValueError, AttributeError):
            pass
    return sorted((s for s in found if isinstance(s, str) and len(s) >= 4), key=len, reverse=True)


def hide(text, words):
    for w in words:
        text = text.replace(w, "***")
    return text


def clean(text, words):
    text = hide(text, words)
    return re.sub(r"(?i)((?:psk|passwor[dt]|password)\S*\s*[=:]\s*)\S+", r"\1***", text)


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(MAX).strip("\0\n ")
    except OSError as e:
        return f"({e.strerror})"


def run(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=12, check=False)
        return (r.stdout + r.stderr).decode(errors="replace")[-MAX:]
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"({e})"


def collect():
    words = secrets()
    out = {name: run(cmd) for name, cmd in COMMANDS.items()}
    out["zustand.txt"] = "\n\n".join(f"== {p}\n{read(p)}" for f in FILES for p in sorted(glob.glob(ROOT + f)))
    return {name: clean(text, words) for name, text in out.items()}


def from_repeater(ip, port=8011):
    try:
        with urllib.request.urlopen(f"http://{ip}:{port}/diagnose", timeout=45) as r:
            d = json.loads(r.read(60 * 2**20))
        return {os.path.basename(str(k)): str(v) for k, v in d.items()}
    except (OSError, ValueError, AttributeError) as e:
        return {"nicht-erreichbar.txt": f"Der Repeater antwortet nicht: {e}"}


def repeater_ip():
    m = re.search(r'^BC_REPEATER_IP="([\d.]+)"', read(ROOT + "/run/blindcontrol/env"), re.M)
    return m and m[1]


def pack(file, state=""):
    """Schreibt das Paket von beiden Pis. state ist der Zustand der App."""
    words, ip = secrets(), repeater_ip()
    parts = {"main": collect() | ({"app.json": hide(state, words)} if state else {})}
    if ip:
        parts["repeater"] = {k: clean(v, words) for k, v in from_repeater(ip).items()}
    with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as z:
        for pi, texts in parts.items():
            for name, text in texts.items():
                z.writestr(f"{pi}/{name}", text)
