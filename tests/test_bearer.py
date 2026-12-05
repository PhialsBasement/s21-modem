#!/usr/bin/env python3
"""Offline checks for bearer.Bearer: the exact `ip` commands for an IMS (IPv6) and a dual-stack
internet PDN, which must succeed (setup) and which may fail (teardown). No device."""
import sys
sys.path.insert(0, ".")
import bearer

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)

checked_cmds, tolerant_cmds = [], []
bearer.run_checked = lambda argv: checked_cmds.append(" ".join(argv))
bearer.run_ignoring_errors = lambda argv: tolerant_cmds.append(" ".join(argv))

IMS_TABLE = 9000
LOCAL_V6 = "2001:8004:1:2::5"          # example network-assigned IMS address
check("rmnet <-> cid is rmnet(cid-1)", bearer.iface_for_cid(6) == "rmnet5")

print("== IMS (IPv6): setup must succeed, in order ==")
ims = bearer.Bearer("rmnet5", [LOCAL_V6], IMS_TABLE)
ims.up()
rule = "from %s lookup 9000 prio 9000" % LOCAL_V6
check("setup commands, in order", checked_cmds == [
    "ip link set dev rmnet5 up",
    "ip addr replace %s/128 dev rmnet5 nodad" % LOCAL_V6,
    "ip -6 route replace default dev rmnet5 table 9000",
    "ip -6 rule add " + rule], checked_cmds)
check("a stale rule from an earlier run is removed first", tolerant_cmds == ["ip -6 rule del " + rule], tolerant_cmds)

print("== teardown: nothing may raise ==")
checked_cmds.clear(); tolerant_cmds.clear()
ims.down()
check("teardown uses only the tolerant runner", checked_cmds == [], checked_cmds)
check("teardown commands, in order", tolerant_cmds == [
    "ip -6 rule del " + rule,
    "ip -6 route del default table 9000",
    "ip addr del %s/128 dev rmnet5" % LOCAL_V6,
    "ip link set dev rmnet5 down"], tolerant_cmds)

print("== dual-stack internet PDN: one table, a route + rule per family ==")
checked_cmds.clear()
inet = bearer.Bearer("rmnet4", ["10.5.1.2", LOCAL_V6], 9001)
inet.up()
check("IPv4 address is /32 without nodad", "ip addr replace 10.5.1.2/32 dev rmnet4" in checked_cmds, checked_cmds)
check("IPv4 and IPv6 default routes in table 9001",
      "ip -4 route replace default dev rmnet4 table 9001" in checked_cmds and
      "ip -6 route replace default dev rmnet4 table 9001" in checked_cmds, checked_cmds)
check("a source rule per address",
      "ip -4 rule add from 10.5.1.2 lookup 9001 prio 9001" in checked_cmds and
      "ip -6 rule add from %s lookup 9001 prio 9001" % LOCAL_V6 in checked_cmds, checked_cmds)

print("== default_metric: system default route on up, removed on down ==")
DATA_METRIC = 700
checked_cmds.clear(); tolerant_cmds.clear()
data = bearer.Bearer("rmnet4", [LOCAL_V6], 9001, default_metric=DATA_METRIC)
data.up()
check("main-table default via rmnet4 at metric 700",
      "ip -6 route replace default dev rmnet4 metric 700" in checked_cmds, checked_cmds)
data.down()
check("removed on teardown", "ip -6 route del default dev rmnet4 metric 700" in tolerant_cmds, tolerant_cmds)
checked_cmds.clear()
bearer.Bearer("rmnet5", [LOCAL_V6], IMS_TABLE).up()
check("no default route without default_metric (IMS)", not any("metric" in c for c in checked_cmds), checked_cmds)

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
