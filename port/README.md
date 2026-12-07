# Full postmarketOS image for the Galaxy S21 Ultra (p3s)

Everything needed to build the installable image this modem stack runs on: the downstream
kernel, firmware, device package, `s21-modem` and Plasma Mobile, built with pinned pmbootstrap and
pmaports versions.

> **Warnings**
> - Unlocking the bootloader trips Knox permanently (Samsung Pay, Secure Folder and the
>   warranty flag are gone for good).
> - Flashing USERDATA **erases everything on the phone**. Back up first.
> - **Emergency calls are not supported.** Do not rely on this phone for them.
> - Calls, SMS and data are tested only on one SM-G998B on Telstra (Australia).
> - Other models (G998U/N, Snapdragon variants) are not supported.

## Packages

| Package | Contents |
|---|---|
| `linux-samsung-p3s` | downstream 5.4 kernel (ProtonKernel base) with the patches in its directory: Panfrost on the Mali-G78, DRM display fixes, audio device tree, ABOX/VTS fixes, Bluetooth and Wi-Fi fixes |
| `firmware-samsung-p3s` | Wi-Fi/Bluetooth firmware (downloaded from `andersabra/firmware-samsung-p3s`) and the audio firmware (taken from your own phone's stock firmware, see below) |
| `device-samsung-p3s` | deviceinfo, init, graphics, audio (UCM, `p3s-callaudio` call routing), touch boost |
| `s21-modem` | this repository, packed from its last commit |
| `p3s-ui-plasma` | Plasma Mobile session setup for this phone |

## Requirements

- A Linux host with git, python3, sudo, e2fsprogs (`debugfs`) and android-tools (`img2simg`,
  `simg2img`, `lpunpack`), plus `lz4` and `tar` to unpack the stock firmware.
- About 25 GB free disk space for the work directory, on a filesystem with plenty of free
  inodes (the kernel source tree is a lot of small files).
- The stock Samsung firmware for your phone (an `AP_…tar.md5` for SM-G998B), for the
  proprietary audio firmware. It is not in this repository and cannot be redistributed.

## Get the audio firmware source

From the stock AP tarball:

```sh
mkdir stock && tar -xf AP_G998B*.tar.md5 -C stock super.img.lz4
lz4 -d stock/super.img.lz4 stock/super.img
```

`port/build.sh --firmware` accepts that `super.img` (sparse or raw), a `vendor.img`, or a copy of
the phone's `/vendor/firmware` directory.

## Build

```sh
port/build.sh --firmware stock/super.img --work /path/with/space
```

Options: `--work DIR` (default `port/work`), `--out DIR` (default `port/out`), `--password PW`
for the phone's user `user` (asked for if not given).

The script:

1. clones pmbootstrap and pmaports at the pinned commits into the work directory,
2. copies `port/pmaports/*` into pmaports, packs `s21-modem` from this repository's last commit
   and extracts the 31 audio firmware files,
3. writes a pmbootstrap config (device `samsung-p3s`, OpenRC, user `user`),
4. runs `pmbootstrap install` and `export`,
5. stages the flashable files in the output directory with their SHA-256 sums.

Uncommitted changes to `src/`, `dist/` or the Makefile are not included: commit them first.

## Flash

The output directory holds three files, flashed in download mode by PIT partition name with an
Odin-protocol flasher:

| Partition | File |
|---|---|
| `BOOT` | `boot.img` (padded to the 64 MiB partition) |
| `VENDOR_BOOT` | `vendor_boot.img` (padded to the 64 MiB partition) |
| `USERDATA` | `userdata.img` (Android sparse image of the postmarketOS disk) |

The bootloader must be unlocked first (Knox trips, see above). To go back to Android, flash the
stock firmware with Odin.

## First boot

- Log in as `user` with the password given at build time.
- The modem service copies the phone's NV data from the EFS partition on first start
  (read-only; EFS is never written) to `/var/lib/s21/nv/`.
- The mobile data connection `s21-mobile-data` takes its APN from the SIM's MCC/MNC.
- Logs: `/var/log/s21/`.
- USB networking: the phone is `172.16.42.1` over the USB cable (SSH as `user`).
