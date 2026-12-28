#!/bin/sh
# Nutzt beim ersten Start den ganzen Stick bzw. die ganze Karte.
part=$(findmnt -no SOURCE /) || exit 0
disk=/dev/$(lsblk -no PKNAME "$part")
num=$(cat "/sys/class/block/${part##*/}/partition")
growpart "$disk" "$num" || [ $? -eq 1 ] || exit 1
resize2fs "$part" && touch /var/lib/blindcontrol-grown
