#!/usr/bin/env python3
"""Mobile data on the modem's internet PDN, owned by our stack: enable data, (re)activate the
internet context with the carrier-DB APN, plumb its rmnet. stop() undoes it; the modem stays up.

As root, after cpboot.py + radio_on.py:
  data_session.py check [--url U]   fetch U over every assigned family (DNS from the PDN), tear down
  data_session.py up                make mobile data the system connection until SIGTERM/Ctrl-C
"""
import argparse, functools, signal, socket, struct, sys
import apn_db, ril4
from bearer import Bearer, iface_for_cid

print = functools.partial(print, flush=True)
DATA_ROUTE_TABLE = 9001     # source-routing table (and rule prio) for the internet PDN
DATA_DEFAULT_METRIC = 700   # above NetworkManager's Wi-Fi default (600): Wi-Fi wins when connected
RESOLV_CONF = "/etc/resolv.conf"
HOLD_POLL_S = 30.0          # `up` drains modem frames this often while it holds the PDN
DNS_PORT, HTTP_PORT = 53, 80
NET_TIMEOUT_S = 8.0
DNS_TYPE = {socket.AF_INET: 1, socket.AF_INET6: 28}            # A, AAAA
ADDR_LEN = {socket.AF_INET: 4, socket.AF_INET6: 16}
HTTP_READ_LIMIT = 65536


class DataSession:
    def __init__(self, ril, apn=None, default_route=False, plumb=True, log=print):
        """default_route: make mobile data the system's connection (default route at
        DATA_DEFAULT_METRIC + the PDN's DNS in resolv.conf), not just source-routed.
        plumb=False: only activate the PDN; NetworkManager configures the rmnet (via mm_bridge)."""
        self.ril, self.apn, self.default_route, self.plumb, self.log = ril, apn, default_route, plumb, log
        self.bearer = self.info = self.saved_resolv = None

    def start(self):
        """-> True when the PDN is up and plumbed. Attributes after: apn, info, bearer."""
        imsi = self.ril.get_imsi()
        self.apn = self.apn or apn_db.lookup_apn(imsi[:3], imsi[3:5])
        if not self.apn:
            raise RuntimeError("no internet APN for PLMN %s/%s in the carrier DB" % (imsi[:3], imsi[3:5]))
        self.ril.enable_data()
        frames = self.ril.activate_pdp(ril4.INTERNET_CID, self.apn, ril4.APN_TYPE_INTERNET)
        if not frames:
            self.log("internet PDN on APN %r did not come up" % self.apn)
            return False
        self.info = ril4.parse_data_call_info(frames[-1].raw)
        addresses = [a for a in (self.info["v4"], self.info["v6"]) if a]
        self.log("internet PDN: APN %r cid %d -> %s" % (self.apn, ril4.INTERNET_CID, self.info))
        if not self.plumb:
            return bool(addresses)
        metric = DATA_DEFAULT_METRIC if self.default_route else None
        self.bearer = Bearer(iface_for_cid(ril4.INTERNET_CID), addresses, DATA_ROUTE_TABLE, metric)
        self.bearer.up()
        if self.default_route:
            self._use_pdn_dns()
        return bool(addresses)

    def _use_pdn_dns(self):
        servers = (self.info["dns6"] if self.info["v6"] else []) + (self.info["dns4"] if self.info["v4"] else [])
        with open(RESOLV_CONF) as f:
            self.saved_resolv = f.read()
        with open(RESOLV_CONF, "w") as f:
            f.write("# mobile data (data_session.py); restored when it stops\n")
            f.write("".join("nameserver %s\n" % s for s in servers))
        self.log("DNS: %s" % ", ".join(servers))

    def stop(self):
        """Never raises: teardown."""
        if self.saved_resolv is not None:
            try:
                with open(RESOLV_CONF, "w") as f:
                    f.write(self.saved_resolv)
            except OSError as err:
                self.log("could not restore %s: %r" % (RESOLV_CONF, err))
        if self.bearer:
            self.bearer.down()
        self.ril.deactivate_pdp(ril4.INTERNET_CID)


def dns_query(name, family, local, server):
    """One A/AAAA lookup sent from `local` to the PDN's DNS server. -> first address or None."""
    qname = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"
    query = struct.pack(">HHHHHH", 0x5151, 0x0100, 1, 0, 0, 0) + qname + struct.pack(">HH", DNS_TYPE[family], 1)
    with socket.socket(socket.AF_INET6 if ":" in server else socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(NET_TIMEOUT_S)
        s.bind((local, 0))
        s.sendto(query, (server, DNS_PORT))
        reply = s.recv(4096)
    return first_answer(reply, len(query), DNS_TYPE[family], ADDR_LEN[family], family)


def first_answer(reply, offset, rtype, rlen, family):
    """Walk the answer records (names compressed or not) for the first of type `rtype`."""
    answers = struct.unpack(">H", reply[6:8])[0]
    for _ in range(answers):
        offset = skip_name(reply, offset)
        typ, _, _, length = struct.unpack(">HHIH", reply[offset:offset + 10])
        offset += 10
        if typ == rtype and length == rlen:
            return socket.inet_ntop(family, reply[offset:offset + length])
        offset += length
    return None


def skip_name(msg, offset):
    while msg[offset]:
        if msg[offset] & 0xC0 == 0xC0:      # compression pointer ends the name
            return offset + 2
        offset += msg[offset] + 1
    return offset + 1


def http_get(url, local, dns_server):
    """GET `url` with every packet sourced from `local`. -> (status line, bytes, server address)."""
    host, _, path = url.split("://", 1)[1].partition("/")
    family = socket.AF_INET6 if ":" in local else socket.AF_INET
    address = dns_query(host, family, local, dns_server)
    if not address:
        raise RuntimeError("no %s record for %s" % ("AAAA" if family == socket.AF_INET6 else "A", host))
    with socket.create_connection((address, HTTP_PORT), NET_TIMEOUT_S, source_address=(local, 0)) as s:
        s.sendall(("GET /%s HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n\r\n" % (path, host)).encode())
        body = b""
        while len(body) < HTTP_READ_LIMIT:
            chunk = s.recv(4096)
            if not chunk:
                break
            body += chunk
    return body.split(b"\r\n", 1)[0].decode("latin-1"), len(body), address


def check_family(info, family_key, dns_key, url):
    local, servers = info[family_key], info[dns_key]
    if not local:
        print("%s: not assigned by the network" % family_key)
        return None
    if not servers:
        print("%s: no DNS server from the network" % family_key)
        return False
    try:
        status, size, address = http_get(url, local, servers[0])
    except (OSError, RuntimeError) as err:
        print("%s: FAILED from %s: %r" % (family_key, local, err))
        return False
    print("%s: %s -> %s  %s (%d bytes)" % (family_key, local, address, status, size))
    return status.split(" ")[1:2] == ["200"]


def check(session, url):
    """Fetch `url` over each assigned family. -> True when every assigned family worked."""
    results = [check_family(session.info, f, d, url) for f, d in (("v4", "dns4"), ("v6", "dns6"))]
    ok = [r for r in results if r is not None]
    print("MOBILE DATA %s" % ("OK" if ok and all(ok) else "FAILED"))
    return bool(ok) and all(ok)


def hold(session):
    """Keep the PDN up until SIGTERM/SIGINT, draining modem frames so modemd never backs up."""
    print("mobile data up; holding until stopped")
    while True:
        session.ril._collect(HOLD_POLL_S)
        session.ril.unsol.clear()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", nargs="?", choices=("check", "up"), default="check",
                    help="check: bring up, fetch --url, tear down. up: system default route until stopped")
    ap.add_argument("--url", default="http://example.com/")
    ap.add_argument("--apn", default=None, help="override the carrier-DB APN")
    args = ap.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    ril, slot = ril4.Ril4.open_active()
    session = DataSession(ril, apn=args.apn, default_route=args.command == "up")
    try:
        if not session.start():
            sys.exit(1)
        if args.command == "check":
            sys.exit(0 if check(session, args.url) else 1)
        hold(session)
    except KeyboardInterrupt:
        pass
    finally:
        session.stop()
        ril.close()


if __name__ == "__main__":
    main()
