"""Laeuft nur im nachgestellten Pi: simuliertes WLAN-Geraet, dessen Funk in den Luftraum (luft.py) geht."""
import os
import glob
import select
import socket
import struct
import subprocess
import time

ADMIN, REGISTER, FRAME, TX_INFO, NEW_RADIO = 1, 1, 2, 3, 4
RECEIVER, TRANSMITTER, DATA, FLAGS, RATE, SIGNAL, TXINFO, COOKIE, FREQ, PERM = 1, 2, 3, 4, 5, 6, 7, 8, 19, 22
mac = bytes.fromhex(open("/proc/cmdline").read().split("arx.mac=")[1].split()[0].replace(":", ""))


subprocess.run(["modprobe", "mac80211_hwsim", "radios=0"], check=True)
nl = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 16)
nl.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2**21)
nl.bind((0, 0))
seq = 0


def attr(kind, data):
    return struct.pack("<HH", len(data) + 4, kind) + data + b"\0" * (-len(data) % 4)


def send(family, cmd, attrs, flags=1):
    global seq
    seq += 1
    nl.send(struct.pack("<IHHIIBBH", 20 + len(attrs), family, flags, seq, 0, cmd, 1, 0) + attrs)


def attrs(data):
    out, i = {}, 20
    while i + 4 <= len(data):
        n, kind = struct.unpack_from("<HH", data, i)
        if n < 4:
            break
        out[kind & 0x3fff] = data[i + 4:i + n]
        i += (n + 3) & ~3
    return out


def answer(what):
    d = nl.recv(65536)
    if struct.unpack_from("<H", d, 4)[0] == 2 and struct.unpack_from("<i", d, 16)[0]:
        raise OSError(f"{what}: {struct.unpack_from('<i', d, 16)[0]}")
    return d


send(16, 3, attr(2, b"MAC80211_HWSIM\0"))
hwsim = struct.unpack("<H", attrs(answer("Familie"))[1])[0]
send(hwsim, REGISTER, b"", 5)
answer("anmelden")
send(hwsim, NEW_RADIO, attr(PERM, mac), 5)
answer("WLAN-Geraet")
print("WLAN-Geraet angelegt", flush=True)

port = None
while port is None:
    for p in glob.glob("/sys/class/virtio-ports/*/name"):
        if open(p).read().strip() == "arx.funk":
            port = os.open("/dev/" + p.split("/")[-2], os.O_RDWR)
    time.sleep(.2)
MARK = b"\xa7ARX"
there, buf = set(), b""
while True:
    for fd in select.select([nl, port], [], [])[0]:
        if fd is nl:
            try:
                d = nl.recv(65536)
            except OSError:
                continue   # Puffer uebergelaufen: wie eine Funkstoerung
            if struct.unpack_from("<H", d, 4)[0] != hwsim or d[16] != FRAME:
                continue
            a = attrs(d)
            frame, flags = a[DATA], struct.unpack("<I", a[FLAGS])[0]
            to = frame[4:10]
            ok = to[0] & 1 or to in there
            send(hwsim, TX_INFO, attr(TRANSMITTER, a[TRANSMITTER]) + attr(FLAGS, struct.pack("<I", flags | (4 if ok and not to[0] & 1 else 0)))
                 + attr(SIGNAL, struct.pack("<i", -50)) + attr(TXINFO, a[TXINFO]) + attr(COOKIE, a[COOKIE]))
            os.write(port, MARK + struct.pack("<II", len(frame) + 4, struct.unpack("<I", a[FREQ])[0]) + frame)
        else:
            got = os.read(port, 65536)
            if not got:
                time.sleep(.2)   # Luftraum gerade nicht da
                continue
            buf += got
            while (at := buf.find(MARK)) >= 0 and len(buf) >= at + 8:
                n = struct.unpack_from("<I", buf, at + 4)[0]
                if n > 5000:
                    buf = buf[at + 1:]
                    continue
                if len(buf) < at + 8 + n:
                    break
                m, buf = buf[at + 8:at + 8 + n], buf[at + 8 + n:]
                freq, sig = struct.unpack_from("<Ii", m)
                if not freq:     # Liste der erreichbaren Geraete
                    there = {m[i:i + 6] for i in range(8, len(m), 6)}
                    continue
                send(hwsim, FRAME, attr(RECEIVER, mac) + attr(DATA, m[8:]) + attr(RATE, struct.pack("<I", 0))
                     + attr(SIGNAL, struct.pack("<i", sig)) + attr(FREQ, struct.pack("<I", freq)))
