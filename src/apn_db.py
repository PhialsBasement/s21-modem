#!/usr/bin/env python3
"""MCC/MNC -> APN from a carrier-APN database (the standard mechanism: Android's
apns-conf.xml / ModemManager's mobile-broadband-provider-info). The SIM's MCC/MNC
selects the row; nothing carrier-specific is hardcoded. Default DB path is the one
present on this device; override with env APN_DB or the `path` arg (e.g. on Manjaro,
ship serviceproviders.xml and point here)."""
import re, os

DEFAULT_DB = os.environ.get("APN_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "apns-conf.xml"))

def _blocks(path):
    data = open(path, errors="replace").read()
    for m in re.finditer(r"<apn\b(.*?)/>", data, re.S):
        blk = m.group(1)
        g = lambda k: (re.search(r'%s="([^"]*)"' % k, blk) or [None, None])[1] if re.search(r'%s="([^"]*)"' % k, blk) else None
        yield {"carrier": g("carrier"), "mcc": g("mcc"), "mnc": g("mnc"),
               "apn": g("apn"), "type": (g("type") or "").lower()}

def _mnc_match(a, want):
    if a is None: return False
    return a == want or a.lstrip("0") == want.lstrip("0") or a.zfill(3) == want.zfill(3) or a.zfill(2) == want.zfill(2)

def lookup_apn(mcc, mnc, kind="default", path=None):
    """Return the APN for this PLMN. kind='default' -> the main internet APN; kind='ims' -> IMS.
    The `type` field is unreliable across DB variants (numeric here), so internet is identified
    structurally: the first non-empty APN that isn't an ims/mms/vas/supl/share/xcap profile."""
    path = path or DEFAULT_DB
    rows = [b for b in _blocks(path) if b["mcc"] == mcc and _mnc_match(b["mnc"], mnc)]
    if kind == "ims":
        for b in rows:
            if b["apn"] and (b["apn"].lower() == "ims" or "ims" in (b["carrier"] or "").lower()):
                return b["apn"]
        return "ims"
    aux = ("ims", "mms", "vas", "supl", "xcap", "share", "emergency", "sos", "xkpvno")
    for b in rows:
        apn = (b["apn"] or "").strip(); car = (b["carrier"] or "").lower()
        if not apn:
            continue
        low = apn.lower()
        if any(x in low for x in ("ims", "mms", "vas", "supl", "share", "xcap")):
            continue
        if any(x in car for x in ("ims", "mms", "vas", "supl", "share", "xcap")):
            continue
        return apn
    return None

if __name__ == "__main__":
    import sys
    mcc, mnc = (sys.argv[1], sys.argv[2]) if len(sys.argv) > 2 else ("454", "03")
    print("default/internet APN for %s/%s -> %r" % (mcc, mnc, lookup_apn(mcc, mnc)))
    print("ims APN -> %r" % lookup_apn(mcc, mnc, "ims"))
    print("all rows:")
    for b in _blocks(DEFAULT_DB):
        if b["mcc"] == mcc and _mnc_match(b["mnc"], mnc):
            print("   ", b["carrier"], "| apn=%r type=%r" % (b["apn"], b["type"]))
