"""Der Luftraum: nachgestellte WLAN-Geraete, die wie echte funken (WPA2, Anmeldung, Verschluesselung)."""
import asyncio
import hashlib
import hmac
import os
import struct
import time
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from cryptography.hazmat.primitives.keywrap import aes_key_unwrap, aes_key_wrap

ALL = b"\xff" * 6
TRACE = os.environ.get("FUNK_MITSCHRIFT")
MARK = b"\xa7ARX"   # Beginn jeder Nachricht zwischen Luftraum und Pi
RSN = bytes.fromhex("30140100000fac040100000fac040100000fac020000")
RATES = bytes.fromhex("010882848b960c121824") + bytes.fromhex("3204 30486c6c".replace(" ", ""))
SNAP = bytes.fromhex("aaaa03000000")


def psk(ssid, password):
    return hashlib.pbkdf2_hmac("sha1", password.encode(), ssid.encode(), 4096, 32)


def ptk(pmk, a, b, n1, n2):
    data = min(a, b) + max(a, b) + min(n1, n2) + max(n1, n2)
    return b"".join(hmac.digest(pmk, b"Pairwise key expansion\0" + data + bytes([i]), "sha1") for i in range(3))[:48]


def elements(d):
    out, i = {}, 0
    while i + 2 <= len(d):
        out.setdefault(d[i], d[i + 2:i + 2 + d[i + 1]])
        i += 2 + d[i + 1]
    return out


def eapol(info, replay, nonce=b"", data=b"", kck=None, keylen=16):
    body = struct.pack(">BHHQ", 2, info, keylen, replay) + nonce.ljust(32, b"\0") + b"\0" * 32
    def whole(mic):
        b = body + mic + struct.pack(">H", len(data)) + data
        return struct.pack(">BBH", 2, 3, len(b)) + b
    return whole(hmac.digest(kck, whole(b"\0" * 16), "sha1")[:16] if kck else b"\0" * 16)


def parse_eapol(p):
    if len(p) < 99 or p[1] != 3:
        return None
    info, _, replay = struct.unpack_from(">HHQ", p, 5)
    return {"info": info, "replay": replay, "nonce": p[17:49], "mic": p[81:97],
            "data": p[99:99 + struct.unpack_from(">H", p, 97)[0]], "raw": p[:81] + b"\0" * 16 + p[97:]}


def mic_ok(k, kck):
    return hmac.digest(kck, k["raw"], "sha1")[:16] == k["mic"]


def wrap(kek, data):
    data += b"\xdd" if len(data) % 8 or len(data) < 16 else b""
    return aes_key_wrap(kek, data + b"\0" * (-len(data) % 8))


def ccmp(key, hdr, body, pn=None, keyid=0):
    """Verschluesselt (pn gesetzt) oder entschluesselt eine Datennachricht."""
    qos = hdr[24:26] if hdr[0] & 0x80 else b""
    aad = bytes([hdr[0] & 0x8f, hdr[1] & 0xc7 | 0x40]) + hdr[4:22] + bytes([hdr[22] & 0x0f, 0]) + (bytes([qos[0] & 15, 0]) if qos else b"")
    if pn is None:
        p = body[:2] + body[4:8]
        return AESCCM(key, 8).decrypt(bytes([qos[0] & 15 if qos else 0]) + hdr[10:16] + p[::-1], body[8:], aad)
    p = pn.to_bytes(6, "little")
    return p[:2] + bytes([0, keyid << 6 | 0x20]) + p[2:] + AESCCM(key, 8).encrypt(b"\0" + hdr[10:16] + p[::-1], body, aad)


class Air:
    def __init__(self):
        self.nodes, self.count = set(), 0

    def add(self, n):
        self.nodes.add(n)
        self.changed()

    def remove(self, n):
        self.nodes.discard(n)
        self.changed()

    def changed(self):
        for n in self.nodes:
            n.presence(b"".join(x.mac for x in self.nodes if x is not n))

    def send(self, src, freq, frame):
        self.count += 1
        if TRACE and frame[0] not in (0x80, 0x40):      # alles ausser Beacons und Suchanfragen
            print(f"{time.monotonic():.2f} {src.mac.hex()} > {frame[4:10].hex()} {frame[0]:02x}{frame[1]:02x} {freq} {len(frame)} {frame[24:36].hex()}", flush=True)
        if src not in self.nodes:
            return
        to = frame[4:10]
        for n in self.nodes:
            if n is not src and (to[0] & 1 or to == n.mac):
                asyncio.get_running_loop().call_soon(n.receive, freq, src.signal, frame)


class Node:
    signal, freq = -50, 2437

    def __init__(self, air, mac):
        self.air, self.mac, self.seq, self.pn = air, mac, 0, 0

    def presence(self, macs):
        pass

    def frame(self, kind, to, bssid, body, a3=None, fc1=0):
        self.seq = (self.seq + 1) % 4096
        self.air.send(self, self.freq, bytes([kind, fc1]) + b"\0\0" + to + self.mac + (a3 or bssid) + struct.pack("<H", self.seq << 4) + body)

    def protected(self, to, a3, fc1, key, body, keyid=0):
        self.seq, self.pn = (self.seq + 1) % 4096, self.pn + 1
        hdr = bytes([8, fc1 | 0x40]) + b"\0\0" + to + self.mac + a3 + struct.pack("<H", self.seq << 4)
        self.air.send(self, self.freq, hdr + ccmp(key, hdr, body, self.pn, keyid))


class Pi(Node):
    """Das WLAN eines nachgestellten Raspberry Pi; der echte Linux-Treiber sitzt am anderen Ende der Leitung."""

    def __init__(self, air, mac, path):
        super().__init__(air, mac)
        self.path, self.writer, self.macs = path, None, b""

    async def run(self):
        while True:
            try:
                r, self.writer = await asyncio.open_unix_connection(self.path)
                first = True
                while True:
                    await r.readuntil(MARK)
                    n, freq = struct.unpack("<II", await r.readexactly(8))
                    if n > 5000:
                        continue
                    frame = await r.readexactly(n - 4)
                    if first:
                        first = False
                        self.air.add(self)
                    self.air.send(self, freq, frame)
            except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                self.writer = None
                self.air.remove(self)
                await asyncio.sleep(.5)

    def put(self, m):
        if self.writer and self.writer.transport.get_write_buffer_size() < 2**20:
            self.writer.write(MARK + struct.pack("<I", len(m)) + m)

    def presence(self, macs):
        self.put(struct.pack("<Ii", 0, 0) + macs)

    def receive(self, freq, signal, frame):
        self.put(struct.pack("<Ii", freq, signal) + frame)


class AccessPoint(Node):
    """Heimrouter oder der eigene Hotspot eines neuen Shelly."""

    def __init__(self, air, mac, ssid, password, channel, deliver, signal=-50, interval=100):
        super().__init__(air, mac)
        self.ssid, self.password, self.deliver, self.signal, self.interval = ssid, password, deliver, signal, interval
        self.channel, self.freq = channel, 2407 + 5 * channel
        self.pmk = psk(ssid, password) if password else None
        self.gtk, self.sta, self.task = os.urandom(16), {}, None

    def start(self):
        if not self.task:
            self.air.add(self)
            self.task = asyncio.create_task(self.beacon())

    def stop(self):
        if self.task:
            self.task.cancel()
            self.task = None
            self.frame(0xc0, ALL, self.mac, b"\x03\0")
            self.sta.clear()
            self.air.remove(self)

    def info(self):
        return struct.pack("<QHH", int(time.monotonic() * 1e6), self.interval, 0x11 if self.pmk else 1) + \
            bytes([0, len(self.ssid.encode())]) + self.ssid.encode() + RATES + bytes([3, 1, self.channel])

    async def beacon(self):
        while True:
            self.frame(0x80, ALL, self.mac, self.info() + b"\x05\x04\0\x01\0\0" + (RSN if self.pmk else b""))
            await asyncio.sleep(self.interval * .001024)

    def receive(self, freq, signal, f):
        kind, sa, body = f[0] & 0xfc, f[10:16], f[24:]
        if kind == 0x40:
            want = elements(body).get(0, b"")
            if want in (b"", self.ssid.encode()) and freq == self.freq:
                self.frame(0x50, sa, self.mac, self.info() + (RSN if self.pmk else b""))
        elif f[4:10] != self.mac or freq != self.freq:
            return
        elif kind == 0xb0:
            self.sta[sa] = {"up": False}
            self.frame(0xb0, sa, self.mac, struct.pack("<HHH", 0, 2, 0))
        elif kind in (0x00, 0x20) and sa in self.sta:
            self.frame(kind | 0x10, sa, self.mac, struct.pack("<HHH", 0x11 if self.pmk else 1, 0, 0xc001) + RATES)
            s = self.sta[sa] = {"up": not self.pmk, "nonce": os.urandom(32), "replay": 0, "step": 1}
            if self.pmk:
                s["task"] = asyncio.create_task(self.handshake(sa, s))
        elif kind in (0xa0, 0xc0):
            self.sta.pop(sa, None)
        elif f[0] & 0x0c == 8:
            self.data(sa, f)

    async def handshake(self, sa, s):
        await asyncio.sleep(.05)
        for _ in range(5):
            if self.sta.get(sa) is not s or s["step"] == 3:
                return
            s["replay"] += 1
            if s["step"] == 1:
                self.plain(sa, eapol(0x8a, s["replay"], s["nonce"]))
            else:
                self.third(sa, s)
            await asyncio.sleep(1)
        if self.sta.get(sa) is s and s["step"] != 3:
            self.sta.pop(sa)
            self.frame(0xc0, sa, self.mac, struct.pack("<H", 15))   # falsches Passwort

    def third(self, sa, s):
        kde = RSN + b"\xdd\x16\0\x0f\xac\x01\x01\0" + self.gtk
        self.plain(sa, eapol(0x13ca, s["replay"], s["nonce"], wrap(s["ptk"][16:32], kde), s["ptk"][:16]))

    def plain(self, sa, p):
        self.frame(8, sa, self.mac, SNAP + b"\x88\x8e" + p, fc1=2)

    def data(self, sa, f):
        s, n = self.sta.get(sa), 26 if f[0] & 0x80 else 24
        if not s:
            return self.frame(0xc0, sa, self.mac, struct.pack("<H", 7))
        if f[0] & 0x40:
            return
        body = f[n:]
        if f[1] & 0x40:
            try:
                body = ccmp(s["ptk"][32:], f[:n], body)
            except Exception:
                return
        elif self.pmk and body[6:8] != b"\x88\x8e":
            return
        if body[6:8] == b"\x88\x8e":
            k = parse_eapol(body[8:])
            if not k or not self.pmk or k["replay"] != s["replay"]:
                return
            if k["info"] & 0x200:
                s.update(step=3, up=True)
            elif s["step"] == 1:
                t = ptk(self.pmk, self.mac, sa, s["nonce"], k["nonce"])
                if mic_ok(k, t[:16]):
                    s.update(ptk=t, step=2)
                    s["replay"] += 1
                    self.third(sa, s)
        elif s["up"]:
            da = f[16:22]
            self.deliver(da + sa + body[6:])
            if da[0] & 1 or da in self.sta:
                self.ethernet(da + sa + body[6:])

    def ethernet(self, e):
        """Vom Kabel in die Luft."""
        da, sa, body = e[:6], e[6:12], SNAP + e[12:]
        if da[0] & 1:
            if any(s["up"] for s in self.sta.values()):
                if self.pmk:
                    self.protected(da, sa, 2, self.gtk, body, 1)
                else:
                    self.frame(8, da, self.mac, body, sa, 2)
        elif (s := self.sta.get(da)) and s["up"]:
            if self.pmk:
                self.protected(da, sa, 2, s["ptk"][32:], body)
            else:
                self.frame(8, da, self.mac, body, sa, 2)


class Station(Node):
    """Ein Shelly als Teilnehmer in einem WLAN. nets: [(ssid, passwort)], das erste erreichbare gewinnt."""

    def __init__(self, air, mac, deliver, joined, signal=-55):
        super().__init__(air, mac)
        self.deliver, self.joined, self.signal = deliver, joined, signal
        self.nets, self.seen, self.ap, self.up, self.task, self.keys = [], {}, None, False, None, {}
        self.why, self.best = "", 0

    def start(self):
        if not self.task:
            self.air.add(self)
            self.task = asyncio.create_task(self.run())

    def stop(self):
        if self.task:
            self.task.cancel()
            self.task = None
            self.leave("aus")
            self.air.remove(self)

    def leave(self, why):
        if self.ap:
            self.frame(0xc0, self.ap, self.ap, b"\x03\0")
        was, self.ap, self.up, self.why = self.up, None, False, why
        if was:
            self.joined(None)

    def use(self, nets):
        self.nets = nets
        self.leave("neue WLAN-Daten")

    async def run(self):
        while True:
            for i, (ssid, password) in enumerate(self.nets):
                found = next(((m, *v) for m, v in self.seen.items() if v[0] == ssid and time.monotonic() - v[3] < 3), None)
                if found:
                    await self.connect(found, password)
                    if self.up:
                        break
                elif not self.up:
                    self.why = f"{ssid} nicht in Reichweite"
            while self.up:
                await asyncio.sleep(.5)
                last = self.seen.get(self.ap)
                if self.ap and (not last or time.monotonic() - last[3] > 4):
                    self.leave("WLAN verloren")
            await asyncio.sleep(1.5)

    async def connect(self, found, password):
        mac, self.ssid, self.freq, rsn, _ = found
        self.ap, self.pmk, self.keys, self.state = mac, psk(self.ssid, password) if rsn else None, {}, 0
        self.nonce, self.why = os.urandom(32), f"meldet sich bei {self.ssid} an"
        for _ in range(3):
            self.frame(0xb0, mac, mac, struct.pack("<HHH", 0, 1, 0))
            for _ in range(20):
                await asyncio.sleep(.1)
                if self.up or not self.ap:
                    return
            if self.state:
                await asyncio.sleep(4)
                if self.up or not self.ap:
                    return
        self.leave(f"Anmeldung bei {self.ssid} fehlgeschlagen")

    def receive(self, freq, signal, f):
        kind, a2, body = f[0] & 0xfc, f[10:16], f[24:]
        if kind in (0x80, 0x50):
            e = elements(body[12:])
            self.seen[a2] = (e.get(0, b"").decode(errors="replace"), freq, 48 in e, time.monotonic())
        elif a2 != self.ap:
            return
        elif kind == 0xb0 and body[4:6] == b"\0\0":
            s = self.ssid.encode()
            self.frame(0x00, a2, a2, struct.pack("<HH", 0x11 if self.pmk else 1, 10) + bytes([0, len(s)]) + s + RATES + (RSN if self.pmk else b""))
        elif kind == 0x10 and body[2:4] == b"\0\0":
            self.state = 1
            if not self.pmk:
                self.ready()
        elif kind in (0xa0, 0xc0) and (f[4:10] == self.mac or kind == 0xc0):
            was = self.up
            self.ap, self.up = None, False
            self.why = "vom WLAN getrennt" if was else f"Anmeldung bei {self.ssid} abgelehnt, falsches Passwort?"
            if was:
                self.joined(None)
        elif f[0] & 0x4c == 8:
            self.data(a2, f)

    def ready(self):
        if not self.up:
            self.up, self.why = True, ""
            self.joined(self.ssid)

    def data(self, a2, f):
        n = 26 if f[0] & 0x80 else 24
        body = f[n:]
        if f[1] & 0x40:
            key = self.keys.get(body[3] >> 6 if f[4] & 1 else "ptk")
            if not key:
                return
            try:
                body = ccmp(key, f[:n], body)
            except Exception:
                return
        elif self.pmk and body[6:8] != b"\x88\x8e":
            return
        if body[6:8] != b"\x88\x8e":
            if self.up and f[16:22] != self.mac:
                self.deliver(f[4:10] + f[16:22] + body[6:])
            return
        k = parse_eapol(body[8:])
        if not k or not self.pmk:
            return
        info = k["info"]
        if info & 8 and not info & 0x100:            # 1 von 4
            self.t = ptk(self.pmk, a2, self.mac, k["nonce"], self.nonce)
            return self.reply(eapol(0x10a, k["replay"], self.nonce, RSN, self.t[:16], 0), f)
        if not hasattr(self, "t") or not mic_ok(k, self.t[:16]):
            return
        kde = aes_key_unwrap(self.t[16:32], k["data"])
        i = 0
        while i + 2 <= len(kde) and kde[i + 1]:
            if kde[i] == 0xdd and kde[i + 2:i + 6] == b"\0\x0f\xac\x01":
                self.keys[kde[i + 6] & 3] = kde[i + 8:i + 2 + kde[i + 1]]
            i += 2 + kde[i + 1]
        if info & 8:                                 # 3 von 4
            self.reply(eapol(0x30a, k["replay"], b"", b"", self.t[:16], 0), f)
            self.keys["ptk"] = self.t[32:]
            self.ready()
        else:                                        # neuer Gruppenschluessel
            self.reply(eapol(0x302, k["replay"], b"", b"", self.t[:16], 0), f)

    def reply(self, p, f):
        body = SNAP + b"\x88\x8e" + p
        if f[1] & 0x40:
            self.protected(self.ap, self.ap, 1, self.keys["ptk"], body)
        else:
            self.frame(8, self.ap, self.ap, body, fc1=1)

    def ethernet(self, e):
        if self.up:
            body = SNAP + e[12:]
            if self.pmk:
                self.protected(self.ap, e[:6], 1, self.keys["ptk"], body)
            else:
                self.frame(8, self.ap, self.ap, body, e[:6], 1)
