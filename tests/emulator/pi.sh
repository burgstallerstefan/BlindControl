#!/bin/bash
# Startet einen nachgestellten Pi: pi.sh server|repeater
R=$1
mount -o remount,ro /sys
for f in /etc/resolv.conf /etc/hosts /etc/hostname; do umount $f 2>/dev/null; done
sysctl -qw net.ipv4.conf.all.rp_filter=2 net.ipv4.conf.default.rp_filter=2
for i in eth0 funk0; do until [ -e /proc/sys/net/ipv4/conf/$i ]; do sleep .2; done; sysctl -qw net.ipv4.conf.$i.rp_filter=2; done
mkdir -p /boot/firmware /opt/blindcontrol/aktuell /run/dbus /run/systemd/resolve /var/lib/blindcontrol
cp -r /bc/server /opt/blindcontrol/aktuell/; cp -r /bc/image/files/usr/local/lib/blindcontrol /opt/blindcontrol/aktuell/programme
# Ohne echtes WLAN gibt es kein Passwort; sonst startete der Hotspot alle 15 Sekunden neu
sed -i "s/if code == 0 and active.rstrip/if code == 0 and active.strip() and active.rstrip/" /opt/blindcontrol/aktuell/programme/repeater.py
cp /bc/image/files/etc/NetworkManager/conf.d/*.conf /etc/NetworkManager/conf.d/
grep -v '^hotspot_passwort' /bc/image/boot/blindcontrol.txt | sed "s/^rolle=.*/rolle=$R/" > /boot/firmware/blindcontrol.txt
ln -sf ../run/systemd/resolve/stub-resolv.conf /etc/resolv.conf
python3 /opt/blindcontrol/aktuell/programme/setup.py 2>&1 | head -5
C=/etc/NetworkManager/system-connections
# Nur im Emulator: funk0 ist hier auch "ethernet", daher das Kabelprofil festnageln
sed -i 's/^type=ethernet/type=ethernet\ninterface-name=eth0/' $C/blindcontrol-lan.nmconnection
if [ $R = server ]; then
cat > $C/blindcontrol-internet.nmconnection <<'N'
[connection]
id=blindcontrol-internet
uuid=5f0c1a52-6a0e-4d0b-9f0e-2b1c00000003
type=ethernet
interface-name=funk0
autoconnect-retries=0

[ipv4]
method=auto
route-metric=600

[ipv6]
method=auto
route-metric=600
N
python3 - <<'P'
import sys,json; sys.path.insert(0,'/bc/server')
from blindcontrol.store import new_blind
json.dump({"version":2,"blinds":[{**new_blind(f"Rollo {i}",f"192.168.8.{i}",8,7,f"A0A3B3C4D5{i:02X}"),"id":f"r{i}"} for i in (2,3,4,102)],"schedules":[],"settings":{}},open('/var/lib/blindcontrol/blindcontrol.json','w'))
P
else
cat > $C/blindcontrol-hotspot.nmconnection <<'N'
[connection]
id=blindcontrol-hotspot
uuid=5f0c1a52-6a0e-4d0b-9f0e-2b1c00000002
type=ethernet
interface-name=funk0
autoconnect-retries=0

[ipv4]
method=shared
address1=192.168.8.1/24

[ipv6]
method=disabled
N
fi
chmod 600 $C/*
cp /bc/image/files/etc/polkit-1/rules.d/*.rules /etc/polkit-1/rules.d/
id blindcontrol >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin -d /var/lib/blindcontrol blindcontrol
chown -R blindcontrol /var/lib/blindcontrol
dbus-uuidgen --ensure; dbus-daemon --system --fork
install -d -o systemd-resolve -g systemd-resolve /run/systemd/resolve
/usr/lib/systemd/systemd-resolved > /var/log/resolved.log 2>&1 &
/usr/lib/polkit-1/polkitd --no-debug > /var/log/polkit.log 2>&1 &
sleep 1; NetworkManager --debug > /var/log/nm.log 2>&1 &
sleep 2
ip -ts monitor link address route rule > /var/log/ip.log 2>&1 &
set -a; . /run/blindcontrol/env; set +a
export PYTHONUNBUFFERED=1 PYTHONPATH=/opt/blindcontrol/aktuell/server
cd /opt/blindcontrol/aktuell
while :; do
 if [ $R = server ]; then setpriv --reuid blindcontrol --regid blindcontrol --init-groups --ambient-caps +net_bind_service --inh-caps +net_bind_service python3 -m blindcontrol; else python3 programme/repeater.py; fi >> /var/log/app.log 2>&1
 sleep 3
done
