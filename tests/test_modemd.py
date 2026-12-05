#!/usr/bin/env python3
"""Offline checks for modemd: sequence-number mapping between clients and the modem, and an
end-to-end run of the daemon with two real ril4 clients against a fake modem. No device."""
import os, socket, sys, tempfile, threading, time
sys.path.insert(0, ".")
import modemd, ril4
from ril4 import build, GET

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)

def reply_to(frame_to_modem, payload=b"\x01"):
    """The modem's answer: aseq echoes the request's mseq."""
    mseq = frame_to_modem[modemd.MSEQ_OFF]
    return build(0x40, frame_to_modem[4], frame_to_modem[5], GET, payload)[:3] + bytes([mseq]) + \
        build(0x40, frame_to_modem[4], frame_to_modem[5], GET, payload)[4:]

print("== two clients using the same mseq get distinct modem mseqs and their own replies ==")
mux = modemd.Multiplexer()
CLIENT_A, CLIENT_B = object(), object()
SAME_CLIENT_MSEQ = 1
NOW = 1000.0
to_modem_a = mux.to_modem(CLIENT_A, build(SAME_CLIENT_MSEQ, 0x0A, 0x03, GET, b"\x01"), NOW)
to_modem_b = mux.to_modem(CLIENT_B, build(SAME_CLIENT_MSEQ, 0x08, 0x03, GET), NOW)
check("modem sees two different mseqs", to_modem_a[2] != to_modem_b[2], (to_modem_a[2], to_modem_b[2]))
target, restored = mux.from_modem(reply_to(to_modem_b))
check("B's reply goes to B only", target is CLIENT_B)
check("B's reply carries B's own mseq as aseq", restored[3] == SAME_CLIENT_MSEQ, restored[3])
target, _ = mux.from_modem(reply_to(to_modem_a))
check("A's reply goes to A", target is CLIENT_A)

print("== unsolicited frames are broadcast ==")
unsolicited = build(0x77, 0x0D, 0x09, 3, b"\x00" * 8)          # aseq 0: answers nothing
target, frame = mux.from_modem(unsolicited)
check("no target -> broadcast, frame unchanged", target is None and frame == unsolicited)

print("== a request never answered frees its number after PENDING_TIMEOUT_S ==")
mux.to_modem(CLIENT_A, build(5, 0x01, 0x07, 1, b"\x02\x02"), NOW)
mux.expire(NOW + modemd.PENDING_TIMEOUT_S + 1)
check("pending is empty after the timeout", mux.pending == {}, mux.pending)

print("== a departed client's pending requests are forgotten ==")
mux.to_modem(CLIENT_A, build(6, 0x0A, 0x03, GET, b"\x01"), NOW)
mux.to_modem(CLIENT_B, build(6, 0x0A, 0x03, GET, b"\x01"), NOW)
mux.forget(CLIENT_A)
check("only B's request remains", [e[0] for e in mux.pending.values()] == [CLIENT_B])

print("== all 254 numbers in use: the oldest is reused, never 0 or 0xff ==")
mux = modemd.Multiplexer()
used = [mux.to_modem(CLIENT_A, build(1, 0x0A, 0x03, GET), NOW + i)[2] for i in range(254)]
extra = mux.to_modem(CLIENT_B, build(1, 0x0A, 0x03, GET), NOW + 300)[2]
check("254 distinct numbers in 1..254", sorted(used) == list(range(1, 255)))
check("the 255th request reuses the oldest number", extra == used[0], (extra, used[0]))

print("== end to end: daemon + two ril4 clients + fake modem ==")
modem_side, daemon_side = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
tmp = tempfile.mkdtemp()
daemon = modemd.Daemon.__new__(modemd.Daemon)
daemon.modem = daemon_side.fileno()
daemon.path = os.path.join(tmp, "modemd.sock")
daemon.listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
daemon.listener.bind(daemon.path); daemon.listener.listen(4)
daemon.clients, daemon.mux = [], modemd.Multiplexer()
threading.Thread(target=daemon.run, daemon=True).start()

FAKE_IMEI_PAYLOAD = b"\x01\x0f" + b"350000000000001"
FAKE_PLMN_PAYLOAD = bytes.fromhex("0506213530353031230000000091b4104039")
def fake_modem():
    """Answers IMEI (0x0a/03) and serving network (0x08/03); pushes one unsolicited frame first."""
    pushed = False
    while True:
        request = modem_side.recv(4096)
        if not pushed:
            modem_side.send(build(0x99, 0x05, 0x07, 3, b"\x01"))   # unsolicited SIM status
            pushed = True
        payload = FAKE_IMEI_PAYLOAD if request[4] == 0x0A else FAKE_PLMN_PAYLOAD
        time.sleep(0.05)                   # let the other client's request overlap
        modem_side.send(reply_to(request, payload))
threading.Thread(target=fake_modem, daemon=True).start()

client_a, client_b = ril4.Ril4(daemon.path), ril4.Ril4(daemon.path)
results = {}
threads = [threading.Thread(target=lambda: results.update(imei=client_a.get_imei())),
           threading.Thread(target=lambda: results.update(plmn=client_b.get_serving_network()))]
for t in threads: t.start()
for t in threads: t.join()
check("client A got the IMEI", results.get("imei") == "350000000000001", results)
check("client B got the PLMN", (results.get("plmn") or {}).get("plmn") == "50501", results)
check("both clients saw the unsolicited frame",
      any(f.main == 0x05 for f in client_a.unsol) and any(f.main == 0x05 for f in client_b.unsol),
      (client_a.unsol, client_b.unsol))
client_a.close(); client_b.close()

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
