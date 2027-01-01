#!/bin/bash
# Heimnetz $N.x (Router .1, NAS .160, Handy .50, fremder Shelly .102) und getrennt davon vier Shellys am Hotspot
until [ -e /sys/class/net/h-main ] && [ -e /sys/class/net/s-rep ]; do sleep .2; done
sysctl -qw net.ipv4.ip_forward=1
ip link add br0 type bridge; ip link set br0 up; ip addr add $N.1/24 dev br0; ip link set h-main master br0 up
nft -f - <<'N'
table ip r {
 chain p {
  type nat hook postrouting priority 100; policy accept;
  oifname "eth0" masquerade
 }
}
N
dnsmasq -k --pid-file= --no-resolv --server=1.1.1.1 --no-hosts --bind-interfaces --listen-address=$N.1 --except-interface=lo --log-queries --log-facility=/var/log/routerdns.log &
for x in nas:160 handy:50 altshelly:102; do n=${x%:*}; ip netns add $n; ip link add v-$n type veth peer name eth0 netns $n; ip link set v-$n master br0 up
 ip -n $n link set lo up; ip -n $n link set eth0 up; ip -n $n addr add $N.${x#*:}/24 dev eth0; ip -n $n route add default via $N.1; done
ip netns add wohnung; ip link set s-rep netns wohnung; ip -n wohnung link set lo up; ip -n wohnung link set s-rep up
for i in 2 3 4 102; do ip -n wohnung addr add 192.168.8.$i/24 dev s-rep; done
M=$(cat /tmp/mainmac)
dnsmasq -k --pid-file= --port=0 --interface=br0 --bind-interfaces --dhcp-range=$N.100,$N.199,1h --dhcp-host=$M,$N.171 --dhcp-option=3,$N.1 --dhcp-option=6,$N.160,8.8.8.8 --log-dhcp > /var/log/dhcp.log 2>&1 &
ip netns exec nas dnsmasq -k --pid-file= --no-resolv --server=1.1.1.1 --log-queries --log-facility=/var/log/nasdns.log &
mkdir -p /nas; echo NAS-OK > /nas/index.html; (cd /nas; ip netns exec nas python3 -m http.server 8080 --bind $N.160 >/dev/null 2>&1 &)
ip netns exec altshelly python3 /bc/tests/emulator/welt.py $N.102 > /var/log/alt.log 2>&1 &
ip netns exec wohnung python3 /bc/tests/emulator/welt.py 192.168.8.2 192.168.8.3 192.168.8.4 192.168.8.102 > /var/log/shelly.log 2>&1 &
wait
