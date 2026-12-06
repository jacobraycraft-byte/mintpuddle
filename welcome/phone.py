"""Phone Bridge logic: KDE Connect, adb and scrcpy (no Gtk here).

Commands are always lists of words, never a shell string. Device names and
everything the tools print are untrusted: IDs are checked before they go into
a command or a D-Bus path, names are cleaned before they are shown.

Reading uses a runner like checks.py (checks.real_runner / checks.fake_runner).
Anything that does something goes through act() or spawn(), which refuse to
run in test mode. This file never runs sudo; it only writes out the command
that the person runs in a terminal.
"""
import ipaddress
import os
import re
import shlex
import subprocess
import unicodedata
from pathlib import Path

import checks

ADB_TIMEOUT = 20  # seconds
PLAY_URL = ("https://play.google.com/store/apps/details?"
            "id=org.kde.kdeconnect_tp")
PACKAGES = ("kdeconnect", "scrcpy", "adb")
# an ID may not start with "-", or a tool would read it as an option
ID_RE = re.compile(r"(?!-)[A-Za-z0-9_-]{1,64}")
DEVICE_LINE = re.compile(r"- (.*): (\S+) \(([^)]*)\)")
STATUSES = {  # words from kdeconnect-cli -l -> (paired, reachable)
    "paired and reachable": (True, True),
    "paired": (True, False),
    "reachable": (False, True),
}
# kdeconnect_mpriscontrol: the phone controls music and video playing on the laptop.
# (kdeconnect_mprisremote is the reverse direction.)
PLUGINS = (
    ("kdeconnect_notifications", "Phone notifications on the laptop",
     "What pops up on the phone shows here too."),
    ("kdeconnect_clipboard", "Shared clipboard",
     "Copy on one, paste on the other."),
    ("kdeconnect_mpriscontrol", "Control music and video",
     "Play, pause and skip from the phone."),
)
BUS = ["gdbus", "call", "--session", "--dest", "org.kde.kdeconnect",
       "--object-path"]
DEVICES_PATH = "/modules/kdeconnect/devices/"
DEVICE_FACE = "org.kde.kdeconnect.device"
FIREWALL_COMMENT = "KDE Connect"
CLOSE_LINE = "; echo; read -rp 'Press Enter to close. '"
NO_RULE = ("The home network couldn't be worked out, so no firewall rule was "
           "added.")

SAMPLE_PAIRING = {
    "waiting": {"id": "sample_1", "name": "Galaxy S24 FE (sample)",
                "paired": False, "reachable": True},
    "code": "7F3A 91C2",
}


# ---- cleaning and checking --------------------------------------------------

def clean_name(name):
    """A device name that is safe to show (still plain text, never markup)."""
    kept = "".join(c for c in str(name)
                   if not unicodedata.category(c).startswith("C"))
    kept = " ".join(kept.split())
    if len(kept) > 40:
        kept = kept[:40] + "…"
    return kept or "Unnamed phone"


def clean_text(text, limit=200):
    """Tool output made safe to show on one line."""
    kept = " ".join(str(text).split())
    kept = "".join(c for c in kept
                   if not unicodedata.category(c).startswith("C"))
    return kept[:limit] + "…" if len(kept) > limit else kept


def valid_id(device):
    return isinstance(device, str) and bool(ID_RE.fullmatch(device))


def check_id(device):
    if not valid_id(device):
        raise ValueError("That phone has an ID this app won't use.")
    return device


# ---- commands (argument lists) ----------------------------------------------

def list_command():
    return ["kdeconnect-cli", "-l"]


def refresh_command():
    return ["kdeconnect-cli", "--refresh"]


def device_command(device, flag):
    """flag is --pair, --unpair (also cancels a request) or --ring."""
    if flag not in ("--pair", "--unpair", "--ring"):
        raise ValueError("Unknown phone action.")
    return ["kdeconnect-cli", "-d", check_id(device), flag]


def share_command(device, path):
    if not os.path.isabs(path):
        raise ValueError("Only a full file path can be sent.")
    return ["kdeconnect-cli", "-d", check_id(device), "--share", path]


def bus_command(device, suffix, method, *args):
    path = DEVICES_PATH + check_id(device) + suffix
    return BUS + [path, "--method", method] + list(args)


def battery_command(device):
    return bus_command(device, "/battery",
                       "org.freedesktop.DBus.Properties.Get",
                       DEVICE_FACE + ".battery", "charge")


def code_command(device):
    return bus_command(device, "", DEVICE_FACE + ".verificationKey")


def check_plugin(plugin):
    if plugin not in [p[0] for p in PLUGINS]:
        raise ValueError("Unknown phone feature.")
    return plugin


def plugin_get_command(device, plugin):
    return bus_command(device, "", DEVICE_FACE + ".isPluginEnabled",
                       check_plugin(plugin))


def plugin_set_command(device, plugin, on):
    return bus_command(device, "", DEVICE_FACE + ".setPluginEnabled",
                       check_plugin(plugin), "true" if on else "false")


def sftp_command(device, method):
    return bus_command(device, "/sftp", DEVICE_FACE + ".sftp." + method)


# ---- parsers ----------------------------------------------------------------

def parse_devices(text):
    """kdeconnect-cli -l -> [{id, name, paired, reachable}]."""
    found = []
    for line in text.split("\n"):
        match = DEVICE_LINE.fullmatch(line.rstrip("\r "))
        if not match or not valid_id(match.group(2)):
            continue
        paired, reachable = STATUSES.get(match.group(3), (False, False))
        found.append({"id": match.group(2), "name": clean_name(match.group(1)),
                      "paired": paired, "reachable": reachable})
    return found


def parse_battery(text):
    """Percent from "(<82>,)", or None when unknown."""
    match = re.search(r"<(-?\d+)>", text or "")
    if not match:
        return None
    value = int(match.group(1))
    return value if 0 <= value <= 100 else None


def parse_bool(text):
    """"(true,)" / "(false,)" -> True / False; anything else -> None."""
    return {"(true,)": True, "(false,)": False}.get((text or "").strip())


def parse_code(text):
    """The pairing code from "('7F3A91C2',)", spaced in fours, or None."""
    match = re.fullmatch(r"\(<?'([0-9A-Fa-f ]{4,40})'>?,\)",
                         (text or "").strip())
    if not match:
        return None
    code = match.group(1).replace(" ", "").upper()
    return " ".join(code[i:i + 4] for i in range(0, len(code), 4)) or None


def parse_mount_point(text, uid):
    """The phone folder, only if it really lies under /run/user/UID/."""
    match = re.fullmatch(r"\('(.*)',\)", (text or "").strip())
    if not match:
        return None
    path = os.path.normpath(match.group(1))
    if not path.startswith("/run/user/%d/" % uid):
        return None
    return path


# ---- network and firewall ---------------------------------------------------

def safe_subnet(text):
    """"a.b.c.d/n" if it is a private home network, else None."""
    if not text:
        return None
    try:
        net = ipaddress.IPv4Network(str(text), strict=False)
    except ValueError:
        return None
    if (net.prefixlen < 8 or not net.is_private or net.is_loopback
            or net.is_reserved):
        return None
    return str(net)


def local_subnet(runner):
    """The home network of the default connection, or None."""
    result = runner(["ip", "-4", "-o", "route", "show", "default"])
    if not result or result[0] != 0:
        return None
    dev = re.search(r"\bdev (\S+)", result[1])
    if not dev or not re.fullmatch(r"(?!-)[A-Za-z0-9_.@-]{1,15}",
                                   dev.group(1)):
        return None
    result = runner(["ip", "-4", "-o", "addr", "show", "dev", dev.group(1)])
    if not result or result[0] != 0:
        return None
    found = re.search(r"\binet (\d+\.\d+\.\d+\.\d+/\d+)", result[1])
    return safe_subnet(found.group(1)) if found else None


def ufw_enabled(root="/"):
    try:
        text = (Path(root) / "etc/ufw/ufw.conf").read_text(errors="replace")
    except OSError:
        return False
    return bool(re.search(r"^\s*ENABLED\s*=\s*[\"']?yes\b", text,
                          re.M | re.I))


def firewall_rules(subnet):
    net = safe_subnet(subnet)
    if not net:
        return []
    return ["sudo ufw allow from %s to any port 1714:1764 proto %s comment %s"
            % (shlex.quote(net), proto, shlex.quote(FIREWALL_COMMENT))
            for proto in ("tcp", "udp")]


def install_command(subnet, ufw_on):
    """The terminal command for step 1. The person types the password there."""
    command = "sudo apt install " + " ".join(PACKAGES)
    if ufw_on:
        rules = firewall_rules(subnet)
        if rules:
            command = " && ".join([command] + rules)
        else:
            command += "; echo; echo " + shlex.quote(NO_RULE)
    return command + CLOSE_LINE


def firewall_command(subnet):
    """Only the firewall lines, or None when the network isn't a home one."""
    rules = firewall_rules(subnet)
    return " && ".join(rules) + CLOSE_LINE if rules else None


# ---- facts ------------------------------------------------------------------

def qr_matrix(text):
    """QR squares as rows of True/False, or None without the qrcode module."""
    try:
        import qrcode
        code = qrcode.QRCode(border=4)
        code.add_data(text)
        code.make(fit=True)
        return code.get_matrix()
    except Exception:  # an optional extra; the link still works without it
        return None


def installed(runner):
    return all([checks.package_installed(runner, name) for name in PACKAGES])


def main_device(devices):
    """The paired phone to show: a reachable one first."""
    paired = [d for d in devices if d["paired"]]
    return next((d for d in paired if d["reachable"]),
                paired[0] if paired else None)


def answer(runner, cmd):
    """Output of a command that worked, else ""."""
    result = runner(cmd)
    return result[1] if result and result[0] == 0 else ""


def verification_code(runner, device):
    return parse_code(answer(runner, code_command(device)))


def facts(runner, root="/", pairing=None):
    """Everything the tab shows. pairing is the ID being paired, if any."""
    found = {"installed": False, "daemon": False, "devices": [],
             "ufw": ufw_enabled(root), "subnet": local_subnet(runner),
             "qr_ok": qr_matrix(PLAY_URL) is not None, "problem": "",
             "battery": None, "plugins": {}, "code": None}
    try:
        found["installed"] = installed(runner)
    except checks.CantCheck as e:
        found["problem"] = str(e)
    if not found["installed"]:
        return found
    result = runner(list_command())
    if not result or result[0] != 0:
        found["problem"] = "KDE Connect isn't answering."
        return found
    found["daemon"] = True
    found["devices"] = parse_devices(result[1])
    phone = main_device(found["devices"])
    if phone and phone["reachable"]:
        found["battery"] = parse_battery(
            answer(runner, battery_command(phone["id"])))
        for plugin, _, _ in PLUGINS:
            found["plugins"][plugin] = parse_bool(
                answer(runner, plugin_get_command(phone["id"], plugin)))
    if pairing and valid_id(pairing):
        found["code"] = verification_code(runner, pairing)
    return found


def stage(found):
    """"setup", "done" or "away". ("pair" is chosen by the screen.)"""
    if not found["installed"]:
        return "setup"
    phone = main_device(found["devices"])
    if not phone:
        return "setup"
    return "done" if phone["reachable"] else "away"


# ---- doing things -----------------------------------------------------------

def long_runner(cmd):
    """Like checks.real_runner, with more time for adb."""
    limit = ADB_TIMEOUT if cmd[0] == "adb" else checks.TIMEOUT
    try:
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, errors="replace", timeout=limit,
                           env=dict(os.environ, LC_ALL="C.UTF-8"))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return p.returncode, p.stdout, p.stderr


def act(cmd, test_mode, note, runner=long_runner):
    """Run a command that does something: (ok, output or plain problem)."""
    if test_mode:
        return False, note
    result = runner(cmd)
    if result is None:
        return False, "“%s” did not answer." % cmd[0]
    code, out, err = result
    if code != 0:
        return False, (clean_text(err or out)
                       or "“%s” reported a problem." % cmd[0])
    return True, out


def spawn(cmd, test_mode, note, popen=subprocess.Popen):
    """Open a program in its own window: (ok, process or plain problem)."""
    if test_mode:
        return False, note
    try:
        process = popen(cmd, stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        start_new_session=True)
    except (OSError, ValueError):
        return False, "“%s” couldn't be started." % cmd[0]
    return True, process


def open_messages(start, device):
    """start is spawn() with the test mode filled in: (ok, process/problem)."""
    ok, process = start(["kdeconnect-sms", "--device", check_id(device)])
    if not ok:
        return ok, process
    try:
        code = process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        return True, process
    if code == 0:
        return True, process
    return start(["kdeconnect-sms"])  # in case --device isn't understood


def browse(run, start, device, uid):
    """Show the phone's files: (ok, process or None, or plain problem).

    run is act() and start is spawn(), with the test mode filled in.
    """
    ok, out = run(sftp_command(device, "startBrowsing"))
    if ok and parse_bool(out) is not False:
        return True, None
    ok, out = run(sftp_command(device, "mountAndWait"))
    if not ok:
        return False, out
    if parse_bool(out) is False:
        return False, "The phone's files couldn't be opened."
    ok, out = run(sftp_command(device, "mountPoint"))
    if not ok:
        return False, out
    path = parse_mount_point(out, uid)
    if not path:
        return False, "The phone's folder wasn't where it should be."
    return start(["xdg-open", path])


# ---- phone screen (wireless debugging) --------------------------------------

def parse_address(text):
    """"192.168.1.20:37123" if it is a home address and port, else None."""
    match = re.fullmatch(r"([0-9.]{7,15}):([0-9]{1,5})", (text or "").strip())
    if not match:
        return None
    try:
        host = ipaddress.IPv4Address(match.group(1))
    except ValueError:
        return None
    port = int(match.group(2))
    if (not host.is_private or host.is_loopback or host.is_unspecified
            or host.is_reserved or host.is_multicast
            or not 1 <= port <= 65535):
        return None
    return "%s:%d" % (host, port)


def check_pair_code(text):
    text = (text or "").strip()
    return text if re.fullmatch(r"[0-9]{6}", text) else None


def parse_mdns(text, host):
    """The connect address that phone announces, or None."""
    for line in (text or "").split("\n"):
        words = line.split()
        if len(words) < 3 or "_adb-tls-connect._tcp" not in line:
            continue
        address = parse_address(words[-1])
        if address and address.split(":")[0] == host:
            return address
    return None


def adb_pair(run, address, code):
    """(ok, connect address or None if it must be asked for, or problem)."""
    address, code = parse_address(address), check_pair_code(code)
    if not address or not code:
        return False, "That address or code doesn't look right."
    ok, out = run(["adb", "pair", address, code])
    if not ok:
        return False, out
    if "Successfully paired" not in out:  # adb can fail and still exit 0
        return False, clean_text(out) or "Pairing didn't work."
    ok, services = run(["adb", "mdns", "services"])
    return True, (parse_mdns(services, address.split(":")[0]) if ok else None)


def adb_screen(run, start, address):
    """Connect and open the phone window: (ok, process or problem)."""
    address = parse_address(address)
    if not address:
        return False, "That address doesn't look right."
    ok, out = run(["adb", "connect", address])
    if not ok:
        return False, out
    if not out.strip().startswith(("connected to", "already connected to")):
        return False, clean_text(out) or "Couldn't connect to the phone."
    return start(["scrcpy", "--tcpip=" + address])
