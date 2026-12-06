# Spec: `tune-up.sh` (PLAN.md Stage B)

**Verified on this machine (read-only, no sudo):**
- **System:** Mint 22.3 zena, bash 5.2. Running kernel is **7.0.0-44**.
- **Disk:** sda is an ST500LM000 SSHD, rotational=1, scheduler `[mq-deadline]`. BFQ is a module (`CONFIG_IOSCHED_BFQ=m`) and is not loaded now.
- **Memory:** 7.6G RAM. Swap is zram0 3.8G plus /swapfile 2G (5.8G total, 1.2G in use). systemd-oomd is not installed.

## 0. Facts the script must rely on
- **Kernels installed:** 6.14.0-37, 7.0.0-42, 7.0.0-43 (marked auto) and 7.0.0-44 (running, marked manual).
  - The 7.0.0-42 set is exactly these 8 packages, all marked manual:
    `linux-headers-7.0.0-42-generic linux-hwe-7.0-headers-7.0.0-42 linux-hwe-7.0-tools-7.0.0-42 linux-image-7.0.0-42-generic linux-main-modules-v4l2loopback-7.0.0-42-generic linux-main-modules-zfs-7.0.0-42-generic linux-modules-7.0.0-42-generic linux-tools-7.0.0-42-generic`
  - `apt-get -s purge <those 8>` shows 8 Purg lines, 0 Inst, and does not touch the metapackage `linux-generic-hwe-24.04`.
  - The archive still carries version 7.0.0-42.42~24.04.1, about 200 MB to download.
  - GRUB is set to `GRUB_DEFAULT=0` with a hidden menu and `TIMEOUT=0`. To boot 6.14 Jacob must hold Shift or Esc at boot.
- **snapd 2.78+ubuntu24.04:**
  - No snaps are installed: `snap list` says "No snaps are installed yet", `/var/lib/snapd/snaps` only has `partial`, and there are no squashfs mounts.
  - `apt-get -s purge snapd` removes only snapd. apt also lists 5 android-lib* packages as autoremovable. They were already autoremovable, so the script must **never** run autoremove.
  - Mint's pin has been disabled: `/etc/apt/preferences.d/nosnap.bak` exists (Pin-Priority -10) and there is no `nosnap.pref`.
- **Units:**

  | Unit | is-enabled | is-active | Notes |
  |---|---|---|---|
  | ModemManager | enabled | active | Alias `dbus-org.freedesktop.ModemManager1.service` exists. D-Bus Exec=/bin/false, so it can only start through systemd. |
  | iio-sensor-proxy | **static** | active | Started by udev rule 80-iio-sensor-proxy.rules. `/sys/bus/iio/devices` does not exist, so it has nothing to do. |
  | e2scrub_reap | enabled | inactive | oneshot |
  | e2scrub_all.timer | enabled | (not checked) | Not in scope. Mention only. |
  | ollama | enabled | active | Unit file is `/etc/systemd/system/ollama.service` with `Restart=always`, `RestartSec=3`. There is no `ollama.service.d/` yet. Ollama version is 0.40.16. |

- **LVM:** lvm2 is installed but unused. lsblk shows plain ext4 on sda3, no TYPE=lvm, and swap is a file. Disabling e2scrub is safe.
- **Journal:** 697M. `/etc/systemd/journald.conf` has no settings, there is no `journald.conf.d/`, and journal storage is persistent.
- **updatedb:** `/etc/updatedb.conf` is a plocate conffile with one `PRUNEPATHS="..."` line that has no `/timeshift`. `plocate-updatedb.timer` runs daily.
- **earlyoom:** not installed. Candidate 1.7-2 (universe). `apt-get -s install earlyoom` would install only earlyoom.
- **Timeshift:**
  - Version 25.12.4, rsync mode. Backups go to the root disk itself (backup UUID = root UUID). /home/USER and /root are excluded.
  - Schedule: monthly 2, weekly 3, daily 5.
  - The CLI has `--create --comments --tags O --scripted --yes`.
- **No root needed for checks:** Jacob is in `adm`, so `journalctl --disk-usage` works without root. `apt-get -s` also works without root.
- **Other:** ADP1 online=1. There is no BAT entry, so the AC check is a warning only. shellcheck is not installed.

## 1. CLI and flow
File: `./tune-up/tune-up.sh`. Add an optional one-line wrapper `undo-tune-up.sh` that runs `exec "$(dirname "$0")/tune-up.sh" --undo "$@"`.

| Command | Root? | Effect |
|---|---|---|
| `bash tune-up.sh` | no | Dry run: checks, simulations and the exact commands it would run. Changes nothing. |
| `sudo bash tune-up.sh --apply` | yes | Makes the changes. |
| `bash tune-up.sh --undo` | no | Dry run of the undo. |
| `sudo bash tune-up.sh --undo --apply` | yes | Undoes the changes. |
| `--selftest` | no | See section 6. |
| `--help` | no | Usage. |

Reject unknown flags. If `--apply` is given and `EUID != 0`, print "run with sudo" and exit 1. If `EUID == 0` without `--apply`, still do a dry run.

**Order of operations in apply mode:**
1. **Preflight.** Abort on any failure.
2. **Questions.** For each step: detect its state and print it in plain words. If it is already done, print "already done, skipping" and do not ask. Otherwise ask y/n (default No) using `read -r ... </dev/tty`. If there is no tty, treat the answer as No.
3. **Confirm.** Print a summary of the chosen steps and ask "Go ahead? [y/N]".
4. **Snapshot.** Take the Timeshift snapshot, or abort. Nothing has changed before this point.
5. **Run the steps** in this order: updatedb, journald, BFQ, services, ollama, earlyoom, kernel, snapd. The apt steps go last.
6. **Verify.** Run a check after every step and print a final report: done / skipped / failed.

**Dry run:** runs the same detection and questions. Instead of acting it prints `WOULD RUN: <cmd>` and does no snapshot. Wrap every state-changing command in `run(){ if ((APPLY)); then log "RUN: $*"; "$@"; else log "WOULD RUN: $*"; fi; }`. Never pipe into or eval inside `run`; use small helper functions instead.

**Errors:** use `set -Eeuo pipefail` with `trap 'fail $LINENO' ERR`. `fail` logs the line and the step, stops further steps, and tells Jacob: "Nothing more was changed. To roll back: sudo bash tune-up.sh --undo --apply (or restore Timeshift snapshot <name>)". Put `|| true` on detection commands that may legitimately return non-zero, for example `systemctl is-enabled` returns 1 for disabled units.

**Logging:** `exec > >(tee -a "$LOG") 2>&1`.
- Apply mode: `LOG=/var/log/tune-up.log`.
- Dry run: `LOG=$HOME/tune-up-dryrun.log`.
- Each run starts with a header: RUN_ID (`date +%Y%m%d-%H%M%S`), the arguments, `uname -r`, and the snapshot name.

**Run state directory:** `/var/lib/tune-up/runs/$RUN_ID/` (root-only, 0700) containing:
- `undo.list`: append-only, written **before** each action (write-ahead), with `|`-separated fields and no eval.
- `files/<abs path>`: byte-exact backups made with `cp -a --parents`.
- `debs/`: downloaded copies of removed packages.
- `done.list`: written after each step is verified.
- `UNDONE`: marker file created by undo.

Every undo handler must be a no-op if its action never happened, for example `unmask` on a unit that is not masked.

**Managed files** start with `# Created by tune-up.sh RUN_ID. Remove with: sudo bash tune-up.sh --undo --apply`. Write them with a helper `put_file path content`. In apply mode it does the following:
- If the file exists and is identical (`cmp -s`), skip.
- If the file exists and differs, warn and skip the step. Never overwrite something the user edited.
- Otherwise record `file|PATH|absent`, write the file with `install -m 0644 -o root -g root`, then record its sha256 in the manifest.

## 2. Preflight (abort on fail)
- `/etc/os-release` must have `ID=linuxmint` and `VERSION_ID=22.3`. Otherwise refuse.
- `uname -r` must not be `7.0.0-42-generic`. If it is, abort the kernel step and tell Jacob to reboot into the newest kernel.
- At least 3 GB free on `/` (`df --output=avail -B1 /`). The snapshot, the deb backups and `/boot` all live on sda3.
- No package manager running. Check with `fuser /var/lib/dpkg/lock-frontend` (warn only in dry run). In apply mode, also pass `-o DPkg::Lock::Timeout=300` to every apt-get call.
- If `/sys/class/power_supply/ADP1/online` is not 1, warn.
- `command -v timeshift systemctl apt-get dpkg-query udevadm`.
- Never run `apt-get update`, `upgrade` or `autoremove`. If a download fails, tell Jacob: "open Update Manager, refresh, then run again".

## 3. Timeshift snapshot (apply only, before any change)
1. Save the list of existing snapshot names: `ls -1 /timeshift/snapshots`. Avoid parsing `--list` output.
2. Run `timeshift --create --comments "before tune-up $RUN_ID" --tags O --scripted --yes`.
   - Tag O means on-demand, so the scheduled snapshots and their retention are untouched.
   - Expect it to take several minutes on this disk.
3. Check success independently of the exit code, because Timeshift exit codes are unreliable. Exactly one new directory must exist in `/timeshift/snapshots/`, and it must contain `info.json` and a non-empty `localhost/`.
4. If any check fails, print "snapshot failed, nothing was changed" and exit 2.
5. Write the snapshot name to the log and to `runs/$RUN_ID/snapshot`.

**Plain-language note for Jacob:** this snapshot is on the same disk and does not include /home. It rolls back system changes only.

## 4. Steps
For each step: **done-check**, **apply**, **record**, **verify**, **undo**.

### S1: /timeshift in updatedb PRUNEPATHS
- **Done-check:** `grep -Eq '^PRUNEPATHS=".*(^|[" ])/timeshift([" ]|$)' /etc/updatedb.conf`
- **Apply:**
  1. Check there is exactly one `^PRUNEPATHS=` line (`grep -c`). If not, skip with a warning.
  2. Back up the file to `files/`.
  3. Record `file|/etc/updatedb.conf|backup|<sha-before>`.
  4. Run `sed -i -E '/^PRUNEPATHS=/ s#"[[:space:]]*$# /timeshift"#' /etc/updatedb.conf`.
- **Verify:** the done-check passes and `diff` against the backup changed exactly one line.
- **Rebuild:** do not run `updatedb` now. The daily timer rebuilds the index and drops the /timeshift entries.
- **Undo:** if the current sha256 equals the recorded after-sha, `cp -a` the backup back. If it differs, warn and ask first.
- **Note:** dpkg may ask about this conffile on a future plocate upgrade. Keeping the local version is correct.

### S2: Journal cap 200M
- **Done-check:** `/etc/systemd/journald.conf.d/tune-up.conf` exists with the expected content.
- **Apply:**
  1. `put_file` the drop-in with content `[Journal]\nSystemMaxUse=200M`.
  2. `systemctl restart systemd-journald`
  3. `journalctl --vacuum-size=200M`
- **Verify:** `journalctl --disk-usage` reports 210M or less.
- **Undo:** remove the drop-in, `rmdir` the directory if empty, and restart journald.
- **Irreversible part:** the deleted old logs cannot be restored. Say this in the y/n question.

### S3: BFQ for the spinning disk only
- **Detect:** loop over `/sys/block/sd*`. Pick disks with `queue/rotational == 1`. Expect exactly `sda`; otherwise list them and ask. Read the current scheduler from the bracketed entry: `sed -E 's/.*\[([^]]+)\].*/\1/'`.
- **Done-check:** both files below exist with identical content **and** the scheduler shows `[bfq]`.
- **Apply:**
  1. Record `sched|sda|mq-deadline`.
  2. `put_file /etc/modules-load.d/tune-up-bfq.conf` with the line `bfq`.
  3. `put_file /etc/udev/rules.d/60-tune-up-bfq.rules` with:
     `ACTION=="add|change", SUBSYSTEM=="block", KERNEL=="sd[a-z]", ATTR{queue/rotational}=="1", ATTR{queue/scheduler}="bfq"`
  4. `udevadm control --reload`
  5. `modprobe bfq`
  6. `echo bfq > /sys/block/sda/queue/scheduler`. Use a helper function, because `run` cannot redirect.
- **Verify:** `cat /sys/block/sda/queue/scheduler` shows `[bfq]`.
- **Undo:** remove both files, `udevadm control --reload`, then write the recorded scheduler back to sysfs. Leave the module loaded; it is harmless and gone after reboot.
- **Effect:** the zram0 and sr0 devices are untouched, because the rule matches only rotational sd disks.

### S4: Disable services
Record `unit|NAME|<is-enabled>|<is-active>` before each change. Each unit gets its own question.

- **ModemManager:** `systemctl disable --now ModemManager.service`. Disabling also removes the dbus-org alias, so NetworkManager cannot restart it.
  - Done when is-enabled is disabled or masked and the unit is inactive.
- **iio-sensor-proxy:** it is static and started by udev, so `disable` does nothing. Use `systemctl mask --now iio-sensor-proxy.service`.
  - Before masking, abort this unit if a real file already exists at `/etc/systemd/system/iio-sensor-proxy.service`.
  - Done when is-enabled is `masked`.
- **e2scrub_reap:**
  - **Guard:** `lsblk -nr -o TYPE | grep -qx lvm`. If true, skip and explain why. Today it is false.
  - **Apply:** `systemctl disable e2scrub_reap.service`.
  - **Optional, mention only:** `e2scrub_all.timer` is also useless without LVM, but it is not in scope. Leave it.
- **Undo, per unit:**
  1. `systemctl unmask NAME`, only if it is masked now.
  2. If it was `enabled`, `systemctl enable NAME`.
  3. If it was `active`, `systemctl start NAME`.
- **Never touch:** cups, cups-browsed, avahi-daemon, bluetooth, nouveau, the timeshift cron jobs and any `--user` units. Add a final assertion that these units have the same is-enabled and is-active values as at preflight. Snapshot those values at preflight and diff them at the end.

### S5: ollama keep-alive 2m, 1 model
- **Drop-in:** `/etc/systemd/system/ollama.service.d/tune-up.conf`:
  ```
  [Service]
  Environment="OLLAMA_KEEP_ALIVE=2m"
  Environment="OLLAMA_MAX_LOADED_MODELS=1"
  ```
  Use a drop-in rather than editing `ollama.service`, because the ollama installer rewrites that file.
- **Apply:**
  1. `put_file` the drop-in.
  2. `systemctl daemon-reload`
  3. Ask separately: "restart ollama now? (unloads any model)". If yes, `systemctl restart ollama`.
- **Verify:** `systemctl show ollama -p Environment` contains both variables.
- **Undo:** remove the drop-in, `rmdir` the directory if empty, `daemon-reload`, and restart ollama if it was active.
- **Pitfall:** a client that sends `keep_alive` in its API requests overrides `OLLAMA_KEEP_ALIVE`.

### S6: earlyoom, prefer killing ollama
- **Done-check:** `dpkg-query -W -f='${db:Status-Abbrev}' earlyoom` is `ii`, `/etc/default/earlyoom` matches the managed content, and the service is active.
- **Simulation gate:** parse the `^(Inst|Remv|Purg)` lines of `apt-get -s install earlyoom`. They must be exactly `Inst earlyoom`. Anything else aborts the step.
- **Apply:**
  1. Record `pkg-installed|earlyoom`, meaning it was absent before.
  2. `DEBIAN_FRONTEND=noninteractive apt-get install -y -o DPkg::Lock::Timeout=300 earlyoom`
  3. Back up the packaged `/etc/default/earlyoom`, then write it with:
     ```
     EARLYOOM_ARGS="-r 3600 -m 6 -s 20 --prefer ^(ollama)$ --avoid ^(cinnamon|Xorg|systemd|lightdm|timeshift|rsync|dpkg|apt|apt-get)$"
     ```
  4. `systemctl enable earlyoom`
  5. `systemctl restart earlyoom`
- **Quoting pitfall:** do not put quotes or spaces inside the regexes. systemd splits `$EARLYOOM_ARGS` on whitespace and passes quote characters through literally. Before writing, check that `systemctl cat earlyoom` uses `$EARLYOOM_ARGS` and not `${EARLYOOM_ARGS}`.
- **Why only ^(ollama)$:** the ollama server and its runner subprocess both show as `ollama` in comm. The runner holds the model's memory, so it gets picked. ollama then restarts in 3s, which is acceptable.
- **Thresholds:** earlyoom kills only when available RAM is ≤6% **and** free swap is ≤20%. Swap here is 5.8G of zram plus a swapfile. Flag this as a tuning knob: if freezes continue, lower the swap side, for example `-s 40`.
- **Verify:** `journalctl -u earlyoom -b --since "-1min"` contains "Preferring to kill process names that match regex" and "avoid".
- **Undo:** `apt-get purge -y earlyoom`. This also removes its conffile and unit links.

### S7: Remove kernel 7.0.0-42 only
- **Discover:** `dpkg-query -W -f='${db:Status-Abbrev}|${Package}|${Version}\n' | awk -F'|' '$2 ~ /7\.0\.0-42(-generic)?$/'`.
- **Hard abort if any of these fail:**
  - The discovered set equals the 8-package list in section 0. A sorted comparison is enough.
  - `uname -r` is not inside any discovered name.
  - Packages `linux-image-$(uname -r)` and `linux-image-6.14.0-37-generic` are `ii`, and `/boot/vmlinuz-6.14.0-37-generic` exists.
  - The simulation `apt-get -s purge <8>`: its Remv/Purg set equals the 8 exactly, it has no `Inst` lines, and it does not contain `linux-generic-hwe-24.04`, `6.14.0-37` or the running version.
- **Backup for an exact undo:**
  1. Record `apt-mark showmanual`/`showauto` for each package.
  2. `cd debs && apt-get download <pkg>=<ver>` for all 8.
  3. Verify that 8 .deb files exist and that `dpkg-deb -f x.deb Package Version` matches each one.
  4. Then record `pkg-removed|<pkg>|<ver>|manual|debs/<file>`.
  - Running `apt-get download` as root prints an "unsandboxed" warning. Ignore it, or `chown _apt` the directory first.
- **Apply:** `apt-get purge -y -o DPkg::Lock::Timeout=300 <8 names>`. The postrm hooks run update-grub.
- **Verify:**
  - None of the 8 packages is `ii` or `rc`.
  - `/boot/vmlinuz-7.0.0-42-generic` is gone, while the 6.14 and 7.0.0-44 kernels remain.
  - `grep -c "menuentry.*6.14.0-37" /boot/grub/grub.cfg` returns at least 1.
  - If `/lib/modules/7.0.0-42-generic` remains, only report it. Never `rm -rf`.
- **Undo:**
  1. `apt-get install -y --no-install-recommends <rundir>/debs/*.deb`. Installing from the saved debs works offline and gives the exact versions.
  2. `apt-mark manual` the packages that were manual. Today all 8 were.
  3. Confirm `/boot/vmlinuz-7.0.0-42-generic` is back.
- **Leave 7.0.0-43 alone.** It is auto-marked, so Update Manager may autoremove it later. That is outside this script.

### S8: Remove snapd (no snaps)
- **Guard, abort if any is true:**
  - `snap list 2>&1` lists anything other than "No snaps are installed".
  - `ls /var/lib/snapd/snaps/*.snap` matches anything.
  - `findmnt -t squashfs -n` shows anything.
- **Simulation gate:** the Purg/Remv set of `apt-get -s purge snapd` must be exactly `{snapd}`, with no Inst lines. The autoremovable notice is expected; do **not** autoremove.
- **Backup:**
  1. Record the version, the manual/auto mark, and the is-enabled/is-active state of `snapd.service snapd.socket snapd.seeded.service snapd.apparmor.service`.
  2. `apt-get download snapd=<ver>` into `debs/`.
  3. Record `pkg-removed|snapd|...`.
- **Apply:** `apt-get purge -y snapd`. Purge is fine because there is no snap data. It removes `/var/lib/snapd`, and `/snap` may remain.
- **Sub-question, Mint's nosnap pin:** "Block snapd from being reinstalled by other packages (Mint's default)? [y/N]"
  - Yes: record `rename|/etc/apt/preferences.d/nosnap.bak|/etc/apt/preferences.d/nosnap.pref`, then `mv` it.
  - If `nosnap.pref` already exists, skip.
- **Verify:** snapd is not installed. If the pin was chosen, `apt-cache policy snapd` shows priority -10.
- **Undo, in this order:**
  1. **Undo the rename first.** Otherwise the -10 pin can block the reinstall.
  2. `apt-get install -y <rundir>/debs/snapd_*.deb`
  3. Restore the apt mark.
  4. Restore each recorded unit state with enable/start.
- **Exact-undo limit:** `/var/lib/snapd` comes back freshly seeded, not byte-identical. That is acceptable because no snaps existed. The Timeshift snapshot is the byte-exact fallback.

## 5. Undo mode
- **Which runs:** process every run directory without an `UNDONE` marker, newest first. This puts the machine back to its state before the first tune-up, even if the script was run several times; an idempotent rerun records nothing, so the oldest run holds the real originals.
- **Order:** within a run, read `undo.list` in reverse (`tac`), grouped by step. Ask y/n per step. A dry run prints `WOULD RUN`.
- **After each step:** run a verify check, for example the scheduler, unit states, `dpkg -l` and file sha256 values.
- **Edited files:** refuse to overwrite or delete a managed file whose sha256 changed since the apply. Ask first.
- **Finish:** write `UNDONE` to the run directory only when every step in it was undone. Log everything to `/var/log/tune-up.log`.
- **Fallback:** always print the Timeshift snapshot name. Restoring it reverts everything, including the journal-related config. It does not bring back vacuumed logs, because those were deleted after the snapshot.

## 6. Testing without root
1. `bash -n tune-up.sh`. Also run `shellcheck` if Jacob agrees to install it; it is not installed now.
2. `bash tune-up.sh`: a full dry run as your user. It must:
   - never call sudo or write outside `$HOME/tune-up-dryrun.log`;
   - show each step's current state, the apt simulations and the parsed Remv/Inst sets;
   - print the exact `WOULD RUN` commands.

   Expected today: every step is "not done". The kernel set is the 8 packages, the snapd set is `{snapd}`, and earlyoom shows `Inst earlyoom` only.
3. `bash tune-up.sh --undo`: prints "nothing to undo". It may also print a read-permission notice for `/var/lib/tune-up`; treat that as none.
4. `bash tune-up.sh --selftest`:
   - **ROOT override:** all file helpers take a `ROOT` prefix (default `/`). The self-test sets `ROOT=$(mktemp -d)`, the only temp use, inside the test only, and copies `/etc/updatedb.conf` and `/etc/default/earlyoom`-style fixtures into it.
   - **Real calls:** S1's sed, `put_file`, the manifest write and its reverse parse, and the file undo handlers run for real.
   - **Stubs:** systemctl, apt-get and modprobe are replaced by stub functions that log their calls.
   - **Assertions:** applying twice changes nothing (idempotency), apply then undo gives a sha256 identical to the original, an edited managed file blocks undo, and the Remv/Inst parser rejects an injected extra package.
5. **First real run:** `sudo bash tune-up.sh --apply`, answering yes to one easy step (S1) only. Check the log, then run `sudo bash tune-up.sh --undo --apply` and check `cmp` against the original. Then do a full run. A Mint VM would be ideal, but VT-x is off in the BIOS.

## 7. Pitfalls checklist
- **iio-sensor-proxy** is static, so it must be masked; `disable` does nothing.
- **ModemManager** needs `disable`. A mask is not needed, because the D-Bus Exec is /bin/false.
- **earlyoom quoting:** systemd word-splits `$EARLYOOM_ARGS` and does not honour quotes, so the regexes must have no spaces or quotes.
- **No autoremove:** never run autoremove. android-lib* and kernel 7.0.0-43 are already autoremovable.
- **apt parsing:** parse `apt-get -s` output with LC_ALL=C, and compare whole sets, not just counts.
- **Kernel hard-coding:** the kernel list is hard-coded on purpose, so any drift aborts the step. Check `uname -r` again right before the purge.
- **Offline undo:** download the debs **before** removing, so undo works offline and with the exact versions.
- **nosnap:** rename the pin back before reinstalling snapd.
- **Timeshift:** check success by the new snapshot directory, not the exit code. Tag O keeps the schedule untouched. Expect the snapshot to take minutes on a 5400 rpm disk.
- **Snapshot vs run state:** restoring the Timeshift snapshot also removes `/var/lib/tune-up`. That is consistent: the state then predates the run.
- **Write-ahead manifest:** record each undo entry before acting, so a crash mid-step is still undoable, and keep every undo handler a no-op when nothing changed.
- **Prompts:** read from `/dev/tty`, default No. The `tee` logging must not swallow prompts, so print the prompt text through the logger and then read.
- **Locale:** set `LC_ALL=C` for parsing, but show Jacob friendly English messages, ASCII only.
- **Hidden GRUB menu:** tell Jacob to hold Shift/Esc at boot to reach 6.14.0-37. Do not change the GRUB settings; that is out of scope.
- **conffile prompts:** `/etc/updatedb.conf` and `/etc/default/earlyoom` are conffiles. A future upgrade may ask about them; keep the local version.

### Critical Files for Implementation
- ./PLAN.md (Stage B scope)
- /etc/updatedb.conf, /etc/systemd/system/ollama.service (+ new ollama.service.d/tune-up.conf)
- /etc/apt/preferences.d/nosnap.bak (Mint nosnap pin, currently disabled)
- /etc/timeshift/timeshift.json and /timeshift/snapshots/ (snapshot verification)
- New: /etc/udev/rules.d/60-tune-up-bfq.rules, /etc/modules-load.d/tune-up-bfq.conf, /etc/systemd/journald.conf.d/tune-up.conf, /etc/default/earlyoom, /var/lib/tune-up/runs/, /var/log/tune-up.log