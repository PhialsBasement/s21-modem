#!/usr/bin/env python3
"""Offline checks for call_state_ipc: the modem call-state frames, byte-exact. No device."""
import sys
sys.path.insert(0, ".")
import call_state_ipc, ril4

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)

print("== IMS call list (02/06) ==")
# accepted by the modem on a live call to 101 (2026-12-05)
LIVE_DIALING_101 = bytes.fromhex("010001000103000381313031")
LIVE_ACTIVE_101 = bytes.fromhex("010001000101000381313031")
check("dialing MO call to 101 matches the frame the modem accepted live",
      call_state_ipc.call_list("101", True, call_state_ipc.STATUS_DIALING) == LIVE_DIALING_101)
check("active MO call to 101 matches the live frame",
      call_state_ipc.call_list("101", True, call_state_ipc.STATUS_ACTIVE) == LIVE_ACTIVE_101)
check("incoming call: direction MT (2), status incoming (5)",
      call_state_ipc.call_list("+61400000000", False, call_state_ipc.STATUS_INCOMING)[4:6] == bytes([2, 5]))
check("IMS registered frame = Android's 16/08 payload after REGISTER 200 OK (cap/login_decoded.txt)",
      call_state_ipc.REGISTERED_VOICE_SMS == bytes.fromhex("010b00000600"))
check("no call left: empty list [00]", call_state_ipc.call_list("101", True, None) == b"\x00")


class FakeRil:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail
    def txn(self, main, sub, typ, payload=b"", timeout=2.0):
        if self.fail:
            raise BrokenPipeError(32, "Broken pipe")
        self.sent.append((main, sub, typ, bytes(payload)))
        ok = bytes([main, sub, typ, 0])                    # GEN_RES payload: echoed command, status 00
        return ril4.split_frames(ril4.build(0, ril4.GEN_MAIN, 0x01, ril4.EVENT, ok))[0]

check("an unreachable modem is reported, not raised",
      isinstance(call_state_ipc.report_call(FakeRil(fail=True), "101", True, None, log=lambda *a: None), OSError))


print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
