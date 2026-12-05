"""Export objects on D-Bus from ModemManager's own introspection XML (Gio), so every signature
matches what ModemManager clients (ModemManagerQt, libmm-glib) expect. Properties not set by
the bridge read as the zero value of their declared type."""
import os
from gi.repository import Gio, GLib

INTROSPECTION_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "introspection")
OBJECT_MANAGER_XML = """<node><interface name="org.freedesktop.DBus.ObjectManager">
  <method name="GetManagedObjects"><arg type="a{oa{sa{sv}}}" name="objects" direction="out"/></method>
  <signal name="InterfacesAdded"><arg type="o"/><arg type="a{sa{sv}}"/></signal>
  <signal name="InterfacesRemoved"><arg type="o"/><arg type="as"/></signal>
</interface></node>"""


def interface_info(name):
    """Gio.DBusInterfaceInfo for a ModemManager interface, from its shipped XML."""
    path = os.path.join(INTROSPECTION_DIR, name + ".xml")
    with open(path) as f:
        return Gio.DBusNodeInfo.new_for_xml(f.read()).lookup_interface(name)


def object_manager_info():
    return Gio.DBusNodeInfo.new_for_xml(OBJECT_MANAGER_XML).lookup_interface("org.freedesktop.DBus.ObjectManager")


def zero_value(signature):
    """Python value that GLib.Variant(signature, value) accepts as 'empty'."""
    if signature in ("s", "o", "g"):
        return "/" if signature == "o" else ""
    if signature == "b":
        return False
    if signature == "v":
        return GLib.Variant("s", "")
    if signature.startswith("a{"):
        return {}
    if signature == "ay":
        return b""
    if signature.startswith("a"):
        return []
    if signature.startswith("("):
        return tuple(zero_value(member) for member in split_signature(signature[1:-1]))
    return 0                                   # all integer types


def split_signature(signature):
    """'ubas(uu)' -> ['u', 'b', 'as', '(uu)']"""
    members, i = [], 0
    while i < len(signature):
        j = _complete_type_end(signature, i)
        members.append(signature[i:j])
        i = j
    return members


def _complete_type_end(signature, i):
    if signature[i] == "a":
        return _complete_type_end(signature, i + 1)
    if signature[i] in "({":
        close = ")" if signature[i] == "(" else "}"
        depth, j = 0, i
        while True:
            depth += signature[j] in "({"
            depth -= signature[j] in ")}"
            j += 1
            if depth == 0 and signature[j - 1] == close:
                return j
    return i + 1


class ExportedInterface:
    """One D-Bus interface on one object: its property values and method handlers."""

    def __init__(self, info, properties=None, methods=None):
        self.info = info
        self.signatures = {p.name: p.signature for p in info.properties}
        self.values = {name: zero_value(sig) for name, sig in self.signatures.items()}
        self.values.update(properties or {})
        self.methods = methods or {}

    def variant(self, name):
        return GLib.Variant(self.signatures[name], self.values[name])

    def all_variants(self):
        return {name: self.variant(name) for name in self.signatures}

    def update(self, properties):
        """Set new values. -> {name: variant} of the ones that actually changed."""
        changed = {}
        for name, value in properties.items():
            if self.values.get(name) != value:
                self.values[name] = value
                changed[name] = self.variant(name)
        return changed


class AsyncMethod:
    """Method handler that answers later: fn(invocation, *args) must call
    invocation.return_value(...) or invocation.return_dbus_error(...) itself."""

    def __init__(self, fn):
        self.fn = fn


class Exporter:
    """Registers ExportedInterfaces on a connection and answers calls for them."""

    def __init__(self, connection, unsupported_error):
        self.connection, self.unsupported_error = connection, unsupported_error
        self.objects = {}                       # path -> {interface name: ExportedInterface}
        self.registrations = {}                 # path -> [registration ids]

    def export(self, path, interface):
        self.objects.setdefault(path, {})[interface.info.name] = interface
        reg_id = self.connection.register_object(path, interface.info, self._call, self._get_property, None)
        self.registrations.setdefault(path, []).append(reg_id)

    def unexport(self, path):
        for reg_id in self.registrations.pop(path, []):
            self.connection.unregister_object(reg_id)
        self.objects.pop(path, None)

    def emit(self, path, interface_name, signal, signature, values):
        self.connection.emit_signal(None, path, interface_name, signal, GLib.Variant(signature, values))

    def update(self, path, interface_name, properties):
        changed = self.objects[path][interface_name].update(properties)
        if changed:
            self.connection.emit_signal(None, path, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                        GLib.Variant("(sa{sv}as)", (interface_name, changed, [])))
        return changed

    def managed_objects(self, under):
        """GetManagedObjects payload for every object below `under`."""
        return {path: {name: iface.all_variants() for name, iface in ifaces.items()}
                for path, ifaces in self.objects.items() if path.startswith(under + "/")}

    def _get_property(self, connection, sender, path, interface_name, name):
        return self.objects[path][interface_name].variant(name)

    def _call(self, connection, sender, path, interface_name, method, parameters, invocation):
        handler = self.objects[path][interface_name].methods.get(method)
        if handler is None:
            invocation.return_dbus_error(self.unsupported_error, "%s not supported by the S21 bridge" % method)
            return
        try:
            if isinstance(handler, AsyncMethod):
                handler.fn(invocation, *parameters.unpack())
                return
            result = handler(*parameters.unpack())
        except Exception as err:                       # report, never crash the bridge
            invocation.return_dbus_error(self.unsupported_error, repr(err))
            return
        invocation.return_value(result)
