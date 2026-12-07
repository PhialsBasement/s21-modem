#!/usr/bin/python3
"""Call audio routing for the Galaxy S21 Ultra: serves org.mobian_project.CallAudio (callaudiod's
D-Bus interface, used by kde-telephony-daemon and the dialer) on the session bus.

callaudiod switches sink *ports*, but PulseAudio puts this phone's outputs (one shared PCM) in
separate card *profiles*, so the routing is a profile switch, decided from ModemManager's call
states (system bus, followed from login) and the dialer's requests:
  call ringing in                     -> speakers   (Android ringtone-dual-speaker)
  call in progress, speaker off       -> earpiece   (Android communication-handset)
  call in progress, speaker on        -> speakers   (Android communication-dual-speaker)
  no call                             -> speakers   (media)
While a call rings or runs the output plays at full volume; the media volume comes back after."""
import re, subprocess, sys
from gi.repository import Gio, GLib

BUS_NAME, OBJECT_PATH = "org.mobian_project.CallAudio", "/org/mobian_project/CallAudio"
MODE_DEFAULT, MODE_CALL = 0, 1
OFF, ON = 0, 1
MM_BUS_NAME, MM_PATH = "org.freedesktop.ModemManager1", "/org/freedesktop/ModemManager1"
MM_CALL_INTERFACE = "org.freedesktop.ModemManager1.Call"
MM_VOICE_INTERFACE = "org.freedesktop.ModemManager1.Modem.Voice"
MM_TIMEOUT_MS = 2000
MM_CALL_STATE_RINGING_IN, MM_CALL_STATE_TERMINATED = 3, 7
MM_CALL_STATES_IN_PROGRESS = (1, 2, 4, 5)            # dialing, ringing out, active, held
EARPIECE_PROFILE = "HiFi (Earpiece, Mic)"
SPEAKER_PROFILE = "HiFi (Mic, Speaker)"               # both amps (Android dual-speaker)
CALL_SINK_VOLUME = "100%"
# kde-telephony-daemon plays the ringtone with media.role "event": PulseAudio then restores the
# notification-sound volume (16 % = -47.75 dB measured) onto it. While ringing, its streams are raised.
RINGTONE_APP = "kde-telephony-daemon"
RINGTONE_VOLUME = "100%"
RINGTONE_POLL_MS = 300
INTERFACE_XML = """<node><interface name="org.mobian_project.CallAudio">
  <method name="SelectMode"><arg direction="in" name="mode" type="u"/><arg direction="out" name="success" type="b"/></method>
  <property name="AudioMode" type="u" access="read"/>
  <method name="EnableSpeaker"><arg direction="in" name="enable" type="b"/><arg direction="out" name="success" type="b"/></method>
  <property name="SpeakerState" type="u" access="read"/>
  <method name="MuteMic"><arg direction="in" name="mute" type="b"/><arg direction="out" name="success" type="b"/></method>
  <property name="MicState" type="u" access="read"/>
</interface></node>"""


def pactl(*args):
    """-> True when pactl succeeded."""
    return subprocess.run(["pactl"] + list(args), capture_output=True, check=False).returncode == 0


def first_card():
    out = subprocess.run(["pactl", "list", "cards", "short"], capture_output=True, text=True, check=False).stdout
    fields = out.split()
    return fields[1] if len(fields) > 1 else None


def set_profile(profile):
    card = first_card()
    return card is not None and pactl("set-card-profile", card, profile)


def sink_volume():
    """Current default-sink volume as pactl accepts it back ('40%'), or None."""
    out = subprocess.run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], capture_output=True, text=True,
                         check=False).stdout
    found = re.search(r"(\d+)%", out)
    return found.group(1) + "%" if found else None


def raise_ringtone_streams():
    """Set every ringtone stream (sink input of RINGTONE_APP) to RINGTONE_VOLUME."""
    out = subprocess.run(["pactl", "list", "sink-inputs"], capture_output=True, text=True, check=False).stdout
    for block in out.split("Sink Input #")[1:]:
        if 'application.name = "%s"' % RINGTONE_APP in block:
            pactl("set-sink-input-volume", block.split()[0], RINGTONE_VOLUME)


def set_sink_volume(volume):
    pactl("set-sink-mute", "@DEFAULT_SINK@", "0")
    return pactl("set-sink-volume", "@DEFAULT_SINK@", volume)


def call_states():
    """{call path: ModemManager state} for every call now (calls are listed in each modem's
    Voice.Calls, their state in Call.State). Empty when ModemManager is unreachable."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        modems = _call(bus, MM_PATH, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects", None,
                       "(a{oa{sa{sv}}})")[0]
        calls = [c for ifaces in modems.values() for c in ifaces.get(MM_VOICE_INTERFACE, {}).get("Calls", [])]
        return {c: _call(bus, c, "org.freedesktop.DBus.Properties", "Get",
                         GLib.Variant("(ss)", (MM_CALL_INTERFACE, "State")), "(v)")[0] for c in calls}
    except GLib.Error:
        return {}


def _call(bus, path, interface, method, args, reply_type):
    return bus.call_sync(MM_BUS_NAME, path, interface, method, args, GLib.VariantType(reply_type),
                         Gio.DBusCallFlags.NONE, MM_TIMEOUT_MS, None).unpack()


def set_mic_mute(mute):
    return pactl("set-source-mute", "@DEFAULT_SOURCE@", "1" if mute else "0")


class Router:
    """The CallAudio state and the output it implies. Callbacks do the PulseAudio side."""
    def __init__(self, select_profile=set_profile, mute_mic=set_mic_mute, query_calls=call_states,
                 get_volume=sink_volume, set_volume=set_sink_volume, raise_ringtone=raise_ringtone_streams):
        self.select_profile, self.mute_mic, self.query_calls = select_profile, mute_mic, query_calls
        self.get_volume, self.set_volume, self.raise_ringtone = get_volume, set_volume, raise_ringtone
        self.ringtone_timer = None                    # GLib source raising the ringtone while ringing
        self.mode, self.speaker, self.mic = MODE_DEFAULT, OFF, ON
        self.calls = {}                               # ModemManager call path -> state
        self.current = None                           # profile last selected
        self.media_volume = None                      # saved while a call rings or runs

    def call_audio(self):
        """A call is ringing or in progress."""
        return self.mode == MODE_CALL or bool(self.calls)

    def profile(self):
        states = set(self.calls.values())
        live = states & set(MM_CALL_STATES_IN_PROGRESS)
        if MM_CALL_STATE_RINGING_IN in states and not live:
            return SPEAKER_PROFILE                    # ringtone
        if (live or self.mode == MODE_CALL) and self.speaker == OFF:
            return EARPIECE_PROFILE
        return SPEAKER_PROFILE

    def call_state(self, path, state):
        """A ModemManager call changed state (signal)."""
        if state == MM_CALL_STATE_TERMINATED:
            self.calls.pop(path, None)
        else:
            self.calls[path] = state
        if not self.calls and self.mode == MODE_DEFAULT:
            self.speaker = OFF                        # the next call starts on the earpiece
        self._route()

    def ringing(self):
        return MM_CALL_STATE_RINGING_IN in self.calls.values()

    def _ringtone_tick(self):
        if not self.ringing():
            self.ringtone_timer = None
            return False
        self.raise_ringtone()                         # the stream starts after the ring is announced
        return True

    def _route(self):
        if self.ringing() and self.ringtone_timer is None:
            self.raise_ringtone()
            self.ringtone_timer = GLib.timeout_add(RINGTONE_POLL_MS, self._ringtone_tick)
        profile, ok = self.profile(), True
        if profile != self.current:
            ok = self.select_profile(profile)
            if ok:
                self.current = profile
            if self.call_audio():
                self.set_volume(CALL_SINK_VOLUME)     # the new profile's sink has its own volume
        if self.call_audio() and self.media_volume is None:
            self.media_volume = self.get_volume() or CALL_SINK_VOLUME
            self.set_volume(CALL_SINK_VOLUME)
        elif not self.call_audio() and self.media_volume is not None:
            self.set_volume(self.media_volume)
            self.media_volume = None
        if self.mic == OFF:
            self.mute_mic(True)                       # the new profile's source starts unmuted
        return ok

    def _apply(self):
        self.calls = dict(self.query_calls())         # current truth, not only the signals seen
        return self._route()

    def select_mode(self, mode):
        if mode not in (MODE_DEFAULT, MODE_CALL):
            raise ValueError("mode must be 0 or 1, got %d" % mode)
        self.mode = mode
        if mode == MODE_DEFAULT:                      # a new call starts on the earpiece again
            self.speaker, self.mic = OFF, ON
            self.mute_mic(False)
        return self._apply()

    def enable_speaker(self, enable):
        self.speaker = ON if enable else OFF
        return self._apply()

    def set_mute(self, mute):
        ok = self.mute_mic(mute)
        if ok:
            self.mic = OFF if mute else ON
        return ok

    def properties(self):
        return {"AudioMode": self.mode, "SpeakerState": self.speaker, "MicState": self.mic}


class Service:
    def __init__(self, router):
        self.router, self.connection = router, None

    def on_bus(self, connection, _name):
        self.connection = connection
        info = Gio.DBusNodeInfo.new_for_xml(INTERFACE_XML).interfaces[0]
        connection.register_object(OBJECT_PATH, info, self.on_call, self.on_get, None)

    def on_call(self, _conn, _sender, _path, _iface, method, params, invocation):
        try:
            arg = params.unpack()[0]
            handler = {"SelectMode": self.router.select_mode, "EnableSpeaker": self.router.enable_speaker,
                       "MuteMic": self.router.set_mute}[method]
            ok = handler(arg)
        except ValueError as err:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.InvalidArgs", str(err))
            return
        invocation.return_value(GLib.Variant("(b)", (bool(ok),)))
        self.emit_properties()

    def on_get(self, _conn, _sender, _path, _iface, name):
        return GLib.Variant("u", self.router.properties()[name])

    def emit_properties(self):
        changed = {k: GLib.Variant("u", v) for k, v in self.router.properties().items()}
        self.connection.emit_signal(None, OBJECT_PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                    GLib.Variant("(sa{sv}as)", (BUS_NAME, changed, [])))


def watch_calls(router):
    """Follow every ModemManager call's StateChanged(old, new, reason) on the system bus."""
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    bus.signal_subscribe(None, MM_CALL_INTERFACE, "StateChanged", None, None, Gio.DBusSignalFlags.NONE,
                         lambda _c, _s, path, _i, _n, params: router.call_state(path, params.unpack()[1]))
    return bus


def main():
    router = Router()
    service = Service(router)
    calls_bus = watch_calls(router)                   # kept referenced for the subscription
    router._apply()                                   # a call may already be ringing
    Gio.bus_own_name(Gio.BusType.SESSION, BUS_NAME, Gio.BusNameOwnerFlags.NONE, service.on_bus, None,
                     lambda *_: sys.exit("p3s-callaudio: %s is already owned" % BUS_NAME))
    GLib.MainLoop().run()


if __name__ == "__main__":
    main()
