"""ModemManager Simple + Bearer backed by data_session, so NetworkManager (Plasma's mobile-data
toggle) can bring the internet PDN up and down and configure rmnet4 itself."""
import threading, time
from gi.repository import GLib
import ril4
from data_session import DataSession
from mmbridge import mm_enums as mm
from mmbridge.dbus_export import AsyncMethod, ExportedInterface, interface_info


# NetworkManager refuses a static IPv6 bearer config without a gateway ("missing gateway"). rmnet is a
# NOARP point-to-point link, so any next hop leaves through it: use the conventional link-local one.
IPV6_P2P_GATEWAY = "fe80::1"
CONNECT_ATTEMPTS, CONNECT_RETRY_S = 3, 10


def ip_configs(info):
    """data-call info (ril4.parse_data_call_info) -> (Ip4Config, Ip6Config) as plain dicts.
    The modem hands out a single address per family on a point-to-point bearer: static, /32 or /128."""
    def config(address, dns, prefix):
        if not address:
            return {"method": mm.IP_METHOD_UNKNOWN}
        cfg = {"method": mm.IP_METHOD_STATIC, "address": address, "prefix": prefix}
        for i, server in enumerate(dns[:2], 1):
            cfg["dns%d" % i] = server
        return cfg
    ip4, ip6 = config(info.get("v4"), info.get("dns4", []), 32), config(info.get("v6"), info.get("dns6", []), 128)
    if info.get("v6"):
        ip6["gateway"] = IPV6_P2P_GATEWAY
    return ip4, ip6


def vardict(plain):
    """{'method': 2, 'address': 'x'} -> a{sv} values (u for ints, s for strings)."""
    return {k: GLib.Variant("u" if isinstance(v, int) else "s", v) for k, v in plain.items()}


class MobileData:
    def __init__(self, exporter, slot, status_fn, on_connected):
        """status_fn() -> a{sv} dict for Simple.GetStatus; on_connected(bool) when the bearer changes."""
        self.exporter, self.slot, self.status_fn, self.on_connected = exporter, slot, status_fn, on_connected
        self.session = None
        self.apn = None
        exporter.export(mm.MODEM_PATH, ExportedInterface(interface_info(mm.IF_SIMPLE), methods={
            "Connect": AsyncMethod(self.connect),
            "Disconnect": AsyncMethod(lambda invocation, path: self.disconnect(invocation)),
            "GetStatus": lambda: GLib.Variant("(a{sv})", (self.status_fn(),))}))
        exporter.export(mm.BEARER_PATH, ExportedInterface(interface_info(mm.IF_BEARER), {
            "Interface": mm.DATA_IFACE, "BearerType": mm.BEARER_TYPE_DEFAULT, "ProfileId": -1,
            "Ip4Config": {"method": GLib.Variant("u", mm.IP_METHOD_UNKNOWN)},
            "Ip6Config": {"method": GLib.Variant("u", mm.IP_METHOD_UNKNOWN)}}, {
            "Connect": AsyncMethod(lambda invocation: self.connect(invocation, {})),
            "Disconnect": AsyncMethod(self.disconnect)}))

    @property
    def connected(self):
        return self.session is not None

    def connect(self, invocation, properties):
        apn = properties.get("apn") or self.apn
        if self.connected:
            self._reply_connected(invocation)
            return
        threading.Thread(target=self._connect_worker, args=(invocation, apn), daemon=True, name="data-connect").start()

    def _connect_worker(self, invocation, apn):
        """Right after boot the modem's PDP side may not answer the first activation (seen live,
        same as IMS): retry here, so NetworkManager's few quick autoconnect tries don't run out."""
        session = error = None
        for attempt in range(1, CONNECT_ATTEMPTS + 1):
            session, error = self._try_connect(apn)
            if error is None:
                break
            print("data connect attempt %d failed: %s" % (attempt, error))
            if session:
                self._stop(session)
                session = None
            if attempt < CONNECT_ATTEMPTS:
                time.sleep(CONNECT_RETRY_S)
        GLib.idle_add(self._connected, invocation, session, error)

    def _try_connect(self, apn):
        """-> (session, None) when the PDN is up, else (session or None, error text)."""
        session = None
        try:
            session = DataSession(ril4.Ril4.open_slot(self.slot), apn=apn, plumb=False)
            if not session.start():
                return session, "the network did not bring up the internet PDN"
        except Exception as err:                       # report to the caller, keep the bridge up
            return session, repr(err)
        return session, None

    def _connected(self, invocation, session, error):
        if error:
            invocation.return_dbus_error(mm.ERROR_FAILED, error)
            return False
        self.session, self.apn = session, session.apn
        ip4, ip6 = ip_configs(session.info)
        self.exporter.update(mm.BEARER_PATH, mm.IF_BEARER, {
            "Connected": True, "Ip4Config": vardict(ip4), "Ip6Config": vardict(ip6),
            "Properties": {"apn": GLib.Variant("s", session.apn),
                           "ip-type": GLib.Variant("u", mm.IP_FAMILY_IPV4V6)}})
        self.on_connected(True)
        self._reply_connected(invocation)
        return False

    @staticmethod
    def _reply_connected(invocation):
        """Simple.Connect returns the bearer path; Bearer.Connect returns nothing."""
        if invocation.get_interface_name() == mm.IF_SIMPLE:
            invocation.return_value(GLib.Variant("(o)", (mm.BEARER_PATH,)))
        else:
            invocation.return_value(None)

    def disconnect(self, invocation):
        session, self.session = self.session, None
        self.exporter.update(mm.BEARER_PATH, mm.IF_BEARER, {
            "Connected": False, "Ip4Config": {"method": GLib.Variant("u", mm.IP_METHOD_UNKNOWN)},
            "Ip6Config": {"method": GLib.Variant("u", mm.IP_METHOD_UNKNOWN)}})
        self.on_connected(False)
        if session:
            threading.Thread(target=self._stop, args=(session,), daemon=True).start()
        invocation.return_value(None)

    @staticmethod
    def _stop(session):
        session.stop()
        session.ril.close()
