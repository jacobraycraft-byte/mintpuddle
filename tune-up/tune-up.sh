#!/usr/bin/env bash
# tune-up.sh - careful, undoable tune-up for Linux Mint 22.3.
# Dry run by default. See SPEC.md.

set -Eeuo pipefail
export LC_ALL=C
export DEBIAN_FRONTEND=noninteractive
umask 022

# ---------------------------------------------------------------- settings
ROOT=/                       # only the self-test changes this
APPLY=0
UNDO=0
SELFTEST=0
AUTO=""                      # self-test answers: yes or no
AUTO_CHANGED=""              # self-test answer for "file was edited" questions
OWNER=(-o root -g root)
LOCK=(-o DPkg::Lock::Timeout=300)
RUN_ID=$(date +%Y%m%d-%H%M%S)
RUNDIR=""
SNAPSHOT=""
CUR_STEP="startup"
REC_STEP=""
LOG=""
TEE_PID=""
HAVE_TTY=0

STEPS=(updatedb journald bfq modemmanager iio e2scrub ollama earlyoom kernel snapd)

KERNEL_OLD=7.0.0-42
KERNEL_KEEP=6.14.0-37
KERNEL_PKGS=(
  linux-headers-7.0.0-42-generic
  linux-hwe-7.0-headers-7.0.0-42
  linux-hwe-7.0-tools-7.0.0-42
  linux-image-7.0.0-42-generic
  linux-main-modules-v4l2loopback-7.0.0-42-generic
  linux-main-modules-zfs-7.0.0-42-generic
  linux-modules-7.0.0-42-generic
  linux-tools-7.0.0-42-generic
)
SNAPD_UNITS=(snapd.service snapd.socket snapd.seeded.service snapd.apparmor.service)
PROTECTED_UNITS=(cups.service cups-browsed.service avahi-daemon.service bluetooth.service)

JOURNAL_CONF=/etc/systemd/journald.conf.d/tune-up.conf
JOURNAL_BODY=$'[Journal]\nSystemMaxUse=200M'
BFQ_MOD=/etc/modules-load.d/tune-up-bfq.conf
BFQ_MOD_BODY='bfq'
BFQ_RULE=/etc/udev/rules.d/60-tune-up-bfq.rules
BFQ_RULE_BODY='ACTION=="add|change", SUBSYSTEM=="block", KERNEL=="sd[a-z]", ATTR{queue/rotational}=="1", ATTR{queue/scheduler}="bfq"'
OLLAMA_CONF=/etc/systemd/system/ollama.service.d/tune-up.conf
OLLAMA_BODY=$'[Service]\nEnvironment="OLLAMA_KEEP_ALIVE=2m"\nEnvironment="OLLAMA_MAX_LOADED_MODELS=1"'
EARLY_CONF=/etc/default/earlyoom
EARLY_BODY='EARLYOOM_ARGS="-r 3600 -m 6 -s 20 --prefer ^(ollama)$ --avoid ^(cinnamon|Xorg|systemd|lightdm|timeshift|rsync|dpkg|apt|apt-get)$"'

declare -A CHOSEN=() RESULT=() NOTE=() PROTECTED=()
ST=todo
WHY=""
STEP_SKIP=""
OLLAMA_RESTART=0
SNAP_PIN=0
BFQ_DISKS=()

# ---------------------------------------------------------------- basics
log()  { printf '%s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*"; }
die()  { log "STOPPED: $*"; log "Nothing was changed."; exit 1; }

run() { if ((APPLY)); then log "RUN: $*"; "$@"; else log "WOULD RUN: $*"; fi; }

rp() { printf '%s%s' "${ROOT%/}" "$1"; }

sha_of()   { sha256sum <"$1" | cut -d' ' -f1; }
sha_text() { sha256sum | cut -d' ' -f1; }

usage() {
  cat <<'EOF'
tune-up.sh - careful, undoable tune-up for this Linux Mint laptop

  bash tune-up.sh                       Preview only (changes nothing)
  sudo bash tune-up.sh --apply          Make the changes (asks before each one)
  bash tune-up.sh --undo                Preview the undo
  sudo bash tune-up.sh --undo --apply   Undo the changes
  bash tune-up.sh --selftest            Test the script safely in a temp folder
  bash tune-up.sh --help                Show this help
EOF
}

ask() { # ask "question" [changed]  -> 0 means yes. Default is No.
  local answer=""
  log "$1 [y/N]"
  if [[ -n $AUTO ]]; then
    if [[ ${2:-} == changed ]]; then answer=${AUTO_CHANGED:-no}; else answer=$AUTO; fi
  elif ((HAVE_TTY)); then
    read -r answer </dev/tty || answer=""
  else
    log "(no keyboard available, so the answer is No)"
  fi
  case $answer in
    y|Y|yes|YES|Yes) log "  -> Yes"; return 0 ;;
    *) log "  -> No"; return 1 ;;
  esac
}

fail() {
  local rc=$? line=$1
  trap - ERR
  # inside a subshell: just pass the error up to the main script
  if ((BASH_SUBSHELL > 0)); then exit "$((rc ? rc : 1))"; fi
  log ""
  log "ERROR: something went wrong at line $line (step: $CUR_STEP)."
  if ((SELFTEST)); then
    log "SELF-TEST FAILED."
  elif ((!APPLY)); then
    log "This was only a preview, so nothing was changed."
  elif [[ -z $RUNDIR && $UNDO -eq 0 ]]; then
    log "Nothing was changed."
  elif ((UNDO)); then
    log "The undo stopped here. You can run it again, or restore a Timeshift snapshot."
  else
    log "Nothing more was changed. To roll back: sudo bash tune-up.sh --undo --apply (or restore Timeshift snapshot ${SNAPSHOT:-unknown})"
  fi
  exit 1
}

start_log() {
  if ((APPLY)); then LOG=/var/log/tune-up.log; else LOG=${HOME:-/nonexistent}/tune-up-dryrun.log; fi
  if ! { : >>"$LOG"; } 2>/dev/null; then
    if ((APPLY)); then die "cannot write the log file $LOG"; fi
    warn "cannot write the log file $LOG, so this preview is shown on screen only."
    LOG=""
    return 0
  fi
  exec 3>&1 4>&2
  exec > >(tee -ai "$LOG") 2>&1
  TEE_PID=$!
}

finish() {
  if [[ -n $TEE_PID ]]; then
    exec 1>&3 2>&4
    wait "$TEE_PID" 2>/dev/null || true
  fi
}

# ---------------------------------------------------------------- manifest and files
record() { # write-ahead undo entry: fields joined with |
  ((APPLY)) || return 0
  local IFS='|'
  if [[ $REC_STEP != "$CUR_STEP" ]]; then
    printf 'step|%s\n' "$CUR_STEP" >>"$RUNDIR/undo.list"
    REC_STEP=$CUR_STEP
  fi
  printf '%s\n' "$*" >>"$RUNDIR/undo.list"
  sync "$RUNDIR/undo.list" 2>/dev/null || true
}

header_line() { printf '# Created by tune-up.sh %s. Remove with: sudo bash tune-up.sh --undo --apply' "$RUN_ID"; }
managed_text() { header_line; printf '\n%s\n' "$1"; }

# same file content, not counting our header line (it holds the run id)
same_managed() {
  local f
  f=$(rp "$1")
  [[ -f $f ]] || return 1
  cmp -s <(sed '1{/^# Created by tune-up\.sh /d}' "$f") <(printf '%s\n' "$2")
}

conflicts() { # file exists but is not what we would write
  local f
  f=$(rp "$1")
  [[ -e $f || -L $f ]] || return 1
  same_managed "$1" "$2" && return 1
  return 0
}

show_content() { local l; while IFS= read -r l; do log "    | $l"; done <<<"$1"; }

put_file() { # put_file /abs/path content
  local path=$1 body=$2 f dir text sum
  f=$(rp "$path")
  dir=$(dirname "$f")
  if same_managed "$path" "$body"; then log "$path is already in place."; return 0; fi
  if conflicts "$path" "$body"; then
    warn "$path already exists with different content. I will not overwrite it."
    STEP_SKIP="$path was already there with different content"
    return 0
  fi
  text=$(managed_text "$body")
  if ((!APPLY)); then
    log "WOULD RUN: write new file $path containing:"
    show_content "$text"
    return 0
  fi
  if [[ ! -d $dir ]]; then
    record dir "$path"
    run mkdir -p -- "$dir"
  fi
  sum=$(printf '%s\n' "$text" | sha_text)
  record file "$path" absent
  record sha "$path" "$sum"
  log "RUN: write new file $path"
  printf '%s\n' "$text" | install -m 0644 "${OWNER[@]}" /dev/stdin "$f"
}

backup_file() { # byte-exact copy into the run folder, then record it
  local path=$1 f
  f=$(rp "$path")
  if ((!APPLY)); then log "WOULD RUN: back up $path"; return 0; fi
  mkdir -p -- "$RUNDIR/files"
  if [[ ! -e $RUNDIR/files$path ]]; then
    (cd "${ROOT}" && cp -a --parents -- "${path#/}" "$RUNDIR/files/")
  fi
  cmp -s -- "$f" "$RUNDIR/files$path"
  record file "$path" backup "$(sha_of "$f")"
}

# ---------------------------------------------------------------- queries
unit_enabled() { local v; v=$(systemctl is-enabled "$1" 2>/dev/null || true); v=${v%%$'\n'*}; printf '%s' "${v:-not-found}"; }
unit_active()  { local v; v=$(systemctl is-active "$1" 2>/dev/null || true);  v=${v%%$'\n'*}; printf '%s' "${v:-unknown}"; }
pkg_status()   { dpkg-query -W -f='${db:Status-Abbrev}' "$1" 2>/dev/null || true; }
pkg_version()  { dpkg-query -W -f='${Version}' "$1" 2>/dev/null || true; }
installed()    { [[ $(pkg_status "$1") == ii* ]]; }
pkg_mark()     { local m; m=$(apt-mark showmanual "$1" 2>/dev/null || true); if [[ $m == "$1" ]]; then echo manual; else echo auto; fi; }

# ---------------------------------------------------------------- apt simulation gates
sim_lines() { awk '$1=="Inst"||$1=="Remv"||$1=="Purg"{print $1" "$2}'; }

gate_install() { # gate_install "sim output" package
  local got
  got=$(sim_lines <<<"$1")
  [[ $got == "Inst $2" ]]
}

gate_purge() { # gate_purge "sim output" package...
  local out=$1 lines got want
  shift
  lines=$(sim_lines <<<"$out")
  if grep -q '^Inst ' <<<"$lines"; then return 1; fi
  got=$(awk 'NF{print $2}' <<<"$lines" | sort)
  want=$(printf '%s\n' "$@" | sort)
  [[ $got == "$want" ]]
}

simulate() { # prints parsed result; sets SIM
  log "Simulating (changes nothing): apt-get -s $*"
  if ! SIM=$(apt-get "${LOCK[@]}" -s "$@" 2>&1); then
    log "$SIM"
    SIM=""
    return 1
  fi
  local parsed
  parsed=$(sim_lines <<<"$SIM")
  if [[ -n $parsed ]]; then show_content "$parsed"; else log "    | (no Inst/Remv/Purg lines)"; fi
}

# download the exact packages (before removing them) and check each file
save_debs() { # save_debs pkg=ver...
  local spec pkg ver files
  if ((!APPLY)); then
    log "WOULD RUN: (inside the run folder, debs/) apt-get ${LOCK[*]} download $*"
    return 0
  fi
  mkdir -p -- "$RUNDIR/debs"
  if ! (cd "$RUNDIR/debs" && run apt-get "${LOCK[@]}" download "$@"); then
    log "The download failed. Please open Update Manager, refresh, then run again."
    return 1
  fi
  for spec in "$@"; do
    pkg=${spec%%=*}
    ver=${spec#*=}
    files=("$RUNDIR/debs/${pkg}_"*.deb)
    if [[ ${#files[@]} -ne 1 || ! -s ${files[0]} ]] ||
       [[ $(dpkg-deb -f "${files[0]}" Package) != "$pkg" ]] ||
       [[ $(dpkg-deb -f "${files[0]}" Version) != "$ver" ]]; then
      log "The saved copy of $pkg is missing or wrong. Please open Update Manager, refresh, then run again."
      return 1
    fi
  done
}

deb_rel() { local files=("$RUNDIR/debs/${1}_"*.deb); printf 'debs/%s' "${files[0]##*/}"; }

# ---------------------------------------------------------------- S1 updatedb
updatedb_done() { grep -Eq '^PRUNEPATHS=".*(^|[" ])/timeshift([" ]|$)' "$(rp /etc/updatedb.conf)" 2>/dev/null; }
updatedb_sed='/^PRUNEPATHS=/ s#"[[:space:]]*$# /timeshift"#'

detect_updatedb() {
  local n
  if updatedb_done; then ST="done"; log "The file search index already ignores the /timeshift backups."; return 0; fi
  n=$(grep -c '^PRUNEPATHS=' "$(rp /etc/updatedb.conf)" 2>/dev/null || true)
  if [[ $n != 1 ]]; then ST=blocked; WHY="expected exactly one PRUNEPATHS line in /etc/updatedb.conf, found ${n:-0}"; return 0; fi
  log "The file search index currently also scans your /timeshift backups."
  Q="Tell the file search index to skip /timeshift?"
}

apply_updatedb() {
  local f n after
  f=$(rp /etc/updatedb.conf)
  n=$(grep -c '^PRUNEPATHS=' "$f" || true)
  if [[ $n != 1 ]]; then STEP_SKIP="expected exactly one PRUNEPATHS line"; warn "$STEP_SKIP"; return 0; fi
  after=$(sed -E "$updatedb_sed" "$f" | sha_text)
  backup_file /etc/updatedb.conf
  record sha /etc/updatedb.conf "$after"
  run sed -i -E "$updatedb_sed" "$f"
  log "Note: the index is rebuilt by the daily timer. If a future update asks about this file, keep your version."
}

verify_updatedb() {
  local d n
  updatedb_done || return 1
  d=$(diff "$RUNDIR/files/etc/updatedb.conf" "$(rp /etc/updatedb.conf)" || true)
  n=$(grep -c '^>' <<<"$d" || true)
  [[ $n == 1 && $(grep -c '^<' <<<"$d" || true) == 1 ]]
}

# ---------------------------------------------------------------- S2 journal
detect_journald() {
  if same_managed "$JOURNAL_CONF" "$JOURNAL_BODY"; then ST="done"; log "The system log is already capped at 200M."; return 0; fi
  if conflicts "$JOURNAL_CONF" "$JOURNAL_BODY"; then ST=blocked; WHY="$JOURNAL_CONF exists with different content"; return 0; fi
  log "System logs: $(journalctl --disk-usage 2>&1 || true)"
  Q="Cap the system logs at 200M? Old logs that get deleted CANNOT be brought back."
}

apply_journald() {
  put_file "$JOURNAL_CONF" "$JOURNAL_BODY"
  [[ -z $STEP_SKIP ]] || return 0
  run systemctl restart systemd-journald
  run journalctl --rotate
  run journalctl --vacuum-size=200M
}

usage_ok() { # "... take up 697.0M in ..." must be 210M or less
  awk '{ if (match($0, /take up [0-9.]+[BKMGT]?/)) {
           s = substr($0, RSTART+8, RLENGTH-8); u = substr(s, length(s)); n = s + 0
           if (u=="B") n/=1048576; else if (u=="K") n/=1024; else if (u=="G") n*=1024; else if (u=="T") n*=1048576
           found = 1; ok = (n <= 210) } }
       END { exit !(found && ok) }' <<<"$1"
}

verify_journald() {
  local u
  same_managed "$JOURNAL_CONF" "$JOURNAL_BODY" || return 1
  u=$(journalctl --disk-usage 2>&1) || return 1
  log "$u"
  usage_ok "$u"
}

# ---------------------------------------------------------------- S3 BFQ
current_sched() { sed -E 's/.*\[([^]]+)\].*/\1/' "$(rp "/sys/block/$1/queue/scheduler")"; }

find_disks() {
  local d
  BFQ_DISKS=()
  for d in "$(rp /sys/block)"/sd*; do
    [[ -r $d/queue/rotational ]] || continue
    if [[ $(<"$d/queue/rotational") == 1 ]]; then BFQ_DISKS+=("${d##*/}"); fi
  done
}

bfq_active() {
  local d
  ((${#BFQ_DISKS[@]})) || return 1
  for d in "${BFQ_DISKS[@]}"; do
    [[ $(current_sched "$d") == bfq ]] || return 1
  done
}

detect_bfq() {
  local d
  find_disks
  if ((!${#BFQ_DISKS[@]})); then ST=blocked; WHY="no spinning disk was found"; return 0; fi
  for d in "${BFQ_DISKS[@]}"; do log "Spinning disk $d uses the '$(current_sched "$d")' scheduler."; done
  if same_managed "$BFQ_MOD" "$BFQ_MOD_BODY" && same_managed "$BFQ_RULE" "$BFQ_RULE_BODY" && bfq_active; then
    ST="done"; return 0
  fi
  if conflicts "$BFQ_MOD" "$BFQ_MOD_BODY" || conflicts "$BFQ_RULE" "$BFQ_RULE_BODY"; then
    ST=blocked; WHY="one of the BFQ settings files exists with different content"; return 0
  fi
  if [[ ${BFQ_DISKS[*]} != sda ]]; then
    log "I expected only 'sda' but found: ${BFQ_DISKS[*]}"
    if ! ask "Apply to all of these disks anyway?"; then
      ST=blocked; WHY="unexpected set of spinning disks"; return 0
    fi
  fi
  Q="Use the BFQ scheduler on the spinning disk (keeps the desktop more responsive)?"
}

write_sched() { # write_sched disk value
  local f
  f=$(rp "/sys/block/$1/queue/scheduler")
  if ((APPLY)); then log "RUN: echo $2 > $f"; printf '%s\n' "$2" >"$f"; else log "WOULD RUN: echo $2 > $f"; fi
}

apply_bfq() {
  local d
  for d in "${BFQ_DISKS[@]}"; do record sched "$d" "$(current_sched "$d")"; done
  put_file "$BFQ_MOD" "$BFQ_MOD_BODY"
  put_file "$BFQ_RULE" "$BFQ_RULE_BODY"
  [[ -z $STEP_SKIP ]] || return 0
  run udevadm control --reload
  run modprobe bfq
  for d in "${BFQ_DISKS[@]}"; do write_sched "$d" bfq; done
}

verify_bfq() { bfq_active; }

# ---------------------------------------------------------------- S4 services
record_unit() { record unit "$1" "$(unit_enabled "$1")" "$(unit_active "$1")"; }
describe_unit() { log "$1 is: $(unit_enabled "$1") / $(unit_active "$1")"; }

modemmanager_done() {
  local e
  e=$(unit_enabled ModemManager.service)
  [[ ($e == disabled || $e == masked) && $(unit_active ModemManager.service) != active ]]
}
detect_modemmanager() {
  describe_unit ModemManager.service
  if [[ $(unit_enabled ModemManager.service) == not-found ]]; then ST="done"; log "It is not installed."; return 0; fi
  if modemmanager_done; then ST="done"; return 0; fi
  Q="Turn off ModemManager (only needed for mobile broadband modems)?"
}
apply_modemmanager() {
  record_unit ModemManager.service
  run systemctl disable --now ModemManager.service
}
verify_modemmanager() { modemmanager_done; }

iio_file_in_way() {
  local f
  f=$(rp /etc/systemd/system/iio-sensor-proxy.service)
  [[ -e $f || -L $f ]]
}
iio_has_sensors() { compgen -G "$(rp /sys/bus/iio/devices)/*" >/dev/null; }
IIO_SENSORS_WHY="this computer has motion or light sensors, so the helper is left on"
detect_iio() {
  local e
  describe_unit iio-sensor-proxy.service
  e=$(unit_enabled iio-sensor-proxy.service)
  if [[ $e == masked ]]; then ST="done"; return 0; fi
  if [[ $e == not-found ]]; then ST="done"; log "It is not installed."; return 0; fi
  if iio_file_in_way; then ST=blocked; WHY="a custom /etc/systemd/system/iio-sensor-proxy.service already exists"; return 0; fi
  if iio_has_sensors; then ST=blocked; WHY=$IIO_SENSORS_WHY; return 0; fi
  Q="Block iio-sensor-proxy (a motion/light sensor helper; no motion or light sensors were found)?"
}
apply_iio() {
  if iio_has_sensors; then STEP_SKIP=$IIO_SENSORS_WHY; warn "$STEP_SKIP"; return 0; fi
  if iio_file_in_way; then STEP_SKIP="a custom unit file is in the way"; warn "$STEP_SKIP"; return 0; fi
  record_unit iio-sensor-proxy.service
  run systemctl mask --now iio-sensor-proxy.service
}
verify_iio() { [[ $(unit_enabled iio-sensor-proxy.service) == masked ]]; }

lvm_check() { # 0 = safe (no LVM), 1 = LVM in use or unknown
  local types
  types=$(lsblk -nr -o TYPE 2>/dev/null) || return 1
  [[ -n $types ]] || return 1
  if grep -qx lvm <<<"$types"; then return 1; fi
}
detect_e2scrub() {
  local e
  describe_unit e2scrub_reap.service
  e=$(unit_enabled e2scrub_reap.service)
  if [[ $e == disabled || $e == masked || $e == not-found ]]; then ST="done"; return 0; fi
  if ! lvm_check; then ST=blocked; WHY="this disk uses LVM (or I could not check), so the disk checker may be needed"; return 0; fi
  log "(e2scrub_all.timer is also useless without LVM, but this script leaves it alone.)"
  Q="Turn off e2scrub_reap (a disk check helper only used with LVM, which you do not use)?"
}
apply_e2scrub() {
  if ! lvm_check; then STEP_SKIP="LVM check failed"; warn "$STEP_SKIP"; return 0; fi
  record_unit e2scrub_reap.service
  run systemctl disable e2scrub_reap.service
}
verify_e2scrub() { local e; e=$(unit_enabled e2scrub_reap.service); [[ $e == disabled ]]; }

# ---------------------------------------------------------------- S5 ollama
ollama_env_ok() {
  local env
  env=$(systemctl show ollama -p Environment 2>/dev/null) || return 1
  [[ $env == *OLLAMA_KEEP_ALIVE=2m* && $env == *OLLAMA_MAX_LOADED_MODELS=1* ]]
}
detect_ollama() {
  OLLAMA_RESTART=0
  describe_unit ollama.service
  if [[ $(unit_enabled ollama.service) == not-found ]]; then ST=blocked; WHY="ollama is not installed"; return 0; fi
  if same_managed "$OLLAMA_CONF" "$OLLAMA_BODY" && ollama_env_ok; then ST="done"; log "ollama already has the memory-saving settings."; return 0; fi
  if conflicts "$OLLAMA_CONF" "$OLLAMA_BODY"; then ST=blocked; WHY="$OLLAMA_CONF exists with different content"; return 0; fi
  log "Note: an app that sends its own keep_alive setting will override the 2 minute limit."
  Q="Make ollama free memory after 2 idle minutes and load only 1 model at a time?"
}
extra_ollama() {
  OLLAMA_RESTART=0
  if ask "Restart ollama now so it takes effect? (this unloads any loaded model)"; then OLLAMA_RESTART=1; fi
}
apply_ollama() {
  record svc ollama.service "$(unit_active ollama.service)"
  put_file "$OLLAMA_CONF" "$OLLAMA_BODY"
  [[ -z $STEP_SKIP ]] || return 0
  run systemctl daemon-reload
  if ((OLLAMA_RESTART)); then
    run systemctl restart ollama
  elif ((!APPLY)); then
    log "Only if you say yes to restarting:"
    run systemctl restart ollama
  else
    log "ollama was not restarted. The new settings start the next time it restarts."
  fi
}
verify_ollama() { same_managed "$OLLAMA_CONF" "$OLLAMA_BODY" && ollama_env_ok; }

# ---------------------------------------------------------------- S6 earlyoom
detect_earlyoom() {
  if installed earlyoom; then
    if same_managed "$EARLY_CONF" "$EARLY_BODY"; then
      if [[ $(unit_active earlyoom.service) == active ]]; then ST="done"; log "earlyoom is installed, set up and running."; return 0; fi
      log "earlyoom is installed and set up, but not running."
      Q="Switch earlyoom on?"
      return 0
    fi
    ST=blocked; WHY="earlyoom is already installed with different settings, so I am leaving it alone"; return 0
  fi
  log "earlyoom is not installed. It stops full-memory freezes by closing ollama first."
  if ! simulate install earlyoom || ! gate_install "$SIM" earlyoom; then
    ST=blocked; WHY="the install test did not show exactly 'Inst earlyoom'. Open Update Manager, refresh, then run again"; return 0
  fi
  log "Tuning knob: it acts only when free RAM is 6% or less AND free swap is 20% or less."
  log "If freezes continue, the swap number can be raised (for example -s 40)."
  Q="Install and set up earlyoom?"
}

unit_uses_plain_args() {
  local text
  text=$(systemctl cat earlyoom.service 2>/dev/null) || return 1
  [[ $text == *'$EARLYOOM_ARGS'* && $text != *'${EARLYOOM_ARGS}'* ]]
}

write_early_conf() { # replace the packaged settings file (backed up first)
  local f text
  f=$(rp "$EARLY_CONF")
  same_managed "$EARLY_CONF" "$EARLY_BODY" && return 0
  text=$(managed_text "$EARLY_BODY")
  if ((!APPLY)); then
    log "WOULD RUN: back up $EARLY_CONF, then write it containing:"
    show_content "$text"
    return 0
  fi
  backup_file "$EARLY_CONF"
  record sha "$EARLY_CONF" "$(printf '%s\n' "$text" | sha_text)"
  log "RUN: write $EARLY_CONF"
  printf '%s\n' "$text" >"$f"
}

apply_earlyoom() {
  if ! installed earlyoom; then
    if ! simulate install earlyoom || ! gate_install "$SIM" earlyoom; then
      STEP_SKIP="the install test changed; nothing installed"; warn "$STEP_SKIP"; return 0
    fi
    record pkg-installed earlyoom
    run apt-get install -y "${LOCK[@]}" earlyoom
  else
    record_unit earlyoom.service
  fi
  if ((APPLY)) && ! unit_uses_plain_args; then
    STEP_SKIP="the earlyoom service file does not use \$EARLYOOM_ARGS the expected way; run the undo to remove it"
    warn "$STEP_SKIP"; return 0
  fi
  write_early_conf
  run systemctl enable earlyoom
  run systemctl restart earlyoom
}

verify_earlyoom() {
  local j
  installed earlyoom && same_managed "$EARLY_CONF" "$EARLY_BODY" || return 1
  sleep 3
  [[ $(unit_active earlyoom.service) == active ]] || return 1
  j=$(journalctl -u earlyoom -b --since "-1min" 2>/dev/null) || return 1
  [[ $j == *"Preferring to kill process names that match regex"* && $j == *avoid* ]]
}

# ---------------------------------------------------------------- S7 old kernel
kernel_found() {
  dpkg-query -W -f='${db:Status-Abbrev}|${Package}|${Version}\n' 2>/dev/null |
    awk -F'|' '$1 ~ /^ii/ && $2 ~ /7\.0\.0-42(-generic)?$/ {print $2}' | sort
}

kernel_checks() { # sets WHY and returns 1 if anything is unexpected
  local running found want p
  running=$(uname -r)
  if [[ $running == "$KERNEL_OLD-generic" ]]; then
    WHY="you are running the old kernel. Reboot into the newest kernel, then run again"; return 1
  fi
  found=$(kernel_found) || { WHY="could not list packages"; return 1; }
  want=$(printf '%s\n' "${KERNEL_PKGS[@]}" | sort)
  log "Old kernel packages found:"
  show_content "${found:-(none)}"
  [[ $found == "$want" ]] || { WHY="the old kernel package list is not the expected set of 8"; return 1; }
  for p in "${KERNEL_PKGS[@]}"; do
    [[ $p != *"$running"* ]] || { WHY="a package to remove belongs to the running kernel"; return 1; }
  done
  installed "linux-image-$running" || { WHY="the running kernel package is not properly installed"; return 1; }
  installed "linux-image-$KERNEL_KEEP-generic" || { WHY="the backup kernel $KERNEL_KEEP is not installed"; return 1; }
  [[ -e $(rp "/boot/vmlinuz-$KERNEL_KEEP-generic") ]] || { WHY="the backup kernel file is missing from /boot"; return 1; }
  simulate purge "${KERNEL_PKGS[@]}" || { WHY="the removal test failed"; return 1; }
  gate_purge "$SIM" "${KERNEL_PKGS[@]}" || { WHY="the removal test did not match exactly the 8 packages"; return 1; }
  local lines
  lines=$(sim_lines <<<"$SIM")
  if [[ $lines == *linux-generic-hwe-24.04* || $lines == *"$KERNEL_KEEP"* || $lines == *"${running%-generic}"* ]]; then
    WHY="the removal test touches a package that must stay"; return 1
  fi
}

detect_kernel() {
  local found
  if [[ $(uname -r) != "$KERNEL_OLD-generic" ]]; then
    found=$(kernel_found || true)
    if [[ -z $found ]]; then ST="done"; log "The old kernel $KERNEL_OLD is already gone."; return 0; fi
  fi
  if ! kernel_checks; then ST=blocked; return 0; fi
  log "The menu at startup is hidden. To start the older $KERNEL_KEEP kernel, hold Shift or Esc while booting."
  Q="Remove the old kernel $KERNEL_OLD (copies are saved first so it can be undone)?"
}

apply_kernel() {
  local p ver specs=() marks=()
  if ((APPLY)) && ! kernel_checks; then STEP_SKIP=$WHY; warn "$STEP_SKIP"; return 0; fi
  for p in "${KERNEL_PKGS[@]}"; do
    ver=$(pkg_version "$p")
    specs+=("$p=$ver")
    marks+=("$(pkg_mark "$p")")
    log "$p $ver is marked ${marks[-1]}"
  done
  if ! save_debs "${specs[@]}"; then STEP_SKIP="could not save copies of the packages; nothing removed"; return 0; fi
  if ((APPLY)); then
    local i
    for i in "${!KERNEL_PKGS[@]}"; do
      p=${KERNEL_PKGS[i]}
      record pkg-removed "$p" "${specs[i]#*=}" "${marks[i]}" "$(deb_rel "$p")"
    done
    if [[ $(uname -r) == "$KERNEL_OLD-generic" ]]; then STEP_SKIP="running the old kernel"; return 0; fi
  fi
  run apt-get purge -y "${LOCK[@]}" "${KERNEL_PKGS[@]}"
}

verify_kernel() {
  local p s n
  for p in "${KERNEL_PKGS[@]}"; do
    s=$(pkg_status "$p")
    [[ $s != ii* && $s != rc* ]] || return 1
  done
  [[ ! -e $(rp "/boot/vmlinuz-$KERNEL_OLD-generic") ]] || return 1
  [[ -e $(rp "/boot/vmlinuz-$KERNEL_KEEP-generic") && -e $(rp "/boot/vmlinuz-$(uname -r)") ]] || return 1
  n=$(grep -c "menuentry.*$KERNEL_KEEP" "$(rp /boot/grub/grub.cfg)" || true)
  [[ ${n:-0} -ge 1 ]] || return 1
  if [[ -d $(rp "/lib/modules/$KERNEL_OLD-generic") ]]; then log "Note: the folder /lib/modules/$KERNEL_OLD-generic is still there. I left it alone."; fi
}

# ---------------------------------------------------------------- S8 snapd
snap_guard() { # 0 only if there are clearly no snaps
  local out mounts
  out=$(snap list 2>&1) || true
  [[ $out == "No snaps are installed"* && $(grep -c . <<<"$out") == 1 ]] || { WHY="'snap list' did not say that no snaps are installed"; return 1; }
  if compgen -G '/var/lib/snapd/snaps/*.snap' >/dev/null; then WHY="snap files exist on disk"; return 1; fi
  mounts=$(findmnt -t squashfs -n 2>/dev/null || true)
  [[ -z $mounts ]] || { WHY="a snap-style disk image is mounted"; return 1; }
}

snapd_gate() {
  simulate purge snapd || { WHY="the removal test failed"; return 1; }
  gate_purge "$SIM" snapd || { WHY="the removal test did not show exactly snapd"; return 1; }
}

detect_snapd() {
  SNAP_PIN=0
  if ! installed snapd; then ST="done"; log "snapd is not installed."; return 0; fi
  log "snapd $(pkg_version snapd) is installed."
  if ! snap_guard || ! snapd_gate; then ST=blocked; return 0; fi
  log "(apt may list other packages as 'no longer required'. This script never auto-removes anything.)"
  Q="Remove snapd (you have no snap apps)?"
}

extra_snapd() {
  SNAP_PIN=0
  if [[ -e $(rp /etc/apt/preferences.d/nosnap.pref) ]]; then log "The block on reinstalling snapd is already in place."; return 0; fi
  if [[ ! -e $(rp /etc/apt/preferences.d/nosnap.bak) ]]; then log "Mint's snapd block file was not found, so there is nothing to switch back on."; return 0; fi
  if ask "Block snapd from being reinstalled by other packages (Mint's default)?"; then SNAP_PIN=1; fi
}

apply_pin() {
  local a=/etc/apt/preferences.d/nosnap.bak b=/etc/apt/preferences.d/nosnap.pref
  [[ -e $(rp "$a") && ! -e $(rp "$b") ]] || return 0
  record rename "$a" "$b"
  run mv -n -- "$(rp "$a")" "$(rp "$b")"
}

apply_snapd() {
  local ver mark u
  if ((APPLY)) && { ! snap_guard || ! snapd_gate; }; then STEP_SKIP=$WHY; warn "$STEP_SKIP"; return 0; fi
  ver=$(pkg_version snapd)
  mark=$(pkg_mark snapd)
  log "snapd $ver is marked $mark"
  for u in "${SNAPD_UNITS[@]}"; do describe_unit "$u"; record_unit "$u"; done
  if ! save_debs "snapd=$ver"; then STEP_SKIP="could not save a copy of snapd; nothing removed"; return 0; fi
  if ((APPLY)); then record pkg-removed snapd "$ver" "$mark" "$(deb_rel snapd)"; fi
  run apt-get purge -y "${LOCK[@]}" snapd
  if ((SNAP_PIN)); then
    apply_pin
  elif ((!APPLY)) && [[ -e $(rp /etc/apt/preferences.d/nosnap.bak) && ! -e $(rp /etc/apt/preferences.d/nosnap.pref) ]]; then
    log "Only if you say yes to blocking reinstall:"
    apply_pin
  fi
}

verify_snapd() {
  local p
  installed snapd && return 1
  if ((SNAP_PIN)); then
    p=$(apt-cache policy snapd 2>/dev/null) || return 1
    [[ $p == *-10* ]] || return 1
  fi
}

# ---------------------------------------------------------------- preflight and snapshot
preflight() {
  local id ver avail c
  CUR_STEP="preflight"
  log "--- Safety checks ---"
  id=$(. /etc/os-release 2>/dev/null && printf '%s' "${ID:-}" || true)
  ver=$(. /etc/os-release 2>/dev/null && printf '%s' "${VERSION_ID:-}" || true)
  [[ $id == linuxmint && $ver == 22.3 ]] || die "this script is only for Linux Mint 22.3 (found: ${id:-?} ${ver:-?})."
  for c in timeshift systemctl apt-get dpkg-query udevadm; do
    command -v "$c" >/dev/null 2>&1 || die "the program '$c' is missing."
  done
  avail=$(df --output=avail -B1 / | tail -n1 | tr -d ' ')
  ((avail >= 3 * 1024 * 1024 * 1024)) || die "less than 3 GB free on the main disk. Free some space first."
  log "Free space: $((avail / 1024 / 1024 / 1024)) GB"
  if ! command -v fuser >/dev/null 2>&1; then
    if ((APPLY)); then die "the program 'fuser' is missing."; fi
    warn "cannot check whether another installer is running."
  elif fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1; then
    if ((APPLY)); then die "another package manager is running. Close Update Manager and try again."; fi
    warn "another package manager seems to be running."
  fi
  if [[ $(cat /sys/class/power_supply/ADP1/online 2>/dev/null || true) != 1 ]]; then
    warn "the charger does not seem to be plugged in. Please plug it in."
  fi
  if [[ $(uname -r) == "$KERNEL_OLD-generic" ]]; then
    warn "you are running the old kernel. The kernel step will be skipped; reboot into the newest kernel."
  fi
  for c in "${PROTECTED_UNITS[@]}"; do PROTECTED[$c]="$(unit_enabled "$c")/$(unit_active "$c")"; done
  log "Safety checks passed."
}

check_protected() {
  local u now bad=0
  for u in "${PROTECTED_UNITS[@]}"; do
    now="$(unit_enabled "$u")/$(unit_active "$u")"
    if [[ $now != "${PROTECTED[$u]}" ]]; then warn "$u changed from ${PROTECTED[$u]} to $now"; bad=1; fi
  done
  if ((!bad)); then log "Checked: printing, network discovery and bluetooth are as they were."; fi
}

list_snapshots() { ls -1 /timeshift/snapshots 2>/dev/null | sort || true; }

take_snapshot() {
  local before after new
  CUR_STEP="snapshot"
  log ""
  log "--- Safety snapshot (Timeshift) ---"
  log "This can take several minutes on this disk. Please wait."
  log "Note: it is stored on the same disk and does not include your home folder."
  before=$(list_snapshots)
  run timeshift --create --comments "before tune-up $RUN_ID" --tags O --scripted --yes || true
  after=$(list_snapshots)
  new=$(comm -13 <(printf '%s\n' "$before") <(printf '%s\n' "$after") | sed '/^$/d')
  if [[ -z $new || $new == *$'\n'* || ! -f /timeshift/snapshots/$new/info.json ]] ||
     [[ -z $(ls -A "/timeshift/snapshots/$new/localhost" 2>/dev/null || true) ]]; then
    log "snapshot failed, nothing was changed"
    exit 2
  fi
  SNAPSHOT=$new
  log "Snapshot made: $SNAPSHOT"
}

make_rundir() {
  local base
  base=$(rp /var/lib/tune-up)
  mkdir -p -m 0700 -- "$base" "$base/runs"
  chmod 0700 "$base" "$base/runs"
  mkdir -m 0700 -- "$base/runs/$RUN_ID"
  RUNDIR=$base/runs/$RUN_ID
  : >"$RUNDIR/undo.list"
  : >"$RUNDIR/done.list"
  printf '%s\n' "$SNAPSHOT" >"$RUNDIR/snapshot"
}

# ---------------------------------------------------------------- apply flow
title() {
  case $1 in
    updatedb) echo "Search index: skip /timeshift" ;;
    journald) echo "System logs: cap at 200M" ;;
    bfq) echo "Spinning disk: BFQ scheduler" ;;
    modemmanager) echo "Service: ModemManager off" ;;
    iio) echo "Service: iio-sensor-proxy blocked" ;;
    e2scrub) echo "Service: e2scrub_reap off" ;;
    ollama) echo "ollama: use less memory" ;;
    earlyoom) echo "earlyoom: prevent memory freezes" ;;
    kernel) echo "Remove old kernel $KERNEL_OLD" ;;
    snapd) echo "Remove snapd" ;;
    *) echo "$1" ;;
  esac
}

main_tuneup() {
  local s n=0 chosen=0 failed=0 Q
  preflight
  for s in "${STEPS[@]}"; do
    CUR_STEP=$s; ST=todo; WHY=""; STEP_SKIP=""; Q=""; n=$((n + 1))
    log ""
    log "--- $n. $(title "$s") ---"
    "detect_$s"
    case $ST in
      "done") log "already done, skipping"; RESULT[$s]=skipped; NOTE[$s]="already done" ;;
      blocked) warn "skipping this step: $WHY"; RESULT[$s]=skipped; NOTE[$s]=$WHY ;;
      *)
        if ask "$Q"; then CHOSEN[$s]=1; chosen=$((chosen + 1)); else RESULT[$s]=skipped; NOTE[$s]="you said no"; fi
        if [[ -n ${CHOSEN[$s]:-} ]] && declare -F "extra_$s" >/dev/null; then "extra_$s"; fi
        if ((!APPLY)); then
          log "If you say yes, this is what would happen:"
          "apply_$s"
        fi
        ;;
    esac
  done

  log ""
  log "--- Summary ---"
  for s in "${STEPS[@]}"; do
    if [[ -n ${CHOSEN[$s]:-} ]]; then log "  chosen:  $(title "$s")"; else log "  skipped: $(title "$s") (${NOTE[$s]:-})"; fi
  done

  if ((!APPLY)); then
    log ""
    log "This was a preview. Nothing was changed."
    log "To make the changes: sudo bash tune-up.sh --apply"
    return 0
  fi
  if ((!chosen)); then log "Nothing was chosen, so nothing was changed."; return 0; fi
  CUR_STEP="confirm"
  if ! ask "Go ahead?"; then log "Cancelled. Nothing was changed."; return 0; fi

  take_snapshot
  make_rundir

  for s in "${STEPS[@]}"; do
    [[ -n ${CHOSEN[$s]:-} ]] || continue
    CUR_STEP=$s; STEP_SKIP=""; WHY=""
    log ""
    log "--- Doing: $(title "$s") ---"
    if ((failed)) && [[ $s == kernel || $s == snapd ]]; then
      RESULT[$s]=skipped; NOTE[$s]="not done because an earlier step failed"; log "${NOTE[$s]}"; continue
    fi
    "apply_$s"
    if [[ -n $STEP_SKIP ]]; then
      RESULT[$s]=failed; NOTE[$s]=$STEP_SKIP; failed=1
    elif "verify_$s"; then
      RESULT[$s]="done"; NOTE[$s]="checked"; printf '%s\n' "$s" >>"$RUNDIR/done.list"; log "OK: checked."
    else
      RESULT[$s]=failed; NOTE[$s]="the check afterwards did not pass"; failed=1; warn "${NOTE[$s]}"
    fi
  done

  CUR_STEP="final report"
  log ""
  log "--- Final report ---"
  for s in "${STEPS[@]}"; do log "  ${RESULT[$s]:-skipped}: $(title "$s") (${NOTE[$s]:-})"; done
  check_protected
  log ""
  log "Timeshift snapshot: $SNAPSHOT"
  log "To undo: sudo bash tune-up.sh --undo --apply"
  if [[ ${RESULT[kernel]:-} == "done" ]]; then log "To start the older $KERNEL_KEEP kernel, hold Shift or Esc while booting."; fi
  if ((failed)); then log "Some steps failed. See the messages above and the log: $LOG"; exit 1; fi
}

# ---------------------------------------------------------------- undo
has_sha() { grep -qxF "sha|$2|$3" <<<"$1"; } # has_sha records path sum

changed_files() { # print managed files that were edited since the apply
  local recs=$1 type path kind before f cur
  while IFS='|' read -r type path kind before; do
    [[ $type == file ]] || continue
    f=$(rp "$path")
    if [[ ! -e $f ]]; then
      if [[ $kind == backup ]]; then printf '%s\n' "$path"; fi
      continue
    fi
    cur=$(sha_of "$f")
    if [[ $kind == backup && $cur == "$before" ]]; then continue; fi
    has_sha "$recs" "$path" "$cur" || printf '%s\n' "$path"
  done <<<"$recs"
}

undo_file() { # path kind sha-before
  local path=$1 kind=$2 before=${3:-} f
  f=$(rp "$path")
  if [[ $kind == absent ]]; then
    if [[ -e $f ]]; then run rm -f -- "$f"; fi
  else
    if [[ -e $f && $(sha_of "$f") == "$before" ]]; then return 0; fi
    run cp -a -- "$RUNDIR/files$path" "$f"
  fi
}

undo_unit() { # name was-enabled was-active
  local name=$1 en=$2 act=$3 now
  now=$(unit_enabled "$name")
  if [[ $now == masked && $en != masked ]]; then run systemctl unmask "$name"; now=$(unit_enabled "$name"); fi
  if [[ $en == enabled && $now != enabled ]]; then run systemctl enable "$name"; fi
  if [[ $en == disabled && $now == enabled ]]; then run systemctl disable "$name"; fi
  if [[ $act == active && $(unit_active "$name") != active ]]; then run systemctl start "$name"; fi
  if [[ $act == inactive && $(unit_active "$name") == active ]]; then run systemctl stop "$name"; fi
}

# 0 if the folder is empty, or (preview only) holds nothing but files this undo would delete
dir_will_be_empty() { # dir managed-path records
  local dir=$1 path=$2 recs=$3 f
  for f in "$dir"/* "$dir"/.[!.]* "$dir"/..?*; do
    [[ -e $f || -L $f ]] || continue
    ((!APPLY)) || return 1
    [[ -L $f || ! -d $f ]] || return 1
    grep -qxF "file|${path%/*}/${f##*/}|absent" <<<"$recs" || return 1
  done
}

undo_packages() { # lines: pkg|ver|mark|deb
  local list=$1 pkg ver mark deb debs=() manual=() auto=()
  [[ -n $list ]] || return 0
  while IFS='|' read -r pkg ver mark deb; do
    [[ -n $pkg ]] || continue
    if installed "$pkg" && [[ $(pkg_version "$pkg") == "$ver" ]]; then continue; fi
    if installed "$pkg"; then log "$pkg is already installed with a newer version, leaving it."; continue; fi
    debs+=("$RUNDIR/$deb")
    if [[ $mark == manual ]]; then manual+=("$pkg"); else auto+=("$pkg"); fi
  done <<<"$list"
  ((${#debs[@]})) || return 0
  run apt-get install -y --no-install-recommends "${LOCK[@]}" "${debs[@]}"
  if ((${#manual[@]})); then run apt-mark manual "${manual[@]}"; fi
  if ((${#auto[@]})); then run apt-mark auto "${auto[@]}"; fi
}

undo_records() { # records of one step, already newest first
  local recs=$1 type a b c d pkgs=""
  while IFS='|' read -r -u 9 type a b c d; do
    if [[ $type == pkg-removed ]]; then pkgs+="$a|$b|$c|$d"$'\n'; continue; fi
    if [[ -n $pkgs ]]; then undo_packages "$pkgs"; pkgs=""; fi
    case $type in
      file) undo_file "$a" "$b" "$c" ;;
      dir)
        local dir
        dir=$(dirname "$(rp "$a")")
        if [[ -d $dir && -r $dir ]] && dir_will_be_empty "$dir" "$a" "$recs"; then run rmdir -- "$dir"; fi
        ;;
      sched)
        if [[ -r $(rp "/sys/block/$a/queue/scheduler") ]]; then
          run udevadm control --reload
          if [[ $(current_sched "$a") != "$b" ]]; then write_sched "$a" "$b"; fi
        fi
        ;;
      unit) undo_unit "$a" "$b" "$c" ;;
      pkg-installed)
        if [[ -n $(pkg_status "$a") && $(pkg_status "$a") != un* ]]; then run apt-get purge -y "${LOCK[@]}" "$a"; fi
        ;;
      rename)
        if [[ -e $(rp "$b") && ! -e $(rp "$a") ]]; then run mv -n -- "$(rp "$b")" "$(rp "$a")"; fi
        ;;
      sha|svc|"") ;;
      *) warn "unknown undo entry type: $type" ;;
    esac
  done 9<<<"$recs"
  if [[ -n $pkgs ]]; then undo_packages "$pkgs"; fi
}

undo_after() { # step records
  case $1 in
    journald) run systemctl restart systemd-journald ;;
    ollama)
      run systemctl daemon-reload
      if grep -qxF 'svc|ollama.service|active' <<<"$2"; then run systemctl restart ollama.service; fi
      ;;
  esac
}

undo_verify() { # records (oldest first); the first entry for a thing is the original
  local type a b c d f ok=0
  local -A seen=()
  while IFS='|' read -r type a b c d; do
    [[ -n $type && $type != sha && $type != svc && $type != dir ]] || continue
    [[ -z ${seen["$type $a"]:-} ]] || continue
    seen["$type $a"]=1
    case $type in
      file)
        f=$(rp "$a")
        if [[ $b == absent ]]; then
          [[ ! -e $f ]] || { warn "$a is still there"; ok=1; }
        elif [[ ! -e $f || $(sha_of "$f") != "$c" ]]; then
          # a package removal in the same step also removes its own settings file
          grep -qxF 'pkg-installed|earlyoom' <<<"$1" && [[ $a == "$EARLY_CONF" && ! -e $f ]] || { warn "$a is not back to the original"; ok=1; }
        fi
        ;;
      sched) [[ $(current_sched "$a") == "$b" ]] || { warn "disk $a scheduler is not back to $b"; ok=1; } ;;
      unit)
        if [[ $b != not-found && $(unit_enabled "$a") != "$b" ]]; then warn "$a is $(unit_enabled "$a"), expected $b"; ok=1; fi
        if [[ $c == active && $(unit_active "$a") != active ]]; then warn "$a is not running"; ok=1; fi
        ;;
      pkg-removed) installed "$a" || { warn "$a is not installed again"; ok=1; } ;;
      pkg-installed) installed "$a" && { warn "$a is still installed"; ok=1; } ;;
      rename) [[ ! -e $(rp "$b") ]] || { warn "$b is still there"; ok=1; } ;;
    esac
  done <<<"$1"
  if [[ $1 == *"pkg-removed|linux-image-$KERNEL_OLD-generic|"* && ! -e $(rp "/boot/vmlinuz-$KERNEL_OLD-generic") ]]; then
    warn "/boot/vmlinuz-$KERNEL_OLD-generic is not back"; ok=1
  fi
  return "$ok"
}

step_records() { # step_records file step
  awk -v want="$2" -F'|' '$1=="step"{cur=$2; next} cur==want' "$1"
}

undo_run() { # undo_run rundir  (sets UNDO_LEFT=1 if something remains)
  local steps s recs rev changed left=0 p
  RUNDIR=$1
  log ""
  log "=== Undoing the run from ${RUNDIR##*/} ==="
  SNAPSHOT=$(cat "$RUNDIR/snapshot" 2>/dev/null || true)
  log "Fallback: Timeshift snapshot '${SNAPSHOT:-unknown}' (restoring it reverts all system changes, but not deleted old logs)."
  [[ -r $RUNDIR/undo.list ]] || { warn "no undo list in $RUNDIR"; UNDO_LEFT=1; return 0; }
  steps=$(awk -F'|' '$1=="step" && !seen[$2]++ {print $2}' "$RUNDIR/undo.list" | tac)
  for s in $steps; do
    CUR_STEP="undo $s"
    if grep -qxF "$s" "$RUNDIR/undone.steps" 2>/dev/null; then continue; fi
    recs=$(step_records "$RUNDIR/undo.list" "$s")
    rev=$(tac <<<"$recs")
    log ""
    log "--- Undo: $(title "$s") ---"
    if [[ $s == journald ]]; then log "(Old logs that were deleted cannot be brought back.)"; fi
    if ! ask "Undo this step?"; then
      left=1
      if ((!APPLY)); then
        for p in $(changed_files "$recs"); do warn "$p was changed after the tune-up; I would ask before touching it."; done
        log "If you say yes, this is what would happen:"
        undo_records "$rev"
        undo_after "$s" "$recs"
      fi
      continue
    fi
    changed=$(changed_files "$recs")
    if [[ -n $changed ]]; then
      for p in $changed; do warn "$p was changed after the tune-up."; done
      if ! ask "Overwrite or delete the changed file(s) anyway?" changed; then
        log "Left this step as it is."; left=1; continue
      fi
    fi
    undo_records "$rev"
    undo_after "$s" "$recs"
    if ((APPLY)); then
      if undo_verify "$recs"; then
        printf '%s\n' "$s" >>"$RUNDIR/undone.steps"; log "OK: undone and checked."
      else
        left=1; warn "this step is not fully undone."
      fi
    else
      left=1
    fi
  done
  if ((left)); then
    UNDO_LEFT=1
  elif ((APPLY)); then
    date +%Y%m%d-%H%M%S >"$RUNDIR/UNDONE"
    log "This run is fully undone."
  fi
}

main_undo() {
  local base d runs=() i
  CUR_STEP="undo"
  base=$(rp /var/lib/tune-up/runs)
  if [[ -d $(rp /var/lib/tune-up) && (! -r $(rp /var/lib/tune-up) || (-d $base && ! -r $base)) ]]; then
    log "I am not allowed to read the saved undo information without sudo."
    log "nothing to undo (that I can see). Try: sudo bash tune-up.sh --undo"
    return 0
  fi
  for d in "$base"/*/; do
    d=${d%/}
    [[ -d $d && ! -e $d/UNDONE && -s $d/undo.list ]] && runs+=("$d")
  done
  if ((!${#runs[@]})); then log "nothing to undo"; return 0; fi
  UNDO_LEFT=0
  for ((i = ${#runs[@]} - 1; i >= 0; i--)); do undo_run "${runs[i]}"; done
  log ""
  if ((!APPLY)); then
    log "This was a preview. Nothing was changed. To undo: sudo bash tune-up.sh --undo --apply"
  elif ((UNDO_LEFT)); then
    log "Some steps were not undone. You can run the undo again."
    exit 1
  else
    log "Everything was undone."
  fi
}

# ---------------------------------------------------------------- self-test
PASS=0
BAD=0
t_ok()   { local name=$1; shift; if "$@"; then PASS=$((PASS + 1)); log "pass: $name"; else BAD=$((BAD + 1)); log "FAIL: $name"; fi; }
t_not()  { local name=$1; shift; if "$@"; then BAD=$((BAD + 1)); log "FAIL: $name"; else PASS=$((PASS + 1)); log "pass: $name"; fi; }
t_eq()   { [[ $1 == "$2" ]]; }

selftest() {
  local tmp orig_u orig_e lines before_list calls
  tmp=$(mktemp -d)
  trap 'rm -rf -- "$SELFTEST_TMP"; finish' EXIT
  SELFTEST_TMP=$tmp
  ROOT=$tmp
  APPLY=1
  OWNER=()
  AUTO=yes
  AUTO_CHANGED=no
  calls=$tmp/calls.log
  : >"$calls"

  # stand-ins: the self-test never touches the real system
  declare -gA F_EN=([ModemManager.service]=enabled [iio-sensor-proxy.service]=static)
  declare -gA F_AC=([ModemManager.service]=active [iio-sensor-proxy.service]=active)
  systemctl() {
    printf 'systemctl %s\n' "$*" >>"$SELFTEST_TMP/calls.log"
    local cmd=$1 now=0 u
    shift
    if [[ ${1:-} == --now ]]; then now=1; shift; fi
    u=${1:-}
    case $cmd in
      is-enabled) echo "${F_EN[$u]:-not-found}" ;;
      is-active) echo "${F_AC[$u]:-inactive}" ;;
      disable) F_EN[$u]=disabled; if ((now)); then F_AC[$u]=inactive; fi ;;
      enable) F_EN[$u]=enabled ;;
      mask) F_PREV=${F_EN[$u]}; F_EN[$u]=masked; if ((now)); then F_AC[$u]=inactive; fi ;;
      unmask) F_EN[$u]=${F_PREV:-static} ;;
      start) F_AC[$u]=active ;;
      stop) F_AC[$u]=inactive ;;
      show) echo 'Environment=OLLAMA_KEEP_ALIVE=2m OLLAMA_MAX_LOADED_MODELS=1' ;;
    esac
  }
  apt-get()  { printf 'apt-get %s\n' "$*" >>"$SELFTEST_TMP/calls.log"; }
  modprobe() { printf 'modprobe %s\n' "$*" >>"$SELFTEST_TMP/calls.log"; }
  udevadm()  { printf 'udevadm %s\n' "$*" >>"$SELFTEST_TMP/calls.log"; }
  journalctl() { printf 'journalctl %s\n' "$*" >>"$SELFTEST_TMP/calls.log"; }

  mkdir -p "$tmp/etc/default" "$tmp/etc/modules-load.d" "$tmp/etc/udev/rules.d" "$tmp/etc/systemd/system" \
           "$tmp/etc/apt/preferences.d" "$tmp/sys/block/sda/queue"
  if [[ -r /etc/updatedb.conf ]] && [[ $(grep -c '^PRUNEPATHS=' /etc/updatedb.conf || true) == 1 ]]; then
    sed -E '/^PRUNEPATHS=/ s# ?/timeshift##g' /etc/updatedb.conf >"$tmp/etc/updatedb.conf"
  else
    printf 'PRUNE_BIND_MOUNTS="yes"\nPRUNEPATHS="/tmp /var/spool /media"\n' >"$tmp/etc/updatedb.conf"
  fi
  printf '# packaged default\nEARLYOOM_ARGS="-r 3600"\n' >"$tmp/etc/default/earlyoom"
  echo 1 >"$tmp/sys/block/sda/queue/rotational"
  echo '[mq-deadline] none' >"$tmp/sys/block/sda/queue/scheduler"
  echo 'Pin-Priority: -10' >"$tmp/etc/apt/preferences.d/nosnap.bak"
  orig_u=$(sha_of "$tmp/etc/updatedb.conf")
  orig_e=$(sha_of "$tmp/etc/default/earlyoom")

  RUN_ID=selftest-1
  SNAPSHOT=fake-snapshot
  make_rundir
  local r1=$RUNDIR

  CUR_STEP=updatedb; STEP_SKIP=""
  t_not "search index starts without /timeshift" updatedb_done
  apply_updatedb
  t_ok "search index edit passes its check" verify_updatedb
  CUR_STEP=journald; apply_journald
  t_ok "log cap file written" same_managed "$JOURNAL_CONF" "$JOURNAL_BODY"
  CUR_STEP=bfq; find_disks; apply_bfq
  # a real disk shows the choice in brackets; mimic that
  echo 'mq-deadline [bfq] none' >"$tmp/sys/block/sda/queue/scheduler"
  t_ok "disk scheduler is bfq" verify_bfq
  CUR_STEP=modemmanager; apply_modemmanager
  t_ok "ModemManager turned off" verify_modemmanager
  CUR_STEP=iio; ST=todo; WHY=""; Q=""; detect_iio
  t_ok "no sensors: iio step is offered" t_eq "$ST" todo
  mkdir -p "$tmp/sys/bus/iio/devices/iio:device0"
  ST=todo; WHY=""; detect_iio
  t_ok "sensor present: iio step is blocked" t_eq "$ST" blocked
  STEP_SKIP=""; apply_iio
  t_ok "sensor present: apply refuses" t_eq "$STEP_SKIP" "$IIO_SENSORS_WHY"
  t_not "sensor present: helper left alone" verify_iio
  rmdir "$tmp/sys/bus/iio/devices/iio:device0"
  STEP_SKIP=""; apply_iio
  t_ok "iio-sensor-proxy blocked" verify_iio
  CUR_STEP=ollama; OLLAMA_RESTART=0; apply_ollama
  t_ok "ollama settings written" verify_ollama
  CUR_STEP=earlyoom; write_early_conf
  t_ok "earlyoom settings written" same_managed "$EARLY_CONF" "$EARLY_BODY"
  CUR_STEP=snapd; apply_pin
  t_ok "snapd block switched on" test -e "$tmp/etc/apt/preferences.d/nosnap.pref"

  # applying twice must change nothing
  before_list=$(sha_of "$r1/undo.list")
  local before_tree after_tree
  before_tree=$(find "$tmp/etc" -type f -exec sha256sum {} + | sort)
  RUN_ID=selftest-2
  CUR_STEP=journald; REC_STEP=""; apply_journald_files_only
  CUR_STEP=updatedb; t_ok "search index counts as done" updatedb_done
  CUR_STEP=bfq; put_file "$BFQ_MOD" "$BFQ_MOD_BODY"; put_file "$BFQ_RULE" "$BFQ_RULE_BODY"
  CUR_STEP=ollama; put_file "$OLLAMA_CONF" "$OLLAMA_BODY"
  CUR_STEP=earlyoom; write_early_conf
  CUR_STEP=snapd; apply_pin
  after_tree=$(find "$tmp/etc" -type f -exec sha256sum {} + | sort)
  t_ok "second apply changes no files" t_eq "$before_tree" "$after_tree"
  t_ok "second apply records nothing" t_eq "$before_list" "$(sha_of "$r1/undo.list")"

  # an edited managed file must block the undo of that step
  cp -p "$tmp$JOURNAL_CONF" "$tmp/journal.keep"
  echo '# edited by user' >>"$tmp$JOURNAL_CONF"
  UNDO=1; UNDO_LEFT=0
  undo_run "$r1"
  t_ok "edited file is kept" grep -qx '# edited by user' "$tmp$JOURNAL_CONF"
  t_not "run is not marked undone while a step is blocked" test -e "$r1/UNDONE"
  t_ok "undo reports something left" t_eq "$UNDO_LEFT" 1

  # put it back and finish the undo
  cp -p "$tmp/journal.keep" "$tmp$JOURNAL_CONF"
  UNDO_LEFT=0
  undo_run "$r1"
  t_ok "run is marked undone" test -e "$r1/UNDONE"
  t_ok "search index file identical to original" t_eq "$orig_u" "$(sha_of "$tmp/etc/updatedb.conf")"
  t_ok "earlyoom file identical to original" t_eq "$orig_e" "$(sha_of "$tmp/etc/default/earlyoom")"
  t_not "log cap file removed" test -e "$tmp$JOURNAL_CONF"
  t_not "log cap folder removed" test -d "$(dirname "$tmp$JOURNAL_CONF")"
  t_not "BFQ rule removed" test -e "$tmp$BFQ_RULE"
  t_not "ollama settings removed" test -e "$tmp$OLLAMA_CONF"
  t_ok "disk scheduler restored" t_eq "$(current_sched sda)" mq-deadline
  t_ok "ModemManager restored" t_eq "$(unit_enabled ModemManager.service)/$(unit_active ModemManager.service)" enabled/active
  t_ok "iio-sensor-proxy restored" t_eq "$(unit_enabled iio-sensor-proxy.service)/$(unit_active iio-sensor-proxy.service)" static/active
  t_ok "snapd block renamed back" test -e "$tmp/etc/apt/preferences.d/nosnap.bak"
  t_ok "stubbed modprobe was used" grep -qx 'modprobe bfq' "$calls"
  t_ok "stubbed systemctl was used" grep -q '^systemctl disable --now ModemManager' "$calls"

  # apt simulation parser
  local good bad
  good='Inst earlyoom (1.7-2 Ubuntu:24.04/noble [amd64])
Conf earlyoom (1.7-2 Ubuntu:24.04/noble [amd64])'
  bad="$good
Inst surprise (1.0 Ubuntu [amd64])"
  t_ok "install test accepts only earlyoom" gate_install "$good" earlyoom
  t_not "install test rejects an extra package" gate_install "$bad" earlyoom
  t_ok "removal test accepts only snapd" gate_purge 'Purg snapd [2.78]' snapd
  t_not "removal test rejects an extra removal" gate_purge $'Purg snapd [2.78]\nRemv surprise [1.0]' snapd
  t_not "removal test rejects an install" gate_purge $'Purg snapd [2.78]\nInst surprise (1.0)' snapd
  t_not "removal test rejects a missing package" gate_purge 'Purg snapd [2.78]' snapd other
  t_ok "log size 200.0M accepted" usage_ok 'Archived and active journals take up 200.0M in the file system.'
  t_not "log size 697.0M rejected" usage_ok 'Archived and active journals take up 697.0M in the file system.'
  t_not "dry run writes nothing" dry_writes

  F_EN[fake.service]=disabled; F_AC[fake.service]=active
  undo_unit fake.service disabled inactive
  t_ok "undo stops a unit that was inactive" t_eq "$(unit_active fake.service)" inactive
  t_ok "undo used systemctl stop" grep -qx 'systemctl stop fake.service' "$calls"

  lines=$((PASS + BAD))
  log ""
  log "Self-test: $PASS of $lines checks passed."
  if ((BAD)); then exit 1; fi
}

apply_journald_files_only() { put_file "$JOURNAL_CONF" "$JOURNAL_BODY"; }

dry_writes() { # returns 0 (bad) if a preview call creates a file
  local keep=$APPLY made=1
  APPLY=0
  put_file /etc/dry-test.conf x >/dev/null
  run touch "$(rp /etc/dry-run-touch)" >/dev/null
  if [[ -e $(rp /etc/dry-test.conf) || -e $(rp /etc/dry-run-touch) ]]; then made=0; fi
  APPLY=$keep
  return "$made"
}

# ---------------------------------------------------------------- start
main() {
  local arg args="$*"
  for arg in "$@"; do
    case $arg in
      --apply) APPLY=1 ;;
      --undo) UNDO=1 ;;
      --selftest) SELFTEST=1 ;;
      --help|-h) usage; exit 0 ;;
      *) echo "Unknown option: $arg"; usage; exit 1 ;;
    esac
  done
  if ((SELFTEST)); then
    if ((APPLY || UNDO)); then echo "--selftest cannot be combined with other options."; exit 1; fi
    trap 'fail $LINENO' ERR
    selftest
    return
  fi
  if ((APPLY && EUID != 0)); then echo "This needs administrator rights: run with sudo"; exit 1; fi
  if ( : </dev/tty ) 2>/dev/null; then HAVE_TTY=1; fi
  trap finish EXIT
  trap 'fail $LINENO' ERR
  start_log
  log "=============================================================="
  log "tune-up run $RUN_ID"
  log "options: ${args:-(none)}"
  log "kernel:  $(uname -r)"
  log "snapshot: none yet"
  if ((APPLY)); then log "mode: APPLY (changes will be made after you confirm)"; else log "mode: PREVIEW ONLY (nothing will be changed)"; fi
  log "=============================================================="
  if ((UNDO)); then main_undo; else main_tuneup; fi
}

main "$@"
