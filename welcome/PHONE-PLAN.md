# Phone Bridge plan (Opus, 2026-12-05). Mock-up approved by Jacob: ../phone-bridge-preview.html
install.py stays unchanged: the tab installs its own packages.
## Files
New welcome/phone.py (logic only, no Gtk; runner like checks.py so checks.real_runner/fake_runner work). Edit welcome/mintpuddle_welcome.py (PAGES "phone" text None; "phone": self.phone_tab in tabs; shot(): add "phone" to waiting, plus phone-pair.png via app.phone_show("pair", phone.SAMPLE_PAIRING)). New welcome/test_phone.py (style of test_checks.py). Add phone keys to welcome/test-data/{fresh,done}/commands.json.
## phone.py (argv lists only; validate device ID before argv or D-Bus path)
ID_RE ^[A-Za-z0-9_-]{1,64}$ ; PLAY_URL https://play.google.com/store/apps/details?id=org.kde.kdeconnect_tp ; PACKAGES kdeconnect scrcpy adb (use checks.package_installed).
list: kdeconnect-cli -l ; lines ^- (.*): (\S+) \(([^)]*)\)$ ; status "paired and reachable"/"paired"/"reachable"; ignore "N devices found". --refresh before a scan.
kdeconnect-cli -d ID --pair | --unpair (also cancel) | --ring | --share ABS_PATH (once per file, absolute path).
SMS: Popen kdeconnect-sms --device ID (flag unverified: fall back to plain kdeconnect-sms).
Browse: gdbus call --session --dest org.kde.kdeconnect --object-path /modules/kdeconnect/devices/ID/sftp --method org.kde.kdeconnect.device.sftp.startBrowsing ; fallback sftp.mountAndWait, sftp.mountPoint, xdg-open only if path under /run/user/UID/.
Battery: gdbus .../ID/battery --method org.freedesktop.DBus.Properties.Get org.kde.kdeconnect.device.battery charge ; parse <(-?\d+)>; hide if missing.
Toggles: gdbus .../ID --method org.kde.kdeconnect.device.isPluginEnabled NAME / setPluginEnabled NAME true|false. kdeconnect_notifications, kdeconnect_clipboard, kdeconnect_mpriscontrol (phone controls laptop players; checked in the 23.08.5 package).
Pairing code: try verificationKey over gdbus, show only if it answers, else "Check that your phone asks to pair with <computer name>".
Phone screen (wireless debugging): dialog for pairing address + 6-digit code; validate ipaddress private, port 1..65535, ^\d{6}$; adb pair HOST:PORT CODE (20 s); connect address from adb mdns services (_adb-tls-connect._tcp) else ask; adb connect (20 s); Popen scrcpy --tcpip=ADDR start_new_session=True; watcher thread reports exit code.
clean_name: drop unicodedata category C*, collapse spaces, max 40 + ellipsis, empty -> "Unnamed phone". Names only via set_text/format_secondary_text, never markup or shell.
local_subnet: ip -4 -o route show default -> dev; ip -4 -o addr show dev DEV -> CIDR; ipaddress network must be private else None.
ufw_enabled(root): etc/ufw/ufw.conf ENABLED=yes.
install_command(subnet, ufw_on): fixed string "sudo apt install kdeconnect scrcpy adb"; if ufw on and subnet known add "sudo ufw allow from <net> to any port 1714:1764 proto tcp comment 'KDE Connect'" and same udp (shlex.quote net). Subnet unknown or public: no rule, say so. End "; echo; read -rp 'Press Enter to close. '". firewall_command = ufw lines only.
facts(runner, root) -> installed, devices[{id,name,paired,reachable}], ufw, subnet, qr_ok. stage(facts): "setup" (not installed or nothing paired), "pair" set by UI after Find, "done" (paired device; "away" if unreachable).
## UI (match mock-up, Gtk.Stack of three views + status label)
setup: 3 numbered rows. Install… = confirm dialog then open terminal (reuse act/terminal_closed pattern, flag self.phone_terminal); "Done ✓" when installed. Show link = dialog with selectable URL + QR drawn with cairo from qrcode get_matrix() if import qrcode works (no PIL). Find my phone sensitive once installed.
pair: reachable unpaired devices each with Pair button; waiting row, code box, warning "Never accept a code you don't recognise", Cancel. Nothing found and ufw on: "Allow through firewall…" (confirm, terminal).
done: "<name> · Connected · battery N%"; rows Send file (chooser, multi), Browse files, Phone screen, Text messages, Ring; 3 Gtk.Switch toggles; Unpair phone… with confirm. Away: all but Unpair insensitive + "Open KDE Connect on the phone, same Wi-Fi". No calls.
## Threading
Every runner/Popen call in daemon thread, results via GLib.idle_add; self.phone_round (newest wins), self.phone_busy greys actions. Poll 5 s only when phone page visible, nothing in flight, no terminal. Pairing poll 2 s, give up after 35 s "The phone didn't answer". Timeouts checks.TIMEOUT, 20 s adb. Never block main thread. Toggle switch changes only after success; revert inside handler_block. After install terminal closes refresh; if kdeconnectd unreachable suggest log out/in. The app never runs sudo itself.
## Test modes
All actions go through phone_act(cmd): in TEST_MODE returns (False, TEST_NOTE) (also for Popen actions, pair, terminal). Detection uses checks.fake_runner with self.source.data. fresh: dpkg-query kdeconnect code 1, kdeconnect-cli null => setup. done: installed, -l "- Galaxy S24 FE: abc_123 (paired and reachable)\n1 device found", battery (<82>,), plugins (true,) => done.
## test_phone.py
parse devices (3 statuses, name containing ": " and "(", count line, empty); bad IDs (../x, -d, spaces, too long) never reach argv; clean_name (\x1b, U+202E, newline, 100 chars, empty); install_command with/without ufw, subnet None, public refused; local_subnet fake output; battery/plugin parsers with garbage; adb address/code checks; stage(); TEST_MODE gate never calls runner (runner that raises); fake fresh=>setup, done=>done.
