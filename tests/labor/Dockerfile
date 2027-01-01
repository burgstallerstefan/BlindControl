FROM debian:trixie
RUN apt-get update -q && DEBIAN_FRONTEND=noninteractive apt-get install -yq --no-install-recommends qemu-system-arm qemu-utils qemu-efi-aarch64 xz-utils mtools fdisk device-tree-compiler e2fsprogs python3 python3-aiohttp python3-pil python3-cryptography dnsmasq-base nftables iputils-ping novnc websockify iproute2 curl socat procps ca-certificates initramfs-tools-core cpio zstd
