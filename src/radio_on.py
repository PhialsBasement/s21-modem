#!/usr/bin/env python3
"""Turn the radio on after a native CP boot and wait for network registration.

Run as root once cpboot.py reports ONLINE: radio_on.py [--slot 0] [--timeout S]
"""
import argparse, functools, sys, time
import ril4

print = functools.partial(print, flush=True)   # progress shows live over ssh
ATTACH_POLL_S = 2.0
SIM_POLL_S = 1.0
SIM_READY_TIMEOUT_S = 30
# The first radio-on after a CP boot is sometimes ignored (seen live, cause unknown); radio-on is
# idempotent, so it is re-sent until the modem reports a PLMN.
RADIO_ON_RETRY_S = 15
DEFAULT_TIMEOUT_S = 90
UNREGISTERED_PLMN = "000000"


def wait_sim_ready(r, timeout_s):
    """Radio-on is pointless until the SIM answers."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if r.get_imsi():
            return True
        r._collect(SIM_POLL_S)
    return False


def serving_plmn(r):
    network = r.get_serving_network()
    plmn = network["plmn"] if network else None
    return plmn if plmn and plmn != UNREGISTERED_PLMN else None


def wait_registered(r, timeout_s):
    """Poll the serving network until the modem reports a real PLMN. -> PLMN str or None."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        plmn = serving_plmn(r)
        if plmn:
            return plmn
        r._collect(ATTACH_POLL_S)
    return None


def radio_on_until_registered(r, timeout_s):
    """Send radio-on, re-sending every RADIO_ON_RETRY_S until registered. -> PLMN or None."""
    deadline = time.time() + timeout_s
    attempt = 0
    while time.time() < deadline:
        attempt += 1
        print("radio on (attempt %d)" % attempt)
        r.radio_on()
        plmn = wait_registered(r, min(RADIO_ON_RETRY_S, max(0, deadline - time.time())))
        if plmn:
            return plmn
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", type=int, choices=(0, 1), default=0)
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S)
    args = ap.parse_args()
    r = ril4.Ril4.open_slot(args.slot)
    try:
        if not wait_sim_ready(r, SIM_READY_TIMEOUT_S):
            print("SIM not ready after %ds" % SIM_READY_TIMEOUT_S)
            sys.exit(1)
        plmn = radio_on_until_registered(r, args.timeout)
        print("registered on PLMN %s" % plmn if plmn else "not registered after %ds" % args.timeout)
    finally:
        r.close()
    sys.exit(0 if plmn else 1)


if __name__ == "__main__":
    main()
