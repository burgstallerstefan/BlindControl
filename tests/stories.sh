#!/bin/bash
# Startet Simulator und User Stories mit frischen Daten. Nicht gleichzeitig mit pytest (gleiche Adressen).
cd "$(dirname "$0")/.."; D=$(mktemp -d); OUT=${1:-$D}
BC_SIM=1 BC_PORT=8095 BC_DATA=$D PYTHONPATH=server python3 -m blindcontrol > "$OUT/stories.log" 2>&1 & P=$!
trap 'kill $P; wait $P 2>/dev/null; rm -rf "$D"' EXIT
sleep 2; timeout 300 node "${TEST:-tests/stories.js}" http://127.0.0.1:8095 "$OUT"; R=$?
if grep -n Traceback -A12 "$OUT/stories.log"; then R=1; fi
exit $R
