#!/usr/bin/env python3
"""Native RFS/NV server for the Shannon CP (SM-G998B), replacing the Android rild/cbd side
of /dev/umts_rfs0. The CP reads and writes its NV data (nv_data.bin, the modem's calibration
and settings) over this channel; without an answerer the CP will not reach ONLINE.

Protocol (libsamsung-ipc framing; kernel adds/strips the 12-byte exynos link header, channel
RFS = 245, so userspace sees only the RFS payload):
    u32 length (incl. this 6-byte header) | u8 cmd | u8 id | body
  NV_READ  (0x01): body = u32 offset, u32 len            -> reply u8 ok, u32 offset, u32 len, data[len]
  NV_WRITE (0x02): body = u32 offset, u32 len, data[len] -> reply u8 ok, u32 offset, u32 len
nv_data.bin is exactly 1 MiB; its companion nv_data.bin.md5 = md5(nv_data || "Samsung_Android_RIL")
(verified against this device's own EFS). Reversed from the GPL cpif link + libsamsung-ipc
framing and cross-checked with the S22 project's RFS work. See ../ril/CPBOOT.md.

Run alongside cpboot.py (which needs RFS answered to reach ONLINE):
  rfsd.py --nv /path/to/nv_data.bin [--rfs /dev/umts_rfs0] [--read-only]
Operate on a COPY of nv_data.bin, never the raw /efs partition.
"""
import argparse, hashlib, os, select, struct, sys, time

RFS_HEADER_LEN = 6
NV_SIZE = 1 << 20
NV_SECRET = b"Samsung_Android_RIL"
RFS_NV_READ, RFS_NV_WRITE = 0x01, 0x02
READ_CHUNK = 65536


class NvStore:
    """nv_data.bin with its md5 companion. Bounds-checked; the real /efs is never touched."""
    def __init__(self, path, read_only=False):
        self.path, self.read_only = path, read_only
        if os.path.getsize(path) != NV_SIZE:
            raise ValueError("nv_data.bin must be exactly %d bytes" % NV_SIZE)
        self.md5_path = path + ".md5"

    def read(self, off, n):
        if off < 0 or n < 0 or off + n > NV_SIZE:
            return None
        with open(self.path, "rb") as f:
            f.seek(off)
            return f.read(n)

    def write(self, off, data):
        """-> changed byte count, or None if out of bounds / read-only. Updates the md5 companion."""
        if self.read_only or off < 0 or off + len(data) > NV_SIZE:
            return None
        with open(self.path, "r+b") as f:
            f.seek(off)
            old = f.read(len(data))
            f.seek(off)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            f.seek(0)
            digest = hashlib.md5(f.read() + NV_SECRET).hexdigest()
        tmp = self.md5_path + ".tmp"
        with open(tmp, "w") as f:
            f.write(digest)
        os.replace(tmp, self.md5_path)
        return sum(1 for a, b in zip(old, data) if a != b)


def parse_frames(buf):
    """-> (list of (cmd, id, body), leftover bytes)."""
    out = []
    while len(buf) >= RFS_HEADER_LEN:
        total, cmd, rid = struct.unpack_from("<IBB", buf)
        if total < RFS_HEADER_LEN or total > RFS_HEADER_LEN + NV_SIZE + 16:
            return out, b""                      # desync: drop the buffer
        if len(buf) < total:
            break
        out.append((cmd, rid, buf[RFS_HEADER_LEN:total]))
        buf = buf[total:]
    return out, buf


def build_reply(cmd, rid, payload):
    return struct.pack("<IBB", RFS_HEADER_LEN + len(payload), cmd, rid) + payload


def handle(cmd, rid, body, nv, log=lambda *a: None):
    """One RFS request -> reply bytes (or None if we don't answer)."""
    if cmd == RFS_NV_READ and len(body) >= 8:
        off, n = struct.unpack_from("<II", body)
        data = nv.read(off, n)
        ok = data is not None
        log("nv_read off=0x%x len=%d -> %s" % (off, n, "ok" if ok else "OOB"))
        return build_reply(cmd, rid, struct.pack("<BII", 1 if ok else 0, off, len(data) if ok else 0) + (data or b""))
    if cmd == RFS_NV_WRITE and len(body) >= 8:
        off, n = struct.unpack_from("<II", body)
        data = body[8:8 + n]
        changed = nv.write(off, data) if len(data) == n else None
        ok = changed is not None
        log("nv_write off=0x%x len=%d -> %s%s" % (off, n, "ok" if ok else "refused",
                                                  " (%d changed)" % changed if ok else ""))
        return build_reply(cmd, rid, struct.pack("<BII", 1 if ok else 0, off, n))
    log("unknown rfs cmd=0x%02x id=%d head=%s" % (cmd, rid, body[:16].hex()))
    return None


def serve(rfs_fd, nv, log=print):
    buf = b""
    log("RFS server up on fd %d (nv_data %d bytes%s)" % (rfs_fd, NV_SIZE, ", read-only" if nv.read_only else ""))
    while True:
        r, _, _ = select.select([rfs_fd], [], [], 1.0)
        if not r:
            continue
        try:
            chunk = os.read(rfs_fd, READ_CHUNK)
        except BlockingIOError:
            continue
        if not chunk:
            continue
        buf += chunk
        frames, buf = parse_frames(buf)
        for cmd, rid, body in frames:
            reply = handle(cmd, rid, body, nv, log)
            if reply is not None:
                os.write(rfs_fd, reply)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nv", required=True, help="path to a COPY of nv_data.bin (1 MiB)")
    ap.add_argument("--rfs", default="/dev/umts_rfs0")
    ap.add_argument("--read-only", action="store_true", help="answer reads, refuse writes")
    args = ap.parse_args()
    nv = NvStore(args.nv, read_only=args.read_only)
    fd = os.open(args.rfs, os.O_RDWR | os.O_NONBLOCK)
    try:
        serve(fd, nv)
    except KeyboardInterrupt:
        pass
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
