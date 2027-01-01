"""Arx-Labor: zwei nachgestellte Raspberry Pis mit dem echten USB-Installer, Heimnetz und Shellys mit Motoren."""
import asyncio
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from fcntl import ioctl

from aiohttp import WSMsgType, web

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, HERE + "/../../server"]
from blindcontrol.sim import SimShelly  # noqa: E402
from luft import AccessPoint, Air, Pi, Station  # noqa: E402

V = "/v"
STICK = V + "/installer.img"
HOME_SSID, HOME_PASS = "Zuhause", "heimnetz1"
air = Air()


def sh(cmd, check=True):
    r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"{cmd}: {r.stderr.strip()[-300:]}")
    return r.stdout


def mac(text):
    return bytes.fromhex(text.replace(":", ""))


def text(m):
    return ":".join(f"{b:02x}" for b in m)


def tap(name, hw, netns=None, rename=None):
    """Netzwerkkarte, deren Kabel in diesem Programm endet."""
    fd = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
    ioctl(fd, 0x400454ca, struct.pack("16sH22s", name.encode(), 0x1002, b""))
    sh(f"ip link set {name} address {text(hw)}")
    if netns:
        sh(f"ip link set {name} netns {netns} name {rename or name}")
    return fd


def listen(fd, got):
    def read():
        try:
            while True:
                got(os.read(fd, 4096))
        except OSError:
            pass
    asyncio.get_running_loop().add_reader(fd, read)


def put(fd, data):
    try:
        os.write(fd, data)
    except OSError:
        pass   # Karte ist gerade aus


class Home:
    """Heimrouter mit WLAN, DHCP, DNS und Internet, dazu ein NAS auf .160."""

    def __init__(self):
        self.net, self.dns, self.on = "", None, True
        hw = mac("02:aa:00:00:00:01")
        sh("sysctl -qw net.ipv4.ip_forward=1; ip link add br0 type bridge; ip link set br0 up")
        fd = tap("heimwlan", hw)
        sh("ip link set heimwlan master br0 up")
        sh("nft add table ip r; nft 'add chain ip r p { type nat hook postrouting priority 100; }'; nft add rule ip r p oifname eth0 masquerade")
        sh("ip netns add nas; ip link add v-nas type veth peer name eth0 netns nas; ip link set v-nas master br0 up; ip -n nas link set lo up; ip -n nas link set eth0 up")
        self.ap = AccessPoint(air, hw, HOME_SSID, HOME_PASS, 11, lambda e: put(fd, e))
        listen(fd, self.ap.ethernet)

    def use(self, net):
        self.net = net
        sh(f"ip addr flush dev br0; ip addr add {net}.1/24 dev br0; ip -n nas addr flush dev eth0; ip -n nas addr add {net}.160/24 dev eth0; ip -n nas route replace default via {net}.1")
        if self.dns:
            self.dns.kill()
            self.dns.wait()
        if os.path.exists("/run/leases"):
            os.remove("/run/leases")
        self.dns = subprocess.Popen(["dnsmasq", "-k", "--pid-file=", "--conf-file=/dev/null", "--interface=br0", "--bind-interfaces",
                                     f"--dhcp-range={net}.100,{net}.150,1h", "--dhcp-leasefile=/run/leases", "--log-facility=/run/dhcp.log"])
        self.restart()

    def restart(self):
        self.ap.stop()
        if self.on:
            self.ap.start()

    def lease(self, hw):
        try:
            return next((z.split()[2] for z in open("/run/leases") if z.split()[1] == text(hw)), None)
        except OSError:
            return None


class Shelly(SimShelly):
    """Ein Shelly Plus 2PM mit Motor, eigenem WLAN und eigener Adresse."""
    nr = 0

    def __init__(self, home, name, place, up, down):
        Shelly.nr += 1
        n = self.n = Shelly.nr
        super().__init__("0.0.0.0", f"A0A3B3C4D5{n:02X}", "cover" if place == "arx" else "switch", up, down, name=name)
        self.router, self.place, self.power, self.jam, self.window = home, place, True, False, 100.0
        self.ns, self.server, self.dhcp, self.apply_task = f"s{n}", None, None, None
        hw, hw2 = mac("a0a3b3c4d5%02x" % n), mac("a2a3b3c4d5%02x" % n)
        sh(f"ip netns add {self.ns}; ip -n {self.ns} link set lo up")
        fd, fd2 = tap(f"w{n}", hw, self.ns, "wl0"), tap(f"a{n}", hw2, self.ns, "ap0")
        sh(f"ip -n {self.ns} link set wl0 up; ip -n {self.ns} link set ap0 up; ip -n {self.ns} addr add 192.168.33.1/24 dev ap0")
        self.station = Station(air, hw, lambda e: put(fd, e), self.joined, -50 - 3 * n)
        self.ap = AccessPoint(air, hw2, f"ShellyPlus2PM-{self.mac}", None, 6, lambda e: put(fd2, e), -45 - 3 * n, 200)
        listen(fd, self.station.ethernet)
        listen(fd2, self.ap.ethernet)
        self.fds, self.ip = (fd, fd2), ""
        if place == "home":
            self.sta = {"ssid": HOME_SSID, "pass": HOME_PASS, "enable": True, "ipv4mode": "dhcp"}
        elif place == "arx":
            self.sta = {"ssid": "ShellyAP", "pass": lab.hotspot_password, "enable": True, "ipv4mode": "static", "ip": f"192.168.8.{n + 1}",
                        "gw": "192.168.8.1", "netmask": "255.255.255.0"}

    async def begin(self):
        from aiohttp import web as w
        app = w.Application()
        app.router.add_post("/rpc", self.handle)
        self.runner = w.AppRunner(app, access_log=None, handler_cancellation=True)
        await self.runner.setup()
        import socket
        back, there = os.open("/proc/self/ns/net", os.O_RDONLY), os.open(f"/run/netns/{self.ns}", os.O_RDONLY)
        os.setns(there)      # nur fuer das Anlegen des Anschlusses in das Netz des Shelly wechseln
        try:
            s = socket.socket()
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("0.0.0.0", 80))
        finally:
            os.setns(back)
            os.close(back)
            os.close(there)
        await w.SockSite(self.runner, s).start()
        self.dhcp = subprocess.Popen(["ip", "netns", "exec", self.ns, "dnsmasq", "-k", "--pid-file=", "--conf-file=/dev/null", "--port=0", "--interface=ap0",
                                      "--bind-interfaces", "--dhcp-range=192.168.33.2,192.168.33.9,1h", f"--dhcp-leasefile=/run/l{self.n}", "--log-facility=/dev/null"])
        self.switch(True)

    def switch(self, on):
        self.power = on
        if on:
            self.offline_until = time.monotonic() + 2
            self.configured()
            if self.place == "new":
                self.ap.start()
        else:
            self.tick()
            self.state = "stopped"
            self.station.stop()
            self.ap.stop()

    def configured(self):
        self.station.nets = [(c["ssid"], c.get("pass") or "") for c in (self.sta or {}, self.sta1 or {}) if c.get("enable")]
        if self.station.nets:
            self.station.start()

    def joined(self, ssid):
        sh(f"ip -n {self.ns} addr flush dev wl0", False)
        self.ip = ""
        if not ssid:
            return
        c = next(c for c in (self.sta or {}, self.sta1 or {}) if c.get("ssid") == ssid and c.get("enable"))
        if c.get("ipv4mode") == "static":
            self.ip, gw = c["ip"], c.get("gw")
        else:
            self.ip, gw = f"{self.router.net}.{40 + self.n}", self.router.net + ".1"
        sh(f"ip -n {self.ns} addr add {self.ip}/24 dev wl0; ip -n {self.ns} route replace default via {gw}", False)

    async def handle(self, request):
        if time.monotonic() < self.offline_until or not self.power:
            request.transport.close()
            return web.Response()
        d = await request.json()
        out = {"id": d.get("id"), "src": "sim"}
        try:
            out["result"] = self.rpc(d["method"], d.get("params") or {})
        except ValueError as e:
            out["error"] = {"code": 404, "message": str(e)}
        return web.json_response(out)

    def rpc(self, method, p):
        del self.calls[:-50]
        out = super().rpc(method, p)
        if method == "WiFi.SetConfig":
            async def apply():
                await asyncio.sleep(.5)
                self.station.use([])
                self.configured()
            self.apply_task = asyncio.create_task(apply())
        return out

    def tick(self):
        was = self.real
        super().tick()
        if not self.jam:
            self.window = min(100.0, max(0.0, self.window + self.real - was))
            if self.real in (0.0, 100.0) and not self.calibrated:
                self.window = self.real if abs(self.window - self.real) < 1 else self.window

    def press(self, what):
        """Wandtaster"""
        if self.power and self.profile == "cover":
            self.rpc("Cover.Stop" if self.state in ("opening", "closing") else f"Cover.{what}", {})
        elif self.power:
            self.outputs = [False, False]
            self.rpc("Switch.Set", {"id": 0 if what == "Open" else 1, "on": True})

    def view(self):
        self.tick()
        return {"n": self.n, "name": self.name, "mac": self.mac, "power": self.power, "jam": self.jam, "window": round(self.window), "state": self.state,
                "ip": self.ip, "wlan": self.station.ssid if self.station.up else "", "why": self.station.why, "ap": bool(self.ap.task), "profile": self.profile,
                "last": next((m for m, _ in reversed(self.calls) if ".Get" not in m), "")}

    async def end(self):
        self.switch(False)
        for fd in self.fds:
            asyncio.get_running_loop().remove_reader(fd)
            os.close(fd)
        if self.dhcp:
            self.dhcp.kill()
            self.dhcp.wait()
        if self.runner:
            await self.runner.cleanup()
        sh(f"ip netns del {self.ns}", False)


class Machine:
    """Ein Raspberry Pi: startet wie der echte zuerst von der SD-Karte, sonst vom USB-Stick."""

    def __init__(self, name, title, hw, first):
        self.name, self.title, self.first, self.hw = name, title, first, mac(hw)
        self.dir = f"{V}/{name}"
        os.makedirs(self.dir, exist_ok=True)
        self.card, self.stick_img = self.dir + "/karte.qcow2", self.dir + "/stick.qcow2"
        self.on, self.stick, self.proc, self.task, self.note, self.source, self.at = False, False, None, None, "Aus", "", 0
        self.radio = Pi(air, self.hw, self.dir + "/funk")
        self.radio_task, self.touch_lock, self.touch_id, self.freezable, self.load = None, asyncio.Lock(), 0, False, ""
        self.power_lock = asyncio.Lock()
        if not os.path.exists(self.card):
            self.empty_card()
        if not os.path.exists(self.stick_img):
            self.fresh_stick()

    def empty_card(self):
        if os.path.exists(self.card):
            os.remove(self.card)
        sh(["qemu-img", "create", "-q", "-f", "qcow2", self.card, "8G"])

    def fresh_stick(self):
        if os.path.exists(self.stick_img):
            os.remove(self.stick_img)
        sh(["qemu-img", "create", "-q", "-f", "qcow2", "-b", STICK, "-F", "raw", self.stick_img])

    def fetch(self, img):
        """Liest Kernel und Startzeile von der Startpartition, wie es die Firmware des Pi macht."""
        part = self.dir + "/start.vfat"
        sh(["qemu-img", "dd", "-U", "-f", "qcow2", "-O", "raw", "bs=1M", "skip=4", "count=260", f"if={img}", f"of={part}"])
        if subprocess.run(["mcopy", "-n", "-o", "-i", part, "::/cmdline.txt", self.dir + "/cmdline.txt"], capture_output=True).returncode:
            return None
        sh(["mcopy", "-n", "-o", "-i", part, "::/vmlinuz", "::/initrd.img", self.dir + "/"])
        line = open(self.dir + "/cmdline.txt").read().strip()
        kernel = open(self.dir + "/vmlinuz", "rb").read(2)
        if kernel == b"\x1f\x8b":
            sh(f"zcat {self.dir}/vmlinuz > {self.dir}/Image")
        else:
            shutil.copyfile(self.dir + "/vmlinuz", self.dir + "/Image")
        self.extra()
        return line

    def extra(self):
        """Haengt nur im Arbeitsspeicher an, was die nachgestellte Hardware braucht. Stick und Karte bleiben unveraendert."""
        old = open(self.dir + "/initrd.img", "rb").read()
        order = f"{V}/order-{hashlib.sha1(old).hexdigest()[:12]}"
        if not os.path.exists(order):
            sh(f"rm -rf /tmp/u; unmkinitramfs {self.dir}/initrd.img /tmp/u 2>/dev/null; cat $(find /tmp/u -path '*init-bottom/ORDER' | head -1) > {order}; rm -rf /tmp/u")
        x = "/tmp/x-" + self.name
        shutil.rmtree(x, ignore_errors=True)
        os.makedirs(x + "/scripts/init-bottom")
        shutil.copytree(HERE + "/imsystem", x + "/arx-labor")
        for f in ("agent.py", "touch.py"):
            shutil.copyfile(f"{HERE}/{f}", f"{x}/arx-labor/{f}")
        units = ["arx-labor-shell", "arx-labor-wlan", "arx-labor-touch"]
        if lab.own_code:
            code = x + "/arx-labor/code"
            shutil.copytree(HERE + "/../../server", code + "/server", ignore=shutil.ignore_patterns("__pycache__"))
            sh(["bash", HERE + "/../../image/programme.sh", code])
            units.append("arx-labor-code")
        with open(x + "/scripts/init-bottom/arx-labor", "w") as f:
            f.write("#!/bin/sh\n[ \"$1\" = prereqs ] && exit 0\nmkdir -p /run/systemd /run/arx-labor\ncp -r /arx-labor/system /run/systemd/\ncp -r /arx-labor/*.py /arx-labor/code /run/arx-labor/ 2>/dev/null\n"
                    f"mkdir -p /run/systemd/system/sysinit.target.wants\nfor u in {' '.join(units)}; do ln -s ../$u.service /run/systemd/system/sysinit.target.wants/; done\n")
        os.chmod(x + "/scripts/init-bottom/arx-labor", 0o755)
        with open(x + "/scripts/init-bottom/ORDER", "w") as f:
            f.write('/scripts/init-bottom/arx-labor "$@"\n' + open(order).read())
        more = subprocess.run("find . | cpio -o -H newc --quiet", shell=True, cwd=x, capture_output=True, check=True).stdout
        with open(self.dir + "/start.img", "wb") as f:
            f.write(old + b"\0" * (-len(old) % 512) + more)

    async def run(self):
        while self.on:
            self.note = "Startet"
            line = await asyncio.to_thread(self.fetch, self.card)
            self.source = "SD-Karte"
            if line is None and self.stick:
                line, self.source = await asyncio.to_thread(self.fetch, self.stick_img), "USB-Stick"
            if line is None:
                self.source, self.note = "", "Findet kein System: Stick einstecken"
                await asyncio.sleep(1)
                continue
            if not self.on:
                break
            d = self.dir
            cable = f"stream,id=lan,server={'on' if self.first else 'off'},addr.type=unix,addr.path={V}/kabel" + ("" if self.first else ",reconnect-ms=1000")
            if self.first and os.path.exists(V + "/kabel"):
                os.remove(V + "/kabel")
            # Den SD-Kartenleser kann QEMU nicht einfrieren. Fuer die Stories haengt dieselbe Karte deshalb an virtio.
            reader = ["-device", "virtio-blk-pci,drive=c"] if self.freezable else ["-device", "sdhci-pci", "-device", "sd-card,drive=c"]
            args = ["qemu-system-aarch64", "-M", "virt", "-cpu", "max,pauth=off,sve=off,sme=off,lpa2=off", "-smp", "4", "-m", "1G", "-accel", "tcg,thread=multi,tb-size=256",
                    "-name", self.name, "-no-reboot", "-display", "none", "-vnc", f"unix:{d}/vnc", "-monitor", f"unix:{d}/mon,server,nowait", "-serial", f"file:{d}/log",
                    "-kernel", d + "/Image", "-initrd", d + "/start.img", "-append", f"{line} console=ttyAMA0 arx.mac={text(self.hw)}",
                    "-device", "qemu-xhci,id=x", "-device", "usb-tablet,bus=x.0", "-device", "usb-kbd,bus=x.0",
                    "-blockdev", f"driver=qcow2,node-name=stick,file.driver=file,file.filename={self.stick_img},file.cache.no-flush=on",
                    "-drive", f"if=none,id=c,format=qcow2,file={self.card},cache=unsafe", *reader,
                    "-device", "virtio-gpu-pci,xres=800,yres=480", "-device", "virtio-rng-pci",
                    "-netdev", cable, "-device", f"virtio-net-pci,id=lan0,netdev=lan,romfile=,mac=02:cc:00:00:00:0{1 if self.first else 2}",
                    "-device", "virtio-serial-pci", "-chardev", f"socket,id=h,path={d}/sh,server=on,wait=off", "-device", "virtconsole,chardev=h",
                    "-chardev", f"socket,id=f,path={d}/funk,server=on,wait=off", "-device", "virtserialport,chardev=f,name=arx.funk",
                    "-chardev", f"socket,id=t,path={d}/touch,server=on,wait=off", "-device", "virtserialport,chardev=t,name=arx.touch"]
            if self.stick:
                args += ["-device", "usb-storage,id=stick,drive=stick,bus=x.0,removable=on"]
            if self.load:
                args += ["-loadvm", self.load]
            self.at = time.monotonic()
            self.proc = await asyncio.create_subprocess_exec(*args, stderr=open(d + "/fehler", "w"))
            self.note = "Läuft"
            await asyncio.sleep(1)
            await self.link()
            code = await self.proc.wait()
            self.proc = None
            if code:
                self.note = "Fehler: " + open(d + "/fehler").read()[-200:]
                await asyncio.sleep(3)
        self.note, self.source = "Aus", ""

    async def touch(self, method, path, body):
        """Eine Anfrage der App, gestellt am Touchscreen des Pi selbst."""
        async with self.touch_lock:
            r, w = await asyncio.open_unix_connection(self.dir + "/touch", limit=2**24)
            try:
                self.touch_id += 1
                w.write(json.dumps({"id": self.touch_id, "method": method, "path": path, "body": body}).encode() + b"\n")
                while True:
                    try:
                        d = json.loads(await asyncio.wait_for(r.readline(), 60))
                    except ValueError:
                        continue
                    if d.get("id") == self.touch_id:
                        return d
            finally:
                w.close()

    async def monitor(self, *cmds, wait=3):
        if not self.proc:
            return ""
        try:
            r, w = await asyncio.open_unix_connection(self.dir + "/mon")
        except OSError:
            return ""
        out = b""
        try:
            await asyncio.wait_for(r.readuntil(b"(qemu) "), 5)
            for c in cmds:      # erst die Eingabezeile, dann die Antwort bis zur naechsten Aufforderung
                w.write(c.encode() + b"\n")
                await w.drain()
                await asyncio.wait_for(r.readuntil(b"\n"), wait)
                out += await asyncio.wait_for(r.readuntil(b"(qemu) "), wait)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError) as e:
            out += repr(e).encode() if wait > 3 else b""
        w.close()
        return out.decode(errors="replace")

    async def link(self):
        await self.monitor(f"set_link lan0 {'on' if lab.cable else 'off'}")

    async def power(self, on):
        async with self.power_lock:     # schnell aus und wieder an: erst ganz aus, sonst liefe er doppelt
            if on and not self.on:
                self.on = True
                self.radio_task = self.radio_task or asyncio.create_task(self.radio.run())
                self.task = asyncio.create_task(self.run())
            elif not on and self.on:
                self.on = False
                if self.proc:
                    self.proc.kill()
                await self.task

    async def plug(self, on):
        self.stick = on
        await self.monitor("device_add usb-storage,id=stick,drive=stick,bus=x.0,removable=on" if on else "device_del stick")

    def view(self):
        return {"name": self.name, "title": self.title, "on": self.on, "stick": self.stick, "note": self.note, "from": self.source,
                "secs": int(time.monotonic() - self.at) if self.proc else 0, "wlan": self.radio in air.nodes}


class Lab:
    def __init__(self):
        self.cable, self.shellys, self.hotspot_password, self.busy, self.own_code = True, [], "", "", False

    async def begin(self):
        if not os.path.exists(STICK):
            raise SystemExit("Installer fehlt: installer.img")
        txt = sh(["mtype", "-i", STICK + "@@4M", "::/blindcontrol.txt"])
        own = re.search(r"^hotspot_passwort=(.*?)\r?$", txt, re.M)
        self.hotspot_password = (own and own[1]) or re.search(r'^STANDARD\s*=\s*"(.*)"', open(HERE + "/../../server/blindcontrol/config.py", encoding="utf-8").read(), re.M)[1]
        self.home = Home()
        self.home.use("192.168.1")
        self.pis = {"main": Machine("main", "Main-Pi", "02:bb:00:00:00:01", True), "repeater": Machine("repeater", "Repeater-Pi", "02:bb:00:00:00:02", False)}
        await self.place("new", 3)

    async def place(self, where, count):
        for name in ("Küche", "Wohnzimmer", "Bad", "Büro", "Schlafzimmer", "Kinderzimmer")[:count]:
            n = Shelly.nr
            s = Shelly(self.home, f"{name}", where, 8 + n % 4 * 2, 7 + n % 4 * 2)
            await s.begin()
            self.shellys.append(s)

    async def clear(self):
        for s in self.shellys:
            await s.end()
        self.shellys, Shelly.nr = [], 0

    def view(self):
        return {"cable": self.cable, "home": {"net": self.home.net, "on": self.home.on, "ssid": HOME_SSID, "pass": HOME_PASS, "main": self.home.lease(self.pis["main"].hw)},
                "pis": [p.view() for p in self.pis.values()], "shellys": [s.view() for s in self.shellys], "busy": self.busy, "own_code": self.own_code, "air": air.count,
                "saved": os.path.exists(V + "/fertig/main.qcow2")}

    async def snapshot(self, what, name):
        """Friert beide Pis samt Arbeitsspeicher im selben Augenblick ein oder setzt sie genau dorthin zurueck."""
        pis = list(self.pis.values())
        if what == "thaw" and not all(p.proc for p in pis):     # gleich eingefroren starten statt hochzufahren
            for p in pis:
                await p.power(False)
            for p in pis:
                p.freezable, p.load = True, name
                await p.power(True)
            for _ in range(100):
                await asyncio.sleep(.2)
                if all(p.proc and p.radio in air.nodes for p in pis):
                    break
            for p in pis:
                p.load = ""
        await asyncio.gather(*(p.monitor("stop") for p in pis))
        out = await asyncio.gather(*(p.monitor(f"{'savevm' if what == 'freeze' else 'loadvm'} {name}", wait=90) for p in pis))
        if what == "thaw":
            self.cable, self.home.on = True, True
            self.home.restart()
            air.changed()
        await asyncio.gather(*(p.monitor("cont") for p in pis))
        for p in pis:
            await p.link()
        bad = [o for o in out if "Error" in o or "error" in o]
        if bad:
            raise RuntimeError(bad[0][-300:])

    async def do(self, d):
        what, pi = d["do"], self.pis.get(d.get("pi"))
        s = next((s for s in self.shellys if s.n == d.get("n")), None)
        if what == "power":
            if not pi.on:
                pi.freezable = bool(d.get("freezable"))
            await pi.power(d["on"])
        elif what == "stick":
            await pi.plug(d["on"])
        elif what == "wipe":
            await pi.power(False)
            pi.empty_card()
            await asyncio.to_thread(pi.fresh_stick)
        elif what == "cable":
            self.cable = d["on"]
            for p in self.pis.values():
                await p.link()
        elif what == "router":
            self.home.on = d["on"]
            self.home.restart()
        elif what == "net" and re.fullmatch(r"192\.168\.\d{1,3}", d["net"]):
            self.home.use(d["net"])
        elif what == "shellys":
            await self.clear()
            for where, count in d["places"].items():
                if where in ("new", "home", "arx"):
                    await self.place(where, min(6, int(count)))
        elif what == "shelly-blink":      # kurz ohne Verbindung, Motor und WLAN-Daten bleiben
            s.offline_until = time.monotonic() + float(d["seconds"])
        elif what == "shelly-reset":      # auf Werkseinstellung: wieder Schalter, WLAN vergessen, eigener Hotspot
            s.profile, s.place, s.sta, s.sta1, s.state, s.outputs = "switch", "new", {}, {}, "stopped", [False, False]
            s.station.use([])
            s.ap.start()
        elif what == "shelly-switch":     # jemand stellt ihn in der Shelly-App auf Schalter
            s.profile = "switch"
        elif what == "shellys-home":      # jemand hat alle in der Shelly-App zurueck ins Heimnetz gehaengt
            for x in self.shellys:
                x.sta, x.sta1 = {"ssid": HOME_SSID, "pass": HOME_PASS, "enable": True, "ipv4mode": "dhcp"}, {}
                x.station.use([])
                x.configured()
        elif what == "touch-many":        # mehrere Anfragen zu festen Zeitpunkten, auch ueberlappend
            await pi.touch("MANY", "", d["calls"])
        elif what == "shelly-power":
            s.switch(d["on"])
        elif what == "jam":
            s.tick()
            s.jam = d["on"]
        elif what == "press" and d["key"] in ("Open", "Close"):
            s.press(d["key"])
        elif what == "code":
            self.own_code = d["on"]
        elif what == "touch":
            return await pi.touch(d["method"], d["path"], d.get("body"))
        elif what in ("freeze", "thaw"):
            await self.snapshot(what, re.fullmatch(r"[a-z0-9-]{1,30}", d["name"])[0])
        elif what in ("save", "load"):
            self.busy = "Merkt sich den Stand …" if what == "save" else "Lädt den gemerkten Stand …"
            try:
                for p in self.pis.values():
                    await p.power(False)
                    if what == "load":
                        p.stick = False
                    os.makedirs(V + "/fertig", exist_ok=True)
                    a, b = p.card, f"{V}/fertig/{p.name}.qcow2"
                    await asyncio.to_thread(sh, ["cp", "--sparse=always", *((a, b) if what == "save" else (b, a))])
            finally:
                self.busy = ""
        else:       # nicht still uebergehen, sonst besteht eine Story, ohne etwas geprueft zu haben
            raise ValueError(f"Unbekannter Befehl {what}")


lab = Lab()


async def vnc(request):
    """Bildschirm eines Pi fuer noVNC im Browser"""
    pi = lab.pis[request.match_info["pi"]]
    ws = web.WebSocketResponse(protocols=("binary",))
    await ws.prepare(request)
    try:
        r, w = await asyncio.open_unix_connection(pi.dir + "/vnc")
    except OSError:
        await ws.close()
        return ws

    async def down():
        while data := await r.read(65536):
            await ws.send_bytes(data)
        await ws.close()
    t = asyncio.create_task(down())
    async for m in ws:
        if m.type == WSMsgType.BINARY:
            w.write(m.data)
    t.cancel()
    w.close()
    return ws


async def phone(r, w):
    """Das Handy im Heimnetz: leitet den Browser am PC zum Main-Pi."""
    ip = lab.home.lease(lab.pis["main"].hw)
    try:
        r2, w2 = await asyncio.wait_for(asyncio.open_connection(ip, 80), 8) if ip else (None, None)
    except (OSError, asyncio.TimeoutError):
        r2 = None
    if not r2:
        page = "<meta charset=utf-8><meta http-equiv=refresh content=5><body style='font:20px sans-serif;padding:2em'>Der Main-Pi ist im Heimnetz nicht erreichbar. Am Touchscreen unter Einstellungen, Internet mit „Zuhause“ verbinden.".encode()
        await r.read(4096)
        w.write(b"HTTP/1.1 503 x\r\nContent-Type: text/html\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(page) + page)
        return w.close()

    async def pump(a, b):
        try:
            while d := await a.read(65536):
                b.write(d)
                await b.drain()
        except OSError:
            pass
        b.close()
    await asyncio.gather(pump(r, w2), pump(r2, w))


async def main():
    await lab.begin()

    async def act(request):
        try:
            got = await lab.do(await request.json())
            if got is not None:
                return web.json_response(got)
        except (KeyError, ValueError, AttributeError, RuntimeError, OSError) as e:
            return web.json_response({"error": repr(e)}, status=400)
        return web.json_response(lab.view())
    app = web.Application()
    app.add_routes([web.get("/", lambda _: web.FileResponse(HERE + "/labor.html")), web.get("/state", lambda _: web.json_response(lab.view())),
                    web.post("/do", act), web.get("/vnc/{pi}", vnc), web.static("/novnc", "/usr/share/novnc")])
    run = web.AppRunner(app, access_log=None)
    await run.setup()
    await web.TCPSite(run, "0.0.0.0", 8100).start()
    await asyncio.start_server(phone, "0.0.0.0", 8090)
    print("Labor bereit", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
