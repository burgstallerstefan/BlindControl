"""HTTP-Schnittstelle und Auslieferung der Oberflaeche."""
import asyncio
import os
import base64
import hashlib
import ipaddress
import json
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from . import __version__
from .manager import ACTIONS, Manager
from .backup import MAX_UPLOAD, read_backup
from .shelly import ShellyError
from .wifi import WifiError

WEB = Path(__file__).resolve().parent.parent / "web"
MGR = web.AppKey("mgr", Manager)
CLOSING = web.AppKey("closing", asyncio.Event)
routes = web.RouteTableDef()


@web.middleware
async def guard(request, handler):
    # Fremde Webseiten duerfen keine Befehle ausloesen
    if request.method not in ("GET", "HEAD"):
        origin = request.headers.get("Origin")
        if origin and urlsplit(origin).netloc != request.host:
            return web.json_response({"error": "Fremde Herkunft"}, status=403)
        if request.content_type != ("application/zip" if request.path == "/api/restore" else "application/json"):
            return web.json_response({"error": "JSON erwartet"}, status=415)
    try:
        resp = await handler(request)
    except KeyError as e:
        return web.json_response({"error": str(e.args[0])}, status=404)
    except (ValueError, TypeError, AttributeError) as e:
        text = "Ungültige Daten" if isinstance(e, (json.JSONDecodeError, TypeError, AttributeError)) else str(e)
        return web.json_response({"error": text}, status=400)
    except (ShellyError, WifiError) as e:
        return web.json_response({"error": str(e)}, status=502)
    if not resp.prepared:
        resp.headers.setdefault("Cache-Control", "no-cache")
        if not (request.path == "/" and request.remote in ("127.0.0.1", "::1")):  # der eigene Touchscreen zeigt sie gedreht im Rahmen
            resp.headers["X-Frame-Options"] = "DENY"
    return resp


def ok(**kw):
    return web.json_response({"ok": True, **kw})


async def body(request):
    d = await request.json()
    if not isinstance(d, dict):
        raise ValueError("Ungültige Daten")
    return d


def state(m):
    return m.snapshot() | {"version": __version__}


@routes.get("/")
async def index(request):
    return web.FileResponse(WEB / "index.html")


@routes.get("/api/ping")
async def ping(request):
    # Der Wartebildschirm der Anzeige fragt von einer lokalen Datei aus
    return web.json_response({"ok": True}, headers={"Access-Control-Allow-Origin": "*"})


@routes.get("/api/state")
async def get_state(request):
    return web.json_response(state(request.app[MGR]))


@routes.get("/api/events")
async def events(request):
    m = request.app[MGR]
    resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
    await resp.prepare(request)
    ev = asyncio.Event()
    m.listeners.add(ev)
    try:
        while not request.app[CLOSING].is_set():
            ev.clear()
            await resp.write(f"data: {json.dumps(state(m), ensure_ascii=False)}\n\n".encode())
            await ev.wait()
            await asyncio.sleep(0.1)  # Aenderungen buendeln
    except ConnectionError:
        pass
    finally:
        m.listeners.discard(ev)
    return resp


@routes.post("/api/all/{action}")
async def move_all(request):
    m, a = request.app[MGR], request.match_info["action"]
    if a not in ACTIONS:
        raise ValueError("Unbekannter Befehl")
    ids = [b["id"] for b in m.store.blinds]
    if a == "stop":  # sofort an alle, und noch wartende Starts verfallen
        m.batch += 1
        return ok(failed=await m.for_many(ids, m.move, a))
    return ok(failed=await m.drive_many(ids, m.move, a))


@routes.post("/api/blinds/{id}/position")
async def position(request):
    await request.app[MGR].move_to(request.match_info["id"], (await body(request))["pos"])
    return ok()


@routes.post("/api/blinds/{id}/invert")
async def invert(request):
    await request.app[MGR].invert(request.match_info["id"])
    return ok()


@routes.post("/api/blinds/{id}/calibrate")
async def calibrate(request):
    m, bid = request.app[MGR], request.match_info["id"]
    m.get(bid)
    m.start_job("calibrate", m.job_calibrate, bid)
    return ok()


@routes.post("/api/blinds/{id}/measure")
async def measure(request):
    await request.app[MGR].measure(request.match_info["id"], (await body(request)).get("dir"))
    return ok()


@routes.post("/api/blinds/{id}/measured")
async def measured(request):
    return ok(seconds=await request.app[MGR].measured(request.match_info["id"]))


@routes.get("/api/blinds/{id}/buttons")
async def buttons(request):
    return web.json_response(await request.app[MGR].buttons(request.match_info["id"]))


@routes.put("/api/blinds/{id}/buttons")
async def set_buttons(request):
    d = await body(request)
    await request.app[MGR].set_buttons(request.match_info["id"], d.get("kind"), d.get("swap", False))
    return ok()


@routes.post("/api/blinds/{id}/{action}")
async def move(request):
    await request.app[MGR].move(request.match_info["id"], request.match_info["action"])
    return ok()


@routes.patch("/api/blinds/{id}")
async def edit(request):
    await request.app[MGR].edit(request.match_info["id"], await body(request))
    return ok()


@routes.put("/api/times")
async def times(request):
    d = await body(request)
    await request.app[MGR].set_times(list(d.get("blinds") or []), d.get("up"), d.get("down"))
    return ok()


@routes.delete("/api/blinds/{id}")
async def remove(request):
    await request.app[MGR].remove(request.match_info["id"])
    return ok()


@routes.post("/api/setup/scan")
async def scan(request):
    m = request.app[MGR]
    m.start_job("scan", m.job_scan)
    return ok()


@routes.post("/api/setup/wifi-scan")
async def wifi_scan(request):
    m = request.app[MGR]
    m.start_job("wifi", m.job_wifi_scan)
    return ok()


@routes.post("/api/setup/home-scan")
async def home_scan(request):
    m = request.app[MGR]
    m.start_job("home", m.job_home_scan)
    return ok()


@routes.post("/api/setup/home-move")
async def home_move(request):
    m, d = request.app[MGR], await body(request)
    ip, mac = str(ipaddress.IPv4Address(str(d.get("ip")))), str(d.get("mac") or "")
    if not mac:
        raise ValueError("Ungültige Daten")
    others = m.job["results"] if m.job["kind"] in ("home", "home-move", "many") else ()
    m.start_job("home-move", m.job_home_move, ip, mac, str(d.get("name") or ""), others)
    return ok()


@routes.post("/api/setup/many")
async def many(request):
    """Mehrere auf einmal. Es zaehlen nur Geraete aus der letzten Suche."""
    m, ids = request.app[MGR], (await body(request)).get("ids")
    found = m.job["results"] if m.job["kind"] in ("scan", "wifi", "onboard", "home", "home-move", "many") else []
    items = [r for r in found if isinstance(ids, list) and (r.get("mac") or r.get("ssid")) in ids]
    if not items:
        raise ValueError("Bitte mindestens einen Shelly auswählen")
    m.start_job("many", m.job_many, items, found)
    return ok()


@routes.post("/api/setup/onboard")
async def onboard(request):
    m, d = request.app[MGR], await body(request)
    ssid = str(d.get("ssid", ""))
    if not ssid.lower().startswith("shelly") or len(ssid) > 32:
        raise ValueError("Das ist kein Shelly-WLAN")
    # Die uebrigen gefundenen Geraete bleiben in der Liste
    others = m.job["results"] if m.job["kind"] in ("wifi", "onboard", "many") else ()
    m.start_job("onboard", m.job_onboard, ssid, str(d.get("password") or ""),
                str(d.get("name") or ""), d.get("up"), d.get("down"), others)
    return ok()


@routes.get("/api/setup/password")
async def current_password(request):
    """Zum Verbinden eines Shellys von Hand. Steht genauso im Backup, das jeder im Heimnetz herunterladen kann."""
    return ok(password=request.app[MGR].s.hotspot_password)


@routes.post("/api/setup/password")
async def password(request):
    m, new = request.app[MGR], (await body(request)).get("password")
    if not isinstance(new, str) or not re.fullmatch(r"[!-~]{8,63}", new):
        raise ValueError("8 bis 63 Zeichen, ohne Leerzeichen und Umlaute")
    if new == m.s.hotspot_password:
        raise ValueError("Das ist bereits das aktuelle Passwort")
    m.start_job("password", m.job_password, new)
    return ok()


@routes.post("/api/setup/test")
async def test(request):
    m, d = request.app[MGR], await body(request)
    ip = m.s.check_ip(d["ip"])
    b = next((b for b in m.store.blinds if b["ip"] == ip), None)
    if not b:  # koennte auch etwas anderes steuern, etwa eine Lueftung
        raise ValueError("Bitte zuerst anlegen")
    await m.nudge(b["id"], "open" if d.get("dir") == "open" else "close")
    return ok()


@routes.post("/api/setup/home")
async def home(request):
    m = request.app[MGR]
    return ok(failed=await m.drive_many([b["id"] for b in m.store.blinds], m.home))


@routes.post("/api/setup/adopt")
async def adopt(request):
    m, d = request.app[MGR], await body(request)
    b = await m.adopt(str(d.get("name") or ""), d["ip"], d.get("up"), d.get("down"))
    return ok(id=b["id"])


@routes.post("/api/import")
async def do_import(request):
    return ok(**request.app[MGR].import_list(await request.json()))


@routes.put("/api/ssh")
async def ssh(request):
    """Einschalten geht nur am Touchscreen selbst: Wer davor steht, darf das."""
    on, m = (await body(request)).get("on"), request.app[MGR]
    if not isinstance(on, bool):
        raise ValueError("Ungültige Daten")
    if on and request.remote not in ("127.0.0.1", "::1"):
        raise ValueError("Der Fernzugriff lässt sich nur am Touchscreen einschalten")
    return ok(password=await m.set_ssh(on), host=m.net.get("host", ""), ip=m.net.get("ip", ""))


@routes.post("/api/diagnose")
async def diagnose(request):
    """Sammelt die Protokolle beider Pis fuer die Fehlersuche und schickt sie als Datei."""
    m = request.app[MGR]
    if m.job["running"]:
        raise ValueError("Bitte warten, bis der laufende Vorgang fertig ist")
    path = await m.diagnose()
    try:
        data = await asyncio.to_thread(lambda: open(path, "rb").read())
    finally:
        os.remove(path)
    return web.Response(body=data, content_type="application/zip", headers={"Cache-Control": "no-store"})


@routes.get("/api/backup")
async def backup(request):
    m = request.app[MGR]
    with tempfile.TemporaryFile(dir=os.path.dirname(m.store.path)) as f:
        await asyncio.to_thread(m.backup, f)
        size = f.tell()
        f.seek(0)
        name = f"Arx-Backup-{time.strftime('%Y-%m-%d')}.zip"
        resp = web.StreamResponse(headers={"Content-Type": "application/zip", "Content-Length": str(size),
                                           "Cache-Control": "no-store", "X-Frame-Options": "DENY",
                                           "Content-Disposition": f'attachment; filename="{name}"'})
        await resp.prepare(request)
        while chunk := f.read(2**18):
            await resp.write(chunk)
        await resp.write_eof()
        return resp


@routes.post("/api/restore")
async def restore(request):
    m = request.app[MGR]
    fd, path = tempfile.mkstemp(dir=os.path.dirname(m.store.path), suffix=".zip")
    try:
        with os.fdopen(fd, "wb") as f:
            size = 0
            async for chunk in request.content.iter_chunked(2**18):
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise ValueError("Die Datei ist zu groß")
                f.write(chunk)
        read_backup(path)
        m.start_job("restore", m.job_restore, path)
    except BaseException:
        os.remove(path)
        raise
    return ok()


@routes.post("/api/usb/{action}")
async def usb(request):
    m = request.app[MGR]
    jobs = {"save": m.job_usb_save, "restore": m.job_usb_restore, "report": m.job_usb_report, "start": m.job_usb_start}
    if request.match_info["action"] not in jobs:
        raise ValueError("Unbekannter Befehl")
    m.start_job("usb", jobs[request.match_info["action"]])
    return ok()


@routes.put("/api/schedules")
async def schedules(request):
    request.app[MGR].set_schedules((await body(request)).get("schedules"))
    return ok()


@routes.get("/api/places")
async def places(request):
    return web.json_response(await request.app[MGR].find_places(request.query.get("q", "")))


@routes.put("/api/location")
async def location(request):
    request.app[MGR].set_location(await body(request))
    return ok()


@routes.post("/api/repeater")
async def repeater(request):
    """Lebenszeichen mit Temperatur und Co. Es zaehlt nur, was vom Repeater selbst kommt."""
    d, m = await body(request), request.app[MGR]
    if request.remote != m.s.repeater_ip if m.s.repeater_ip else request.remote in ("127.0.0.1", "::1"):
        return ok()
    m.set_repeater_info(d, request.remote)
    m.repeater_alive()
    return ok(**m.repeater_answer(request.remote))


@routes.put("/api/screen")
async def screen(request):
    request.app[MGR].set_screen(await body(request))
    return ok()


@routes.get("/api/calendar")
async def calendar_entries(request):
    return web.json_response({"entries": request.app[MGR].calendar_entries()})


@routes.post("/api/calendars")
async def calendar_add(request):
    d = await body(request)
    return ok(name=await request.app[MGR].add_calendar(d.get("url"), str(d.get("user") or ""), str(d.get("password") or "")))


@routes.delete("/api/calendars/{id}")
async def calendar_remove(request):
    await request.app[MGR].remove_calendar(request.match_info["id"])
    return ok()


@routes.post("/api/photos")
async def photo_add(request):
    m = request.app[MGR]
    m.photos.add(base64.b64decode(str((await body(request)).get("jpeg") or "")))
    m.notify()
    return ok()


@routes.get("/api/photos/{name}")
async def photo(request):
    path = request.app[MGR].photos.path(request.match_info["name"])
    if not os.path.exists(path):
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Content-Type": "image/jpeg", "Cache-Control": "private, max-age=604800"})


@routes.delete("/api/photos/{name}")
async def photo_remove(request):
    m = request.app[MGR]
    m.photos.remove(request.match_info["name"])
    m.notify()
    return ok()


@routes.get("/api/paket/{name}")
async def package(request):
    """Updates fuer den Repeater, gleich aufgebaut wie auf GitHub (siehe update.py)."""
    data = await asyncio.to_thread(request.app[MGR].package)
    if not data:
        raise web.HTTPNotFound()
    if request.match_info["name"] == "version.json":
        return web.json_response({"version": __version__, "sha256": hashlib.sha256(data).hexdigest()})
    if request.match_info["name"] == "blindcontrol-app.tar.gz":
        return web.Response(body=data, content_type="application/gzip")
    raise web.HTTPNotFound()


@routes.put("/api/touch-log")
async def touch_log(request):
    """Rohdaten der letzten Beruehrungen, kommen mit in die Diagnose."""
    d = (await body(request)).get("log")
    if not isinstance(d, list) or len(d) > 3000:
        raise ValueError("Ungültige Daten")
    request.app[MGR].touch_log = [str(x)[:40] for x in d]
    return ok()


@routes.put("/api/auto-update")
async def auto_update(request):
    request.app[MGR].set_auto_update((await body(request))["on"])
    return ok()


@routes.post("/api/update-now")
async def update_now(request):
    request.app[MGR].update_now()
    return ok()


@routes.put("/api/muted")
async def muted(request):
    d = await body(request)
    request.app[MGR].set_muted(d["keys"], d["on"])
    return ok()


@routes.post("/api/internet/scan")
async def internet_scan(request):
    m = request.app[MGR]
    m.start_job("internet", m.job_internet_scan)
    return ok()


@routes.post("/api/internet/connect")
async def internet_connect(request):
    m, d = request.app[MGR], await body(request)
    ssid, pw = str(d.get("ssid") or ""), str(d.get("password") or "")
    if not 1 <= len(ssid.encode()) <= 32 or (pw and not 8 <= len(pw) <= 63):
        raise ValueError("Das Passwort muss 8 bis 63 Zeichen haben")
    m.start_job("internet-connect", m.job_internet_connect, ssid, pw)
    return ok()


@routes.post("/api/internet/forget")
async def internet_forget(request):
    await request.app[MGR].forget_internet()
    return ok()


@routes.post("/api/clock")
async def clock(request):
    request.app[MGR].set_clock((await body(request))["epoch"])
    return ok()


def make_app(manager):
    app = web.Application(middlewares=[guard], client_max_size=5 * 2**20)
    app[MGR] = manager
    app[CLOSING] = asyncio.Event()

    async def closing(a):
        a[CLOSING].set()
        manager.notify()

    async def lifecycle(a):
        await manager.start()
        yield
        await manager.stop()

    app.cleanup_ctx.append(lifecycle)
    app.on_shutdown.append(closing)
    app.add_routes(routes)
    app.router.add_static("/static", WEB)
    return app
