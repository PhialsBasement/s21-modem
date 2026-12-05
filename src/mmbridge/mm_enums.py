"""ModemManager enum values used by the bridge (ModemManager-enums.h, 1.24)."""

MANAGER_PATH = "/org/freedesktop/ModemManager1"
MODEM_PATH = "/org/freedesktop/ModemManager1/Modem/0"
SIM_PATH = "/org/freedesktop/ModemManager1/SIM/0"
NO_PATH = "/"
BUS_NAME = "org.freedesktop.ModemManager1"
VERSION = "1.24.0-s21bridge"

IF_MANAGER = "org.freedesktop.ModemManager1"
IF_MODEM = "org.freedesktop.ModemManager1.Modem"
IF_3GPP = "org.freedesktop.ModemManager1.Modem.Modem3gpp"
IF_SIGNAL = "org.freedesktop.ModemManager1.Modem.Signal"
IF_SIM = "org.freedesktop.ModemManager1.Sim"
IF_OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
IF_PROPERTIES = "org.freedesktop.DBus.Properties"

ERROR_UNSUPPORTED = "org.freedesktop.ModemManager1.Error.Core.Unsupported"

# MMModemState
STATE_ENABLED, STATE_SEARCHING, STATE_REGISTERED = 6, 7, 8
# MMModemStateChangeReason
STATE_CHANGE_REASON_UNKNOWN = 0
# MMModemCapability
CAP_GSM_UMTS, CAP_LTE = 1 << 2, 1 << 3
# MMModemAccessTechnology
ACCESS_TECH_UNKNOWN, ACCESS_TECH_LTE = 0, 1 << 14
# MMModemMode
MODE_4G, MODE_NONE = 1 << 3, 0
# MMModemLock
LOCK_NONE = 1
# MMModemPowerState
POWER_ON = 3
# MMModemPortType
PORT_UNKNOWN = 1
# MMBearerIpFamily
IP_FAMILY_ALL = 1 | 2 | 4
# MMModem3gppRegistrationState
REG_IDLE, REG_HOME, REG_SEARCHING, REG_DENIED, REG_UNKNOWN, REG_ROAMING = 0, 1, 2, 3, 4, 5
# MMModem3gppPacketServiceState
PS_UNKNOWN, PS_DETACHED, PS_ATTACHED = 0, 1, 2
# MMSimType / MMSimRemovability
SIM_TYPE_PHYSICAL, SIM_REMOVABLE = 1, 1

IF_VOICE = "org.freedesktop.ModemManager1.Modem.Voice"
IF_CALL = "org.freedesktop.ModemManager1.Call"
IF_MESSAGING = "org.freedesktop.ModemManager1.Modem.Messaging"
IF_SMS = "org.freedesktop.ModemManager1.Sms"
CALL_PATH_PREFIX = "/org/freedesktop/ModemManager1/Call/"
SMS_PATH_PREFIX = "/org/freedesktop/ModemManager1/SMS/"
ERROR_FAILED = "org.freedesktop.ModemManager1.Error.Core.Failed"
# MMCallState / MMCallStateReason / MMCallDirection (ims_calls uses the same state values)
CALL_STATE_UNKNOWN, CALL_STATE_TERMINATED = 0, 7
CALL_REASON_UNKNOWN = 0
CALL_DIRECTION_INCOMING, CALL_DIRECTION_OUTGOING = 1, 2
# MMSmsState / MMSmsPduType / MMSmsStorage
SMS_STATE_UNKNOWN, SMS_STATE_RECEIVED, SMS_STATE_SENDING, SMS_STATE_SENT = 0, 3, 4, 5
SMS_PDU_DELIVER, SMS_PDU_SUBMIT = 1, 2
SMS_STORAGE_ME = 2

IF_SIMPLE = "org.freedesktop.ModemManager1.Modem.Simple"
IF_BEARER = "org.freedesktop.ModemManager1.Bearer"
BEARER_PATH = "/org/freedesktop/ModemManager1/Bearer/0"
DATA_IFACE = "rmnet4"                    # internet PDN, cid 5 -> rmnet(cid-1)
STATE_CONNECTING, STATE_CONNECTED = 10, 11
PORT_NET = 2
# MMBearerIpMethod / MMBearerType / MMBearerIpFamily
IP_METHOD_UNKNOWN, IP_METHOD_STATIC = 0, 2
BEARER_TYPE_DEFAULT = 1
IP_FAMILY_IPV4, IP_FAMILY_IPV6, IP_FAMILY_IPV4V6 = 1, 2, 4
