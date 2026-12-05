"""Map readings from our modem stack to ModemManager property values. Pure: no I/O, no D-Bus.

Identity (read once): imei, imsi, iccid, version dict, home operator name (from the SIM).
Status (polled): operator dict (reg_state, rat, plmn), PS reg dict, signal bars, serving name.
"""
import hashlib
import ril4
from mmbridge import mm_enums as mm

REG_STATE_MAP = {
    ril4.NET_REG_NONE: mm.REG_IDLE,
    ril4.NET_REG_HOME: mm.REG_HOME,
    ril4.NET_REG_SEARCHING: mm.REG_SEARCHING,
    ril4.NET_REG_EMERGENCY: mm.REG_DENIED,
    ril4.NET_REG_UNKNOWN: mm.REG_UNKNOWN,
    ril4.NET_REG_ROAMING: mm.REG_ROAMING,
}
REGISTERED = (mm.REG_HOME, mm.REG_ROAMING)
PERCENT_PER_BAR = 100 // ril4.DISP_BARS_MAX


class Identity:
    def __init__(self, imei, imsi, iccid, version, operator_name):
        self.imei, self.imsi, self.iccid = imei or "", imsi or "", iccid or ""
        self.version = version or {}
        self.operator_name = operator_name or ""


class Status:
    def __init__(self, operator=None, ps=None, bars=None, operator_name=None):
        """operator_name: name of the SERVING network (differs from the SIM's when roaming)."""
        self.operator, self.ps, self.bars = operator or {}, ps or {}, bars
        self.operator_name = operator_name or ""


def registration(status):
    return REG_STATE_MAP.get(status.operator.get("reg_state"), mm.REG_UNKNOWN)


def modem_state(status):
    reg = registration(status)
    if reg in REGISTERED:
        return mm.STATE_REGISTERED
    if reg == mm.REG_SEARCHING:
        return mm.STATE_SEARCHING
    return mm.STATE_ENABLED


def access_tech(status):
    registered = registration(status) in REGISTERED
    return mm.ACCESS_TECH_LTE if registered and status.operator.get("rat") == ril4.NET_RAT_LTE else mm.ACCESS_TECH_UNKNOWN


def signal_quality(status):
    """(percent, recent)."""
    if status.bars is None:
        return (0, False)
    return (min(100, status.bars * PERCENT_PER_BAR), True)


def packet_service(status):
    ps_reg = REG_STATE_MAP.get(status.ps.get("reg_state"))
    if ps_reg is None:
        return mm.PS_UNKNOWN
    return mm.PS_ATTACHED if ps_reg in REGISTERED else mm.PS_DETACHED


def modem_properties(identity, status):
    v = identity.version
    caps = mm.CAP_GSM_UMTS | mm.CAP_LTE
    return {
        "Sim": mm.SIM_PATH, "SimSlots": [], "PrimarySimSlot": 0, "Bearers": [mm.BEARER_PATH],
        "SupportedCapabilities": [caps], "CurrentCapabilities": caps,
        "MaxBearers": 1, "MaxActiveBearers": 1,
        "Manufacturer": "Samsung", "Model": v.get("model", ""), "Revision": v.get("revision", ""),
        "HardwareRevision": v.get("hardware", ""),
        "DeviceIdentifier": hashlib.sha1(identity.imei.encode()).hexdigest(),
        "Device": "/sys/devices/platform/cpif", "Physdev": "/sys/devices/platform/cpif",
        "Drivers": ["cpif"], "Plugin": "s21-ipc", "PrimaryPort": "umts_ipc0",
        "Ports": [("umts_ipc0", mm.PORT_UNKNOWN), (mm.DATA_IFACE, mm.PORT_NET)],
        "EquipmentIdentifier": identity.imei, "UnlockRequired": mm.LOCK_NONE,
        "State": modem_state(status), "AccessTechnologies": access_tech(status),
        "SignalQuality": signal_quality(status), "PowerState": mm.POWER_ON,
        "SupportedModes": [(mm.MODE_4G, mm.MODE_NONE)], "CurrentModes": (mm.MODE_4G, mm.MODE_NONE),
        "SupportedIpFamilies": mm.IP_FAMILY_ALL,
    }


def modem3gpp_properties(identity, status):
    registered = registration(status) in REGISTERED
    return {
        "Imei": identity.imei, "RegistrationState": registration(status),
        "OperatorCode": (status.operator.get("plmn") or "") if registered else "",
        "OperatorName": status.operator_name if registered else "",
        "InitialEpsBearer": mm.NO_PATH, "PacketServiceState": packet_service(status),
    }


def sim_properties(identity):
    return {
        "Active": True, "SimIdentifier": identity.iccid, "Imsi": identity.imsi,
        "OperatorIdentifier": identity.imsi[:5], "OperatorName": identity.operator_name,
        "SimType": mm.SIM_TYPE_PHYSICAL, "Removability": mm.SIM_REMOVABLE,
    }
