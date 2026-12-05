#!/usr/bin/env python3
"""Offline check (loopback, no device): after TcpSipTransport.close(), a new transport can
reconnect from the same fixed local port to the same server at once, as a second IMS
registration on the fixed IPsec client port needs."""
import socket, sys
sys.path.insert(0, ".")
import sip_tcp

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("  PASS", name)
    else: failed += 1; print("  FAIL", name, detail)

LOOPBACK = "127.0.0.1"
server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
server.bind((LOOPBACK, 0)); server.listen(4)
server_port = server.getsockname()[1]

probe = socket.socket(); probe.bind((LOOPBACK, 0))
fixed_client_port = probe.getsockname()[1]      # stands in for ipsec_agree.UE_PORT_C
probe.close()

print("== reconnect from the same fixed local port right after close() ==")
first = sip_tcp.TcpSipTransport(LOOPBACK, LOOPBACK, server_port, local_port=fixed_client_port)
accepted, _ = server.accept()
first.close()
try:
    second = sip_tcp.TcpSipTransport(LOOPBACK, LOOPBACK, server_port, local_port=fixed_client_port)
    reconnect_error = None
    second.close()
except OSError as err:
    reconnect_error = err
check("second connect from port %d succeeds" % fixed_client_port, reconnect_error is None, reconnect_error)
accepted.close()


def reset(sock):
    """Close with RST, as the P-CSCF did live (2026-12-04: ConnectionResetError ended the registration)."""
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, sip_tcp.ABORT_ON_CLOSE)
    sock.close()

def free_port():
    s = socket.socket(); s.bind((LOOPBACK, 0)); port = s.getsockname()[1]; s.close()
    return port

SIP_OPTIONS = b"OPTIONS sip:x SIP/2.0\r\nCall-ID: keep\r\nContent-Length: 0\r\n\r\n"
NO_WAIT_S, SHORT_WAIT_S = 0.2, 2.0

print("== an inbound connection reset by the P-CSCF does not break the transport ==")
server.close()
server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)     # nothing left queued from above
server.bind((LOOPBACK, 0)); server.listen(4)
server_port = server.getsockname()[1]
listen_port = free_port()
transport = sip_tcp.TcpSipTransport(LOOPBACK, LOOPBACK, server_port, local_port=free_port(), listen_port=listen_port)
pcscf_main, _ = server.accept()
inbound = socket.create_connection((LOOPBACK, listen_port))
transport.recv_b(NO_WAIT_S)                      # accept the inbound connection
reset(inbound)
try:
    transport.recv_b(NO_WAIT_S)
    error = None
except OSError as err:
    error = err
check("reading the reset inbound connection raises nothing", error is None, error)
pcscf_main.sendall(SIP_OPTIONS)
check("requests on our main connection still arrive afterwards", transport.recv_b(SHORT_WAIT_S) == SIP_OPTIONS)

print("== our main connection reset by the P-CSCF is reopened from the same port ==")
client_port = transport.main.getsockname()[1]
reset(pcscf_main)
try:
    transport.recv_b(NO_WAIT_S)
    error = None
except OSError as err:
    error = err
check("reading the reset main connection raises nothing", error is None, error)
reopened, reopened_from = server.accept()
check("a new connection arrives from the same protected client port",
      reopened_from[1] == client_port, (reopened_from, client_port))
transport.send(b"REGISTER sip:x SIP/2.0\r\nContent-Length: 0\r\n\r\n")
check("requests we send go out on the new connection", reopened.recv(4096).startswith(b"REGISTER"))
transport.close(); reopened.close(); server.close()

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
