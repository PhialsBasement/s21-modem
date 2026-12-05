#!/usr/bin/env python3
"""mm_bridge: present the S21's modem (driven by our stack through modemd) to the desktop as
ModemManager, so Plasma Mobile's cellular settings, dialer and SMS app can use it.

Owns org.freedesktop.ModemManager1 on the system bus (the real ModemManager must not run).
Manager + Modem + Modem3gpp + Signal + SIM (identity, registration, operator, signal),
Voice + Call (VoLTE calls) and Messaging + Sms (SMS over IMS) through ims_agent.

Run as root after s21-modem: mm_bridge.py [--slot 0]
"""
import argparse, fcntl, functools, signal, sys, traceback
import logts
logts.install()                     # before anything (imports included) can print to the log
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib
import ril4
from mmbridge import mm_enums as mm
from mmbridge import modem_model
from mmbridge.dbus_export import Exporter, ExportedInterface, interface_info, object_manager_info
from mmbridge.operators import operator_name
from mmbridge.voice import Voice
from mmbridge.messaging import Messaging
from mmbridge.data import MobileData
from ims_agent import ImsAgent
from ims_calls import RINGING_IN, REASON_INCOMING_NEW as CALL_REASON_INCOMING_NEW, REASON_TERMINATED as CALL_REASON_TERMINATED

print = functools.partial(print, flush=True)
POLL_S = 10
LOCK_PATH = "/run/s21-mmbridge.lock"
EXIT_MODEM_LOST = 1                 # non-zero: supervise-daemon respawns the bridge
RETRY_S = 5
TEST_RING_KEY, TEST_RING_NUMBER, TEST_RING_S = "test-ring", "101", 15   # SIGUSR1 test ring


def read_identity(ril):
    imsi = ril.get_imsi() or ""
    return modem_model.Identity(imei=ril.get_imei(), imsi=imsi, iccid=ril.get_iccid(),
                                version=ril.get_version(), operator_name=operator_name(imsi[:3], imsi[3:5]))


def read_status(ril):
    operator = ril.get_operator() or {}
    plmn = operator.get("plmn") or ""
    status = modem_model.Status(operator=operator, ps=ril.get_reg_state_domain(ril4.NET_DOMAIN_PS),
                                bars=ril.get_signal_bars(),
                                operator_name=operator_name(plmn[:3], plmn[3:]) if plmn else None)
    ril.unsol.clear()                        # unsolicited frames are not used yet; don't grow
    return status


class Bridge:
    def __init__(self, slot):
        self.slot, self.ril, self.exporter, self.state = slot, None, None, None
        self.voice = None

    def setup(self, connection):
        """Register objects on the bus connection; the ModemManager name is claimed only once the
        modem is fully exported (clients must never see a half-built modem)."""
        self.exporter = Exporter(connection, mm.ERROR_UNSUPPORTED)
        self.exporter.export(mm.MANAGER_PATH, ExportedInterface(
            interface_info(mm.IF_MANAGER), {"Version": mm.VERSION},
            {"ScanDevices": self.ok, "SetLogging": self.ok, "ReportKernelEvent": self.ok, "InhibitDevice": self.ok}))
        self.exporter.export(mm.MANAGER_PATH, ExportedInterface(
            object_manager_info(), methods={"GetManagedObjects": self.get_managed_objects}))
        GLib.idle_add(self.start_modem)

    def ok(self, *args):
        return None

    def get_managed_objects(self):
        """Modems only, as ModemManager does; SIMs are reached through Modem.Sim."""
        return GLib.Variant("(a{oa{sa{sv}}})", (self.exporter.managed_objects(mm.MODEM_PATH.rsplit("/", 1)[0]),))

    def start_modem(self):
        """Read identity and export the modem; retried until the modem answers."""
        try:
            self.ril = ril4.Ril4.open_slot(self.slot)
            identity = read_identity(self.ril)
            status = read_status(self.ril)
        except OSError as err:
            print("modem not ready (%r); retrying in %ds" % (err, RETRY_S))
            GLib.timeout_add_seconds(RETRY_S, self.start_modem)
            return False
        if not identity.imei:
            print("no IMEI yet; retrying in %ds" % RETRY_S)
            self.ril.close()
            GLib.timeout_add_seconds(RETRY_S, self.start_modem)
            return False
        # calls and SMS over IMS: the agent runs on its own thread; its events are handled here
        self.agent = ImsAgent(lambda kind, payload: GLib.idle_add(self.on_ims_event, kind, payload), self.slot)
        self.export_modem(identity, status)
        # Not DO_NOT_QUEUE: if another process holds the name, wait in the queue and take over when it goes.
        Gio.bus_own_name_on_connection(self.exporter.connection, mm.BUS_NAME, Gio.BusNameOwnerFlags.NONE,
                                       lambda *a: print("owns %s" % mm.BUS_NAME),
                                       lambda *a: print("%s held by another process; queued" % mm.BUS_NAME))
        self.agent.start()
        GLib.timeout_add_seconds(POLL_S, self.poll)
        return False

    def on_ims_event(self, kind, payload):
        """Main-loop side of an agent event; an exception here must be logged, not lost."""
        try:
            self.handle_ims_event(kind, payload)
        except Exception:
            print("ims event %s failed:\n%s" % (kind, traceback.format_exc()))
        return False

    def test_ring(self):
        """SIGUSR1: announce an incoming call exactly as a real one is announced (Voice call object,
        state ringing-in), so the desktop's real ringtone path runs; it ends after TEST_RING_S."""
        if self.voice is not None:
            print("test ring: incoming call for %d s" % TEST_RING_S)
            self.handle_ims_event("call_incoming", (TEST_RING_KEY, TEST_RING_NUMBER))
            self.handle_ims_event("call_state", (TEST_RING_KEY, mm.CALL_STATE_UNKNOWN, RINGING_IN, CALL_REASON_INCOMING_NEW))
            GLib.timeout_add_seconds(TEST_RING_S, self._end_test_ring)
        return True                                   # keep the signal handler

    def _end_test_ring(self):
        self.handle_ims_event("call_state", (TEST_RING_KEY, RINGING_IN, mm.CALL_STATE_TERMINATED, CALL_REASON_TERMINATED))
        return False

    def handle_ims_event(self, kind, payload):
        if kind == "registered":
            self.exporter.update(mm.MODEM_PATH, mm.IF_MODEM, {"OwnNumbers": [payload] if payload else []})
            print("IMS registered; own number %s" % ("known" if payload else "unknown"))
        elif kind == "unregistered":
            print("IMS registration dropped")
        elif kind == "call_incoming":
            self.voice.on_incoming(*payload)
        elif kind == "call_state":
            self.voice.on_state(*payload)
        elif kind == "sms_received":
            self.messaging.on_received(payload)
        elif kind == "sms_state":
            self.messaging.on_sent(*payload)

    def export_modem(self, identity, status):
        self.identity, self.status, self.state = identity, status, modem_model.modem_state(status)
        ex = self.exporter
        ex.export(mm.MODEM_PATH, ExportedInterface(interface_info(mm.IF_MODEM),
                  modem_model.modem_properties(identity, status),
                  {"Enable": self.enable, "ListBearers": lambda: GLib.Variant("(ao)", ([mm.BEARER_PATH],)),
                   "SetPowerState": self.ok}))
        ex.export(mm.MODEM_PATH, ExportedInterface(interface_info(mm.IF_3GPP),
                  modem_model.modem3gpp_properties(identity, status), {"Register": self.ok}))
        ex.export(mm.MODEM_PATH, ExportedInterface(interface_info(mm.IF_SIGNAL), methods={
                  "Setup": self.ok, "SetupThresholds": self.ok}))
        ex.export(mm.SIM_PATH, ExportedInterface(interface_info(mm.IF_SIM), modem_model.sim_properties(identity)))
        self.data = MobileData(ex, self.slot, self.simple_status, self.on_data_connected)
        self.voice = Voice(ex, self.agent)
        self.messaging = Messaging(ex, self.agent)
        # announce only now: clients (NetworkManager's Simple check) read the interface set once
        added = {name: iface.all_variants() for name, iface in ex.objects[mm.MODEM_PATH].items()}
        ex.connection.emit_signal(None, mm.MANAGER_PATH, mm.IF_OBJECT_MANAGER, "InterfacesAdded",
                                  GLib.Variant("(oa{sa{sv}})", (mm.MODEM_PATH, added)))
        print("modem exported: IMEI %s..., %s, state %d" % (identity.imei[:6], identity.operator_name, self.state))

    def enable(self, on):
        if on:
            self.ril.radio_on()
        return None

    def poll(self):
        try:
            self.status = read_status(self.ril)
        except ConnectionError as err:                 # modemd is gone (modem crash): restart clean
            print("lost the modem (%r); exiting so the service restarts the bridge" % err)
            self.modem_lost = True
            self.loop.quit()
            return False
        except OSError as err:
            print("poll failed: %r" % err)
            return True
        self.publish_status()
        return True

    def publish_status(self):
        props = modem_model.modem_properties(self.identity, self.status)
        if self.data.connected and props["State"] == mm.STATE_REGISTERED:
            props["State"] = mm.STATE_CONNECTED
        self.exporter.update(mm.MODEM_PATH, mm.IF_MODEM, props)
        self.exporter.update(mm.MODEM_PATH, mm.IF_3GPP, modem_model.modem3gpp_properties(self.identity, self.status))
        if props["State"] != self.state:
            self.exporter.emit(mm.MODEM_PATH, mm.IF_MODEM, "StateChanged", "(iiu)",
                               (self.state, props["State"], mm.STATE_CHANGE_REASON_UNKNOWN))
            self.state = props["State"]

    def on_data_connected(self, connected):
        self.publish_status()

    def simple_status(self):
        """Modem.Simple.GetStatus: the current modem/3GPP values as a{sv}."""
        modem = self.exporter.objects[mm.MODEM_PATH][mm.IF_MODEM]
        gpp = self.exporter.objects[mm.MODEM_PATH][mm.IF_3GPP]
        return {"state": GLib.Variant("u", max(0, modem.values["State"])),
                "signal-quality": modem.variant("SignalQuality"),
                "access-technologies": modem.variant("AccessTechnologies"),
                "m3gpp-registration-state": gpp.variant("RegistrationState"),
                "m3gpp-operator-code": gpp.variant("OperatorCode"),
                "m3gpp-operator-name": gpp.variant("OperatorName")}


def single_instance():
    """Exclusive lock held for the process lifetime, or None if another bridge holds it.
    D-Bus activation can start a second bridge during a restart; it must not stay around."""
    lock = open(LOCK_PATH, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return None
    return lock


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", type=int, choices=(0, 1), default=0)
    args = ap.parse_args()
    lock = single_instance()
    if lock is None:
        print("another mm_bridge is running; exiting")
        return
    bridge = Bridge(args.slot)
    bridge.loop = GLib.MainLoop()
    bridge.modem_lost = False
    bridge.setup(Gio.bus_get_sync(Gio.BusType.SYSTEM, None))
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, bridge.test_ring)
    bridge.loop.run()
    sys.exit(EXIT_MODEM_LOST if bridge.modem_lost else 0)


if __name__ == "__main__":
    main()
