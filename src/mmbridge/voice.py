"""ModemManager Voice + Call objects backed by the IMS agent (dialer: plasma-dialer)."""
import itertools
from gi.repository import GLib
from mmbridge import mm_enums as mm
from mmbridge.dbus_export import ExportedInterface, interface_info


class Voice:
    def __init__(self, exporter, agent):
        self.exporter, self.agent = exporter, agent
        self.paths = itertools.count(0)
        self.calls = {}                       # agent key -> call path (MO calls use the path as key)
        self.started = set()                  # keys already dialled
        exporter.export(mm.MODEM_PATH, ExportedInterface(interface_info(mm.IF_VOICE), {"Calls": [], "EmergencyOnly": False}, {
            "ListCalls": self.list_calls, "CreateCall": self.create_call, "DeleteCall": self.delete_call,
            "HangupAll": self.hangup_all}))

    def list_calls(self):
        return GLib.Variant("(ao)", (sorted(set(self.calls.values())),))

    def create_call(self, properties):
        path = self._new_call(mm.CALL_DIRECTION_OUTGOING, properties.get("number", ""), key=None)
        return GLib.Variant("(o)", (path,))

    def delete_call(self, path):
        key = next((k for k, p in self.calls.items() if p == path), None)
        if key is None:
            raise ValueError("no such call %s" % path)
        self.agent.hangup(key)
        del self.calls[key]
        self.exporter.unexport(path)
        self._publish()
        self.exporter.emit(mm.MODEM_PATH, mm.IF_VOICE, "CallDeleted", "(o)", (path,))

    def hangup_all(self):
        for key in list(self.calls):
            self.agent.hangup(key)

    # ---- agent events (main loop) ----
    def on_incoming(self, key, number):
        self._new_call(mm.CALL_DIRECTION_INCOMING, number, key=key)

    def on_state(self, key, old, new, reason):
        path = self.calls.get(key)
        if path is None:
            return
        self.exporter.update(path, mm.IF_CALL, {"State": new, "StateReason": reason})
        self.exporter.emit(path, mm.IF_CALL, "StateChanged", "(iiu)", (old, new, reason))

    def _new_call(self, direction, number, key):
        path = mm.CALL_PATH_PREFIX + str(next(self.paths))
        key = key or path
        self.calls[key] = path
        self.exporter.export(path, ExportedInterface(interface_info(mm.IF_CALL), {
            "State": mm.CALL_STATE_UNKNOWN, "StateReason": mm.CALL_REASON_UNKNOWN,
            "Direction": direction, "Number": number}, {
            "Start": lambda: self._start(key, number),
            "Accept": lambda: self.agent.accept(key),
            "Hangup": lambda: self.agent.hangup(key),
            "SendDtmf": lambda digits: self.agent.send_dtmf(key, digits)}))
        self._publish()
        self.exporter.emit(mm.MODEM_PATH, mm.IF_VOICE, "CallAdded", "(o)", (path,))
        return path

    def _start(self, key, number):
        """Start dials once: Plasma's modem-daemon Starts every new outgoing call itself, so a
        client's own Start arrives as a second one for the same call."""
        if key in self.started:
            return
        self.started.add(key)
        self.agent.dial(key, number)

    def _publish(self):
        self.exporter.update(mm.MODEM_PATH, mm.IF_VOICE, {"Calls": sorted(set(self.calls.values()))})
