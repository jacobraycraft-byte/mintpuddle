"""Read-only checks for the Tune-up and Health & Undo tabs (no Gtk here).

Nothing in this file changes anything. Every check takes the file system root
and a runner, so tests can supply fake files and fake command output.

A runner takes a command (list of words) and returns (code, output, errors),
or None when the command could not run or took too long.

Row states: "ok" good / done, "warn" not done / look at this,
            "bad" could not check, "off" not needed.
"""
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

TIMEOUT = 10  # seconds per command
LOCKED_FILES = ("tune-up.sh", "undo-tune-up.sh")
SNAPSHOT_FORMAT = "%Y-%m-%d_%H-%M-%S"
OLD_KERNEL = re.compile(r"7\.0\.0-42(?![0-9])")
PACKAGE_LIST = ["dpkg-query", "-W", "-f=${db:Status-Abbrev}|${Package}\\n"]


class CantCheck(Exception):
    pass


# ---- running commands -----------------------------------------------------

def real_runner(cmd):
    try:
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, errors="replace", timeout=TIMEOUT,
                           env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.returncode, p.stdout, p.stderr


def load_fake(root):
    """The fake command output kept in <root>/commands.json."""
    return json.loads((Path(root) / "commands.json").read_text())


def fake_runner(data):
    """data maps "the whole command" to output text or {code, out, err};
    a command that is missing (or null) could not run."""
    def run(cmd):
        found = data.get(" ".join(cmd))
        if found is None:
            return None
        if isinstance(found, str):
            return 0, found, ""
        return found.get("code", 0), found.get("out", ""), found.get("err", "")
    return run


def run_or_fail(runner, cmd):
    result = runner(cmd)
    if result is None:
        raise CantCheck("“%s” did not answer." % cmd[0])
    return result


def good_output(runner, cmd):
    code, out, _ = run_or_fail(runner, cmd)
    if code != 0:
        raise CantCheck("“%s” reported a problem." % cmd[0])
    return out


def unit_word(runner, question, unit):
    """is-enabled / is-active answer. Both exit non-zero for normal answers."""
    _, out, err = run_or_fail(runner, ["systemctl", question, unit])
    word = out.strip().split("\n")[0].strip()
    if word:
        return word
    if question == "is-enabled" and "No such file" in err:
        return "not-found"
    raise CantCheck("The system did not say how %s is set." % unit)


def package_installed(runner, name):
    cmd = ["dpkg-query", "-W", "-f=${db:Status-Abbrev}", name]
    code, out, err = run_or_fail(runner, cmd)
    if code == 0:
        return out.startswith("ii")
    if "no packages found" in err:
        return False
    raise CantCheck("The package list could not be read.")


def read_text(root, path):
    try:
        return (Path(root) / path).read_text(errors="replace")
    except OSError:
        raise CantCheck("Couldn't read /%s." % path)


# ---- parsers --------------------------------------------------------------

def sched_of(text):
    """The scheduler in use, e.g. "mq-deadline [bfq] none" -> "bfq"."""
    found = re.search(r"\[([^\]]+)\]", text)
    return found.group(1) if found else ""


def parse_disk_usage(total, free):
    """(state, detail) from sizes in bytes."""
    if total <= 0:
        return "bad", "The disk size could not be read."
    percent = 100.0 * free / total
    detail = "%.0f GB free of %.0f GB (%.0f%% free)." % (
        free / 1e9, total / 1e9, percent)
    low = free < 10e9 or percent < 10
    return ("warn" if low else "ok"), detail


def parse_log(text):
    """The last real tune-up in tune-up.log, or None.

    Returns {"id", "date", "snapshot"}. Previews and undo runs are ignored,
    and so are runs that stopped before a safety snapshot was made.
    """
    runs = []
    for line in text.splitlines():
        start = re.match(r"tune-up run (\d{8}-\d{6})\s*$", line)
        if start:
            runs.append({"id": start.group(1), "options": [], "snapshot": ""})
        elif not runs:
            continue
        elif line.startswith("options:"):
            runs[-1]["options"] = line[len("options:"):].split()
        elif line.startswith("Snapshot made:"):
            runs[-1]["snapshot"] = line.split(":", 1)[1].strip()
    for run in reversed(runs):
        options = run["options"]
        if "--apply" in options and "--undo" not in options and run["snapshot"]:
            i = run["id"]
            date = "%s-%s-%s %s:%s" % (i[:4], i[4:6], i[6:8], i[9:11], i[11:13])
            return {"id": i, "date": date, "snapshot": run["snapshot"]}
    return None


def last_tuneup(root="/"):
    """(run or None, problem text or "")."""
    path = Path(root) / "var/log/tune-up.log"
    try:
        return parse_log(path.read_text(errors="replace")), ""
    except FileNotFoundError:
        return None, ""
    except OSError:
        return None, "Couldn't read the tune-up log."


def tuneup_unlocked(tune_up_dir):
    """True only when CHECKED lists both scripts and every hash matches."""
    folder = Path(tune_up_dir)
    try:
        lines = (folder / "CHECKED").read_text().splitlines()
        seen = set()
        for line in lines:
            if not line.strip():
                continue
            found = re.match(r"([0-9a-fA-F]{64}) [ *](.+)$", line.rstrip())
            if not found or found.group(2) not in LOCKED_FILES:
                return False
            name = found.group(2)
            actual = hashlib.sha256((folder / name).read_bytes()).hexdigest()
            if actual != found.group(1).lower():
                return False
            seen.add(name)
    except (OSError, UnicodeError):
        return False
    return seen == set(LOCKED_FILES)


# ---- tune-up checks (follow detect_* in tune-up/tune-up.sh) ---------------

def done(yes, detail=""):
    return ("ok" if yes else "warn"), detail


def check_updatedb(root, runner):
    text = read_text(root, "etc/updatedb.conf")
    pattern = r'^PRUNEPATHS=".*(^|[" ])/timeshift([" ]|$)'
    return done(re.search(pattern, text, re.M))


def check_journald(root, runner):
    try:
        os.stat(Path(root) / "etc/systemd/journald.conf.d/tune-up.conf")
        capped = True
    except FileNotFoundError:
        capped = False
    except OSError:
        raise CantCheck("Couldn't look at the log settings.")
    detail = ""
    result = runner(["journalctl", "--disk-usage"])
    if result and result[0] == 0:
        size = re.search(r"take up ([0-9.]+)([BKMGT])", result[1])
        if size:
            detail = "Logs use %s %sB now." % (size.group(1),
                                               size.group(2).rstrip("B"))
    return done(capped, detail)


def check_bfq(root, runner):
    block = Path(root) / "sys/block"
    if not block.is_dir():
        raise CantCheck("Couldn't look at the disks.")
    spinning = []
    for disk in sorted(block.glob("sd*")):
        flag = disk.relative_to(root) / "queue/rotational"
        if read_text(root, str(flag)).strip() == "1":
            spinning.append(disk)
    if not spinning:
        return "off", "No spinning disk found."
    return done(all(
        sched_of(read_text(root, str(d.relative_to(root) / "queue/scheduler")))
        == "bfq" for d in spinning))


def check_modemmanager(root, runner):
    unit = "ModemManager.service"
    enabled = unit_word(runner, "is-enabled", unit)
    if enabled == "not-found":
        return "off", "Not installed."
    if enabled not in ("disabled", "masked"):
        return done(False)
    return done(unit_word(runner, "is-active", unit) != "active")


def check_iio(root, runner):
    enabled = unit_word(runner, "is-enabled", "iio-sensor-proxy.service")
    if enabled == "not-found":
        return "off", "Not installed."
    return done(enabled == "masked")


def check_e2scrub(root, runner):
    enabled = unit_word(runner, "is-enabled", "e2scrub_reap.service")
    if enabled == "not-found":
        return "off", "Not installed."
    return done(enabled in ("disabled", "masked"))


def check_ollama(root, runner):
    if unit_word(runner, "is-enabled", "ollama.service") == "not-found":
        return "off", "Ollama is not installed."
    env = good_output(runner, ["systemctl", "show", "ollama", "-p",
                               "Environment"])
    words = env.replace("Environment=", " ").split()
    return done("OLLAMA_KEEP_ALIVE=2m" in words
                and "OLLAMA_MAX_LOADED_MODELS=1" in words)


def check_earlyoom(root, runner):
    if not package_installed(runner, "earlyoom"):
        return done(False)
    return done(unit_word(runner, "is-active", "earlyoom.service") == "active")


def check_kernel(root, runner):
    lines = good_output(runner, PACKAGE_LIST).splitlines()
    if not any(line.startswith("ii") for line in lines):
        raise CantCheck("The package list came back empty.")
    return done(not any(line.startswith("ii") and OLD_KERNEL.search(line)
                        for line in lines))


def check_snapd(root, runner):
    return done(not package_installed(runner, "snapd"))


TUNEUP = (
    ("updatedb", "Search skips backups",
     "File search no longer digs through your safety snapshots.",
     check_updatedb),
    ("journald", "Logs capped at 200 MB",
     "Stops system logs from slowly filling the disk.", check_journald),
    ("bfq", "Smoother disk (BFQ)",
     "Keeps the desktop responsive while the disk is busy.", check_bfq),
    ("modemmanager", "ModemManager off",
     "Only needed for mobile broadband modems.", check_modemmanager),
    ("iio", "Sensor helper blocked",
     "A motion and light sensor helper this laptop can't use.", check_iio),
    ("e2scrub", "e2scrub_reap off",
     "A disk check helper this computer doesn't need.", check_e2scrub),
    ("ollama", "Ollama uses less memory",
     "The local AI frees memory after 2 quiet minutes.", check_ollama),
    ("earlyoom", "Freeze guard",
     "Steps in before a full memory freezes the computer.", check_earlyoom),
    ("kernel", "Old kernel removed",
     "Clears out an old system core to free up space.", check_kernel),
    ("snapd", "snapd removed",
     "Removes an app system that isn't being used.", check_snapd),
)


# ---- health checks --------------------------------------------------------

def check_storage(root, runner, usage, now):
    try:
        total, free = usage if usage else shutil.disk_usage(root)[::2]
    except OSError:
        raise CantCheck("The disk size could not be read.")
    return parse_disk_usage(total, free)


def check_memory(root, runner, usage, now):
    text = read_text(root, "proc/meminfo")
    sizes = dict(re.findall(r"^(\w+):\s+(\d+) kB", text, re.M))
    try:
        total, free = int(sizes["MemTotal"]), int(sizes["MemAvailable"])
        percent = 100.0 * free / total
    except (KeyError, ZeroDivisionError):
        raise CantCheck("The memory numbers could not be read.")
    detail = "%.1f GB free to use of %.1f GB." % (free / 1048576,
                                                  total / 1048576)
    return ("warn" if percent < 10 else "ok"), detail


def check_snapshots(root, runner, usage, now):
    folder = Path(root) / "timeshift/snapshots"
    try:
        names = [p.name for p in folder.iterdir() if p.is_dir()]
    except OSError:
        raise CantCheck("Couldn't look in /timeshift/snapshots.")
    dated = []
    for name in names:
        try:
            dated.append((datetime.datetime.strptime(name, SNAPSHOT_FORMAT),
                          name))
        except ValueError:
            pass
    if not dated:
        return "warn", "No safety snapshots found."
    when, name = max(dated)
    age = max((now - when).days, 0)
    ago = ("less than a day old" if age == 0 else
           "1 day old" if age == 1 else "%d days old" % age)
    detail = "%d saved. Newest: %s, %s." % (len(dated), name, ago)
    return ("warn" if now - when > datetime.timedelta(days=7) else "ok"), detail


def check_services(root, runner, usage, now):
    out = good_output(runner, ["systemctl", "--failed", "--no-legend",
                               "--plain"])
    names = [line.split()[0] for line in out.splitlines() if line.split()]
    if not names:
        return "ok", "None. Everything started properly."
    more = " and %d more" % (len(names) - 3) if len(names) > 3 else ""
    return "warn", "%d not working: %s%s." % (len(names),
                                              ", ".join(names[:3]), more)


def check_updates(root, runner, usage, now):
    out = good_output(runner, ["apt", "list", "--upgradable"])
    count = sum(1 for line in out.splitlines() if "/" in line)
    if not count:
        return "ok", "None waiting, as of last refresh."
    return "warn", "%d waiting, as of last refresh." % count


HEALTH = (
    ("storage", "Storage", "Room left on the main disk.", check_storage),
    ("memory", "Memory", "Room left for running programs.", check_memory),
    ("snapshots", "Safety snapshots", "Timeshift copies of your system.",
     check_snapshots),
    ("services", "Services with problems",
     "Background helpers that failed to start.", check_services),
    ("updates", "Updates waiting", "New versions ready to install.",
     check_updates),
)


# ---- running them all -----------------------------------------------------

def row(key, title, desc, check, *args):
    try:
        state, detail = check(*args)
    except CantCheck as e:
        state, detail = "bad", str(e)
    except Exception as e:  # one odd answer must not stop the other rows
        state, detail = "bad", "Unexpected problem: %s" % e
    return {"key": key, "title": title, "desc": desc, "state": state,
            "detail": detail}


def tuneup_checks(root="/", runner=real_runner):
    return [row(key, title, desc, check, Path(root), runner)
            for key, title, desc, check in TUNEUP]


def health_checks(root="/", runner=real_runner, usage=None, now=None):
    """usage is (total, free) in bytes; None means ask the real disk."""
    now = now or datetime.datetime.now()
    return [row(key, title, desc, check, Path(root), runner, usage, now)
            for key, title, desc, check in HEALTH]
