#!/usr/bin/python3
"""Kopiert das Backup auf den angesteckten USB-Stick oder von dort (als root, gestartet von bc-usb.path)."""
import fcntl
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time

import diagnose

DIR = os.environ.get("BC_USB_DIR", "/var/lib/blindcontrol/usb")
MNT = "/run/bc-usb"
CONFIG = "/boot/firmware/config.txt"
MAX = 200 * 2**20


class Problem(Exception):
    pass


def partition():
    """Partition des Sticks; der Installer-Stick geht vor, damit das Backup dort gleich zur Auswahl steht."""
    out = subprocess.run(["lsblk", "-J", "-o", "NAME,PATH,TRAN,FSTYPE,LABEL,MOUNTPOINT"],
                         capture_output=True, text=True, check=True).stdout
    found = []
    for disk in json.loads(out)["blockdevices"]:
        if disk.get("tran") == "usb":
            found += [p for p in [disk, *disk.get("children", [])] if p.get("fstype") and p.get("mountpoint") is None]
    if not found:
        raise Problem("Kein USB-Stick gefunden. Bitte am Main-Pi anstecken")
    good = [p for p in found if p["fstype"] in ("vfat", "exfat")]
    if not good:
        raise Problem("Dieser USB-Stick ist nicht lesbar. Bitte mit FAT32 oder exFAT formatieren")
    return sorted(good, key=lambda p: p.get("label") != "BCSTICK")[0]["path"]


def plain(path):
    """Der Ordner gehoert dem Server, daher keinen Verweisen folgen."""
    return os.open(path, os.O_RDONLY | os.O_NOFOLLOW)


def copy(src, dst):
    with src, dst:
        if os.fstat(src.fileno()).st_size > MAX:
            raise Problem("Das Backup ist zu groß")
        shutil.copyfileobj(src, dst, 2**20)
        dst.flush()
        os.fsync(dst.fileno())


def save(mnt):
    src = os.fdopen(plain(DIR + "/backup.zip"), "rb")
    size, old, target = os.fstat(src.fileno()).st_size, mnt + "/backup-alt.zip", mnt + "/backup.zip"
    if shutil.disk_usage(mnt).free < size + 2**20 and os.path.exists(old):
        os.remove(old)
    if shutil.disk_usage(mnt).free < size + 2**20:
        raise Problem("Auf dem USB-Stick ist zu wenig Platz")
    try:
        copy(src, open(mnt + "/backup.neu", "wb"))
        if os.path.exists(target):
            os.replace(target, old)  # die vorige Fassung bleibt erhalten
        os.replace(mnt + "/backup.neu", target)
    finally:
        if os.path.exists(mnt + "/backup.neu"):
            os.remove(mnt + "/backup.neu")


def load(mnt):
    if not os.path.isfile(mnt + "/backup.zip"):
        raise Problem("Auf dem USB-Stick ist kein Backup (backup.zip)")
    target = DIR + "/backup.zip"
    if os.path.lexists(target):
        os.remove(target)
    out = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    copy(open(mnt + "/backup.zip", "rb"), os.fdopen(out, "wb"))
    os.chown(target, os.stat(DIR).st_uid, os.stat(DIR).st_gid)


def private(path):
    """Neue Datei im Ordner des Servers, die nur er lesen darf."""
    if os.path.lexists(path):
        os.remove(path)
    f = os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w+b")
    os.fchown(f.fileno(), os.stat(DIR).st_uid, os.stat(DIR).st_gid)
    return f


def app_state():
    """Zustand der App, den der Server dazulegt."""
    try:
        with os.fdopen(plain(DIR + "/zustand.json"), encoding="utf-8") as f:
            return f.read(MAX)
    except OSError:
        return ""


def report(mnt):
    """Diagnose auf den Stick."""
    if shutil.disk_usage(mnt).free < 40 * 2**20:
        raise Problem("Auf dem USB-Stick ist zu wenig Platz")
    with open(f"{mnt}/{time.strftime('Arx-Diagnose-%Y-%m-%d-%H%M')}.zip", "w+b") as f:
        diagnose.pack(f, app_state())
        f.flush()
        os.fsync(f.fileno())


def ssh(password):
    """Fernzugriff bis zum Ausschalten oder zum naechsten Neustart. Ohne Passwort aus."""
    if password:
        if not re.fullmatch(r"[a-z0-9-]{12,30}", password):
            raise Problem("Ungültiges Passwort")
        subprocess.run(["ssh-keygen", "-A"], check=True, capture_output=True)
        subprocess.run(["chpasswd"], input=f"pi:{password}\n", text=True, check=True, capture_output=True)
        subprocess.run(["systemctl", "start", "ssh.service"], check=True, capture_output=True)
    else:
        subprocess.run(["systemctl", "stop", "ssh.socket", "ssh.service"], check=True, capture_output=True)
        subprocess.run(["passwd", "-l", "pi"], check=True, capture_output=True)


def firmware(command):
    """Fragt die Firmware des Raspberry Pi, wie das Programm vcgencmd."""
    size = 4096
    buf = bytearray(struct.pack("=6I", 28 + size, 0, 0x00030080, size + 4, 0, 0) + command.encode().ljust(size, b"\0") + bytes(4))
    fd = os.open("/dev/vcio", os.O_RDONLY)
    try:
        fcntl.ioctl(fd, 0xC0006400 | struct.calcsize("P") << 16, buf)
    finally:
        os.close(fd)
    return bytes(buf[24:24 + size]).split(b"\0")[0].decode("ascii", "replace")


def usb_start():
    """Startet dieser Pi vom USB-Stick? Steht im Chip und bleibt dort fuer immer."""
    try:
        m = re.search(r"^17:([0-9a-f]{8})\s*$", firmware("otp_dump"), re.M)
    except OSError as e:
        print(repr(e), file=sys.stderr)
        m = None
    if not m:
        raise Problem("Die Freischaltung lässt sich auf diesem Pi nicht auslesen")
    return bool(int(m[1], 16) & 1 << 29)


def allow_usb_start():
    """Der 3B ohne Plus lernt den Start vom Stick beim naechsten Einschalten durch diese Zeile."""
    if usb_start():
        return
    line = "program_usb_boot_mode=1"
    with open(CONFIG, encoding="utf-8") as f:
        text = f.read()
    if not text.rstrip().endswith("[all]\n" + line):
        with open(CONFIG + ".neu", "w", encoding="utf-8") as f:
            f.write(text.rstrip() + f"\n\n[all]\n{line}\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(CONFIG + ".neu", CONFIG)
        os.sync()


def work(order):
    if order == "usbstart":
        return allow_usb_start()
    if order == "usbstart?":
        if not usb_start():
            raise Problem("gesperrt")
        return
    if order == "neustart":
        return subprocess.run(["systemctl", "--no-block", "reboot"], check=True, capture_output=True)
    if order.split(" ")[0] == "ssh":
        return ssh(order[4:])
    if order == "diagnose":  # zum Herunterladen, ohne Stick
        with private(DIR + "/diagnose.zip") as f:
            diagnose.pack(f, app_state())
        return
    if order not in ("save", "load", "report"):
        raise Problem("Unbekannter Auftrag")
    part = partition()
    os.makedirs(MNT, exist_ok=True)
    r = subprocess.run(["mount", "-o", "nosuid,nodev,noexec" + (",ro" if order == "load" else ""), part, MNT],
                       capture_output=True, text=True)
    if r.returncode:
        print(r.stderr, file=sys.stderr)
        raise Problem("Der USB-Stick lässt sich nicht öffnen")
    try:
        {"save": save, "load": load, "report": report}[order](MNT)
    finally:
        subprocess.run(["umount", MNT], check=True)  # schreibt alles fertig


def main():
    with os.fdopen(plain(DIR + "/auftrag"), encoding="utf-8") as f:
        order = f.read(60).strip()
    os.remove(DIR + "/auftrag")
    try:
        work(order)
        result = ""
    except Problem as e:
        result = str(e)
    except (OSError, subprocess.CalledProcessError) as e:
        print(type(e).__name__ if order.startswith("ssh") else repr(e), file=sys.stderr)
        result = "Das hat nicht geklappt" if order.startswith(("ssh", "diagnose", "usbstart", "neustart")) else "Der USB-Stick wurde abgezogen oder ist defekt"
    tmp = DIR + "/ergebnis.neu"
    if os.path.lexists(tmp):
        os.remove(tmp)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(result)
    os.replace(tmp, DIR + "/ergebnis")


if __name__ == "__main__":
    main()
