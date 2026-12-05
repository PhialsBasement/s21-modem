"""Plumb one modem PDN onto its rmnet: the network-assigned address(es) plus source routing, so
anything sent from those addresses leaves through this bearer and nothing else does. The modem
assigns the addresses; nothing else on the system configures the rmnet."""
from iproute import run_checked, run_ignoring_errors

def iface_for_cid(cid):
    """rmnet <-> cid is rmnet(cid-1) (reversed from rild, confirmed on both slots)."""
    return "rmnet%d" % (cid - 1)

def _family(address):
    return "-6" if ":" in address else "-4"

def _prefix(address):
    return "/128" if ":" in address else "/32"

class Bearer:
    def __init__(self, iface, addresses, table, default_metric=None):
        """default_metric: also make this bearer the system's default route at that metric
        (main table), for the internet PDN; None keeps it to source-routed traffic only."""
        self.iface, self.addresses, self.table = iface, list(addresses), str(table)
        self.default_metric = default_metric

    def _default_route(self):
        return ["default", "dev", self.iface, "metric", str(self.default_metric)]

    def _rule(self, address):
        return ["from", address, "lookup", self.table, "prio", self.table]

    def up(self):
        """Raises if any step fails; call down() afterwards either way."""
        run_checked(["ip", "link", "set", "dev", self.iface, "up"])
        for address in self.addresses:
            nodad = ["nodad"] if ":" in address else []
            run_checked(["ip", "addr", "replace", address + _prefix(address), "dev", self.iface] + nodad)
        for address in self.addresses:
            family = _family(address)
            run_ignoring_errors(["ip", family, "rule", "del"] + self._rule(address))   # stale from an earlier run
            run_checked(["ip", family, "route", "replace", "default", "dev", self.iface, "table", self.table])
            run_checked(["ip", family, "rule", "add"] + self._rule(address))
            if self.default_metric is not None:
                run_checked(["ip", family, "route", "replace"] + self._default_route())

    def down(self):
        """Never raises: teardown."""
        for address in self.addresses:
            family = _family(address)
            if self.default_metric is not None:
                run_ignoring_errors(["ip", family, "route", "del"] + self._default_route())
            run_ignoring_errors(["ip", family, "rule", "del"] + self._rule(address))
            run_ignoring_errors(["ip", family, "route", "del", "default", "table", self.table])
            run_ignoring_errors(["ip", "addr", "del", address + _prefix(address), "dev", self.iface])
        run_ignoring_errors(["ip", "link", "set", "dev", self.iface, "down"])
