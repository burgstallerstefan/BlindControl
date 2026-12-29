#!/bin/bash
# Legt die Programme, die mit jedem Update auf beide Pis kommen, neben den Server: programme.sh Zielordner
set -euo pipefail
cd "$(dirname "$0")/files/usr/local/lib/blindcontrol"
mkdir -p "$1/programme"
cp repeater.py diagnose.py funk.py usb.py "$1/programme/"
