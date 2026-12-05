"""Keeping an IMS registration alive as TS 24.229 requires of a UE: when to refresh the REGISTER
(5.1.1.4.1), keeping the reg-event subscription (5.1.1.3) and what the network's reg-event NOTIFYs
mean for our contact (5.1.1.5, 5.1.1.7). Pure logic: the agent sends and receives."""
import re

REFRESH_MARGIN_S = 600               # 5.1.1.4.1: re-register 600 s before expiry ...
SHORT_REGISTRATION_S = 1200          # ... unless the registration is this short, then at half
SUBSCRIBE_EXPIRES_S = 600000         # 5.1.1.3: requested reg-event subscription duration
RETRY_S = 30                         # a refresh/subscribe that failed is retried after this
REREGISTER_EVERY_S = 300             # refresh at least this often, keeping the binding fresh

# what the agent must do
REREGISTER = "reregister"            # new registration (new AKA + SAs) on the same PDN
NOTHING = None

# reginfo contact events (RFC 3680) after which our binding is gone or must be re-authenticated
CONTACT_GONE = ("deactivated", "expired", "unregistered", "rejected", "probation")


def refresh_delay_s(expires_s):
    """Seconds from registration to the refresh REGISTER."""
    if expires_s > SHORT_REGISTRATION_S:
        return expires_s - REFRESH_MARGIN_S
    return expires_s / 2


def granted_expires(reg_200, contact_hostport, requested_s):
    """Registration duration the network granted: our Contact's expires=, else Expires:, else
    what we asked for."""
    for value in re.findall(r"(?im)^(?:Contact|m):(.*)$", reg_200 or ""):
        for contact in value.split(","):
            if contact_hostport not in contact:
                continue
            found = re.search(r";\s*expires=(\d+)", contact)
            if found:
                return int(found.group(1))
    found = re.search(r"(?im)^Expires:\s*(\d+)", reg_200 or "")
    return int(found.group(1)) if found else requested_s


def our_contacts(notify, contact_hostport):
    """reginfo <contact> elements whose URI is ours -> [(state, event, expires or None)]."""
    body = notify.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in notify else ""
    out = []
    for attrs, inner in re.findall(r"<contact\b([^>]*)>(.*?)</contact>", body, re.S):
        uri = re.search(r"<uri>(.*?)</uri>", inner, re.S)
        if not uri or contact_hostport not in uri.group(1):
            continue
        state = re.search(r'\bstate="([^"]*)"', attrs)
        event = re.search(r'\bevent="([^"]*)"', attrs)
        expires = re.search(r'\bexpires="(\d+)"', attrs)
        out.append((state.group(1) if state else "", event.group(1) if event else "",
                    int(expires.group(1)) if expires else None))
    return out


def notify_action(notify, contact_hostport):
    """What a reg-event NOTIFY means for us: REREGISTER when the network removed our binding or
    shortened it (network-initiated re-authentication, 5.1.1.5.1), else NOTHING."""
    body = notify.split("\r\n\r\n", 1)[1] if "\r\n\r\n" in notify else ""
    if re.search(r'<registration\b[^>]*\bstate="terminated"', body):
        return REREGISTER
    for state, event, _expires in our_contacts(notify, contact_hostport):
        if state == "terminated" or event in CONTACT_GONE or event == "shortened":
            return REREGISTER
    return NOTHING


class RegistrationKeeper:
    """Timers for one registration: REGISTER refresh and reg-event subscription refresh."""
    def __init__(self, requested_expires_s):
        self.requested_s = requested_expires_s
        self.register_at = self.subscribe_at = None
        self.expires_at = None

    def registered(self, reg_200, contact_hostport, now):
        """A 200 OK to REGISTER (initial or refresh): schedule the next refresh, every
        REREGISTER_EVERY_S or earlier when the granted expiry requires it."""
        expires = granted_expires(reg_200, contact_hostport, self.requested_s)
        self.expires_at = now + expires
        self.register_at = now + min(refresh_delay_s(expires), REREGISTER_EVERY_S)
        return expires

    def subscribed(self, response, now):
        """A 2xx to SUBSCRIBE: refresh like a registration of the granted duration."""
        found = re.search(r"(?im)^Expires:\s*(\d+)", response or "")
        expires = int(found.group(1)) if found else SUBSCRIBE_EXPIRES_S
        self.subscribe_at = now + refresh_delay_s(expires)

    def retry_subscribe(self, now):
        self.subscribe_at = now + RETRY_S

    def register_due(self, now):
        return self.register_at is not None and now >= self.register_at

    def subscribe_due(self, now):
        return self.subscribe_at is not None and now >= self.subscribe_at

    def expired(self, now):
        return self.expires_at is not None and now >= self.expires_at
