#!/bin/sh
# Build the complete postmarketOS image for the Galaxy S21 Ultra (SM-G998B, p3s) from this
# repository: kernel, firmware, device package, s21-modem and Plasma Mobile, then stage the
# three files to flash (BOOT, VENDOR_BOOT, USERDATA).
#
# Usage: port/build.sh --firmware <vendor.img | super.img | /vendor/firmware dir> [options]
#   --firmware PATH   the phone's own stock firmware, for the proprietary audio blobs
#   --work DIR        pmbootstrap work directory (default: port/work; needs ~25 GB)
#   --password PW     password of the phone's user "user" (default: asked for)
#   --out DIR         where the flashable files go (default: port/out)
# Needs: git, python3, sudo (pmbootstrap builds in chroots), e2fsprogs, android-tools.
set -eu

# Pinned versions this image was built and tested with
PMBOOTSTRAP_URL=https://gitlab.postmarketos.org/postmarketOS/pmbootstrap.git
PMBOOTSTRAP_COMMIT=50ced16d4766c4c5c4f7bfdd48076ad36d67bbfd
# pmbootstrap only accepts pmaports cloned from this exact URL
PMAPORTS_URL=https://gitlab.nura.eco/nura/pmaports.git
PMAPORTS_COMMIT=d05264c4d6b85d8a1bdb2760ad7d426c7285a8ce
PACKAGES="linux-samsung-p3s firmware-samsung-p3s device-samsung-p3s s21-modem p3s-ui-plasma"

PORT=$(cd "$(dirname "$0")" && pwd)
REPO=$(dirname "$PORT")
WORK=$PORT/work
OUT=$PORT/out
FIRMWARE=
PASSWORD=
while [ $# -gt 0 ]; do
	case "$1" in
	--firmware) FIRMWARE=$2; shift 2 ;;
	--work) WORK=$2; shift 2 ;;
	--password) PASSWORD=$2; shift 2 ;;
	--out) OUT=$2; shift 2 ;;
	*) echo "unknown option: $1"; exit 1 ;;
	esac
done
[ -n "$FIRMWARE" ] || { echo "--firmware is required (the phone's vendor.img, super.img or /vendor/firmware)"; exit 1; }
if [ -z "$PASSWORD" ]; then
	printf "password for the phone's user: "; stty -echo; read -r PASSWORD; stty echo; echo
fi
[ -n "$PASSWORD" ] || { echo "empty password"; exit 1; }

checkout() {   # checkout <url> <commit> <dir>
	[ -d "$3/.git" ] || git clone -q "$1" "$3"
	git -C "$3" fetch -q origin
	git -C "$3" checkout -q "$2"
}

mkdir -p "$WORK"
WORK=$(cd "$WORK" && pwd)
echo "== pmbootstrap $PMBOOTSTRAP_COMMIT and pmaports $PMAPORTS_COMMIT"
checkout "$PMBOOTSTRAP_URL" "$PMBOOTSTRAP_COMMIT" "$WORK/pmbootstrap"
checkout "$PMAPORTS_URL" "$PMAPORTS_COMMIT" "$WORK/pmaports"

echo "== this port's packages"
DEST=$WORK/pmaports/device/downstream
for p in $PACKAGES; do
	rm -rf "${DEST:?}/$p"
	cp -r "$PORT/pmaports/$p" "$DEST/$p"
done
git -C "$REPO" archive --prefix=s21-modem/ -o "$DEST/s21-modem/s21-modem-src.tar.gz" HEAD
if [ -n "$(git -C "$REPO" status --porcelain -- src dist Makefile)" ]; then
	echo "note: s21-modem is packed from the last commit; uncommitted changes are not included"
fi
sh "$PORT/extract-audio-firmware.sh" "$FIRMWARE" "$DEST/firmware-samsung-p3s"

echo "== pmbootstrap configuration"
PMB="python3 $WORK/pmbootstrap/pmbootstrap.py -c $WORK/pmbootstrap.cfg"
cat > "$WORK/pmbootstrap.cfg" <<CFG
[pmbootstrap]
aports = $WORK/pmaports
work = $WORK/pmb
device = samsung-p3s
ui = console
user = user
hostname = s21
extra_packages = python3,iproute2
service_manager = openrc
is_default_channel = True
CFG
mkdir -p "$WORK/pmb"
# what 'pmbootstrap init' writes into a new work folder
[ -f "$WORK/pmb/version" ] || (cd "$WORK/pmbootstrap" && python3 -c \
	"import pmb.config; print(pmb.config.work_version)") > "$WORK/pmb/version"

echo "== checksums (the audio firmware is the phone's own, so its sums are taken now)"
$PMB -y checksum firmware-samsung-p3s s21-modem

echo "== build"
# The kernel builds with clang but GNU aarch64 as/ld, which pmbootstrap doesn't install for
# clang packages: add them to the native chroot and build without zapping it (--lax)
$PMB -y chroot --add binutils-aarch64 -- true
$PMB -y build --lax --arch aarch64 linux-samsung-p3s
# one package per run, in dependency order: pmbootstrap can't order a versioned depend
# (p3s-ui-plasma on device-samsung-p3s>=…) when both are queued together
for p in $PACKAGES; do
	[ "$p" = linux-samsung-p3s ] && continue
	$PMB -y build --arch aarch64 "$p"
done

echo "== install"
$PMB -y install --password "$PASSWORD" --add firmware-samsung-p3s,p3s-ui-plasma
rm -rf "$WORK/export"
$PMB -y export "$WORK/export"

echo "== flashable files"
sh "$PORT/stage-flash.sh" "$WORK/export" "$OUT"
