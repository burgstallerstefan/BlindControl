"""Laeuft nur im nachgestellten Pi: stellt Anfragen wie die App am eigenen Touchscreen."""
import glob
import json
import os
import threading
import time
import urllib.error
import urllib.request

def ask(method, path, body):
    data = None if body is None and method == "GET" else json.dumps(body or {}).encode()
    req = urllib.request.Request("http://127.0.0.1" + path, data, {"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=50) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except OSError as e:
        return 0, repr(e)


port = None
while port is None:
    for p in glob.glob("/sys/class/virtio-ports/*/name"):
        if open(p).read().strip() == "arx.touch":
            port = os.open("/dev/" + p.split("/")[-2], os.O_RDWR)
    time.sleep(.3)
buf = b""
while True:
    got = os.read(port, 65536)
    if not got:
        time.sleep(.2)
        continue
    buf += got
    while b"\n" in buf:
        line, buf = buf.split(b"\n", 1)
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d["method"] == "MANY":
            for method, path, at in d["body"]:
                threading.Timer(at, ask, (method, "/api/" + path, None)).start()
            code, text = 200, "{}"
        else:
            code, text = ask(d["method"], d["path"], d.get("body"))
        out = b"\n" + json.dumps({"id": d["id"], "code": code, "text": text}).encode() + b"\n"
        while out:
            out = out[os.write(port, out):]
