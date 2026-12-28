#!/usr/bin/python3
"""Installiert das laufende System vom USB-Stick auf die SD-Karte."""
import ctypes
import beruehrung
import glob
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

BOOT = "/boot/firmware"
SAVE = BOOT + "/sicherung"          # auf dem Stick, ueberlebt auch einen Abbruch
MIN_SIZE = 3 * 10**9
PAGE = "/usr/share/blindcontrol/installer.html"
state = {"step": "wahl", "text": "", "percent": 0, "error": "", "role": "", "kept": []}
lock = threading.Lock()


def run(*cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode:
        raise RuntimeError(f"{cmd[0]}: {(r.stderr or r.stdout).strip()[-300:]}")
    return r.stdout


def root_disk():
    part = run("findmnt", "-no", "SOURCE", "/").strip()
    return run("lsblk", "-no", "PKNAME", part).strip()


STICK = root_disk()


def card():
    """Die SD-Karte, nie der Datentraeger, von dem dieses System laeuft."""
    for path in sorted(glob.glob("/sys/block/mmcblk[0-9]")):
        dev = os.path.basename(path)
        try:
            size = int(open(path + "/size").read()) * 512
            readonly = open(path + "/ro").read().strip() == "1"
        except OSError:
            continue
        if dev != STICK and size:
            return {"dev": dev, "gb": round(size / 1e9, 1), "ok": size >= MIN_SIZE and not readonly,
                    "why": "schreibgeschützt" if readonly else "zu klein, mindestens 4 GB"}
    return None


class Slot:
    """Glaettet Wackelkontakte: Kurz verschwundene Karten gelten noch 5 s als da, haeufige Aussetzer werden gemeldet."""

    def __init__(self):
        self.lock, self.card, self.at, self.missing, self.losses = threading.Lock(), None, 0, False, []

    def look(self):
        with self.lock:
            now, c = time.monotonic(), card()
            if c:
                if self.missing and now - self.at < 30:
                    self.losses.append(now)
                self.card, self.at, self.missing = c, now, False
            elif self.card:
                self.missing = True
                if now - self.at > 5:
                    self.card = None
            self.losses = [t for t in self.losses if now - t < 30]
            return self.card and self.card | {"loose": len(self.losses) >= 3}


slot = Slot()


def say(text, percent):
    state.update(text=text, percent=percent)
    print(f"{percent:3d} % {text}", flush=True)


def old_config(mnt):
    """Juengste Config.json der ersten BlindControl-Version, in der Rolllaeden stehen."""
    found = []
    for top in ("home", "root", "opt", "srv", "BlindControl"):
        for folder, dirs, files in os.walk(f"{mnt}/{top}"):
            dirs[:] = [d for d in dirs if d[0] != "." and d != "node_modules"
                       and folder.count("/") - mnt.count("/") < 9]
            found += [f"{folder}/{f}" for f in files if f.lower() == "config.json"]
    found += glob.glob(mnt + "/Config.json")
    good = []
    for p in found:
        try:
            if os.path.getsize(p) < 2**20 and json.load(open(p, encoding="utf-8-sig")).get("Blinds"):
                good.append((os.path.getmtime(p), p))
        except (ValueError, AttributeError, OSError):
            pass
    return max(good)[1] if good else None


def rescue(dev):
    """Sichert Einstellungen von der Karte auf den Stick, bevor sie geloescht wird."""
    mnt = "/run/bc-alt"
    os.makedirs(mnt, exist_ok=True)
    os.makedirs(SAVE, exist_ok=True)
    for part in sorted(glob.glob(f"/dev/{dev}p*")):
        if subprocess.run(["mount", "-o", "ro,noload", part, mnt], capture_output=True).returncode and \
           subprocess.run(["mount", "-o", "ro", part, mnt], capture_output=True).returncode:
            continue
        try:
            new = mnt + "/var/lib/blindcontrol"
            if os.path.exists(new + "/blindcontrol.json"):  # ersetzt eine aeltere Sicherung vollstaendig
                shutil.rmtree(SAVE)
                os.makedirs(SAVE)
            for name in ("blindcontrol.json", "hotspot.json", "internet.json"):
                if os.path.exists(f"{new}/{name}"):
                    shutil.copyfile(f"{new}/{name}", f"{SAVE}/{name}")
            for p in sorted(glob.glob(new + "/fotos/*.jpg")):
                if shutil.disk_usage(SAVE).free < 20 * 2**20:
                    break  # der Stick ist klein, lieber einzelne Fotos verlieren
                os.makedirs(SAVE + "/fotos", exist_ok=True)
                shutil.copyfile(p, f"{SAVE}/fotos/{os.path.basename(p)}")
            old = old_config(mnt)
            if old:
                shutil.rmtree(SAVE)
                os.makedirs(SAVE)
                shutil.copyfile(old, f"{SAVE}/Config.json")
        finally:
            run("umount", mnt)
    os.sync()


def set_role(text, role):
    out = []
    for line in text.splitlines():
        key = line.partition("=")[0].strip().lower()
        if key == "rolle":
            line = "rolle=" + role
        elif key == "automatisch" or (key == "hotspot_passwort" and role != "server"):
            line = key + "="
        out.append(line)
    return "\r\n".join(out) + "\r\n"


def copy_root(dst):
    src = "/run/bc-quelle"
    os.makedirs(src, exist_ok=True)
    run("mount", "--bind", "/", src)
    try:
        st = os.statvfs(src)
        total = (st.f_blocks - st.f_bfree) * st.f_frsize
        p = subprocess.Popen(["cp", "-ax", src + "/.", dst], stderr=subprocess.PIPE, text=True)
        err = []
        reader = threading.Thread(target=lambda: err.append(p.stderr.read()))
        reader.start()
        while p.poll() is None:
            d = os.statvfs(dst)
            done = (d.f_blocks - d.f_bfree) * d.f_frsize
            say("Kopiere das System …", 10 + int(min(1, done / total) * 75))
            time.sleep(2)
        reader.join()
        if p.returncode:
            raise RuntimeError("Kopieren fehlgeschlagen: " + err[0].strip()[-300:])
    finally:
        run("umount", src)


def install(role, source):
    for _ in range(20):
        c = card()
        if c:
            break
        time.sleep(0.5)
    if not c or not c["ok"]:
        raise RuntimeError("Keine passende SD-Karte gefunden")
    disk, dst = "/dev/" + c["dev"], "/run/bc-ziel"
    say("Sichere vorhandene Einstellungen …", 1)
    if role == "server" or not os.path.isdir(SAVE) or not os.listdir(SAVE):
        rescue(c["dev"])  # die Karte des Repeaters darf die Sicherung des Main-Pi nicht verdraengen
    say("Bereite die SD-Karte vor …", 4)
    run("wipefs", "-a", disk)
    run("sfdisk", "-q", "--wipe", "always", "--wipe-partitions", "always", disk,
        input="label: dos\nstart=4MiB, size=256MiB, type=c, bootable\nstart=260MiB, type=83\n")
    run("udevadm", "settle", "--timeout=20")
    for _ in range(20):
        if os.path.exists(disk + "p2"):
            break
        time.sleep(0.5)
    run("mkfs.vfat", "-F", "32", "-n", "BCBOOT", disk + "p1")
    run("mkfs.ext4", "-q", "-F", "-E", "nodiscard", "-L", "bc-root", "-m", "1", disk + "p2")
    os.makedirs(dst, exist_ok=True)
    try:
        run("mount", disk + "p2", dst)
        copy_root(dst)
        say("Richte das System ein …", 87)
        os.makedirs(dst + BOOT, exist_ok=True)
        run("mount", disk + "p1", dst + BOOT)
        for name in os.listdir(BOOT):
            if name in ("sicherung", "backup.zip", "import.json", "blindcontrol.txt", "System Volume Information"):
                continue
            s, d = f"{BOOT}/{name}", f"{dst}{BOOT}/{name}"
            shutil.copytree(s, d) if os.path.isdir(s) else shutil.copyfile(s, d)
        for path in ("/etc/fstab", BOOT + "/cmdline.txt"):
            text = open(dst + path).read().replace("LABEL=bc-stick", "LABEL=bc-root").replace("LABEL=BCSTICK", "LABEL=BCBOOT")
            open(dst + path, "w").write(text)
        text = open(BOOT + "/blindcontrol.txt", encoding="utf-8-sig", errors="replace").read()
        open(f"{dst}{BOOT}/blindcontrol.txt", "w", encoding="utf-8", newline="").write(set_role(text, role))
        # Der neue Pi bekommt eine eigene Identitaet
        open(dst + "/etc/machine-id", "w").write("uninitialized\n")
        for pat in ("etc/ssh/ssh_host_*", "etc/NetworkManager/system-connections/*",
                    "var/lib/systemd/random-seed", "var/lib/blindcontrol/*"):
            for p in glob.glob(f"{dst}/{pat}"):
                os.remove(p)
        open(dst + "/var/lib/blindcontrol-grown", "w").close()
        kept = []
        if role == "server":
            kept = take_over(dst, source)
        say("Schreibe zu Ende …", 92)
        os.sync()
        for name in ("vmlinuz", "initrd.img", "bootcode.bin", "start.elf"):
            run("cmp", f"{BOOT}/{name}", f"{dst}{BOOT}/{name}")
    finally:
        subprocess.run(["umount", dst + BOOT], capture_output=True)
        subprocess.run(["umount", dst], capture_output=True)
    say("Prüfe die SD-Karte …", 96)
    run("e2fsck", "-fn", disk + "p2")
    state["kept"] = kept
    say("Fertig", 100)


def sources():
    """Was sich uebernehmen laesst: Einstellungen der Karte und das Backup auf dem Stick."""
    out = []
    backup = backup_content()
    # Die Liste der ersten Version kommt mit dem Backup mit (take_over), allein fehlte das Hotspot-Passwort
    if os.path.exists(SAVE + "/blindcontrol.json") or not backup and os.path.exists(SAVE + "/Config.json"):
        out.append("card")
    if backup:
        out.append("backup")
    return out


def backup_content():
    path = BOOT + "/backup.zip"
    if not os.path.exists(path):
        return None
    sys.path.insert(0, "/opt/blindcontrol/aktuell/server")
    try:
        from blindcontrol.backup import read_backup
        return read_backup(path)
    except (ImportError, ValueError) as e:
        print(f"Backup auf dem Stick: {e!r}", flush=True)
        return None


def write_hotspot(dst, d):
    # Die Vorgabe auf dem Stick darf das zuletzt gueltige Passwort nicht verdraengen
    for line in open(f"{dst}{BOOT}/blindcontrol.txt", encoding="utf-8"):
        if line.startswith("hotspot_passwort="):
            d["txt"] = line.partition("=")[2].strip()
    with open(os.open(dst + "/var/lib/blindcontrol/hotspot.json", os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
        json.dump(d, f)


def take_over(dst, source):
    kept, data = [], dst + "/var/lib/blindcontrol"
    os.makedirs(data, exist_ok=True)
    if source == "backup":
        content = backup_content()
        if not content:
            raise RuntimeError("Das Backup auf dem Stick ist nicht lesbar")
        shutil.copyfile(BOOT + "/backup.zip", data + "/restore.zip")  # der Server uebernimmt es beim ersten Start
        os.chmod(data + "/restore.zip", 0o600)
        if content["hotspot"].get("passwort"):
            write_hotspot(dst, {"quelle": "txt"} | content["hotspot"])
        if not content["blinds"] and os.path.exists(SAVE + "/Config.json"):
            # Backup ohne Rolllaeden: Namen und Adressen von der alten Karte dazunehmen
            shutil.copyfile(SAVE + "/Config.json", f"{dst}{BOOT}/import.json")
            return ["Backup", "Rollladen-Liste der alten Karte"]
        return ["Backup"]
    if source != "card":
        return []
    if os.path.exists(SAVE + "/hotspot.json"):
        write_hotspot(dst, json.load(open(SAVE + "/hotspot.json")))
        kept.append("Hotspot-Passwort")
    if os.path.exists(SAVE + "/internet.json"):
        shutil.copyfile(SAVE + "/internet.json", data + "/internet.json")
        os.chmod(data + "/internet.json", 0o600)
        kept.append("Internet-WLAN")
    if os.path.isdir(SAVE + "/fotos"):
        shutil.copytree(SAVE + "/fotos", data + "/fotos", dirs_exist_ok=True)
        kept.append("Fotos")
    if os.path.exists(SAVE + "/blindcontrol.json"):
        shutil.copyfile(SAVE + "/blindcontrol.json", data + "/blindcontrol.json")
        kept.append("Rollläden und Zeitpläne")
    elif os.path.exists(SAVE + "/Config.json"):
        shutil.copyfile(SAVE + "/Config.json", f"{dst}{BOOT}/import.json")
        kept.append("Rollladen-Liste")
    return kept


def check():
    """Vor der Rueckfrage: Karte nur lesen, Einstellungen auf den Stick sichern."""
    with lock:
        c = card()
        if state["step"] != "laeuft" and c:
            rescue(c["dev"])
        return sources()


def start(role, source=None):
    if role not in ("server", "repeater") or source not in (None, "card", "backup", "empty"):
        return False
    if source is None:  # ohne Bildschirm: das Naheliegendste
        source = (check() + ["empty"])[0]
    with lock:
        if state["step"] == "laeuft":
            return False
        state.update(step="laeuft", role=role, error="", percent=0, text="", kept=[])

    def work():
        try:
            install(role, source)
            state["step"] = "fertig"
            threading.Thread(target=reboot_when_removed, daemon=True).start()
        except Exception as e:
            print(repr(e), flush=True)
            error = str(e)
            if any(not card() or time.sleep(0.5) for _ in range(8)):
                error = "Die SD-Karte hat den Kontakt verloren. Bitte fest einstecken oder eine andere Karte nehmen."
            state.update(step="fehler", error=error)
    threading.Thread(target=work, daemon=True).start()
    return True


def reboot_when_removed():
    # Danach fehlt der Stick: alles Noetige vorab oeffnen und im Speicher festhalten
    trigger = open("/proc/sysrq-trigger", "w")
    ctypes.CDLL(None).mlockall(3)
    while os.path.exists("/sys/block/" + STICK):
        time.sleep(1)
    time.sleep(1)
    trigger.write("b")
    trigger.flush()


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, data, kind="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if self.client_address[0] != "127.0.0.1":  # der eigene Bildschirm zeigt sie gedreht im Rahmen
            self.send_header("X-Frame-Options", "DENY")
        if self.path == "/api/ping":
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/":
            self.reply(200, PAGE_DATA, "text/html")
        elif path == "/api/ping":
            self.reply(200, {"ok": True})
        elif path == "/api/state":
            self.reply(200, state | {"card": slot.look(), "touch": beruehrung.look(), "funk": beruehrung.text("/run/blindcontrol/funk.txt") or "wird gesucht …"})
        else:
            self.reply(404, {})

    def do_POST(self):
        origin = self.headers.get("Origin")
        if (origin and urlsplit(origin).netloc != self.headers.get("Host")) or \
           self.headers.get("Content-Type") != "application/json":
            return self.reply(403, {})
        try:
            data = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 1000)))
        except ValueError:
            return self.reply(400, {})
        if self.path == "/api/install":
            return self.reply(200, {"ok": start(data.get("role"), data.get("source", "empty"))})
        if self.path == "/api/check":
            return self.reply(200, {"sources": check()})
        if self.path == "/api/reboot" and state["step"] == "fertig":
            self.reply(200, {"ok": True})
            return subprocess.run(["systemctl", "reboot"])
        self.reply(404, {})

    def log_message(self, *a):
        pass


def automatic(role):
    print(f"Automatische Installation als {role}", flush=True)
    while not (card() or {}).get("ok"):
        time.sleep(2)
    start(role)


if __name__ == "__main__":
    PAGE_DATA = open(PAGE, "rb").read()
    beruehrung.start()
    if os.environ.get("BC_AUTO"):
        threading.Thread(target=automatic, args=(os.environ["BC_AUTO"],), daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 80), Handler).serve_forever()
