"""Kalender zum Ansehen: Abo-Links (ICS) und CalDAV. Es wird nur gelesen, nie etwas geaendert."""
import asyncio
import base64
import calendar
import ipaddress
import re
import socket
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import aiohttp

DAYS = 60              # so weit in die Zukunft
MAX_BYTES = 20 * 2**20
MAX_ENTRIES = 1500
MAX_CALENDARS = 8
WEEK = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
# Outlook schreibt eigene Namen fuer die Zeitzonen
WINDOWS = {"W. Europe Standard Time": "Europe/Vienna", "Central Europe Standard Time": "Europe/Budapest",
           "Romance Standard Time": "Europe/Paris", "Central European Standard Time": "Europe/Warsaw",
           "GMT Standard Time": "Europe/London", "E. Europe Standard Time": "Europe/Bucharest", "FLE Standard Time": "Europe/Kiev",
           "GTB Standard Time": "Europe/Athens", "Turkey Standard Time": "Europe/Istanbul", "UTC": "UTC",
           "Eastern Standard Time": "America/New_York", "Central Standard Time": "America/Chicago", "Pacific Standard Time": "America/Los_Angeles"}


class CalendarError(ValueError):
    """Text fuer den Benutzer. Enthaelt nie die Adresse, denn sie ist bei Google ein Geheimnis."""


# ---------- ICS lesen ----------
def lines(text):
    """Fortsetzungszeilen zusammenfuegen und in (Name, Parameter, Wert) zerlegen."""
    for raw in re.split(r"\r\n|\n|\r", re.sub(r"\r?\n[ \t]", "", text)):
        m = re.match(r'([A-Za-z0-9-]+)((?:;[A-Za-z0-9-]+=(?:"[^"]*"|[^";:,]*)(?:,(?:"[^"]*"|[^";:,]*))*)*):(.*)', raw)
        if m:
            params = {k.upper(): v.strip('"') for k, v in re.findall(r';([A-Za-z0-9-]+)=("[^"]*"|[^;:]*)', m[2])}
            yield m[1].upper(), params, m[3].strip()


def unescape(s):
    return " ".join(re.sub(r"\\(.)", lambda m: " " if m[1] in "nN" else m[1], s).split())


def zone(name):
    name = WINDOWS.get(name, name)
    for n in (name, "/".join(name.split("/")[-2:])):  # auch "/freeassociation.sourceforge.net/Europe/Vienna"
        try:
            return ZoneInfo(n)
        except (OSError, ValueError, KeyError):  # ZoneInfoNotFoundError ist ein KeyError
            pass
    return None  # unbekannt: Ortszeit


def moment(value, params):
    """(Zeitpunkt ohne Zone oder Datum, Zone). Zone None heisst Ortszeit."""
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
        return datetime.strptime(value[:8], "%Y%m%d").date(), None
    t = datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
    return t, timezone.utc if value.endswith("Z") else zone(params["TZID"]) if params.get("TZID") else None


def local(t, tz):
    """In die Ortszeit des Geraets, ohne Zone."""
    if not isinstance(t, datetime) or tz is None:
        return t
    return t.replace(tzinfo=tz).astimezone().replace(tzinfo=None)


def length(value):
    m = re.fullmatch(r"([+-]?)P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value)
    if not m or m[1] == "-":
        return timedelta(0)
    w, d, h, mi, s = (int(x or 0) for x in m.groups()[1:])
    return timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)


def whole(t):
    return t.date() if isinstance(t, datetime) else t


def month_days(y, m, rule):
    """Tage eines Monats nach BYMONTHDAY und BYDAY."""
    n = calendar.monthrange(y, m)[1]
    days = None
    if rule["monthday"]:
        days = {d if d > 0 else n + 1 + d for d in rule["monthday"]} & set(range(1, n + 1))
    if rule["day"]:
        found = set()
        for nth, wd in rule["day"]:
            all_ = [d for d in range(1, n + 1) if date(y, m, d).weekday() == wd]
            found |= set(all_ if not nth else all_[nth - 1:nth] if nth > 0 else all_[nth:][:1] if -nth <= len(all_) else [])
        days = found if days is None else days & found
    return days


def year_days(y, rule, start):
    """Tage eines Jahres fuer FREQ=YEARLY."""
    if rule["day"] and not rule["month"]:
        first, last = date(y, 1, 1), date(y, 12, 31)
        everyday = [first + timedelta(i) for i in range((last - first).days + 1)]
        out = set()
        for nth, wd in rule["day"]:
            all_ = [d for d in everyday if d.weekday() == wd]
            out |= set(all_ if not nth else all_[nth - 1:nth] if nth > 0 else all_[nth:][:1] if -nth <= len(all_) else [])
        return sorted(d for d in out if not rule["monthday"] or d.day in month_days(y, d.month, rule | {"day": []}))
    out = []
    for m in sorted(rule["month"]) or (range(1, 13) if rule["monthday"] else [start.month]):
        days = month_days(y, m, rule)
        if days is None:
            days = {start.day} if start.day <= calendar.monthrange(y, m)[1] else set()
        out += [date(y, m, d) for d in sorted(days)]
    return out


def parse_rule(value):
    d = dict(p.split("=", 1) for p in value.upper().split(";") if "=" in p)
    nums = lambda k: [int(x) for x in d[k].split(",")] if d.get(k) else []
    if d.get("BYWEEKNO") or d.get("BYYEARDAY") or d.get("BYHOUR", "").count(",") or d.get("BYMINUTE", "").count(",") or \
       d.get("FREQ") not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        raise ValueError("Wiederholung nicht unterstützt")
    return {"freq": d["FREQ"], "interval": max(1, int(d.get("INTERVAL", 1))), "count": int(d["COUNT"]) if d.get("COUNT") else None,
            "until": moment(d["UNTIL"], {}) if d.get("UNTIL") else None, "month": set(nums("BYMONTH")), "monthday": nums("BYMONTHDAY"),
            "pos": nums("BYSETPOS"), "wkst": WEEK.index(d.get("WKST", "MO")),
            "day": [(int(m[1] or 0), WEEK.index(m[2])) for m in re.finditer(r"([+-]?\d+)?(MO|TU|WE|TH|FR|SA|SU)", d.get("BYDAY", ""))]}


def periods(rule, start, after):
    """Tage je Tag, Woche, Monat oder Jahr. Ohne COUNT wird bis kurz vor das Fenster gesprungen."""
    step, freq = rule["interval"], rule["freq"]
    skip = lambda size: 0 if rule["count"] else max(0, ((after - start).days // size - 2) // step) * step
    weekdays = {wd for _, wd in rule["day"]}
    n = skip({"DAILY": 1, "WEEKLY": 7, "MONTHLY": 31, "YEARLY": 366}[freq])
    for _ in range(40000):  # gut 100 Jahre taeglich, mehr ist kaputt
        try:
            if freq == "DAILY":
                d = start + timedelta(n)
                ok = (not rule["month"] or d.month in rule["month"]) and (not weekdays or d.weekday() in weekdays) and \
                     (not rule["monthday"] or d.day in month_days(d.year, d.month, rule | {"day": []}))
                days = [d] if ok else []
                at = d
            elif freq == "WEEKLY":
                at = start - timedelta((start.weekday() - rule["wkst"]) % 7) + timedelta(weeks=n)
                days = [d for d in (at + timedelta(i) for i in range(7)) if d.weekday() in (weekdays or {start.weekday()})
                        and (not rule["month"] or d.month in rule["month"])]
            elif freq == "MONTHLY":
                y, m = divmod(start.year * 12 + start.month - 1 + n, 12)
                at, m = date(y, m + 1, 1), m + 1
                if rule["month"] and m not in rule["month"]:
                    days = []
                else:
                    days = month_days(y, m, rule)
                    if days is None:
                        days = {start.day} if start.day <= calendar.monthrange(y, m)[1] else set()
                    days = [date(y, m, d) for d in sorted(days)]
            else:
                at = date(start.year + n, 1, 1)
                days = year_days(at.year, rule, start)
        except (OverflowError, ValueError):
            return
        if rule["pos"]:
            days = sorted({days[p - 1 if p > 0 else p] for p in rule["pos"] if p and (p if p > 0 else -p) <= len(days)})
        yield at, days
        n += step


def repeat(rule, start, tz, after, before):
    """Alle Beginnzeiten der Serie (in ihrer eigenen Zone) bis zum Tag before."""
    timed, first, count = isinstance(start, datetime), whole(start), 0
    until = rule["until"]
    last = None
    if until:
        u, utz = until
        last = u if not isinstance(u, datetime) else (local(u, utz) if timed else u.date())
    for at, days in periods(rule, first, after):
        if at > before:
            return
        for d in days:
            if d < first:
                continue
            t = datetime.combine(d, start.time()) if timed else d
            if last is not None:
                if (isinstance(last, datetime) and local(t, tz) > last) or (not isinstance(last, datetime) and d > last):
                    return
            count += 1
            if rule["count"] and count > rule["count"]:
                return
            yield t


def read_events(text):
    """Name des Kalenders und alle Termine, noch ohne Wiederholungen aufzuloesen."""
    name, events, cur, stack = "", [], None, []
    for key, params, value in lines(text):
        if key == "BEGIN":
            stack.append(value.upper())
            if stack[-1] == "VEVENT":
                cur = {"title": "", "uid": "", "ex": [], "extra": [], "rule": None, "rid": None, "end": None, "dur": None, "start": None}
            continue
        if key == "END":
            if stack:
                stack.pop()
            if value.upper() == "VEVENT" and cur:
                if cur["start"]:
                    events.append(cur)
                cur = None
            continue
        if not stack or stack[-1] != "VEVENT" or cur is None:
            if key in ("X-WR-CALNAME", "NAME") and stack == ["VCALENDAR"] and not name:
                name = unescape(value)
            continue
        try:
            if key == "SUMMARY":
                cur["title"] = unescape(value)[:120]
            elif key == "UID":
                cur["uid"] = value
            elif key == "DTSTART":
                cur["start"] = moment(value, params)
            elif key == "DTEND":
                cur["end"] = moment(value, params)
            elif key == "DURATION":
                cur["dur"] = length(value)
            elif key == "RECURRENCE-ID":
                cur["rid"] = moment(value, params)
            elif key == "STATUS":
                cur["off"] = value.upper() == "CANCELLED"
            elif key == "EXDATE":
                cur["ex"] += [moment(v, params) for v in value.split(",") if v]
            elif key == "RDATE":
                cur["extra"] += [moment(v.split("/")[0], params if params.get("VALUE") != "PERIOD" else params | {"VALUE": ""}) for v in value.split(",") if v]
            elif key == "RRULE":
                cur["rule"] = parse_rule(value)
        except (ValueError, KeyError, IndexError, OverflowError):
            pass  # eine unverstaendliche Angabe laesst den Rest des Termins gelten
    return name, events


def expand(events, today, days=DAYS):
    """Eintraege je Tag: {"date", "from", "to", "title", "more", "cont"}. Uhrzeiten in Ortszeit, "" fuer offen;
    more: geht am naechsten Tag weiter, cont: hat schon frueher begonnen."""
    after, before = today, today + timedelta(days)
    moved = set()
    for e in events:
        try:
            if e["rid"] and e["uid"]:
                moved.add((e["uid"], local(*e["rid"])))
        except (ValueError, OverflowError):
            pass
    out = set()
    for e in events:
        try:
            out |= event_days(e, moved, after, before)
        except (ValueError, OverflowError):
            pass  # ein kaputter Termin verdirbt nicht den ganzen Kalender
    return [dict(zip(("date", "from", "to", "title", "more", "cont"), x)) for x in sorted(out)]


def event_days(e, moved, after, before):
    """Tage eines Termins samt Wiederholungen im Fenster."""
    out = set()
    if e.get("off"):
        return out
    start, tz = e["start"]
    timed = isinstance(start, datetime)
    if e["end"] and isinstance(e["end"][0], datetime) == timed:
        span = (local(*e["end"]) - local(start, tz)) if timed else e["end"][0] - start
    else:
        span = e["dur"] if e["dur"] is not None else timedelta(0) if timed else timedelta(1)
    span = min(max(span, timedelta(0) if timed else timedelta(1)), timedelta(1000))
    early = after - timedelta(span.days + 2)
    first = local(start, tz)
    if e["rid"] or not (e["rule"] or e["extra"]):
        begins = [first]
    else:
        begins = {first} | {local(*x) for x in e["extra"] if isinstance(x[0], datetime) == timed}
        if e["rule"]:
            begins |= {local(t, tz) for t in repeat(e["rule"], start, tz, early, before + timedelta(1)) if whole(t) >= early}
        skip = {local(*x) for x in e["ex"]}
        begins = {b for b in begins if b not in skip and not (timed and b.date() in {x for x in skip if not isinstance(x, datetime)})
                  and (e["uid"], b) not in moved}
    for b in begins:
        if not early <= whole(b) <= before:
            continue
        end = b + span
        last = whole(end) - (timedelta(1) if (not timed or (end.time() == datetime.min.time() and end > b)) else timedelta(0))
        d = max(whole(b), after)
        while d <= min(last, before):
            out.add((d.isoformat(), b.strftime("%H:%M") if timed and d == whole(b) else "",
                     end.strftime("%H:%M") if timed and end > b and d == whole(end) else "", e["title"] or "Termin", d < last, d > whole(b)))
            d += timedelta(1)
    return out


# ---------- Holen ----------
def private(host):
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


async def is_private(host):
    if private(host):
        return True
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return any(private(f[4][0].split("%")[0]) for f in found)


def clean_url(url):
    url = str(url or "").strip()
    url = re.sub(r"^(webcals?|caldavs?):", lambda m: "http:" if m[1].lower() == "caldav" else "https:", url, flags=re.I)
    if not re.match(r"^[a-z]+://", url, re.I):
        url = "https://" + url
    try:
        p = urlsplit(url)
        ok = p.scheme.lower() in ("http", "https") and p.hostname and not p.username and (p.port or 1)
    except ValueError:
        ok = False
    if not ok or len(url) > 1000 or re.search(r"\s", url) or not re.search(r"[.:]|^localhost$", p.hostname):
        raise CalendarError("Das ist keine gültige Adresse")
    return url


def same_owner(a, b):
    """Gleicher Anbieter? iCloud verteilt Kalender auf andere Rechner derselben Domain."""
    a, b = urlsplit(a), urlsplit(b)
    if a.hostname == b.hostname:
        return a.scheme == b.scheme or b.scheme == "https"
    return b.scheme == "https" and not private(a.hostname) and a.hostname.split(".")[-2:] == b.hostname.split(".")[-2:]


async def fetch(session, method, url, auth=None, body=None, depth=None):
    """(Status, Inhalt, letzte Adresse). Weiterleitungen werden einzeln geprueft: nie ins Heimnetz, nie mit Passwort zu Fremden."""
    headers = {"User-Agent": "Arx", "Accept": "text/calendar, application/xml, text/xml, */*;q=0.5"}
    if body:
        headers |= {"Content-Type": "application/xml; charset=utf-8", "Depth": depth or "0"}
    origin = url
    for _ in range(6):
        if auth and urlsplit(url).scheme != "https" and not await is_private(urlsplit(url).hostname):
            raise CalendarError("Mit Passwort bitte nur Adressen mit https verwenden")
        try:
            async with session.request(method, url, data=body, allow_redirects=False,
                                       headers=headers | ({"Authorization": auth} if auth and same_owner(origin, url) else {}),
                                       timeout=aiohttp.ClientTimeout(total=60, connect=15)) as r:
                if r.status in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                    new = clean_url(urljoin(url, r.headers["Location"]))
                    if urlsplit(new).hostname != urlsplit(url).hostname and await is_private(urlsplit(new).hostname):
                        raise CalendarError("Der Kalender leitet ins Heimnetz weiter, das ist nicht erlaubt")
                    url = new
                    continue
                data = bytearray()
                async for chunk in r.content.iter_chunked(65536):
                    data += chunk
                    if len(data) > MAX_BYTES:
                        raise CalendarError("Der Kalender ist zu groß")
                return r.status, data.decode("utf-8-sig", "replace"), url
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            if isinstance(e, aiohttp.ClientSSLError):
                raise CalendarError("Die sichere Verbindung zum Kalender klappt nicht") from None
            raise CalendarError("Der Kalender ist nicht erreichbar") from None
    raise CalendarError("Der Kalender leitet zu oft weiter")


DAV, CD = "{DAV:}", "{urn:ietf:params:xml:ns:caldav}"
FIND = ('<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop>'
        '<d:resourcetype/><d:displayname/><d:current-user-principal/><c:calendar-home-set/><c:supported-calendar-component-set/></d:prop></d:propfind>')
QUERY = ('<?xml version="1.0" encoding="utf-8"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><c:calendar-data/></d:prop>'
         '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT"><c:time-range start="{}T000000Z" end="{}T000000Z"/>'
         '</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>')


def answers(text, base):
    if "<!DOCTYPE" in text[:2000] or "<!ENTITY" in text:
        raise CalendarError("Unerwartete Antwort des Kalenders")
    try:
        root = ElementTree.fromstring(text.encode())
    except ElementTree.ParseError:
        raise CalendarError("Unerwartete Antwort des Kalenders") from None
    for r in root.iter(DAV + "response"):
        href = (r.findtext(DAV + "href") or "").strip()
        yield urljoin(base, href), r


async def dav_calendars(session, url, auth):
    """Alle Kalender hinter einer CalDAV-Adresse: [(Adresse, Name)]. None: Dort ist kein CalDAV."""
    async def find(u, depth="0"):
        status, text, final = await fetch(session, "PROPFIND", u, auth, FIND, depth)
        if status in (401, 403):
            raise CalendarError("Benutzername oder Passwort stimmt nicht")
        return list(answers(text, final)) if status == 207 else None

    def is_calendar(r):
        kinds = [c.get("name") for c in r.iter(CD + "comp")]
        return r.find(f".//{DAV}resourcetype/{CD}calendar") is not None and (not kinds or "VEVENT" in kinds)

    seen, todo = set(), [url, urljoin(url, "/.well-known/caldav")]
    while todo and len(seen) < 6:
        u = todo.pop(0)
        if u in seen:
            continue
        seen.add(u)
        try:
            found = await find(u)
        except CalendarError:
            if not u.endswith("/.well-known/caldav"):
                raise
            continue
        for href, r in found or []:
            if is_calendar(r):
                return [(href, r.findtext(f".//{DAV}displayname") or "")]
            home = r.findtext(f".//{CD}calendar-home-set/{DAV}href")
            if home:
                home = urljoin(href, home.strip())
                if not same_owner(url, home):
                    raise CalendarError("Der Kalender verweist auf einen fremden Anbieter")
                return [(h, c.findtext(f".//{DAV}displayname") or "") for h, c in await find(home, "1") or [] if is_calendar(c)][:20]
            me = r.findtext(f".//{DAV}current-user-principal/{DAV}href")
            if me:
                me = urljoin(href, me.strip())
                if same_owner(url, me):
                    todo.insert(0, me)
    return None


async def load(session, sub, today):
    """Holt ein Abo: (Name, Eintraege). sub: {"url", "user", "password"}"""
    url, auth = sub["url"], None
    host = urlsplit(url).hostname
    if sub.get("user"):
        if re.search(r"(^|\.)google(usercontent)?\.com$", host):
            raise CalendarError("Google geht nur mit der „Privatadresse im iCal-Format“, ohne Benutzername und Passwort")
        auth = "Basic " + base64.b64encode(f"{sub['user']}:{sub.get('password') or ''}".encode()).decode()
        found = None if urlsplit(url).path.lower().endswith(".ics") else await dav_calendars(session, url, auth)
        if found is not None:
            if not found:
                raise CalendarError("Dort gibt es keinen Kalender")
            texts, title = [], ""
            q = QUERY.format((today - timedelta(2)).strftime("%Y%m%d"), (today + timedelta(DAYS + 2)).strftime("%Y%m%d"))
            for href, name in found:
                if not same_owner(url, href):
                    continue
                status, text, final = await fetch(session, "REPORT", href, auth, q, "1")
                if status != 207:
                    raise CalendarError(f"Der Kalender antwortet mit Fehler {status}")
                texts += [t.text for _, r in answers(text, final) for t in r.iter(CD + "calendar-data") if t.text]
                title = title or name
            if len(found) > 1:
                title = f"{title or host} und {len(found) - 1} weitere"
            entries = await asyncio.to_thread(lambda: expand_all(texts, today))
            return (title or host)[:60], entries
    status, text, _ = await fetch(session, "GET", url, auth)
    if status in (401, 403):
        raise CalendarError("Benutzername oder Passwort stimmt nicht" if auth else "Der Kalender verlangt eine Anmeldung")
    if status == 404:
        raise CalendarError("Unter dieser Adresse gibt es keinen Kalender")
    if status != 200:
        raise CalendarError(f"Der Kalender antwortet mit Fehler {status}")
    if "BEGIN:VCALENDAR" not in text[:5000].upper():
        raise CalendarError("Das ist kein Kalender-Link. Bei Google brauchst du die „Privatadresse im iCal-Format“"
                            if "google." in host else "Unter dieser Adresse ist kein Kalender")
    name, entries = await asyncio.to_thread(lambda: (read_events(text)[0], expand_all([text], today)))
    return (name or host)[:60], entries


def expand_all(texts, today):
    """Jede Datei fuer sich: Verschobene Termine stehen immer beim Original."""
    out = []
    for t in texts:
        out += expand(read_events(t)[1], today)
    return sorted(out, key=lambda e: (e["date"], e["from"], e["title"]))[:MAX_ENTRIES]


def clean_subs(items):
    """Abos aus Datei oder Backup; Ungueltiges faellt weg."""
    out = []
    for it in items if isinstance(items, list) else []:
        try:
            out.append({"id": re.sub(r"[^0-9a-f]", "", str(it["id"]))[:8] or f"{len(out)}", "name": str(it.get("name") or "")[:60],
                        "url": clean_url(it["url"]), "user": str(it.get("user") or "")[:200], "password": str(it.get("password") or "")[:200]})
        except (KeyError, TypeError, AttributeError, ValueError):
            pass
    return out[:MAX_CALENDARS]
