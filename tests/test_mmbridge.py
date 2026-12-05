#!/usr/bin/env python3
"""Offline checks for the ModemManager bridge: IPC decoders on payloads captured live from the
phone (2026-12-04, registered on Telstra), the IPC -> ModemManager property mapping, D-Bus
signature zero-values, and the operator-name lookup. No device, no bus."""
import os, sys, tempfile
sys.path.insert(0, ".")
import ril4
from mmbridge import mm_enums as mm, modem_model
from mmbridge.dbus_export import ExportedInterface, interface_info, split_signature, zero_value
from mmbridge.operators import operator_name

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)

def payload(hexstr):
    """Frame hex as printed by the live probe -> payload (bytes after the 7-byte header)."""
    return bytes.fromhex(hexstr)[7:]

print("== decoders on live payloads ==")
LIVE_OPERATOR = payload("39 00 d7 01 08 03 02 05 02 21 35 30 35 30 31 23 00 00 00 29 5d d2 07 12 20 ff 00 00 ff 00 00 a9 00")
LIVE_REG_PS = payload("1b 00 d9 03 08 05 02 21 03 02 00 00 00 29 5d d2 07 00 12 20 01 01 00 a9 00 00 00")
LIVE_REG_UNREGISTERED = bytes.fromhex("21 00 05 00 00 00 00 00 00 00 00 fe ff 02 02 00 00 00 00 00")
LIVE_ICONS = payload("13 00 da 04 07 01 02 ff 00 00 00 63 5a 09 8c 00 0a 04 00")
LIVE_VERSION = b"\x9fG998BXXS9EWJO" + b"\x00" * 19 + b"REV0.5" + b"\x00" * 20 + b"GM\x97$9 \xd0YG20210619" + \
    b"\x00" * 20 + b"SM-G998BZKFXSA" + b"\x00" * 18 + b"QB25293233" + b"\x00" * 40 + b"SHANNON5123AP\x00\x00\x00"
op = ril4.parse_operator(LIVE_OPERATOR)
check("operator: PLMN 50501, LTE, registered home", op == {"reg_state": ril4.NET_REG_HOME, "rat": ril4.NET_RAT_LTE, "plmn": "50501"}, op)
ps = ril4.parse_reg_state(LIVE_REG_PS)
check("PS reg: LTE, PS domain, home", ps == {"rat": ril4.NET_RAT_LTE, "domain": ril4.NET_DOMAIN_PS, "reg_state": ril4.NET_REG_HOME}, ps)
check("before attach reads 'unknown' (0x05)", ril4.parse_reg_state(LIVE_REG_UNREGISTERED)["reg_state"] == ril4.NET_REG_UNKNOWN)
check("signal bars from DISP icon info = 4", ril4.parse_icon_bars(LIVE_ICONS) == 4)
ver = ril4.parse_version(LIVE_VERSION)
check("version fields", ver == {"revision": "G998BXXS9EWJO", "hardware": "REV0.5", "model": "SM-G998BZKFXSA",
                                "chipset": "SHANNON5123AP"}, ver)
check("ICCID swapped BCD, F filler dropped", ril4.swapped_bcd(bytes.fromhex("98 61 10 32 54 76 98 10 32 f4")) == "8916012345678901234")

print("== IPC -> ModemManager mapping ==")
identity = modem_model.Identity("490154203237518", "505014123456818", "8961", ver, "Telstra")
registered = modem_model.Status(op, ps, 4, operator_name="Telstra")
props = modem_model.modem_properties(identity, registered)
check("registered -> MM state REGISTERED (8)", props["State"] == mm.STATE_REGISTERED)
check("LTE access technology bit", props["AccessTechnologies"] == mm.ACCESS_TECH_LTE)
check("4 bars -> 100% signal, recent", props["SignalQuality"] == (100, True))
gpp = modem_model.modem3gpp_properties(identity, registered)
check("3GPP: home, 50501 Telstra, PS attached", (gpp["RegistrationState"], gpp["OperatorCode"], gpp["OperatorName"],
      gpp["PacketServiceState"]) == (mm.REG_HOME, "50501", "Telstra", mm.PS_ATTACHED), gpp)
searching = modem_model.Status({"reg_state": ril4.NET_REG_UNKNOWN, "rat": ril4.NET_RAT_LTE, "plmn": "50501"}, {}, None)
check("unregistered: no operator shown, ENABLED, no access tech",
      modem_model.modem3gpp_properties(identity, searching)["OperatorCode"] == "" and
      modem_model.modem_properties(identity, searching)["State"] == mm.STATE_ENABLED and
      modem_model.modem_properties(identity, searching)["AccessTechnologies"] == mm.ACCESS_TECH_UNKNOWN)
sim = modem_model.sim_properties(identity)
check("SIM: home operator 50501 from the IMSI", sim["OperatorIdentifier"] == "50501" and sim["Imsi"] == identity.imsi)

print("== every mapped property exists in ModemManager's XML with a matching type ==")
for iface_name, values in ((mm.IF_MODEM, props), (mm.IF_3GPP, gpp), (mm.IF_SIM, sim)):
    exported = ExportedInterface(interface_info(iface_name), values)
    unknown = [k for k in values if k not in exported.signatures]
    check("%s: no unknown property names" % iface_name.split(".")[-1], unknown == [], unknown)
    try:
        exported.all_variants(); typed_ok = None
    except (TypeError, ValueError) as err:
        typed_ok = err
    check("%s: all values build variants of the declared type" % iface_name.split(".")[-1], typed_ok is None, typed_ok)

print("== signature helpers ==")
check("split 'ubas(uu)a{sv}'", split_signature("ubas(uu)a{sv}") == ["u", "b", "as", "(uu)", "a{sv}"])
check("zero of (ub) is (0, False)", zero_value("(ub)") == (0, False))
check("zero of a(su) is []", zero_value("a(su)") == [])

print("== operator name from mobile-broadband-provider-info ==")
db = os.path.join(tempfile.mkdtemp(), "sp.xml")
# the phone's real database lists the MVNO first: <provider>Aldi Mobile AU</provider> on 505/01 only
# as in the real file: one network ID each; Telstra has more APNs
open(db, "w").write('<serviceproviders><country code="au">'
                    '<provider><name>Aldi Mobile AU</name><gsm><network-id mcc="505" mnc="01"/>'
                    '<apn value="mdata.net.au"/></gsm></provider>'
                    '<provider><name>Telstra</name><gsm><network-id mcc="505" mnc="01"/>'
                    '<apn value="telstra.wap"/><apn value="telstra.internet"/></gsm></provider>'
                    '</country></serviceproviders>')
check("505/01 -> Telstra, not the MVNO listed first", operator_name("505", "01", db) == "Telstra",
      operator_name("505", "01", db))
check("MNC '1' matches '01'", operator_name("505", "1", db) == "Telstra")
check("unknown PLMN -> None", operator_name("999", "99", db) is None)

print("== mobile data: data-call info -> NetworkManager IP configs ==")
from mmbridge.data import ip_configs
TELSTRA_V6_ONLY = {"v4": None, "dns4": ["101.168.244.103"], "v6": "2001:8004:caf:f974:708b:2187:6a79:e712",
                   "dns6": ["2001:8004:2c42:b16::1", "2001:8004:2d43:c00::"]}       # live, 2026-12-04
ip4, ip6 = ip_configs(TELSTRA_V6_ONLY)
check("IPv6-only PDN: IPv4 method unknown (NM skips it)", ip4 == {"method": mm.IP_METHOD_UNKNOWN}, ip4)
check("IPv6: static /128, both DNS servers, link-local gateway (NM requires one)",
      ip6 == {"method": mm.IP_METHOD_STATIC, "address": TELSTRA_V6_ONLY["v6"], "prefix": 128,
              "dns1": "2001:8004:2c42:b16::1", "dns2": "2001:8004:2d43:c00::", "gateway": "fe80::1"}, ip6)
ip4, ip6 = ip_configs({"v4": "10.5.1.2", "dns4": ["10.0.0.1"], "v6": None, "dns6": []})
check("IPv4: static /32 with its DNS", ip4 == {"method": mm.IP_METHOD_STATIC, "address": "10.5.1.2", "prefix": 32,
      "dns1": "10.0.0.1"}, ip4)
check("modem lists rmnet4 as its NET port and the bearer",
      (mm.DATA_IFACE, mm.PORT_NET) in props["Ports"] and props["Bearers"] == [mm.BEARER_PATH])

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
