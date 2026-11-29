#!/bin/bash
# Fetch the operating-system packages an ordinary update should carry (docs/32-updates.md, "Operating-system
# packages and one-off steps").
#
#   sudo ./device/os-packages.sh [--https-sources] IMAGE OUT [upgrade | PACKAGE...]
#
# IMAGE is the card image the devices were made from (device/build-image.sh or tvbox/build-image.sh, .img or
# .img.xz). Its system is opened read-only, with every change kept in memory, its package lists are
# refreshed from its own sources, and then, without installing anything, apt downloads either every pending
# upgrade ("upgrade", the default: the operating system's security and stable fixes, the kernel among them)
# or the packages named and what they need. The .deb files land in OUT, ready for
#   python3 device/release.py build ... --os-packages OUT
# A device installs only those newer than its own, and keeps a copy of its system first: it goes back to it
# if the changed system does not start.
#
# --https-sources fetches over https (for proxies that refuse plain http), as build-image.sh can; the image's
# own sources stay as they are.
#
# Runs on a Linux PC as root, with xz, sfdisk, losetup and ARM64 emulation on a PC that is not 64-bit ARM
# (qemu-user-static with binfmt registered), as the image builds need.
set -euo pipefail

HTTPS_SOURCES=0
if [ "${1:-}" = --https-sources ]; then HTTPS_SOURCES=1; shift; fi
IMG="${1:?usage: os-packages.sh IMAGE OUT [upgrade | PACKAGE...]}"
OUT="${2:?usage: os-packages.sh IMAGE OUT [upgrade | PACKAGE...]}"
shift 2
WANT=("$@")
[ ${#WANT[@]} -gt 0 ] || WANT=(upgrade)
[ "$(id -u)" -eq 0 ] || { echo "run this with sudo" >&2; exit 1; }
if [ "$(uname -m)" != "aarch64" ] && [ ! -e /proc/sys/fs/binfmt_misc/qemu-aarch64 ]; then
    echo "ARM64 emulation is not registered (install qemu-user-static)" >&2
    exit 1
fi
for name in "${WANT[@]}"; do
    case "$name" in
        upgrade|[a-z0-9]*) ;;
        *) echo "not a package name: $name" >&2; exit 2 ;;
    esac
done

WORK="$(mktemp -d)"
ROOT="$WORK/root"
LOOP=""
cleanup() {
    set +e
    for m in dev/pts dev sys proc; do mountpoint -q "$ROOT/$m" && umount -l "$ROOT/$m"; done
    mountpoint -q "$ROOT" && umount "$ROOT"
    mountpoint -q "$WORK/changes" && umount "$WORK/changes"
    mountpoint -q "$WORK/image" && umount "$WORK/image"
    [ -n "$LOOP" ] && losetup -d "$LOOP"
    rm -rf "$WORK"
}
trap cleanup EXIT

RAW="$IMG"
case "$IMG" in
    *.xz) RAW="$WORK/image.img"; xz -dc "$IMG" > "$RAW" ;;
esac
read -r START SIZE < <(sfdisk -J "$RAW" | python3 -c "import json,sys; p=json.load(sys.stdin)['partitiontable']['partitions'][1]; print(p['start']*512, p['size']*512)")
LOOP="$(losetup -r -f --show -o "$START" --sizelimit "$SIZE" "$RAW")"
mkdir -p "$WORK/image" "$WORK/changes" "$ROOT"
mount -o ro "$LOOP" "$WORK/image"
# The image's system with every change kept in memory: the image itself is never written.
mount -t tmpfs -o size=6G tmpfs "$WORK/changes"
mkdir -p "$WORK/changes/upper" "$WORK/changes/work"
mount -t overlay overlay -o "lowerdir=$WORK/image,upperdir=$WORK/changes/upper,workdir=$WORK/changes/work" "$ROOT"
mount -t proc proc "$ROOT/proc"
mount -t sysfs sys "$ROOT/sys"
mount --bind /dev "$ROOT/dev"
mount --bind /dev/pts "$ROOT/dev/pts"
rm -f "$ROOT/etc/resolv.conf"
cp /etc/resolv.conf "$ROOT/etc/resolv.conf"
if [ "$HTTPS_SOURCES" = 1 ]; then
    find "$ROOT/etc/apt" -maxdepth 2 \( -name '*.list' -o -name '*.sources' \) -exec sed -i 's#http://#https://#g' {} +
fi

inside() {
    chroot "$ROOT" env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 DEBIAN_FRONTEND=noninteractive \
        http_proxy="${http_proxy:-${HTTP_PROXY:-}}" https_proxy="${https_proxy:-${HTTPS_PROXY:-}}" "$@"
}
echo "== The image's package lists, from its own sources"
if inside apt-get update -q 2>&1 | tee "$WORK/update.log" | grep -E '^(W|E): (Failed to fetch|Some index files failed)'; then
    echo "the image's package sources could not all be reached (above): nothing fetched" >&2
    exit 1
fi
rm -f "$ROOT"/var/cache/apt/archives/*.deb
if [ "${WANT[*]}" = upgrade ]; then
    echo "== Every pending upgrade"
    inside apt-get -y -q --download-only dist-upgrade
else
    echo "== ${WANT[*]}, and what they need"
    inside apt-get -y -q --download-only --no-install-recommends install "${WANT[@]}"
fi
mkdir -p "$OUT"
count=0
for deb in "$ROOT"/var/cache/apt/archives/*.deb; do
    [ -e "$deb" ] || continue
    cp "$deb" "$OUT/"
    count=$((count + 1))
done
if [ "$count" = 0 ]; then
    echo "Nothing to fetch: the image is up to date with its sources (no packages for the update)."
    exit 3
fi
echo "== $count packages in $OUT ($(du -sh "$OUT" | cut -f1)); give them to: release.py build --os-packages $OUT"
