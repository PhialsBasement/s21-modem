#!/bin/sh
# Turn a `pmbootstrap export` into the three files flashed by PIT partition name.
# Never touches the device: it only prepares files and prints how to flash them.
#   BOOT, VENDOR_BOOT: padded with zeros to the full 64 MiB partition (the port zeroes these
#     partitions before writing; padding does the same in one Odin write)
#   USERDATA: the raw postmarketOS disk image as an Android sparse image (the stock format)
# Usage: stage-flash.sh <export dir> <output dir>
# Needs: img2simg (android-tools).
set -eu
EXP=${1:?export dir}
OUT=${2:?output dir}
PART_BYTES=$((16384 * 4096))    # BOOT / VENDOR_BOOT: 16384 blocks x 4 KiB (P3S_EUR_OPENX.pit)

mkdir -p "$OUT"
for img in boot.img vendor_boot.img; do
	src=$EXP/$img
	[ -f "$src" ] || { echo "missing $src"; exit 1; }
	size=$(stat -L -c%s "$src")
	[ "$size" -le "$PART_BYTES" ] || { echo "$img is $size bytes, larger than the 64 MiB partition"; exit 1; }
	cp -L "$src" "$OUT/$img"
	truncate -s "$PART_BYTES" "$OUT/$img"
done

rootfs=$EXP/samsung-p3s.img
[ -e "$rootfs" ] || { echo "missing $rootfs"; exit 1; }
img2simg "$(readlink -f "$rootfs")" "$OUT/userdata.img" 4096

(cd "$OUT" && sha256sum boot.img vendor_boot.img userdata.img > SHA256SUMS)
cat "$OUT/SHA256SUMS"
cat <<EOF

Flash in download mode with an Odin-protocol flasher, by partition name:
  BOOT        $OUT/boot.img
  VENDOR_BOOT $OUT/vendor_boot.img
  USERDATA    $OUT/userdata.img
(flashing USERDATA erases the phone's data; see port/README.md)
EOF
