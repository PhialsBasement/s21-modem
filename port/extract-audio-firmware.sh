#!/bin/sh
# Copy the Samsung audio firmware the firmware-samsung-p3s package needs (ABOX DSP, VTS, amp
# tuning) out of the phone's own stock firmware. These files are proprietary and not in this
# repository; the Wi-Fi and Bluetooth firmware is downloaded by the package itself.
#
# Usage: extract-audio-firmware.sh <vendor.img | super.img | directory> <output dir>
#   vendor.img  the vendor partition image (ext4, raw or Android sparse)
#   super.img   the super partition from the stock AP tarball (raw or sparse); vendor is taken out of it
#   directory   a copy of the phone's /vendor/firmware
# Needs: debugfs (e2fsprogs); simg2img and lpunpack (android-tools) for sparse or super images.
set -eu
IN=${1:?vendor.img, super.img or a /vendor/firmware directory}
OUT=${2:?output directory}
HERE=$(cd "$(dirname "$0")" && pwd)
FILES=$(awk '/^_files_audio="/{f=1; next} f && /^"/{f=0} f' "$HERE/pmaports/firmware-samsung-p3s/APKBUILD")
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$OUT"

is_sparse() { [ "$(od -An -tx4 -N4 "$1" | tr -d ' ')" = "ed26ff3a" ]; }

if [ -d "$IN" ]; then
	for f in $FILES; do cp "$IN/$f" "$OUT/$f"; done
	echo "copied $(echo $FILES | wc -w) files from $IN"
	exit 0
fi

IMG=$IN
if is_sparse "$IMG"; then
	simg2img "$IMG" "$TMP/unsparse.img"
	IMG=$TMP/unsparse.img
fi
if ! debugfs -R "stat /firmware" "$IMG" 2>/dev/null | grep -q "^Inode"; then
	echo "no ext4 /firmware in $IN: treating it as super.img and unpacking vendor"
	lpunpack --partition=vendor "$IMG" "$TMP"
	IMG=$TMP/vendor.img
fi
for f in $FILES; do
	debugfs -R "dump /firmware/$f $OUT/$f" "$IMG" 2>/dev/null
	[ -s "$OUT/$f" ] || { echo "missing in vendor: /firmware/$f"; exit 1; }
done
echo "extracted $(echo $FILES | wc -w) files into $OUT"
