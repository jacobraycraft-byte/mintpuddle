# Plan: Health & Undo and Tune-up tabs (Opus plan, 2026-12-05)

## Files
- NEW welcome/checks.py (no Gtk). Read-only checks returning [{key,title,desc,state,detail}], state in ok/warn/bad/off wording below. Functions take root="/" and a runner (command -> output) so tests can fake files and commands; 10 s timeout per command. Includes parsers parse_log, sched_of, parse_disk_usage and tuneup_unlocked(tune_up_dir).
- welcome/mintpuddle_welcome.py: add tuneup_tab(), health_tab(), helper setting_row(), CSS label.state.ok #6ccb5f, .warn #fce100, .bad #ff99a4, .off #c5c5c5; reuse .card, .statusbar, button.accent. Put the tabs into PAGES instead of their placeholders; Phone Bridge stays a placeholder. Add --fake done|fresh. --shot DIR saves looks.png, tuneup.png, health.png (switch pages in the offscreen window before each save) and writes nowhere else. Checks run in a background thread.
- NEW welcome/test-data/{done,fresh}/: fake root with etc/updatedb.conf, sys/block/sda/queue/{rotational,scheduler}, var/log/tune-up.log (shortened copy of the real one), timeshift/snapshots/<names>/, commands.json of fake command output, and a fake tune-up dir with a CHECKED file for done (open lock); fresh has none (locked). In --fake mode the looks current/history also come from fake data.
- NEW welcome/test_checks.py: plain assert tests against test-data.

## Lock
File tune-up/CHECKED, sha256sum format, one line each for tune-up.sh and undo-tune-up.sh. If missing or any hash differs: buttons "Preview…", "Run tune-up…", "Undo tune-up…" greyed out with note "Waiting for a safety check of the tune-up script." NEVER create tune-up/CHECKED (the real one).

## Tune-up tab
Title "Tune-up", subtitle "Make this computer quicker. Nothing changes until you say yes." Scrolling list of rows (name, one plain line, label right: Done / Not done / Not needed / Can't check). No tick boxes. Bottom status bar like Looks: "N of 10 done" or the lock message, button "Preview…" and accent "Run tune-up…". Rows (no root; follow detect_* in tune-up/tune-up.sh):
1 Search skips backups: PRUNEPATHS= line in /etc/updatedb.conf contains /timeshift
2 Logs capped at 200 MB: /etc/systemd/journald.conf.d/tune-up.conf exists; detail from journalctl --disk-usage
3 Smoother disk (BFQ): every /sys/block/sd* with queue/rotational=1 shows [bfq] in queue/scheduler; no spinning disk = Not needed
4 ModemManager off: systemctl is-enabled is disabled/masked and is-active not active
5 Sensor helper blocked: is-enabled iio-sensor-proxy is masked
6 e2scrub_reap off: is-enabled disabled/masked
7 Ollama uses less memory: systemctl show ollama -p Environment has OLLAMA_KEEP_ALIVE=2m and OLLAMA_MAX_LOADED_MODELS=1; unit not found = Not needed
8 Freeze guard: dpkg-query -W -f='${db:Status-Abbrev}' earlyoom starts ii and is-active earlyoom active
9 Old kernel removed: dpkg-query -W -f='${db:Status-Abbrev}|${Package}\n' has no ii line matching 7.0.0-42
10 snapd removed: snapd not ii
A command that fails to run or times out = Can't check (never Done).

## Health & Undo tab
Check-up card rows (Good / Look at this / Can't check): Storage (shutil.disk_usage root; warn <10 GB or <10% free; fake mode supplies numbers), Memory (/proc/meminfo), Safety snapshots (list /timeshift/snapshots, newest + age, warn >7 days), Services with problems (systemctl --failed --no-legend --plain), Updates waiting (apt list --upgradable, count lines with "/", label "as of last refresh"; never refresh).
Undo changes card: Desktop look: looks/mintpuddle_looks.py current + top line of history; its "Undo last change" button reuses the existing start(("back",), ...) and busy state (no copied code; disable it in fake/shot mode as for others). Tune-up: parse /var/log/tune-up.log (runs start "tune-up run <ID>", then "options:" lines with/without --undo, "Snapshot made: <name>"; read the real log first for the exact format; ignore preview/undo runs for "last tune-up"); show "Last tune-up: <date>, safety snapshot <name>", locked "Undo tune-up…" button, and "Or restore snapshot <name> in Timeshift." Without sudo /var/lib/tune-up is unreadable: do not rely on running the undo script to detect anything. Page scrolls if needed.

## Actions safety
App never runs sudo itself. One function open_terminal() is the ONLY place that launches a terminal; it raises in --fake or --shot mode. Each action: confirm dialog like the Looks one (Cancel default), then gnome-terminal --wait --title "MintPuddle tune-up" -- bash -c CMD (fallback x-terminal-emulator -e bash -c CMD). CMD = "sudo bash <shlex.quote(path)> --apply; echo; read -rp 'Press Enter to close. '"; preview = "bash <tune-up.sh>" without sudo; undo = sudo bash undo-tune-up.sh --apply. Re-check the lock at click time. One terminal at a time; action buttons greyed until it closes, then re-check statuses.

## Rules and acceptance
- Do not edit or run tune-up.sh / undo-tune-up.sh (not even preview or selftest), do not edit looks/. Never real apply/back/undo, never sudo, never write desktop settings.
- Run: python3 -m py_compile welcome/*.py; python3 welcome/test_checks.py; --shot welcome/shot-fresh --fake fresh; --shot welcome/shot-done --fake done; --shot welcome/shot-real. 900x640, matches Looks page, nothing cut off (scroll). Look at the pictures and fix layout.
- done shows "10 of 10 done", last run 2026-12-05 01:02, snapshot 2026-12-05_01-05-28; fresh shows Not done and locked; real shows 10 of 10 done and locked.
- The .before-tabs.py and .green-backup.py files are backups: leave them.
