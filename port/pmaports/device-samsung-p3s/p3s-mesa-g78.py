#!/usr/bin/python3 -I
"""Add the Mali-G78 to Mesa's Panfrost model table (stopgap).

Mesa (26.2) has no entry for PAN_PROD_ID(9, 2, 2), the Mali-G78 of the
Exynos 2100, so Panfrost refuses the GPU. The G78 is a Valhall v9 GPU like
the G57, so this re-labels the second G57 entry, PAN_PROD_ID(9, 0, 3), which
no known device uses, as (9, 2, 2): 2 bytes in libgallium. GL_RENDERER then
reads "Mali-G57 MC14"; the G57 tile-buffer sizes are the conservative choice.

Runs at boot (t2s-gpu) and from an apk trigger after packages change
/usr/lib, so Mesa upgrades get re-patched. Does nothing if a (9, 2, 2) entry
is already there (already patched, or a Mesa with real G78 support), or if
the table layout is not the expected one. Files are replaced by an atomic
rename: running programs keep their mapping of the old file.
"""
import glob
import os
import re
import struct
import sys

QUIET = "--quiet" in sys.argv

G57A = struct.pack("<II", 0x00090001, 0)   # PAN_PROD_ID(9,0,1), variant 0
G57B = struct.pack("<II", 0x00090003, 0)   # PAN_PROD_ID(9,0,3), variant 0
G78 = struct.pack("<II", 0x00090202, 0)    # PAN_PROD_ID(9,2,2), variant 0
# struct pan_model on aarch64 is 64 bytes: prod_id, variant, name*, counters*,
# min_rev_anisotropic, tilebuffer {color, z}, rates[6], quirks.
# G57 tail: aniso ALL(0), TB 16384/8192, rates 2,4,8,32,32,8
TAIL = struct.pack("<IIIIIIIII", 0, 16384, 8192, 2, 4, 8, 32, 32, 8)
# struct pan_model grew an extra pointer in Mesa 26.3: (gap between name*/counters* and the tail, entry size)
LAYOUTS = [(16, 64), (24, 72)]


def say(msg):
    print("t2s-mesa-g78: " + msg)


def patch(path):
    data = open(path, "rb").read()
    # anchor on the first G57 entry, (9,0,1), which this never modifies
    for gap, ENTRY in LAYOUTS:
        anchor = re.compile(re.escape(G57A) + b".{%d}" % gap + re.escape(TAIL), re.S)
        anchors = [m.start() for m in anchor.finditer(data)]
        if len(anchors) == 1:
            break
    else:
        say(f"{path}: Panfrost model table not found, not patched")
        return 1
    table = anchors[0]
    # a (9,2,2) entry anywhere in the table: already patched, or real support
    lo, hi = max(0, table - 64 * ENTRY), table + 64 * ENTRY
    for i in range(lo, hi - 8, 8):
        if data[i:i + 8] == G78:
            if not QUIET:
                say(f"{path}: G78 entry already present")
            return 0
    off = table + ENTRY
    if data[off:off + 8] != G57B or data[off + 8 + gap:off + 8 + gap + len(TAIL)] != TAIL:
        say(f"{path}: unexpected table layout, not patched")
        return 1
    new = bytearray(data)
    new[off:off + 8] = G78
    tmp = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".t2s-g78")
    with open(tmp, "wb") as f:
        f.write(new)
        f.flush()
        os.fsync(f.fileno())
    st = os.stat(path)
    os.chmod(tmp, st.st_mode & 0o7777)
    os.chown(tmp, st.st_uid, st.st_gid)
    os.rename(tmp, path)
    say(f"{path}: added Mali-G78 (9,2,2) at 0x{off:x}")
    return 0


FLATPAK_GL = "runtime/org.freedesktop.Platform.GL.default/aarch64/*/*/files/lib/libgallium-*.so"


def main():
    # the system Mesa, plus the Mesa in Flatpak's GL extension (system-wide and
    # per-user installs), so Flatpak apps get Panfrost too. Only libgallium
    # (OpenGL), like the system: Vulkan (panvk) stays off. A Flatpak update
    # checks out a fresh unpatched copy, which gets patched on the next boot.
    pats = ["/usr/lib/libgallium-*.so",
            "/var/lib/flatpak/" + FLATPAK_GL,
            "/home/*/.local/share/flatpak/" + FLATPAK_GL]
    libs, seen = [], set()
    for pat in pats:
        for p in sorted(glob.glob(pat)):
            real = os.path.realpath(p)   # "active" is a symlink to a deploy dir
            if real in seen or not os.path.isfile(real):
                continue
            if real == p or not p.startswith("/usr/"):
                seen.add(real)
                libs.append(real)
    if not libs:
        say("no libgallium found")
        return 1
    rc = 0
    for p in libs:
        try:
            rc |= patch(p)
        except OSError as e:
            say(f"{p}: {e}")
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
