"""konsole.py main|repeater BEFEHL [Sekunden]: Befehl als root im nachgestellten Pi ausfuehren"""
import socket
import sys
import time

s = socket.socket(socket.AF_UNIX)
s.connect(f"/v/{sys.argv[1]}/sh")
s.settimeout(1)
s.sendall(f"PS1=; export PAGER=cat; echo AN''FANG; {sys.argv[2]}; echo EN''DE\n".encode())
out, end = b"", time.time() + float(sys.argv[3] if len(sys.argv) > 3 else 30)
while time.time() < end and b"ENDE" not in out:
    try:
        out += s.recv(65536)
    except socket.timeout:
        pass
print(out.decode(errors="replace").replace("\r", "").split("ANFANG")[-1].split("ENDE")[0].strip())
