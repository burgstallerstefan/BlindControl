#!/bin/bash
# Baut das Update-Paket: out/blindcontrol-app.tar.gz und out/version.json
set -euo pipefail
cd "$(dirname "$0")/.."
V=$1; [[ $V =~ ^[0-9]+(\.[0-9]+){1,3}$ ]] || { echo "Ungueltige Version" >&2; exit 1; }
mkdir -p out; T=$(mktemp -d)
cp -r server "$T/"
image/programme.sh "$T"
find "$T" -name '*.pyc' -delete
echo "__version__ = \"$V\"" > "$T/server/blindcontrol/__init__.py"
tar -C "$T" --exclude=__pycache__ --owner=0 --group=0 -czf out/blindcontrol-app.tar.gz server programme
printf '{"version": "%s", "sha256": "%s"}\n' "$V" "$(sha256sum out/blindcontrol-app.tar.gz | cut -d' ' -f1)" > out/version.json
cat out/version.json
