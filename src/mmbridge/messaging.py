"""ModemManager Messaging + Sms objects backed by SMS over IMS (SMS app: Spacebar)."""
import datetime, itertools
from gi.repository import GLib
from mmbridge import mm_enums as mm
from mmbridge.dbus_export import AsyncMethod, ExportedInterface, interface_info


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")


class Messaging:
    def __init__(self, exporter, agent):
        self.exporter, self.agent = exporter, agent
        self.paths = itertools.count(0)
        self.messages = []                     # SMS object paths
        self.pending_send = {}                 # path -> D-Bus invocation waiting for the submit report
        exporter.export(mm.MODEM_PATH, ExportedInterface(interface_info(mm.IF_MESSAGING), {
            "Messages": [], "SupportedStorages": [mm.SMS_STORAGE_ME], "DefaultStorage": mm.SMS_STORAGE_ME}, {
            "List": lambda: GLib.Variant("(ao)", (list(self.messages),)),
            "Create": self.create, "Delete": self.delete}))

    def create(self, properties):
        path = self._new_sms({"State": mm.SMS_STATE_UNKNOWN, "PduType": mm.SMS_PDU_SUBMIT,
                              "Number": properties.get("number", ""), "Text": properties.get("text", ""),
                              "Storage": mm.SMS_STORAGE_ME,
                              "DeliveryReportRequest": bool(properties.get("delivery-report-request", False))},
                             received=False)
        return GLib.Variant("(o)", (path,))

    def delete(self, path):
        if path not in self.messages:
            raise ValueError("no such message %s" % path)
        self.messages.remove(path)
        self.exporter.unexport(path)
        self._publish()
        self.exporter.emit(mm.MODEM_PATH, mm.IF_MESSAGING, "Deleted", "(o)", (path,))

    def send(self, invocation, path):
        values = self.exporter.objects[path][mm.IF_SMS].values
        self.exporter.update(path, mm.IF_SMS, {"State": mm.SMS_STATE_SENDING})
        self.pending_send[path] = invocation
        self.agent.send_sms(path, values["Number"], values["Text"])

    # ---- agent events (main loop) ----
    def on_received(self, sms):
        self._new_sms({"State": mm.SMS_STATE_RECEIVED, "PduType": mm.SMS_PDU_DELIVER,
                       "Number": sms.get("sender") or "", "Text": sms.get("text") or "",
                       "Timestamp": now_iso(), "Storage": mm.SMS_STORAGE_ME}, received=True)

    def on_sent(self, path, ok):
        invocation = self.pending_send.pop(path, None)
        if path in self.messages:
            self.exporter.update(path, mm.IF_SMS, {"State": mm.SMS_STATE_SENT if ok else mm.SMS_STATE_UNKNOWN})
        if invocation is None:
            return
        if ok:
            invocation.return_value(None)
        else:
            invocation.return_dbus_error(mm.ERROR_FAILED, "the SMS centre did not accept the message")

    def _new_sms(self, properties, received):
        path = mm.SMS_PATH_PREFIX + str(next(self.paths))
        self.exporter.export(path, ExportedInterface(interface_info(mm.IF_SMS), properties, {
            "Send": AsyncMethod(lambda invocation: self.send(invocation, path)),
            "Store": lambda storage: None}))
        self.messages.append(path)
        self._publish()
        self.exporter.emit(mm.MODEM_PATH, mm.IF_MESSAGING, "Added", "(ob)", (path, received))
        return path

    def _publish(self):
        self.exporter.update(mm.MODEM_PATH, mm.IF_MESSAGING, {"Messages": list(self.messages)})
