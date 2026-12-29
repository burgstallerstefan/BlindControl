"""Haelt den Namen im Heimnetz: Nach einem Namensstreit nennt sich der Systemdienst (Avahi) dauerhaft in
arx-home-2.local um. Dann antwortet die App selbst auf den richtigen Namen, solange ihn kein anderes Geraet benutzt."""
import asyncio
import fcntl
import re
import socket
import struct

GROUP, PORT = "224.0.0.251", 5353
A = struct.pack(">HH", 1, 1)


def encode(host):
    return b"".join(bytes([len(p)]) + p.encode() for p in host.split(".")) + b"\0"


def record(name, ip, flush=True):
    return name + struct.pack(">HHIH", 1, 0x8001 if flush else 1, 120, 4) + socket.inet_aton(ip)


def question(data, name):
    """(gesucht, Antwort direkt gewuenscht) fuer eine Anfrage nach dem Namen."""
    if len(data) < 12 or data[2] & 0x80:
        return False, False
    i = data.lower().find(name, 12)
    if i < 0 or len(data) < i + len(name) + 4:
        return False, False
    kind, cls = struct.unpack(">HH", data[i + len(name):i + len(name) + 4])
    return kind in (1, 255) and cls & 0x7FFF in (1, 255), bool(cls & 0x8000)


def addresses(data, name):
    """Adressen, die eine Antwort dem Namen zuordnet."""
    if len(data) < 12 or not data[2] & 0x80:
        return set()
    found = re.findall(b"(?:" + re.escape(name) + rb"|\xc0\x0c)\x00\x01[\x00\x80]\x01.{4}\x00\x04(.{4})",
                       data[:12] + re.sub(re.escape(name), lambda m: name, data[12:], flags=re.I), re.S)
    return {socket.inet_ntoa(a) for a in found} if name in data.lower() else set()


def interface(sock, ip):
    """Nummer der Schnittstelle mit dieser Adresse, 0 wenn unklar."""
    for number, name in socket.if_nameindex():
        try:
            got = fcntl.ioctl(sock, 0x8915, struct.pack("256s", name.encode()[:15]))  # SIOCGIFADDR
        except OSError:
            continue  # ohne Adresse
        if socket.inet_ntoa(got[20:24]) == ip:
            return number
    return 0


class Responder(asyncio.DatagramProtocol):
    def __init__(self, host, ip, sock):
        self.host, self.ip, self.name, self.sock = host, ip, encode(host), sock
        self.iface = interface(sock, ip)
        self.active, self.others, self.transport = False, set(), None

    def connection_made(self, transport):
        self.transport = transport

    def send(self, data, to=(GROUP, PORT)):
        try:
            # Ausgang und Absender ausdruecklich im Heimnetz, sonst ginge eine direkte Antwort womoeglich zum Repeater
            self.sock.sendmsg([data], [(socket.IPPROTO_IP, 8, struct.pack("=I4s4s", self.iface, socket.inet_aton(self.ip), bytes(4)))], 0, to)
        except OSError:
            pass  # Netz gerade weg

    def announce(self):
        self.send(struct.pack(">6H", 0, 0x8400, 0, 1, 0, 0) + record(self.name, self.ip))

    def datagram_received(self, data, addr):
        self.others |= addresses(data, self.name) - {self.ip}
        if not self.active:
            return
        wanted, direct = question(data, self.name)
        if not wanted:
            return
        if addr[1] != PORT:  # einfache Anfrage ohne eigenen mDNS-Dienst: direkte Antwort samt Frage
            self.send(data[:2] + struct.pack(">5H", 0x8400, 1, 1, 0, 0) + self.name + A + record(self.name, self.ip, False), addr)
        elif direct:
            self.send(struct.pack(">6H", 0, 0x8400, 0, 1, 0, 0) + record(self.name, self.ip), addr)
        else:
            self.announce()


class Name:
    """check() regelmaessig aufrufen, gibt den Namen zurueck, unter dem die App wirklich erreichbar ist."""

    def __init__(self):
        self.responder = None

    async def system_name(self):
        """Name, den der Systemdienst gerade benutzt, "" wenn unbekannt."""
        try:
            p = await asyncio.create_subprocess_exec(
                "busctl", "call", "--system", "org.freedesktop.Avahi", "/", "org.freedesktop.Avahi.Server",
                "GetHostNameFqdn", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        except OSError:
            return ""
        try:
            out, _ = await asyncio.wait_for(p.communicate(), 5)
        except asyncio.TimeoutError:
            p.kill()
            await p.wait()
            return ""
        got = re.fullmatch(r's "([\w.-]+)"', out.decode(errors="replace").strip())
        return got[1] if got else ""

    async def check(self, host, ip):
        used = await self.system_name() if ip else ""
        if not used or used.lower() == host.lower():
            self.close()
            return host
        r = self.responder
        if not r or (r.host, r.ip) != (host, ip):
            self.close()
            r = await self.open(host, ip)
        r.others.clear()
        r.send(struct.pack(">6H", 0, 0, 1, 0, 0, 0) + r.name + A)
        await asyncio.sleep(1.5)
        if r.others and r.active:
            print(f"{host} gehört jetzt {', '.join(r.others)}", flush=True)
        if not r.others and not r.active:
            print(f"Der Systemdienst heißt {used}, die App antwortet selbst auf {host}", flush=True)
        r.active = not r.others
        if r.active:
            r.announce()
        return host if r.active else used

    async def open(self, host, ip):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 0)
            s.setsockopt(socket.IPPROTO_IP, 49, 0)  # IP_MULTICAST_ALL: nur diese Schnittstelle
            s.bind((GROUP, PORT))  # nur Rundrufe, direkte Pakete bleiben beim Systemdienst
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(GROUP) + socket.inet_aton(ip))
            s.setblocking(False)
            _, self.responder = await asyncio.get_running_loop().create_datagram_endpoint(lambda: Responder(host, ip, s), sock=s)
        except OSError:
            s.close()
            raise
        return self.responder

    def close(self):
        if self.responder:
            self.responder.transport.close()
            self.responder = None
