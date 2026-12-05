#!/usr/bin/env python3
"""Native Shannon CP boot for the SM-G998B (Exynos 2100), replacing the Android `cbd`.

Loads the signed CP firmware from the `radio` partition and the NV file into CP memory over
/dev/umts_boot0, runs the security requests and the bootloader handshake, with no Android
binary involved. Mirrors stock cbd run as
  cbd -d -t ss310 -P by-name/radio -bm -mm -B umts_boot0 -D umts_ramdump0 -n /mnt/vendor/efs -o s -o v
Spec and provenance: ../ril/CPBOOT.md (GPL cpif headers + a decompile of stock cbd).

Run (as root): cpboot.py --nv NV_DATA_BIN [--radio DEV] [--boot DEV] [--sim-count N] [--dry-run]
A native RFS server (rfsd.py) on /dev/umts_rfs0 must be running; the CP uses it once booted.
"""
import argparse, ctypes, fcntl, os, select, struct, sys, time

BOOT_NODE = "/dev/umts_boot0"
RADIO_PART = "/dev/disk/by-partlabel/radio"
MODEM_STATE = "/sys/devices/platform/cpif/modem_state"
SIM_COUNT_NODE = "/sys/devices/platform/cpif/sim/ds_detect"

# ioctls (IOCTL_MAGIC 'o'=0x6f); see CPBOOT.md
IOCTL_POWER_ON = 0x6F19
IOCTL_POWER_RESET = 0x40046F21
IOCTL_START_CP_BOOTLOADER = 0x40046F22
IOCTL_COMPLETE_NORMAL_BOOTUP = 0x6F23
IOCTL_GET_CP_STATUS = 0x6F27
IOCTL_LOAD_CP_IMAGE = 0x401C6F40
IOCTL_GET_CP_BOOTLOG = 0x6F47
IOCTL_CLR_CP_BOOTLOG = 0x6F48
IOCTL_REQ_SECURITY = 0x40106F53

STATE_OFFLINE = 0            # enum modem_state in cpif modem_prj.h
CP_BOOT_MODE_NORMAL = 0
SEC_MODE_INIT = 2            # non-secure init request
SEC_MODE_TOC = 7             # TOC signature check
SEC_MODE_VSS = 12            # VSS check (cbd -o v)
SEC_MODE_MAIN = 0            # BOOT/MAIN signature check

TOC_SIZE = 512
TOC_ENTRY_SIZE = 32
TOC_MAX_ENTRIES = 17
CP_OFFSET_MASK = 0x3FFFFFFF  # cbd: m_offset & mask = offset into the CP region
LOAD_CHUNK = 0xF800          # cbd's per-ioctl chunk size
NV_NAME = "NV"
UNSUPPORTED_NV_NAMES = ("NV_NORM", "NV_PROT")    # separate files in cbd; not on this phone

# Bootloader handshake (cbd ProtocolSipc): u32 request -> u32 expected response
UDL_STAGE_SHIFT = 8
UDL_DONE_REQ, UDL_DONE_RESP = 0x900D, 0xA00D
UDL_START_REQ, UDL_START_RESP = 0x9000, 0xA000
UDL_FIRST_STAGE = 0
UDL_FINAL_STAGE = 15
UDL_POLL_TIMEOUT_MS = 30000

MIN_SIM_COUNT, MAX_SIM_COUNT = 1, 4
DEFAULT_SIM_COUNT = 2        # /efs/factory.prop: ro.multisim.simslotcount=2 on this phone
BOOT_ONLINE_TIMEOUT_S = 60


class TocEntry:
    __slots__ = ("name", "b_offset", "m_offset", "size", "crc", "count")

    def __init__(self, raw):
        self.name = raw[:12].split(b"\0", 1)[0].decode("ascii", "replace")
        self.b_offset, self.m_offset, self.size, self.crc, self.count = struct.unpack_from("<5I", raw, 12)

    @property
    def cp_offset(self):
        return self.m_offset & CP_OFFSET_MASK

    def __repr__(self):
        return "toc[%-8s] b_off=0x%08x m_off=0x%08x size=0x%08x" % (
            self.name, self.b_offset, self.m_offset, self.size)


def read_toc(radio_fd):
    """Parse the 512-byte TOC at the start of the radio partition. -> list[TocEntry]."""
    os.lseek(radio_fd, 0, os.SEEK_SET)
    raw = os.read(radio_fd, TOC_SIZE)
    if len(raw) < TOC_ENTRY_SIZE or raw[:3] != b"TOC":
        raise ValueError("no TOC at start of radio partition")
    count = struct.unpack_from("<I", raw, 28)[0]        # entry[0].count
    if not 1 <= count <= TOC_MAX_ENTRIES:
        raise ValueError("invalid TOC count %d" % count)
    return [TocEntry(raw[i * TOC_ENTRY_SIZE:(i + 1) * TOC_ENTRY_SIZE]) for i in range(count)]


def entry(toc, name):
    for e in toc:
        if e.name == name:
            return e
    raise ValueError("TOC has no %s entry" % name)


def load_stages(toc):
    """Entries cbd sends with LOAD_CP_IMAGE, in TOC order. cbd skips an entry whose size equals
    its b_offset, which drops the OFFSET table (b_off = size = 0x80000) and empty entries."""
    return [e for e in toc if e.size != e.b_offset]


def security_requests(toc):
    """(mode, param2, param3) in cbd's order after the images are loaded."""
    tocs, boot, main = entry(toc, "TOC"), entry(toc, "BOOT"), entry(toc, "MAIN")
    reqs = [(SEC_MODE_TOC, tocs.cp_offset, tocs.size)]
    if any(e.name == "VSS" for e in toc):
        vss = entry(toc, "VSS")
        reqs.append((SEC_MODE_VSS, vss.cp_offset, vss.size))
    reqs.append((SEC_MODE_MAIN, boot.size, main.size))
    return reqs


def validate_toc(toc, nv_size):
    """Reject layouts this tool does not handle before touching the CP."""
    for e in toc:
        if e.name in UNSUPPORTED_NV_NAMES:
            raise ValueError("TOC has %s; only a single NV file is supported" % e.name)
    nv = entry(toc, NV_NAME)
    if nv_size != nv.size:
        raise ValueError("NV file is %d bytes, TOC expects %d" % (nv_size, nv.size))
    security_requests(toc)      # raises if TOC/BOOT/MAIN are missing


def load_image(boot_fd, src_fd, e, dry_run):
    """Stream one entry into CP memory in LOAD_CHUNK pieces (IOCTL_LOAD_CP_IMAGE)."""
    os.lseek(src_fd, e.b_offset, os.SEEK_SET)
    buf = ctypes.create_string_buffer(LOAD_CHUNK)        # one live userspace buffer, reused
    m = e.cp_offset
    remaining = e.size
    while remaining:
        chunk = min(LOAD_CHUNK, remaining)
        data = os.read(src_fd, chunk)
        if len(data) != chunk:
            raise IOError("short read on %s: %d != %d" % (e.name, len(data), chunk))
        ctypes.memmove(buf, data, chunk)
        img = struct.pack("<QIIIII", ctypes.addressof(buf), e.size, m, e.b_offset,
                          CP_BOOT_MODE_NORMAL, chunk)
        if not dry_run:
            fcntl.ioctl(boot_fd, IOCTL_LOAD_CP_IMAGE, img)
        m += chunk
        remaining -= chunk
    print("  loaded %-4s 0x%08x bytes -> CP +0x%08x" % (e.name, e.size, e.cp_offset))


def req_security(boot_fd, mode, p2, p3, dry_run):
    print("  security_req mode=%d param2=0x%x param3=0x%x" % (mode, p2, p3))
    if not dry_run:
        fcntl.ioctl(boot_fd, IOCTL_REQ_SECURITY, struct.pack("<4I", mode, p2, p3, 0))


def boot_mode_arg(mode):
    return struct.pack("<I", mode)


def udl_stage_done(stage):
    return (stage << UDL_STAGE_SHIFT) | UDL_DONE_REQ, (stage << UDL_STAGE_SHIFT) | UDL_DONE_RESP


def udl_stage_start(stage):
    return (stage << UDL_STAGE_SHIFT) | UDL_START_REQ, (stage << UDL_STAGE_SHIFT) | UDL_START_RESP


def handshake_steps():
    """cbd std_boot_finish_handshake: stage 0 DONE, then stage 15 START."""
    return [udl_stage_done(UDL_FIRST_STAGE), udl_stage_start(UDL_FINAL_STAGE)]


def udl_req_resp(boot_fd, request, expected):
    """Write a u32 request to the boot node and wait for the u32 response."""
    print("  handshake request 0x%04x, expecting 0x%04x" % (request, expected))
    os.write(boot_fd, struct.pack("<I", request))
    poller = select.poll()
    poller.register(boot_fd, select.POLLIN)
    if not poller.poll(UDL_POLL_TIMEOUT_MS):
        raise TimeoutError("no handshake response to 0x%04x" % request)
    raw = os.read(boot_fd, 4)
    if len(raw) != 4:
        raise IOError("short handshake response (%d bytes)" % len(raw))
    got = struct.unpack("<I", raw)[0]
    if got != expected:
        raise IOError("handshake response 0x%x != expected 0x%x" % (got, expected))


def write_sim_count(sim_count, dry_run):
    print("  sim count %d -> %s" % (sim_count, SIM_COUNT_NODE))
    if dry_run:
        return
    with open(SIM_COUNT_NODE, "w") as f:
        f.write(str(sim_count))


def modem_state():
    try:
        with open(MODEM_STATE) as f:
            return f.read().strip()
    except OSError:
        return "?"


def power_on(boot_fd, dry_run):
    """cbd resets the CP first unless it reports OFFLINE (a fresh boot reports INIT)."""
    if dry_run:
        print("power on CP (reset first unless OFFLINE)")
        return
    state = fcntl.ioctl(boot_fd, IOCTL_GET_CP_STATUS, 0)
    print("power on CP (cp status %d)" % state)
    if state != STATE_OFFLINE:
        fcntl.ioctl(boot_fd, IOCTL_POWER_RESET, boot_mode_arg(CP_BOOT_MODE_NORMAL))
    fcntl.ioctl(boot_fd, IOCTL_POWER_ON)


def complete_bootup(boot_fd):
    """COMPLETE_NORMAL_BOOTUP, then clear the CP boot log (or dump it on failure), as cbd does."""
    try:
        fcntl.ioctl(boot_fd, IOCTL_COMPLETE_NORMAL_BOOTUP)
    except OSError:
        fcntl.ioctl(boot_fd, IOCTL_GET_CP_BOOTLOG, 0)
        raise
    fcntl.ioctl(boot_fd, IOCTL_CLR_CP_BOOTLOG, 0)


def wait_online():
    deadline = time.time() + BOOT_ONLINE_TIMEOUT_S
    while time.time() < deadline:
        if modem_state() == "ONLINE":
            print("modem_state ONLINE")
            return True
        time.sleep(0.5)
    print("modem_state still %s after %ds" % (modem_state(), BOOT_ONLINE_TIMEOUT_S))
    return False


def run_sequence(boot_fd, radio_fd, nv_fd, toc, sim_count, dry_run):
    power_on(boot_fd, dry_run)
    req_security(boot_fd, SEC_MODE_INIT, 0, 0, dry_run)
    print("send CP images")
    for e in load_stages(toc):
        load_image(boot_fd, nv_fd if e.name == NV_NAME else radio_fd, e, dry_run)
    for mode, p2, p3 in security_requests(toc):
        req_security(boot_fd, mode, p2, p3, dry_run)
    write_sim_count(sim_count, dry_run)
    print("start CP bootloader")
    if not dry_run:
        fcntl.ioctl(boot_fd, IOCTL_START_CP_BOOTLOADER, boot_mode_arg(CP_BOOT_MODE_NORMAL))
    if dry_run:
        for request, expected in handshake_steps():
            print("  handshake request 0x%04x, expecting 0x%04x" % (request, expected))
        print("[dry-run] sequence complete; no ioctls issued")
        return True
    for request, expected in handshake_steps():
        udl_req_resp(boot_fd, request, expected)
    print("complete normal bootup")
    complete_bootup(boot_fd)
    return wait_online()


def boot(radio_path, boot_path, nv_path, sim_count, dry_run):
    radio_fd = os.open(radio_path, os.O_RDONLY)
    nv_fd = os.open(nv_path, os.O_RDONLY)
    boot_fd = os.open(boot_path, os.O_RDWR)
    try:
        toc = read_toc(radio_fd)
        print("TOC: %d entries" % len(toc))
        for e in toc:
            print("  " + repr(e))
        validate_toc(toc, os.fstat(nv_fd).st_size)
        return run_sequence(boot_fd, radio_fd, nv_fd, toc, sim_count, dry_run)
    finally:
        os.close(boot_fd)
        os.close(nv_fd)
        os.close(radio_fd)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--radio", default=RADIO_PART)
    ap.add_argument("--boot", default=BOOT_NODE)
    ap.add_argument("--nv", required=True, help="nv_data.bin (a copy; rfsd serves the same file)")
    ap.add_argument("--sim-count", type=int, default=DEFAULT_SIM_COUNT)
    ap.add_argument("--dry-run", action="store_true", help="parse TOC + print the plan, issue no ioctls")
    args = ap.parse_args()
    if not MIN_SIM_COUNT <= args.sim_count <= MAX_SIM_COUNT:
        ap.error("--sim-count must be %d..%d" % (MIN_SIM_COUNT, MAX_SIM_COUNT))
    try:
        ok = boot(args.radio, args.boot, args.nv, args.sim_count, args.dry_run)
    except (OSError, ValueError) as err:
        print("cpboot: %s" % err, file=sys.stderr)
        ok = False
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
