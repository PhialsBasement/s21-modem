#!/usr/bin/env python3
"""Offline checks for the RFS/NV server: frame parse/build, NV read/write + bounds, md5
companion, and (if present) a round-trip against this device's real nv_data.bin copy."""
import hashlib, os, shutil, struct, sys, tempfile
sys.path.insert(0, ".")
import rfsd

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)

REAL_NV = "/tmp/efschk/efs/nv_data.bin"     # extracted from efs_backup by the investigation
tmp = tempfile.mkdtemp()
nv_path = os.path.join(tmp, "nv_data.bin")
if os.path.exists(REAL_NV):
    shutil.copy(REAL_NV, nv_path)
    source = "real device nv_data.bin"
else:
    with open(nv_path, "wb") as f:                 # synthetic 1 MiB with a known pattern
        f.write(bytes((i * 7 + 3) & 0xff for i in range(rfsd.NV_SIZE)))
    source = "synthetic 1 MiB"
open(nv_path + ".md5", "w").write(hashlib.md5(open(nv_path, "rb").read() + rfsd.NV_SECRET).hexdigest())
print("== using %s ==" % source)

print("== frame parse / build round-trip ==")
req = rfsd.build_reply(rfsd.RFS_NV_READ, 7, struct.pack("<II", 0x100, 16))
frames, rest = rfsd.parse_frames(req + req[:3])     # one whole frame + a partial
check("one frame parsed, partial kept", len(frames) == 1 and rest == req[:3], (len(frames), len(rest)))
cmd, rid, body = frames[0]
check("cmd/id/body", cmd == rfsd.RFS_NV_READ and rid == 7 and body == struct.pack("<II", 0x100, 16))
check("length field includes header", struct.unpack_from("<I", req)[0] == 6 + len(body))

print("== NV read ==")
nv = rfsd.NvStore(nv_path)
reply = rfsd.handle(rfsd.RFS_NV_READ, 1, struct.pack("<II", 0x200, 32), nv)
_, cmd, rid = struct.unpack_from("<IBB", reply)
ok, off, n = struct.unpack_from("<BII", reply, 6)
payload = reply[6 + 9:]
check("read reply header ok=1 off=0x200 len=32", ok == 1 and off == 0x200 and n == 32 and len(payload) == 32)
check("read returns the file's bytes", payload == open(nv_path, "rb").read()[0x200:0x200 + 32])

print("== NV read out of bounds is NAK'd, not a crash ==")
reply = rfsd.handle(rfsd.RFS_NV_READ, 2, struct.pack("<II", rfsd.NV_SIZE - 4, 64), nv)
ok = reply[6]
check("OOB read -> ok=0, no data", ok == 0 and len(reply) == 6 + 9)

print("== NV write updates data + md5 companion ==")
patch = b"\xde\xad\xbe\xef" * 4
reply = rfsd.handle(rfsd.RFS_NV_WRITE, 3, struct.pack("<II", 0x400, len(patch)) + patch, nv)
ok, off, n = struct.unpack_from("<BII", reply, 6)
check("write reply ok=1 off=0x400 len=16", ok == 1 and off == 0x400 and n == 16)
check("bytes landed", open(nv_path, "rb").read()[0x400:0x400 + 16] == patch)
expect_md5 = hashlib.md5(open(nv_path, "rb").read() + rfsd.NV_SECRET).hexdigest()
check("md5 companion recomputed with the Samsung secret", open(nv_path + ".md5").read().strip() == expect_md5)

print("== write past the end is refused; read-only refuses all writes ==")
reply = rfsd.handle(rfsd.RFS_NV_WRITE, 4, struct.pack("<II", rfsd.NV_SIZE - 2, 8) + b"\0" * 8, nv)
check("OOB write refused", reply[6] == 0)
ro = rfsd.NvStore(nv_path, read_only=True)
reply = rfsd.handle(rfsd.RFS_NV_WRITE, 5, struct.pack("<II", 0, 4) + b"\1\2\3\4", ro)
check("read-only refuses write", reply[6] == 0 and open(nv_path, "rb").read()[:4] != b"\1\2\3\4")

print("== wrong-size nv_data.bin rejected ==")
bad = os.path.join(tmp, "bad.bin"); open(bad, "wb").write(b"\0" * 1024)
try:
    rfsd.NvStore(bad); rejected = False
except ValueError:
    rejected = True
check("non-1MiB rejected", rejected)

print("== unknown command is logged, not answered ==")
check("unknown cmd -> no reply", rfsd.handle(0x55, 9, b"\0" * 8, nv) is None)

shutil.rmtree(tmp)
print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
