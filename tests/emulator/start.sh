#!/bin/bash
# start.sh NAME HEIMNETZ, z. B. start.sh a 192.168.8. Ohne HEIMNETZ wird NAME nur entfernt.
export MSYS_NO_PATHCONV=1
T=$1; N=$2; cd "$(dirname "$0")/../.." || exit 1; R=$(pwd -W 2>/dev/null || pwd)
docker rm -f $T-main $T-rep $T-welt >/dev/null 2>&1
[ -n "$N" ] || exit 0
docker build -q -t arx-emu tests/emulator >/dev/null || exit 1
pi() { docker run -d --privileged --network none --hostname $T-$1 --name $T-$1 -v "$R:/bc:ro" arx-emu bash /bc/tests/emulator/pi.sh $2 >/dev/null; }
pi main server; pi rep repeater
docker run -d -e N=$N --privileged --name $T-welt -v "$R:/bc:ro" arx-emu bash -c 'echo 02:00:00:00:00:71 > /tmp/mainmac; exec bash /bc/tests/emulator/welt.sh' >/dev/null
P() { docker inspect -f '{{.State.Pid}}' $T-$1; }
# LAN-Kabel, WLAN ins Heimnetz und Hotspot als virtuelle Leitungen
docker run --rm --privileged --pid=host --network none arx-emu sh -c "
ip link add eth0 netns $(P main) type veth peer name eth0 netns $(P rep)
ip link add funk0 address 02:00:00:00:00:71 netns $(P main) type veth peer name h-main netns $(P welt)
ip link add funk0 netns $(P rep) type veth peer name s-rep netns $(P welt)"
