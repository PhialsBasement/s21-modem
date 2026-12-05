#!/usr/bin/env python3
"""Offline checks for IMS registration upkeep (TS 24.229 5.1.1.3-5.1.1.7): refresh timing, the
granted expiry, reg-event NOTIFY handling, and the refresh REGISTER itself. No device."""
import re, sys
sys.path.insert(0, ".")
import ims_reg_keeper as k, sip
from ims_register_ipsec import SecureRegistration

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)

OURS = "[2001:db8::5]:23425"                      # our registered contact host:port
OTHER = "[2001:db8::9]:5060"                      # another device registered to the same identity

print("== refresh timing (5.1.1.4.1) ==")
check("3600 s registration -> refresh after 3000 s (600 s before expiry)", k.refresh_delay_s(3600) == 3000)
check("1200 s registration -> refresh at half, 600 s", k.refresh_delay_s(1200) == 600)
check("600000 s subscription -> 599400 s", k.refresh_delay_s(600000) == 599400)

print("== granted expiry ==")
REG_200 = ("SIP/2.0 200 OK\r\nContact: <sip:x@%s>;expires=1800;+sip.instance=\"<urn:x>\", "
           "<sip:x@%s>;expires=3600\r\nExpires: 7200\r\n\r\n") % (OURS, OTHER)
check("our Contact's expires= wins over other contacts and Expires:", k.granted_expires(REG_200, OURS, 3600) == 1800)
check("no Contact expires -> Expires: header", k.granted_expires("SIP/2.0 200 OK\r\nExpires: 900\r\n\r\n", OURS, 3600) == 900)
check("nothing granted -> the requested value", k.granted_expires("SIP/2.0 200 OK\r\n\r\n", OURS, 3600) == 3600)

print("== reg-event NOTIFY (5.1.1.5 / 5.1.1.7) ==")
def notify(reg_state, contacts):
    body = '<reginfo xmlns="urn:ietf:params:xml:ns:reginfo" version="1" state="partial">' \
           '<registration aor="sip:x@example" id="r1" state="%s">' % reg_state
    for uri, state, event, expires in contacts:
        body += '<contact id="c" state="%s" event="%s"%s><uri>sip:x@%s</uri></contact>' % (
            state, event, ' expires="%d"' % expires if expires else "", uri)
    body += "</registration></reginfo>"
    return "NOTIFY sip:x@%s SIP/2.0\r\nEvent: reg\r\nSubscription-State: active\r\n\r\n%s" % (OURS, body)

check("our contact active/registered -> nothing", k.notify_action(notify("active", [(OURS, "active", "registered", 3600)]), OURS) is None)
check("our contact deactivated -> re-register",
      k.notify_action(notify("active", [(OURS, "terminated", "deactivated", 0)]), OURS) == k.REREGISTER)
check("our contact shortened (network re-authentication) -> re-register",
      k.notify_action(notify("active", [(OURS, "active", "shortened", 200)]), OURS) == k.REREGISTER)
check("whole registration terminated -> re-register",
      k.notify_action(notify("terminated", [(OURS, "terminated", "rejected", 0)]), OURS) == k.REREGISTER)
check("another device's contact deactivated -> nothing for us",
      k.notify_action(notify("active", [(OURS, "active", "registered", 3600), (OTHER, "terminated", "deactivated", 0)]), OURS) is None)

print("== keeper timers ==")
keeper = k.RegistrationKeeper(3600)
REGISTERED_AT_S = 1000
keeper.registered(REG_200, OURS, REGISTERED_AT_S)
check("refresh not due before 5 min", not keeper.register_due(REGISTERED_AT_S + k.REREGISTER_EVERY_S - 1))
check("refresh due every 5 min (well inside the 1800 s grant)", keeper.register_due(REGISTERED_AT_S + k.REREGISTER_EVERY_S))
short = k.RegistrationKeeper(3600)
short.registered("SIP/2.0 200 OK\r\nExpires: 400\r\n\r\n", OURS, 0)
check("a 400 s grant refreshes at half (200 s), before 5 min", short.register_due(200) and not short.register_due(199))
check("expired at 1800 s", keeper.expired(REGISTERED_AT_S + 1800) and not keeper.expired(REGISTERED_AT_S + 1799))
keeper.subscribed("SIP/2.0 200 OK\r\nExpires: 3600\r\n\r\n", REGISTERED_AT_S)
check("subscription refresh from the granted Expires", keeper.subscribe_due(REGISTERED_AT_S + 3000) and not keeper.subscribe_due(REGISTERED_AT_S + 2999))

print("== refresh REGISTER ==")
reg = SecureRegistration(ril=None, impi="imsi@ims.example", impu="sip:imsi@ims.example", home="ims.example",
                         local_ip="2001:db8::5", pcscf="2001:db8::1", log=lambda *a: None)
reg.local_port = 23425
reg.dialog = sip.new_dialog(reg.impu, reg.home, reg.local_ip, reg.local_port, transport="TCP")
reg.dialog["cseq"] = 2                                       # the initial REGISTER pair used 1 and 2
reg.challenge = {"realm": "ims.example", "nonce": "bm9uY2U=", "qop": "auth", "algorithm": "AKAv1-MD5"}
reg.res = bytes(8)
reg.sec_client, reg.sec_verify = "ipsec-3gpp;alg=hmac-sha-1-96", "ipsec-3gpp;alg=hmac-sha-1-96;port-s=10100"
request = reg.refresh_request()
check("same Call-ID as the registration", sip._hdr(request, "Call-ID") == reg.dialog["call_id"])
check("CSeq 3 REGISTER", sip._hdr(request, "CSeq") == "3 REGISTER")
check("Authorization reuses the nonce with the next nonce count (nc=00000002)",
      'nonce="bm9uY2U="' in sip._hdr(request, "Authorization") and "nc=00000002" in sip._hdr(request, "Authorization"))
check("protected: Security-Verify echoed", sip._hdr(request, "Security-Verify") == reg.sec_verify)
check("contact_hostport is our registered contact", reg.contact_hostport == OURS)
check("a 200 to the refresh replaces reg_200", reg.refreshed(REG_200) and reg.reg_200 == REG_200)
check("a 401 to the refresh is reported", not reg.refreshed("SIP/2.0 401 Unauthorized\r\n\r\n"))

print("== reg-event SUBSCRIBE on a protected session ==")
sub = sip.build_subscribe(reg.dialog, k.SUBSCRIBE_EXPIRES_S, route="<sip:[2001:db8::1]:10100;lr>",
                          aor="sip:+61400000000@ims.example", extra_headers=["Security-Verify: " + reg.sec_verify])
check("SUBSCRIBE carries Event reg, Expires 600000 and the sec-agree header",
      sip._hdr(sub, "Event") == "reg" and sip._hdr(sub, "Expires") == "600000"
      and sip._hdr(sub, "Security-Verify") == reg.sec_verify and sub.endswith("Content-Length: 0\r\n\r\n"))

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
