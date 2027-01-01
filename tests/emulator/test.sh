#!/bin/bash
# test.sh NAME HEIMNETZ, z. B. test.sh a 192.168.8
export MSYS_NO_PATHCONV=1; T=$1; N=$2; U=http://$N.171
M() { docker exec $T-main "$@"; }; W() { docker exec $T-welt "$@"; }
H() { W ip netns exec handy curl -s -m 6 "$@"; }
S() { W ip netns exec wohnung curl -s -m 4 http://127.0.0.1:81/; }
post() { H -o /dev/null -w '%{http_code} ' -H 'Content-Type: application/json' -d "${2:-{\}}" $U/api/$1; }
net() { M bash -c 'ok=0; for i in 1 2 3 4 5; do curl -s -m 5 -o /dev/null https://example.com && ok=$((ok+1)); done; echo $ok/5'; }
echo "#### $T Heimnetz $N.x"
echo "Regel: $(M ip rule | grep -c 'lookup 200')  NAT: $(W nft list ruleset | grep -c masquerade)"
echo "Anzeige Netztrennung: $(H $U/api/state | grep -o '"apart": [^,}]*')"
echo "DNS: $(M resolvectl query -4 github.com 2>&1 | head -1)"
echo "DNS ueber Router $N.1: $(M sh -c "resolvectl dns funk0 $N.1; resolvectl flush-caches; resolvectl query -4 github.com 2>&1 | head -1"; M curl -s -m 6 -o /dev/null -w ' HTTPS %{http_code}' https://github.com)  Router sah: $(W grep -c 'github.com' /var/log/routerdns.log)"
echo "Gleichzeitig: alle zu + Internet"; post all/close; echo "Internet waehrend Fahrt: $(net)"; sleep 7; S; echo
echo "Alter Shelly im Heimnetz (.102) Fahrbefehle: $(W ip netns exec altshelly curl -s http://127.0.0.1:81/)"
echo "Handy: Rollo 102 auf 50"; post blinds/r102/position '{"pos":50}'; sleep 5; S; echo
echo "Main -> NAS: $(M curl -s -m 4 http://$N.160:8080/ || echo FEHLER)"
echo "-- WLAN weg"; W ip link set h-main down; sleep 2
M curl -s -m 5 -w ' Touchscreen auf: %{http_code}\n' -H 'Content-Type: application/json' -d '{}' http://127.0.0.1/api/all/open; echo "Internet: $(M curl -s -m 3 -o /dev/null https://example.com && echo ja || echo nein)"; sleep 8; S; echo
echo "-- WLAN wieder da"; W ip link set h-main up; for i in $(seq 40); do H -o /dev/null $U/api/ping && break; sleep 1; done; echo "Handy nach ${i}s: $(H -o /dev/null -w '%{http_code}' $U/api/ping)  Internet: $(net)  Regel: $(M ip rule | grep -c 'lookup 200')"
echo "-- Kabel weg"; docker exec $T-rep ip link set eth0 down; sleep 3; echo "Internet: $(net)  Handy: $(H -o /dev/null -w '%{http_code}' $U/api/ping)"
post all/close; sleep 3; echo "Falscher Shelly (.102 daheim) Fahrbefehle: $(W ip netns exec altshelly curl -s http://127.0.0.1:81/)"
echo "-- Kabel wieder da"; docker exec $T-rep ip link set eth0 up; for i in $(seq 30); do M ping -c1 -W1 192.168.10.3 >/dev/null 2>&1 && break; sleep 1; done; sleep 3; post all/close; sleep 9; S; echo " (nach ${i}s)"
echo "-- Gegenprobe ohne Trennung"; M ip rule del table 200 2>/dev/null; echo "Handy: $(H -o /dev/null -w '%{http_code}' $U/api/ping)"
