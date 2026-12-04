#!/usr/bin/env python3
"""Wake a Samsung Frame tv for casting and put it back in art mode afterwards.

usage: cast-tv.py IP on|art|status

  on      bring the tv out of standby / art mode and wait until its cast control
          port (8009) answers. a Frame in art mode does not accept cast
          connections, and wake-on-lan is not reliable on it, so this uses the
          tv's local remote-control api (port 8002).
  art     switch the tv to art mode.
  status  print power state, art mode and whether the cast port answers.

Needs the samsungtvws library (see notes/arch.md for the venv cast.sh uses) and
a pairing token: the first run shows an "Allow" prompt on the tv, accepted once;
the token is stored in ~/.config/cast/samsung-token (0600). The tv remembers the
client name, so TV_CLIENT_NAME must stay what it was when paired (or re-pair by
deleting the token file).

exit codes: 0 ok, 1 failure, 2 usage, 3 tv unreachable, 4 not paired,
5 cast port never opened. Used by cast.sh.
"""
import json
import os
import socket
import sys
import time
import urllib.request

TV_CLIENT_NAME = "Claude Code"
TOKEN = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
    "cast",
    "samsung-token",
)


def port_open(ip, port, timeout=2.0):
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for(fn, seconds, interval=1.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(interval)
    return fn()


def power_state(ip):
    """The tv's PowerState ("on" also covers art mode), or None."""
    try:
        with urllib.request.urlopen(f"http://{ip}:8001/api/v2/", timeout=4) as r:
            return json.load(r)["device"].get("PowerState")
    except Exception:
        return None


def connect(ip):
    from samsungtvws import SamsungTVWS

    # the token can control the tv: keep its directory private
    os.makedirs(os.path.dirname(TOKEN), mode=0o700, exist_ok=True)
    return SamsungTVWS(
        host=ip,
        port=8002,
        name=TV_CLIENT_NAME,
        token_file=TOKEN,
        timeout=15,
    )


def artmode(tv):
    """True/False for art mode on/off, None if it cannot be read."""
    try:
        value = tv.art().get_artmode()
    except Exception:
        return None
    return {"on": True, "off": False}.get(str(value).lower())


def cmd_status(ip):
    # also the pairing step: with no token yet, connecting makes the tv ask
    tv = connect(ip) if port_open(ip, 8002) else None
    print(f"reachable:   {port_open(ip, 8002)}")
    print(f"power:       {power_state(ip)}")
    print(f"art mode:    {artmode(tv) if tv else 'unknown'}")
    print(f"cast port:   {port_open(ip, 8009)}")
    return 0


def cmd_on(ip):
    if not wait_for(lambda: port_open(ip, 8002), 30):
        print("error: tv is unreachable (fully off? turn it on with the remote)", file=sys.stderr)
        return 3
    tv = connect(ip)
    if power_state(ip) != "on":
        # screen off but network up: a power press turns it on
        tv.send_key("KEY_POWER")
        wait_for(lambda: power_state(ip) == "on", 15)
    if artmode(tv):
        tv.art().set_artmode(False)
        if not wait_for(lambda: artmode(tv) is False, 15):
            print("warning: tv is still in art mode", file=sys.stderr)
    if not wait_for(lambda: port_open(ip, 8009), 40):
        print("error: the tv's cast port never opened", file=sys.stderr)
        return 5
    return 0


def cmd_art(ip):
    if not port_open(ip, 8002, 4):
        print("error: tv is unreachable", file=sys.stderr)
        return 3
    tv = connect(ip)
    tv.art().set_artmode(True)
    if not wait_for(lambda: artmode(tv) is True, 10):
        print("warning: could not confirm art mode", file=sys.stderr)
    return 0


def main():
    if len(sys.argv) != 3 or sys.argv[2] not in ("on", "art", "status"):
        print(__doc__.split("\n\n")[0], file=sys.stderr)
        return 2
    ip, cmd = sys.argv[1:3]
    if cmd != "status" and not os.path.exists(TOKEN):
        print(f"error: not paired: no {TOKEN} (run: cast-tv.py {ip} status)", file=sys.stderr)
        return 4
    try:
        return {"on": cmd_on, "art": cmd_art, "status": cmd_status}[cmd](ip)
    except Exception as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    finally:
        # the library writes the token with default permissions (0644)
        if os.path.exists(TOKEN):
            os.chmod(TOKEN, 0o600)


if __name__ == "__main__":
    sys.exit(main())
