#!/usr/bin/env python3
"""Offline checks for radio_on: radio-on is re-sent until the modem registers, as needed when
the first one after a CP boot is ignored (seen live). No device; time is simulated."""
import sys
sys.path.insert(0, ".")
import radio_on

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)

class FakeClock:
    now = 0.0
    def time(self):
        return self.now
clock = FakeClock()
radio_on.time = clock

class ModemIgnoringRadioOn:
    """Registers only after `ignored` radio-on requests have been ignored."""
    def __init__(self, ignored):
        self.ignored, self.radio_on_count = ignored, 0
    def radio_on(self):
        self.radio_on_count += 1
    def get_serving_network(self):
        registered = self.radio_on_count > self.ignored
        return {"plmn": "50501" if registered else radio_on.UNREGISTERED_PLMN}
    def _collect(self, secs, main=None, sub=None):
        clock.now += secs

print("== first radio-on ignored: a re-send registers ==")
modem = ModemIgnoringRadioOn(ignored=1)
plmn = radio_on.radio_on_until_registered(modem, radio_on.DEFAULT_TIMEOUT_S)
check("registered on 50501", plmn == "50501", plmn)
check("radio-on sent exactly twice", modem.radio_on_count == 2, modem.radio_on_count)
check("re-sent after RADIO_ON_RETRY_S, not the whole timeout",
      clock.now <= radio_on.RADIO_ON_RETRY_S + radio_on.ATTACH_POLL_S, clock.now)

print("== never registers: gives up at the timeout ==")
clock.now = 0.0
modem = ModemIgnoringRadioOn(ignored=10 ** 6)
plmn = radio_on.radio_on_until_registered(modem, radio_on.DEFAULT_TIMEOUT_S)
check("returns None", plmn is None, plmn)
check("stops within the timeout (+ one poll)",
      clock.now <= radio_on.DEFAULT_TIMEOUT_S + radio_on.ATTACH_POLL_S, clock.now)
expected_attempts = -(-radio_on.DEFAULT_TIMEOUT_S // radio_on.RADIO_ON_RETRY_S)   # ceil
check("one radio-on per retry period", modem.radio_on_count == expected_attempts, modem.radio_on_count)

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
