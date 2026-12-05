"""MCC/MNC -> operator name from mobile-broadband-provider-info (what ModemManager users read)."""
import xml.etree.ElementTree as ET

PROVIDERS_DB = "/usr/share/mobile-broadband-provider-info/serviceproviders.xml"


def operator_name(mcc, mnc, path=PROVIDERS_DB):
    """-> provider name for this PLMN, or None (unknown PLMN or no database).
    MVNOs share their host's PLMN (505/01: Aldi Mobile AU and Telstra, one network ID each).
    The network owner ranks first by network IDs listed, then by APNs (Telstra 5, Aldi 1)."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    best_name, best_rank = None, (0, 0)
    for provider in root.iter("provider"):
        networks = list(provider.iter("network-id"))
        if not any(n.get("mcc") == mcc and _same_mnc(n.get("mnc"), mnc) for n in networks):
            continue
        name = provider.find("name")
        rank = (len(networks), len(list(provider.iter("apn"))))
        if name is not None and name.text and rank > best_rank:
            best_name, best_rank = name.text.strip(), rank
    return best_name


def _same_mnc(a, b):
    """MNC '01', '1' and '001' are the same network."""
    return a is not None and b is not None and a.lstrip("0") == b.lstrip("0")
