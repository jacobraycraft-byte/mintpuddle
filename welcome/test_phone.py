#!/usr/bin/env python3
"""Plain assert tests for phone.py against welcome/test-data. Changes nothing."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
import checks  # noqa: E402
import phone  # noqa: E402

DATA = Path(__file__).resolve().parent / "test-data"
BAD_IDS = ("../x", "-d", "--pair", "a b", "a" * 65, "", "abc\n", "a/b", None)


def never(*_args, **_kwargs):
    raise AssertionError("nothing may be run here")


def raises(func, *args):
    try:
        func(*args)
    except ValueError:
        return True
    return False


def recorder(answers):
    """A stand-in for act(): records commands, answers by a word in them."""
    seen = []

    def run(cmd):
        seen.append(cmd)
        for word, result in answers.items():
            if word in " ".join(cmd):
                return result
        return False, "no"
    return run, seen


def test_parse_devices():
    found = phone.parse_devices(
        "- Galaxy S24 FE: abc_123 (paired and reachable)\n"
        "- Old: phone (blue): def456 (paired)\n"
        "- New one: ghi789 (reachable)\n"
        "- Evil: ../x (reachable)\n"
        "3 devices found\n")
    assert [d["id"] for d in found] == ["abc_123", "def456", "ghi789"], found
    assert found[1]["name"] == "Old: phone (blue)", found
    assert [(d["paired"], d["reachable"]) for d in found] == [
        (True, True), (True, False), (False, True)]
    assert phone.parse_devices("") == []
    assert phone.parse_devices("0 devices found\n") == []


def test_bad_ids():
    for bad in BAD_IDS:
        assert not phone.valid_id(bad), bad
        assert raises(phone.device_command, bad, "--pair"), bad
        assert raises(phone.share_command, bad, "/tmp/x"), bad
        assert raises(phone.battery_command, bad), bad
        assert raises(phone.sftp_command, bad, "startBrowsing"), bad
        assert raises(phone.plugin_set_command, bad,
                      "kdeconnect_clipboard", True), bad
        assert raises(phone.open_messages, never, bad), bad
        assert raises(phone.browse, never, never, bad, 1000), bad
        assert raises(phone.code_command, bad), bad
    assert phone.valid_id("abc_123") and phone.valid_id("a" * 64)
    assert raises(phone.share_command, "abc", "relative.txt")
    assert raises(phone.device_command, "abc", "--other")
    assert raises(phone.plugin_get_command, "abc", "kdeconnect_other")


def test_clean_name():
    assert phone.clean_name("a\x1b[31mb") == "a[31mb"
    assert phone.clean_name("abc‮def") == "abcdef"
    assert "\n" not in phone.clean_name("one\ntwo")
    assert phone.clean_name("  a    b  ") == "a b"
    assert phone.clean_name("x" * 100) == "x" * 40 + "…"
    assert phone.clean_name("") == "Unnamed phone"
    assert phone.clean_name("\x00​") == "Unnamed phone"
    assert phone.clean_name("<b>hi</b>") == "<b>hi</b>"  # shown as plain text


def test_install_command():
    plain = phone.install_command("192.168.1.0/24", False)
    assert plain.startswith("sudo apt install kdeconnect scrcpy adb; echo")
    assert "ufw" not in plain and plain.endswith("'Press Enter to close. '")
    walled = phone.install_command("192.168.1.23/24", True)
    for proto in ("tcp", "udp"):
        assert ("sudo ufw allow from 192.168.1.0/24 to any port 1714:1764 "
                "proto %s comment 'KDE Connect'" % proto) in walled, walled
    for subnet in (None, "", "8.8.8.0/24", "0.0.0.0/0", "1.2.3.4/32",
                   "192.168.1.0/24; rm -rf /", "127.0.0.0/8"):
        command = phone.install_command(subnet, True)
        assert "ufw allow" not in command, (subnet, command)
        assert "no firewall rule" in command.replace("'\"'\"'", "'"), command
        assert phone.firewall_command(subnet) is None, subnet
    only = phone.firewall_command("10.0.0.0/24")
    assert only.count("ufw allow") == 2 and "apt" not in only


def test_local_subnet():
    def net(route, addr):
        return checks.fake_runner({
            "ip -4 -o route show default": route,
            "ip -4 -o addr show dev wlp1s0": addr})

    route = "default via 192.168.1.1 dev wlp1s0 proto dhcp\n"
    addr = "3: wlp1s0    inet 192.168.1.23/24 brd 192.168.1.255 scope global\n"
    assert phone.local_subnet(net(route, addr)) == "192.168.1.0/24"
    assert phone.local_subnet(net(route, "3: x inet 8.8.4.4/24\n")) is None
    assert phone.local_subnet(net(route, "garbage")) is None
    assert phone.local_subnet(net("", addr)) is None
    assert phone.local_subnet(net("default dev --help\n", addr)) is None
    assert phone.local_subnet(lambda cmd: None) is None


def test_ufw():
    assert not phone.ufw_enabled(DATA / "missing")
    scratch = DATA / ".scratch-ufw"
    conf = scratch / "etc" / "ufw" / "ufw.conf"
    conf.parent.mkdir(parents=True, exist_ok=True)
    try:
        conf.write_text("# x\nENABLED=yes\n")
        assert phone.ufw_enabled(scratch)
        conf.write_text("ENABLED=no\n")
        assert not phone.ufw_enabled(scratch)
    finally:
        conf.unlink()
        for folder in (conf.parent, scratch / "etc", scratch):
            folder.rmdir()


def test_value_parsers():
    assert phone.parse_battery("(<82>,)\n") == 82
    for junk in ("(<-1>,)", "(<999>,)", "", "nonsense", "(<abc>,)", None):
        assert phone.parse_battery(junk) is None, junk
    assert phone.parse_bool("(true,)\n") is True
    assert phone.parse_bool("(false,)") is False
    for junk in ("", "true", "(maybe,)", None):
        assert phone.parse_bool(junk) is None, junk
    assert phone.parse_code("('7f3a91c2',)\n") == "7F3A 91C2"
    for junk in ("", "('<b>',)", "Error: no such method", None):
        assert phone.parse_code(junk) is None, junk
    good = "('/run/user/1000/abc/storage',)"
    assert phone.parse_mount_point(good, 1000) == "/run/user/1000/abc/storage"
    for junk in ("('/etc',)", "('/run/user/1000/../0/x',)",
                 "('/run/user/10001/x',)", "('',)", "x"):
        assert phone.parse_mount_point(junk, 1000) is None, junk


def test_adb_checks():
    assert phone.parse_address(" 192.168.1.20:37123 ") == "192.168.1.20:37123"
    for bad in ("8.8.8.8:5555", "192.168.1.20", "192.168.1.20:0",
                "192.168.1.20:65536", "127.0.0.1:5555", "0.0.0.0:5555",
                "255.255.255.255:5", "999.1.1.1:5", "host:5555", "-s:1",
                "192.168.1.20:5 ; id", ""):
        assert phone.parse_address(bad) is None, bad
    assert phone.check_pair_code("012345") == "012345"
    for bad in ("12345", "1234567", "12345a", "١٢٣٤٥٦", ""):
        assert phone.check_pair_code(bad) is None, bad
    services = ("List of discovered mdns services\n"
                "adb-X\t_adb-tls-connect._tcp.\t192.168.1.99:40000\n"
                "adb-Y\t_adb-tls-connect._tcp.\t192.168.1.20:41555\n")
    assert phone.parse_mdns(services, "192.168.1.20") == "192.168.1.20:41555"
    assert phone.parse_mdns(services, "192.168.1.7") is None
    assert phone.adb_pair(never, "8.8.8.8:1", "123456")[0] is False
    assert phone.adb_screen(never, never, "nope")[0] is False
    run, _ = recorder({"adb pair": (True, "Failed: wrong code")})
    assert phone.adb_pair(run, "192.168.1.20:37123", "123456")[0] is False
    run, _ = recorder({"adb pair": (True, "Successfully paired to x"),
                       "mdns": (True, services)})
    assert phone.adb_pair(run, "192.168.1.20:37123", "123456") == (
        True, "192.168.1.20:41555")
    run, _ = recorder({"connect": (True, "failed to connect to x")})
    assert phone.adb_screen(run, never, "192.168.1.20:41555")[0] is False
    run, _ = recorder({"connect": (True, "connected to x")})
    started = []
    phone.adb_screen(run, lambda cmd: (started.append(cmd) or True, None),
                     "192.168.1.20:41555")
    assert started == [["scrcpy", "--tcpip=192.168.1.20:41555"]], started


def test_browse():
    run, seen = recorder({"startBrowsing": (True, "(true,)")})
    assert phone.browse(run, never, "abc", 1000) == (True, None)
    run, seen = recorder({"mountAndWait": (True, "(true,)"),
                          "mountPoint": (True, "('/etc',)")})
    assert phone.browse(run, never, "abc", 1000)[0] is False
    run, seen = recorder({"mountAndWait": (True, "(true,)"),
                          "mountPoint": (True, "('/run/user/1000/abc',)")})
    opened = []
    phone.browse(run, lambda cmd: (opened.append(cmd) or True, None),
                 "abc", 1000)
    assert opened == [["xdg-open", "/run/user/1000/abc"]], opened


def test_stage():
    def facts(installed, *devices):
        return {"installed": installed, "devices": [
            {"id": "a", "name": "n", "paired": p, "reachable": r}
            for p, r in devices]}

    assert phone.stage(facts(False, (True, True))) == "setup"
    assert phone.stage(facts(True)) == "setup"
    assert phone.stage(facts(True, (False, True))) == "setup"
    assert phone.stage(facts(True, (True, False))) == "away"
    assert phone.stage(facts(True, (True, False), (True, True))) == "done"


def test_gate():
    assert phone.act(["kdeconnect-cli", "--refresh"], True, "note",
                     runner=never) == (False, "note")
    assert phone.spawn(["scrcpy"], True, "note", popen=never) == (False, "note")
    assert phone.act(["x"], False, "", runner=lambda c: None)[0] is False
    assert phone.act(["x"], False, "", runner=lambda c: (1, "", "a\x1bb")) == (
        False, "ab")


def test_fake_data():
    for name, stage in (("fresh", "setup"), ("done", "done")):
        root = DATA / name
        found = phone.facts(checks.fake_runner(checks.load_fake(root)), root)
        assert phone.stage(found) == stage, found
        assert found["subnet"] == "192.168.1.0/24", found
    assert found["devices"][0]["name"] == "Galaxy S24 FE", found
    assert found["battery"] == 82 and found["code"] is None, found
    assert list(found["plugins"].values()) == [True, True, True], found


def main():
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for test in tests:
        test()
        print("pass:", test.__name__)
    print("all %d tests passed" % len(tests))


if __name__ == "__main__":
    main()
