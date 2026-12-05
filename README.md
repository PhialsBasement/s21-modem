# s21-modem

A native modem stack for the Samsung Galaxy S21 Ultra (SM-G998B, `p3s`, Exynos 2100) on mainline
Linux userspace (postmarketOS). It replaces Samsung's Android modem daemons (`cbd`, `rild`,
`imsservice`): it boots the Shannon modem, serves its NV storage, speaks Samsung's IPC 4.1 protocol
directly, runs VoLTE (IMS) itself, and exposes the modem to the desktop as **ModemManager** over
D-Bus. Plasma Mobile's dialer and SMS app, and NetworkManager, work with it unchanged.

No Android code or binaries run on the phone. The protocols were reverse-engineered from the
device for interoperability.

## Status

Tested on one SM-G998B, on Telstra (Australia), on postmarketOS edge with the `linux-samsung-p3s`
downstream kernel.

| Feature | State |
|---|---|
| Modem cold boot (replaces `cbd`), NV server (replaces RFS) | working |
| Network registration, signal, operator, SIM identity | working |
| Mobile data (IPv4/IPv6, NetworkManager connection) | working |
| IMS registration (TCP, IPsec sec-agree, USIM AKA), refresh, reg-event | working |
| VoLTE calls, outgoing and incoming (AMR-WB, voice on the AP) | working |
| Keypad tones in calls (RFC 4733 DTMF) | working |
| SMS over IMS, send and receive | working |
| Earpiece / speaker routing | provided by the device package (`p3s-callaudio`) |
| Circuit-switched (2G/3G) calls, SMS over the modem, USSD | not implemented |
| Emergency calls | **not supported: do not rely on this phone for emergency calls** |
| Carriers other than Telstra | untested; IMS settings may need adjusting |

Call voice runs on the application processor: the network's AMR-WB RTP is decoded with
`opencore-amr`, played through PulseAudio, and the microphone is encoded with `vo-amrwbenc`. The
modem's own voice engine never takes the call's RTP on this stack.

## Requirements

- Samsung Galaxy S21 Ultra (SM-G998B, Exynos). Other Exynos 2100 S21 models are untested.
- A kernel with Samsung's `cpif` modem driver (`/dev/umts_boot0`, `/dev/umts_ipc0`,
  `/dev/umts_rfs0`, the `rmnet` interfaces): the downstream `linux-samsung-p3s` kernel.
- The phone's own NV data, copied from its EFS partition (`nv_data.bin`, see below).
- OpenRC, Python 3 with PyGObject, `iproute2`, D-Bus, PulseAudio, `opencore-amr`, `vo-amrwbenc`.
- nftables (pmOS's default firewall): `dist/nftables/60_ims.nft` admits IMS signalling and media.

## Install

On postmarketOS, build the Alpine package from `packaging/alpine/APKBUILD`. It runs `make check`
and `make install`, and its post-install script enables the services and makes D-Bus start the
bridge in place of ModemManager.

Manual install:

```sh
make check
make install DESTDIR=/
cp dist/dbus/org.freedesktop.ModemManager1.service /usr/local/share/dbus-1/system-services/
rc-update del modemmanager default
rc-update add s21-modem default
rc-update add s21-mmbridge default
```

The NV image path, SIM slot and log directory are set in `/etc/conf.d/s21-modem`
(`dist/openrc/s21.confd`). The NV file must be a copy of this phone's own `nv_data.bin` (with its
`.md5` companion); the stack never writes to the phone's EFS partition itself.

Logs go to `/var/log/s21/` (`modem-stack.log`, `cpboot.log`, `rfsd.log`, `modemd.log`,
`mmbridge.log`).

## How it fits together

```
s21-modem service (dist/s21-modem-stack)
  rfsd.py      NV/RFS server: the modem reads and writes its NV items through it
  cpboot.py    loads the modem firmware from the radio partition and boots the CP
  modemd.py    owns /dev/umts_ipcN and multiplexes it for several clients
  radio_on.py  powers the radio on (attach)

s21-mmbridge service (mm_bridge.py)
  ModemManager D-Bus API (mmbridge/): Modem, 3GPP, SIM, Signal, Voice/Call, Messaging, Bearer
  data_session.py   mobile data PDN, routes and DNS
  ims_agent.py      one thread owning the IMS session:
    ims_session.py / ims_register_ipsec.py   IMS PDN, P-CSCF, REGISTER with IPsec (TS 33.203)
    ims_reg_keeper.py                        refresh + reg-event upkeep (TS 24.229 5.1.1)
    ims_calls.py, sip_call.py, sip_uas.py    MO/MT calls
    ap_voice.py                              AMR-WB voice and DTMF on the AP
    sms_ims.py                               SMS over IMS (TS 24.341, RP/TP)
```

`ril4.py` is the IPC 4.1 transport and message codec shared by all of it.

## Tests

`make check` runs the offline test suites (no device needed): protocol encoders and decoders,
the SIP and IMS state machines, the IPsec setup, the RTP/AMR and DTMF packetization, and the D-Bus
bridge model.

## Layout

| Path | Contents |
|---|---|
| `src/` | the stack (installed to `/usr/lib/s21/client`) |
| `tests/` | offline test suites |
| `dist/` | OpenRC services, D-Bus activation file, NetworkManager connection, nftables rules |
| `packaging/alpine/` | APKBUILD and install scripts |

## License

GPL-2.0-or-later, see `LICENSE`.

`src/apns-conf.xml` is the Android Open Source Project APN database, under the Apache License 2.0
as stated in its header; it is used as data only (`apn_db.py`).
