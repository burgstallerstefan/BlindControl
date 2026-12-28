#!/usr/bin/python3
"""Zeigt beim Hochfahren das Logo direkt im Bildspeicher, lange bevor die Oberflaeche startet.

Das Logo gehoert zur App und kommt daher mit deren Updates: PNG mit 8 Bit je Farbe, ohne Interlacing,
am besten mit durchsichtigem Hintergrund, 880 Pixel breit (wird auf kleinen Bildschirmen halbiert).
"""
import os
import struct
import sys
import time
import zlib

import drehen

# Der Repeater merkt sich das Logo vom Main-Pi (anzeige.py), sonst gilt das mit der App gelieferte
LOGOS = ("/var/lib/blindcontrol-anzeige/logo.png", "/opt/blindcontrol/aktuell/server/web/logo.png")
FB = "/sys/class/graphics/fb0/"
BACK = (15, 23, 32)
ERRORS = (OSError, ValueError, TypeError, IndexError, struct.error, zlib.error)


def read_png(data):
    """(Breite, Hoehe, Zeilen mit fertigen Farben auf dem Hintergrund)"""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("kein PNG")
    pos, packed, head = 8, b"", None
    while pos < len(data):
        size, kind = struct.unpack(">I4s", data[pos:pos + 8])
        if kind == b"IHDR":
            head = struct.unpack(">IIBBBBB", data[pos + 8:pos + 8 + size])
        elif kind == b"IDAT":
            packed += data[pos + 8:pos + 8 + size]
        pos += size + 12
    w, h, depth, color, _, _, lace = head
    if depth != 8 or color not in (2, 6) or lace or w * h > 1_000_000:
        raise ValueError("PNG-Art nicht unterstuetzt")
    n = 4 if color == 6 else 3
    raw, step, prev, rows = zlib.decompress(packed), w * n + 1, bytearray(w * n), []
    for y in range(h):
        kind, line = raw[y * step], bytearray(raw[y * step + 1:(y + 1) * step])
        if kind:
            for i in range(len(line)):
                a, b, c = line[i - n] if i >= n else 0, prev[i], prev[i - n] if i >= n else 0
                if kind == 1:
                    p = a
                elif kind == 2:
                    p = b
                elif kind == 3:
                    p = (a + b) // 2
                else:
                    da, db, dc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                    p = a if da <= db and da <= dc else b if db <= dc else c
                line[i] = (line[i] + p) & 255
        prev = line
        rows.append([tuple(line[x:x + 3]) if n == 3 or line[x + 3] == 255 else BACK if not line[x + 3] else
                     tuple((v * line[x + 3] + g * (255 - line[x + 3])) // 255 for v, g in zip(line[x:x + 3], BACK))
                     for x in range(0, len(line), n)])
    return w, h, rows


def fit(w, h, rows, width):
    """Halbiert das Logo, bis es mit etwas Rand auf den Bildschirm passt."""
    while w > width * 0.93:
        w, h = w // 2, h // 2
        rows = [[tuple(sum(v) // 4 for v in zip(rows[2 * y][2 * x], rows[2 * y][2 * x + 1],
                                                rows[2 * y + 1][2 * x], rows[2 * y + 1][2 * x + 1]))
                 for x in range(w)] for y in range(h)]
    return w, h, rows


def turn(w, h, rows, angle):
    """Wie wl_output: dieselbe Drehung, die spaeter die Oberflaeche bekommt."""
    if angle == "90":
        return h, w, [[rows[x][w - 1 - y] for x in range(h)] for y in range(w)]
    if angle == "180":
        return w, h, [r[::-1] for r in rows[::-1]]
    if angle == "270":
        return h, w, [[rows[h - 1 - x][y] for x in range(h)] for y in range(w)]
    return w, h, rows


def paint(image, width, height, bits, stride):
    """Fertiger Bildspeicher mit dem Logo in der Mitte."""
    if bits == 16:
        def pack(c):
            return struct.pack("<H", c[0] >> 3 << 11 | c[1] >> 2 << 5 | c[2] >> 3)
    elif bits == 32:
        def pack(c):
            return bytes((c[2], c[1], c[0], 255))
    else:
        raise ValueError(f"{bits} Bit je Pixel")
    w, h, rows = image
    size, cache = bits // 8, {}
    empty = (pack(BACK) * width).ljust(stride, b"\0")
    if w > width or h > height:
        raise ValueError("Logo groesser als der Bildschirm")
    left, top = (width - w) // 2 * size, (height - h) // 2
    out = [empty] * height
    for y, row in enumerate(rows):
        line = b"".join([cache.get(c) or cache.setdefault(c, pack(c)) for c in row])
        out[top + y] = empty[:left] + line + empty[left + len(line):]
    return b"".join(out)


def number(name):
    with open(FB + name, encoding="ascii") as f:
        return [int(v) for v in f.read().replace(",", " ").split()]


def main():
    for _ in range(100):  # der Bildschirm meldet sich erst nach dem Grafiktreiber
        if os.path.exists(FB + "stride") and os.path.exists("/dev/fb0"):
            break
        time.sleep(0.1)
    width, height = number("virtual_size")
    for path in LOGOS:
        try:
            with open(path, "rb") as f:
                image = fit(*read_png(f.read(2**21)), height if drehen.angle() in ("90", "270") else width)
            image = turn(*image, drehen.angle())
            data = paint(image, width, height, number("bits_per_pixel")[0], number("stride")[0])
        except ERRORS as e:
            print(f"{path}: {e}", file=sys.stderr)
            continue
        with open("/dev/fb0", "wb") as f:
            f.write(data)
        return


if __name__ == "__main__":
    try:
        main()
    except ERRORS as e:
        print(f"Kein Logo: {e}", file=sys.stderr)  # darf den Start nie aufhalten
