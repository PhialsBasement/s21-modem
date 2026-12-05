#!/usr/bin/env python3
"""Offline checks for cpboot: ioctl numbers (vs the Linux _IOW formula and the GPL
header), struct sizes/packing, and the TOC parser against a synthetic radio partition.
No device."""
import os, struct, sys, tempfile
sys.path.insert(0, ".")
import cpboot

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)

# Linux asm-generic ioctl encoding (arm64): dir(2) size(14) type(8) nr(8)
_IOC_NRBITS, _IOC_TYPEBITS, _IOC_SIZEBITS = 8, 8, 14
_IOC_NRSHIFT = 0
_IOC_TYPESHIFT = _IOC_NRSHIFT + _IOC_NRBITS
_IOC_SIZESHIFT = _IOC_TYPESHIFT + _IOC_TYPEBITS
_IOC_DIRSHIFT = _IOC_SIZESHIFT + _IOC_SIZEBITS
_IOC_NONE, _IOC_WRITE, _IOC_READ = 0, 1, 2
def _IOC(d, t, nr, sz): return (d << _IOC_DIRSHIFT) | (t << _IOC_TYPESHIFT) | (nr << _IOC_NRSHIFT) | (sz << _IOC_SIZESHIFT)
def _IO(t, nr): return _IOC(_IOC_NONE, t, nr, 0)
def _IOW(t, nr, sz): return _IOC(_IOC_WRITE, t, nr, sz)
M = ord('o')

print("== ioctl numbers match the _IOW formula with the GPL struct sizes ==")
check("POWER_ON", cpboot.IOCTL_POWER_ON == _IO(M, 0x19))
check("POWER_RESET (boot_mode=4)", cpboot.IOCTL_POWER_RESET == _IOW(M, 0x21, 4))
check("START_CP_BOOTLOADER (boot_mode=4)", cpboot.IOCTL_START_CP_BOOTLOADER == _IOW(M, 0x22, 4))
check("COMPLETE_NORMAL_BOOTUP", cpboot.IOCTL_COMPLETE_NORMAL_BOOTUP == _IO(M, 0x23))
check("LOAD_CP_IMAGE (cp_image=28)", cpboot.IOCTL_LOAD_CP_IMAGE == _IOW(M, 0x40, 28))
check("REQ_SECURITY (modem_sec_req=16)", cpboot.IOCTL_REQ_SECURITY == _IOW(M, 0x53, 16))
# and vs the values observed in the cbd decompile
check("LOAD_CP_IMAGE == cbd's 0x401C6F40", cpboot.IOCTL_LOAD_CP_IMAGE == 0x401C6F40)
check("REQ_SECURITY == cbd's 0x40106F53", cpboot.IOCTL_REQ_SECURITY == 0x40106F53)

print("== struct packing sizes ==")
check("cp_image is 28 bytes", len(struct.pack("<QIIIII", 0, 0, 0, 0, 0, 0)) == 28)
check("modem_sec_req is 16 bytes", len(struct.pack("<4I", 0, 0, 0, 0)) == 16)
check("boot_mode is 4 bytes", len(cpboot.boot_mode_arg(0)) == 4)

check("GET_CP_STATUS", cpboot.IOCTL_GET_CP_STATUS == _IO(M, 0x27))
check("GET_CP_BOOTLOG", cpboot.IOCTL_GET_CP_BOOTLOG == _IO(M, 0x47))
check("CLR_CP_BOOTLOG", cpboot.IOCTL_CLR_CP_BOOTLOG == _IO(M, 0x48))

print("== TOC parser on a synthetic copy of the phone's radio TOC ==")
def toc_entry(name, b_off, m_off, size, crc=0, count=0):
    return name.encode().ljust(12, b"\0") + struct.pack("<5I", b_off, m_off, size, crc, count)
# The real SM-G998B radio TOC, as printed by `cpboot.py --dry-run` on the phone
REAL_TOC_COUNT = 6
TOC_SIZE_BYTES, BOOT_SIZE, MAIN_SIZE, VSS_SIZE, NV_SIZE = 0x410, 0x3b3c, 0x3cfddf4, 0x550474, 0x100000
entries = [
    toc_entry("TOC", 0x00000000, 0x40008000, TOC_SIZE_BYTES, count=REAL_TOC_COUNT),
    toc_entry("BOOT", 0x00000420, 0x40000000, BOOT_SIZE),
    toc_entry("MAIN", 0x00003f60, 0x40010000, MAIN_SIZE),
    toc_entry("VSS", 0x03d01d60, 0x4d000000, VSS_SIZE),
    toc_entry("NV", 0x00000000, 0x49a00000, NV_SIZE),
    toc_entry("OFFSET", 0x00080000, 0x00000000, 0x00080000),
]
toc_blob = b"".join(entries).ljust(cpboot.TOC_SIZE, b"\0")
tmp = tempfile.mkdtemp()
radio = os.path.join(tmp, "radio.bin")
with open(radio, "wb") as f:
    f.write(toc_blob)
fd = os.open(radio, os.O_RDONLY)
toc = cpboot.read_toc(fd)
os.close(fd)
check("parsed 6 entries", len(toc) == REAL_TOC_COUNT, len(toc))
check("entry[0] is TOC", toc[0].name == "TOC")
check("MAIN offsets/size", toc[2].b_offset == 0x3f60 and toc[2].m_offset == 0x40010000
      and toc[2].size == MAIN_SIZE)

print("== load stages: every entry except size == b_offset (cbd's rule) ==")
stage_names = [e.name for e in cpboot.load_stages(toc)]
check("TOC, BOOT, MAIN, VSS and NV are loaded; OFFSET is skipped",
      stage_names == ["TOC", "BOOT", "MAIN", "VSS", "NV"], stage_names)

print("== CP offset = m_offset & 0x3FFFFFFF ==")
cp_offsets = {e.name: e.cp_offset for e in toc}
check("BOOT at CP +0", cp_offsets["BOOT"] == 0)
check("TOC at CP +0x8000", cp_offsets["TOC"] == 0x8000)
check("MAIN at CP +0x10000", cp_offsets["MAIN"] == 0x10000)
check("NV at CP +0x9a00000", cp_offsets["NV"] == 0x9a00000)
check("VSS at CP +0xd000000", cp_offsets["VSS"] == 0xd000000)

print("== security requests after loading, in cbd's order ==")
expected_requests = [
    (cpboot.SEC_MODE_TOC, 0x8000, TOC_SIZE_BYTES),       # TOC cp offset + size
    (cpboot.SEC_MODE_VSS, 0xd000000, VSS_SIZE),          # VSS cp offset + size (-o v)
    (cpboot.SEC_MODE_MAIN, BOOT_SIZE, MAIN_SIZE),        # BOOT size + MAIN size
]
actual_requests = cpboot.security_requests(toc)
check("mode 7 TOC, mode 12 VSS, mode 0 BOOT/MAIN", actual_requests == expected_requests, actual_requests)

print("== bootloader handshake words ==")
expected_handshake = [(0x900D, 0xA00D), (0x9F00, 0xAF00)]   # stage 0 DONE, stage 15 START
check("handshake is 0x900D->0xA00D then 0x9F00->0xAF00",
      cpboot.handshake_steps() == expected_handshake, cpboot.handshake_steps())

print("== TOC validation ==")
def rejects(fn):
    try:
        fn()
        return False
    except ValueError:
        return True
check("accepts a 1 MiB NV file", not rejects(lambda: cpboot.validate_toc(toc, NV_SIZE)))
check("rejects an NV file of the wrong size", rejects(lambda: cpboot.validate_toc(toc, NV_SIZE - 1)))
toc_with_nv_prot = toc + [cpboot.TocEntry(toc_entry("NV_PROT", 0, 0x49b00000, 0x1000))]
check("rejects a TOC with NV_PROT", rejects(lambda: cpboot.validate_toc(toc_with_nv_prot, NV_SIZE)))
toc_without_nv = [e for e in toc if e.name != "NV"]
check("rejects a TOC with no NV", rejects(lambda: cpboot.validate_toc(toc_without_nv, NV_SIZE)))

print("== rejects a blob with no TOC ==")
bad = os.path.join(tmp, "bad.bin")
open(bad, "wb").write(b"\0" * cpboot.TOC_SIZE)
fd = os.open(bad, os.O_RDONLY)
try:
    cpboot.read_toc(fd); ok_no_toc = False
except ValueError:
    ok_no_toc = True
finally:
    os.close(fd)
check("no-TOC blob rejected", ok_no_toc)

import shutil
shutil.rmtree(tmp)
print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
