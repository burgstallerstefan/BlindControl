#!/bin/bash
# Baut out/blindcontrol-installer.img.xz fuer Raspberry Pi 3B/3B+/4 (64 Bit).
# Der Stick installiert auf die SD-Karte, dort heissen die Partitionen bc-root und BCBOOT.
# Benoetigt root auf Debian/Ubuntu mit: mmdebstrap arch-test qemu-user-static ubuntu-keyring dosfstools e2fsprogs fdisk mtools xz-utils
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=$PWD/out
MIRROR=${MIRROR:-http://ports.ubuntu.com/ubuntu-ports}
mkdir -p "$OUT"
# REUSE=out/work.XXXXXX ueberspringt die langsame Paketinstallation (fuer die Entwicklung)
if [ -n "${REUSE:-}" ]; then WORK=$(realpath "$REUSE"); else WORK=$(mktemp -d "$OUT/work.XXXXXX"); fi
ROOT=$WORK/root; BOOT=$WORK/boot
mkdir -p "$BOOT"
for tool in mmdebstrap arch-test sfdisk mcopy mkfs.vfat mkfs.ext4 xz; do
  command -v $tool >/dev/null || { echo "$tool fehlt" >&2; exit 1; }
done

if [ "$(uname -m)" != aarch64 ] && [ ! -e /proc/sys/fs/binfmt_misc/qemu-aarch64 ]; then
  mountpoint -q /proc/sys/fs/binfmt_misc || mount -t binfmt_misc binfmt_misc /proc/sys/fs/binfmt_misc
  printf '%s' ':qemu-aarch64:M::\x7fELF\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\xb7\x00:\xff\xff\xff\xff\xff\xff\xff\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff:/usr/bin/qemu-aarch64-static:F' > /proc/sys/fs/binfmt_misc/register
fi

if [ -z "${REUSE:-}" ]; then
# Das Metapaket linux-image-raspi zoege ueber 500 MB fremde Firmware nach, daher der konkrete Kernel
KERNEL=$(curl -fsS "$MIRROR/dists/noble-updates/main/binary-arm64/Packages.gz" | zcat |
  sed -n 's/^Package: \(linux-image-6\.8\.0-[0-9]*-raspi\)$/\1/p' | sort -V | tail -1)
echo "== Kernel: $KERNEL"

PKGS=(
  systemd-sysv systemd-timesyncd systemd-resolved udev dbus libpam-systemd polkitd kmod tzdata hostname
  "$KERNEL" linux-firmware-raspi linux-firmware-broadcom-wireless
  linux-firmware-realtek linux-firmware-mediatek linux-firmware-misc ca-certificates
  initramfs-tools zstd e2fsprogs dosfstools cloud-guest-utils fdisk kbd
  network-manager wpasupplicant dnsmasq-base iw wireless-regdb iproute2 iputils-ping nftables
  avahi-daemon libnss-mdns openssh-server sudo nano python3 python3-aiohttp
  cage python3-gi gir1.2-webkit2-4.1 libgl1-mesa-dri libegl1 libgles2 fonts-inter
)
echo "== Grundsystem"
mmdebstrap --mode=root --arch=arm64 --variant=minbase --include="${PKGS[*]}" \
  --aptopt='Apt::Install-Recommends "false"' \
  --dpkgopt='path-exclude=/usr/share/man/*' --dpkgopt='path-exclude=/usr/share/locale/*' \
  --dpkgopt='path-exclude=/usr/share/doc/*' --dpkgopt='path-include=/usr/share/doc/*/copyright' \
  --keyring=/usr/share/keyrings/ubuntu-archive-keyring.gpg \
  noble "$ROOT" \
  "deb $MIRROR noble main universe restricted" \
  "deb $MIRROR noble-updates main universe restricted" \
  "deb $MIRROR noble-security main universe restricted"
fi

echo "== BlindControl"
cp -r --no-preserve=ownership image/files/. "$ROOT/"
rm -f "$ROOT"/etc/systemd/network/{10-bc-hotspot,11-bc-internet}.link   # Reste bei REUSE
mkdir -p "$ROOT/opt/blindcontrol/a" "$ROOT/boot/firmware"
ln -sfn a "$ROOT/opt/blindcontrol/aktuell"
tar -c --exclude=__pycache__ --owner=0 --group=0 server | tar -x -C "$ROOT/opt/blindcontrol/a"
image/programme.sh "$ROOT/opt/blindcontrol/a"
[ -z "${VERSION:-}" ] || echo "__version__ = \"$VERSION\"" > "$ROOT/opt/blindcontrol/a/server/blindcontrol/__init__.py"
cat > "$ROOT/etc/fstab" <<'F'
LABEL=bc-stick / ext4 defaults,noatime 0 1
LABEL=BCSTICK /boot/firmware vfat defaults,noatime,umask=0077,x-systemd.device-timeout=180 0 2
tmpfs /tmp tmpfs nosuid,nodev,size=128M 0 0
F
printf '127.0.0.1 localhost\n127.0.1.1 arx-home\n::1 localhost\n' > "$ROOT/etc/hosts"
echo arx-home > "$ROOT/etc/hostname"
ln -sf /usr/share/zoneinfo/Europe/Vienna "$ROOT/etc/localtime"; echo Europe/Vienna > "$ROOT/etc/timezone"
echo 'LANG=C.UTF-8' > "$ROOT/etc/default/locale"
echo 'FSTYPE=ext4' > "$ROOT/etc/initramfs-tools/conf.d/blindcontrol"   # Dateisystempruefung in die initrd
mount --bind "$BOOT" "$ROOT/boot/firmware"
mount -t proc proc "$ROOT/proc"
trap 'umount "$ROOT/proc" "$ROOT/boot/firmware" 2>/dev/null || true' EXIT
chroot "$ROOT" /bin/sh -eu <<'C'
id blindcontrol >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin -d /var/lib/blindcontrol blindcontrol
id anzeige >/dev/null 2>&1 || useradd -m -s /usr/sbin/nologin -G video,render,input anzeige
id pi >/dev/null 2>&1 || useradd -m -s /bin/bash -G sudo pi
python3 -m compileall -q /opt/blindcontrol/a/server
systemctl enable bc-setup bc-funk bc-grow blindcontrol bc-anzeige bc-repeater bc-installer bc-logo bc-usb.path NetworkManager avahi-daemon systemd-timesyncd bc-update.timer
systemctl disable ssh.service ssh.socket
systemctl mask getty@tty1.service NetworkManager-wait-online.service systemd-networkd.service systemd-networkd.socket \
  systemd-networkd-wait-online.service apt-daily.timer apt-daily-upgrade.timer motd-news.timer
v=$(ls /lib/modules | sort -V | tail -1)
rm -f "/boot/initrd.img-$v"
update-initramfs -c -k "$v"
/etc/kernel/postinst.d/zz-blindcontrol "$v"
C
umount "$ROOT/proc" "$ROOT/boot/firmware"
rm -f "$ROOT"/etc/ssh/ssh_host_*      # jeder Pi erzeugt eigene Schluessel
ln -sf ../run/systemd/resolve/stub-resolv.conf "$ROOT/etc/resolv.conf"
echo uninitialized > "$ROOT/etc/machine-id"
cp image/boot/config.txt image/boot/cmdline.txt "$BOOT/"
cp image/boot/overlays/arx-*.dtbo "$BOOT/overlays/"

echo "== Images"
BOOT_MB=256
ROOT_MB=$(( $(du -sm --apparent-size "$ROOT" | cut -f1) * 115 / 100 + 250 ))
rm -f "$WORK/root.ext4"; truncate -s ${ROOT_MB}M "$WORK/root.ext4"
# Kernel und initrd liegen schon auf der Startpartition, nur von dort wird gestartet: nicht doppelt ins Image
v=$(ls "$ROOT/lib/modules" | sort -V | tail -1); mkdir -p "$WORK/doppelt"
mv "$ROOT/boot/vmlinuz-$v" "$ROOT/boot/initrd.img-$v" "$WORK/doppelt/"
R=0; mkfs.ext4 -q -L bc-stick -m 1 -d "$ROOT" "$WORK/root.ext4" || R=$?
mv "$WORK/doppelt"/* "$ROOT/boot/"; [ $R = 0 ]   # REUSE braucht sie wieder
IMG=$OUT/blindcontrol-installer.img
rm -f "$IMG" "$IMG.xz"; truncate -s $((BOOT_MB + ROOT_MB + 8))M "$IMG"
printf 'label: dos\nstart=4MiB, size=%sMiB, type=c, bootable\nstart=%sMiB, size=%sMiB, type=83\n' \
  $BOOT_MB $((BOOT_MB + 4)) $ROOT_MB | sfdisk -q "$IMG"
# Bisheriges Hotspot-Passwort optional ueber die Umgebung, nie im Repo
PW=${HOTSPOT_PASSWORT:-} python3 -c 'import os,sys
sys.stdout.write(sys.stdin.read().replace("@PASSWORT@", os.environ["PW"]).replace("\n", "\r\n"))' \
  < image/boot/blindcontrol.txt > "$BOOT/blindcontrol.txt"
# Eigenes Backup zum Auswaehlen im Installer: BACKUP=/pfad/backup.zip (nur fuer private Images)
rm -rf "$BOOT/fotos" "$BOOT/backup.zip"; [ -z "${BACKUP:-}" ] || cp "$BACKUP" "$BOOT/backup.zip"
FAT=$WORK/boot.vfat
rm -f "$FAT"; truncate -s ${BOOT_MB}M "$FAT"
mkfs.vfat -F 32 -n BCSTICK "$FAT" >/dev/null
mcopy -s -i "$FAT" "$BOOT"/* ::/
dd if="$FAT" of="$IMG" bs=1M seek=4 conv=notrunc,sparse status=none
dd if="$WORK/root.ext4" of="$IMG" bs=1M seek=$((BOOT_MB + 4)) conv=notrunc,sparse status=none
if [ "${COMPRESS:-1}" = 1 ]; then
  xz -T0 -6 -k "$IMG"
  (cd "$OUT" && sha256sum ./*.img.xz > SHA256SUMS)
fi
echo "Arbeitsverzeichnis (kann geloescht werden): $WORK"
ls -lh "$OUT"
